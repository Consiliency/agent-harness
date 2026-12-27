"""agent-harness#2824: a ``git push`` that fails in the closeout is recorded, the commit is kept,
and the next run only pushes. Every remote here is a bare repository in ``tmp_path``."""
from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from functools import partial

import pytest

from phase_loop_runtime import runner as R
from phase_loop_runtime.events import read_events
from phase_loop_runtime.reconcile import reconcile
from governed_round_fixtures import ignore_runtime_state
from test_concurrent_blocked_dependencies_2737 import _loop, _make, _record
from test_fab_closeout_crash_safety import (
    _git, _install_governed_panel, _setup_repo, _snapshot, _spy_pushes, _stage_change,
)

SECRET = "https://someone:s3cr3t-token@example.invalid/repo.git"
SCHEDULERS = ("off", "concurrent")


@pytest.fixture
def made(tmp_path):
    """Phases A and B (B needs A), a bare ``origin`` and a second clone of it."""
    repo, roadmap, plans = _make(tmp_path, {"A": (), "B": ("A",)}, ())
    ignore_runtime_state(repo)
    _git(repo, "config", "user.email", "dev@consiliency.ai")
    if _git(repo, "status", "--porcelain"):
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "ignore runtime state")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    _git(repo, "remote", "add", "origin", str(origin))
    branch = _git(repo, "branch", "--show-current")
    _git(repo, "push", "-q", "-u", "origin", branch)
    subprocess.run(["git", "clone", "-q", "-b", branch, str(origin), str(tmp_path / "other")], check=True)
    return repo, roadmap, plans


def _other_pushes(tmp_path, name="other.txt"):
    other = tmp_path / "other"
    _git(other, "config", "user.email", "dev@consiliency.ai")
    _git(other, "config", "user.name", "Dev")
    (other / name).write_text("other\n", encoding="utf-8")
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "other work")
    _git(other, "push", "-q")


def _reject(tmp_path):
    hook = tmp_path / "origin.git" / "hooks" / "pre-receive"
    hook.write_text(f"#!/bin/sh\necho 'refused, see {SECRET}' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    return hook


def _go(tmp_path, made, scheduler="off", mode="push"):
    # Two turns: a serial closeout uses one of its own.
    return _loop(tmp_path, *made, scheduler=scheduler, closeout_mode=mode,
                 replies={"A": ["uncommitted"], "B": ["blocked"]}, max_phases=2)


def _closeouts(repo):
    return [(event["status"], closeout) for event in read_events(repo)
            if (closeout := (event.get("metadata") or {}).get("closeout"))]


def _phase_commits(repo, path="src/a.py"):
    return _git(repo, "log", "--format=%H", "--", path).splitlines()


def _on_remote(tmp_path, commit):
    return bool(subprocess.run(
        ["git", "-C", str(tmp_path / "origin.git"), "branch", "--contains", commit],
        capture_output=True, text=True).stdout.strip())


@pytest.mark.parametrize("scheduler", SCHEDULERS)
@pytest.mark.parametrize("cause", ("moved", "hook"))
def test_a_failed_push_is_recorded_and_keeps_the_commit(tmp_path, made, scheduler, cause):
    repo = made[0]
    _other_pushes(tmp_path) if cause == "moved" else _reject(tmp_path)
    launched, snapshot = _go(tmp_path, made, scheduler)
    assert launched == ["A"], "B needs A, which is not complete"
    (status, closeout), = _closeouts(repo)
    head = _git(repo, "rev-parse", "HEAD")
    assert (status, closeout["closeout_action"], closeout["closeout_refusal_reason"]) == ("blocked", "push_refused", "push_failed")
    assert closeout["closeout_commit"] == head and _phase_commits(repo) == [head]
    assert closeout["push_failure"]["returncode"] == 1
    assert snapshot.phases["A"] == "blocked" and snapshot.human_required
    assert snapshot.blocker_class == "branch_sync_conflict"
    assert head[:12] in snapshot.blocker_summary and "exit code 1" in snapshot.blocker_summary
    assert "s3cr3t" not in json.dumps(read_events(repo)) and "someone:" not in snapshot.blocker_summary


@pytest.mark.parametrize("scheduler", SCHEDULERS)
@pytest.mark.parametrize("integrate", ("merge", "rebase", "pushed by hand"))
def test_the_next_run_pushes_after_a_person_integrated(tmp_path, made, scheduler, integrate):
    repo = made[0]
    _other_pushes(tmp_path)
    _go(tmp_path, made, scheduler)
    before = _closeouts(repo)[-1][1]["closeout_commit"]
    _git(repo, "fetch", "-q")
    _git(repo, *(("rebase", "-q", "@{u}") if integrate == "rebase" else ("merge", "-q", "--no-edit", "@{u}")))
    if integrate == "pushed by hand":
        _git(repo, "push", "-q")
    head = _git(repo, "rev-parse", "HEAD")
    launched, snapshot = _go(tmp_path, made, scheduler)
    assert launched == ["B"], "A is not run again and B may start"
    assert snapshot.phases["A"] == "complete"
    status, closeout = _closeouts(repo)[1]
    assert (status, closeout["closeout_action"], closeout.get("closeout_refusal_reason")) == ("complete", "push", None)
    assert _phase_commits(repo) == [closeout["closeout_commit"]], "one commit only"
    assert (closeout["closeout_commit"] == before) is (integrate != "rebase")
    assert _git(repo, "rev-parse", "HEAD") == head and _on_remote(tmp_path, closeout["closeout_commit"])


@pytest.mark.parametrize("scheduler", SCHEDULERS)
@pytest.mark.parametrize("fetched", (False, True))
def test_the_next_run_without_the_integration_stays_blocked(tmp_path, made, scheduler, fetched):
    repo = made[0]
    _other_pushes(tmp_path)
    _go(tmp_path, made, scheduler)
    head = _git(repo, "rev-parse", "HEAD")
    if fetched:
        _git(repo, "fetch", "-q")
    launched, snapshot = _go(tmp_path, made, scheduler)
    assert launched == [] and snapshot.phases["A"] == "blocked" and snapshot.human_required
    records = _closeouts(repo)
    assert len(records) == 2, "one more try, and no more than one"
    status, closeout = records[1]
    assert (status, closeout["closeout_refusal_reason"], closeout["closeout_commit"]) == ("blocked", "push_failed", head)
    failure = closeout["push_failure"]
    assert (failure.get("returncode"), failure.get("refusal_reason")) == ((None, "behind_upstream") if fetched else (1, None))
    assert _git(repo, "rev-parse", "HEAD") == head
    # and it still recovers
    _git(repo, "pull", "-q", "--no-rebase", "--no-edit")
    launched, snapshot = _go(tmp_path, made, scheduler)
    assert launched == ["B"] and snapshot.phases["A"] == "complete" and _on_remote(tmp_path, head)


def test_the_next_run_pushes_when_the_remote_accepts_again(tmp_path, made):
    repo = made[0]
    hook = _reject(tmp_path)
    _go(tmp_path, made)
    hook.unlink()
    head = _git(repo, "rev-parse", "HEAD")
    _launched, snapshot = _go(tmp_path, made)
    assert snapshot.phases["A"] == "complete" and _on_remote(tmp_path, head) and _phase_commits(repo) == [head]


def test_a_commit_that_left_the_branch_is_not_called_pushed(tmp_path, made):
    repo = made[0]
    _other_pushes(tmp_path)
    _go(tmp_path, made)
    _git(repo, "fetch", "-q")
    _git(repo, "reset", "-q", "--hard", "@{u}")
    launched, snapshot = _go(tmp_path, made)
    assert launched == [] and snapshot.phases["A"] == "blocked"
    assert _closeouts(repo)[-1][1]["push_failure"]["refusal_reason"] == "closeout_commit_not_in_branch"


@pytest.mark.parametrize("scheduler", SCHEDULERS)
@pytest.mark.parametrize("mode", ("manual", "commit"))
def test_other_closeout_modes_do_not_push(tmp_path, made, scheduler, mode):
    repo = made[0]
    hook = _reject(tmp_path)
    _go(tmp_path, made, scheduler)
    hook.unlink()
    head = _git(repo, "rev-parse", "HEAD")
    launched, snapshot = _go(tmp_path, made, scheduler, mode)
    assert launched == [] and snapshot.phases["A"] == "blocked" and len(_closeouts(repo)) == 1
    assert not _on_remote(tmp_path, head)


@pytest.mark.parametrize("scheduler", SCHEDULERS)
def test_a_dry_run_does_not_push(tmp_path, made, scheduler, monkeypatch):
    repo = made[0]
    hook = _reject(tmp_path)
    _go(tmp_path, made, scheduler)
    hook.unlink()
    head = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(R, "run_loop", partial(R.run_loop, dry_run=True))
    launched, snapshot = _go(tmp_path, made, scheduler)
    assert launched == [] and snapshot.phases["A"] == "blocked" and len(_closeouts(repo)) == 1
    assert not _on_remote(tmp_path, head)


def test_a_dirty_tree_refuses_the_second_push(tmp_path, made):
    repo = made[0]
    hook = _reject(tmp_path)
    _go(tmp_path, made)
    hook.unlink()
    (repo / "src" / "a.py").write_text("changed later\n", encoding="utf-8")
    launched, snapshot = _go(tmp_path, made)
    assert launched == [] and snapshot.phases["A"] == "blocked"
    assert _closeouts(repo)[-1][1]["push_failure"]["refusal_reason"] == "post_commit_dirty_worktree"


def test_a_reopened_phase_is_not_pushed_as_the_old_closeout(tmp_path, made):
    repo, roadmap, _plans = made
    _reject(tmp_path)
    _go(tmp_path, made)
    assert R._failed_closeout_push(repo, roadmap, "A") is not None
    _record(repo, roadmap, "A", "reopened")
    assert R._failed_closeout_push(repo, roadmap, "A") is None


def _planned_snapshot(repo, roadmap, path):
    return replace(_snapshot(repo, roadmap), phase_owned_dirty_paths=(path,), dirty_paths=(path,),
                   phases={"A": "awaiting_phase_closeout"}, current_phase="A", closeout_terminal_status="planned")


def test_a_plan_whose_push_failed_is_planned_after_the_next_push(tmp_path, made):
    repo, roadmap, plans = made
    hook = _reject(tmp_path)
    plan = plans["A"]
    plan.write_text(plan.read_text(encoding="utf-8") + "\nMore.\n", encoding="utf-8")
    snapshot = _planned_snapshot(repo, roadmap, str(plan.relative_to(repo)))
    status, event = R._perform_phase_closeout(
        repo, roadmap, "A", snapshot, R.resolve_profile("plan"), action="plan", closeout_mode="push")
    R.append_event(repo, event)
    closeout = event.metadata["closeout"]
    assert (status, closeout["closeout_refusal_reason"]) == ("blocked", "push_failed")
    assert reconcile(repo, roadmap).phases["A"] == "blocked"
    hook.unlink()
    launched, snapshot = _go(tmp_path, made)
    assert _on_remote(tmp_path, closeout["closeout_commit"])
    assert _closeouts(repo)[1][0] == "planned" and launched[0] == "A", "the plan is pushed, then A is executed"


# The FAB path pushes the gated commit itself.


@pytest.fixture
def gated(tmp_path, monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_FAB", "1")
    repo, roadmap = _setup_repo(tmp_path)
    _install_governed_panel(monkeypatch)
    # Only the closeout's push reaches the bare repository; nothing contacts a network.
    _git(repo, "config", f"url.{tmp_path / 'origin.git'}.pushInsteadOf", "git@github.com:testorg/testrepo.git")
    branch = _git(repo, "branch", "--show-current")
    _git(repo, "config", f"branch.{branch}.remote", "origin")
    _git(repo, "config", f"branch.{branch}.merge", "refs/heads/main")
    _stage_change(repo)

    def closeout(failed_push=None):
        status, event = R._perform_phase_closeout(
            repo, roadmap, "CONTRACT", _snapshot(repo, roadmap), R.resolve_profile("execute"),
            action="execute", closeout_mode="push", run_mode="governed", failed_push=failed_push)
        R.append_event(repo, event)
        return status, event.metadata["closeout"], event

    return repo, roadmap, closeout


def test_a_failed_push_of_the_gated_commit_is_recorded_and_done_again(tmp_path, gated, monkeypatch):
    repo, roadmap, closeout = gated
    hook = _reject(tmp_path)
    pushes = _spy_pushes(monkeypatch)
    status, first, event = closeout()
    head = _git(repo, "rev-parse", "HEAD")
    assert (status, first["closeout_action"], first["closeout_refusal_reason"]) == ("blocked", "push_refused", "push_failed")
    assert first["closeout_commit"] == head and first["push_failure"]["source"] == "gated_commit"
    assert first["fab_run_id"] and event.blocker["human_required"]
    assert "s3cr3t" not in json.dumps(read_events(repo))
    earlier = R._failed_closeout_push(repo, roadmap, "CONTRACT")
    hook.unlink()
    status, second, _event = closeout(earlier)
    assert (status, second["closeout_action"], second["fab_run_id"]) == ("complete", "push", first["fab_run_id"])
    assert _on_remote(tmp_path, head) and _git(repo, "rev-parse", "HEAD") == head
    assert [args[-1].split(":")[0] for args in pushes] == [head, head]


def test_a_merge_of_the_gated_commit_is_left_to_the_person(tmp_path, gated, monkeypatch):
    repo, roadmap, closeout = gated
    subprocess.run(["git", "clone", "-q", "-b", "main", str(tmp_path / "origin.git"), str(tmp_path / "other")], check=True)
    _other_pushes(tmp_path)
    status, first, _event = closeout()
    assert (status, first["closeout_refusal_reason"]) == ("blocked", "push_failed")
    _git(repo, "fetch", "-q", "fetchsrc", "main:refs/remotes/origin/main")
    _git(repo, "merge", "-q", "--no-edit", "origin/main")
    pushes = _spy_pushes(monkeypatch)
    status, second, _event = closeout(R._failed_closeout_push(repo, roadmap, "CONTRACT"))
    assert (status, second["push_failure"]["refusal_reason"], pushes) == ("blocked", "behind_upstream", [])
    _git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    status, third, _event = closeout(R._failed_closeout_push(repo, roadmap, "CONTRACT"))
    assert (status, third["closeout_action"], third["closeout_commit"]) == ("complete", "push", first["closeout_commit"])
    assert pushes == []
