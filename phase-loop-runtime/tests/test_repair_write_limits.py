"""A repair may write no more than the execution it finishes: the limits are those of the source bundle
that the execution was checked with. Every launch is stubbed; ONE's plan owns the file, the bundle
does not allow it."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
from types import SimpleNamespace

import pytest

import test_concurrent_blocked_dependencies_2737 as base
from phase_loop_runtime import discovery, lane_wave_executor, runner
from phase_loop_runtime.cli import main
from phase_loop_runtime.events import event_path, read_events
from phase_loop_runtime.launcher import AuthPreflightResult
from phase_loop_test_utils import commit_fixture_paths, write_phase_plan
from test_concurrent_blocked_dependencies_2737 import _loop
from test_runner_verification_wins import _checked, _git
from test_stale_verified_report_2789 import SCHEDULERS, _event, _head

PROTECTED = "docs/source.md"
BUNDLE = "bundles/bundle.json"  # a ``.pipeline`` folder would turn on branch governance


def _write_bundle(repo, roadmap, path, *, phase="ONE", allowed=(), itself=False):
    """``path``: absolute, so that the bundle may lie outside the repository. ``itself``: it is a protected
    file too, without a hash."""
    source = repo / PROTECTED
    path.write_text(json.dumps({
        "schema": "phase-source-bundle.v1",
        "phase": {"phase_id": phase, "phase_alias": phase, "phase_plan_path": f"plans/phase-plan-v1-{phase}.md"},
        "roadmap": {
            "path": roadmap.relative_to(repo).as_posix(), "sha256": hashlib.sha256(roadmap.read_bytes()).hexdigest()},
        "protected_sources": {"entries": [
            {"path": PROTECTED, "category": "specs", "sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
            *([{"path": BUNDLE, "category": "specs"}] if itself else [])]},
        "delegated_write_policy": {"owned_files": list(allowed)}, "source_files": [],
        "artifact_target_root": f".pipeline/artifacts/{phase}", "freshness": {"status": "fresh"},
    }), encoding="utf-8")


def _with_bundle(tmp_path, monkeypatch, start, *, owns=PROTECTED, allowed=()):
    made = _checked(tmp_path, monkeypatch, start, owns=owns)
    repo, roadmap, _plans = made
    (tmp_path / "passes").touch()
    source, bundle = repo / PROTECTED, repo / BUNDLE
    for path in (source, bundle):
        path.parent.mkdir(exist_ok=True)
    source.write_text("protected\n", encoding="utf-8")
    _write_bundle(repo, roadmap, bundle, allowed=allowed, itself=owns != PROTECTED)
    commit_fixture_paths(repo, "add a source bundle", source, bundle)
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", BUNDLE)
    return made


def _finish(tmp_path, repo, roadmap, plans, scheduler, leaves, modes=("commit",)):
    """Runs that each leave ``leaves`` behind and report verified work."""
    for mode in modes:
        _launched, snapshot = _loop(
            tmp_path, repo, roadmap, plans, scheduler=scheduler, max_phases=1, closeout_mode=mode,
            replies={"ONE": ["uncommitted"] * 6}, leaves=leaves)
    return snapshot.phases["ONE"]


@SCHEDULERS
@pytest.mark.parametrize("start", ["execution", "repair"])
@pytest.mark.parametrize("modes", [("commit", "commit", "commit"), ("manual", "commit", "commit")], ids=["commit", "manual first"])
def test_a_repair_keeps_the_limits_after_a_protected_file_changed(tmp_path, monkeypatch, scheduler, start, modes):
    """The execution or the repair itself changed the file, which no longer has the hash in the bundle."""
    repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, start)
    before = _head(repo)
    assert _finish(tmp_path, repo, roadmap, plans, scheduler, PROTECTED, modes) == "blocked"
    assert _head(repo) == before


@SCHEDULERS
def test_a_repair_keeps_the_limits_of_its_first_bundle(tmp_path, monkeypatch, scheduler):
    repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "repair", owns=BUNDLE)
    before = _head(repo)
    assert _finish(tmp_path, repo, roadmap, plans, scheduler, BUNDLE) == "blocked"
    assert _head(repo) == before


@SCHEDULERS
def test_a_repair_finishes_what_plan_and_bundle_allow(tmp_path, monkeypatch, scheduler):
    repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "repair", allowed=[PROTECTED])
    assert _finish(tmp_path, repo, roadmap, plans, scheduler, PROTECTED) != "blocked"
    assert _git(repo, "show", f"HEAD:{PROTECTED}") == "done"


@SCHEDULERS
def test_a_repair_that_reports_a_plan_step_leaves_the_files_to_a_person(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", allowed=[PROTECTED])
    before = _head(repo)
    _one_run(tmp_path, made, scheduler, replies=["half-done"])
    launched, snapshot = _one_run(tmp_path, made, scheduler, replies=["planned"])
    assert (launched, snapshot.phases["ONE"], _head(repo)) == (["ONE"], "blocked", before)
    assert (snapshot.blocker_class, snapshot.human_required) == ("dirty_worktree_conflict", True)
    assert snapshot.blocker_summary.startswith("Phase planning turn produced dirty paths") and PROTECTED in snapshot.blocker_summary
    assert "--phase ONE" in " ".join(snapshot.required_human_inputs)


@SCHEDULERS
def test_a_repair_goes_on_after_a_person_committed_a_protected_file(tmp_path, monkeypatch, scheduler):
    repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "repair", owns="src/one.py")
    (repo / PROTECTED).write_text("a newer text\n", encoding="utf-8")
    commit_fixture_paths(repo, "a person's change", repo / PROTECTED)
    assert _finish(tmp_path, repo, roadmap, plans, scheduler, "src/one.py") != "blocked"
    assert _git(repo, "show", "HEAD:src/one.py") == "done"


# --- later runs, and a bundle that changed ----------------------------------------------------

DAMAGE = {
    "nothing": lambda repo, roadmap, path: None,
    "allows the file": lambda repo, roadmap, path: _write_bundle(repo, roadmap, path, allowed=[PROTECTED]),
    "deleted": lambda repo, roadmap, path: path.unlink(missing_ok=True),
    "not JSON": lambda repo, roadmap, path: path.write_text("{", encoding="utf-8"),
    "for TWO": lambda repo, roadmap, path: _write_bundle(repo, roadmap, path, phase="TWO"),
}


def _place(tmp_path, repo, roadmap, monkeypatch, where):
    """The bundle that the runs are given: tracked by Git, ignored by it, or outside the repository."""
    if where == "tracked":
        return repo / BUNDLE
    path = tmp_path / "bundle.json"
    if where == "ignored":
        with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as file:
            file.write("ignored/\n")
        path = repo / "ignored" / "bundle.json"
        path.parent.mkdir()
    _write_bundle(repo, roadmap, path)
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", str(path) if where == "outside" else "ignored/bundle.json")
    return path


def _during_each_launch(monkeypatch, do):
    report = base.build_fake_automation_output
    monkeypatch.setattr(base, "build_fake_automation_output", lambda **values: (do(), report(**values))[1])


def _one_run(tmp_path, made, scheduler="off", *, leaves=PROTECTED, replies=("uncommitted",) * 6, mode="commit"):
    return _loop(tmp_path, *made, scheduler=scheduler, max_phases=1, closeout_mode=mode,
                 replies={"ONE": list(replies)}, leaves=leaves)


@SCHEDULERS
@pytest.mark.parametrize("where", ["tracked", "ignored", "outside"])
@pytest.mark.parametrize("damage", DAMAGE)
def test_the_limits_of_the_execution_hold_in_later_runs(tmp_path, monkeypatch, scheduler, where, damage):
    """Each launch writes the protected file and changes the bundle too."""
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    path = _place(tmp_path, repo, roadmap, monkeypatch, where)
    _during_each_launch(monkeypatch, lambda: DAMAGE[damage](repo, roadmap, path))
    before = _head(repo)
    for _run in range(3):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)


@SCHEDULERS
@pytest.mark.parametrize("given", ["for TWO", "none", "a missing file"])
@pytest.mark.parametrize("mode", ["pipeline_optional", "pipeline_required"])
def test_the_limits_hold_whatever_the_next_run_is_given(tmp_path, monkeypatch, scheduler, given, mode):
    """One bundle for each phase is the normal case, and the runner itself chooses the blocked phase."""
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    monkeypatch.setenv("PHASE_LOOP_PIPELINE_MODE", mode)
    second = repo / "bundles" / "two.json"
    _write_bundle(repo, roadmap, second, phase="TWO")
    commit_fixture_paths(repo, "a bundle for TWO", second)
    before = _head(repo)
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "blocked")
    if given == "none":
        monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
        monkeypatch.delenv("PHASE_LOOP_PIPELINE_MODE")
    else:
        monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", "bundles/two.json" if given == "for TWO" else "bundles/no.json")
    for _run in range(2):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)


def _launch_actions(repo):
    return [event["metadata"]["launch_request"]["action"] for event in read_events(repo)
            if (event.get("metadata") or {}).get("launch_request")]


def _refused_first(tmp_path, made, scheduler, path, refused="stale hash"):
    """The first run's bundle does not fit; it is then made again, as the stop says."""
    good = path.read_text(encoding="utf-8")
    bundle = json.loads(good)
    changed = bundle["roadmap"] if refused == "other roadmap" else bundle["protected_sources"]["entries"][0]
    changed["sha256"] = "0" * 64
    path.write_text(json.dumps(bundle), encoding="utf-8")
    _launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert snapshot.phases["ONE"] == "blocked"
    path.write_text(good, encoding="utf-8")


@SCHEDULERS
@pytest.mark.parametrize("refused", ["stale hash", "other roadmap"])
@pytest.mark.parametrize("then", ["nothing", "for TWO", "deleted", "not JSON", "none"])
def test_the_limits_of_a_first_repair_hold_in_later_runs(tmp_path, monkeypatch, scheduler, refused, then):
    """The execution was refused, so the phase does its work in a repair."""
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    path = _place(tmp_path, repo, roadmap, monkeypatch, "ignored")
    monkeypatch.setenv("PHASE_LOOP_PIPELINE_MODE", "pipeline_required")
    before = _head(repo)
    _refused_first(tmp_path, made, scheduler, path, refused)
    if then != "none":
        _during_each_launch(monkeypatch, lambda: DAMAGE[then](repo, roadmap, path))
    for _run in range(3):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)
        if then == "none":
            monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE", raising=False)
            monkeypatch.delenv("PHASE_LOOP_PIPELINE_MODE", raising=False)
    if refused == "stale hash":
        assert set(_launch_actions(repo)) == {"repair"}


@SCHEDULERS
def test_a_reopen_also_ends_the_limits_of_a_first_repair(tmp_path, monkeypatch, scheduler):
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    path = _place(tmp_path, repo, roadmap, monkeypatch, "ignored")
    _refused_first(tmp_path, made, scheduler, path)
    _launched, snapshot = _one_run(tmp_path, made, scheduler)
    _git(repo, "checkout", "--", PROTECTED)
    _write_bundle(repo, roadmap, path, allowed=[PROTECTED])
    assert _reopen(repo, snapshot.blocker_summary) == 0
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "complete"
    assert _git(repo, "show", f"HEAD:{PROTECTED}") == "done"


def _reopen(repo, text, *more):
    command = shlex.split(re.search(r"`phase-loop (reopen [^`]+)`", text).group(1))
    return main([*command, "--repo", str(repo), *more])


@SCHEDULERS
def test_a_person_can_give_the_phase_new_limits(tmp_path, monkeypatch, scheduler):
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert "Undo this change. Only a person may allow it" in snapshot.blocker_summary
    assert snapshot.human_required is False
    _git(repo, "checkout", "--", PROTECTED)
    _write_bundle(repo, roadmap, repo / BUNDLE, allowed=[PROTECTED])
    commit_fixture_paths(repo, "allow the file", repo / BUNDLE)
    before = _head(repo)
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "blocked", "a new bundle alone changes nothing"
    assert _head(repo) == before
    _git(repo, "checkout", "--", PROTECTED)
    assert _reopen(repo, snapshot.blocker_summary) == 0
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "complete")
    assert _git(repo, "show", f"HEAD:{PROTECTED}") == "done"


@SCHEDULERS
def test_the_new_limits_also_hold_if_the_reopened_phase_was_refused_first(tmp_path, monkeypatch, scheduler):
    """No execution has started since the reopening, so the old record must not come back."""
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _launched, snapshot = _one_run(tmp_path, made, scheduler)
    _git(repo, "checkout", "--", PROTECTED)
    _write_bundle(repo, roadmap, repo / BUNDLE, allowed=[PROTECTED])
    commit_fixture_paths(repo, "allow the file", repo / BUNDLE)
    assert _reopen(repo, snapshot.blocker_summary) == 0
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", "bundles/no.json")
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"]) == ([], "blocked")
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", BUNDLE)
    launched, _snapshot = _one_run(tmp_path, made, scheduler)
    assert launched == ["ONE"] and _git(repo, "show", f"HEAD:{PROTECTED}") == "done"


@SCHEDULERS
@pytest.mark.parametrize("given", [BUNDLE, None])
def test_files_that_an_execution_left_are_committed_within_its_limits_only(tmp_path, monkeypatch, scheduler, given):
    """A run that commits nothing leaves them, and a later one would only finish them."""
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    before = _head(repo)
    assert _one_run(tmp_path, made, scheduler, mode="manual")[0] == ["ONE"]
    if given is None:
        monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    for _run in range(2):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)


def _verified_and_left(repo, roadmap, **record):
    """An execution verified its work and left it uncommitted. A later run finishes that without a launch."""
    (repo / PROTECTED).write_text("done\n", encoding="utf-8")
    _event(repo, roadmap, "blocked", blocker_class="dirty_worktree_conflict", metadata={
        "launch": {"returncode": 0, "dry_run": False}, "launch_request": {"action": "execute"}, **record,
        "child_automation": {
            "automation_status": "blocked", "automation_blocker_class": "dirty_worktree_conflict",
            "automation_verification_status": "passed", "automation_human_required": "false",
        }})


@SCHEDULERS
@pytest.mark.parametrize("allowed", [False, True])
def test_verified_files_are_finished_only_within_the_recorded_limits(tmp_path, monkeypatch, scheduler, allowed):
    made = repo, roadmap, _plans = _with_bundle(
        tmp_path, monkeypatch, "execution", allowed=[PROTECTED] if allowed else ())
    bundle = runner.load_phase_source_bundle(repo, BUNDLE, phase="ONE", roadmap=roadmap)
    _verified_and_left(repo, roadmap, pipeline_source_bundle=bundle.to_json())
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    before = _head(repo)
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"], _head(repo) != before) == (
        ([], "complete", True) if allowed else (["ONE"], "blocked", False))


def _forget(repo, *, file=False, broken=False):
    """Leave the ledger as an earlier release wrote it, without the bundle in the event."""
    lines = []
    for line in event_path(repo).read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        record = (event.get("metadata") or {}).pop("pipeline_source_bundle", None)
        if record is not None and file:
            launch = event["metadata"]["artifacts"]["metadata"]
            runner.Path(launch).unlink()
        if record is not None and broken:
            event["metadata"]["pipeline_source_bundle"] = {"path": "x"}
        lines.append(json.dumps(event))
    event_path(repo).write_text("\n".join(lines) + "\n", encoding="utf-8")


@SCHEDULERS
def test_the_record_of_an_earlier_release_counts(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    before = _head(repo)
    _one_run(tmp_path, made, scheduler)
    _forget(repo)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"], _head(repo)) == (["ONE"], "blocked", before)


@SCHEDULERS
@pytest.mark.parametrize("lost", ["file", "broken"])
def test_lost_limits_stop_the_phase_until_it_is_reopened(tmp_path, monkeypatch, scheduler, lost):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    before = _head(repo)
    _one_run(tmp_path, made, scheduler)
    _forget(repo, **{lost: True})
    for _run in range(2):
        launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (launched, snapshot.phases["ONE"], _head(repo)) == ([], "blocked", before)
        assert "write limits are unknown" in snapshot.blocker_summary
    _git(repo, "checkout", "--", PROTECTED)
    assert _reopen(repo, snapshot.blocker_summary) == 0
    assert _one_run(tmp_path, made, scheduler, leaves="src/one.py")[0] == ["ONE"]


def test_a_preview_of_lost_limits_records_nothing(tmp_path, monkeypatch, capsys):
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    _one_run(tmp_path, made)
    _forget(repo, file=True)
    before = [event["action"] for event in read_events(repo) if event["status"] == "blocked"]
    runner.run_loop(repo, roadmap, phase="ONE", dry_run=True, executor="codex",
                    disabled_executors=tuple(item for item in base.EXECUTORS if item != "codex"))
    assert "write limits are unknown" in capsys.readouterr().err
    assert [event["action"] for event in read_events(repo) if event["status"] == "blocked"] == before


@SCHEDULERS
def test_an_execution_without_a_bundle_leaves_the_repair_to_this_runs_bundle(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    before = _head(repo)
    assert _one_run(tmp_path, made, scheduler, replies=["half-done"])[1].phases["ONE"] == "blocked"
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", BUNDLE)
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "blocked"
    assert _head(repo) == before


def _owns(repo, roadmap, plans, phase, path):
    plans[phase] = write_phase_plan(
        repo, phase, roadmap, body=f"# {phase}\n\n## Lanes\n\n### SL-0 - {phase}\n- **Owned files**: `{path}`\n")


def _committed_file(repo):
    return _git(repo, "show", f"HEAD:{PROTECTED}")


@SCHEDULERS
@pytest.mark.parametrize("new", ["narrower", "wider"])
@pytest.mark.parametrize("repairs", [1, 2])
def test_a_completed_phase_starts_again_with_the_limits_of_its_new_bundle(tmp_path, monkeypatch, scheduler, new, repairs):
    """The roadmap is amended. The first start still has another bundle and is refused, so a repair does the work."""
    made = repo, roadmap, plans = _with_bundle(
        tmp_path, monkeypatch, "execution", owns="src/one.py", allowed=[PROTECTED] if new == "narrower" else ())
    assert _one_run(tmp_path, made, scheduler, leaves="src/one.py")[1].phases["ONE"] == "complete"
    text = roadmap.read_text(encoding="utf-8")
    assert "- (none)\n" in text
    roadmap.write_text(text.replace("- (none)\n", "- (none)\n\n**Objective**\nDo more.\n", 1), encoding="utf-8")
    _owns(repo, roadmap, plans, "ONE", PROTECTED)
    _owns(repo, roadmap, plans, "TWO", "src/two.py")
    _write_bundle(repo, roadmap, repo / BUNDLE, allowed=() if new == "narrower" else [PROTECTED])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "an amended roadmap, new plans and a new bundle")
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", "bundles/none.json")
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"]) == ([], "blocked")
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", BUNDLE)
    if repairs == 2:
        assert _one_run(tmp_path, made, scheduler, replies=["blocked"])[1].phases["ONE"] == "blocked"
    for _run in range(2 if new == "narrower" else 1):
        launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert launched == ["ONE"]
    assert (snapshot.phases["ONE"] == "blocked", _committed_file(repo)) == (
        (True, "protected") if new == "narrower" else (False, "done"))


@SCHEDULERS
@pytest.mark.parametrize("mode", ["standalone", "pipeline_required"])
def test_a_start_that_was_refused_for_its_bundle_stays_refused(tmp_path, monkeypatch, scheduler, mode):
    """The same command again and again: ONE completes with its bundle, and the runner goes on to TWO."""
    monkeypatch.setenv("PHASE_LOOP_PIPELINE_MODE", mode)
    made = repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "execution", owns="src/one.py")
    _owns(repo, roadmap, plans, "TWO", PROTECTED)
    first, second = repo / BUNDLE, repo / "bundles" / "two.json"
    _write_bundle(repo, roadmap, first)
    _write_bundle(repo, roadmap, second, phase="TWO")
    commit_fixture_paths(repo, "TWO and the bundles", plans["TWO"], first, second)

    def run():
        return _loop(tmp_path, *made, scheduler=scheduler, max_phases=1, closeout_mode="commit",
                     replies={"ONE": ["uncommitted"], "TWO": ["uncommitted"] * 3}, leaves=PROTECTED if completed else "src/one.py")

    completed = False
    assert run()[1].phases["ONE"] == "complete"
    completed = True
    for _again in range(3):
        launched, snapshot = run()
        assert (launched, snapshot.phases["TWO"]) == ([], "blocked")
    assert "Give the run the source bundle of TWO." in snapshot.blocker_summary and snapshot.human_required is False
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", "bundles/two.json")
    launched, snapshot = run()
    assert (launched, snapshot.phases["TWO"], _committed_file(repo)) == (["TWO"], "blocked", "protected")


@SCHEDULERS
@pytest.mark.parametrize("why", ["blocked for another reason", "refused, and no bundle now"])
def test_other_phases_without_limits_are_repaired_as_before(tmp_path, monkeypatch, scheduler, why):
    made = repo, _roadmap, _plans = _with_bundle(
        tmp_path, monkeypatch, "execution" if "refused" in why else "repair", owns="src/one.py")
    monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", "bundles/none.json")
    if "refused" in why:
        assert _one_run(tmp_path, made, scheduler, leaves="src/one.py")[0] == []
        monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    launched, snapshot = _one_run(tmp_path, made, scheduler, leaves="src/one.py")
    assert launched == ["ONE"] and snapshot.phases["ONE"] != "blocked"
    assert _git(repo, "show", "HEAD:src/one.py") == "done"


def test_an_execution_that_could_not_be_brought_over_leaves_its_record(tmp_path, monkeypatch):
    """ONE and TWO are independent, so that ONE runs in a worktree of its own. The bundle is ONE's: TWO is let
    through, because its refusal would end the wave."""
    made = repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "execution")
    text = roadmap.read_text(encoding="utf-8")
    assert "- ONE\n" in text
    roadmap.write_text(text.replace("- ONE\n", "- (none)\n"), encoding="utf-8")
    _write_bundle(repo, roadmap, repo / BUNDLE)
    _owns(repo, roadmap, plans, "ONE", PROTECTED)
    _owns(repo, roadmap, plans, "TWO", "src/two.py")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "independent phases")
    read = discovery._read_phase_source_bundle
    with monkeypatch.context() as patch:
        for module in (discovery, runner):
            patch.setattr(module, "_read_phase_source_bundle", lambda *args, phase, **options: (
                (None, None) if phase == "TWO" else read(*args, phase=phase, **options)), raising=False)
        patch.setattr(runner, "_trusted_concurrent_worker_closeout", lambda *_args: {
            "terminal_status": "complete", "verification_status": "passed", "closeout_trusted": True})
        patch.setattr(runner, "_transfer_phase_worktree_dirty_for_reduction", lambda *_args, **_options: SimpleNamespace(
            applied=False, had_changes=True, to_json=lambda: {"applied": False}))
        launched, _snapshot = _loop(tmp_path, *made, max_phases=2, closeout_mode="commit", replies={"ONE": ["complete"]})
    assert sorted(launched) == ["ONE", "TWO"]
    (event,) = [event for event in read_events(repo) if event["phase"] == "ONE" and "launch" in event["metadata"]
                and (event.get("blocker") or {}).get("blocker_class") == "merge_conflict"]
    assert event["metadata"]["pipeline_source_bundle"]["path"] == BUNDLE
    limits, problem = runner._bundle_of_the_execution(repo, roadmap, "ONE")
    assert (limits.path, problem) == (BUNDLE, "")


def test_lanes_ask_about_a_file_that_was_changed_before_them(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", owns="src/one.py")
    (repo / BUNDLE).write_text((repo / BUNDLE).read_text(encoding="utf-8") + "\n", encoding="utf-8")
    monkeypatch.setattr(lane_wave_executor, "execute_lane_waves",
                        lambda **_options: lane_wave_executor.LaneExecutionResult("complete", "accepted", {}))
    launched, snapshot = _one_run(tmp_path, made)
    assert (launched, snapshot.human_required) == ([], True)
    assert "The file was already changed before this launch" in snapshot.blocker_summary


def test_lanes_leave_the_same_record(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    before, waves, serial = _head(repo), [], lane_wave_executor.execute_lane_waves

    def lanes(**options):
        if waves:
            return serial(**options)
        waves.append((repo / PROTECTED).write_text("done\n", encoding="utf-8"))
        return lane_wave_executor.LaneExecutionResult("complete", "accepted", {})

    monkeypatch.setattr(lane_wave_executor, "execute_lane_waves", lanes)
    launched, snapshot = _one_run(tmp_path, made)
    assert (launched, len(waves), snapshot.phases["ONE"]) == ([], 1, "blocked")
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    launched, snapshot = _one_run(tmp_path, made)
    assert (launched, snapshot.phases["ONE"], _head(repo)) == (["ONE"], "blocked", before)


# --- a person's own change --------------------------------------------------------------------


@SCHEDULERS
@pytest.mark.parametrize("way", ["undo", "commit"])
def test_a_persons_change_in_a_protected_file_waits_for_that_person(tmp_path, monkeypatch, scheduler, way):
    made = repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", owns="src/one.py")
    _one_run(tmp_path, made, scheduler, leaves="src/one.py", replies=["half-done"])
    (repo / PROTECTED).write_text("a person's text\n", encoding="utf-8")
    before = _head(repo)
    starts = [_one_run(tmp_path, made, scheduler, leaves="src/one.py")[0] for _run in range(3)]
    assert starts == [["ONE"], [], []], "no repair is told to undo it"
    snapshot = runner.reconcile(repo, roadmap, blocker_for="ONE")
    assert (snapshot.human_required, _head(repo)) == (True, before)
    text = snapshot.blocker_summary
    assert PROTECTED in text and "Commit it, stash it or undo it" in text and "Undo this change" not in text
    assert (repo / PROTECTED).read_text(encoding="utf-8") == "a person's text\n"
    if way == "undo":
        _git(repo, "checkout", "--", PROTECTED)
    else:
        _write_bundle(repo, roadmap, repo / BUNDLE)
        commit_fixture_paths(repo, "a person's change", repo / PROTECTED, repo / BUNDLE)
    assert _reopen(repo, text, "--allow-dirty") == 0
    launched, snapshot = _one_run(tmp_path, made, scheduler, leaves="src/one.py")
    assert (launched, snapshot.phases["ONE"]) == (["ONE"], "complete")


@SCHEDULERS
@pytest.mark.parametrize("reply", ["uncommitted", "complete", "dirty", "planned"])
def test_a_persons_change_is_asked_about_before_the_phases_own(tmp_path, monkeypatch, scheduler, reply):
    """The phase may write neither file; its own one comes first by name."""
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", owns=BUNDLE)
    assert _one_run(tmp_path, made, scheduler, leaves=BUNDLE)[1].human_required is False
    snapshot = _one_run(tmp_path, made, scheduler, leaves=BUNDLE, replies=[reply])[1]
    assert (snapshot.human_required, "Undo this change" in snapshot.blocker_summary) == (False, True), "its own file"
    (repo / PROTECTED).write_text("a person's text\n", encoding="utf-8")
    _launched, snapshot = _one_run(tmp_path, made, scheduler, leaves=BUNDLE, replies=[reply])
    assert snapshot.human_required is True and PROTECTED in snapshot.blocker_summary
    assert _one_run(tmp_path, made, scheduler, leaves=BUNDLE)[0] == []


@SCHEDULERS
@pytest.mark.parametrize("report", ["complete", "nothing"])
def test_an_execution_asks_about_a_file_that_was_changed_before_it(tmp_path, monkeypatch, scheduler, report):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution", owns="src/one.py")
    (repo / BUNDLE).write_text((repo / BUNDLE).read_text(encoding="utf-8") + "\n", encoding="utf-8")
    if report == "nothing":
        monkeypatch.setattr(base, "build_fake_automation_output", lambda **_values: "")
    launched, snapshot = _one_run(tmp_path, made, scheduler, replies=["complete"])
    assert (launched, snapshot.human_required) == (["ONE"], True)
    assert f"({BUNDLE}). The file was already changed before this launch" in snapshot.blocker_summary


@SCHEDULERS
@pytest.mark.parametrize("reply", ["planned", "dirty", "complete", "uncommitted"])
def test_every_report_of_a_repair_is_held_to_the_limits(tmp_path, monkeypatch, scheduler, reply):
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    before = _head(repo)
    for replies in (["uncommitted"], [reply], [reply]):
        _one_run(tmp_path, made, scheduler, replies=replies)
        assert _head(repo) == before


# --- together with the comparison of the roadmap ----------------------------------------------


@SCHEDULERS
@pytest.mark.parametrize("record", ["of the execution", "none"])
def test_the_limits_stay_after_the_roadmap_was_amended(tmp_path, monkeypatch, scheduler, record):
    """A person brought the plan up to date, but not the bundle. ``none``: no execution is on record, so the
    limits come from that file."""
    made = repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "execution")
    monkeypatch.setenv("PHASE_LOOP_PIPELINE_MODE", "pipeline_required")
    if record == "of the execution":
        assert _one_run(tmp_path, made, scheduler)[0] == ["ONE"]
    old = hashlib.sha256(roadmap.read_bytes()).hexdigest()
    roadmap.write_text(roadmap.read_text(encoding="utf-8") + "\nAmended.\n", encoding="utf-8")
    plan = plans["ONE"].read_text(encoding="utf-8")
    assert old in plan
    plans["ONE"].write_text(plan.replace(old, hashlib.sha256(roadmap.read_bytes()).hexdigest()), encoding="utf-8")
    commit_fixture_paths(repo, "amend the roadmap", roadmap, plans["ONE"])
    if record == "none":
        _verified_and_left(repo, roadmap, launch_request={})  # no execute launch on record
    for _run in range(3):
        _one_run(tmp_path, made, scheduler)
        assert _git(repo, "log", "--format=%s", "--", PROTECTED).splitlines() == ["add a source bundle"]


# --- a bundle that only the phase plan names --------------------------------------------------

MODES = pytest.mark.parametrize("mode", ["standalone", "pipeline_optional", "pipeline_required"])


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _named_in_plan(tmp_path, monkeypatch, start, *, mode="pipeline_optional", **options):
    """As ``_with_bundle``, but the runs are given no bundle: ONE's plan names it."""
    made = repo, _roadmap, plans = _with_bundle(tmp_path, monkeypatch, start, **options)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    head, line, body = plans["ONE"].read_text(encoding="utf-8").partition("---\n")
    assert (head, line) == ("", "---\n")
    plans["ONE"].write_text(
        f"---\nsource_bundle: {BUNDLE}\nsource_bundle_sha256: {_sha256(repo / BUNDLE)}\npipeline_phase_id: ONE\n"
        f"pipeline_mode: {mode}\n{body}", encoding="utf-8")
    commit_fixture_paths(repo, "name the bundle in the plan", plans["ONE"])
    return made


def _record_in_plan(repo, plans, old):
    text = plans["ONE"].read_text(encoding="utf-8")
    assert text.count(old) == 1
    plans["ONE"].write_text(text.replace(old, _sha256(repo / BUNDLE)), encoding="utf-8")


@SCHEDULERS
@MODES
def test_the_bundle_of_the_plan_limits_an_execution_and_its_repairs(tmp_path, monkeypatch, scheduler, mode):
    made = repo, roadmap, plans = _named_in_plan(tmp_path, monkeypatch, "execution", mode=mode)
    before, old, texts = _head(repo), _sha256(repo / BUNDLE), []
    for _run in range(3):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)
        texts.append(snapshot.blocker_summary)
    # A plan that requires its bundle is out of date while a protected file is changed, so no repair starts.
    assert _launch_actions(repo) == ["execute", *([] if mode == "pipeline_required" else ["repair"] * 2)]
    text = texts[0]
    assert f"({PROTECTED})" in text and f"the plan's source bundle {BUNDLE}" in text
    # The way on that it prints.
    _git(repo, "checkout", "--", PROTECTED)
    _write_bundle(repo, roadmap, repo / BUNDLE, allowed=[PROTECTED])
    assert "record the bundle's new SHA-256 in the plan as `source_bundle_sha256`" in text
    _record_in_plan(repo, plans, old)
    commit_fixture_paths(repo, "allow the file", repo / BUNDLE, plans["ONE"])
    assert _reopen(repo, text) == 0
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] == "complete"
    assert _committed_file(repo) == "done"


@SCHEDULERS
@pytest.mark.parametrize("start", ["execution", "repair"])
def test_what_the_plan_and_its_bundle_allow_is_committed(tmp_path, monkeypatch, scheduler, start):
    made = repo, _roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, start, allowed=[PROTECTED])
    assert _one_run(tmp_path, made, scheduler)[1].phases["ONE"] != "blocked"
    assert _committed_file(repo) == "done"


@SCHEDULERS
@pytest.mark.parametrize("given", [None, "for TWO"])
def test_a_repair_without_a_record_takes_the_bundle_of_the_plan(tmp_path, monkeypatch, scheduler, given):
    """The phase was started by an earlier release. The run may be given the bundle of another phase."""
    made = repo, roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, "repair")
    if given:
        _write_bundle(repo, roadmap, repo / "bundles" / "two.json", phase="TWO")
        commit_fixture_paths(repo, "a bundle for TWO", repo / "bundles" / "two.json")
        monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", "bundles/two.json")
    before = _head(repo)
    for _run in range(2):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)
    assert _launch_actions(repo) and set(_launch_actions(repo)) == {"repair"}


@SCHEDULERS
def test_files_that_were_left_are_finished_within_the_limits_of_the_plans_bundle(tmp_path, monkeypatch, scheduler):
    made = repo, roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, "execution")
    _verified_and_left(repo, roadmap, launch_request={})  # no execute launch on record
    before = _head(repo)
    _launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)


@SCHEDULERS
@pytest.mark.parametrize("damage", [item for item in DAMAGE if item != "nothing"])
def test_a_plans_bundle_that_changed_gives_no_limits_for_a_repair(tmp_path, monkeypatch, scheduler, damage):
    """Without a record of the start. The phase waits, and goes on when the file is back."""
    made = repo, roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, "repair")
    good = (repo / BUNDLE).read_bytes()
    DAMAGE[damage](repo, roadmap, repo / BUNDLE)
    _git(repo, "commit", "-qam", "another bundle")
    before = _head(repo)
    for _run in range(2):
        launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (launched, snapshot.phases["ONE"], _head(repo)) == ([], "blocked", before)
    assert f"The plan of ONE names the source bundle {BUNDLE}, which cannot be used" in snapshot.blocker_summary
    way = read_events(repo)[-1]["metadata"]["terminal_summary"]["next_action"]
    assert hashlib.sha256(good).hexdigest() in way and "put back the file" in way
    (repo / BUNDLE).write_bytes(good)
    commit_fixture_paths(repo, "the bundle of the plan", repo / BUNDLE)
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"], _committed_file(repo)) == (["ONE"], "blocked", "protected")


@SCHEDULERS
@pytest.mark.parametrize("left", [False, True], ids=["a repair", "files to commit"])
@pytest.mark.parametrize("fault", ["folder", "unreadable"])
@MODES
def test_a_plans_bundle_that_cannot_be_read_stops_the_phase(tmp_path, monkeypatch, scheduler, mode, fault, left):
    made = repo, roadmap, plans = _named_in_plan(tmp_path, monkeypatch, "execution" if left else "repair", mode=mode)
    if left:
        _verified_and_left(repo, roadmap, launch_request={"action": "repair", "plan": str(plans["ONE"])})
    if fault == "folder":
        (repo / BUNDLE).unlink()
        (repo / BUNDLE).mkdir()
    else:
        read = runner.Path.read_bytes

        def read_bytes(path):
            if path == repo / BUNDLE:
                raise PermissionError(13, "Permission denied", str(path))
            return read(path)

        monkeypatch.setattr(runner.Path, "read_bytes", read_bytes)
    before = _head(repo)
    for _run in range(2):
        launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (launched, snapshot.phases["ONE"], _head(repo)) == ([], "blocked", before)
        ends = [snapshot.blocker_summary, read_events(repo)[-1]["metadata"].get("terminal_summary", {}).get("next_action")]
        assert any("make its Pipeline source bundle again" in (text or "") for text in ends), ends


def test_a_preview_names_the_plans_bundle_and_records_nothing(tmp_path, monkeypatch, capsys):
    repo, roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, "repair")
    (repo / BUNDLE).unlink()
    _git(repo, "commit", "-qam", "no bundle")
    before = [event["action"] for event in read_events(repo) if event["status"] == "blocked"]
    runner.run_loop(repo, roadmap, phase="ONE", dry_run=True, executor="codex",
                    disabled_executors=tuple(item for item in base.EXECUTORS if item != "codex"))
    printed = capsys.readouterr().err
    assert f"names the source bundle {BUNDLE}, which cannot be used" in printed and "`phase-loop reopen " in printed
    assert [event["action"] for event in read_events(repo) if event["status"] == "blocked"] == before


def test_a_person_is_told_to_record_the_bundle_again(tmp_path, monkeypatch):
    made = repo, _roadmap, _plans = _named_in_plan(tmp_path, monkeypatch, "repair", owns="src/one.py")
    (repo / PROTECTED).write_text("a person's text\n", encoding="utf-8")
    _launched, snapshot = _one_run(tmp_path, made, leaves="src/one.py")
    assert snapshot.human_required is True
    assert f"make the plan's source bundle {BUNDLE} again" in snapshot.blocker_summary
    assert "as `source_bundle_sha256`. Then run" in snapshot.blocker_summary


# --- a record that is broken, and a start that ended before the launch ------------------------


@SCHEDULERS
def test_a_broken_record_stops_a_run_without_a_bundle_too(tmp_path, monkeypatch, scheduler):
    """There is a record, so the execution had a bundle."""
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "execution")
    before = _head(repo)
    _one_run(tmp_path, made, scheduler)
    _forget(repo, broken=True)
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.phases["ONE"], _head(repo)) == ([], "blocked", before)
    assert "write limits are unknown" in snapshot.blocker_summary


@pytest.mark.parametrize("start", ["execution", "repair"])
def test_a_start_that_ends_at_the_sign_in_check_leaves_its_limits(tmp_path, monkeypatch, start):
    """The check found a used-up quota, so the next run repairs the phase without a `reopen`."""
    made = repo, _roadmap, _plans = _with_bundle(tmp_path, monkeypatch, start)
    before = _head(repo)
    with monkeypatch.context() as patch:
        patch.setattr(base, "AuthPreflightResult", lambda **_values: AuthPreflightResult(
            ok=False, blocker_class="unretryable_external_outage", blocker_summary="no quota", metadata={}))
        launched, snapshot = _one_run(tmp_path, made)
    assert (launched, snapshot.phases["ONE"]) == ([], "blocked")
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    for _run in range(2):
        _launched, snapshot = _one_run(tmp_path, made)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)
    assert "repair" in _launch_actions(repo)
