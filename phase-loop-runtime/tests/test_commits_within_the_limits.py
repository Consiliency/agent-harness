"""Every commit of a phase is held to the write limits of its source bundle, whatever led to it. Every
launch is stubbed. ONE's plan owns ``docs/source.md``, and the strict bundle does not allow it."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

import test_repair_write_limits as limits
from phase_loop_runtime import runner
from phase_loop_runtime.events import event_path, read_events
from phase_loop_test_utils import commit_fixture_paths, write_phase_plan
from test_concurrent_blocked_dependencies_2737 import _loop
from test_limits_of_an_out_of_date_plan import _required_by_the_plan
from test_repair_write_limits import (
    BUNDLE, MODES, PROTECTED, _committed_file, _during_each_launch, _forget, _named_in_plan, _one_run, _reopen, _sha256,
    _with_bundle, _write_bundle)
from test_runner_verification_wins import _git, _pushed
from test_stale_verified_report_2789 import SCHEDULERS, _head

TEXT = f"protected_pipeline_source_write ({PROTECTED})"


def _new_plan(repo, roadmap, plans, *, owns=PROTECTED, bundle=None):
    plans["ONE"] = plan = write_phase_plan(repo, "ONE", roadmap, body=(
        f"# ONE\n\n## Lanes\n\n### SL-0 - ONE\n- **Owned files**: `{owns}`\n\n## Verification\n- `true`\n"))
    if bundle:
        plan.write_text(plan.read_text(encoding="utf-8").replace("---\n", (
            f"---\nsource_bundle: {bundle}\nsource_bundle_sha256: {_sha256(repo / bundle)}\n"
            "pipeline_phase_id: ONE\npipeline_mode: pipeline_optional\n"), 1), encoding="utf-8")
    return plan


def _without_a_plan(tmp_path, monkeypatch, **options):
    made = repo, _roadmap, plans = _with_bundle(tmp_path, monkeypatch, "execution", **options)
    plans["ONE"].unlink()
    _git(repo, "commit", "-qam", "no plan")
    return made


# --- a planner ----------------------------------------------------------------------------------


@SCHEDULERS
@pytest.mark.parametrize("report", ["planned", "uncommitted"])
@pytest.mark.parametrize("given", ["run", "new plan", "loosened by the planner", "old plan"])
def test_a_planner_commits_no_protected_file(tmp_path, monkeypatch, scheduler, report, given):
    made = repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch)
    if given == "old plan":
        old = _new_plan(repo, roadmap, plans, bundle=BUNDLE)
        commit_fixture_paths(repo, "a plan with a bundle", old)
    if given in {"new plan", "old plan"}:
        monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    before = _head(repo)

    def planner():
        (repo / PROTECTED).write_text("done\n", encoding="utf-8")
        if given == "loosened by the planner":
            _write_bundle(repo, roadmap, repo / BUNDLE, allowed=[PROTECTED])
            _new_plan(repo, roadmap, plans, owns=f"{PROTECTED}`, `{BUNDLE}")
        else:
            _new_plan(repo, roadmap, plans, bundle=BUNDLE if given == "new plan" else None)

    _during_each_launch(monkeypatch, planner)
    _launched, snapshot = _loop(
        tmp_path, *made, scheduler=scheduler, max_phases=1, closeout_mode="commit", replies={"ONE": [report]},
        leaves=PROTECTED, **({"force_replan": True} if given == "old plan" else {}))
    assert limits._launch_actions(repo) == ["plan"]
    assert (snapshot.phases["ONE"], snapshot.human_required, _head(repo)) == ("blocked", True, before)
    assert TEXT in snapshot.blocker_summary and "Nothing shows that the phase itself left" in snapshot.blocker_summary
    assert _git(repo, "diff", "--cached", "--name-only") == "", "nothing stays staged"
    assert _one_run(tmp_path, made, scheduler)[0] == [], "it waits for the person"


@SCHEDULERS
def test_the_printed_way_after_a_planner_leads_on(tmp_path, monkeypatch, scheduler):
    made = repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch)
    with monkeypatch.context() as patch:
        _during_each_launch(patch, lambda: (
            _new_plan(repo, roadmap, plans), (repo / PROTECTED).write_text("done\n", encoding="utf-8")))
        _launched, snapshot = _one_run(tmp_path, made, scheduler, replies=["planned"])
    _git(repo, "checkout", "--", PROTECTED)
    commit_fixture_paths(repo, "keep the plan", _new_plan(repo, roadmap, plans, owns="src/one.py"))
    assert _reopen(repo, snapshot.blocker_summary) == 0
    launched, snapshot = _one_run(tmp_path, made, scheduler, leaves="src/one.py")
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "complete")


@SCHEDULERS
@pytest.mark.parametrize("protects", ["the plan and the roadmap", "the file, and allows it"])
def test_a_planner_can_always_write_its_plan(tmp_path, monkeypatch, scheduler, protects):
    allows = protects != "the plan and the roadmap"
    made = repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch, allowed=[PROTECTED] if allows else [])
    if not allows:
        bundle = json.loads((repo / BUNDLE).read_text(encoding="utf-8"))
        bundle["protected_sources"]["entries"] += [
            {"path": "specs/phase-plans-v1.md", "category": "specs", "sha256": _sha256(roadmap)},
            {"path": "plans", "category": "specs"},
            {"path": "plans/manifest.json", "category": "specs"}]
        (repo / "plans" / "manifest.json").write_text("{}\n", encoding="utf-8")
        (repo / BUNDLE).write_text(json.dumps(bundle), encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "protect the plans")

    def planner():
        _new_plan(repo, roadmap, plans)
        if allows:
            (repo / PROTECTED).write_text("done\n", encoding="utf-8")

    _during_each_launch(monkeypatch, planner)
    _one_run(tmp_path, made, scheduler, replies=["planned"])
    committed = _git(repo, "show", "--name-only", "--format=%s", "HEAD").split("\n")
    assert committed[0] == "phase-loop plan: ONE" and "plans/phase-plan-v1-ONE.md" in committed
    assert _committed_file(repo) == ("done" if allows else "protected")


@pytest.mark.parametrize("path, refused", [
    ("plans/phase-plan-v1-ONE.md", False), ("plans/manifest.json", False), ("specs/phase-plans-v1.md", True)])
def test_a_plan_step_may_write_its_protected_plan_but_not_the_roadmap(tmp_path, monkeypatch, path, refused):
    repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    bundle = json.loads((repo / BUNDLE).read_text(encoding="utf-8"))
    bundle["protected_sources"]["entries"].append({"path": path, "category": "specs"})
    (repo / BUNDLE).write_text(json.dumps(bundle), encoding="utf-8")
    commit_fixture_paths(repo, "protect it", repo / BUNDLE)
    with (repo / path).open("a", encoding="utf-8") as file:
        file.write("\n")
    _git(repo, "add", path)
    tree = _git(repo, "write-tree")
    if path == "specs/phase-plans-v1.md":  # the bundle was made for the roadmap as it is
        _git(repo, "restore", "--staged", "--worktree", path)

    def asked(plan_step):
        return runner._refuse_a_commit_outside_the_limits(
            repo, roadmap, "ONE", tree, plan_step=plan_step, source_bundle_path=BUNDLE, pipeline_mode=None)

    assert (asked(True) is not None, asked(False) is not None) == (refused, True)


# --- work that waits for its closeout -------------------------------------------------------------


def _waiting(tmp_path, monkeypatch, made, scheduler, *, release="0.7.64", reply="complete"):
    """A run with ``--closeout-mode manual`` leaves the file for the closeout. An earlier release did not ask,
    and recorded the bundle only next to the log of an execution."""
    repo = made[0]
    with monkeypatch.context() as patch:
        _during_each_launch(patch, lambda: (repo / PROTECTED).write_text("done\n", encoding="utf-8"))
        patch.setattr(runner, "_pipeline_boundary_blocker", lambda *_args, **_options: None)
        _launched, snapshot = _one_run(tmp_path, made, scheduler, mode="manual", replies=[reply])
    assert (snapshot.phases["ONE"], _committed_file(repo)) == ("awaiting_phase_closeout", "protected")
    if release != "this one":
        _forget_what_this_release_records(repo)


def _forget_what_this_release_records(repo):
    lines = []
    for line in event_path(repo).read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        for key in ("files_left", "pipeline_source_bundle", "planning_source_bundle"):
            (event.get("metadata") or {}).pop(key, None)
        lines.append(json.dumps(event))
    event_path(repo).write_text("\n".join(lines) + "\n", encoding="utf-8")


@SCHEDULERS
@pytest.mark.parametrize("start", ["execution", "repair"])
@pytest.mark.parametrize("named", ["given to the run", "only in the plan", "in both"])
@pytest.mark.parametrize("release", ["0.7.64", "this one"])
@MODES
def test_waiting_work_is_held_to_the_limits(tmp_path, monkeypatch, scheduler, start, named, release, mode):
    """With ``pipeline_required`` the plan is out of date by then."""
    if named == "in both":
        made = _required_by_the_plan(tmp_path, monkeypatch, start, mode=mode)
    elif named == "only in the plan":
        made = _named_in_plan(tmp_path, monkeypatch, start, mode=mode)
    elif mode == "standalone":
        made = _with_bundle(tmp_path, monkeypatch, start)
    else:
        pytest.skip("the plan names no bundle, so it has no mode")
    repo = made[0]
    _waiting(tmp_path, monkeypatch, made, scheduler, release=release)
    before = _head(repo)
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"], _head(repo)) == ([], "blocked", before)
    assert TEXT in snapshot.blocker_summary
    # Only this release records which files the phase left. Else they may be a person's.
    assert snapshot.human_required is (release == "0.7.64")
    assert ("Undo this change" in snapshot.blocker_summary) is (release == "this one")
    assert (repo / PROTECTED).read_text(encoding="utf-8") == "done\n"
    for _again in range(2):
        _one_run(tmp_path, made, scheduler)
        assert _head(repo) == before


@SCHEDULERS
@pytest.mark.parametrize("start", ["execution", "repair"])
@pytest.mark.parametrize("given", ["same", "none", "looser"])
def test_the_record_counts_for_waiting_work(tmp_path, monkeypatch, scheduler, start, given):
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    if start == "repair":  # of an execution that is on record
        _one_run(tmp_path, made, scheduler, replies=["half-done"], leaves="docs/other.md")
        (repo / "docs/other.md").unlink()
    _waiting(tmp_path, monkeypatch, made, scheduler)
    if given == "none":
        monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    elif given == "looser":
        _write_bundle(repo, roadmap, tmp_path / "loose.json", allowed=[PROTECTED])
        monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", str(tmp_path / "loose.json"))
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "blocked"
    assert _committed_file(repo) == "protected"


@SCHEDULERS
def test_a_report_of_the_executor_does_not_end_the_record(tmp_path, monkeypatch, scheduler):
    """This executor's report gets an entry of its own, which says that the phase is complete."""
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _one_run(tmp_path, made, scheduler, replies=["half-done"], leaves="docs/other.md")
    (repo / "docs/other.md").unlink()
    with monkeypatch.context() as patch:
        patch.setattr(limits.base, "build_fake_automation_output", lambda **_values: json.dumps({
            "terminal_status": "complete", "verification_status": "passed", "dirty_paths": [PROTECTED],
            "produced_if_gates": ["IF-0-ONE-1"], "next_action": None, "blocker_class": None, "blocker_summary": None,
            "human_required": False, "required_human_inputs": []}))
        _waiting(tmp_path, patch, made, scheduler)
    assert ("executor.closeout", "complete") in [(event["action"], event["status"]) for event in read_events(repo)]
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "blocked"
    assert _committed_file(repo) == "protected"


@SCHEDULERS
@MODES
def test_waiting_work_that_plan_and_bundle_allow_is_committed(tmp_path, monkeypatch, scheduler, mode):
    made = repo, _roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, "execution", mode=mode, allowed=[PROTECTED])
    _waiting(tmp_path, monkeypatch, made, scheduler)
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "complete"
    assert _committed_file(repo) == "done"


def test_waiting_work_without_any_bundle_is_committed(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    _waiting(tmp_path, monkeypatch, made, "off")
    assert _one_run(tmp_path, made)[1].phases["ONE"] == "complete"
    assert _committed_file(repo) == "done"


def test_waiting_work_goes_on_after_a_person_allowed_it(tmp_path, monkeypatch):
    """The person commits looser limits and types the printed `reopen`."""
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _waiting(tmp_path, monkeypatch, made, "off")
    text = _one_run(tmp_path, made)[1].blocker_summary
    _git(repo, "checkout", "--", PROTECTED)
    _write_bundle(repo, roadmap, repo / BUNDLE, allowed=[PROTECTED])
    commit_fixture_paths(repo, "allow the file", repo / BUNDLE)
    assert _reopen(repo, text) == 0
    assert _one_run(tmp_path, made)[1].phases["ONE"] == "complete"
    assert _committed_file(repo) == "done"


@SCHEDULERS
@pytest.mark.parametrize("damage", ["deleted", "allows the file"])
@MODES
def test_waiting_work_whose_limits_are_unknown_stops_with_the_ways_on(tmp_path, monkeypatch, scheduler, damage, mode):
    """No execution is on record, only the plan names the bundle, and the file is not the one that it recorded."""
    made = repo, roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, "repair", mode=mode)
    good = (repo / BUNDLE).read_bytes()
    _waiting(tmp_path, monkeypatch, made, scheduler)
    limits.DAMAGE[damage](repo, roadmap, repo / BUNDLE)
    before = _head(repo)
    _launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)
    assert "names the source bundle" in snapshot.blocker_summary
    way = read_events(repo)[-1]["metadata"]["terminal_summary"]["next_action"]
    assert "put back the file" in way
    (repo / BUNDLE).write_bytes(good)
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "blocked"
    assert _head(repo) == before


def test_waiting_work_whose_record_is_broken_stops(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _waiting(tmp_path, monkeypatch, made, "off", release="this one")
    _forget(repo, broken=True)
    assert "cannot be read" in _one_run(tmp_path, made)[1].blocker_summary
    assert _committed_file(repo) == "protected"


@SCHEDULERS
def test_a_persons_text_next_to_waiting_work_is_left_alone(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", owns=f"src/one.py`, `{PROTECTED}")
    _during_each_launch(monkeypatch, lambda: (
        (repo / "src").mkdir(exist_ok=True), (repo / "src/one.py").write_text("done\n", encoding="utf-8")))
    assert _one_run(tmp_path, made, scheduler, mode="manual", replies=["complete"])[1].phases["ONE"] == "awaiting_phase_closeout"
    (repo / PROTECTED).write_text("a person's text\n", encoding="utf-8")
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"]) == ([], "complete")
    assert _git(repo, "show", "--name-only", "--format=", "HEAD") == "src/one.py"
    assert (repo / PROTECTED).read_text(encoding="utf-8") == "a person's text\n"


# --- a plan step that waits, and an amended roadmap ---------------------------------------------------


def _amend_the_roadmap(repo, roadmap):
    with roadmap.open("a", encoding="utf-8") as file:
        file.write("\nAmended.\n")
    commit_fixture_paths(repo, "amend the roadmap", roadmap)


@SCHEDULERS
@pytest.mark.parametrize("bundle, allows", [("named by the plan", False), ("named by the plan", True), ("given to the run", True), ("none", False)])
def test_a_waiting_plan_step_has_its_plan_after_the_roadmap_changed(tmp_path, monkeypatch, scheduler, bundle, allows):
    """An earlier release left the step uncommitted. Its plan is for the old roadmap, and no launch names it."""
    made = repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch, allowed=[PROTECTED] if allows else [])
    if bundle != "given to the run":
        monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    with monkeypatch.context() as patch:
        _during_each_launch(patch, lambda: (
            _new_plan(repo, roadmap, plans, bundle=BUNDLE if bundle == "named by the plan" else None),
            (repo / PROTECTED).write_text("done\n", encoding="utf-8")))
        patch.setattr(runner, "_refuse_a_commit_outside_the_limits", lambda *_args, **_options: None)
        _one_run(tmp_path, made, scheduler, replies=["planned"])
    hook.unlink()
    assert _committed_file(repo) == "protected"
    _forget_what_this_release_records(repo)
    _git(repo, "reset", "-q")
    _amend_the_roadmap(repo, roadmap)
    snapshot = _one_run(tmp_path, made, scheduler)[1]
    committed = allows or bundle == "none"
    assert _committed_file(repo) == ("done" if committed else "protected")
    if not committed:
        assert (snapshot.phases["ONE"], TEXT in snapshot.blocker_summary) == ("blocked", True)


@pytest.mark.parametrize("strict", ["phase-plan-v0-ONE.md", "phase-plan-v2-ONE.md", "phase-plan-v2-MORE-ONE.md"])
@pytest.mark.parametrize("other", ["names no bundle", "names a looser bundle"])
def test_of_two_plans_the_looser_one_does_not_win(tmp_path, monkeypatch, strict, other):
    repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch)
    _new_plan(repo, roadmap, plans, bundle=BUNDLE).rename(repo / "plans" / strict)
    loose = repo / "bundles" / "loose.json"
    _write_bundle(repo, roadmap, loose, allowed=[PROTECTED])
    _new_plan(repo, roadmap, plans, bundle="bundles/loose.json" if other == "names a looser bundle" else None)
    blocker, _ways_on = _asked_for_the_plan_step(repo, roadmap, given=None)
    assert TEXT in blocker["blocker_summary"]


def test_the_plan_of_another_roadmap_does_not_count(tmp_path, monkeypatch):
    repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch, allowed=[PROTECTED])
    other = _new_plan(repo, roadmap, plans, owns="src/one.py").rename(repo / "plans" / "phase-plan-v2-ONE.md")
    other.write_text(other.read_text(encoding="utf-8").replace("phase-plans-v1", "phase-plans-v2"), encoding="utf-8")
    _new_plan(repo, roadmap, plans)
    assert _asked_for_the_plan_step(repo, roadmap, given=BUNDLE) is None


def test_only_a_plan_step_takes_an_old_plan_from_the_folder(tmp_path, monkeypatch):
    repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch, allowed=[PROTECTED])
    _new_plan(repo, roadmap, plans)
    blocker, _ways_on = _asked_for_the_plan_step(repo, roadmap, given=BUNDLE, plan_step=False)
    assert TEXT in blocker["blocker_summary"]


def _asked_for_the_plan_step(repo, roadmap, *, given, plan_step=True):
    _amend_the_roadmap(repo, roadmap)
    (repo / PROTECTED).write_text("done\n", encoding="utf-8")
    _git(repo, "add", "-A")
    return runner._refuse_a_commit_outside_the_limits(
        repo, roadmap, "ONE", _git(repo, "write-tree"), plan_step=plan_step, source_bundle_path=given, pipeline_mode=None)


# --- the other ways to a commit --------------------------------------------------------------------


@SCHEDULERS
def test_a_reason_does_not_get_a_protected_file_through(tmp_path, monkeypatch, scheduler):
    """``--closeout-allow-unowned`` is for files that the plan does not own, not for the bundle's."""
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _waiting(tmp_path, monkeypatch, made, scheduler)
    before = _head(repo)
    for _again in range(2):
        _launched, snapshot = _loop(
            tmp_path, *made, scheduler=scheduler, max_phases=1, closeout_mode="commit", allow_unowned_reason="I want it")
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)


@SCHEDULERS
def test_a_commit_whose_push_failed_is_pushed_again(tmp_path, monkeypatch, scheduler):
    """The commit exists. That the bundle became stricter since then changes nothing about it."""
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", allowed=[PROTECTED])
    hook = tmp_path / "remote.git" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    _launched, snapshot = _one_run(tmp_path, made, scheduler, mode="push")
    assert (snapshot.phases["ONE"], snapshot.blocker_class, _committed_file(repo)) == (
        "blocked", runner.PUSH_FAILED_BLOCKER_CLASS, "done")
    hook.unlink()
    _write_bundle(repo, roadmap, tmp_path / "strict.json")
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", str(tmp_path / "strict.json"))
    assert _one_run(tmp_path, made, scheduler, mode="push")[1].phases["ONE"] == "complete"
    assert _pushed(tmp_path, repo) == _head(repo)


def test_the_check_asks_git_for_the_files_and_refuses_if_git_fails(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", allowed=[PROTECTED])
    before = _head(repo)
    real = subprocess.run

    def run(command, *args, **options):
        if "diff-tree" in command and "--no-renames" in command:
            raise subprocess.CalledProcessError(128, command)
        return real(command, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(runner.subprocess, "run", run)
        snapshot = _one_run(tmp_path, made)[1]
    assert (snapshot.phases["ONE"], _head(repo)) == ("awaiting_phase_closeout", before)
    assert "Commit closeout failed during write_limits" in read_events(repo)[-1]["blocker"]["blocker_summary"]
    assert _one_run(tmp_path, made)[1].phases["ONE"] == "complete"
    assert _committed_file(repo) == "done"


def test_a_failing_git_is_an_error_and_not_an_empty_commit(tmp_path, monkeypatch):
    repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    with pytest.raises(subprocess.CalledProcessError):
        runner._refuse_a_commit_outside_the_limits(
            repo, roadmap, "ONE", "0" * 40, plan_step=False, source_bundle_path=BUNDLE, pipeline_mode=None)


def test_moving_a_protected_file_away_counts_as_a_change_of_it(tmp_path, monkeypatch):
    repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _git(repo, "mv", PROTECTED, "docs/other.md")
    blocker, _ways_on = runner._refuse_a_commit_outside_the_limits(
        repo, roadmap, "ONE", _git(repo, "write-tree"), plan_step=False, source_bundle_path=BUNDLE, pipeline_mode=None)
    assert TEXT in blocker["blocker_summary"]


def test_every_closeout_of_a_run_is_given_its_bundle():
    source = Path(runner.__file__).read_text(encoding="utf-8")
    calls = re.findall(r"(?<!def )_perform_phase_closeout(?:_impl)?\((.*?)\n\s*\)", source, re.S)
    assert len(calls) == 4
    assert all("source_bundle_path=" in call and "pipeline_mode=" in call for call in calls)


def test_the_runner_makes_its_commits_in_one_place():
    """All others must pass ``_refuse_a_commit_outside_the_limits`` too."""
    source = Path(runner.__file__).read_text(encoding="utf-8")
    check = source.index("outside = _refuse_a_commit_outside_the_limits(")
    commits = [match.start() for match in re.finditer(r'_run_git_closeout\(repo, "commit"|= _fab_object_gate_commit\(', source)]
    assert len(commits) == 3 and min(commits) > check
    assert "\ndef " not in source[check:max(commits)]


# --- the printed command ---------------------------------------------------------------------------


@SCHEDULERS
@pytest.mark.parametrize("way", ["undo", "commit"])
def test_the_printed_reopen_works_for_a_phase_that_never_ran(tmp_path, monkeypatch, scheduler, way):
    made = repo, roadmap, plans = _required_by_the_plan(tmp_path, monkeypatch, "execution", owns="src/one.py")
    old = _sha256(repo / BUNDLE)
    _write_bundle(repo, roadmap, repo / BUNDLE)
    limits._record_in_plan(repo, plans, old)
    commit_fixture_paths(repo, "a bundle that does not protect itself", repo / BUNDLE, plans["ONE"])
    (repo / PROTECTED).write_text("a person's text\n", encoding="utf-8")
    for _run in range(2):
        launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert launched == []
    assert "--phase ONE" in snapshot.blocker_summary and TEXT in snapshot.blocker_summary
    if way == "undo":
        _git(repo, "checkout", "--", PROTECTED)
    else:
        old = _sha256(repo / BUNDLE)
        _write_bundle(repo, roadmap, repo / BUNDLE)
        limits._record_in_plan(repo, plans, old)
        commit_fixture_paths(repo, "a person's change", repo / PROTECTED, repo / BUNDLE, plans["ONE"])
    assert _reopen(repo, snapshot.blocker_summary) == 0
    launched, snapshot = _one_run(tmp_path, made, scheduler, leaves="src/one.py")
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "complete")


@pytest.mark.parametrize("change", ["deleted", "renamed"])
def test_the_printed_reopen_names_the_phase_whose_plan_is_gone(tmp_path, monkeypatch, change):
    made = repo, _roadmap, plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _one_run(tmp_path, made)
    plan = plans["ONE"]
    plan.unlink() if change == "deleted" else plan.rename(plan.with_name("one.md"))
    text = _one_run(tmp_path, made)[1].blocker_summary
    assert TEXT in text and "--phase ONE" in text
