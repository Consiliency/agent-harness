"""agent-harness#1001: president rung launches run under the review seats' isolation.

Every non-native rung launch goes through egress isolation, a single-use broker
capability carrying the PRESIDENT operation, and the real ``ParentUnixBroker``; under
``heartbeat_only`` it runs with a ``_ReviewMonitor`` (no model-thinking deadline, no
silence kill). The provider transport is observed at ``PresidentInvoke._transport``,
which sits INSIDE the broker (not part of the injected-seam predicate), so the broker,
egress and lease below are all real.

Not part of the PRESROUTE SL-0 frozen corpus.
"""
from __future__ import annotations

import contextlib
import json
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from phase_loop_runtime import panel_invoker, president_adapter, sandbox_egress
from phase_loop_runtime.advisor_board import backing
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD

@pytest.fixture(autouse=True)
def _pin_claude_tui_route(monkeypatch):
    """These tests assert the PTY TUI route; the default is now headless print (Stage 1b)."""
    monkeypatch.setenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", "tui")


@pytest.fixture(autouse=True)
def _terminal_fixture_owner(monkeypatch, request):
    from contextlib import contextmanager
    command_profile = panel_invoker._seat_command_profile
    if request.node.name.startswith(('test_terminal_nonconforming', 'test_cancel_wins')):
        request.getfixturevalue('owned_review_network')

    @contextmanager
    def profile(command, *, cwd, outputs=(), **kwargs):
        with command_profile(command, cwd=cwd,
                             outputs=(*outputs, Path(cwd) / 'terminal-written', Path(cwd) / 'owned.jsonl'),
                             **kwargs) as owned:
            yield owned

    monkeypatch.setattr(panel_invoker, '_seat_command_profile', profile)


RULING = "FINDING F001: DEFERRED — ok\nFORCING DECISION: LAND"
# fable = the Claude rung outside Claude Code (base_env={} here), brokered like the rest.
PROVIDER_RUNGS = ("sol", "fable", "grok", "gemini")


@pytest.mark.parametrize("bound", [None, 0, -1, float("inf"), float("nan"), 1801])
def test_seats_firstseat_president_bound_validation(bound):
    with pytest.raises(ValueError):
        president_adapter.PresidentInvoke(DEFAULT_BOARD, no_output_bound_s=bound)


def test_the_silence_bound_ends_a_check_that_holds_the_latch(monkeypatch):
    """A launch holds the latch while its CLI is checked, and the timeout must cancel that
    latch. The check has to be ended first, or it goes on to start its next command."""
    from phase_loop_runtime.seat_provider_compatibility import CompatibilityUnavailable, Discovery

    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, no_output_bound_s=0.05)
    ended = []

    def transport(*args, latch, **kwargs):
        def launch():
            discovery, limit = Discovery(cancel=None), time.monotonic() + 3
            try:
                while time.monotonic() < limit:
                    discovery.remaining()
                    time.sleep(0.01)
            except CompatibilityUnavailable as exc:
                ended.append(exc.reason)
                raise panel_invoker._ReviewOperationCancelled("review_operation_cancelled") from None
            ended.append("outlived the bound")
        latch.launch(launch)

    monkeypatch.setattr(seam, "_transport", transport)
    assert seam._supervise_transport() == (124, "", "president_attempt_timed_out")
    assert ended == ["cancelled"]


@pytest.mark.parametrize("policy", ["bounded", "heartbeat_only"])
def test_seats_firstseat_president_controlled_clock(tmp_path, monkeypatch, policy):
    from types import SimpleNamespace
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    clock = [100.0]
    monkeypatch.setattr(president_adapter, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    entered, release, late = threading.Event(), threading.Event(), threading.Event()
    def transport(*a, **kw):
        entered.set()
        while not release.wait(0.01) and not getattr(kw["latch"], "_cancelled", False):
            pass
        late.set()
        return 0, RULING, ""
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, monitoring_policy=policy, no_output_bound_s=10)
    monkeypatch.setattr(seam, "_transport", transport)
    result = []
    worker = threading.Thread(target=lambda: result.append(seam._supervise_transport()))
    worker.start()
    assert entered.wait(1)
    clock[0] += 1000
    if policy == "bounded":
        worker.join(1)
        assert result == [(124, "", "president_attempt_timed_out")]
        release.set()
        assert late.wait(1)
        assert result == [(124, "", "president_attempt_timed_out")]
    else:
        assert not result and worker.is_alive()
        release.set()
        worker.join(1)
        assert result == [(0, RULING, "")]


@pytest.mark.parametrize("rung", ["fable", "absent"])
def test_seats_firstseat_president_native_and_missing_records(tmp_path, monkeypatch, rung):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(panel_invoker, "_under_claude_code", lambda *a: True)
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, base_env={})
    result = seam(rung, "fixture-token-in-prompt")
    assert result["status"] == ("native_fill_deferred" if rung == "fable" else "unavailable")
    records = list((tmp_path / "state").rglob("*.json"))
    assert len(records) == 2
    assert all("fixture-token" not in p.read_text() for p in records)
    assert {json.loads(p.read_text())["event"] for p in records} == {"start", "terminal"}


def test_seats_firstseat_president_quiescence(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, no_output_bound_s=0.01)
    def transport(**kw):
        entered.set()
        while not release.wait(0.01) and not kw["latch"].cancelled:
            pass
        return 0, RULING, ""
    monkeypatch.setattr(seam, "_transport", transport)
    class Latch:
        cancelled = False
        def cancel(self): self.cancelled = True
        def is_quiescent(self): return False
    latch = Latch()
    try:
        with pytest.raises(RuntimeError, match="did not quiesce"):
            seam._supervise_transport(latch=latch)
        assert entered.is_set() and latch.cancelled
    finally:
        release.set()


@pytest.mark.parametrize("fatal", [None, "ProviderProcessGroupQuiescenceError", "GeminiQuiescenceError"])
def test_bounded_president_cancellation_ends_provider_discovery(tmp_path, monkeypatch, fatal):
    """A cancel during the Gemini help probe ends it and starts no ruling process. If the
    probe then cannot be proven gone, the caller sees that and not a clean cancellation."""
    from contextlib import nullcontext

    from phase_loop_runtime import agy_integrity, agy_qualification, gemini_heartbeat, seat_resource_caps

    cancel, probing = threading.Event(), threading.Event()
    waited, spawned = [], []

    def help_probe(*args, discovery, **kwargs):
        start = time.monotonic()
        probing.set()
        try:
            while time.monotonic() < start + 10:
                if fatal and cancel.is_set():
                    time.sleep(0.3)  # The canceller is waiting for this launch by now.
                    owner = panel_invoker if hasattr(panel_invoker, fatal) else gemini_heartbeat
                    raise getattr(owner, fatal)("probe not proven gone")
                discovery.remaining()
                time.sleep(0.01)
        finally:
            waited.append(time.monotonic() - start)

    monkeypatch.setattr(president_adapter, "_president_agy_environment", nullcontext)
    monkeypatch.setattr(panel_invoker, "_broker_leg_env", lambda *a: {"HOME": str(tmp_path)})
    monkeypatch.setattr(panel_invoker, "_seat_provider_source", lambda *a: ("gemini", str(tmp_path / "agy")))
    monkeypatch.setattr(panel_invoker, "_await_gemini_login", lambda *a, **kw: 0)
    monkeypatch.setattr(panel_invoker, "_gemini_credential_fresh", lambda *a: True)
    monkeypatch.setattr(panel_invoker, "_seat_credential", lambda *a: b"{}")
    monkeypatch.setattr(agy_integrity, "admit_for_seat",
                        lambda *a, **kw: gemini_heartbeat.VerifiedImage.from_bytes(b"fixture"))
    monkeypatch.setattr(agy_qualification, "_HELP_MEMO", {})
    monkeypatch.setattr(agy_qualification, "_run_help", help_probe)
    monkeypatch.setattr(panel_invoker, "_filtered_holder_namespace", lambda: 1)
    monkeypatch.setattr(panel_invoker, "_seat_owner", lambda *a, **kw: [])
    monkeypatch.setattr(panel_invoker, "_compose_launch_prefix", lambda *a, **kw: [])
    monkeypatch.setattr(panel_invoker, "_probes_seat", lambda *a: False)
    monkeypatch.setattr(seat_resource_caps, "capped_popen", lambda *a, **kw: spawned.append(a))
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, base_env={}, cancel_event=cancel)
    canceller = threading.Thread(target=lambda: (probing.wait(10), cancel.set()))
    token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(("fixture",))
    canceller.start()
    try:
        with pytest.raises(panel_invoker.ProviderProcessGroupQuiescenceError if fatal
                           else president_adapter.PresidentPolicyError,
                           match="probe not proven gone" if fatal else "cancelled"):
            seam._supervise_transport("gemini", "model", "prompt", tmp_path, tmp_path)
    finally:
        panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)
        canceller.join()
    assert waited and waited[0] < 2 and not spawned
    assert panel_invoker._BOARD_CANCEL.get() is None


@pytest.mark.parametrize("rung", PROVIDER_RUNGS)
@pytest.mark.parametrize("policy", ["bounded", "heartbeat_only"])
def test_seats_firstseat_president_start_and_terminal(tmp_path, monkeypatch, rung, policy):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(president_adapter, "_injected_president_seam", lambda: True)
    auth = type("Authorization", (), {"routes": dict((x, "fixture") for x in
                             ("claude", "codex", "grok", "gemini"))})()
    monkeypatch.setattr(backing, "prepare_president_isolation_authorization", lambda *a, **k: auth)
    monkeypatch.setattr(backing, "revalidate_president_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(backing, "close_president_isolation_authorization", lambda *a: None)
    entered, release = threading.Event(), threading.Event()
    def transport(self, *a, **k):
        entered.set()
        while not release.wait(0.01) and not getattr(k["latch"], "_cancelled", False):
            pass
        return 0, RULING, ""
    monkeypatch.setattr(president_adapter.PresidentInvoke, "_transport", transport)
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, base_env={},
        monitoring_policy=policy, no_output_bound_s=0.05)
    # The heartbeat route keeps the real adapter entry while this test supplies
    # its outer broker, so no host qualification is needed for the control.
    monkeypatch.setattr(seam, "_launch_brokered", lambda rung, h, m, p, auth:
                        seam._supervise_transport(h, m, p, tmp_path, tmp_path))
    result = {}
    worker = threading.Thread(target=lambda: result.update(seam(rung, "fixture")))
    worker.start()
    assert entered.wait(1)
    starts = list((tmp_path / "state").rglob("*-start.json"))
    assert len(starts) == 1
    start = json.loads(starts[0].read_text())
    assert start["event"] == "start"
    time.sleep(0.15)
    if policy == "bounded":
        worker.join(1)
        assert result["code"] == "president_attempt_timed_out"
    else:
        assert worker.is_alive()
    release.set()
    worker.join(1)
    assert not worker.is_alive()
    terminals = list((tmp_path / "state").rglob("*-terminal.json"))
    assert len(terminals) == 1
    assert json.loads(terminals[0].read_text())["attempt_id"] == start["attempt_id"]
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in starts + terminals)


@pytest.mark.parametrize("rung", PROVIDER_RUNGS)
@pytest.mark.parametrize("chatty", [False, True])
def test_seats_firstseat_president_broker_progress(tmp_path, monkeypatch, rung, chatty):
    import os
    import sys
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(president_adapter, "_injected_president_seam", lambda: False)
    monkeypatch.setattr(sandbox_egress, "isolated_network",
                        lambda **kw: contextlib.nullcontext(["fixture"]))
    monkeypatch.setattr(panel_invoker, "_seat_command_profile",
                        lambda cmd, **kw: contextlib.nullcontext((cmd, None)))
    def launch(cmd, **kw):
        return subprocess.Popen(cmd, cwd=kw["cwd"], env=kw["env"], stdin=kw["stdin"],
            stdout=kw["stdout"], stderr=kw["stderr"], start_new_session=True)
    monkeypatch.setattr(panel_invoker, "launch_owned", launch)
    source = ("import time\nfor i in range(30):\n print('progress', flush=True)\n time.sleep(.03)"
              if chatty else "import time; time.sleep(30)")
    completed = []
    def transport(self, *a, **kw):
        try:
            run = panel_invoker._run_leg_with_liveness([sys.executable, "-c", source],
                cwd=tmp_path, env=dict(os.environ), deadline_s=10,
                quiescence_latch=kw["latch"])
            return run.returncode, RULING if chatty else "", run.stderr
        finally:
            completed.append(True)
    monkeypatch.setattr(president_adapter.PresidentInvoke, "_transport", transport)
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, repo_dir=_git_repo(tmp_path),
        base_env={}, no_output_bound_s=5)
    result = seam(rung, "F001: [x] y")
    assert completed == [True]
    assert result["status"] == ("ok" if chatty else "failed")
    if not chatty:
        assert result["code"] == "president_attempt_timed_out"
    terminal = json.loads(next((tmp_path / "state").rglob("*-terminal.json")).read_text())
    assert terminal["status"] == ("ok" if chatty else "timed_out")


def test_seats_firstseat_president_tui_open_turn_resets_clock(tmp_path, monkeypatch):
    import os
    import sys

    monkeypatch.setattr(panel_invoker, "_seat_command_profile", lambda command, **kw:
        contextlib.nullcontext((command, panel_invoker.SeatProfile(env=kw["env"]))))
    launched = []
    def launch(command, *, profile, role, qualification_deadline_at, preflight_cancel, **kw):
        assert kw.pop("seat_caps").startswith("president:claude:")
        kw.update(stdin=profile.terminal_fd, stdout=profile.terminal_fd, stderr=profile.terminal_fd)
        proc = subprocess.Popen(command, **kw)
        launched.append(proc)
        return proc
    monkeypatch.setattr(panel_invoker, "launch_owned", launch)
    source = r'''
import json, sys, time
from pathlib import Path
transcript = Path("claude-" + sys.argv[1] + ".jsonl")
started = time.monotonic()
for i in range(30):
    transcript.write_text(json.dumps({"type": "assistant", "uuid": "fixture-record",
        "message": {"id": "fixture-message", "role": "assistant", "stop_reason": None,
                    "content": [{"type": "text", "text": "An open turn " + str(i)}]}}) + "\n")
    print("Novel provider progress line " + chr(65 + i) * 20, flush=True)
    time.sleep(.05)
Path("stream-duration").write_text(str(time.monotonic() - started))
'''
    monkeypatch.setattr(panel_invoker, "_broker_claude_tui_command", lambda **kw:
        [sys.executable, "-c", source, kw["session_id"]])
    # Keep the real transport, Claude adapter, session reader and transcript classifier.
    outcomes = []
    classify = panel_invoker._claude_transcript_outcome
    def observe(*args, **kwargs):
        outcome = classify(*args, **kwargs)
        outcomes.append(outcome)
        return outcome
    monkeypatch.setattr(panel_invoker, "_claude_transcript_outcome", observe)
    monkeypatch.setattr(panel_invoker, "_CLAUDE_TUI_TRANSCRIPT_INTERVAL_S", .05)
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, base_env=dict(os.environ), no_output_bound_s=.8)
    result = seam._supervise_transport("claude", "fixture", "rule on F001", tmp_path, tmp_path)
    assert result[0] is not president_adapter._ATTEMPT_TIMED_OUT, result
    assert len(launched) == 1, result
    assert float((tmp_path / "stream-duration").read_text()) >= 1
    assert outcomes and all(not outcome.text and not outcome.ended for outcome in outcomes)
    assert len(launched) == 1 and launched[0].poll() is not None


def test_seats_firstseat_president_policy_and_provider_exit(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    with pytest.raises(ValueError):
        president_adapter.PresidentInvoke(DEFAULT_BOARD, monitoring_policy="other")
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, monitoring_policy="heartbeat_only")
    monkeypatch.setattr(seam, "_launch_brokered", lambda *a: (124, "", ""))
    monkeypatch.setattr(backing, "prepare_president_isolation_authorization",
        lambda *a, **kw: type("Authorization", (), {"routes": {"grok": "fixture"}})())
    monkeypatch.setattr(backing, "revalidate_president_isolation_authorization", lambda *a, **kw: None)
    monkeypatch.setattr(backing, "close_president_isolation_authorization", lambda *a: None)
    assert seam("grok", "fixture")["code"] == "president_invocation_failed"


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "README.md").write_text("repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture",
                    "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
    return repo


needs_egress = pytest.mark.skipif(
    not sandbox_egress.egress_isolation_available(),
    reason="this host cannot enforce egress isolation (sandbox_egress.egress_isolation_available() is False)",
)


def _observe(seen: list[dict[str, object]]):
    def transport(self, harness, route_model, prompt, stage, out_dir, *, monitor=None, latch=None):
        seen.append({
            "harness": harness,
            "monitor": monitor,
            "latch": latch,
            "prefix": tuple(panel_invoker._EGRESS_LAUNCH_PREFIX.get()),
            "thread": threading.current_thread().name,
            "stage": sorted(p.name for p in stage.iterdir()),
        })
        return 0, RULING, ""
    return transport


@needs_egress
@pytest.mark.parametrize("rung", PROVIDER_RUNGS)
def test_a_heartbeat_rung_launches_under_monitor_broker_and_egress(tmp_path, rung):
    repo = _git_repo(tmp_path)
    seen: list[dict[str, object]] = []
    brokers: list[backing.ParentUnixBroker] = []
    real_broker = backing.ParentUnixBroker

    def spy_broker(leg, **kwargs):
        broker = real_broker(leg, **kwargs)
        brokers.append(broker)
        return broker

    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)), patch.object(
        backing, "ParentUnixBroker", spy_broker
    ):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(repo), stream_dir=tmp_path / "stream",
            base_env={}, monitoring_policy="heartbeat_only",
        )
        response = seam(rung, "F001: [x] the lock is never released")
    assert response["status"] == "ok" and response["text"] == RULING
    assert len(seen) == 1 and len(brokers) == 1
    observed = seen[0]
    monitor = observed["monitor"]
    # heartbeat: a monitor, no model deadline, no silence deadline
    assert isinstance(monitor, panel_invoker._ReviewMonitor)
    assert monitor.record["model_deadline_s"] is None and monitor.record["silence_deadline_s"] is None
    # isolation: a non-empty egress prefix reached the transport, inside the broker
    assert observed["prefix"], "the rung launched without an egress prefix"
    assert observed["latch"] is not None
    # the broker's capability carries the PRESIDENT operation, never the review one
    leg = brokers[0].authorization
    assert leg.operation == backing.PRESIDENT_OPERATION_V1
    assert leg.monitoring_policy == "heartbeat_only"
    assert brokers[0].evidence["child_quiescent"] is True
    # the monitor record is filed under the stream
    assert list((tmp_path / "stream" / "president-monitoring").rglob("rung-*.json"))


@needs_egress
def test_a_bounded_rung_is_brokered_and_isolated_too(tmp_path):
    repo = _git_repo(tmp_path)
    seen: list[dict[str, object]] = []
    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(repo), base_env={}, monitoring_policy="bounded",
        )
        response = seam("grok", "F001: [x] y")
    assert response["status"] == "ok"
    assert seen[0]["monitor"] is None and seen[0]["prefix"]


def test_no_canonical_repository_is_a_typed_refusal_before_any_launch(tmp_path):
    seen: list[dict[str, object]] = []
    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(tmp_path / "not-a-repo"), base_env={},
            monitoring_policy="heartbeat_only",
        )
        response = seam("sol", "F001: [x] y")
    assert seen == []
    assert response["status"] == "failed" and response["code"] == "president_invocation_failed"
    assert "canonical repository" in response["detail"]


def test_unavailable_egress_is_a_typed_refusal_before_any_launch(tmp_path, monkeypatch):
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL", raising=False)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: False)
    repo = _git_repo(tmp_path)
    seen: list[dict[str, object]] = []
    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(repo), base_env={}, monitoring_policy="heartbeat_only",
        )
        response = seam("grok", "F001: [x] y")
    assert seen == []
    assert response["status"] == "failed"
    assert "egress" in response["detail"].lower()


@needs_egress
def test_a_cancelled_operation_never_launches(tmp_path):
    repo = _git_repo(tmp_path)
    seen: list[dict[str, object]] = []
    cancel = threading.Event()
    cancel.set()
    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(repo), base_env={}, monitoring_policy="heartbeat_only",
        )
        seam.cancel_event = cancel
        with pytest.raises(panel_invoker.PresidentPolicyError) as excinfo:
            seam("grok", "F001: [x] y")
    assert seen == []
    # a cancelled operation stops the walk: a typed refusal, never a descent to the next rung
    assert excinfo.value.code == president_adapter.PRESIDENT_OPERATION_CANCELLED
    assert excinfo.value.code in panel_invoker._PRESIDENT_REFUSAL_CODES


def test_the_president_leg_capability_is_single_use_and_policy_bound(tmp_path):
    repo = _git_repo(tmp_path)
    brief = "F001: [x] y"
    auth = backing.prepare_president_isolation_authorization(
        DEFAULT_BOARD, brief, canonical_repo_authority=repo, monitoring_policy="heartbeat_only",
    )
    route = dict(auth.routes)["grok"]
    with pytest.raises(ValueError, match="not active"):
        backing.derive_president_leg_authorization(
            auth, DEFAULT_BOARD, brief, harness="grok", model=route, deadline_s=None,
            instructions_sha256="0" * 64, canonical_repo_authority=repo,
        )
    backing.activate_president_isolation_authorization(
        auth, DEFAULT_BOARD, brief, canonical_repo_authority=repo
    )
    with pytest.raises(ValueError, match="invalid HARDEN president leg authority"):
        backing.derive_president_leg_authorization(  # a deadline under heartbeat_only
            auth, DEFAULT_BOARD, brief, harness="grok", model=route, deadline_s=1800.0,
            instructions_sha256="0" * 64, canonical_repo_authority=repo,
        )
    leg = backing.derive_president_leg_authorization(
        auth, DEFAULT_BOARD, brief, harness="grok", model=route, deadline_s=None,
        instructions_sha256="0" * 64, canonical_repo_authority=repo,
    )
    assert leg.operation == backing.PRESIDENT_OPERATION_V1
    with pytest.raises(ValueError, match="already consumed"):
        backing.derive_president_leg_authorization(
            auth, DEFAULT_BOARD, brief, harness="grok", model=route, deadline_s=None,
            instructions_sha256="0" * 64, canonical_repo_authority=repo,
        )
    backing.close_president_isolation_authorization(auth)
    with pytest.raises(ValueError):
        backing.activate_president_isolation_authorization(
            auth, DEFAULT_BOARD, brief, canonical_repo_authority=repo
        )


def test_invoke_board_binds_its_operation_cancel_to_the_president_seam(tmp_path):
    # The board's cancellation reaches the president's heartbeat monitor.
    seen: dict[str, object] = {}
    real = president_adapter.build_president_invoke

    def capture(*args, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop after wiring")

    cancel = threading.Event()
    with patch.object(president_adapter, "build_president_invoke", capture):
        with pytest.raises(RuntimeError, match="stop after wiring"):
            panel_invoker.invoke_board(
                DEFAULT_BOARD, "artifact", landing_tier="production_code",
                base_env={"CLAUDECODE": "1"}, repo_dir=str(_git_repo(tmp_path)), cancel_event=cancel,
            )
    assert seen.get("cancel_event") is cancel
    assert real is president_adapter.build_president_invoke


@pytest.mark.parametrize("budget", [None, "96000"])
def test_claude_president_output_budget_survives_broker_env_filter(tmp_path, budget):
    base_env = {} if budget is None else {"CLAUDE_CODE_MAX_OUTPUT_TOKENS": budget}
    seen = {}

    def spy_session(**kwargs):
        seen.update(kwargs)
        return 0, RULING, "", ""

    seam = president_adapter.build_president_invoke(
        DEFAULT_BOARD, repo_dir=str(tmp_path), base_env=base_env,
    )
    with patch.object(panel_invoker, "_run_claude_tui_session", spy_session):
        seam._launch_claude("claude-opus-5-5", "F001: [x] y", tmp_path)
    command = seen["command"]
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == (budget or "128000")
    assert "CLAUDE_CODE_MAX_OUTPUT_TOKENS" not in seen["env"]


def test_the_claude_rung_hands_the_broker_latch_to_the_tui_session(tmp_path):
    # native seat r1 B1: the broker's stop path must reach the Claude process.
    latch = panel_invoker._ProviderQuiescenceLatch()
    monitor = panel_invoker._ReviewMonitor(tmp_path / "m.json", "t", 0, threading.Event())
    seen: dict[str, object] = {}

    def spy_session(**kwargs):
        seen.update(kwargs)
        return 0, RULING, "", ""

    seam = president_adapter.build_president_invoke(DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={})
    with patch.object(panel_invoker, "_run_claude_tui_session", spy_session):
        seam._launch_claude("claude-opus-5-5", "F001: [x] y", tmp_path, monitor=monitor, latch=latch)
    assert seen["quiescence_latch"] is latch and seen["review_monitor"] is monitor
    # and the brokered transport routes the latch to the Claude launch
    handed: dict[str, object] = {}

    def spy_launch(self, route, prompt, out_dir, *, monitor=None, latch=None):
        handed.update(monitor=monitor, latch=latch)
        return 0, RULING, ""

    with patch.object(president_adapter.PresidentInvoke, "_launch_claude", spy_launch):
        seam._transport("claude", "claude-opus-5-5", "F001: [x] y", tmp_path, tmp_path,
                        monitor=monitor, latch=latch)
    assert handed == {"monitor": monitor, "latch": latch}


@pytest.mark.parametrize("mode,stop_reason,expected_log", [
    ("president", "end_turn", "claude_tui_broker_terminal_nonconforming"),
    ("president", None, "review_operation_cancelled"),
    # agent-harness#1194 r3: a completed review turn without a verdict is a terminal outcome and
    # is handed back as it is (governed: a nonconforming review), never left waiting; this row
    # expected the leg to wait until cancelled.
    ("review", "end_turn", "claude_tui_broker_terminal_nonconforming"),
])
def test_terminal_nonconforming_claude_turn_reaches_president_reask(
    tmp_path, monkeypatch, mode, stop_reason, expected_log, live_seat_attempt,
):
    monkeypatch.setattr(panel_invoker, "_CLAUDE_TUI_SUBMIT_DELAY_S", .1)
    monkeypatch.setattr(panel_invoker, "_CLAUDE_TUI_READY_QUIESCENCE_S", .05)
    monkeypatch.setattr(panel_invoker, "_CLAUDE_TUI_TRANSCRIPT_INTERVAL_S", .05)
    cancel = threading.Event()
    monitor = panel_invoker._ReviewMonitor(tmp_path / "monitor.json", "fixture", 0, cancel)
    marker = tmp_path / "terminal-written"
    controller_fired = threading.Event()
    script = r'''
import json, os, sys, time, tty
from pathlib import Path
tty.setraw(0)
print("Claude Code ready for your message", flush=True)
wire = b""
while not wire.endswith(b"\x1bOM"):
    wire += os.read(0, 65536)
import re
session_id = sys.argv[sys.argv.index("--session-id") + 1]
slug = re.sub(r"[^A-Za-z0-9.-]", "-", os.getcwd())
journal = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / slug / (session_id + ".jsonl")
journal.write_text(json.dumps({"type": "assistant", "uuid": "fixture-record",
    "message": {"id": "fixture-message", "role": "assistant", "stop_reason": None if sys.argv[1] == "null" else sys.argv[1],
                "content": [{"type": "text", "text": "I think it is fine"}]}}) + "\n")
Path("terminal-written").write_text("ready")
while True: time.sleep(.1)
'''

    # agent-harness#1636: for a terminal row the controller is only a hang guard. The leg
    # notices the journal on its next poll (up to _CLAUDE_TUI_READ_INTERVAL_S) and then
    # reaps the seat before its last cancel re-check, about 0.3s with no load, so a short
    # guard let a CI scheduling hiccup turn the expected outcome into a cancel. Only the
    # row that must wait for the cancel keeps the short window.
    grace = .5 if expected_log == "review_operation_cancelled" else 30

    def cancel_if_not_returned():
        until = time.monotonic() + 5  # synthetic fixture startup only
        while (not marker.exists() or marker.stat().st_size == 0) and time.monotonic() < until:
            time.sleep(.01)
        if not cancel.wait(grace):
            controller_fired.set()
            cancel.set()

    controller = threading.Thread(target=cancel_if_not_returned)
    controller.start()
    launched = []
    real_launch = panel_invoker.launch_provider

    def capture_launch(*args, **kwargs):
        proc = real_launch(*args, **kwargs)
        launched.append(proc)
        return proc

    try:
        with patch.object(panel_invoker, "launch_provider", capture_launch):
            rc, text, log, _ = panel_invoker._run_claude_tui_session(
                command=["/usr/bin/python3", "-c", script, "null" if stop_reason is None else stop_reason],
                cwd=tmp_path, prompt="rule on F001", output_file=tmp_path / "president.txt",
                timeout_s=1, env={"PATH": "/usr/bin:/bin"}, mode=mode, backstop_s=1,
                review_monitor=monitor, allow_transcript_final=True,
                broker_transcript_path=tmp_path / "owned.jsonl",
            )
    finally:
        cancel.set()
        controller.join(5)
    assert marker.exists()
    assert len(launched) == 1 and launched[0].poll() is not None
    assert log == expected_log
    if expected_log == "claude_tui_broker_terminal_nonconforming":
        assert rc == 0 and text == "I think it is fine"
        assert not controller_fired.is_set()
    else:
        assert rc != 0


def test_the_seam_predicate_does_not_depend_on_import_order():
    # native seat r1 F1: the production launch site is captured in panel_invoker itself.
    assert panel_invoker._PRODUCTION_LAUNCH_PROVIDER is panel_invoker.launch_provider
    assert not president_adapter._injected_president_seam()
    with patch.object(panel_invoker, "launch_provider", lambda *a, **k: None):
        assert president_adapter._injected_president_seam()
    assert not president_adapter._injected_president_seam()


@needs_egress
@pytest.mark.parametrize("rung", PROVIDER_RUNGS)
def test_heartbeat_never_bypasses_the_broker_for_a_forwarding_launch_site(tmp_path, rung):
    # board r1 codex B1 / grok B1: a wrapper around launch_provider must not buy an
    # unbrokered, unmonitored heartbeat launch.
    repo = _git_repo(tmp_path)
    seen: list[dict[str, object]] = []
    real = panel_invoker.launch_provider
    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)), patch.object(
        panel_invoker, "launch_provider", lambda *a, **k: real(*a, **k)
    ):
        assert president_adapter._injected_president_seam()
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(repo), base_env={}, monitoring_policy="heartbeat_only",
        )
        response = seam(rung, "F001: [x] y")
    assert response["status"] == "ok"
    assert isinstance(seen[0]["monitor"], panel_invoker._ReviewMonitor) and seen[0]["prefix"]


def test_an_empty_egress_prefix_is_refused_even_when_egress_is_optional(tmp_path, monkeypatch):
    # board r1 codex B2: the authorization declares no network egress.
    from contextlib import contextmanager

    @contextmanager
    def no_namespace(*args, **kwargs):
        yield ()

    monkeypatch.setattr(sandbox_egress, "egress_required", lambda: False)
    monkeypatch.setattr(sandbox_egress, "isolated_network", no_namespace)
    repo = _git_repo(tmp_path)
    seen: list[dict[str, object]] = []
    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(repo), base_env={}, monitoring_policy="bounded",
        )
        response = seam("grok", "F001: [x] y")
    assert seen == []
    assert response["status"] == "failed" and "egress isolation unavailable" in response["detail"]


@pytest.mark.parametrize("policy", ["bounded", "heartbeat_only"])
def test_a_cancelled_operation_refuses_before_any_launch_under_either_policy(tmp_path, policy):
    # board r1 grok B2: bounded cancellation refuses too, typed, before any effect.
    seen: list[dict[str, object]] = []
    cancel = threading.Event()
    cancel.set()
    with patch.object(president_adapter.PresidentInvoke, "_transport", _observe(seen)):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(_git_repo(tmp_path)), base_env={},
            monitoring_policy=policy, cancel_event=cancel,
        )
        with pytest.raises(panel_invoker.PresidentPolicyError) as excinfo:
            seam("grok", "F001: [x] y")
    assert seen == [] and excinfo.value.code == president_adapter.PRESIDENT_OPERATION_CANCELLED


@pytest.mark.parametrize("policy", ["bounded", "heartbeat_only"])
def test_a_cancelled_operation_refuses_before_a_native_fill(tmp_path, policy):
    # board r2 codex B1: the native (Claude Code) Claude rung is behind the same guard.
    cancel = threading.Event()
    cancel.set()
    seam = president_adapter.build_president_invoke(
        DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={"CLAUDECODE": "1"},
        monitoring_policy=policy, cancel_event=cancel,
    )
    with pytest.raises(panel_invoker.PresidentPolicyError) as excinfo:
        seam("fable", "F001: [x] y")
    assert excinfo.value.code == president_adapter.PRESIDENT_OPERATION_CANCELLED
    assert [a.status for a in seam.attempts] == ["cancelled"]


def test_a_launch_ended_by_cancellation_is_a_cancellation_not_a_rung_failure(tmp_path):
    cancel = threading.Event()

    def cancelled_launch(self, rung, seat, harness, prompt):
        cancel.set()  # the board cancels while the rung runs
        return {"status": "failed", "code": "president_invocation_failed", "detail": "ended"}

    seam = president_adapter.build_president_invoke(
        DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={}, cancel_event=cancel,
    )
    with patch.object(president_adapter.PresidentInvoke, "_launch", cancelled_launch):
        with pytest.raises(panel_invoker.PresidentPolicyError) as excinfo:
            seam("grok", "F001: [x] y")
    assert excinfo.value.code == president_adapter.PRESIDENT_OPERATION_CANCELLED


_TERMINAL_CHILD = r'''
import json, os, sys, time, tty
from pathlib import Path
tty.setraw(0)
print("Claude Code ready for your message", flush=True)
wire = b""
while not wire.endswith(b"\x1bOM"):
    wire += os.read(0, 65536)
import re
session_id = sys.argv[sys.argv.index("--session-id") + 1]
slug = re.sub(r"[^A-Za-z0-9.-]", "-", os.getcwd())
journal = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / slug / (session_id + ".jsonl")
journal.write_text(json.dumps({"type": "assistant", "uuid": "fixture-record",
    "message": {"id": "fixture-message", "role": "assistant", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": sys.argv[2]}]}}) + "\n")
Path("terminal-written").write_text("ready")
if sys.argv[1] == "eof":
    sys.exit(0)  # the PTY hangs up; the read path sees EOF before the loop polls the process
if sys.argv[1] == "late-exit":
    time.sleep(.2)  # outlast any select already in flight, so a suppressed EOF cannot be seen
    sys.exit(0)
while True:
    time.sleep(.1)
'''


_NONCONFORMING = "I think it is fine"
_CONFORMING = "No blocking findings.\nFORCING DECISION: APPROVE"


def _run_terminal_child(tmp_path, monkeypatch, *, shape, interval_s, cancel_on_final_read,
                        text=_NONCONFORMING, suppress_eof=False):
    # agent-harness#1017 r1: pin the PTY-EOF nonconforming return and the cancellation
    # re-checks at the EOF and idle-poll broker-final sites.
    monkeypatch.setattr(panel_invoker, "_CLAUDE_TUI_SUBMIT_DELAY_S", .1)
    monkeypatch.setattr(panel_invoker, "_CLAUDE_TUI_READY_QUIESCENCE_S", .05)
    monkeypatch.setattr(panel_invoker, "_CLAUDE_TUI_TRANSCRIPT_INTERVAL_S", interval_s)
    cancel = threading.Event()
    monitor = panel_invoker._ReviewMonitor(tmp_path / "monitor.json", "fixture", 0, cancel)
    real_extract = panel_invoker._final_assistant_text_from_jsonl
    real_launch = panel_invoker.launch_provider
    launched = []

    def capture_launch(*args, **kwargs):
        proc = real_launch(*args, **kwargs)
        launched.append(proc)
        return proc

    def extract(path, *, require_terminal=False, **kwargs):
        final = real_extract(path, require_terminal=require_terminal, **kwargs)
        if cancel_on_final_read and require_terminal and final:
            cancel.set()  # cancellation lands during the final read
        return final

    marker = tmp_path / "terminal-written"
    real_select = panel_invoker.select.select

    def no_eof_after_terminal(readers, writers, errors, timeout):
        # Cap every real select at 10 ms; the "late-exit" child outlives that by 200 ms.
        if marker.exists() and marker.stat().st_size:
            time.sleep(.01)
            return [], [], []
        return real_select(readers, writers, errors, min(timeout, .01) if timeout else timeout)

    select_patch = (patch.object(panel_invoker.select, "select", no_eof_after_terminal)
                    if suppress_eof else contextlib.nullcontext())
    with select_patch, patch.object(panel_invoker, "_final_assistant_text_from_jsonl", extract), patch.object(
        panel_invoker, "launch_provider", capture_launch,
    ):
        from phase_loop_runtime.seat_resource_caps import _seat_scope

        with _seat_scope("test:president-terminal-child"):
            result = panel_invoker._run_claude_tui_session(
                command=["/usr/bin/python3", "-c", _TERMINAL_CHILD, shape, text], cwd=tmp_path, prompt="rule on F001",
                output_file=tmp_path / "president.txt", timeout_s=10, env={"PATH": "/usr/bin:/bin"},
                mode="president", backstop_s=10, review_monitor=monitor,
                allow_transcript_final=True, broker_transcript_path=tmp_path / "owned.jsonl",
            )
    assert (tmp_path / "terminal-written").exists()
    assert len(launched) == 1 and launched[0].poll() is not None  # reaped
    return result


def test_terminal_nonconforming_turn_is_returned_at_pty_eof(tmp_path, monkeypatch):
    rc, text, log, _ = _run_terminal_child(
        tmp_path, monkeypatch, shape="eof", interval_s=60, cancel_on_final_read=False)
    assert (rc, text, log) == (0, "I think it is fine", "claude_tui_broker_terminal_nonconforming")


@pytest.mark.parametrize("answer", [_NONCONFORMING, _CONFORMING])
def test_cancel_wins_over_a_terminal_turn_at_pty_eof(tmp_path, monkeypatch, answer):
    rc, text, log, _ = _run_terminal_child(
        tmp_path, monkeypatch, shape="eof", interval_s=60, cancel_on_final_read=True, text=answer)
    assert rc != 0 and text == "" and log == "review_operation_cancelled", (rc, text, log)


@pytest.mark.parametrize("answer", [_NONCONFORMING, _CONFORMING])
def test_cancel_wins_over_a_terminal_turn_at_idle_poll(tmp_path, monkeypatch, answer):
    rc, text, log, _ = _run_terminal_child(
        tmp_path, monkeypatch, shape="alive", interval_s=.05, cancel_on_final_read=True, text=answer)
    assert rc != 0 and text == "" and log == "review_operation_cancelled", (rc, text, log)


def test_terminal_nonconforming_turn_is_returned_at_process_exit(tmp_path, monkeypatch):
    # agent-harness#1017 r2: with PTY EOF suppressed and the transcript interval long, only the
    # process-exit site can see the completed nonconforming turn.
    rc, text, log, _ = _run_terminal_child(
        tmp_path, monkeypatch, shape="late-exit", interval_s=60, cancel_on_final_read=False,
        suppress_eof=True)
    assert (rc, text, log) == (0, "I think it is fine", "claude_tui_broker_terminal_nonconforming")


@pytest.mark.parametrize("answer", [_NONCONFORMING, _CONFORMING])
def test_cancel_wins_over_a_terminal_turn_at_process_exit(tmp_path, monkeypatch, answer):
    # agent-harness#1017 r4: replaces the original process-exit cancel test, whose uncapped
    # select and 50 ms child could route through EOF. EOF is suppressed; the child exits late.
    rc, text, log, _ = _run_terminal_child(
        tmp_path, monkeypatch, shape="late-exit", interval_s=60, cancel_on_final_read=True,
        text=answer, suppress_eof=True)
    assert rc != 0 and text == "" and log == "review_operation_cancelled", (rc, text, log)


@pytest.mark.parametrize("policy", ["bounded", "heartbeat_only"])
def test_a_president_teardown_failure_survives_a_cleanup_error(tmp_path, monkeypatch, policy):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(panel_invoker, "_under_claude_code", lambda *a: False)
    seam = president_adapter.PresidentInvoke(DEFAULT_BOARD, base_env={}, monitoring_policy=policy)

    def fail(*args, **kwargs):
        try:
            raise panel_invoker.gemini_heartbeat.GeminiQuiescenceError("not proven gone")
        finally:
            raise OSError("cleanup")

    monkeypatch.setattr(seam, "_transport", fail)
    if policy == "bounded":
        with pytest.raises(panel_invoker.ProviderProcessGroupQuiescenceError, match="not proven gone"):
            seam._supervise_transport()
    monkeypatch.setattr(seam, "_launch", fail)
    with pytest.raises(panel_invoker.ProviderProcessGroupQuiescenceError, match="not proven gone"):
        seam("fable", "fixture")
    record, = [json.loads(p.read_text()) for p in (tmp_path / "state").rglob("*-terminal.json")]
    assert record["code"] == "president_quiescence_unproven"
