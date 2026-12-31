"""agent-harness#2737: ``--phase-scheduler concurrent`` must not start a phase whose
dependency is not complete. Every launch here is stubbed."""
from __future__ import annotations

import itertools
import json
import subprocess
from unittest.mock import patch

import pytest

from phase_loop_runtime import executor_availability, runner, worker_pool
from phase_loop_runtime.discovery import select_ready_phase_wave
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.launcher import AuthPreflightResult, LaunchResult
from phase_loop_runtime.models import EXECUTORS, LoopEvent, utc_now
from phase_loop_runtime.plan_ir import iter_waves
from phase_loop_runtime.provenance import event_provenance
from phase_loop_test_utils import build_fake_automation_output, commit_fixture_paths, make_repo, write_phase_plan


def _write_roadmap(repo, dependencies):
    roadmap = repo / "specs" / "phase-plans-v1.md"
    sections = [
        f"### Phase {index} - {alias.title()} ({alias})\n**Depends on**\n"
        + "".join(f"- {item}\n" for item in needs or ("(none)",))
        for index, (alias, needs) in enumerate(dependencies.items(), 1)
    ]
    roadmap.write_text("# Roadmap\n\n" + "\n".join(sections), encoding="utf-8")
    return roadmap


def _record(repo, roadmap, phase, kind, dirty=()):
    """``kind``: complete, blocked, blocked-human, blocked-sign-in (a class only a person can
    clear, recorded without the flag), blocked-bare (no blocker field) or reopened.
    ``dirty``: uncommitted files that the phase owns."""
    status = {"complete": "complete", "reopened": "planned"}.get(kind, "blocked")
    human = kind == "blocked-human"
    blocker = {
        "human_required": human,
        "blocker_class": {
            "blocked-human": "admin_approval", "blocked-sign-in": "account_or_billing_setup",
        }.get(kind, "stalled_child_observation"),
        "blocker_summary": f"{phase} stopped",
        "required_human_inputs": ("approve",) if human else (),
        "access_attempts": (),
    }
    terminal = {"terminal_status": status, "verification_status": "not_run", "next_action": "none",
                "dirty_paths": dirty, "phase_owned_dirty": bool(dirty), "phase_owned_dirty_paths": dirty}
    append_event(repo, LoopEvent(
        timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=phase,
        action="phase_reopen" if kind == "reopened" else "run",
        status=status, model="stub", reasoning_effort="medium", source="test",
        blocker=blocker if kind in {"blocked", "blocked-human", "blocked-sign-in"} else None,
        metadata={"phase_reopen": {"reason": "approved"}} if kind == "reopened" else {"terminal_summary": terminal},
        **event_provenance(roadmap, phase),
    ))


def _make(tmp_path, dependencies, recorded, shared_file=(), lane_errors=()):
    """A repository with one committed plan per phase and the ``recorded`` history. The plans of
    ``lane_errors`` name no owned files, which the plan check refuses."""
    repo = make_repo(tmp_path)
    roadmap = _write_roadmap(repo, dependencies)
    plans = {
        phase: write_phase_plan(
            repo, phase, roadmap, owned_files=() if phase in lane_errors else (
                "src/shared.py" if phase in shared_file else f"src/{phase.lower()}.py",)
        )
        for phase in dependencies
    }
    commit_fixture_paths(repo, "add plans", roadmap, *plans.values())
    for phase, kind in recorded:
        _record(repo, roadmap, phase, kind)
    return repo, roadmap, plans


def _run(tmp_path, dependencies, recorded, *, failing=(), full_phase=False, shared_file=()):
    """Run the concurrent loop and return ``(launched phases in order, snapshot)``."""
    made = _make(tmp_path, dependencies, recorded, shared_file)
    return _loop(tmp_path, *made, failing=failing, full_phase=full_phase)


def _loop(
    tmp_path, repo, roadmap, plans, *, failing=(), full_phase=False, max_phases=None, scheduler="concurrent", replies=None,
    closeout_mode="manual", leaves=None, **options,
):
    """``replies``: what a phase's launches report, in order, before ``failing`` decides.
    ``max_phases``: an explicit limit instead of the number of phases. ``leaves``: the file that
    the replies "uncommitted", "half-done" and "no-report" write, by default the phase's own.
    ``options``: more options of the run."""
    launched, probed = [], []
    replies = {phase: list(items) for phase, items in (replies or {}).items()}
    reports = {
        "blocked": {"status": "blocked", "verification_status": "blocked",
                    "blocker_class": "stalled_child_observation"},
        # stops for a person with the class that a failed push has too
        "remote-moved": {"status": "blocked", "verification_status": "blocked", "blocker_class": "branch_sync_conflict",
                         "human_required": True, "required_human_inputs": ("look at the remote branch",)},
        "dirty": {"status": "blocked", "verification_status": "blocked", "blocker_class": "dirty_worktree_conflict"},
        # verified work, left uncommitted in the repository
        "uncommitted": {"status": "blocked", "verification_status": "passed", "blocker_class": "dirty_worktree_conflict"},
        # a failed launch that also left a file; "no-report" ends without any closeout
        "half-done": {"status": "blocked", "verification_status": "blocked", "blocker_class": "contract_bug"},
        "no-report": {"status": "blocked", "verification_status": "blocked"},
        "planned": {"status": "planned", "verification_status": "not_run"},
        "complete": {"status": "complete", "verification_status": "passed"},
    }
    real_create = runner.create_phase_worktree

    def create(*args, **kwargs):
        return real_create(*args, workspace_mount=tmp_path / "worktrees", **kwargs)

    def launch(spec, **_kwargs):
        prompt = spec.prompt_bundle.render_prompt()
        phase = next(item for item in plans if f"phase-plan-v1-{item}.md" in prompt)
        launched.append(phase)
        reply = replies[phase].pop(0) if replies.get(phase) else "blocked" if phase in failing else "complete"
        status = dict(reports[reply], **({"blocker_summary": f"{phase} stopped"} if reports[reply]["status"] == "blocked" else {}))
        if reply in {"uncommitted", "half-done", "no-report"}:
            left = repo / (leaves or f"src/{phase.lower()}.py")
            left.parent.mkdir(exist_ok=True)
            left.write_text("done\n" if reply == "uncommitted" else "half done\n", encoding="utf-8")
        if reply == "no-report":
            return LaunchResult(command=spec.command, returncode=1, executor=spec.executor, output="stopped")
        output = build_fake_automation_output(**status, artifact=str(plans[phase]), artifact_state="tracked")
        if reply == "planned":  # only the JSON closeout reports a clean tree, which this reply needs
            output = json.dumps({
                "terminal_status": "planned", "verification_status": "not_run", "dirty_paths": [],
                "produced_if_gates": [], "next_action": None, "blocker_class": None, "blocker_summary": None,
                "human_required": False, "required_human_inputs": [],
            })
        return LaunchResult(command=spec.command, returncode=0, executor=spec.executor, output=output)

    def probe(command):
        probed.append(command)
        return subprocess.CompletedProcess(command, 1, "", "")

    with (
        patch.object(executor_availability, "_run_probe", side_effect=probe),
        patch.object(runner, "run_auth_preflight", return_value=AuthPreflightResult(ok=True, metadata={})),
        patch.object(runner, "create_phase_worktree", side_effect=create),
        patch.object(runner, "launch_with_spec", side_effect=launch),
        patch.object(worker_pool, "launch_with_spec", side_effect=launch),
        patch("phase_loop_runtime.injection._resolve_pack_skill_dirs", return_value={}),
    ):
        snapshot, _results = runner.run_loop(
            repo, roadmap, phase_scheduler_mode=scheduler, max_phases=max_phases or 1,
            max_phases_explicit=max_phases is not None, full_phase=full_phase, closeout_mode=closeout_mode,
            # One fixed executor and no fallback: the runner would otherwise probe the
            # host's provider tools to choose one.
            executor="codex", disabled_executors=tuple(item for item in EXECUTORS if item != "codex"), **options,
        )
    assert probed == []
    return launched, snapshot


def _handoff(tmp_path):
    return (tmp_path / "repo" / ".phase-loop" / "tui-handoff.md").read_text(encoding="utf-8")


def _waves(tmp_path):
    return [
        event["metadata"]["coordinator"]["wave"] for event in read_events(tmp_path / "repo")
        if event["action"] == "coordinator.concurrent_wave_started"
    ]


FAN_OUT = {"ONE": (), "TWO": ("ONE",), "THREE": ("ONE",)}


def test_dependents_of_a_phase_that_needs_a_person_do_not_start(tmp_path):
    launched, snapshot = _run(tmp_path, FAN_OUT, [("ONE", "blocked-human")])
    assert launched == []
    assert snapshot.phases["ONE"] == "blocked"


def test_blocked_phase_is_repaired_before_its_dependents_start(tmp_path):
    launched, snapshot = _run(tmp_path, FAN_OUT, [("ONE", "blocked")])
    assert launched[0] == "ONE"
    assert sorted(launched[1:]) == ["THREE", "TWO"]
    assert set(snapshot.phases.values()) == {"complete"}


@pytest.mark.parametrize("full_phase", [False, True])
def test_loop_ends_when_the_blocked_phase_stays_blocked(tmp_path, full_phase):
    launched, snapshot = _run(
        tmp_path, FAN_OUT, [("ONE", "blocked")], failing=("ONE",), full_phase=full_phase
    )
    assert set(launched) == {"ONE"}
    assert len(launched) <= len(FAN_OUT)
    assert snapshot.phases["ONE"] == "blocked"


def test_independent_phase_runs_while_another_branch_needs_a_person(tmp_path):
    # ONE keeps its blocker while FIVE records events, so the loop then stops instead of
    # relaunching ONE, and the final state still asks for a person.
    dependencies = {"ONE": (), "FOUR": (), "TWO": ("ONE",), "FIVE": ("FOUR",)}
    launched, snapshot = _run(tmp_path, dependencies, [("FOUR", "complete"), ("ONE", "blocked-human")])
    assert launched == ["FIVE"]
    assert snapshot.phases["ONE"] == "blocked"
    assert (snapshot.human_required, snapshot.blocker_class) == (True, "admin_approval")
    assert "requires operator action" in _handoff(tmp_path)
    assert "non-human repair" not in _handoff(tmp_path)


def test_independent_phases_in_a_later_wave_run_past_held_dependents(tmp_path):
    dependencies = {
        "ONE": (), "FOUR": (), "TWO": ("ONE",), "THREE": ("ONE",), "FIVE": ("FOUR",),
        "SIX": ("FIVE",), "SEVEN": ("FIVE",),
    }
    recorded = [("FOUR", "complete"), ("FIVE", "complete"), ("ONE", "blocked-human")]
    launched, _snapshot = _run(tmp_path, dependencies, recorded)
    assert sorted(launched) == ["SEVEN", "SIX"]


@pytest.mark.parametrize("recorded", [
    [("ONE", "blocked-human"), ("FOUR", "complete")],  # FOUR's event comes after ONE's stop
    [("FOUR", "complete"), ("ONE", "blocked-human")],
])
def test_only_ready_phase_runs_instead_of_one_that_needs_a_person(tmp_path, recorded):
    launched, snapshot = _run(tmp_path, {"ONE": (), "FOUR": (), "FIVE": ("FOUR",)}, recorded)
    assert launched == ["FIVE"]
    assert (snapshot.phases["ONE"], snapshot.human_required) == ("blocked", True)
    assert "non-human repair" not in _handoff(tmp_path)


def test_only_ready_phase_runs_instead_of_one_that_waits_for_a_sign_in(tmp_path):
    recorded = [("FOUR", "complete"), ("ONE", "blocked-sign-in")]
    launched, snapshot = _run(tmp_path, {"ONE": (), "FOUR": (), "FIVE": ("FOUR",)}, recorded)
    assert launched == ["FIVE"]
    assert (snapshot.phases["ONE"], snapshot.blocker_class) == ("blocked", "account_or_billing_setup")


def test_only_ready_phase_runs_before_its_blocked_dependent(tmp_path):
    recorded = [("ONE", "blocked"), ("TWO", "blocked"), ("ONE", "reopened")]
    launched, snapshot = _run(tmp_path, FAN_OUT, recorded)
    assert launched[0] == "ONE"
    assert set(snapshot.phases.values()) == {"complete"}


@pytest.mark.parametrize("failing", [(), ("ONE",)])
def test_repairable_phase_gets_a_turn_and_does_not_starve_the_only_ready_phase(tmp_path, failing):
    launched, snapshot = _run(tmp_path, {"ONE": (), "FOUR": ()}, [("ONE", "blocked")], failing=failing)
    assert launched == ["ONE", "FOUR"]
    assert snapshot.phases == {"ONE": "blocked" if failing else "complete", "FOUR": "complete"}


@pytest.mark.parametrize("kind, expected", [("blocked-human", []), ("blocked", ["ONE"])])
def test_overlapping_independent_phases_run_one_at_a_time_past_a_blocked_phase(tmp_path, kind, expected):
    launched, snapshot = _run(
        tmp_path, {"ONE": (), "FOUR": (), "FIVE": ()}, [("ONE", kind)],
        failing=("ONE",), shared_file=("FOUR", "FIVE"),
    )
    assert launched == [*expected, "FOUR", "FIVE"]
    assert _waves(tmp_path) == [["FOUR"], ["FIVE"]]
    assert (snapshot.phases["ONE"], snapshot.human_required) == ("blocked", kind == "blocked-human")


@pytest.mark.parametrize("dependencies, recorded", [
    ({"ONE": ()}, [("ONE", "blocked")]),
    ({"ONE": (), "TWO": ("ONE",)}, [("ONE", "complete"), ("TWO", "blocked")]),
])
def test_the_only_unfinished_phase_is_repaired(tmp_path, dependencies, recorded):
    launched, snapshot = _run(tmp_path, dependencies, recorded)
    assert launched == [recorded[-1][0]]
    assert set(snapshot.phases.values()) == {"complete"}


@pytest.mark.parametrize("full_phase", [False, True])
def test_a_failed_repair_is_not_tried_again_when_no_phase_is_ready(tmp_path, full_phase):
    dependencies = {"ONE": (), "FOUR": (), "FIVE": ()}
    recorded = [(phase, "blocked") for phase in dependencies]
    launched, snapshot = _run(tmp_path, dependencies, recorded, failing=("ONE",), full_phase=full_phase)
    assert launched == ["ONE"]
    assert set(snapshot.phases.values()) == {"blocked"}


@pytest.mark.parametrize("recorded, expected", [([], ["FOUR", "ONE"]), ([("FOUR", "complete")], ["ONE"])])
def test_a_phase_that_fails_in_this_run_is_not_launched_again_when_no_phase_is_ready(tmp_path, recorded, expected):
    launched, snapshot = _run(tmp_path, {"ONE": (), "FOUR": ()}, recorded, failing=("ONE", "FOUR"))
    assert sorted(launched) == expected
    assert snapshot.phases["ONE"] == "blocked"


def test_each_blocked_phase_gets_its_turn_once_the_one_before_it_is_complete(tmp_path):
    dependencies = {"ONE": (), "FOUR": (), "TWO": ("ONE",)}
    launched, snapshot = _run(tmp_path, dependencies, [(phase, "blocked") for phase in dependencies])
    assert launched == ["ONE", "FOUR", "TWO"]
    assert set(snapshot.phases.values()) == {"complete"}


@pytest.mark.parametrize("full_phase", [False, True])
@pytest.mark.parametrize("kind", ["blocked-human", "blocked-sign-in"])
@pytest.mark.parametrize("dependencies, others, expected", [
    ({"ONE": ()}, [], []),
    ({"ONE": (), "FOUR": ()}, [("FOUR", "blocked")], []),
    ({"FOUR": (), "ONE": ()}, [("FOUR", "blocked")], ["FOUR"]),
])
def test_a_phase_that_needs_a_person_gets_no_turn_when_no_phase_is_ready(
    tmp_path, dependencies, others, expected, kind, full_phase
):
    launched, snapshot = _run(tmp_path, dependencies, [("ONE", kind), *others], full_phase=full_phase)
    assert launched == expected
    assert snapshot.phases["ONE"] == "blocked"
    assert (snapshot.current_phase, snapshot.human_required) == ("ONE", kind == "blocked-human")


def test_a_blocked_phase_gets_no_turn_before_its_dependency_is_complete(tmp_path):
    # TWO is listed first, so it is the serial choice, but it depends on ONE.
    launched, snapshot = _run(
        tmp_path, {"TWO": ("ONE",), "ONE": ()}, [("ONE", "blocked"), ("TWO", "blocked")]
    )
    assert launched == []
    assert set(snapshot.phases.values()) == {"blocked"}


def test_a_phase_refused_by_the_start_gate_runs_once_the_file_is_committed(tmp_path):
    repo, roadmap, plans = _make(tmp_path, {"ONE": (), "FOUR": ()}, [])
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "one.py").write_text("unfinished\n", encoding="utf-8")
    _record(repo, roadmap, "ONE", "blocked-human", dirty=("src/one.py",))
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans)
    assert launched == []
    assert snapshot.phases == {"ONE": "blocked", "FOUR": "blocked"}

    commit_fixture_paths(repo, "finish ONE", repo / "src" / "one.py")
    # ONE still needs a person and comes first, so FOUR waits too.
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans)
    assert (launched, snapshot.human_required) == ([], True)

    _record(repo, roadmap, "ONE", "complete")
    launched, snapshot = _loop(tmp_path, repo, roadmap, plans)
    assert launched == ["FOUR"]
    assert set(snapshot.phases.values()) == {"complete"}


def test_an_approval_that_was_cleared_does_not_stop_the_run_again(tmp_path):
    recorded = [("ONE", "blocked-human"), ("ONE", "reopened"), ("ONE", "blocked-bare")]
    launched, snapshot = _run(tmp_path, FAN_OUT, recorded)
    assert launched[0] == "ONE"
    assert set(snapshot.phases.values()) == {"complete"}


@pytest.mark.parametrize("status", [
    "blocked", "unknown", "executing", "executed", "awaiting_phase_closeout", "planned", "unplanned", None,
])
def test_only_a_complete_dependency_releases_its_dependents(tmp_path, status):
    # LATER depends on ONE directly from two waves back; LAST only through MID.
    roadmap = _write_roadmap(make_repo(tmp_path), {
        "ONE": (), "OTHER": (), "MID": ("ONE",), "FREE": ("OTHER",), "LATER": ("ONE", "FREE"), "LAST": ("MID",),
    })
    classifications = {"OTHER": "complete", "FREE": "complete", "MID": "complete"}
    if status is not None:
        classifications["ONE"] = status
    waves = tuple(iter_waves(roadmap))
    assert runner._dependency_complete_waves(roadmap, waves, classifications) == (
        ("ONE", "OTHER"), ("FREE",), ()
    )
    assert runner._dependency_complete_waves(roadmap, waves, {**classifications, "ONE": "complete"}) == waves


def test_selection_is_unchanged_without_a_blocked_phase(tmp_path):
    roadmap = _write_roadmap(make_repo(tmp_path), {
        "ONE": (), "FOUR": (), "TWO": ("ONE",), "FIVE": ("FOUR",), "SIX": ("TWO", "FOUR"), "SEVEN": ("FIVE",),
    })
    waves = tuple(iter_waves(roadmap))
    aliases = [alias for wave in waves for alias in wave]
    for statuses in itertools.product(("complete", "executing", None), repeat=len(aliases)):
        classifications = {alias: status for alias, status in zip(aliases, statuses) if status}
        filtered = runner._dependency_complete_waves(roadmap, waves, classifications)
        assert select_ready_phase_wave(filtered, classifications, "concurrent") == select_ready_phase_wave(
            waves, classifications, "concurrent")
