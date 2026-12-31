"""The runner's own check of a launch decides its closeout.
Every launch is stubbed; the check is the plan's real ``## Verification`` command."""
from __future__ import annotations

import functools
import json
import subprocess
from types import SimpleNamespace

import pytest

import test_concurrent_blocked_dependencies_2737 as stubs
from phase_loop_runtime import runner
from phase_loop_runtime.cli import main
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.runner import _latest_verified_dirty_child_automation
from phase_loop_test_utils import commit_fixture_paths, write_phase_plan
from test_concurrent_blocked_dependencies_2737 import _loop, _make, _record
from test_stale_verified_report_2789 import CHAIN, SCHEDULERS, _event, _head

CLOSEOUTS = pytest.mark.parametrize("closeout", ["commit", "push"])
STARTS = pytest.mark.parametrize("start", ["execution", "repair"])
RUNS = pytest.mark.parametrize("runs", ["one-run", "later-run"])


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _checked(tmp_path, monkeypatch, start="execution", owns="src/one.py"):
    """ONE's plan has a command that passes once ``tmp_path/passes`` exists. The repository has a
    remote, so that ``push`` works."""
    monkeypatch.setenv("PHASE_LOOP_ALLOW_SYNTHETIC_GIT_IDENTITY", "1")
    repo, roadmap, plans = _make(tmp_path, CHAIN, [])
    plans["ONE"] = write_phase_plan(repo, "ONE", roadmap, body=(
        f"# ONE\n\n## Lanes\n\n### SL-0 - ONE\n- **Owned files**: `{owns}`\n\n"
        f"## Verification\n- `test -f {tmp_path / 'passes'}`\n"))
    commit_fixture_paths(repo, "add a check to ONE", plans["ONE"])
    _git(tmp_path, "init", "--bare", "-q", "remote.git")
    _git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    _git(repo, "push", "-q", "-u", "origin", "HEAD")
    if start == "repair":
        _record(repo, roadmap, "ONE", "blocked")
    return repo, roadmap, plans


def _committed(repo):
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", "HEAD:src/one.py"], capture_output=True).returncode == 0


def _pushed(tmp_path, repo):
    return _git(tmp_path / "remote.git", "rev-parse", _git(repo, "branch", "--show-current"))


def _assert_stopped(tmp_path, repo, before, launched, snapshot):
    assert set(launched) <= {"ONE"}
    assert (snapshot.phases["ONE"], snapshot.blocker_class, snapshot.human_required) == (
        "blocked", "repeated_verification_failure", False)
    assert (_head(repo), _pushed(tmp_path, repo)) == (before, before)
    assert not any(event["phase"] == "ONE" and event["status"] in {"complete", "awaiting_phase_closeout"}
                   for event in read_events(repo))


@SCHEDULERS
@CLOSEOUTS
@STARTS
@RUNS
def test_work_that_fails_the_check_is_not_closed_out(tmp_path, monkeypatch, scheduler, closeout, start, runs):
    repo, roadmap, plans = _checked(tmp_path, monkeypatch, start)
    before = _head(repo)
    for mode in (closeout, closeout) if runs == "one-run" else ("manual", closeout, closeout):
        launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=mode,
            replies={"ONE": ["uncommitted"] * 6})
        _assert_stopped(tmp_path, repo, before, launched, snapshot)


@SCHEDULERS
@CLOSEOUTS
@STARTS
@RUNS
def test_work_that_passes_the_check_is_closed_out(tmp_path, monkeypatch, scheduler, closeout, start, runs):
    repo, roadmap, plans = _checked(tmp_path, monkeypatch, start)
    (tmp_path / "passes").touch()
    if runs == "later-run":
        launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, scheduler=scheduler, replies={"ONE": ["uncommitted"]})
        assert launched == ["ONE"]
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=closeout,
        replies={"ONE": ["uncommitted"] * 2})
    if runs == "later-run":  # finished without another launch
        assert "ONE" not in launched
    assert snapshot.phases == {"ONE": "complete", "TWO": "complete"}
    assert _committed(repo)
    assert closeout == "commit" or _pushed(tmp_path, repo) == _head(repo)


def _stop(tmp_path, monkeypatch, scheduler="off"):
    """ONE's file is there and the check failed."""
    repo, roadmap, plans = _checked(tmp_path, monkeypatch)
    _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler, replies={"ONE": ["uncommitted"]})
    return repo, roadmap, plans


@SCHEDULERS
@CLOSEOUTS
@pytest.mark.parametrize("passes", [True, False])
def test_a_repair_that_changes_nothing_is_checked_again(tmp_path, monkeypatch, scheduler, closeout, passes):
    repo, roadmap, plans = _stop(tmp_path, monkeypatch, scheduler)
    before = _head(repo)
    if passes:
        (tmp_path / "passes").touch()
    monkeypatch.setattr(stubs, "LaunchResult", functools.partial(LaunchResult, changed_paths=()))
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode=closeout, replies={"ONE": ["complete"]})
    assert launched.count("ONE") == 1
    if passes:
        assert (snapshot.phases["ONE"], _committed(repo)) == ("complete", True)
    else:
        _assert_stopped(tmp_path, repo, before, launched, snapshot)


@pytest.mark.parametrize("between", ["replan", "to-planned", "reopen"])
def test_a_later_execution_that_changes_nothing_is_checked_again(tmp_path, monkeypatch, between):
    repo, roadmap, plans = _stop(tmp_path, monkeypatch)
    commit_fixture_paths(repo, "keep the work by hand", repo / "src" / "one.py")
    if between == "replan":
        _event(repo, roadmap, "planned", action="phase_reopen", metadata={"phase_reopen": {"reason": "redo"}})
        _event(repo, roadmap, "planned", metadata={
            "launch": {"returncode": 0, "dry_run": False}, "child_automation": {"automation_status": "planned"}})
    else:
        command = ["reopen"] if between == "reopen" else ["reconcile", "--to-status", "planned", "--force"]
        assert main([*command, "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "ONE", "--reason", "redo"]) == 0
    monkeypatch.setattr(stubs, "LaunchResult", functools.partial(LaunchResult, changed_paths=()))
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans, closeout_mode="commit", scheduler="off")
    assert (launched, snapshot.phases["ONE"], snapshot.blocker_class) == (
        ["ONE"], "blocked", "repeated_verification_failure")


@SCHEDULERS
@CLOSEOUTS
@pytest.mark.parametrize("skipped", [False, True])
def test_a_closeout_recorded_by_an_earlier_release_waits_for_the_check(tmp_path, monkeypatch, scheduler, closeout, skipped):
    """An event of an earlier release says "ready to close out"; the check still decides."""
    repo, roadmap, plans = _stop(tmp_path, monkeypatch, scheduler)
    dirty = {"dirty_paths": ["src/one.py"], "phase_owned_dirty": True, "phase_owned_dirty_paths": ["src/one.py"]}
    _event(repo, roadmap, "awaiting_phase_closeout", metadata={"completion_dirty_worktree": {
        "reason": "verified_dirty_closeout_recovery", "terminal_status": "complete", **dirty},
        **({"runner_verification": {"ok": True, "status": "skipped_no_diff"}} if skipped else {})})
    before = _head(repo)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode=closeout, replies={"ONE": ["blocked"]})
    assert (snapshot.phases["ONE"], snapshot.human_required) == ("blocked", False)
    assert (_head(repo), _pushed(tmp_path, repo)) == (before, before)
    (tmp_path / "passes").touch()
    for _run in range(2):
        _launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=closeout)
    assert (snapshot.phases["ONE"], _committed(repo)) == ("complete", True)


@SCHEDULERS
def test_the_next_run_finishes_the_phase_once_the_check_passes(tmp_path, monkeypatch, scheduler):
    repo, roadmap, plans = _stop(tmp_path, monkeypatch, scheduler)
    (tmp_path / "passes").touch()
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode="commit")
    assert (launched, snapshot.phases["ONE"], _committed(repo)) == (["ONE", "TWO"], "complete", True)


@SCHEDULERS
@CLOSEOUTS
@pytest.mark.parametrize("first", ["uncommitted", "half-done"])
@pytest.mark.parametrize("attempts", [1, 2])
@pytest.mark.parametrize("runs", ["one-run", "later-run"])
def test_a_repair_finishes_the_files_of_the_phases_own_attempts(
    tmp_path, monkeypatch, scheduler, closeout, first, attempts, runs):
    """The repair's check passes, and it also reports that it left the files."""
    repo, roadmap, plans = _checked(tmp_path, monkeypatch)
    done = []
    while len(done) < attempts:  # a concurrent run also starts the first repair
        launched, _snapshot = _loop(
            tmp_path, repo, roadmap, plans, scheduler=scheduler, replies={"ONE": [first] * 2})
        assert set(launched) == {"ONE"}
        done += launched
    (tmp_path / "passes").touch()
    if runs == "later-run":
        _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler, replies={"ONE": ["uncommitted"]})
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=closeout,
        replies={"ONE": ["uncommitted"]})
    assert launched == (["ONE", "TWO"] if runs == "one-run" else ["TWO"])
    assert (snapshot.phases, _committed(repo)) == ({"ONE": "complete", "TWO": "complete"}, True)
    assert closeout == "commit" or _pushed(tmp_path, repo) == _head(repo)


@SCHEDULERS
@pytest.mark.parametrize("ending", [{"returncode": -9}, {"returncode": 0, "timed_out": True}, {"returncode": 1}])
@pytest.mark.parametrize("failed", ["execution", "repair", "repair-changed-nothing"])
@pytest.mark.parametrize("changed_since", [False, True])
def test_a_launch_that_fails_also_records_the_files_it_left(
    tmp_path, monkeypatch, scheduler, ending, failed, changed_since):
    """A killed or timed-out launch is followed by a repair. After another failure the phase is
    executed again, and then the files need a person."""
    repo, roadmap, plans = _checked(tmp_path, monkeypatch)
    if failed != "execution":
        _loop(tmp_path, repo, roadmap, plans, scheduler="off", replies={"ONE": ["uncommitted"]})
    with monkeypatch.context() as patch:
        patch.setattr(stubs, "LaunchResult", lambda **fields: LaunchResult(**fields | ending | {"output": "stopped"}))
        launched, _snapshot = _loop(tmp_path, repo, roadmap, plans, scheduler="off", replies={
            "ONE": ["complete" if failed == "repair-changed-nothing" else "half-done"]})
        assert launched == ["ONE"]
    if changed_since:
        (repo / "src" / "one.py").write_text("mine\n", encoding="utf-8")
    (tmp_path / "passes").touch()
    before = _head(repo)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode="commit",
        replies={"ONE": ["uncommitted"]})
    if changed_since or ending["returncode"] == 1:
        assert (launched, snapshot.phases["ONE"], snapshot.human_required, _head(repo)) == (
            ["ONE"], "blocked", True, before)
    else:
        assert (launched, snapshot.phases, _committed(repo)) == (
            ["ONE", "TWO"], {"ONE": "complete", "TWO": "complete"}, True)


@SCHEDULERS
@CLOSEOUTS
@pytest.mark.parametrize("whose", ["there-before", "changed-since", "written-after-reopen"])
@pytest.mark.parametrize("runs", ["one-run", "later-run"])
def test_a_repair_leaves_the_files_of_a_person_to_that_person(
    tmp_path, monkeypatch, scheduler, closeout, whose, runs):
    repo, roadmap, plans = _checked(tmp_path, monkeypatch)
    phase = ["--repo", str(repo), "--roadmap", str(roadmap), "--phase", "ONE"]
    (repo / "src").mkdir(exist_ok=True)
    mine = repo / "src" / "one.py"
    if whose == "there-before":
        mine.write_text("mine\n", encoding="utf-8")
    _event(repo, roadmap, "planned", action="phase_reopen", metadata={"phase_reopen": {"reason": "start"}})
    _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler, replies={"ONE": ["uncommitted"]})
    if whose == "changed-since":
        mine.write_text("mine\n", encoding="utf-8")
    if whose == "written-after-reopen":
        _event(repo, roadmap, "planned", action="phase_reopen", metadata={"phase_reopen": {"reason": "redo"}})
        _record(repo, roadmap, "ONE", "blocked")
    (tmp_path / "passes").touch()
    before = _head(repo)
    modes = [closeout, closeout] if runs == "one-run" else ["manual", closeout]
    for mode in modes:
        launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=mode,
            replies={"ONE": ["uncommitted"]})
        assert "TWO" not in launched
    assert (snapshot.phases["ONE"], snapshot.blocker_class, snapshot.human_required, _head(repo)) == (
        "blocked", "dirty_worktree_conflict", True, before)
    commit_fixture_paths(repo, "keep the work by hand", mine)
    assert main(["reconcile", *phase, "--verification-status", "passed"]) == 0
    _launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=closeout)
    assert snapshot.phases == {"ONE": "complete", "TWO": "complete"}


def _ask_for_a_person(monkeypatch, status):
    """Reports with this status also say that a person is needed."""
    answer = stubs.build_fake_automation_output

    def asking(**fields):
        if fields["status"] == status and fields["verification_status"] == "passed":
            fields |= {"human_required": True, "blocker_summary": "please look at this"}
        return answer(**fields)

    monkeypatch.setattr(stubs, "build_fake_automation_output", asking)


@SCHEDULERS
@CLOSEOUTS
@pytest.mark.parametrize("asks", [True, False])
def test_a_repair_that_asks_for_a_person_is_not_closed_out(tmp_path, monkeypatch, scheduler, closeout, asks):
    """The check passes and the files are the phase's own, so only the request decides."""
    repo, roadmap, plans = _checked(tmp_path, monkeypatch)
    before = _head(repo)
    _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler, replies={"ONE": ["half-done"] * 2})
    (tmp_path / "passes").touch()
    if asks:
        _ask_for_a_person(monkeypatch, "blocked")
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=closeout,
        replies={"ONE": ["uncommitted"] * 6})
    if not asks:
        assert (launched, snapshot.phases) == (["ONE", "TWO"], {"ONE": "complete", "TWO": "complete"})
        return
    for _run in range(2):
        assert (launched, snapshot.phases["ONE"], snapshot.human_required) == (["ONE"], "blocked", True)
        assert (_head(repo), _pushed(tmp_path, repo)) == (before, before)
        again, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=closeout)
        assert again == []


@SCHEDULERS
def test_a_repair_that_reports_unverified_files_still_stops_for_a_person(tmp_path, monkeypatch, scheduler):
    repo, roadmap, plans = _stop(tmp_path, monkeypatch, scheduler)
    (repo / "src" / "one.py").write_text("mine\n", encoding="utf-8")
    (tmp_path / "passes").touch()
    before = _head(repo)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode="commit", replies={"ONE": ["dirty"]})
    assert (launched, snapshot.phases["ONE"], snapshot.blocker_class, snapshot.human_required, _head(repo)) == (
        ["ONE"], "blocked", "dirty_worktree_conflict", True, before)


@SCHEDULERS
def test_a_repair_of_the_plan_alone_does_not_finish_the_phase(tmp_path, monkeypatch, scheduler):
    """Its check passes and it reports files left, but the work itself is still to be done."""
    repo, roadmap, plans = _checked(tmp_path, monkeypatch, "repair")
    (tmp_path / "passes").touch()
    answer, answers = stubs.build_fake_automation_output, []

    def first_changes_the_plan(**fields):
        if not answers:
            with open(plans["ONE"], "a", encoding="utf-8") as file:
                file.write("\nA better plan.\n")
            fields |= {"status": "blocked", "blocker_class": "dirty_worktree_conflict", "blocker_summary": "files left"}
        answers.append(fields)
        return answer(**fields)

    monkeypatch.setattr(stubs, "build_fake_automation_output", first_changes_the_plan)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode="commit")
    assert (launched, snapshot.phases["ONE"]) == (["ONE", "ONE", "TWO"], "complete")
    assert "A better plan." in _git(repo, "show", "HEAD:plans/phase-plan-v1-ONE.md")


@pytest.mark.parametrize("command", ["reconcile", "reopen"])
def test_a_person_can_finish_the_phase_after_the_last_repair(tmp_path, monkeypatch, command):
    repo, roadmap, plans = _stop(tmp_path, monkeypatch)
    launched = ["ONE"]
    while launched:  # until the same failed repair is not started again
        launched, _snapshot = _loop(
            tmp_path, repo, roadmap, plans, scheduler="off", closeout_mode="commit", replies={"ONE": ["uncommitted"]})
    (tmp_path / "passes").touch()
    commit_fixture_paths(repo, "finish ONE by hand", repo / "src" / "one.py")
    phase = ["--repo", str(repo), "--roadmap", str(roadmap), "--phase", "ONE"]
    if command == "reconcile":
        assert main(["reconcile", *phase, "--verification-status", "passed"]) == 0
    else:
        assert main(["reopen", *phase, "--reason", "the check passes now"]) == 0
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans, scheduler="off", closeout_mode="commit", max_phases=6)
    assert launched == (["TWO"] if command == "reconcile" else ["ONE", "TWO"])
    assert snapshot.phases["ONE"] == "complete"


@pytest.mark.parametrize("code, counts", [("ok", True), ("nonzero_exit", False)])
@pytest.mark.parametrize("place", ["event", "report"])
@pytest.mark.parametrize("blocker", [None, "dirty_worktree_conflict", "repeated_verification_failure"])
def test_a_report_counts_only_with_a_passed_check(tmp_path, code, counts, place, blocker):
    repo, roadmap, _plans = _make(tmp_path, CHAIN, [])
    check = {"runner_verification": {"ok": counts, "code": code}}
    report = {"automation_status": "blocked", "automation_blocker_class": "dirty_worktree_conflict",
              "automation_verification_status": "passed", "automation_human_required": "false"}
    _event(repo, roadmap, "blocked", blocker_class=blocker, metadata={
        "launch": {"returncode": 0, "dry_run": False},
        "child_automation": {**report, **(check if place == "report" else {})},
        **(check if place == "event" else {})})
    assert (_latest_verified_dirty_child_automation(repo, roadmap, "ONE") is not None) is counts


@SCHEDULERS
@CLOSEOUTS
def test_a_verified_report_that_an_earlier_release_missed_is_closed_out(tmp_path, monkeypatch, scheduler, closeout):
    """Its blocker has the class of a failed check, but no check is recorded."""
    repo, roadmap, plans = _checked(tmp_path, monkeypatch)
    _event(repo, roadmap, "blocked", blocker_class="repeated_verification_failure", metadata={"child_automation": {
        "automation_status": "blocked", "automation_blocker_class": "dirty_worktree_conflict",
        "automation_verification_status": "passed", "automation_human_required": "false"}})
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "one.py").write_text("done\n", encoding="utf-8")
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=closeout)
    assert (launched, snapshot.phases["ONE"], _committed(repo)) == (["TWO"], "complete", True)


@SCHEDULERS
def test_a_plan_step_is_committed_after_a_failed_check(tmp_path, monkeypatch, scheduler):
    repo, roadmap, plans = _stop(tmp_path, monkeypatch, scheduler)
    (repo / "src" / "one.py").unlink()
    plans["ONE"].write_text(plans["ONE"].read_text(encoding="utf-8") + "\nA better plan.\n", encoding="utf-8")
    path = "plans/phase-plan-v1-ONE.md"
    _event(repo, roadmap, "awaiting_phase_closeout", metadata={"plan_dirty_worktree": {
        "reason": "plan_status_with_dirty_worktree", "terminal_status": "planned", "dirty_paths": [path],
        "phase_owned_dirty": True, "phase_owned_dirty_paths": [path]}})
    _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode="commit", failing=("ONE",))
    assert "A better plan." in _git(repo, "show", f"HEAD:{path}")


@SCHEDULERS
@CLOSEOUTS
@pytest.mark.parametrize("content", ["work", "work-unchecked", "plan"])
def test_a_plan_step_recorded_by_an_earlier_release_holds_no_failed_work(
    tmp_path, monkeypatch, scheduler, closeout, content):
    """An event of an earlier release says that a plan step is ready to commit."""
    repo, roadmap, plans = _checked(tmp_path, monkeypatch, "repair")
    path = "plans/phase-plan-v1-ONE.md" if content == "plan" else "src/one.py"
    (repo / "src").mkdir(exist_ok=True)
    with open(repo / path, "a", encoding="utf-8") as file:
        file.write("\nMore.\n")
    if content == "work-unchecked":  # an older failed check does not count against a newer launch
        _event(repo, roadmap, "blocked", metadata={
            "launch": {"returncode": 0, "dry_run": False}, "runner_verification": {"ok": False, "code": "nonzero_exit"}})
    _event(repo, roadmap, "awaiting_phase_closeout", metadata={
        "launch": {"returncode": 0, "dry_run": False},
        **({} if content == "work-unchecked" else {"runner_verification": {"ok": False, "code": "nonzero_exit"}}),
        "plan_dirty_worktree": {
            "reason": "plan_status_with_dirty_worktree", "terminal_status": "planned", "dirty_paths": [path],
            "phase_owned_dirty": True, "phase_owned_dirty_paths": [path]}})
    before = _head(repo)
    _launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode=closeout, failing=("ONE",))
    refused = content == "work"
    assert (_head(repo) == before, _pushed(tmp_path, repo) == before) == (refused, refused or closeout == "commit")
    assert not refused or (snapshot.phases["ONE"], snapshot.human_required) == ("blocked", False)


# The write boundary, another check of the runner. Here ONE's command passes.


def _bounded(tmp_path, monkeypatch, start="execution"):
    made = _checked(tmp_path, monkeypatch, start, owns=".pipeline/state.json")
    (tmp_path / "passes").touch()
    bundle = SimpleNamespace(  # it leaves no record: one that cannot be read would stop the phase
        protected_sources=(), delegated_write_policy={}, artifact_target_root="", to_json=lambda: None)
    monkeypatch.setattr(runner, "load_phase_source_bundle", lambda *_args, **_kwargs: bundle)
    return made


@SCHEDULERS
@STARTS
@RUNS
def test_work_outside_the_write_boundary_is_not_closed_out(tmp_path, monkeypatch, scheduler, start, runs):
    repo, roadmap, plans = _bounded(tmp_path, monkeypatch, start)
    before = _head(repo)
    for mode in ("commit", "commit") if runs == "one-run" else ("manual", "commit", "commit"):
        launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode=mode,
            replies={"ONE": ["uncommitted"] * 6}, leaves=".pipeline/state.json")
        assert set(launched) <= {"ONE"}
        # At most the execution and one repair.
        assert scheduler == "off" or len(launched) <= (2 if start == "execution" else 1)
        assert (snapshot.phases["ONE"], snapshot.human_required, _head(repo)) == ("blocked", False, before)


@SCHEDULERS
@STARTS
@pytest.mark.parametrize("refused_by", ["check", "boundary", None])
def test_an_interrupted_closeout_does_not_finish_refused_work(tmp_path, monkeypatch, scheduler, start, refused_by):
    """The runner stops after the executor's own "complete" event, before it records the launch."""
    repo, roadmap, plans = (_bounded if refused_by == "boundary" else _checked)(tmp_path, monkeypatch, start)
    if refused_by is None:
        (tmp_path / "passes").touch()
    leaves = ".pipeline/state.json" if refused_by == "boundary" else "src/one.py"

    def report(**_fields):
        (repo / leaves).parent.mkdir(exist_ok=True)
        (repo / leaves).write_text("done\n", encoding="utf-8")
        return json.dumps({
            "terminal_status": "complete", "verification_status": "passed", "dirty_paths": [leaves],
            "produced_if_gates": ["IF-0-ONE-1"], "next_action": None, "blocker_class": None, "blocker_summary": None,
            "human_required": False, "required_human_inputs": []})

    append = runner.append_event

    def interrupted(where, event):
        change = event.metadata.get("state_transition", {})
        if event.phase == "ONE" and (
            "launch" in event.metadata or change.get("reason") == "completion_dirty_worktree_outcome"):
            raise KeyboardInterrupt
        append(where, event)

    before = _head(repo)
    with monkeypatch.context() as patch:
        patch.setattr(stubs, "build_fake_automation_output", report)
        patch.setattr(runner, "append_event", interrupted)
        with pytest.raises(KeyboardInterrupt):
            _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode="commit")
    written = any(event["action"] == "executor.closeout" for event in read_events(repo))
    if refused_by is None:
        assert written  # so the interruption is after the executor's event
        return
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode="commit", failing=("ONE",))
    assert ("TWO" in launched, snapshot.phases["ONE"] == "complete", _head(repo)) == (False, False, before)
    if refused_by == "check":  # the documented way out also works from here
        (tmp_path / "passes").touch()
        commit_fixture_paths(repo, "finish ONE by hand", repo / leaves)
        assert main(["reopen", "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "ONE", "--reason", "done"]) == 0
        _launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode="commit")
        assert snapshot.phases == {"ONE": "complete", "TWO": "complete"}


@SCHEDULERS
def test_a_refusal_keeps_the_request_of_a_repair_for_a_person(tmp_path, monkeypatch, scheduler):
    """The repair reports "complete", asks for a person and left a file outside the boundary."""
    repo, roadmap, plans = _bounded(tmp_path, monkeypatch, "repair")
    (repo / ".pipeline").mkdir()
    (repo / ".pipeline" / "state.json").write_text("done\n", encoding="utf-8")
    before = _head(repo)
    _ask_for_a_person(monkeypatch, "complete")
    for expected in (["ONE"], []):
        launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, max_phases=6, scheduler=scheduler, closeout_mode="commit")
        assert (launched, snapshot.phases["ONE"], snapshot.human_required, _head(repo)) == (
            expected, "blocked", True, before)


@SCHEDULERS
def test_a_refusal_of_the_runner_outlasts_the_run(tmp_path, monkeypatch, scheduler):
    """The next run is started without the source bundle, so it cannot judge the files itself."""
    repo, roadmap, plans = _bounded(tmp_path, monkeypatch)
    before = _head(repo)
    _loop(tmp_path, repo, roadmap, plans, scheduler=scheduler, replies={"ONE": ["uncommitted"]},
          leaves=".pipeline/state.json")
    monkeypatch.setattr(runner, "load_phase_source_bundle", lambda *_args, **_kwargs: None)
    launched, snapshot = _loop(
        tmp_path, repo, roadmap, plans, scheduler=scheduler, closeout_mode="commit", failing=("ONE",))
    assert (launched, snapshot.phases["ONE"], _head(repo)) == (["ONE"], "blocked", before)
