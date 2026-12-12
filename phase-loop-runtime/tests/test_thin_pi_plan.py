"""Scripted, standalone Pi planning through the packaged runner.

From a candidate environment where `phase-loop` is on PATH:

    fixture=/absolute/path/to/phase-loop-runtime/tests/test_thin_pi_plan.py
    entry=$(readlink -f "$(command -v phase-loop)")
    work=$(mktemp -d)
    (cd "$work" && env -u PYTHONPATH timeout 90 "$(dirname "$entry")/python" -IB \
      -c 'import runpy, sys; runpy.run_path(sys.argv[1], run_name="__main__")' "$fixture")
    rmdir "$work"

The script creates a temporary Git repository, approves its exact tracked inputs,
and invokes the real runner with scripted preflight, gateway and relay replies.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import threading
import time

import pytest
from dataclasses import replace
from unittest.mock import patch

from phase_loop_runtime import events, panel_invoker, runner, thin_openshell_runner as thin
from phase_loop_runtime.discovery import select_roadmap
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import AuthPreflightResult
from phase_loop_runtime.observability import stop_file
from phase_loop_runtime.plan_manifest import DotfilesPlanEntry, DotfilesPlanRef, append_entry


ALIAS = "OFFLINE"
ROADMAP = "specs/phase-plans-v1.md"
PLAN = "plans/phase-plan-v1-OFFLINE.md"
VERSION = "1.10.0"
SKILLS = ("phase-loop-supervisor", "phase-loop-closeout")
LABEL = "phase-loop-plan-run"


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], env=thin.host_git_env(offline=True),
    ).decode().strip()


def commit(repo):
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false", "-c", "maintenance.auto=false", "commit", "-qm", "fixture")


def plan_bytes(roadmap):
    return f"""---
phase_loop_plan_version: 1
phase: {ALIAS}
roadmap: {ROADMAP}
roadmap_sha256: {hashlib.sha256(roadmap.read_bytes()).hexdigest()}
---
# {ALIAS}: Scripted planning

## Context
A synthetic plan.

## Interface Freeze Gates
None.

## Lane Index & Dependencies
SL-1 — Documentation sweep
  Depends on: (none)
  Parallel-safe: no

## Lanes
### SL-1 — Documentation sweep
- Owned files: `README.md`

## Execution Notes
Manual closeout.

## Acceptance Criteria
- [ ] AC-1 — proven by `test_real_runner_persists_planned_acceptance`; falsified by a path-entered
  mutation that allows an invalid `{PLAN}` to reach publication.

## Verification
Inspect the plan.

## Spec Closeout Plan
- contract: `spec_delta_closeout.v1`
- decision: `no_spec_delta`
- target surfaces: none
- evidence paths: none
- metadata_only: true
""".encode()


class ScriptedPeer:
    """Scripted OpenShell and node children at the process boundary."""

    def __init__(self, root, repo, roadmap, cancel, scenario):
        self.root, self.repo, self.roadmap, self.cancel, self.scenario = root, repo, roadmap, cancel, scenario
        self.calls = []
        self.spawn = []
        self.jobs = {}
        self.relay_running = False
        self.upload = {}
        self.preflights = 0
        self.expiry = None
        self.on_transfer = None
        self.foreign = {"name": "pl-pi-1000000000000", "workspace": "default", "phase": "Stopped",
                        "labels": {"phase-loop-runner": "foreign", "expires": "1"}}
        self.jobs[self.foreign["name"]] = self.foreign

    def preflight(self, spec, *, check_cancel):
        check_cancel()
        self.preflights += 1
        assert spec.executor == "pi"
        return AuthPreflightResult(ok=self.scenario != "preflight", metadata={"scripted": True})

    def cli(self, gateway, *args, timeout, cancelled=None):
        assert gateway.profile == "scripted-mtls"
        assert timeout > 0
        if cancelled and cancelled():
            raise thin._Cancelled
        self.spawn.append("openshell")
        self.calls.append(args)
        op = args[0]
        if op == "version":
            return self.reply(b"openshell 0.1.12")
        if op == "list":
            if self.scenario == "slot":
                assert len(self.jobs) == gateway.max_sandboxes
                if sum(call[0] == "list" for call in self.calls) == 2:
                    self.cancel.set()
            return self.reply({"sandboxes": list(self.jobs.values()), "next_page_token": ""})
        if op == "create":
            name = args[args.index("--name") + 1]
            labels = dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "--label")
            self.expiry = int(labels["expires"])
            assert labels[LABEL]
            assert "--no-auto-providers" in args and args[args.index("--approval-mode") + 1] == "manual"
            records = list(self.repo.glob(".phase-loop/runs/*/pi-plan-recovery.json"))
            assert len(records) == 1 and records[0].stat().st_mode & 0o777 == 0o600
            assert json.loads(records[0].read_text())["state"] == "create_pending"
            if self.scenario == "late":
                return self.reply(code=1)
            if self.scenario == "foreign":
                labels[LABEL] = "other-run"
            self.jobs[name] = {"name": name, "workspace": "default", "phase": "Ready", "labels": labels}
            if self.scenario == "ambiguous":
                return self.reply(code=1)
            return self.reply()
        if op == "get":
            job = self.jobs.get(args[1])
            return self.reply(job, code=0 if job is not None else 1)
        if op == "delete":
            assert not (self.repo / PLAN).exists()
            assert not self.relay_running
            if self.scenario == "delete-failure":
                return self.reply(code=1)
            if self.scenario != "delete-still-present":
                del self.jobs[args[1]]
            return self.reply()
        if op == "upload":
            if args[3].endswith("phase-loop-input.tar"):
                with tarfile.open(args[2]) as archive:
                    self.upload = {item.name: archive.extractfile(item).read() for item in archive if item.isfile()}
                if self.scenario == "transfer":
                    self.cancel.set()
                if self.scenario == "stop-file":
                    stop_file(self.repo).touch()
                if self.on_transfer:
                    self.on_transfer()
            return self.reply()
        if op == "exec":
            assert args[:2] == ("exec", "-n")
            assert args[2] in self.jobs
            assert "--no-extensions" in args and "--no-session" in args
            assert "--model" in args and "gpt-fixture" in args
            assert args[-1] == "@/work/prompt.txt"
            assert "pi --version" in args[7] and "--thinking" in args
            return self.reply()
        if op == "download":
            path = Path(args[3])
            self.download(Path(args[2]).name, path)
            if self.scenario == "download" and path.name == "phase-loop-plan.tar":
                self.cancel.set()
            return self.reply()
        raise AssertionError(args)

    @staticmethod
    def reply(body=b"", *, code=0):
        return subprocess.CompletedProcess(
            ["openshell"], code, body if isinstance(body, bytes) else json.dumps(body).encode(), b"",
        )

    def stage_relay(self, _toolkit, scratch):
        archive = scratch / "relay.tar"
        archive.write_bytes(b"scripted relay")
        return archive

    def relay(self, gateway, name, argv, scratch, *, seconds, env, command, check_cancel):
        self.spawn.append("node")
        self.relay_running = True
        try:
            self.cli(gateway, "exec", "-n", name, "--", *argv, timeout=seconds)
            if self.scenario == "relay":
                self.cancel.set()
            check_cancel()
        finally:
            self.relay_running = self.scenario == "relay-left-running"

    def download(self, name, dest):
        if name == "phase-loop-pi-version.txt":
            value = {"bad-version": "garbled", "skew": "1.6.0"}.get(self.scenario, VERSION)
            dest.write_text(value + "\n")
        elif name == "phase-loop-result.txt":
            dest.write_text(json.dumps({
                "terminal_status": "blocked" if self.scenario == "closeout" else "planned",
                "verification_status": "not_run", "dirty_paths": [PLAN], "produced_if_gates": [],
                "next_action": None, "blocker_class": None, "blocker_summary": None,
                "human_required": False, "required_human_inputs": [],
            }))
        else:
            assert name == "phase-loop-plan.tar"
            data = plan_bytes(self.roadmap)
            if self.scenario == "validator":
                data = data.replace(b"## Verification", b"## Incomplete")
            if self.scenario == "hints":
                data += b"\n## Dispatch Hints\n- preferred executors: non-executor\n"
            with tarfile.open(dest, "w") as archive:
                item = tarfile.TarInfo("../" + PLAN if self.scenario == "traversal" else PLAN)
                item.size = len(data)
                if self.scenario in {"symlink", "hardlink"}:
                    item.type = tarfile.SYMTYPE if self.scenario == "symlink" else tarfile.LNKTYPE
                    item.linkname = ROADMAP
                    item.size = 0
                archive.addfile(item, io.BytesIO(data))
                if self.scenario == "extra":
                    archive.addfile(tarfile.TarInfo("other.md"))


def setup(root, scenario="ok"):
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "--template=")
    roadmap = repo / ROADMAP
    roadmap.parent.mkdir()
    roadmap.write_text(
        "# Synthetic roadmap\n\n"
        "> **Status (2026-12-12): ACTIVE — created this date, nothing executed yet.**\n\n"
        f"### Phase 1 — Scripted planning ({ALIAS})\n\n"
        "### Phase 2 — Remains unplanned (LATER)\n"
    )
    (repo / "README.md").write_text("Scripted planning fixture.\n")
    (repo / ".gitignore").write_text("/.phase-loop/\n")
    (repo / "plans").mkdir()
    for skill in SKILLS:
        folder = repo / "phase-loop-pi" / "skills" / skill
        (folder / "references").mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"# {skill}\nRead [fixture](references/fixture.md).\n")
        (folder / "references/fixture.md").write_text("Synthetic skill reference.\n")
    policy = root / "policy.yaml"
    policy.write_text("version: 1\nfilesystem_policy:\n  read_write: [/work, /tmp]\nnetwork_policies: {}\n")
    package = root / "pi-package"
    package.mkdir()
    (package / "package.json").write_text(json.dumps({"name": "@earendil-works/pi-coding-agent", "version": VERSION}))
    commit(repo)
    cancel = threading.Event()
    peer = ScriptedPeer(root, repo, roadmap, cancel, scenario)
    return peer, policy, package


def target_for(peer, policy, package):
    return thin.OfflinePiPlanTarget(
        gateway=thin._Gateway(
            "scripted-mtls", 1 if peer.scenario == "slot" else 2, "fixture/pi@sha256:" + "a" * 64, policy, "openai", ("pi",),
            peer.root / "toolkit", package, peer.root / "unused", "/work", pi_model="gpt-fixture",
        ),
        policy_sha256=hashlib.sha256(policy.read_bytes()).hexdigest(),
        base_sha=git(peer.repo, "rev-parse", "HEAD"),
        approved_inputs=tuple(git(peer.repo, "ls-files").splitlines()),
        timeout_seconds=45,
        preflight=peer.preflight,
        cli=peer.cli,
        stage_relay=peer.stage_relay,
        relay=peer.relay,
        relay_stopped=lambda: not peer.relay_running,
    )


def options(peer):
    return dict(repo=peer.repo, roadmap=select_roadmap(peer.repo, peer.roadmap), phase=ALIAS,
                executor="pi", max_phases=1, full_phase=False, closeout_mode="manual",
                dispatch_lock_enabled=True, parallel_dispatch=False, run_mode="autonomous",
                cancel_event=peer.cancel)


def artifacts(peer):
    root, = peer.repo.glob(".phase-loop/runs/*-offline-plan")
    return tuple(json.loads((root / name).read_text()) for name in ("launch.json", "terminal-summary.json"))


def trapped(*_args, **_kwargs):
    raise AssertionError("native path used by scripted planning")


def run_fixture(peer, target, **overrides):
    with (
        patch.multiple(runner, launch_with_spec=trapped, run_auth_preflight=trapped),
        patch.object(panel_invoker, "run_provider", trapped),
        patch.multiple(thin, _cli=trapped, _cli_env=trapped),
        patch.multiple(thin.thin_pi_oauth, run=trapped, stage_relay=trapped),
    ):
        return runner.run_loop(**(options(peer) | {"pi_plan_target": target} | overrides))


def assert_accepted(peer, target):
    snapshot, results = run_fixture(peer, target)
    assert [item.returncode for item in results] == [0], [item.output for item in results]
    assert snapshot.phases[ALIAS] == "planned"
    assert snapshot.phases["LATER"] == "unplanned"
    assert (peer.repo / PLAN).read_bytes() == plan_bytes(peer.roadmap)
    ledger = read_events(peer.repo)
    assert [e["action"] for e in ledger if e["status"] == "planned"][:2] == [
        "executor.closeout", "state_transition",
    ]
    closeouts = [e for e in ledger if e["action"] == "executor.closeout"]
    assert [e["status"] for e in closeouts] == ["planned"]
    launch, terminal = artifacts(peer)
    evidence = launch["pi_plan_acceptance"]
    assert terminal["pi_plan_acceptance"] == evidence
    assert evidence["verdict"] == "passed"
    assert evidence["caller_pi_version"] == evidence["guest_pi_version"] == VERSION
    assert evidence["plan_sha256"] == hashlib.sha256((peer.repo / PLAN).read_bytes()).hexdigest()
    assert evidence["cleanup_confirmed"]
    assert set(evidence["caller_validation"].values()) == {"passed"}
    assert launch["harness_lane_assignment"] is None
    assert peer.preflights == 1
    assert set(peer.spawn) == {"openshell", "node"}
    assert peer.spawn.count("node") == 1
    assert tuple(peer.jobs) == (peer.foreign["name"],)
    prompt = peer.upload["prompt.txt"].decode()
    assert str(peer.repo) not in prompt
    assert ROADMAP in prompt and PLAN in prompt and "Dev0" in prompt
    for skill in SKILLS:
        assert peer.upload[f"skills/{skill}/references/fixture.md"] == b"Synthetic skill reference.\n"
    manifest = json.loads(peer.upload["phase-loop-input-manifest.json"])
    assert all(manifest["files"][path] == hashlib.sha256(content).hexdigest()
               for path, content in peer.upload.items() if path != "phase-loop-input-manifest.json")
    assert evidence["input_sha256"] == hashlib.sha256(peer.upload["phase-loop-input-manifest.json"]).hexdigest()
    return evidence


@pytest.mark.parametrize("args", [
    ["status"], ["--json", "status"], ["status", "--json"],
    ["status", "--json", "--tier-3-history"], ["status", "--json", "--runtime-projection"],
    ["status", "--json", "--ledger-debug"],
])
def test_pending_status_is_read_only(tmp_path, args, capsys):
    from phase_loop_runtime import cli

    peer, _, _ = setup(tmp_path)
    repo = peer.repo
    alias = tmp_path / "linked-checkout"
    alias.symlink_to(repo, target_is_directory=True)
    marker = thin.intent_path(repo, peer.roadmap)
    marker.parent.mkdir(exist_ok=True)
    marker.write_text("malformed-private-marker")
    listing = repo / "plans/manifest.json"
    listing.write_text('{"schema_version":1,"plans":[]}')
    index = repo / ".git/index"
    lock = repo / ".git/index.lock"
    lock.write_bytes(b"held")
    watched = [index, lock, listing, marker]
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in watched]
    with patch.multiple(cli, write_state=trapped, write_tui_handoff=trapped):
        assert cli.main(["--repo", str(alias), "--roadmap", ROADMAP, *args]) == 2
    out, err = capsys.readouterr()
    assert "Traceback" not in out + err and "malformed-private-marker" not in out + err
    assert str(marker) not in out + err and "Unconfirmed offline Pi publication at" not in out + err
    assert f".phase-loop/{marker.name}" in out and "exclusive dispatch ownership" in out
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in watched] == before
    assert list(marker.parent.iterdir()) == [marker]
    if "--json" in args:
        payload = json.loads(out)
        assert payload["roadmap"] == ROADMAP
        assert payload["phases"] == {} and "current_phase" not in payload
        assert payload["human_required"] is False and payload["runnable"] is False
        assert payload["blocker_class"] == "concurrent_dispatch"
        assert payload["error_code"] == "pi_plan_publication_pending"
        assert "rejected_events" not in payload and "execution_policy" not in payload
    else:
        assert ROADMAP in out and "phase-loop handoff" not in out


@pytest.mark.parametrize("command", ["state", "handoff", "monitor"])
@pytest.mark.parametrize("mode", ["text", "global", "local"])
def test_pending_reader_preserves_evidence(tmp_path, command, mode, capsys):
    from phase_loop_runtime import cli
    from phase_loop_runtime.handoff import tui_handoff_path
    from phase_loop_runtime.state import state_path

    peer, _, _ = setup(tmp_path)
    repo = peer.repo
    prefix = ["--repo", str(repo), "--roadmap", ROADMAP]
    plan = repo / PLAN
    plan.write_bytes(plan_bytes(peer.roadmap))
    # Seed a stale planned snapshot and handoff that must not escape on refusal.
    assert cli.main([*prefix, "handoff", "--json"]) == 0
    capsys.readouterr()
    assert json.loads(state_path(repo).read_text())["phases"][ALIAS] == "planned"
    marker = thin.intent_path(repo, peer.roadmap)
    marker.write_text("malformed-private-marker")
    listing = repo / "plans/manifest.json"
    listing.write_text('{"schema_version":1,"plans":[]}')
    watched = [state_path(repo), tui_handoff_path(repo), events.event_path(repo), listing, plan, marker]
    # State and monitor do ordinary topology and stale-loop housekeeping before reconciliation.
    if command == "handoff":
        lock = repo / ".git/index.lock"
        lock.write_bytes(b"held")
        watched.extend([repo / ".git/index", lock])

    def evidence():
        return [(p.read_bytes(), p.stat().st_mtime_ns) if p.exists() else None for p in watched]

    before = evidence()
    args = ["--json", command] if mode == "global" else [command]
    if mode == "local":
        args.append("--json")
    if command == "monitor":
        args.extend(["--once", "--notify-command", "unused"])
    with patch.multiple(cli, write_state=trapped, write_tui_handoff=trapped, run_notification_command=trapped):
        assert cli.main([*prefix, *args]) == 2
    out, err = capsys.readouterr()
    assert evidence() == before
    assert "Traceback" not in out + err and "malformed-private-marker" not in out + err
    assert str(marker) not in out + err and "planned" not in out
    assert ROADMAP in out and f".phase-loop/{marker.name}" in out and "exclusive dispatch ownership" in out
    if mode != "text":
        payload = json.loads(out)
        assert payload["roadmap"] == ROADMAP and payload["runnable"] is False
        assert payload["error_code"] == "pi_plan_publication_pending"
        assert payload["human_required"] is False and payload["blocker_class"] == "concurrent_dispatch"
        assert "tui_handoff_path" not in payload and not payload.get("phases")
        if command == "monitor":
            assert payload["state"] is None and payload["notifications"] == []
            status = payload["monitor_status"]
            assert status["event_kind"] == status["current_status"] == "blocked"
            assert status["current_phase"] is None and status["human_required"] is False
            assert marker.name in status["recommended_action"]


@pytest.mark.parametrize("command", ["state", "handoff", "monitor"])
def test_pending_reader_only_handles_publication_error(tmp_path, command):
    from phase_loop_runtime import cli

    peer, _, _ = setup(tmp_path)
    reader = "reconcile" if command == "handoff" else "inspect_state"
    with patch.object(cli, reader, side_effect=ValueError("different error")):
        with pytest.raises(ValueError, match="different error"):
            cli.main(["--repo", str(peer.repo), command])


def test_pending_reader_stops_on_later_monitor_poll(tmp_path, capsys):
    from phase_loop_runtime import cli
    from phase_loop_runtime.pi_plan_publication import PendingPublication

    peer, _, _ = setup(tmp_path)
    first = {"monitor_status": {"event_kind": "terminal_exit"}}
    receipt = {"returncode": 0}
    original_sleep = time.sleep
    with (
        patch.object(cli, "inspect_state", side_effect=[first, PendingPublication("private")]) as read,
        patch.object(cli, "run_notification_command", return_value=receipt) as notify,
        patch.object(cli, "time", wraps=time) as clock,
        patch.object(clock, "sleep") as sleep,
    ):
        assert time.sleep is original_sleep
        assert cli.main([
            "--repo", str(peer.repo), "monitor", "--json", "--notify-command", "unused",
            "--notify-on", "terminal_exit", "--notify-on", "blocked",
        ]) == 2
    out, _ = capsys.readouterr()
    assert "private" not in out and read.call_count == 2
    assert json.loads(out)["notifications"] == [receipt]
    notify.assert_called_once()
    sleep.assert_called_once_with(60)


def test_pending_status_only_handles_publication_error(tmp_path):
    from phase_loop_runtime import cli

    peer, _, _ = setup(tmp_path)
    with patch.object(cli, "status_snapshot", side_effect=ValueError("different error")):
        with pytest.raises(ValueError, match="different error"):
            cli.main(["--repo", str(peer.repo), "status"])


@pytest.mark.parametrize("command", ["status", "state", "monitor", "handoff"])
def test_pending_status_follows_bound_closeout(tmp_path, command):
    from phase_loop_runtime import cli

    peer, policy, package = setup(tmp_path)
    marker = thin.intent_path(peer.repo, peer.roadmap)
    append = events._append_jsonl
    observations = []

    def observe():
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args = [command, "--json"]
            if command == "monitor":
                args.append("--once")
            code = cli.main(["--repo", str(peer.repo), *args])
        payload = json.loads(out.getvalue())
        if code == 2:
            assert payload["error_code"] == "pi_plan_publication_pending"
            assert not payload.get("phases") and not payload.get("state")
            phase = None
        elif command == "handoff":
            assert payload["tui_handoff_exists"]
            assert "Current status: planned" in Path(payload["tui_handoff_path"]).read_text()
            phase = "planned"
        else:
            state = payload["state"] if command == "monitor" else payload
            phase = state["phases"].get(ALIAS)
        observations.append((code, phase, marker.exists()))

    def write(path, payload):
        if payload["action"] == "executor.closeout" and payload["status"] == "planned":
            before = path.read_bytes() if path.exists() else None
            observe()
            assert (path.read_bytes() if path.exists() else None) == before
            append(path, payload)
            observe()
        else:
            append(path, payload)

    with patch.object(events, "_append_jsonl", write):
        assert_accepted(peer, target_for(peer, policy, package))
    observe()
    assert observations == [(2, None, True), (0, "planned", True), (0, "planned", False)]


@pytest.fixture
def admission_cli(tmp_path, monkeypatch):
    from phase_loop_runtime import cli, output_retention

    peer, _, _ = setup(tmp_path)
    monkeypatch.setattr(output_retention, "configured_sweep", lambda: None)
    for module, names in (
        (runner, ("launch_with_spec", "run_auth_preflight")),
        (panel_invoker, ("run_provider",)),
        (cli, ("run_notification_command",)),
        (thin, ("_cli", "_cli_env")),
        (thin.PiPlanRun, ("_publish",)),
        (thin.thin_pi_oauth, ("run", "stage_relay")),
    ):
        for name in names:
            monkeypatch.setattr(module, name, trapped)

    def invoke(*args):
        return cli.main(["--repo", str(peer.repo), "--roadmap", ROADMAP, *args])

    return peer, invoke


@pytest.mark.parametrize("args,late", [
    (["run", "--json"], False),
    (["--json", "resume"], False),
    (["dry-run"], False),
    (["--json"], False),
    (["--dry-run", "--json"], False),
    (["run", "--rotate-executors", "invalid", "--json"], False),
    (["run"], True),
    (["resume", "--json"], True),
    (["run", "--no-dispatch-lock", "--json"], True),
    (["run", "--dry-run", "--json"], True),
    (["dry-run", "--json"], True),
])
def test_pending_admission_refuses_before_dispatch(admission_cli, args, late, capsys, monkeypatch):
    from phase_loop_runtime import maintenance
    from phase_loop_runtime.handoff import tui_handoff_path
    from phase_loop_runtime.state import state_path

    peer, invoke = admission_cli
    repo = peer.repo
    marker = thin.intent_path(repo, peer.roadmap)
    marker.parent.mkdir(exist_ok=True)
    active = maintenance._active_loop_path(repo)
    watched = [state_path(repo), tui_handoff_path(repo), events.event_path(repo), repo / "plans/manifest.json", repo / PLAN]
    locks = []
    acquire = runner.DispatchLock.acquire
    check = runner.require_settled
    dry = "--dry-run" in args or "dry-run" in args
    locked = late and not dry and "--no-dispatch-lock" not in args

    def evidence(paths):
        return [(p.read_bytes(), p.stat().st_mtime_ns) if p.exists() else None for p in paths]

    def acquire_lock(lock):
        locks.append(acquire(lock))
        return locks[-1]

    def add_marker():
        marker.write_text("private-marker")
        return evidence([marker])

    def at_entry(*a, **kw):
        nonlocal marker_before
        assert late and active.exists() == (not dry)
        if locked:
            assert len(locks) == 1 and locks[0]._handle is not None
        marker_before = add_marker()
        return check(*a, **kw)

    monkeypatch.setattr(runner.DispatchLock, "acquire", acquire_lock)
    monkeypatch.setattr(runner, "require_settled", at_entry)
    marker_before = None if late else add_marker()
    before = evidence(watched)
    assert invoke(*args) == 2
    out, err = capsys.readouterr()
    assert evidence(watched) == before and evidence([marker]) == marker_before
    assert not active.exists() and len(locks) == int(locked)
    if locked:
        # Keep the first object alive. Same-PID reentry alone does not prove release.
        with runner.DispatchLock(repo, peer.roadmap) as fresh:
            assert not fresh.reentrant and fresh._handle is not None
    assert "private-marker" not in out + err and str(marker) not in out + err
    assert ROADMAP in out and f".phase-loop/{marker.name}" in out and "exclusive dispatch ownership" in out
    if "--json" in args:
        diag = json.loads(out)
        assert diag["error_code"] == "pi_plan_publication_pending"
        assert diag["blocker_class"] == "concurrent_dispatch"
        assert diag["runnable"] is False and diag["human_required"] is False
        assert "phases" not in diag


@pytest.mark.parametrize("args", [["execute", ALIAS, "--output", "result.md"], ["maintain-skills"]])
def test_pending_admission_excludes_other_commands(admission_cli, args):
    from phase_loop_runtime import cli
    from phase_loop_runtime.pi_plan_publication import PendingPublication

    peer, invoke = admission_cli
    marker = thin.intent_path(peer.repo, peer.roadmap)
    marker.parent.mkdir(exist_ok=True)
    marker.write_text("pending")
    with patch.object(cli, "run_loop", wraps=runner.run_loop) as called:
        with pytest.raises(PendingPublication):
            invoke(*args)
        called.assert_called_once()


def test_pending_admission_does_not_relabel_later_faults(admission_cli, capsys):
    from phase_loop_runtime import cli
    from phase_loop_runtime.pi_plan_publication import PendingPublication

    _, invoke = admission_cli
    for error in (PendingPublication("later failure"), ValueError("other")):
        with patch.object(cli, "run_loop", side_effect=error), pytest.raises(type(error)) as raised:
            invoke("run", "--json")
        assert raised.value is error
        assert not capsys.readouterr().out


def test_pending_admission_preserves_preexisting_hint(admission_cli, monkeypatch, capsys):
    peer, invoke = admission_cli
    marker = thin.intent_path(peer.repo, peer.roadmap)
    check = runner.require_settled

    def at_entry(*a, **kw):
        marker.write_text("pending")
        return check(*a, **kw)

    monkeypatch.setattr(runner, "require_settled", at_entry)
    assert invoke("run", "--max-phases", "2", "--json") == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "pi_plan_publication_pending"
    event, = read_events(peer.repo)
    assert event["metadata"]["max_phases_hint"]["status"] == "emitted"


@pytest.mark.parametrize("manifest", [False, True])
def test_pending_plan_visibility(tmp_path, manifest):
    peer, policy, package = setup(tmp_path)
    listing = peer.repo / "plans/manifest.json"
    empty = b'{"schema_version":1,"plans":[]}\n'
    if manifest:
        listing.write_bytes(empty)
        commit(peer.repo)
    append = events._append_jsonl
    publish = thin.PiPlanRun._publish
    observations = []

    def observe(stage):
        from phase_loop_runtime.pi_plan_publication import PendingPublicationAtAdmission

        with pytest.raises(PendingPublicationAtAdmission):
            runner._admission_snapshot(peer.repo, peer.roadmap)
        for read_only in (True, False):
            try:
                state = runner.reconcile(peer.repo, peer.roadmap, read_only=read_only)
            except ValueError as exc:
                assert "Pi publication" in str(exc)
                phase = "held"
            else:
                phase = state.phases[ALIAS]
            observations.append((stage, phase, not manifest or listing.read_bytes() == empty))

    def published(plan, result):
        result = publish(plan, result)
        assert not result.failed
        observe("published")
        return result

    def write(path, payload):
        if payload["action"] == "executor.closeout" and payload["status"] == "planned":
            observe("before")
            append(path, payload)
            assert runner.reconcile(peer.repo, peer.roadmap, read_only=True).phases[ALIAS] == "planned"
        else:
            append(path, payload)

    with patch.object(events, "_append_jsonl", write), patch.object(thin.PiPlanRun, "_publish", published):
        assert_accepted(peer, target_for(peer, policy, package))
    assert observations == [("published", "held", True)] * 2 + [("before", "held", True)] * 2
    assert runner.reconcile(peer.repo, peer.roadmap).phases[ALIAS] == "planned"
    if manifest:
        assert [row["file"] for row in json.loads(listing.read_bytes())["plans"]] == [PLAN]


@pytest.mark.parametrize("failure", ["cancel", "timeout", "compete", "marker_sync", "plan_sync", "rediscovery"])
def test_publication_refusal_retires_intent(tmp_path, failure):
    peer, policy, package = setup(tmp_path)
    destination = peer.repo / PLAN
    marker = thin.intent_path(peer.repo, peer.roadmap)
    begin = thin.Publication.begin
    sync = os.fsync
    discover = thin.find_plan_artifact

    def create(*args):
        intent = begin(*args)
        assert marker.stat().st_mode & 0o777 == 0o600
        if failure == "cancel":
            peer.cancel.set()
        if failure == "compete":
            destination.write_text("foreign")
        return intent

    def check(plan):
        if failure == "timeout" and plan.publication is not None:
            raise subprocess.TimeoutExpired("fixture", 1)
        real_check(plan)

    def fsync(fd):
        if marker.exists() and (failure == "marker_sync" or (failure == "plan_sync" and destination.exists())):
            raise OSError("synthetic fsync refusal")
        sync(fd)

    def find(*args, **kwargs):
        if failure == "rediscovery" and destination.exists():
            return None
        return discover(*args, **kwargs)

    real_check = thin.PiPlanRun.check
    with (
        patch.object(thin.Publication, "begin", side_effect=create),
        patch.object(thin.PiPlanRun, "check", check),
        patch.object(os, "fsync", fsync),
        patch.object(thin, "find_plan_artifact", find),
    ):
        _, results = run_fixture(peer, target_for(peer, policy, package))
    assert results[0].failed and not marker.exists()
    assert not any((peer.repo / "plans").glob(".pi-plan-*"))
    assert peer.spawn.count("node") == 1 and tuple(peer.jobs) == (peer.foreign["name"],)
    if failure == "compete":
        assert destination.read_text() == "foreign"
    else:
        assert not destination.exists()


@pytest.mark.parametrize("when", ["before", "after_lock"])
def test_orphan_marker_refuses_before_dispatch(tmp_path, when):
    peer, policy, package = setup(tmp_path)
    marker = thin.intent_path(peer.repo, peer.roadmap)
    marker.parent.mkdir(exist_ok=True)
    acquire = runner.DispatchLock.acquire

    def interleave(lock):
        result = acquire(lock)
        marker.write_bytes(b"{")
        return result

    if when == "before":
        marker.write_bytes(b"{")
    # An existing marker is caught by the Pi target's earlier destination check.
    from phase_loop_runtime.pi_plan_publication import PendingPublication, PendingPublicationAtAdmission

    expected = thin._Refused if when == "before" else PendingPublicationAtAdmission
    with patch.object(runner.DispatchLock, "acquire", interleave), pytest.raises(expected, match="Pi publication") as exc:
        run_fixture(peer, target_for(peer, policy, package))
    if when == "after_lock":
        assert type(exc.value.__cause__) is PendingPublication
    assert marker.read_bytes() == b"{"
    assert not peer.calls and not peer.spawn
    with pytest.raises(ValueError, match="Pi publication"):
        runner.reconcile(peer.repo, peer.roadmap, read_only=True)


def test_committed_marker_survives_retirement_error_and_rejects_stale_evidence(tmp_path):
    from phase_loop_runtime import pi_plan_publication as publication

    peer, policy, package = setup(tmp_path)
    marker = thin.intent_path(peer.repo, peer.roadmap)
    with patch.object(thin.Publication, "retire", side_effect=OSError("retirement failed")):
        assert_accepted(peer, target_for(peer, policy, package))
    raw = marker.read_bytes()
    plan = peer.repo / PLAN
    assert runner._admission_snapshot(peer.repo, peer.roadmap).phases[ALIAS] == "planned"
    assert runner.reconcile(peer.repo, peer.roadmap, read_only=True).phases[ALIAS] == "planned"
    assert marker.read_bytes() == raw
    alias = tmp_path / "linked-checkout"
    alias.symlink_to(peer.repo, target_is_directory=True)
    assert runner.reconcile(alias, alias / ROADMAP, read_only=True).phases[ALIAS] == "planned"

    def refused():
        with pytest.raises(ValueError, match="Pi publication"):
            runner.reconcile(peer.repo, peer.roadmap, read_only=True)

    with patch.object(publication, "read_events", side_effect=ValueError("torn ledger")):
        refused()
    for field, value in (("attempt_id", "0" * 32), ("phase", "LATER"), ("plan_sha256", "0" * 64)):
        marker.write_bytes(publication._encode({**json.loads(raw), field: value}))
        refused()
    marker.write_bytes(raw)
    original = plan.read_bytes()
    plan.write_bytes(original + b"changed")
    refused()
    plan.rename(plan.with_suffix(".old"))
    refused()
    plan.write_bytes(original)
    refused()
    assert marker.read_bytes() == raw


@pytest.mark.parametrize("unlink_target", ["marker", "plan"])
def test_publication_cleanup_error_preserves_original(tmp_path, unlink_target):
    peer, policy, package = setup(tmp_path)
    marker = thin.intent_path(peer.repo, peer.roadmap)
    destination = peer.repo / PLAN
    blocked = marker if unlink_target == "marker" else destination
    primary = OSError("publication sync failed")
    sync = os.fsync
    unlink = Path.unlink
    failure = thin.PiPlanRun.failure
    errors = []

    def fail_sync(fd):
        if blocked.exists():
            raise primary
        sync(fd)

    def fail_unlink(path, *args, **kwargs):
        if path == blocked:
            raise OSError("simulated unlink failure")
        return unlink(path, *args, **kwargs)

    def record(plan, result, error):
        errors.append(error)
        return failure(plan, result, error)

    with (
        patch.object(os, "fsync", fail_sync),
        patch.object(Path, "unlink", fail_unlink),
        patch.object(thin.PiPlanRun, "failure", record),
        pytest.raises(ValueError, match="Pi publication"),
    ):
        run_fixture(peer, target_for(peer, policy, package))
    assert errors == [primary]
    assert any("cleanup" in note for note in primary.__notes__)
    assert marker.exists() and destination.exists() == (unlink_target == "plan")
    assert peer.spawn.count("node") == 1
    assert not any(e["status"] == "planned" for e in read_events(peer.repo))


def test_exclusive_intent_collision_preserves_foreign_marker(tmp_path):
    peer, policy, package = setup(tmp_path)
    marker = thin.intent_path(peer.repo, peer.roadmap)
    begin = thin.Publication.begin

    def collide(*args):
        marker.write_bytes(b"another attempt")
        return begin(*args)

    with patch.object(thin.Publication, "begin", side_effect=collide), pytest.raises(ValueError, match="Pi publication"):
        run_fixture(peer, target_for(peer, policy, package))
    assert marker.read_bytes() == b"another attempt"
    assert not (peer.repo / PLAN).exists()
    assert peer.spawn.count("node") == 1


@pytest.mark.parametrize("style", ["plain", "quoted", "indented"])
def test_other_roadmap_cannot_import_pending_plan(tmp_path, monkeypatch, style):
    original = plan_bytes

    def styled(roadmap):
        data = original(roadmap)
        if style == "quoted":
            return data.replace(f"roadmap: {ROADMAP}".encode(), f'roadmap: "{ROADMAP}"'.encode())
        if style == "indented":
            start, body, rest = data.split(b"---", 2)
            return b"---".join((start, body.replace(b"\n", b"\n  ").rstrip() + b"\n", rest))
        return data

    monkeypatch.setattr(sys.modules[__name__], "plan_bytes", styled)
    peer, policy, package = setup(tmp_path)
    other = peer.roadmap.with_name("phase-plans-v2.md")
    other.write_bytes(peer.roadmap.read_bytes())
    listing = peer.repo / "plans/manifest.json"
    listing.write_text('{"schema_version":1,"plans":[]}')
    commit(peer.repo)
    publish = thin.PiPlanRun._publish
    observed = []

    def inspect(plan, result):
        result = publish(plan, result)
        snapshot = runner.reconcile(peer.repo, other)
        observed.append((snapshot.phases[ALIAS], json.loads(listing.read_bytes())["plans"]))
        return result

    with patch.object(thin.PiPlanRun, "_publish", inspect):
        assert_accepted(peer, target_for(peer, policy, package))
    assert observed == [("unplanned", [])]
    entry, = json.loads(listing.read_bytes())["plans"]
    assert entry["roadmap_ref"]["file"] == ROADMAP


def test_publication_replaced_after_receipts_is_not_committed_or_removed(tmp_path):
    peer, policy, package = setup(tmp_path)
    marker = thin.intent_path(peer.repo, peer.roadmap)
    persist = runner._persist_pi_plan_acceptance

    def replace_marker(artifacts, summary, evidence):
        written = persist(artifacts, summary, evidence)
        if evidence["verdict"] == "passed":
            marker.rename(marker.with_suffix(".old"))
            marker.write_bytes(b"foreign")
        return written

    with patch.object(runner, "_persist_pi_plan_acceptance", replace_marker), pytest.raises(ValueError, match="Pi publication"):
        run_fixture(peer, target_for(peer, policy, package))
    assert marker.read_bytes() == b"foreign"
    assert not (peer.repo / PLAN).exists()
    assert not any(e["status"] == "planned" for e in read_events(peer.repo))
    assert peer.spawn.count("node") == 1


def test_real_runner_persists_planned_acceptance(tmp_path):
    peer, policy, package = setup(tmp_path)
    target = target_for(peer, policy, package)
    popen = subprocess.Popen
    trusted = {Path(sys.executable).name, "git", "git.real"}

    def audited_popen(argv, *args, **kwargs):
        assert Path(argv[0]).name in trusted, argv[0]
        return popen(argv, *args, **kwargs)

    with (
        patch.object(subprocess, "Popen", audited_popen),
        patch.object(runner, "stop_verified_agent_view_session", side_effect=trapped),
    ):
        assert_accepted(peer, target)


def test_wrong_caller_package_refuses_before_transport(tmp_path):
    peer, policy, package = setup(tmp_path)
    (package / "package.json").write_text(json.dumps({"name": "@mariozechner/pi-coding-agent", "version": VERSION}))
    _, results = run_fixture(peer, target_for(peer, policy, package))
    assert results[0].failed and "caller Pi package version is unknown" in results[0].output
    assert not peer.calls and not peer.spawn
    assert not (peer.repo / PLAN).exists()


def test_configuration_does_not_select_offline_planning(tmp_path, monkeypatch):
    peer, policy, package = setup(tmp_path)
    monkeypatch.setenv(thin.CONFIG_ENV, str(policy))
    attempted = []

    def local(spec, **_kwargs):
        attempted.append(spec.prompt_bundle.product_action)
        return runner.LaunchResult(spec.command, 1, "scripted default path")

    with patch.multiple(runner, launch_with_spec=local,
                        run_auth_preflight=lambda _spec: AuthPreflightResult(ok=True)):
        runner.run_loop(**options(peer))
    assert attempted == ["plan"]
    assert not peer.calls


@pytest.mark.parametrize("scenario", [
    "slot", "transfer", "stop-file", "relay", "download", "closeout", "validator", "hints",
    "symlink", "hardlink", "extra", "traversal", "bad-version", "skew",
    "ambiguous", "late", "foreign", "delete-failure", "delete-still-present", "relay-left-running",
])
def test_failed_run_cannot_publish(tmp_path, scenario):
    peer, policy, package = setup(tmp_path, scenario)
    _, results = run_fixture(peer, target_for(peer, policy, package))
    assert len(results) == 1 and results[0].failed, results
    assert not (peer.repo / PLAN).exists()
    assert not any(e["status"] == "planned" for e in read_events(peer.repo))
    launch, terminal = artifacts(peer)
    evidence = launch["pi_plan_acceptance"]
    assert terminal["pi_plan_acceptance"] == evidence
    assert evidence["verdict"] == "refused"
    if scenario == "skew":
        assert (evidence["caller_pi_version"], evidence["guest_pi_version"]) == (VERSION, "1.6.0")
    if scenario == "bad-version":
        assert evidence["guest_pi_version"] is None
    deletes = [call for call in peer.calls if call[0] == "delete"]
    assert all(call[1] != peer.foreign["name"] for call in deletes)
    if scenario in {"slot", "foreign", "late", "relay-left-running"}:
        assert not deletes
    else:
        assert len(deletes) == 1
    if scenario == "slot":
        assert [call[0] for call in peer.calls] == ["version", "list", "list"]
    else:
        record, = peer.repo.glob(".phase-loop/runs/*/pi-plan-recovery.json")
        state = json.loads(record.read_text())["state"]
        expected = {
            "foreign": "ownership_unverified",
            "late": "create_unknown",
            "delete-failure": "delete_unverified",
            "delete-still-present": "delete_unverified",
            "relay-left-running": "relay_unverified",
        }.get(scenario, "deleted")
        assert state == expected


@pytest.mark.parametrize("overrides", [
    {"force_replan": True}, {"full_phase": True}, {"max_phases": 2}, {"observe": False},
    {"phase": None}, {"executor": "codex"}, {"closeout_mode": "push"}, {"dispatch_lock_enabled": False},
    {"parallel_dispatch": True}, {"jevdrill_adapter": object()}, {"product_action_override": "execute"},
])
def test_incompatible_invocation_refuses_before_admission(tmp_path, overrides):
    peer, policy, package = setup(tmp_path)
    with pytest.raises(ValueError, match="offline Pi planning"):
        run_fixture(peer, target_for(peer, policy, package), **overrides)
    assert not peer.calls


@pytest.mark.parametrize("change", ["stale", "link", "dirty", "oversize", "unapproved", "skills", "manifest"])
def test_bad_inputs_have_no_transport_calls(tmp_path, change):
    peer, policy, package = setup(tmp_path)
    expected = peer.repo / PLAN
    if change == "stale":
        expected.write_text("old plan")
        commit(peer.repo)
    elif change == "link":
        expected.symlink_to("missing")
    elif change == "dirty":
        (peer.repo / "README.md").write_text("changed")
    elif change == "oversize":
        with (peer.repo / "big").open("wb") as stream:
            stream.truncate(77 * 1024 * 1024)
        commit(peer.repo)
    elif change == "skills":
        (peer.repo / "phase-loop-pi/skills/phase-loop-supervisor/references/fixture.md").unlink()
        commit(peer.repo)
    elif change == "manifest":
        append_entry(peer.repo, DotfilesPlanEntry(
            slug="v1-OFFLINE", file=PLAN, type="phase", status="committed",
            created_at="2026-12-12T00:00:00Z", updated_at="2026-12-12T00:00:00Z",
            owner_skill="phase-loop-supervisor", phase_alias=ALIAS,
            roadmap_ref=DotfilesPlanRef("phase-plans-v1", ROADMAP, "phase", "committed"),
        ))
        commit(peer.repo)
    target = target_for(peer, policy, package)
    if change == "unapproved":
        target = replace(target, approved_inputs=tuple(p for p in target.approved_inputs if p != ROADMAP))
    if change == "skills":
        _, results = run_fixture(peer, target)
        assert results[0].failed and "skill reference is missing" in results[0].output
    else:
        with pytest.raises(ValueError):
            run_fixture(peer, target)
    assert not peer.calls


def test_dry_run_never_preflights_or_transports(tmp_path):
    peer, policy, package = setup(tmp_path)
    run_fixture(peer, target_for(peer, policy, package), dry_run=True)
    assert not peer.calls and not peer.preflights
    assert not (peer.repo / PLAN).exists()


def test_expiry_outlasts_deadline_and_cleanup(tmp_path):
    peer, policy, package = setup(tmp_path)
    target = target_for(peer, policy, package)
    before = time.time()
    assert_accepted(peer, target)
    assert peer.expiry > before + target.timeout_seconds + thin._PLAN_CLEANUP_SECONDS


def test_cancellation_after_transport_returns(tmp_path):
    peer, policy, package = setup(tmp_path)
    target = target_for(peer, policy, package)
    launch = runner.launch_jevdrill

    def cancel_after_launch(*args, **kwargs):
        result = launch(*args, **kwargs)
        peer.cancel.set()
        return result

    with patch.object(runner, "launch_jevdrill", cancel_after_launch):
        _, results = run_fixture(peer, target)
    assert results[0].interrupted
    assert not (peer.repo / PLAN).exists()
    assert not any(e["status"] == "planned" for e in read_events(peer.repo))
    assert not any(a.get("pi_plan_acceptance", {}).get("verdict") == "passed" for a in artifacts(peer))


def test_preflight_refusal_blocks_create(tmp_path):
    peer, policy, package = setup(tmp_path, "preflight")
    _, results = run_fixture(peer, target_for(peer, policy, package))
    assert not results and not peer.calls and peer.preflights == 1
    assert not (peer.repo / PLAN).exists()


def test_deadline_reserves_upload_and_cleanup_before_transport(tmp_path):
    peer, policy, package = setup(tmp_path)
    budget = thin.PiPlanRun._budget

    def near_deadline(attempt, ceiling, *, cleanup_reserved=False):
        if cleanup_reserved:
            ceiling = min(ceiling, 2)
        return budget(attempt, ceiling, cleanup_reserved=cleanup_reserved)

    with patch.object(thin.PiPlanRun, "_budget", near_deadline):
        _, results = run_fixture(peer, target_for(peer, policy, package))
    assert results[0].failed and "upload and cleanup budget" in results[0].output
    assert not peer.calls


def test_caller_validation_observes_cancellation(tmp_path):
    peer, policy, package = setup(tmp_path)
    run_child = thin._run_child

    def cancel_in_validation(argv, **kwargs):
        peer.cancel.set()
        return run_child(argv, **kwargs)

    with patch.object(thin, "_run_child", cancel_in_validation):
        _, results = run_fixture(peer, target_for(peer, policy, package))
    assert results[0].interrupted
    assert tuple(peer.jobs) == (peer.foreign["name"],)
    assert not (peer.repo / PLAN).exists()


@pytest.mark.parametrize("change", ["tracked-input", "destination"])
def test_after_cleanup_rechecks_inputs_and_destination(tmp_path, change):
    peer, policy, package = setup(tmp_path)
    target = target_for(peer, policy, package)
    launch = runner.launch_jevdrill

    def concurrent_write(*args, **kwargs):
        result = launch(*args, **kwargs)
        path = peer.repo / (PLAN if change == "destination" else "README.md")
        path.write_text("other writer\n")
        return result

    with patch.object(runner, "launch_jevdrill", concurrent_write):
        _, results = run_fixture(peer, target)
    assert results[0].failed
    assert tuple(peer.jobs) == (peer.foreign["name"],)
    if change == "destination":
        assert (peer.repo / PLAN).read_text() == "other writer\n"
    else:
        assert not (peer.repo / PLAN).exists()
    assert not any(a.get("pi_plan_acceptance", {}).get("verdict") == "passed" for a in artifacts(peer))


def test_rediscovery_failure_rolls_back_publication(tmp_path):
    peer, policy, package = setup(tmp_path)
    discover = thin.find_plan_artifact

    def missing_after_publication(repo, phase, roadmap=None):
        if repo == peer.repo and (repo / PLAN).exists():
            return None
        return discover(repo, phase, roadmap=roadmap)

    with patch.object(thin, "find_plan_artifact", missing_after_publication):
        _, results = run_fixture(peer, target_for(peer, policy, package))
    assert results[0].failed
    assert not (peer.repo / PLAN).exists()
    assert not any(e["status"] == "planned" for e in read_events(peer.repo))


def test_disabled_operator_dispatch_lock_refuses(tmp_path, monkeypatch):
    peer, policy, package = setup(tmp_path)
    monkeypatch.setenv("PHASE_LOOP_DISPATCH_LOCK", "false")
    with pytest.raises(ValueError, match="offline Pi planning"):
        run_fixture(peer, target_for(peer, policy, package))
    assert not peer.calls


@pytest.mark.parametrize(("action", "after", "fault", "expected"), [
    ("executor.closeout", False, OSError, []),
    ("executor.closeout", True, OSError, ["executor.closeout"]),
    ("executor.closeout", True, KeyboardInterrupt, ["executor.closeout"]),
    ("state_transition", False, OSError, ["executor.closeout"]),
    ("state_transition", True, OSError, ["executor.closeout", "state_transition"]),
])
def test_planned_ledger_write_boundary(tmp_path, action, after, fault, expected):
    peer, policy, package = setup(tmp_path)
    append = events._append_jsonl
    failure = fault("scripted write failure")

    def write(path, payload):
        if payload["action"] == action and payload["status"] == "planned":
            if after:
                append(path, payload)
            raise failure
        append(path, payload)

    with patch.object(events, "_append_jsonl", write), pytest.raises(fault) as caught:
        run_fixture(peer, target_for(peer, policy, package))
    assert caught.value is failure
    assert not thin.intent_path(peer.repo, peer.roadmap).exists()
    planned = [e for e in read_events(peer.repo) if e["status"] == "planned"]
    assert [e["action"] for e in planned] == expected
    launch, terminal = artifacts(peer)
    evidence = launch["pi_plan_acceptance"]
    assert evidence == terminal["pi_plan_acceptance"]
    assert evidence["cleanup_confirmed"] and peer.spawn.count("node") == 1
    if expected:
        assert evidence["verdict"] == "passed"
        assert (peer.repo / PLAN).read_bytes() == plan_bytes(peer.roadmap)
        binding = planned[0]["metadata"]["pi_plan_closeout"]
        assert binding == {"attempt_id": evidence["attempt_id"], "plan_sha256": evidence["plan_sha256"]}
    else:
        assert evidence["verdict"] == "refused"
        assert not (peer.repo / PLAN).exists()


@pytest.mark.parametrize("field", ["attempt_id", "plan_sha256", "roadmap", "phase", "action", "status"])
def test_planned_ledger_readback_ignores_lookalike(tmp_path, field):
    peer, policy, package = setup(tmp_path)
    append = events._append_jsonl

    def write(path, payload):
        if payload["action"] == "executor.closeout" and payload["status"] == "planned":
            payload = json.loads(json.dumps(payload))
            if field in ("attempt_id", "plan_sha256"):
                payload["metadata"]["pi_plan_closeout"][field] = "other"
            else:
                payload[field] = "other"
            append(path, payload)
            raise OSError("closeout not written")
        append(path, payload)

    with patch.object(events, "_append_jsonl", write), pytest.raises(OSError, match="closeout not written"):
        run_fixture(peer, target_for(peer, policy, package))
    assert not (peer.repo / PLAN).exists()
    assert all(a["pi_plan_acceptance"]["verdict"] == "refused" for a in artifacts(peer))


@pytest.mark.parametrize("read_error", [OSError, ValueError, KeyboardInterrupt])
def test_planned_ledger_indeterminate_retains_plan(tmp_path, read_error):
    peer, policy, package = setup(tmp_path)
    append = events._append_jsonl
    failure = OSError("closeout write uncertain")
    with patch.object(runner, "read_events", wraps=read_events) as read:
        def write(path, payload):
            if payload["action"] == "executor.closeout" and payload["status"] == "planned":
                read.side_effect = read_error("cannot read ledger")
                raise failure
            append(path, payload)

        with patch.object(events, "_append_jsonl", write), pytest.raises(OSError) as caught:
            run_fixture(peer, target_for(peer, policy, package))
    assert caught.value is failure
    assert (peer.repo / PLAN).read_bytes() == plan_bytes(peer.roadmap)
    launch, terminal = artifacts(peer)
    assert launch["pi_plan_acceptance"] == terminal["pi_plan_acceptance"]
    assert launch["pi_plan_acceptance"]["verdict"] == "indeterminate"
    with pytest.raises(ValueError, match="Pi publication"):
        runner.reconcile(peer.repo, peer.roadmap)
    assert terminal["terminal_status"] == "blocked"
    assert "ledger" in terminal["next_action"]
    assert peer.spawn.count("node") == 1


@pytest.mark.parametrize("secondary", ["rollback", "receipts"])
def test_planned_ledger_recovery_keeps_original_error(tmp_path, secondary):
    peer, policy, package = setup(tmp_path)
    persist = runner._persist_pi_plan_acceptance
    failure = OSError("initial receipt failure")

    def fail_write(artifacts, summary, evidence):
        if evidence["verdict"] == "passed":
            raise failure
        if secondary == "receipts":
            raise ValueError("receipt write failed")
        return persist(artifacts, summary, evidence)

    with (
        patch.object(runner, "_persist_pi_plan_acceptance", fail_write),
        patch.object(thin.PiPlanRun, "rollback_publication", side_effect=OSError("rollback failed"))
        if secondary == "rollback" else contextlib.nullcontext(),
        pytest.raises(OSError) as caught,
    ):
        run_fixture(peer, target_for(peer, policy, package))
    assert caught.value is failure
    assert any(secondary in note for note in failure.__notes__)
    if secondary == "rollback":
        assert (peer.repo / PLAN).read_bytes() == plan_bytes(peer.roadmap)
        assert all(a["pi_plan_acceptance"]["verdict"] == "indeterminate" for a in artifacts(peer))
    else:
        assert not (peer.repo / PLAN).exists()


def test_event_failure_after_planned_closeout_preserves_acceptance(tmp_path):
    peer, policy, package = setup(tmp_path)
    append = runner.append_event
    closed = False

    def fail_next(repo, event):
        nonlocal closed
        if closed:
            raise OSError("synthetic later event failure")
        append(repo, event)
        closed = event.action == "executor.closeout" and event.status == "planned"

    with patch.object(runner, "append_event", fail_next):
        with pytest.raises(OSError, match="synthetic later event failure"):
            run_fixture(peer, target_for(peer, policy, package))
    assert (peer.repo / PLAN).read_bytes() == plan_bytes(peer.roadmap)
    assert any(e["action"] == "executor.closeout" and e["status"] == "planned" for e in read_events(peer.repo))
    launch, terminal = artifacts(peer)
    assert launch["pi_plan_acceptance"] == terminal["pi_plan_acceptance"]
    assert launch["pi_plan_acceptance"]["verdict"] == "passed"


def test_relay_overrun_still_verifies_deletion(tmp_path):
    peer, policy, package = setup(tmp_path)
    target = target_for(peer, policy, package)
    elapsed = 0
    monotonic = time.monotonic

    def overrun(*args, **kwargs):
        nonlocal elapsed
        target.relay(*args, **kwargs)
        elapsed = target.timeout_seconds + 1

    with patch.object(thin, "time", wraps=time) as clock:
        clock.monotonic.side_effect = lambda: monotonic() + elapsed
        _, results = run_fixture(peer, replace(target, relay=overrun))
    assert results[0].failed and not (peer.repo / PLAN).exists()
    assert sum(call[0] == "delete" for call in peer.calls) == 1
    assert tuple(peer.jobs) == (peer.foreign["name"],)
    record, = peer.repo.glob(".phase-loop/runs/*/pi-plan-recovery.json")
    assert json.loads(record.read_text())["state"] == "deleted"


def test_unexpected_relay_error_records_refusal(tmp_path):
    peer, policy, package = setup(tmp_path)

    def broken(*args, **kwargs):
        raise TypeError("synthetic private failure")

    _, results = run_fixture(peer, replace(target_for(peer, policy, package), relay=broken))
    assert results[0].failed and "synthetic private" not in results[0].output
    assert not (peer.repo / PLAN).exists()
    assert all(a["pi_plan_acceptance"]["verdict"] == "refused" for a in artifacts(peer))


def test_zero_exit_contract_blocker_rolls_back_plan(tmp_path):
    peer, policy, package = setup(tmp_path)
    blocker = dict(human_required=False, blocker_class="contract_bug",
                   blocker_summary="synthetic contract failure", required_human_inputs=())
    with patch.object(runner, "_launch_contract_blocker", return_value=blocker):
        snapshot, results = run_fixture(peer, target_for(peer, policy, package))
    assert results[0].returncode == 0 and snapshot.phases[ALIAS] == "blocked"
    assert not thin.intent_path(peer.repo, peer.roadmap).exists()
    assert not (peer.repo / PLAN).exists()
    assert all(a["pi_plan_acceptance"]["verdict"] == "refused" for a in artifacts(peer))


def test_acceptance_write_failure_has_no_planned_event(tmp_path):
    peer, policy, package = setup(tmp_path)
    persist = runner._persist_pi_plan_acceptance

    def fail_after_write(artifacts, summary, evidence):
        written = persist(artifacts, summary, evidence)
        if evidence["verdict"] == "passed":
            raise OSError("synthetic acceptance write failure")
        return written

    with patch.object(runner, "_persist_pi_plan_acceptance", fail_after_write):
        with pytest.raises(OSError, match="synthetic acceptance write failure"):
            run_fixture(peer, target_for(peer, policy, package))
    assert not (peer.repo / PLAN).exists()
    assert not any(e["status"] == "planned" for e in read_events(peer.repo))
    assert not any(a.get("pi_plan_acceptance", {}).get("verdict") == "passed" for a in artifacts(peer))


if __name__ == "__main__":
    assert sys.flags.isolated and sys.dont_write_bytecode and "PYTHONPATH" not in os.environ
    assert Path(thin.__file__).resolve().is_relative_to(Path(sysconfig.get_path("purelib")).resolve())
    with tempfile.TemporaryDirectory(prefix="scripted-pi-plan-") as directory:
        peer, policy, package = setup(Path(directory))
        print(json.dumps(assert_accepted(peer, target_for(peer, policy, package)), sort_keys=True))
