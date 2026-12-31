"""A ``pipeline_required`` run uses only a source bundle made for its own roadmap.

The bundle is compared with the selected roadmap by content, wherever a run takes one: from
``--source-bundle``, from the environment or from the plan, for each kind of launch.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shlex

import pytest
import test_start_gate_keeps_blocker_2743 as start_gate
from phase_loop_test_utils import (
    build_fake_automation_output, provenanced_event, write_named_roadmap, write_phase_plan,
)

from phase_loop_runtime import runner
from phase_loop_runtime.cli import main
from phase_loop_runtime.discovery import (
    find_plan_artifact,
    load_phase_source_bundle,
    phase_source_bundle_diagnostic,
    pipeline_execution_plan_diagnostic,
)
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.redaction import metadata_redaction_diagnostic
from phase_loop_runtime.render import render_status

loop = start_gate.loop  # the fixture: a repository with three planned phases and a fake launcher

BUNDLE = "bundles/bundle.json"  # a ``.pipeline`` folder would turn on branch governance, which needs a remote
REQUIRED = "pipeline_required"
OTHER_ROADMAP = "mismatched_roadmap_sha256"
REPAIRABLE = {**start_gate.NO_PERSON, "blocker_class": "contract_bug", "blocker_summary": "The work is not finished."}


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bundle(loop, roadmap, *, phase="ONE", freshness=None, **protected):
    """A bundle as Governed Pipeline writes it: raw file hashes, and its own hash with a prefix."""
    source = loop.repo / "docs" / "source.md"
    source.parent.mkdir(exist_ok=True)
    if not source.exists():
        source.write_text("protected\n", encoding="utf-8")
    path = loop.repo / BUNDLE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({
        "schema": "phase-source-bundle.v1",
        "phase": {"phase_id": phase, "phase_alias": phase, "phase_plan_path": f"plans/phase-plan-v1-{phase}.md"},
        "roadmap": {"path": roadmap.relative_to(loop.repo).as_posix(), "sha256": _sha(roadmap)},
        "protected_sources": {"hash_algorithm": "sha256", "entries": [
            {"path": "docs/source.md", "category": "specs", "sha256": _sha(source), **protected}]},
        "delegated_write_policy": {}, "source_files": [], "artifact_target_root": ".pipeline/artifacts/ONE",
        "freshness": {"source_bundle_hash": freshness or f"sha256:{'a' * 64}", "status": "fresh"},
    }), encoding="utf-8")
    return path


@pytest.fixture
def other(loop):
    """Another roadmap of the same repository, with a phase of the same name."""
    return write_named_roadmap(loop.repo, (("ONE", "Something else"), ("LAST", "Last")), version="v2")


def _commit(loop):
    loop.git("add", "-A")
    loop.git("commit", "-qm", "pipeline files")


def _name_in_plan(loop, bundle, mode, *, phase="ONE"):
    return write_phase_plan(loop.repo, phase, loop.roadmap, owned_files=("src/one.py",), extra_frontmatter={
        "source_bundle": BUNDLE, "source_bundle_sha256": _sha(bundle), "pipeline_phase_id": phase,
        "pipeline_mode": mode,
    })


def _kind(loop):
    metadata = read_events(loop.repo)[-1]["metadata"]
    context = metadata.get("pipeline_execution_preflight") or metadata.get("planner_source_bundle_context") or {}
    return (context.get("diagnostic") or {}).get("kind")


def _check(loop, **options):
    options = {"phase": "ONE", "roadmap": loop.roadmap, "pipeline_mode": REQUIRED, **options}
    diagnostic = phase_source_bundle_diagnostic(loop.repo, BUNDLE, **options)
    assert (load_phase_source_bundle(loop.repo, BUNDLE, **options) is None) is (diagnostic is not None)
    return diagnostic and diagnostic.kind


# --- the comparison ---------------------------------------------------------------------


def test_a_bundle_of_another_roadmap_is_refused(loop, other):
    bundle = _bundle(loop, other)
    assert _check(loop) == OTHER_ROADMAP
    assert _check(loop, roadmap=other) is None
    diagnostic = phase_source_bundle_diagnostic(
        loop.repo, BUNDLE, phase="ONE", roadmap=loop.roadmap, pipeline_mode=REQUIRED)
    assert "specs/phase-plans-v2.md" in diagnostic.message and _sha(loop.roadmap) in diagnostic.message
    assert diagnostic.actual_sha256 == _sha(bundle), "a closeout reports this as the hash of the bundle"
    assert diagnostic.human_required is False


@pytest.mark.parametrize("mode", ["standalone", "pipeline_optional"])
def test_the_other_modes_are_unchanged(loop, other, mode):
    _bundle(loop, other, sha256="not a digest")
    assert _check(loop, pipeline_mode=mode) is None


def test_an_amended_roadmap_needs_a_new_bundle(loop):
    _bundle(loop, loop.roadmap)
    assert _check(loop) is None
    loop.roadmap.write_text(loop.roadmap.read_text(encoding="utf-8") + "\nAmended.\n", encoding="utf-8")
    assert _check(loop) == OTHER_ROADMAP
    _bundle(loop, loop.roadmap)
    assert _check(loop) is None


def test_a_renamed_roadmap_keeps_its_bundle(loop):
    _bundle(loop, loop.roadmap)
    moved = loop.repo / "docs" / "phase-plans-v3.md"
    loop.roadmap.rename(moved)
    assert _check(loop, roadmap=moved) is None


def test_a_missing_roadmap_matches_no_bundle(loop):
    _bundle(loop, loop.roadmap)
    loop.roadmap.unlink()
    assert _check(loop) == OTHER_ROADMAP


@pytest.mark.parametrize("digest", [None, "", "source-sha256"])
def test_a_protected_file_needs_a_digest(loop, digest):
    _bundle(loop, loop.roadmap, sha256=digest)
    assert _check(loop) == "malformed_source_bundle"


def test_a_protected_directory_has_no_digest(loop):
    _bundle(loop, loop.roadmap, path="docs", sha256=None)
    assert _check(loop) is None


# --- every launch -----------------------------------------------------------------------


def _give(loop, monkeypatch, how, bundle, action):
    """The run options for a bundle from the flag, the environment or the plan."""
    if how.startswith("plan"):
        _name_in_plan(loop, bundle, "pipeline_optional" if how == "plan, optional" else REQUIRED)
        _commit(loop)
        if how == "plan":
            return {}
        # The run itself is required and has a good bundle; the plan names the other one.
        good = loop.repo / "bundles" / "good.json"
        wrong = bundle.read_text(encoding="utf-8")
        good.write_text(_bundle(loop, loop.roadmap).read_text(encoding="utf-8"), encoding="utf-8")
        bundle.write_text(wrong, encoding="utf-8")
        _commit(loop)
        return {"source_bundle_path": str(good), "pipeline_mode": REQUIRED}
    _commit(loop)
    if how == "environment":
        monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", BUNDLE)
        monkeypatch.setenv("PHASE_LOOP_PIPELINE_MODE", REQUIRED)
        return {}
    return {"source_bundle_path": BUNDLE, "pipeline_mode": REQUIRED}


def _start(loop, action):
    """Leave phase ONE in the state in which a run launches ``action``."""
    if action == "repair":
        loop.record("ONE", REPAIRABLE)
        return {}
    return {"product_action_override": action}


@pytest.mark.parametrize("how", ["flag", "environment", "plan", "plan, optional"])
@pytest.mark.parametrize("action", ["plan", "execute", "review", "repair"])
def test_no_launch_uses_the_bundle_of_another_roadmap(loop, other, monkeypatch, how, action):
    if action == "plan" and how.startswith("plan"):
        pytest.skip("a planning launch takes no bundle from a plan")
    options = _give(loop, monkeypatch, how, _bundle(loop, other), action)
    assert loop.run("ONE", **_start(loop, action), **options) == []
    if (how, action) != ("plan", "repair"):  # there the plan itself is not found, as for any stale bundle
        assert _kind(loop) == OTHER_ROADMAP
    assert loop.needs("ONE")[0] is False


@pytest.mark.parametrize("how", ["flag", "environment", "plan"])
@pytest.mark.parametrize("action", ["plan", "execute", "review", "repair"])
def test_the_roadmaps_own_bundle_is_used(loop, monkeypatch, how, action):
    if action == "plan" and how == "plan":
        pytest.skip("a planning launch takes no bundle from a plan")
    options = _give(loop, monkeypatch, how, _bundle(loop, loop.roadmap), action)
    launched = []
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: launched.append(spec.executor) or LaunchResult(
        command=spec.command, returncode=1, executor=spec.executor, output=""))
    loop.run("ONE", **_start(loop, action), **options)
    assert launched[:1] == ["codex"]


@pytest.mark.parametrize("scheduler", [
    {"work_unit_mode": True}, {"lane_scheduler_mode": "serialized"}, {"max_parallel_lanes": 2},
], ids=["work units", "serialized lanes", "concurrent lanes"])
@pytest.mark.parametrize("how", ["flag", "plan", "plan, optional"])
def test_no_lane_uses_the_bundle_of_another_roadmap(loop, other, monkeypatch, scheduler, how):
    options = _give(loop, monkeypatch, how, _bundle(loop, other), "execute")
    monkeypatch.setattr(runner, "launch_harness_lane_work_unit", lambda **_k: pytest.fail("a lane was launched"))
    loop.record("ONE", None, status="planned", metadata={})
    assert loop.run("ONE", product_action_override="execute", **scheduler, **options) == []
    assert _kind(loop) == OTHER_ROADMAP


def test_a_work_unit_goes_on_after_its_phase_changed_a_protected_file(loop):
    _bundle(loop, loop.roadmap)
    (loop.repo / "docs" / "source.md").write_text("changed by the phase\n", encoding="utf-8")
    _commit(loop)
    loop.record("ONE", None, status="planned", metadata={})
    loop.run("ONE", work_unit_mode=True, source_bundle_path=BUNDLE, pipeline_mode=REQUIRED)
    assert read_events(loop.repo)[-1]["status"] == "executing"


def test_a_run_goes_on_with_the_right_bundle(loop, other):
    _bundle(loop, other)
    _commit(loop)
    options = {"source_bundle_path": BUNDLE, "pipeline_mode": REQUIRED}
    loop.record("ONE", None, status="planned", metadata={})
    assert loop.run("ONE", **options) == []
    _bundle(loop, loop.roadmap)
    _commit(loop)
    assert loop.run("ONE", **options) == ["ONE"]


@pytest.mark.parametrize("how", ["flag", "plan"])
def test_a_repair_goes_on_after_its_phase_changed_a_protected_file(loop, how):
    bundle = _bundle(loop, loop.roadmap)
    options = {"source_bundle_path": BUNDLE, "pipeline_mode": REQUIRED}
    if how == "plan":
        _name_in_plan(loop, bundle, "pipeline_optional")
        options = {}
    (loop.repo / "docs" / "source.md").write_text("changed by the phase\n", encoding="utf-8")
    _commit(loop)
    loop.record("ONE", REPAIRABLE)
    assert _check(loop) == "mismatched_protected_source_sha256"
    assert loop.run("ONE", **options) == ["ONE"]


@pytest.mark.parametrize("action", ["execute", "repair"])
def test_only_a_repair_launch_carries_no_bundle(loop, action):
    _bundle(loop, loop.roadmap)
    _commit(loop)
    loop.run("ONE", **_start(loop, action), source_bundle_path=BUNDLE, pipeline_mode=REQUIRED)
    launches = [path.read_text(encoding="utf-8") for path in (loop.repo / ".phase-loop" / "runs").rglob("*.json")]
    assert launches and any("pipeline_source_bundle" in text for text in launches) is (action == "execute")


def test_a_phase_that_waits_for_a_person_keeps_its_blocker(loop, other):
    _bundle(loop, other)
    _commit(loop)
    loop.record("ONE", start_gate.PERSON)
    assert loop.run("ONE", source_bundle_path=BUNDLE, pipeline_mode=REQUIRED) == []
    assert loop.needs("ONE") == (True, "admin_approval")


# --- plans and the command line ---------------------------------------------------------


def test_a_plan_with_the_bundle_of_another_roadmap_is_not_current(loop, other):
    plan = _name_in_plan(loop, _bundle(loop, other), REQUIRED)
    assert find_plan_artifact(loop.repo, "ONE", roadmap=loop.roadmap) is None
    assert pipeline_execution_plan_diagnostic(loop.repo, plan, phase="ONE", roadmap=loop.roadmap).kind == OTHER_ROADMAP
    _name_in_plan(loop, _bundle(loop, loop.roadmap), REQUIRED)
    assert find_plan_artifact(loop.repo, "ONE", roadmap=loop.roadmap) == plan


@pytest.mark.parametrize("mode", ["execute", "repair", "review"])
def test_the_bridge_command_refuses_the_bundle_of_another_roadmap(loop, other, tmp_path, mode):
    _bundle(loop, other)
    _commit(loop)
    output = tmp_path / "closeout.json"
    code = main(["execute", "ONE", "--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--bundle", BUNDLE,
                 "--output", str(output), "--mode", mode, "--pipeline-mode", REQUIRED])
    closeout = json.loads(output.read_text(encoding="utf-8"))
    assert code == 1 and OTHER_ROADMAP in closeout["blocker"]["blocker_summary"]
    assert closeout["terminal_status"] != "complete"


# --- a bundle of another roadmap that also has another fault ------------------------------


FAULTS = {"another phase": {"phase": "LAST"}, "a stale freshness hash": {"freshness": "1" * 64}}


def _continue_with(loop, action):
    """The options that make a run continue phase ONE with a repair or with a work unit."""
    if action == "repair":
        return _start(loop, "repair")
    loop.record("ONE", None, status="planned", metadata={})
    return {"work_unit_mode": True}


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("how", ["flag", "environment", "plan, optional"])
@pytest.mark.parametrize("action", ["repair", "work unit"])
def test_another_fault_does_not_hide_the_other_roadmap(loop, other, monkeypatch, how, action, fault):
    options = _give(loop, monkeypatch, how, _bundle(loop, other, **FAULTS[fault]), action)
    monkeypatch.setattr(runner, "launch_harness_lane_work_unit", lambda **_k: pytest.fail("a work unit was launched"))
    assert loop.run("ONE", **_continue_with(loop, action), **options) == []
    assert _kind(loop) == OTHER_ROADMAP


@pytest.mark.parametrize("command", ["run", "resume"])
def test_the_command_line_refuses_it_too(loop, other, monkeypatch, command):
    _bundle(loop, other, phase="LAST")
    _commit(loop)
    monkeypatch.setattr(runner, "launch_with_spec", lambda *_a, **_k: pytest.fail("a repair was launched"))
    loop.record("ONE", REPAIRABLE)
    main([command, "--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--phase", "ONE", "--executor", "codex",
          "--source-bundle", BUNDLE, "--pipeline-mode", REQUIRED])
    assert _kind(loop) == OTHER_ROADMAP


@pytest.mark.parametrize("action", ["repair", "work unit"])
def test_a_plans_bundle_file_may_not_become_that_of_another_roadmap(loop, other, action):
    """The plan's own hash no longer fits either; that must not hide the roadmap."""
    _name_in_plan(loop, _bundle(loop, loop.roadmap), "pipeline_optional")
    good = loop.repo / "bundles" / "good.json"
    good.write_text((loop.repo / BUNDLE).read_text(encoding="utf-8"), encoding="utf-8")
    _bundle(loop, other)
    _commit(loop)
    options = {"source_bundle_path": str(good), "pipeline_mode": REQUIRED}
    assert loop.run("ONE", **_continue_with(loop, action), **options) == []
    assert _kind(loop) == OTHER_ROADMAP


@pytest.mark.parametrize("action", ["repair", "work unit"])
def test_other_faults_of_the_right_roadmaps_bundle_do_not_stop_a_started_phase(loop, action):
    _bundle(loop, loop.roadmap, phase="TWO")
    _commit(loop)
    options = _continue_with(loop, action)
    launched = loop.run("ONE", source_bundle_path=BUNDLE, pipeline_mode=REQUIRED, **options)
    assert launched == ["ONE"] or read_events(loop.repo)[-1]["status"] == "executing"


# --- the way out of a stop ----------------------------------------------------------------


@pytest.fixture
def actions(loop, monkeypatch):
    """Record the action of each launch, and launch nothing."""
    seen = []
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **options: seen.append(spec.prompt_bundle.product_action) or LaunchResult(
        command=spec.command, returncode=1, executor=spec.executor, output="", dry_run=bool(options.get("dry_run"))))
    return seen


def _run(loop, actions, roadmap=None, **options):
    actions.clear()
    runner.run_loop(loop.repo, roadmap or loop.roadmap, phase="ONE", executor="codex", closeout_mode="commit",
                    disabled_executors=start_gate.OTHERS, **options)
    return list(actions)


def _advice(loop):
    """What the last stop tells a person to do: its next action, or else its blocker."""
    event = read_events(loop.repo)[-1]
    summary = event["metadata"].get("terminal_summary") or {}
    return summary.get("next_action") or event["blocker"]["blocker_summary"]


GIVEN = "bundles/given.json"


def _right_bundle(loop):
    """A bundle for the selected roadmap in a file of its own; the plan's file keeps its fault."""
    path = loop.repo / BUNDLE
    before = path.read_bytes() if path.exists() else None
    (loop.repo / GIVEN).write_bytes(_bundle(loop, loop.roadmap).read_bytes())
    path.unlink() if before is None else path.write_bytes(before)
    _commit(loop)
    return {"source_bundle_path": GIVEN}


def _follow(loop, actions, advice, roadmap=None, *, way="force", **options):
    """Type the commands that the advice prints, then run the phase if it prints no run or a plain one.

    ``way``: which of the two printed runs, with a new bundle or without one."""
    commands = [shlex.split(item) for item in re.findall(r"`phase-loop ((?:reopen|run) [^`]+)`", advice)]
    place = ["--roadmap", (roadmap or loop.roadmap).relative_to(loop.repo).as_posix(), "--phase", "ONE"]
    assert commands[0][:5] == ["reopen", *place], advice
    assert main(["reopen", "--repo", str(loop.repo), *commands[0][1:]]) == 0
    if commands[1:] in ([], [["run", *place]]):
        return _run(loop, actions, roadmap, **options)
    assert commands[1:] == [["run", *place, "--source-bundle", "<file>", "--force-replan"], ["run", *place, "--force-replan"]]
    return _run(loop, actions, roadmap, force_replan=True, **options, **(_right_bundle(loop) if way == "bundle" else {}))


def _set_state(loop, state):
    if state in {"blocked", "reopened", "dirty before"}:
        loop.record("ONE", start_gate.NO_PERSON if state == "dirty before" else REPAIRABLE)
        if state == "reopened":
            assert main(["reopen", "--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--phase", "ONE",
                         "--reason", "again"]) == 0
    elif state:
        loop.record("ONE", None, status=state, metadata={})


def _spoil(loop, other, fault, mode=REQUIRED):
    """Leave ONE with a plan that requires an unusable bundle. Returns the bundle as the plan knew it."""
    bundle = _bundle(loop, other if fault == "other roadmap" else loop.roadmap,
                     **({"sha256": "source-sha256"} if fault == "placeholder" else {}))
    _name_in_plan(loop, bundle, mode)
    if fault == "amended roadmap":
        loop.roadmap.write_text(loop.roadmap.read_text(encoding="utf-8") + "\nAmended.\n", encoding="utf-8")
    elif fault == "changed source":
        (loop.repo / "docs" / "source.md").write_text("changed\n", encoding="utf-8")
    known = bundle.read_bytes()
    if fault == "no file":
        bundle.unlink()
    elif fault == "overwritten":
        _bundle(loop, other)
    _commit(loop)
    return known


STATES = [None, "planned", "blocked", "dirty before", "reopened", "executed", "executing", "awaiting_phase_closeout"]


ALL_FAULTS = ["other roadmap", "placeholder", "amended roadmap", "changed source", "no file", "overwritten"]


@pytest.mark.parametrize("way", ["bundle", "force"])
@pytest.mark.parametrize("fault", ALL_FAULTS)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("first", [None, "execute"], ids=["run", "execute"])
def test_a_required_bundle_is_never_lost_unasked(loop, other, actions, fault, state, first, way):
    """The phase stops in every state, and both printed ways lead to a new plan."""
    _spoil(loop, other, fault)
    if state == "awaiting_phase_closeout" and first is None:
        loop.record("ONE", None, status=state, dirty="src/one.py")
        assert _run(loop, actions) == []
        assert read_events(loop.repo)[-1]["status"] == "complete", "the finished work is closed out, not stopped"
        return
    _set_state(loop, state)
    for _again in range(2):
        assert _run(loop, actions, product_action_override=first) == []
        assert runner.status_snapshot(loop.repo, loop.roadmap).phases["ONE"] == "blocked"
    advice = _advice(loop)
    assert "the new plan then has no source bundle and requires none" in advice
    assert _follow(loop, actions, advice, way=way)[:1] == ["plan"]


@pytest.mark.parametrize("fault", ALL_FAULTS)
@pytest.mark.parametrize("state", [None, "planned", "executed", "reopened"])
def test_a_right_bundle_of_this_run_plans_the_phase_again(loop, other, actions, capsys, fault, state):
    _spoil(loop, other, fault)
    _set_state(loop, state)
    given = _right_bundle(loop)
    prompts = []
    launch = runner.launch_with_spec
    runner.launch_with_spec = lambda spec, **options: prompts.append(spec.prompt_bundle.render_prompt()) or launch(spec, **options)
    capsys.readouterr()
    assert _run(loop, actions, **given)[:1] == ["plan"]
    assert GIVEN in prompts[0] and "- pipeline_mode: `pipeline_required`" in prompts[0], "the requirement stays"
    note = read_events(loop.repo)[-1]["metadata"]["replanned_for_source_bundle"]
    assert "plans/phase-plan-v1-ONE.md" in note and note.endswith("The new plan gets the source bundle of this run.")
    if fault == "other roadmap":
        assert "specs/phase-plans-v2.md" in note and OTHER_ROADMAP in note
    assert capsys.readouterr().err.count(note) == 1
    snapshot = runner.status_snapshot(loop.repo, loop.roadmap)
    assert render_status(snapshot).splitlines().count(note) == 1
    assert json.loads(render_status(snapshot, as_json=True))["replanned_for_source_bundle"] == [note]


@pytest.mark.parametrize("way", ["bundle", "force"])
@pytest.mark.parametrize("fault", ["no file", "overwritten"])
@pytest.mark.parametrize("mode", ["standalone", "pipeline_optional", REQUIRED])
def test_the_printed_runs_plan_a_phase_again_that_waits_for_a_repair(loop, other, actions, mode, fault, way):
    """Also if the plan does not require its bundle, and so stays current without it."""
    _spoil(loop, other, fault, mode)
    _set_state(loop, "blocked")
    assert _run(loop, actions) == []
    assert _follow(loop, actions, _advice(loop), way=way)[:1] == ["plan"]


def _leave_files(loop, monkeypatch, change=None, *, other=None):
    """An execution leaves uncommitted work and stops; then ``change`` spoils the bundle of the plan."""
    _name_in_plan(loop, _bundle(loop, loop.roadmap), REQUIRED)
    _commit(loop)
    with monkeypatch.context() as patch:
        def leaves_files(spec, **_options):
            (loop.repo / "src" / "one.py").write_text("half done\n", encoding="utf-8")
            return LaunchResult(command=spec.command, returncode=0, executor=spec.executor, output=build_fake_automation_output(
                status="blocked", verification_status="blocked", blocker_class="dirty_worktree_conflict",
                blocker_summary="left files", artifact="plans/phase-plan-v1-ONE.md", artifact_state="tracked"))

        patch.setattr(runner, "launch_with_spec", leaves_files)
        runner.run_loop(loop.repo, loop.roadmap, phase="ONE", executor="codex", closeout_mode="commit",
                        disabled_executors=start_gate.OTHERS)
    snapshot = runner.status_snapshot(loop.repo, loop.roadmap)
    assert (snapshot.phases["ONE"], snapshot.blocker_class) == ("blocked", "dirty_worktree_conflict")
    if change == "amended roadmap":
        loop.roadmap.write_text(loop.roadmap.read_text(encoding="utf-8") + "\nAmended.\n", encoding="utf-8")
    elif change == "overwritten":
        _bundle(loop, other)
    elif change == "changed source":
        (loop.repo / "docs" / "source.md").write_text("changed\n", encoding="utf-8")


@pytest.mark.parametrize("change", ["amended roadmap", "overwritten", "changed source", None])
def test_a_phase_whose_dirty_files_were_committed_keeps_its_bundle(loop, other, actions, monkeypatch, change):
    """A person commits the work, and the same command runs again."""
    _leave_files(loop, monkeypatch, change, other=other)
    _commit(loop)
    assert _run(loop, actions, product_action_override="repair") == [] or change is None
    assert _run(loop, actions)[:1] == ([] if change else ["execute"])
    assert f"pipeline_mode: {REQUIRED}" in (loop.repo / "plans" / "phase-plan-v1-ONE.md").read_text(encoding="utf-8")
    if change:
        assert runner.status_snapshot(loop.repo, loop.roadmap).phases["ONE"] == "blocked"
        assert _follow(loop, actions, _advice(loop), way="bundle")[:1] == ["plan"]


def test_a_phase_whose_files_are_still_dirty_keeps_its_own_blocker(loop, actions, monkeypatch):
    _leave_files(loop, monkeypatch, "amended roadmap")
    assert "plan" not in _run(loop, actions)
    assert runner.status_snapshot(loop.repo, loop.roadmap).blocker_class == "dirty_worktree_conflict"


def test_without_a_required_bundle_a_phase_whose_files_were_committed_is_planned_again(loop, other, actions):
    _spoil(loop, other, "no file", mode="pipeline_optional")
    loop.roadmap.write_text(loop.roadmap.read_text(encoding="utf-8") + "\nAmended.\n", encoding="utf-8")
    _commit(loop)
    _set_state(loop, "dirty before")
    assert _run(loop, actions)[:1] == ["plan"]


@pytest.mark.parametrize("asked", [False, True], ids=["run", "force-replan"])
@pytest.mark.parametrize("given", ["other roadmap", "placeholder"])
def test_a_wrong_bundle_of_this_run_does_not_replace_a_required_one(loop, other, actions, given, asked):
    """Also in a run of another mode: the old plan's requirement holds for the bundle that takes its place."""
    _spoil(loop, other, "changed source")
    wrong = _bundle(loop, other if given == "other roadmap" else loop.roadmap,
                    **({"sha256": "source-sha256"} if given == "placeholder" else {}))
    (loop.repo / GIVEN).write_bytes(wrong.read_bytes())
    _commit(loop)
    assert _run(loop, actions, source_bundle_path=GIVEN, force_replan=asked) == []
    advice = _advice(loop)
    assert "leave it out" not in advice
    assert _follow(loop, actions, advice, **_right_bundle(loop))[:1] == ["plan"]


@pytest.mark.parametrize("fault", ["none", "other roadmap"])
def test_a_forced_plan_says_that_the_bundle_is_gone(loop, other, actions, capsys, fault):
    if fault == "none":
        _name_in_plan(loop, _bundle(loop, loop.roadmap), REQUIRED)
        _commit(loop)
        _set_state(loop, "planned")
    else:
        _spoil(loop, other, fault)
    place = ["--repo", str(loop.repo), "--roadmap", str(loop.roadmap)]
    capsys.readouterr()
    main(["run", *place, "--phase", "ONE", "--executor", "codex", "--force-replan"])
    assert actions[:1] == ["plan"]
    printed = capsys.readouterr()
    main(["status", *place])
    for text in (printed.err, printed.out, capsys.readouterr().out):
        assert "ONE is planned again." in text
        assert "The new plan has no source bundle and requires none, because this run was given none." in text


@pytest.mark.parametrize("command, bundle", [("run", False), ("run", True), ("execute", False), ("execute", True)])
def test_a_stop_never_ends_with_exit_code_0(loop, other, actions, tmp_path, command, bundle):
    _spoil(loop, other, "other roadmap")
    place = ["--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--executor", "codex"]
    named = ["--phase", "ONE"] if command != "execute" else ["ONE", "--output", str(tmp_path / "closeout.json")]
    given = ["--source-bundle" if command == "run" else "--bundle", BUNDLE, "--pipeline-mode", REQUIRED] if bundle else []
    codes = [main([command, *named, *place, *given]) for _again in range(3)]
    assert codes == [1 if given and command == "execute" else 5] * 3
    assert actions == []


@pytest.mark.parametrize("fault, sentence", [("overwritten", True), ("no file", True), ("changed source", False)])
def test_an_overwritten_bundle_can_be_put_back(loop, other, actions, fault, sentence):
    good = _spoil(loop, other, fault)
    assert _run(loop, actions) == []
    advice = _advice(loop)
    assert ("it is enough to put back the file with SHA-256 " + hashlib.sha256(good).hexdigest() in advice) is sentence
    if sentence:
        (loop.repo / BUNDLE).write_bytes(good)
        _commit(loop)
        assert _run(loop, actions)[:1] == ["repair"]


def test_a_new_bundle_in_the_old_plan_of_an_amended_roadmap_is_not_lost(loop, other, actions):
    """The plan names the right bundle; only its own hash of the roadmap is old."""
    _spoil(loop, other, "amended roadmap")
    plan = loop.repo / "plans" / "phase-plan-v1-ONE.md"
    old, new = _sha(loop.repo / BUNDLE), _sha(_bundle(loop, loop.roadmap))
    plan.write_text(plan.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    _commit(loop)
    assert _run(loop, actions) == []
    advice = _advice(loop)
    assert "the roadmap's as `roadmap_sha256`" in advice and "select its roadmap" not in advice
    text = plan.read_text(encoding="utf-8")
    recorded = re.search(r"roadmap_sha256: (\S+)", text).group(1)
    plan.write_text(text.replace(recorded, _sha(loop.roadmap)), encoding="utf-8")
    _commit(loop)
    assert _run(loop, actions)[:1] == ["repair"]


def test_the_explanation_ends_with_the_next_planning_or_the_phase(loop, other, actions):
    def shown(roadmap=None):
        return "ONE is planned again." in render_status(runner.status_snapshot(loop.repo, roadmap or loop.roadmap))

    _spoil(loop, other, "other roadmap")
    _run(loop, actions, dry_run=True, force_replan=True)
    assert not shown(), "a preview plans nothing"
    assert _run(loop, actions, force_replan=True)[:1] == ["plan"]
    assert shown() and not shown(other), "only for its own roadmap"
    _run(loop, actions, dry_run=True, force_replan=True)
    assert shown()
    _name_in_plan(loop, _bundle(loop, loop.roadmap), REQUIRED)
    _commit(loop)
    recorded = read_events(loop.repo)
    loop.record("ONE", None, status="complete", metadata={})
    assert not shown()
    assert main(["reopen", "--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--phase", "ONE",
                 "--reason", "again"]) == 0
    assert shown() and len(read_events(loop.repo)) > len(recorded)
    write_phase_plan(loop.repo, "ONE", loop.roadmap, owned_files=("src/one.py",))
    _commit(loop)
    assert _run(loop, actions, product_action_override="plan")[:1] == ["plan"]
    assert not shown(), "this planning replaced a plan without a bundle"


@pytest.mark.parametrize("report", ["planned", "nothing", "timed out", "a preview"])
def test_every_end_of_a_planning_keeps_the_explanation(loop, other, monkeypatch, report):
    _spoil(loop, other, "other roadmap")
    output = json.dumps({
        "terminal_status": "planned", "verification_status": "not_run", "dirty_paths": [], "produced_if_gates": [],
        "next_action": None, "blocker_class": None, "blocker_summary": None, "human_required": False,
        "required_human_inputs": [],
    }) if report == "planned" else ""
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **options: LaunchResult(
        command=spec.command, returncode=0, executor=spec.executor, output=output, timed_out=report == "timed out",
        dry_run=bool(options.get("dry_run"))))
    _run(loop, [], force_replan=True, dry_run=report == "a preview")
    planning = [event["metadata"] for event in read_events(loop.repo)
                if (event["metadata"].get("launch_request") or {}).get("action") == "plan"]
    assert len(planning) == 1
    assert ("replanned_for_source_bundle" in planning[0]) is (report != "a preview")


def test_a_plain_planning_explains_nothing(loop, actions, capsys):
    (loop.repo / "plans" / "phase-plan-v1-ONE.md").unlink()
    _commit(loop)
    assert _run(loop, actions)[:1] == ["plan"]
    assert "replanned_for_source_bundle" not in read_events(loop.repo)[-1]["metadata"]
    assert "planned again" not in capsys.readouterr().err


def test_a_changed_source_still_stops_a_reopened_phase(loop, other, actions):
    _spoil(loop, other, "changed source")
    _set_state(loop, "reopened")
    assert _run(loop, actions) == []
    assert _kind(loop) == "mismatched_protected_source_sha256"
    (loop.repo / "docs" / "source.md").write_text("protected\n", encoding="utf-8")
    _commit(loop)
    assert _run(loop, actions)[:1] == ["repair"], "the source is restored, so the plan is good again"


@pytest.mark.parametrize("asked", [{"force_replan": True}, {"product_action_override": "plan"}])
def test_a_new_plan_can_be_asked_for_after_any_stop(loop, other, actions, asked):
    _spoil(loop, other, "changed source")
    _set_state(loop, "reopened")
    assert _run(loop, actions, **asked)[:1] == ["plan"]


def test_the_plan_can_be_kept_with_a_new_bundle(loop, other, actions):
    _spoil(loop, other, "other roadmap")
    _set_state(loop, "planned")
    assert _run(loop, actions, product_action_override="execute") == []
    assert "source_bundle_sha256" in _advice(loop) and "plans/phase-plan-v1-ONE.md" in _advice(loop)
    _name_in_plan(loop, _bundle(loop, loop.roadmap), REQUIRED)
    _commit(loop)
    assert _run(loop, actions)[:1] == ["repair"]


@pytest.mark.parametrize("stale", [False, True], ids=["fresh bundle", "stale bundle"])
@pytest.mark.parametrize("mode", [REQUIRED, "pipeline_optional"])
@pytest.mark.parametrize("state", [None, "planned", "blocked", "executed"])
@pytest.mark.parametrize("first", [None, "execute"], ids=["run", "execute"])
def test_the_plan_of_another_roadmap_does_not_stop_the_selected_one(loop, actions, first, state, mode, stale):
    """v1 has a plan and a bundle of its own for ONE; v2 has a phase ONE without a plan."""
    _name_in_plan(loop, _bundle(loop, loop.roadmap), mode)
    if stale:
        (loop.repo / "docs" / "source.md").write_text("changed by v1\n", encoding="utf-8")
    second = write_named_roadmap(loop.repo, (("ONE", "Something else"), ("LAST", "Last")), version="v2")
    _commit(loop)
    if state:
        event = provenanced_event(loop.repo, second, "ONE", state, action="run")
        append_event(loop.repo, dataclasses.replace(event, blocker=REPAIRABLE if state == "blocked" else None))
    launched = _run(loop, actions, second, product_action_override=first)
    if state == "blocked":
        assert launched == []
        launched = _follow(loop, actions, _advice(loop), second)
        first = None
    assert launched[:1] == [first or "plan"]


@pytest.mark.parametrize("first", [None, "plan", "execute"])
def test_a_phase_without_a_plan_must_be_reopened(loop, other, actions, first):
    (loop.repo / "plans" / "phase-plan-v1-ONE.md").unlink()
    _bundle(loop, other)
    _commit(loop)
    options = {"source_bundle_path": BUNDLE, "pipeline_mode": REQUIRED}
    assert _run(loop, actions, product_action_override=first, **options) == []
    advice = _advice(loop)
    assert "specs/phase-plans-v1.md" in advice and "`--roadmap`" in advice
    _bundle(loop, loop.roadmap)
    _commit(loop)
    assert _follow(loop, actions, advice, **options)[:1] == ["plan"]


@pytest.mark.parametrize("action", ["execute", "review", "repair", "work unit"])
def test_a_refused_run_goes_on_with_the_right_bundle(loop, other, actions, action):
    _bundle(loop, other)
    _commit(loop)
    options = {"source_bundle_path": BUNDLE, "pipeline_mode": REQUIRED}
    first = _continue_with(loop, action) if action in {"repair", "work unit"} else _start(loop, action)
    assert _run(loop, actions, **first, **options) == []
    assert "run the phase again" in _advice(loop) and "`--roadmap`" in _advice(loop)
    assert "`phase-loop" not in _advice(loop)
    _bundle(loop, loop.roadmap)
    _commit(loop)
    assert _run(loop, actions, **options)[:1] == ["repair"]


@pytest.mark.parametrize("how", ["flag", "plan"])
@pytest.mark.parametrize("action", ["plan", "execute"])
def test_the_stop_names_the_bundles_roadmap(loop, other, monkeypatch, tmp_path, how, action):
    if action == "plan" and how == "plan":
        pytest.skip("a planning launch takes no bundle from a plan")
    options = _give(loop, monkeypatch, how, _bundle(loop, other), action)
    output = tmp_path / "closeout.json"
    loop.run("ONE", output_path=output, **_start(loop, action), **options)
    names = ("specs/phase-plans-v2.md", _sha(other), _sha(loop.roadmap))
    status = render_status(runner.status_snapshot(loop.repo, loop.roadmap))
    for text in (read_events(loop.repo)[-1]["blocker"]["blocker_summary"], status):
        assert all(name in text for name in names), text
    if how == "plan":
        closeout = json.loads(output.read_text(encoding="utf-8"))["blocker"]["blocker_summary"]
        assert all(name in closeout for name in names)


def test_the_launch_gets_the_bundle_that_was_checked(loop, monkeypatch):
    bundle = _bundle(loop, loop.roadmap)
    _commit(loop)
    read = runner._read_phase_source_bundle

    def read_then_replace(*args, **kwargs):
        result = read(*args, **kwargs)
        bundle.write_text("{}", encoding="utf-8")
        return result

    monkeypatch.setattr(runner, "_read_phase_source_bundle", read_then_replace)
    loop.run("ONE", product_action_override="execute", source_bundle_path=BUNDLE, pipeline_mode=REQUIRED)
    launches = [path.read_text(encoding="utf-8") for path in (loop.repo / ".phase-loop" / "runs").rglob("*.json")]
    assert any("pipeline_source_bundle" in text for text in launches)


def test_the_bridge_command_goes_on_with_the_right_bundle(loop, other, actions, tmp_path):
    _bundle(loop, other)
    _commit(loop)
    output = tmp_path / "closeout.json"
    command = ["execute", "ONE", "--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--bundle", BUNDLE,
               "--output", str(output), "--pipeline-mode", REQUIRED, "--executor", "codex"]
    assert main(command) == 1
    summary = json.loads(output.read_text(encoding="utf-8"))["blocker"]["blocker_summary"]
    assert "specs/phase-plans-v2.md" in summary and "`--roadmap`" in summary
    _bundle(loop, loop.roadmap)
    _commit(loop)
    reopen = re.search(r"`phase-loop (reopen [^`]+)`", summary)
    assert main([*shlex.split(reopen.group(1)), "--repo", str(loop.repo)]) == 0
    main(command)
    assert actions[:1] == ["execute"]


@pytest.mark.parametrize("where, shown", [("inside", "specs/phase-plans-v2.md"), ("outside", ".../phase-plans-v9.md")])
@pytest.mark.parametrize("how", ["bridge", "plan"])
def test_a_stop_shows_no_folder_of_this_computer(loop, other, tmp_path, monkeypatch, where, shown, how):
    named = str(other) if where == "inside" else "/home/someone/specs/phase-plans-v9.md"
    bundle = _bundle(loop, other)
    bundle.write_text(json.dumps({**(data := json.loads(bundle.read_text(encoding="utf-8"))),
                                  "roadmap": {**data["roadmap"], "path": named}}), encoding="utf-8")
    output = tmp_path / "closeout.json"
    if how == "bridge":
        assert main(["execute", "ONE", "--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--bundle", BUNDLE,
                     "--output", str(output), "--pipeline-mode", REQUIRED, "--executor", "codex"]) == 1
    else:
        _name_in_plan(loop, bundle, REQUIRED)
        loop.run("ONE", output_path=output, product_action_override="execute")
    closeout = json.loads(output.read_text(encoding="utf-8"))
    summary = closeout["blocker"]["blocker_summary"]
    assert repr(shown) in summary and named not in output.read_text(encoding="utf-8")
    assert metadata_redaction_diagnostic({"blocker_summary": summary.replace(str(loop.repo), "")}) is None
    assert how == "bridge" or "phase_loop_closeout" in read_events(loop.repo)[-1]["metadata"]["terminal_summary"]


@pytest.mark.parametrize("first", [None, "execute"])
def test_the_printed_way_out_says_what_to_do_with_a_dirty_tree(loop, other, actions, first):
    _spoil(loop, other, "changed source" if first is None else "other roadmap")
    _set_state(loop, "planned")
    assert _run(loop, actions, product_action_override=first) == []
    (loop.repo / BUNDLE).write_text("{}", encoding="utf-8")
    advice = _advice(loop)
    assert "commit or stash those files first, or add `--allow-dirty`" in advice
    command = shlex.split(re.search(r"`phase-loop (reopen [^`]+)`", advice).group(1))
    assert main([*command, "--repo", str(loop.repo)]) == 2
    assert main([*command, "--repo", str(loop.repo), "--allow-dirty"]) == 0


def test_a_refused_planning_says_what_to_do_with_a_dirty_tree(loop, other, actions):
    _bundle(loop, other)
    (loop.repo / "plans" / "phase-plan-v1-ONE.md").unlink()
    _commit(loop)
    assert _run(loop, actions, source_bundle_path=BUNDLE, pipeline_mode=REQUIRED) == []
    assert "or add `--allow-dirty`" in _advice(loop)
