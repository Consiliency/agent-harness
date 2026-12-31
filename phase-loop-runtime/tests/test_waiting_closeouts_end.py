"""A plan step whose closeout made its commit does not wait for that commit any more. Every launch is stubbed."""
from __future__ import annotations

import json

import pytest

from phase_loop_runtime import reconcile as reconcile_module
from phase_loop_runtime import runner
from phase_loop_runtime.events import event_path, read_events
from phase_loop_runtime.reconcile import reconcile
from test_commits_within_the_limits import _amend_the_roadmap, _new_plan, _without_a_plan
from test_concurrent_blocked_dependencies_2737 import _loop
from test_repair_write_limits import _during_each_launch, _head, _one_run, _with_bundle
from test_runner_verification_wins import _git
from test_stale_verified_report_2789 import SCHEDULERS

OWN = "src/one.py"


def _planning(tmp_path, monkeypatch):
    made = repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    return made, lambda: _new_plan(repo, roadmap, plans, owns=OWN)


def _goes_on(tmp_path, monkeypatch, made, scheduler, planner):
    """The phase is planned again if its plan is out of date, and then executed."""
    before, seen = len(read_events(made[0])), []
    with monkeypatch.context() as patch:
        _during_each_launch(patch, planner)
        for _run in range(3):
            seen.append(_one_run(tmp_path, made, scheduler, leaves=OWN, replies=[
                "complete" if seen and seen[-1] == "planned" else "planned"])[1].phases["ONE"])
            if seen[-1] == "complete":
                break
    assert seen[-1] == "complete", seen
    assert not [event for event in read_events(made[0])[before:]
                if ((event.get("metadata") or {}).get("closeout") or {}).get("closeout_action") == "commit_failed"]


@SCHEDULERS
@pytest.mark.parametrize("mode", ["commit", "push"])
def test_a_new_plan_committed_within_the_second_of_the_start_is_planned(tmp_path, monkeypatch, scheduler, mode):
    """The run writes ``planned`` when it starts, because the phase has a plan, and again after the commit."""
    made = repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "execution", owns=OWN)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    before = _head(repo)
    with monkeypatch.context() as patch:
        _during_each_launch(patch, lambda: _new_plan(repo, roadmap, plans, owns=f"{OWN}`, `src/more.py"))
        patch.setattr(runner, "utc_now", lambda: "2026-01-01T00:00:00Z")
        snapshot = _loop(tmp_path, *made, scheduler=scheduler, max_phases=1, closeout_mode=mode, force_replan=True,
                         replies={"ONE": ["planned"]})[1]
    assert _head(repo) != before
    assert snapshot.phases["ONE"] == reconcile(repo, roadmap).phases["ONE"] == "planned"
    assert _one_run(tmp_path, made, scheduler, leaves=OWN, replies=["complete"])[1].phases["ONE"] == "complete"


def _committed_repair(tmp_path, monkeypatch, scheduler):
    """The runner commits verified work of a repair. The phase is then executed from its plan."""
    made = repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "repair", owns=OWN)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    assert _one_run(tmp_path, made, scheduler, leaves=OWN, replies=["uncommitted"])[1].phases["ONE"] == "planned"
    assert _git(repo, "show", f"HEAD:{OWN}") == "done"
    return made, lambda: _new_plan(repo, roadmap, plans, owns=OWN)


@SCHEDULERS
def test_a_committed_repair_is_planned_again_after_the_roadmap_changed(tmp_path, monkeypatch, scheduler):
    made, planner = _committed_repair(tmp_path, monkeypatch, scheduler)
    _amend_the_roadmap(*made[:2])
    assert reconcile(*made[:2]).phases["ONE"] == "unplanned"
    planned = [event for event in read_events(made[0]) if reconcile_module._committed_a_plan_step(event)][-1]
    _goes_on(tmp_path, monkeypatch, made, scheduler, planner)
    with event_path(made[0]).open("a", encoding="utf-8") as file:
        file.write(json.dumps({**planned, "timestamp": "2099-01-01T00:00:00Z"}) + "\n")
    assert reconcile(*made[:2]).phases["ONE"] == "complete", "only a phase that waits is changed"


@SCHEDULERS
def test_a_plan_step_that_waited_while_the_roadmap_changed_is_planned_again(tmp_path, monkeypatch, scheduler):
    """Its commit is made after the change, and its plan is for the old roadmap."""
    made, planner = _planning(tmp_path, monkeypatch)
    hook = made[0] / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    with monkeypatch.context() as patch:
        _during_each_launch(patch, planner)
        assert _one_run(tmp_path, made, scheduler, replies=["planned"])[1].phases["ONE"] == "awaiting_phase_closeout"
    hook.unlink()
    _git(made[0], "reset", "-q")
    _amend_the_roadmap(*made[:2])
    waiting = read_events(made[0])[-1]
    with event_path(made[0]).open("a", encoding="utf-8") as file:
        file.write(json.dumps({**waiting, "status": "planned", "action": "run", "metadata": {}}) + "\n")
    assert reconcile(*made[:2]).phases["ONE"] == "awaiting_phase_closeout", "its commit is still to be made"
    _goes_on(tmp_path, monkeypatch, made, scheduler, planner)


@SCHEDULERS
def test_a_phase_that_an_earlier_release_left_hanging_goes_on(tmp_path, monkeypatch, scheduler):
    """That release tried the commit again and again, and wrote down each try."""
    made, planner = _committed_repair(tmp_path, monkeypatch, scheduler)
    _amend_the_roadmap(*made[:2])
    with monkeypatch.context() as patch:
        patch.setattr(reconcile_module, "_committed_a_plan_step", lambda _event: False)
        patch.setattr(runner, "_closeout_nothing_staged", lambda *_args: False)
        for _run in range(2):
            assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "awaiting_phase_closeout"
    assert read_events(made[0])[-1]["metadata"]["closeout"]["closeout_action"] == "commit_failed"
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "unplanned"
    _goes_on(tmp_path, monkeypatch, made, scheduler, planner)
