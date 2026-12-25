"""Operator policy must refuse before effects and survive unknown silence."""
from dataclasses import replace
from contextlib import contextmanager
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime.advisor_board import backing
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD
from phase_loop_runtime import panel_invoker as panel
from phase_loop_runtime import seat_jail


@pytest.fixture(autouse=True)
def _direct_review_owner(request, tmp_path, monkeypatch):
    broker = request.node.originalname in {
        'test_public_board_real_broker_and_fixture_cli',
        'test_bounded_broker_expiry_returns_leg_after_successful_cleanup',
    }
    direct = {
        'test_silent_real_child_survives_old_deadline_and_stall',
        'test_silent_real_child_cancellation_reaps_namespace',
        'test_heartbeat_tui_survives_silence',
        'test_virtual_clock_crosses_multiple_old_backstops',
        'test_monitor_write_failure_is_reported_and_child_reaped',
        'test_owner_wrapper_provides_native_runtime_random_device',
        'test_real_output_is_observed_then_silence_is_unknown',
        'test_tui_animation_does_not_keep_progress_observed',
        'test_cpu_activity_is_not_reported_as_genuine_output',
        'test_heartbeat_launch_executes_prefix_and_provider',
    }
    if request.node.originalname not in direct and not broker:
        return
    if request.node.originalname in direct:
        request.getfixturevalue("live_seat_attempt")
    if not broker and request.node.originalname != 'test_heartbeat_launch_executes_prefix_and_provider':
        request.getfixturevalue('owned_review_network')
    if broker:
        from .brokered_codex_control import use_unregistered_codex_broker
        use_unregistered_codex_broker(monkeypatch)
        home = tmp_path / 'operator'
        (home / '.codex').mkdir(parents=True)
        auth = home / '.codex/auth.json'
        auth.write_text('{"tokens":{"access_token":"synthetic-access-token"}}')
        auth.chmod(0o600)
        monkeypatch.setenv('HOME', str(home))
        monkeypatch.setenv('CODEX_HOME', str(auth.parent))
        monkeypatch.setattr(panel, '_PROVIDER_SEARCH_PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    names = {
        'test_heartbeat_tui_survives_silence': ('native-completed',),
        'test_virtual_clock_crosses_multiple_old_backstops': ('release',),
        'test_real_output_is_observed_then_silence_is_unknown': ('silence-observed',),
        'test_tui_animation_does_not_keep_progress_observed': ('go', 'done', 'stage'),
        'test_heartbeat_launch_executes_prefix_and_provider': ('provider-ran',),
        'test_public_board_real_broker_and_fixture_cli': ('attempts',),
        'test_bounded_broker_expiry_returns_leg_after_successful_cleanup': ('provider-pid',),
    }.get(request.node.originalname, ())
    outputs = tuple(panel._precreate_seat_output(tmp_path / name) for name in names)
    original = panel._seat_command_profile

    @contextmanager
    def profile(command, **kwargs):
        kwargs['outputs'] = (*kwargs.get('outputs', ()), *outputs)
        with original(command, **kwargs) as result:
            yield result

    monkeypatch.setattr(panel, '_seat_command_profile', profile)


def supported_board():
    return replace(DEFAULT_BOARD, seats=tuple(
        seat for seat in DEFAULT_BOARD.seats if seat.harness != "gemini"
    ))


@contextmanager
def owned_process(command, *, cwd, **kwargs):
    with panel._seat_command_profile(command, cwd=cwd, env=os.environ) as (command, profile):
        with panel.launch_owned(command, role=panel.SeatLaunchRole.PROVIDER_REVIEW,
                                profile=profile, cwd=cwd, env=os.environ, **kwargs) as process:
            yield process


def test_heartbeat_default_board_refuses_before_effects(monkeypatch):
    monkeypatch.setenv("PATH", "/missing-gemini-capability")
    monkeypatch.setattr(panel, '_PROVIDER_SEARCH_PATH', '/missing-gemini-capability')
    def forbidden(*args, **kwargs):
        pytest.fail("policy refusal reached an effect")
    monkeypatch.setattr(panel, "default_matrix", forbidden)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", forbidden)
    result = panel.invoke_board(DEFAULT_BOARD, "private input", monitoring_policy="heartbeat_only")
    assert len(result.legs) == len(DEFAULT_BOARD.seats)
    assert all(leg.status == "UNAVAILABLE" for leg in result.legs)
    assert all("gemini" in leg.detail for leg in result.legs)


@pytest.mark.parametrize("timeout", [0, -1, 1800, float("inf"), float("nan")])
def test_heartbeat_timeout_conflict_is_pure(timeout, monkeypatch):
    monkeypatch.setattr(panel, "default_matrix", lambda **kw: pytest.fail("availability probe"))
    result = panel.invoke_board(supported_board(), "input", monitoring_policy="heartbeat_only",
                                timeouts_by_leg={"codex": timeout})
    assert all(leg.status == "UNAVAILABLE" and "timeout" in leg.detail for leg in result.legs)


def test_resolved_policy_is_explicit():
    policy = backing.resolve_review_monitoring_policy("heartbeat_only", supported_board())
    assert policy.model_deadline_s is None
    assert policy.admission_window_s == 10
    assert policy.requested == policy.effective == "heartbeat_only"
    with pytest.raises(ValueError):
        backing.resolve_review_monitoring_policy("infinity", supported_board())


def test_silent_real_child_survives_old_deadline_and_stall(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "_LEG_LIVENESS_READ_INTERVAL_S", .02)
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    result = panel._run_leg_with_liveness(
        ["/usr/bin/python3", "-c", "import time; time.sleep(.35); print('complete')"],
        cwd=tmp_path, env=os.environ, deadline_s=.05, stall_threshold_s=.05,
        review_monitor=monitor,
    )
    assert result.returncode == 0
    assert result.stdout == "complete\n"
    record = json.loads(monitor.path.read_text())
    assert record["model_deadline_s"] is None
    assert record["effective_policy"] == "heartbeat_only"
    assert "complete" not in monitor.path.read_text()


def test_silent_real_child_cancellation_reaps_namespace(tmp_path):
    event = threading.Event()
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, event)
    timer = threading.Timer(.3, event.set)
    timer.start()
    try:
        result = panel._run_leg_with_liveness(
            ["/usr/bin/python3", "-c", "import time; time.sleep(60)"],
            cwd=tmp_path, env=os.environ, deadline_s=.05, stall_threshold_s=.05,
            review_monitor=monitor,
        )
    finally:
        timer.join()
    assert result.returncode != 0
    assert result.stderr == "review_operation_cancelled"
    assert json.loads(monitor.path.read_text())["terminal_reason"] == "user_cancel"


def test_heartbeat_tui_survives_silence(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "_latest_claude_transcript_text", lambda *a, **k: "")
    monkeypatch.setattr(panel, "_latest_claude_transcript_activity", lambda *a, **k: 0)
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    completed = tmp_path / "native-completed"
    result = panel._run_claude_tui_session(
        command=["/usr/bin/python3", "-c", f"import time; from pathlib import Path; time.sleep(1.3); Path({str(completed)!r}).write_text('ready')"], cwd=tmp_path, prompt="input",
        output_file=tmp_path / "absent", timeout_s=1, backstop_s=1,
        stall_threshold_s=.05, env=os.environ, review_monitor=monitor,
    )
    assert result[2] in ("claude_tui_missing_canonical_output", "claude_tui_pty_eof_no_output")
    assert completed.read_text() == 'ready', "native child did not survive the old deadline and silence limits"


def test_cli_default_board_refuses_before_composition(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", "/missing-gemini-capability")
    monkeypatch.setattr(panel, '_PROVIDER_SEARCH_PATH', '/missing-gemini-capability')
    from phase_loop_runtime import cli
    from phase_loop_runtime.advisor_board import composition
    monkeypatch.setattr(composition, "compose_review_board", lambda: pytest.fail("auth composition"))
    rc = cli._advisor_board_command(args=SimpleNamespace(
        artifact=str(tmp_path / "need-not-exist"), monitoring_policy="heartbeat_only", json=True,
    ))
    assert rc == 2
    record = json.loads(capsys.readouterr().out)
    assert record["status"] == "UNAVAILABLE"
    assert "gemini" in record["monitoring"]["diagnostic"]


def test_policy_bound_to_registered_lease(tmp_path):
    auth = backing.prepare_review_isolation_authorization(
        supported_board(), "input", mode="review", monitoring_policy="heartbeat_only",
    )
    object.__setattr__(auth, "monitoring_policy", "bounded")
    with pytest.raises(ValueError, match="policy_mismatch"):
        backing.revalidate_review_isolation_authorization(auth, None, "input", mode="review")


@contextmanager
def real_broker(tmp_path, *, monitoring_policy="heartbeat_only"):
    board = supported_board()
    token = backing.set_review_instruction_digest("instructions")
    auth = backing.prepare_review_isolation_authorization(
        board, "input", mode="review", monitoring_policy=monitoring_policy,
    )
    backing.activate_review_isolation_authorization(auth, board, "input", mode="review")
    seat = board.seats[0]
    model = backing.harden_subscription_model(seat.harness, seat.model, seat.effort)
    leg = backing.derive_review_leg_authorization(
        auth, "input", harness=seat.harness, model=model,
        deadline_s=None if monitoring_policy == "heartbeat_only" else 1800,
        mode="review", canonical_repo_authority=Path.cwd(),
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    for name, content in [("review-bundle.md", "input"), ("review-instructions.md", "instructions")]:
        path = stage / name
        path.write_text(content)
        path.chmod(0o400)
    broker = backing.ParentUnixBroker(leg, harness=seat.harness, model=model,
                                      staged_dir=stage, canonical_repo=Path.cwd())
    try:
        yield broker, auth
    finally:
        broker.close()
        backing.close_review_isolation_authorization(auth)
        backing.reset_review_instruction_digest(token)


def test_real_broker_admitted_response_outlives_expiry(tmp_path):
    with real_broker(tmp_path) as (broker, auth):
        active = threading.Event()
        def infer():
            active.set()
            # Only admission expires; an admitted response must remain owned.
            object.__setattr__(broker.authorization, "expires_monotonic_ns", time.monotonic_ns() - 1)
            time.sleep(.25)
            active.clear()
            return "OK", "review complete"
        adapter = backing._make_broker_inference_adapter(infer, active.clear, lambda: not active.is_set())
        result, evidence = broker.run_credentialless_client(adapter, deadline_s=None)
        assert result["status"] == "OK"
        assert evidence["operation_deadline_s"] is None
        assert evidence["child_quiescent"] and evidence["broker_thread_quiescent"]
        assert evidence["provider_adapter_quiescent"]
        assert not evidence["provider_cancel_requested"]


@pytest.mark.parametrize("policy", ["heartbeat_only", "bounded"])
def test_real_broker_wait_crosses_old_deadline_after_admission(tmp_path, monkeypatch, policy):
    elapsed = 0
    active = threading.Event()
    release = threading.Event()
    cancelled = threading.Event()
    response_polls = []
    clock = SimpleNamespace(**{name: getattr(time, name) for name in dir(time)})
    clock.monotonic = lambda: time.monotonic() + elapsed
    monkeypatch.setattr(backing, "time", clock)
    operation_active = backing._leg_operation_active

    def observe_response_poll(authorization):
        owned = operation_active(authorization)
        if active.is_set():
            response_polls.append(elapsed)
            if len(response_polls) >= 2:
                release.set()
        return owned

    monkeypatch.setattr(backing, "_leg_operation_active", observe_response_poll)
    with real_broker(tmp_path, monitoring_policy=policy) as (broker, auth):
        def infer():
            nonlocal elapsed
            # The real server has authenticated and consumed the request before invoke.
            assert broker._used
            elapsed = 4 * 1800
            active.set()
            try:
                assert release.wait(5), "real broker never resumed its response wait"
                return "OK", "admitted response completed"
            finally:
                active.clear()

        def cancel():
            cancelled.set()
            release.set()

        adapter = backing._make_broker_inference_adapter(infer, cancel, lambda: not active.is_set())
        if policy == "heartbeat_only":
            result, evidence = broker.run_credentialless_client(adapter, deadline_s=None)
            assert result == {"schema": backing.PARENT_UNIX_BROKER_V1,
                              "status": "OK", "text": "admitted response completed"}
            assert len(response_polls) >= 2 and min(response_polls) > 1800
            assert evidence["operation_deadline_s"] is None
            assert not evidence["child_timeout"] and not cancelled.is_set()
        else:
            with pytest.raises(ValueError, match="credentialless broker client failed"):
                broker.run_credentialless_client(adapter, deadline_s=1800)
            assert response_polls and response_polls[0] > 1800
            assert broker.evidence["child_timeout"] and cancelled.is_set()
        assert all(broker.evidence[key] for key in (
            "child_quiescent", "broker_thread_quiescent", "provider_adapter_quiescent",
        ))


def test_real_broker_cancel_joins_provider_and_child(tmp_path):
    with real_broker(tmp_path) as (broker, auth):
        active = threading.Event()
        entered = threading.Event()
        cancelled = threading.Event()
        operation_cancel = threading.Event()
        def infer():
            active.set()
            entered.set()
            try:
                assert cancelled.wait(5), "test's emergency fixture bound"
                return "OK", "must not be usable"
            finally:
                active.clear()
        def cancel_when_entered():
            assert entered.wait(5)
            operation_cancel.set()
        canceller = threading.Thread(target=cancel_when_entered)
        canceller.start()
        adapter = backing._make_broker_inference_adapter(infer, cancelled.set, lambda: not active.is_set())
        try:
            with pytest.raises(ValueError, match="cancelled|closed|Broken pipe"):
                broker.run_credentialless_client(adapter, deadline_s=None, cancel_event=operation_cancel)
        finally:
            cancelled.set()
            canceller.join(5)
        assert not active.is_set()
        assert broker.evidence["child_quiescent"]
        assert broker.evidence["broker_thread_quiescent"]
        assert broker.evidence["provider_cancel_requested"]


def test_real_broker_expired_admission_never_invokes(tmp_path):
    with real_broker(tmp_path) as (broker, auth):
        object.__setattr__(broker.authorization, "expires_monotonic_ns", time.monotonic_ns() - 1)
        calls = []
        adapter = backing._make_broker_inference_adapter(
            lambda: (calls.append(True) or ("OK", "unexpected inference")), lambda: None, lambda: True,
        )
        with pytest.raises(ValueError, match="expired"):
            broker.run_credentialless_client(adapter, deadline_s=None)
        assert not calls


def test_owner_death_reaps_detached_descendant(tmp_path):
    marker = tmp_path / "descendant-host-pid"
    leader_marker = tmp_path / "provider-host-pid"
    # /proc inside the owner is the namespace's own procfs (agent-harness#1003): each process
    # records its namespace link and local PID, and the host PID is resolved from outside.
    child_code = (
        "import os,time,pathlib; os.setsid(); "
        f"pathlib.Path({str(marker)!r}).write_text(os.readlink('/proc/self/ns/pid')+' '+str(os.getpid())); "
        "time.sleep(60)"
    )
    provider_code = (f"import os,subprocess,sys,time,pathlib; "
                     f"pathlib.Path({str(leader_marker)!r}).write_text(os.readlink('/proc/self/ns/pid')+' '+str(os.getpid())); "
                     f"subprocess.Popen([sys.executable,'-c',{child_code!r}]); time.sleep(60)")
    owner_code = (
        "import os; from pathlib import Path; from phase_loop_runtime import panel_invoker as p; "
        "from phase_loop_runtime.sandbox_egress import isolated_network\n"
        "with isolated_network(timeout_s=None,required=True) as prefix:\n"
        " token=p._EGRESS_LAUNCH_PREFIX.set(prefix)\n"
        " try:\n"
        f"  with p._seat_command_profile(['/usr/bin/python3','-c',{provider_code!r}],"
        f"cwd=Path({str(tmp_path)!r}),env=os.environ,outputs=(Path({str(marker)!r}),Path({str(leader_marker)!r}))) as (cmd,profile):\n"
        f"   p.launch_owned(cmd,role=p.SeatLaunchRole.PROVIDER_REVIEW,profile=profile,cwd={str(tmp_path)!r},start_new_session=True).wait()\n"
        " finally: p._EGRESS_LAUNCH_PREFIX.reset(token)"
    )
    owner = subprocess.Popen([sys.executable, "-c", owner_code], start_new_session=True)
    descendant = None
    leader = None
    try:
        deadline = time.monotonic() + 15
        while (not marker.exists() or not marker.stat().st_size) and time.monotonic() < deadline:
            assert owner.poll() is None
            time.sleep(.02)
        assert marker.exists()
        descendant = _host_pid(marker.read_text())
        # Resolve the leader NOW, while its namespace is alive: after owner loss a
        # (namespace inode, local PID) pair can be reused by another test's process.
        if leader_marker.exists():
            leader = _host_pid(leader_marker.read_text())
        owner.kill()
        owner.wait(5)
        deadline = time.monotonic() + 5
        while Path(f"/proc/{descendant}").exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert not Path(f"/proc/{descendant}").exists(), "descendant escaped owner loss"
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait(5)
        if descendant is not None and Path(f"/proc/{descendant}").exists():
            os.kill(descendant, signal.SIGKILL)
        if leader is not None:
            try: os.kill(leader, signal.SIGKILL)
            except ProcessLookupError: pass


def test_owned_launch_owner_death_reaps_detached_descendant(tmp_path):
    marker = tmp_path / "owned-descendant"
    capability_sets = tmp_path / "owned-capabilities"
    pdeathsig_file = tmp_path / "owned-pdeathsig"
    child_code = (
        "import os,time,pathlib; os.setsid(); "
        f"pathlib.Path({str(marker)!r}).write_text(os.readlink('/proc/self/ns/pid')+' '+str(os.getpid())); "
        "time.sleep(60)"
    )
    provider_code = (
        "import ctypes,subprocess,sys,time,pathlib; "
        # seat_keyring_exec.execute() re-arms PR_SET_PDEATHSIG(SIGKILL) after NO_NEW_PRIVS
        # so the provider receives SIGKILL on parent death even on Ubuntu 25.04+ hosts with
        # bwrap-userns-restrict AppArmor profiles (agent-harness#1921).
        "libc = ctypes.CDLL(None, use_errno=True); "
        "sig = ctypes.c_int(-1); "
        "rc = libc.prctl(2, ctypes.byref(sig), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)); "
        f"pathlib.Path({str(pdeathsig_file)!r}).write_text(f'{{rc}} {{sig.value}}'); "
        "caps = [line.split()[1] for line in pathlib.Path('/proc/self/status').read_text().splitlines() "
        "if line.startswith(('CapInh:', 'CapPrm:', 'CapEff:', 'CapBnd:', 'CapAmb:'))]; "
        f"pathlib.Path({str(capability_sets)!r}).write_text(' '.join(caps)); "
        f"subprocess.Popen([sys.executable,'-c',{child_code!r}]); time.sleep(60)"
    )
    owner_code = (
        "import os; from pathlib import Path; "
        "from phase_loop_runtime import panel_invoker as p; "
        "from phase_loop_runtime.sandbox_egress import isolated_network\n"
        "with isolated_network(timeout_s=None,required=True) as prefix:\n"
        " token=p._EGRESS_LAUNCH_PREFIX.set(prefix)\n"
        " try:\n"
        f"  with p._seat_command_profile(['/usr/bin/python3','-c',{provider_code!r}],"
        f"cwd=Path({str(tmp_path)!r}),env=os.environ,outputs=(Path({str(marker)!r}),Path({str(capability_sets)!r}),Path({str(pdeathsig_file)!r}))) as (cmd,profile):\n"
        f"   p.launch_owned(cmd,role=p.SeatLaunchRole.PROVIDER_REVIEW,profile=profile,cwd={str(tmp_path)!r},start_new_session=True).wait()\n"
        " finally: p._EGRESS_LAUNCH_PREFIX.reset(token)"
    )
    owner = subprocess.Popen([sys.executable, "-c", owner_code],
                             start_new_session=True)
    descendant = None
    try:
        deadline = time.monotonic() + 15
        while (not marker.exists() or not marker.stat().st_size) and time.monotonic() < deadline:
            assert owner.poll() is None
            time.sleep(.02)
        assert marker.exists()
        assert pdeathsig_file.read_text().split() == ["0", str(int(signal.SIGKILL))]
        caps = capability_sets.read_text().split()
        assert len(caps) == 5 and all(int(value, 16) == 0 for value in caps)
        descendant = _host_pid(marker.read_text())
        owner.kill()
        owner.wait(5)
        deadline = time.monotonic() + 5
        while Path(f"/proc/{descendant}").exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert not Path(f"/proc/{descendant}").exists(), "owned descendant escaped owner loss"
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait(5)
        if descendant is not None and Path(f"/proc/{descendant}").exists():
            os.kill(descendant, signal.SIGKILL)


@pytest.mark.parametrize("empty,cancelled", [(False, False), (True, False), (False, True)])
def test_public_board_real_broker_and_fixture_cli(tmp_path, monkeypatch, empty, cancelled):
    """Shared legacy broker/owner control, with no factory/spawn replacement.

    The opt-in control above leaves Codex unregistered; its executable is a synthetic
    CLI on PATH. Registered Codex admission and tools are separate jailed-route tests.
    """
    from phase_loop_runtime import sandbox_egress
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL", raising=False)
    isolated_network = sandbox_egress.isolated_network
    @contextmanager
    def owned_network(*args, **kwargs):
        assert kwargs["timeout_s"] is None, "heartbeat network still has a wall-clock expiry"
        with isolated_network(*args, **kwargs) as prefix:
            yield prefix
    monkeypatch.setattr(sandbox_egress, "isolated_network", owned_network)
    script = tmp_path / "codex"
    count = tmp_path / "attempts"
    from test_seat_codex_cli_shape import CODEX_DISCOVERY_SCRIPT
    script.write_text(
        "#!/usr/bin/python3\nimport sys,time\nfrom pathlib import Path\n"
        f"{CODEX_DISCOVERY_SCRIPT}"
        "if 'exec' not in sys.argv: raise SystemExit(0)\n"
        "caps = next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('CapBnd:'))\n"
        "assert int(caps, 16) == 0, 'provider capability policy differs from the common owner'\n"
        f"with Path({str(count)!r}).open('a') as f: f.write('attempt\\n')\n"
        f"sys.stdin.read()\ntime.sleep({60 if cancelled else .2})\n"
        + ("" if empty else "Path(sys.argv[sys.argv.index('--output-last-message')+1]).write_text('No blocking findings.\\nAGREE')\n")
    )
    script.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    seat = next(s for s in DEFAULT_BOARD.seats if s.harness == "codex")
    board = replace(DEFAULT_BOARD, seats=(seat, seat))
    cancel = threading.Event()
    def cancel_after_launch():
        deadline = time.monotonic() + 75  # finite fixture startup, no model request
        while not cancel.is_set():
            if count.exists() and len(count.read_text().splitlines()) == 2:
                cancel.set()
                return
            assert time.monotonic() < deadline, "fixture providers did not start"
            time.sleep(.02)
    controller = threading.Thread(target=cancel_after_launch) if cancelled else None
    if controller is not None:
        controller.start()
    try:
        result = panel.invoke_board(board, "synthetic review material", monitoring_policy="heartbeat_only",
                                    stream_dir=tmp_path / "records", cancel_event=cancel, gateway_available=False)
    finally:
        if controller is not None:
            cancel.set()
            controller.join(5)
    expected = "UNAVAILABLE" if cancelled else "EMPTY" if empty else "OK"
    assert [leg.status for leg in result.legs] == [expected] * 2, result
    assert count.read_text().splitlines() == ["attempt", "attempt"]
    records = sorted((tmp_path / "records").glob("*/seat-*.json"))
    assert len(records) == 2
    assert {json.loads(p.read_text())["seat_position"] for p in records} == {0, 1}
    for leg in result.legs:
        assert leg.review_monitoring["effective_policy"] == "heartbeat_only"
        assert leg.harden_isolation_evidence["operation_deadline_s"] is None
        assert leg.harden_isolation_evidence["cleanup_root_removed"]
        assert leg.harden_isolation_evidence["sandbox_network_filtered"] is True
        if cancelled:
            assert leg.review_monitoring["terminal_reason"] == "user_cancel"
            assert all(leg.harden_isolation_evidence[key] for key in (
                "child_quiescent", "broker_thread_quiescent", "provider_adapter_quiescent",
                "host_secret_probe_removed",
            ))


def test_virtual_clock_crosses_multiple_old_backstops(tmp_path, monkeypatch):
    elapsed = 0
    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed,
                            sleep=time.sleep, time=time.time)
    monkeypatch.setattr(panel, "time", clock)
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    release = tmp_path / "release"
    observe = monitor.observe

    def advance_past_backstops(*args, **kwargs):
        nonlocal elapsed
        if not elapsed:
            # Advance the active leg, then let cleanup grace use real elapsed time.
            elapsed = 4 * 1800
            release.write_text('ready')
        observe(*args, **kwargs)

    monkeypatch.setattr(monitor, "observe", advance_past_backstops)
    result = panel._run_leg_with_liveness(
        ["/usr/bin/python3", "-c",
         "import sys,time; from pathlib import Path; "
         "release=Path(sys.argv[1]);\n"
         "while not release.read_text(): time.sleep(.01)\n"
         "print('done')", str(release)],
        cwd=tmp_path, env=os.environ, deadline_s=1800, stall_threshold_s=180,
        review_monitor=monitor,
    )
    assert result.returncode == 0 and result.stdout == "done\n"
    assert elapsed > 3 * 1800


@pytest.mark.parametrize("mutation", ["late_frame", "wrong_input", "wrong_route", "wrong_nonce", "closed_operation"])
def test_real_server_rejects_invalid_admission(tmp_path, mutation):
    with real_broker(tmp_path) as (broker, auth):
        errors = []
        calls = []
        adapter = backing._make_broker_inference_adapter(
            lambda: (calls.append(True) or ("OK", "result")), lambda: None, lambda: True,
        )
        request = {"schema": backing.PARENT_UNIX_BROKER_V1, "operation": auth.operation,
                   "nonce": broker.nonce, "harness": broker.harness, "model": broker.model,
                   "purpose": auth.purpose, "input_sha256": auth.input_sha256}
        if mutation == "wrong_input": request["input_sha256"] = "0" * 64
        if mutation == "wrong_route": request["model"] = "wrong"
        if mutation == "wrong_nonce": request["nonce"] = "wrong"
        if mutation == "late_frame":
            object.__setattr__(broker.authorization, "expires_monotonic_ns", time.monotonic_ns() + 150_000_000)
        def serve():
            try:
                broker.serve_once(adapter, expected_pid=os.getpid(), expected_start=broker._proc_stat(os.getpid())[1])
            except BaseException as exc:
                errors.append(exc)
        server = threading.Thread(target=serve)
        server.start()
        conn = socket.socket(socket.AF_UNIX)
        try:
            conn.connect(str(broker.path))
            payload = json.dumps(request).encode()
            conn.sendall(len(payload).to_bytes(4, "big") + payload[:1])
            if mutation == "late_frame":
                time.sleep(.2)
            if mutation == "closed_operation":
                backing.close_review_isolation_authorization(auth)
            try: conn.sendall(payload[1:])
            except BrokenPipeError: pass
            server.join(1)
            assert not server.is_alive()
            assert errors and not calls
        finally:
            conn.close()
            broker._wake_server()
            server.join(2)


def test_broker_leg_cannot_be_replayed_or_change_policy(tmp_path):
    with real_broker(tmp_path) as (broker, auth):
        with pytest.raises(ValueError, match="already consumed"):
            backing.ParentUnixBroker(broker.authorization, harness=broker.harness, model=broker.model,
                                     staged_dir=broker.staged_dir, canonical_repo=Path.cwd())
        object.__setattr__(broker.authorization, "monitoring_policy", "bounded")
        with pytest.raises(ValueError, match="policy_mismatch"):
            backing.ParentUnixBroker(broker.authorization, harness=broker.harness, model=broker.model,
                                     staged_dir=broker.staged_dir, canonical_repo=Path.cwd())


def test_early_namespace_child_exit_cancels_inference(tmp_path):
    with real_broker(tmp_path) as (broker, auth):
        active = threading.Event()
        cancelled = threading.Event()
        def infer():
            active.set()
            try:
                os.kill(broker.evidence["peer_pid"], signal.SIGKILL)
                assert cancelled.wait(5)
                return "OK", "late result must not become success"
            finally:
                active.clear()
        adapter = backing._make_broker_inference_adapter(infer, cancelled.set, lambda: not active.is_set())
        with pytest.raises(ValueError):
            broker.run_credentialless_client(adapter, deadline_s=None)
        assert cancelled.is_set() and not active.is_set()
        assert broker.evidence["broker_thread_quiescent"]
        assert broker.evidence["child_quiescent"]


def test_broker_launch_exception_leaves_no_server_thread(tmp_path, monkeypatch):
    with real_broker(tmp_path) as (broker, auth):
        before = set(threading.enumerate())
        adapter = backing._make_broker_inference_adapter(lambda: pytest.fail("inference"), lambda: None, lambda: True)
        def fail(*args, **kwargs): raise OSError("fixture launch failure")
        monkeypatch.setattr(backing.subprocess, "Popen", fail)
        with pytest.raises(OSError, match="fixture launch failure"):
            broker.run_credentialless_client(adapter, deadline_s=None)
        assert set(threading.enumerate()) == before
        assert broker.evidence["provider_adapter_quiescent"]


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_signal_cancellation_joins_worker_and_child(tmp_path, signum):
    marker = tmp_path / "started"
    code = f'''
import os,subprocess,sys,threading
from pathlib import Path
from phase_loop_runtime import panel_invoker as p, seat_resource_caps as caps
from phase_loop_runtime import provider_tree_proof as tree_proof
from phase_loop_runtime.sandbox_egress import isolated_network
def capped(command, *, seat_key, **kwargs):
    assert seat_key and seat_key == caps.live_seat_key()
    process = subprocess.Popen(command, **kwargs)
    proof_read, proof_write = os.pipe()
    os.close(proof_write)
    tree_proof.attach(process, tree_proof.TreeProof.bwrap_init(proof_read))
    return process
caps.capped_popen=capped
event=threading.Event()
monitor=p._ReviewMonitor(Path({str(tmp_path / 'monitor.json')!r}), 'test', 0, event)
def run(item):
    original=p._seat_command_profile
    def declared(command, **kwargs):
        kwargs['outputs']=(Path({str(marker)!r}),)
        return original(command, **kwargs)
    p._seat_command_profile=declared
    with isolated_network(timeout_s=None,required=True) as prefix:
        token=p._EGRESS_LAUNCH_PREFIX.set(prefix)
        try:
            with caps._seat_scope('test:signal-cancellation'):
                result=p._run_leg_with_liveness(
                    ['/usr/bin/python3', '-c', "from pathlib import Path; import time; Path({str(marker)!r}).write_text('ready'); time.sleep(60)"],
                    cwd=Path({str(tmp_path)!r}), env=os.environ, deadline_s=1, review_monitor=monitor)
        finally:
            p._EGRESS_LAUNCH_PREFIX.reset(token)
    return p.PanelLegResult('codex', 'DEGRADED', detail=result.stderr)
result=p._run_legs_ordered([0], run, cancel_event=event)
assert event.is_set() and result[0].detail == 'review_operation_cancelled'
'''
    owner = subprocess.Popen([sys.executable, "-c", code])
    try:
        deadline = time.monotonic() + 15
        while (not marker.exists() or not marker.stat().st_size) and time.monotonic() < deadline:
            assert owner.poll() is None
            time.sleep(.02)
        assert marker.exists()
        owner.send_signal(signum)
        assert owner.wait(5) == 0
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait(5)


def test_unproven_quiescence_is_fatal_not_usable(tmp_path):
    with real_broker(tmp_path) as (broker, auth):
        active = threading.Event()
        def infer():
            active.set()
            return "OK", "not a usable result"
        adapter = backing._make_broker_inference_adapter(infer, lambda: None, lambda: not active.is_set())
        with pytest.raises(panel.ProviderProcessGroupQuiescenceError, match="quiescence unproven"):
            broker.run_credentialless_client(adapter, deadline_s=None)
        assert not broker.evidence["provider_adapter_quiescent"]


@pytest.mark.parametrize("overrides", [
    {"backing": "omnigent"}, {"auth": "api_key"}, {"host_leg": True},
    {"harness": "gemini"}, {"harness": "opencode"},
])
def test_unsupported_routes_refuse_before_factory(overrides, monkeypatch):
    seat = replace(supported_board().seats[0], **overrides)
    board = replace(DEFAULT_BOARD, seats=(seat,), allow_api_key_fallback=seat.auth == "api_key")
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: pytest.fail("factory effect"))
    result = panel.invoke_board(board, "input", monitoring_policy="heartbeat_only")
    assert result.legs[0].status == "UNAVAILABLE"
    assert result.legs[0].review_monitoring["terminal_reason"] == "policy_refusal"


def test_monitor_write_failure_is_reported_and_child_reaped(tmp_path, monkeypatch):
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    # Exercise the real write failure after native launch, not a fake healthy record.
    monitor.path.parent.joinpath("monitor.tmp").mkdir()
    latch = panel._ProviderQuiescenceLatch()
    with pytest.raises(OSError):
        panel._run_leg_with_liveness(
            ["/usr/bin/python3", "-c", "import time; time.sleep(60)"], cwd=tmp_path,
            env=os.environ, deadline_s=1, review_monitor=monitor, quiescence_latch=latch,
        )
    assert monitor.write_failed
    assert monitor.record["terminal_reason"] == "monitoring_write_failed"
    assert latch.is_quiescent()


def test_pre_cancelled_monitor_never_launches(tmp_path, monkeypatch):
    event = threading.Event()
    event.set()
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, event)
    monkeypatch.setattr(panel.subprocess, "Popen", lambda *a, **k: pytest.fail("cancelled launch"))
    with pytest.raises(panel._ReviewOperationCancelled):
        panel._run_leg_with_liveness(["no-provider"], cwd=tmp_path, env={}, deadline_s=1, review_monitor=monitor)


def test_owner_wrapper_provides_native_runtime_random_device(tmp_path):
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    result = panel._run_leg_with_liveness(
        ["/usr/bin/python3", "-c", "assert len(open('/dev/urandom', 'rb').read(1)) == 1; print('ready')"],
        cwd=tmp_path, env=os.environ, deadline_s=1, review_monitor=monitor,
    )
    assert result.returncode == 0
    assert result.stdout == "ready\n"


def test_completion_racing_cancel_cannot_be_success(tmp_path):
    with real_broker(tmp_path) as (broker, auth):
        event = threading.Event()
        def infer():
            event.set()
            return "OK", "result raced cancellation"
        adapter = backing._make_broker_inference_adapter(infer, lambda: None, lambda: True)
        with pytest.raises(ValueError, match="cancelled|closed"):
            broker.run_credentialless_client(adapter, deadline_s=None, cancel_event=event)


def test_child_reap_error_still_joins_and_records_cleanup(tmp_path, monkeypatch):
    with real_broker(tmp_path) as (broker, auth):
        event = threading.Event()
        original = subprocess.Popen.communicate
        failed = []
        def communicate(proc, *args, **kwargs):
            if kwargs.get("timeout") == 2 and not failed:
                failed.append(True)
                raise OSError("injected child reap error")
            return original(proc, *args, **kwargs)
        monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
        def infer():
            event.set()
            return "OK", "cancel raced completion"
        adapter = backing._make_broker_inference_adapter(infer, lambda: None, lambda: True)
        with pytest.raises(ValueError):
            broker.run_credentialless_client(adapter, deadline_s=None, cancel_event=event)
        assert failed
        assert broker.evidence["child_quiescent"]
        assert broker.evidence["broker_thread_quiescent"]
        assert broker.evidence["provider_adapter_quiescent"]


@pytest.mark.parametrize("explicit", [False, True])
def test_valid_heartbeat_authority_cannot_enter_bounded_invocation(monkeypatch, explicit):
    board = supported_board()
    auth = backing.prepare_review_isolation_authorization(
        board, "input", mode="review", monitoring_policy="heartbeat_only",
    )
    monkeypatch.setattr(panel, "_resolve_artifact", lambda *a: pytest.fail("artifact effect"))
    try:
        result = panel.invoke_board(board, "input", review_authorization=auth,
                                    **({"monitoring_policy": "bounded"} if explicit else {}))
        assert all(leg.status == "UNAVAILABLE" for leg in result.legs)
        assert all("policy_mismatch" in leg.detail for leg in result.legs)
    finally:
        backing.close_review_isolation_authorization(auth)


def test_nonstreaming_fatal_worker_cancels_silent_first_seat():
    cancel = threading.Event()
    entered = threading.Event()
    emergency = threading.Event()
    timer = threading.Timer(2, lambda: (emergency.set(), cancel.set()))
    timer.start()
    def run_one(position):
        if position == 0:
            entered.set()
            cancel.wait()
            return panel.PanelLegResult('codex', 'DEGRADED')
        assert entered.wait(1)
        raise panel.ProviderProcessGroupQuiescenceError("fatal second seat")
    try:
        with pytest.raises(panel.ProviderProcessGroupQuiescenceError, match="fatal second seat"):
            panel._run_legs_ordered([0, 1], run_one, cancel_event=cancel)
        assert cancel.is_set()
        assert not emergency.is_set(), "fatal error was hidden behind silent first future"
    finally:
        timer.cancel()
        timer.join()


@pytest.mark.parametrize("tui", [False, True])
def test_real_output_is_observed_then_silence_is_unknown(tmp_path, monkeypatch, tui):
    monkeypatch.setattr(panel, "_LEG_LIVENESS_READ_INTERVAL_S", .05)
    monkeypatch.setattr(panel, "_CLAUDE_TUI_READ_INTERVAL_S", .02)
    monkeypatch.setattr(panel, "_latest_claude_transcript_text", lambda *a, **k: "")
    monkeypatch.setattr(panel, "_latest_claude_transcript_activity", lambda *a, **k: 0)
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    snapshots = []
    observe = monitor.observe
    release = tmp_path / "silence-observed"
    progress_seen = False

    def capture(*args, **kwargs):
        nonlocal progress_seen
        observe(*args, **kwargs)
        row = json.loads(monitor.path.read_text())
        snapshots.append(row)
        if row["observation_state"] == "progress_observed":
            progress_seen = True
        elif (progress_seen and row["last_genuine_progress_age_s"] is not None
              and row["last_genuine_progress_age_s"] > .05):
            release.write_text('ready')

    monkeypatch.setattr(monitor, "observe", capture)
    command = ["/usr/bin/python3", "-c",
               "import time\nfrom pathlib import Path\n"
               "print('Reviewing substantive section alpha', flush=True)\n"
               f"while not Path({str(release)!r}).read_text():\n"
               " time.sleep(.01)\n"]
    # Keep the real child alive until both observations exist. A fixed sleep can
    # end before a loaded runner observes silence after draining the final output.
    emergency = threading.Timer(5, monitor.cancel.set)
    emergency.start()
    result = None
    try:
        if tui:
            panel._run_claude_tui_session(command=command, cwd=tmp_path, prompt="input",
                output_file=tmp_path / "absent", timeout_s=1, backstop_s=1,
                env=os.environ, review_monitor=monitor)
        else:
            result = panel._run_leg_with_liveness(command, cwd=tmp_path, env=os.environ,
                                                 deadline_s=1, review_monitor=monitor)
    finally:
        emergency.cancel()
        emergency.join()
    observed = [i for i, row in enumerate(snapshots) if row["observation_state"] == "progress_observed"]
    assert observed, "real genuine output was never reported as observed"
    assert any(snapshots[i]["last_genuine_progress_age_s"] > 0 for i in observed)
    assert any(row["observation_state"] == "progress_unobserved"
               and row["last_genuine_progress_age_s"] is not None
               and row["last_genuine_progress_age_s"] > .05
               for row in snapshots[observed[-1] + 1:]), "silence stayed labelled as progress"
    assert not monitor.cancel.is_set(), "test fixture's emergency cancellation fired"
    if result is not None:
        assert result.returncode == 0


def test_tui_repaints_are_not_novel_content():
    """Deterministic core of agent-harness#1034: only the FIRST status frame is novel;
    timer repaints (one by one or in one burst) never are, while real text still is."""
    frames = [("\r\x1b[2K* Herding... (%ss . esc to interrupt)\r" % i).encode() for i in range(9)]
    seen: set[str] = set()
    assert panel._tui_chunk_has_novel_content(frames[0], seen)
    assert not any(panel._tui_chunk_has_novel_content(frame, seen) for frame in frames[1:5])
    assert not panel._tui_chunk_has_novel_content(b"".join(frames[5:]), seen)
    assert panel._tui_chunk_has_novel_content(b"a genuinely new review sentence\n", seen)


def test_tui_animation_does_not_keep_progress_observed(tmp_path, monkeypatch):
    """End to end, synchronized rather than timed (agent-harness#1034, #1045 r1).

    The child prints one CR-terminated status frame and WAITS for `go`, which the
    observe hook creates only once the monitor has held that frame as progress for
    0.1 s. The child then repaints and waits for `done`, created by a LIVE observation
    0.3 s after `go`. Correct: between `go` and `done` the age grows as fast as wall time.
    Broken (repaints refresh progress): the age falls behind wall time by at least the
    0.1 s it had at `go`, however sparsely the monitor happens to sample it."""
    monkeypatch.setattr(panel, "_LEG_LIVENESS_READ_INTERVAL_S", .05)
    monkeypatch.setattr(panel, "_CLAUDE_TUI_READ_INTERVAL_S", .02)
    monkeypatch.setattr(panel, "_latest_claude_transcript_text", lambda *a, **k: "")
    monkeypatch.setattr(panel, "_latest_claude_transcript_activity", lambda *a, **k: 0)
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    go, done, stage = tmp_path / "go", tmp_path / "done", tmp_path / "stage"
    snapshots = []
    released = []  # (monotonic time, age) at `go`
    marked = []  # (monotonic time, age) at `done`
    judged_last_repaint = []
    judged = bytearray()
    last = 8  # the child repaints frames 1..last
    observe = monitor.observe
    novel = panel._tui_chunk_has_novel_content

    def judging(chunk, seen, *rest):
        # `done` waits until the LAST repaint has been judged -- recorded AFTER the
        # detector returns, and matched across all judged text so a frame split over
        # chunks still counts -- not on elapsed time (#1047, #1048 r1).
        verdict = novel(chunk, seen, *rest)
        judged.extend(chunk)
        # The WHOLE last frame, not just its timer prefix (agent-harness#1053).
        if f"* Herding... ({last}s . esc to interrupt)\r".encode() in judged:
            judged_last_repaint.append(True)
        return verdict

    monkeypatch.setattr(panel, "_tui_chunk_has_novel_content", judging)

    def capture(*args, **kwargs):
        # One clock read, before observe()'s own I/O: the age was computed at the loop top
        # just before this call, so the (time, age) pairs below stay within microseconds.
        now = time.monotonic()
        observe(*args, **kwargs)
        snapshots.append(dict(monitor.record, t=now))
        age = monitor.record["last_genuine_progress_age_s"]
        if kwargs.get("terminal") is not None:
            # The session's closing observation carries the PREVIOUS age forward; it must
            # never complete the handshake (agent-harness#1060 r3, claude).
            return
        if not go.read_text() and age is not None and age >= .1:
            released.append((now, age))
            go.write_text('ready')
        elif (released and judged_last_repaint and not done.read_text()
              and now - released[0][0] >= .3):
            marked.append((now, age))
            done.write_text('ready')

    monkeypatch.setattr(monitor, "observe", capture)
    result = panel._run_claude_tui_session(
        command=["/usr/bin/python3", "-c",
                 "import os, sys, time\n"
                 "line = '\\r\\x1b[2K* Herding... (%ss . esc to interrupt)\\r'\n"
                 "go, done = sys.argv[1], sys.argv[2]\n"
                 # The session loop does not enforce timeout_s while a review monitor is
                 # attached (#1045 president), so the child bounds its own waits: a broken
                 # handshake exits in 10 s and fails `released`/`done` below, never hangs CI.
                 "deadline = time.monotonic() + 10\n"
                 # Distinct exit codes name the stage that broke (#1047): 3 = go, 4 = done.
                 # The child records how it ended in `stage` (the session's rc is
                 # `proc.poll() or 1`, not the child's exit code).
                 "def wait(path, code):\n"
                 " while not os.path.getsize(path):\n"
                 "  if time.monotonic() > deadline:\n"
                 "   open(sys.argv[3], 'w').write('timed out waiting for %s' % path)\n"
                 "   sys.exit(code)\n"
                 "  time.sleep(.01)\n"
                 "print(line % 0, end='', flush=True)\n"
                 "wait(go, 3)\n"
                 f"for i in range(1, {last + 1}): print(line % i, end='', flush=True)\n"
                 "wait(done, 4)\n"
                 "open(sys.argv[3], 'w').write('finished')\n",
                 str(go), str(done), str(stage)],
        cwd=tmp_path, prompt="input", output_file=tmp_path / "absent",
        timeout_s=15, env=os.environ, review_monitor=monitor,  # not enforced; see the child
    )
    assert released, f"go never released (child exit {result[0]}; 3 = waited for go)"
    child = stage.read_text() if stage.exists() else "no stage recorded"
    timeline = [(round(s["t"] - snapshots[0]["t"], 3), s["last_genuine_progress_age_s"],
                 s.get("terminal_reason")) for s in snapshots]
    context = (f"child: {child}; session: {result[2]}; elapsed "
               f"{timeline[-1][0] if timeline else 0} s; last observations {timeline[-6:]}")
    assert judged_last_repaint, f"repaints never judged ({context})"
    assert marked and child == "finished", f"no live observation completed the handshake ({context})"
    ages = [s["last_genuine_progress_age_s"] for s in snapshots
            if s["last_genuine_progress_age_s"] is not None]
    assert all(later >= earlier for earlier, later in zip(ages, ages[1:])), ages
    assert snapshots[-1]["observation_state"] == "progress_unobserved"
    # Relative to wall time, not an absolute bound: a reset after `go` loses at least the
    # age it had there (>= 0.1 s) against the clock, however sparse the samples. Sampling
    # delay cannot fail a correct runtime here; only a > 0.05 s stall between the loop-top
    # age and the clock read above could. (The handshake itself still needs a live
    # observation 0.3 s after `go`: a monitor that stops observing fails above, by design.)
    (t_go, age_go), (t_done, age_done) = released[0], marked[0]
    assert age_done - age_go >= (t_done - t_go) - .05, (released, marked, timeline)
    assert snapshots[-1]["last_genuine_progress_age_s"] >= age_done, timeline


def test_cpu_activity_is_not_reported_as_genuine_output(tmp_path, monkeypatch):
    import itertools
    ticks = itertools.count()
    monkeypatch.setattr(panel, "group_cpu_ticks", lambda pid: next(ticks))
    monkeypatch.setattr(panel, "_LEG_LIVENESS_CPU_SAMPLE_S", .01)
    monkeypatch.setattr(panel, "_LEG_LIVENESS_READ_INTERVAL_S", .01)
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    result = panel._run_leg_with_liveness(
        ["/usr/bin/python3", "-c", "import time; time.sleep(.2)"],
        cwd=tmp_path, env=os.environ, deadline_s=1, review_monitor=monitor,
    )
    assert result.returncode == 0
    assert monitor.record["last_genuine_progress_age_s"] is None
    assert monitor.record["observation_state"] == "progress_unobserved"


@pytest.mark.parametrize("tui", [False, True])
def test_heartbeat_launch_executes_prefix_and_provider(tmp_path, monkeypatch, tui):
    from test_the_real_launch_carries_the_prefix import _filtered_marker

    marker = tmp_path / "prefix-ran"
    completed = tmp_path / "provider-ran"
    command = ["/usr/bin/python3", "-c", f"from pathlib import Path; Path({str(completed)!r}).write_text('ready')"]
    monitor = panel._ReviewMonitor(tmp_path / "monitor.json", "test", 0, threading.Event())
    with _filtered_marker(marker, monkeypatch):
        if tui:
            panel._run_claude_tui_session(command=command, cwd=tmp_path, prompt="input",
                output_file=tmp_path / "absent", timeout_s=1, backstop_s=1,
                env=os.environ, review_monitor=monitor)
        else:
            result = panel._run_leg_with_liveness(command, cwd=tmp_path, env=os.environ,
                                                  deadline_s=1, review_monitor=monitor)
            assert result.returncode == 0
        assert marker.exists() and completed.read_text() == 'ready'


@pytest.mark.parametrize("abrupt", [False, True])
def test_heartbeat_network_helpers_end_with_owner(tmp_path, abrupt):
    ready = tmp_path / "helpers.json"
    code = (
        "import json,os,sys; from pathlib import Path; "
        "from phase_loop_runtime.sandbox_egress import isolated_network\n"
        "with isolated_network(timeout_s=None) as prefix:\n"
        " children=Path(f'/proc/self/task/{os.getpid()}/children').read_text().split()\n"
        f" Path({str(ready)!r}).write_text(json.dumps(children))\n"
        " sys.stdin.read(1)\n"
    )
    owner = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE)
    children = []
    try:
        deadline = time.monotonic() + 75  # bounded local namespace/DNS setup, no model
        while not ready.exists() and time.monotonic() < deadline:
            assert owner.poll() is None, "network setup failed"
            time.sleep(.02)
        assert ready.exists()
        children = json.loads(ready.read_text())
        assert len(children) == 2
        commands = [Path(f"/proc/{pid}/cmdline").read_bytes() for pid in children]
        assert any(b"read -r _owner_lifetime" in cmd for cmd in commands)
        assert any(b"--exit-fd=" in cmd for cmd in commands)
        assert all(b"sleep " not in cmd for cmd in commands)
        if abrupt:
            owner.kill()
            owner.wait(5)
        else:
            owner.communicate(b"x", timeout=10)
            assert owner.returncode == 0
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            alive = []
            for pid in children:
                try:
                    state = Path(f"/proc/{pid}/stat").read_text().split()[2]
                except (FileNotFoundError, ProcessLookupError):
                    continue
                if state != "Z":
                    alive.append(pid)
            if not alive:
                break
            time.sleep(.02)
        assert not alive, "network helper outlived its owner"
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.communicate(timeout=5)
        for pid in children:
            try: os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError: pass


def test_heartbeat_egress_unavailable_stays_degraded(tmp_path, monkeypatch):
    from phase_loop_runtime import sandbox_egress
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL", raising=False)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: False)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: "seat_sandbox_unavailable_host")
    monkeypatch.setattr(panel, "_under_claude_code", lambda *a, **k: False)
    result = panel.invoke_board(supported_board(), "synthetic review material",
        monitoring_policy="heartbeat_only", stream_dir=tmp_path / "records")
    assert all(leg.status == "DEGRADED" for leg in result.legs)
    # Registered seats refuse at L3 before egress. Since GROK SL-2 registers the Grok jail
    # profile, every leg of this board is a registered seat, so none reaches the egress
    # check; egress unavailability must still leave the board degraded, never live.
    # Pin host facts so this asserts the same ordering on CI.
    by_leg = {leg.leg: leg for leg in result.legs}
    assert {leg: by_leg[leg].detail for leg in ("claude", "codex", "grok")} == {
        "claude": "seat_sandbox_unavailable_host", "codex": "seat_sandbox_unavailable_host",
        "grok": "seat_sandbox_unavailable_host",
    }
    assert all(not leg.text for leg in result.legs)
    assert all(not (leg.harden_isolation_evidence or {}).get("sandbox_network_filtered") for leg in result.legs)


def test_heartbeat_seat_refused_by_its_route_never_reaches_egress(tmp_path, monkeypatch):
    """Both registered seats refuse before even consulting egress (agent-harness#1244)."""
    from phase_loop_runtime import sandbox_egress
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL", raising=False)
    def forbidden(*args, **kwargs):
        pytest.fail("a route-refused seat reached egress")
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", forbidden)
    monkeypatch.setattr(sandbox_egress, "isolated_network", forbidden)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: "seat_sandbox_unavailable_host")
    # Not a session under Claude Code, where the Claude seat takes no seat route at all.
    monkeypatch.setattr(panel, "_under_claude_code", lambda *a, **k: False)
    board = replace(DEFAULT_BOARD, seats=tuple(s for s in DEFAULT_BOARD.seats
                                              if s.harness in ("claude", "codex")))
    result = panel.invoke_board(board, "synthetic review material",
        monitoring_policy="heartbeat_only", stream_dir=tmp_path / "records")
    by_leg = {leg.leg: leg for leg in result.legs}
    assert set(by_leg) == {"claude", "codex"}
    assert {(leg.status, leg.detail) for leg in result.legs} == {
        ("DEGRADED", "seat_sandbox_unavailable_host"),
    }
    assert all(not leg.text for leg in result.legs)


def test_bounded_broker_expiry_returns_leg_after_successful_cleanup(tmp_path, monkeypatch):
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL", raising=False)
    receipts = []
    close = backing.ParentUnixBroker.close
    def record_close(broker):
        close(broker)
        receipts.append(dict(broker.evidence))
    monkeypatch.setattr(backing.ParentUnixBroker, "close", record_close)
    script = tmp_path / "codex"
    marker = tmp_path / "provider-pid"
    # Expire only the aggregate clock, after the real fixture has launched.
    clock_origin = time.monotonic()
    pinned = []

    def expired_clock():
        if marker.stat().st_size:
            if not pinned:
                pinned.append(os.pidfd_open(_host_pid(marker.read_text())))
            return clock_origin + 4.0
        return clock_origin

    monkeypatch.setattr(backing, "time", SimpleNamespace(
        monotonic=expired_clock,
        monotonic_ns=time.monotonic_ns,
    ))
    from test_seat_codex_cli_shape import CODEX_DISCOVERY_SCRIPT
    script.write_text(
        "#!/usr/bin/python3\nimport os,sys,time\nfrom pathlib import Path\n"
        f"{CODEX_DISCOVERY_SCRIPT}"
        "if 'exec' not in sys.argv: raise SystemExit(0)\n"
        f"Path({str(marker)!r}).write_text(os.readlink('/proc/self/ns/pid')+' '+str(os.getpid()))\n"
        "sys.stdin.read()\ntime.sleep(60)\n"
    )
    script.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    seat = next(s for s in DEFAULT_BOARD.seats if s.harness == "codex")
    board = replace(DEFAULT_BOARD, seats=(seat,))
    try:
        result = panel.invoke_board(board, "fixture bounded expiry", timeouts_by_leg={"codex": 1},
            stream_dir=tmp_path / "records", review_policy=panel.ReviewLandingPolicy(("sol",), False))
        import select
        assert pinned and select.select(pinned, [], [], 0)[0] == pinned
    finally:
        for descriptor in pinned:
            os.close(descriptor)
    assert marker.stat().st_size, "fixture never reached provider launch"
    assert len(result.legs) == 1
    assert result.legs[0].status == "DEGRADED"
    assert len(receipts) == 1
    evidence = receipts[0]
    assert evidence["child_quiescent"] and evidence["broker_thread_quiescent"]
    assert evidence["provider_adapter_quiescent"] and evidence["cleanup_root_removed"]
    assert evidence["child_timeout"] and evidence["provider_cancel_requested"]


def test_heartbeat_explicit_gateway_refuses_before_effects(monkeypatch):
    monkeypatch.setattr(panel, "default_matrix", lambda **kw: pytest.fail("availability probe"))
    result = panel.invoke_board(supported_board(), "input", monitoring_policy="heartbeat_only",
                                gateway_available=True)
    assert all(leg.status == "UNAVAILABLE" and
               leg.detail == "review_monitoring_unsupported_transport" for leg in result.legs)


@pytest.mark.parametrize("route", ["popen", "owned", "run"])
def test_real_namespace_launch_preserves_requested_cwd(tmp_path, route):
    from phase_loop_runtime.sandbox_egress import isolated_network

    cwd = tmp_path / "seat with spaces"
    cwd.mkdir()
    command = ["/usr/bin/python3", "-c",
        "import json,os; from pathlib import Path; "
        "print(json.dumps({'cwd':os.getcwd(),'caps':next(x.split()[1] "
        "for x in Path('/proc/self/status').read_text().splitlines() "
        "if x.startswith('CapBnd:'))}))"]
    with isolated_network(timeout_s=None) as prefix:
        token = panel._EGRESS_LAUNCH_PREFIX.set(prefix)
        try:
            if route == "run":
                result = panel.run_provider(command, cwd=cwd, env=os.environ,
                                            capture_output=True, text=True, timeout=10)
                assert result.returncode == 0, result.stderr
                output = result.stdout
            else:
                with owned_process(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    output, error = proc.communicate(timeout=10)
                    assert proc.returncode == 0, error
            record = json.loads(output)
            assert record["cwd"] == str(cwd)
            assert int(record["caps"], 16) == 0
        finally:
            panel._EGRESS_LAUNCH_PREFIX.reset(token)


def test_owned_namespace_cannot_flush_parent_firewall(tmp_path):
    from phase_loop_runtime.sandbox_egress import isolated_network

    command = ["/usr/bin/python3", "-c",
        "import subprocess; p=subprocess.run(['/usr/sbin/xtables-nft-multi','iptables','-F','OUTPUT'],capture_output=True); "
        "print(p.returncode)"]
    with isolated_network(timeout_s=None) as prefix:
        token = panel._EGRESS_LAUNCH_PREFIX.set(prefix)
        try:
            with owned_process(command, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                output, error = proc.communicate(timeout=10)
                assert proc.returncode == 0, error
                assert int(output) != 0
        finally:
            panel._EGRESS_LAUNCH_PREFIX.reset(token)


def test_owned_review_starts_nested_sandbox_without_firewall_access(tmp_path):
    from phase_loop_runtime.sandbox_egress import isolated_network

    from ._seat_prereq import nested_namespace_refusal, skip_unless_capable

    # Whether this HOST lets bwrap nest at all, probed with no runtime code in the path.
    host_refusal = nested_namespace_refusal((
        "/usr/bin/bwrap", "--unshare-user", "--ro-bind", "/", "/", "--dev", "/dev",
        "--proc", "/proc", "--", "/usr/bin/true"))
    command = ["/usr/bin/python3", "-c",
        "import json,subprocess; from pathlib import Path; "
        "caps=next(x.split()[1] for x in Path('/proc/self/status').read_text().splitlines() "
        "if x.startswith('CapBnd:')); "
        "inner=subprocess.run(['bwrap','--unshare-user','--ro-bind','/','/',"
        "'--dev','/dev','--proc','/proc','--','echo','NESTED-OK'],capture_output=True,text=True); "
        "flush=subprocess.run(['/usr/sbin/xtables-nft-multi','iptables','-F','OUTPUT'],capture_output=True); "
        "print(json.dumps({'caps':caps,'inner_rc':inner.returncode,"
        "'inner_text':inner.stdout.strip(),'flush_rc':flush.returncode}))"]
    with isolated_network(timeout_s=None) as prefix:
        token = panel._EGRESS_LAUNCH_PREFIX.set(prefix)
        try:
            with owned_process(command, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                output, error = proc.communicate(timeout=10)
                assert proc.returncode == 0, error
                record = json.loads(output)
                assert int(record["caps"], 16) == 0
                assert record["flush_rc"] != 0
                if host_refusal is not None and record["inner_rc"] != 0:
                    # Host policy refuses every nested bwrap, so the seat cannot be judged.
                    skip_unless_capable(host_refusal)
                assert record["inner_rc"] == 0 and record["inner_text"] == "NESTED-OK"
        finally:
            panel._EGRESS_LAUNCH_PREFIX.reset(token)


# --- agent-harness#908 board round 4, finding (f): the provider's cwd is re-established INSIDE the
# namespace by PATH. `nsenter --wd` fchdir()ed to a dentry opened in the caller's mount namespace,
# which a provider that canonicalises its cwd (codex's own sandbox) cannot resolve -- the real
# codex CLI exited 1 with "No such file or directory (os error 2)" before any inference, and
# completed a review once the chdir became a path lookup after nsenter/setpriv. A plain nested
# user+mount namespace inside the holder does NOT reproduce the failure (the fchdir()ed cwd is
# still reachable there; board r5, native seat), so the class needs the provider's own sandbox
# and the real-CLI receipt lives with the PR evidence. This control pins the launch shape the
# receipt was taken with, so the fchdir form cannot silently return.
def test_launch_prefix_chdirs_by_path_inside_the_namespace(tmp_path):
    cwd = tmp_path / "seat with spaces"
    cwd.mkdir()
    prefix = ("nsenter", "--net", "--mount", "-t", "1", "-U", "--preserve-credentials",
              "setpriv", "--bounding-set=-all", "--inh-caps=-all", "--")
    token = panel._EGRESS_LAUNCH_PREFIX.set(prefix)
    try:
        composed = panel._provider_launch_prefix(cwd)
    finally:
        panel._EGRESS_LAUNCH_PREFIX.reset(token)
    # agent-harness#1098: the holder's lock-down is replaced by the seat identity switch,
    # which locks down after it; the chdir still comes last.
    namespace = list(prefix[:prefix.index("setpriv")])
    switch = panel._seat_identity_switch()
    assert composed[:len(namespace)] == namespace, "the namespace entry is preserved verbatim"
    assert composed[len(namespace):] == [*switch, "/usr/bin/env", "--chdir=" + str(cwd.resolve()), "--"], (
        "the chdir runs AFTER nsenter and the identity switch, by path, in the namespace the "
        "provider lives in"
    )
    assert not any(str(item).startswith("--wd") for item in composed), (
        "nsenter --wd fchdir()s to an outer-namespace dentry; a canonicalising provider sees "
        "'(unreachable)' and exits with ENOENT"
    )
    # no prefix -> no chdir wrapper either (the plain Popen cwd applies)
    token = panel._EGRESS_LAUNCH_PREFIX.set(())
    try:
        assert panel._provider_launch_prefix(cwd) == []
    finally:
        panel._EGRESS_LAUNCH_PREFIX.reset(token)


# --- agent-harness#908 board round 4, finding (d): a native leg fill (EC-REVIEWTRUTH-14) is a route
# heartbeat-only excludes ("no native host seat", CONTRACTS.md review monitoring policy v1). It is
# refused by the whole-board preflight, before minting, composition effects or any launch, so a
# valid fill can never be bound as a usable OK under the policy. Bounded keeps the fill.
def test_policy_preflight_refuses_a_native_fill_under_heartbeat_only():
    with pytest.raises(ValueError, match="review_monitoring_unsupported_route:native_fill"):
        backing.resolve_review_monitoring_policy("heartbeat_only", supported_board(), native_fill_requested=True)
    policy = backing.resolve_review_monitoring_policy("bounded", supported_board(), native_fill_requested=True)
    assert policy.requested == policy.effective == "bounded"


def test_production_invoker_refuses_a_valid_native_fill_under_heartbeat_only(tmp_path, monkeypatch):
    """The seat's reproduction: production invoke_board, a fill BOUND to the real digests. Under
    heartbeat_only the whole-board preflight refuses before ANY effect (no availability probe, no
    authorization minting, no launch): every leg UNAVAILABLE with the typed route refusal."""
    from test_native_claude_seat_fill import CC, _bound_fill, _typed_deferral_spawn
    artifact = tmp_path / "bundle.md"
    artifact.write_text("review me\n")
    board = supported_board()
    seat = next(s for s in board.seats if s.harness == "claude")
    fill = _bound_fill(panel.NativeLegFill, board, seat, artifact.read_text())
    def forbidden(*args, **kwargs):
        pytest.fail("policy refusal reached an effect")
    monkeypatch.setattr(panel, "default_matrix", forbidden)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", forbidden)
    monkeypatch.setattr(panel, "launch_provider", forbidden)
    monkeypatch.setattr(panel, "run_provider", forbidden)
    result = panel.invoke_board(
        board, "", spawn=_typed_deferral_spawn, artifact_ref=str(artifact), repo_dir=str(tmp_path),
        base_env=dict(CC), native_leg_fills=[fill], monitoring_policy="heartbeat_only",
    )
    assert len(result.legs) == len(board.seats) and not result.usable_legs
    assert all(leg.status == "UNAVAILABLE" for leg in result.legs)
    assert all("review_monitoring_unsupported_route:native_fill" in (leg.detail or "") for leg in result.legs)
    assert all(getattr(leg, "_review_monitoring", {}).get("terminal_reason") == "policy_refusal" for leg in result.legs)


def test_bounded_policy_still_binds_a_valid_native_fill(tmp_path, monkeypatch):
    """Control: the same bound fill under the default bounded policy binds as before (EC-REVIEWTRUTH-14),
    so the refusal keys on the policy alone and bounded native-fill behaviour is preserved."""
    from harden_tdd_guard import invoke_sanctioned_review_transport
    from test_native_claude_seat_fill import CC, _bound_fill, _typed_deferral_spawn
    artifact = tmp_path / "bundle.md"
    artifact.write_text("review me\n")
    board = supported_board()
    seat = next(s for s in board.seats if s.harness == "claude")
    fill = _bound_fill(panel.NativeLegFill, board, seat, artifact.read_text())
    result = invoke_sanctioned_review_transport(
        board, "", spawn=_typed_deferral_spawn, artifact_ref=str(artifact), repo_dir=str(tmp_path),
        base_env=dict(CC), native_leg_fills=[fill],
    )
    claude = next(leg for leg in result.legs if leg.leg == "claude")
    assert claude.status == "OK" and claude.usable and claude.detail == "native_fill"


def test_cli_refuses_native_leg_with_heartbeat_only_before_loading_the_fill(tmp_path, monkeypatch, capsys):
    from phase_loop_runtime import cli
    from phase_loop_runtime.advisor_board import composition
    monkeypatch.setattr(composition, "compose_review_board", lambda: pytest.fail("auth composition"))
    monkeypatch.setattr(panel, "load_native_leg_fills", lambda spec: pytest.fail("the fill was loaded"))
    rc = cli._advisor_board_command(args=SimpleNamespace(
        artifact=str(tmp_path / "need-not-exist"), monitoring_policy="heartbeat_only", json=True,
        native_legs=["claude=" + str(tmp_path / "absent")],
    ))
    assert rc == 2
    record = json.loads(capsys.readouterr().out)
    assert record["status"] == "UNAVAILABLE" and record["monitoring"]["terminal_reason"] == "policy_refusal"
    assert "native_fill" in record["monitoring"]["diagnostic"]


def _host_pid(record: str, timeout_s: float = 5.0) -> int:
    """Host PID for a ``"<pid-namespace link> <namespace-local pid>"`` record.

    Inside the owner wrapper /proc is the namespace's OWN procfs (agent-harness#1003), so a
    process can only report its namespace-local PID; the host PID is resolved from outside
    through the host /proc (the process whose pid namespace matches and whose innermost
    ``NSpid`` is that PID).
    """
    link, local = record.split()
    deadline = time.monotonic() + timeout_s
    while True:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                if os.readlink(f"/proc/{entry}/ns/pid") != link:
                    continue
                nspid = next(line for line in Path(f"/proc/{entry}/status").read_text().splitlines()
                             if line.startswith("NSpid:"))
            except (OSError, StopIteration):
                continue
            if nspid.split()[-1] == local:
                return int(entry)
        if time.monotonic() >= deadline:
            raise AssertionError(f"no host process for {record!r}")
        time.sleep(.02)


# --------------------------------------------------------------------------------------
# agent-harness#1994: the broker client's cleanup and the broker root's retention.
# --------------------------------------------------------------------------------------

def _spy_terminations(monkeypatch):
    calls = []
    real = panel._terminate_process_group

    def spy(proc, **kwargs):
        calls.append(proc)
        return real(proc, **kwargs)

    monkeypatch.setattr(panel, "_terminate_process_group", spy)
    return calls


def _is_client(proc) -> bool:
    return list(getattr(proc, "args", ()) or ())[:1] == ["/usr/bin/bwrap"]


def _discard_root(broker) -> None:
    import shutil

    shutil.rmtree(broker.root, ignore_errors=True)


def _ok_adapter(is_quiescent=lambda: True, invoke=lambda: ("OK", "review complete")):
    return backing._make_broker_inference_adapter(invoke, lambda: None, is_quiescent)


def test_broker_normal_completion_cleans_up_the_client_through_the_shared_helper(
        tmp_path, monkeypatch):
    calls = _spy_terminations(monkeypatch)
    with real_broker(tmp_path) as (broker, _auth):
        response, evidence = broker.run_credentialless_client(_ok_adapter(), deadline_s=None)
        assert response["status"] == "OK"
        assert [proc for proc in calls if _is_client(proc)]
        assert evidence["child_quiescent"] is True


def test_broker_unproven_client_tree_fails_closed_and_retains_the_root(
        tmp_path, monkeypatch):
    from phase_loop_runtime import provider_tree_proof as tree_proof

    monkeypatch.setattr(panel, "_PROCESS_GROUP_TERM_GRACE_S", 0.2)
    monkeypatch.setattr(panel, "_PROCESS_GROUP_KILL_GRACE_S", 0.5)
    unfinished = []
    real_complete = tree_proof.BwrapLaunch.complete

    def complete(self, proc, **kwargs):
        result = real_complete(self, proc, **kwargs)
        read_fd, write_fd = os.pipe()
        unfinished.append(write_fd)
        # An unfinished witness: its tree never reports completion.
        proc._phase_loop_proof = tree_proof.TreeProof.bwrap_init(read_fd)
        return result

    monkeypatch.setattr(tree_proof.BwrapLaunch, "complete", complete)
    try:
        with real_broker(tmp_path) as (broker, _auth):
            with pytest.raises(panel.ProviderProcessGroupQuiescenceError) as raised:
                broker.run_credentialless_client(_ok_adapter(), deadline_s=None)
            notes = getattr(raised.value, "__notes__", [])
            assert "client_proof=bwrap_init:INCOMPLETE" in notes, notes
            assert broker.evidence["child_quiescent"] is False
            broker.close()
            retained = broker.root.exists()
            removed = broker.evidence["cleanup_root_removed"]
            _discard_root(broker)
            assert retained and removed is False
    finally:
        for fd in unfinished:
            os.close(fd)


def test_broker_abnormal_completion_cleans_up_the_client_through_the_shared_helper(
        tmp_path, monkeypatch):
    calls = _spy_terminations(monkeypatch)

    def infer():
        raise ValueError("injected inference failure")

    with real_broker(tmp_path) as (broker, _auth):
        with pytest.raises(Exception):
            broker.run_credentialless_client(_ok_adapter(invoke=infer), deadline_s=None)
        assert [proc for proc in calls if _is_client(proc)]


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("masked", [False, True])
def test_broker_raises_a_gemini_teardown_failure_whatever_else_ended(tmp_path, monkeypatch, masked, cancelled):
    from phase_loop_runtime import gemini_heartbeat

    cancel = threading.Event()

    def infer():
        if cancelled:
            cancel.set()
        try:
            raise gemini_heartbeat.GeminiQuiescenceError("not proven gone")
        finally:
            if masked:
                raise OSError("cleanup")

    with real_broker(tmp_path) as (broker, _auth):
        if masked:  # Its evidence cannot be collected either.
            real_wait = backing._await_client

            def wait(*args, **kwargs):
                try:
                    return real_wait(*args, **kwargs)
                finally:
                    (broker.staged_dir / "review-bundle.md").unlink()

            monkeypatch.setattr(backing, "_await_client", wait)
        with pytest.raises(panel.ProviderProcessGroupQuiescenceError, match="not proven gone"):
            broker.run_credentialless_client(_ok_adapter(invoke=infer), deadline_s=None, cancel_event=cancel)


def test_broker_root_is_retained_while_the_callers_provider_cleanup_is_unproven(tmp_path):
    latch = panel._ProviderQuiescenceLatch()
    unreleased = SimpleNamespace(pid=4_000_000)

    def infer():
        latch._processes[unreleased.pid] = unreleased  # a launch never proven quiescent
        return "OK", "review complete"

    with real_broker(tmp_path) as (broker, _auth):
        try:
            with pytest.raises(panel.ProviderProcessGroupQuiescenceError):
                broker.run_credentialless_client(
                    _ok_adapter(is_quiescent=latch.is_quiescent, invoke=infer), deadline_s=None)
        finally:
            broker.close()
        retained = broker.root.exists()
        removed = broker.evidence["cleanup_root_removed"]
        latch._processes.clear()
        _discard_root(broker)
        assert retained and removed is False

    proven = tmp_path / "proven"
    proven.mkdir()
    with real_broker(proven) as (broker, _auth):
        clean = panel._ProviderQuiescenceLatch()
        broker.run_credentialless_client(_ok_adapter(is_quiescent=clean.is_quiescent),
                                         deadline_s=None)
        broker.close()
        assert not broker.root.exists() and broker.evidence["cleanup_root_removed"]


def test_broker_close_retains_the_root_without_proven_adapter_cleanup(tmp_path):
    with real_broker(tmp_path) as (broker, _auth):
        broker.run_credentialless_client(_ok_adapter(), deadline_s=None)
        broker.close(adapter_quiescent=False)
        assert broker.root.exists() and broker.evidence["cleanup_root_removed"] is False
        broker._adapter = None  # no recorded adapter: the default retains as well
        broker.close()
        assert broker.root.exists()
        broker.close(adapter_quiescent=True)
        assert not broker.root.exists() and broker.evidence["cleanup_root_removed"]


def test_broker_partial_launch_retains_the_root_and_reuse_resets_the_proof(
        tmp_path, monkeypatch):
    from phase_loop_runtime import provider_tree_proof as tree_proof

    def fail(pid, fd, *, deadline):
        raise tree_proof.PinFailure("S2", "injected")

    monkeypatch.setattr(tree_proof, "pin_bwrap_init", fail)
    with real_broker(tmp_path) as (broker, _auth):
        with pytest.raises(ValueError, match="could not be witnessed"):
            broker.run_credentialless_client(_ok_adapter(), deadline_s=None)
        assert broker._client_launched
        broker._quiescence_proven = True  # a stale proof from an earlier use
        with pytest.raises(ValueError):
            broker.run_credentialless_client(_ok_adapter(), deadline_s=None)
        assert broker._quiescence_proven is False
        broker.close(adapter_quiescent=True)
        retained = broker.root.exists()
        _discard_root(broker)
        assert retained


def test_broker_unjoined_server_retains_the_root(tmp_path, monkeypatch):
    monkeypatch.setattr(backing, "_BROKER_TRANSPORT_ALLOWANCE_NS", 200_000_000)
    stuck = threading.Event()

    def serve_once(self, adapter, **_kwargs):
        stuck.wait(30)

    monkeypatch.setattr(backing.ParentUnixBroker, "serve_once", serve_once)
    cancel = threading.Event()
    with real_broker(tmp_path) as (broker, _auth):
        timer = threading.Timer(1.0, cancel.set)
        timer.start()
        try:
            with pytest.raises(panel.ProviderProcessGroupQuiescenceError):
                broker.run_credentialless_client(_ok_adapter(), deadline_s=None,
                                                 cancel_event=cancel)
            assert broker.evidence["child_quiescent"] is True
            assert broker._quiescence_proven is False
            broker.close(adapter_quiescent=True)
            retained = broker.root.exists()
        finally:
            stuck.set()
            timer.cancel()
        _discard_root(broker)
        assert retained


class _RecordingSubprocess:
    def __init__(self, launched):
        self._launched = launched

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def Popen(self, argv, *args, **kwargs):  # noqa: N802 - the module attribute's name
        self._launched.append(list(argv))
        return subprocess.Popen(argv, *args, **kwargs)


def test_broker_client_lifecycle_fds_are_bwrap_options(tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(backing, "subprocess", _RecordingSubprocess(launched))
    with real_broker(tmp_path) as (broker, _auth):
        response, evidence = broker.run_credentialless_client(_ok_adapter(), deadline_s=None)
    (argv,) = [item for item in launched if item[:1] == ["/usr/bin/bwrap"]]
    info, block, python = (argv.index("--info-fd"), argv.index("--block-fd"),
                           argv.index("/usr/bin/python3"))
    assert (info, block) == (1, 3) and block < python
    assert response["status"] == "OK"
    assert evidence["child_returncode"] == 0 and evidence["no_inherited_fd_observed"] is True
