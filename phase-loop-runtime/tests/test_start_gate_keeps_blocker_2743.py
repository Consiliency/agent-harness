"""A start-gate refusal keeps the refused phase's blocker and names the real owner (agent-harness#2743).

The gate refuses to start a phase beside another phase's dirty file. Its event used to
replace a blocker that needs a person, and to list the other phase's file under the refused
phase, so two phases could refuse each other over one file.

Launches are replaced by a function that writes the launched phase's file.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import executor_availability, lane_capacity, lane_wave_executor, runner
from phase_loop_runtime.cli import main
from phase_loop_runtime.dispatch_lock import DispatchLock
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.launcher import AuthPreflightResult, LaunchResult
from phase_loop_runtime.models import EXECUTORS, LoopEvent, utc_now
from phase_loop_runtime.observability import build_terminal_summary
from phase_loop_runtime.provenance import event_provenance
from phase_loop_runtime.reconcile import reconcile
from phase_loop_test_utils import (
    build_fake_automation_output,
    commit_fixture_paths,
    make_repo,
    write_named_roadmap,
    write_phase_plan,
)

PHASES = ("ONE", "TWO", "FOUR")
OWNED = {phase: f"src/{phase.lower()}.py" for phase in PHASES}
PERSON = {
    "human_required": True,
    "blocker_class": "admin_approval",
    "blocker_summary": "An administrator must approve the release.",
    "required_human_inputs": ("approval from an administrator",),
    "access_attempts": (),
}
NO_PERSON = {**PERSON, "human_required": False, "blocker_class": "dirty_worktree_conflict", "required_human_inputs": ()}
OTHERS = tuple(item for item in EXECUTORS if item != "codex")


@pytest.fixture
def loop(tmp_path: Path, monkeypatch):
    repo = make_repo(tmp_path)
    roadmap = write_named_roadmap(repo, tuple((phase, phase.title()) for phase in PHASES))
    plans = {phase: write_phase_plan(repo, phase, roadmap, owned_files=(OWNED[phase],)) for phase in PHASES}
    (repo / "src").mkdir()
    for path in OWNED.values():
        (repo / path).write_text("start\n", encoding="utf-8")
    commit_fixture_paths(repo, "add plans", roadmap, *plans.values(), *(repo / path for path in OWNED.values()))

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout

    git("checkout", "-q", "-b", "work")
    launched: list[str] = []

    def launch(spec, **_kwargs):
        prompt = spec.prompt_bundle.render_prompt()
        phase = next(item for item, plan in plans.items() if plan.name in prompt)
        launched.append(phase)
        (repo / OWNED[phase]).write_text(f"{phase} done\n", encoding="utf-8")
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

    def record(phase: str, blocker: dict | None, *, dirty: str | None = None, status: str = "blocked", **fields) -> None:
        if dirty:
            (repo / dirty).write_text(f"{phase} unfinished\n", encoding="utf-8")
        owned = (dirty,) if dirty else ()
        summary = build_terminal_summary(
            terminal_status=status, terminal_blocker=None, verification_status="not_run",
            next_action=f"continue {phase}", dirty_paths=owned, phase_owned_dirty=bool(dirty),
            phase_owned_dirty_paths=owned,
        )
        values = {"action": "run", "metadata": {"terminal_summary": summary}, **fields}
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=phase, status=status,
                model="fixture", reasoning_effort="medium", source="fixture", blocker=blocker,
                **values, **event_provenance(roadmap, phase),
            ),
        )

    def old_refusal(phase: str, owner: str, path: str) -> None:
        """The event as the runtime wrote it before this change."""
        gate = {"status": "refused", "offending_phase": owner, "overlapping_dirty_paths": [path]}
        summary = {
            "terminal_status": "blocked", "dirty_paths": [path],
            "phase_owned_dirty_paths": [], "previous_phase_owned_paths": [path],
        }
        record(phase, NO_PERSON, action="start_gate_refused", metadata={"start_gate": gate, "terminal_summary": summary})

    def run(phase: str | None = None, **options) -> list[str]:
        launched.clear()
        options = {"closeout_mode": "commit", "executor": "codex", "disabled_executors": OTHERS, **options}
        runner.run_loop(repo, roadmap, phase=phase, **options)
        return list(launched)

    def needs(phase: str) -> tuple[bool, str | None]:
        snapshot = reconcile(repo, roadmap, blocker_for=phase)
        return snapshot.human_required, snapshot.blocker_class

    def refused() -> tuple[str, str, list[str]] | None:
        """The refused phase, the phase named as owner and its paths, if the last event is a refusal."""
        event = read_events(repo)[-1]
        if event["action"] != "start_gate_refused":
            return None
        gate = event["metadata"]["start_gate"]
        return event["phase"], gate["offending_phase"], gate["overlapping_dirty_paths"]

    return SimpleNamespace(
        repo=repo, roadmap=roadmap, git=git, record=record, old_refusal=old_refusal,
        run=run, needs=needs, refused=refused,
    )


def test_the_blocker_outlives_another_phases_dirty_file(loop):
    """The sequence in the issue."""
    loop.record("ONE", PERSON)
    loop.record("FOUR", NO_PERSON, dirty=OWNED["FOUR"])
    before = read_events(loop.repo)

    assert loop.run() == []
    assert (loop.needs("ONE"), read_events(loop.repo)) == ((True, "admin_approval"), before)

    loop.git("commit", "-qm", "by hand", OWNED["FOUR"])
    assert loop.run() == []
    assert loop.needs("ONE") == (True, "admin_approval")


@pytest.mark.parametrize("phase", [None, "FOUR"], ids=["run", "run_named"])
@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
def test_the_stop_is_reported(loop, capsys, phase, as_json):
    stopped, dirty = ("FOUR", "ONE") if phase else ("ONE", "FOUR")
    loop.record(dirty, NO_PERSON, dirty=OWNED[dirty])
    loop.record(stopped, PERSON)
    capsys.readouterr()

    code = main(
        ["run", "--repo", str(loop.repo), "--roadmap", str(loop.roadmap), "--executor", "codex"]
        + (["--phase", phase] if phase else [])
        + (["--json"] if as_json else [])
    )

    captured = capsys.readouterr()
    out, err = captured.out, captured.err
    assert code == 5
    assert f"{stopped} also cannot start while {dirty} owns dirty path(s): {OWNED[dirty]}" in err
    if not as_json:
        assert f"Human required{f' for {phase}' if phase else ''}: admin_approval" in out
    else:
        payload = json.loads(out)
        reported = payload["requested_phase_blocker"] if phase else payload
        assert (reported["human_required"], reported["blocker_class"]) == (True, "admin_approval")
    assert loop.needs(stopped) == (True, "admin_approval")


def test_one_dirty_phase_does_not_cause_mutual_refusals(loop):
    loop.record("ONE", NO_PERSON)
    loop.record("FOUR", NO_PERSON, dirty=OWNED["FOUR"])

    assert (loop.run(), loop.refused()) == ([], ("ONE", "FOUR", [OWNED["FOUR"]]))
    summary = read_events(loop.repo)[-1]["metadata"]["terminal_summary"]
    assert (summary["previous_phase_owned_paths"], summary["unowned_dirty_paths"]) == ([], [OWNED["FOUR"]])

    assert loop.run("FOUR") == ["FOUR"]
    assert loop.run("ONE") == ["ONE"]
    assert loop.git("status", "--porcelain", "src") == ""


def test_two_dirty_phases_finish_once_one_file_is_committed(loop):
    loop.record("ONE", NO_PERSON, dirty=OWNED["ONE"])
    loop.record("FOUR", NO_PERSON, dirty=OWNED["FOUR"])

    assert (loop.run("FOUR"), loop.refused()) == ([], ("FOUR", "ONE", [OWNED["ONE"]]))
    assert (loop.run("ONE"), loop.refused()) == ([], ("ONE", "FOUR", [OWNED["FOUR"]]))

    loop.git("commit", "-qm", "by hand", OWNED["FOUR"])
    assert loop.run("ONE") == ["ONE"]
    assert loop.run("FOUR") == ["FOUR"]


def test_a_refused_phase_still_protects_its_own_dirty_file(loop):
    """FOUR's refusal is newer than FOUR's own record and used to hide it."""
    loop.record("ONE", NO_PERSON, dirty=OWNED["ONE"])
    loop.record("FOUR", NO_PERSON, dirty=OWNED["FOUR"])
    loop.run("FOUR")
    loop.git("commit", "-qm", "by hand", OWNED["ONE"])

    assert (loop.run("ONE"), loop.refused()) == ([], ("ONE", "FOUR", [OWNED["FOUR"]]))


@pytest.mark.parametrize("newer", ["none", "blank_record", "old_records", "notes"])
def test_the_gate_still_refuses_after_a_refusal(loop, newer):
    """TWO must not start beside ONE's file, also when ONE's own record is hard to find."""
    loop.record("ONE", NO_PERSON, dirty=OWNED["ONE"])
    if newer == "old_records":
        for _ in range(30):
            loop.record("TWO", None, status="planned", metadata={})
    if newer != "notes":
        loop.run("FOUR")
    if newer == "blank_record":
        loop.record("ONE", NO_PERSON)
    elif newer == "old_records":
        for _ in range(30):
            loop.record("TWO", None, status="planned", metadata={})
    elif newer == "notes":
        for _ in range(60):
            loop.record("ONE", None, action="run", metadata={"max_phases_hint": {"status": "emitted"}})

    assert (loop.run("TWO"), loop.refused()) == ([], ("TWO", "ONE", [OWNED["ONE"]]))


@pytest.mark.parametrize("refusal", ["second_runner", "rotation"])
def test_a_run_that_never_started_does_not_hide_a_dirty_file(loop, refusal):
    """FOUR's stop records nothing, so only ONE's own record protects ONE's file."""
    loop.record("ONE", NO_PERSON, dirty=OWNED["ONE"])
    loop.record("FOUR", PERSON)
    assert loop.run("FOUR") == []
    if refusal == "second_runner":
        with DispatchLock(loop.repo, loop.roadmap, caller_run_id="other").acquire():
            assert loop.run("ONE") == []
    else:
        assert loop.run("ONE", rotate_executors="nobody") == []
    event = read_events(loop.repo)[-1]
    assert (event["phase"], event["metadata"]["terminal_summary"]["phase_owned_dirty_paths"]) == ("ONE", [])

    assert (loop.run("TWO"), loop.refused()) == ([], ("TWO", "ONE", [OWNED["ONE"]]))


def test_lanes_that_ran_are_not_a_refusal(loop):
    """They can fail with the reason of a refused start, but that event has a terminal summary."""
    loop.record("ONE", PERSON)
    summary = {"terminal_status": "blocked", "phase_owned_dirty_paths": []}
    lanes = {"lane_scheduler": {"reason": "lane_recovery_required"}, "terminal_summary": summary}
    loop.record("ONE", {**NO_PERSON, "blocker_class": "contract_bug"}, metadata=lanes)
    assert loop.needs("ONE") == (False, "contract_bug")


def test_an_old_ledger_gets_its_blocker_and_owners_back(loop):
    loop.record("ONE", PERSON)
    loop.record("FOUR", NO_PERSON, dirty=OWNED["FOUR"])
    loop.old_refusal("ONE", "FOUR", OWNED["FOUR"])
    loop.old_refusal("TWO", "ONE", OWNED["FOUR"])
    loop.old_refusal("FOUR", "ONE", OWNED["FOUR"])

    assert loop.needs("ONE") == (True, "admin_approval")
    assert (loop.run("TWO"), loop.refused()) == ([], ("TWO", "FOUR", [OWNED["FOUR"]]))
    assert loop.run("FOUR") == ["FOUR"]
    assert (loop.run(), loop.needs("ONE")) == ([], (True, "admin_approval"))

    # A person's decision, and any later outcome of the phase, still replaces the blocker.
    loop.record("ONE", None, status="planned", action="phase_reopen", metadata={})
    assert loop.needs("ONE") == (False, None)


@pytest.mark.parametrize(
    "metadata",
    [
        {"dispatch_lock": {"status": "blocked"}},
        {"rotation": {"status": "blocked", "reason": "invalid_rotation_options"}},
        {"lane_scheduler": {"reason": "lane_recovery_required"}},
    ],
    ids=lambda value: next(iter(value)),
)
def test_other_refusals_before_a_launch_keep_the_blocker(loop, metadata):
    loop.record("ONE", PERSON)
    loop.record("ONE", {**NO_PERSON, "blocker_class": "contract_bug"}, metadata=metadata)
    assert loop.needs("ONE") == (True, "admin_approval")

    # The same refusal is still recorded for a phase that needs no person, and a real outcome counts.
    loop.record("FOUR", NO_PERSON)
    loop.record("FOUR", {**NO_PERSON, "blocker_class": "contract_bug"}, metadata=metadata)
    assert loop.needs("FOUR") == (False, "contract_bug")
    loop.record("ONE", {**NO_PERSON, "blocker_class": "contract_bug"})
    assert loop.needs("ONE") == (False, "contract_bug")


def test_invalid_rotation_options_keep_the_blocker(loop):
    loop.record("ONE", PERSON)

    snapshot, _results = runner.run_loop(loop.repo, loop.roadmap, executor="codex", rotate_executors="nobody")

    assert snapshot.blocker_class == "contract_bug"
    assert loop.run() == []
    assert loop.needs("ONE") == (True, "admin_approval")


def lanes(monkeypatch, status: str, reason: str, change=None, metadata=None) -> None:
    """ONE's lanes end with this result. Other phases launch as a whole."""

    def execute(*, phase, **_kwargs):
        if phase != "ONE":
            return lane_wave_executor.LaneExecutionResult("serial", "off", {})
        if change:
            change()
        return lane_wave_executor.LaneExecutionResult(status, reason, metadata or {})

    monkeypatch.setattr(lane_wave_executor, "execute_lane_waves", execute)
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda ceiling, budget: lane_capacity.LaneCapacity(ceiling, 2, "available", budget),
    )


def last_lane_reason(loop) -> str | None:
    event = read_events(loop.repo)[-1]
    return event["metadata"].get("lane_scheduler", {}).get("reason") if event["phase"] == "ONE" else None


@pytest.mark.parametrize("reason", ["lane_recovery_required", "lane_transport_refused"])
def test_failed_lanes_keep_the_dirty_file(loop, monkeypatch, reason):
    """agent-harness#2749: the lane summary had no paths, so it hid ONE's older record."""
    lanes(monkeypatch, "blocked", reason)
    loop.record("ONE", NO_PERSON, dirty=OWNED["ONE"])
    assert (loop.run("ONE"), last_lane_reason(loop)) == ([], reason)
    assert loop.needs("ONE") == (False, "contract_bug")

    assert (loop.run("TWO"), loop.refused()) == ([], ("TWO", "ONE", [OWNED["ONE"]]))
    assert loop.needs("ONE") == (False, "contract_bug")


def test_a_refused_lane_is_named_with_the_place_of_its_work(loop, monkeypatch):
    lanes(monkeypatch, "blocked", "lane_transport_refused", metadata={"lanes": {
        "SL-0": {"status": "complete", "worktree": "/trees/0"},
        "SL-1": {"status": "blocked", "worktree": "/trees/1", "transport": {"reason": "Git ignores src/x.log"}},
    }})
    assert loop.run("ONE") == []
    assert read_events(loop.repo)[-1]["blocker"]["blocker_summary"] == (
        "lane_transport_refused: Git ignores src/x.log. The work is kept in /trees/1")


def test_finished_lanes_keep_the_dirty_file(loop, monkeypatch):
    lanes(
        monkeypatch, "complete", "all_lanes_complete",
        lambda: (loop.repo / OWNED["ONE"]).write_text("ONE done\n", encoding="utf-8"),
    )
    assert (loop.run("ONE", closeout_mode="manual"), last_lane_reason(loop)) == ([], "all_lanes_complete")
    event = read_events(loop.repo)[-1]
    assert event["status"] == "awaiting_phase_closeout"
    assert event["metadata"]["completion_dirty_worktree"]["phase_owned_dirty_paths"] == [OWNED["ONE"]]

    assert (loop.run("TWO"), loop.refused()) == ([], ("TWO", "ONE", [OWNED["ONE"]]))


@pytest.mark.parametrize("shared", ["roadmap", "manifest"])
def test_failed_lanes_do_not_hold_a_file_every_phase_owns(loop, monkeypatch, shared):
    if shared == "roadmap":
        path = loop.roadmap
        path.chmod(0o755)  # Dirty for git, with the content the plans were made for.
    else:
        path = loop.repo / "plans" / "manifest.json"
        assert not path.exists()
        path.write_text("{}\n", encoding="utf-8")
    name = path.relative_to(loop.repo).as_posix()
    lanes(monkeypatch, "blocked", "lane_recovery_required")
    assert (loop.run("ONE"), last_lane_reason(loop)) == ([], "lane_recovery_required")
    assert name in read_events(loop.repo)[-1]["metadata"]["terminal_summary"]["dirty_paths"]

    assert loop.run("TWO") == ["TWO"]


@pytest.mark.parametrize("refused", ["TWO", "ONE"])
def test_refusals_do_not_push_out_the_owner(loop, refused):
    """agent-harness#2749: a retry script can be refused more often than the gate looks back."""
    loop.record("ONE", NO_PERSON, dirty=OWNED["ONE"])
    for _ in range(50):
        if refused == "TWO":
            loop.old_refusal("TWO", "ONE", OWNED["ONE"])
        else:
            loop.record("ONE", NO_PERSON, metadata={"rotation": {"reason": "invalid_rotation_options"}})

    assert (loop.run("TWO"), loop.refused()) == ([], ("TWO", "ONE", [OWNED["ONE"]]))


def test_the_gate_still_looks_back_a_limited_way(loop):
    loop.record("ONE", NO_PERSON, dirty=OWNED["ONE"])
    for _ in range(50):
        loop.record("TWO", None, status="planned", metadata={})

    assert loop.run("TWO") == ["TWO"]


@pytest.mark.parametrize("action", ["execute", "review"])
def test_a_stale_pipeline_plan_keeps_the_blocker(loop, action):
    """agent-harness#2749: this check used to run before the phase's own blocker was read."""
    plan = loop.repo / "plans" / "phase-plan-v1-ONE.md"
    good = plan.read_text(encoding="utf-8")
    bundle = f"pipeline_mode: pipeline_required\nsource_bundle: missing.json\nsource_bundle_sha256: {'0' * 64}\n"
    plan.write_text(good.replace("phase: ONE\n", f"phase: ONE\n{bundle}"), encoding="utf-8")
    loop.git("commit", "-qm", "stale plan", str(plan))
    loop.record("ONE", PERSON)
    loop.record("FOUR", NO_PERSON)
    before = read_events(loop.repo)

    assert loop.run("ONE", product_action_override=action) == []
    assert (loop.needs("ONE"), read_events(loop.repo)) == ((True, "admin_approval"), before)
    # A phase that needs no person still gets the refusal.
    four = loop.repo / "plans" / "phase-plan-v1-FOUR.md"
    four.write_text(four.read_text(encoding="utf-8").replace("phase: FOUR\n", f"phase: FOUR\n{bundle}"), encoding="utf-8")
    loop.git("commit", "-qm", "stale plan", str(four))
    assert loop.run("FOUR", product_action_override=action) == []
    assert "pipeline_execution_preflight" in read_events(loop.repo)[-1]["metadata"]

    plan.write_text(good, encoding="utf-8")
    loop.git("commit", "-qm", "good plan", str(plan))
    assert loop.run("ONE") == []
    assert loop.needs("ONE") == (True, "admin_approval")


@pytest.mark.parametrize("dirty", [OWNED["ONE"], "src/extra.py"], ids=["owned", "unowned"])
@pytest.mark.parametrize("action", ["execute", "review"])
def test_break_glass_does_not_close_out_under_a_stale_pipeline_plan(loop, action, dirty):
    plan = loop.repo / "plans" / "phase-plan-v1-ONE.md"
    bundle = f"pipeline_mode: pipeline_required\nsource_bundle: missing.json\nsource_bundle_sha256: {'0' * 64}\n"
    plan.write_text(plan.read_text(encoding="utf-8").replace("phase: ONE\n", f"phase: ONE\n{bundle}"), encoding="utf-8")
    loop.git("commit", "-qm", "stale plan", str(plan))
    loop.record("ONE", {**PERSON, "blocker_class": "closeout_scope_violation"}, dirty=dirty)
    head, before = loop.git("rev-parse", "HEAD"), read_events(loop.repo)

    assert loop.run("ONE", product_action_override=action, allow_unowned_reason="reviewed by hand") == []

    assert loop.git("rev-parse", "HEAD") == head
    assert loop.needs("ONE") == (True, "closeout_scope_violation")
    assert [event["status"] for event in read_events(loop.repo)[len(before):] if event["status"] == "complete"] == []


def test_a_maintenance_loop_keeps_the_blocker(loop):
    loop.record("ONE", PERSON)
    active = loop.repo / ".phase-loop" / "active-loop.json"
    active.write_text(json.dumps({"mode": "skill-maintenance"}), encoding="utf-8")

    assert loop.run("ONE") == []
    event = read_events(loop.repo)[-1]
    assert (event["phase"], event["blocker"]["required_human_inputs"]) == ("ONE", ["wait for active loop to finish"])
    active.unlink()

    assert loop.needs("ONE") == (True, "admin_approval")
    assert loop.run() == []
    assert loop.needs("ONE") == (True, "admin_approval")
