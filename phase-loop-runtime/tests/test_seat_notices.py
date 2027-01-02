"""Typed seat notices (agent-harness#1132): J13, F030, delivery surfaces, reap (F022).

Every notice code is an exact literal of the closed detail vocabulary (F030), each
failure yields exactly one code, and each code reaches the `advisor-board` payload and
text summary. The governed-path surface is lane L4b and waits on agent-harness#1071.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import re
import subprocess
import sys
import time
import types
import unittest.mock
from pathlib import Path

import pytest

from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_jail, seat_uid
from claude_seat_fakes import seat_proxy, stand_in_egress_layer, without_login


@pytest.fixture(autouse=True)
def _egress_layer(monkeypatch):
    """No test here starts a real proxy; each one runs on a host without the layer too."""
    stand_in_egress_layer(monkeypatch)




# --------------------------------------------------------------------------------------
# F030: exact literals in the closed vocabulary.
# --------------------------------------------------------------------------------------

def test_f030_every_notice_code_is_an_exact_detail_literal():
    missing = sorted(seat_jail.NOTICE_CODES - pi._HARNESS_DETAIL_CODES)
    assert missing == [], f"notice codes outside the closed detail vocabulary: {missing}"


@pytest.mark.parametrize("code", sorted(seat_jail.NOTICE_CODES))
def test_f030_leg_detail_equals_the_literal_after_finalize(code):
    leg = pi.PanelLegResult(leg="claude", status="DEGRADED", text="", detail=code,
                            seat_key="claude:a")
    assert leg.detail == code
    assert pi._finalize_leg_detail(code) == code


def test_f030_no_regex_template_admits_a_seat_code():
    """Each sub-code is its own literal: no template may widen the vocabulary."""
    for pattern in pi._HARNESS_DETAIL_CODE_TEMPLATES:
        assert not pattern.fullmatch("seat_sandbox_refused:anything_else")
    assert pi._finalize_leg_detail("seat_sandbox_refused:anything_else") == pi._UNKNOWN_DETAIL


def test_notice_table_rows_are_complete_literals():
    for code, (what, why, fix) in seat_jail.NOTICES.items():
        assert code and what and why and fix
    for (code, harness), (what, why, fix) in seat_jail.HARNESS_NOTICE_OVERRIDES.items():
        assert code in seat_jail.NOTICES and harness and what and why and fix


def test_gemini_seat_profile_unavailable_notice_text_and_preflight_mode(monkeypatch, tmp_path):
    """agent-harness#1483 / agent-harness#1495: ``seat_jail.notice_text`` / ``render_notice``
    and pre-launch seat modes emit the Gemini keyring-bypass fix line for Gemini while
    preserving the generic fix line for other harnesses."""
    from phase_loop_runtime.advisor_board import Board, Seat

    gemini = seat_jail.render_notice("seat_profile_unavailable", "gemini:a")
    assert gemini is not None
    assert "`DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy`" in gemini.fix
    assert seat_jail.render_notice("seat_profile_unavailable", "custom", harness="gemini").fix == gemini.fix
    for other in ("codex", "claude", "grok", "opencode", ""):
        rendered = seat_jail.render_notice("seat_profile_unavailable", f"{other}:a" if other else "")
        assert rendered is not None
        assert rendered.fix == seat_jail.NOTICES["seat_profile_unavailable"][2]
        assert "DBUS_SESSION_BUS_ADDRESS" not in rendered.fix

    board = Board(
        name="test",
        purpose="review",
        seats=(
            Seat(model="gemini-4-neon", effort="high", harness="gemini", lens="alternative-approach"),
            Seat(model="gpt-6-astra", effort="high", harness="codex", lens="red-team"),
        ),
    )
    auth = types.SimpleNamespace(staged_tree_sha256="a" * 64)
    monkeypatch.setattr(
        pi, "_seat_route_for_spawn",
        lambda leg, *_a, **_k: (None, (), "seat_profile_unavailable"),
    )
    modes = pi._seat_launch_modes(
        board, mode="review", review_authorization=auth, base_env={}, timeouts_by_leg={},
    )
    by_leg = {m.leg: m for m in modes}
    assert by_leg["gemini"].code == "seat_profile_unavailable"
    assert "`DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy`" in by_leg["gemini"].fix
    assert by_leg["codex"].code == "seat_profile_unavailable"
    assert by_leg["codex"].fix == seat_jail.NOTICES["seat_profile_unavailable"][2]


def test_seat_admission_and_doctor_render_gemini_keyring_bypass_fix(monkeypatch, capsys):
    """agent-harness#1483 / agent-harness#1495: ``seat_admission`` and ``phase-loop doctor``
    pass the leg/harness into ``seat_jail.render_notice`` so Gemini refusals for a missing
    agy login file tell the operator to run ``DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy``."""
    from phase_loop_runtime import doctor, seat_admission

    missing = seat_admission._refuses("gemini", "gemini_seat_credential_missing")
    profile = seat_admission._refuses("gemini", "seat_profile_unavailable")
    codex = seat_admission._refuses("codex", "seat_profile_unavailable")
    expected_cmd = "`DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy`"
    assert missing.fix is not None and expected_cmd in missing.fix and "keyring" in missing.fix
    assert profile.fix is not None and expected_cmd in profile.fix and "keyring" in profile.fix
    assert codex.fix == seat_jail.NOTICES["seat_profile_unavailable"][2]

    monkeypatch.setattr(seat_admission, "registered_legs", lambda: ("gemini", "codex"))
    monkeypatch.setattr(
        seat_admission,
        "verdict",
        lambda leg, env, *, execute=False: missing if leg == "gemini" else codex,
    )
    rows = doctor._seat_cli_qualification()
    by_leg = {row["leg"]: row for row in rows}
    assert expected_cmd in by_leg["gemini"]["fix"]
    assert by_leg["codex"]["fix"] == seat_jail.NOTICES["seat_profile_unavailable"][2]

    doctor._print_doctor({
        "summary": "ok",
        "tools": [],
        "install_surfaces": [],
        "bom": [],
        "seat_cli_qualification": rows,
    })
    out = capsys.readouterr().out
    assert "gemini_seat_credential_missing" in out
    assert expected_cmd in out


def test_sealed_fallback_codes_are_notices():
    assert seat_jail.SEALED_FALLBACK_CODES <= seat_jail.NOTICE_CODES


# --------------------------------------------------------------------------------------
# agent-harness#896: the placement driver's codes.
# --------------------------------------------------------------------------------------

PLACEMENT_CODES = (
    "sandbox_placement_required_unavailable", "sandbox_placement_driver_unavailable",
    "sandbox_placement_ref_invalid", "sandbox_placement_capability_undeclared",
    "sandbox_placement_plugin_unavailable", "sandbox_placement_backend_unregistered",
    "sandbox_placement_lost_after_launch", "sandbox_placement_end_reached",
    "sandbox_placement_capability_unmet", "sandbox_placement_capacity_exhausted",
    "sandbox_placement_unreachable", "sandbox_placement_not_enrolled",
    "sandbox_placement_identity_mismatch", "sandbox_placement_refused",
    "sandbox_placement_workload_unsupported", "sandbox_placement_operation_timeout",
    "sandbox_placement_code_invalid", "sandbox_placement_release_unconfirmed",
    "sandbox_placement_at_capacity", "sandbox_placement_budget_spent",
    "sandbox_placement_local_release_unconfirmed", "seat_placement_waiting",
)


@pytest.mark.parametrize("code", PLACEMENT_CODES)
def test_every_placement_code_is_a_detail_literal_with_a_notice_and_a_fix(code):
    """A member of the closed detail vocabulary, with a notice row whose fix is not empty;
    a refusal that carries it reaches the leg as the code, not as an unknown failure.
    Mutation: remove a row, or a member."""
    from phase_loop_runtime import sandbox_placement

    assert code in sandbox_placement.PLACEMENT_CODES and code in pi._HARNESS_DETAIL_CODES
    what, why, fix = seat_jail.NOTICES[code]
    assert what.strip() and why.strip() and fix.strip()
    notice = seat_jail.render_notice(code, "codex:a")
    assert notice is not None and notice.fix == fix
    failure = pi._exception_failure(
        sandbox_placement.PlacementUnavailable(code, "a reason that must not leak"))
    assert failure == code and pi._finalize_leg_detail(failure) == code
    leg = pi.PanelLegResult(leg="codex", status="DEGRADED", text="", detail=code,
                            seat_key="codex:a")
    assert [n.code for n in leg.seat_notices] == [code]


def test_unconfirmed_release_notice_discloses_pending_execution():
    notice = seat_jail.render_notice("sandbox_placement_release_unconfirmed", "codex:a")
    assert notice is not None
    assert "if execute was sent" in notice.fix
    assert "may have started or still be running" in notice.fix
    assert "using its delivered credential until release is confirmed" in notice.fix
    assert "nothing was retried" in notice.fix
    assert "lease is kept for the reaper" in notice.fix
    assert "nothing can start" not in notice.fix


def test_c6_copies_preserve_approved_pending_cancellation_rule():
    repo = Path(__file__).resolve().parents[2]
    paths = (
        repo / "phase-loop-runtime/src/phase_loop_runtime/advisor_board/CONTRACTS.md",
        repo / "plans/detailed-remote-seat-placement-896-20261010.md",
    )
    copies = []
    for path in paths:
        text = path.read_text()
        start = text.index("- **`kill` fences the lease, and its acknowledgement")
        end = text.index("- **An abandoned lease", start)
        copies.append(" ".join(text[start:end].split()))
    assert copies[0] == copies[1]
    assert "may still start its workload while the kill is pending" in copies[0]
    assert "only after its **launch barrier** holds" in copies[0]
    assert "keeps the fence and every cleanup obligation" in copies[0]


def test_the_placement_code_list_is_closed_and_its_notices_name_no_deployment():
    """The runtime's list is exactly the plan's. No notice names an address, an account or
    a place: each must read the same on one laptop with one spare machine."""
    import re

    from phase_loop_runtime import sandbox_placement

    assert sandbox_placement.PLACEMENT_CODES == frozenset(PLACEMENT_CODES)
    for code in PLACEMENT_CODES:
        text = " ".join(seat_jail.NOTICES[code])
        assert not re.search(r"\d+\.\d+\.\d+\.\d+|://|@|/home/|/mnt/", text), code


def test_placement_notices_remain_true_for_multi_rung_ladders_and_enabled_driver():
    """Consiliency/agent-harness#1500: placement notice text must stay accurate beyond
    the flag-off, single-rung case (later eligible targets including local admission per
    agent-harness#1791, commit-time capacity, knob-off required_unavailable, driver-off
    remote gate, timeout reaper confirmation, and gated local fallback)."""
    waiting = seat_jail.render_notice("seat_placement_waiting", "codex:a")
    assert waiting is not None
    assert "PHASE_LOOP_SANDBOX_ADMIT_WAIT_S" in waiting.fix
    assert "later eligible target" in waiting.fix
    assert "local admission when policy and budget permit" in waiting.fix
    assert "and is then not run" not in waiting.fix
    assert "never falls back to this machine" not in waiting.fix

    at_cap = seat_jail.render_notice("sandbox_placement_at_capacity", "codex:a")
    assert at_cap is not None
    assert "hand-over (commit)" in at_cap.why
    assert "had no free slot within the admission wait" not in at_cap.why
    assert "until the admission wait ran out" not in at_cap.why
    assert "PHASE_LOOP_SANDBOX_ADMIT_WAIT_S" in at_cap.fix

    driver = seat_jail.render_notice("sandbox_placement_driver_unavailable", "codex:a")
    assert driver is not None
    assert "nothing to fix: the seat runs on this machine" not in driver.fix
    assert "until a release turns remote execution on" not in driver.fix
    assert "another configured target" not in driver.fix
    assert "remote execution" in driver.fix
    assert "local placement in the ladder with PHASE_LOOP_SANDBOX_REMOTE_REQUIRED unset" in driver.fix

    required = seat_jail.render_notice("sandbox_placement_required_unavailable", "codex:a")
    assert required is not None
    assert "this build does not run a seat anywhere else yet" not in required.fix
    assert "does not allow local fallback" in required.why
    assert "configure an eligible remote target" in required.fix
    assert "placement trail" in required.fix
    assert "PHASE_LOOP_SANDBOX_REMOTE_REQUIRED" in required.fix

    workload = seat_jail.render_notice("sandbox_placement_workload_unsupported", "codex:a")
    assert workload is not None
    assert "so the seat runs on this machine" not in workload.fix
    assert "when permitted" in workload.fix

    timeout = seat_jail.render_notice("sandbox_placement_operation_timeout", "codex:a")
    assert timeout is not None
    assert "removes anything it had reserved" not in timeout.fix
    assert "whether cleanup of any reserved lease was confirmed" in timeout.fix


# --------------------------------------------------------------------------------------
# J13: one code per failure; rendered only from literals.
# --------------------------------------------------------------------------------------

def test_a_leg_ending_notice_is_also_its_detail_and_appears_once():
    leg = pi.PanelLegResult(leg="claude", status="DEGRADED", text="",
                            detail="seat_sandbox_refused:stage_changed", seat_key="claude:a")
    pi.attach_seat_notices(leg, ["seat_sandbox_refused:stage_changed"])
    assert [n.code for n in leg.seat_notices] == ["seat_sandbox_refused:stage_changed"]


def test_cli_text_shaped_like_a_code_yields_no_notice():
    text = "seat_sandbox_refused:identity\nclaude_seat_token_in_output\nAGREE"
    leg = pi.PanelLegResult(leg="claude", status="OK", text=text, seat_key="claude:a")
    assert leg.seat_notices == ()

    class _Sly(str):
        pass

    pi.attach_seat_notices(leg, [_Sly("seat_sandbox_refused:identity"), "not_a_code"])
    # The attach layer alone (the renderer's own exact-type check is a second layer).
    assert getattr(leg, "_seat_notice_codes") == ()
    assert leg.seat_notices == ()


def test_rendered_fields_are_the_table_literals():
    notice = seat_jail.render_notice("seat_sandbox_unavailable_seat_uid", "claude:a")
    assert notice.as_json() == {
        "code": "seat_sandbox_unavailable_seat_uid", "seat_key": "claude:a",
        "what": "seat unavailable", "why": "no subordinate seat uid on this host",
        "fix": seat_jail.NOTICES["seat_sandbox_unavailable_seat_uid"][2],
    }
    assert seat_jail.render_notice("seat_sandbox_refused:bogus", "x") is None


def test_refusal_exception_carries_exactly_one_known_code():
    with pytest.raises(ValueError):
        seat_jail.SeatSandboxRefused("seat_sandbox_refused:bogus")
    exc = seat_jail.SeatSandboxRefused("seat_sandbox_refused:namespace", "free text")
    assert pi._exception_failure(exc) == "seat_sandbox_refused:namespace"


# --------------------------------------------------------------------------------------
# Delivery through the production brokered branch of `_default_spawn`.
# --------------------------------------------------------------------------------------

class _FakeBroker:
    invoked = 0

    def __init__(self, *_a, **_k):
        self.evidence: dict[str, object] = {}

    def run_credentialless_client(self, adapter, *, deadline_s, cancel_event=None):
        type(self).invoked += 1
        status, text = adapter.invoke()
        return {"schema": "parent_unix_broker_v1", "status": status, "text": text}, {"fake": True}

    def close(self):
        return None


def _brokered(monkeypatch, tmp_path, leg: str, staged: str | None):
    assert not pi._has_injected_review_execution_seam(leg=leg)
    monkeypatch.setattr(pi, "ParentUnixBroker", _FakeBroker)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(pi, "derive_review_leg_authorization",
                        lambda *a, **k: types.SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12))
    monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a: (False, "missing_claude_cli"))
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(_FakeBroker, "invoked", 0)
    return pi._default_spawn(
        leg, "ARTIFACT", mode="review", model="m",
        review_authorization=types.SimpleNamespace(staged_tree_sha256=staged),
        canonical_repo_authority=tmp_path,
    )


def test_sealed_claude_seat_carries_its_notice_through_the_spawn(monkeypatch, tmp_path):
    # agent-harness#1244: the sealed route is a refusal -- degraded and not run, its notice
    # carried through the spawn.
    spawned = _brokered(monkeypatch, tmp_path, "claude", None)
    assert _FakeBroker.invoked == 0
    assert tuple(spawned) == ("DEGRADED", "", "seat_sandbox_not_staged")
    assert spawned.seat_notices == ("seat_sandbox_not_staged",)


def test_a_jail_whose_first_use_qualification_fails_does_not_run(monkeypatch, tmp_path):
    # Plan amendments A2 + A3b: no pass recorded -> the first-use qualification runs; when it
    # fails the seat is degraded and NOT run (no sealed launch), with its notice and fix.
    from phase_loop_runtime import seat_jail_autoqualify as aq

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "empty-state"))
    _install_path_entered_claude_route(monkeypatch)
    _stub_boundary_outcome(monkeypatch, aq.Outcome(aq.FAILED, "falsifiers_failed"))
    spawned = _brokered(monkeypatch, tmp_path, "claude", "a" * 64)
    assert _FakeBroker.invoked == 0                        # nothing launched, sealed or jailed
    assert tuple(spawned)[0] == "DEGRADED" and tuple(spawned)[1] == ""
    assert spawned.seat_notices == ("seat_jail_qualification_falsifiers_failed",)
    assert "seat_jail_qualification_falsifiers_failed" not in seat_jail.SEALED_FALLBACK_CODES
    notice = seat_jail.render_notice("seat_jail_qualification_falsifiers_failed", "claude:a")
    assert notice.what == "leg refused" and "inspect the jail qualification" in notice.fix


def test_a_jail_qualified_on_first_use_stays_jailed():
    from phase_loop_runtime import seat_jail_autoqualify as aq

    route, notices, refusal = pi._seat_route_for_spawn(
        "claude", types.SimpleNamespace(staged_tree_sha256="a" * 64), eligible=True,
        decide=lambda leg, **k: seat_jail.SeatRoute(True),
        qualify_on_first_use=lambda leg: aq.Outcome(aq.QUALIFIED_NOW))
    assert (route, notices, refusal) == (seat_jail.SeatRoute(True), [], None)


def test_gemini_seat_is_refused_with_its_one_code(monkeypatch, tmp_path):
    # agent-harness#1244: a Gemini route that is not jailed is refused with its one code.
    route, notices, refusal = pi._seat_route_for_spawn(
        "gemini", types.SimpleNamespace(staged_tree_sha256="a" * 64), eligible=True)
    assert not route.jailed and notices == [] and refusal == route.code
    assert refusal in seat_jail.SEALED_FALLBACK_CODES


# --------------------------------------------------------------------------------------
# The advisor-board payload and text summary.
# --------------------------------------------------------------------------------------

def _run_board(tmp_path, legs, *, json_out: bool):
    from phase_loop_runtime.advisor_board import composition as comp_mod
    from phase_loop_runtime.cli import main as cli_main

    real_compose = comp_mod.compose_review_board
    artifact = tmp_path / "bundle.md"
    artifact.write_text("review me\n")
    out, err = io.StringIO(), io.StringIO()
    with (
        unittest.mock.patch.object(
            comp_mod, "compose_review_board",
            side_effect=lambda *a, **k: real_compose(
                is_available=lambda v: v in {"codex", "gemini", "claude", "grok"}),
        ),
        unittest.mock.patch.object(pi, "invoke_board", return_value=pi.PanelResult(legs=legs)),
        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
    ):
        cli_main(["advisor-board", *(["--json"] if json_out else []), str(artifact)])
    return out.getvalue(), err.getvalue()


def _legs():
    claude = pi.PanelLegResult(leg="claude", status="OK", text="AGREE", seat_key="claude:a")
    pi.attach_seat_notices(claude, ["seat_sandbox_unavailable_seat_uid"])
    codex = pi.PanelLegResult(leg="codex", status="OK", text="AGREE", seat_key="codex:a")
    pi.attach_seat_notices(codex, ["seat_filesystem_unconfined"])
    gemini = pi.PanelLegResult(leg="gemini", status="DEGRADED", text="",
                               detail="seat_sandbox_refused:output_unsafe", seat_key="gemini:a")
    grok = pi.PanelLegResult(leg="grok", status="OK", text="seat_tool_denied AGREE",
                             seat_key="grok:a")
    return (claude, codex, gemini, grok)


def test_payload_surface_carries_board_and_leg_notices(tmp_path):
    out, _err = _run_board(tmp_path, _legs(), json_out=True)
    payload = json.loads(out)
    codes = sorted(n["code"] for n in payload["notices"])
    assert codes == ["seat_filesystem_unconfined", "seat_sandbox_refused:output_unsafe",
                     "seat_sandbox_unavailable_seat_uid"]
    per_leg = {leg["seat_key"]: [n["code"] for n in leg["notices"]] for leg in payload["legs"]}
    assert per_leg == {"claude:a": ["seat_sandbox_unavailable_seat_uid"],
                       "codex:a": ["seat_filesystem_unconfined"],
                       "gemini:a": ["seat_sandbox_refused:output_unsafe"], "grok:a": []}


def test_text_summary_surface_names_each_notice_once(tmp_path):
    out, _err = _run_board(tmp_path, _legs(), json_out=False)
    for code in ("seat_sandbox_unavailable_seat_uid", "seat_filesystem_unconfined",
                 "seat_sandbox_refused:output_unsafe"):
        assert out.count(f"notice {code}:") == 1, out
    assert "notice seat_tool_denied" not in out


@pytest.mark.parametrize("code", sorted(seat_jail.NOTICE_CODES))
def test_governed_surface_renders_every_notice(code):
    """L4b: every notice code reaches the governed path as exactly one non-gating
    `seat_notice` finding, rendered from the table's literals."""
    from phase_loop_runtime.governed_review import _findings_from_panel

    leg = pi.PanelLegResult(leg="claude", status="OK", text="Looks fine.\n\nAGREE",
                            seat_key="claude:a")
    pi.attach_seat_notices(leg, [code])
    findings = [f for f in _findings_from_panel(pi.PanelResult(legs=(leg,)), "a" * 40)
                if f.code == "seat_notice"]
    what, why, fix = seat_jail.NOTICES[code]
    if code in pi._claude_seat_transport.CODES:
        # IF-0-CLAUDE-1: a jailed transport code also names its OD-10 class.
        what = f"{what} (OD-10 {pi._claude_seat_transport.CODES[code][0]})"
    assert len(findings) == 1
    assert findings[0].severity == "warn"
    assert findings[0].reason == f"seat claude:a notice {code}: {what} / {why} / fix: {fix}"


def test_governed_surface_renders_nothing_from_leg_text():
    from phase_loop_runtime.governed_review import _findings_from_panel

    leg = pi.PanelLegResult(leg="claude", status="OK",
                            text="notice seat_sandbox_refused:identity\n\nAGREE", seat_key="claude:a")
    assert not [f for f in _findings_from_panel(pi.PanelResult(legs=(leg,)), "a" * 40)
                if f.code == "seat_notice"]


# --------------------------------------------------------------------------------------
# F022/F020: reap accepts only a recorded, contained, subuid-owned directory.
# --------------------------------------------------------------------------------------

def _record(records: Path, path: Path) -> None:
    records.mkdir(exist_ok=True, mode=0o700)
    (records / f"r-{abs(hash(str(path)))}.json").write_text(json.dumps({"path": str(path)}))


def test_reap_refuses_an_unrecorded_path(tmp_path):
    with pytest.raises(seat_uid.ReapRefused, match="not recorded"):
        seat_uid.validate_reap_target(str(tmp_path / "x"), records=tmp_path / "records",
                                      root=tmp_path)


def test_reap_refuses_a_path_outside_the_stage_root(tmp_path):
    records = tmp_path / "records"
    elsewhere = Path("/etc")
    _record(records, elsewhere)
    with pytest.raises(seat_uid.ReapRefused, match="stage root"):
        seat_uid.validate_reap_target(str(elsewhere), records=records, root=tmp_path / "stage")


def test_reap_refuses_a_symlinked_component(tmp_path):
    stage = tmp_path / "stage"
    (stage / "real" / "seat-home").mkdir(parents=True)
    (stage / "alias").symlink_to(stage / "real")
    records = tmp_path / "records"
    target = stage / "alias" / "seat-home"
    _record(records, target)
    with pytest.raises(seat_uid.ReapRefused, match="without following a link"):
        seat_uid.validate_reap_target(str(target), records=records, root=stage)


def test_reap_refuses_an_operator_owned_directory(tmp_path):
    stage = tmp_path / "stage"
    target = stage / "pl-panel-x" / "seat" / "seat-home"
    target.mkdir(parents=True)
    records = tmp_path / "records"
    _record(records, target)
    subuid = tmp_path / "subuid"
    subuid.write_text(f"{os.getuid()}:200000:65536\n")
    with pytest.raises(seat_uid.ReapRefused, match="subordinate"):
        seat_uid.validate_reap_target(str(target), records=records, root=stage, subuid=subuid)


def test_reap_mutation_accepting_any_owner_would_pass_the_operator_dir(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    target = stage / "seat-home"
    target.mkdir(parents=True)
    records = tmp_path / "records"
    _record(records, target)
    monkeypatch.setattr(seat_uid, "owned_by_subordinate", lambda *a, **k: True)
    fd = seat_uid.validate_reap_target(str(target), records=records, root=stage)
    os.close(fd)


def test_retention_record_sits_under_an_operator_owned_0700_parent(tmp_path):
    """F020: the leg's mkdtemp scratch dir is the retained directory's 0700 parent."""
    import tempfile

    scratch = Path(tempfile.mkdtemp(prefix="pl-panel-", dir=tmp_path))
    info = scratch.stat()
    assert info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o700
    record = seat_uid.record_retention(scratch / "seat" / "seat-home", directory=tmp_path / "r")
    assert json.loads(record.read_text())["path"] == str(scratch / "seat" / "seat-home")


def test_codex_r1_reap_namespace_is_mapped_only_after_it_exists(monkeypatch):
    """Board round 1 (codex): `mapped_namespace` wrote the map straight after `Popen`. With a
    self-map that fails unless the holder is already in its namespace, it must now pass."""
    import subprocess as sp

    def _self_map(pid, **_):
        Path(f"/proc/{pid}/uid_map").write_text(f"0 {os.getuid()} 1\n")
        Path(f"/proc/{pid}/setgroups").write_text("deny\n")
        Path(f"/proc/{pid}/gid_map").write_text(f"0 {os.getgid()} 1\n")
        return 1

    if sp.run(["unshare", "--user", "true"], capture_output=True).returncode:
        pytest.skip("unprivileged user namespaces unavailable")
    monkeypatch.setattr(seat_uid, "map_holder", _self_map)
    for _ in range(10):
        with seat_uid.mapped_namespace() as pid:
            assert Path(f"/proc/{pid}/uid_map").read_text().split()[:3] == ["0", str(os.getuid()), "1"]


# --------------------------------------------------------------------------------------
# Board round 1 (codex) regressions.
# --------------------------------------------------------------------------------------

def _tui_session_with_launch_refusal(monkeypatch, tmp_path):
    def _refuse(*a, **k):
        raise seat_jail.SeatSandboxRefused("seat_sandbox_refused:identity", "probe mismatch")

    monkeypatch.setattr(pi, "launch_provider", _refuse)
    fake_jail = types.SimpleNamespace(leg="claude")
    return pi._run_claude_tui_session(
        command=["/seat/bin/claude"], cwd=tmp_path, prompt="p", output_file=tmp_path / "o",
        timeout_s=5, env={}, seat_jail=fake_jail, probe_jail=fake_jail)


def test_codex_r1_a_jailed_launch_refusal_keeps_its_code(monkeypatch, tmp_path):
    rc, text, log, _tail = _tui_session_with_launch_refusal(monkeypatch, tmp_path)
    assert rc != 0 and text == ""
    assert pi._finalize_leg_detail(log) == "seat_sandbox_refused:identity"


def _tooling_claude_launcher(tmp_path):
    root = tmp_path / "release"
    launcher = root / "bin" / "claude"
    payload = root / "npm/node_modules/@anthropic-ai/claude-code-linux-x64/claude"
    launcher.parent.mkdir(parents=True)
    payload.parent.mkdir(parents=True)
    payload.write_bytes(Path("/usr/bin/true").read_bytes())
    payload.chmod(0o755)
    launcher.write_text(
        f'#!/bin/sh\nexport PATH={root}/node-v24.21.0-linux-x64/bin:"$PATH"\n'
        f'export DISABLE_AUTOUPDATER=1\nexec {payload} "$@"\n')
    launcher.chmod(0o755)
    return launcher, payload


@pytest.mark.parametrize("kind", ["native", "symlink", "managed-launcher"])
def test_the_jailed_claude_resolver_selects_the_native_image(monkeypatch, tmp_path, kind):
    """agent-harness#1641: the TUI and every jailed transport jail the native image."""
    launcher, payload = _tooling_claude_launcher(tmp_path)
    selected = payload if kind == "native" else launcher
    if kind == "symlink":
        selected = tmp_path / "claude-link"
        selected.symlink_to(payload)
    monkeypatch.setattr(pi.shutil, "which", lambda *a, **k: str(selected))
    assert pi._resolve_claude_executable() == payload.resolve()


@pytest.mark.parametrize("kind", ["missing", "script", "not-executable"])
def test_a_managed_claude_launcher_with_no_executable_native_image_is_refused(
        monkeypatch, tmp_path, kind):
    launcher, payload = _tooling_claude_launcher(tmp_path)
    if kind == "missing":
        payload.unlink()
    elif kind == "script":
        payload.write_text("#!/bin/sh\nexit 0\n")
    else:
        payload.chmod(0o600)
    monkeypatch.setattr(pi.shutil, "which", lambda *a, **k: str(launcher))
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        pi._resolve_claude_executable()
    assert caught.value.code == "seat_sandbox_refused:jail_build"


@pytest.mark.parametrize("kind", ["extra-export", "extra-argument", "different-architecture"])
def test_an_unrecognised_claude_wrapper_is_not_replaced_by_an_adjacent_payload(
        monkeypatch, tmp_path, kind):
    launcher, _payload = _tooling_claude_launcher(tmp_path)
    original = launcher.read_text()
    if kind == "extra-export":
        altered = original.replace(
            "export DISABLE_AUTOUPDATER=1\n", "export DISABLE_AUTOUPDATER=1\nexport EXTRA=1\n")
    elif kind == "extra-argument":
        altered = original.replace('"$@"', '--extra "$@"')
    else:
        altered = original.replace("node-v24.21.0-linux-x64", "node-v24.21.0-linux-arm64")
    launcher.write_text(altered)
    monkeypatch.setattr(pi.shutil, "which", lambda *a, **k: str(launcher))
    assert pi._resolve_claude_executable() == launcher.resolve()


def _guarded_claude_frontdoor(tmp_path, monkeypatch):
    """The guarded frontdoor shape (agent-harness#1798): a release-pinned Python launcher
    whose `--shared` names the native image."""
    previous = os.umask(0o022)
    try:
        releases = tmp_path / "releases"
        release = releases / "2026.10.17-claude.1-0123456789ab"
        payload = release / "npm/node_modules/@anthropic-ai/claude-code-linux-x64/claude"
        node = release / "node-v24.22.2-linux-x64/bin"
        tools = release / "source/lib/user_agent_tools.py"
        for directory in (payload.parent, node, tools.parent, release / "bin"):
            directory.mkdir(parents=True, exist_ok=True)
        tools.write_text("# launcher\n")
        payload.write_bytes(Path("/usr/bin/true").read_bytes())
        payload.chmod(0o755)
        launcher = release / "bin" / "claude"
        launcher.write_text(
            f'#!/bin/sh\nexport PATH={node}:"$PATH"\nexport DISABLE_AUTOUPDATER=1\n'
            f"exec /usr/bin/python3 -I {tools} launch --provider claude --shared {payload}"
            f' --node-bin {node} -- "$@"\n')
        launcher.chmod(0o755)
    finally:
        os.umask(previous)
    monkeypatch.setattr(pi, "_FRONTDOOR_RELEASES", releases)
    monkeypatch.setattr(pi, "_FRONTDOOR_OWNERS", frozenset({0, os.getuid()}))
    monkeypatch.setattr(pi.shutil, "which", lambda *a, **k: str(launcher))
    return launcher, payload


def test_the_jailed_claude_resolver_follows_a_guarded_frontdoor_to_its_native_image(
        monkeypatch, tmp_path):
    """agent-harness#1798: the jail cannot run the frontdoor's release launcher, so the TUI and
    every jailed transport are handed the native image it names."""
    _launcher, payload = _guarded_claude_frontdoor(tmp_path, monkeypatch)
    assert pi._resolve_claude_executable() == payload.resolve()


@pytest.mark.parametrize("kind", ["outside-releases", "writable-image", "script-image",
                                  "unknown-flag"])
def test_an_untrusted_guarded_frontdoor_is_refused_not_jailed_as_itself(
        monkeypatch, tmp_path, kind):
    launcher, payload = _guarded_claude_frontdoor(tmp_path, monkeypatch)
    if kind == "outside-releases":
        monkeypatch.setattr(pi, "_FRONTDOOR_RELEASES", tmp_path / "elsewhere")
    elif kind == "writable-image":
        payload.chmod(0o775)
    elif kind == "unknown-flag":
        launcher.write_text(launcher.read_text().replace(" -- \"$@\"", " --new-flag x -- \"$@\""))
    else:
        payload.write_text("#!/bin/sh\nexit 0\n")
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        pi._resolve_claude_executable()
    assert caught.value.code == "seat_sandbox_refused:jail_build"


class _FakeSeat:
    def __init__(self, tmp_path):
        self.jail = types.SimpleNamespace(
            leg="claude", provider_argv0="/seat/bin/claude", env={"HOME": "/seat/home"},
            profile_id="seat_jail_v1", profile_digest="d" * 64, filter_digest="f" * 64,
            pass_fds=(), redacted_owner=lambda: ["bwrap"])
        self.probe_jail = self.jail
        self.holder_pid = 1
        self.token = b"SEAT-JAIL-SENTINEL-r1-transcript-token"
        self.review_dir = tmp_path / "review"
        self.seat_dir = tmp_path / "seat"
        self.notices = []
        self.source = "seat_token"     # the override; tests set "login" where they need it
        self.expires_at = None


def test_jailed_claude_silence_allowance_includes_mounted_bundle(monkeypatch, tmp_path):
    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(lambda *a, **k: b""))
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: ["/seat/bin/claude"])
    thresholds = []

    def session(**kwargs):
        thresholds.append(kwargs["stall_threshold_s"])
        return 0, "AGREE", "", ""

    monkeypatch.setattr(pi, "_run_claude_tui_session", session)
    backstop = 600
    for byte_count in (0, 64 * 1024, 1024 * 1024):
        with (tmp_path / "review-bundle.md").open("wb") as bundle:
            bundle.truncate(byte_count)
            seat.jail.bundle_fd = bundle.fileno()
            pi._exec_jailed_claude_leg(
                seat, timeout_s=backstop, backstop_s=backstop, model=None, effort=None,
                prompt="identical framed prompt", broker_evidence=None,
            )
    baseline, enlarged, capped = thresholds
    assert enlarged - baseline == 128
    assert capped == 600 - pi._BROKER_CLAUDE_STALL_TRANSPORT_RESERVE_S


def test_codex_r1_no_parent_snapshot_ever_holds_the_token(monkeypatch, tmp_path):
    seat = _FakeSeat(tmp_path)
    leaked = b'{"type":"assistant","message":{"role":"assistant","content":"' + seat.token + b'"}}\n'
    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(lambda *a, **k: leaked))
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda jail: None)
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: ["/seat/bin/claude"])
    seen: dict[str, object] = {}

    def _session(**kwargs):
        kwargs["transcript_refresh"]()
        snapshot = kwargs["broker_transcript_path"]
        seen["snapshot"] = snapshot.read_bytes()
        seen["mode"] = snapshot.stat().st_mode & 0o777
        seen["review_monitor"] = kwargs.get("review_monitor")
        return 0, "a review", "claude_tui_file_output", ""

    monkeypatch.setattr(pi, "_run_claude_tui_session", _session)
    import threading

    monitor = types.SimpleNamespace(cancel=threading.Event())
    sink: list = []
    status, _text = pi._exec_jailed_claude_leg(
        seat, timeout_s=5, backstop_s=5, model=None, effort=None, prompt="p",
        broker_evidence={}, failure_detail_sink=sink, review_monitor=monitor)
    assert seat.token not in seen["snapshot"], "the token reached a parent-owned snapshot"
    assert seen["mode"] == 0o600
    assert status == "DEGRADED" and sink[-1].template == "claude_seat_token_in_output"
    # ...and the heartbeat monitor reaches the jailed session (codex r1, finding 6).
    assert seen["review_monitor"] is monitor


def test_codex_r1_panel_invoker_imports_without_posix_open_flags():
    import subprocess as sp

    code = (
        "import os\n"
        "for name in ('O_NOFOLLOW', 'O_DIRECTORY', 'O_NONBLOCK', 'O_CLOEXEC', 'O_PATH'):\n"
        "    if hasattr(os, name): delattr(os, name)\n"
        "import phase_loop_runtime.panel_invoker\n"
        "print('imported')\n"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(pi.__file__).resolve().parent.parent)}
    done = sp.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert done.stdout.strip() == "imported", done.stderr[-800:]


# --------------------------------------------------------------------------------------
# A capped seat-token subscription: the leg ends with the token's own notice, never a jail
# refusal, and the detail carries the provider's reset time.
# --------------------------------------------------------------------------------------

def _jailed_leg_ending_with(monkeypatch, tmp_path, *, rc, review_text, log_text, tail,
                            source="seat_token", expires_at=None, parent_auth="healthy"):
    monkeypatch.setattr(pi, "_parent_auth_state", lambda *a: parent_auth)
    seat = _FakeSeat(tmp_path)
    seat.source, seat.expires_at = source, expires_at
    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(lambda *a, **k: b""))
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda jail: None)
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: ["/seat/bin/claude"])
    monkeypatch.setattr(pi, "_run_claude_tui_session",
                        lambda **k: (rc, review_text, log_text, tail))
    sink: list = []
    token = pi._EXEC_OBSERVATION.set({"model_turn": False, "verdict": False})
    try:
        status, text = pi._exec_jailed_claude_leg(
            seat, timeout_s=5, backstop_s=5, model=None, effort=None, prompt="p",
            broker_evidence={}, failure_detail_sink=sink)
    finally:
        pi._EXEC_OBSERVATION.reset(token)
    return seat, status, text, sink


@pytest.mark.parametrize("tail, detail", [
    ("Usage limit reached. Try again at 5:00 PM", "usage_limit (resets 17:00)"),
    ("Usage limit reached ∙ resets at Oct 5, 2026 5:00 PM", "usage_limit (resets 17:00, Oct 5 2026)"),
    ("Usage limit reached", "usage_limit"),
])
def test_a_rate_limited_seat_token_ends_the_leg_with_its_own_notice(monkeypatch, tmp_path,
                                                                    tail, detail):
    seat, status, text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="",
        log_text=pi._HarnessCode("claude_tui_pty_eof_no_output"), tail=tail)
    assert status == "DEGRADED" and text == ""
    assert [f.template for f in sink] == [detail]
    assert seat.notices == ["claude_seat_token_rate_limited"]
    # Distinct from every jail refusal and from the sealed fallbacks: a capped token is
    # never reported as a broken jail.
    assert not any(code.startswith("seat_sandbox_") for code in seat.notices)
    assert "claude_seat_token_rate_limited" not in seat_jail.SEALED_FALLBACK_CODES
    what, why, fix = seat_jail.NOTICES["claude_seat_token_rate_limited"]
    assert "seat token's subscription" in why and "rotate or replace the seat token" in fix


def test_a_rejected_seat_token_ends_the_leg_with_its_notice(monkeypatch, tmp_path):
    # P2 measured the shape: a token the provider rejects is the classifier's auth class.
    seat, status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="",
        log_text=pi._HarnessCode("claude_tui_pty_eof_no_output"),
        tail="Invalid API key · Please run /login", parent_auth="signed_out")
    assert status == "DEGRADED"
    # The detail is the credential's own notice (agent-harness#2139), so the board names it.
    assert [f.template for f in sink] == ["claude_seat_token_rejected"]
    assert seat.notices == ["claude_seat_token_rejected"]


def test_a_leg_whose_tail_names_no_limit_carries_no_token_notice(monkeypatch, tmp_path):
    seat, status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="",
        log_text=pi._HarnessCode("claude_tui_pty_eof_no_output"), tail="something else broke")
    assert status == "DEGRADED"
    assert [f.template for f in sink] == ["claude_tui_pty_eof_no_output"]
    assert seat.notices == []


def test_the_pty_tail_is_scanned_for_the_seat_token(monkeypatch, tmp_path):
    seat = _FakeSeat(tmp_path)
    _seat, status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="",
        log_text=pi._HarnessCode("claude_tui_pty_eof_no_output"),
        tail="Usage limit reached " + seat.token.decode())
    assert status == "DEGRADED"
    assert [f.template for f in sink] == ["claude_seat_token_in_output"]


@pytest.mark.skipif(pi.pty is None, reason="needs a POSIX PTY")
@pytest.mark.parametrize("state, count, last_type", [
    ("not_journaled", 0, "null"),
    ("journaled_crlf", 1, "user"),
    ("journaled_placeholder", 1, "user"),
    ("journaled_timestamped", 1, "user"),
    ("assistant_started", 2, "assistant"),
])
def test_jailed_claude_stall_reports_only_submit_and_journal_metadata(
    monkeypatch, tmp_path, state, count, last_type,
):
    seat = _FakeSeat(tmp_path)
    transcript = tmp_path / "fake-journal.jsonl"
    prompt = "private submitted material\nsecond line"
    script = r"""
import datetime, json, os, pathlib, sys, time, tty

tty.setraw(0)
path, state = pathlib.Path(sys.argv[1]), sys.argv[2]
path.write_text('{"type":"system","timestamp":"2000-01-01T00:00:00Z"}\n')
os.write(1, b"Claude editor is ready for input\n")
received = b""
while not received.endswith(b"\x1bOM"):
    received += os.read(0, 8192)
prefix, pasted = received[:-3].split(b"\x1b[200~", 1)
request = (prefix + pasted.removesuffix(b"\x1b[201~")).decode()
if state == "journaled_crlf":
    request = request.replace("\n", "\r\n")
elif state == "journaled_placeholder":
    request = prefix.decode() + "[Pasted text #1 +2 lines]"
with path.open("a") as journal:
    if state != "not_journaled":
        user = {"type": "user", "message": {
            "role": "user", "content": [{"type": "text", "text": request}],
        }}
        if state == "journaled_timestamped":
            user["timestamp"] = datetime.datetime.now(datetime.UTC).isoformat()
        journal.write(json.dumps(user) + "\n")
    if state == "assistant_started":
        journal.write(json.dumps({
            "type": "assistant", "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
            "message": {"role": "assistant", "model": "fake", "stop_reason": None, "content": [
                {"type": "text", "text": "private partial response"},
            ]},
        }) + "\n")
os.write(1, b"Processing... esc to interrupt\n")
time.sleep(30)
"""
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: [
        sys.executable, "-c", script, str(transcript), state,
    ])
    monkeypatch.setattr(pi, "launch_provider", lambda command, **kwargs: subprocess.Popen(
        command, **{key: kwargs[key] for key in
                    ("stdin", "stdout", "stderr", "close_fds", "start_new_session")},
    ))
    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(lambda pid, root, relpath, cap: (
        transcript.read_bytes() if relpath.endswith(".jsonl") and transcript.exists() else b""
    )))
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda jail: None)
    monkeypatch.setattr(pi, "_broker_claude_stall_threshold", lambda *a, **k: 1.0)
    monkeypatch.setattr(pi, "_CLAUDE_TUI_SUBMIT_DELAY_S", 0.05)
    monkeypatch.setattr(pi, "_CLAUDE_TUI_READY_QUIESCENCE_S", 0.02)
    monkeypatch.setattr(pi, "_CLAUDE_TUI_TRANSCRIPT_INTERVAL_S", 0.05)
    monkeypatch.setattr(pi, "_CLAUDE_TUI_READ_INTERVAL_S", 0.02)

    sink = []
    status, _ = pi._exec_jailed_claude_leg(
        seat, timeout_s=10, backstop_s=10, model=None, effort=None, prompt=prompt,
        broker_evidence={}, failure_detail_sink=sink,
    )
    assert status == "DEGRADED"
    detail = pi._resolve_leg_detail(sink[0], tmp_path, "claude:test")
    assert pi._finalize_leg_detail(detail) == detail
    diagnostic, log_ref = detail.removeprefix("claude_tui_stalled; ").split("; CLI output: ")
    fields = dict(field.split("=") for field in diagnostic.split())
    assert fields["submit_key_written"] == "true"
    assert 0 < float(fields["submit_key_offset_s"]) < 5
    assert fields["user_request_journaled"] == str(count > 0).lower()
    assert fields["assistant_event_seen"] == str(count > 1).lower()
    assert fields["journal_events_after_submit"] == str(count)
    assert fields["last_journal_event_type"] == last_type
    assert fields["api_error_seen"] == "false"
    assert fields["claude_code_version"] == "unknown"
    if state == "assistant_started":
        assert 0 <= float(fields["first_assistant_event_age_s"]) < 5
    else:
        assert fields["first_assistant_event_age_s"] == "null"
    log = (tmp_path / log_ref).read_text()
    assert log.splitlines()[0] == diagnostic
    assert ("Processing..." in log) == (state != "assistant_started")
    for secret in (*prompt.splitlines(), "private partial response", str(tmp_path), seat.token.decode()):
        assert secret not in detail and secret not in log
    assert not pi._detail_is_valid(re.sub(
        r"last_journal_event_type=\w+", "last_journal_event_type=private", detail,
    ))


def test_claude_stall_journal_distinguishes_api_errors_from_assistant_events():
    request = pi._BROKER_CLAUDE_DIRECT_REQUEST + "matched"
    matching_user = {"type": "user", "message": {"role": "user", "content": request}}
    records = [
        {"type": "user", "timestamp": "1970-01-01T00:00:02Z",
         "message": {"role": "user", "content": "another request"}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": request}},
        matching_user,
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant"}},
        {"type": "assistant", "message": {"role": "assistant", "model": "<synthetic>"}},
        {"type": "assistant", "isApiErrorMessage": True,
         "message": {"role": "assistant", "content": "private error text"}},
        {"type": "private event name"},
    ]
    diagnostic = pi._claude_post_submit_diagnostic(
        [json.dumps(record) for record in records],
        submit_offset=1.0, start_wall=0, elapsed=10,
    )
    assert "user_request_journaled=true assistant_event_seen=false" in diagnostic
    assert "journal_events_after_submit=6 last_journal_event_type=other api_error_seen=true" in diagnostic
    assert "private" not in diagnostic
    unmatched = pi._claude_post_submit_diagnostic(
        [json.dumps(record) for record in records if record is not matching_user],
        submit_offset=1.0, start_wall=0, elapsed=10,
    )
    assert "user_request_journaled=false" in unmatched
    assert "journal_events_after_submit=1" in unmatched

    records.extend([
        {"type": "assistant", "message": {"role": "assistant", "model": "fake"}},
        {"type": "assistant", "timestamp": "9999-12-31T00:00:00Z",
         "message": {"role": "assistant", "model": "fake"}},
        {"type": "assistant", "timestamp": "1970-01-01T00:00:03Z",
         "message": {"role": "assistant", "model": "fake"}},
        {"type": "stream_event", "timestamp": "1970-01-01T00:00:04Z",
         "event": {"type": "message_start", "message": {"role": "assistant", "model": "fake"}}},
    ])
    with_stream = pi._claude_post_submit_diagnostic(
        [json.dumps(record) for record in records],
        submit_offset=1.0, start_wall=0, elapsed=10,
    )
    assert "assistant_event_seen=true first_assistant_event_age_s=7.000" in with_stream
    assert "last_journal_event_type=stream_event" in with_stream
    assert "claude_code_version=unknown" in with_stream

    with_version = pi._claude_post_submit_diagnostic(
        [json.dumps(record) for record in records],
        submit_offset=1.0, start_wall=0, elapsed=10, claude_code_version="2.1.331",
    )
    assert with_version.endswith("claude_code_version=2.1.331")
    with_untrusted = pi._claude_post_submit_diagnostic(
        [json.dumps(record) for record in records],
        submit_offset=1.0, start_wall=0, elapsed=10, claude_code_version="2.1.331 secret",
    )
    assert with_untrusted.endswith("claude_code_version=unknown")
    assert "secret" not in with_untrusted


def test_jailed_claude_version_flows_to_diagnostics_verdict_and_board_record(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    seat_dir = tmp_path / "seat"
    (seat_dir / "seat-home").mkdir(parents=True)
    (seat_dir / "seat-out").mkdir(parents=True)
    pkg_dir = tmp_path / "claude-pkg"
    pkg_dir.mkdir()
    provider_bin = pkg_dir / "claude"
    provider_bin.write_bytes(b"binary")
    (pkg_dir / "package.json").write_text('{"version": "2.1.331"}', encoding="utf-8")

    jail = SimpleNamespace(
        env={"HOME": "/seat/home", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": "9"},
        profile_id="test", profile_digest="0" * 64, filter_digest="1" * 64,
        redacted_owner=lambda: ["bwrap"], provider_path=str(provider_bin),
        claude_code_version="2.1.331",
    )
    seat = pi._JailedSeat(
        jail=jail, probe_jail=jail, holder_pid=os.getpid(), token=b"seat-secret-token",
        review_dir=tmp_path, seat_dir=seat_dir, source="login", expires_at=None, notices=[],
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: [sys.executable, "-c", "pass"])
    monkeypatch.setattr(pi, "_run_claude_tui_session", lambda **k: (
        k["stall_diagnostic_sink"].append(pi._claude_post_submit_diagnostic(
            [], submit_offset=0.5, start_wall=0.0, elapsed=10.0,
            claude_code_version=k["claude_code_version"],
        )) or (1, "", pi._HarnessCode("claude_tui_stalled"), "Processing...")
    ))
    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(lambda *a, **k: b""))
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi, "_parent_auth_state", lambda *a: "healthy")

    broker_evidence: dict[str, object] = {}
    sink: list[pi._LegFailure] = []

    @pi._retained_leg_exec
    def _run(leg):
        return pi._exec_jailed_claude_leg(
            seat, timeout_s=10, backstop_s=10, model=None, effort=None, prompt="review",
            broker_evidence=broker_evidence, failure_detail_sink=sink,
        )

    spawned = _run("claude")
    assert spawned[0] == "DEGRADED"
    assert broker_evidence["claude_code_version"] == "2.1.331"
    detail = pi._resolve_leg_detail(sink[0], tmp_path, "claude:test")
    assert pi._finalize_leg_detail(detail) == detail
    assert "claude_code_version=2.1.331" in detail
    assert not pi._detail_is_valid(detail.replace("2.1.331", "2.1.331-evil/path"))

    # Private leg_exec.v1 record carries the version.
    leg_records = list((tmp_path / "state").rglob("leg-*.json"))
    assert len(leg_records) == 1
    assert json.loads(leg_records[0].read_text())["claude_code_version"] == "2.1.331"

    # Streaming verdict and PanelLegResult carry the version for claude only.
    claude_leg = pi.PanelLegResult(
        leg="claude", status="DEGRADED", text="", detail=detail, seat_key="claude:default",
    )
    pi.attach_harden_isolation_evidence(claude_leg, broker_evidence)
    object.__setattr__(claude_leg, "_leg_exec_metadata", getattr(spawned, "leg_exec_metadata", None))
    codex_leg = pi.PanelLegResult(
        leg="codex", status="OK", text="LGTM\nAGREE", detail=None, seat_key="codex:default",
    )
    assert claude_leg.claude_code_version == "2.1.331"
    assert codex_leg.claude_code_version is None

    verdict_dir = tmp_path / "verdicts"
    pi._write_incremental_verdict(verdict_dir, 0, claude_leg)
    pi._write_incremental_verdict(verdict_dir, 1, codex_leg)
    claude_verdict = json.loads((verdict_dir / "leg-0000-claude_default.verdict.json").read_text())
    codex_verdict = json.loads((verdict_dir / "leg-0001-codex_default.verdict.json").read_text())
    assert claude_verdict["claude_code_version"] == "2.1.331"
    assert "claude_code_version" not in codex_verdict

    # Board JSON record exposes claude_code_version on the Claude leg only.
    stdout, _stderr = _run_board(tmp_path, (claude_leg, codex_leg), json_out=True)
    board_payload = json.loads(stdout)
    legs_by_key = {entry["seat_key"]: entry for entry in board_payload["legs"]}
    assert legs_by_key["claude:default"]["claude_code_version"] == "2.1.331"
    assert "claude_code_version" not in legs_by_key["codex:default"]
    assert not pi._detail_is_valid(detail.replace("2.1.331", "2.1.331-rc.1"))
    assert not pi._detail_is_valid(detail.replace("2.1.331", "2.1.331-.."))


def test_jailed_claude_cancellation_preserves_versioned_exec_record(tmp_path, monkeypatch):
    from dataclasses import replace as dc_replace
    import threading
    from harden_tdd_guard import invoke_sanctioned_board_control
    from phase_loop_runtime.advisor_board import DEFAULT_BOARD

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "_parent_auth_state", lambda *a: "healthy")
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_publish_seat_modes", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda **_k: (True, "supported"))
    monkeypatch.setattr(pi, "_claude_subscription_auth_ok", lambda *_a: (True, ""))
    monkeypatch.setattr(pi, "board_preflight_requalify", lambda *a, **k: None)
    cancel = threading.Event()

    @pi._retained_leg_exec
    def _spawn(leg, _prompt):
        observation = pi._EXEC_OBSERVATION.get()
        assert observation is not None
        observation["claude_code_version"] = "2.1.331"
        cancel.set()
        return pi._BrokeredSpawnResult(
            "DEGRADED", "", pi._HarnessCode("claude_tui_stalled"),
            evidence={"claude_code_version": "2.1.331"},
        )

    board = dc_replace(
        DEFAULT_BOARD,
        seats=(next(s for s in DEFAULT_BOARD.seats if s.harness == "claude"),),
    )
    panel = invoke_sanctioned_board_control(
        board, "review me", spawn=_spawn, stream_dir=tmp_path / "stream",
        cancel_event=cancel, max_concurrency=1, monitoring_policy="heartbeat_only",
    )
    leg = panel.legs[0]
    assert leg.status == "UNAVAILABLE"
    assert leg.detail == "review_operation_cancelled"
    assert leg.claude_code_version == "2.1.331"
    records = list((tmp_path / "state").rglob("leg-*.json"))
    assert len(records) == 1
    stored = json.loads(records[0].read_text())
    assert stored["claude_code_version"] == "2.1.331"
    assert leg._leg_exec_metadata["attempt_id"] == stored["attempt_id"]


@pytest.mark.parametrize("transport", ["tui", "print"])
def test_jailed_claude_early_refusals_record_version_or_unknown(tmp_path, monkeypatch, transport):
    from types import SimpleNamespace

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "_parent_auth_state", lambda *a: "healthy")
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (
        SimpleNamespace(jailed=True, decision=None), [], None
    ))
    monkeypatch.setattr(pi, "_release_seat_route", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_republish_jailed_claude_mode", lambda *a, **k: None)
    monkeypatch.setattr(pi._claude_seat_transport, "resolve_jailed_claude_transport", lambda: (transport, None))
    monkeypatch.setattr(
        pi, "_await_claude_login",
        lambda *a, **k: SimpleNamespace(outcome=pi._seat_credentials.LOGIN_MISSING, waited_s=0.0),
    )

    auth = SimpleNamespace(staged_tree_sha256="a" * 64)
    spawned = pi._default_spawn(
        "claude", "artifact", repo_dir=tmp_path, mode="review", model="claude-opus-4-7",
        review_authorization=auth, canonical_repo_authority=tmp_path, env={"PATH": "/usr/bin"},
    )
    assert spawned[0] == "DEGRADED"
    assert spawned.leg_exec_metadata["claude_code_version"] == "unknown"
    records = sorted((tmp_path / "state").rglob("leg-*.json"))
    assert len(records) == 1
    assert json.loads(records[0].read_text())["claude_code_version"] == "unknown"

    # Subject resolved with managed version, then _prepare_jailed_claude refuses before jail build.
    resolved_subject = pi._seat_subject.SeatSubject(
        "claude", "managed_release", tmp_path / "claude", "rel-1", None, provider_version="2.1.331",
    )
    monkeypatch.setattr(pi, "_resolved_jail_subject", lambda *a, **k: (resolved_subject, None))
    monkeypatch.setattr(pi, "_validate_jail_dependency", lambda *a, **k: None)
    review_dir = tmp_path / "review"
    review_dir.mkdir()

    @pi._retained_leg_exec
    def _prep_refusal(leg):
        with pytest.raises(pi._seat_jail.SeatSandboxRefused) as exc_info:
            pi._prepare_jailed_claude(
                review_dir, tmp_path / "seat-prep", auth, 1, os.getpid(), ("a", "b"),
                transport=transport,
            )
        return "DEGRADED", "", pi._HarnessCode(exc_info.value.code)

    prep_res = _prep_refusal("claude")
    assert prep_res.leg_exec_metadata["claude_code_version"] == "2.1.331"
    all_records = sorted((tmp_path / "state").rglob("leg-*.json"))
    assert len(all_records) == 2
    versions = {json.loads(r.read_text())["claude_code_version"] for r in all_records}
    assert versions == {"unknown", "2.1.331"}


@pytest.mark.parametrize("detail, limited", [
    ("usage_limit", True),
    ("usage_limit (resets 17:00, Oct 5 2026)", True),
    ("claude_tui_pty_eof_no_output: usage_limit (resets 17:00)", True),
    # agent-harness#1194's Claude session give-up classes.
    ("claude_seat_rate_limited", True),
    ("claude_seat_usage_limited", True),
    ("claude_seat_usage_limited: usage_limit (resets 17:00, Oct 5 2026)", True),
    ("seat_sandbox_refused:jail_unqualified", False),
    ("claude_seat_token_rate_limited", False),
    ("auth_failure", False),
    ("omnigent rate_limit: HTTP 429", False),
    ("usage_limited", False),
    (None, False),
])
def test_limit_details_are_recognised_exactly(detail, limited):
    assert seat_jail.is_limit_detail(detail) is limited


def test_every_limit_code_in_the_detail_vocabulary_raises_the_token_notice():
    """Completeness guard: a rate/usage-limit code added to the closed detail vocabulary
    (e.g. when agent-harness#1194 lands, or under a new name) must be recognised, so a
    capped seat token can never end a leg without its notice."""
    import re

    vocabulary = (pi._HARNESS_DETAIL_CODES | pi._PARAMETER_FREE_FAILURES) - seat_jail.NOTICE_CODES
    limits = sorted(c for c in vocabulary if re.search(r"(?:rate|usage)_limit", c))
    assert limits, "the guard found nothing to check"
    assert [c for c in limits if not seat_jail.is_limit_detail(c)] == []


# --------------------------------------------------------------------------------------
# Plan amendment A1: the same outcomes when the credential is the user's Claude login.
# --------------------------------------------------------------------------------------

_AUTH_TAIL = "Invalid API key · Please run /login"


def test_a_login_token_past_its_launch_expiry_is_its_own_relaunchable_outcome(monkeypatch,
                                                                            tmp_path):
    seat, status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="",
        log_text=pi._HarnessCode("claude_tui_pty_eof_no_output"), tail=_AUTH_TAIL,
        source="login", expires_at=time.time() - 5)
    assert status == "DEGRADED"
    assert [f.template for f in sink] == ["claude_seat_login_token_expired"]
    assert seat.notices == ["claude_seat_login_token_expired"]
    assert pi._finalize_leg_detail("claude_seat_login_token_expired") == "claude_seat_login_token_expired"


def test_a_login_token_rejected_before_its_expiry_is_a_rejection(monkeypatch, tmp_path):
    seat, _status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="",
        log_text=pi._HarnessCode("claude_tui_pty_eof_no_output"), tail=_AUTH_TAIL,
        source="login", expires_at=time.time() + 3600, parent_auth="signed_out")
    assert [f.template for f in sink] == ["claude_seat_login_rejected"]
    assert seat.notices == ["claude_seat_login_rejected"]


@pytest.mark.parametrize("tail, detail", [
    ("usage limit reached", "usage_limit"), ("Usage limit exceeded", "usage_limit"),
    ("\x1b[31mRate limit\x1b[0m exceeded", "claude_seat_rate_limited")])
@pytest.mark.parametrize("log", ["claude_tui_pty_eof_no_output", "claude_seat_provider_api_error"])
def test_a_limit_on_the_screen_is_no_rejected_login(monkeypatch, tmp_path, log, tail, detail):
    seat, _status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="", log_text=pi._HarnessCode(log), tail=tail,
        source="login", expires_at=time.time() + 3600)
    assert [f.template for f in sink] == [detail]
    assert seat.notices == ["claude_seat_login_rate_limited"]


@pytest.mark.parametrize("log, tail, detail", [
    # A credential phrase beside the limit, and a session that the harness ended.
    ("claude_tui_pty_eof_no_output", "Rate limit exceeded\n" + _AUTH_TAIL,
     "claude_seat_login_rejected"),
    ("claude_tui_stalled", "Rate limit exceeded", "claude_tui_stalled")])
def test_a_limit_phrase_alone_decides_only_a_session_that_the_cli_ended(
        monkeypatch, tmp_path, log, tail, detail):
    _seat, _status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="", log_text=pi._HarnessCode(log), tail=tail,
        source="login", expires_at=time.time() + 3600)
    assert [f.template for f in sink] == [detail]


def test_a_rate_limited_login_names_the_subscription(monkeypatch, tmp_path):
    seat, _status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="",
        log_text=pi._HarnessCode("claude_tui_pty_eof_no_output"),
        tail="Usage limit reached. Try again at 5:00 PM", source="login",
        expires_at=time.time() + 3600)
    assert [f.template for f in sink] == ["usage_limit (resets 17:00)"]
    assert seat.notices == ["claude_seat_login_rate_limited"]
    assert "your Claude subscription" in seat_jail.NOTICES["claude_seat_login_rate_limited"][1]


def test_no_credential_outcome_is_a_jail_refusal():
    for code in ("claude_seat_login_rate_limited", "claude_seat_login_rejected",
                 "claude_seat_login_token_expired",
                 "claude_seat_token_rate_limited", "claude_seat_token_rejected"):
        assert code in seat_jail.NOTICE_CODES and not code.startswith("seat_sandbox_")
        assert code not in seat_jail.SEALED_FALLBACK_CODES
    # Plan amendment A3b: a jail-eligible seat that cannot run jailed is not run, never sealed.
    for code in ("claude_seat_login_token_expiring", "claude_seat_token_missing",
                 "seat_jail_qualification_failed"):
        assert code in seat_jail.JAIL_NOT_RUN_CODES
        assert code not in seat_jail.SEALED_FALLBACK_CODES
        assert seat_jail.NOTICES[code][0] == "leg refused"


# --------------------------------------------------------------------------------------
# Plan amendment A1: every seat's launch mode, before any seat launches.
# --------------------------------------------------------------------------------------

def _mode_board():
    return types.SimpleNamespace(seats=[
        types.SimpleNamespace(harness=leg, seat_key=f"{leg}:a", model="m")
        for leg in ("claude", "gemini", "codex", "grok")])


class _ResolverLease:
    def __init__(self):
        self.seat_id = 7
        self.released = False

    def release(self):
        self.released = True


class _ResolverCapacity:
    def try_lease(self):
        return _ResolverLease()


def _install_path_entered_claude_route(monkeypatch, *, credential_present=True):
    """Admit the test's Claude profile through the real L0-L9 resolver."""
    from phase_loop_runtime import seat_profiles
    from test_seat_route import _admitted_projection

    monkeypatch.setitem(
        seat_profiles._REGISTRY,
        "claude",
        dataclasses.replace(
            seat_profiles.CLAUDE,
            credential_present=lambda: credential_present,
            variant=lambda _env: ("print", None),
        ),
    )
    # Preserve the old mode fixture's explicit Gemini terminal while still entering L0-L2.
    monkeypatch.setitem(
        seat_profiles._REGISTRY,
        "gemini",
        dataclasses.replace(
            seat_profiles.GEMINI,
            recorded_stop="gemini_seat_egress_unconfined",
        ),
    )
    monkeypatch.setattr(pi._seat_jail, "seat_sandbox_capable", lambda: None)
    _admitted_projection(monkeypatch)
    monkeypatch.setattr(pi._seat_uid, "SeatIdCapacity", _ResolverCapacity)


def _stub_boundary_outcome(monkeypatch, outcome):
    from phase_loop_runtime import seat_isolation_pass, seat_jail_autoqualify as aq

    def preflight(verify, projection, **_kwargs):
        live = verify()
        aq._remember(str(seat_isolation_pass._store() / live.boundary.digest), outcome)
        if not outcome.qualified:
            raise seat_isolation_pass.BoundaryUnavailable(outcome.reason)
        return {}, live

    monkeypatch.setattr(seat_isolation_pass, "preflight", preflight)


def _modes(monkeypatch, *, qualified=True, credential=None, profile_credential=True, env=None,
           seconds_left=None):
    from phase_loop_runtime import seat_jail_autoqualify as aq

    for cached in list(pi._JAILCORE_ROUTE_CACHE.values()):
        pi._release_seat_route(cached)
    pi._JAILCORE_ROUTE_CACHE.clear()
    _install_path_entered_claude_route(
        monkeypatch, credential_present=profile_credential,
    )
    # `qualified`: True (a pass is recorded), "now" (qualified on first use), or False (the
    # first-use qualification failed).
    outcome = {True: aq.Outcome(aq.QUALIFIED), "now": aq.Outcome(aq.QUALIFIED_NOW),
               False: aq.Outcome(aq.FAILED, "prerequisite_missing")}[qualified]

    _stub_boundary_outcome(monkeypatch, outcome)

    # `credential`: None (a login; `seconds_left` set = short of the margin), a code (an
    # override the launch would refuse), or a SeatCredential (an override).
    def _resolve(margin_s, **_k):
        if isinstance(credential, str):
            raise seat_jail.SeatSandboxRefused(credential)
        return credential

    monkeypatch.setattr(pi._seat_credentials, "override_present", lambda: credential is not None)
    monkeypatch.setattr(pi._seat_credentials, "override_decision",
                        lambda adapter=None: pi._seat_credentials.OverrideDecision(
                            credential is not None))
    monkeypatch.setattr(pi._seat_credentials, "resolve_claude_seat_credential", _resolve)
    monkeypatch.setattr(pi._seat_credentials, "login_seconds_left",
                        lambda margin_s, **_k: seconds_left)
    # This fixture covers Claude mode transitions; Codex's registered review route
    # must refuse its synthetic missing login rather than consult an exception.
    from dataclasses import replace
    from phase_loop_runtime import seat_profiles
    monkeypatch.setitem(seat_profiles._REGISTRY, "codex", replace(
        seat_profiles.profile_for("codex"), credential_present=lambda: False))
    # Grok's registered profile (GROK SL-2) stops at its closed tool-surface gate whatever
    # the host's login; a present login is pinned so the row does not read the host.
    monkeypatch.setitem(seat_profiles._REGISTRY, "grok", replace(
        seat_profiles.profile_for("grok"), credential_present=lambda: True))
    authorization = types.SimpleNamespace(staged_tree_sha256="a" * 64)
    modes = pi._seat_launch_modes(
        _mode_board(), mode="review",
        review_authorization=authorization,
        base_env=env or {})
    pi._release_cached_routes(authorization)
    return modes


def _by_leg(modes):
    return {m.leg: (m.mode, m.code, m.credential) for m in modes}


def test_seat_modes_name_every_route_before_launch(monkeypatch):
    assert _by_leg(_modes(monkeypatch)) == {
        "claude": ("jailed", None, "login"),
        "gemini": ("degraded", "gemini_seat_egress_unconfined", None),
        "codex": ("degraded", "codex_seat_credential_missing", None),
        "grok": ("degraded", "grok_tool_surface_unverified", None),
    }


def test_a_seat_that_will_be_refused_is_degraded_with_its_fix(monkeypatch):
    code = "seat_sandbox_refused:token_file_unsafe"      # an override the launch refuses
    modes = _modes(monkeypatch, credential=code)
    claude = next(m for m in modes if m.leg == "claude")
    assert (claude.mode, claude.code, claude.credential) == ("degraded", code, None)
    assert claude.fix == seat_jail.NOTICES[code][2] and claude.fix


def test_a_short_login_is_announced_as_awaiting_its_renewal(monkeypatch):
    # Plan amendment A3: the mode line says the seat waits, how long is left, and the fix.
    monkeypatch.setenv(pi._seat_credentials.WAIT_ENV, "900")
    claude = next(m for m in _modes(monkeypatch, seconds_left=420) if m.leg == "claude")
    code = "claude_seat_login_token_awaiting_refresh"
    assert (claude.mode, claude.code, claude.credential) == ("jailed", code, "login")
    assert "expires in 7m" in claude.why and "900 s, then will not run" in claude.why
    assert claude.fix == seat_jail.NOTICES[code][2] == "use Claude or run `claude auth login`"
    assert code in claude.render() and claude.as_json()["code"] == code


def test_a_short_login_with_no_wait_allowed_is_degraded_and_will_not_run(monkeypatch):
    monkeypatch.setenv(pi._seat_credentials.WAIT_ENV, "0")
    claude = next(m for m in _modes(monkeypatch, seconds_left=420) if m.leg == "claude")
    assert (claude.mode, claude.code) == ("degraded", "claude_seat_login_token_expiring")
    assert claude.fix == "run `claude auth login` (or use Claude to refresh it), then re-run"
    assert "degraded \u2014 will not run" in claude.render()


def test_a_failed_first_use_qualification_is_degraded_and_will_not_run(monkeypatch):
    claude = next(m for m in _modes(monkeypatch, qualified=False) if m.leg == "claude")
    code = "seat_jail_qualification_prerequisite_missing"
    assert (claude.mode, claude.code) == ("degraded", code)
    assert claude.render().startswith("seat claude:a (claude): degraded — will not run")
    assert (claude.why, claude.fix) == seat_jail.NOTICES[code][1:]


def test_a_jail_qualified_now_says_so_on_every_seat_of_the_board(monkeypatch):
    board = types.SimpleNamespace(seats=[
        types.SimpleNamespace(harness="claude", seat_key=f"claude:{n}", model="m") for n in "ab"])
    _modes(monkeypatch, qualified="now")
    modes = pi._seat_launch_modes(
        board, mode="review",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64), base_env={})
    assert [(m.mode, m.qualified_now) for m in modes] == [("jailed", True), ("jailed", True)]
    assert "jailed (qualified now)" in modes[0].render()


def test_boundary_qualification_surfaces_private_dir_refusal_on_mode_line(monkeypatch):
    from phase_loop_runtime import seat_jail_autoqualify as aq

    _modes(monkeypatch, qualified=True)
    aq._RECENT.clear()
    for cached in list(pi._JAILCORE_ROUTE_CACHE.values()):
        pi._release_seat_route(cached)
    pi._JAILCORE_ROUTE_CACHE.clear()

    _stub_boundary_outcome(monkeypatch, aq.Outcome(aq.FAILED, "private_dir_unsafe"))
    board = types.SimpleNamespace(seats=[
        types.SimpleNamespace(harness="claude", seat_key="claude:a", model="m"),
    ])
    modes = pi._seat_launch_modes(
        board, mode="review",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64), base_env={})
    claude = next(m for m in modes if m.leg == "claude")
    assert (claude.mode, claude.code) == ("degraded", "seat_jail_qualification_private_dir_unsafe")
    assert "ownership and permissions" in claude.fix


def test_boundary_qualification_now_surfaces_on_mode_line(monkeypatch):
    from phase_loop_runtime import seat_jail_autoqualify as aq

    _modes(monkeypatch, qualified=True)
    aq._RECENT.clear()
    for cached in list(pi._JAILCORE_ROUTE_CACHE.values()):
        pi._release_seat_route(cached)
    pi._JAILCORE_ROUTE_CACHE.clear()

    _stub_boundary_outcome(monkeypatch, aq.Outcome(aq.QUALIFIED_NOW))
    board = types.SimpleNamespace(seats=[
        types.SimpleNamespace(harness="claude", seat_key="claude:a", model="m"),
    ])
    modes = pi._seat_launch_modes(
        board, mode="review",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64), base_env={})
    claude = next(m for m in modes if m.leg == "claude")
    assert claude.mode == "jailed" and claude.qualified_now is True
    assert "jailed (qualified now)" in claude.render()


def test_distinct_qualification_keys_on_same_leg_do_not_share_qualified_now(monkeypatch):
    # agent-harness#1287: two jailed seats on the same leg with distinct qualification keys
    # must memoize qualified_now by qualification digest, never by bare leg.
    from phase_loop_runtime import seat_jail_autoqualify as aq
    from phase_loop_runtime import seat_route_contract as src

    _modes(monkeypatch, qualified=True)
    aq._RECENT.clear()
    for cached in list(pi._JAILCORE_ROUTE_CACHE.values()):
        pi._release_seat_route(cached)
    pi._JAILCORE_ROUTE_CACHE.clear()

    profile = seat_jail.jail_profile_digest("claude")
    key_a = src.QualificationKey(
        profile_digest=profile,
        allowlist_digest="1" * 64,
        projection_digest="proj-a",
        variant="print",
        host_identity="host-a",
        falsifier_layout="layout-a",
    )
    key_b = src.QualificationKey(
        profile_digest=profile,
        allowlist_digest="2" * 64,
        projection_digest="proj-b",
        variant="sdk",
        host_identity="host-a",
        falsifier_layout="layout-a",
    )
    aq._remember(src.key_digest(key_a), aq.Outcome(aq.QUALIFIED_NOW))
    aq._remember(src.key_digest(key_b), aq.Outcome(aq.QUALIFIED))

    def _fake_route(leg, _auth, *, seat_key=None, **_kwargs):
        qkey = key_a if seat_key == "claude:a" else key_b
        decision = types.SimpleNamespace(
            mode="jailed", code=None, also=(), qualification_key=qkey,
        )
        return seat_jail.SeatRoute(True, None, decision=decision), [], None

    monkeypatch.setattr(pi, "_seat_route_for_spawn", _fake_route)
    board = types.SimpleNamespace(seats=[
        types.SimpleNamespace(harness="claude", seat_key="claude:a", model="m"),
        types.SimpleNamespace(harness="claude", seat_key="claude:b", model="m"),
    ])
    modes = pi._seat_launch_modes(
        board, mode="review",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64), base_env={})
    assert [(m.seat_key, m.qualified_now) for m in modes] == [
        ("claude:a", True), ("claude:b", False),
    ]


def test_exact_qualification_key_miss_does_not_leak_legacy_profile_failure(monkeypatch):
    # agent-harness#1287: when a route carries a QualificationKey whose exact digest has no
    # recent outcome, do not fall back to a stale legacy failure keyed by jail_profile_digest.
    from phase_loop_runtime import seat_jail_autoqualify as aq
    from phase_loop_runtime import seat_route_contract as src

    _modes(monkeypatch, qualified=True)
    aq._RECENT.clear()
    for cached in list(pi._JAILCORE_ROUTE_CACHE.values()):
        pi._release_seat_route(cached)
    pi._JAILCORE_ROUTE_CACHE.clear()

    profile = seat_jail.jail_profile_digest("claude")
    aq._remember(profile, aq.Outcome(aq.FAILED, "uid_switch_denied"))
    qkey = src.QualificationKey(
        profile_digest=profile,
        allowlist_digest="3" * 64,
        projection_digest="proj-c",
        variant="print",
        host_identity="host-a",
        falsifier_layout="layout-a",
    )

    def _fake_route(leg, _auth, **_kwargs):
        decision = types.SimpleNamespace(
            mode="degraded",
            code="seat_jail_qualification_failed",
            also=(),
            qualification_key=qkey,
        )
        return (
            seat_jail.SeatRoute(False, "seat_jail_qualification_failed", decision=decision),
            [],
            "seat_jail_qualification_failed",
        )

    monkeypatch.setattr(pi, "_seat_route_for_spawn", _fake_route)
    board = types.SimpleNamespace(seats=[
        types.SimpleNamespace(harness="claude", seat_key="claude:a", model="m"),
    ])
    modes = pi._seat_launch_modes(
        board, mode="review",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64), base_env={})
    claude = next(m for m in modes if m.leg == "claude")
    assert (claude.mode, claude.code) == ("degraded", "seat_jail_qualification_failed")
    assert claude.why.endswith("reason: error")
    assert "uid_switch_denied" not in claude.why
    assert claude.fix == aq.REASON_FIXES["error"]


def test_no_login_and_no_override_is_degraded_and_will_not_run(monkeypatch):
    claude = next(
        m for m in _modes(monkeypatch, profile_credential=False) if m.leg == "claude"
    )
    assert (claude.mode, claude.code) == ("degraded", "claude_seat_token_missing")
    assert claude.fix == "run `claude auth login`, then re-run"


def test_a_native_claude_seat_is_reported_native(monkeypatch):
    modes = _modes(monkeypatch, env={"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli"})
    assert _by_leg(modes)["claude"][0] == "native"


def test_seat_modes_are_published_before_launch(monkeypatch, tmp_path):
    _modes(monkeypatch)   # installs the fakes
    seen = []
    modes = pi._publish_seat_modes(
        _mode_board(), mode="review",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
        base_env={}, stream_dir=tmp_path / "stream", on_seat_modes=seen.append)
    assert seen == [modes]
    record = json.loads((tmp_path / "stream" / "seat-modes.json").read_text())
    assert record["schema"] == "seat_modes.v1"
    assert [m["mode"] for m in record["modes"]] == ["jailed", "degraded", "degraded", "degraded"]


@pytest.mark.parametrize("give_up, source, notice", [
    ("claude_seat_usage_limited: usage_limit (resets 17:00, Oct 5 2026)", "login",
     "claude_seat_login_rate_limited"),
    ("claude_seat_rate_limited", "seat_token", "claude_seat_token_rate_limited"),
])
def test_a_session_give_up_on_a_limit_carries_the_credentials_notice(monkeypatch, tmp_path,
                                                                    give_up, source, notice):
    # agent-harness#1194's session give-up classes end a jailed leg with their own detail; the
    # credential's rate-limit notice rides beside it (agent-harness#1132).
    seat, status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="", log_text=pi._HarnessCode(give_up),
        tail="", source=source, expires_at=time.time() + 3600)
    assert status == "DEGRADED"
    assert [f.template for f in sink] == [give_up]
    assert seat.notices == [notice]


# --------------------------------------------------------------------------------------
# Plan amendment A1: the pre-launch mode and the launch check ONE login-token margin.
# --------------------------------------------------------------------------------------

_NOW = 1_800_000_000.0


def _login_store(monkeypatch, tmp_path, seconds_left: float):
    from phase_loop_runtime import seat_credentials

    config = tmp_path / "claude-config"
    config.mkdir(mode=0o700)
    store = config / ".credentials.json"
    store.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-login-access-token", "expiresAt": (_NOW + seconds_left) * 1000}}))
    store.chmod(0o600)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-without-override"))
    monkeypatch.delenv(seat_credentials.MARGIN_ENV, raising=False)
    monkeypatch.setattr(seat_credentials.time, "time", lambda: _NOW)


def _launch_outcome(monkeypatch, tmp_path, timeout_s):
    """What `_prepare_jailed_claude` does with this login for a leg with ``timeout_s``."""
    monkeypatch.setattr(pi._seat_jail, "tree_manifest_sha256_at", lambda fd: "a" * 64)
    # A host without the Claude CLI (CI) must not refuse the build before it is reached.
    from phase_loop_runtime import seat_subject
    monkeypatch.setattr(
        seat_subject, "resolve_seat_subject",
        lambda leg, _env: seat_subject.SeatSubject(
            leg, "standalone", Path("/usr/bin/true"), None, None,
        ),
    )
    monkeypatch.setattr(pi._seat_jail, "build_seat_jail",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("launchable")))
    review = tmp_path / "launch" / "review"
    (review / seat_jail.HOST_TREE_DIRNAME).mkdir(parents=True)
    try:
        pi._prepare_jailed_claude(review, tmp_path / "launch" / "seat",
                                  types.SimpleNamespace(staged_tree_sha256="a" * 64), 1, 1,
                                  ("bundle", "instructions"), timeout_s=timeout_s,
                                  egress=seat_proxy(tmp_path))
    except seat_jail.SeatSandboxRefused as exc:
        return exc.code
    except AssertionError:
        return None
    raise AssertionError("unreachable")


@pytest.mark.parametrize("wait_s", ["900", "0"])
@pytest.mark.parametrize("seconds_left", [600, 1200, 2400])
@pytest.mark.parametrize("timeout_s", [None, 300, 2100])
def test_the_seat_mode_and_the_launch_agree_on_the_login_margin(monkeypatch, tmp_path,
                                                                seconds_left, timeout_s, wait_s):
    _login_store(monkeypatch, tmp_path, seconds_left)
    monkeypatch.setenv(pi._seat_credentials.WAIT_ENV, wait_s)
    _install_path_entered_claude_route(monkeypatch)
    monkeypatch.setattr(pi._seat_jail_autoqualify, "ensure_qualified",
                        lambda leg, **_kwargs: pi._seat_jail_autoqualify.Outcome("qualified"))
    board = types.SimpleNamespace(seats=[
        types.SimpleNamespace(harness="claude", seat_key="claude:a", model="m")])
    timeouts = {} if timeout_s is None else {"claude": timeout_s}
    (claude,) = pi._seat_launch_modes(
        board, mode="review", review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
        base_env={}, timeouts_by_leg=timeouts)
    refused = _launch_outcome(monkeypatch, tmp_path, timeout_s)
    if refused is None:
        assert (claude.mode, claude.code) == ("jailed", None)
    else:
        # Plan amendment A3: short for the launch -> the mode says it waits for the login
        # to be renewed, or (no wait allowed) that the seat runs sealed.
        assert refused == "claude_seat_login_token_expiring"
        assert (claude.mode, claude.code) == (
            ("jailed", "claude_seat_login_token_awaiting_refresh") if wait_s != "0"
            else ("degraded", refused))


def test_the_launch_margin_is_the_legs_hard_deadline(monkeypatch):
    from phase_loop_runtime import seat_credentials

    monkeypatch.delenv(seat_credentials.MARGIN_ENV, raising=False)
    review = Path("/nonexistent-review-dir")
    monkeypatch.setattr(pi, "_leg_timeout_for", lambda _d: 852)
    assert pi._claude_seat_login_margin_s(None) == pi._leg_deadline_from(None, review)[1] == 1800
    assert pi._claude_seat_login_margin_s(300) == pi._leg_deadline_from(300, review)[1] == 300
    monkeypatch.setenv(seat_credentials.MARGIN_ENV, "60")
    assert pi._claude_seat_login_margin_s(None) == 60


def test_the_spawn_hands_its_leg_timeout_to_the_jailed_launch(monkeypatch, tmp_path):
    """The production spawn passes the SAME per-leg timeout the mode was computed from."""
    import contextlib as _contextlib

    seen: list = []

    def _prepare(*_a, timeout_s=None, **_k):
        seen.append(timeout_s)
        raise seat_jail.SeatSandboxRefused("claude_seat_login_token_expiring")

    def _stage(_repo, review_dir):
        tree = Path(review_dir) / "pl-panel-stage-x"
        (tree / ".git").mkdir(parents=True)
        (tree / ".git" / "phase-loop-source-commit").write_text("c" * 40)
        return tree

    _install_path_entered_claude_route(monkeypatch)
    monkeypatch.setattr(pi._seat_jail_autoqualify, "ensure_qualified",
                        lambda leg, **_kwargs: pi._seat_jail_autoqualify.Outcome("qualified"))
    monkeypatch.setattr(pi._sandbox_policy, "select_sandbox_root",
                        lambda **k: pi._sandbox_policy.SandboxRootChoice(
                            host=None, path=tmp_path, fell_back=False, reason=""))
    monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
    monkeypatch.setattr(pi._review_stage, "stage_review_tree", _stage)
    monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_uid, "subordinate_range", lambda _f, *_a: (100000, 65536))
    monkeypatch.setattr(pi._seat_uid, "seat_id_count", lambda *a: 1)
    monkeypatch.setattr(pi._seat_uid, "lease_seat_id", lambda _n: _contextlib.nullcontext(7))
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network",
                        lambda **k: _contextlib.nullcontext(
                            ["nsenter", "-t", "4242", "-U", "--net", "setpriv"]))
    monkeypatch.setattr(pi, "_prepare_jailed_claude", _prepare)
    monkeypatch.setattr(pi, "ParentUnixBroker", _FakeBroker)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(pi, "derive_review_leg_authorization",
                        lambda *a, **k: types.SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12))
    monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    # A fake that misses a step must fail here, not end as an anonymous DEGRADED leg.
    monkeypatch.setattr(pi, "_exception_failure",
                        lambda exc: (_ for _ in ()).throw(exc))
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="m", timeout_s=420,
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert seen == [420], spawned
    assert tuple(spawned)[0] == "DEGRADED"
    assert "claude_seat_login_token_expiring" in spawned.seat_notices


# --------------------------------------------------------------------------------------
# Plan amendment A1: a journaled give-up does not hide an authentication failure.
# --------------------------------------------------------------------------------------

_AUTH_TAIL = "Invalid API key · Please run /login"


@pytest.mark.parametrize("source, expires_in, detail, notice", [
    ("login", -5, "claude_seat_login_token_expired", "claude_seat_login_token_expired"),
    ("login", 3600, "claude_seat_login_rejected", "claude_seat_login_rejected"),
    ("seat_token", None, "claude_seat_token_rejected", "claude_seat_token_rejected"),
])
def test_a_journaled_give_up_keeps_the_credential_outcome(monkeypatch, tmp_path, source,
                                                         expires_in, detail, notice):
    from test_review_seat_stall_1176 import REQUEST, api_error, write

    outcome = pi._claude_transcript_outcome(
        write(tmp_path / "t.jsonl", [REQUEST, api_error("authentication_error")]))
    assert (outcome.kind, outcome.code) == ("gave_up", "claude_seat_provider_api_error")
    seat, status, text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="", log_text=pi._HarnessCode(outcome.code),
        tail=_AUTH_TAIL, source=source, parent_auth="signed_out",
        expires_at=None if expires_in is None else time.time() + expires_in)
    assert status == "DEGRADED" and text == ""
    assert [f.template for f in sink] == [detail]
    assert seat.notices == [notice]


@pytest.mark.parametrize("terminal, tail, detail", [
    # The generic give-up yields to an authentication tail ...
    ("claude_seat_provider_api_error", _AUTH_TAIL, "auth_failure"),
    # ... but not to an unlabelled one,
    ("claude_seat_provider_api_error", "something else", "claude_seat_provider_api_error"),
    # and every typed give-up keeps its priority over any tail.
    ("claude_seat_rate_limited", _AUTH_TAIL, "claude_seat_rate_limited"),
    ("claude_seat_output_budget_exhausted", _AUTH_TAIL, "claude_seat_output_budget_exhausted"),
    ("claude_seat_transcript_rejected", _AUTH_TAIL, "claude_seat_transcript_rejected"),
], ids=["generic-auth", "generic-other", "rate-limited-auth", "budget-auth", "rejected-auth"])
def test_the_sealed_and_jailed_routes_label_a_give_up_alike(monkeypatch, tmp_path,
                                                            terminal, tail, detail):
    code = pi._HarnessCode(terminal)
    assert pi._claude_leg_failure("DEGRADED", 1, "", code, tail).template == detail
    _seat, _status, _text, sink = _jailed_leg_ending_with(
        monkeypatch, tmp_path, rc=1, review_text="", log_text=code, tail=tail,
        parent_auth="signed_out" if detail == "auth_failure" else "healthy")
    # The jailed seat names its rejected credential (agent-harness#2139).
    assert [f.template for f in sink] == [
        "claude_seat_token_rejected" if detail == "auth_failure" else detail]


def test_an_ignored_override_is_on_the_jailed_mode_line(monkeypatch):
    # Maintainer ruling 2026-10-05: the seat runs jailed on the login, and says why the
    # stored override was not used.
    from phase_loop_runtime import seat_credentials as sc

    _modes(monkeypatch)   # installs the route fakes
    monkeypatch.setattr(pi._seat_credentials, "override_decision",
                        lambda adapter=None: sc.OverrideDecision(False, sc.OVERRIDE_OTHER_SUBSCRIPTION))
    monkeypatch.setattr(pi._seat_credentials, "login_seconds_left", lambda margin, **k: None)
    modes = pi._seat_launch_modes(
        _mode_board(), mode="review",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64), base_env={})
    claude = next(m for m in modes if m.leg == "claude")
    assert (claude.mode, claude.code, claude.credential) == (
        "jailed", sc.OVERRIDE_OTHER_SUBSCRIPTION, "login")
    assert claude.fix == seat_jail.NOTICES[sc.OVERRIDE_OTHER_SUBSCRIPTION][2]
    assert sc.OVERRIDE_OTHER_SUBSCRIPTION not in seat_jail.SEALED_FALLBACK_CODES
    assert not sc.OVERRIDE_OTHER_SUBSCRIPTION.startswith("seat_sandbox_")


def test_a_short_login_keeps_the_ignored_override_notice_on_its_mode_line(monkeypatch,
                                                                          tmp_path):
    # agent-harness#1253 board round 1 (codex F005 / claude N1), codex's falsifier: an
    # override bound to another account is ignored, and the login is short (awaiting its
    # renewal): the mode line must still say the override was ignored.
    import json

    from phase_loop_runtime import seat_credentials as sc

    from .test_seat_credentials import _store_override

    _store_override(monkeypatch, tmp_path, bound_to="acct-B", session="acct-A")
    login = tmp_path / "claude-config" / ".credentials.json"
    login.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-login-A", "expiresAt": (time.time() + 60) * 1000}}))
    login.chmod(0o600)
    monkeypatch.setenv(sc.WAIT_ENV, "900")
    monkeypatch.setattr(pi, "_seat_route_for_spawn",
                        lambda *args, **kwargs: (seat_jail.SeatRoute(True), [], None))
    assert sc.override_decision() == sc.OverrideDecision(False, sc.OVERRIDE_OTHER_SUBSCRIPTION)
    assert sc.login_seconds_left(900) is not None
    modes = pi._seat_launch_modes(
        _mode_board(), mode="review", base_env={},
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64))
    claude = next(mode for mode in modes if mode.leg == "claude")
    assert claude.mode == "jailed" and claude.credential == sc.SOURCE_LOGIN
    assert sc.OVERRIDE_OTHER_SUBSCRIPTION in claude.render()
    assert sc.OVERRIDE_OTHER_SUBSCRIPTION in claude.as_json()["also"]


# --------------------------------------------------------------------------------------
# agent-harness#1253 board round 1 (grok B1): an ignored seat-token override is reported
# beside the refusal of a seat that does not run -- a sibling notice, never a second
# refusal code -- on every path: the spawn's refusal, the login wait, the resolver, the
# mode line.
# --------------------------------------------------------------------------------------

_IGNORED = "claude_seat_override_other_subscription"


def _override_bound_elsewhere(monkeypatch, tmp_path):
    from .test_seat_credentials import _store_override

    _store_override(monkeypatch, tmp_path, bound_to="acct-B", session="acct-A")


def test_a_seat_refused_for_no_credential_says_its_override_was_ignored(monkeypatch, tmp_path):
    from phase_loop_runtime import seat_credentials as sc

    _override_bound_elsewhere(monkeypatch, tmp_path)
    monkeypatch.setattr(sc, "read_login_token", lambda: None)            # no login either
    _install_path_entered_claude_route(monkeypatch, credential_present=False)
    real_resolve = pi._seat_route.resolve
    calls = []

    def resolve(request, **kwargs):
        calls.append(request.leg)
        return real_resolve(request, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("a credential-refused seat must not qualify or prepare a jail")

    monkeypatch.setattr(pi._seat_route, "resolve", resolve)
    monkeypatch.setattr(pi._seat_jail_autoqualify, "ensure_qualified", forbidden)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", forbidden)
    spawned = _brokered(monkeypatch, tmp_path, "claude", "a" * 64)
    assert calls == ["claude"] and _FakeBroker.invoked == 0
    assert tuple(spawned)[0] == "DEGRADED"
    assert spawned.seat_notices[0] == "claude_seat_token_missing"
    assert _IGNORED in spawned.seat_notices[1:]
    assert pi._finalize_leg_detail(tuple(spawned)[-1]) == "claude_seat_token_missing"


@pytest.mark.parametrize("host, tiocsti, seat_uid_available, code", [
    (False, True, True, "seat_sandbox_unavailable_host"),
    (True, False, True, "seat_sandbox_unavailable_tiocsti"),
    (True, True, False, "seat_sandbox_unavailable_seat_uid"),
])
def test_real_prerequisite_refusal_precedes_credentials_and_qualification(
    host, tiocsti, seat_uid_available, code,
):
    def forbidden(*args, **kwargs):
        pytest.fail("a prerequisite-refused seat must not inspect credentials or qualify")

    def decide(leg, **kwargs):
        return seat_jail.decide_seat_route(
            leg, capable=lambda: seat_jail.seat_sandbox_capable(
                host_capable=lambda: host, tiocsti=lambda: tiocsti,
                seat_uid_available=lambda: seat_uid_available,
            ), claude_token_present=forbidden, **kwargs,
        )

    route, notices, refusal = pi._seat_route_for_spawn(
        "claude", types.SimpleNamespace(staged_tree_sha256="a" * 64), eligible=True,
        decide=decide, qualify_on_first_use=forbidden,
    )
    assert not route.jailed and route.code == code
    assert notices == [] and refusal == code


@pytest.mark.parametrize("outcome, code", [
    ("timeout", "claude_seat_login_token_expiring"),
    ("missing", "claude_seat_token_missing"),
])
def test_a_seat_whose_login_wait_ends_short_says_its_override_was_ignored(monkeypatch,
                                                                          tmp_path, outcome,
                                                                          code):
    from phase_loop_runtime import seat_credentials as sc
    from phase_loop_runtime import seat_jail_autoqualify as aq

    _override_bound_elsewhere(monkeypatch, tmp_path)
    _install_path_entered_claude_route(monkeypatch)
    monkeypatch.setattr(pi._seat_jail_autoqualify, "ensure_qualified",
                        lambda leg, **_kwargs: aq.Outcome(aq.QUALIFIED))
    monkeypatch.setattr(pi, "_await_claude_login",
                        lambda *a, **k: sc.LoginWait(outcome, 1.0))
    spawned = _brokered(monkeypatch, tmp_path, "claude", "a" * 64)
    assert tuple(spawned)[0] == "DEGRADED"
    assert spawned.seat_notices[0] == code
    assert _IGNORED in spawned.seat_notices[1:]


@pytest.mark.parametrize("login_left, code", [
    (None, "claude_seat_token_missing"),
    (60.0, "claude_seat_login_token_expiring"),
])
def test_the_resolvers_refusal_carries_the_ignored_override(monkeypatch, tmp_path, login_left,
                                                           code):
    from phase_loop_runtime import seat_credentials as sc

    _override_bound_elsewhere(monkeypatch, tmp_path)
    login = None if login_left is None else sc.LoginToken(b"fake-login-A", 1000.0 + login_left)
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        sc.resolve_claude_seat_credential(900, now=lambda: 1000.0, read_login=lambda: login)
    assert refused.value.code == code                      # still exactly one refusal code
    assert getattr(refused.value, "also", ()) == (_IGNORED,)


@pytest.mark.parametrize("login_left, code", [
    (None, "claude_seat_token_missing"),
    (60.0, "claude_seat_login_token_expiring"),
])
def test_a_degraded_mode_line_says_the_override_was_ignored(monkeypatch, tmp_path, login_left,
                                                           code):
    import json

    from phase_loop_runtime import seat_credentials as sc

    _override_bound_elsewhere(monkeypatch, tmp_path)
    monkeypatch.setenv(sc.WAIT_ENV, "0")
    if login_left is None:
        monkeypatch.setattr(sc, "read_login_token", lambda: None)
        route = seat_jail.SeatRoute(False, code)
        refusal = code
    else:
        login = tmp_path / "claude-config" / ".credentials.json"
        login.write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "fake-login-A", "expiresAt": (time.time() + login_left) * 1000}}))
        login.chmod(0o600)
        route, refusal = seat_jail.SeatRoute(True), None
    monkeypatch.setattr(pi, "_seat_route_for_spawn",
                        lambda *a, **k: (route, [], refusal))
    modes = pi._seat_launch_modes(
        _mode_board(), mode="review", base_env={},
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64))
    claude = next(mode for mode in modes if mode.leg == "claude")
    assert claude.mode == "degraded" and claude.code == code
    assert _IGNORED in claude.render()


# agent-harness#1253 round 2, codex F003 (president F053), adopted as written apart from its
# filename and imports: a refusal after the credential is resolved, or in the namespace,
# keeps the ignored-override notice.

@pytest.mark.parametrize("boundary", ["prepare", "namespace"])
def test_degraded_spawn_keeps_the_ignored_override(monkeypatch, tmp_path, boundary):
    import contextlib

    from phase_loop_runtime import seat_credentials as sc

    from .test_seat_credentials import _store_override

    _store_override(monkeypatch, tmp_path, bound_to="acct-B", session="acct-A")
    monkeypatch.setattr(sc, "read_login_token", lambda: sc.LoginToken(b"fake-login-A", None))
    monkeypatch.setattr(pi, "_seat_route_for_spawn",
                        lambda *a, **k: (seat_jail.SeatRoute(True), [], None))

    def stage(repo, review):
        tree = review / "pl-panel-stage-x"
        (tree / ".git").mkdir(parents=True)
        (tree / ".git" / "phase-loop-source-commit").write_text("c" * 40)
        return tree

    monkeypatch.setattr(pi._review_stage, "stage_review_tree", stage)
    monkeypatch.setattr(pi._sandbox_policy, "select_sandbox_root",
                        lambda **k: pi._sandbox_policy.SandboxRootChoice(
                            host=None, path=tmp_path, fell_back=False, reason=""))
    monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
    monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_uid, "subordinate_range",
                        lambda f: None if boundary == "namespace" else (100000, 65536))
    monkeypatch.setattr(pi._seat_uid, "seat_id_count", lambda *a: 1)
    monkeypatch.setattr(pi._seat_uid, "lease_seat_id", lambda n: contextlib.nullcontext(7))
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network",
                        lambda **k: contextlib.nullcontext(
                            ["nsenter", "-t", "4242", "-U", "--net", "setpriv"]))
    monkeypatch.setattr(seat_jail, "tree_manifest_sha256_at", lambda fd: "a" * 64)

    from phase_loop_runtime import seat_subject
    monkeypatch.setattr(
        seat_subject, "resolve_seat_subject",
        lambda *_a, **_k: (_ for _ in ()).throw(FileNotFoundError("provider unavailable")),
    )
    spawned = _brokered(monkeypatch, tmp_path, "claude", "a" * 64)
    assert spawned[0] == "DEGRADED"
    expected = "jail_build" if boundary == "prepare" else "namespace"
    assert f"seat_sandbox_refused:{expected}" in spawned.seat_notices
    assert sc.OVERRIDE_OTHER_SUBSCRIPTION in spawned.seat_notices


def test_a_placed_legs_seat_notices_survive_the_placement_rewrap(monkeypatch):
    # agent-harness#896's `_with_placement` re-wraps a leg's result to attach its placement
    # record; the leg's seat notices (agent-harness#1132) must come through unchanged.
    placement = {"sandbox_placement_backend": "local", "sandbox_local_provider_spawns": 1}
    monkeypatch.setattr(pi, "_sandbox_evidence", lambda: dict(placement))
    original = pi._BrokeredSpawnResult(
        "DEGRADED", "", "claude_seat_token_missing",
        seat_notices=("claude_seat_token_missing", "seat_filesystem_unconfined"))
    rewrapped = pi._with_placement(original)
    assert rewrapped is not original
    assert rewrapped.sandbox_placement_evidence == placement
    assert rewrapped.seat_notices == ("claude_seat_token_missing", "seat_filesystem_unconfined")
    assert tuple(rewrapped) == tuple(original)


_JOURNAL_TURN = json.dumps({"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5",
                            "content": [{"type": "text", "text": "reading"}]}}).encode() + b"\n"
_JOURNAL_REJECTED = json.dumps({"type": "assistant", "isApiErrorMessage": True, "message": {
    "role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": "Invalid API key"}]}}).encode() + b"\n"


@pytest.mark.parametrize("journal,tail,parent,notices", [
    (_JOURNAL_TURN, "Usage limit reached. Try again at 5:00 PM", "healthy", []),
    (_JOURNAL_TURN, "not logged in; please run claude login", "signed_out", []),
    (b"", "Usage limit reached. Try again at 5:00 PM", "healthy", ["claude_seat_token_rate_limited"]),
    (_JOURNAL_REJECTED, "Invalid API key · Please run /login", "signed_out", ["claude_seat_token_rejected"]),
])
def test_seats_firstseat_jailed_tail_needs_turnless_journal(monkeypatch, tmp_path, journal, tail, parent, notices):
    # The real decorator supplies the observation: nothing seeds the turn signal.
    seat = _FakeSeat(tmp_path)
    seat.source, seat.expires_at = "seat_token", None
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "_parent_auth_state", lambda *a, **k: parent)
    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(lambda *a, **k: journal))
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda jail: None)
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: ["/seat/bin/claude"])
    monkeypatch.setattr(pi, "_run_claude_tui_session", lambda **k: (
        1, "", pi._HarnessCode("claude_tui_pty_eof_no_output"), tail))
    @pi._retained_leg_exec
    def run(leg):
        return pi._exec_jailed_claude_leg(seat, timeout_s=5, backstop_s=5, model=None, effort=None,
                                          prompt="p", broker_evidence={}, failure_detail_sink=[])
    assert run("claude")[0] == "DEGRADED"
    assert seat.notices == notices


@pytest.mark.parametrize("subcode", ["gemini_proxy_token_missing", "gemini_proxy_url_invalid"])
def test_gemini_proxy_launch_refusals_render_board_notices(subcode):
    code = seat_jail.refused(subcode)
    leg = pi.attach_seat_notices(pi.PanelLegResult("gemini", "DEGRADED", "", detail=code), [code])
    notice, = pi.refused_seat_notices([leg])
    assert notice.code == code and notice.why and notice.fix


# --------------------------------------------------------------------------------------
# agent-harness#1682: Claude PRINT route surfaces ignored stored seat-token override.
# --------------------------------------------------------------------------------------

def test_seat_profile_carries_ignored_claude_override_notice_to_profile_and_owner_sink(
    monkeypatch, tmp_path,
):
    from phase_loop_runtime import seat_credentials as sc

    _override_bound_elsewhere(monkeypatch, tmp_path)
    monkeypatch.setattr(sc, "read_login_token", lambda env=None: sc.LoginToken(b"fake-login-A", None))
    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": str(tmp_path)}

    review_sink: list[str] = []
    token = pi._SEAT_OWNER_NOTICES.set(review_sink)
    try:
        with pi.seat_profile(
            harness="claude", executable=str(exe), env=env, cwd=tmp_path,
            role=pi.SeatLaunchRole.PROVIDER_REVIEW,
        ) as (_provider, profile):
            assert profile.notices == (_IGNORED,)
    finally:
        pi._SEAT_OWNER_NOTICES.reset(token)
    assert review_sink == [_IGNORED]

    # PROVIDER_ADMIN probes still report profile.notices on the profile object,
    # without polluting a review leg's owner notice sink.
    admin_sink: list[str] = []
    token = pi._SEAT_OWNER_NOTICES.set(admin_sink)
    try:
        with pi.seat_profile(
            harness="claude", executable=str(exe), env=env, cwd=tmp_path,
            role=pi.SeatLaunchRole.PROVIDER_ADMIN,
        ) as (_provider, profile):
            assert profile.notices == (_IGNORED,)
    finally:
        pi._SEAT_OWNER_NOTICES.reset(token)
    assert admin_sink == []


@pytest.mark.parametrize("brokered", [True, False])
def test_claude_print_route_surfaces_ignored_override_notice_through_default_spawn(
    monkeypatch, tmp_path, brokered,
):
    from phase_loop_runtime import seat_credentials as sc

    _override_bound_elsewhere(monkeypatch, tmp_path)
    monkeypatch.setattr(sc, "read_login_token", lambda env=None: sc.LoginToken(b"fake-login-A", None))
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (None, [], None))
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(pi, "_claude_subscription_auth_ok", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi._seat_credentials, "login_subscription_proven", lambda env=None: True)
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network",
                        lambda **k: contextlib.nullcontext(["nsenter", "-t", "4242", "-U", "--net", "setpriv"]))

    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    monkeypatch.setattr(pi.shutil, "which", lambda name, path=None: str(exe) if name == "claude" else None)
    monkeypatch.setattr(pi, "_seat_provider_source", lambda cmd0, env=None: ("claude", str(exe)))
    monkeypatch.setattr(pi, "scrub_subscription_env", lambda env=None: {"HOME": str(tmp_path), "PATH": str(tmp_path)})

    result_text = (
        "All good.\n\nAGREE"
        if brokered
        else "All checks reviewed and consistent.\n\nRECOMMENDATION: proceed."
    )
    stream_payload = (
        json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none"}) + "\n"
        + json.dumps({"type": "result", "subtype": "success", "result": result_text}) + "\n"
    )

    seen_profile_notices: list[tuple[str, ...]] = []

    def _fake_launch_owned(command, *, role, profile, **kwargs):
        seen_profile_notices.append(profile.notices)
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read(); sys.stdout.write(sys.argv[1])", stream_payload],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )

    monkeypatch.setattr(pi, "launch_owned", _fake_launch_owned)

    if brokered:
        monkeypatch.setattr(pi, "ParentUnixBroker", _FakeBroker)
        monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
        monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
        monkeypatch.setattr(pi, "derive_review_leg_authorization",
                            lambda *a, **k: types.SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12))
        monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model)
        monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
        monkeypatch.setattr(_FakeBroker, "invoked", 0)
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path,
        )
    else:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="advisory", model="claude-opus-4-6",
            repo_dir=tmp_path,
        )

    assert spawned[0] == "OK", spawned
    assert seen_profile_notices == [(_IGNORED,)]
    assert _IGNORED in getattr(spawned, "seat_notices", ())
    if not brokered:
        panel = pi.invoke_panel(
            "ARTIFACT", ("claude",), repo_dir=tmp_path, mode="advisory",
            models={"claude": "claude-opus-4-6"},
        )
        assert len(panel.legs) == 1
        assert panel.legs[0].status == "OK"
        assert [n.code for n in panel.legs[0].seat_notices] == [_IGNORED]
    else:
        leg = pi.attach_seat_notices(
            pi.PanelLegResult("claude", spawned[0], spawned[1], seat_key="claude:a"),
            getattr(spawned, "seat_notices", ()),
        )
        assert [n.code for n in leg.seat_notices] == [_IGNORED]


@pytest.mark.parametrize("login_left, expected_code", [
    (None, "claude_seat_token_missing"),
    (60.0, "claude_seat_login_token_expiring"),
])
def test_claude_print_route_refusal_in_seat_profile_keeps_ignored_override_notice(
    monkeypatch, tmp_path, login_left, expected_code,
):
    from phase_loop_runtime import seat_credentials as sc

    _override_bound_elsewhere(monkeypatch, tmp_path)
    login = None if login_left is None else sc.LoginToken(b"fake-login-A", time.time() + login_left)
    monkeypatch.setattr(sc, "read_login_token", lambda env=None: login)
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (None, [], None))
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(pi, "_claude_subscription_auth_ok", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi._seat_credentials, "login_subscription_proven", lambda env=None: True)
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network",
                        lambda **k: contextlib.nullcontext(["nsenter", "-t", "4242", "-U", "--net", "setpriv"]))

    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    monkeypatch.setattr(pi.shutil, "which", lambda name, path=None: str(exe) if name == "claude" else None)
    monkeypatch.setattr(pi, "_seat_provider_source", lambda cmd0, env=None: ("claude", str(exe)))
    monkeypatch.setattr(pi, "scrub_subscription_env", lambda env=None: {"HOME": str(tmp_path), "PATH": str(tmp_path)})
    monkeypatch.setattr(pi, "ParentUnixBroker", _FakeBroker)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(pi, "derive_review_leg_authorization",
                        lambda *a, **k: types.SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12))
    monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(_FakeBroker, "invoked", 0)

    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=types.SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert spawned[0] == "DEGRADED", spawned
    assert expected_code in spawned.seat_notices
    assert _IGNORED in spawned.seat_notices
