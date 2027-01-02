"""agent-harness#1132, plan amendment A3: a short Claude login is waited for, read-only.

The harness never runs the Claude CLI to renew a credential. A jailed Claude seat whose login
is short of the launch margin waits -- before staging, reading the store read-only -- for its
owner to renew it; renewed, it runs jailed; not renewed in time (or no wait allowed), it is
DEGRADED and NOT RUN with ``claude_seat_login_token_expiring`` -- never a toolless (sealed)
substitute (plan amendment A3b). Fakes only.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import threading
import time
import types
from pathlib import Path

import pytest

from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_credentials as sc
from phase_loop_runtime import seat_jail


def _login(expires_at):
    return sc.LoginToken(b"fake-login-access-token", expires_at)


class _Clock:
    """A fake wall and monotonic clock; ``wait`` advances it instead of sleeping."""

    def __init__(self, logins, *, cancel_after=None):
        self.t = 1000.0
        self.waits: list[float] = []
        self._logins = logins
        self._cancel_after = cancel_after

    def now(self):
        return self.t

    def read(self):
        login = self._logins(self.t)
        return login

    def wait(self, seconds):
        self.waits.append(seconds)
        self.t += seconds
        return self._cancel_after is not None and len(self.waits) >= self._cancel_after


@pytest.fixture
def no_override(monkeypatch):
    monkeypatch.setattr(sc, "override_present", lambda: False)


def _await(clock, *, max_wait_s=900.0, poll_s=30.0, margin_s=1800.0):
    return sc.await_login_margin(margin_s, max_wait_s=max_wait_s, poll_s=poll_s,
                                 wait=clock.wait, now=clock.now, monotonic=clock.now,
                                 read_login=clock.read)


# --------------------------------------------------------------------------------------
# The read-only wait itself.
# --------------------------------------------------------------------------------------

def test_a_login_renewed_mid_wait_is_refreshed(no_override):
    clock = _Clock(lambda t: _login(1600.0) if t < 1090 else _login(t + 8 * 3600))
    result = _await(clock)
    assert result.outcome == sc.LOGIN_REFRESHED and result.waited_s == 90.0
    assert clock.waits == [30.0, 30.0, 30.0]


def test_a_login_never_renewed_times_out_at_the_bound(no_override):
    clock = _Clock(lambda t: _login(1600.0))
    result = _await(clock, max_wait_s=100.0)
    assert result.outcome == sc.LOGIN_TIMEOUT and result.waited_s == 100.0
    assert clock.waits == [30.0, 30.0, 30.0, 10.0]


def test_a_wait_of_zero_times_out_without_waiting(no_override):
    clock = _Clock(lambda t: _login(1600.0))
    assert _await(clock, max_wait_s=0.0) == sc.LoginWait(sc.LOGIN_TIMEOUT, 0.0)
    assert clock.waits == []


def test_a_login_that_already_clears_the_margin_is_ready_at_once(no_override):
    clock = _Clock(lambda t: _login(t + 8 * 3600))
    assert _await(clock) == sc.LoginWait(sc.LOGIN_READY, 0.0) and clock.waits == []


def test_a_store_that_becomes_unreadable_mid_wait_is_typed(no_override):
    clock = _Clock(lambda t: _login(1600.0) if t < 1060 else None)
    assert _await(clock).outcome == sc.LOGIN_MISSING


def test_cancellation_interrupts_the_wait(no_override):
    clock = _Clock(lambda t: _login(1600.0), cancel_after=2)
    with pytest.raises(sc.LoginWaitCancelled):
        _await(clock)
    assert len(clock.waits) == 2


def test_an_override_never_waits(monkeypatch):
    monkeypatch.setattr(sc, "override_present", lambda: True)
    clock = _Clock(lambda t: pytest.fail("the login store was read"))
    assert _await(clock) == sc.LoginWait(sc.LOGIN_READY, 0.0)


@pytest.mark.parametrize("value, expected", [(None, 900.0), ("0", 0.0), ("45", 45.0),
                                             ("nonsense", 900.0), ("-1", 900.0)])
def test_the_wait_bound_is_configurable(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv(sc.WAIT_ENV, raising=False)
    else:
        monkeypatch.setenv(sc.WAIT_ENV, value)
    assert sc.login_refresh_wait_s() == expected


# --------------------------------------------------------------------------------------
# The production wait (`_await_claude_login`): read-only, monitored, bounded.
# --------------------------------------------------------------------------------------

def _file_login(monkeypatch, tmp_path, expires_in):
    """A real login store file (the CLI's), read by the real read-only reader."""
    store = Path(sc.claude_config_dir()) / ".credentials.json"
    store.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-login-access-token",
        "expiresAt": (time.time() + expires_in) * 1000}}))
    store.chmod(0o600)
    return store


def test_the_wait_runs_nothing_and_reads_the_store_only(monkeypatch, tmp_path):
    store = _file_login(monkeypatch, tmp_path, 120)
    spawned: list = []
    for name in ("Popen", "run", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, lambda *a, **k: spawned.append(a) or pytest.fail(
            "a process was started during the login wait"))
    monkeypatch.setenv(sc.WAIT_ENV, "5")
    monkeypatch.setenv(sc.POLL_ENV, "1")
    renewer = threading.Timer(1.5, lambda: store.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-renewed-token", "expiresAt": (time.time() + 8 * 3600) * 1000}})))
    renewer.start()
    try:
        result = pi._await_claude_login(None, None)
    finally:
        renewer.cancel()
    assert result.outcome == sc.LOGIN_REFRESHED and spawned == []


def _monitor(tmp_path):
    return pi._ReviewMonitor(tmp_path / "monitor.json", "inv", 0, threading.Event())


def test_heartbeat_only_records_a_login_wait_not_a_stall(monkeypatch, tmp_path):
    monitor = _monitor(tmp_path)
    monitor.started -= 10_000                          # long before the wait began
    seen = []
    monkeypatch.setattr(sc, "login_seconds_left", lambda margin_s, **k: 60.0)

    def _fake(margin_s, *, max_wait_s, poll_s, wait, **k):
        seen.append(json.loads((tmp_path / "monitor.json").read_text())["login_wait"])
        return sc.LoginWait(sc.LOGIN_REFRESHED, 42.0)

    monkeypatch.setattr(sc, "await_login_margin", _fake)
    before = time.monotonic()
    assert pi._await_claude_login(None, monitor).outcome == sc.LOGIN_REFRESHED
    assert seen == [{"state": "awaiting_refresh", "max_wait_s": 900.0, "waited_s": 0.0}]
    record = json.loads((tmp_path / "monitor.json").read_text())
    assert record["login_wait"] == {"state": "refreshed", "max_wait_s": 900.0, "waited_s": 42.0}
    assert record["progress_notice"] is None and record["observation_state"] == "progress_unobserved"
    assert monitor.started >= before                   # the stall clock starts after the wait


def test_a_bounded_wait_is_capped_by_the_legs_deadline(monkeypatch):
    monkeypatch.setenv(sc.WAIT_ENV, "900")
    monkeypatch.setattr(sc, "login_seconds_left", lambda margin_s, **k: 60.0)
    caps = []
    monkeypatch.setattr(sc, "await_login_margin",
                        lambda margin_s, *, max_wait_s, **k: caps.append(max_wait_s)
                        or sc.LoginWait(sc.LOGIN_TIMEOUT, max_wait_s))
    pi._await_claude_login(300, None)
    pi._await_claude_login(None, None)
    assert caps == [300.0, 900.0]


def test_the_monitor_cancel_interrupts_the_production_wait(monkeypatch, tmp_path):
    monitor = _monitor(tmp_path)
    monitor.cancel.set()
    monkeypatch.setenv(sc.WAIT_ENV, "30")
    monkeypatch.setattr(sc, "login_seconds_left", lambda margin_s, **k: 60.0)
    monkeypatch.setattr(sc, "read_login_token", lambda **k: _login(time.time() + 60))
    with pytest.raises(sc.LoginWaitCancelled):
        pi._await_claude_login(None, monitor)


# --------------------------------------------------------------------------------------
# Through the production spawn: renewed -> jailed; not renewed -> sealed; cancelled.
# --------------------------------------------------------------------------------------

def _route_claude_jailed(monkeypatch, *, fake_capacity=True):
    """Configure the real JAILCORE resolver for a provider-free jailed Claude seat."""
    import dataclasses

    from claude_seat_fakes import stand_in_egress_layer
    from phase_loop_runtime import seat_profiles
    from test_seat_route import _admitted_projection

    profile = dataclasses.replace(
        seat_profiles.profile_for("claude"), credential_present=lambda: True,
        preconditions=(),
    )
    monkeypatch.setitem(seat_profiles._REGISTRY, "claude", profile)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    _admitted_projection(monkeypatch)

    class Lease:
        seat_id = 7

        def release(self):
            return None

    class Capacity:
        def try_lease(self):
            return Lease()

    if fake_capacity:
        monkeypatch.setattr(pi._seat_uid, "SeatIdCapacity", Capacity)
        # A provider-free seat gets a fake proxy; the real call sites start their own.
        stand_in_egress_layer(monkeypatch)
    pi._JAILCORE_ROUTE_CACHE.clear()

def _spawn(monkeypatch, tmp_path, outcome, *, review_monitor=None, waited=30.0, jailed_leg=None,
           login_proof=None, prepare=None):
    from test_seat_notices import _FakeBroker

    calls = {"prepare": 0}

    def _route_jail():
        return seat_jail.SeatJail(
            leg="claude", process_owner=(), path_map={}, env={}, pass_fds=(),
            seccomp_fd=-1, profile_id=seat_jail.PROFILE_ID,
            profile_digest=seat_jail.jail_profile_digest("claude"), filter_digest="",
        )

    def _with_route_jails(seat):
        if not hasattr(seat, "jail"):
            seat.jail = _route_jail()
        if not hasattr(seat, "probe_jail"):
            seat.probe_jail = _route_jail()
        return seat

    def _prepare(*_a, **_k):
        calls["prepare"] += 1
        if prepare is not None:
            return _with_route_jails(prepare(*_a, **_k))
        if jailed_leg is not None:
            return _with_route_jails(types.SimpleNamespace(notices=[]))
        raise seat_jail.SeatSandboxRefused("seat_sandbox_refused:jail_build")

    def _stage(_repo, review_dir):
        tree = Path(review_dir) / "pl-panel-stage-x"
        (tree / ".git").mkdir(parents=True)
        (tree / ".git" / "phase-loop-source-commit").write_text("c" * 40)
        return tree

    def _wait(timeout_s, monitor, latch=None):
        if isinstance(outcome, BaseException):
            raise outcome
        return sc.LoginWait(outcome, waited)

    monkeypatch.setattr(pi, "_await_claude_login", _wait)
    _route_claude_jailed(monkeypatch)
    monkeypatch.setattr(pi._sandbox_policy, "select_sandbox_root",
                        lambda **k: pi._sandbox_policy.SandboxRootChoice(
                            host=None, path=tmp_path, fell_back=False, reason=""))
    monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
    monkeypatch.setattr(pi._sandbox_policy, "staging_root", lambda: tmp_path / "staging")
    (tmp_path / "staging").mkdir(exist_ok=True)
    monkeypatch.setattr(pi._review_stage, "stage_review_tree", _stage)
    monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_uid, "subordinate_range", lambda _f, uid=None: (100000, 65536))
    monkeypatch.setattr(pi._seat_uid, "seat_id_count", lambda *a: 1)
    monkeypatch.setattr(pi._seat_uid, "lease_seat_id", lambda _n: contextlib.nullcontext(7))
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network",
                        lambda **k: contextlib.nullcontext(
                            ["nsenter", "-t", "4242", "-U", "--net", "setpriv"]))
    monkeypatch.setattr(pi, "_prepare_jailed_claude", _prepare)
    if jailed_leg is not None:
        # The stub stands for the TUI leg, so the seat selects the TUI unless the test chose.
        if "PHASE_LOOP_PANEL_CLAUDE_ROUTE" not in os.environ:
            monkeypatch.setenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", "tui")
        monkeypatch.setattr(pi, "_exec_jailed_claude_leg", jailed_leg)
        # IF-0-CLAUDE-4 (SEATS CLAUDE): the jailed call site proves the login before any
        # transport launches. These tests are about the wait, so the proof holds; its own
        # failing controls are in test_seats_claude_transport.py.
        if login_proof != "real":
            monkeypatch.setattr(pi, "_jailed_claude_login_proof", login_proof or (
                lambda seat, *a, **k: sc.LoginProof(sc.SOURCE_LOGIN, "oauth_token", "none")))
    monkeypatch.setattr(pi, "ParentUnixBroker", _FakeBroker)
    monkeypatch.setattr(_FakeBroker, "invoked", 0)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(pi, "derive_review_leg_authorization",
                        lambda *a, **k: types.SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12))
    monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    # The sealed route stops at its support probe (no CLI is run in tests).
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a: (False, "missing_claude_cli"))
    monkeypatch.setattr(pi, "_exception_failure", lambda exc: (_ for _ in ()).throw(exc))
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="m", timeout_s=420,
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path, review_monitor=review_monitor,
    )
    calls["launched"] = _FakeBroker.invoked              # any provider launch, sealed or jailed
    return spawned, calls


@pytest.mark.parametrize("outcome", [sc.LOGIN_READY, sc.LOGIN_REFRESHED])
def test_a_renewed_login_launches_the_seat_jailed(monkeypatch, tmp_path, outcome):
    _spawned, calls = _spawn(monkeypatch, tmp_path, outcome)
    assert calls == {"prepare": 1, "launched": 1}     # the jailed route is taken


def test_a_post_launch_terminal_code_never_reenters_the_route_walk(monkeypatch, tmp_path):
    from phase_loop_runtime import seat_route

    resolved = []
    real = seat_route.resolve

    def resolve_once(*args, **kwargs):
        resolved.append(args[0])
        if len(resolved) > 1:
            raise AssertionError("a post-launch code re-entered the route walk")
        return real(*args, **kwargs)

    def terminal(*_args, **_kwargs):
        raise seat_jail.SeatSandboxRefused(seat_jail.refused("output_unsafe"))

    monkeypatch.setattr(seat_route, "resolve", resolve_once)
    spawned, calls = _spawn(
        monkeypatch, tmp_path, sc.LOGIN_READY, jailed_leg=terminal,
    )
    assert len(resolved) == 1
    assert calls == {"prepare": 1, "launched": 1}
    assert tuple(spawned)[:2] == ("DEGRADED", "")
    assert tuple(spawned)[2].template == seat_jail.refused("output_unsafe")


@pytest.mark.parametrize("outcome, code", [
    (sc.LOGIN_TIMEOUT, "claude_seat_login_token_expiring"),
    (sc.LOGIN_MISSING, "claude_seat_token_missing"),
])
def test_a_login_not_renewed_is_degraded_and_not_run(monkeypatch, tmp_path, outcome, code):
    spawned, calls = _spawn(monkeypatch, tmp_path, outcome)
    # Plan amendment A3b: no jail is built and NOTHING is launched -- no sealed substitute.
    assert calls == {"prepare": 0, "launched": 0}
    assert tuple(spawned)[:2] == ("DEGRADED", "")
    assert str(tuple(spawned)[2]) == code
    assert spawned.seat_notices == (code,)
    assert list((tmp_path / "staging").iterdir()) == []


def test_a_seat_with_no_credential_is_degraded_and_not_run(monkeypatch, tmp_path):
    import dataclasses
    from phase_loop_runtime import seat_profiles

    spawned, calls = _spawn(monkeypatch, tmp_path, sc.LOGIN_READY)
    profile = dataclasses.replace(
        seat_profiles.profile_for("claude"), credential_present=lambda: False,
    )
    monkeypatch.setitem(seat_profiles._REGISTRY, "claude", profile)
    pi._JAILCORE_ROUTE_CACHE.clear()
    from test_seat_notices import _FakeBroker

    monkeypatch.setattr(_FakeBroker, "invoked", 0)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="m", timeout_s=420,
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path)
    assert tuple(spawned)[0] == "DEGRADED" and _FakeBroker.invoked == 0
    assert spawned.seat_notices == ("claude_seat_token_missing",)


def test_cancellation_during_the_wait_cancels_the_leg_and_leaves_no_scratch(monkeypatch,
                                                                            tmp_path):
    with pytest.raises(pi._ReviewOperationCancelled):
        _spawn(monkeypatch, tmp_path, sc.LoginWaitCancelled("review_operation_cancelled"))
    assert list((tmp_path / "staging").iterdir()) == []


def test_the_spawn_waits_before_staging_or_holding_a_seat(monkeypatch, tmp_path):
    order: list[str] = []
    real_wait = sc.LoginWait

    def _wait(timeout_s, monitor, latch=None):
        order.append("wait")
        return real_wait(sc.LOGIN_REFRESHED, 1.0)

    _spawned, _calls = _spawn(monkeypatch, tmp_path, sc.LOGIN_REFRESHED)
    monkeypatch.setattr(pi, "_await_claude_login", _wait)
    monkeypatch.setattr(pi._review_stage, "stage_review_tree",
                        lambda *a, **k: order.append("stage") or pytest.fail("stop"))
    monkeypatch.setattr(pi._seat_uid, "lease_seat_id",
                        lambda _n: order.append("lease") or pytest.fail("stop"))
    with contextlib.suppress(BaseException):
        pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="m", timeout_s=420,
            review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path)
    assert order[:1] == ["wait"] and len(order) >= 2


def test_the_suite_never_sleeps_through_a_real_long_login_wait():
    with pytest.raises(pytest.fail.Exception, match="real login wait"):
        sc.await_login_margin(1800.0, max_wait_s=900.0, poll_s=30.0,
                              wait=lambda s: pytest.fail("slept"),
                              read_login=lambda: _login(time.time() + 60))


def test_a_bounded_legs_login_wait_is_charged_to_its_deadline(monkeypatch, tmp_path):
    seen = []

    def _jailed(seat, *, timeout_s, backstop_s, **_k):
        seen.append((timeout_s, backstop_s))
        return "OK", "review\n\nAGREE"

    _spawn(monkeypatch, tmp_path, sc.LOGIN_REFRESHED, waited=30.0, jailed_leg=_jailed)
    assert seen == [(390, 390)]                       # 420 s, less the 30 s waited


# --------------------------------------------------------------------------------------
# agent-harness#1482 / agent-harness#1494: single validated parser for all login-wait
# settings (zero, negative, huge, inf, nan, empty, non-numeric) with a typed notice.
# --------------------------------------------------------------------------------------

_INVALID_SETTING_VALUES = (
    "-1", "-5.5", "-0.0", "-1e-309",
    "86401", "1e9", "1e100", "1e309",
    "inf", "+inf", "-inf", "Infinity",
    "nan", "NaN", "-nan",
    "", "   ",
    "nonsense", "10s",
)


@pytest.mark.parametrize("raw", _INVALID_SETTING_VALUES)
def test_invalid_wait_setting_falls_back_with_typed_notice(caplog, raw):
    with caplog.at_level(logging.WARNING, logger="phase_loop_runtime.seat_credentials"):
        got = sc.login_refresh_wait_s(env={sc.WAIT_ENV: raw})
    assert got == float(sc.DEFAULT_WAIT_S)
    assert any(sc.LOGIN_SETTING_IGNORED in r.getMessage() and sc.WAIT_ENV in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("raw", ("0", "0.0", "1e-325", "1e-309", "0.0005", *_INVALID_SETTING_VALUES))
def test_invalid_poll_setting_falls_back_with_typed_notice(caplog, raw):
    with caplog.at_level(logging.WARNING, logger="phase_loop_runtime.seat_credentials"):
        got = sc.login_refresh_poll_s(env={sc.POLL_ENV: raw})
    assert got == float(sc.DEFAULT_POLL_S)
    assert any(sc.LOGIN_SETTING_IGNORED in r.getMessage() and sc.POLL_ENV in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("raw", _INVALID_SETTING_VALUES)
def test_invalid_margin_setting_falls_back_with_typed_notice(caplog, raw):
    with caplog.at_level(logging.WARNING, logger="phase_loop_runtime.seat_credentials"):
        got = sc.login_margin_s(1800, env={sc.MARGIN_ENV: raw})
    assert got == 1800.0
    assert any(sc.LOGIN_SETTING_IGNORED in r.getMessage() and sc.MARGIN_ENV in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("env_key, reader, raw, expected", [
    (sc.WAIT_ENV, lambda e: sc.login_refresh_wait_s(env=e), None, float(sc.DEFAULT_WAIT_S)),
    (sc.WAIT_ENV, lambda e: sc.login_refresh_wait_s(env=e), "0", 0.0),
    (sc.WAIT_ENV, lambda e: sc.login_refresh_wait_s(env=e), "45.5", 45.5),
    (sc.WAIT_ENV, lambda e: sc.login_refresh_wait_s(env=e), "86400", 86400.0),
    (sc.POLL_ENV, lambda e: sc.login_refresh_poll_s(env=e), None, float(sc.DEFAULT_POLL_S)),
    (sc.POLL_ENV, lambda e: sc.login_refresh_poll_s(env=e), "0.001", 0.001),
    (sc.POLL_ENV, lambda e: sc.login_refresh_poll_s(env=e), "0.5", 0.5),
    (sc.POLL_ENV, lambda e: sc.login_refresh_poll_s(env=e), "86400", 86400.0),
    (sc.MARGIN_ENV, lambda e: sc.login_margin_s(1800, env=e), None, 1800.0),
    (sc.MARGIN_ENV, lambda e: sc.login_margin_s(1800, env=e), "0", 0.0),
    (sc.MARGIN_ENV, lambda e: sc.login_margin_s(1800, env=e), "60", 60.0),
    (sc.MARGIN_ENV, lambda e: sc.login_margin_s(1800, env=e), "86400", 86400.0),
])
def test_valid_or_unset_login_settings_emit_no_ignored_notice(caplog, env_key, reader, raw, expected):
    env = {} if raw is None else {env_key: raw}
    with caplog.at_level(logging.WARNING, logger="phase_loop_runtime.seat_credentials"):
        got = reader(env)
    assert got == expected
    assert not any(sc.LOGIN_SETTING_IGNORED in r.getMessage() for r in caplog.records)


def test_login_setting_ignored_notice_is_renderable_and_outside_od10_vocabulary():
    notice = seat_jail.render_notice(sc.LOGIN_SETTING_IGNORED, "claude:a")
    assert notice is not None
    assert notice.code == sc.LOGIN_SETTING_IGNORED
    assert notice.what and notice.why and notice.fix
    assert sc.LOGIN_SETTING_IGNORED not in seat_jail.NOTICE_CODES


@pytest.mark.parametrize("wait_raw, poll_raw, margin_raw", [
    ("inf", "inf", "inf"),
    ("1e100", "0", "nan"),
    ("", "-5", "nonsense"),
])
def test_await_claude_login_never_overflows_on_invalid_env_settings(
    monkeypatch, caplog, wait_raw, poll_raw, margin_raw,
):
    """agent-harness#1482 / agent-harness#1494: ``PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S=inf``
    (and invalid poll/margin values) fall back to defaults with the typed notice instead of
    crashing ``_await_claude_login`` with ``OverflowError``."""
    monkeypatch.setenv(sc.WAIT_ENV, wait_raw)
    monkeypatch.setenv(sc.POLL_ENV, poll_raw)
    monkeypatch.setenv(sc.MARGIN_ENV, margin_raw)
    seen_margin: list[float] = []
    seen_wait: list[tuple[float, float]] = []

    def _left(margin_s, **k):
        seen_margin.append(margin_s)
        return 60.0

    def _fake_wait(margin_s, *, max_wait_s, poll_s, wait, **k):
        seen_wait.append((max_wait_s, poll_s))
        return sc.LoginWait(sc.LOGIN_TIMEOUT, 0.0)

    monkeypatch.setattr(sc, "login_seconds_left", _left)
    monkeypatch.setattr(sc, "await_login_margin", _fake_wait)
    with caplog.at_level(logging.WARNING):
        result = pi._await_claude_login(None, None)
    assert result.outcome == sc.LOGIN_TIMEOUT
    assert seen_margin == [1800.0]
    assert seen_wait == [(float(sc.DEFAULT_WAIT_S), float(sc.DEFAULT_POLL_S))]
    messages = [r.getMessage() for r in caplog.records]
    for env_name in (sc.WAIT_ENV, sc.POLL_ENV, sc.MARGIN_ENV):
        assert any(sc.LOGIN_SETTING_IGNORED in m and env_name in m for m in messages)
    assert any("waiting up to 900 s" in m for m in messages)


@pytest.mark.parametrize("timeout_s", [
    float("inf"), float("-inf"), float("nan"), 10**400, -5, 0, 0.5, 0.999, True,
])
def test_leg_hard_deadline_and_await_claude_login_reject_invalid_explicit_deadlines(
    monkeypatch, tmp_path, timeout_s,
):
    monkeypatch.delenv(sc.MARGIN_ENV, raising=False)
    assert pi._leg_hard_deadline_s(timeout_s) == pi._MAX_LEG_TIMEOUT_S
    assert pi._leg_deadline_from(timeout_s, tmp_path)[1] == pi._MAX_LEG_TIMEOUT_S
    assert pi._claude_seat_login_margin_s(timeout_s) == float(pi._MAX_LEG_TIMEOUT_S)
    monkeypatch.setenv(sc.WAIT_ENV, "inf")
    seen: list[tuple[float, float]] = []
    monkeypatch.setattr(sc, "login_seconds_left", lambda margin_s, **k: 60.0)
    monkeypatch.setattr(
        sc, "await_login_margin",
        lambda margin_s, *, max_wait_s, poll_s, wait, **k: (
            seen.append((margin_s, max_wait_s)) or sc.LoginWait(sc.LOGIN_TIMEOUT, 0.0)
        ),
    )
    assert pi._await_claude_login(timeout_s, None).outcome == sc.LOGIN_TIMEOUT
    assert seen == [(float(pi._MAX_LEG_TIMEOUT_S), float(sc.DEFAULT_WAIT_S))]


def test_large_finite_explicit_timeout_agrees_across_login_wait_and_launch(monkeypatch, tmp_path):
    """Supported explicit timeouts (including 90,000 s, exact integers above 2**53, and
    truncatable floats >= 1 s) keep one consistent deadline across ``_leg_hard_deadline_s``,
    ``_leg_deadline_from``, ``_claude_seat_login_margin_s``, and ``_codex_seat_deadline_s``."""
    monkeypatch.delenv(sc.MARGIN_ENV, raising=False)
    assert pi._leg_hard_deadline_s(90_000) == 90_000
    assert pi._leg_deadline_from(90_000, tmp_path) == (90_000, 90_000)
    assert pi._claude_seat_login_margin_s(90_000) == 90_000.0
    assert pi._codex_seat_deadline_s(90_000) == 90_000.0
    assert pi._leg_hard_deadline_s(1.5) == 1
    assert pi._leg_deadline_from(1.5, tmp_path) == (1, 1)
    assert pi._claude_seat_login_margin_s(1.5) == 1.0
    big_exact = (1 << 53) + 1
    assert pi._leg_hard_deadline_s(big_exact) == big_exact
    assert pi._leg_deadline_from(big_exact, tmp_path) == (big_exact, big_exact)


@pytest.mark.parametrize("seconds", [None, True, float("-inf"), float("inf"), float("nan"), 10**400, -120.0])
def test_minutes_formatter_never_raises_on_non_finite_or_huge_values(seconds):
    assert pi._minutes(seconds) == 0


def test_malformed_numeric_expiry_in_store_never_crashes_await_claude_login(monkeypatch, tmp_path):
    store = Path(sc.claude_config_dir()) / ".credentials.json"
    for literal in ("-1e309", str(10**400)):
        store.write_text('{"claudeAiOauth": {"accessToken": "fake-token", "expiresAt": ' + literal + "}}")
        store.chmod(0o600)
        assert sc.read_login_token() is None
        assert pi._await_claude_login(None, None) == sc.LoginWait(sc.LOGIN_READY, 0.0)
