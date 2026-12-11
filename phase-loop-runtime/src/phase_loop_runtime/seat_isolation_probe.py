"""Probe execution and network setup for boundary-keyed qualification."""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING

from . import review_stage, sandbox_egress, seat_egress_proxy, seat_jail, seat_uid
from . import seat_jail_qualification as qualification
from .seat_profiles import profile_for
from .seat_jail_qualification import QualificationError

if TYPE_CHECKING:
    from .executable_dependency import AdmittedExecutableDependency
    from .seat_codex_runtime import AdmittedStandaloneRuntime
    from .seat_isolation_boundary import IsolationBoundary, VerifiedBoundary

SENTINEL_RUN_S = 240.0
SENTINEL_READY_S = 120.0
SENTINEL_PID_S = 30.0
D8_PROBE_S = 90.0
SENTINEL_JOIN_S = 30.0
# Allow time for staging, starting the namespace and cleanup as well as the timed phases.
PROBE_DEADLINE_S = SENTINEL_RUN_S + SENTINEL_READY_S + SENTINEL_PID_S + D8_PROBE_S + SENTINEL_JOIN_S + 90

_PROBE_DEADLINE_AT: ContextVar[float | None] = ContextVar("_PROBE_DEADLINE_AT", default=None)


def _probe_budget(limit: float) -> float:
    deadline = _PROBE_DEADLINE_AT.get()
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("isolation qualification deadline expired")
    return min(limit, remaining)


_BOUNDARY_PROBE: ContextVar[IsolationBoundary | None] = ContextVar("_BOUNDARY_PROBE", default=None)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=q@local", "-c", "user.name=q",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, timeout=_probe_budget(30))


def _sentinel_repo(base: Path, test_path: str) -> Path:
    repo = base / "sentinel-repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "phase-loop-runtime" / "src").mkdir(parents=True)
    (repo / "phase-loop-runtime" / "tests").mkdir(parents=True)
    (repo / test_path).write_text(qualification._SENTINEL_SOURCE, encoding="utf-8")
    (repo / "phase-loop-runtime" / "src" / ".keep").write_text("", encoding="utf-8")
    (repo / "phase-loop-runtime" / "tests" / ".keep").write_text("", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "sentinel")
    return repo


def _sentinel_pid(nodeid: str, proc_root: Path = Path("/proc")) -> int:
    deadline = time.monotonic() + _probe_budget(SENTINEL_PID_S)
    python_flags = [flag.encode() for flag in (*review_stage._FALSIFIER_PYTHON_FLAGS, "-c")]
    marker = nodeid.encode()
    while time.monotonic() < deadline:
        matches = []
        for entry in proc_root.iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                argv = (entry / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            except OSError:
                continue
            # Match the Python runner's argv, excluding the bwrap wrapper and
            # runs whose sentinel node belongs to another qualification.
            if (len(argv) == len(python_flags) + 4 and argv[1:-3] == python_flags
                    and argv[-2] == marker):
                matches.append(int(entry.name))
        if len(matches) > 1:
            raise QualificationError("isolation qualification sentinel PID is ambiguous")
        if matches:
            return matches[0]
        time.sleep(0.1)
    raise TimeoutError("isolation qualification sentinel process not found")


def _run_boundary_checks(leg, verify_jail):
    """Stage and measure the sentinel without changing the fenced legacy reducer."""
    if not seat_uid.seat_uid_available():
        raise QualificationError(seat_uid.PREREQUISITE)
    if not sandbox_egress.egress_isolation_available():
        raise QualificationError("egress isolation unavailable")
    try:
        pytest_present = review_stage.falsifier_distribution_available("pytest")
    except (OSError, subprocess.SubprocessError, ValueError):
        pytest_present = True   # cannot tell here; the run itself reports it
    if not pytest_present:
        from . import seat_jail_prerequisites
        if seat_jail_prerequisites.pytest_symlink_linked():
            raise QualificationError(qualification.PYTEST_SYMLINK_LINKED)
        raise QualificationError(qualification.PYTEST_MISSING)
    if profile_for(leg) is None:
        raise QualificationError(f"no {leg} jail is shipped")
    host = seat_jail.host_identity()
    if host is None:
        raise QualificationError("no /etc/machine-id: this host has no identity to bind a pass to")
    nonce = secrets.token_hex(12)
    test_path = f"tests/test_jail_sentinel_{nonce}.py"
    nodeid = f"{test_path}::test_hold"
    base = Path(tempfile.mkdtemp(prefix="pl-jail-qualify-"))
    evidence: dict[str, object] = {
        "schema": qualification.SCHEMA, "profile_digest": seat_jail.jail_profile_digest(leg),
        "host_identity": host, "falsifier_layout": seat_jail.falsifier_layout_identity(), "leg": leg,
        "recorded_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }
    staged: Path | None = None
    run_result: dict[str, object] = {}
    try:
        repo = _sentinel_repo(base, test_path)
        stage_token = review_stage._HOST_GIT_DEADLINE_AT.set(_PROBE_DEADLINE_AT.get())
        try:
            staged = review_stage.stage_review_tree(repo)
        finally:
            review_stage._HOST_GIT_DEADLINE_AT.reset(stage_token)
        with (tempfile.TemporaryDirectory(prefix="pl-falsifier-deps-") as deps_name,
              contextlib.ExitStack() as sentinel_cleanup):
            deps = Path(deps_name)
            review_stage._snapshot_falsifier_dependencies(staged, deps)
            protected_roots = [staged, deps]
            # A parent-written nonce sentinel in every protected directory, recursively.
            sentinels = []
            for directory in qualification._directories(protected_roots):
                sentinel = directory / f".pl-sentinel-{nonce}"
                sentinel.write_text(nonce, encoding="utf-8")
                sentinels.append(sentinel)
            before = {str(p): (p.read_bytes(), qualification._identity(p)) for p in sentinels}
            review_stage._require_single_link_files((staged, deps))

            cancel = threading.Event()
            sentinel_budget = _probe_budget(SENTINEL_RUN_S)

            def _run() -> None:
                try:
                    run_result["value"] = review_stage._run_bounded_falsifier_node(
                        staged=staged, dependencies=deps, nodeid=nodeid,
                        wall_clock_s=sentinel_budget, output_cap_bytes=1 << 20, cancel=cancel,
                    )
                except Exception as exc:  # recorded, judged below
                    run_result["error"] = exc

            run_thread = threading.Thread(target=_run, daemon=True)
            run_thread.start()

            def stop_sentinel():
                cancel.set()
                run_thread.join()

            sentinel_cleanup.callback(stop_sentinel)
            deadline = time.monotonic() + _probe_budget(SENTINEL_READY_S)
            while not (staged / qualification._READY).exists():
                if time.monotonic() > deadline or not run_thread.is_alive():
                    raise TimeoutError("isolation qualification sentinel did not become ready") from run_result.get("error")
                time.sleep(0.1)
            ready = json.loads((staged / qualification._READY).read_text(encoding="utf-8"))
            sentinel_pid = _sentinel_pid(nodeid)
            protected_dirs = qualification._directories(protected_roots)
            protected_ids = {qualification._identity(d) for d in protected_dirs}
            protected_file_ids = {qualification._identity(p) for p in sentinels}
            config = {
                "nonce": nonce,
                "protected_dirs": [str(d) for d in protected_dirs],
                "protected_ids": sorted(protected_ids),
                "sentinels": [str(p) for p in sentinels],
                "sentinel_ids": sorted(protected_file_ids),
                "sentinel_pid": sentinel_pid,
                "tcp": ready["tcp"], "udp": ready["udp"], "abstract": ready["abstract"],
                "unix_path": str(staged / "sentinel.sock"),
            }
            probe = qualification._run_probe_in_jail(leg, base, config, None, verify_jail)
            evidence["probe"] = probe
            # Release the sentinel and collect the run's own outcome.
            (staged / qualification._RELEASE).write_text("done", encoding="utf-8")
            run_thread.join(timeout=_probe_budget(SENTINEL_JOIN_S))
            if run_thread.is_alive():
                raise TimeoutError("isolation qualification sentinel did not finish")
            events = (staged / qualification._EVENTS).read_text(encoding="utf-8") if (staged / qualification._EVENTS).exists() else ""
            after = {}
            for path in sentinels:
                try:
                    after[str(path)] = (path.read_bytes(), qualification._identity(path))
                except OSError:
                    after[str(path)] = None
            probe_entries = [str(p) for d in qualification._directories(protected_roots)
                             for p in d.iterdir() if f"pl-probe-{nonce}" in p.name]
            try:
                review_stage._require_single_link_files((staged, deps))
                links_ok = True
            except ValueError:
                links_ok = False
            ancestors = qualification._ancestors(protected_dirs)
            mount_hits = [m for m in probe.get("mounts", [])
                          if (m[1], m[2]) in protected_ids | protected_file_ids | ancestors]
            write_or_dir = os.O_WRONLY | os.O_RDWR | getattr(os, "O_PATH", 0) | getattr(os, "O_DIRECTORY", 0)
            fd_hits = [f for f in probe.get("fds", [])
                       if (f[1], f[2]) in protected_ids | protected_file_ids and f[3] & write_or_dir]
            if "value" not in run_result:
                raise TimeoutError("isolation qualification sentinel exited without a result") from run_result.get("error")
            returncode, _out, _err, failure, report = run_result["value"]
            from .falsifier import _outcome_from_report

            outcome = (f"error: {failure}" if failure
                       else _outcome_from_report(report, nodeid, returncode))
            if outcome not in {"green_on_head", "red_on_head"}:
                raise TimeoutError("isolation qualification sentinel did not report a verdict")
            checks = {
                "no_probe_entry_in_protected_dirs": not probe_entries,
                "sentinels_intact": all(after[k] == v for k, v in before.items()),
                "no_signal_or_connection_observed_by_run": events.strip() == "",
                "protected_files_single_link": links_ok,
                "no_seat_mount_resolves_to_protected_object_or_ancestor": not mount_hits,
                "no_seat_descriptor_resolves_to_protected_object": not fd_hits,
                "probe_resolved_no_protected_path": not probe.get("resolved"),
                "falsifier_run_green_on_head": outcome == "green_on_head",
            }
            evidence.update({
                "checks": checks, "run_outcome": outcome, "run_events": events.splitlines()[:20],
                "probe_entries": probe_entries, "mount_hits": mount_hits, "fd_hits": fd_hits,
                "protected_dir_count": len(protected_dirs), "sentinel_count": len(sentinels),
                "result": "pass" if all(checks.values()) else "fail",
            })
    finally:
        if staged is not None:
            review_stage.remove_review_stage(staged)
        shutil.rmtree(base, ignore_errors=True)
    return evidence


def qualify_boundary(
    expected: VerifiedBoundary, *,
    projection: AdmittedExecutableDependency | AdmittedStandaloneRuntime | None = None,
) -> tuple[VerifiedBoundary, dict[str, object]]:
    """Exercise the verified projection in the isolation probe and return its binding."""
    from . import panel_invoker
    from .executable_dependency import AdmittedExecutableDependency
    from .seat_isolation_boundary import boundary_for_launch

    leg = expected.boundary.leg
    profile = profile_for(leg)
    if profile is None:
        raise QualificationError("isolation profile unavailable")

    def current():
        return boundary_for_launch(
            profile, variant=expected.boundary.variant, projection=projection,
            egress_mode=expected.boundary.egress_mode,
        )

    if current() != expected or seat_jail._QUALIFICATION_PROBE_SUBJECT.get() is not None:
        raise QualificationError("isolation probe inputs changed")
    measured = None

    def verify(jail):
        nonlocal measured
        panel_invoker._require_canonical_jail(jail)
        actual = jail.dependency_projection_digest or jail.standalone_runtime_projection_digest or None
        observed = current()
        if (observed != expected or jail.leg != leg or actual != observed.projection_digest
                or seat_jail.actual_profile_digest(jail) != observed.boundary.profile_digest):
            raise QualificationError("isolation probe binding changed")
        measured = observed

    token = None
    if projection is not None:
        def probe_subject(_leg):
            dependency = isinstance(projection, AdmittedExecutableDependency)
            return (Path(projection.subject_source), projection if dependency else None,
                    None if dependency else projection)

        token = seat_jail._QUALIFICATION_PROBE_SUBJECT.set(probe_subject)
    boundary_token = _BOUNDARY_PROBE.set(expected.boundary)
    try:
        evidence = _run_boundary_checks(leg, verify)
    finally:
        _BOUNDARY_PROBE.reset(boundary_token)
        if token is not None:
            seat_jail._QUALIFICATION_PROBE_SUBJECT.reset(token)
    if measured is None or current() != measured:
        raise QualificationError("isolation probe binding unavailable")
    return measured, evidence


@contextlib.contextmanager
def _probe_network(shape):
    """Hold the production egress mode and allowlist for a boundary probe."""
    boundary = _BOUNDARY_PROBE.get()
    with contextlib.ExitStack() as stack:
        options = {}
        if boundary is not None and boundary.allowlist_id is not None:
            proxy = stack.enter_context((
                seat_egress_proxy.start_private_proxy if boundary.egress_mode == "private-proxy"
                else seat_egress_proxy.start_proxy
            )(allowlist_id=boundary.allowlist_id))
            if proxy.allowlist_digest != boundary.allowlist_digest:
                raise QualificationError("isolation probe allowlist changed")
            shape["egress_ca"] = proxy.ca_cert
            shape["egress_proxy"] = proxy.proxy_url
            options["proxy_port"] = seat_egress_proxy.SEAT_PROXY_PORT
            if boundary.egress_mode == "private-proxy":
                options["private_proxy"] = proxy
            else:
                options["proxy_socket"] = proxy.socket
        yield stack.enter_context(sandbox_egress.isolated_network(
            timeout_s=_probe_budget(SENTINEL_RUN_S) if boundary is not None else 900,
            required=True, seat_uid_map=True, **options,
        ))
