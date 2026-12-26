"""Synthetic seats for the governed planning, closeout and train-delta routes.

``review_rounds.run_review_round`` runs for real over a real git repository. Only the edges
are replaced: the composer, the board invoker and the isolation mint. No provider, sandbox
or network is reached.
"""
from __future__ import annotations

import functools
import subprocess
from pathlib import Path
from types import SimpleNamespace

from phase_loop_runtime import review_rounds, runner
from phase_loop_runtime.advisor_board import backing
from phase_loop_runtime.advisor_board.composition import _VENDOR_SEAT
from phase_loop_runtime.advisor_board.schema import Board, Seat
from phase_loop_runtime.panel_invoker import PanelLegResult, PanelResult
from phase_loop_runtime.review_stage import review_tree_manifest_sha256

ALL_VENDORS = ("grok", "claude", "codex", "gemini")
AGREE = "Reviewed.\n\nAGREE"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def ignore_runtime_state(repo: Path) -> None:
    """Keep the runner's own ``.phase-loop/`` out of the reviewed tree, as real repos do."""
    exclude = Path(repo) / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as handle:
        handle.write("\n.phase-loop/\n")


def board_of(*vendors: str) -> Board:
    """A review board of the fleet's own default seats."""
    return Board(
        name="code-review", purpose="code-review",
        seats=tuple(Seat(**_VENDOR_SEAT[vendor]) for vendor in vendors),
    )


def leg(seat, text: str = AGREE, status: str = "OK") -> PanelLegResult:
    return PanelLegResult(
        leg=seat.harness, status=status, text=text if status == "OK" else "",
        seat_key=seat.seat_key,
    )


def agreeing_invoke(board, _artifact, **_kwargs) -> PanelResult:
    return PanelResult(legs=tuple(leg(seat) for seat in board.seats))


def isolation_mint(_board, _artifact, *, mode, canonical_repo_authority, **_kwargs):
    """The one property the round reads from an authorization: the tree the seats would get."""
    assert mode == "review"
    return SimpleNamespace(
        staged_tree_sha256=review_tree_manifest_sha256(Path(canonical_repo_authority)),
    )


def dissenting_invoke(board, _artifact, **_kwargs) -> PanelResult:
    """The first seat dissents and the others agree."""
    return PanelResult(legs=tuple(
        leg(seat, AGREE if number else "The bound is off by one.\n\nDISAGREE")
        for number, seat in enumerate(board.seats)
    ))


def review_fixture_plan(repo, roadmap, plan, monkeypatch, *, invoke=agreeing_invoke):
    """Review the RUNNER phase's plan through the real round with synthetic seats."""
    ignore_runtime_state(repo)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", isolation_mint)
    return review_rounds.run_review_round(
        review_rounds.PlanReview(repo=repo, roadmap=roadmap, phase="RUNNER", plan=plan),
        artifact=plan.read_bytes().decode(), author_vendors=frozenset({"manual"}),
        run_mode="governed", compose=lambda: board_of(*ALL_VENDORS), invoke=invoke,
    )


def approve_fixture_plan(repo, roadmap, plan, monkeypatch):
    """Record an approval for the RUNNER phase."""
    gate = review_fixture_plan(repo, roadmap, plan, monkeypatch)
    assert gate.promoted, gate


def synthetic_round_patches(*, vendors=ALL_VENDORS, invoke=agreeing_invoke):
    """``(target, name, value)`` triples that give the runner a synthetic board."""
    return (
        (backing, "prepare_review_isolation_authorization", isolation_mint),
        (runner, "run_review_round", functools.partial(
            review_rounds.run_review_round, compose=lambda: board_of(*vendors), invoke=invoke,
        )),
    )
