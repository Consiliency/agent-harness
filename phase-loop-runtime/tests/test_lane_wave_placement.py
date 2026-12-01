"""v13 ACTIVATE SL-0 (EC-ACTIVATE-7, Consiliency/agent-harness#2103):
concurrent phase-loop lane waves route writable ``lane_execute`` units through
``lane_launch.place_lane`` when ``lane_placement`` is enabled, while reducer/review
units never enter the writer placement path and ``disabled`` preserves ``interim_local``."""

from __future__ import annotations

from pathlib import Path
import threading

import pytest

from phase_loop_runtime import lane_capacity, lane_launch, lane_wave_executor as lanes, runner
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import LaunchResult, LaunchSpec
from phase_loop_runtime.models import InjectionMetadata, PromptBundle
from phase_loop_runtime.sandbox_policy import PlacementConfigError
from phase_loop_runtime.worker_pool import PhaseWorkerResult
from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan


def _multi_lane_with_reducer_body() -> str:
    return (
        "# RUNNER\n\n"
        "## Lane Index & Dependencies\n\n"
        "- SL-0 - Alpha writer; Depends on: (none); Blocks: SL-2; Parallel-safe: yes\n"
        "- SL-1 - Beta writer; Depends on: (none); Blocks: SL-2; Parallel-safe: yes\n"
        "- SL-2 - Final reducer; Depends on: SL-0, SL-1; Blocks: (none); Parallel-safe: no\n\n"
        "## Lanes\n\n"
        "### SL-0 - Alpha writer\n"
        "- **Owned files**: `src/alpha.py`\n"
        "- **Interfaces provided**: `alpha.out`\n"
        "- **Interfaces consumed**: none\n"
        "- **Parallel-safe**: yes\n\n"
        "### SL-1 - Beta writer\n"
        "- **Owned files**: `src/beta.py`\n"
        "- **Interfaces provided**: `beta.out`\n"
        "- **Interfaces consumed**: none\n"
        "- **Parallel-safe**: yes\n\n"
        "### SL-2 - Final reducer\n"
        "- **Owned files**: none\n"
        "- **Interfaces provided**: `done.out`\n"
        "- **Interfaces consumed**: `alpha.out`, `beta.out`\n"
        "- **Parallel-safe**: no\n"
    )


def _single_writer_body() -> str:
    return (
        "# RUNNER\n\n"
        "## Acceptance Criteria\n"
        "- [ ] single writer fixture — proven by test, falsified by fails if test fails\n\n"
        "## Lane Index & Dependencies\n\n"
        "- SL-0 - Only writer; Depends on: (none); Blocks: (none); Parallel-safe: yes\n\n"
        "## Lanes\n\n"
        "### SL-0 - Only writer\n"
        "- **Owned files**: `src/only.py`\n"
        "- **Interfaces provided**: `only.out`\n"
        "- **Interfaces consumed**: none\n"
        "- **Parallel-safe**: yes\n"
    )


def _make_spec(worktree: Path, executor: str = "codex") -> LaunchSpec:
    bundle = PromptBundle("execute", "fixture", "context_file")
    return LaunchSpec(
        executor=executor,
        command=["echo", "placed"],
        prompt_bundle=bundle,
        injection_metadata=InjectionMetadata(
            harness_target=executor,
            injection_mode="context_file",
            context_sha256=bundle.context_sha256(),
        ),
        delivery_mode="context_file",
        dispatch_decision=None,
        available=True,
        reason="ok",
    )


@pytest.fixture(autouse=True)
def _isolated_worktree_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))


def test_concurrent_multi_lane_wave_routes_writers_through_place_lane_and_keeps_reducer_out(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "wave-multi-reducer")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_multi_lane_with_reducer_body())
    commit_fixture_paths(repo, "fixture", plan)

    placed_calls: list[tuple[str, str]] = []
    pool_calls: list[str] = []
    lock = threading.Lock()

    def fake_place_worker(handle, assignment, spec, artifacts, scratch):
        assert assignment.work_unit_kind == "lane_execute", assignment
        with lock:
            placed_calls.append((assignment.lane_id, assignment.work_unit_kind))
        target = handle.worktree_path / assignment.owned_files[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# {assignment.lane_id}\n", encoding="utf-8")
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor="codex",
            reservation_id=f"res-{assignment.lane_id}",
            released=True,
            launch_result=LaunchResult(
                command=list(spec.command),
                returncode=0,
                executor="codex",
                log_path=str(artifacts["log"]),
            ),
        )

    def fake_pool(repo_arg, roadmap_arg, jobs, *, max_workers=None):
        results = []
        for job in jobs:
            pool_calls.append(job.phase)
            results.append(
                PhaseWorkerResult(
                    phase=job.phase,
                    result=LaunchResult(command=list(job.spec.command), returncode=0, executor="codex"),
                    summary_path=tmp_path / f"{job.phase}.json",
                    terminal_summary={"terminal_status": "complete"},
                )
            )
        return tuple(results)

    result = lanes.execute_lane_waves(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        phase="RUNNER",
        executor="codex",
        max_workers=2,
        prepare=lambda handle, assignment: _make_spec(handle.worktree_path, "codex"),
        trusted_closeout=lambda launch_result, spec: {"closeout_trusted": True},
        event=lambda lane_id, meta: None,
        pool=fake_pool,
        place_lane_worker=fake_place_worker,
    )
    assert result.status == "complete", result
    assert sorted(placed_calls) == [("SL-0", "lane_execute"), ("SL-1", "lane_execute")]
    # Writer lanes NEVER enter the unplaced pool; ONLY the SL-2 phase_reducer does.
    assert len(pool_calls) == 1
    assert "SL-2" in pool_calls[0]
    assert result.metadata["lanes"]["SL-0"]["route"] == "lane_placement"
    assert result.metadata["lanes"]["SL-1"]["route"] == "lane_placement"
    assert result.metadata["lanes"]["SL-2"]["route"] == "interim_local"
    assert (repo / "src/alpha.py").is_file()
    assert (repo / "src/beta.py").is_file()


def test_single_lane_plan_with_placement_enabled_routes_through_place_lane(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "wave-single-placed")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_single_writer_body())
    commit_fixture_paths(repo, "fixture", plan)

    placed_ids: list[str] = []

    def fake_place_worker(handle, assignment, spec, artifacts, scratch):
        placed_ids.append(assignment.lane_id)
        target = handle.worktree_path / assignment.owned_files[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# only\n", encoding="utf-8")
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor="codex",
            reservation_id="res-only",
            released=True,
            launch_result=LaunchResult(command=list(spec.command), returncode=0, executor="codex"),
        )

    result = lanes.execute_lane_waves(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        phase="RUNNER",
        executor="codex",
        max_workers=2,
        prepare=lambda handle, assignment: _make_spec(handle.worktree_path, "codex"),
        trusted_closeout=lambda launch_result, spec: {"closeout_trusted": True},
        event=lambda lane_id, meta: None,
        pool=lambda *a, **k: pytest.fail("EC-ACTIVATE-7 falsifier: writer bypassed place_lane into pool"),
        place_lane_worker=fake_place_worker,
    )
    assert result.status == "complete", result
    assert placed_ids == ["SL-0"]
    assert (repo / "src/only.py").is_file()


def test_placed_wave_refusal_blocks_without_falling_back_to_pool(tmp_path: Path) -> None:
    """Falsifier: typed refusal or post-admission drift from place_lane blocks without
    falling back to the unplaced local pool."""
    repo = make_repo(tmp_path / "wave-refused")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_single_writer_body())
    commit_fixture_paths(repo, "fixture", plan)

    def refusing_place_worker(handle, assignment, spec, artifacts, scratch):
        return lane_launch.LaneLaunchOutcome(
            status="refused",
            route="refused",
            code="sandbox_launch_input_mismatch",
            reason="executor_binding_mismatch",
            executor="codex",
            released=True,
        )

    result = lanes.execute_lane_waves(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        phase="RUNNER",
        executor="codex",
        max_workers=2,
        prepare=lambda handle, assignment: _make_spec(handle.worktree_path, "codex"),
        trusted_closeout=lambda launch_result, spec: {"closeout_trusted": True},
        event=lambda lane_id, meta: None,
        pool=lambda *a, **k: pytest.fail("typed refusal must never fall back to pool"),
        place_lane_worker=refusing_place_worker,
    )
    assert result.status == "blocked"
    assert result.reason == "sandbox_launch_input_mismatch"
    assert result.metadata["lanes"]["SL-0"]["placement"]["released"] is True


def test_placed_wave_executor_drift_blocks_without_transport_or_pool_fallback(
    tmp_path: Path,
) -> None:
    """Falsifier: post-admission executor drift from place_lane_worker refuses closed."""
    repo = make_repo(tmp_path / "wave-drift")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_single_writer_body())
    commit_fixture_paths(repo, "fixture", plan)

    def drifting_place_worker(handle, assignment, spec, artifacts, scratch):
        target = handle.worktree_path / assignment.owned_files[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# drifted\n", encoding="utf-8")
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor="claude",  # drifted from codex!
            reservation_id="res-drift",
            released=True,
            launch_result=LaunchResult(command=list(spec.command), returncode=0, executor="claude"),
        )

    result = lanes.execute_lane_waves(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        phase="RUNNER",
        executor="codex",
        max_workers=2,
        prepare=lambda handle, assignment: _make_spec(handle.worktree_path, "codex"),
        trusted_closeout=lambda launch_result, spec: {"closeout_trusted": True},
        event=lambda lane_id, meta: None,
        pool=lambda *a, **k: pytest.fail("executor drift must never fall back to pool"),
        place_lane_worker=drifting_place_worker,
    )
    assert result.status == "blocked"
    assert result.reason == "executor_binding_mismatch"
    assert not (repo / "src/only.py").exists()


def test_runner_concurrent_invalid_config_refuses_before_execute_lane_waves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid placement config still fails closed with placement_config_invalid."""
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )
    repo_bad = make_repo(tmp_path / "wave-invalid-cfg")
    roadmap_bad = repo_bad / "specs" / "phase-plans-v1.md"
    plan_bad = write_phase_plan(repo_bad, "RUNNER", roadmap_bad, body=_single_writer_body())
    commit_fixture_paths(repo_bad, "fixture", plan_bad)

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(
        lane_launch,
        "lane_placement_mode",
        lambda **k: (_ for _ in ()).throw(PlacementConfigError("bad config")),
    )
    monkeypatch.setattr(
        lanes,
        "execute_lane_waves",
        lambda **k: pytest.fail("invalid config must refuse before execute_lane_waves"),
    )
    runner.run_loop(
        repo_bad,
        roadmap_bad,
        phase="RUNNER",
        dry_run=True,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
    )
    bad_events = read_events(repo_bad)
    assert bad_events[-1]["status"] == "blocked"
    assert bad_events[-1]["blocker"]["blocker_summary"] == "placement_config_invalid"


def test_runner_concurrent_enabled_invokes_real_place_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enabled placement routes writable wave units into lane_launch.place_lane with
    captured scheduler context and never emits lane_placement_wave_unrouted or
    falls back to unplaced launch_with_spec."""
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )
    repo_ok = make_repo(tmp_path / "wave-real-place-lane")
    roadmap_ok = repo_ok / "specs" / "phase-plans-v1.md"
    plan_ok = write_phase_plan(repo_ok, "RUNNER", roadmap_ok, body=_single_writer_body())
    commit_fixture_paths(repo_ok, "fixture", plan_ok)

    place_lane_calls: list[tuple[str, str, str]] = []

    def spy_place_lane(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        place_lane_calls.append((unit.identity.lane_id, unit.identity.kind, executor))
        assert "scheduler_context" in unit.policy
        return lane_launch.LaneLaunchOutcome(
            status="refused",
            route="refused",
            code="sandbox_placement_provider_refused",
            reason="spy_stop",
            executor=executor,
            released=True,
        )

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(lane_launch, "place_lane", spy_place_lane)
    monkeypatch.setattr(
        runner,
        "build_launch_spec",
        lambda req: _make_spec(req.repo, req.executor),
    )
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("enabled wave placement must not fall back to launch_with_spec"),
    )

    runner.run_loop(
        repo_ok,
        roadmap_ok,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert place_lane_calls == [("SL-0", "lane_execute", "codex")]
    ok_events = read_events(repo_ok)
    assert ok_events[-1]["status"] == "blocked"
    assert ok_events[-1]["blocker"]["blocker_summary"] == "sandbox_placement_provider_refused"
    assert ok_events[-1]["blocker"]["blocker_summary"] != "lane_placement_wave_unrouted"


def test_runner_concurrent_enabled_rejects_spec_executor_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falsifier: if build_launch_spec drifts executor after admission, runner refuses
    sandbox_launch_input_mismatch before spawning place_lane or launch_with_spec."""
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )
    repo_drift = make_repo(tmp_path / "wave-spec-drift")
    roadmap_drift = repo_drift / "specs" / "phase-plans-v1.md"
    plan_drift = write_phase_plan(repo_drift, "RUNNER", roadmap_drift, body=_single_writer_body())
    commit_fixture_paths(repo_drift, "fixture", plan_drift)

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(
        lane_launch,
        "place_lane",
        lambda *a, **k: pytest.fail("spec executor drift must refuse before place_lane"),
    )
    monkeypatch.setattr(
        runner,
        "build_launch_spec",
        lambda req: _make_spec(req.repo, "claude"),  # drifted from requested codex
    )
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("spec executor drift must not fall back to launch_with_spec"),
    )

    runner.run_loop(
        repo_drift,
        roadmap_drift,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    events = read_events(repo_drift)
    assert events[-1]["status"] == "blocked"
    assert events[-1]["blocker"]["blocker_summary"] == "sandbox_launch_input_mismatch"


def test_runner_concurrent_disabled_preserves_interim_local_without_place_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When lane_placement is disabled, concurrent waves preserve interim_local and never call place_lane."""
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )
    repo_dis = make_repo(tmp_path / "wave-disabled")
    roadmap_dis = repo_dis / "specs" / "phase-plans-v1.md"
    plan_dis = write_phase_plan(repo_dis, "RUNNER", roadmap_dis, body=_multi_lane_with_reducer_body())
    commit_fixture_paths(repo_dis, "fixture", plan_dis)

    captured_kwargs: dict[str, object] = {}

    def spy_waves(**kwargs):
        captured_kwargs.update(kwargs)
        return lanes.LaneExecutionResult("preview", "ready", {"route": "interim_local"})

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "disabled")
    monkeypatch.setattr(
        lane_launch,
        "place_lane",
        lambda *a, **k: pytest.fail("disabled placement must never call place_lane"),
    )
    monkeypatch.setattr(lanes, "execute_lane_waves", spy_waves)

    runner.run_loop(
        repo_dis,
        roadmap_dis,
        phase="RUNNER",
        dry_run=True,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert captured_kwargs.get("place_lane_worker") is None
    events = read_events(repo_dis)
    assert events[-1]["status"] == "planned"


def test_runner_concurrent_enabled_dispatched_succeeds_and_transports_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real lane_launch.place_lane returns status='dispatched'; wave executor accepts it,
    reaches trusted closeout, transports owned output, and settles work-unit state."""
    from phase_loop_runtime.state import load_work_unit_state
    from phase_loop_test_utils import build_fake_automation_output

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )
    repo_ok = make_repo(tmp_path / "wave-dispatched-ok")
    roadmap_ok = repo_ok / "specs" / "phase-plans-v1.md"
    plan_ok = write_phase_plan(repo_ok, "RUNNER", roadmap_ok, body=_single_writer_body())
    commit_fixture_paths(repo_ok, "fixture", plan_ok)

    def spy_place_lane(unit, executor, *, cancelled, repo=None, spec=None, log_path=None, **kwargs):
        assert repo is not None
        out = Path(repo) / "src" / "only.py"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("# dispatched\n", encoding="utf-8")
        if log_path is not None:
            Path(log_path).write_text(
                build_fake_automation_output(status="complete", verification_status="passed"),
                encoding="utf-8",
            )
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id="res-dispatched",
            released=True,
        )

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(lane_launch, "place_lane", spy_place_lane)
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("dispatched wave placement must not call launch_with_spec"),
    )

    runner.run_loop(
        repo_ok,
        roadmap_ok,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert (repo_ok / "src" / "only.py").read_text(encoding="utf-8") == "# dispatched\n"
    units = load_work_unit_state(repo_ok, roadmap=roadmap_ok)
    assert len(units) == 1
    assert next(iter(units.values())).status == "complete"


def test_runner_concurrent_enabled_uncertain_preserves_running_work_unit_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When place_lane returns status='uncertain', persisted WorkUnitState MUST stay 'running'
    (never overwritten to 'blocked') so reconciliation/scheduler never supersedes a live writer."""
    from phase_loop_runtime.state import load_work_unit_state

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )
    repo_unc = make_repo(tmp_path / "wave-uncertain")
    roadmap_unc = repo_unc / "specs" / "phase-plans-v1.md"
    plan_unc = write_phase_plan(repo_unc, "RUNNER", roadmap_unc, body=_single_writer_body())
    commit_fixture_paths(repo_unc, "fixture", plan_unc)

    def uncertain_place_lane(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        return lane_launch.LaneLaunchOutcome(
            status="uncertain",
            route="laneexec",
            code="sandbox_launch_uncertain",
            reason="launch_uncertain",
            executor=executor,
            reservation_id="res-uncertain",
            released=False,
        )

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(lane_launch, "place_lane", uncertain_place_lane)
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("uncertain handoff must never fall back to launch_with_spec"),
    )

    runner.run_loop(
        repo_unc,
        roadmap_unc,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    units = load_work_unit_state(repo_unc, roadmap=roadmap_unc)
    assert len(units) == 1
    assert next(iter(units.values())).status == "running"
    events = read_events(repo_unc)
    assert events[-1]["status"] == "blocked"
    assert events[-1]["blocker"]["blocker_summary"] == "sandbox_launch_uncertain"


def test_runner_concurrent_enabled_consumes_laneexec_return_patch_and_rejects_tampered_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real LaneExec returns artifacts via launch_response.return_ (without writing log_path
    or modifying the lane worktree directly). Wave executor verifies patch sha256/base and
    requires real digest-verified worker closeout/verification evidence (never synthesizing
    passed verification from patch delivery alone)."""
    import hashlib
    import subprocess
    import shlex
    import sys

    from phase_loop_runtime.launch_process_contract import (
        LaunchEvidence,
        LaunchResponse,
        ReturnDescriptor,
        Termination,
    )
    from phase_loop_runtime.phase_worktree_executor import resolve_base_sha
    from phase_loop_runtime.state import load_work_unit_state

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )

    patch_bytes = (
        b"diff --git a/src/only.py b/src/only.py\n"
        b"new file mode 100644\n"
        b"--- /dev/null\n"
        b"+++ b/src/only.py\n"
        b"@@ -0,0 +1 @@\n"
        b"+# from laneexec patch return\n"
    )
    patch_file = tmp_path / "patch.bin"
    patch_file.write_bytes(patch_bytes)

    py = shlex.quote(sys.executable)
    verify_pass_cmd = (
        f"LANE_VERIFY_MARKER=laneexec_ok {py} -c \"import os; from pathlib import Path; "
        f"assert os.environ.get('LANE_VERIFY_MARKER') == 'laneexec_ok'; "
        f"assert Path('src', 'only.py').read_text().strip() == '# from laneexec patch return'\""
    )
    verify_fail_cmd = (
        f"{py} -c \"from pathlib import Path; "
        f"assert Path('src', 'only.py').read_text().strip() == '# wrong expected content'\""
    )

    def _single_writer_with_verify(cmd: str | None) -> str:
        base = _single_writer_body()
        if cmd is None:
            return base
        return (
            base.rstrip()
            + "\n- **Execution policy**: work_unit_kind=lane_execute\n"
            + f"- verify: `{cmd}`\n"
        )

    def _evidence() -> LaunchEvidence:
        # Matches real production LaneExec / OpenShell contract: metadata-only, stdout_sha256=None.
        return LaunchEvidence(
            snapshot=None,
            launch_digest=None,
            template_sha256="b" * 64,
            image_digest="sha256:" + "c" * 64,
            policy_digest="d" * 64,
            egress_sha256="e" * 64,
            transport_id="t-1",
            caps_sha256=None,
            bridge_attached=True,
            stdout_sha256=None,
            stderr_sha256=None,
            exit_status=0,
            duration_ms=10,
            renewals=0,
        )

    def _make_resp(
        *,
        req_id: str,
        repo: Path,
        scratch: Path,
        patch_sha: str,
    ) -> LaunchResponse:
        return LaunchResponse(
            request_id=req_id,
            reservation_id=f"res-{req_id}",
            attempt_id=f"att-{req_id}",
            state="finished",
            code=None,
            snapshot_reason=None,
            seed_reason=None,
            admission_diagnostic=None,
            termination=Termination(reason="completed", signal=None, by="worker"),
            worker_invocations=1,
            envelope_digest="a" * 64,
            scratch_path=str(scratch),
            tree_path=str(repo),
            return_=ReturnDescriptor(
                kind="patch",
                format="worker_proposal_bytes",
                path=str(patch_file),
                sha256=patch_sha,
                byte_length=len(patch_bytes),
                base_commit=resolve_base_sha(Path(repo)),
            ),
            evidence=_evidence(),
            caller_context={},
        )

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("LaneExec return path must never fall back to launch_with_spec"),
    )

    # 1. Positive: real production LaunchResponse (stdout_sha256=None, no scratch stdout.log) +
    #    valid proposal.patch + declared lane verification command passes on patched worktree ->
    #    transports owned file, settles work unit "complete", and cleans up worktree.
    repo_ok = make_repo(tmp_path / "wave-laneexec-patch")
    roadmap_ok = repo_ok / "specs" / "phase-plans-v1.md"
    plan_ok = write_phase_plan(repo_ok, "RUNNER", roadmap_ok, body=_single_writer_with_verify(verify_pass_cmd))
    commit_fixture_paths(repo_ok, "fixture", plan_ok)
    scratch_ok = tmp_path / "scratch-ok"
    scratch_ok.mkdir()

    def laneexec_ok(unit, executor, *, cancelled, repo=None, spec=None, log_path=None, **kwargs):
        assert repo is not None
        resp = _make_resp(
            req_id="ok",
            repo=Path(repo),
            scratch=scratch_ok,
            patch_sha=hashlib.sha256(patch_bytes).hexdigest(),
        )
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id="res-ok",
            released=True,
            launch_response=resp,
        )

    monkeypatch.setattr(lane_launch, "place_lane", laneexec_ok)
    runner.run_loop(
        repo_ok,
        roadmap_ok,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert (repo_ok / "src" / "only.py").read_text(encoding="utf-8") == "# from laneexec patch return\n"
    wt_list = subprocess.check_output(["git", "-C", str(repo_ok), "worktree", "list", "--porcelain"], text=True)
    assert wt_list.count("worktree ") == 1
    ok_units = list(load_work_unit_state(repo_ok).values())
    assert ok_units and all(u.status == "complete" for u in ok_units)

    # 2. Negative: patch delivery on a lane with NO declared verification commands MUST fail closed.
    repo_nover = make_repo(tmp_path / "wave-laneexec-nover")
    roadmap_nover = repo_nover / "specs" / "phase-plans-v1.md"
    plan_nover = write_phase_plan(repo_nover, "RUNNER", roadmap_nover, body=_single_writer_with_verify(None))
    commit_fixture_paths(repo_nover, "fixture", plan_nover)

    runner.run_loop(
        repo_nover,
        roadmap_nover,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert not (repo_nover / "src" / "only.py").exists()
    nover_events = read_events(repo_nover)
    assert nover_events[-1]["status"] == "blocked"
    assert nover_events[-1]["blocker"]["blocker_summary"] == "lane_verification_commands_missing"
    nover_units = list(load_work_unit_state(repo_nover).values())
    assert nover_units and all(u.status == "blocked" for u in nover_units)

    # 3. Negative: failing lane verification command MUST fail closed even with a valid patch,
    #    settling persisted work-unit status to "blocked" (never "complete") and leaving parent untouched.
    repo_failed_ver = make_repo(tmp_path / "wave-laneexec-failed-ver")
    roadmap_failed_ver = repo_failed_ver / "specs" / "phase-plans-v1.md"
    plan_failed_ver = write_phase_plan(
        repo_failed_ver, "RUNNER", roadmap_failed_ver, body=_single_writer_with_verify(verify_fail_cmd)
    )
    commit_fixture_paths(repo_failed_ver, "fixture", plan_failed_ver)

    runner.run_loop(
        repo_failed_ver,
        roadmap_failed_ver,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert not (repo_failed_ver / "src" / "only.py").exists()
    failed_ver_events = read_events(repo_failed_ver)
    assert failed_ver_events[-1]["status"] == "blocked"
    assert failed_ver_events[-1]["blocker"]["blocker_summary"] == "lane_verification_failed"
    failed_units = list(load_work_unit_state(repo_failed_ver).values())
    assert failed_units and all(u.status == "blocked" for u in failed_units)

    # 4. Negative: multi-wave dependency — Wave 1 lane failing verification MUST block before Wave 2 runs.
    dep_body = (
        "# RUNNER\n\n"
        "## Acceptance Criteria\n"
        "- [ ] dependent waves fixture — proven by test, falsified by fails if test fails\n\n"
        "## Lane Index & Dependencies\n\n"
        "- SL-0 - Wave 1 producer; Depends on: (none); Blocks: SL-1; Parallel-safe: yes\n"
        "- SL-1 - Wave 2 consumer; Depends on: SL-0; Blocks: (none); Parallel-safe: yes\n\n"
        "## Lanes\n\n"
        "### SL-0 - Wave 1 producer\n"
        "- **Owned files**: `src/only.py`\n"
        "- **Interfaces provided**: `only.out`\n"
        "- **Interfaces consumed**: none\n"
        "- **Parallel-safe**: yes\n"
        "- **Execution policy**: work_unit_kind=lane_execute\n"
        f"- verify: `{verify_fail_cmd}`\n\n"
        "### SL-1 - Wave 2 consumer\n"
        "- **Owned files**: `src/consumer.py`\n"
        "- **Interfaces provided**: `consumer.out`\n"
        "- **Interfaces consumed**: `only.out`\n"
        "- **Parallel-safe**: yes\n"
        "- **Execution policy**: work_unit_kind=lane_execute\n"
        f"- verify: `{verify_pass_cmd}`\n"
    )
    repo_dep = make_repo(tmp_path / "wave-laneexec-dep-blocked")
    roadmap_dep = repo_dep / "specs" / "phase-plans-v1.md"
    plan_dep = write_phase_plan(repo_dep, "RUNNER", roadmap_dep, body=dep_body)
    commit_fixture_paths(repo_dep, "fixture", plan_dep)
    dispatched_lanes: list[str] = []

    def laneexec_dep(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        dispatched_lanes.append(unit.identity.lane_id)
        return laneexec_ok(unit, executor, cancelled=cancelled, repo=repo, spec=spec, **kwargs)

    monkeypatch.setattr(lane_launch, "place_lane", laneexec_dep)
    runner.run_loop(
        repo_dep,
        roadmap_dep,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert dispatched_lanes == ["SL-0"]
    assert not (repo_dep / "src" / "only.py").exists()
    assert not (repo_dep / "src" / "consumer.py").exists()
    dep_events = read_events(repo_dep)
    assert dep_events[-1]["status"] == "blocked"
    assert dep_events[-1]["blocker"]["blocker_summary"] == "lane_verification_failed"

    # 5. Negative: tampered patch sha256 fails closed with lane_return_digest_mismatch before verification.
    repo_bad = make_repo(tmp_path / "wave-laneexec-bad-patch")
    roadmap_bad = repo_bad / "specs" / "phase-plans-v1.md"
    plan_bad = write_phase_plan(repo_bad, "RUNNER", roadmap_bad, body=_single_writer_with_verify(verify_pass_cmd))
    commit_fixture_paths(repo_bad, "fixture", plan_bad)

    def tampered_place_lane(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        resp = _make_resp(
            req_id="bad",
            repo=Path(repo),
            scratch=scratch_ok,
            patch_sha="0" * 64,
        )
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id="res-bad",
            released=True,
            launch_response=resp,
        )

    monkeypatch.setattr(lane_launch, "place_lane", tampered_place_lane)
    runner.run_loop(
        repo_bad,
        roadmap_bad,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert not (repo_bad / "src" / "only.py").exists()
    bad_events = read_events(repo_bad)
    assert bad_events[-1]["status"] == "blocked"
    assert bad_events[-1]["blocker"]["blocker_summary"] == "lane_return_digest_mismatch"
    bad_units = list(load_work_unit_state(repo_bad).values())
    assert bad_units and all(u.status == "blocked" for u in bad_units)


def test_place_lane_pi_shim_forwards_lease_authority_from_wave_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Runner forwards handle.lease_authority into lane_launch.place_lane and onto the Pi shim
    launcher so authorized worktree teardown receives a generation-bound supervisor receipt."""
    import subprocess
    from phase_loop_test_utils import build_fake_automation_output

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )
    repo_pi = make_repo(tmp_path / "wave-pi-lease")
    roadmap_pi = repo_pi / "specs" / "phase-plans-v1.md"
    plan_pi = write_phase_plan(repo_pi, "RUNNER", roadmap_pi, body=_single_writer_body())
    commit_fixture_paths(repo_pi, "fixture", plan_pi)

    seen_authorities: list[object] = []
    lane_worktrees: list[Path] = []

    def fake_pi_launch_with_spec(spec, *, dry_run=False, log_path=None, extra_env=None, lease_authority=None, **kwargs):
        seen_authorities.append(lease_authority)
        assert lease_authority is not None
        out = lane_worktrees[-1] / "src" / "only.py"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("# pi placed\n", encoding="utf-8")
        text = build_fake_automation_output(status="complete", verification_status="passed")
        if log_path is not None:
            Path(log_path).write_text(text, encoding="utf-8")
        return LaunchResult(
            command=list(spec.command),
            returncode=0,
            output=text,
            executor="pi",
            log_path=str(log_path) if log_path is not None else None,
            supervisor_receipt={
                "generation": lease_authority.generation,
                "receipt_binding": lease_authority.identity,
                "process_tree_empty": True,
                "terminal_status": "complete",
            },
        )

    def _make_pi_spec(req):
        lane_worktrees.append(Path(req.repo))
        return _make_spec(req.repo, "pi")

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(lane_launch, "discover_pi_placement_endpoint", lambda **k: "/tmp/fake-pi.sock")
    monkeypatch.setattr("phase_loop_runtime.launcher.launch_with_spec", fake_pi_launch_with_spec)
    monkeypatch.setattr(runner, "build_launch_spec", _make_pi_spec)

    runner.run_loop(
        repo_pi,
        roadmap_pi,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="pi",
    )
    assert len(seen_authorities) == 1 and seen_authorities[0] is not None
    assert (repo_pi / "src" / "only.py").read_text(encoding="utf-8") == "# pi placed\n"
    wt_list = subprocess.check_output(["git", "-C", str(repo_pi), "worktree", "list", "--porcelain"], text=True)
    assert wt_list.count("worktree ") == 1


def test_runner_concurrent_enabled_preserves_placement_when_memory_caps_workers_to_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When lane_placement is enabled and memory_capacity() caps effective concurrency to 1,
    waves serialize placed lanes through place_lane instead of falling back to an unplaced
    whole-phase launch_with_spec."""
    from phase_loop_test_utils import build_fake_automation_output

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=1, reason="memory_capped_to_one", budget_bytes=budget
        ),
    )
    repo = make_repo(tmp_path / "wave-mem-cap-one")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    two_writers = (
        "# RUNNER\n\n"
        "## Acceptance Criteria\n"
        "- [ ] two writer fixture — proven by test, falsified by fails if test fails\n\n"
        "## Lane Index & Dependencies\n\n"
        "- SL-0 - First writer; Depends on: (none); Blocks: (none); Parallel-safe: yes\n"
        "- SL-1 - Second writer; Depends on: (none); Blocks: (none); Parallel-safe: yes\n\n"
        "## Lanes\n\n"
        "### SL-0 - First writer\n"
        "- **Owned files**: `src/a.py`\n"
        "- **Interfaces provided**: `a.out`\n"
        "- **Interfaces consumed**: none\n"
        "- **Parallel-safe**: yes\n\n"
        "### SL-1 - Second writer\n"
        "- **Owned files**: `src/b.py`\n"
        "- **Interfaces provided**: `b.out`\n"
        "- **Interfaces consumed**: none\n"
        "- **Parallel-safe**: yes\n"
    )
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=two_writers)
    commit_fixture_paths(repo, "fixture", plan)

    placed_units: list[str] = []

    def fake_place_lane(unit, executor, *, cancelled, repo=None, spec=None, log_path=None, lease_authority=None, **kwargs):
        assert repo is not None
        lane_key = str(getattr(unit.identity, "lane_id", "") or unit.identity.unit_id)
        placed_units.append(lane_key)
        if "sl-0" in lane_key.lower():
            out = Path(repo) / "src" / "a.py"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("# lane A serialized placed\n", encoding="utf-8")
        else:
            out = Path(repo) / "src" / "b.py"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("# lane B serialized placed\n", encoding="utf-8")
        text = build_fake_automation_output(status="complete", verification_status="passed")
        if log_path is not None:
            Path(log_path).write_text(text, encoding="utf-8")
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id=f"res-{len(placed_units)}",
            released=True,
            launch_result=LaunchResult(
                command=list(spec.command),
                returncode=0,
                output=text,
                executor=executor,
                log_path=str(log_path) if log_path is not None else None,
                supervisor_receipt=(
                    {
                        "generation": lease_authority.generation,
                        "receipt_binding": lease_authority.identity,
                        "process_tree_empty": True,
                        "terminal_status": "complete",
                    }
                    if lease_authority is not None
                    else None
                ),
            ),
        )

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(lane_launch, "place_lane", fake_place_lane)
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("memory cap=1 must serialize placed lanes, never fall back to unplaced launch_with_spec"),
    )

    runner.run_loop(
        repo,
        roadmap,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert len(placed_units) == 2
    assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "# lane A serialized placed\n"
    assert (repo / "src" / "b.py").read_text(encoding="utf-8") == "# lane B serialized placed\n"


def test_runner_concurrent_enabled_blocks_on_first_wave_worktree_prep_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When lane_placement is enabled, a first-wave worktree preparation failure fails closed
    as blocked / worktree_unavailable rather than falling back to unplaced launch_with_spec."""
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=2, reason="ok", budget_bytes=budget
        ),
    )
    repo = make_repo(tmp_path / "wave-prep-fail")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_single_writer_body())
    commit_fixture_paths(repo, "fixture", plan)

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(
        "phase_loop_runtime.lane_wave_executor.create_phase_worktree",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("simulated worktree prep error")),
    )
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("worktree prep failure with placement enabled must not fall back to unplaced launch_with_spec"),
    )

    runner.run_loop(
        repo,
        roadmap,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    events = read_events(repo)
    assert events[-1]["status"] == "blocked"
    assert events[-1]["blocker"]["blocker_summary"] == "worktree_unavailable"


def test_runner_concurrent_enabled_maintains_heartbeat_and_preserves_uncertain_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Placed LaneExec waves write and maintain artifacts['heartbeat'] during execution so
    resume_work_units() never supersedes a live attempt, and uncertain outcomes persist
    reconciliation_required=True so resume preserves ownership even if heartbeat age grows."""
    from phase_loop_runtime.state import load_work_unit_state

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=2, reason="ok", budget_bytes=budget
        ),
    )
    repo = make_repo(tmp_path / "wave-hb-uncertain")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_single_writer_body())
    commit_fixture_paths(repo, "fixture", plan)

    observed_during_launch: dict[str, object] = {}

    def uncertain_place_lane(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        # Heartbeat file must ALREADY exist and be fresh while place_lane runs.
        hb_path = Path(unit.heartbeat_path)
        observed_during_launch["hb_exists"] = hb_path.is_file()
        observed_during_launch["stale_during_run"] = runner._work_unit_heartbeat_is_stale(unit, 60)
        resumed_mid_run = runner.resume_work_units(
            repo_root_ref,
            roadmap,
            plan,
            "RUNNER",
            stale_heartbeat_seconds=60,
        )
        observed_during_launch["resumed_mid_run_id"] = (
            resumed_mid_run.work_unit_id if resumed_mid_run is not None else None
        )
        observed_during_launch["unit_id"] = unit.work_unit_id
        return lane_launch.LaneLaunchOutcome(
            status="uncertain",
            route="laneexec",
            code="sandbox_placement_lost_after_launch",
            reason="launch_uncertain",
            executor=executor,
            reservation_id="res-uncertain-hb",
            released=False,
        )

    repo_root_ref = repo
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(lane_launch, "place_lane", uncertain_place_lane)
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))

    runner.run_loop(
        repo,
        roadmap,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )

    assert observed_during_launch["hb_exists"] is True
    assert observed_during_launch["stale_during_run"] is False
    assert observed_during_launch["resumed_mid_run_id"] == observed_during_launch["unit_id"]

    # After uncertain return, persisted work unit stays "running" with reconciliation_required=True,
    # and resume_work_units() MUST preserve it even with stale_heartbeat_seconds=0.
    units = list(load_work_unit_state(repo).values())
    assert len(units) == 1
    assert units[0].status == "running"
    assert units[0].policy.get("reconciliation_required") is True
    resumed_after = runner.resume_work_units(repo, roadmap, plan, "RUNNER", stale_heartbeat_seconds=0)
    assert resumed_after is not None
    assert resumed_after.work_unit_id == units[0].work_unit_id
    assert resumed_after.identity.attempt == units[0].identity.attempt


def test_laneexec_worktree_verify_preserves_cd_prefix_and_rejects_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane verification commands prefixed with ``cd <subdir> && ...`` normalize the working
    directory before validation and execution, while rejecting worktree escapes or bare ``cd``."""
    import sys
    from types import SimpleNamespace
    from phase_loop_runtime import lane_wave_executor

    wt = tmp_path / "wt"
    sub = wt / "subpkg"
    (sub / "mod").mkdir(parents=True, exist_ok=True)
    (sub / "mod" / "check_me.py").write_text("VALUE = 42\n", encoding="utf-8")
    scratch_dir = tmp_path / "scratch-tmp"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    scratch = SimpleNamespace(tmp_dir=scratch_dir)
    handle = SimpleNamespace(worktree_path=wt)
    plan_file = wt / "plan.md"
    plan_file.write_text("# plan\n", encoding="utf-8")

    # 1. Valid cd + env prefix + python command runs in wt/subpkg.
    ok_cmd = (
        f"cd subpkg && PYTHONPATH=mod {sys.executable} -c "
        "'import check_me, pathlib; assert check_me.VALUE == 42 and pathlib.Path.cwd().name == \"subpkg\"'"
    )
    closeout, info, err = lane_wave_executor._verify_laneexec_worktree(
        SimpleNamespace(verification_commands=(ok_cmd,)),
        handle,
        scratch,
        plan=plan_file,
    )
    assert err is None, info
    assert closeout is not None
    assert info["ok"] is True

    # 2. Parent escape (cd ..) and standalone cd fail closed as lane_verification_commands_invalid.
    for bad_cmd in (
        f"cd .. && {sys.executable} -c 'print(1)'",
        "cd subpkg",
        f"cd missing-dir && {sys.executable} -c 'print(1)'",
    ):
        bad_closeout, _bad_info, bad_err = lane_wave_executor._verify_laneexec_worktree(
            SimpleNamespace(verification_commands=(bad_cmd,)),
            handle,
            scratch,
            plan=plan_file,
        )
        assert bad_closeout is None
        assert bad_err == "lane_verification_commands_invalid"

    # 3. Missing per-lane commands refuses WITHOUT falling back to plan-level ## Verification,
    #    and heavy/whole-suite/unbounded commands refuse lane_verification_heavy_command_refused.
    plan_with_heavy = wt / "plan-heavy.md"
    plan_with_heavy.write_text(
        "# RUNNER\n\n## Verification\n- `python3 -m pytest -q phase-loop-runtime/tests`\n",
        encoding="utf-8",
    )
    miss_closeout, _miss_info, miss_err = lane_wave_executor._verify_laneexec_worktree(
        SimpleNamespace(verification_commands=()),
        handle,
        scratch,
        plan=plan_with_heavy,
    )
    assert miss_closeout is None
    assert miss_err == "lane_verification_commands_missing"

    (wt / "tests").mkdir(exist_ok=True)
    (wt / "tests" / "test_narrow.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    for heavy_cmd in (
        f"{sys.executable} -m pytest -q tests",
        f"timeout 900 {sys.executable} -m pytest -q tests",
        f"env FOO=1 timeout -k 10 300 {sys.executable} -m pytest -q tests",
        f"bash -c '{sys.executable} -m pytest -q tests'",
        f"{sys.executable} -m pytest -n auto tests/test_narrow.py",
        f"{sys.executable} -m pytest -n 1 tests/test_narrow.py",
        f"{sys.executable} -m pytest -n 2 tests/test_narrow.py",
        f"{sys.executable} -m pytest -n2 tests/test_narrow.py",
        f"{sys.executable} -m pytest --numprocesses=2 tests/test_narrow.py",
        f"{sys.executable} -m pytest -o addopts=-n2 tests/test_narrow.py",
        f"{sys.executable} -m pytest --override-ini=addopts=-n2 tests/test_narrow.py",
        f"PYTEST_ADDOPTS='-n auto' {sys.executable} -m pytest tests/test_narrow.py",
        f"env PYTEST_ADDOPTS='-n 2' {sys.executable} -m pytest tests/test_narrow.py",
        f"{sys.executable} -m pytest -q",
        "make check",
        f"{sys.executable} local_check.py --full",
    ):
        h_closeout, _h_info, h_err = lane_wave_executor._verify_laneexec_worktree(
            SimpleNamespace(verification_commands=(heavy_cmd,)),
            handle,
            scratch,
            plan=plan_with_heavy,
        )
        assert h_closeout is None, heavy_cmd
        assert h_err == "lane_verification_heavy_command_refused", (heavy_cmd, h_err)

    # Inherited parent PYTEST_ADDOPTS must NOT reject a narrow command carrying an
    # unrelated env prefix (execution-time neutralization clears inherited PYTEST_ADDOPTS),
    # and value-taking pytest options (--tb short, --color yes) must skip their values cleanly.
    monkeypatch.setenv("PYTEST_ADDOPTS", "--color=yes")
    narrow_prefixed_cmd = (
        f"PYTHONPATH=src {sys.executable} -m pytest --tb short --color yes "
        f"-p no:cacheprovider tests/test_narrow.py"
    )
    p_closeout, p_info, p_err = lane_wave_executor._verify_laneexec_worktree(
        SimpleNamespace(verification_commands=(narrow_prefixed_cmd,)),
        handle,
        scratch,
        plan=plan_with_heavy,
    )
    assert p_err is None, (p_err, p_info)
    assert p_closeout is not None and p_info["ok"] is True


def test_runner_concurrent_enabled_blocks_unconfirmed_release_without_settling_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When LaneExec finishes but reservation release is unconfirmed (released=False),
    execute_lane_waves must NOT verify, transport, or overwrite the running+reconciliation_required
    work unit as complete; it returns a typed lane_release_unconfirmed blocker."""
    import hashlib
    import sys
    from phase_loop_runtime.launch_process_contract import (
        LaunchResponse,
        ReturnDescriptor,
        Termination,
    )
    from phase_loop_runtime.phase_worktree_executor import resolve_base_sha
    from phase_loop_runtime.state import load_work_unit_state

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=2, reason="ok", budget_bytes=budget
        ),
    )
    repo = make_repo(tmp_path / "wave-unconfirmed-release")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    body = (
        "# RUNNER\n\n"
        "## Acceptance Criteria\n"
        "- [ ] unconfirmed release fixture — proven by test, falsified by fails if test fails\n\n"
        "## Lane Index & Dependencies\n\n"
        "- SL-0 - Only lane; Depends on: (none); Blocks: (none); Parallel-safe: yes\n\n"
        "## Lanes\n\n"
        "### SL-0 - Only lane\n"
        "- **Owned files**: `src/only.py`\n"
        "- **Interfaces provided**: `only.out`\n"
        "- **Interfaces consumed**: none\n"
        "- **Parallel-safe**: yes\n"
        "- **Execution policy**: work_unit_kind=lane_execute\n"
        f"- verify: `{sys.executable} -c \"print(1)\"`\n"
    )
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=body)
    commit_fixture_paths(repo, "fixture", plan)

    scratch_dir = tmp_path / "laneexec-unrel-scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    patch_bytes = (
        b"diff --git a/src/only.py b/src/only.py\n"
        b"new file mode 100644\n"
        b"--- /dev/null\n"
        b"+++ b/src/only.py\n"
        b"@@ -0,0 +1 @@\n"
        b"+# unconfirmed release patch\n"
    )
    (scratch_dir / "return.patch").write_bytes(patch_bytes)
    patch_sha = hashlib.sha256(patch_bytes).hexdigest()

    def unconfirmed_release_place_lane(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        resp = LaunchResponse(
            request_id="req-unrel",
            reservation_id="res-unrel",
            attempt_id="run-" + "e" * 32,
            state="finished",
            code=None,
            snapshot_reason=None,
            seed_reason=None,
            admission_diagnostic=None,
            termination=Termination(reason="completed", signal=None, by="worker"),
            worker_invocations=1,
            envelope_digest="d" * 64,
            scratch_path=str(scratch_dir),
            tree_path=str(repo),
            return_=ReturnDescriptor(
                kind="patch",
                format="worker_proposal_bytes",
                path=str(scratch_dir / "return.patch"),
                sha256=patch_sha,
                byte_length=len(patch_bytes),
                base_commit=resolve_base_sha(Path(repo)),
            ),
            evidence=None,
            caller_context={},
        )
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id="res-unrel",
            released=False,
            launch_response=resp,
        )

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(lane_launch, "place_lane", unconfirmed_release_place_lane)
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))

    runner.run_loop(
        repo,
        roadmap,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )

    assert not (repo / "src" / "only.py").exists()
    events = read_events(repo)
    assert events[-1]["status"] == "blocked"
    assert events[-1]["blocker"]["blocker_summary"] == "lane_release_unconfirmed"
    units = list(load_work_unit_state(repo).values())
    assert len(units) == 1
    assert units[0].status == "running"
    assert units[0].policy.get("reconciliation_required") is True


def test_runner_concurrent_enabled_forwards_configured_timeout_to_place_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Placed wave workers forward lane_spec.launch_timeout_seconds into place_lane()
    (and fall back explicitly to DEFAULT_LANE_TIMEOUT_SECONDS when unset)."""
    from dataclasses import replace

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=2, reason="ok", budget_bytes=budget
        ),
    )
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")

    for label, configured, expected in (
        ("configured-300", 300, 300),
        ("unset-default", None, lane_launch.DEFAULT_LANE_TIMEOUT_SECONDS),
    ):
        repo = make_repo(tmp_path / f"wave-timeout-{label}")
        roadmap = repo / "specs" / "phase-plans-v1.md"
        plan = write_phase_plan(repo, "RUNNER", roadmap, body=_single_writer_body())
        commit_fixture_paths(repo, "fixture", plan)

        seen_timeouts: list[object] = []

        def _capture_place_lane(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
            seen_timeouts.append(kwargs.get("timeout_seconds"))
            return lane_launch.LaneLaunchOutcome(
                status="refused",
                route="laneexec",
                code="sandbox_launch_input_mismatch",
                reason="test_stop",
                executor=executor,
            )

        def _spec_with_timeout(req, _cfg=configured):
            spec = _make_spec(req.repo, req.executor)
            return replace(spec, launch_timeout_seconds=_cfg)

        monkeypatch.setattr(lane_launch, "place_lane", _capture_place_lane)
        monkeypatch.setattr(runner, "build_launch_spec", _spec_with_timeout)
        runner.run_loop(
            repo,
            roadmap,
            phase="RUNNER",
            dry_run=False,
            lane_scheduler_mode="concurrent",
            max_parallel_lanes=4,
            executor="codex",
        )
        assert seen_timeouts == [expected], (label, seen_timeouts)


def test_is_heavy_verification_command_unwraps_uv_run(tmp_path: Path) -> None:
    from phase_loop_runtime import lane_wave_executor

    tests_dir = tmp_path / "phase-loop-runtime" / "tests"
    tests_dir.mkdir(parents=True)
    narrow = tests_dir / "test_narrow.py"
    narrow.write_text("def test_ok(): pass\n", encoding="utf-8")

    # Whole-suite and parallel pytest invocations behind `uv run` MUST be rejected.
    assert lane_wave_executor._is_heavy_verification_command(
        ["uv", "run", "python", "-m", "pytest", "phase-loop-runtime/tests"], tmp_path
    )
    assert lane_wave_executor._is_heavy_verification_command(
        ["uv", "run", "python", "-m", "pytest", "-n", "auto", "phase-loop-runtime/tests/test_narrow.py"],
        tmp_path,
    )
    assert lane_wave_executor._is_heavy_verification_command(
        ["uv", "run", "--with", "pytest-xdist", "-m", "pytest", "phase-loop-runtime/tests"],
        tmp_path,
    )
    assert lane_wave_executor._is_heavy_verification_command(
        ["uv", "--directory", "phase-loop-runtime", "run", "pytest", "-n", "2", "tests/test_narrow.py"],
        tmp_path,
    )
    # Narrow serial pytest behind `uv run` remains allowed.
    assert not lane_wave_executor._is_heavy_verification_command(
        ["uv", "run", "python", "-m", "pytest", "-n", "0", "phase-loop-runtime/tests/test_narrow.py"],
        tmp_path,
    )
