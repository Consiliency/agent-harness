"""Bound, recorded governed review rounds, end to end over real git repositories.

The seats, the composer and the isolation mint are synthetic (``governed_round_fixtures``).
Every provider entry point raises, so a hold that should launch nothing proves it.
"""
from __future__ import annotations

import json
import os
import shlex
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from governed_round_fixtures import AGREE, ALL_VENDORS, board_of, git, isolation_mint, leg

from phase_loop_runtime import fab_producer, runner, seat_jail
from phase_loop_runtime import governed_review as gr
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import review_rounds as rr
from phase_loop_runtime import train_runner as tr
from phase_loop_runtime.advisor_board import backing, config
from phase_loop_runtime.governed_bundle import committed_range_diff, staged_index_diff
from phase_loop_runtime.governed_premerge import DEFAULT_MAX_REVIEW_ROUNDS
from phase_loop_runtime.review_stage import review_tree_manifest_sha256

DISAGREE = "The bound is off by one.\n\nDISAGREE"
PARTIAL = "Mostly right.\n\nPARTIALLY AGREE"
TIMEOUT = object()
MANUAL = frozenset({"manual"})  # an author no review seat belongs to: all four seats stay
SWITCH = {"plans": [{"slug": "v10-GOVLEAN", "lifecycle": [{"transition": "authority_switch"}]}]}


def _never(*_args, **_kwargs):
    raise AssertionError("no provider may be launched")


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    for name in ("invoke_board", "invoke_panel"):
        monkeypatch.setattr(pi, name, _never)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", isolation_mint)
    monkeypatch.setattr(config, "load_president_ladder", lambda *_a, **_k: pi.PRESIDENT_LADDER)
    monkeypatch.setattr(rr, "_PROCESS_ROUNDS", {})


class Seats:
    """A scripted board. ``script[n]`` maps a vendor to its reply in call ``n``; the default
    reply is AGREE and ``TIMEOUT`` is a seat that never answered."""

    def __init__(self, *script, president="No finding blocks.\nFORCING DECISION: land"):
        self.script, self.president = script, president
        self.calls: list[SimpleNamespace] = []

    def __call__(self, board, artifact, **kwargs):
        replies = self.script[len(self.calls)] if len(self.calls) < len(self.script) else {}
        self.calls.append(SimpleNamespace(
            vendors=tuple(seat.harness for seat in board.seats), artifact=artifact, kwargs=kwargs,
        ))
        if callable(replies):
            return replies(board)
        legs = []
        for seat in board.seats:
            reply = replies.get(seat.harness, AGREE)
            legs.append(leg(seat, status="TIMEOUT") if reply is TIMEOUT else leg(seat, reply))
        ruling = None
        if "president_invoke" in kwargs and self.president is not None:
            ruling = pi.PresidentRuling(
                model="fable", text=self.president, substantive_rounds=1, format_reasks=0,
            )
        return pi.PanelResult(legs=tuple(legs), president=ruling)

    @property
    def boards(self):
        return [call.vendors for call in self.calls]


def _init(root: Path, *, switched: bool = False, branch: str = "main") -> Path:
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q", "-b", branch)
    for key, value in (("user.email", "t@example.com"), ("user.name", "T"),
                       ("commit.gpgsign", "false"), ("maintenance.auto", "false")):
        git(root, "config", key, value)
    (root / "src" / "app.py").write_text("VALUE = 0\n")
    (root / "README.md").write_text("fixture\n")
    if switched:
        (root / "plans").mkdir()
        (root / "plans" / "manifest.json").write_text(json.dumps(SWITCH))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root.resolve()


def _switch(repo, content=None):
    """Commit the tier policy switch (or ``content``) to the repository's main branch."""
    (repo / "plans").mkdir()
    (repo / "plans/manifest.json").write_text(json.dumps(SWITCH) if content is None else content)
    git(repo, "add", "plans")
    git(repo, "commit", "-q", "-m", "governance", "--", "plans")


@pytest.fixture
def plan(tmp_path):
    path = tmp_path / "plan.md"
    path.write_text("# plan\n\n- change VALUE\n")
    return path


@pytest.fixture
def repo(tmp_path):
    return _init(tmp_path / "repo")


@pytest.fixture
def switched(tmp_path):
    return _init(tmp_path / "switched", switched=True)


def _stage(repo, plan, text, *, path="src/app.py", **changes) -> rr.CloseoutReview:
    """Stage ``text`` as the next candidate and bind a closeout to it."""
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text if isinstance(text, bytes) else text.encode())
    git(repo, "add", path)
    fields = dict(
        repo=repo, roadmap="specs/roadmap.md", phase="P1", plan=plan,
        base=git(repo, "rev-parse", "HEAD"), tree=git(repo, "write-tree"), paths=(path,),
        diff_text=staged_index_diff(repo, (path,)),
    )
    return rr.CloseoutReview(**{**fields, **changes})


def _run(request, seats=_never, *, authors=MANUAL, vendors=ALL_VENDORS, artifact=None, **kwargs):
    if artifact is None:
        artifact = (Path(request.plan).read_bytes().decode()
                    if isinstance(request, rr.PlanReview) else f"# bundle\n\n{request.diff_text}\n")
    options = dict(
        artifact=artifact, author_vendors=authors, run_mode="governed",
        compose=lambda: board_of(*vendors), invoke=seats,
    )
    return rr.run_review_round(request, **{**options, **kwargs})


def _plan_review(repo, plan, **changes):
    return rr.PlanReview(**{**dict(repo=repo, roadmap="specs/roadmap.md", phase="P1", plan=plan), **changes})


def _records() -> Path:
    return seat_jail.state_home() / "phase-loop" / "governed-rounds"


def _record(repo, stage=rr.STAGE_CLOSEOUT) -> rr._Record:
    return rr._Store((str(repo), "specs/roadmap.md", "P1", stage)).load()


def _save(repo, record, stage=rr.STAGE_CLOSEOUT) -> None:
    rr._Store((str(repo), "specs/roadmap.md", "P1", stage)).save(record)


def _approved(repo):
    return rr.approved_plan_sha256(repo, "specs/roadmap.md", "P1")


def _crashing(*_args, **_kwargs):
    raise RuntimeError("synthetic invoker fault")


def _seat(record, vendor):
    return next(seat for seat in record.seats if seat.seat_key.startswith(f"{vendor}:"))


def _verdicts(record):
    return {vendor: _seat(record, vendor).verdict for vendor in ALL_VENDORS}


# --- candidate manifest ---------------------------------------------------------------


def test_the_object_manifest_equals_the_checkout_manifest(repo):
    (repo / "a").mkdir()
    for name in ("a/b", "a-b", "a.b", "é", "crlf"):
        (repo / name).write_bytes(f"{name}\r\n".encode())
    (repo / "run.sh").write_text("#!/bin/sh\n")
    (repo / "run.sh").chmod(0o755)
    (repo / "empty").write_bytes(b"")
    os.symlink("a/b", repo / "link")
    git(repo, "add", "-A")
    tree = git(repo, "write-tree")
    assert rr.candidate_tree_manifest(repo, tree) == review_tree_manifest_sha256(repo)
    (repo / "run.sh").chmod(0o644)
    assert rr.candidate_tree_manifest(repo, tree) != review_tree_manifest_sha256(repo)


def test_the_object_manifest_sees_what_a_clean_status_hides(repo):
    git(repo, "update-index", "--assume-unchanged", "src/app.py")
    (repo / "src/app.py").write_text("VALUE = 666\n")
    assert git(repo, "status", "--porcelain") == ""
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    assert rr.candidate_tree_manifest(repo, tree) != review_tree_manifest_sha256(repo)


@pytest.mark.parametrize("treeish", ["HEAD", "", "--help", "main"])
def test_the_object_manifest_takes_only_an_object_id(repo, treeish):
    with pytest.raises(ValueError, match="review_tree_unresolved"):
        rr.candidate_tree_manifest(repo, treeish)


# --- modes and authors ----------------------------------------------------------------


def test_autonomous_mode_binds_and_composes_nothing(repo):
    class Unbindable:
        def bind(self, _artifact):
            raise AssertionError("autonomous mode must not bind")

    gate = _run(Unbindable(), artifact="", run_mode="autonomous", compose=_never)
    assert (gate.ran, gate.promoted) == (False, True)


@pytest.mark.parametrize("authors, reason", [
    (frozenset(), "unknown_author"),
    (gr.AuthorVendors(vendors=frozenset({"pi"}), unresolved_lanes=frozenset({"pi"})),
     gr.AUTHOR_PROVIDER_UNKNOWN),
])
def test_an_unproven_author_holds_before_composition(repo, plan, authors, reason):
    gate = _run(_stage(repo, plan, "VALUE = 1\n"), authors=authors, compose=_never)
    assert (gate.promoted, gate.reason) == (False, reason)


def test_too_few_disjoint_seats_hold_at_the_composition_floor(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    gate = _run(request, authors=frozenset({"claude", "codex"}))
    assert not gate.promoted and gate.reason == "below_reviewer_floor"
    assert _record(repo) is None, "a composition hold is not a round"


# --- one approving round ---------------------------------------------------------------


def test_an_unswitched_repository_gets_the_tierless_board(repo, plan):
    seats = Seats()
    request = _stage(repo, plan, "VALUE = 1\n")
    gate = _run(request, seats, authors=frozenset({"claude"}))
    assert gate.promoted and gate.panel is not None
    assert seats.boards == [("grok", "codex", "gemini")], "the author's own seat is dropped"
    for name in ("landing_tier", "review_policy", "president_invoke", "stream_dir"):
        assert name not in seats.calls[0].kwargs
    record = _record(repo)
    assert record.closed and record.approved == request.tree and record.key["base"] == request.base
    assert (_records().stat().st_mode & 0o777) == 0o700
    assert {path.stat().st_mode & 0o777 for path in _records().iterdir()} == {0o600}


def test_a_closed_record_never_answers_for_the_next_review(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    assert _run(request, Seats()).promoted
    seats = Seats({"grok": DISAGREE})
    assert not _run(request, seats).promoted
    assert seats.boards == [ALL_VENDORS]


# --- middle rounds ----------------------------------------------------------------------


def test_a_middle_round_asks_only_the_dissenter_over_its_own_delta(repo, plan):
    first = _stage(repo, plan, "VALUE = 1\n")
    assert not _run(first, Seats({"grok": DISAGREE})).promoted
    second = _stage(repo, plan, "VALUE = 2\n")
    seats = Seats()
    gate = _run(second, seats)
    assert gate.promoted
    assert seats.boards == [("grok",), ALL_VENDORS], "a fresh full board follows the middle round"
    middle, final = (call.artifact for call in seats.calls)
    assert committed_range_diff(repo, first.tree, second.tree) in middle
    assert "> The bound is off by one." in middle and second.diff_text not in middle
    assert first.tree in middle and second.tree in middle
    assert final == f"# bundle\n\n{second.diff_text}\n", "the final board reviews the exact candidate"


def test_a_dissent_that_stands_after_the_middle_round_stops_before_the_final(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    seats = Seats({"grok": DISAGREE})
    gate = _run(_stage(repo, plan, "VALUE = 2\n"), seats)
    assert gate.reason == "governed_dissent_standing" and seats.boards == [("grok",)]


def test_a_middle_agreement_cannot_approve(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    seats = Seats({}, {"codex": DISAGREE})
    gate = _run(_stage(repo, plan, "VALUE = 2\n"), seats)
    assert not gate.promoted and seats.boards == [("grok",), ALL_VENDORS]
    record = _record(repo)
    assert not record.closed and record.approved is None
    assert _verdicts(record) == {**dict.fromkeys(ALL_VENDORS, "AGREE"), "codex": "DISAGREE"}


def test_the_gate_itself_never_promotes_a_middle_round(repo, plan):
    evidence = gr.coerce_author_vendors(MANUAL)
    composition = gr.compose_governed_board(evidence, lambda: board_of(*ALL_VENDORS))
    seen = []
    gate = gr.governed_board_gate(
        artifact="ART", author_vendors=evidence, run_mode="governed", invoke=Seats(),
        canonical_repo_authority=repo, middle_seats=(1, 3), composition=composition,
        on_panel=lambda board, panel, attempts: seen.append((board, panel, attempts)),
    )
    assert (gate.promoted, gate.panel, gate.reason) == (False, None, "governed_middle_round")
    ((board, panel, attempts),) = seen
    assert [seat.harness for seat in board.seats] == ["claude", "gemini"]
    assert len(panel.legs) == 2 and attempts == ()


@pytest.mark.parametrize("positions", [(), (0, 0), (4,), (-1,), (True,)])
def test_a_middle_round_names_real_seats(repo, positions):
    evidence = gr.coerce_author_vendors(MANUAL)
    gate = gr.governed_board_gate(
        artifact="ART", author_vendors=evidence, run_mode="governed", invoke=_never,
        canonical_repo_authority=repo, middle_seats=positions,
        composition=gr.compose_governed_board(evidence, lambda: board_of(*ALL_VENDORS)),
    )
    assert gate.reason == "governed_review_policy_refused"


def test_two_dissenters_each_get_the_delta_from_their_own_candidate(repo, plan):
    first = _stage(repo, plan, "VALUE = 1\n")
    _run(first, Seats({"grok": DISAGREE}))
    second = _stage(repo, plan, "VALUE = 2\n")
    _run(second, Seats({"grok": DISAGREE}))
    record = _record(repo)
    # Grok last dissented on the second candidate; give codex a dissent on the first one.
    codex = _seat(record, "codex")
    codex.verdict, codex.text, codex.candidate = "DISAGREE", "Codex finding.\nDISAGREE", first.tree
    _save(repo, record)
    third = _stage(repo, plan, "VALUE = 3\n")
    seats = Seats()
    assert _run(third, seats).promoted
    assert seats.boards == [("grok",), ("codex",), ALL_VENDORS]
    for call, old, other in zip(seats.calls, (second, first), (first, second)):
        assert committed_range_diff(repo, old.tree, third.tree) in call.artifact
        assert other.tree not in call.artifact
    assert "Codex finding." not in seats.calls[0].artifact
    assert "> Codex finding." in seats.calls[1].artifact


def test_every_group_answers_before_a_standing_dissent_holds(repo, plan):
    first = _stage(repo, plan, "VALUE = 1\n")
    _run(first, Seats({"grok": DISAGREE, "codex": TIMEOUT}))
    seats = Seats({"grok": DISAGREE})
    gate = _run(_stage(repo, plan, "VALUE = 2\n"), seats)
    assert gate.reason == "governed_dissent_standing"
    assert seats.boards == [("grok",), ("codex",)]
    assert "No earlier usable verdict of yours can be compared" in seats.calls[1].artifact


def test_when_every_seat_dissents_every_seat_is_asked_again_and_then_afresh(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats(dict.fromkeys(ALL_VENDORS, DISAGREE)))
    seats = Seats()
    assert _run(_stage(repo, plan, "VALUE = 2\n"), seats).promoted
    assert seats.boards == [ALL_VENDORS, ALL_VENDORS]
    assert "cannot approve anything" in seats.calls[0].artifact
    assert "cannot approve anything" not in seats.calls[1].artifact


BLOCKING_AGREE = "FINDING F1: it breaks\n```falsifier trailing\n```\n\nAGREE"


def test_a_blocking_finding_under_agree_is_not_a_standing_agree(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    assert not _run(request, Seats({"grok": BLOCKING_AGREE})).promoted
    seat = _seat(_record(repo), "grok")
    assert (seat.verdict, seat.blocking, seat.agrees) == ("AGREE", True, False)
    assert _run(request).reason == "governed_dissent_standing"
    seats = Seats()
    _run(_stage(repo, plan, "VALUE = 2\n"), seats)
    assert seats.boards[0] == ("grok",)


def test_a_failed_seat_loses_its_earlier_agreement(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    assert _verdicts(_record(repo))["claude"] == "AGREE"
    seats = Seats({}, {"claude": TIMEOUT, "codex": DISAGREE})
    assert not _run(_stage(repo, plan, "VALUE = 2\n"), seats).promoted
    third = Seats()
    _run(_stage(repo, plan, "VALUE = 3\n"), third)
    asked = {vendor for board in third.boards[:-1] for vendor in board}
    assert asked == {"claude", "codex"}, "the timed-out seat is asked again, never carried"


def test_a_seat_that_never_answered_does_not_block_an_unswitched_final(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE, "gemini": TIMEOUT}))
    seats = Seats({}, {"gemini": TIMEOUT}, {"gemini": TIMEOUT})
    assert _run(_stage(repo, plan, "VALUE = 2\n"), seats).promoted
    assert seats.boards == [("grok",), ("gemini",), ALL_VENDORS]


def test_a_passing_partial_vote_in_the_middle_round_opens_no_dissent(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE, "gemini": TIMEOUT}))
    second = _stage(repo, plan, "VALUE = 2\n")
    gate = _run(second, Seats({"grok": TIMEOUT}, {"gemini": PARTIAL}))
    assert gate.reason == "governed_board_not_unanimous"
    assert "1 seat(s) gave no usable verdict" in gate.findings[0].reason, "only grok was silent"
    seats = Seats({}, {"gemini": PARTIAL})
    assert _run(second, seats).promoted and seats.boards == [("grok",), ALL_VENDORS]


def test_a_dissenter_that_then_times_out_is_not_overruled(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    seats = Seats({"grok": TIMEOUT})
    gate = _run(_stage(repo, plan, "VALUE = 2\n"), seats)
    assert gate.reason == "governed_board_not_unanimous" and seats.boards == [("grok",)]


def _refused(board):
    """What the invoker returns when no valid president ruling exists: every leg replaced."""
    return pi.PanelResult(legs=tuple(
        pi.PanelLegResult(leg=seat.harness, status="DEGRADED", seat_key=seat.seat_key,
                          detail="president_ruling_missing:president_unavailable")
        for seat in board.seats))


@pytest.mark.parametrize("third_text", ["VALUE = 2\n", "VALUE = 3\n"], ids=["unchanged", "changed"])
def test_a_silent_dissenter_is_asked_until_it_resolves_its_dissent(repo, plan, monkeypatch, third_text):
    first = _stage(repo, plan, "VALUE = 1\n")
    _run(first, Seats({"grok": DISAGREE}))
    _run(_stage(repo, plan, "VALUE = 2\n"), Seats({"grok": TIMEOUT}))
    seat = _seat(_record(repo), "grok")
    assert (seat.verdict, seat.agrees) == (None, False), "a lost vote is not an agreement"
    assert (seat.dissent.verdict, seat.dissent.candidate) == ("DISAGREE", first.tree)

    monkeypatch.setattr(rr, "_PROCESS_ROUNDS", {})  # a restarted process
    third = _stage(repo, plan, third_text)
    seats = Seats({"grok": TIMEOUT})
    gate = _run(third, seats)
    assert (gate.promoted, gate.reason) == (False, "governed_board_not_unanimous")
    assert seats.boards == [("grok",)], "a second timeout does not open the final board"
    assert committed_range_diff(repo, first.tree, third.tree) in seats.calls[0].artifact
    assert "> The bound is off by one." in seats.calls[0].artifact

    seats = Seats()
    assert _run(third, seats).promoted
    assert seats.boards == [("grok",), ALL_VENDORS]
    assert committed_range_diff(repo, first.tree, third.tree) in seats.calls[0].artifact
    assert _seat(_record(repo), "grok").dissent is None


def test_a_dissent_survives_a_crash_in_its_middle_round(repo, plan):
    def crashing(*_args, **_kwargs):
        raise RuntimeError("synthetic invoker fault")

    first = _stage(repo, plan, "VALUE = 1\n")
    _run(first, Seats(dict.fromkeys(ALL_VENDORS, DISAGREE)))
    second = _stage(repo, plan, "VALUE = 2\n")
    with pytest.raises(RuntimeError, match="synthetic invoker fault"):
        _run(second, crashing)
    record = _record(repo)
    assert set(_verdicts(record).values()) == {None}
    assert {seat.dissent.candidate for seat in record.seats} == {first.tree}
    seats = Seats({"grok": TIMEOUT})
    assert _run(second, seats).reason == "governed_board_not_unanimous"
    assert seats.boards == [ALL_VENDORS], "an empty vote table is not a clean start"


def test_returning_to_the_dissented_candidate_launches_nothing(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    _run(_stage(repo, plan, "VALUE = 2\n"), Seats({"grok": TIMEOUT}))
    gate = _run(_stage(repo, plan, "VALUE = 1\n"))
    assert gate.reason == "governed_dissent_standing"
    assert any("off by one" in (item.body or "") for item in gate.findings)


def test_a_dissent_follows_its_seat_onto_a_new_key(repo, plan):
    first = _stage(repo, plan, "VALUE = 1\n")
    _run(first, Seats({"grok": DISAGREE}))
    git(repo, "commit", "-q", "--allow-empty", "-m", "moved")
    second = _stage(repo, plan, "VALUE = 2\n")
    seats = Seats({"grok": TIMEOUT})
    gate = _run(second, seats)
    assert (gate.promoted, gate.reason) == (False, "governed_board_not_unanimous")
    assert seats.boards == [ALL_VENDORS] and not _record(repo).closed
    seats = Seats()
    assert _run(second, seats).promoted
    assert seats.boards == [("grok",), ALL_VENDORS]
    assert committed_range_diff(repo, first.tree, second.tree) in seats.calls[0].artifact


def test_a_partial_vote_cannot_resolve_carried_dissent_on_a_tierless_board(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    git(repo, "commit", "-q", "-m", "moved")
    second = _stage(repo, plan, "VALUE = 2\n")
    gate = _run(second, Seats({"grok": PARTIAL}))
    assert (gate.promoted, gate.reason) == (False, "governed_board_not_unanimous")
    record = _record(repo)
    assert not record.closed and _seat(record, "grok").dissent is not None
    assert _run(_stage(repo, plan, "VALUE = 3\n"), Seats()).promoted


def test_a_fresh_partial_vote_keeps_tierless_policy(repo, plan):
    assert _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": PARTIAL})).promoted


def test_a_passing_partial_vote_does_not_hold_the_unchanged_candidate(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    lost = dict.fromkeys(("claude", "codex", "gemini"), TIMEOUT)
    _run(request, Seats({"grok": PARTIAL, **lost}))
    record = _record(repo)
    assert not record.closed and _seat(record, "grok").dissent is None
    seats = Seats({}, {"grok": PARTIAL})
    assert _run(request, seats).promoted
    assert seats.boards == [("claude", "codex", "gemini"), ALL_VENDORS], "grok is asked only on the full board"
    assert _record(repo).closed


def test_a_passing_partial_vote_is_not_asked_again_beside_a_dissent(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"codex": DISAGREE, "grok": PARTIAL}))
    seats = Seats({}, {"grok": PARTIAL})
    assert _run(_stage(repo, plan, "VALUE = 2\n"), seats).promoted
    assert seats.boards == [("codex",), ALL_VENDORS]
    record = _record(repo)
    assert record.closed and _seat(record, "grok").verdict == "PARTIALLY AGREE"


def test_a_partial_vote_after_a_dissent_still_holds(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    second = _stage(repo, plan, "VALUE = 2\n")
    seats = Seats({"grok": PARTIAL})
    assert _run(second, seats).reason == "governed_dissent_standing" and seats.boards == [("grok",)]
    dissent = _seat(_record(repo), "grok").dissent
    assert (dissent.verdict, dissent.candidate) == ("PARTIALLY AGREE", second.tree)
    assert _run(second).reason == "governed_dissent_standing", "unchanged, it launches nothing"


def test_a_partial_vote_under_the_tier_policy_stays_a_dissent(switched, plan):
    request = _stage(switched, plan, "VALUE = 1\n")
    assert not _run(request, Seats({"grok": PARTIAL})).promoted
    assert _run(request).reason == "governed_dissent_standing"
    seats = Seats({"grok": PARTIAL})
    assert _run(_stage(switched, plan, "VALUE = 2\n"), seats).reason == "governed_dissent_standing"
    assert seats.boards == [("grok",)]


def test_a_partial_vote_from_before_the_tier_switch_is_judged_afresh(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    lost = dict.fromkeys(("claude", "codex", "gemini"), TIMEOUT)
    _run(request, Seats({"grok": PARTIAL, **lost}))
    _switch(repo)
    seats = Seats({"grok": PARTIAL})
    gate = _run(_stage(repo, plan, "VALUE = 1\n"), seats)
    assert (gate.reason, seats.boards) == ("governed_board_not_unanimous", [ALL_VENDORS])
    assert _seat(_record(repo), "grok").dissent is not None


def test_the_same_candidate_under_a_new_key_is_asked_with_the_earlier_findings(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    moved = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "moved")
    git(repo, "update-ref", "HEAD", moved)
    request = _stage(repo, plan, "VALUE = 1\n")
    assert _run(request, Seats({"grok": TIMEOUT})).reason == "governed_board_not_unanimous"
    seats = Seats()
    assert _run(request, seats).promoted
    assert seats.boards == [("grok",), ALL_VENDORS]
    middle = seats.calls[0].artifact
    assert "No complete delta" in middle and request.diff_text in middle
    assert "> The bound is off by one." in middle


def test_a_dissenter_missing_from_the_board_is_not_overruled(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    request = _stage(repo, plan, "VALUE = 2\n")
    gate = _run(request, vendors=("claude", "codex", "gemini"))
    assert gate.reason == "governed_dissent_standing"
    seats = Seats()
    assert _run(request, seats).promoted
    assert seats.boards == [("grok",), ALL_VENDORS], "the refused board changed no record"


def test_the_missing_seat_hold_names_the_record_an_operator_may_delete(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    request = _stage(repo, plan, "VALUE = 2\n")
    left = ("claude", "codex", "gemini")
    gate = _run(request, vendors=left)
    (path,) = _records().glob("*.json")
    text = " ".join(item.reason for item in gate.findings)
    assert gate.reason == "governed_dissent_standing"
    assert f"may delete {path};" in text and "A new run cannot clear this" in text
    path.unlink()
    seats = Seats()
    assert _run(request, seats, vendors=left).promoted and seats.boards == [left]


def test_an_author_cannot_resolve_its_own_earlier_dissent(repo, plan):
    first = _stage(repo, plan, "VALUE = 1\n")
    _run(first, Seats({"grok": DISAGREE}))
    request = _stage(repo, plan, "VALUE = 2\n")
    gate = _run(request, authors=frozenset({"grok"}))
    assert not gate.promoted and gate.reason == "governed_dissent_standing"
    assert _seat(_record(repo), "grok").dissent.candidate == first.tree


def test_a_newer_model_on_the_same_lane_answers_for_the_older_one(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    record = _record(repo)
    old = _seat(record, "grok")
    old.seat_key = "grok:an-older-model:high"
    record.key["seats"] = [seat.seat_key for seat in record.seats]
    _save(repo, record)
    request = _stage(repo, plan, "VALUE = 2\n")
    assert _run(request, Seats({"grok": TIMEOUT})).reason == "governed_board_not_unanimous"
    seats = Seats()
    assert _run(request, seats).promoted
    assert seats.boards == [("grok",), ALL_VENDORS]


def test_a_plan_revision_is_kept_while_its_dissent_is_open(repo, plan):
    plan.write_text("# plan\n\n- revision 1\n")
    first = rr.plan_sha256(plan)
    _run(_plan_review(repo, plan), Seats({"grok": DISAGREE}))
    for number in (2, 3):
        plan.write_text(f"# plan\n\n- revision {number}\n")
        seats = Seats({"grok": TIMEOUT})
        assert not _run(_plan_review(repo, plan), seats).promoted
        assert seats.boards == [("grok",)] and "-- revision 1" in seats.calls[0].artifact
        assert first in _record(repo, rr.STAGE_PLAN).revisions


@pytest.mark.parametrize("dissent", [
    "DISAGREE", [], {}, {"verdict": "DISAGREE", "text": "x", "candidate": None, "rekeyed": False},
    {"verdict": "DISAGREE", "text": "x", "candidate": "y", "rekeyed": 1},
])
def test_a_malformed_dissent_holds(repo, plan, dissent):
    request = _stage(repo, plan, "VALUE = 1\n")
    _run(request, Seats({"grok": DISAGREE}))
    (path,) = _records().glob("*.json")
    payload = json.loads(path.read_text())
    payload["seats"][0]["dissent"] = dissent
    path.write_text(json.dumps(payload))
    assert _run(request, compose=_never).reason == "governed_review_record_unavailable"


def test_asking_again_about_the_same_candidate_launches_and_counts_nothing(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    _run(request, Seats({"grok": DISAGREE}))
    for _ in range(DEFAULT_MAX_REVIEW_ROUNDS + 1):
        gate = _run(request)
        assert gate.reason == "governed_dissent_standing"
        assert any("off by one" in (item.body or "") for item in gate.findings)
    assert list(rr._PROCESS_ROUNDS.values()) == [1]


@pytest.mark.parametrize("change", ["base", "seats", "authors", "plan"])
def test_a_changed_key_gets_a_full_board(repo, plan, change):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    options = {}
    if change == "base":
        git(repo, "commit", "-q", "--allow-empty", "-m", "moved")
    elif change == "seats":
        options["vendors"] = ("claude", "grok", "codex", "gemini")
    elif change == "authors":
        options["authors"] = frozenset({"manual", "command"})
    else:
        plan.write_text("# plan\n\n- another change\n")
    seats = Seats()
    _run(_stage(repo, plan, "VALUE = 2\n"), seats, **options)
    assert len(seats.boards) == 1 and len(seats.boards[0]) == 4


# --- the record can hold, never approve -------------------------------------------------


def test_a_forged_unanimous_record_still_needs_the_full_board(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    _run(request, Seats({"grok": DISAGREE}))
    record = _record(repo)
    for seat in record.seats:
        seat.verdict, seat.blocking, seat.text, seat.candidate = "AGREE", False, AGREE, request.tree
    record.approved = request.tree
    _save(repo, record)
    seats = Seats({"codex": DISAGREE})
    assert not _run(request, seats).promoted
    assert seats.boards == [ALL_VENDORS]


@pytest.mark.parametrize("content", [
    b"", b"not json", b"[]", b"{}", b"\xff\xfe",
    b'{"schema": "governed_review_rounds.v1"}',
    b'{"schema": "other", "key": {}, "round": 0, "closed": false, "president": null,'
    b' "approved": null, "revisions": {}, "seats": []}',
    b'{"schema": "governed_review_rounds.v1", "key": {}, "round": "0", "closed": false,'
    b' "president": null, "approved": null, "revisions": {}, "seats": []}',
])
def test_an_unreadable_record_holds(repo, plan, content):
    request = _stage(repo, plan, "VALUE = 1\n")
    _run(request, Seats({"grok": DISAGREE}))
    (path,) = _records().glob("*.json")
    path.write_bytes(content)
    assert _run(request, compose=_never).reason == "governed_review_record_unavailable"


def test_a_symlinked_record_holds(repo, plan, tmp_path):
    request = _stage(repo, plan, "VALUE = 1\n")
    _run(request, Seats({"grok": DISAGREE}))
    (path,) = _records().glob("*.json")
    path.rename(tmp_path / "elsewhere.json")
    path.symlink_to(tmp_path / "elsewhere.json")
    assert _run(request, compose=_never).reason == "governed_review_record_unavailable"


def test_a_record_that_another_review_holds_is_not_waited_for(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    store = rr._Store((str(repo), "specs/roadmap.md", "P1", rr.STAGE_CLOSEOUT))
    with store.locked():
        assert _run(request, compose=_never).reason == "governed_review_record_unavailable"
    assert _run(request, Seats()).promoted


def test_a_record_inside_a_checkout_holds(repo, plan, monkeypatch):
    request = _stage(repo, plan, "VALUE = 1\n")
    monkeypatch.setattr(seat_jail, "state_home", lambda: repo / "state")
    assert _run(request, compose=_never).reason == "governed_review_record_unavailable"
    assert not (repo / "state").exists()


@pytest.mark.parametrize("mode, private, usable", [
    (0o775, True, True), (0o775, False, False), (0o777, True, False), (0o777, False, False),
])
def test_a_writable_record_parent_blocks_approval_reuse_and_review(
    repo, plan, monkeypatch, mode, private, usable,
):
    """Only a directory that is group-writable by the operator's own private group is safe."""
    request = _plan_review(repo, plan)
    assert _run(request, Seats()).promoted
    monkeypatch.setattr(seat_jail, "_operator_private_group", lambda _gid: private)
    parent = _records().parent
    parent.chmod(mode)
    if usable:
        assert _approved(repo) == rr.plan_sha256(plan)
        assert _run(request, Seats()).promoted
        return
    with pytest.raises(rr.ReviewHold) as held:
        _approved(repo)
    gate = _run(request, compose=_never)
    for result in (held.value.result, gate):
        assert result.reason == "governed_review_record_unavailable"
        text = result.findings[0].reason
        assert str(_records()) in text and f"run: chmod go-w {shlex.quote(str(parent))};" in text


def test_a_group_writable_record_parent_holds_without_an_account_entry(repo, plan, monkeypatch):
    """A bare user id has no private group to prove, so it gets the hold and never a crash."""
    request = _plan_review(repo, plan)
    assert _run(request, Seats()).promoted
    pwd = pytest.importorskip("pwd")

    def missing(uid):
        raise KeyError(f"getpwuid(): uid not found: {uid}")

    monkeypatch.setattr(pwd, "getpwuid", missing)
    parent = _records().parent
    parent.chmod(0o775)
    with pytest.raises(rr.ReviewHold) as held:
        _approved(repo)
    for result in (held.value.result, _run(request, compose=_never)):
        assert result.reason == "governed_review_record_unavailable"
        assert f"run: chmod go-w {shlex.quote(str(parent))};" in result.findings[0].reason


def test_a_shared_record_directory_holds(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    _run(request, Seats({"grok": DISAGREE}))
    _records().chmod(0o755)
    assert _run(request, compose=_never).reason == "governed_review_record_unavailable"


# --- round cap ---------------------------------------------------------------------------


def test_the_cap_survives_a_deleted_record(repo, plan):
    for number in range(DEFAULT_MAX_REVIEW_ROUNDS):
        request = _stage(repo, plan, f"VALUE = {number + 1}\n")
        assert not _run(request, Seats(dict.fromkeys(ALL_VENDORS, DISAGREE))).promoted
        for path in _records().glob("*.json"):
            path.unlink()
    gate = _run(_stage(repo, plan, "VALUE = 99\n"))
    assert gate.reason == "governed_review_round_cap"


def test_the_cap_survives_a_rolled_back_record(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    (path,) = _records().glob("*.json")
    first = path.read_bytes()
    for number in range(2, DEFAULT_MAX_REVIEW_ROUNDS + 1):
        assert not _run(_stage(repo, plan, f"VALUE = {number}\n"), Seats({"grok": DISAGREE})).promoted
        path.write_bytes(first)
    assert _run(_stage(repo, plan, "VALUE = 99\n")).reason == "governed_review_round_cap"


def test_a_round_stays_within_its_launch_ceiling(switched, plan):
    """Four middle seats, four final seats and one president invocation; the president's own
    rungs and format re-asks happen inside that one invocation."""
    dissent = dict.fromkeys(ALL_VENDORS, DISAGREE)
    _run(_stage(switched, plan, "VALUE = 1\n"), Seats(dissent))
    for number in range(2, DEFAULT_MAX_REVIEW_ROUNDS + 1):
        seats = Seats({}, dissent)
        assert not _run(_stage(switched, plan, f"VALUE = {number}\n"), seats).promoted
        assert seats.boards == [ALL_VENDORS, ALL_VENDORS]
        assert ["president_invoke" in call.kwargs for call in seats.calls] == [False, True]
    assert _run(_stage(switched, plan, "VALUE = 99\n")).reason == "governed_review_round_cap"


def test_a_failed_launch_spends_its_round(repo, plan):
    def broken(*_args, **_kwargs):
        raise OSError("synthetic launch failure")

    request = _stage(repo, plan, "VALUE = 1\n")
    for _ in range(DEFAULT_MAX_REVIEW_ROUNDS):
        assert _run(request, broken).reason == "review_isolation_unavailable"
    assert _run(request).reason == "governed_review_round_cap"


def test_a_middle_and_its_final_are_one_round(repo, plan):
    _run(_stage(repo, plan, "VALUE = 1\n"), Seats({"grok": DISAGREE}))
    _run(_stage(repo, plan, "VALUE = 2\n"), Seats())
    assert list(rr._PROCESS_ROUNDS.values()) == [2]


def test_each_run_phase_and_stage_has_its_own_count(repo, plan):
    dissent = dict.fromkeys(ALL_VENDORS, DISAGREE)
    with rr.review_round_scope():
        for number in range(DEFAULT_MAX_REVIEW_ROUNDS):
            _run(_stage(repo, plan, f"VALUE = {number + 1}\n"), Seats(dissent, dissent))
        last = _stage(repo, plan, "VALUE = 50\n")
        with rr.review_round_scope():
            assert _run(last).reason == "governed_review_round_cap", "a nested scope shares the count"
        seats = Seats()
        assert _run(_stage(repo, plan, "VALUE = 50\n", phase="P2"), seats).promoted
        assert seats.boards == [ALL_VENDORS]
    with rr.review_round_scope():
        assert _run(last, Seats()).promoted, "a new run starts a new count"


# --- binding: closeouts --------------------------------------------------------------------


def _held_before_launch(request, reason, **options):
    assert _run(request, compose=_never, **options).reason == reason
    assert not list(_records().glob("*.json")) and rr._PROCESS_ROUNDS == {}


def test_the_same_tree_on_a_moved_base_holds(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    moved = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "someone else")
    git(repo, "update-ref", "HEAD", moved)
    assert git(repo, "write-tree") == request.tree
    _held_before_launch(request, "governed_candidate_changed")


def test_a_moved_index_holds(repo, plan):
    request = _stage(repo, plan, "VALUE = 1\n")
    _stage(repo, plan, "VALUE = 2\n")
    _held_before_launch(request, "governed_candidate_changed")


@pytest.mark.parametrize("path", ["README.md", "src/app.py", "untracked.txt"])
def test_a_working_tree_that_is_not_the_candidate_holds(repo, plan, path):
    request = _stage(repo, plan, "VALUE = 1\n")
    (repo / path).write_text("unreviewed\n")
    _held_before_launch(request, "governed_candidate_tree_mismatch")


def test_an_ignored_file_does_not_hold(repo, plan):
    (repo / ".git/info/exclude").write_text(".phase-loop/\n")
    (repo / ".phase-loop").mkdir()
    (repo / ".phase-loop/state.json").write_text("{}\n")
    assert _run(_stage(repo, plan, "VALUE = 1\n"), Seats()).promoted


def test_a_seat_tree_minted_from_other_bytes_holds_before_the_board(repo, plan, monkeypatch):
    request = _stage(repo, plan, "VALUE = 1\n")
    closed = []
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization",
                        lambda *_a, **_k: SimpleNamespace(staged_tree_sha256="0" * 64))
    monkeypatch.setattr(backing, "close_review_isolation_authorization", closed.append)
    assert _run(request).reason == "governed_candidate_tree_mismatch"
    assert len(closed) == 1, "the unused authorization is closed"


@pytest.mark.parametrize("move, reason", [
    (lambda repo, plan: (repo / "src/app.py").write_text("VALUE = 666\n"),
     "governed_candidate_tree_mismatch"),
    (lambda repo, plan: _stage(repo, plan, "VALUE = 666\n"), "governed_candidate_changed"),
    (lambda repo, plan: git(repo, "commit", "-q", "-m", "committed under review"),
     "governed_candidate_changed"),
    (lambda repo, plan: plan.write_text("# plan\n\n- something else\n"), "governed_plan_changed"),
])
def test_an_approval_of_moved_bytes_is_withdrawn(repo, plan, move, reason):
    def moving(board, artifact, **kwargs):
        move(repo, plan)
        return Seats()(board, artifact, **kwargs)

    gate = _run(_stage(repo, plan, "VALUE = 1\n"), moving)
    assert (gate.promoted, gate.reason) == (False, reason)
    record = _record(repo)
    assert not record.closed and record.approved is None


@pytest.mark.parametrize("changes, artifact", [
    ({"base": ""}, None),
    ({"tree": "HEAD"}, None),
    *(({"diff_text": marker}, None) for marker in fab_producer._DIFF_ELISION_SENTINELS),
    ({"diff_text": "diff --git a/src/app.py b/src/app.py\n+forged"}, None),
    ({"paths": ("README.md",)}, None),
    ({"paths": ("src/ap",)}, None),
    ({"paths": ()}, None),
    ({}, "# bundle without the diff\n"),
])
def test_incomplete_or_foreign_evidence_holds(repo, plan, changes, artifact):
    request = _stage(repo, plan, "VALUE = 1\n", **changes)
    _held_before_launch(request, "governed_review_evidence_incomplete", artifact=artifact)


def test_a_binary_change_holds(repo, plan):
    request = _stage(repo, plan, b"\0\1\2binary", path="src/blob.bin")
    _held_before_launch(request, "governed_review_evidence_incomplete")


ELISION_MARKERS = fab_producer._DIFF_ELISION_SENTINELS


def test_quoting_a_rendered_binary_marker_also_holds(repo, plan):
    binary = _stage(repo, plan, b"\0binary")
    marker = binary.diff_text.splitlines()[-1]
    assert fab_producer._diff_text_elision(marker) is not None
    request = _stage(repo, plan, f"TEXT = {marker!r}\n")
    _held_before_launch(request, "governed_review_evidence_incomplete")


@pytest.mark.parametrize("marker", ELISION_MARKERS)
def test_a_diff_that_carries_an_elision_marker_holds_before_review(repo, plan, marker):
    request = _stage(repo, plan, f"TEXT = '{marker}'\n")
    _held_before_launch(request, "governed_review_evidence_incomplete")


@pytest.mark.parametrize("marker", [None, *ELISION_MARKERS])
def test_review_capture_and_finalization_agree_on_a_complete_diff(repo, plan, marker):
    request = _stage(repo, plan, f"TEXT = {marker!r}\n")
    reviewable = rr._complete_diff(repo, request.base, request.tree) is not None
    panel = Seats()(board_of(*ALL_VENDORS), request.diff_text)
    fab_producer.capture_review_at_invocation(
        repo, "fab-run", panel, epoch=1, reviewed_bundle_text=request.diff_text,
        reviewed_diff_text=request.diff_text, closeout_dirty_paths=request.paths,
    )
    git(repo, "commit", "-q", "-m", "candidate")
    refusal = fab_producer._bind_reviewed_to_committed_representation(
        repo, "fab-run", request.base, git(repo, "rev-parse", "HEAD"), request.paths,
    )
    assert reviewable is (marker is None) and (refusal is None) is reviewable


def test_review_and_fab_keep_internal_crlf_in_the_committed_diff(repo, plan):
    git(repo, "config", "core.autocrlf", "false")
    request = _stage(repo, plan, b"VALUE = 1\r\nOTHER = 2\r\n")
    assert "+VALUE = 1\r\n+OTHER = 2" in request.diff_text
    assert rr._complete_diff(repo, request.base, request.tree) == request.diff_text
    panel = Seats()(board_of(*ALL_VENDORS), request.diff_text)
    fab_producer.capture_review_at_invocation(
        repo, "fab-run", panel, epoch=1, reviewed_bundle_text=request.diff_text,
        reviewed_diff_text=request.diff_text, closeout_dirty_paths=request.paths,
    )
    git(repo, "commit", "-q", "-m", "candidate")
    head = git(repo, "rev-parse", "HEAD")
    assert committed_range_diff(repo, request.base, head) == request.diff_text
    assert fab_producer._bind_reviewed_to_committed_representation(
        repo, "fab-run", request.base, head, request.paths,
    ) is None


def test_a_middle_delta_that_carries_a_marker_shows_the_full_candidate(repo, plan):
    _run(_stage(repo, plan, "TEXT = 'a'\n"), Seats({"grok": DISAGREE}))
    record = _record(repo)
    # An older candidate whose removal would put the marker into the delta only.
    marker = staged_index_diff(repo, ())
    marked = _stage(repo, plan, f"TEXT = {marker!r}\n")
    grok = _seat(record, "grok")
    grok.candidate = marked.tree
    _save(repo, record)
    request = _stage(repo, plan, "TEXT = 'b'\n")
    seats = Seats()
    assert _run(request, seats).promoted
    assert seats.boards == [("grok",), ALL_VENDORS]
    middle = seats.calls[0].artifact
    assert marker not in middle and request.diff_text in middle
    assert "> The bound is off by one." in middle


def _submodule(repo, pointer: str) -> None:
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{pointer * 40},mod")


@pytest.fixture
def with_submodule(repo):
    (repo / ".gitmodules").write_text('[submodule "mod"]\n\tpath = mod\n\turl = ../mod\n\tignore = all\n')
    (repo / "mod").mkdir()
    git(repo, "add", ".gitmodules")
    _submodule(repo, "1")
    git(repo, "commit", "-q", "-m", "submodule")
    return repo


@pytest.mark.parametrize("paths", [("src/app.py", "mod"), ("mod",)], ids=["beside a file", "alone"])
def test_a_submodule_pointer_change_is_part_of_the_closeout_diff(with_submodule, plan, paths):
    repo = with_submodule
    _submodule(repo, "2")
    request = _stage(repo, plan, "VALUE = 1\n" if len(paths) == 2 else "VALUE = 0\n")
    _held_before_launch(replace(request, paths=("src/app.py",)), "governed_review_evidence_incomplete")
    request = replace(request, paths=paths, diff_text=staged_index_diff(repo, paths))
    assert f"+Subproject commit {'2' * 40}" in request.diff_text
    seats = Seats()
    assert _run(request, seats).promoted
    assert request.diff_text in seats.calls[0].artifact
    # Finalization renders the committed range again and must reach the same diff.
    fab_producer.capture_review_at_invocation(
        repo, "fab-run", Seats()(board_of(*ALL_VENDORS), request.diff_text), epoch=1,
        reviewed_bundle_text=request.diff_text, reviewed_diff_text=request.diff_text,
        closeout_dirty_paths=paths,
    )
    git(repo, "commit", "-q", "-m", "candidate")
    assert fab_producer._bind_reviewed_to_committed_representation(
        repo, "fab-run", request.base, git(repo, "rev-parse", "HEAD"), paths,
    ) is None


def test_a_directory_may_own_the_changed_path(repo, plan):
    assert _run(_stage(repo, plan, "VALUE = 1\n", paths=("src/",)), Seats()).promoted


@pytest.mark.parametrize("bad", [None, "missing.md"])
def test_a_closeout_without_its_plan_holds(repo, plan, bad):
    _held_before_launch(_stage(repo, bad and repo / bad, "VALUE = 1\n"), "governed_plan_unusable")


# --- planning -------------------------------------------------------------------------------


def test_one_usable_reviewer_is_enough_for_a_plan_without_the_tier_policy(repo, plan):
    seats = Seats({"grok": TIMEOUT, "claude": TIMEOUT, "gemini": TIMEOUT})
    gate = _run(_plan_review(repo, plan), seats)
    assert gate.promoted
    record = _record(repo, rr.STAGE_PLAN)
    assert record.closed and record.approved == rr.plan_sha256(plan)
    assert rr.approved_plan_sha256(repo, "specs/roadmap.md", "P1") == rr.plan_sha256(plan)


def test_the_same_result_does_not_close_a_closeout(repo, plan):
    seats = Seats({"grok": TIMEOUT, "claude": TIMEOUT, "gemini": TIMEOUT})
    gate = _run(_stage(repo, plan, "VALUE = 1\n"), seats)
    assert gate.panel is not None, "the pre-merge loop applies its own reviewer floor"
    assert not _record(repo).closed and _record(repo).approved is None


@pytest.mark.parametrize("content", [None, b"", b"  \n\t\n", b"\xff\xfe\x00"])
def test_an_unusable_plan_holds(repo, plan, content):
    plan.unlink() if content is None else plan.write_bytes(content)
    assert rr.plan_sha256(plan) is None
    gate = _run(_plan_review(repo, plan), artifact="", compose=_never)
    assert gate.reason == "governed_plan_unusable"


def test_a_plan_that_is_not_the_expected_one_holds(repo, plan):
    request = _plan_review(repo, plan, expected_sha256=rr.plan_sha256(plan))
    plan.write_text("# another plan\n")
    assert _run(request, compose=_never).reason == "governed_plan_changed"
    assert _run(_plan_review(repo, plan), artifact="# paraphrase\n",
                compose=_never).reason == "governed_review_evidence_incomplete"


def test_a_plan_changed_during_its_review_is_not_approved(repo, plan):
    def moving(board, artifact, **kwargs):
        plan.write_text("# swapped\n")
        return Seats()(board, artifact, **kwargs)

    assert _run(_plan_review(repo, plan), moving).reason == "governed_plan_changed"
    assert rr.approved_plan_sha256(repo, "specs/roadmap.md", "P1") is None


def test_an_approval_outlives_a_key_change_as_a_digest_only(repo, plan):
    _run(_plan_review(repo, plan), Seats())
    approved = rr.plan_sha256(plan)
    git(repo, "commit", "-q", "--allow-empty", "-m", "moved")
    plan.write_text("# plan\n\n- revised\n")
    assert not _run(_plan_review(repo, plan), Seats({"grok": DISAGREE})).promoted
    assert rr.approved_plan_sha256(repo, "specs/roadmap.md", "P1") == approved


@pytest.mark.parametrize("outcome", ["dissent", "crash"])
def test_asking_again_about_an_approved_plan_withdraws_its_approval(repo, plan, outcome):
    request, digest = _plan_review(repo, plan), rr.plan_sha256(plan)
    assert _run(request, Seats()).promoted and _approved(repo) == digest
    if outcome == "dissent":
        assert not _run(request, Seats({"grok": DISAGREE})).promoted
        assert _approved(repo) is None
        assert _run(request).reason == "governed_dissent_standing"
        assert _approved(repo) is None
    else:
        # The withdrawal is stored before the launch, so no vote is needed for it to hold.
        with pytest.raises(RuntimeError, match="synthetic invoker fault"):
            _run(request, _crashing)
        assert set(_verdicts(_record(repo, rr.STAGE_PLAN)).values()) == {None}
        assert _approved(repo) is None
        assert _run(request, Seats()).promoted and _approved(repo) == digest


def test_an_approval_from_before_the_tier_switch_does_not_count_after_it(repo, plan):
    text, digest = plan.read_text(), rr.plan_sha256(plan)
    assert _run(_plan_review(repo, plan), Seats()).promoted and _approved(repo) == digest
    _switch(repo)
    assert _approved(repo) is None
    plan.write_text("# plan\n\n- another plan\n")
    assert not _run(_plan_review(repo, plan), Seats({"grok": DISAGREE})).promoted
    assert _record(repo, rr.STAGE_PLAN).key["switched"] is True
    assert _approved(repo) is None, "the held review did not carry the old approval"
    plan.write_text(text)
    assert _run(_plan_review(repo, plan), Seats()).promoted
    assert _approved(repo) == digest, "the tier policy's own approval counts"


def test_an_approval_does_not_count_while_the_policy_state_is_unreadable(repo, plan):
    assert _run(_plan_review(repo, plan), Seats()).promoted
    _switch(repo, "not json")
    assert _approved(repo) is None


def test_the_tier_policys_own_approval_does_not_count_while_its_state_is_unreadable(repo, plan):
    _switch(repo)
    assert _run(_plan_review(repo, plan), Seats()).promoted
    assert _approved(repo) == rr.plan_sha256(plan)
    (repo / "plans/manifest.json").write_text("not json")
    git(repo, "commit", "-q", "-m", "broken governance", "--", "plans")
    assert _approved(repo) is None


def test_every_plan_revision_a_seat_last_judged_is_kept_for_its_delta(repo, plan):
    texts = [f"# plan\n\n- revision {number}\n" for number in (1, 2, 3)]
    digests = []
    for text, script in zip(texts, ({"grok": DISAGREE, "codex": DISAGREE}, {"grok": DISAGREE})):
        plan.write_text(text)
        digests.append(rr.plan_sha256(plan))
        assert not _run(_plan_review(repo, plan), Seats(script)).promoted
    record = _record(repo, rr.STAGE_PLAN)
    assert set(record.revisions) == set(digests), "claude and gemini still stand on the first"
    codex = _seat(record, "codex")
    codex.verdict, codex.candidate = "DISAGREE", digests[0]
    _save(repo, record, rr.STAGE_PLAN)
    plan.write_text(texts[2])
    seats = Seats()
    assert _run(_plan_review(repo, plan), seats).promoted
    assert seats.boards == [("grok",), ("codex",), ALL_VENDORS]
    assert "-- revision 2" in seats.calls[0].artifact and "-- revision 1" not in seats.calls[0].artifact
    assert "-- revision 1" in seats.calls[1].artifact and "-- revision 2" not in seats.calls[1].artifact
    assert all("+- revision 3" in call.artifact for call in seats.calls[:2])


# --- the tier policy (switched repositories) ---------------------------------------------------


def test_a_repository_without_a_main_commit_is_held_to_the_tier_policy(tmp_path, plan):
    repo = _init(tmp_path / "detached", branch="work")
    gate = _run(_stage(repo, plan, "VALUE = 1\n"), authors=frozenset({"claude"}))
    assert gate.reason == "governed_tier_lineup_unavailable"


@pytest.mark.parametrize("path", ["CHANGELOG.md", "tests/test_app.py"])
def test_a_one_seat_tier_cannot_meet_the_floor(switched, plan, path):
    request = _stage(switched, plan, "x = 1\n", path=path)
    _held_before_launch(request, "governed_tier_floor_conflict")


def test_the_same_change_without_the_tier_policy_still_runs(repo, plan):
    assert _run(_stage(repo, plan, "notes\n", path="CHANGELOG.md"), Seats()).promoted


@pytest.mark.parametrize("options, reason", [
    ({"authors": frozenset({"claude"})}, "governed_tier_lineup_unavailable"),
    ({"authors": frozenset({"claude", "codex"})}, "below_reviewer_floor"),
    ({"vendors": ("claude", "codex", "gemini")}, "governed_tier_lineup_unavailable"),
    ({"vendors": ("claude", "codex", "codex", "gemini")}, "governed_tier_lineup_unavailable"),
])
def test_a_missing_required_seat_holds_before_launch(switched, plan, options, reason):
    gate = _run(_stage(switched, plan, "VALUE = 1\n"), **options)
    assert (gate.promoted, gate.reason) == (False, reason)
    assert _record(switched) is None and rr._PROCESS_ROUNDS == {}


def test_a_full_tier_board_with_a_ruling_lands(switched, plan):
    seats = Seats()
    gate = _run(_stage(switched, plan, "VALUE = 1\n"), seats)
    assert gate.promoted
    (call,) = seats.calls
    assert call.kwargs["landing_tier"] == "production_code" and "review_policy" not in call.kwargs
    assert call.kwargs["president_invoke"] is not None and call.kwargs["stream_dir"].name == "president"
    record = _record(switched)
    assert record.closed and record.president["blocking"] is False and record.key["switched"] is True


def test_a_plan_uses_the_plan_tier(switched, plan):
    seats = Seats()
    assert _run(_plan_review(switched, plan), seats).promoted
    assert seats.calls[0].kwargs["landing_tier"] == "plan"


BLOCKING_RULING = "FINDING F1: BLOCKING — the bound is wrong\nFORCING DECISION: fix the bound"


@pytest.mark.parametrize("script, president, reason", [
    ({"codex": PARTIAL}, "ok", "governed_board_not_unanimous"),
    ({"codex": TIMEOUT}, "ok", "governed_board_not_unanimous"),
    ({"codex": DISAGREE}, "ok", "governed_board_not_unanimous"),
    ({}, None, "governed_president_ruling_missing"),
    ({}, BLOCKING_RULING, "governed_president_blocking"),
])
def test_a_tier_landing_needs_every_seat_and_the_president(switched, plan, script, president, reason):
    gate = _run(_stage(switched, plan, "VALUE = 1\n"), Seats(script, president=president))
    assert (gate.promoted, gate.reason) == (False, reason)
    assert not _record(switched).closed


def test_a_blocking_ruling_stands_until_the_candidate_changes(switched, plan):
    request = _stage(switched, plan, "VALUE = 1\n")
    _run(request, Seats(president=BLOCKING_RULING))
    held = _run(request)
    assert held.reason == "governed_president_blocking"
    assert any("BLOCKING" in (item.body or "") for item in held.findings)
    seats = Seats()
    assert _run(_stage(switched, plan, "VALUE = 2\n"), seats).promoted
    assert seats.boards == [ALL_VENDORS]


def test_a_president_refusal_clears_every_vote(switched, plan):
    gate = _run(_stage(switched, plan, "VALUE = 1\n"), Seats(_refused))
    assert not gate.promoted
    assert set(_verdicts(_record(switched)).values()) == {None}
    seats = Seats()
    assert _run(_stage(switched, plan, "VALUE = 1\n"), seats).promoted
    assert seats.boards == [ALL_VENDORS], "no vote was carried, so there is no middle round"


def test_a_president_refusal_keeps_an_open_dissent(switched, plan):
    first = _stage(switched, plan, "VALUE = 1\n")
    _run(first, Seats({"codex": DISAGREE}))
    git(switched, "commit", "-q", "--allow-empty", "-m", "moved")
    second = _stage(switched, plan, "VALUE = 2\n")
    assert not _run(second, Seats(_refused)).promoted
    record = _record(switched)
    assert set(_verdicts(record).values()) == {None}
    assert _seat(record, "codex").dissent.candidate == first.tree
    seats = Seats()
    assert _run(second, seats).promoted
    assert seats.boards == [("codex",), ALL_VENDORS], "only the open dissent needs a middle round"


def test_a_tier_middle_round_states_its_exact_seats_and_no_president(switched, plan):
    _run(_stage(switched, plan, "VALUE = 1\n"), Seats({"codex": DISAGREE}))
    seats = Seats()
    assert _run(_stage(switched, plan, "VALUE = 2\n"), seats).promoted
    middle, final = (call.kwargs for call in seats.calls)
    assert seats.boards == [("codex",), ALL_VENDORS]
    assert middle["review_policy"].required_seats == ("sol",)
    assert middle["review_policy"].requires_president is False
    assert not {"landing_tier", "president_invoke", "stream_dir"} & set(middle)
    assert final["landing_tier"] == "production_code" and "president_invoke" in final


def test_a_silent_required_seat_stops_the_tier_final(switched, plan):
    _run(_stage(switched, plan, "VALUE = 1\n"), Seats({"codex": DISAGREE, "gemini": TIMEOUT}))
    seats = Seats({}, {"gemini": TIMEOUT})
    gate = _run(_stage(switched, plan, "VALUE = 2\n"), seats)
    assert gate.reason == "governed_board_not_unanimous" and seats.boards == [("codex",), ("gemini",)]


def test_a_switched_working_directory_over_an_unswitched_target_holds(repo, plan):
    """The invoker decides the tier switch over its own scratch, which falls back to the
    process directory. Its refusal becomes a typed hold that names the remedy."""
    def refusing(*_args, **_kwargs):
        raise pi.PresidentPolicyError("review_landing_tier_required", "a landing tier is required")

    gate = _run(_stage(repo, plan, "VALUE = 1\n"), refusing)
    assert gate.reason == "governed_review_policy_refused"
    assert "run from the target repository" in gate.findings[0].reason


def test_an_unreadable_authority_holds(repo, plan):
    (repo / "plans").mkdir()
    (repo / "plans/manifest.json").write_text("not json")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "broken manifest")
    _held_before_launch(_stage(repo, plan, "VALUE = 1\n"), "governed_review_policy_refused")


def test_a_launch_fault_is_never_relabelled_as_a_binding_hold(repo, plan):
    def crashing(*_args, **_kwargs):
        raise RuntimeError("synthetic invoker fault")

    with pytest.raises(RuntimeError, match="synthetic invoker fault"):
        _run(_stage(repo, plan, "VALUE = 1\n"), crashing)
    record = _record(repo)
    assert not record.closed and {seat.verdict for seat in record.seats} == {None}


# --- train deltas ----------------------------------------------------------------------------------


@pytest.fixture
def train(repo):
    """A workspace whose own checkout is neither at the live head nor clean."""
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "node")
    (repo / "src/app.py").write_text("VALUE = 7\n")
    git(repo, "commit", "-qam", "live")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    (repo / "README.md").write_text("unrelated local edit\n")
    (repo / "scratch.txt").write_text("untracked\n")
    return SimpleNamespace(repo=repo, base=base, head=head)


def _delta(train, **changes):
    fields = dict(workspace=train.repo, base=train.base, head=train.head,
                  diff_text=committed_range_diff(train.repo, train.base, train.head))
    return rr.DeltaReview(**{**fields, **changes})


def test_a_train_delta_is_reviewed_from_the_live_commit_only(train, monkeypatch):
    seen = {}

    def mint(board, artifact, *, mode, canonical_repo_authority, **kwargs):
        tree = Path(canonical_repo_authority)
        seen.update(tree=tree, app=(tree / "src/app.py").read_text(),
                    readme=(tree / "README.md").read_text(), scratch=(tree / "scratch.txt").exists(),
                    head=git(tree, "rev-parse", "HEAD"), main=git(tree, "rev-parse", "origin/main"),
                    remotes=git(tree, "remote"), status=git(tree, "status", "--porcelain"))
        return isolation_mint(board, artifact, mode=mode, canonical_repo_authority=tree)

    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", mint)
    before = (git(train.repo, "rev-parse", "HEAD"), git(train.repo, "status", "--porcelain"),
              git(train.repo, "for-each-ref"))
    seats = Seats()
    gate = _run(_delta(train), seats, authors=frozenset({"claude"}))
    assert gate.promoted and seats.boards == [("grok", "codex", "gemini")]
    assert seen["tree"] != train.repo and not seen["tree"].exists(), "the snapshot is private and deleted"
    assert (seen["app"], seen["readme"], seen["scratch"]) == ("VALUE = 7\n", "fixture\n", False)
    assert (seen["head"], seen["main"]) == (train.head, train.base)
    assert (seen["remotes"], seen["status"]) == ("", "")
    assert before == (git(train.repo, "rev-parse", "HEAD"), git(train.repo, "status", "--porcelain"),
                      git(train.repo, "for-each-ref")), "the workspace is untouched"


@pytest.mark.parametrize("changes", [
    {"base": "no-such-revision"}, {"head": "--upload-pack=x"},
    *({"diff_text": marker} for marker in fab_producer._DIFF_ELISION_SENTINELS),
])
def test_an_unbound_train_delta_holds(train, changes):
    gate = _run(_delta(train, **changes), compose=_never)
    assert gate.reason == "governed_review_evidence_incomplete"


def test_a_submodule_pointer_change_is_part_of_the_train_delta(with_submodule):
    repo = with_submodule
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "node")
    _submodule(repo, "2")
    git(repo, "commit", "-q", "-m", "live")
    train = SimpleNamespace(repo=repo, base=base, head=git(repo, "rev-parse", "HEAD"))
    git(repo, "checkout", "-q", "main")
    assert [entry.path for entry in rr._raw_entries(repo, base, train.head)] == [b"mod"], "tier and digest input"
    seats = Seats()
    assert _run(_delta(train), seats).promoted
    assert f"+Subproject commit {'2' * 40}" in seats.calls[0].artifact


def test_a_train_delta_with_a_native_author_cannot_meet_the_tier_policy(switched):
    base = git(switched, "rev-parse", "HEAD")
    git(switched, "checkout", "-q", "-b", "node")
    (switched / "src/app.py").write_text("VALUE = 7\n")
    git(switched, "commit", "-qam", "live")
    train = SimpleNamespace(repo=switched, base=base, head=git(switched, "rev-parse", "HEAD"))
    gate = _run(_delta(train), authors=frozenset({"claude"}))
    assert gate.reason == "governed_tier_lineup_unavailable"


def test_two_nodes_that_share_a_workspace_share_no_history_or_count(train):
    one, two, other_train = (
        _delta(train, roadmap=roadmap, phase=node) for roadmap, node in (
            ("/ledgers/a.jsonl", "repo/specs/one.md"), ("/ledgers/a.jsonl", "repo/specs/two.md"),
            ("/ledgers/b.jsonl", "repo/specs/one.md"),
        )
    )
    assert _run(one, Seats({"grok": DISAGREE})).promoted is False
    assert _run(one).reason == "governed_dissent_standing"
    for request in (two, other_train):
        seats = Seats()
        assert _run(request, seats).promoted
        assert seats.boards == [ALL_VENDORS], "another node's dissent is not this node's"
    assert list(rr._PROCESS_ROUNDS.values()) == [1, 1, 1]


def test_the_default_delta_review_names_its_train_and_node(tmp_path, monkeypatch):
    bound = []
    monkeypatch.setattr(runner, "governed_premerge_for_run", lambda **kw: bound.append(kw["review_round"]))
    monkeypatch.setattr(pi, "available_panel_legs", lambda *_a, **_k: ())
    pair = dict(base_sha="a" * 40, head_sha="b" * 40)
    tr._default_delta_review(tmp_path, "DIFF", frozenset({"codex"}), **pair,
                             train="/ledgers/a.jsonl", node_id="repo/specs/one.md")
    tr._default_delta_review(tmp_path, "DIFF", frozenset({"codex"}), **pair)
    assert [(item.roadmap, item.phase) for item in bound] == [
        ("/ledgers/a.jsonl", "repo/specs/one.md"), ("train", "fab-delta")]


def test_each_train_run_in_a_process_has_its_own_count(train, monkeypatch):
    def reviews(*_args, **_kwargs):
        for _ in range(DEFAULT_MAX_REVIEW_ROUNDS):
            for path in _records().glob("*.json"):
                path.unlink()
            assert _run(_delta(train), Seats({"grok": DISAGREE})).reason != "governed_review_round_cap"
        for path in _records().glob("*.json"):
            path.unlink()
        return _run(_delta(train)).reason

    # A roadmap that does not validate takes the earliest route past the fence.
    monkeypatch.setattr(tr, "_run_train_unfenced", reviews)
    for _run_number in range(2):
        assert tr.run_train(object(), None, resolve_workspace=_never) == "governed_review_round_cap"
    assert rr._PROCESS_ROUNDS == {} and rr._ROUND_SCOPE.get() is None


def test_a_train_refused_before_its_fence_is_already_in_its_scope(monkeypatch):
    seen = []
    monkeypatch.setattr(tr, "_heartbeat_review_refusal",
                        lambda *_a, **_k: seen.append(rr._ROUND_SCOPE.get()) or {"status": "review_halted"})
    assert tr.run_train(object(), None)["status"] == "review_halted"
    assert seen == [{}] and rr._ROUND_SCOPE.get() is None
