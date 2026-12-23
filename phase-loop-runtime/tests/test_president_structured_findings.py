"""President findings: joined headings and the optional typed ``FINDINGS:`` block."""
from __future__ import annotations

import json

import pytest

from harden_tdd_guard import invoke_sanctioned_board_control
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_SEATS
from phase_loop_runtime.advisor_board.schema import Board
from phase_loop_runtime.panel_invoker import PanelLegResult, PresidentPolicyError, ReviewLandingTier
from phase_loop_runtime.panel_reply import extract_findings_block
from president_fakes import ruling_text

ITEM = {"severity": "non_blocking", "title": "Slow scan", "body": "It reads every file.",
        "location": "src/a.py:12"}


def _reply(value: object, *, fence: bool = True, verdict: str = "AGREE") -> str:
    payload = value if isinstance(value, str) else json.dumps(value, indent=2)
    block = f"```json\n{payload}\n```" if fence else payload
    return f"FINDINGS:\n{block}\n{verdict}"


# --- typed block ------------------------------------------------------------------------


@pytest.mark.parametrize("fence", [True, False])
def test_typed_block_keeps_every_field(fence):
    other = {"severity": "non_blocking", "title": "Naming", "body": "line one\n\nline two\u2028end"}
    items = pi._president_finding_items(_reply([ITEM, other], fence=fence))
    assert [json.loads(item) for item in items] == [ITEM, {**other, "location": None}]
    assert all(len(item.splitlines()) == 1 for item in items)


def test_typed_block_accepts_an_inline_empty_array_and_surrounding_blank_lines():
    assert extract_findings_block("\n\nFINDINGS: []\n\nAGREE\n\n") == ()
    assert pi._president_finding_items("FINDINGS: []\nAGREE") == ["usable seat reported no findings"]


@pytest.mark.parametrize("difference", [{"location": "src/A.py:12"}, {"body": "It reads  every file."}])
def test_typed_findings_merge_only_on_exact_field_equality(difference):
    seats = DEFAULT_SEATS[:2]
    other = {**ITEM, **difference}
    legs = [
        PanelLegResult(leg=seat.harness, status="OK", text=_reply(items), seat_key=seat.seat_key)
        for seat, items in zip(seats, ([ITEM], [dict(reversed(list(ITEM.items()))), other]), strict=True)
    ]
    first, second = pi.president_findings_from_legs(seats, legs)
    assert first.startswith(f"F001: [{seats[0].seat_key},{seats[1].seat_key}] ")
    assert second.startswith(f"F002: [{seats[1].seat_key}] ")
    assert json.loads(first.split("] ", 1)[1]) == ITEM
    assert json.loads(second.split("] ", 1)[1]) == other


def test_empty_blocks_from_two_seats_share_one_finding():
    seats = DEFAULT_SEATS[:2]
    legs = [PanelLegResult(leg=seat.harness, status="OK", text="FINDINGS: []\nAGREE",
                           seat_key=seat.seat_key) for seat in seats]
    assert pi.president_findings_from_legs(seats, legs) == (
        f"F001: [{seats[0].seat_key},{seats[1].seat_key}] usable seat reported no findings",
    )


@pytest.mark.parametrize(
    "text",
    [
        "The lock is never released.\n\n" + _reply([]),
        _reply([]).replace("\nAGREE", "\n\nOne more reservation.\nAGREE"),
        _reply([ITEM], verdict="PARTIALLY AGREE"),
        _reply([ITEM], verdict="DISAGREE"),
        _reply([ITEM], verdict="AGREE — but fix the lock"),
        _reply([ITEM], verdict="**AGREE**"),
        _reply([ITEM]).removesuffix("\nAGREE"),
        _reply([{**ITEM, "severity": "blocking"}]),
        _reply([{**ITEM, "severity": "minor"}]),
        _reply([{**ITEM, "extra": 1}]),
        _reply([{**ITEM, "title": " "}]),
        _reply([ITEM, "loose text"]),
        _reply({"findings": [ITEM]}),
        _reply('[{"severity": "non_blocking", "title": "a", "title": "b", "body": "c"}]'),
        _reply('[{"severity": "non_blocking", "title": "a", "body": '),
        _reply("[NaN]"),
        _reply("[1e999]"),
        _reply("[" * 200 + "]" * 200),
        _reply([ITEM] * 201),
        _reply([]) + "\n" + _reply([]),
        _reply([ITEM]).replace("```json", "```"),
        "findings: []\nAGREE",
        "FINDINGS: []\nFINDING F1 [T-1]\nAGREE",
        "FINDINGS: []\n```falsifier\nx\n```\nAGREE",
        "",
    ],
)
def test_anything_else_is_read_as_prose_in_full(text):
    assert extract_findings_block(text) is None
    assert pi._president_finding_items(text) == pi._president_finding_paragraphs(text)


def test_oversized_block_is_read_as_prose():
    assert extract_findings_block("FINDINGS: []" + " " * 1_000_001 + "\nAGREE") is None


def test_a_prose_blocker_beside_an_empty_block_survives():
    items = pi._president_finding_items("The lock is never released.\n\nFINDINGS: []\n\nAGREE")
    assert items[0] == "The lock is never released."


def test_the_default_review_brief_does_not_ask_for_the_block():
    assert "FINDINGS:" not in pi._mode_instructions("review")


# --- headings ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("### Lock\n\nIt leaks.\n\nAGREE", ["### Lock It leaks."]),
        ("# Review\n\n## Lock\n\nIt leaks.\n\nNext.\n\nAGREE", ["# Review ## Lock It leaks.", "Next."]),
        ("Lock\n====\n\nIt leaks.\n\nAGREE", ["Lock ==== It leaks."]),
        ("Two line\ntitle\n---\n\nIt leaks.\n\nAGREE", ["Two line title --- It leaks."]),
        ("Body.\n\n### Open questions\n\nAGREE", ["Body.", "### Open questions"]),
        ("### Lock\nIt leaks.\n\nNext.\n\nAGREE", ["### Lock It leaks.", "Next."]),
        ("**Lock**\n\nIt leaks.\n\nAGREE", ["**Lock**", "It leaks."]),
        ("```sh\n# setup\n\nrun\n```\n\nAGREE", ["```sh # setup", "run ```"]),
        ("### Lock\n\n```sh\nrun\n```\n\nAGREE", ["### Lock ```sh run ```"]),
    ],
)
def test_a_heading_joins_the_block_it_introduces(text, expected):
    assert pi._president_finding_paragraphs(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A block that quotes a vote stays apart, so it can never be hidden behind a heading.
        ("### Example of an invalid verdict\n\n[guide]: /docs\n**AGREE**\n",
         ["### Example of an invalid verdict", "[guide]: /docs **AGREE**"]),
        ("Finding A.\n\n## Terminal Verdict\n\n_AGREE_\n",
         ["Finding A.", "## Terminal Verdict", "_AGREE_"]),
    ],
)
def test_a_verdict_example_is_never_joined(text, expected):
    assert pi._president_finding_paragraphs(text) == expected


# --- in-flight native requests ----------------------------------------------------------

HEADED = "### Lock\n\nIt leaks.\n\nAGREE"


def _native_board(tmp_path, reply):
    board = Board(
        name="fable-president", purpose="premerge-review",
        seats=tuple(seat for seat in DEFAULT_SEATS if seat.harness != "codex"),
    )
    policy = pi.ReviewLandingPolicy(
        required_seats=("fable", "gemini", "grok"), requires_president=True
    )

    def dispatch(**extra):
        return invoke_sanctioned_board_control(
            board, "artifact", spawn=lambda leg, artifact: ("OK", reply),
            landing_tier=ReviewLandingTier.PRODUCTION_CODE, review_policy=policy,
            base_env={"CLAUDECODE": "1"}, stream_dir=tmp_path / "stream", **extra,
        )

    return dispatch


def _fill(pending):
    return {"rung": pending["rung"], "brief_digest": pending["brief_digest"],
            "findings_digest": pending["findings_digest"], "text": ruling_text(pending["prompt"])}


@pytest.mark.parametrize("reply", [HEADED, "FINDINGS: []\nAGREE"])
def test_a_request_persisted_by_the_previous_extractor_resumes(tmp_path, monkeypatch, reply):
    dispatch = _native_board(tmp_path, reply)
    with monkeypatch.context() as before:
        before.setattr(pi, "_president_finding_items", pi._unmerged_president_finding_paragraphs)
        deferred = dispatch()
    resumed = dispatch(native_president_fill=_fill(deferred.needs_native_president))
    assert resumed.president is not None
    assert resumed.president_findings == deferred.president_findings


def test_a_request_whose_findings_match_no_extractor_is_refused(tmp_path, monkeypatch):
    dispatch = _native_board(tmp_path, HEADED)
    with monkeypatch.context() as altered:
        altered.setattr(pi, "_president_finding_items", lambda text: ["something else"])
        deferred = dispatch()
    with pytest.raises(PresidentPolicyError) as excinfo:
        dispatch(native_president_fill=_fill(deferred.needs_native_president))
    assert excinfo.value.code == "president_fill_digest_mismatch"
    assert not (tmp_path / "stream" / "president.ruling.json").exists()
