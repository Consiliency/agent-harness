"""Drive the installed CLI entry through one owned seat with hermetic starts."""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
import datetime as dt
import json
import os
import signal
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace

import pytest

from phase_loop_runtime import cli, panel_invoker as panel, seat_smoke as smoke
from phase_loop_runtime import seat_isolation_pass as passes, seat_isolation_probe
from phase_loop_runtime import seat_jail, seat_profile_codex, seat_profile_grok, seat_profiles
from phase_loop_runtime import seat_route, seat_uid, seat_window_supply
from phase_loop_runtime.grok_roll import status as grok_status
from phase_loop_runtime.seat_isolation_boundary import IsolationBoundary, VerifiedBoundary
from phase_loop_runtime.seat_route_contract import NamedException, RoutePolicy
from seat_real_path_guard import _install_real_path_provider_guard

PRIVATE = "provider fixture output 5ce18f"
_CODEX_ADAPTER = panel._exec_jailed_codex_leg
_CLAUDE_LOGIN_PROOF = panel._jailed_claude_login_proof


@pytest.fixture(autouse=True)
def guard(monkeypatch):
    _install_real_path_provider_guard(monkeypatch)


@pytest.fixture
def owned(monkeypatch, tmp_path):
    for leg, register in (("codex", seat_profile_codex.register_codex),
                          ("grok", seat_profile_grok.register_grok)):
        if seat_profiles.profile_for(leg) is None:
            register()

    requests, probes, starts, releases, proxies, inferences = [], [], [], [], [], []
    fixture = SimpleNamespace(
        requests=requests, probes=probes, starts=starts, releases=releases,
        proxies=proxies, inferences=inferences,
        hold=None, grok_measured=True, agy_cold=False, fail=None, revision="v1",
        cancelled=Event(), broker_timeouts=[], stage_roots=[], advance=lambda *_: None,
    )
    monkeypatch.setattr(panel, "_BOARD_CANCEL", panel.ContextVar("smoke_fixture_cancel",
                                                                 default=fixture.cancelled))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_REMOTE_REQUIRED", raising=False)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(seat_jail, "host_identity", lambda: "fixture-host")
    monkeypatch.setattr(seat_jail, "falsifier_layout_identity", lambda: "fixture-layout")
    monkeypatch.setattr(panel, "_gc_stale_panel_scratch", lambda: None)
    monkeypatch.setattr(panel._sandbox_policy, "staging_root", lambda: tmp_path)
    monkeypatch.setattr(panel._sandbox_policy, "effective_floor_bytes", lambda _: 0)
    monkeypatch.setattr(panel._sandbox_policy, "ensure_staging_space", lambda *_a, **_k: None)
    monkeypatch.setattr(panel._sandbox_policy, "configured_roots", lambda: ())
    monkeypatch.setattr(panel._sandbox_retention, "reap_until_free", lambda *_a, **_k: None)
    monkeypatch.setattr(seat_window_supply, "load", lambda _: SimpleNamespace(ROW_WINDOW_HOLD=fixture.hold))
    monkeypatch.setattr(panel._seat_egress_proxy, "unavailable_code", lambda: None)
    monkeypatch.setattr(seat_route, "_allowlist_digest_for_launch", lambda _: "allowlist")
    monkeypatch.setattr(panel._sandbox_egress, "egress_required", lambda: True)
    monkeypatch.setattr(panel._sandbox_egress, "enforcement_report", lambda **_: {})
    monkeypatch.setattr(panel._seat_egress_proxy, "egress_evidence", lambda _: {})

    @contextmanager
    def proxy(**options):
        proxies.append(options["allowlist_id"])
        yield SimpleNamespace(socket="fixture.sock", proxy_url=panel._seat_egress_proxy.SEAT_PROXY_URL)

    monkeypatch.setattr(panel._seat_egress_proxy, "start_private_proxy", proxy)
    monkeypatch.setattr(panel._seat_egress_proxy, "start_private_gemini_proxy", proxy)
    monkeypatch.setattr(panel._sandbox_egress, "isolated_network",
                        lambda **options: nullcontext(("fixture-net",)))
    monkeypatch.setattr(seat_uid, "holder_pid_from_prefix", lambda _: 42)
    monkeypatch.setattr(panel, "_await_claude_login",
                        lambda *_a: SimpleNamespace(outcome="ready", waited_s=0))
    monkeypatch.setattr(panel._claude_seat_transport, "resolve_jailed_claude_transport",
                        lambda: ("tui", None))
    monkeypatch.setattr(panel, "_jailed_claude_login_proof", lambda *_a, **_k: None)

    for leg in smoke.LEGS:
        profile = seat_profiles.profile_for(leg)
        monkeypatch.setitem(seat_profiles._REGISTRY, leg, replace(
            profile, credential_present=lambda: True, preconditions=(), variant=None,
        ))

    expiry = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)
    fixture.policy = RoutePolicy("seat_route_policy.v1", frozenset(), {
        "claude": NamedException("claude", "open egress", expiry, "fixture"),
    })
    monkeypatch.setattr(seat_route, "load_route_policy", lambda: fixture.policy)

    def boundary(leg):
        return VerifiedBoundary(
            IsolationBoundary(
                leg, "profile", None, None, None, "fixture", "fixture", "fixture", False,
                "fixture", None, "fixture-host", True, True, None, fixture.revision,
            ), None, "fixture-layout",
        )

    fixture.boundary = boundary

    def projection(profile, _env, *, consume, **_kwargs):
        return consume(lambda: boundary(profile.leg), None)

    monkeypatch.setattr(seat_route, "_projection_for_launch", projection)
    monkeypatch.setattr(panel, "_jail_boundary", lambda jail: boundary(jail.leg))

    def qualify(live, *, projection):
        probes.append(live.boundary.leg)
        fixture.advance("qualification")
        if fixture.fail == "probe":
            raise TimeoutError(PRIVATE)
        return live, {"result": "pass"}

    monkeypatch.setattr(seat_isolation_probe, "qualify_boundary", qualify)

    class Capacity:
        def try_lease(self):
            if fixture.fail == "capacity":
                return None
            return SimpleNamespace(seat_id=7, release=lambda: releases.append("lease"))

    monkeypatch.setattr(seat_uid, "SeatIdCapacity", Capacity)
    resolve = seat_route.resolve

    def resolve_route(request, **kwargs):
        assert kwargs["remote"] is seat_route.INACTIVE_REMOTE_RUNG
        assert kwargs["native"] is seat_route.NO_NATIVE_FILL
        requests.append(request)
        return resolve(request, **kwargs)

    monkeypatch.setattr(seat_route, "resolve", resolve_route)
    monkeypatch.setattr(panel, "integrated_seat_subject", lambda _leg, _env: SimpleNamespace(
        binary_sha256="a" * 64, subject_path=tmp_path / "selected-provider",
    ))
    monkeypatch.setattr(grok_status, "query", lambda **_: {
        "subject": {"binary_sha256": "a" * 64, "measured": fixture.grok_measured},
        "decision": {"action": "hold", "reason": "candidate_partial"},
    })

    def admit(_env, *, subject_path, cancel_event):
        assert subject_path == tmp_path / "selected-provider"
        assert cancel_event is panel._BOARD_CANCEL.get() and cancel_event is not None
        if fixture.agy_cold:
            raise ValueError(PRIVATE)
        return SimpleNamespace(source="subject", image=SimpleNamespace(sha256="a" * 64),
                               close=lambda: None)

    monkeypatch.setattr(panel.gemini_heartbeat, "admit", admit)
    monkeypatch.setattr(panel.gemini_heartbeat, "admit_owned_subject",
                        lambda *_a, **_k: pytest.fail("attempted agy first use"))

    class Broker:
        def __init__(self, *_a, **_k):
            self.evidence = {}

        def run_credentialless_client(self, adapter, *, deadline_s, cancel_event):
            fixture.broker_timeouts.append(deadline_s)
            assert cancel_event is panel._BOARD_CANCEL.get() and cancel_event is not None
            status, body = adapter()
            return {"status": status, "text": body}, self.evidence

        def close(self):
            releases.append("broker")

    monkeypatch.setattr(panel, "ParentUnixBroker", Broker)
    monkeypatch.setattr(panel, "_make_broker_inference_adapter", lambda run, *_a: run)
    monkeypatch.setattr(panel, "_require_canonical_jail", lambda _: None)
    monkeypatch.setattr(panel, "_compose_launch_prefix", lambda *_: ["fixture-jail"])
    monkeypatch.setattr(panel, "_compose_seat_jail_prefix", lambda *_: ["fixture-probe"])
    monkeypatch.setattr(panel, "_require_jailed_seat_identity", lambda *_: None)
    monkeypatch.setattr(panel, "_require_launch_proof", lambda _: None)
    monkeypatch.setattr(panel, "_jail_launch_env", lambda *_: {})

    def capped(argv, *, seat_key, before_spawn, **_kwargs):
        assert argv[0] == "fixture-jail"
        assert seat_key.startswith(f"{argv[-1]}:")
        before_spawn()
        starts.append(argv[-1])
        os.write(1, PRIVATE.encode())
        os.write(2, PRIVATE.encode())
        return object()

    monkeypatch.setattr(panel._seat_resource_caps, "capped_popen", capped)

    def prepare(leg, review_dir, *_args, **_options):
        fixture.stage_roots.append(review_dir.parent)
        if leg == "gemini":
            assert panel._OWNED_REVIEW_ATTEMPT.get().agy_binding[1] == "a" * 64
        jail = seat_jail.SeatJail(
            leg=leg, process_owner=(), path_map={}, env={}, pass_fds=(), seccomp_fd=-1,
            profile_id="fixture", profile_digest="fixture", filter_digest="fixture",
        )
        seat = SimpleNamespace(jail=jail, probe_jail=jail, notices=[])
        return SimpleNamespace(seat=seat) if leg == "grok" else seat

    def infer(leg, seat, **options):
        if leg == "grok":
            seat = seat.seat
        attempt = panel._OWNED_REVIEW_ATTEMPT.get()
        inferences.append(options.get("deadline_s", options.get("backstop_s")))
        fixture.advance("admission")
        panel._note_exec_stage("launch")
        panel.launch_provider([leg], process_owner=seat.jail, probe_owner=seat.probe_jail,
                              seat_caps=panel._seat_resource_caps.live_seat_key())
        print(PRIVATE)
        panel.logging.getLogger(__name__).warning(PRIVATE)
        panel._EXEC_OBSERVATION.get()["returncode"] = 0
        fixture.advance("inference")
        if fixture.fail == "duplicate":
            panel.launch_provider([leg], process_owner=seat.jail, probe_owner=seat.probe_jail,
                                  seat_caps=panel._seat_resource_caps.live_seat_key())
        attempt.transition("cleanup")
        fixture.advance("cleanup")
        releases.append("jail")
        if fixture.fail == "cleanup":
            attempt.cleanup_failed = True
        if fixture.fail == "inference":
            options["failure_detail_sink"].append(panel._LegFailure(template="timeout", raw=PRIVATE))
            return "TIMEOUT", ""
        return "OK", PRIVATE + ("\nAGREE" if fixture.fail != "invalid" else "")

    for leg in smoke.LEGS:
        monkeypatch.setattr(panel, f"_prepare_jailed_{leg}",
                            lambda *a, leg=leg, **k: prepare(leg, *a, **k))
        monkeypatch.setattr(panel, f"_exec_jailed_{leg}_leg",
                            lambda *a, leg=leg, **k: infer(leg, *a, **k))
    return fixture


def run(capsys, leg="codex", *args, code=0):
    assert cli.main(["seat-sandbox", "smoke", "--leg", leg, "--json", *args]) == code
    stdout, stderr = capsys.readouterr()
    assert not stderr
    assert PRIVATE not in stdout
    receipt = json.loads(stdout)
    assert set(receipt) == {"schema", "leg", "status", "legs"}
    assert receipt["schema"] == "seat_smoke.v1"
    assert receipt["leg"] == leg
    return receipt


@pytest.mark.parametrize("leg", smoke.LEGS)
def test_one_owned_jail_and_review(owned, capsys, leg):
    receipt = run(capsys, leg)
    attempt, = receipt["legs"]
    assert receipt["status"] == "OK"
    assert attempt["mode_line"] == f"{smoke._LABELS[leg]}: jailed"
    assert attempt["exec"]["stage"] == "launch"
    assert owned.probes == owned.starts == [leg]
    assert owned.releases == ["jail", "broker", "lease"]
    assert all(not path.exists() for path in owned.stage_roots)
    assert owned.inferences == [120.0]
    assert owned.proxies == ([] if leg == "claude" else [seat_profiles.profile_for(leg).allowlist_id])
    assert len(owned.broker_timeouts) == 1


@pytest.mark.parametrize("expire", [False, True])
def test_codex_adapter_projects_review_and_stream_counters(owned, capsys, monkeypatch, expire):
    from phase_loop_runtime import seat_codex_credential as credential
    from phase_loop_runtime.seat_codex_runtime import CODEX_RUNTIME_ROOT

    data = b'{"tokens":{}}'
    copy = credential.CodexSeatCopy(data, (), credential._tokens_sha256({}), int(time.time()) + 900)
    prepare = panel._prepare_jailed_codex
    events = [
        {"type": "turn.started"},
        {"type": "item.completed", "item": {
            "type": "command_execution", "id": "local-read", "status": "completed",
            "exit_code": 0, "aggregated_output": PRIVATE,
        }},
        {"type": "turn.completed"},
    ]
    stream = "".join(json.dumps(event) + "\n" for event in events)
    payload = (
        "import sys\n"
        "prompt = sys.stdin.read()\n"
        "assert 'Read proposal.md in the staged review tree' in prompt\n"
        f"sys.stdout.write({stream!r})\n"
        f"sys.stderr.write({PRIVATE!r})\n"
    )

    def prepare_codex(*args, **kwargs):
        seat = prepare(*args, **kwargs)
        seat.jail = seat.probe_jail = replace(
            seat.jail, provider_argv0=f"{CODEX_RUNTIME_ROOT}/bin/codex",
            env={"HTTPS_PROXY": panel._seat_egress_proxy.SEAT_PROXY_URL},
        )
        seat.codex_copy = copy
        seat.private_proxy_token = b"fixture-proxy"
        seat.seat_dir, seat.holder_pid = args[1], 42
        return seat

    def capped(argv, *, seat_key, before_spawn, **kwargs):
        assert argv[:2] == ["fixture-jail", f"{CODEX_RUNTIME_ROOT}/bin/codex"]
        assert "--json" in argv and seat_key.startswith("codex:")
        before_spawn()
        owned.starts.append("codex")
        if expire:
            panel._OWNED_REVIEW_ATTEMPT.get().inference_deadline = time.monotonic() - 1
        return subprocess.Popen([sys.executable, "-c", payload], **kwargs)

    def read(_holder, _root, name, _cap):
        return data if name == credential.SEAT_AUTH_RELPATH else (PRIVATE + "\nAGREE").encode()

    def cleanup(*_args, **_kwargs):
        panel._OWNED_REVIEW_ATTEMPT.get().transition("cleanup")
        owned.releases.append("jail")

    monkeypatch.setattr(panel, "_prepare_jailed_codex", prepare_codex)
    monkeypatch.setattr(panel, "_exec_jailed_codex_leg", _CODEX_ADAPTER)
    monkeypatch.setattr(panel, "_cleanup_jailed_seat", cleanup)
    monkeypatch.setattr(panel._seat_uid, "read_in_h", read)
    monkeypatch.setattr(panel._seat_resource_caps, "capped_popen", capped)
    attempt, = run(capsys, code=int(expire))["legs"]
    assert owned.starts == ["codex"]
    if expire:
        assert attempt["detail"] == "timeout"
        assert attempt["deadline_phase"] == "inference"
        assert attempt["timing_ms"]["cleanup"] is not None
        assert owned.releases == ["jail", "broker", "lease"]
        return
    assert attempt["exec"] == {
        "exit_code": 0, "signal": None, "stage": "terminal_event",
        "duration_ms": attempt["exec"]["duration_ms"],
        "stdout_bytes": len(stream.encode()), "stderr_bytes": len(PRIVATE.encode()),
        "event_count": 3, "tool_call_count": 1,
    }
    assert attempt["exec"]["duration_ms"] >= 0


def test_claude_login_proof_does_not_consume_review(owned, capsys, monkeypatch):
    prepare = panel._prepare_jailed_claude
    capped = panel._seat_resource_caps.capped_popen
    credentials = panel._seat_credentials
    probes = []

    def prepare_claude(*args, **kwargs):
        seat = prepare(*args, **kwargs)
        seat.seat_dir = args[1]
        seat.token = b"synthetic-test-value"
        seat.source = credentials.SOURCE_LOGIN
        seat.expires_at = None
        seat.login_snapshot = credentials.ClaudeLoginSnapshot(
            credentials.SeatCredential(seat.token, seat.source, None), True,
            credentials.login_context_digest(credentials._session_env({})),
        )
        return seat

    def login(seat, *, quiescence_latch):
        assert quiescence_latch is not None
        result = _CLAUDE_LOGIN_PROOF(seat, {}, quiescence_latch=quiescence_latch)
        attempt = panel._OWNED_REVIEW_ATTEMPT.get()
        assert attempt.inference_deadline is None and not attempt.launched
        probes.append(result.auth_method)
        return result

    def start(argv, *, seat_key, before_spawn, **kwargs):
        if argv[-3:] != ["auth", "status", "--json"]:
            return capped(argv, seat_key=seat_key, before_spawn=before_spawn, **kwargs)
        before_spawn()
        reply = json.dumps(dict(loggedIn=True, apiProvider="firstParty", authMethod="oauth_token"))
        return subprocess.Popen([sys.executable, "-c", f"print({reply!r})"], **kwargs)

    monkeypatch.setattr(panel, "_prepare_jailed_claude", prepare_claude)
    monkeypatch.setattr(panel, "_jailed_claude_login_proof", login)
    monkeypatch.setattr(panel, "_build_claude_auth_jail",
                        lambda seat, *_: replace(seat.jail, provider_argv0="fixture-auth"))
    monkeypatch.setattr(panel._seat_resource_caps, "capped_popen", start)
    run(capsys, "claude")
    assert probes == ["oauth_token"]
    assert owned.starts == ["claude"]


def test_repeat_reuses_verified_files(owned, capsys):
    result = run(capsys, "codex", "--repeat")
    first, second = [leg["isolation"] for leg in result["legs"]]
    assert first["outcome"] == "freshly_qualified"
    assert second["outcome"] == "reused"
    assert second["before"] == second["after"] == first["after"]
    assert first["before"]["evidence_sha256"] is None
    assert first["after"]["pass_mtime_ns"] is not None
    assert first["after"]["evidence_mtime_ns"] is not None
    assert owned.probes == ["codex"]
    assert owned.starts == ["codex", "codex"]
    assert owned.releases == ["jail", "broker", "lease"] * 2


def test_cold_and_warm_short_windows(owned, capsys):
    result = run(capsys, "codex", "--timeout", "90", code=1)["legs"][0]
    assert result["detail"] == "seat_jail_qualification_deadline_insufficient"
    assert result["deadline_phase"] == "qualification"
    assert result["fix"].startswith("Retry with --timeout 900")
    assert result["timing_ms"]["qualification"] is not None
    assert result["timing_ms"]["inference"] is None
    assert owned.starts == owned.probes == []
    run(capsys)
    warm = run(capsys, "codex", "--timeout", "90")["legs"][0]
    assert warm["isolation"]["outcome"] == "reused"
    assert 0 < owned.inferences[-1] <= 72


@pytest.mark.parametrize("fail,detail", [
    ("inference", "timeout"), ("invalid", "leg_execution_failed"),
    ("duplicate", "sandbox_launch_route_disabled"),
    ("cleanup", "seat_sandbox_retained_after_teardown"),
])
def test_failed_review_stops_repeat(owned, capsys, fail, detail):
    owned.fail = fail
    result = run(capsys, "codex", "--repeat", code=1)
    attempt, = result["legs"]
    assert result["status"] == "FAILED"
    assert attempt["detail"] == detail
    assert owned.starts == ["codex"]


@pytest.mark.parametrize("leg,detail", [
    ("grok", "grok_tool_surface_unverified"), ("gemini", "agy_image_unqualified"),
    ("codex", "codex_expired_leg_unfenced"),
])
def test_holds_before_preparation(owned, capsys, leg, detail):
    owned.grok_measured = False
    owned.agy_cold = True
    if leg == "codex":
        owned.hold = detail
    attempt, = run(capsys, leg, code=1)["legs"]
    assert attempt["detail"] == detail
    assert attempt["status"] == "UNAVAILABLE"
    assert attempt["isolation"]["outcome"] == "not_checked"
    assert owned.starts == owned.probes == owned.requests == []


def test_missing_image_uses_owned_subject_refusal(owned, capsys, monkeypatch):
    def unavailable(*_args):
        raise FileNotFoundError(PRIVATE)

    monkeypatch.setattr(panel, "integrated_seat_subject", unavailable)
    attempt, = run(capsys, "gemini", code=1)["legs"]
    assert attempt["detail"] == "board_seat_cli_not_on_path"
    assert owned.starts == owned.probes == []


def test_capacity_refusal_preserves_boundary(owned, capsys):
    owned.fail = "capacity"
    attempt, = run(capsys, code=1)["legs"]
    assert attempt["detail"] == "seat_local_capacity_exhausted"
    assert attempt["isolation"]["outcome"] == "freshly_qualified"
    assert owned.starts == []


def test_cancelled_before_launch(owned, capsys):
    owned.cancelled.set()
    attempt, = run(capsys, code=1)["legs"]
    assert attempt["detail"] == "review_operation_cancelled"
    assert owned.starts == owned.probes == []


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_cli_signal_before_start_cleans_up_and_restores_context(owned, capsys, monkeypatch, signum):
    # Exercise the CLI default rather than injecting a pre-existing cancel event.
    monkeypatch.setattr(panel, "_BOARD_CANCEL", panel.ContextVar("test_default", default=None))
    previous = signal.getsignal(signum)
    observed = []

    def interrupt(phase):
        if phase == "admission":
            handler = signal.getsignal(signum)
            # Never deliver a signal to the test runner's own handler.
            if callable(handler) and handler is not previous:
                signal.raise_signal(signum)
                observed.append(panel._BOARD_CANCEL.get().is_set())

    owned.advance = interrupt
    attempt, = run(capsys, "codex", "--repeat", code=1)["legs"]
    assert observed == [True]
    assert attempt["detail"] == "review_operation_cancelled"
    assert not owned.starts
    assert owned.releases.count("lease") == owned.releases.count("broker") == 1
    assert owned.stage_roots and all(not path.exists() for path in owned.stage_roots)
    assert panel._BOARD_CANCEL.get() is None
    assert signal.getsignal(signum) is previous


def test_signal_during_event_wait_never_reenters_event_set(monkeypatch):
    class GuardedEvent(Event):
        def set(self):
            assert not self.waiting, "signal handler re-entered the event lock"
            super().set()

        def wait(self, timeout=None):
            self.waiting = True
            try:
                handler = signal.getsignal(signal.SIGTERM)
                handler(signal.SIGTERM, None)
                handler(signal.SIGTERM, None)
                return False
            finally:
                self.waiting = False

    parent = GuardedEvent()
    monkeypatch.setattr(panel, "_BOARD_CANCEL", panel.ContextVar("test_parent", default=parent))
    with smoke._command_cancellation() as cancel:
        assert cancel.wait(0.25)
        assert cancel.is_set()
    assert panel._BOARD_CANCEL.get() is parent
    assert parent.is_set()


def test_cancel_during_cleanup_stops_repeat(owned, capsys):
    owned.advance = lambda phase: owned.cancelled.set() if phase == "cleanup" else None
    attempt, = run(capsys, "codex", "--repeat", code=1)["legs"]
    assert attempt["status"] == "FAILED"
    assert attempt["detail"] == "review_operation_cancelled"
    assert owned.starts == ["codex"]
    assert owned.releases == ["jail", "broker", "lease"]


def test_staging_timeout_is_admission(owned, capsys, monkeypatch):
    def timeout(*args):
        raise subprocess.TimeoutExpired("fixture", 1)

    monkeypatch.setattr(smoke, "_stage_authority", timeout)
    attempt, = run(capsys, code=1)["legs"]
    assert attempt["deadline_phase"] == "admission"
    assert attempt["detail"] == "timeout"
    assert owned.starts == []


def test_repeat_exposes_republication_of_same_key(owned, capsys, monkeypatch):
    original = smoke._attempt

    def publish_after_first(*args):
        result = original(*args)
        if len(owned.starts) == 1:
            passes._publish(passes._store(), owned.boundary("codex"), {"result": "pass"})
            for artifact in passes._store().glob("*.json"):
                os.utime(artifact, ns=(10_000_000, 20_000_000))
        return result

    monkeypatch.setattr(smoke, "_attempt", publish_after_first)
    first, second = [a["isolation"] for a in run(capsys, "codex", "--repeat")["legs"]]
    assert second["outcome"] == "reused"
    assert first["after"]["pass_key_digest"] == second["before"]["pass_key_digest"]
    assert first["after"] != second["before"] == second["after"]


def test_concurrent_publication_is_not_reuse(owned, capsys, monkeypatch):
    original = passes.seat_jail_autoqualify._acquire_lock

    def concurrent(*args, **kwargs):
        lock = original(*args, **kwargs)
        live = owned.boundary("codex")
        passes._publish(passes._store(), live, {"result": "pass"})
        for artifact in passes._store().glob("*.json"):
            os.utime(artifact, ns=(10_000_000, 20_000_000))
        return lock

    monkeypatch.setattr(passes.seat_jail_autoqualify, "_acquire_lock", concurrent)
    first, second = [a["isolation"] for a in run(capsys, "codex", "--repeat")["legs"]]
    assert first["outcome"] == "concurrently_published"
    assert first["before"]["evidence_sha256"] is None
    assert first["after"]["pass_mtime_ns"] == first["after"]["evidence_mtime_ns"] == 20_000_000
    assert second["outcome"] == "reused"
    assert second["before"] == first["after"]
    assert owned.probes == []


def test_boundary_change_has_a_different_key(owned, capsys):
    first, = run(capsys)["legs"]
    owned.revision = "v2"
    second, = run(capsys)["legs"]
    assert first["isolation"]["after"]["pass_key_digest"] != second["isolation"]["after"]["pass_key_digest"]
    assert second["isolation"]["outcome"] == "freshly_qualified"
    assert owned.probes == ["codex", "codex"]


def test_phase_accounting_with_one_clock(owned, capsys, monkeypatch):
    now = time.monotonic()
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(smoke, "time", clock)
    monkeypatch.setattr(passes, "time", clock)

    def advance(phase):
        nonlocal now
        now += {"qualification": 601, "admission": 5, "inference": 11, "cleanup": 3}[phase]

    # A cold probe must finish within its own 600-second reservation.
    owned.advance = advance
    attempt, = run(capsys, code=1)["legs"]
    assert attempt["timing_ms"]["qualification"] == 601_000
    assert attempt["detail"] == "seat_jail_qualification_retry_exhausted"
    assert owned.starts == []


def test_separate_inference_and_cleanup_reserves(owned, capsys, monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(smoke, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(passes, "time", SimpleNamespace(monotonic=lambda: now))
    deadlines = []

    def advance(phase):
        nonlocal now
        attempt = panel._OWNED_REVIEW_ATTEMPT.get()
        if phase == "inference":
            deadlines.append(attempt.inference_deadline - now)
        now += {"qualification": 550, "admission": 200, "inference": 11, "cleanup": 3}[phase]

    owned.advance = advance
    attempt, = run(capsys)["legs"]
    assert attempt["timing_ms"] == {
        "admission": 200_000, "qualification": 550_000,
        "inference": 11_000, "cleanup": 3_000,
    }
    assert deadlines == [120.0]


def test_cold_budget_rechecked_under_lock(owned, capsys, monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(smoke, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(passes, "time", SimpleNamespace(monotonic=lambda: now))
    acquire = passes.seat_jail_autoqualify._acquire_lock

    def wait(*args, **kwargs):
        nonlocal now
        fd = acquire(*args, **kwargs)
        now += 151
        return fd

    monkeypatch.setattr(passes.seat_jail_autoqualify, "_acquire_lock", wait)
    attempt, = run(capsys, code=1)["legs"]
    assert attempt["detail"] == "seat_jail_qualification_deadline_insufficient"
    assert attempt["fix"] == "Retry when the full cold qualification budget is available."
    assert attempt["deadline_phase"] == "qualification"
    assert owned.probes == owned.starts == []


def test_policy_routed_row_never_offers_remote(owned, capsys):
    owned.policy = replace(owned.policy, routed_remote=frozenset({("codex", "standard"),
                                                                  ("codex", "team")}))
    attempt, = run(capsys, "codex", "--repeat", code=1)["legs"]
    assert attempt["detail"] == "seat_route_row_remote"
    assert owned.requests == owned.probes == owned.starts == []


def test_monitored_launch_keeps_attempt_deadlines(owned, capsys, monkeypatch):
    backing = smoke.backing
    prepare = backing.prepare_review_isolation_authorization
    dispatch = panel._default_spawn_via_provider
    preflight = panel._seat_preflight.LaunchPreflight
    def monitored_dispatch(*args, **kwargs):
        # The synthetic monitor must use the command's cancellation source,
        # which also observes signals, not just the inherited parent Event.
        cancel = panel._BOARD_CANCEL.get()
        assert cancel.event is owned.cancelled
        monitor = SimpleNamespace(cancel=cancel, record={}, observe=lambda: None)
        return dispatch(*args, **kwargs, review_monitor=monitor)

    observed = []

    def monitored_preflight(*args, **kwargs):
        if args[0] is panel._seat_preflight.LaunchPreflightRole.REGISTERED_JAIL:
            attempt = panel._OWNED_REVIEW_ATTEMPT.get()
            assert kwargs["cancel"] is attempt.cancel is panel._BOARD_CANCEL.get()
            assert kwargs["deadline_at"] == attempt.deadline
            observed.append(attempt.qualification_deadline)
        return preflight(*args, **kwargs)

    monkeypatch.setattr(backing, "prepare_review_isolation_authorization",
                        lambda *a, **k: prepare(*a, **k, monitoring_policy="heartbeat_only"))
    monkeypatch.setattr(panel, "_default_spawn_via_provider", monitored_dispatch)
    monkeypatch.setattr(panel._seat_preflight, "LaunchPreflight", monitored_preflight)
    run(capsys)
    assert owned.broker_timeouts == [None]
    assert observed == [owned.requests[0].qualification_deadline_at]


def test_detail_allowlist_comes_from_owned_code_registries():
    from phase_loop_runtime import leg_detail_vocabulary, sandbox_placement, seat_route_contract
    from phase_loop_runtime.advisor_board import composition
    from phase_loop_runtime.seat_window_supply_codex import _ROW_WINDOW_HOLD_CODE

    assert smoke.DETAIL_CODES <= (
        leg_detail_vocabulary.RESERVED_DETAIL_VOCABULARY | set(seat_jail.NOTICES)
        | set(seat_route_contract.CODES) | sandbox_placement.PLACEMENT_CODES
        | {composition.SEAT_CLI_NOT_ON_PATH, composition.SEAT_NOT_LOGGED_IN,
           composition.SEAT_UNAUTHENTICATED, sandbox_placement._LAUNCH_ROUTE_DISABLED,
           _ROW_WINDOW_HOLD_CODE}
    )


def test_cache_reports_backoff_and_retries_after_expiry(owned, capsys, monkeypatch):
    now = time.time()
    clock = SimpleNamespace(monotonic=time.monotonic, time=lambda: now)
    monkeypatch.setattr(passes.seat_jail_autoqualify, "time", clock)
    owned.fail = "probe"
    first, = run(capsys, code=1)["legs"]
    assert first["detail"] == "seat_jail_qualification_retry_exhausted"
    second, = run(capsys, code=1)["legs"]
    assert second["detail"] == first["detail"]
    assert second["fix"] == "Retry after the qualification backoff."
    assert owned.probes == ["codex"]
    now += 100_000
    owned.fail = None
    assert run(capsys)["legs"][0]["isolation"]["outcome"] == "freshly_qualified"
    assert owned.probes == ["codex", "codex"]


def test_human_summary_uses_same_projection(owned, capsys):
    assert cli.main(["seat-sandbox", "smoke", "--leg", "codex"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("Codex smoke OK\n")
    assert "Isolation  freshly_qualified" in out
    assert PRIVATE not in out + err
    assert not err


@pytest.mark.parametrize("args", [
    ["smoke"], ["smoke", "--leg", "pi"], ["smoke", "--leg", "codex", "file"],
    ["smoke", "--leg", "codex", "--force"], ["smoke", "--leg", "codex", "--timeout", "0"],
    ["smoke", "--leg", "codex", "--timeout", "901"], ["qualify", "--repeat"],
    ["token-status", "--json"], ["reap", "file", "--timeout", "60"],
])
def test_usage(args):
    try:
        assert cli.main(["seat-sandbox", *args]) == 2
    except SystemExit as exc:
        assert exc.code == 2
