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
    from phase_loop_runtime.launch_process_contract import (
        LaunchEvidence,
        LaunchResponse,
        ReturnDescriptor,
        Termination,
    )
    from phase_loop_runtime.phase_worktree_executor import resolve_base_sha
    from phase_loop_test_utils import build_fake_automation_output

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

    def _evidence(stdout_sha: str | None) -> LaunchEvidence:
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
            stdout_sha256=stdout_sha,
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
        stdout_sha: str | None,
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
            evidence=_evidence(stdout_sha),
            caller_context={},
        )

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: _make_spec(req.repo, req.executor))
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("LaneExec return path must never fall back to launch_with_spec"),
    )

    # 1. Positive: valid patch + digest-verified worker closeout stdout succeeds & cleans up worktree.
    repo_ok = make_repo(tmp_path / "wave-laneexec-patch")
    roadmap_ok = repo_ok / "specs" / "phase-plans-v1.md"
    plan_ok = write_phase_plan(repo_ok, "RUNNER", roadmap_ok, body=_single_writer_body())
    commit_fixture_paths(repo_ok, "fixture", plan_ok)
    scratch_ok = tmp_path / "scratch-ok"
    scratch_ok.mkdir()
    ok_stdout_bytes = build_fake_automation_output(status="complete", verification_status="passed").encode("utf-8")
    (scratch_ok / "stdout.log").write_bytes(ok_stdout_bytes)

    def laneexec_ok(unit, executor, *, cancelled, repo=None, spec=None, log_path=None, **kwargs):
        assert repo is not None
        resp = _make_resp(
            req_id="ok",
            repo=Path(repo),
            scratch=scratch_ok,
            patch_sha=hashlib.sha256(patch_bytes).hexdigest(),
            stdout_sha=hashlib.sha256(ok_stdout_bytes).hexdigest(),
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

    # 2. Negative: patch delivery alone with NO worker closeout/verification evidence MUST fail closed.
    repo_noclose = make_repo(tmp_path / "wave-laneexec-noclose")
    roadmap_noclose = repo_noclose / "specs" / "phase-plans-v1.md"
    plan_noclose = write_phase_plan(repo_noclose, "RUNNER", roadmap_noclose, body=_single_writer_body())
    commit_fixture_paths(repo_noclose, "fixture", plan_noclose)
    scratch_empty = tmp_path / "scratch-empty"
    scratch_empty.mkdir()

    def laneexec_no_closeout(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        resp = _make_resp(
            req_id="noclose",
            repo=Path(repo),
            scratch=scratch_empty,
            patch_sha=hashlib.sha256(patch_bytes).hexdigest(),
            stdout_sha=None,
        )
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id="res-noclose",
            released=True,
            launch_response=resp,
        )

    monkeypatch.setattr(lane_launch, "place_lane", laneexec_no_closeout)
    runner.run_loop(
        repo_noclose,
        roadmap_noclose,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert not (repo_noclose / "src" / "only.py").exists()
    noclose_events = read_events(repo_noclose)
    assert noclose_events[-1]["status"] == "blocked"
    assert noclose_events[-1]["blocker"]["blocker_summary"] == "untrusted_lane_closeout"

    # 3. Negative: worker closeout reporting verification_status=failed MUST fail closed even with a valid patch.
    repo_failed_ver = make_repo(tmp_path / "wave-laneexec-failed-ver")
    roadmap_failed_ver = repo_failed_ver / "specs" / "phase-plans-v1.md"
    plan_failed_ver = write_phase_plan(repo_failed_ver, "RUNNER", roadmap_failed_ver, body=_single_writer_body())
    commit_fixture_paths(repo_failed_ver, "fixture", plan_failed_ver)
    scratch_failed_ver = tmp_path / "scratch-failed-ver"
    scratch_failed_ver.mkdir()
    failed_stdout_bytes = build_fake_automation_output(
        status="complete", verification_status="failed"
    ).encode("utf-8")
    (scratch_failed_ver / "stdout.log").write_bytes(failed_stdout_bytes)

    def laneexec_failed_ver(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        resp = _make_resp(
            req_id="failedver",
            repo=Path(repo),
            scratch=scratch_failed_ver,
            patch_sha=hashlib.sha256(patch_bytes).hexdigest(),
            stdout_sha=hashlib.sha256(failed_stdout_bytes).hexdigest(),
        )
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id="res-failedver",
            released=True,
            launch_response=resp,
        )

    monkeypatch.setattr(lane_launch, "place_lane", laneexec_failed_ver)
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
    assert failed_ver_events[-1]["blocker"]["blocker_summary"] == "untrusted_lane_closeout"
    # Persisted work-unit status MUST be settled as "blocked" (never "complete") when closeout fails!
    from phase_loop_runtime.state import load_work_unit_state

    ok_units = list(load_work_unit_state(repo_ok).values())
    assert ok_units and all(u.status == "complete" for u in ok_units)
    failed_units = list(load_work_unit_state(repo_failed_ver).values())
    assert failed_units and all(u.status == "blocked" for u in failed_units)
    noclose_units = list(load_work_unit_state(repo_noclose).values())
    assert noclose_units and all(u.status == "blocked" for u in noclose_units)

    # 4. Negative: tampered stdout sha256 fails closed with lane_return_stdout_digest_mismatch.
    repo_bad_stdout = make_repo(tmp_path / "wave-laneexec-bad-stdout")
    roadmap_bad_stdout = repo_bad_stdout / "specs" / "phase-plans-v1.md"
    plan_bad_stdout = write_phase_plan(repo_bad_stdout, "RUNNER", roadmap_bad_stdout, body=_single_writer_body())
    commit_fixture_paths(repo_bad_stdout, "fixture", plan_bad_stdout)

    def laneexec_bad_stdout(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        resp = _make_resp(
            req_id="badstdout",
            repo=Path(repo),
            scratch=scratch_ok,
            patch_sha=hashlib.sha256(patch_bytes).hexdigest(),
            stdout_sha="f" * 64,
        )
        return lane_launch.LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            executor=executor,
            reservation_id="res-badstdout",
            released=True,
            launch_response=resp,
        )

    monkeypatch.setattr(lane_launch, "place_lane", laneexec_bad_stdout)
    runner.run_loop(
        repo_bad_stdout,
        roadmap_bad_stdout,
        phase="RUNNER",
        dry_run=False,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
        executor="codex",
    )
    assert not (repo_bad_stdout / "src" / "only.py").exists()
    bad_stdout_events = read_events(repo_bad_stdout)
    assert bad_stdout_events[-1]["status"] == "blocked"
    assert bad_stdout_events[-1]["blocker"]["blocker_summary"] == "lane_return_stdout_digest_mismatch"

    # 5. Negative: tampered patch sha256 fails closed with lane_return_digest_mismatch.
    repo_bad = make_repo(tmp_path / "wave-laneexec-bad-patch")
    roadmap_bad = repo_bad / "specs" / "phase-plans-v1.md"
    plan_bad = write_phase_plan(repo_bad, "RUNNER", roadmap_bad, body=_single_writer_body())
    commit_fixture_paths(repo_bad, "fixture", plan_bad)

    def tampered_place_lane(unit, executor, *, cancelled, repo=None, spec=None, **kwargs):
        resp = _make_resp(
            req_id="bad",
            repo=Path(repo),
            scratch=scratch_ok,
            patch_sha="0" * 64,
            stdout_sha=hashlib.sha256(ok_stdout_bytes).hexdigest(),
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
