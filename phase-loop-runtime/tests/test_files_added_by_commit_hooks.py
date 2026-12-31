"""A Git hook can add files to the runner's commit after the check of the write limits. Every launch is stubbed."""
from __future__ import annotations

import re
import subprocess

import pytest

from phase_loop_runtime import runner
from phase_loop_runtime.events import event_read_paths, read_events
from phase_loop_runtime.reconcile import reconcile
from phase_loop_test_utils import commit_fixture_paths, write_phase_plan
from test_commits_within_the_limits import _new_plan
from test_concurrent_blocked_dependencies_2737 import _loop, _record
from test_repair_write_limits import (
    BUNDLE, PROTECTED, _committed_file, _during_each_launch, _head, _one_run, _reopen, _with_bundle, _write_bundle)
from test_runner_verification_wins import _git, _pushed
from test_stale_verified_report_2789 import SCHEDULERS

OWN = "src/one.py"
STAGES = f"printf 'hook\\n' > {PROTECTED}; git add {PROTECTED}"
HOOKS = {"pre-commit": STAGES, "post-commit": f"{STAGES}; git commit -q --amend --no-edit",
         "post-commit, a second commit": f"{STAGES}; git commit -q -m hook"}


def _hook(repo, name, text):
    path = repo / ".git" / "hooks" / name.partition(",")[0]
    path.parent.mkdir(exist_ok=True)
    path.write_text(f'#!/bin/sh\n[ -n "$BUSY" ] && exit 0\nexport BUSY=1\n{text}\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def _made(tmp_path, monkeypatch, step="execution", **options):
    made = repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "execution", owns=OWN, **options)
    _write_bundle(repo, roadmap, repo / BUNDLE, **options)
    commit_fixture_paths(repo, "a bundle that does not protect itself", repo / BUNDLE)
    if step == "plan step":
        plans["ONE"].unlink()
        _git(repo, "commit", "-qam", "no plan")
        _during_each_launch(monkeypatch, lambda: _new_plan(repo, roadmap, plans, owns=OWN))
    return made


def _run(tmp_path, made, scheduler, step="execution", mode="commit"):
    return _one_run(tmp_path, made, scheduler, leaves=OWN, mode=mode, replies=["planned" if step == "plan step" else "uncommitted"])[1]


@SCHEDULERS
@pytest.mark.parametrize("hook", HOOKS)
@pytest.mark.parametrize("step", ["execution", "plan step"])
def test_a_commit_with_a_file_that_a_hook_added_stops_for_a_person(tmp_path, monkeypatch, scheduler, hook, step):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch, step)
    remote, before = _pushed(tmp_path, repo), _head(repo)
    path = _hook(repo, hook, HOOKS[hook])
    snapshot = _run(tmp_path, made, scheduler, step, "push")
    path.unlink()
    commit = _head(repo)
    assert commit != before and _committed_file(repo) == "hook", "nothing is taken back"
    assert (snapshot.phases["ONE"], snapshot.human_required) == ("blocked", True)
    assert f"({PROTECTED})" in snapshot.blocker_summary and commit[:12] in snapshot.blocker_summary
    assert _pushed(tmp_path, repo) == remote
    for _again in range(2):
        launched, snapshot = _one_run(tmp_path, made, scheduler, leaves=OWN, mode="push")
        assert (launched, snapshot.phases["ONE"], _head(repo)) == ([], "blocked", commit)
    assert _pushed(tmp_path, repo) == remote


@SCHEDULERS
@pytest.mark.parametrize("way", ["take it out", "keep it"])
def test_the_printed_ways_lead_on(tmp_path, monkeypatch, scheduler, way):
    made = repo, roadmap, _plans = _made(tmp_path, monkeypatch)
    path = _hook(repo, "pre-commit", STAGES)
    text = _run(tmp_path, made, scheduler, mode="push").blocker_summary
    path.unlink()
    if way == "take it out":
        assert "git revert" in text
        _git(repo, "revert", "--no-edit", re.search(r"commit ([0-9a-f]{12})", text).group(1))
    else:
        _write_bundle(repo, roadmap, repo / BUNDLE)
        commit_fixture_paths(repo, "the bundle again", repo / BUNDLE)
    assert _reopen(repo, text) == 0
    launched, snapshot = _one_run(tmp_path, made, scheduler, leaves=OWN, mode="push", replies=["uncommitted" if way == "take it out" else "complete"])
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "complete"), snapshot.blocker_summary
    assert _committed_file(repo) == ("protected" if way == "take it out" else "hook")


@pytest.mark.parametrize("hook", ["pre-commit", "post-commit"])
@pytest.mark.parametrize("case", ["allowed by plan and bundle", "only the phase's own file", "no bundle"])
def test_other_hooks_do_not_stop_a_phase(tmp_path, monkeypatch, hook, case):
    allowed = case == "allowed by plan and bundle"
    made = repo, _roadmap, _plans = _with_bundle(
        tmp_path, monkeypatch, "execution", owns=f"{OWN}`, `{PROTECTED}" if allowed else OWN, allowed=[PROTECTED] if allowed else [])
    if case == "no bundle":
        monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    added = OWN if case == "only the phase's own file" else PROTECTED
    _hook(repo, hook, HOOKS[hook].replace(PROTECTED, added))
    snapshot = _run(tmp_path, made, "off", mode="push")
    assert (snapshot.phases["ONE"], _pushed(tmp_path, repo)) == ("complete", _head(repo))
    assert _git(repo, "show", f"HEAD:{added}") == "hook"


@SCHEDULERS
def test_no_other_phase_pushes_the_commit(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    remote = _pushed(tmp_path, repo)
    path = _hook(repo, "pre-commit", STAGES)
    text = _run(tmp_path, made, scheduler, mode="push").blocker_summary
    path.unlink()
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")

    def two():
        return _loop(tmp_path, *made, scheduler=scheduler, max_phases=1, closeout_mode="push", phase="TWO",
                     replies={"TWO": ["uncommitted"]})[1]

    snapshot = two()
    assert _git(repo, "show", "HEAD:src/two.py") == "done", "its own work is committed"
    assert (snapshot.phases["TWO"], _pushed(tmp_path, repo)) == ("blocked", remote)
    assert (two().phases["TWO"], _pushed(tmp_path, repo)) == ("blocked", remote), "the push is tried again, with the same answer"
    failure = [event["metadata"]["closeout"]["push_failure"] for event in read_events(repo)
               if (event.get("metadata") or {}).get("closeout", {}).get("push_failure")]
    assert [item["refusal_reason"] for item in failure] == [runner.COMMIT_HELD_BACK_REASON] * 2
    assert _reopen(repo, text) == 0
    assert (two().phases["TWO"], _pushed(tmp_path, repo)) == ("complete", _head(repo))


def _held(repo, source="HEAD", ref="somewhere"):
    found = runner._commits_held_back(repo, source, "origin", ref)
    return found[0]["commit"] if found else None


def _rewrite(tmp_path, repo, before, how):
    """The held commit gets another hash."""
    if how == "rebase":
        _git(repo, "checkout", "-q", "-b", "other", before)
        (repo / "other.md").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "other.md")
        _git(repo, "commit", "-qm", "somebody else")
        _git(repo, "checkout", "-q", "-")
        _git(repo, "rebase", "-q", "other")
    elif how == "message":
        _git(repo, "commit", "-q", "--amend", "-m", "a better message")
    elif how == "squash":
        (repo / "more.md").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "more.md")
        _git(repo, "commit", "-qm", "more")
        _git(repo, "reset", "-q", "--soft", before)
        _git(repo, "commit", "-qm", "both in one")
    else:
        (repo / PROTECTED).write_text("another text\n", encoding="utf-8")
        _git(repo, "commit", "-qa", "--amend", "--no-edit")


@SCHEDULERS
@pytest.mark.parametrize("how", ["rebase", "message", "squash", "other text"])
def test_another_hash_does_not_release_the_commit(tmp_path, monkeypatch, scheduler, how):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    remote, before = _pushed(tmp_path, repo), _head(repo)
    path = _hook(repo, "pre-commit", STAGES)
    text = _run(tmp_path, made, scheduler, mode="push").blocker_summary
    path.unlink()
    commit = _head(repo)
    _rewrite(tmp_path, repo, before, how)
    assert subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, "HEAD"]).returncode == 1
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")

    def two():
        return _loop(tmp_path, *made, scheduler=scheduler, max_phases=1, closeout_mode="push", phase="TWO",
                     replies={"TWO": ["uncommitted"]})[1]

    for _again in range(2):
        snapshot = two()
        assert (snapshot.phases["TWO"], _pushed(tmp_path, repo)) == ("blocked", remote)
        advice = " ".join(next(event["blocker"]["required_human_inputs"] for event in reversed(read_events(repo))
                               if event["phase"] == "TWO" and (event.get("blocker") or {}).get("required_human_inputs")))
        assert commit in advice and "by hand" not in advice and "rebase onto" not in advice
    assert _reopen(repo, text) == 0
    assert (two().phases["TWO"], _pushed(tmp_path, repo)) == ("complete", _head(repo))


def test_the_rebased_commit_counts_after_its_file_was_put_back(tmp_path, monkeypatch):
    """The text of the file is still in the history that a push would publish."""
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    before = _head(repo)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off")
    path.unlink()
    commit = _head(repo)
    _rewrite(tmp_path, repo, before, "rebase")
    _git(repo, "checkout", before, "--", PROTECTED)
    _git(repo, "commit", "-qm", "put it back")
    assert _held(repo) == commit
    _git(repo, "branch", "rebased")
    _git(repo, "reset", "-q", "--hard", before)
    assert (_held(repo), _held(repo, "rebased"), _held(repo, commit)) == (None, commit, commit), "the pushed commit counts, not HEAD"


def test_a_branch_without_the_commit_and_its_change_can_be_pushed(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    before = _head(repo)
    path = _hook(repo, "pre-commit", f"{STAGES}; mkdir -p docs; printf 'index\\n' > docs/index.md; git add docs/index.md")
    _run(tmp_path, made, "off")
    path.unlink()
    commit = _head(repo)
    assert _held(repo) == commit
    assert _held(repo, "no-such-branch") == commit, "Git cannot tell"
    _git(repo, "reset", "-q", "--soft", before)
    _git(repo, "reset", "-q", before, "--", PROTECTED)
    _git(repo, "commit", "-qm", "without the protected file")
    assert _git(repo, "show", "HEAD:docs/index.md") == "index"
    assert _held(repo) is None
    _git(repo, "reset", "-q", "--hard", before)
    assert _held(repo) is None
    (repo / PROTECTED).write_text("somebody else\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "a change from the remote branch")
    assert _held(repo) == commit
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert _held(repo, ref="refs/heads/main") is None


def test_a_file_that_the_hook_made_counts_too(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    before = _head(repo)
    path = _hook(repo, "pre-commit", "printf '{}\\n' > pipeline.definition.json; git add pipeline.definition.json")
    _run(tmp_path, made, "off")
    path.unlink()
    commit = _head(repo)
    _rewrite(tmp_path, repo, before, "squash")
    assert _held(repo) == commit
    _git(repo, "rm", "-q", "pipeline.definition.json")
    _git(repo, "commit", "-q", "--amend", "--no-edit")
    assert _held(repo) is None


@pytest.mark.parametrize(("folder", "phase"), [("specs", "one"), ("other", "one"), ("specs", "TWO"), ("moved", "one")])
def test_only_a_reopen_for_the_same_roadmap_and_phase_releases_the_commit(tmp_path, monkeypatch, folder, phase):
    made = repo, roadmap, _plans = _made(tmp_path, monkeypatch)
    _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off")
    event = next(event for event in reversed(read_events(repo)) if event.get("roadmap"))
    where = tmp_path / "an earlier place" if folder == "moved" else repo
    events = [*read_events(repo), {**event, "action": "phase_reopen", "phase": phase, "metadata": {}, "repo": str(where),
                                   "roadmap": str(where / ("specs" if folder == "moved" else folder) / roadmap.name)}]
    monkeypatch.setattr(runner, "read_events", lambda _repo: events)
    assert (_held(repo) is None) is (folder != "other" and phase == "one")


def _run_two(tmp_path, made):
    return _loop(tmp_path, *made, scheduler="off", max_phases=1, closeout_mode="push", phase="TWO", replies={"TWO": ["uncommitted"]})[1]


def _advice(repo, phase="TWO"):
    return next(event["blocker"] for event in reversed(read_events(repo))
                if event.get("phase") == phase and (event.get("blocker") or {}).get("required_human_inputs"))


def _change_the_roadmap(repo, roadmap, state):
    """A person changes the roadmap while a commit of ONE is held. Returns what the runs use from now on."""
    text, new = roadmap.read_text(encoding="utf-8"), roadmap
    if state == "ONE amended":
        text = text.replace("(ONE)\n", "(ONE)\nA new sentence.\n", 1)
    elif state == "ONE removed":
        text = re.sub(r"(?s)### Phase 1 .*?(?=### Phase 2)", "", text).replace("- ONE\n", "- (none)\n")
    else:
        new = roadmap.with_name("phase-plans-v2.md")
        if state == "old roadmap gone":
            roadmap.unlink()
        else:
            roadmap.write_text(text.replace("\n", "\n\n> **Status: superseded** by phase-plans-v2.md\n", 1), encoding="utf-8")
    new.write_text(text, encoding="utf-8")
    for plan in (repo / "plans").glob("*.md"):
        plan.unlink()
    plans = {name: write_phase_plan(repo, name, new, owned_files=(f"src/{name.lower()}.py",))
             for name in ("ONE", "TWO") if f"({name})" in text}
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "the roadmap has changed")
    return repo, new, plans


@pytest.mark.parametrize("way", ["keep it", "take it out"])
@pytest.mark.parametrize("state", ["ONE amended", "ONE removed", "old roadmap gone", "old roadmap superseded"])
def test_the_printed_command_works_after_the_roadmap_has_changed(tmp_path, monkeypatch, capsys, state, way):
    repo, roadmap, _plans = made = _made(tmp_path, monkeypatch)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off", mode="push")
    path.unlink()
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    remote, commit = _pushed(tmp_path, repo), _head(repo)
    made = _repo, now, _plans = _change_the_roadmap(repo, roadmap, state)
    assert _run_two(tmp_path, made).phases["TWO"] == "blocked"
    text = " ".join(_advice(repo)["required_human_inputs"])
    assert commit in text and "phase ONE" in text and "specs/phase-plans-v1.md" in text
    assert "is no longer in the branch" in text
    assert commit[:12] in _advice(repo)["blocker_summary"] and _pushed(tmp_path, repo) == remote
    if way == "take it out":
        _git(repo, "revert", "--no-edit", commit)
    before, events = reconcile(repo, now), len(read_events(repo))
    capsys.readouterr()
    assert _reopen(repo, text) == 0
    assert commit in capsys.readouterr().out
    after = reconcile(repo, now)
    assert (after.phases, after.ledger_warnings, after.blocker_summary) == (before.phases, before.ledger_warnings, before.blocker_summary)
    assert [event["action"] for event in read_events(repo)[events:]] == [runner.HELD_COMMIT_RELEASED_ACTION]
    assert (_run_two(tmp_path, made).phases["TWO"], _pushed(tmp_path, repo)) == ("complete", _head(repo))
    assert _reopen(repo, text) == 2 if state in {"ONE amended", "ONE removed"} else True, "nothing is held any more"


def _run_one_again(tmp_path, made, reply="uncommitted"):
    launched, snapshot = _loop(
        tmp_path, *made, scheduler="off", max_phases=1, closeout_mode="push", phase="ONE", replies={"ONE": [reply]}, leaves=OWN)
    return launched, snapshot


def _new_work_for_one(repo):
    (repo / OWN).write_text("old\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "ONE has work again")


@pytest.mark.parametrize("way", ["keep it", "take it out", "keep it, and HEAD was detached for a run"])
@pytest.mark.parametrize("next_launch", ["finds nothing to commit", "has work"])
@pytest.mark.parametrize("state", ["ONE amended", "old roadmap gone"])
def test_a_phase_that_waits_for_its_own_commit_is_pushed_after_the_printed_command(
        tmp_path, monkeypatch, state, next_launch, way):
    repo, roadmap, _plans = made = _made(tmp_path, monkeypatch)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off", mode="push")
    path.unlink()
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    remote, commit = _pushed(tmp_path, repo), _head(repo)
    made = _repo, now, _plans = _change_the_roadmap(repo, roadmap, state)
    _new_work_for_one(repo)
    launched, snapshot = _run_one_again(tmp_path, made)
    assert (launched, snapshot.phases["ONE"], _pushed(tmp_path, repo)) == (["ONE"], "blocked", remote)
    inputs = snapshot.required_human_inputs
    assert commit in inputs[0] and inputs[-1].endswith("it pushes and finishes ONE.")
    if way == "take it out":
        _git(repo, "revert", "--no-edit", commit)
    if "detached" in way:
        branch = _git(repo, "branch", "--show-current")
        _git(repo, "checkout", "-q", "--detach")
        assert _run_one_again(tmp_path, made)[0] == []
        failure = runner._failed_closeout_push(repo, now, "ONE")["push_failure"]
        assert failure["refusal_reason"] == "missing_push_target"
        _git(repo, "checkout", "-q", branch)
    assert _reopen(repo, inputs[0]) == 0
    assert (reconcile(repo, now).phases["ONE"], _held(repo)) == ("blocked", None)
    launched, snapshot = _run_one_again(tmp_path, made, "uncommitted" if next_launch == "has work" else "complete")
    assert (launched, snapshot.phases["ONE"], _pushed(tmp_path, repo)) == ([], "complete", _head(repo))


@SCHEDULERS
@pytest.mark.parametrize("then", ["a person is needed", "the new run is blocked", "the branch is reset"])
def test_one_reopen_leads_on_if_the_phase_no_longer_stops_for_its_push(tmp_path, monkeypatch, scheduler, then):
    repo, roadmap, _plans = made = first = _made(tmp_path, monkeypatch)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, scheduler, mode="push")
    path.unlink()
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    remote, commit = _pushed(tmp_path, repo), _head(repo)
    made = _change_the_roadmap(repo, roadmap, "ONE amended")
    _new_work_for_one(repo)
    text = _run_one_again(tmp_path, made)[1].required_human_inputs[0]
    assert commit in text and runner._failed_closeout_push(repo, roadmap, "ONE")
    if then == "the branch is reset":
        _git(repo, "reset", "-q", "--hard", f"{commit}^")
        made = first
    else:
        made = _change_the_roadmap(repo, roadmap, "ONE amended")
        _new_work_for_one(repo)
        if then == "a person is needed":
            _record(repo, roadmap, "ONE", "blocked-human")
        else:
            assert _run_one_again(tmp_path, made, "blocked")[0] == ["ONE"]
    assert (reconcile(repo, roadmap).phases["ONE"], _pushed(tmp_path, repo)) == ("blocked", remote)
    assert _reopen(repo, text) == 0
    assert (reconcile(repo, roadmap).phases["ONE"], _held(repo)) == ("planned", None)
    launched, snapshot = _run_one_again(tmp_path, made)
    assert (launched, snapshot.phases["ONE"], _pushed(tmp_path, repo)) == (["ONE"], "complete", _head(repo))


def test_the_stop_of_an_earlier_phase_does_not_replace_the_push_that_a_phase_waits_for(tmp_path, monkeypatch):
    repo, roadmap, _plans = made = _made(tmp_path, monkeypatch)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off", mode="push")
    path.unlink()
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    roadmap.write_text(
        re.sub(r"(?s)(### Phase 1 .*?)(### Phase 2 .*)", r"\2\n\1", roadmap.read_text(encoding="utf-8")), encoding="utf-8")
    made = _change_the_roadmap(repo, roadmap, "ONE amended")
    _new_work_for_one(repo)
    text = _run_one_again(tmp_path, made)[1].required_human_inputs[0]
    _record(repo, roadmap, "TWO", "blocked-human")
    before = reconcile(repo, roadmap)
    assert (before.current_phase, before.phases["ONE"]) == ("TWO", "blocked")
    assert _reopen(repo, text) == 0
    assert (reconcile(repo, roadmap).phases, _held(repo)) == (before.phases, None)
    launched, snapshot = _run_one_again(tmp_path, made)
    assert (launched, snapshot.phases["ONE"], _pushed(tmp_path, repo)) == ([], "complete", _head(repo))


def test_two_held_commits_of_one_phase_end_with_one_command(tmp_path, monkeypatch):
    repo, roadmap, _plans = made = _made(tmp_path, monkeypatch)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off", mode="push")
    path.unlink()
    remote, first = _pushed(tmp_path, repo), _head(repo)
    made = _repo, now, _plans = _change_the_roadmap(repo, roadmap, "ONE amended")
    _new_work_for_one(repo)
    _write_bundle(repo, now, repo / BUNDLE)
    commit_fixture_paths(repo, "a new bundle", repo / BUNDLE)
    path = _hook(repo, "pre-commit", STAGES.replace("hook", "again"))
    assert _run_one_again(tmp_path, made)[1].phases["ONE"] == "blocked"
    path.unlink()
    second = _head(repo)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    made = _change_the_roadmap(repo, now, "ONE amended")
    _new_work_for_one(repo)
    launched, snapshot = _run_one_again(tmp_path, made)
    assert (launched, snapshot.phases["ONE"], _pushed(tmp_path, repo)) == (["ONE"], "blocked", remote)
    inputs = snapshot.required_human_inputs
    assert first in inputs[0] and second in inputs[1]
    assert _reopen(repo, inputs[0]) == 0
    assert _held(repo) is None
    launched, snapshot = _run_one_again(tmp_path, made)
    assert (launched, snapshot.phases["ONE"], _pushed(tmp_path, repo)) == ([], "complete", _head(repo))


def test_a_push_that_waits_for_another_phase_does_not_keep_its_own_phase_from_a_reopen(tmp_path, monkeypatch):
    repo, roadmap, _plans = made = _made(tmp_path, monkeypatch)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off", mode="push")
    path.unlink()
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    commit = _head(repo)
    made = _change_the_roadmap(repo, roadmap, "ONE amended")
    assert _run_two(tmp_path, made).phases["TWO"] == "blocked"
    assert _reopen(repo, "`phase-loop reopen --roadmap specs/phase-plans-v1.md --phase TWO --reason why`") == 0
    assert (read_events(repo)[-1]["action"], _held(repo)) == ("phase_reopen", commit)


@pytest.mark.parametrize(("roadmap", "dirty", "says"), [
    ("specs/gone.md", False, "roadmap not found"), ("specs/phase-plans-v1.md", True, "working tree is dirty")])
def test_a_damaged_ledger_leaves_the_refusals_as_they_are(tmp_path, monkeypatch, capsys, roadmap, dirty, says):
    repo, _roadmap, _plans = made = _made(tmp_path, monkeypatch)
    _run(tmp_path, made, "off")
    next(path for path in event_read_paths(repo) if path.exists()).write_text("{damaged\n", encoding="utf-8")
    if dirty:
        (repo / OWN).write_text("dirt\n", encoding="utf-8")
    capsys.readouterr()
    assert _reopen(repo, f"`phase-loop reopen --roadmap {roadmap} --phase ONE --reason why`") != 0
    assert says in capsys.readouterr().err


@pytest.mark.parametrize(("roadmap", "phase", "says"), [
    ("specs/phase-plans-v1.md", "TWO", "Only complete or blocked phases"), ("specs/gone.md", "ONE", "roadmap not found")])
def test_a_phase_without_a_held_commit_is_refused_as_before(tmp_path, monkeypatch, capsys, roadmap, phase, says):
    repo, _roadmap, _plans = made = _made(tmp_path, monkeypatch)
    _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, made, "off", mode="push")
    events = len(read_events(repo))
    assert _reopen(repo, f"`phase-loop reopen --roadmap {roadmap} --phase {phase} --reason why`") != 0
    assert says in capsys.readouterr().err
    assert len(read_events(repo)) == events and _held(repo) == _head(repo)


def test_a_phase_that_can_be_reopened_is_reopened_as_before(tmp_path, monkeypatch):
    repo, _roadmap, _plans = made = _made(tmp_path, monkeypatch)
    _hook(repo, "pre-commit", STAGES)
    text = _run(tmp_path, made, "off", mode="push").blocker_summary
    assert _reopen(repo, text) == 0
    assert (read_events(repo)[-1]["action"], _held(repo)) == ("phase_reopen", None)


def test_two_held_commits_are_both_named_and_released_one_by_one(tmp_path, monkeypatch):
    repo, roadmap, plans = _made(tmp_path, monkeypatch)
    remote = _pushed(tmp_path, repo)
    path = _hook(repo, "pre-commit", STAGES)
    _run(tmp_path, (repo, roadmap, plans), "off", mode="push")
    one = _head(repo)
    path.unlink()
    _write_bundle(repo, roadmap, repo / BUNDLE, phase="TWO")
    commit_fixture_paths(repo, "a bundle for TWO", repo / BUNDLE)
    path = _hook(repo, "pre-commit", STAGES.replace("hook", "again"))
    _run_two(tmp_path, (repo, roadmap, plans))
    path.unlink()
    two = _head(repo)
    found = runner._commits_held_back(repo, "HEAD", "origin", "somewhere")
    assert [(item["phase"], item["commit"]) for item in found] == [("ONE", one), ("TWO", two)]
    failure = {"source": "head", "remote": "origin", "push_ref": "main", "refusal_reason": runner.COMMIT_HELD_BACK_REASON, "held_back": found}
    blocker = runner._push_failed_blocker("THREE", {"closeout_commit": two, "push_failure": failure})
    first, second = blocker["required_human_inputs"][:2]
    assert one in first and "--phase ONE" in first and two in second and "--phase TWO" in second
    assert all(name in blocker["blocker_summary"] for name in (one[:12], two[:12]))
    assert _reopen(repo, first) == 0
    assert _held(repo) == two
    assert _reopen(repo, second) == 0
    assert _held(repo) is None and _pushed(tmp_path, repo) == remote


@SCHEDULERS
@pytest.mark.parametrize("bundle", ["gone", "changed"])
def test_a_plan_whose_bundle_cannot_be_used_stops_with_the_commit_and_a_way_on(tmp_path, monkeypatch, scheduler, bundle):
    made = repo, roadmap, plans = _made(tmp_path, monkeypatch)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    plans["ONE"].unlink()
    _git(repo, "commit", "-qam", "no plan")
    remote = _pushed(tmp_path, repo)

    def planner():
        plan = _new_plan(repo, roadmap, plans, owns=OWN, bundle=BUNDLE)
        text = plan.read_text(encoding="utf-8")
        plan.write_text(
            text.replace(BUNDLE, "bundles/gone.json") if bundle == "gone"
            else re.sub(r"(source_bundle_sha256: ).*", r"\g<1>" + "0" * 64, text), encoding="utf-8")

    _during_each_launch(monkeypatch, planner)
    path = _hook(repo, "pre-commit", "mkdir -p docs; for n in 1 2 3 4 5 6; do echo x > docs/$n.md; done; git add docs")
    snapshot = _run(tmp_path, made, scheduler, "plan step", "push")
    path.unlink()
    text = snapshot.blocker_summary
    assert (snapshot.phases["ONE"], snapshot.human_required, _pushed(tmp_path, repo)) == ("blocked", True, remote)
    assert _head(repo)[:12] in text and "docs/1.md" in text and "docs/6.md" not in text and "and 1 more" in text
    assert "source bundle" in text and "does not push this branch" in text
    commit = _head(repo)
    _git(repo, "reset", "-q", "--soft", "HEAD~2")
    _git(repo, "commit", "-qm", "two in one")
    assert _held(repo) == commit
    assert _reopen(repo, text) == 0
    assert _held(repo) is None


@SCHEDULERS
def test_a_commit_that_git_cannot_read_stops_for_a_person(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    remote, before = _pushed(tmp_path, repo), _head(repo)
    git = runner._git_output

    def failing(where, *args):
        if args[-1].endswith("^{tree}"):
            raise subprocess.CalledProcessError(128, ["git", *args])
        return git(where, *args)

    with monkeypatch.context() as patch:
        patch.setattr(runner, "_git_output", failing)
        snapshot = _run(tmp_path, made, scheduler, mode="push")
    assert _head(repo) != before
    for _again in range(2):
        assert (snapshot.phases["ONE"], snapshot.human_required, _pushed(tmp_path, repo)) == ("blocked", True, remote)
        assert "Git cannot tell which files" in snapshot.blocker_summary
        assert "push the branch yourself" in snapshot.blocker_summary
        snapshot = _run(tmp_path, made, scheduler, mode="push")
    assert _reopen(repo, snapshot.blocker_summary) == 0
    snapshot = _one_run(tmp_path, made, scheduler, leaves=OWN, mode="push", replies=["complete"])[1]
    assert snapshot.phases["ONE"] == "complete"
    assert _pushed(tmp_path, repo) == remote, "a run without a commit pushes nothing, as before"


def test_a_file_in_an_earlier_one_of_two_commits_counts(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    _hook(repo, "pre-commit", STAGES)
    _hook(repo, "post-commit", "printf 'x\\n' > src/more.py; git add src/more.py; git commit -q -m more")
    snapshot = _run(tmp_path, made, "off")
    assert _git(repo, "diff", "--name-only", "HEAD^", "HEAD") == "src/more.py"
    assert (snapshot.phases["ONE"], f"({PROTECTED})" in snapshot.blocker_summary) == ("blocked", True)


def test_a_person_decides_also_about_a_file_that_the_phase_left_earlier(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _made(tmp_path, monkeypatch)
    _hook(repo, "pre-commit", STAGES)
    monkeypatch.setattr(runner, "_own_earlier_files", lambda *_args: {PROTECTED})
    snapshot = _run(tmp_path, made, "off")
    assert (snapshot.phases["ONE"], snapshot.human_required) == ("blocked", True)
    assert snapshot.required_human_inputs
