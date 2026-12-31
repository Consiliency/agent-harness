"""Each blocked phase keeps its own blocker (agent-harness#2738).

``reconcile`` used to keep one blocker for the whole roadmap, so an event of any other
phase cleared it and the next run started a repair on a phase that needed a person.

Nothing here launches a provider: the runner tests either stop at the blocked phase, where
the first step after the needs-a-person check is replaced by a failure, or replace the
launch with a function that writes one file.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import executor_availability, lane_wave_executor, runner
from phase_loop_runtime.cli import _reconcile_to_planned_command, main
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.launcher import AuthPreflightResult, LaunchResult
from phase_loop_runtime.models import EXECUTORS, LoopEvent, PromptBundle, StateSnapshot, utc_now
from phase_loop_runtime.provenance import event_provenance, snapshot_provenance
from phase_loop_runtime.reconcile import reconcile
from phase_loop_runtime.runtime_paths import phase_loop_stop_files
from phase_loop_runtime.state import load_state, write_state
from phase_loop_test_utils import (
    build_fake_automation_output,
    commit_fixture_paths,
    make_repo,
    write_named_roadmap,
    write_phase_plan,
)

PERSON = {
    "human_required": True,
    "blocker_class": "admin_approval",
    "blocker_summary": "An administrator must approve the release.",
    "required_human_inputs": ("approval from an administrator",),
    "access_attempts": ({"target": "release", "result": "denied"},),
}
NO_PERSON = {
    "human_required": False,
    "blocker_class": "repeated_verification_failure",
    "blocker_summary": "The phase verification failed twice.",
    "required_human_inputs": (),
    "access_attempts": ({"target": "tests", "result": "failed"},),
}
NONE = {
    "human_required": False,
    "blocker_class": None,
    "blocker_summary": None,
    "required_human_inputs": (),
    "access_attempts": (),
}


@pytest.fixture
def fixture(tmp_path: Path) -> tuple[Path, Path]:
    repo = make_repo(tmp_path)
    roadmap = write_named_roadmap(repo, (("ONE", "One"), ("TWO", "Two"), ("FOUR", "Four")))
    commit_fixture_paths(repo, "add roadmap", roadmap)
    return repo, roadmap


def _event(repo: Path, roadmap: Path, phase: str, status: str, blocker: dict | None = None, **fields) -> None:
    append_event(
        repo,
        LoopEvent(
            timestamp=fields.pop("timestamp", None) or utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action=fields.pop("action", "run"),
            status=status,
            model="fixture",
            reasoning_effort="medium",
            source="fixture",
            blocker=blocker,
            **{**event_provenance(roadmap, phase), **fields},
        ),
    )


def _save_blocked_one(repo: Path, roadmap: Path, blocker: dict = PERSON) -> StateSnapshot:
    """A saved state that is the only record of ONE's blocker."""
    snapshot = StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phases={"ONE": "blocked", "TWO": "unplanned", "FOUR": "unplanned"},
        current_phase="ONE",
        **blocker,
        **snapshot_provenance(roadmap),
    )
    write_state(repo, snapshot)
    return snapshot


def _reported(snapshot: StateSnapshot) -> dict:
    return {key: getattr(snapshot, key) for key in NONE}


@pytest.fixture
def no_repair(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("the runner went on to repair a phase that needs a person")

    for step in ("repair_precondition_for_snapshot", "_recover_verified_dirty_closeout", "launch_with_spec"):
        monkeypatch.setattr(runner, step, fail)


@pytest.mark.parametrize("blocker", [PERSON, NO_PERSON], ids=["person", "no_person"])
def test_another_phase_completing_keeps_the_blocker(fixture, blocker):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", blocker)
    _event(repo, roadmap, "FOUR", "complete")

    snapshot = reconcile(repo, roadmap)

    assert (snapshot.current_phase, snapshot.phases["ONE"], snapshot.phases["FOUR"]) == ("ONE", "blocked", "complete")
    assert _reported(snapshot) == blocker


def test_run_stops_for_a_person_after_another_phase_completes(fixture, no_repair):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", PERSON)
    _event(repo, roadmap, "FOUR", "complete")
    before = read_events(repo)

    snapshot, results = runner.run_loop(repo, roadmap, executor="codex")

    assert results == []
    assert (snapshot.current_phase, _reported(snapshot)) == ("ONE", PERSON)
    assert read_events(repo) == before


def test_only_the_later_blocked_phase_needs_a_person(fixture):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", NO_PERSON)
    _event(repo, roadmap, "FOUR", "blocked", PERSON)

    assert _reported(reconcile(repo, roadmap)) == NO_PERSON
    other = reconcile(repo, roadmap, blocker_for="FOUR")
    assert (other.current_phase, _reported(other)) == ("ONE", PERSON)

    _event(repo, roadmap, "ONE", "complete")
    snapshot = reconcile(repo, roadmap)
    assert (snapshot.current_phase, _reported(snapshot)) == ("FOUR", PERSON)


def test_named_phase_is_judged_by_its_own_blocker(fixture, no_repair, capsys):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", NO_PERSON)
    _event(repo, roadmap, "FOUR", "blocked", PERSON)

    _snapshot, results = runner.run_loop(repo, roadmap, phase="FOUR", executor="codex")

    assert results == []
    assert _reported(reconcile(repo, roadmap, blocker_for="FOUR")) == PERSON
    before = read_events(repo)
    args = argparse.Namespace(reason="try again", force=False, allow_dirty=False, recovery_mode=False)
    assert _reconcile_to_planned_command(
        repo=repo, roadmap=roadmap, phase="FOUR", args=args, topology={"clean": True}, as_json=False
    ) == 2
    assert "cannot recover sticky blocker admin_approval" in capsys.readouterr().err
    assert read_events(repo) == before


@pytest.mark.parametrize("status", ["executing", "awaiting_phase_closeout", "complete", "blocked"])
def test_the_same_phase_clears_its_own_blocker(fixture, status):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", PERSON)
    _event(repo, roadmap, "FOUR", "complete")
    _event(repo, roadmap, "ONE", status, action="manual")

    snapshot = reconcile(repo, roadmap)

    assert snapshot.phases["ONE"] == status
    assert _reported(snapshot) == NONE


def test_reopening_the_phase_clears_its_blocker(fixture):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", PERSON)
    _event(repo, roadmap, "FOUR", "complete")
    _event(repo, roadmap, "ONE", "planned", action="phase_reopen")

    assert _reported(reconcile(repo, roadmap)) == NONE


def test_a_saved_blocker_outlives_another_phases_event(fixture):
    repo, roadmap = fixture
    _save_blocked_one(repo, roadmap)
    _event(repo, roadmap, "FOUR", "complete")

    snapshot = reconcile(repo, roadmap)
    assert (snapshot.current_phase, _reported(snapshot)["blocker_class"]) == ("ONE", "admin_approval")
    assert snapshot.human_required is True

    # Saving and loading again changes nothing, and ONE's own event still clears it.
    write_state(repo, snapshot)
    assert reconcile(repo, roadmap).human_required is True
    _event(repo, roadmap, "ONE", "executing")
    assert _reported(reconcile(repo, roadmap)) == NONE


def test_a_saved_blocker_with_a_stale_phase_is_dropped(fixture):
    repo, roadmap = fixture
    saved = _save_blocked_one(repo, roadmap)
    write_state(repo, replace(saved, phase_sha256={**saved.phase_sha256, "ONE": "0" * 64}, roadmap_sha256="0" * 64))
    _event(repo, roadmap, "FOUR", "blocked", NO_PERSON)

    snapshot = reconcile(repo, roadmap)

    assert (snapshot.current_phase, _reported(snapshot)) == ("FOUR", NO_PERSON)


def test_self_clearing_one_phase_uncovers_the_next_phases_blocker(fixture):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", {**NO_PERSON, "blocker_class": "merge_conflict"})
    _event(repo, roadmap, "FOUR", "blocked", PERSON)

    snapshot = reconcile(repo, roadmap)

    assert any(w["reason"] == "blocker_precondition_self_cleared" for w in snapshot.ledger_warnings)
    assert (snapshot.current_phase, _reported(snapshot)) == ("FOUR", PERSON)


def test_a_plan_blocker_replaces_only_its_own_phases_blocker(fixture):
    repo, roadmap = fixture
    write_phase_plan(
        repo,
        "ONE",
        roadmap,
        body=(
            "```yaml\nautomation:\n  status: blocked\n  human_required: false\n"
            "  blocker_class: contract_bug\n  blocker_summary: the plan is incomplete\n```\n"
        ),
    )
    _event(repo, roadmap, "FOUR", "blocked", PERSON)

    snapshot = reconcile(repo, roadmap)

    assert (snapshot.current_phase, snapshot.human_required, snapshot.blocker_class) == ("ONE", False, "contract_bug")
    assert _reported(reconcile(repo, roadmap, blocker_for="FOUR")) == PERSON


def test_a_clean_plan_superseding_one_blocker_uncovers_the_next(fixture):
    repo, roadmap = fixture
    plan = write_phase_plan(
        repo,
        "ONE",
        roadmap,
        body=(
            "### SL-0 - ONE\n- **Owned files**: none\n\n"
            "```yaml\nautomation:\n  status: planned\n  human_required: false\n```\n"
        ),
    )
    commit_fixture_paths(repo, "add the plan", plan)
    _event(repo, roadmap, "ONE", "blocked", NO_PERSON)
    _event(repo, roadmap, "ONE", "planned", action="manual_repair", phase_sha256="stale")
    _event(repo, roadmap, "FOUR", "blocked", PERSON)

    snapshot = reconcile(repo, roadmap)

    assert any(w["reason"] == "clean_plan_superseded_nonhuman_blocker" for w in snapshot.ledger_warnings)
    assert (snapshot.phases["ONE"], snapshot.current_phase) == ("planned", "FOUR")
    assert _reported(snapshot) == PERSON


RECOVERED = {
    "completion_dirty_worktree": {"reason": "verified_dirty_closeout_recovery", "dirty_paths": []},
    "closeout": {"closeout_commit": "abc123", "closeout_action": "commit", "verification_status": "passed"},
    "terminal_summary": {"terminal_status": "complete", "verification_status": "passed", "dirty_paths": []},
}


def _supersede_one(repo: Path, roadmap: Path, how: str) -> str:
    """Record a blocker on ONE that ``reconcile`` clears itself. Returns the warning it gives."""
    if how == "clean_plan":
        plan = write_phase_plan(
            repo, "ONE", roadmap,
            body=(
                "### SL-0 - ONE\n- **Owned files**: `src/one.py`\n\n"
                "```yaml\nautomation:\n  status: planned\n  human_required: false\n```\n"
            ),
        )
        commit_fixture_paths(repo, "add a clean plan", plan)
        _event(repo, roadmap, "ONE", "blocked", NO_PERSON, timestamp="2026-01-01T00:00:01Z")
        _event(
            repo, roadmap, "ONE", "planned", action="manual_repair", phase_sha256="stale",
            timestamp="2026-01-01T00:00:02Z",
        )
        return "clean_plan_superseded_nonhuman_blocker"
    if how == "verified_closeout":
        _event(repo, roadmap, "ONE", "blocked", NO_PERSON, metadata=RECOVERED, timestamp="2026-01-01T00:00:01Z")
        return "clean_verified_dirty_closeout_recovery_superseded_nonhuman_blocker"
    if how == "manual_repair":
        repair = {"clears_blocker": True, "closeout_commit": "abc123", "verification_status": "passed"}
        _event(
            repo, roadmap, "ONE", "complete", action="manual_repair", metadata={"manual_repair": repair},
            timestamp="2026-01-01T00:00:01Z",
        )
        late = {**NO_PERSON, "blocker_summary": "The run did not emit a valid shared automation closeout."}
        _event(repo, roadmap, "ONE", "blocked", late, timestamp="2026-01-01T00:00:02Z")
        return "clean_manual_repair_superseded_nonhuman_blocker"
    _event(
        repo, roadmap, "ONE", "blocked", {**NO_PERSON, "blocker_class": "merge_conflict"},
        timestamp="2026-01-01T00:00:01Z",
    )
    return "blocker_precondition_self_cleared"


@pytest.mark.parametrize("how", ["clean_plan", "verified_closeout", "manual_repair", "self_cleared"])
def test_the_next_current_phase_brings_its_own_paths_and_summaries(fixture, how):
    repo, roadmap = fixture
    reason = _supersede_one(repo, roadmap, how)
    summary = {
        "terminal_status": "complete", "verification_status": "passed", "next_action": "close out FOUR",
        "dirty_paths": ["src/four.py"], "phase_owned_dirty_paths": ["src/four.py"], "phase_owned_dirty": True,
    }
    refused = {"closeout_action": "commit_refused", "closeout_refusal_reason": "fixture"}
    _event(
        repo, roadmap, "FOUR", "awaiting_phase_closeout",
        metadata={"terminal_summary": summary, "closeout": refused}, timestamp="2026-01-01T00:00:03Z",
    )

    snapshot = reconcile(repo, roadmap)

    assert reason in [warning["reason"] for warning in snapshot.ledger_warnings]
    assert (snapshot.current_phase, _reported(snapshot)) == ("FOUR", NONE)
    assert (snapshot.dirty_paths, snapshot.phase_owned_dirty_paths) == (("src/four.py",), ("src/four.py",))
    assert (snapshot.phase_owned_dirty, snapshot.closeout_terminal_status) == (True, "complete")
    assert (snapshot.terminal_summary["phase"], snapshot.terminal_summary["next_action"]) == ("FOUR", "close out FOUR")
    assert snapshot.closeout_summary == refused


@pytest.mark.parametrize("how", ["clean_plan", "self_cleared"])
def test_a_cleared_phase_that_stays_current_reports_no_old_paths(fixture, how):
    repo, roadmap = fixture
    _supersede_one(repo, roadmap, how)
    _event(
        repo, roadmap, "ONE", "blocked", NO_PERSON if how == "clean_plan" else {**NO_PERSON, "blocker_class": "merge_conflict"},
        metadata={"terminal_summary": {"terminal_status": "blocked", "dirty_paths": ["src/one.py"]}},
        timestamp="2026-01-01T00:00:01Z",
        action="execute",
    )
    if how == "clean_plan":
        _event(
            repo, roadmap, "ONE", "planned", action="manual_repair", phase_sha256="stale",
            timestamp="2026-01-01T00:00:04Z",
        )

    snapshot = reconcile(repo, roadmap)

    assert snapshot.phases["ONE"] == ("planned" if how == "clean_plan" else "unplanned")
    assert (_reported(snapshot), snapshot.dirty_paths, snapshot.terminal_summary) == (NONE, (), None)


def test_an_operator_stop_keeps_the_blocker(fixture, no_repair):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", PERSON)
    stop = phase_loop_stop_files(repo)[0]
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("{}", encoding="utf-8")

    stopped, _results = runner.run_loop(repo, roadmap, executor="codex")
    stop.unlink()

    note = read_events(repo)[-1]
    assert (note["phase"], note["action"], note["status"], note.get("blocker")) == ("ONE", "operator_halt", "blocked", None)
    assert _reported(stopped) == PERSON
    snapshot, results = runner.run_loop(repo, roadmap, executor="codex")
    assert (results, _reported(snapshot)) == ([], PERSON)


@pytest.mark.parametrize(
    "action",
    ["coordinator.worker_completed", "coordinator.phase_completed", "coordinator.concurrent_parent_reduction"],
)
def test_a_coordinator_event_keeps_the_blocker(fixture, action):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", PERSON)
    _event(repo, roadmap, "ONE", "blocked", action=action)

    assert _reported(reconcile(repo, roadmap)) == PERSON


def test_run_with_max_phases_keeps_the_blocker(fixture, no_repair):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", PERSON)

    snapshot, results = runner.run_loop(repo, roadmap, executor="codex", max_phases=1, max_phases_explicit=True)

    note = read_events(repo)[-1]
    assert (note["phase"], note["status"], list(note["metadata"])) == ("ONE", "blocked", ["max_phases_hint"])
    assert (results, _reported(snapshot)) == ([], PERSON)


def test_a_dry_run_keeps_the_blocker(fixture):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", NO_PERSON)
    _event(repo, roadmap, "ONE", "blocked", metadata={"dry_run_only": True})

    assert _reported(reconcile(repo, roadmap)) == NO_PERSON


@pytest.mark.parametrize("order", [("ONE", "FOUR"), ("FOUR", "ONE")], ids="-then-".join)
@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
def test_a_named_phases_stop_is_reported_but_not_saved(fixture, no_repair, capsys, order, as_json):
    repo, roadmap = fixture
    for phase in order:
        _event(repo, roadmap, phase, "blocked", PERSON if phase == "FOUR" else None)
    capsys.readouterr()

    code = main(
        ["run", "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "FOUR", "--executor", "codex"]
        + (["--json"] if as_json else [])
    )

    out = capsys.readouterr().out
    assert code == 5
    if as_json:
        payload = json.loads(out)
        assert (payload["current_phase"], payload["human_required"]) == ("ONE", False)
        assert payload["requested_phase_blocker"] == {
            "phase": "FOUR",
            **{key: value for key, value in PERSON.items() if key != "access_attempts"},
            "required_human_inputs": list(PERSON["required_human_inputs"]),
        }
    else:
        assert "Human required for FOUR: admin_approval" in out
    saved = load_state(repo)
    assert (saved.current_phase, _reported(saved)) == ("ONE", NONE)


@pytest.mark.parametrize("command", ["run", "dry-run"])
@pytest.mark.parametrize("named", ["FOUR", "ONE", None])
def test_the_exit_code_judges_the_named_phase(two_phases, capsys, command, named):
    """ONE is blocked and FOUR is fine: only a run that names FOUR succeeds."""
    _event(two_phases.repo, two_phases.roadmap, "ONE", "blocked", PERSON, timestamp="2026-01-01T00:00:01Z")
    argv = [command, "--repo", str(two_phases.repo), "--roadmap", str(two_phases.roadmap), "--executor", "codex"]
    argv += ["--closeout-mode", "commit", "--json"] + (["--phase", named] if named else [])
    capsys.readouterr()

    code = main(argv)

    payload = json.loads(capsys.readouterr().out)
    assert (payload["current_phase"], payload["phases"]["ONE"]) == ("ONE", "blocked")
    assert payload["phases"]["FOUR"] == ("complete" if (command, named) == ("run", "FOUR") else "planned")
    assert code == (0 if named == "FOUR" else 5)


@pytest.mark.parametrize("blocker", [NO_PERSON, None], ids=["no_person", "no_blocker"])
def test_a_named_blocked_phase_that_needs_no_person_still_exits_5(fixture, capsys, monkeypatch, blocker):
    repo, roadmap = fixture
    _event(repo, roadmap, "ONE", "blocked", PERSON, timestamp="2026-01-01T00:00:01Z")
    _event(repo, roadmap, "FOUR", "blocked", blocker, timestamp="2026-01-01T00:00:02Z")
    monkeypatch.setattr(runner, "launch_with_spec", lambda *_a, **_k: pytest.fail("launched"))
    capsys.readouterr()

    code = main(["run", "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "FOUR", "--executor", "codex", "--json"])

    payload = json.loads(capsys.readouterr().out)
    assert (payload["current_phase"], payload["phases"]["FOUR"]) == ("ONE", "blocked")
    assert "requested_phase_blocker" not in payload
    assert code == 5


def test_a_named_phase_is_read_with_its_own_paths_and_summary(fixture):
    repo, roadmap = fixture

    def blocked(phase: str, path: str | None) -> None:
        dirty = {"dirty_paths": [path], "phase_owned_dirty_paths": [path], "phase_owned_dirty": True} if path else {}
        summary = {"terminal_status": "blocked", "next_action": f"repair {phase}", **dirty}
        _event(repo, roadmap, phase, "blocked", NO_PERSON, metadata={"terminal_summary": summary} if path else None)

    blocked("ONE", "one.py")
    blocked("TWO", None)
    blocked("FOUR", "four.py")

    current = reconcile(repo, roadmap)
    assert (current.dirty_paths, current.terminal_summary["phase"]) == (("one.py",), "ONE")
    four = reconcile(repo, roadmap, blocker_for="FOUR")
    assert (four.current_phase, four.dirty_paths, four.phase_owned_dirty_paths) == ("ONE", ("four.py",), ("four.py",))
    assert (four.terminal_summary["phase"], four.terminal_summary["next_action"]) == ("FOUR", "repair FOUR")
    context, missing = runner._build_repair_context(repo, "FOUR", repo / "plan.md", four)
    assert (missing, context["dirty_paths"]) == ([], ["four.py"])
    # Nothing recorded for TWO: nothing is borrowed from ONE or FOUR.
    two = reconcile(repo, roadmap, blocker_for="TWO")
    assert (two.dirty_paths, two.phase_owned_dirty, two.terminal_summary, two.closeout_summary) == ((), False, None, None)


def test_a_named_phase_that_was_just_cleared_reports_nothing(fixture):
    repo, roadmap = fixture
    summary = {"terminal_status": "blocked", "dirty_paths": ["one.py"], "phase_owned_dirty": True}
    _event(
        repo, roadmap, "ONE", "blocked", {**NO_PERSON, "blocker_class": "merge_conflict"},
        metadata={"terminal_summary": summary},
    )
    _event(repo, roadmap, "FOUR", "blocked", PERSON)

    one = reconcile(repo, roadmap, blocker_for="ONE")

    assert one.phases["ONE"] == "unplanned"
    assert (_reported(one), one.dirty_paths, one.terminal_summary) == (NONE, (), None)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def two_phases(fixture, monkeypatch):
    """ONE and FOUR each own one tracked file; a launch writes the launched phase's file."""
    repo, roadmap = fixture
    owned = {phase: f"src/{phase.lower()}.py" for phase in ("ONE", "FOUR")}
    plans = {phase: write_phase_plan(repo, phase, roadmap, owned_files=(path,)) for phase, path in owned.items()}
    (repo / "src").mkdir()
    for path in owned.values():
        (repo / path).write_text("start\n", encoding="utf-8")
    commit_fixture_paths(repo, "add plans", *plans.values(), *(repo / path for path in owned.values()))
    _git(repo, "checkout", "-q", "-b", "work")
    launched: list[str] = []

    def launch(spec, **_kwargs):
        prompt = spec.prompt_bundle.render_prompt()
        phase = next(item for item, plan in plans.items() if plan.name in prompt)
        launched.append(phase)
        (repo / owned[phase]).write_text(f"{phase} done\n", encoding="utf-8")
        output = build_fake_automation_output(
            status="complete", verification_status="passed", artifact=str(plans[phase]), artifact_state="tracked"
        )
        return LaunchResult(command=spec.command, returncode=0, executor=spec.executor, output=output)

    monkeypatch.setattr(runner, "launch_with_spec", launch)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *_a, **_k: AuthPreflightResult(ok=True, metadata={}))
    monkeypatch.setattr(
        executor_availability, "_run_probe", lambda command: subprocess.CompletedProcess(command, 1, "", "")
    )
    monkeypatch.setattr("phase_loop_runtime.injection._resolve_pack_skill_dirs", lambda *_a, **_k: {})

    def record(phase: str, status: str, *, dirty: bool, **metadata) -> None:
        path = owned[phase]
        if dirty:
            (repo / path).write_text(f"{phase} unfinished\n", encoding="utf-8")
        summary = {
            "terminal_status": "blocked" if status == "blocked" else "complete",
            "verification_status": "not_run",
            "next_action": f"continue {phase}",
            "dirty_paths": [path],
            "phase_owned_dirty_paths": [path],
            "phase_owned_dirty": True,
        }
        blocker = {**NO_PERSON, "blocker_class": "dirty_worktree_conflict"} if status == "blocked" else None
        _event(repo, roadmap, phase, status, blocker, metadata={"terminal_summary": summary, **metadata})

    def run(phase: str | None = None, **options) -> tuple[list[str], dict, list[str], list[str]]:
        """What the run launched, the phase statuses, the committed files and the dirty files."""
        launched.clear()
        before = _git(repo, "rev-parse", "HEAD").strip()
        snapshot, _results = runner.run_loop(
            repo, roadmap, phase=phase, closeout_mode="commit", executor="codex",
            disabled_executors=tuple(item for item in EXECUTORS if item != "codex"), **options,
        )
        return (
            list(launched),
            {item: snapshot.phases[item] for item in owned},
            _git(repo, "diff", "--name-only", before, "HEAD").split(),
            _git(repo, "diff", "--name-only").split(),
        )

    return SimpleNamespace(repo=repo, roadmap=roadmap, plans=plans, record=record, run=run)


VERIFIED = {
    "child_automation": {
        "automation_status": "blocked",
        "automation_verification_status": "passed",
        "automation_blocker_class": "dirty_worktree_conflict",
    }
}


@pytest.mark.parametrize(
    ("status", "metadata", "launches"),
    [("blocked", {}, ["FOUR"]), ("blocked", VERIFIED, []), ("awaiting_phase_closeout", {}, [])],
    ids=["repair", "recovery", "pending_closeout"],
)
def test_a_named_phase_is_closed_out_with_its_own_file(two_phases, status, metadata, launches):
    two_phases.record("ONE", "blocked", dirty=False)
    two_phases.record("FOUR", status, dirty=True, **metadata)

    assert two_phases.run("FOUR") == (launches, {"ONE": "blocked", "FOUR": "complete"}, ["src/four.py"], [])
    assert two_phases.run() == (["ONE"], {"ONE": "complete", "FOUR": "complete"}, ["src/one.py"], [])


def test_a_named_closeout_leaves_the_other_phases_dirty_file(two_phases):
    two_phases.record("ONE", "blocked", dirty=True)
    two_phases.record("FOUR", "awaiting_phase_closeout", dirty=True)

    named = two_phases.run("FOUR", allow_cross_phase_dirty_reason="reviewed")

    assert named == ([], {"ONE": "blocked", "FOUR": "complete"}, ["src/four.py"], ["src/one.py"])
    assert (two_phases.repo / "src/one.py").read_text(encoding="utf-8") == "ONE unfinished\n"
    assert two_phases.run() == (["ONE"], {"ONE": "complete", "FOUR": "complete"}, ["src/one.py"], [])


@pytest.mark.parametrize("bypass", [None, "reviewed"], ids=["start_gate", "bypassed"])
def test_a_named_repair_commits_nothing_beside_another_phases_dirty_file(two_phases, bypass):
    two_phases.record("ONE", "blocked", dirty=True)
    two_phases.record("FOUR", "blocked", dirty=True)

    launched, phases, committed, dirty = two_phases.run("FOUR", allow_cross_phase_dirty_reason=bypass)

    assert launched == (["FOUR"] if bypass else [])
    assert (phases, committed) == ({"ONE": "blocked", "FOUR": "blocked"}, [])
    assert dirty == ["src/four.py", "src/one.py"]
    assert (two_phases.repo / "src/one.py").read_text(encoding="utf-8") == "ONE unfinished\n"


@pytest.mark.parametrize("how", ["clean_plan", "verified_closeout"])
def test_a_phase_that_becomes_current_is_closed_out_with_its_own_file(two_phases, how):
    """FOUR's verified file is already committed, so its closeout has nothing left to commit."""
    repo, roadmap = two_phases.repo, two_phases.roadmap
    _supersede_one(repo, roadmap, how)
    two_phases.record("FOUR", "awaiting_phase_closeout", dirty=True)
    commit_fixture_paths(repo, "commit FOUR's work", repo / "src/four.py")

    launched, phases, _committed, _dirty = two_phases.run()

    closeouts = [event["metadata"]["closeout"] for event in read_events(repo)
                 if event["phase"] == "FOUR" and "closeout" in (event.get("metadata") or {})]
    assert (launched, phases["FOUR"]) == ([], "complete")
    assert [closeout["closeout_action"] for closeout in closeouts] == ["noop_already_committed"]


def test_a_named_phases_lanes_are_closed_out_with_its_own_file(two_phases, monkeypatch):
    two_phases.record("ONE", "blocked", dirty=False)

    def lanes(**_kwargs):
        (two_phases.repo / "src/four.py").write_text("FOUR done\n", encoding="utf-8")
        return lane_wave_executor.LaneExecutionResult("complete", "accepted", {})

    monkeypatch.setattr(lane_wave_executor, "execute_lane_waves", lanes)
    monkeypatch.setattr(runner, "build_prompt", lambda *_a, **_k: PromptBundle("fake", "fixture", "context_file"))
    monkeypatch.setattr(runner, "_run_execute_verification", lambda **_k: {"ok": True})

    named = two_phases.run(
        "FOUR", lane_scheduler_mode="concurrent", max_parallel_lanes=2, lane_memory_budget_bytes=1
    )

    assert named == ([], {"ONE": "blocked", "FOUR": "complete"}, ["src/four.py"], [])
