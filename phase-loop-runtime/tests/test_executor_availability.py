"""EXECREG lane (c) — is_available (PATH probe) + auth_ok (cached, bounded)."""
from __future__ import annotations

import subprocess

from phase_loop_runtime import executor_availability as ea
from phase_loop_runtime.capability_registry import capability_registry


def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args="probe", returncode=returncode, stdout=stdout, stderr=stderr)


# --- is_available ----------------------------------------------------------

def test_is_available_false_when_binary_absent():
    assert ea.is_executor_available("codex", which=lambda _cli: None) is False


def test_is_available_true_when_binary_present():
    assert ea.is_executor_available("codex", which=lambda _cli: "/usr/bin/codex") is True


def test_is_available_false_for_executors_without_cli():
    # command / manual shell out to no named CLI -> False, never a crash.
    assert ea.is_executor_available("command", which=lambda _cli: "/anything") is False
    assert ea.is_executor_available("manual", which=lambda _cli: "/anything") is False


def test_is_available_probes_the_right_binary():
    seen: list[str] = []

    def which(cli):
        seen.append(cli)
        return None

    ea.is_executor_available("gemini", which=which)  # gemini -> agy
    assert seen == ["agy"]


def test_record_is_available_callable_bound_and_safe():
    # The bound record closure never crashes when the binary is absent.
    record = capability_registry()["pi"]
    assert callable(record.is_available)
    assert isinstance(record.is_available(), bool)


# --- auth_ok ---------------------------------------------------------------

def test_auth_ok_true_when_all_probes_pass():
    ea.clear_auth_cache()
    probes = ("agy --version", "agy --help")
    assert ea.auth_ok_for("gemini", probes, runner=lambda _p: _completed(0)) is True


def test_auth_ok_false_when_a_probe_fails():
    ea.clear_auth_cache()
    probes = ("agy --version", "agy --help")

    def runner(probe):
        return _completed(0) if probe.endswith("--version") else _completed(1)

    assert ea.auth_ok_for("gemini", probes, runner=runner) is False


def test_auth_ok_codex_requires_logged_in_status():
    ea.clear_auth_cache()
    probes = ("codex --version", "codex --help", "codex login status")

    def logged_in(probe):
        return _completed(0, stdout="Logged in as user") if "login status" in probe else _completed(0)

    def logged_out(probe):
        return _completed(0, stdout="Not authenticated") if "login status" in probe else _completed(0)

    assert ea.auth_ok_for("codex", probes, runner=logged_in) is True
    ea.clear_auth_cache()
    assert ea.auth_ok_for("codex", probes, runner=logged_out) is False


def test_auth_ok_honors_cache_bound():
    ea.clear_auth_cache()
    probes = ("agy --version",)
    calls = {"n": 0}

    def runner(_probe):
        calls["n"] += 1
        return _completed(0)

    # First call at t=0 runs the probe; a second within TTL reuses the cache.
    assert ea.auth_ok_for("gemini", probes, now=0.0, ttl_seconds=300.0, runner=runner) is True
    assert ea.auth_ok_for("gemini", probes, now=100.0, ttl_seconds=300.0, runner=runner) is True
    assert calls["n"] == 1, "auth_ok re-ran probes inside the TTL window (cache not honored)"

    # After the TTL elapses the probe re-runs.
    assert ea.auth_ok_for("gemini", probes, now=400.0, ttl_seconds=300.0, runner=runner) is True
    assert calls["n"] == 2, "auth_ok did not re-run probes after the TTL bound elapsed"


def test_auth_ok_cache_keyed_by_probes_not_just_executor():
    # CR regression (codex minor): a call with a DIFFERENT probe tuple must not
    # reuse a prior verdict cached under the same executor.
    ea.clear_auth_cache()
    passing = ("agy --version",)
    failing = ("agy --version", "agy login status")

    assert ea.auth_ok_for("gemini", passing, now=0.0, runner=lambda _p: _completed(0)) is True
    # Same executor, different probes that fail -> must re-evaluate, not reuse True.
    def runner(probe):
        return _completed(0) if probe.endswith("--version") else _completed(1)

    assert ea.auth_ok_for("gemini", failing, now=1.0, runner=runner) is False


def test_record_auth_ok_callable_bound():
    record = capability_registry()["codex"]
    assert callable(record.auth_ok)


# --- probe timeout + fail-closed (AUTOSEL change #2) ------------------------

def test_run_probe_passes_a_strict_timeout(tmp_path):
    # The real probe runner must bound the subprocess so a hung CLI cannot freeze
    # the dispatch hot path. A sleep longer than the bound raises TimeoutExpired.
    import pytest

    from ._seat_prereq import sleep_runnable_as_seat_provider

    # The seat runs a probe from a file named `provider`; a multicall `sleep` (Ubuntu
    # 26.04's uutils) exits at once there, so the stand-in is one that still sleeps.
    sleep = sleep_runnable_as_seat_provider(tmp_path)
    with pytest.raises(subprocess.TimeoutExpired):
        ea._run_probe(f"{sleep} {ea._PROBE_TIMEOUT_SECONDS + 5}")


def test_auth_ok_fails_closed_on_probe_timeout():
    ea.clear_auth_cache()
    probes = ("codex --version", "codex login status")

    def timing_out(_probe):
        raise subprocess.TimeoutExpired(cmd=_probe, timeout=ea._PROBE_TIMEOUT_SECONDS)

    # A wedged CLI => auth gate fails CLOSED (unusable), never a crash, never a pass.
    assert ea.auth_ok_for("codex", probes, runner=timing_out) is False


def test_auth_ok_fails_closed_when_first_probe_times_out_before_later_pass():
    ea.clear_auth_cache()
    probes = ("agy --version", "agy --help")

    def runner(probe):
        if probe.endswith("--version"):
            raise subprocess.TimeoutExpired(cmd=probe, timeout=ea._PROBE_TIMEOUT_SECONDS)
        return _completed(0)

    assert ea.auth_ok_for("gemini", probes, runner=runner) is False


# --- codex logged-out probe (agent-harness#1528, SEATS CODEX SL-1.3) --------------

_CODEX_PROBES = ("codex --version", "codex --help", "codex login status")


def _codex_status(stdout: str = "", stderr: str = "", returncode: int = 0):
    def runner(probe):
        if probe == "codex login status":
            return _completed(returncode, stdout=stdout, stderr=stderr)
        return _completed(0)

    return runner


import pytest  # noqa: E402


@pytest.mark.parametrize("status", (
    "Not logged in", "not logged in", "NOT LOGGED IN", "Not logged in\n", "  Not  logged\nin ",
    "Not signed in",
))
@pytest.mark.parametrize("stream", ("stdout", "stderr"))
def test_codex_not_logged_in_is_a_logged_out_probe(status, stream):
    ea.clear_auth_cache()
    runner = _codex_status(**{stream: status})
    assert ea.auth_ok_for("codex", _CODEX_PROBES, runner=runner) is False
    refusal = ea.auth_refusal_for("codex", _CODEX_PROBES)
    assert refusal is not None
    assert (refusal.kind, refusal.probe) == ("not_logged_in", "codex login status")


@pytest.mark.parametrize("status", ("Logged in using ChatGPT", "Logged in using an API key"))
def test_codex_logged_in_status_passes(status):
    ea.clear_auth_cache()
    assert ea.auth_ok_for("codex", _CODEX_PROBES, runner=_codex_status(stderr=status)) is True
    assert ea.auth_refusal_for("codex", _CODEX_PROBES) is None


def test_codex_logged_out_with_a_failing_exit_stays_refused():
    ea.clear_auth_cache()
    runner = _codex_status(stderr="Not logged in", returncode=1)
    assert ea.auth_ok_for("codex", _CODEX_PROBES, runner=runner) is False
    assert ea.auth_refusal_for("codex", _CODEX_PROBES).kind == "nonzero_exit"


def test_the_codex_record_gate_reads_not_logged_in_as_logged_out(monkeypatch):
    # Path-entered: the registry's own auth_ok closure, through auth_ok_for and the probe
    # verdict, with only the process launch replaced.
    ea.clear_auth_cache()
    seen: list[str] = []

    def probe(command):
        seen.append(command)
        return _completed(0, stdout="Not logged in") if command == "codex login status" \
            else _completed(0)

    monkeypatch.setattr(ea, "_run_probe", probe)
    record = capability_registry()["codex"]
    assert record.auth_ok() is False
    assert "codex login status" in seen
    ea.clear_auth_cache()
    monkeypatch.setattr(
        ea, "_run_probe",
        lambda command: _completed(0, stderr="Logged in using ChatGPT")
        if command == "codex login status" else _completed(0))
    assert record.auth_ok() is True
    ea.clear_auth_cache()


# --- probe-gate fidelity (agent-harness#1523) -------------------------------------

def test_clear_auth_cache_clears_both_verdict_and_refusal():
    """grok F10/M3: clear_auth_cache drops both the cached verdict and recorded refusal."""
    ea.clear_auth_cache()
    probes = ("grok --version",)
    calls = {"n": 0}

    def runner(_probe):
        calls["n"] += 1
        return _completed(1) if calls["n"] == 1 else _completed(0)

    assert ea.auth_ok_for("grok", probes, now=0.0, ttl_seconds=300.0, runner=runner) is False
    refusal = ea.auth_refusal_for("grok", probes)
    assert refusal == ea.ProbeRefusal("nonzero_exit", "grok --version", returncode=1)

    ea.clear_auth_cache()
    assert ea.auth_refusal_for("grok", probes) is None
    assert ea.auth_ok_for("grok", probes, now=1.0, ttl_seconds=300.0, runner=runner) is True
    assert calls["n"] == 2
    assert ea.auth_refusal_for("grok", probes) is None


def test_verdict_and_refusal_are_recorded_atomically_across_transitions_and_threads(monkeypatch):
    """grok F10 (agent-harness#1523): verdict and refusal live in one cache entry and
    composition consumes the exact evaluation's refusal even when a concurrent cache miss
    overwrites the cache with a passing probe before composition finishes."""
    import threading

    from phase_loop_runtime import sandbox_policy
    from phase_loop_runtime.advisor_board import backing, composition

    ea.clear_auth_cache()
    probes = ("grok --version",)
    assert ea.auth_ok_for("grok", probes, now=0.0, ttl_seconds=10.0, runner=lambda _p: _completed(1)) is False
    assert ea.auth_refusal_for("grok", probes) is not None
    # Passing after TTL elapses atomically replaces both verdict and refusal in one entry.
    assert ea.auth_ok_for("grok", probes, now=20.0, ttl_seconds=10.0, runner=lambda _p: _completed(0)) is True
    assert ea.auth_refusal_for("grok", probes) is None

    # Forced concurrent interleaving through the real composition path:
    # Thread A (board composition) runs a failing scratch-space probe; Thread B runs an
    # overlapping cache miss that succeeds and writes (True, None) to _auth_cache BEFORE
    # Thread A returns from default_board_auth_verdict -> compose_review_board_report.
    ea.clear_auth_cache()
    grok_probes = tuple(capability_registry()["grok"].auth_preflight_probes)
    both_entered_miss = threading.Barrier(2, timeout=5.0)
    a_cached_failure = threading.Event()
    b_published_pass = threading.Event()
    errors: list[BaseException] = []
    composed_holder: list[composition.ReviewComposition] = []

    def interleaved_probe(probe: str) -> subprocess.CompletedProcess:
        if not probe.startswith("grok"):
            return _completed(0, stdout='{"loggedIn": true}' if "claude auth" in probe else "Logged in")
        if probe == grok_probes[0]:
            both_entered_miss.wait()
            if threading.current_thread().name == "comp":
                raise sandbox_policy.SandboxRamBackedError("synthetic ram-only scratch")
            assert a_cached_failure.wait(timeout=5.0)
        return _completed(0)

    real_verdict_for = ea.auth_verdict_for

    def synced_verdict_for(executor, p, **kwargs):
        ok, refusal = real_verdict_for(executor, p, **kwargs)
        if executor == "grok":
            if threading.current_thread().name == "comp":
                a_cached_failure.set()
                assert b_published_pass.wait(timeout=5.0)
            else:
                b_published_pass.set()
        return ok, refusal

    monkeypatch.setattr(ea, "_run_probe", interleaved_probe)
    monkeypatch.setattr(ea, "auth_verdict_for", synced_verdict_for)

    def run_composition():
        try:
            backing.prepare_review_composition_authorization()
            try:
                composed_holder.append(
                    composition.compose_review_board_report(
                        is_available=lambda _v: True,
                        auth_ok=composition.default_board_auth_ok,
                    )
                )
            finally:
                backing.clear_review_composition_authorization()
        except BaseException as exc:
            errors.append(exc)

    def run_concurrent_pass():
        try:
            assert ea.auth_ok_for("grok", grok_probes) is True
        except BaseException as exc:
            errors.append(exc)

    t_comp = threading.Thread(target=run_composition, name="comp")
    t_pass = threading.Thread(target=run_concurrent_pass, name="pass")
    t_comp.start()
    t_pass.start()
    t_comp.join(timeout=10.0)
    t_pass.join(timeout=10.0)
    assert not t_comp.is_alive() and not t_pass.is_alive()
    assert not errors, errors
    # Cache now holds the concurrent passing verdict (refusal cleared atomically).
    assert ea.auth_refusal_for("grok", grok_probes) is None
    # Yet the composition thread still received its OWN paired scratch-space refusal,
    # never falling back to board_seat_unauthenticated.
    assert len(composed_holder) == 1
    by_vendor = {seat.vendor: seat for seat in composed_holder[0].excluded}
    assert by_vendor["grok"].code == composition.SEAT_SCRATCH_UNAVAILABLE
    ea.clear_auth_cache()


def test_run_probe_scratch_space_refusal_reports_typed_code(monkeypatch):
    """grok F7: a scratch-space refusal in _run_probe reports scratch_unavailable /
    board_seat_scratch_unavailable instead of nonzero_exit (exit 1), without leaking exc text."""
    from phase_loop_runtime import sandbox_policy

    ea.clear_auth_cache()
    secret_path = "/home/private_operator/ram-only-tmp"

    def refuse_scratch(_env, _decision):
        raise sandbox_policy.SandboxRamBackedError(f"refused RAM-backed {secret_path}")

    monkeypatch.setattr(sandbox_policy, "child_scratch_env", refuse_scratch)
    probes = ("grok --version",)
    assert ea.auth_ok_for("grok", probes) is False
    refusal = ea.auth_refusal_for("grok", probes)
    assert refusal == ea.ProbeRefusal(
        "scratch_unavailable",
        "grok --version",
        code="board_seat_scratch_unavailable",
        exception="SandboxRamBackedError",
    )
    assert secret_path not in repr(refusal)
    ea.clear_auth_cache()
