"""``--executor`` outranks an executor named in a plan or roadmap Execution Policy."""

from __future__ import annotations

import subprocess

import pytest

from phase_loop_runtime import runner
from phase_loop_test_utils import make_repo, write_phase_plan

POLICY = "\n## Execution Policy\n- execute: executor=`claude`, model=`claude-opus-4-8`, effort=`high`\n"


@pytest.mark.parametrize("layer", ["phase-plan policy", "roadmap policy"])
def test_operator_executor_beats_the_policy_executor_and_says_so(tmp_path, capsys, layer):
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    if layer == "roadmap policy":
        roadmap.write_text(roadmap.read_text(encoding="utf-8") + POLICY, encoding="utf-8")
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    if layer == "phase-plan policy":
        plan.write_text(plan.read_text(encoding="utf-8") + POLICY, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "policy names claude"], cwd=repo, check=True)

    _, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True)

    assert [result.executor for result in results] == ["codex"]
    assert "claude-opus-4-8" not in results[0].command
    assert (
        f"--executor codex overrides `claude` from the {layer} and its model `claude-opus-4-8`"
        in capsys.readouterr().err
    )


def test_an_effort_the_chosen_executor_cannot_run_is_replaced_and_says_so(tmp_path, capsys):
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    plan.write_text(
        plan.read_text(encoding="utf-8") + "\n## Execution Policy\n- execute: executor=`codex`, effort=`xhigh`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "policy names codex at xhigh"], cwd=repo, check=True)

    _, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="claude", dry_run=True)

    assert [result.executor for result in results] == ["claude"]
    assert (
        "`claude` does not support effort `xhigh` from the phase-plan policy; using `medium`"
        in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("line", "operator", "conflict"),
    [
        ("execute", "codex", False),  # inherited by every lane: the flag wins
        ("execute", None, True),
        ("SL-0", "codex", True),  # the lane's own line
    ],
)
def test_only_a_lanes_own_pin_conflicts_with_the_operator_executor(tmp_path, line, operator, conflict):
    from phase_loop_runtime.lane_wave_executor import _lane_pins_conflict
    from phase_loop_runtime.plan_ir import parse_phase_plan_ir
    from test_phase_loop_wave_runner import _concurrent_wave_body

    repo = make_repo(tmp_path)
    plan = write_phase_plan(
        repo, "RUNNER", repo / "specs" / "phase-plans-v1.md",
        body=_concurrent_wave_body() + f"\n## Execution Policy\n- {line}: executor=`claude`\n",
    )
    ir = parse_phase_plan_ir(plan)
    assert "SL-0" in {lane.lane_id for lane in ir.lanes}

    assert _lane_pins_conflict(ir, "codex", operator) is conflict


def test_the_runner_hands_the_operator_executor_to_the_lanes(tmp_path, monkeypatch):
    from phase_loop_runtime import lane_wave_executor
    from test_review_independence_unknown_provider_2051 import _concurrent_repo

    repo, roadmap = _concurrent_repo(tmp_path)
    seen = []

    def record(**kwargs):
        seen.append((kwargs["executor"], kwargs["operator_executor"]))
        return lane_wave_executor.LaneExecutionResult("blocked", "stopped_by_test", {})

    monkeypatch.setattr(lane_wave_executor, "execute_lane_waves", record)
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", lane_scheduler_mode="concurrent",
                    max_parallel_lanes=2, dry_run=True)

    assert seen == [("codex", "codex")]
