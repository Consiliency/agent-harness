"""Local repair of president ruling format slips that cannot change a ruling."""
from __future__ import annotations

import pytest

from harden_tdd_guard import invoke_sanctioned_board_control
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_SEATS
from phase_loop_runtime.advisor_board.schema import Board
from phase_loop_runtime.panel_invoker import PresidentPolicyError, ReviewLandingTier
from president_fakes import ScriptedPresident

FINDINGS = ("F001: [a] the lock leaks", "F002: [b] a name is unclear")
ONE = "FINDING F001: BLOCKING — the lock leaks"
TWO = "FINDING F002: DEFERRED — rename later"
END = "FORCING DECISION: REJECT"
CLEAN = f"{ONE}\n{TWO}\n{END}"


def _accept(text: object):
    return pi._accept_president_grammar(text, FINDINGS)


@pytest.mark.parametrize("dash", ["—", "–"])
def test_finding_no_blocking_defects_is_ordinary_prose(dash):
    prose = "Finding no blocking defects, I defer the rest."
    ruling = f"FINDING F001: DEFERRED {dash} later\n{TWO}\nFORCING DECISION: LAND"
    assert _accept(f"{prose}\n{ruling}").text == f"{prose}\n{ruling.replace('–', '—')}"


@pytest.mark.parametrize("first", [True, False])
def test_tab_separated_conflicting_rulings_are_refused(first):
    conflict = "FINDING\tF002: BLOCKING — it breaks callers"
    pair = (conflict, TWO) if first else (TWO, conflict)
    outcome = _accept("\n".join([ONE, *pair, END]))
    assert outcome.text is None
    assert outcome.diagnostic.duplicate_ids == ("F002",)


def test_a_clean_ruling_is_returned_byte_for_byte():
    text = f"Some reasoning.\n\n{CLEAN}\n"
    outcome = _accept(text)
    assert outcome.text == text and outcome.repairs == ()


@pytest.mark.parametrize(
    "line",
    [
        "**FINDING F001: BLOCKING — the lock leaks**",
        "__FINDING F001: BLOCKING — the lock leaks__",
        "**FINDING F001:** BLOCKING — the lock leaks",
        "**FINDING F001: BLOCKING** — the lock leaks",
        "**FINDING F001: BLOCKING —** the lock leaks",
        "FINDING **F001**: BLOCKING — the lock leaks",
        "FINDING F001: **BLOCKING** — the lock leaks",
        "**FINDING** F001: __BLOCKING__ – the lock leaks",
        "FINDING F001: BLOCKING – the lock leaks",
        "FINDING F001: BLOCKING − the lock leaks",
        "FINDING F001: BLOCKING -- the lock leaks",
    ],
)
def test_emphasis_and_dash_slips_are_repaired(line):
    outcome = _accept(f"{line}\n{TWO}\n{END}")
    assert outcome.text == CLEAN
    assert outcome.repairs and set(outcome.repairs) <= {"emphasis", "dash"}


@pytest.mark.parametrize(
    "line",
    ["**FORCING DECISION: REJECT**", "**FORCING DECISION:** REJECT", "**FORCING DECISION**: REJECT"],
)
def test_a_formatted_decision_line_is_repaired(line):
    assert _accept(f"{ONE}\n{TWO}\n{line}").text == CLEAN


def test_emphasis_is_repaired_in_place_between_prose():
    text = f"Why:\n\n**{ONE}**\nIt is reachable.\n\n{TWO}\n{END}"
    assert _accept(text).text == f"Why:\n\n{ONE}\nIt is reachable.\n\n{TWO}\n{END}"


@pytest.mark.parametrize(
    ("text", "repairs"),
    [
        (f"{TWO}\n{ONE}\n{END}", ("order",)),
        (f"{END}\n{ONE}\n{TWO}", ("order",)),
        (f"{ONE}\n{ONE}\n{TWO}\n{END}", ("duplicate",)),
        (f"{CLEAN}\n{END}", ("duplicate",)),
        (f"{TWO}\n**{ONE}**\n{END}", ("emphasis", "order")),
    ],
)
def test_order_and_exact_duplicates_are_repaired(text, repairs):
    outcome = _accept(f"Reasoning first.\n\n{text}")
    assert outcome.text == f"Reasoning first.\n\n{CLEAN}"
    assert outcome.repairs == repairs


@pytest.mark.parametrize(
    "text",
    [
        f"{ONE}\n{END}",  # missing finding
        f"{ONE}\n{TWO}",  # missing decision
        f"{CLEAN}\nFORCING DECISION: LAND",  # two decisions
        f"{ONE}\n{ONE.replace('BLOCKING', 'DEFERRED')}\n{TWO}\n{END}",  # two dispositions
        f"{ONE}\n{ONE} badly\n{TWO}\n{END}",  # two reasons
        f"{ONE}\n{TWO}\nFINDING F003: DEFERRED — extra\n{END}",  # unknown finding
        f"finding F001: blocking — the lock leaks\n{TWO}\n{END}",  # letter case
        f"Finding F001: BLOCKING — the lock leaks\n{TWO}\n{END}",
        f"FINDING F001 BLOCKING the lock leaks\n{TWO}\n{END}",  # no separators
        f"FINDING F001: BLOCKING —\n{TWO}\n{END}",  # no reason
        f"1. {ONE}\n{TWO}\n{END}",  # list markup
        f"**FINDING F001: BLOCKING — the lock leaks\n{TWO}\n{END}",  # unclosed emphasis
        f"{ONE}\n{TWO}\nFORCING DECISION:",  # empty decision
        f"{TWO}\nOn reflection:\n{ONE}\n{END}",  # reordering would cross prose
        f"{CLEAN}\nHowever, land it anyway.",  # prose after the decision
        "I think it is fine",
        "",
    ],
)
def test_everything_else_is_refused_with_the_original_diagnostic(text):
    outcome = _accept(text)
    assert outcome.text is None
    assert outcome.diagnostic == pi._diagnose_president_grammar(text, FINDINGS)


def test_a_non_string_reply_keeps_its_reason():
    outcome = _accept(None)
    assert outcome.text is None
    assert outcome.diagnostic.reasons == ("non_string_response",)


@pytest.mark.parametrize(
    "extra",
    [
        "**FINDING F002: BLOCKING — it breaks callers**",
        "**FINDING F002: DEFERRED — a different reason**",
        "**FINDING F002: Blocking — it breaks callers**",
        "Finding F002 blocking — it breaks callers",
        "Finding API: Blocking — it breaks callers",
        "Finding API BLOCKING — it breaks callers",
        "- FINDING F002: DEFERRED — another reason",
        "- FINDING F002: BLOCKING — it breaks callers",
        "**FINDING F009: BLOCKING — not in the list**",
        "**FORCING DECISION: LAND**",
        "> FORCING DECISION: LAND",
    ],
)
def test_a_formatted_line_that_contradicts_a_clean_ruling_is_refused(extra):
    text = f"{extra}\n\n{CLEAN}"
    assert pi._diagnose_president_grammar(text, FINDINGS).valid
    outcome = _accept(text)
    assert outcome.text is None
    assert outcome.diagnostic.valid is False
    assert outcome.diagnostic.reasons == ("conflicting_ruling_lines",)
    assert "contradicts" in outcome.diagnostic.render_reask_suffix()


@pytest.mark.parametrize("extra", [f"**{TWO}**", f"**{END}**", "## FORCING DECISION:"])
def test_a_formatted_repeat_of_a_clean_ruling_is_accepted_unchanged(extra):
    text = f"{extra}\n\n{CLEAN}"
    assert _accept(text).text == text


# --- the ladder -------------------------------------------------------------------------


def _invoke(*replies, status="ok"):
    president = ScriptedPresident([{"status": status, "text": text} for text in replies])
    ruling = pi.invoke_president(findings=FINDINGS, invoke=president, max_substantive_rounds=1)
    return ruling, president


def test_a_repair_spends_no_reask_and_a_bold_blocking_ruling_still_blocks():
    ruling, president = _invoke(f"**{ONE}**\n{TWO}\n{END}")
    assert len(president.calls) == 1
    assert ruling.format_reasks == 0
    assert ruling.text == CLEAN
    assert pi.president_blocks_landing(ruling)


def test_the_reasked_reply_is_repaired_too():
    ruling, president = _invoke("no grammar", f"{TWO}\n{ONE}\n{END}")
    assert len(president.calls) == 2
    assert ruling.format_reasks == 1 and ruling.text == CLEAN


def test_a_contradiction_uses_the_reask_then_fails_closed():
    conflicted = f"**FINDING F002: BLOCKING — it breaks callers**\n{CLEAN}"
    with pytest.raises(PresidentPolicyError) as excinfo:
        _invoke(conflicted, conflicted)
    assert excinfo.value.code == "president_ruling_format_missing"


@pytest.mark.parametrize("dash", ["—", "–"])
def test_a_mixed_case_blocker_prevents_landing_even_with_dash_repair(dash):
    text = (
        "**FINDING F001: Blocking — unsafe**\n"
        f"FINDING F001: DEFERRED {dash} revisit later\n{TWO}\nFORCING DECISION: LAND"
    )
    assert _accept(text).text is None
    with pytest.raises(PresidentPolicyError) as excinfo:
        _invoke(text, text)
    assert excinfo.value.code == "president_ruling_format_missing"


def test_a_degraded_president_cannot_defer_validation_through_formatting():
    text = f"{ONE}\n**FINDING F002: DEFERRED** — needs validation I cannot run\n{END}"
    with pytest.raises(PresidentPolicyError) as excinfo:
        _invoke(text, status="degraded")
    assert excinfo.value.code == "degraded_president_validation_deferred"


def test_a_native_fill_is_repaired_and_the_repaired_text_is_kept(tmp_path):
    board = Board(
        name="fable-president", purpose="premerge-review",
        seats=tuple(seat for seat in DEFAULT_SEATS if seat.harness != "codex"),
    )
    policy = pi.ReviewLandingPolicy(
        required_seats=("fable", "gemini", "grok"), requires_president=True
    )

    def dispatch(**extra):
        return invoke_sanctioned_board_control(
            board, "artifact", spawn=lambda leg, artifact: ("OK", f"{leg} concern\nAGREE"),
            landing_tier=ReviewLandingTier.PRODUCTION_CODE, review_policy=policy,
            base_env={"CLAUDECODE": "1"}, stream_dir=tmp_path / "stream", **extra,
        )

    deferred = dispatch()
    pending = deferred.needs_native_president
    ids = [finding.split(":", 1)[0] for finding in deferred.president_findings]
    resumed = dispatch(native_president_fill={
        "rung": pending["rung"], "brief_digest": pending["brief_digest"],
        "findings_digest": pending["findings_digest"],
        "text": "\n".join([*(f"**FINDING {i}: DEFERRED — ruled**" for i in ids),
                           "**FORCING DECISION: LAND**"]),
    })
    assert resumed.president is not None
    assert resumed.president.text == "\n".join(
        [*(f"FINDING {i}: DEFERRED — ruled" for i in ids), "FORCING DECISION: LAND"]
    )
    assert (tmp_path / "stream" / "president.ruling.json").is_file()
