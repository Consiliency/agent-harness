"""agent-harness#2789: an old "verified, files left to commit" report must not finish a later
failed repair. Every launch is stubbed."""
from __future__ import annotations

import subprocess

import pytest

from phase_loop_runtime.cli import main
from phase_loop_runtime.events import append_event
from phase_loop_runtime.models import LoopEvent, utc_now
from phase_loop_runtime.provenance import event_provenance
from phase_loop_runtime.runner import _latest_verified_dirty_child_automation
from phase_loop_test_utils import commit_fixture_paths
from test_concurrent_blocked_dependencies_2737 import _loop, _make

CHAIN = {"ONE": (), "TWO": ("ONE",)}
SCHEDULERS = pytest.mark.parametrize("scheduler", ["concurrent", "off"])


def _head(repo):
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def _event(repo, roadmap, status, action="run", blocker_class=None, metadata=None, phase="ONE"):
    append_event(repo, LoopEvent(
        timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=phase, action=action, status=status,
        model="stub", reasoning_effort="medium", source="test",
        blocker={"human_required": False, "blocker_class": blocker_class, "blocker_summary": f"{phase} stopped",
                 "required_human_inputs": (), "access_attempts": ()} if blocker_class else None,
        metadata={**({"terminal_summary": {
            "terminal_status": "blocked", "verification_status": "not_run", "next_action": "none", "dirty_paths": (),
        }} if blocker_class else {}), **(metadata or {})}, **event_provenance(roadmap, phase),
    ))


def _report(repo, roadmap):
    """What a launch records that verified its work and left it uncommitted."""
    _event(repo, roadmap, "blocked", blocker_class="dirty_worktree_conflict", metadata={
        "launch": {"returncode": 0, "dry_run": False},
        "child_automation": {
            "automation_status": "blocked", "automation_blocker_class": "dirty_worktree_conflict",
            "automation_verification_status": "passed", "automation_human_required": "false",
        }})


def _leave(repo, name="one"):
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / f"{name}.py").write_text("earlier\n", encoding="utf-8")


def _old_report(tmp_path):
    """ONE's verified work was committed by hand; later ONE is blocked for another reason."""
    repo, roadmap, plans = _make(tmp_path, CHAIN, [])
    _report(repo, roadmap)
    _leave(repo)
    commit_fixture_paths(repo, "finish ONE by hand", repo / "src" / "one.py")
    _event(repo, roadmap, "blocked", blocker_class="contract_bug")
    return repo, roadmap, plans


# An older report does not count.


@SCHEDULERS
@pytest.mark.parametrize("leaves", ["src/one.py", "src/two.py"])
def test_an_old_report_does_not_finish_a_failed_repair(tmp_path, scheduler, leaves):
    repo, roadmap, plans = _old_report(tmp_path)
    before = _head(repo)
    for _run in range(2):  # the next run must not commit it either
        launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6 if scheduler == "concurrent" else 1, scheduler=scheduler,
            closeout_mode="commit", replies={"ONE": ["half-done"] * 6}, leaves=leaves)
        assert launched == ["ONE"]
        assert (snapshot.phases["ONE"], snapshot.blocker_class, snapshot.human_required) == (
            "blocked", "contract_bug", False)
        assert _head(repo) == before


@SCHEDULERS
def test_an_old_report_does_not_finish_a_repair_that_ended_without_a_report(tmp_path, scheduler):
    repo, roadmap, plans = _old_report(tmp_path)
    before = _head(repo)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode="commit", replies={"ONE": ["no-report"]})
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "unknown")
    _later("refused-start", repo, roadmap)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode="commit", failing=("ONE",))
    assert (launched, snapshot.phases["ONE"], _head(repo)) == (["ONE"], "blocked", before)


def _later(kind, repo, roadmap):
    if kind == "launch-without-report":
        _event(repo, roadmap, "unknown", metadata={"launch": {"returncode": 1, "dry_run": False}})
    elif kind == "execution-started":
        _event(repo, roadmap, "executing")
    elif kind == "completed":
        _event(repo, roadmap, "complete")
    elif kind == "reopened":
        _event(repo, roadmap, "planned", action="phase_reopen", metadata={"phase_reopen": {"reason": "redo"}})
    elif kind == "refused-start":
        _event(repo, roadmap, "blocked", action="start_gate_refused", blocker_class="dirty_worktree_conflict")
    elif kind == "hint":
        _event(repo, roadmap, "blocked", blocker_class="contract_bug", metadata={"hint": "--full-phase"})
    elif kind == "dry-run":
        _event(repo, roadmap, "blocked", metadata={"launch": {"returncode": 0, "dry_run": True}, "dry_run_only": True})
    elif kind == "coordinator":
        _event(repo, roadmap, "executing", action="coordinator.concurrent_parent_reduction")
    elif kind == "other-phase":
        _event(repo, roadmap, "complete", phase="TWO", metadata={"child_automation": {"automation_status": "complete"}})
    elif kind == "other-roadmap":
        other = repo / "specs" / "phase-plans-v2.md"
        other.write_text(roadmap.read_text(encoding="utf-8"), encoding="utf-8")
        commit_fixture_paths(repo, "add a second roadmap", other)
        _event(repo, other, "blocked", blocker_class="contract_bug", metadata={
            "launch": {"returncode": 0, "dry_run": False}, "child_automation": {"automation_status": "blocked"}})


@pytest.mark.parametrize("kind, counts", [
    ("launch-without-report", False), ("execution-started", False), ("completed", False), ("reopened", False),
    ("nothing", True), ("refused-start", True), ("hint", True), ("dry-run", True), ("coordinator", True),
    ("other-phase", True), ("other-roadmap", True),
])
def test_what_may_follow_a_report(tmp_path, kind, counts):
    repo, roadmap, _plans = _make(tmp_path, CHAIN, [])
    _report(repo, roadmap)
    _later(kind, repo, roadmap)
    assert (_latest_verified_dirty_child_automation(repo, roadmap, "ONE") is not None) is counts


def test_a_report_of_another_roadmap_with_the_same_phase_name_does_not_count(tmp_path):
    repo, roadmap, _plans = _make(tmp_path, CHAIN, [])
    other = repo / "specs" / "phase-plans-v2.md"
    other.write_text(roadmap.read_text(encoding="utf-8"), encoding="utf-8")
    _report(repo, other)
    assert _latest_verified_dirty_child_automation(repo, other, "ONE") is not None
    assert _latest_verified_dirty_child_automation(repo, roadmap, "ONE") is None


def test_a_phase_that_was_reopened_is_not_finished_by_its_old_report(tmp_path):
    repo, roadmap, plans = _make(tmp_path, CHAIN, [])
    _report(repo, roadmap)
    _leave(repo)
    assert main(["reopen", "--phase", "ONE", "--reason", "redo", "--allow-dirty",
                 "--repo", str(repo), "--roadmap", str(roadmap)]) == 0
    _event(repo, roadmap, "blocked", action="start_gate_refused", blocker_class="contract_bug")
    before = _head(repo)
    launched, _snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, closeout_mode="commit", failing=("ONE",))
    assert (launched, _head(repo)) == (["ONE"], before)


# The newest report still does.


@SCHEDULERS
@pytest.mark.parametrize("kind", ["nothing", "refused-start", "hint", "dry-run", "other-roadmap"])
def test_a_later_run_still_finishes_the_newest_verified_report(tmp_path, scheduler, kind):
    repo, roadmap, plans = _make(tmp_path, CHAIN, [])
    _report(repo, roadmap)
    _leave(repo)
    _later(kind, repo, roadmap)
    before = _head(repo)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=1, scheduler=scheduler, closeout_mode="commit")
    assert launched == []
    assert (snapshot.phases["ONE"], _head(repo) != before) == ("complete", True)


@SCHEDULERS
def test_a_verified_repair_is_closed_out_in_the_same_run_and_finished_in_a_later_one(tmp_path, scheduler):
    repo, roadmap, plans = _old_report(tmp_path)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, replies={"ONE": ["uncommitted"]})
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "awaiting_phase_closeout")
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode="commit")
    assert launched == ["TWO"]
    assert set(snapshot.phases.values()) == {"complete"}
