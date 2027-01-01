"""agent-harness#2824: a ``git push`` that fails in the closeout is recorded, the commit is kept,
and the next run only pushes. Every remote here is a bare repository in ``tmp_path``."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import pytest

from phase_loop_runtime import runner as R
from phase_loop_runtime.events import event_path, read_events
from phase_loop_runtime.git_topology import attach_git_topology
from phase_loop_runtime.handoff import write_tui_handoff
from phase_loop_runtime.reconcile import reconcile
from phase_loop_runtime.render import render_status
from governed_round_fixtures import ignore_runtime_state
from test_concurrent_blocked_dependencies_2737 import _loop, _make, _record
from test_fab_closeout_crash_safety import (
    _git, _install_governed_panel, _setup_repo, _snapshot, _spy_pushes, _stage_change,
)

SECRET = "https://someone:s3cr3t-token@example.invalid/repo.git"
SCHEDULERS = ("off", "concurrent")


@pytest.fixture(autouse=True)
def _no_pull_request(monkeypatch):
    """Events and the handoff name the pull request that CI runs for; its branch can have any name."""
    for name in ("PHASE_LOOP_PR_HEAD_REF", "PHASE_LOOP_PR_BASE_REF", "PHASE_LOOP_PR_URL",
                 "GITHUB_HEAD_REF", "GITHUB_BASE_REF"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def made(tmp_path):
    """Phases A and B (B needs A), a bare ``origin`` and a second clone of it."""
    repo, roadmap, plans = _make(tmp_path, {"A": (), "B": ("A",)}, ())
    _with_origin(tmp_path, repo)
    return repo, roadmap, plans


def _with_origin(tmp_path, repo):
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
    time.sleep(1.1)  # The log keeps whole seconds: a second event within one second counts as a repeat.
    launched, snapshot = _go(tmp_path, made)
    assert launched == [] and snapshot.phases["A"] == "blocked"
    assert _closeouts(repo)[-1][1]["push_failure"]["refusal_reason"] == "post_commit_dirty_worktree"
    assert snapshot.required_human_inputs[0].startswith("Commit, move or ignore the uncommitted files")
    _git(repo, "checkout", "--", "src/a.py")
    launched, snapshot = _go(tmp_path, made)
    assert "A" not in launched and snapshot.phases["A"] == "complete"


@pytest.mark.parametrize("cause", ("no upstream", "detached HEAD"))
def test_without_a_push_target_the_second_push_is_refused_and_the_text_leads_out(tmp_path, made, cause):
    repo = made[0]
    hook = _reject(tmp_path)
    _go(tmp_path, made)
    hook.unlink()
    branch = _git(repo, "symbolic-ref", "--short", "HEAD")
    _git(repo, *(("branch", "--unset-upstream") if cause == "no upstream" else ("checkout", "-q", "--detach")))
    time.sleep(1.1)  # The log keeps whole seconds: a second event within one second counts as a repeat.
    launched, snapshot = _go(tmp_path, made)
    assert launched == [] and snapshot.phases["A"] == "blocked"
    assert _closeouts(repo)[-1][1]["push_failure"]["refusal_reason"] == "missing_push_target"
    assert snapshot.required_human_inputs[0] == (
        "Check out the phase's branch if HEAD is detached. If the branch has no upstream, push it with "
        "`git push -u <remote> <branch>`. Then run `phase-loop run` again.")
    _git(repo, *(("push", "-q", "-u", "origin", branch) if cause == "no upstream" else ("checkout", "-q", branch)))
    launched, snapshot = _go(tmp_path, made)
    assert "A" not in launched and snapshot.phases["A"] == "complete"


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


def _hold_back(repo, roadmap, commit):
    """What the runner writes down for a commit to which a Git hook added a file."""
    event_path(repo).parent.mkdir(exist_ok=True)
    with event_path(repo).open("a", encoding="utf-8") as file:
        file.write(json.dumps({
            "timestamp": "2026-01-01T00:00:00Z", "repo": str(repo), "roadmap": str(roadmap), "phase": "OTHER",
            "action": "execute", "status": "blocked", "metadata": {"closeout": {"commit_held_back": commit}}}) + "\n")


@pytest.mark.parametrize("when", ["first push", "second push"])
def test_a_gated_commit_is_not_pushed_with_one_that_waits_for_a_person(tmp_path, gated, monkeypatch, when):
    repo, roadmap, closeout = gated
    pushes = _spy_pushes(monkeypatch)
    before = _git(repo, "rev-parse", "HEAD")
    if when == "second push":
        hook = _reject(tmp_path)
        assert closeout()[1]["closeout_refusal_reason"] == "push_failed"
        hook.unlink()
        pushes.clear()
    _hold_back(repo, roadmap, before)
    status, record, event = closeout(R._failed_closeout_push(repo, roadmap, "CONTRACT"))
    assert (status, record["push_failure"]["refusal_reason"], pushes) == ("blocked", R.COMMIT_HELD_BACK_REASON, [])
    assert event.blocker["human_required"]


def test_a_refused_second_push_does_not_stop_an_independent_phase(tmp_path, monkeypatch):
    """The concurrent scheduler gives A its turn first when only one other phase is ready."""
    repo, roadmap, plans = made = _make(tmp_path, {"A": (), "C": ()}, ())
    _with_origin(tmp_path, repo)
    _reject(tmp_path)
    with monkeypatch.context() as only_a:
        only_a.setattr(R, "run_loop", partial(R.run_loop, phase="A"))
        assert _go(tmp_path, made)[0] == ["A"]
    for tries, expected in ((2, ["C"]), (3, [])):
        launched, _after = _loop(tmp_path, repo, roadmap, plans, closeout_mode="push", max_phases=4)
        assert launched == expected
        assert len(_closeouts(repo)) == tries, "one more try per run"
    assert reconcile(repo, roadmap).phases == {"A": "blocked", "C": "complete"}


def test_the_output_after_a_failed_push_is_about_the_push(tmp_path, made):
    repo, roadmap, _plans = made
    _other_pushes(tmp_path)
    _launched, snapshot = _go(tmp_path, made)
    first_step = snapshot.required_human_inputs[0]
    assert first_step.startswith("Run the push by hand")
    for shown in (snapshot, reconcile(repo, roadmap)):
        assert not (shown.dirty_paths or shown.phase_owned_dirty_paths or shown.phase_owned_dirty)
        text = render_status(attach_git_topology(repo, shown))
        assert f"Next action: {first_step}" in text and "Working tree: clean" in text
        assert "Phase-owned dirty: no" in text and "src/a.py" not in text and "dirty_worktree" not in text
        assert shown.terminal_summary["terminal_blocker"]["blocker_class"] == "branch_sync_conflict"
        assert "Preserve the verified" not in text
    handoff = write_tui_handoff(repo, roadmap, reconcile(repo, roadmap), action="run").read_text(encoding="utf-8")
    assert f"[`branch_sync_conflict`] {first_step}" in handoff
    assert handoff.split("## Required Action")[1].strip().startswith(first_step)
    assert "worktree clean" in handoff and "Dirty Path Classification" not in handoff
    assert "release" not in handoff and "git fetch origin main" not in handoff and "- dirty paths:" not in handoff
    (repo / "src" / "a.py").write_text("changed later\n", encoding="utf-8")
    handoff = write_tui_handoff(repo, roadmap, reconcile(repo, roadmap), action="run").read_text(encoding="utf-8")
    assert "uncommitted changes in the worktree" in handoff and "worktree clean" not in handoff


def test_another_blocker_after_the_failed_push_keeps_its_own_advice_and_is_not_pushed(tmp_path, made):
    repo, roadmap, _plans = made
    hook = _reject(tmp_path)
    _go(tmp_path, made)
    hook.unlink()
    head = _git(repo, "rev-parse", "HEAD")
    _record(repo, roadmap, "A", "blocked-human", ("src/a.py",))
    launched, snapshot = _go(tmp_path, made)
    assert (launched, snapshot.blocker_class, len(_closeouts(repo))) == ([], "admin_approval", 1)
    assert not _on_remote(tmp_path, head)
    assert snapshot.dirty_paths == ("src/a.py",) and "next_action" not in snapshot.terminal_summary


def test_a_release_blocker_keeps_the_release_advice(tmp_path, made):
    repo, roadmap, _plans = made
    snapshot = replace(
        _snapshot(repo, roadmap), phases={"A": "blocked"}, current_phase="A", human_required=True, dirty_paths=(),
        blocker_class="branch_sync_conflict", required_human_inputs=("fetch",),
        closeout_summary={"closeout_action": "push_refused", "closeout_refusal_reason": "behind_upstream", "closeout_commit": "1" * 40})
    handoff = write_tui_handoff(repo, roadmap, snapshot, action="run").read_text(encoding="utf-8")
    assert "Align the target branch with its upstream" in handoff and "git fetch origin main" in handoff
    # the same when the failed push belongs to another phase
    other = dict(snapshot.closeout_summary, closeout_refusal_reason="push_failed", phase="B")
    handoff = write_tui_handoff(repo, roadmap, replace(snapshot, closeout_summary=other), action="run").read_text(encoding="utf-8")
    assert "Align the target branch with its upstream" in handoff


def test_the_same_alias_in_another_roadmap_is_not_the_failed_push(tmp_path, made):
    repo, roadmap, _plans = made
    _reject(tmp_path)
    _go(tmp_path, made)
    other = roadmap.with_name("phase-plans-v2.md")
    other.write_bytes(roadmap.read_bytes())
    assert R._failed_closeout_push(repo, roadmap, "A") is not None
    assert R._failed_closeout_push(repo, other, "A") is None
    _record(repo, other, "A", "reopened")
    assert R._failed_closeout_push(repo, roadmap, "A") is not None


def test_a_failed_commit_stays_a_failed_commit_when_the_push_fails_too(tmp_path, made):
    repo, roadmap, _plans = made
    _other_pushes(tmp_path)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    # The hook refuses and cleans up, so the closeout's own check allows the push.
    hook.write_text("#!/bin/sh\ngit reset -q --hard\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "a.py").write_text("done\n", encoding="utf-8")
    snapshot = replace(_planned_snapshot(repo, roadmap, "src/a.py"), closeout_terminal_status="complete")
    status, event = R._perform_phase_closeout(
        repo, roadmap, "A", snapshot, R.resolve_profile("execute"), action="execute", closeout_mode="push")
    R.append_event(repo, event)
    closeout = event.metadata["closeout"]
    assert closeout["push_failure"]["returncode"] == 1 and _git(repo, "rev-parse", "HEAD") == head
    assert (status, closeout["closeout_action"]) == ("awaiting_phase_closeout", "commit_failed")
    assert "closeout_commit" not in closeout and "closeout_refusal_reason" not in closeout
    assert event.blocker["blocker_class"] == "dirty_worktree_conflict"
    assert R._failed_closeout_push(repo, roadmap, "A") is None


def test_an_earlier_block_wins_over_the_failed_push(tmp_path, made, monkeypatch):
    """The evidence audit blocks after the commit, and the push is tried anyway."""
    repo, roadmap, _plans = made
    _other_pushes(tmp_path)
    monkeypatch.setattr(R, "roadmap_closeout_evidence_audit_enabled", lambda _roadmap: True)
    monkeypatch.setattr(R, "audit_closeout_evidence", lambda *_args: SimpleNamespace(
        audit_status="drift_detected", matched_claims=(), unmatched_claims=("src/x.py",)))
    _loop(tmp_path, *made, scheduler="off", closeout_mode="push", replies={"A": ["uncommitted"]}, max_phases=1)
    (status, closeout), = _closeouts(repo)
    assert (status, closeout["closeout_refusal_reason"]) == ("blocked", "push_failed")
    assert "status_after_push" not in closeout["push_failure"]
    blocker, = [event["blocker"] for event in read_events(repo) if (event.get("metadata") or {}).get("closeout")]
    assert blocker["blocker_class"] == "closeout_evidence_drift" and "push" not in blocker["blocker_summary"]
    assert "Run the push by hand" not in str(reconcile(repo, roadmap).terminal_summary)


@pytest.mark.parametrize("change", ("amend", "squash"))
def test_a_replaced_gated_commit_is_finished_by_the_named_command(tmp_path, gated, change):
    repo, roadmap, closeout = gated
    hook = _reject(tmp_path)
    _status, first, event = closeout()
    command = "phase-loop reconcile --phase CONTRACT --closeout-commit <sha> --verification-status passed"
    assert command in event.blocker["required_human_inputs"][-1]
    hook.unlink()
    if change == "squash":
        (repo / "more.txt").write_text("more\n", encoding="utf-8")
        _git(repo, "add", "more.txt")
    _git(repo, "commit", "-q", "--amend", "-m", "another message")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    _git(repo, "fetch", "-q", "fetchsrc", "main:refs/remotes/origin/main")
    status, second, event = closeout(R._failed_closeout_push(repo, roadmap, "CONTRACT"))
    assert (status, second["push_failure"]["refusal_reason"]) == ("blocked", "behind_upstream")
    assert command in event.blocker["required_human_inputs"][-1]
    done = subprocess.run(
        [sys.executable, "-m", "phase_loop_runtime.cli", *command.replace("<sha>", head).split()[1:],
         "--repo", str(repo), "--roadmap", str(roadmap)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert reconcile(repo, roadmap).phases["CONTRACT"] == "complete"
