"""A review-board seat is never dropped silently (agent-harness#1431, agent-harness#1420).

The fault: on a host whose agy build is outside the runtime's shipped set and has no local
qualification record for this runtime, the Gemini seat's probe raised
``AgyImageUnqualified``; the probe gate swallowed it into ``False``; composition dropped
Gemini and backfilled a second Grok seat without a word; and a president-requiring tier
then refused that lineup with a bare ``review_board_policy_mismatch``. Under ``--json`` the
refusal printed nothing on stdout, and the emit arm handed out a native-fill request for a
lineup the invoke arm was certain to refuse.

Pinned here, end to end:

* the probe gate keeps WHY it failed (the typed code of a refusal, never CLI output);
* composition returns every seat it left out: the seat, a typed reason, the fix and the
  backfilled seat that replaced it;
* the CLI names each excluded seat at composition, in text and in every JSON result, and a
  tier whose policy does not accept the composed lineup is refused AT COMPOSITION -- before
  a request is emitted, a fill is preflighted or anything is staged or launched;
* the train's cache-reuse fill check and the governed gate name the excluded seats.

An excluded agy seat carries the seat-notice table's own text for ``agy_image_unqualified``.
The qualification gate itself is not touched: nothing here admits an image.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import (
    agy_integrity,
    agy_qualification,
    cli,
    executor_availability as ea,
    governed_review as gr,
    panel_invoker,
    sandbox_egress,
)
from phase_loop_runtime.advisor_board import backing
from phase_loop_runtime.advisor_board import composition
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD
from phase_loop_runtime.capability_registry import capability_registry
from phase_loop_runtime.panel_invoker import PanelLegResult, PanelResult
from phase_loop_runtime.seat_jail import NOTICES

from test_train_review_packet import synthetic_train_packet  # noqa: E402, F401 - a fixture

GEMINI_SEAT = "gemini:gemini-4-neon:high:alternative-approach"
BACKFILL = "grok:grok-4.7:high:correctness"
_UNQUALIFIED_WHY, _UNQUALIFIED_FIX = NOTICES["agy_image_unqualified"][1:]
PRESIDENT_TIERS = ("plan", "production_code")


def _completed(returncode: int, stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args="probe", returncode=returncode, stdout=stdout, stderr="")


@pytest.fixture(autouse=True)
def _fresh_auth_cache():
    ea.clear_auth_cache()
    yield
    ea.clear_auth_cache()


# =============================================================================================
# 1. The probe gate keeps the reason
# =============================================================================================

def test_a_typed_refusal_raised_by_a_probe_keeps_its_code():
    def runner(_probe):
        raise agy_integrity.AgyImageUnqualified("agy_image_unqualified")

    ok, refusal = ea._probes_verdict("gemini", ("agy --version", "agy --help"), runner)
    assert ok is False
    assert refusal == ea.ProbeRefusal("raised", "agy --version", code="agy_image_unqualified",
                                      exception="AgyImageUnqualified")
    # The boolean gate is unchanged: it still fails CLOSED.
    assert ea._probes_pass("gemini", ("agy --version",), runner) is False


def test_an_exception_message_that_is_not_a_code_is_never_carried():
    def runner(_probe):
        raise OSError("[Errno 2] No such file or directory: '/home/someone/.local/bin/agy'")

    _ok, refusal = ea._probes_verdict("gemini", ("agy --version",), runner)
    assert refusal == ea.ProbeRefusal("raised", "agy --version", exception="OSError")
    assert refusal.code is None


@pytest.mark.parametrize("executor, probes, runner, kind, probe, returncode", [
    ("grok", ("grok --version", "grok --help"),
     lambda probe: _completed(0 if probe.endswith("--version") else 3),
     "nonzero_exit", "grok --help", 3),
    ("codex", ("codex --version", "codex login status"),
     lambda probe: _completed(0, "Not authenticated"),
     "not_logged_in", "codex login status", None),
    ("claude", ("claude --version", "claude auth status"),
     lambda probe: _completed(0, '{"loggedIn": false}'),
     "not_logged_in", "claude auth status", None),
])
def test_a_failing_probe_is_named_with_how_it_failed(executor, probes, runner, kind, probe, returncode):
    assert ea._probes_verdict(executor, probes, runner) == (
        False, ea.ProbeRefusal(kind, probe, returncode=returncode))


def test_a_probe_that_times_out_is_named_as_timed_out():
    def runner(probe):
        raise subprocess.TimeoutExpired(cmd=probe, timeout=ea._PROBE_TIMEOUT_SECONDS)

    assert ea._probes_verdict("claude", ("claude --version",), runner) == (
        False, ea.ProbeRefusal("timed_out", "claude --version", exception="TimeoutExpired"))


def test_passing_probes_carry_no_refusal():
    probes = ("codex --version", "codex login status")
    assert ea._probes_verdict("codex", probes, lambda _p: _completed(0, "Logged in")) == (True, None)


def test_the_cached_gate_remembers_its_refusal_and_forgets_it_when_it_passes():
    probes = ("agy --version", "agy --help")

    def refuse(_probe):
        raise agy_integrity.AgyImageUnqualified("agy_image_unqualified")

    def must_not_run(_probe):
        raise AssertionError("auth_refusal_for must never run a probe")

    assert ea.auth_refusal_for("gemini", probes) is None  # never evaluated
    assert ea.auth_ok_for("gemini", probes, now=0.0, runner=refuse) is False
    assert ea.auth_refusal_for("gemini", probes).code == "agy_image_unqualified"
    # Inside the TTL the verdict AND its refusal are the cached ones; nothing re-runs.
    assert ea.auth_ok_for("gemini", probes, now=10.0, runner=must_not_run) is False
    assert ea.auth_refusal_for("gemini", probes).code == "agy_image_unqualified"
    # Another probe set for the same executor has its own verdict.
    assert ea.auth_refusal_for("gemini", ("agy --version",)) is None
    # After the TTL the gate passes: the old refusal must not outlive it.
    assert ea.auth_ok_for("gemini", probes, now=1000.0, runner=lambda _p: _completed(0)) is True
    assert ea.auth_refusal_for("gemini", probes) is None


# =============================================================================================
# 2. Composition returns what it left out
# =============================================================================================

def _compose(up, authed=None):
    kwargs = {"is_available": lambda vendor: vendor in up}
    if authed is not None:
        kwargs["auth_ok"] = lambda vendor: vendor in authed
    return composition.compose_review_board_report(**kwargs)


def test_a_vendor_whose_cli_is_absent_is_returned_as_an_excluded_seat():
    composed = _compose({"grok", "claude", "codex"})
    assert [seat.seat_key for seat in composed.board.seats][-1] == BACKFILL
    (excluded,) = composed.excluded
    assert excluded.vendor == "gemini"
    assert excluded.seat_key == GEMINI_SEAT
    assert excluded.code == composition.SEAT_CLI_NOT_ON_PATH
    assert "`agy`" in excluded.why and "`agy`" in excluded.fix
    assert excluded.replaced_by == BACKFILL
    assert excluded.as_json() == {
        "vendor": "gemini", "seat_key": GEMINI_SEAT, "code": composition.SEAT_CLI_NOT_ON_PATH,
        "why": excluded.why, "fix": excluded.fix, "replaced_by": BACKFILL,
    }
    rendered = excluded.render()
    for part in (GEMINI_SEAT, composition.SEAT_CLI_NOT_ON_PATH, excluded.fix, BACKFILL):
        assert part in rendered


def test_the_board_is_the_one_compose_review_board_returns():
    up = {"grok", "claude", "codex"}
    board = composition.compose_review_board(is_available=lambda vendor: vendor in up)
    assert board == _compose(up).board


def test_an_unauthenticated_vendor_under_an_injected_gate_is_excluded_generically():
    composed = _compose({"grok", "claude", "codex", "gemini"}, authed={"claude", "codex", "gemini"})
    (excluded,) = composed.excluded
    assert (excluded.vendor, excluded.code) == ("grok", composition.SEAT_UNAUTHENTICATED)
    assert excluded.seat_key == "grok:grok-4.7:high:adversarial"


def test_a_full_board_excludes_nothing():
    composed = _compose({"grok", "claude", "codex", "gemini"})
    assert composed.excluded == ()
    assert len({seat.harness for seat in composed.board.seats}) == 4


def test_each_excluded_vendor_is_paired_with_the_seat_that_replaced_it():
    composed = _compose({"claude", "codex"})
    backfilled = [seat.seat_key for seat in composed.board.seats[2:]]
    assert len(backfilled) == 2
    assert [(seat.vendor, seat.replaced_by) for seat in composed.excluded] == [
        ("grok", backfilled[0]), ("gemini", backfilled[1])]


def test_an_empty_board_still_names_every_vendor_it_could_not_seat():
    composed = _compose(set())
    assert composed.board.seats == ()
    assert [seat.vendor for seat in composed.excluded] == ["grok", "claude", "codex", "gemini"]
    assert {seat.replaced_by for seat in composed.excluded} == {None}


def test_exclusions_are_found_by_the_board_they_belong_to_and_by_no_other():
    import gc
    import threading
    import weakref

    composed = _compose({"grok", "claude", "codex"})
    assert composition.composition_exclusions(composed.board) == composed.excluded
    # An EQUAL board that is another object inherits nothing: not a fixture, not a copy.
    assert composition.composition_exclusions(dataclasses.replace(composed.board)) == ()
    assert composition.composition_exclusions(DEFAULT_BOARD) == ()
    # Consiliency/agent-harness#1521: a later composition never wipes an earlier board's
    # exclusions; each board keeps its own for its lifetime (including across threads).
    later = _compose({"grok", "claude", "codex", "gemini"})
    second_degraded = _compose({"claude", "codex"})
    assert composition.composition_exclusions(later.board) == ()
    assert composition.composition_exclusions(composed.board) == composed.excluded
    assert composition.composition_exclusions(second_degraded.board) == second_degraded.excluded

    seen_in_worker: list[tuple] = []
    worker = threading.Thread(
        target=lambda board=composed.board: seen_in_worker.append(
            composition.composition_exclusions(board)
        )
    )
    worker.start()
    worker.join(timeout=5)
    assert seen_in_worker == [composed.excluded]

    # Once a board is garbage-collected, its exclusion entry is evicted automatically.
    board_id = id(composed.board)
    board_ref = weakref.ref(composed.board)
    assert board_id in composition._BOARD_EXCLUSIONS
    del worker, composed
    gc.collect()
    assert board_ref() is None
    assert board_id not in composition._BOARD_EXCLUSIONS
    assert composition.composition_exclusions(second_degraded.board) == second_degraded.excluded


def _seed_default_gate(monkeypatch, runners):
    """Evaluate the REAL default gate for every board vendor with a canned probe runner.

    ``default_board_auth_ok`` reaches ``auth_ok_for`` through the capability registry's own
    closure and probe tuples; seeding its cache through that same function is what a real
    probe run leaves behind, without starting a vendor CLI."""
    passing = lambda probe: _completed(0, '{"loggedIn": true}' if probe.startswith("claude") else "logged in")  # noqa: E731
    for vendor in ("grok", "claude", "codex", "gemini"):
        probes = capability_registry()[vendor].auth_preflight_probes
        ea.auth_ok_for(vendor, probes, runner=runners.get(vendor, passing))


def _compose_through_the_default_gate():
    backing.prepare_review_composition_authorization()
    try:
        return composition.compose_review_board_report(
            is_available=lambda _vendor: True, auth_ok=composition.default_board_auth_ok)
    finally:
        backing.clear_review_composition_authorization()


def test_the_default_gate_reports_each_vendors_own_reason(monkeypatch, tmp_path):
    _isolate_agy(monkeypatch, tmp_path)

    def unqualified(_probe):
        raise agy_integrity.AgyImageUnqualified("agy_image_unqualified")

    def timed_out(probe):
        raise subprocess.TimeoutExpired(cmd=probe, timeout=1)

    _seed_default_gate(monkeypatch, {
        "gemini": unqualified,
        "codex": lambda probe: _completed(0, "Not authenticated"),
        "grok": lambda probe: _completed(0 if probe.endswith("--version") else 7),
        "claude": timed_out,
    })
    composed = _compose_through_the_default_gate()
    assert composed.board.seats == ()
    by_vendor = {seat.vendor: seat for seat in composed.excluded}
    assert by_vendor["gemini"].code == "agy_image_unqualified"
    assert (by_vendor["gemini"].why, by_vendor["gemini"].fix) == (_UNQUALIFIED_WHY, _UNQUALIFIED_FIX)
    assert by_vendor["codex"].code == composition.SEAT_NOT_LOGGED_IN
    assert "codex login status" in by_vendor["codex"].why
    assert by_vendor["grok"].code == composition.SEAT_PROBE_FAILED
    assert "`grok --help`" in by_vendor["grok"].why and "(exit 7)" in by_vendor["grok"].why
    assert by_vendor["claude"].code == composition.SEAT_PROBE_TIMED_OUT
    assert "`claude --version`" in by_vendor["claude"].why


def test_a_typed_seat_refusal_keeps_its_code_and_the_notice_tables_own_text(monkeypatch):
    def refused(_probe):
        raise sandbox_egress.SeatIdentityUnverified("seat_profile_unavailable")

    _seed_default_gate(monkeypatch, {"codex": refused})
    composed = _compose_through_the_default_gate()
    (excluded,) = composed.excluded
    _what, why, fix = NOTICES["seat_profile_unavailable"]
    assert (excluded.vendor, excluded.code, excluded.why, excluded.fix) == (
        "codex", "seat_profile_unavailable", why, fix)


def test_gemini_seat_profile_unavailable_exclusion_names_dbus_keyring_bypass(monkeypatch):
    """agent-harness#1483 / agent-harness#1495: board composition exclusion for Gemini
    ``seat_profile_unavailable`` uses the Gemini-specific agy login-file fix line."""
    from phase_loop_runtime import seat_jail

    def refused(_probe):
        raise sandbox_egress.SeatIdentityUnverified("seat_profile_unavailable")

    _seed_default_gate(monkeypatch, {"gemini": refused})
    composed = _compose_through_the_default_gate()
    (excluded,) = composed.excluded
    _what, why, fix = seat_jail.HARNESS_NOTICE_OVERRIDES[("seat_profile_unavailable", "gemini")]
    assert (excluded.vendor, excluded.code, excluded.why, excluded.fix) == (
        "gemini", "seat_profile_unavailable", why, fix)
    assert "`DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy`" in excluded.fix


def test_a_raised_refusal_with_no_notice_names_its_exception_not_its_message(monkeypatch):
    def broke(_probe):
        raise RuntimeError("secret-looking detail /home/someone/.config")

    _seed_default_gate(monkeypatch, {"grok": broke})
    composed = _compose_through_the_default_gate()
    (excluded,) = composed.excluded
    assert excluded.code == composition.SEAT_PROBE_FAILED
    assert "RuntimeError" in excluded.why and "secret-looking" not in excluded.why


def test_code_shaped_exception_text_is_not_a_typed_notice(monkeypatch):
    """codex F005 on agent-harness#1468, verbatim: a generic exception whose message merely
    LOOKS like a code is not a typed refusal, and its text reaches nothing."""
    private_identity = "private_operator_alice"

    def failed_probe(_probe):
        raise RuntimeError(private_identity)

    _seed_default_gate(monkeypatch, {"grok": failed_probe})
    (excluded,) = _compose_through_the_default_gate().excluded
    assert excluded.code == "board_seat_probe_failed"
    assert private_identity not in json.dumps(excluded.as_json())
    assert "RuntimeError" in excluded.why


def test_a_typed_refusal_class_keeps_its_colon_code_and_the_tables_text(monkeypatch):
    """A ``SeatSandboxRefused`` carries a NOTICES key that is not identifier-shaped (it has a
    colon) and a message of its own. The code is taken from the class, the text from the
    table; the message is never rendered."""
    from phase_loop_runtime import seat_jail

    code = seat_jail.refused("namespace")
    assert ":" in code and code in NOTICES

    def refused(_probe):
        raise seat_jail.SeatSandboxRefused(code, "private_operator_bob could not unshare")

    assert ea._probes_verdict("codex", ("codex --version",), refused) == (
        False, ea.ProbeRefusal("raised", "codex --version", code=code, exception="SeatSandboxRefused"))
    _seed_default_gate(monkeypatch, {"codex": refused})
    (excluded,) = _compose_through_the_default_gate().excluded
    _what, why, fix = NOTICES[code]
    assert (excluded.vendor, excluded.code, excluded.why, excluded.fix) == ("codex", code, why, fix)
    assert "private_operator_bob" not in json.dumps(excluded.as_json())


def test_a_message_that_is_exactly_a_colon_notice_key_keeps_its_code():
    from phase_loop_runtime import seat_jail

    code = seat_jail.refused("identity")

    def refused(_probe):
        raise RuntimeError(code)

    _ok, refusal = ea._probes_verdict("grok", ("grok --version",), refused)
    assert refusal.code == code


# =============================================================================================
# 3. The real gathering path: an unshipped agy on PATH, the real seat admission
# =============================================================================================

MACHINE = "ab" * 16


def _fake_agy(directory: Path, body: str = "unshipped build") -> tuple[Path, str]:
    """An executable named ``agy`` that is not any shipped build. Returns (path, sha256)."""
    from hashlib import sha256

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "agy"
    data = f"#!/bin/sh\n# {body}\nexit 0\n".encode()
    path.write_bytes(data)
    path.chmod(0o755)
    return path, sha256(data).hexdigest()


def _isolate_agy(monkeypatch, tmp_path: Path) -> tuple[Path, str, "agy_qualification.Store"]:
    """A host with one unshipped agy first on PATH, an empty per-user store and no user
    board config. Every fact the probe and the seat admission read is real."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    path, digest = _fake_agy(tmp_path / "bin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(agy_qualification, "read_machine_id", lambda path="/etc/machine-id": MACHINE)
    monkeypatch.setattr(panel_invoker, "_PROVIDER_SEARCH_PATH", os.environ["PATH"])
    monkeypatch.setattr(agy_integrity, "_PROVIDER_SEARCH_PATH", os.environ["PATH"])
    return path, digest, agy_qualification.Store()


# --- the real gathering path: no stubbed fact between PATH and the excluded seat -------------

def test_the_real_probe_of_an_unshipped_agy_raises_the_typed_refusal(monkeypatch, tmp_path):
    """``executor_availability._run_probe`` itself, through the seat-launch owner, on a real
    file that is not a shipped build. Nothing is stubbed: this is the line where the reason
    used to be lost."""
    _isolate_agy(monkeypatch, tmp_path)
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified"):
        ea._run_probe("agy --version")


def test_a_bare_composition_on_a_host_with_an_unshipped_agy_explains_the_gemini_seat(
        monkeypatch, tmp_path):
    """The whole real path: PATH probe, capability registry, cached probe gate and the seat
    admission. Only the host is arranged (one unshipped agy on
    PATH, an empty store)."""
    _isolate_agy(monkeypatch, tmp_path)
    backing.prepare_review_composition_authorization()
    try:
        composed = composition.compose_review_board_report()
    finally:
        backing.clear_review_composition_authorization()
    seated = {seat.harness for seat in composed.board.seats}
    by_vendor = {seat.vendor: seat for seat in composed.excluded}
    assert "gemini" not in seated
    assert by_vendor["gemini"].seat_key == GEMINI_SEAT
    assert by_vendor["gemini"].code == "agy_image_unqualified"
    assert (by_vendor["gemini"].why, by_vendor["gemini"].fix) == (_UNQUALIFIED_WHY, _UNQUALIFIED_FIX)
    # Every board vendor is either seated or explained; none is simply missing.
    assert seated | set(by_vendor) == {"grok", "claude", "codex", "gemini"}
    assert not seated & set(by_vendor)


# =============================================================================================
# 4. The advisor-board CLI
# =============================================================================================

_REAL_COMPOSE = composition.compose_review_board


def _artifact(tmp_path: Path) -> Path:
    artifact = tmp_path / "bundle.md"
    artifact.write_text("# bundle\nreview me\n", encoding="utf-8")
    return artifact


def _cli(monkeypatch, tmp_path, up, argv, *, result=None, under_claude_code=False):
    """Run ``advisor-board`` with the REAL composer over an arranged availability, the real
    tier policy and the real policy check; only the mint and the seat launches are stubbed.
    Whether the driving session is Claude Code is set here, never inherited from the shell
    that runs the tests. Returns (rc, invoke calls, mint calls)."""
    invoked: list[dict] = []
    minted: list[object] = []
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for name in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        monkeypatch.delenv(name, raising=False)
    if under_claude_code:
        monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(composition, "compose_review_board",
                        lambda **kwargs: _REAL_COMPOSE(is_available=lambda vendor: vendor in up, **kwargs))
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization",
                        lambda *a, **k: minted.append(a) or None)

    def fake_invoke(board, artifact, **kwargs):
        invoked.append({"board": board, **kwargs})
        return result if result is not None else PanelResult(legs=tuple(
            PanelLegResult(leg=seat.harness, status="OK", text="fine\nAGREE", seat_key=seat.seat_key)
            for seat in board.seats))

    monkeypatch.setattr(panel_invoker, "invoke_board", fake_invoke)
    rc = cli.main(["advisor-board", str(_artifact(tmp_path)), *argv])
    return rc, invoked, minted


THREE = {"grok", "claude", "codex"}
FOUR = THREE | {"gemini"}


@pytest.mark.parametrize("tier", ("tests_only", "docs_only"))
@pytest.mark.parametrize(("available", "selected"), [(FOUR, "claude"), (FOUR - {"claude"}, "codex")])
def test_grounded_tier_invokes_one_seat_in_ladder_order(monkeypatch, tmp_path, tier, available, selected):
    rc, invoked, _ = _cli(monkeypatch, tmp_path, available, ["--landing-tier", tier, "--json"])
    assert rc == 0
    call, = invoked
    assert [seat.harness for seat in call["board"].seats] == [selected]
    assert call["landing_tier"] == tier
    assert "president_invoke" not in call


def test_grounded_composition_stops_at_first_authenticated_seat():
    probed = []

    def auth_ok(vendor):
        probed.append(vendor)
        return vendor != "claude"

    report = composition.compose_review_board_report(
        is_available=lambda _vendor: True, auth_ok=auth_ok, landing_tier="tests_only",
    )
    assert probed == ["claude", "codex"]
    assert [seat.harness for seat in report.board.seats] == ["codex"]
    assert [seat.code for seat in report.excluded] == [composition.SEAT_UNAUTHENTICATED]


@pytest.mark.parametrize("tier", ("tests_only", "docs_only"))
def test_grounded_tier_skips_held_grok(monkeypatch, tmp_path, capsys, tier):
    from phase_loop_runtime import grok_jail_surface

    monkeypatch.setattr(grok_jail_surface, "precondition_code", lambda: grok_jail_surface.REFUSED)
    rc, invoked, _ = _cli(
        monkeypatch, tmp_path, {"grok", "gemini"}, ["--landing-tier", tier, "--json"],
    )
    assert rc == 0
    call, = invoked
    assert [seat.harness for seat in call["board"].seats] == ["gemini"]
    exclusions = json.loads(capsys.readouterr().out)["composition"]["excluded"]
    assert {entry["vendor"]: entry["code"] for entry in exclusions}["grok"] == grok_jail_surface.REFUSED


@pytest.mark.parametrize("tier", ("tests_only", "docs_only"))
def test_grounded_tier_refuses_when_no_vendor_is_available(monkeypatch, tmp_path, capsys, tier):
    rc, invoked, minted = _cli(monkeypatch, tmp_path, set(), ["--landing-tier", tier, "--json"])
    assert rc == 2
    assert invoked == minted == []
    payload = json.loads(capsys.readouterr().out)
    assert payload["refusal"]["code"] == "review_board_no_grounded_seat"
    assert payload["composition"]["seats"] == []
    excluded = payload["composition"]["excluded"]
    assert [entry["vendor"] for entry in excluded] == ["claude", "codex", "grok", "gemini"]
    assert all(entry["seat_key"] and entry["fix"] for entry in excluded)


@pytest.mark.parametrize(
    ("status", "review", "expected_rc"),
    [("UNAVAILABLE", "", 1), ("OK", "Needs changes.\nDISAGREE", 0)],
)
def test_grounded_tier_uses_only_the_selected_seat(monkeypatch, tmp_path, capsys, status, review, expected_rc):
    seat = next(seat for seat in DEFAULT_BOARD.seats if seat.harness == "claude")
    result = PanelResult(legs=(PanelLegResult(
        leg="claude", status=status, text=review, seat_key=seat.seat_key,
        detail="seat_jail_qualification_failed" if status == "UNAVAILABLE" else None,
    ),))
    rc, invoked, _ = _cli(monkeypatch, tmp_path, FOUR, ["--landing-tier", "tests_only", "--json"], result=result)
    assert rc == expected_rc
    call, = invoked
    assert [seat.harness for seat in call["board"].seats] == ["claude"]
    assert json.loads(capsys.readouterr().out)["legs"][0]["text"] == review


@pytest.mark.parametrize(("age_s", "legacy", "warm", "selected"), [
    (10, False, False, "codex"),
    (70, False, False, "claude"),
    (10, True, False, "claude"),
    (10, False, True, "claude"),
])
def test_grounded_composition_reads_boundary_retry_window(
    monkeypatch, tmp_path, capsys, age_s, legacy, warm, selected,
):
    import time
    from phase_loop_runtime import seat_isolation_pass, seat_jail_autoqualify, seat_profiles, seat_route
    from phase_loop_runtime.seat_isolation_boundary import boundary_for_launch
    from phase_loop_runtime.seat_route_contract import key_digest

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv(seat_jail_autoqualify.RETRY_ENV, "60")
    monkeypatch.delenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", raising=False)

    def admitted(profile, env, *, boundary_variant):
        if profile.leg != "claude":
            raise FileNotFoundError(profile.leg)
        return boundary_for_launch(profile, variant=boundary_variant, projection=None)

    monkeypatch.setattr(seat_route, "_projection_for_launch", admitted)
    profile = seat_profiles.profile_for("claude")
    live = admitted(profile, {}, boundary_variant=profile.variant({})[0])
    store = seat_isolation_pass._store()
    seat_isolation_pass.ensure_boundary_pass(
        lambda: live, qualify=lambda binding: (binding, {"result": "pass"}),
    )
    if not warm:
        (store / f"{live.boundary.digest}.json").unlink()
    if legacy:
        seat_jail_autoqualify._record_failure(key_digest(live.legacy_key()), "error", time.time() - age_s)
    else:
        seat_jail_autoqualify._record_failure(
            live.boundary.digest, "error", time.time() - age_s, store=store,
        )

    rc, invoked, _ = _cli(monkeypatch, tmp_path, FOUR, ["--landing-tier", "tests_only", "--json"])
    assert rc == 0
    call, = invoked
    assert [seat.harness for seat in call["board"].seats] == [selected]
    exclusions = json.loads(capsys.readouterr().out)["composition"]["excluded"]
    assert [(entry["vendor"], entry["code"]) for entry in exclusions] == (
        [("claude", "seat_jail_qualification_failed")] if selected == "codex" else []
    )


def test_grounded_composition_refuses_missing_ladder_seat(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(panel_invoker, "PRESIDENT_LADDER", ("fable", "missing"))
    rc, invoked, minted = _cli(monkeypatch, tmp_path, FOUR, ["--landing-tier", "tests_only", "--json"])
    assert rc == 2
    assert invoked == minted == []
    refusal = json.loads(capsys.readouterr().out)["refusal"]
    assert refusal["code"] == "review_board_grounded_ladder_invalid"
    assert "missing" in refusal["detail"]


def test_grounded_tier_rejects_unreadable_pointer_brief(monkeypatch, tmp_path, capsys):
    from phase_loop_runtime.seat_preflight import POINTER_BRIEF_UNREADABLE, SeatPreflightNotice

    board = _REAL_COMPOSE(
        is_available=lambda vendor: vendor == "codex", auth_ok=lambda _vendor: True,
        landing_tier="tests_only",
    )
    seat, = board.seats
    leg = PanelLegResult(leg="codex", status="OK", text="fine\nAGREE", seat_key=seat.seat_key)
    panel_invoker.attach_seat_preflight_notices(
        (leg,), (SeatPreflightNotice(POINTER_BRIEF_UNREADABLE, seat.seat_key, "codex", 0),),
    )
    result = PanelResult(legs=(leg,))
    rc, invoked, _ = _cli(
        monkeypatch, tmp_path, {"codex"}, ["--landing-tier", "tests_only", "--pointer-brief", "--json"],
        result=result,
    )
    assert len(invoked) == 1
    assert rc == 1
    assert json.loads(capsys.readouterr().out)["grounded_seats"] == 0


@pytest.mark.parametrize("tier", PRESIDENT_TIERS)
def test_a_tier_that_needs_the_dropped_seat_is_refused_at_composition(monkeypatch, tmp_path, capsys, tier):
    rc, invoked, minted = _cli(monkeypatch, tmp_path, THREE, ["--landing-tier", tier])
    captured = capsys.readouterr()
    assert rc == 2
    assert invoked == [] and minted == [], "nothing may be staged, minted or launched"
    notice, refusal = [line for line in captured.err.splitlines() if line.startswith("advisor-board:")]
    assert notice.startswith(f"advisor-board: composition: {GEMINI_SEAT} excluded "
                             f"[{composition.SEAT_CLI_NOT_ON_PATH}]:")
    assert "fix: install the `agy` CLI on PATH" in notice and BACKFILL in notice
    assert refusal.startswith("advisor-board: refused at composition [review_board_policy_mismatch]: "
                              f"the {tier} landing tier does not accept this lineup")
    # The refusal that results from the drop names the seat, the typed reason and the fix.
    for part in (GEMINI_SEAT, composition.SEAT_CLI_NOT_ON_PATH, "fix: install the `agy` CLI on PATH"):
        assert part in refusal
    assert "president refused" not in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("tier", PRESIDENT_TIERS)
def test_the_refusal_is_also_the_json_result(monkeypatch, tmp_path, capsys, tier):
    rc, invoked, _minted = _cli(monkeypatch, tmp_path, THREE, ["--landing-tier", tier, "--json"])
    captured = capsys.readouterr()
    assert rc == 2 and invoked == []
    payload = json.loads(captured.out)
    assert payload["usable"] is False and payload["status"] == "UNAVAILABLE"
    assert payload["refusal"]["stage"] == "composition"
    assert payload["refusal"]["code"] == "review_board_policy_mismatch"
    assert payload["refusal"]["landing_tier"] == tier
    assert GEMINI_SEAT in payload["refusal"]["detail"]
    assert payload["composition"]["seats"][-1] == BACKFILL
    (excluded,) = payload["composition"]["excluded"]
    assert excluded == {"vendor": "gemini", "seat_key": GEMINI_SEAT,
                        "code": composition.SEAT_CLI_NOT_ON_PATH,
                        "why": "the `agy` CLI is not on PATH",
                        "fix": "install the `agy` CLI on PATH, then re-run",
                        "replaced_by": BACKFILL}


@pytest.mark.parametrize("tier", PRESIDENT_TIERS)
def test_no_native_fill_request_is_emitted_for_a_lineup_the_tier_refuses(monkeypatch, tmp_path, capsys, tier):
    """The original agent-harness#1431 sequence: the emit arm ran first and handed out a
    request, and the board was refused only after the operator had filled the seat."""
    fill_dir = tmp_path / "fills"
    rc, invoked, _minted = _cli(
        monkeypatch, tmp_path, THREE,
        ["--emit-native-request", "--native-fill-dir", str(fill_dir), "--landing-tier", tier],
        under_claude_code=True)
    assert rc == 2 and invoked == []
    assert not fill_dir.exists(), "no request may be written for a lineup the tier refuses"
    assert "refused at composition [review_board_policy_mismatch]" in capsys.readouterr().err


@pytest.mark.parametrize("tier", PRESIDENT_TIERS)
def test_the_default_composition_satisfies_each_president_tiers_own_policy(monkeypatch, tmp_path, capsys, tier):
    """With every vendor up, the composer's own lineup is the one the tier's policy asks
    for: the real composer, the real policy, the real check."""
    rc, invoked, _minted = _cli(monkeypatch, tmp_path, FOUR, ["--landing-tier", tier, "--json"])
    captured = capsys.readouterr()
    assert "refused at composition" not in captured.err
    assert len(invoked) == 1 and invoked[0]["landing_tier"] == tier
    board = invoked[0]["board"]
    assert len(board.seats) == 4
    assert callable(invoked[0]["president_invoke"])
    panel_invoker._validate_review_board_policy(board, panel_invoker.review_policy_for_tier(tier), None)
    assert rc in (0, 1)


@pytest.mark.parametrize("tier", PRESIDENT_TIERS)
def test_a_full_board_still_gets_its_native_fill_request_under_a_tier(monkeypatch, tmp_path, capsys, tier):
    """The sequence the agent-harness#1431 reporter ran, on a host where every vendor is up:
    the tier check at composition lets the emit arm through."""
    fill_dir = tmp_path / "fills"
    rc, invoked, _minted = _cli(
        monkeypatch, tmp_path, FOUR,
        ["--emit-native-request", "--native-fill-dir", str(fill_dir), "--landing-tier", tier, "--json"],
        under_claude_code=True)
    captured = capsys.readouterr()
    record = json.loads(captured.out)
    assert rc == 0 and invoked == [] and record["status"] == "native_fill_requested"
    assert record["composition_excluded"] == [] and Path(record["request_path"]).is_file()
    assert set(record["composition"]) == {"seats", "excluded"}
    assert record["composition"]["excluded"] == []
    assert len(record["composition"]["seats"]) == 4
    assert "refused at composition" not in captured.err


def test_a_tierless_board_proceeds_and_says_which_seat_it_left_out(monkeypatch, tmp_path, capsys):
    rc, invoked, _minted = _cli(monkeypatch, tmp_path, THREE, [])
    captured = capsys.readouterr()
    assert rc == 0 and len(invoked) == 1
    assert f"advisor-board: composition: {GEMINI_SEAT} excluded [{composition.SEAT_CLI_NOT_ON_PATH}]" in captured.err
    # And again with the result, on stdout, where the verdicts are read.
    assert f"  [EXCLUDED] {GEMINI_SEAT} excluded [{composition.SEAT_CLI_NOT_ON_PATH}]" in captured.out


def test_a_tierless_json_result_carries_the_composition(monkeypatch, tmp_path, capsys):
    rc, _invoked, _minted = _cli(monkeypatch, tmp_path, THREE, ["--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0 and payload["usable"] is True
    assert payload["composition"]["seats"] == [leg["seat_key"] for leg in payload["legs"]]
    assert [seat["seat_key"] for seat in payload["composition"]["excluded"]] == [GEMINI_SEAT]
    assert payload["independence"]["level"] == "degraded"


def test_a_full_board_reports_an_empty_exclusion_list(monkeypatch, tmp_path, capsys):
    rc, _invoked, _minted = _cli(monkeypatch, tmp_path, FOUR, ["--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert rc == 0 and payload["composition"]["excluded"] == []
    assert "composition:" not in captured.err


def test_a_tierless_native_fill_request_names_the_excluded_seat(monkeypatch, tmp_path, capsys):
    fill_dir = tmp_path / "fills"
    rc, _invoked, _minted = _cli(
        monkeypatch, tmp_path, THREE,
        ["--emit-native-request", "--native-fill-dir", str(fill_dir), "--json"],
        under_claude_code=True)
    record = json.loads(capsys.readouterr().out)
    assert rc == 0 and record["status"] == "native_fill_requested"
    assert [seat["seat_key"] for seat in record["composition_excluded"]] == [GEMINI_SEAT]
    assert set(record["composition"]) == {"seats", "excluded"}
    assert record["composition"]["excluded"] == record["composition_excluded"]
    assert record["composition"]["seats"][-1] == BACKFILL
    # Emit record uses the exact same `composition: {seats, excluded}` shape as a board result.
    rc_result, _invoked_result, _minted_result = _cli(monkeypatch, tmp_path, THREE, ["--json"])
    result_payload = json.loads(capsys.readouterr().out)
    assert rc_result == 0
    assert record["composition"] == result_payload["composition"]
    request = json.loads(Path(record["request_path"]).read_text())
    assert request["composition_excluded"] == record["composition_excluded"]
    assert BACKFILL in request["composition"]
    # The request still loads as a fill request.
    review = Path(record["request_path"]).parent / "review.md"
    review.write_text("Reviewed.\nAGREE\n", encoding="utf-8")
    fill = panel_invoker.load_native_leg_fill(Path(record["request_path"]), review)
    assert fill.seat_key == record["seat_key"] and fill.request_id == record["request_id"]


def test_an_empty_board_is_refused_with_every_vendors_reason(monkeypatch, tmp_path, capsys):
    rc, invoked, _minted = _cli(monkeypatch, tmp_path, set(), ["--json"])
    captured = capsys.readouterr()
    assert rc == 2 and invoked == []
    payload = json.loads(captured.out)
    assert payload["refusal"]["code"] == "review_board_no_seats"
    assert [seat["vendor"] for seat in payload["composition"]["excluded"]] == [
        "grok", "claude", "codex", "gemini"]
    assert captured.err.count("advisor-board: composition:") == 4
    assert "nothing to compose" in captured.err


# --- the policy refusal, for a caller that is not the CLI ------------------------------------

def test_the_policy_refusal_names_the_excluded_seat_for_any_caller():
    composed = _compose(THREE)
    policy = panel_invoker.review_policy_for_tier("production_code")
    with pytest.raises(panel_invoker.PresidentPolicyError) as refused:
        panel_invoker._validate_review_board_policy(composed.board, policy, None)
    assert refused.value.code == "review_board_policy_mismatch"
    message = str(refused.value)
    assert message.startswith(
        "review board seats {'grok': 2, 'fable': 1, 'sol': 1} do not match policy "
        "{'fable': 1, 'sol': 1, 'gemini': 1, 'grok': 1}; ")
    assert (f"{GEMINI_SEAT} was excluded at composition [{composition.SEAT_CLI_NOT_ON_PATH}] "
            "-- fix: install the `agy` CLI on PATH, then re-run") in message


def test_a_mismatch_that_composition_did_not_cause_keeps_the_plain_message():
    # The same seats, but not the board a composition returned.
    board = dataclasses.replace(
        composition.compose_review_board(is_available=lambda vendor: vendor in THREE))
    policy = panel_invoker.review_policy_for_tier("plan")
    with pytest.raises(panel_invoker.PresidentPolicyError) as refused:
        panel_invoker._validate_review_board_policy(board, policy, None)
    assert str(refused.value) == (
        "review board seats {'grok': 2, 'fable': 1, 'sol': 1} do not match policy "
        "{'fable': 1, 'sol': 1, 'gemini': 1, 'grok': 1}")


_VENDORS = ("grok", "claude", "codex", "gemini")
_PARTIAL_AVAILABILITY = [
    frozenset(vendor for bit, vendor in enumerate(_VENDORS) if mask >> bit & 1)
    for mask in range(1, 2 ** len(_VENDORS) - 1)
]


@pytest.mark.parametrize("tier", PRESIDENT_TIERS)
@pytest.mark.parametrize("up", _PARTIAL_AVAILABILITY, ids=lambda up: "+".join(sorted(up)))
def test_no_backfilled_board_reaches_a_president(tier, up):
    """Every composition that left a seat out is refused by each president-requiring tier's
    policy, so a president is never asked to rule on a backfilled board. (If a policy ever
    accepts one, the president's request must name the excluded seats too.)"""
    composed = _compose(up)
    assert composed.excluded and len(composed.board.seats) == 4
    with pytest.raises(panel_invoker.PresidentPolicyError) as refused:
        panel_invoker._validate_review_board_policy(
            composed.board, panel_invoker.review_policy_for_tier(tier), None)
    assert refused.value.code == "review_board_policy_mismatch"
    for excluded in composed.excluded:
        assert f"{excluded.seat_key} was excluded at composition [{excluded.code}]" in str(refused.value)


def test_the_policy_itself_is_unchanged():
    for tier in PRESIDENT_TIERS:
        policy = panel_invoker.review_policy_for_tier(tier)
        assert policy.required_seats == ("fable", "sol", "gemini", "grok")
        assert policy.requires_president is True


# =============================================================================================
# 5. The governed gate
# =============================================================================================

def _canonical_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "canonical"
    repo.mkdir()
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t.com"),
                 ("config", "user.name", "T"), ("config", "commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "README.md").write_text("fixture\n")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    return repo.resolve()


def test_a_governed_hold_below_the_floor_names_the_seats_composition_left_out(tmp_path, monkeypatch, capsys):
    repo = _canonical_repo(tmp_path)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not mint")))
    gate = gr.governed_board_gate(
        artifact="bundle", author_executor="claude", run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: _REAL_COMPOSE(is_available=lambda vendor: vendor == "claude"),
        invoke=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not invoke")),
    )
    assert not gate.promoted and gate.reason == "no_disjoint_reviewer"
    hold = gate.findings[0].reason
    for vendor_cli in ("`grok`", "`codex`", "`agy`"):
        assert vendor_cli in hold
    assert composition.SEAT_CLI_NOT_ON_PATH in hold and GEMINI_SEAT in hold
    # grok F11 (agent-harness#1523): the gate removed every claude seat as the author
    # vendor, so neither the hold nor its findings/stderr may claim an excluded seat was
    # "replaced by" a removed claude seat.
    assert "replaced by" not in hold
    assert "; not replaced" in hold
    warned = [finding for finding in gate.findings if finding.severity == "warn"]
    assert [finding.code for finding in warned] == [composition.SEAT_CLI_NOT_ON_PATH] * 3
    assert all("replaced by" not in finding.reason and "; not replaced" in finding.reason for finding in warned)
    err = capsys.readouterr().err
    assert err.count("governed board: composition:") == 3
    assert "replaced by" not in err


def test_a_governed_hold_clears_replaced_by_when_the_backfill_is_an_author_seat(
    tmp_path, monkeypatch, capsys,
):
    """grok F11 (agent-harness#1523): when composition backfills an excluded seat onto the
    author vendor and the governed gate removes the author's seats, the exclusion reports
    not replaced (stderr, hold reason, and warn finding); when a kept non-author seat is
    the backfill, replaced_by is preserved."""
    repo = _canonical_repo(tmp_path)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: object())

    def invoke(board, _artifact_text, **_kwargs):
        return PanelResult(legs=[
            PanelLegResult(leg=seat.harness, status="OK", text="Reviewed.\nAGREE") for seat in board.seats])

    # Three vendors up (grok, claude, codex); gemini is excluded and backfilled onto grok.
    # With author_executor="grok", the gate removes both grok seats (including the backfill),
    # holding below_reviewer_floor and reporting gemini as not replaced.
    gate = gr.governed_board_gate(
        artifact="bundle", author_executor="grok", run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: _REAL_COMPOSE(is_available=lambda vendor: vendor in THREE),
        invoke=invoke,
    )
    assert gate.ran and not gate.promoted and gate.reason == "below_reviewer_floor"
    hold = gate.findings[0].reason
    assert GEMINI_SEAT in hold and "replaced by" not in hold and "; not replaced" in hold
    (warned,) = [finding for finding in gate.findings if finding.code == composition.SEAT_CLI_NOT_ON_PATH]
    assert GEMINI_SEAT in warned.reason
    assert "replaced by" not in warned.reason
    assert "; not replaced" in warned.reason
    err = capsys.readouterr().err
    assert f"governed board: composition: {GEMINI_SEAT} excluded" in err
    assert "replaced by" not in err

    # Control: with author_executor="claude", the grok backfill stays on the board (3 seats),
    # so replaced_by is preserved.
    kept_gate = gr.governed_board_gate(
        artifact="bundle", author_executor="claude", run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: _REAL_COMPOSE(is_available=lambda vendor: vendor in THREE),
        invoke=invoke,
    )
    assert kept_gate.ran and kept_gate.promoted
    (kept_warned,) = [
        finding for finding in kept_gate.findings if finding.code == composition.SEAT_CLI_NOT_ON_PATH
    ]
    assert f"; replaced by {BACKFILL}" in kept_warned.reason
    assert f"; replaced by {BACKFILL}" in capsys.readouterr().err


def test_a_scratch_space_refusal_excludes_the_seat_with_a_typed_code(monkeypatch):
    """grok F7 (agent-harness#1523): a SandboxSpaceError from child_scratch_env excludes the
    seat with board_seat_scratch_unavailable instead of board_seat_probe_failed (exit 1)."""
    from phase_loop_runtime import sandbox_policy

    secret_host_dir = "/home/private_operator/ram-tmp"

    def scratch_refused(_probe):
        raise sandbox_policy.SandboxSpaceError(f"no disk-backed scratch under {secret_host_dir}")

    _seed_default_gate(monkeypatch, {"grok": scratch_refused})
    (excluded,) = _compose_through_the_default_gate().excluded
    assert excluded.vendor == "grok"
    assert excluded.code == composition.SEAT_SCRATCH_UNAVAILABLE
    assert "exit 1" not in excluded.why
    assert secret_host_dir not in json.dumps(excluded.as_json())
    assert "PHASE_LOOP_SANDBOX_REFUSE_RAM" in excluded.fix


def test_a_governed_review_on_a_backfilled_board_carries_the_exclusion(tmp_path, monkeypatch, capsys):
    repo = _canonical_repo(tmp_path)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: object())

    def invoke(board, _artifact_text, **_kwargs):
        return PanelResult(legs=[
            PanelLegResult(leg=seat.harness, status="OK", text="Reviewed.\nAGREE") for seat in board.seats])

    gate = gr.governed_board_gate(
        artifact="bundle", author_executor="train-coordinator", run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: _REAL_COMPOSE(is_available=lambda vendor: vendor in THREE),
        invoke=invoke,
    )
    assert gate.ran and gate.promoted, "a non-gating notice must not hold the gate"
    (warned,) = [finding for finding in gate.findings if finding.code == composition.SEAT_CLI_NOT_ON_PATH]
    assert warned.severity == "warn" and GEMINI_SEAT in warned.reason
    assert f"governed board: composition: {GEMINI_SEAT} excluded" in capsys.readouterr().err


def test_governed_gate_emitted_native_fill_request_carries_composition_excluded(
    tmp_path, monkeypatch, capsys
):
    """Consiliency/agent-harness#1522 (grok F11, M8): the governed gate's emitted native-fill
    request carries ``composition_excluded`` in both the returned payload and ``request.json``."""
    repo = _canonical_repo(tmp_path)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.setenv("CLAUDECODE", "1")

    def never(*_a, **_k):
        raise AssertionError("emit arm must not mint or invoke")

    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", never)

    backfilled = gr.governed_board_gate(
        artifact="bundle\n", author_executor="train-coordinator", run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: _REAL_COMPOSE(is_available=lambda vendor: vendor in THREE),
        invoke=never, emit_native_request=True, native_fill_dir=tmp_path / "backfilled",
    )
    assert isinstance(backfilled, dict), backfilled
    assert [seat["seat_key"] for seat in backfilled["composition_excluded"]] == [GEMINI_SEAT]
    assert backfilled["composition_excluded"][0]["code"] == composition.SEAT_CLI_NOT_ON_PATH
    assert backfilled["composition_excluded"][0]["replaced_by"] == BACKFILL
    assert BACKFILL in backfilled["composition"]
    request = json.loads(Path(backfilled["request_path"]).read_text(encoding="utf-8"))
    assert request["composition_excluded"] == backfilled["composition_excluded"]
    assert request["composition"] == backfilled["composition"]
    assert f"governed board: composition: {GEMINI_SEAT} excluded" in capsys.readouterr().err
    review = Path(backfilled["request_path"]).parent / "review.md"
    review.write_text("Reviewed.\nAGREE\n", encoding="utf-8")
    fill = panel_invoker.load_native_leg_fill(Path(backfilled["request_path"]), review)
    assert fill.seat_key == backfilled["seat_key"] and fill.request_id == backfilled["request_id"]

    # Author-vendor filtering on a backfilled board that still meets FLOOR_SEATS (3):
    # dropping codex leaves grok + claude + grok-backfill and still carries Gemini's exclusion.
    author_filtered = gr.governed_board_gate(
        artifact="bundle\n", author_executor="codex", run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: _REAL_COMPOSE(is_available=lambda vendor: vendor in THREE),
        invoke=never, emit_native_request=True, native_fill_dir=tmp_path / "author-filtered",
    )
    assert isinstance(author_filtered, dict), author_filtered
    assert [seat["seat_key"] for seat in author_filtered["composition_excluded"]] == [GEMINI_SEAT]
    assert author_filtered["composition_excluded"][0]["replaced_by"] == BACKFILL
    assert not any(seat_key.startswith("codex:") for seat_key in author_filtered["composition"])
    af_request = json.loads(Path(author_filtered["request_path"]).read_text(encoding="utf-8"))
    assert af_request["composition_excluded"] == author_filtered["composition_excluded"]
    assert af_request["composition"] == author_filtered["composition"]

    # Full board carries an empty exclusion list.
    full = gr.governed_board_gate(
        artifact="bundle\n", author_executor="train-coordinator", run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: _REAL_COMPOSE(is_available=lambda vendor: vendor in FOUR),
        invoke=never, emit_native_request=True, native_fill_dir=tmp_path / "full",
    )
    assert isinstance(full, dict), full
    assert full["composition_excluded"] == []
    full_request = json.loads(Path(full["request_path"]).read_text(encoding="utf-8"))
    assert full_request["composition_excluded"] == []


@pytest.mark.usefixtures("synthetic_train_packet")
def test_train_native_fill_envelope_forwards_composition_and_exclusions(tmp_path, monkeypatch):
    """Consiliency/agent-harness#1522 (codex F004, grok F4a): the train's
    ``native_fill_requested`` envelope forwards ``composition_excluded`` and exposes the
    same ``composition: {seats, excluded}`` shape as board results and CLI emit records."""
    from phase_loop_runtime.train_roadmap import parse_train_roadmap
    from phase_loop_runtime.train_runner import run_train
    from test_train_prebuilt import PREBUILT_1NODE_MD
    from test_train_review_authorization import ADMITTED, _ledger, _pr_is_open_true, _preflight_pass

    def never(*_a, **_k):
        raise AssertionError("emit arm must not publish, merge or review")

    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.setenv("CLAUDECODE", "1")
    roadmap = parse_train_roadmap(PREBUILT_1NODE_MD)
    workspaces = {node.node_id: tmp_path / node.repo for node in roadmap.nodes}

    def emit_with(up_vendors, ledger_root):
        monkeypatch.setattr(
            composition, "compose_review_board",
            lambda *a, **k: _REAL_COMPOSE(is_available=lambda vendor: vendor in up_vendors),
        )
        return run_train(
            roadmap, _ledger(ledger_root), run_mode="governed",
            resolve_workspace=lambda node: workspaces[node.node_id],
            _run_loop=lambda *a, **kw: (None, []), _publish=never,
            _set_upstream_ref_fn=lambda *a, **kw: [], _preflight_fn=_preflight_pass,
            _pr_is_open=_pr_is_open_true, _live_pr_head_sha_fn=lambda ws, br: ADMITTED,
            _workspace_head_fn=lambda ws: ADMITTED, _is_ancestor_fn=lambda ws, a, b: True,
            _prebuilt_owned_paths_fn=lambda ws, base: ["src/x.py"], _merge_phase_enabled=True,
            review_only=True, _merge_pr_fn=never, _train_review_fn=never,
            _reverify_fn=lambda *a, **k: True,
            _pr_merged_sha_fn=lambda ws, br, base=None, head_sha=None: None,
            emit_native_request=True,
        )

    emitted_degraded = emit_with(THREE, tmp_path / "degraded")
    assert emitted_degraded["status"] == "native_fill_requested", emitted_degraded
    assert [seat["seat_key"] for seat in emitted_degraded["composition_excluded"]] == [GEMINI_SEAT]
    assert set(emitted_degraded["composition"]) == {"seats", "excluded"}
    assert emitted_degraded["composition"]["excluded"] == emitted_degraded["composition_excluded"]
    assert BACKFILL in emitted_degraded["composition"]["seats"]
    degraded_request = json.loads(Path(emitted_degraded["request_path"]).read_text(encoding="utf-8"))
    assert degraded_request["composition_excluded"] == emitted_degraded["composition_excluded"]
    assert emitted_degraded["composition"]["seats"] == degraded_request["composition"]

    emitted_full = emit_with(FOUR, tmp_path / "full")
    assert emitted_full["status"] == "native_fill_requested", emitted_full
    assert emitted_full["composition_excluded"] == []
    assert set(emitted_full["composition"]) == {"seats", "excluded"}
    assert emitted_full["composition"]["excluded"] == []
    assert len(emitted_full["composition"]["seats"]) == 4
    full_request = json.loads(Path(emitted_full["request_path"]).read_text(encoding="utf-8"))
    assert full_request["composition_excluded"] == []
    assert emitted_full["composition"]["seats"] == full_request["composition"]


def _train_fill_revalidated_with(tmp_path, monkeypatch, up_at_revalidation):
    """Emit a fill request on a four-vendor board, approve the train with that fill, then
    re-validate the same fill (cache reuse) when only ``up_at_revalidation`` are available.
    Returns the halted result of that re-validation."""
    from phase_loop_runtime.train_roadmap import parse_train_roadmap
    from phase_loop_runtime.train_runner import run_train
    from test_train_prebuilt import PREBUILT_1NODE_MD
    from test_train_review_authorization import ADMITTED, _ledger, _pr_is_open_true, _preflight_pass

    def never(*_a, **_k):
        raise AssertionError("the refused run must not publish, merge or review")

    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(composition, "compose_review_board",
                        lambda *a, **k: _REAL_COMPOSE(is_available=lambda vendor: vendor in FOUR))
    roadmap = parse_train_roadmap(PREBUILT_1NODE_MD)
    workspaces = {node.node_id: tmp_path / node.repo for node in roadmap.nodes}

    def train(ledger, **extra):
        return run_train(
            roadmap, ledger, run_mode="governed",
            resolve_workspace=lambda node: workspaces[node.node_id],
            _run_loop=lambda *a, **kw: (None, []), _publish=never,
            _set_upstream_ref_fn=lambda *a, **kw: [], _preflight_fn=_preflight_pass,
            _pr_is_open=_pr_is_open_true, _live_pr_head_sha_fn=lambda ws, br: ADMITTED,
            _workspace_head_fn=lambda ws: ADMITTED, _is_ancestor_fn=lambda ws, a, b: True,
            _prebuilt_owned_paths_fn=lambda ws, base: ["src/x.py"], _merge_phase_enabled=True,
            review_only=True, _merge_pr_fn=never,
            _reverify_fn=lambda *a, **k: True,
            _pr_merged_sha_fn=lambda ws, br, base=None, head_sha=None: None,
            **extra,
        )

    ledger = _ledger(tmp_path)
    emitted = train(ledger, emit_native_request=True)
    assert emitted["status"] == "native_fill_requested", emitted
    request_path = Path(emitted["request_path"])
    (request_path.parent / "claude.md").write_text("Reviewed the train.\nAGREE\n")
    fill = panel_invoker.load_native_leg_fill(request_path, request_path.parent / "claude.md")
    board = _REAL_COMPOSE(is_available=lambda vendor: vendor in FOUR)
    approved = PanelResult(legs=tuple(
        PanelLegResult(leg=seat.harness, status="OK", text="Reviewed.\nAGREE", seat_key=seat.seat_key)
        for seat in board.seats))
    monkeypatch.setattr(gr, "governed_board_gate",
                        lambda **kw: gr.GateResult(ran=True, promoted=True, panel=approved))
    assert train(ledger, native_leg_fills=[fill])["status"] == "review_approved"

    # The approval is cached. Now the fill is re-validated with fewer vendors available.
    monkeypatch.setattr(composition, "compose_review_board", lambda *a, **k: _REAL_COMPOSE(
        is_available=lambda vendor: vendor in up_at_revalidation))
    return train(ledger, native_leg_fills=[fill], _train_review_fn=never)


@pytest.mark.usefixtures("synthetic_train_packet")
def test_a_train_fill_refused_below_the_floor_names_the_seats_composition_left_out(tmp_path, monkeypatch):
    """The train's cache-reuse path composes only to validate a native fill; when that
    board is below the floor, the refusal says which seats were left out and why."""
    halted = _train_fill_revalidated_with(tmp_path, monkeypatch, frozenset())
    assert (halted["status"], halted["reason"]) == ("review_halted", "native_fill_refused")
    assert "composed board below floor" in halted["detail"]
    for vendor_seat in ("grok:grok-4.7:high:adversarial", GEMINI_SEAT):
        assert f"{vendor_seat} excluded [{composition.SEAT_CLI_NOT_ON_PATH}]" in halted["detail"]


@pytest.mark.usefixtures("synthetic_train_packet")
def test_a_train_fill_refused_for_drift_names_the_seat_composition_left_out(tmp_path, monkeypatch):
    """Above the floor (the case after agy updates itself): Gemini is excluded and backfilled,
    the composition no longer matches the emitted request, and the drift refusal names the
    excluded seat, its code and its fix (claude F3 on agent-harness#1468)."""
    halted = _train_fill_revalidated_with(tmp_path, monkeypatch, THREE)
    assert (halted["status"], halted["reason"]) == ("review_halted", "native_fill_refused")
    assert "native_fill_refused: native_fill_composition_drift: " in halted["detail"]
    assert f"; {GEMINI_SEAT} excluded [{composition.SEAT_CLI_NOT_ON_PATH}]" in halted["detail"]
    assert "fix: install the `agy` CLI on PATH" in halted["detail"]


def test_patched_default_board_auth_ok_controls_admission_even_when_runner_passes(monkeypatch):
    """Codex R2 P1 on Consiliency/agent-harness#1523: replacing ``default_board_auth_ok``
    must remain authoritative in ``compose_review_board_report`` instead of being bypassed
    to the capability registry's lower-level gate."""
    called: list[str] = []

    def deny_grok(vendor: str) -> bool:
        called.append(vendor)
        return vendor != "grok"

    passing = lambda probe: _completed(0, '{"loggedIn": true}' if probe.startswith("claude") else "logged in")  # noqa: E731
    monkeypatch.setattr(ea, "_run_probe", passing)
    monkeypatch.setattr(composition.DEFAULT_HARNESS_REGISTRY, "is_available", lambda _v: True)
    monkeypatch.setattr(composition, "default_board_auth_ok", deny_grok)

    composed = composition.compose_review_board_report()
    assert called == ["grok", "claude", "codex", "gemini"]
    assert "grok" not in {seat.harness for seat in composed.board.seats}
    assert [(e.vendor, e.code) for e in composed.excluded] == [
        ("grok", composition.SEAT_UNAUTHENTICATED),
    ]
