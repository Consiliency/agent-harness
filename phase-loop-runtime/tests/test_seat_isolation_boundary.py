from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
import inspect
import json
import os
import subprocess
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import rfc8785

from executable_dependency_test_support import directory_identity, file_identity, sha256
from phase_loop_runtime import (
    sandbox_egress, seat_egress_proxy, seat_isolation_probe, seat_jail, seat_jail_qualification, seat_resource_caps,
    seat_route, seat_subject, seat_uid,
)
from phase_loop_runtime.executable_dependency import ExecutableDependencyError
from phase_loop_runtime.executable_dependency_startup import (
    DependencyRequirement, ExecutableRequirementIdentity,
)
from phase_loop_runtime.seat_codex_runtime import (
    CODEX_RUNTIME_FILES, CODEX_RUNTIME_ROOT, open_runtime,
)
from phase_loop_runtime.seat_isolation_boundary import boundary_for_launch
from phase_loop_runtime.seat_isolation_pass import ensure_boundary_pass, read_pass, require_launch_binding
from phase_loop_runtime.seat_jail_qualification import QualificationError
from phase_loop_runtime.seat_profiles import profile_for


@pytest.fixture(autouse=True)
def host(monkeypatch, tmp_path):
    monkeypatch.setattr(seat_subject, "MANAGED_RELEASES_ROOT", tmp_path / "releases")
    monkeypatch.setattr(seat_jail, "state_home", lambda: tmp_path / "state")
    monkeypatch.setattr(seat_jail, "host_identity", lambda: "host-a")
    monkeypatch.setattr(seat_uid, "seat_uid_available", lambda: True)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: True)
    monkeypatch.setattr(sandbox_egress, "egress_required", lambda: True)
    monkeypatch.setattr(seat_resource_caps, "readiness_code", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "allowlist_ref", lambda _: SimpleNamespace(content_digest="allow-a"))


def identified(document, field):
    return {**document, field: sha256(rfc8785.dumps(document))}


def release(tmp_path, name, *, binary=b"codex", companion=b"helper",
            wrong_role=False, companion_mode=0o755, leg="codex",
            directory_uid=None, directory_gid=None, link=None):
    """Build a canonical authority with the producer's Codex projection layout."""
    root = tmp_path / "releases" / name
    vendor = root / "npm/vendor"
    uid, gid = os.getuid(), os.getgid()
    subject = vendor / CODEX_RUNTIME_FILES[0]
    entries = []
    for dirname in ("bin", "codex-path"):
        (vendor / dirname).mkdir(parents=True, mode=0o755)
        (vendor / dirname).chmod(0o755)
        entries.append(dict(
            kind="directory", destination=f"{CODEX_RUNTIME_ROOT}/{dirname}", source=None,
            uid=directory_uid if directory_uid is not None else uid,
            gid=directory_gid if directory_gid is not None else gid,
            mode="0755", size=None, sha256=None, nlink=None,
            link_text=None, target=None,
        ))
    for directory in (root, vendor.parent, vendor):
        directory.chmod(0o755)
    for name_in_runtime in CODEX_RUNTIME_FILES:
        path = vendor / name_in_runtime
        if wrong_role and name_in_runtime == CODEX_RUNTIME_FILES[1]:
            path = vendor / "bin/wrong-role"
        path.write_bytes(binary if path == subject else companion)
        path.chmod(
            companion_mode if name_in_runtime == CODEX_RUNTIME_FILES[1]
            else 0o644 if path.suffix == ".json"
            else 0o755
        )
        ref = file_identity(path)
        row = dict(
            kind="file", destination=f"{CODEX_RUNTIME_ROOT}/{name_in_runtime}", source=str(path),
            **{key: ref[key] for key in ("uid", "gid", "mode", "size", "sha256", "nlink")},
        )
        if path == subject:
            subject_row = dict(row, forwarding="original-argv")
        else:
            entries.append(dict(row, link_text=None, target=None))

    if link is not None:
        entries.append(dict(
            kind="symlink", destination=f"{CODEX_RUNTIME_ROOT}/runtime-link", source=None,
            uid=uid, gid=gid, mode="0777", size=len(link), sha256=None, nlink=1,
            link_text=link, target=f"{CODEX_RUNTIME_ROOT}/{link}",
        ))
    adapter = {"id": "phase-loop-seat", "version": "1"}
    base_digest = seat_jail.jail_profile_digest(leg)
    exclusions_digest = sha256(rfc8785.dumps([]))
    base = dict(base_profile_sha256=base_digest, exclusions_sha256=exclusions_digest)
    declaration = identified(dict(
        schema="org.agent-harness.executable-dependency-declaration.v1",
        adapter=adapter, policy=adapter, provider=leg, subject=subject_row, entries=entries,
        base_system=dict(base, exclusions=[]),
    ), "declaration_id")
    declaration_path = root / "declaration.json"
    declaration_path.write_bytes(rfc8785.dumps(declaration))
    declaration_path.chmod(0o644)
    authority = identified(dict(
        schema="org.agent-harness.executable-dependency-authority.v1", authority_version=1,
        adapter=adapter, subject=dict(provider=leg, executable=file_identity(subject)),
        declaration=file_identity(declaration_path), source_roots=[directory_identity(root)],
        destination_policy=dict(provider_destination=subject_row["destination"],
                                allowed_roots=[CODEX_RUNTIME_ROOT]),
        owner_mode_policy=dict(allowed_uids=sorted({uid, directory_uid if directory_uid is not None else uid}),
                               allowed_gids=sorted({gid, directory_gid if directory_gid is not None else gid}),
                               file_modes=["0644", "0755"],
                               directory_modes=["0755"], symlink_mode="0777", single_link_files=True),
        limits=dict(authority_bytes=131072, declaration_bytes=16777216, entry_count=1024,
                    file_bytes=536870912, aggregate_file_bytes=2147483648,
                    path_bytes=4096, link_text_bytes=4096),
        base_profile=base,
        provenance=dict(issuer="fixture", upstream_receipt_sha256=sha256(binary),
                        upstream_manifest_sha256=sha256(companion),
                        adapter_evidence_sha256=sha256(rfc8785.dumps(declaration))),
        activation_nonce=sha256(name.encode()),
    ), "authority_id")
    raw = rfc8785.dumps(authority)
    authority_path = root / "authority.json"
    authority_path.write_bytes(raw)
    authority_path.chmod(0o600)
    requirement = DependencyRequirement(
        provider=leg, selected_executable=ExecutableRequirementIdentity(
            path=str(subject), kind="file", mode=subject_row["mode"],
            size=subject_row["size"], sha256=subject_row["sha256"],
        ),
        authority_id=authority["authority_id"], expected_authority_sha256=sha256(raw),
        adapter_id=adapter["id"], adapter_version=adapter["version"],
        policy_id=adapter["id"], policy_version=adapter["version"],
        base_profile_sha256=base_digest,
    )
    return seat_subject.SeatSubject(leg, "managed_release", subject, name, requirement), authority_path


def verifier(monkeypatch, subject, authority):
    monkeypatch.setattr(seat_subject, "resolve_seat_subject", lambda *_: subject)
    monkeypatch.setattr(seat_subject, "open_managed_authority", lambda value: (
        os.open(authority, os.O_RDONLY | os.O_CLOEXEC), value.requirement.expected_authority_sha256,
    ))
    return lambda: seat_route._projection_for_launch(profile_for(subject.leg), {}, boundary_variant=None)


def test_runtime_and_vendor_updates_reuse_pass(tmp_path, monkeypatch):
    a = release(tmp_path, "a")
    b = release(tmp_path, "b")
    c = release(tmp_path, "c", binary=b"updated native executable", companion=b"updated companion files")
    calls = []

    def qualify(binding):
        calls.append(binding)
        return binding, {"result": "pass"}

    first = verifier(monkeypatch, *a)
    original = first()
    record, _ = ensure_boundary_pass(first, qualify=qualify)
    for selected in (b, c):
        verify = verifier(monkeypatch, *selected)
        live = verify()
        assert live.projection_digest != original.projection_digest
        assert live.boundary == original.boundary
        assert ensure_boundary_pass(verify, qualify=qualify) == (record, live)
    assert calls == [original]

    with pytest.raises(ExecutableDependencyError, match="authority_invalid"):
        ensure_boundary_pass(verifier(monkeypatch, c[0], b[1]), qualify=qualify)
    verify = verifier(monkeypatch, *c)
    c[0].subject_path.write_bytes(b"unexpected bytes")
    with pytest.raises(ExecutableDependencyError, match="subject_mismatch"):
        ensure_boundary_pass(verify, qualify=qualify)
    assert calls == [original]


def test_projection_conformance_precedes_lookup(tmp_path, monkeypatch):
    from phase_loop_runtime import seat_isolation_pass

    verify = verifier(monkeypatch, *release(tmp_path, "wrong-role", wrong_role=True))
    monkeypatch.setattr(seat_isolation_pass, "read_pass", lambda _: pytest.fail("pass lookup"))
    with pytest.raises(ExecutableDependencyError, match="boundary_projection_invalid"):
        ensure_boundary_pass(verify, qualify=lambda _: pytest.fail("probe"))


def test_probe_source_change_and_concurrent_first_use(monkeypatch):
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    calls = []

    def qualify(binding):
        calls.append(binding)
        return binding, {"result": "pass"}

    old = ensure_boundary_pass(verify, qualify=qualify)
    monkeypatch.setattr(seat_jail_qualification, "_PROBE_SOURCE",
                        seat_jail_qualification._PROBE_SOURCE + "\n# updated probe\n")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: ensure_boundary_pass(verify, qualify=qualify), range(2)))
    assert len(calls) == 2
    assert results[0] == results[1] != old
    assert ensure_boundary_pass(verify, qualify=qualify) == results[0]


def test_companion_permissions_change_projection_layout(tmp_path, monkeypatch):
    first = verifier(monkeypatch, *release(tmp_path, "a"))()
    second = verifier(monkeypatch, *release(tmp_path, "b", companion_mode=0o644))()
    assert first.boundary.projection_layout != second.boundary.projection_layout
    assert first.boundary.digest != second.boundary.digest


@pytest.mark.parametrize("mutation", [
    {"directory_uid": 42001}, {"directory_gid": 42001},
    {"link": CODEX_RUNTIME_FILES[1]}, {"link": None},
])
def test_verified_projection_dimensions_change_key(tmp_path, monkeypatch, mutation):
    options = {"leg": "claude", "link": CODEX_RUNTIME_FILES[2]}
    previous = verifier(monkeypatch, *release(tmp_path, "a", **options))()
    changed = verifier(monkeypatch, *release(tmp_path, "b", **(options | mutation)))()
    assert previous.boundary.projection_layout != changed.boundary.projection_layout
    assert previous.boundary.digest != changed.boundary.digest


def test_live_egress_mode_and_allowlist_change_key(monkeypatch):
    def verify(mode):
        return boundary_for_launch(profile_for("gemini"), variant=None, projection=None, egress_mode=mode)

    private = verify("private-proxy")
    assert verify("authenticated-proxy").boundary.digest != private.boundary.digest
    monkeypatch.setattr(seat_egress_proxy, "allowlist_ref", lambda _: SimpleNamespace(content_digest="allow-b"))
    assert verify("private-proxy").boundary.digest != private.boundary.digest


def test_v2_pass_is_a_miss_and_legacy_bytes_are_preserved(tmp_path, monkeypatch):
    old = verifier(monkeypatch, *release(tmp_path, "old"))()
    new = verifier(monkeypatch, *release(tmp_path, "new"))
    legacy = seat_jail_qualification._record_pass(dict(
        result="pass", profile_digest=old.boundary.profile_digest,
        host_identity=old.boundary.host_identity, falsifier_layout=old.legacy_layout,
    ), old.legacy_key())
    raw = legacy.read_bytes()
    source = legacy.parent / json.loads(raw)["evidence"]
    source_bytes = source.read_bytes()
    assert seat_jail.execfind_pass_recorded(old.legacy_key())
    calls = []

    def qualify(binding):
        calls.append(binding)
        return binding, {"result": "pass"}

    record, binding = ensure_boundary_pass(new, qualify=qualify)
    assert calls == [binding]
    assert ensure_boundary_pass(new, qualify=qualify) == (record, binding)
    assert calls == [binding]
    assert legacy.read_bytes() == raw
    assert source.read_bytes() == source_bytes


def test_launch_revalidation_rejects_a_changed_exact_binding(tmp_path, monkeypatch):
    original = verifier(monkeypatch, *release(tmp_path, "a"))
    qualified = ensure_boundary_pass(original, qualify=lambda live: (live, {"result": "pass"}))
    assert require_launch_binding(qualified, original) == qualified[0]
    changed = verifier(monkeypatch, *release(tmp_path, "b", companion=b"updated companion"))
    assert changed().boundary == qualified[1].boundary
    with pytest.raises(QualificationError, match="binding changed"):
        require_launch_binding(qualified, changed)


def test_first_pass_creates_missing_state_ancestors(monkeypatch, tmp_path):
    monkeypatch.setattr(seat_jail, "state_home", lambda: tmp_path / "nested/state")
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    record, binding = ensure_boundary_pass(verify, qualify=lambda live: (live, {"result": "pass"}))
    assert read_pass(binding) == record


def test_standalone_codex_update_reuses_boundary(tmp_path):
    from test_seat_codex_runtime_1952 import _make_target

    a = _make_target(tmp_path / "version-a")
    b = _make_target(tmp_path / "version-b")
    (b / CODEX_RUNTIME_FILES[0]).write_bytes(b"\x7fELF-new-vendor-binary")
    (b / CODEX_RUNTIME_FILES[1]).write_bytes(b"\x7fELF-new-vendor-companion")
    with open_runtime(a / CODEX_RUNTIME_FILES[0]) as first, open_runtime(b / CODEX_RUNTIME_FILES[0]) as second:
        before = boundary_for_launch(profile_for("codex"), variant=None, projection=first)
        after = boundary_for_launch(profile_for("codex"), variant=None, projection=second)
        original, _ = ensure_boundary_pass(
            lambda: boundary_for_launch(profile_for("codex"), variant=None, projection=first),
            qualify=lambda live: (live, {"result": "pass"}),
        )
        reused, _ = ensure_boundary_pass(
            lambda: boundary_for_launch(profile_for("codex"), variant=None, projection=second),
            qualify=lambda _: pytest.fail("probe"),
        )
    assert reused == original
    assert before.projection_digest != after.projection_digest
    assert before.boundary == after.boundary


def test_network_probe_source_changes_boundary(monkeypatch):
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    getsource = inspect.getsource

    def updated_source(value):
        source = getsource(value)
        return source + "\n# network implementation changed\n" if value is seat_isolation_probe else source

    before = verify()
    monkeypatch.setattr(inspect, "getsource", updated_source)
    assert verify().boundary.digest != before.boundary.digest


def test_missing_probe_source_refuses_before_lookup(monkeypatch):
    from phase_loop_runtime import seat_isolation_boundary, seat_isolation_pass

    def unavailable(_obj):
        raise OSError("compiled-only installation")

    monkeypatch.setattr(seat_isolation_boundary.inspect, "getsource", unavailable)
    monkeypatch.setattr(seat_isolation_pass, "read_pass", lambda _: pytest.fail("pass lookup"))
    with pytest.raises(ExecutableDependencyError, match="boundary_probe_source_unavailable"):
        ensure_boundary_pass(
            lambda: boundary_for_launch(profile_for("claude"), variant="tui", projection=None),
            qualify=lambda _: pytest.fail("probe"),
        )


def test_failed_or_mismatched_driver_never_commits():
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    with pytest.raises(QualificationError):
        ensure_boundary_pass(verify, qualify=lambda live: (live, {"result": "fail"}))
    with pytest.raises(QualificationError):
        ensure_boundary_pass(verify, qualify=lambda live: (
            replace(live, projection_digest="other"), {"result": "pass"},
        ))
    assert read_pass(verify()) is None



def test_computed_seccomp_digest_changes_boundary(monkeypatch):
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    original = verify()
    monkeypatch.setattr(seat_jail, "production_filter_digest", lambda _: "f" * 64)
    live = verify()
    assert live.boundary.profile_digest != original.boundary.profile_digest
    assert live.boundary.digest != original.boundary.digest


def test_driver_checks_the_jail_it_exercised(monkeypatch):
    from phase_loop_runtime import panel_invoker

    expected = boundary_for_launch(profile_for("claude"), variant="tui", projection=None)
    jail = SimpleNamespace(
        leg="claude", dependency_projection_digest="", standalone_runtime_projection_digest="",
    )
    monkeypatch.setattr(panel_invoker, "_require_canonical_jail", lambda _: None)
    monkeypatch.setattr(seat_jail, "actual_profile_digest", lambda _: expected.boundary.profile_digest)

    def run_boundary_checks(leg, verify_jail):
        assert leg == "claude"
        verify_jail(jail)
        return {"result": "pass"}

    monkeypatch.setattr(seat_isolation_probe, "_run_boundary_checks", run_boundary_checks)
    # Only the driver implementation is substituted. The live boundary retains
    # the original probe contract throughout this measurement.
    from phase_loop_runtime import seat_isolation_boundary

    monkeypatch.setattr(seat_isolation_boundary, "probe_contract_identity", lambda: expected.boundary.probe_contract)
    assert seat_isolation_probe.qualify_boundary(expected) == (expected, {"result": "pass"})
    jail.dependency_projection_digest = "unexpected"
    with pytest.raises(QualificationError, match="probe binding changed"):
        seat_isolation_probe.qualify_boundary(expected)


def test_owned_entry_points_share_boundary_across_release_and_probe_changes(tmp_path, monkeypatch):
    from phase_loop_runtime import panel_invoker, seat_profiles, seat_window
    from phase_loop_runtime.seat_route_contract import RoutePolicy, RouteRequest

    first = release(tmp_path, "first")
    second = release(tmp_path, "second")
    profile = replace(profile_for("codex"), credential_present=lambda: True, preconditions=())
    monkeypatch.setitem(seat_profiles._REGISTRY, "codex", profile)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: None)
    monkeypatch.setattr(panel_invoker, "_require_canonical_jail", lambda _: None)
    monkeypatch.setattr(panel_invoker, "_compose_launch_prefix", lambda *_: ["fixture-owner"])
    monkeypatch.setattr(panel_invoker, "_compose_seat_jail_prefix", lambda *_: ["fixture-probe"])
    monkeypatch.setattr(panel_invoker, "_require_jailed_seat_identity", lambda *_: None)
    monkeypatch.setattr(panel_invoker, "_require_launch_proof", lambda _: None)
    spawned = object()
    monkeypatch.setattr(seat_resource_caps, "capped_popen", lambda *_a, **_k: spawned)
    calls = []

    def qualify(live, *, projection):
        assert projection.projection_digest == live.projection_digest
        calls.append(live)
        return live, {"result": "pass"}

    monkeypatch.setattr(seat_isolation_probe, "qualify_boundary", qualify)

    def route():
        return seat_route.resolve(
            RouteRequest("codex", "codex", "standard", "review", True, {}),
            policy=RoutePolicy("seat_route_policy.v1", frozenset(), {}),
            remote=seat_route.INACTIVE_REMOTE_RUNG, native=seat_route.NO_NATIVE_FILL,
            capacity=SimpleNamespace(try_lease=lambda: object()),
        )

    def launch():
        def check(_verify, projection):
            jail = seat_jail.SeatJail(
                leg="codex", process_owner=(), path_map={}, env={}, pass_fds=(),
                seccomp_fd=-1, profile_id="fixture", profile_digest="fixture", filter_digest="",
                dependency=projection, isolation_allowlist_digest="allow-a",
                isolation_egress_mode="private-proxy",
                dependency_projection_digest=projection.projection_digest,
            )
            assert panel_invoker.launch_provider(
                ["/seat/bin/codex", "exec"], process_owner=jail, probe_owner=replace(jail),
            ) is spawned

        seat_route._projection_for_launch(profile, {}, boundary_variant=None, consume=check)

    verifier(monkeypatch, *first)
    first_route = route()
    assert first_route.mode == "jailed", first_route.steps
    data = SimpleNamespace(leg="codex")
    record = {"qualification_keys": seat_window._launch_key(data)}
    assert len(calls) == 1

    verifier(monkeypatch, *second)
    second_route = route()
    assert second_route.mode == "jailed", second_route.steps
    launch()
    assert first_route.qualification_key.projection_digest != second_route.qualification_key.projection_digest
    assert seat_window._key_current(record, data)
    assert len(calls) == 1

    monkeypatch.setattr(seat_jail_qualification, "_PROBE_SOURCE",
                        seat_jail_qualification._PROBE_SOURCE + "\n# updated probe\n")
    with ThreadPoolExecutor(max_workers=2) as pool:
        routed, launched = pool.submit(route), pool.submit(launch)
        assert routed.result().mode == "jailed"
        launched.result()
    assert len(calls) == 2
    assert not seat_window._key_current(record, data)


def test_boundary_lock_timeout_and_transient_backoff(monkeypatch):
    from phase_loop_runtime import seat_isolation_pass, seat_jail_autoqualify

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    live = verify()
    store = seat_isolation_pass._store()
    store.mkdir(mode=0o700, parents=True)
    lock = seat_jail_autoqualify._acquire_lock(0, path=store / f"{live.boundary.digest}.lock")
    try:
        with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match="timeout"):
            ensure_boundary_pass(verify, qualify=lambda _: pytest.fail("probe"), lock_wait_s=0)
    finally:
        os.close(lock)

    now = seat_jail_autoqualify.time.time()
    monkeypatch.setattr(seat_jail_autoqualify.time, "time", lambda: now)

    def timeout(_):
        raise TimeoutError("probe timed out")

    for probe in (timeout, lambda _: pytest.fail("probe during backoff")):
        with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match="retry_exhausted"):
            ensure_boundary_pass(verify, qualify=probe)
        assert read_pass(live) is None

    now += 301
    ensure_boundary_pass(verify, qualify=lambda binding: (binding, {"result": "pass"}))
    assert read_pass(live) is not None


def test_empty_standalone_runtime_is_typed_projection_refusal(tmp_path):
    from test_seat_codex_runtime_1952 import _make_target

    target = _make_target(tmp_path)
    with open_runtime(target / CODEX_RUNTIME_FILES[0]) as admitted:
        admitted.runtime = replace(admitted.runtime, files=())
        with pytest.raises(ExecutableDependencyError, match="boundary_projection_invalid"):
            boundary_for_launch(profile_for("codex"), variant=None, projection=admitted)


def test_doctor_reads_boundary_without_qualification(tmp_path, monkeypatch):
    from phase_loop_runtime import seat_admission, seat_profiles

    profile = replace(profile_for("codex"), credential_present=lambda: True, preconditions=())
    monkeypatch.setitem(seat_profiles._REGISTRY, "codex", profile)
    monkeypatch.setitem(seat_admission._GATES, "codex", [])
    def inventory_only(*, host_capable):
        assert host_capable is seat_jail._host_inventory_capable
        return None

    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", inventory_only)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: pytest.fail("unshare"))
    monkeypatch.setattr(seat_resource_caps, "readiness_code", lambda: pytest.fail("systemd-run"))
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: pytest.fail("write-side egress check"))
    verify = verifier(monkeypatch, *release(tmp_path, "doctor"))
    assert seat_admission.verdict("codex", {}).reason == "launch_measurement"
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: True)
    monkeypatch.setattr(seat_resource_caps, "readiness_code", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: None)
    assert read_pass(verify()) is None
    ensure_boundary_pass(verify, qualify=lambda live: (live, {"result": "pass"}))
    assert seat_admission.verdict("codex", {}, execute=True).status == "admits"


def test_concurrent_callers_wait_for_slow_probe(monkeypatch):
    import threading
    import time
    from phase_loop_runtime import seat_isolation_pass

    assert seat_isolation_pass.PROBE_DEADLINE_S >= 240 + 120 + 90 + 30
    started = threading.Event()
    waiting = threading.Event()
    acquire = seat_isolation_pass.seat_jail_autoqualify._acquire_lock

    def lock(wait_s, **kwargs):
        if started.is_set():
            waiting.set()
        return acquire(wait_s, **kwargs)

    monkeypatch.setattr(seat_isolation_pass.seat_jail_autoqualify, "_acquire_lock", lock)

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    def slow_probe(live):
        started.set()
        assert waiting.wait(2)
        time.sleep(0.1)
        return live, {"result": "pass"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ensure_boundary_pass, verify, qualify=slow_probe)
        assert started.wait(2)
        second = pool.submit(ensure_boundary_pass, verify, qualify=lambda _: pytest.fail("duplicate probe"))
        assert first.result(timeout=4) == second.result(timeout=4)


@pytest.mark.parametrize("missing", ["isolation_allowlist_digest", "isolation_egress_mode"])
def test_proxy_profile_requires_recorded_egress(missing):
    from phase_loop_runtime import panel_invoker

    jail = SimpleNamespace(leg="gemini", isolation_allowlist_digest="allow-a",
                           isolation_egress_mode="private-proxy")
    setattr(jail, missing, None)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="identity"):
        panel_invoker._jail_boundary(jail)


def test_force_retries_a_deterministic_refusal():
    from phase_loop_runtime.seat_isolation_pass import BoundaryUnavailable

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    with pytest.raises(BoundaryUnavailable, match="falsifiers_failed"):
        ensure_boundary_pass(verify, qualify=lambda live: (live, {"result": "fail"}))
    with pytest.raises(BoundaryUnavailable, match="falsifiers_failed"):
        ensure_boundary_pass(verify, qualify=lambda _: pytest.fail("cached refusal ignored"))
    assert ensure_boundary_pass(
        verify, qualify=lambda live: (live, {"result": "pass"}), force=True,
    )[0]["result"] == "pass"


def test_grok_measurement_l8_reads_the_held_boundary(monkeypatch):
    from phase_loop_runtime import grok_jail_surface, seat_profiles

    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: None)
    profile = replace(profile_for("grok"), credential_present=lambda: True)
    monkeypatch.setitem(seat_profiles._REGISTRY, "grok", profile)
    monkeypatch.setattr(grok_jail_surface._profile, "GROK_PROFILE", profile)
    monkeypatch.setattr(seat_jail, "pass_record_verdict", lambda *_: pytest.fail("legacy v2 lookup"))
    jail = SimpleNamespace(
        leg="grok", isolation_allowlist_digest="allow-a", isolation_egress_mode="private-proxy",
        dependency=None, standalone_runtime=None, isolation_variant=None,
        dependency_projection_digest="", standalone_runtime_projection_digest="",
    )

    def verify():
        return boundary_for_launch(profile, variant=None, projection=None)

    with pytest.raises(grok_jail_surface.JailRefused, match="L8"):
        grok_jail_surface._route_steps_except_l6(jail)
    ensure_boundary_pass(verify, qualify=lambda live: (live, {"result": "pass"}))
    grok_jail_surface._route_steps_except_l6(jail)


def test_board_refuses_after_lock_wait_leaves_too_little_time(tmp_path, monkeypatch):
    import time
    from phase_loop_runtime import panel_invoker, seat_isolation_pass, seat_profiles

    profile = replace(profile_for("codex"), credential_present=lambda: True, preconditions=())
    monkeypatch.setitem(seat_profiles._REGISTRY, "codex", profile)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: None)
    verifier(monkeypatch, *release(tmp_path, "board"))
    monkeypatch.setattr(seat_isolation_probe, "qualify_boundary",
                        lambda *_a, **_k: pytest.fail("started a probe without its budget"))
    clock = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: clock)
    acquire = seat_isolation_pass.seat_jail_autoqualify._acquire_lock

    def wait_then_acquire(wait_s, *, path):
        nonlocal clock
        assert wait_s <= seat_isolation_pass.PROBE_DEADLINE_S
        clock += 2
        return acquire(wait_s, path=path)

    monkeypatch.setattr(seat_isolation_pass.seat_jail_autoqualify, "_acquire_lock", wait_then_acquire)
    authorization = SimpleNamespace(staged_tree_sha256="a" * 64)
    board = SimpleNamespace(seats=[SimpleNamespace(harness="codex", seat_key="codex:board", model="m")])
    budget = int(seat_isolation_pass.PROBE_DEADLINE_S) + 1
    try:
        (mode,) = panel_invoker._seat_launch_modes(
            board, mode="review", review_authorization=authorization, base_env={},
            timeouts_by_leg={"codex": budget},
        )
        assert mode.code == "seat_jail_qualification_deadline_insufficient"
        assert "phase-loop seat-sandbox qualify" in mode.fix
        assert clock < 100 + budget
    finally:
        panel_invoker._release_cached_routes(authorization)


def test_offline_doctor_keeps_static_host_and_profile_refusals(monkeypatch):
    from phase_loop_runtime import seat_admission, seat_profiles
    from phase_loop_runtime.seat_route_contract import Precondition

    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: pytest.fail("unshare"))
    monkeypatch.setattr(seat_jail, "BWRAP", "/fixture/nonexistent/bwrap")
    assert seat_admission.verdict("codex", {}).code == "seat_sandbox_unavailable_host"

    def static_only(*, host_capable):
        assert host_capable is seat_jail._host_inventory_capable

    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", static_only)
    profile = replace(profile_for("codex"), credential_present=lambda: True, preconditions=(
        Precondition("active", lambda: pytest.fail("active probe"), requires_execution=True),
        Precondition("static", lambda: "codex_seat_api_key_refused"),
    ))
    monkeypatch.setitem(seat_profiles._REGISTRY, "codex", profile)
    assert seat_admission.verdict("codex", {}).code == "codex_seat_api_key_refused"

    precondition = Precondition(
        "resource_caps", lambda: pytest.fail("active probe"), requires_execution=True,
        inventory_check=lambda: "seat_resource_caps_unavailable",
    )
    monkeypatch.setitem(seat_profiles._REGISTRY, "codex", replace(profile, preconditions=(precondition,)))
    assert seat_admission.verdict("codex", {}).code == "seat_resource_caps_unavailable"


def test_consecutive_crashes_get_a_longer_backoff(monkeypatch):
    from phase_loop_runtime import seat_isolation_pass, seat_jail_autoqualify

    clock = 1000
    monkeypatch.setattr(seat_jail_autoqualify.time, "time", lambda: clock)
    monkeypatch.setenv(seat_jail_autoqualify.RETRY_ENV, "10")

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    def crash(_):
        raise OSError("fixture crash")

    for reason in ("error", "error", "retry_exhausted"):
        with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match=reason):
            ensure_boundary_pass(verify, qualify=crash)
        clock += 11
    with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match="retry_exhausted"):
        ensure_boundary_pass(verify, qualify=lambda _: pytest.fail("long backoff ignored"))
    assert ensure_boundary_pass(
        verify, qualify=lambda live: (live, {"result": "pass"}), force=True,
    )[0]["result"] == "pass"


@pytest.mark.parametrize("warm_with_cli", [False, True])
def test_warm_jail_launches_after_qualification_deadline(monkeypatch, capsys, warm_with_cli):
    import time

    from phase_loop_runtime import panel_invoker, seat_egress_proxy, seat_profiles
    from test_seat_route import Capacity, Native, Remote, policy, request

    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: None)
    profile = replace(
        profile_for("claude"), credential_present=lambda: True,
        variant=lambda env: ("tui", None),
    )
    monkeypatch.setitem(seat_profiles._REGISTRY, "claude", profile)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(
        seat_subject, "resolve_seat_subject",
        lambda leg, env: seat_subject.SeatSubject(leg, "standalone", None, None, None),
    )
    live = boundary_for_launch(profile, variant="tui", projection=None)
    if warm_with_cli:
        from phase_loop_runtime import seat_qualification_entry

        probes = []

        def qualify(binding, *, projection):
            assert projection is None
            probes.append(binding)
            return binding, {"result": "pass"}

        monkeypatch.setattr(seat_isolation_probe, "qualify_boundary", qualify)
        assert seat_qualification_entry.main(["--leg", "claude"]) == 0
        assert probes == [live]
        assert json.loads(capsys.readouterr().out)["boundary_digest"] == live.boundary.digest
    else:
        ensure_boundary_pass(lambda: live, qualify=lambda binding: (binding, {"result": "pass"}))
    monkeypatch.setattr(seat_isolation_probe, "qualify_boundary",
                        lambda *_a, **_k: pytest.fail("warm launch started a probe"))
    decision = seat_route.resolve(
        request("claude", qualification_deadline_at=time.monotonic() - 1),
        policy=policy(),
        capacity=Capacity(), native=Native(), remote=Remote(),
    )
    assert decision.mode == "jailed" and decision.boundary_digest == live.boundary.digest
    monkeypatch.setattr(panel_invoker, "_require_canonical_jail", lambda _: None)
    monkeypatch.setattr(panel_invoker, "_compose_launch_prefix", lambda *_: ["fixture-owner"])
    monkeypatch.setattr(panel_invoker, "_compose_seat_jail_prefix", lambda *_: ["fixture-probe"])
    monkeypatch.setattr(panel_invoker, "_require_jailed_seat_identity", lambda *_: None)
    monkeypatch.setattr(panel_invoker, "_require_launch_proof", lambda _: None)
    proc = object()
    monkeypatch.setattr(seat_resource_caps, "capped_popen", lambda *_a, **_k: proc)
    jail = seat_jail.SeatJail(
        leg="claude", process_owner=(), path_map={}, env={}, pass_fds=(),
        seccomp_fd=-1, profile_id="fixture", profile_digest="fixture", filter_digest="",
        isolation_variant="tui", isolation_deadline_at=time.monotonic() - 1,
        isolation_allowlist_digest=live.boundary.allowlist_digest,
        isolation_egress_mode="private-proxy",
    )
    assert panel_invoker.launch_provider(
        ["/seat/bin/claude"], process_owner=jail, probe_owner=replace(jail),
        qualification_deadline_at=time.monotonic() - 1,
    ) is proc

    cancel = Event()
    cancel.set()
    token = panel_invoker._BOARD_CANCEL.set(cancel)
    try:
        monkeypatch.setattr(seat_resource_caps, "capped_popen",
                            lambda *_a, **_k: pytest.fail("cancelled jail spawned"))
        with pytest.raises(panel_invoker._ReviewOperationCancelled, match="^review_operation_cancelled$"):
            panel_invoker.launch_provider(
                ["/seat/bin/claude"], process_owner=jail, probe_owner=replace(jail),
            )
    finally:
        panel_invoker._BOARD_CANCEL.reset(token)


def test_success_resets_failure_count_even_if_unlink_fails(monkeypatch):
    from pathlib import Path
    from phase_loop_runtime import seat_isolation_pass, seat_jail_autoqualify

    clock = 1000
    monkeypatch.setattr(seat_jail_autoqualify.time, "time", lambda: clock)
    monkeypatch.setenv(seat_jail_autoqualify.RETRY_ENV, "10")

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    def crash(_):
        raise OSError("fixture crash")

    live = verify()
    store = seat_isolation_pass._store()
    failure = store / f"{live.boundary.digest}.failure.json"
    for _ in range(2):
        with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match="error"):
            ensure_boundary_pass(verify, qualify=crash)
        clock += 11

    unlink = Path.unlink

    def cannot_remove_failure(path, *args, **kwargs):
        if path == failure:
            raise PermissionError("fixture retains old failure")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", cannot_remove_failure)
    ensure_boundary_pass(verify, qualify=lambda binding: (binding, {"result": "pass"}))
    assert failure.exists()
    (store / f"{live.boundary.digest}.json").unlink()
    clock += 11
    with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match="error"):
        ensure_boundary_pass(verify, qualify=crash)
    assert json.loads(failure.read_text())["transient_failures"] == 1


def test_unrelated_review_stage_source_keeps_boundary_key(monkeypatch):
    from phase_loop_runtime import review_stage

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    getsource = inspect.getsource

    def edited(value):
        source = getsource(value)
        if value is review_stage or value is review_stage.review_tree_manifest_sha256:
            return source + "\n# unrelated manifest edit\n"
        return source

    before = verify()
    monkeypatch.setattr(inspect, "getsource", edited)
    assert verify().boundary.digest == before.boundary.digest


@pytest.mark.parametrize("name", ["stage_review_tree", "_overlay_working_tree", "_trusted_helper_path"])
def test_review_stage_runner_or_transitive_helper_changes_boundary_key(monkeypatch, name):
    from phase_loop_runtime import review_stage

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    getsource = inspect.getsource
    changed = getattr(review_stage, name)

    def edited(value):
        source = getsource(value)
        return source + "\n# staging behavior changed\n" if value is changed else source

    before = verify()
    monkeypatch.setattr(inspect, "getsource", edited)
    assert verify().boundary.digest != before.boundary.digest


@pytest.mark.parametrize(("original", "replacement"), [
    ('_HOST_HELPER_PATH = os.environ.get("PATH", os.defpath)', '_HOST_HELPER_PATH = "/usr/bin"'),
    ("import subprocess\n", "from fixture import subprocess\n"),
])
def test_review_stage_module_binding_source_changes_boundary_key(monkeypatch, original, replacement):
    from phase_loop_runtime import review_stage

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    getsource = inspect.getsource

    def edited(value):
        source = getsource(value)
        if value is review_stage:
            assert original in source
            return source.replace(original, replacement, 1)
        return source

    before = verify()
    monkeypatch.setattr(inspect, "getsource", edited)
    assert verify().boundary.digest != before.boundary.digest


@pytest.mark.parametrize("name", ["stage_review_tree", "_falsifier_interpreter_scope"])
def test_missing_review_stage_entry_point_refuses_before_pass_lookup(monkeypatch, name):
    from phase_loop_runtime import review_stage, seat_isolation_pass

    monkeypatch.delattr(review_stage, name)
    monkeypatch.setattr(seat_isolation_pass, "read_pass", lambda _: pytest.fail("pass lookup"))
    with pytest.raises(ExecutableDependencyError, match="boundary_probe_source_unavailable"):
        ensure_boundary_pass(
            lambda: boundary_for_launch(profile_for("claude"), variant="tui", projection=None),
            qualify=lambda _: pytest.fail("probe"),
        )


def test_jail_build_refuses_missing_proxy_digest_and_closes_inputs(monkeypatch, tmp_path):
    from phase_loop_runtime import panel_invoker

    descriptors = []

    def build(*_args, bundle_memfd, instructions_memfd, **_kwargs):
        descriptors.extend((bundle_memfd, instructions_memfd))
        return seat_jail.SeatJail(
            leg="gemini", process_owner=(), path_map={}, env={}, pass_fds=tuple(descriptors),
            seccomp_fd=-1, profile_id="fixture", profile_digest="fixture", filter_digest="",
        )

    monkeypatch.setattr(seat_jail, "build_seat_jail", build)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="identity"):
        panel_invoker._build_jail_with_owned_inputs(
            "gemini", tmp_path, "/usr/bin/true", artifact=b"", instructions=b"",
            isolation_proxy=SimpleNamespace(private_proxy_token=b"fixture"),
        )
    assert len(descriptors) == 2
    for fd in descriptors:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_sentinel_pid_is_unique_to_the_current_qualification(tmp_path, monkeypatch):
    from phase_loop_runtime import seat_isolation_pass, seat_jail_autoqualify

    first = "tests/test_jail_sentinel_first.py::test_hold"
    second = "tests/test_jail_sentinel_second.py::test_hold"

    def register(pid, node, *, wrapper=False):
        entry = tmp_path / str(pid)
        entry.mkdir()
        argv = ["/usr/bin/python3", "-s", "-S", "-c", "wrapper source", node, "runner token"]
        if wrapper:
            argv[:0] = ["/usr/bin/bwrap", "--new-session"]
        (entry / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in argv) + b"\0")

    register(101, first)
    register(102, second, wrapper=True)
    register(103, second)
    assert seat_isolation_probe._sentinel_pid(second, tmp_path) == 103
    assert seat_isolation_probe._sentinel_pid(first, tmp_path) == 101
    register(104, second)
    with pytest.raises(TimeoutError, match="ambiguous"):
        seat_isolation_probe._sentinel_pid(second, tmp_path)

    clock = 1000
    monkeypatch.setattr(seat_jail_autoqualify.time, "time", lambda: clock)
    monkeypatch.setenv(seat_jail_autoqualify.RETRY_ENV, "10")

    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    def qualify(live):
        seat_isolation_probe._sentinel_pid(second, tmp_path)
        return live, {"result": "pass"}

    with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match="retry_exhausted"):
        ensure_boundary_pass(verify, qualify=qualify)
    assert read_pass(verify()) is None
    assert seat_isolation_pass.cached_boundary_failure(verify()) == "retry_exhausted"
    (tmp_path / "104" / "cmdline").unlink()
    with pytest.raises(seat_isolation_pass.BoundaryUnavailable, match="retry_exhausted"):
        ensure_boundary_pass(verify, qualify=lambda _: pytest.fail("probe during backoff"))
    clock += 11
    assert ensure_boundary_pass(verify, qualify=qualify)[0]["result"] == "pass"
    assert seat_isolation_pass.cached_boundary_failure(verify()) is None


@pytest.mark.parametrize("role_name", ["REVIEW", "PROVIDER_ADMIN", "MEASUREMENT", "REGISTERED_JAIL"])
def test_launch_preflight_returns_typed_outcomes(role_name):
    from threading import Event
    from phase_loop_runtime import sandbox_egress, seat_preflight

    role = seat_preflight.LaunchPreflightRole[role_name]
    status = seat_preflight.LaunchPreflightStatus
    preflight = seat_preflight.LaunchPreflight(role)
    assert preflight.run(lambda: None) == seat_preflight.LaunchPreflightResult(role, status.READY)

    refusal = sandbox_egress.SeatIdentityUnverified("seat_identity_unverified")

    def unavailable():
        raise refusal

    result = preflight.run(unavailable)
    assert result.status is status.UNAVAILABLE
    assert result.refusal is refusal

    def unexpected():
        pytest.fail("an interrupted preflight entered the check")

    assert seat_preflight.LaunchPreflight(role, deadline_at=0).run(unexpected).status is status.TIMED_OUT
    cancel = Event()
    preflight = seat_preflight.LaunchPreflight(role, cancel=cancel)
    assert preflight.run(cancel.set).status is status.CANCELLED
    assert preflight.run(unexpected).status is status.CANCELLED


@pytest.fixture
def owned_preflight_route(monkeypatch, tmp_path):
    from phase_loop_runtime import panel_invoker as panel

    monkeypatch.setattr(panel, "_filtered_holder_namespace", lambda: "fixture-network")
    monkeypatch.setattr(panel, "_seat_owner", lambda *_a, **_kw: ("fixture-owner",))
    monkeypatch.setattr(panel, "_compose_launch_prefix", lambda _cwd, owner, *_a: list(owner))
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_kw: pytest.fail("unexpected provider spawn"))
    profile = panel.SeatProfile(env={})
    return panel, profile, tmp_path / "fixture-provider"


def test_owned_review_expired_deadline_refuses_before_probe(monkeypatch, owned_preflight_route):
    panel, profile, provider = owned_preflight_route
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("expired preflight probed"))
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="^seat_owner_unavailable$"):
        panel.launch_owned(
            [str(provider)], role=panel.SeatLaunchRole.PROVIDER_REVIEW, profile=profile,
            qualification_deadline_at=time.monotonic() - 1,
        )


def test_owned_review_preset_cancel_refuses_before_probe(monkeypatch, owned_preflight_route):
    panel, profile, provider = owned_preflight_route
    cancel = Event()
    cancel.set()
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("cancelled preflight probed"))
    with pytest.raises(panel._ReviewOperationCancelled, match="^review_operation_cancelled$"):
        panel.launch_owned(
            [str(provider)], role=panel.SeatLaunchRole.PROVIDER_REVIEW, profile=profile,
            preflight_cancel=cancel,
        )


@pytest.mark.parametrize("probe_times_out", [True, False])
def test_owned_review_bounds_probe_and_preserves_typed_refusal(
    monkeypatch, owned_preflight_route, probe_times_out,
):
    panel, profile, provider = owned_preflight_route
    deadline = time.monotonic() + 10

    def probe(argv, *, timeout, **_kwargs):
        assert argv[:2] == ["fixture-owner", "/bin/sh"]
        assert 0 < timeout <= 10
        if probe_times_out:
            raise subprocess.TimeoutExpired(argv, timeout)
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(panel, "_run_identity_probe", probe)
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="^seat_owner_unavailable$") as refusal:
        panel.launch_owned(
            [str(provider)], role=panel.SeatLaunchRole.PROVIDER_REVIEW, profile=profile,
            qualification_deadline_at=deadline,
        )
    if probe_times_out:
        assert isinstance(refusal.value.__cause__, subprocess.TimeoutExpired)


def test_admin_command_timeout_and_board_cancel_are_separate_from_preflight(
    monkeypatch, owned_preflight_route,
):
    panel, profile, provider = owned_preflight_route
    cancel = Event()
    cancel.set()
    command = [str(provider), "--version"]
    monkeypatch.setattr(panel, "_seat_command_profile", lambda *_a, **_kw: nullcontext((command, profile)))
    probe = MagicMock(return_value=SimpleNamespace(
        stdout="\n".join(panel._expected_seat_identity(["fixture-owner"])),
    ))
    monkeypatch.setattr(subprocess, "run", probe)
    process = MagicMock(returncode=0)
    process.communicate.return_value = ("fixture", "")
    spawn = MagicMock(return_value=nullcontext(process))
    monkeypatch.setattr(subprocess, "Popen", spawn)

    token = panel._BOARD_CANCEL.set(cancel)
    try:
        assert panel.run_provider(command, timeout=10).stdout == "fixture"
        assert probe.call_args.kwargs["timeout"] == 30
        process.communicate.assert_called_once_with(None, timeout=10)
        with pytest.raises(panel._ReviewOperationCancelled, match="^review_operation_cancelled$"):
            panel.launch_owned(
                command, role=panel.SeatLaunchRole.PROVIDER_ADMIN, profile=profile,
                preflight_cancel=cancel,
            )
    finally:
        panel._BOARD_CANCEL.reset(token)
    assert probe.call_count == spawn.call_count == 1
