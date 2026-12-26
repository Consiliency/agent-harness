"""agent-harness#2785: the concurrent scheduler repairs a phase at most once per run, and a
plan error does not hide a blocker that only a person can clear. Every launch is stubbed."""
from __future__ import annotations

import pytest

from phase_loop_runtime.cli import main
from phase_loop_runtime.events import append_event
from phase_loop_runtime.models import LoopEvent, utc_now
from phase_loop_runtime.provenance import event_provenance
from phase_loop_runtime.reconcile import reconcile
from phase_loop_runtime.runner import STICKY_BLOCKER_CLASSES
from phase_loop_test_utils import commit_fixture_paths, write_phase_plan
from test_concurrent_blocked_dependencies_2737 import FAN_OUT, _loop, _make, _record

SCHEDULERS = pytest.mark.parametrize("scheduler", ["concurrent", "off"])


def _run(tmp_path, dependencies, recorded, **kwargs):
    return _loop(tmp_path, *_make(tmp_path, dependencies, recorded), max_phases=6, **kwargs)


def _block(repo, roadmap, phase, blocker_class, summary, action="run"):
    append_event(repo, LoopEvent(
        timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=phase, action=action, status="blocked",
        model="stub", reasoning_effort="medium", source="test",
        blocker={"human_required": False, "blocker_class": blocker_class, "blocker_summary": summary,
                 "required_human_inputs": (), "access_attempts": ()},
        metadata={"terminal_summary": {
            "terminal_status": "blocked", "verification_status": "not_run", "next_action": "none", "dirty_paths": ()}},
        **event_provenance(roadmap, phase),
    ))


# One repair per phase and run.


@pytest.mark.parametrize("full_phase", [False, True])
@pytest.mark.parametrize("dependencies", [{"ONE": (), "TWO": ("ONE",)}, FAN_OUT])
def test_a_failed_repair_is_not_repeated_while_a_dependent_waits(tmp_path, dependencies, full_phase):
    launched, snapshot = _run(
        tmp_path, dependencies, [("ONE", "blocked")], failing=("ONE",), full_phase=full_phase
    )
    assert launched == ["ONE"]
    assert snapshot.phases["ONE"] == "blocked"


def test_a_failed_repair_is_not_repeated_after_independent_work(tmp_path):
    launched, snapshot = _run(
        tmp_path, {"ONE": (), "FOUR": (), "TWO": ("ONE",)}, [("ONE", "blocked")], failing=("ONE",)
    )
    assert launched == ["ONE", "FOUR"]
    assert (snapshot.phases["ONE"], snapshot.phases["FOUR"]) == ("blocked", "complete")


def test_the_next_run_repairs_the_phase_again(tmp_path):
    made = _make(tmp_path, FAN_OUT, [("ONE", "blocked")])
    assert _loop(tmp_path, *made, max_phases=6, failing=("ONE",))[0] == ["ONE"]
    launched, snapshot = _loop(tmp_path, *made, max_phases=6)
    assert (launched[0], sorted(launched)) == ("ONE", ["ONE", "THREE", "TWO"])
    assert set(snapshot.phases.values()) == {"complete"}


def test_a_phase_that_fails_in_this_run_still_gets_its_one_repair(tmp_path):
    launched, snapshot = _run(tmp_path, FAN_OUT, [], replies={"ONE": ["blocked"]})
    assert (launched[:2], sorted(launched[2:])) == (["ONE", "ONE"], ["THREE", "TWO"])
    assert set(snapshot.phases.values()) == {"complete"}


def test_a_phase_that_fails_in_this_run_is_repaired_only_once(tmp_path):
    launched, _snapshot = _run(tmp_path, FAN_OUT, [], failing=("ONE",))
    assert launched == ["ONE", "ONE"]


def test_the_next_blocked_phase_gets_its_own_repair_after_progress(tmp_path):
    dependencies = {"ONE": (), "TWO": ("ONE",), "THREE": ("TWO",)}
    launched, snapshot = _run(tmp_path, dependencies, [("ONE", "blocked"), ("TWO", "blocked")])
    assert launched == ["ONE", "TWO", "THREE"]
    assert set(snapshot.phases.values()) == {"complete"}


@pytest.mark.parametrize("then, expected", [
    ("complete", ["ONE", "ONE", "TWO"]),
    ("blocked", ["ONE", "ONE"]),  # the execution failed, and the one repair is used
])
def test_a_phase_whose_repair_corrected_the_plan_is_executed_but_not_repaired_again(tmp_path, then, expected):
    launched, _snapshot = _run(
        tmp_path, {"ONE": (), "TWO": ("ONE",)}, [("ONE", "blocked")],
        replies={"ONE": ["planned", then, "blocked", "blocked"]},
    )
    assert launched == expected


def test_a_turn_that_only_executes_the_phase_does_not_use_up_its_repair(tmp_path):
    # ONE's blocker is out of date, so its turn executes it. That fails, and ONE is repaired.
    repo, roadmap, plans = _make(tmp_path, {"ONE": (), "TWO": ("ONE",)}, [])
    _block(repo, roadmap, "ONE", "dirty_worktree_conflict", "dirty paths")
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans, max_phases=6, replies={"ONE": ["blocked"]})
    assert launched == ["ONE", "ONE", "TWO"]
    assert set(snapshot.phases.values()) == {"complete"}


def test_a_repaired_plan_is_executed_also_after_an_earlier_restart(tmp_path):
    repo, roadmap, plans = _make(tmp_path, {"ONE": (), "TWO": ("ONE",)}, [])
    _block(repo, roadmap, "ONE", "dirty_worktree_conflict", "dirty paths")
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, replies={"ONE": ["blocked", "planned", "complete"]})
    assert launched == ["ONE", "ONE", "ONE", "TWO"]
    assert set(snapshot.phases.values()) == {"complete"}


def test_a_phase_that_only_keeps_being_executed_again_also_stops(tmp_path):
    # Each failure reports dirty paths that are not there, so there is never anything to repair.
    repo, roadmap, plans = _make(tmp_path, {"ONE": (), "TWO": ("ONE",)}, [])
    _block(repo, roadmap, "ONE", "dirty_worktree_conflict", "dirty paths")
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans, max_phases=6, replies={"ONE": ["dirty"] * 6})
    assert launched == ["ONE"]
    assert snapshot.phases["ONE"] == "blocked"


# A blocker that only a person can clear, recorded without the flag, on a plan with lane errors.


def _bad_plan(tmp_path, blocker_class="account_or_billing_setup", dependencies=None):
    repo, roadmap, plans = _make(tmp_path, dependencies or {"ONE": ()}, [], lane_errors=("ONE",))
    _block(repo, roadmap, "ONE", blocker_class, "ONE needs a person")
    return repo, roadmap, plans


def _held(snapshot, blocker_class="account_or_billing_setup"):
    return (snapshot.phases["ONE"], snapshot.blocker_class, snapshot.blocker_summary) == (
        "blocked", blocker_class, "ONE needs a person")


@SCHEDULERS
@pytest.mark.parametrize("blocker_class", sorted(STICKY_BLOCKER_CLASSES))
def test_a_plan_error_does_not_hide_a_blocker_that_needs_a_person(tmp_path, blocker_class, scheduler):
    launched, snapshot = _loop(tmp_path, *_bad_plan(tmp_path, blocker_class), max_phases=6, scheduler=scheduler)
    assert launched == []
    assert _held(snapshot, blocker_class)


@pytest.mark.parametrize("dependencies, expected", [
    ({"ONE": (), "FOUR": ()}, ["FOUR"]),
    ({"ONE": (), "TWO": ("ONE",)}, []),
])
def test_other_phases_do_not_change_that(tmp_path, dependencies, expected):
    launched, snapshot = _loop(tmp_path, *_bad_plan(tmp_path, dependencies=dependencies), max_phases=6)
    assert launched == expected
    assert _held(snapshot)


@SCHEDULERS
def test_a_plan_error_still_replaces_a_blocker_that_can_be_repaired(tmp_path, scheduler):
    repo, roadmap, plans = _make(tmp_path, {"ONE": ()}, [("ONE", "blocked")], lane_errors=("ONE",))
    snapshot = reconcile(repo, roadmap)
    assert (snapshot.blocker_class, snapshot.human_required) == ("contract_bug", False)
    launched, _snapshot = _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler)
    assert launched == ["ONE"]


@SCHEDULERS
def test_a_refused_start_does_not_replace_a_blocker_that_needs_a_person(tmp_path, scheduler):
    repo, roadmap, plans = _bad_plan(tmp_path)
    _block(repo, roadmap, "ONE", "dirty_worktree_conflict", "another phase owns a dirty file",
           action="start_gate_refused")
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler)
    assert launched == []
    assert _held(snapshot)


@pytest.mark.parametrize("blocker_class, status", [
    ("account_or_billing_setup", "blocked"), ("stalled_child_observation", "planned"),
])
def test_an_older_planned_event_does_not_clear_a_blocker_that_needs_a_person(tmp_path, blocker_class, status):
    repo, roadmap, _plans = _make(tmp_path, {"ONE": ()}, [])
    plan = write_phase_plan(repo, "ONE", roadmap, body=(
        "## Lanes\n\n### SL-0 - ONE\n- **Owned files**: \n\n"
        "```yaml\nautomation:\n  status: planned\n  human_required: false\n```\n"))
    commit_fixture_paths(repo, "change the plan", plan)
    _block(repo, roadmap, "ONE", blocker_class, "ONE needs a person")
    append_event(repo, LoopEvent(
        timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase="ONE", action="manual_repair",
        status="planned", model="stub", reasoning_effort="medium", source="test",
        **{**event_provenance(roadmap, "ONE"), "phase_sha256": "stale"},
    ))
    assert reconcile(repo, roadmap).phases["ONE"] == status


@SCHEDULERS
@pytest.mark.parametrize("command", [
    ["reopen", "--phase", "ONE"],
    ["reconcile", "--phase", "ONE", "--to-status", "planned", "--force"],
])
def test_a_person_clears_it_with_the_existing_commands(tmp_path, command, scheduler, capsys):
    repo, roadmap, plans = _bad_plan(tmp_path)
    assert _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler)[0] == []
    code = main([*command, "--repo", str(repo), "--roadmap", str(roadmap), "--reason", "signed in", "--allow-dirty"])
    assert code == 0, capsys.readouterr().err
    snapshot = reconcile(repo, roadmap)
    assert (snapshot.phases["ONE"], snapshot.blocker_class) == ("planned", None)
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler)
    assert launched == ["ONE"]
    assert snapshot.phases["ONE"] == "complete"


def test_reconcile_asks_for_force_and_names_the_blocker(tmp_path, capsys):
    repo, roadmap, _plans = _bad_plan(tmp_path)
    code = main(["reconcile", "--phase", "ONE", "--to-status", "planned", "--reason", "signed in",
                 "--allow-dirty", "--repo", str(repo), "--roadmap", str(roadmap)])
    assert code == 2
    assert "cannot recover sticky blocker account_or_billing_setup" in capsys.readouterr().err


def test_it_is_held_again_when_the_sign_in_fails_again(tmp_path):
    repo, roadmap, plans = _bad_plan(tmp_path)
    _record(repo, roadmap, "ONE", "reopened")
    _block(repo, roadmap, "ONE", "account_or_billing_setup", "ONE needs a person")
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans)
    assert launched == []
    assert _held(snapshot)
