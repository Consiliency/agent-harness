"""A president-tier board with no eligible seat is blocked and no president is asked.

Every seat result survives the block: a dissent, a failure detail and a native fill request.
"""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from harden_tdd_guard import harden_require, invoke_sanctioned_board_control
from phase_loop_runtime import (
    agy_qualification, cli, gemini_heartbeat, legible_evidence, panel_invoker, runner,
)
from phase_loop_runtime import seat_preflight as sp
from phase_loop_runtime.advisor_board import backing as backing_mod
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_SEATS
from phase_loop_runtime.advisor_board.presets import CODE_REVIEW_BOARD
from phase_loop_runtime.advisor_board.schema import Board, Seat
from phase_loop_runtime.panel_invoker import PanelLegResult, PanelResult, ReviewLandingTier
from president_fakes import ScriptedPresident, deferring_president, ruling_text
from test_native_claude_seat_fill import _bound_fill
from test_president_wiring import _runner_fixture
from test_presroute_cli import _artifact, _stub_mint

BLOCK = "no_usable_review"


def _board() -> Board:
    return Board(name="full", purpose="premerge-review", seats=DEFAULT_SEATS)


def _run(spawn, president, **extra):
    return invoke_sanctioned_board_control(
        _board(), "artifact", spawn=spawn, landing_tier=ReviewLandingTier.PRODUCTION_CODE,
        president_invoke=president, **extra,
    )


def _all_degraded(leg: str, artifact: str) -> tuple[str, str]:
    return "DEGRADED", ""


# --- the board -------------------------------------------------------------------------


def test_no_usable_seat_blocks_without_asking_a_president(tmp_path):
    stream = tmp_path / "stream"
    stream.mkdir(mode=0o700)
    for name in ("president.ruling.json", "president.pending.json"):
        (stream / name).write_text("{}", encoding="utf-8")
    president = ScriptedPresident([])
    result = _run(_all_degraded, president, stream_dir=stream)
    assert president.calls == []
    assert result.president is None
    assert result.president_block_reason == BLOCK
    assert [leg.status for leg in result.legs] == ["DEGRADED"] * len(DEFAULT_SEATS)
    assert not any("president_ruling_missing" in str(leg.detail) for leg in result.legs)
    keys = ",".join(seat.seat_key for seat in DEFAULT_SEATS)
    assert result.president_findings == (f"F001: [{keys}] unusable (DEGRADED)",)
    # an earlier run's record may not stand beside the block
    assert not (stream / "president.ruling.json").exists()
    assert not (stream / "president.pending.json").exists()


def test_one_eligible_seat_still_asks_the_president():
    def spawn(leg: str, artifact: str) -> tuple[str, str]:
        return ("OK", "one concern\nAGREE") if leg == "codex" else ("DEGRADED", "")

    president = ScriptedPresident([deferring_president])
    result = _run(spawn, president)
    assert len(president.calls) == 1
    assert result.president is not None
    assert result.president_block_reason is None


def test_a_dissenting_seat_is_eligible_and_reaches_the_president():
    def spawn(leg: str, artifact: str) -> tuple[str, str]:
        return ("OK", "the lock leaks\nDISAGREE") if leg == "grok" else ("DEGRADED", "")

    president = ScriptedPresident([deferring_president])
    result = _run(spawn, president)
    assert "the lock leaks" in president.calls[0][1]
    assert result.president is not None


def test_uncounted_seats_alone_block_and_their_dissent_is_kept(monkeypatch):
    monkeypatch.setattr(agy_qualification, "counts_toward_landing", lambda leg: False)
    president = ScriptedPresident([])
    result = _run(lambda leg, artifact: ("OK", f"{leg} objects\nDISAGREE"), president)
    assert president.calls == []
    assert result.president_block_reason == BLOCK
    assert all(leg.usable and leg.text.endswith("DISAGREE") for leg in result.legs)
    assert any("codex objects" in finding for finding in result.president_findings)


def test_an_ungrounded_seat_is_not_eligible_but_its_dissent_is_kept():
    seats = DEFAULT_SEATS[:2]
    legs = [
        PanelLegResult(leg=seat.harness, status="OK", text=text, seat_key=seat.seat_key)
        for seat, text in zip(seats, ("a real objection\nDISAGREE", "fine\nAGREE"), strict=True)
    ]
    panel_invoker.attach_seat_preflight_notices(
        legs,
        [
            sp.SeatPreflightNotice(sp.POINTER_BRIEF_UNREADABLE, leg.seat_key, leg.leg, position)
            for position, leg in enumerate(legs)
        ],
    )
    assert panel_invoker._no_eligible_review(legs)
    findings = panel_invoker.president_findings_from_legs(seats, legs)
    result = panel_invoker._no_usable_review_result(legs, findings, None)
    assert result.legs == tuple(legs)
    assert any("a real objection" in finding for finding in result.president_findings)


def test_a_board_without_a_president_tier_is_unchanged():
    result = invoke_sanctioned_board_control(
        Board(name="grounded", purpose="premerge-review",
              seats=(Seat(model="gpt-5.6-sol", effort="max", harness="codex"),)),
        "artifact", spawn=_all_degraded, landing_tier=ReviewLandingTier.TESTS_ONLY,
    )
    assert result.president_block_reason is None
    assert result.president_findings == ()


# --- the early all-Claude tail ----------------------------------------------------------


@pytest.fixture
def early_tail(tmp_path, monkeypatch):
    """An all-Claude board under Claude Code: every seat defers before the seat matrix."""
    harden_require("review-leg-isolation")
    seat = next(seat for seat in DEFAULT_SEATS if seat.harness == "claude")
    board = Board(name="all-claude-president", purpose="premerge-review", seats=(seat,))
    policy = panel_invoker.ReviewLandingPolicy(required_seats=("fable",), requires_president=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ("init", "-q"), ("config", "user.email", "t@example.com"), ("config", "user.name", "Test"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    text = "review bundle body\n"
    (scratch / "bundle.md").write_text(text, encoding="utf-8")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(
        panel_invoker, "_claude_code_support_status", lambda *_a, **_k: (True, "supported")
    )
    brief = panel_invoker._resolve_brief("review", None)

    def dispatch(**extra):
        token = backing_mod.set_review_instruction_digest(brief)
        try:
            authorization = backing_mod.prepare_review_isolation_authorization(
                board, text, mode="review", canonical_repo_authority=repo
            )
            return panel_invoker.invoke_board(
                board, "", spawn=None, artifact_ref=str(scratch / "bundle.md"),
                repo_dir=str(scratch), review_authorization=authorization,
                canonical_repo_authority=repo, landing_tier=ReviewLandingTier.PRODUCTION_CODE,
                review_policy=policy, base_env={"CLAUDECODE": "1"},
                stream_dir=tmp_path / "stream", **extra,
            )
        finally:
            backing_mod.reset_review_instruction_digest(token)

    return SimpleNamespace(
        dispatch=dispatch,
        fill=lambda reply: _bound_fill(panel_invoker.NativeLegFill, board, seat, text, text=reply),
    )


def test_early_tail_with_no_fill_blocks_and_keeps_the_native_request(early_tail):
    result = early_tail.dispatch()
    assert result.president_block_reason == BLOCK
    assert result.needs_native_president is None
    assert [leg.needs_native_agent is not None for leg in result.legs] == [True]


def test_early_tail_with_a_nonconforming_fill_blocks(early_tail):
    result = early_tail.dispatch(native_leg_fills=[early_tail.fill("no verdict was given")])
    assert not any(leg.usable for leg in result.legs)
    assert result.president_block_reason == BLOCK
    assert result.needs_native_president is None


def test_early_tail_with_a_usable_fill_still_asks_the_president(early_tail):
    result = early_tail.dispatch(native_leg_fills=[early_tail.fill("one concern\nAGREE")])
    assert result.president_block_reason is None
    assert result.needs_native_president is not None


# --- native resume ----------------------------------------------------------------------


def test_an_older_pending_request_with_no_eligible_seat_resumes_to_the_block(tmp_path, monkeypatch):
    board = Board(
        name="fable-president", purpose="premerge-review",
        seats=tuple(seat for seat in DEFAULT_SEATS if seat.harness != "codex"),
    )
    policy = panel_invoker.ReviewLandingPolicy(
        required_seats=("fable", "gemini", "grok"), requires_president=True
    )

    def dispatch(**extra):
        return invoke_sanctioned_board_control(
            board, "artifact", spawn=_all_degraded, landing_tier=ReviewLandingTier.PRODUCTION_CODE,
            review_policy=policy, base_env={"CLAUDECODE": "1"}, stream_dir=tmp_path / "s", **extra,
        )

    with monkeypatch.context() as before_the_rule:
        before_the_rule.setattr(panel_invoker, "_no_eligible_review", lambda legs: False)
        pending = dispatch().needs_native_president
    assert pending is not None
    for path in (tmp_path / "s").glob("leg-*.verdict.json"):
        path.unlink()
    resumed = dispatch(native_president_fill={
        "rung": pending["rung"], "brief_digest": pending["brief_digest"],
        "findings_digest": pending["findings_digest"], "text": ruling_text(pending["prompt"]),
    })
    assert resumed.president is None
    assert resumed.president_block_reason == BLOCK
    assert not (tmp_path / "s" / "president.ruling.json").exists()
    assert not (tmp_path / "s" / "president.pending.json").exists()
    files = sorted((tmp_path / "s").glob("leg-*.verdict.json"))
    verdicts = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    assert [(v["seat_key"], v["status"], v["text"]) for v in verdicts] == [
        (leg.seat_key, leg.status, leg.text) for leg in resumed.legs
    ]


class _Spawned(tuple):
    """A spawn result with the coordinator's broker evidence, as a live launch returns it."""

    harden_isolation_evidence: dict[str, object]


def _heartbeat_gemini(text: str, admission_class: str | None) -> _Spawned:
    spawned = _Spawned(("OK", text))
    spawned.harden_isolation_evidence = {
        "provider_isolation_profile": gemini_heartbeat.PROFILE_ID,
        "provider_image_sha256": "d" * 64,
        "provider_model": "evidence that stays with the run",
    }
    if admission_class is not None:
        spawned.harden_isolation_evidence["provider_admission_class"] = admission_class
    return spawned


AGREES = ("OK", "one concern\nAGREE")
FAILS = ("DEGRADED", "")
DEFERS = ("UNAVAILABLE", "under_claude_code")
DISSENT = "the lock leaks\nDISAGREE"


@pytest.fixture
def native(tmp_path, monkeypatch):
    """A board whose president defers to a native fill, and its persisted request."""
    board = Board(
        name="fable-president", purpose="premerge-review",
        seats=tuple(seat for seat in DEFAULT_SEATS if seat.harness != "codex"),
    )
    policy = panel_invoker.ReviewLandingPolicy(
        required_seats=("fable", "gemini", "grok"), requires_president=True
    )
    stream = tmp_path / "s"
    path = stream / "president.pending.json"
    launched: list[str] = []

    def dispatch(replies, **extra):
        def spawn(leg, artifact):
            launched.append(leg)
            return replies[leg]

        return invoke_sanctioned_board_control(
            board, "artifact", spawn=spawn, landing_tier=ReviewLandingTier.PRODUCTION_CODE,
            review_policy=policy, base_env={"CLAUDECODE": "1"}, stream_dir=stream, **extra,
        )

    def defer(*, gemini, claude=AGREES, grok=AGREES, before_the_rule=False):
        with monkeypatch.context() as patched:
            if before_the_rule:
                patched.setattr(panel_invoker, "_no_eligible_review", lambda legs: False)
            deferred = dispatch({"gemini": gemini, "claude": claude, "grok": grok})
        assert deferred.needs_native_president is not None
        launched.clear()
        return deferred

    def rewrite(change):
        """Edit the persisted seat verdicts and make the record consistent again."""
        pending = json.loads(path.read_text(encoding="utf-8"))
        change({leg["leg"]: leg for leg in pending["legs"]})
        pending["legs_digest"] = panel_invoker._president_legs_digest(pending["legs"])
        path.write_text(json.dumps(pending), encoding="utf-8")

    def resume():
        pending = json.loads(path.read_text(encoding="utf-8"))
        resumed = dispatch({}, native_president_fill={
            "rung": pending["rung"], "brief_digest": pending["brief_digest"],
            "findings_digest": pending["findings_digest"], "text": ruling_text(pending["prompt"]),
        })
        assert launched == []
        return resumed

    def refused():
        before = path.read_bytes()
        with pytest.raises(panel_invoker.PresidentPolicyError) as excinfo:
            resume()
        assert excinfo.value.code == "president_fill_digest_mismatch"
        assert path.read_bytes() == before
        assert not (stream / "president.ruling.json").exists()
        return str(excinfo.value)

    return SimpleNamespace(
        board=board, path=path, defer=defer, rewrite=rewrite, resume=resume, refused=refused,
    )


def _drop_seat_state(legs):
    """The record as a runtime that did not keep seat state wrote it."""
    for leg in legs.values():
        del leg["seat_state"]


def _by_leg(result):
    return {leg.leg: leg for leg in result.legs}


@pytest.mark.parametrize("admission_class", [None, "qualification_candidate"])
def test_a_sole_uncounted_dissent_resumes_to_the_block(native, admission_class):
    native.defer(gemini=_heartbeat_gemini(DISSENT, admission_class), claude=FAILS, grok=FAILS,
                 before_the_rule=True)
    resumed = native.resume()
    assert resumed.president is None and resumed.president_block_reason == BLOCK
    assert _by_leg(resumed)["gemini"].text == DISSENT
    assert any("the lock leaks" in finding for finding in resumed.president_findings)


def test_legacy_profile_only_dissent_on_a_renamed_route_is_refused(native):
    deferred = native.defer(gemini=FAILS, claude=FAILS, grok=_heartbeat_gemini(DISSENT, None),
                            before_the_rule=True)
    assert not agy_qualification.counts_toward_landing(_by_leg(deferred)["grok"])

    def legacy_alias(legs):
        _drop_seat_state(legs)
        legs["grok"]["leg"] = "antigravity"

    native.rewrite(legacy_alias)
    assert "run the board again" in native.refused()


def test_legacy_custom_harness_cannot_establish_admission_from_its_name():
    seat = Seat(model="custom", effort="high", harness="antigravity")
    leg = PanelLegResult(leg=seat.harness, status="OK", text=DISSENT, seat_key=seat.seat_key)
    assert panel_invoker._legacy_seat_may_be_uncounted(seat, leg)


def test_an_older_record_of_a_sole_dissent_is_refused(native):
    native.defer(gemini=_heartbeat_gemini(DISSENT, None), claude=FAILS, grok=FAILS,
                 before_the_rule=True)
    native.rewrite(_drop_seat_state)
    assert "run the board again" in native.refused()


@pytest.mark.parametrize(("admission_class", "counts"), [
    ("release_qualified", True), ("qualification_candidate", False), (None, False),
])
def test_a_resumed_dissent_counts_only_if_it_did_before(native, admission_class, counts):
    native.defer(gemini=_heartbeat_gemini(DISSENT, admission_class))
    # only what decides the vote is copied out of the run's evidence
    assert "evidence that stays with the run" not in native.path.read_text(encoding="utf-8")
    resumed = native.resume()
    assert resumed.president is not None
    legs = _by_leg(resumed)
    assert legs["gemini"].text == DISSENT
    assert agy_qualification.counts_toward_landing(legs["gemini"]) is counts
    assert agy_qualification.counts_toward_landing(legs["grok"]) is True


@pytest.mark.parametrize("gemini", [
    ("OK", DISSENT),
    ("OK", "not counted (admission missing)\nAGREE"),
])
def test_an_older_record_that_cannot_show_its_gemini_vote_is_refused(native, gemini):
    native.defer(gemini=gemini)
    native.rewrite(_drop_seat_state)
    native.refused()


@pytest.mark.parametrize("gemini", [AGREES, FAILS])
def test_an_older_record_with_no_open_question_still_resumes(native, gemini):
    deferred = native.defer(gemini=gemini, grok=("OK", DISSENT))
    native.rewrite(_drop_seat_state)
    resumed = native.resume()
    assert resumed.president is not None
    assert resumed.president_findings == deferred.president_findings


@pytest.mark.parametrize("older", [False, True])
def test_a_resumed_board_can_still_have_its_deferred_seat_filled(native, older):
    deferred = native.defer(gemini=AGREES, claude=DEFERS)
    if older:
        native.rewrite(_drop_seat_state)
    resumed = native.resume()
    assert resumed.president is not None
    request, = resumed.native_fill_requests
    assert request.to_dict() == _by_leg(deferred)["claude"].needs_native_agent.to_dict()
    assert request.instructions and request.verdict_contract
    seat = next(seat for seat in native.board.seats if seat.harness == "claude")
    fill = _bound_fill(panel_invoker.NativeLegFill, native.board, seat, "artifact", text=DISSENT)
    filled = panel_invoker.apply_native_leg_fills(resumed.legs, [fill])
    assert [leg.usable for leg in filled if leg.leg == "claude"] == [True]


def test_the_block_after_a_resume_keeps_the_deferred_seats_request(native):
    native.defer(gemini=_heartbeat_gemini(DISSENT, None), claude=DEFERS, grok=FAILS,
                 before_the_rule=True)
    resumed = native.resume()
    assert resumed.president_block_reason == BLOCK
    request, = resumed.native_fill_requests
    assert request.seat_key == _by_leg(resumed)["claude"].seat_key


def test_an_edited_admission_breaks_the_seat_digest(native):
    native.defer(gemini=_heartbeat_gemini(DISSENT, None))
    pending = json.loads(native.path.read_text(encoding="utf-8"))
    gemini, = (leg for leg in pending["legs"] if leg["leg"] == "gemini")
    gemini["seat_state"]["admission"]["provider_admission_class"] = "release_qualified"
    native.path.write_text(json.dumps(pending), encoding="utf-8")
    assert "do not match their digest" in native.refused()


@pytest.mark.parametrize("change", [
    lambda legs: legs["gemini"].pop("seat_state"),
    lambda legs: legs["gemini"].update(seat_state=None),
    lambda legs: legs["gemini"]["seat_state"].pop("admission"),
    lambda legs: legs["gemini"]["seat_state"]["admission"].update(provider_model="other"),
    lambda legs: legs["gemini"]["seat_state"].update(monitoring={"effective_policy": "none"}),
    lambda legs: legs["grok"]["seat_state"].update(admission={}),
    lambda legs: legs["claude"]["seat_state"]["native_request"].update(model="another-model"),
    lambda legs: legs["claude"]["seat_state"]["native_request"].update(reason="other"),
    lambda legs: legs["grok"]["seat_state"].update(
        native_request=legs["claude"]["seat_state"]["native_request"]),
])
def test_a_malformed_seat_state_is_refused(native, change):
    native.defer(gemini=_heartbeat_gemini(DISSENT, None), claude=DEFERS)
    native.rewrite(change)
    native.refused()


# --- callers ----------------------------------------------------------------------------


def test_runner_refuses_the_landing_and_records_the_reason(tmp_path, monkeypatch):
    repo, run_dir, bundle = _runner_fixture(tmp_path)

    def blocked(*_a, **_k):
        return SimpleNamespace(
            legs=tuple(
                SimpleNamespace(leg=seat.harness, seat_key=seat.seat_key, status="TIMEOUT",
                                usable=False, text="", detail=None)
                for seat in CODE_REVIEW_BOARD.seats
            ),
            president=None, president_findings=("F001: [x] unusable (TIMEOUT)",),
            president_block_reason=BLOCK,
        )

    monkeypatch.setattr(panel_invoker, "invoke_board", blocked)
    with pytest.raises(legible_evidence.LegibleProcessBootstrapError, match=BLOCK):
        runner._run_legible_panel(repo, run_dir, "1" * 40, bundle)
    assert not (run_dir / "implementation-panel.json").exists()
    record = json.loads((run_dir / "implementation-panel-president.json").read_text(encoding="utf-8"))
    assert record["refusal"] == BLOCK
    assert record["model"] is None and record["rulings"] == []
    assert record["findings"] == ["F001: [x] unusable (TIMEOUT)"]


def _cli_run(tmp_path, monkeypatch, capsys, result):
    _stub_mint(monkeypatch, tmp_path)
    monkeypatch.setattr(panel_invoker, "invoke_board", lambda *a, **k: result)
    code = cli.main([
        "advisor-board", str(_artifact(tmp_path)), "--landing-tier", "production_code",
        "--native-fill-dir", str(tmp_path), "--json",
    ])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def test_cli_reports_the_block_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    # Usable text from every seat meets the seat floor, so only the block makes this fail.
    legs = tuple(
        PanelLegResult(leg=seat.harness, status="OK", text="objects\nDISAGREE", seat_key=seat.seat_key)
        for seat in DEFAULT_SEATS
    )
    result = panel_invoker._no_usable_review_result(legs, (), None)
    code, payload, err = _cli_run(tmp_path, monkeypatch, capsys, result)
    assert code == 1
    assert payload["usable"] is False
    assert payload["president_block_reason"] == BLOCK
    assert BLOCK in err


def test_cli_payload_omits_the_field_when_nothing_is_blocked(tmp_path, monkeypatch, capsys):
    legs = tuple(
        PanelLegResult(leg=seat.harness, status="OK", text="fine\nAGREE", seat_key=seat.seat_key)
        for seat in DEFAULT_SEATS
    )
    _code, payload, _err = _cli_run(tmp_path, monkeypatch, capsys, PanelResult(legs=legs))
    assert "president_block_reason" not in payload
