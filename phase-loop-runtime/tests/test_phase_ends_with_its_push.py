"""A phase whose push failed is not called complete before its newer work is done and its commit is pushed.
Every remote is a bare repository in ``tmp_path``, and every launch is stubbed."""
from __future__ import annotations

import time
from dataclasses import replace
from functools import partial

import pytest

from phase_loop_runtime import runner as R
from phase_loop_runtime.cli import main
from phase_loop_runtime.reconcile import reconcile
from phase_loop_test_utils import commit_fixture_paths, write_phase_plan
from test_closeout_push_failed_2824 import (
    SCHEDULERS, _closeouts, _on_remote, _other_pushes, _planned_snapshot, _reject, _with_origin)
from test_concurrent_blocked_dependencies_2737 import _loop, _make, _record
from test_fab_closeout_crash_safety import _git

OWN = "src/a.py"


@pytest.fixture
def made(tmp_path):
    made = _make(tmp_path, {"A": ()}, ())
    _with_origin(tmp_path, made[0])
    return made


def _go(tmp_path, made, reply, scheduler="off", mode="push", max_phases=1, **options):
    time.sleep(1.1)  # The log keeps whole seconds: a second event within one second counts as a repeat.
    launched, snapshot = _loop(tmp_path, *made, scheduler=scheduler, closeout_mode=mode, replies={"A": [reply] * 2}, max_phases=max_phases, **options)
    return launched, snapshot


def _failed_push(tmp_path, made, scheduler="off"):
    """A's commit is made, and the remote refuses it once."""
    hook = _reject(tmp_path)
    launched, snapshot = _go(tmp_path, made, "uncommitted", scheduler)
    hook.unlink()
    commit = _git(made[0], "rev-parse", "HEAD")
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == (["A"], "blocked", False)
    return commit


def _note(repo):
    """A person's own local commit."""
    (repo / "notes.txt").write_text("mine\n", encoding="utf-8")
    commit_fixture_paths(repo, "a person's commit", repo / "notes.txt")
    return _git(repo, "rev-parse", "HEAD")


def _reopen(repo, roadmap):
    assert main(["reopen", "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "A", "--reason", "why"]) == 0


def _amend(repo, roadmap):
    """A's section asks for more, so A has work again."""
    roadmap.write_text(roadmap.read_text(encoding="utf-8").replace("(A)\n", "(A)\nOne more thing.\n", 1), encoding="utf-8")
    (repo / OWN).write_text("not yet\n", encoding="utf-8")
    plan = write_phase_plan(repo, "A", roadmap, owned_files=(OWN,))
    commit_fixture_paths(repo, "A has more to do", roadmap, plan, repo / OWN)


@pytest.mark.parametrize("scheduler", SCHEDULERS)
def test_a_newer_stop_of_the_same_class_is_not_the_failed_push(tmp_path, made, scheduler):
    repo, roadmap, _plans = made
    _failed_push(tmp_path, made, scheduler)
    _amend(repo, roadmap)
    launched, stop = _go(tmp_path, made, "remote-moved", scheduler)
    assert (launched, stop.phases["A"], stop.blocker_class) == (["A"], "blocked", "branch_sync_conflict")
    launched, snapshot = _go(tmp_path, made, "uncommitted", scheduler)
    assert (launched, snapshot.phases["A"], snapshot.blocker_summary) == ([], "blocked", stop.blocker_summary)
    assert not _on_remote(tmp_path, _git(repo, "rev-parse", "HEAD"))
    _reopen(repo, roadmap)
    launched, snapshot = _go(tmp_path, made, "uncommitted", scheduler)
    assert (launched, snapshot.phases["A"], (repo / OWN).read_text(encoding="utf-8")) == (["A"], "complete", "done\n")
    assert _on_remote(tmp_path, _git(repo, "rev-parse", "HEAD"))


@pytest.mark.parametrize("scheduler", SCHEDULERS)
def test_the_push_is_done_if_the_newer_stop_no_longer_counts(tmp_path, made, scheduler):
    """A person takes the amended section back, so the failed push is what A waits for again."""
    repo, roadmap, _plans = made
    _failed_push(tmp_path, made, scheduler)
    _amend(repo, roadmap)
    _go(tmp_path, made, "remote-moved", scheduler)
    _git(repo, "revert", "--no-edit", "HEAD")
    assert "but `git push`" in reconcile(repo, roadmap).blocker_summary
    launched, snapshot = _go(tmp_path, made, "uncommitted", scheduler)
    assert (launched, snapshot.phases["A"]) == ([], "complete")
    assert _on_remote(tmp_path, _git(repo, "rev-parse", "HEAD"))


def _another_stop(tmp_path, made, stop):
    repo, roadmap, _plans = made
    time.sleep(1.1)
    if stop != "none":
        _record(repo, roadmap, "A", stop)
    if stop != "blocked":  # this one needs no person: the next run repairs the phase
        _reopen(repo, roadmap)


@pytest.mark.parametrize("scheduler", SCHEDULERS)
@pytest.mark.parametrize("stop", ("none", "blocked-human", "blocked"))
def test_a_phase_without_a_new_commit_pushes_its_earlier_one(tmp_path, made, scheduler, stop):
    commit = _failed_push(tmp_path, made, scheduler)
    _another_stop(tmp_path, made, stop)
    launched, snapshot = _go(tmp_path, made, "complete", scheduler)
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == (["A"], "complete", True)
    status, closeout = _closeouts(made[0])[-1]
    assert (status, closeout["closeout_action"], closeout["closeout_commit"]) == ("complete", "push", commit)


@pytest.mark.parametrize("scheduler", SCHEDULERS)
def test_a_push_that_fails_again_stops_the_phase_and_is_done_by_a_later_run(tmp_path, made, scheduler):
    commit = _failed_push(tmp_path, made, scheduler)
    _another_stop(tmp_path, made, "blocked-human")
    hook = _reject(tmp_path)
    launched, snapshot = _go(tmp_path, made, "complete", scheduler)
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == (["A"], "blocked", False)
    assert commit[:12] in snapshot.blocker_summary and snapshot.required_human_inputs[0].startswith("Run the push by hand")
    hook.unlink()
    launched, snapshot = _go(tmp_path, made, "complete", scheduler)
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == ([], "complete", True)


@pytest.mark.parametrize("scheduler", SCHEDULERS)
@pytest.mark.parametrize("mode", ("manual", "commit"))
def test_other_modes_still_push_nothing(tmp_path, made, scheduler, mode):
    commit = _failed_push(tmp_path, made, scheduler)
    _another_stop(tmp_path, made, "blocked-human")
    launched, snapshot = _go(tmp_path, made, "complete", scheduler, mode)
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == (["A"], "complete", False)
    assert len(_closeouts(made[0])) == 1


@pytest.mark.parametrize("person", ("took the commit out", "pushed it", "pushed it after a rebase"))
def test_nothing_more_is_pushed_if_the_earlier_commit_no_longer_waits(tmp_path, made, person):
    """The branch has another local commit of a person. It stays local."""
    repo, _roadmap, _plans = made
    _failed_push(tmp_path, made)
    if person == "took the commit out":
        _git(repo, "reset", "-q", "--hard", "HEAD^")
    else:
        if "rebase" in person:
            _other_pushes(tmp_path)
            _git(repo, "fetch", "-q")
            _git(repo, "rebase", "-q", "@{u}")
        _git(repo, "push", "-q")
    note = _note(repo)
    _another_stop(tmp_path, made, "blocked-human")
    launched, snapshot = _go(tmp_path, made, "complete")
    assert (launched, snapshot.phases["A"], len(_closeouts(repo))) == (["A"], "complete", 1)
    assert not _on_remote(tmp_path, note)


def _merged(tmp_path, made, how="merge"):
    """A's push fails on a feature branch and the next run pushes it. Then its pull request is merged and the
    remote branch is deleted."""
    repo = made[0]
    base = _git(repo, "branch", "--show-current")
    _git(repo, "switch", "-q", "-c", "feature")
    _git(repo, "push", "-q", "-u", "origin", "feature")
    commit = _failed_push(tmp_path, made)
    launched, snapshot = _go(tmp_path, made, "complete")
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == ([], "complete", True)
    other = tmp_path / "other"
    _git(other, "config", "user.email", "dev@consiliency.ai")
    _git(other, "config", "user.name", "Dev")
    _git(other, "fetch", "-q")
    if how == "squash":
        _git(other, "merge", "-q", "--squash", "origin/feature")
        _git(other, "commit", "-q", "-m", "squashed")
    else:
        _git(other, "merge", "-q", "--no-ff", "--no-edit", "origin/feature")
    _git(other, "push", "-q")
    _git(other, "push", "-q", "origin", "--delete", "feature")
    _git(repo, "fetch", "-q", "--prune")
    assert _on_remote(tmp_path, commit) is (how == "merge")
    return base


@pytest.mark.parametrize("again", ("reopen", "amend"))
@pytest.mark.parametrize("branch, how", (("base", "merge"), ("next", "merge"), ("feature", "merge"), ("feature", "squash")))
def test_a_commit_that_was_pushed_and_merged_does_not_count_again(tmp_path, made, branch, how, again):
    """A person has a local commit on the main branch, on a new branch without an upstream or on the old one."""
    repo, roadmap, _plans = made
    base = _merged(tmp_path, made, how)
    if branch != "feature":
        _git(repo, "switch", "-q", base)
        _git(repo, "merge", "-q", "--ff-only", f"origin/{base}")
    if branch == "next":
        _git(repo, "switch", "-q", "-c", "next", "--no-track")
    note = _note(repo)
    _reopen(repo, roadmap) if again == "reopen" else _amend(repo, roadmap)
    launched, snapshot = _go(tmp_path, made, "complete")
    assert (launched, snapshot.phases["A"], len(_closeouts(repo))) == (["A"], "complete", 2)
    assert not _on_remote(tmp_path, note)


@pytest.mark.parametrize("scheduler", SCHEDULERS)
def test_new_work_on_a_branch_without_an_upstream_still_ends_complete(tmp_path, made, scheduler):
    repo, roadmap, _plans = made
    base = _merged(tmp_path, made)
    _git(repo, "switch", "-q", base)
    _git(repo, "merge", "-q", "--ff-only", f"origin/{base}")
    _git(repo, "switch", "-q", "-c", "next", "--no-track")
    _amend(repo, roadmap)
    launched, snapshot = _go(tmp_path, made, "uncommitted", scheduler)
    assert (launched, snapshot.phases["A"], snapshot.blocker_summary) == (["A"], "complete", None)
    status, closeout = _closeouts(repo)[-1]
    assert (status, closeout["closeout_refusal_reason"], closeout["closeout_commit"]) == (
        "complete", "missing_push_target", _git(repo, "rev-parse", "HEAD"))


@pytest.mark.parametrize("scheduler", SCHEDULERS)
def test_a_commit_that_a_person_pushed_to_another_branch_does_not_wait(tmp_path, made, scheduler):
    repo, roadmap, _plans = made
    commit = _failed_push(tmp_path, made, scheduler)
    _git(repo, "switch", "-q", "-c", "pr")
    _git(repo, "push", "-q", "-u", "origin", "pr")
    assert _on_remote(tmp_path, commit)
    note = _note(repo)
    _reopen(repo, roadmap)
    launched, snapshot = _go(tmp_path, made, "complete", scheduler)
    assert (launched, snapshot.phases["A"], len(_closeouts(repo))) == (["A"], "complete", 1)
    assert not _on_remote(tmp_path, note)


@pytest.mark.parametrize("scheduler", SCHEDULERS)
@pytest.mark.parametrize("person", ("keeps it", "moves it away"))
def test_other_local_commits_after_the_earlier_one_stop_the_phase(tmp_path, made, scheduler, person):
    repo, roadmap, _plans = made
    commit = _failed_push(tmp_path, made, scheduler)
    note = _note(repo)
    _reopen(repo, roadmap)
    launched, snapshot = _go(tmp_path, made, "complete", scheduler)
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == (["A"], "blocked", False)
    assert commit[:12] in snapshot.blocker_summary and "other local commits" in snapshot.required_human_inputs[0]
    if person == "moves it away":
        _git(repo, "branch", "mine")
        _git(repo, "reset", "-q", "--hard", "HEAD^")
    launched, snapshot = _go(tmp_path, made, "complete", scheduler)
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == ([], "complete", True)
    assert _on_remote(tmp_path, note) is (person == "keeps it")


@pytest.mark.parametrize("scheduler", SCHEDULERS)
def test_the_stop_for_other_local_commits_lasts_for_the_whole_run(tmp_path, made, scheduler):
    """The phase was blocked with a failed push when the run began, so the run could have tried that push too."""
    repo = made[0]
    commit = _failed_push(tmp_path, made, scheduler)
    _note(repo)
    _another_stop(tmp_path, made, "blocked")
    launched, snapshot = _go(tmp_path, made, "complete", scheduler, max_phases=3)
    assert (launched, snapshot.phases["A"], len(_closeouts(repo))) == (["A"], "blocked", 2)
    assert not _on_remote(tmp_path, commit)


def test_a_run_that_leaves_only_disposable_files_does_not_settle_the_push(tmp_path, made):
    """Its closeout names HEAD as the commit, but pushes nothing."""
    repo, roadmap, plans = made
    commit = _failed_push(tmp_path, made)
    with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
        exclude.write("\nbuild/\n")
    (repo / "build").mkdir()
    (repo / "build" / "out.txt").write_text("byproduct\n", encoding="utf-8")
    snapshot = replace(
        _planned_snapshot(repo, roadmap, plans["A"].relative_to(repo).as_posix()), dirty_paths=("build/out.txt",),
        phase_owned_dirty=False, phase_owned_dirty_paths=(), closeout_terminal_status="complete")
    status, event = R._perform_phase_closeout(
        repo, roadmap, "A", snapshot, R.resolve_profile("execute"), action="execute", closeout_mode="push")
    R.append_event(repo, event)
    closeout = event.metadata["closeout"]
    assert (status, closeout["closeout_action"], closeout["closeout_commit"]) == ("complete", "noop_disposable_only", commit)
    assert R._commit_left_behind(repo, roadmap, "A")["closeout_commit"] == commit


def test_the_phase_is_complete_also_if_the_earlier_commit_was_its_plan(tmp_path, made):
    repo, roadmap, plans = made
    hook = _reject(tmp_path)
    plan = plans["A"].relative_to(repo).as_posix()
    plans["A"].write_text(plans["A"].read_text(encoding="utf-8") + "\nMore.\n", encoding="utf-8")
    status, event = R._perform_phase_closeout(
        repo, roadmap, "A", _planned_snapshot(repo, roadmap, plan), R.resolve_profile("plan"), action="plan", closeout_mode="push")
    R.append_event(repo, event)
    hook.unlink()
    commit = _git(repo, "rev-parse", "HEAD")
    assert (status, event.metadata["closeout"]["push_failure"]["status_after_push"]) == ("blocked", "planned")
    _another_stop(tmp_path, made, "none")
    launched, snapshot = _go(tmp_path, made, "complete")
    assert (launched, snapshot.phases["A"], _on_remote(tmp_path, commit)) == (["A"], "complete", True)


def test_the_failed_push_of_another_roadmap_or_phase_does_not_count(tmp_path, made):
    repo, roadmap, _plans = made
    _failed_push(tmp_path, made)
    other = roadmap.with_name("phase-plans-v2.md")
    other.write_bytes(roadmap.read_bytes())
    assert R._commit_left_behind(repo, roadmap, "a") is not None
    assert R._commit_left_behind(repo, roadmap, "B") is None and R._commit_left_behind(repo, other, "A") is None


def test_a_dry_run_pushes_nothing(tmp_path, made, monkeypatch):
    commit = _failed_push(tmp_path, made)
    _another_stop(tmp_path, made, "blocked-human")
    monkeypatch.setattr(R, "run_loop", partial(R.run_loop, dry_run=True))
    _go(tmp_path, made, "complete")
    assert not _on_remote(tmp_path, commit) and len(_closeouts(made[0])) == 1
