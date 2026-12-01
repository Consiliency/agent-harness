"""Execute isolated lane waves after the runner's ordinary dispatch gates.

The journal deliberately has no automatic recovery: uncertain child/transport
state is evidence, never permission to launch another writer.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .baml_modular import BamlWorkerError
from .discovery import _owned_pattern_matches
from .lane_scheduler import select_ready_lane_wave, validate_concurrent_lane_ownership, worktree_assignments_for_wave
from .launcher import LaunchResult
from .models import HarnessLaneAssignment
from .observability import merge_launch_metadata, run_artifacts, stop_requested
from .phase_worktree_executor import (
    create_phase_worktree, current_branch, reclaim_phase_worktree,
    resolve_base_sha, teardown_phase_worktree, transfer_phase_worktree_dirty,
)
from .plan_ir import parse_phase_plan_ir
from .run_scratch import (
    RunScratchHandle,
    allocate_observed_run_tmp,
    cleanup_run_tmp,
    keep_run_tmp_from_env,
    run_tmp_dir_str,
)
from .runtime_paths import mkdir_non_group_writable, phase_loop_dir
from .worker_pool import PhaseWorkerJob, PhaseWorkerResult, run_phase_worker_pool, write_worker_summary


@dataclass(frozen=True)
class LaneExecutionResult:
    status: str  # serial, preview, complete, blocked
    reason: str
    metadata: dict


def _git(repo: Path, *args: str, env=None) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True, stderr=subprocess.PIPE).strip()


def snapshot_lane_outputs(repo: Path, head: str, paths: list[str]) -> str:
    """HEAD plus accepted outputs only; never borrow the parent's index."""
    if not paths:
        return head
    with tempfile.TemporaryDirectory(prefix="lane-index-", dir=run_tmp_dir_str()) as temporary:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
        _git(repo, "read-tree", head, env=env)
        _git(repo, "add", "--all", "--", *paths, env=env)
        tree = _git(repo, "write-tree", env=env)
        return _git(repo, "commit-tree", tree, "-p", head, "-m", "Lane dependency snapshot", env=env)


def _write_journal(path: Path, journal: dict) -> None:
    mkdir_non_group_writable(path.parent)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".journal-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(journal, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def lane_recovery_blocker(repo: Path, phase: str) -> dict:
    """Return recovery evidence; unrelated work-unit modes are not lane writers."""
    from .state import load_work_unit_state
    units = [key for key, state in load_work_unit_state(repo).items()
             if state.identity.phase == phase and state.status in {"running", "awaiting-closeout"}
             and state.policy.get("source") == "lane_scheduler"
             and state.policy.get("mode") == "concurrent"
             and not state.policy.get("dry_run", False)]
    journals = []
    for path in (phase_loop_dir(repo) / "lane-attempts").glob("*.json"):
        try:
            journal = json.loads(path.read_text())
            if journal.get("phase") == phase and any(
                record.get("status") in {"running", "transport_intent", "blocked"}
                for record in journal.get("lanes", {}).values()
            ):
                journals.append(str(path))
        except (OSError, ValueError, TypeError, AttributeError):
            journals.append(str(path))
    return {"journal_paths": journals, "work_unit_ids": units} if journals or units else {}


def resumed_lane_executor(repo: Path, plan: Path, phase: str) -> str | None:
    """Keep a completed partial attempt's author across runner resumes."""
    identity = hashlib.sha256(plan.read_bytes()).hexdigest()
    head = resolve_base_sha(repo)
    selected = None
    paths = (phase_loop_dir(repo) / "lane-attempts").glob("*.json")
    for path in sorted(paths, key=lambda item: item.stat().st_mtime):
        journal = json.loads(path.read_text())
        if (journal.get("phase"), journal.get("plan_identity"), journal.get("head")) == (phase, identity, head):
            if any(record.get("status") == "complete" for record in journal.get("lanes", {}).values()):
                selected = journal.get("executor")
    return selected


_PLACED_SUCCESS_STATUSES = frozenset({"dispatched", "launched", "completed", "dry_run", "succeeded"})


def _import_laneexec_return(handle: Any, outcome: Any) -> tuple[str | None, str | None]:
    """Verify and apply a LaneExec ``launch_response.return_`` patch into the lane worktree,
    and load any captured worker stdout/closeout artifact from ``launch_response.scratch_path``.

    Returns ``(captured_closeout_output, error_code)``. Never fabricates closeout or
    verification status when no worker closeout output exists. Any missing, symlinked,
    digest-mismatched, base-mismatched, unsupported, or unapplicable patch—or any captured
    stdout digest mismatch against ``evidence.stdout_sha256``—fails closed with a typed code.
    """
    launch_resp = getattr(outcome, "launch_response", None)
    if launch_resp is None:
        return None, None

    def _read_regular_bytes(file_path: Path) -> tuple[bytes | None, str | None]:
        try:
            info = os.lstat(file_path)
        except FileNotFoundError:
            return None, "missing"
        except OSError:
            return None, "unreadable"
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return None, "invalid"
        try:
            return file_path.read_bytes(), None
        except OSError:
            return None, "unreadable"

    ret = getattr(launch_resp, "return_", None)
    if ret is not None:
        if getattr(ret, "kind", None) != "patch":
            return None, "lane_return_unsupported_kind"
        raw_path = getattr(ret, "path", None)
        expected_sha = getattr(ret, "sha256", None)
        expected_len = getattr(ret, "byte_length", None)
        expected_base = getattr(ret, "base_commit", None)
        if not isinstance(raw_path, str) or not raw_path or not isinstance(expected_sha, str):
            return None, "lane_return_invalid"
        patch_bytes, read_err = _read_regular_bytes(Path(raw_path))
        if read_err is not None or patch_bytes is None:
            return None, f"lane_return_{read_err}"
        if isinstance(expected_len, int) and len(patch_bytes) != expected_len:
            return None, "lane_return_digest_mismatch"
        if hashlib.sha256(patch_bytes).hexdigest() != expected_sha:
            return None, "lane_return_digest_mismatch"
        if isinstance(expected_base, str) and expected_base:
            if resolve_base_sha(handle.worktree_path) != expected_base:
                return None, "lane_return_base_mismatch"
        if patch_bytes:
            proc = subprocess.run(
                ["git", "-C", str(handle.worktree_path), "apply", "--whitespace=nowarn", "-"],
                input=patch_bytes,
                capture_output=True,
                check=False,
            )
            if proc.returncode != 0:
                return None, "lane_return_patch_apply_failed"

    # Load actual captured worker stdout/closeout artifact (never synthesize passed verification).
    evidence = getattr(launch_resp, "evidence", None)
    expected_stdout_sha = getattr(evidence, "stdout_sha256", None) if evidence is not None else None
    scratch_raw = getattr(launch_resp, "scratch_path", None)
    captured_output: str | None = None
    if isinstance(scratch_raw, str) and scratch_raw:
        scratch_dir = Path(scratch_raw)
        for candidate_name in ("stdout.log", "stdout.txt"):
            raw_stdout, stdout_err = _read_regular_bytes(scratch_dir / candidate_name)
            if stdout_err == "missing":
                continue
            if stdout_err is not None or raw_stdout is None:
                return None, "lane_return_stdout_invalid"
            if isinstance(expected_stdout_sha, str) and expected_stdout_sha:
                if hashlib.sha256(raw_stdout).hexdigest() != expected_stdout_sha:
                    return None, "lane_return_stdout_digest_mismatch"
            captured_output = raw_stdout.decode("utf-8", errors="replace")
            break
    if isinstance(expected_stdout_sha, str) and expected_stdout_sha and captured_output is None:
        return None, "lane_return_stdout_digest_mismatch"
    return captured_output, None


def _launch_result_from_outcome(
    outcome: Any,
    spec: Any,
    artifacts: dict[str, Path],
    *,
    handle: Any = None,
    captured_output: str | None = None,
) -> LaunchResult:
    existing = getattr(outcome, "launch_result", None)
    if isinstance(existing, LaunchResult):
        return existing
    returncode = 0
    launch_resp = getattr(outcome, "launch_response", None)
    term = getattr(launch_resp, "termination", None) if launch_resp is not None else None
    evidence = getattr(launch_resp, "evidence", None) if launch_resp is not None else None
    exit_status = getattr(evidence, "exit_status", None) if evidence is not None else None
    if isinstance(exit_status, int) and not isinstance(exit_status, bool):
        returncode = exit_status
    log_file = artifacts.get("log")
    output = ""
    if log_file is not None and log_file.is_file():
        try:
            output = log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            output = ""
    if not output.strip() and isinstance(captured_output, str) and captured_output.strip():
        output = captured_output
    laneexec_completed = (
        launch_resp is not None
        and getattr(launch_resp, "state", None) == "finished"
        and getattr(launch_resp, "code", None) is None
        and term is not None
        and getattr(term, "reason", None) == "completed"
        and int(getattr(launch_resp, "worker_invocations", 0) or 0) >= 1
        and returncode == 0
    )
    supervisor_receipt = None
    if (
        handle is not None
        and getattr(outcome, "released", None) is True
        and laneexec_completed
        and getattr(handle, "lease_authority", None) is not None
    ):
        supervisor_receipt = {
            "generation": handle.generation,
            "receipt_binding": handle.lease_identity,
            "process_tree_empty": True,
            "terminal_status": "complete",
        }
    return LaunchResult(
        command=list(getattr(spec, "command", ())),
        returncode=returncode,
        output=output,
        executor=str(getattr(outcome, "executor", None) or getattr(spec, "executor", "")),
        log_path=str(log_file) if log_file is not None else None,
        supervisor_receipt=supervisor_receipt,
        dry_run=bool(getattr(outcome, "status", None) == "dry_run"),
    )


def _run_placed_lane_workers(
    repo: Path,
    roadmap: Path,
    placed_items: list[tuple[Any, Any, HarnessLaneAssignment, Any, dict[str, Path], RunScratchHandle]],
    *,
    phase_prefix: str,
    attempt: str,
    place_lane_worker: Callable,
    max_workers: int,
) -> tuple[dict[str, PhaseWorkerResult], dict[str, Any], dict[str, str]]:
    """Run writable ``lane_execute`` wave units concurrently through ``place_lane_worker``."""
    worker_count = max(1, min(max_workers, len(placed_items)))
    outcomes: dict[str, Any] = {}
    worker_results: dict[str, PhaseWorkerResult] = {}

    def _invoke(item: tuple[Any, Any, HarnessLaneAssignment, Any, dict[str, Path], RunScratchHandle]):
        lane, handle, assignment, spec, artifacts, scratch = item
        if assignment.work_unit_kind != "lane_execute":
            raise ValueError("non-writer work unit cannot enter writer placement route")
        outcome = place_lane_worker(handle, assignment, spec, artifacts, scratch)
        return lane.lane_id, handle, spec, artifacts, outcome

    return_errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=worker_count) as pool_exec:
        futures = [pool_exec.submit(_invoke, item) for item in placed_items]
        for future in as_completed(futures):
            lane_id, handle, spec, artifacts, outcome = future.result()
            outcomes[lane_id] = outcome
            status = getattr(outcome, "status", None)
            code = getattr(outcome, "code", None)
            if status in _PLACED_SUCCESS_STATUSES and code is None:
                captured_output, return_err = _import_laneexec_return(handle, outcome)
                if return_err is not None:
                    return_errors[lane_id] = return_err
                    continue
                result = _launch_result_from_outcome(
                    outcome, spec, artifacts, handle=handle, captured_output=captured_output
                )
                job_phase = f"{phase_prefix}-{lane_id}-{attempt}"
                summary = {
                    "phase": job_phase,
                    "returncode": result.returncode,
                    "executor": result.executor,
                    "log_path": result.log_path,
                    "supervisor_receipt": result.supervisor_receipt,
                    "terminal_status": "blocked" if result.failed else "unknown",
                    "verification_status": "blocked" if result.failed else "not_run",
                    "status_source": "launch_failure" if result.failed else "awaiting_trusted_closeout",
                    "route": "lane_placement",
                }
                summary_path = write_worker_summary(repo, roadmap, job_phase, summary)
                worker_results[lane_id] = PhaseWorkerResult(
                    phase=job_phase,
                    result=result,
                    summary_path=summary_path,
                    terminal_summary=summary,
                )
    return worker_results, outcomes, return_errors


def execute_lane_waves(
    *, repo: Path, roadmap: Path, plan: Path, phase: str, executor: str,
    max_workers: int, prepare: Callable, trusted_closeout: Callable,
    event: Callable, dry_run: bool = False, pool: Callable = run_phase_worker_pool,
    caller_run_id: str | None = None, keep_run_tmp: bool = False,
    place_lane_worker: Callable | None = None,
    on_lane_settled: Callable[[str, str], None] | None = None,
) -> LaneExecutionResult:
    """Prepare a whole wave, drain it, then journal and transport each lane.

    ``prepare`` receives an actual creator-returned assignment and returns an
    already resolved launch spec. It must not launch a provider.
    """
    if max_workers < 1:
        raise ValueError("max_parallel_lanes must be positive")
    if recovery := lane_recovery_blocker(repo, phase):
        return LaneExecutionResult("blocked", "lane_recovery_required", recovery)
    ir = parse_phase_plan_ir(plan)
    if ir.diagnostics or not ir.lanes:
        return LaneExecutionResult("serial", "no_verified_lanes", {})
    if any(lane.execution_policy and lane.execution_policy.executor not in {None, executor} for lane in ir.lanes):
        return LaneExecutionResult("serial", "executor_pin_conflict", {})
    head = resolve_base_sha(repo)
    plan_identity = hashlib.sha256(plan.read_bytes()).hexdigest()
    attempt = uuid.uuid4().hex
    journal = {"phase": phase, "executor": executor, "plan_identity": plan_identity, "attempt": attempt, "head": head, "lanes": {}}
    journal_path = phase_loop_dir(repo) / "lane-attempts" / f"{attempt}.json"
    completed: list[str] = []
    accepted_paths: list[str] = []
    for path in sorted(journal_path.parent.glob("*.json"), key=lambda p: p.stat().st_mtime):
        previous = json.loads(path.read_text())
        if (previous.get("phase"), previous.get("plan_identity"), previous.get("head")) == (phase, plan_identity, head):
            journal, journal_path = previous, path
            attempt = journal["attempt"]
    if journal.get("executor") != executor:
        return LaneExecutionResult("blocked", "executor_pin_conflict", journal)
    for lane_id, record in journal["lanes"].items():
        if record["status"] == "complete":
            completed.append(lane_id)
            accepted_paths.extend(record.get("paths", []))
    first = select_ready_lane_wave(ir, mode="concurrent", completed_lane_ids=tuple(completed))
    if len(completed) != len(ir.lanes):
        if first.status != "ready" or first.ready_wave is None:
            return LaneExecutionResult("serial", "ownership_ambiguous", {"decision": first.to_json()})
        if place_lane_worker is None and (
            max_workers == 1 or (not completed and len(first.ready_wave.lane_ids) < 2)
        ):
            return LaneExecutionResult("serial", "serial_selection", {})
    if dry_run:
        return LaneExecutionResult("preview", "ready", {"decision": first.to_json(), "max_workers": max_workers})
    lane_by_id = {lane.lane_id: lane for lane in ir.lanes}
    started = bool(completed)
    while len(completed) < len(ir.lanes):
        decision = select_ready_lane_wave(ir, mode="concurrent", completed_lane_ids=tuple(completed))
        if decision.status != "ready" or decision.ready_wave is None:
            return LaneExecutionResult("blocked" if started else "serial", "ownership_ambiguous", journal)
        lanes = [lane_by_id[lane_id] for lane_id in decision.ready_wave.lane_ids[:max_workers]]
        handles, jobs, specs = {}, [], {}
        placed_items: list[tuple[Any, Any, HarnessLaneAssignment, Any, dict[str, Path], RunScratchHandle]] = []
        scratch_handles: dict[str, RunScratchHandle] = {}
        keep_tmp = bool(keep_run_tmp or keep_run_tmp_from_env())
        launched = False
        transferred = set()
        workers = {}
        try:
            try:
                base = snapshot_lane_outputs(repo, head, accepted_paths)
                branch = current_branch(repo)
                for lane in lanes:
                    job_id = f"{phase}-{lane.lane_id}-{attempt}"
                    handle = create_phase_worktree(repo, phase=job_id, target_branch=branch, base_sha=base)
                    handles[lane.lane_id] = handle
                assignments = worktree_assignments_for_wave(repo, lanes, branch=branch, mode="concurrent", handles=handles)
                if validate_concurrent_lane_ownership(lanes, assignments=assignments, expected_base_sha=base):
                    raise ValueError("invalid creator-returned assignments")
                if len({a.worktree_path for a in assignments}) != len(lanes):
                    raise ValueError("duplicate worktree assignment")
                for lane, assignment in zip(lanes, assignments):
                    handle = handles[lane.lane_id]
                    if resolve_base_sha(handle.worktree_path) != base:
                        raise ValueError("worktree base mismatch")
                    lane_assignment = HarnessLaneAssignment.from_lane(
                        phase=phase, lane=lane,
                        work_unit_kind=decision.ready_wave.work_unit_kinds[lane.lane_id],
                        worktree_assignment=assignment,
                        metadata={"plan_identity": plan_identity, "attempt": attempt,
                                  "closeout_mode": "manual", "phase_closeout_allowed": False},
                    )
                    spec = prepare(handle, lane_assignment)
                    is_non_pi_placed = (
                        place_lane_worker is not None
                        and lane_assignment.work_unit_kind == "lane_execute"
                        and getattr(spec, "executor", None) in {"claude", "codex", "opencode"}
                    )
                    if not is_non_pi_placed and not spec.available:
                        raise ValueError("lane launch spec unavailable")
                    specs[lane.lane_id] = spec
                    artifacts = run_artifacts(repo, f"{phase}-{lane.lane_id}-{attempt}", "execute", len(completed) + 1, spec)
                    scratch = allocate_observed_run_tmp(
                        repo,
                        artifacts["root"],
                        run_id=artifacts["root"].name,
                        keep_run_tmp=keep_tmp,
                    )
                    scratch_handles[lane.lane_id] = scratch
                    artifacts["tmp"] = scratch.tmp_dir
                    merge_launch_metadata(artifacts.get("metadata"), {"tmp_dir": str(scratch.tmp_dir)})
                    if place_lane_worker is not None and lane_assignment.work_unit_kind == "lane_execute":
                        placed_items.append((lane, handle, lane_assignment, spec, artifacts, scratch))
                    else:
                        jobs.append(PhaseWorkerJob(
                            phase=f"{phase}-{lane.lane_id}-{attempt}", spec=spec, log_path=artifacts["log"],
                            heartbeat_path=artifacts["heartbeat"], worktree_handle=handle,
                            caller_run_id=caller_run_id, lease_authority=handle.lease_authority,
                            run_tmp_dir=scratch.tmp_dir,
                        ))
                    journal["lanes"][lane.lane_id] = {
                        "status": "prepared", "base": base, "generation": handle.generation,
                        "worktree": str(handle.worktree_path), "branch": handle.temp_branch,
                        "work_unit_kind": lane_assignment.work_unit_kind,
                        "route": (
                            "lane_placement"
                            if place_lane_worker is not None and lane_assignment.work_unit_kind == "lane_execute"
                            else "interim_local"
                        ),
                        "artifacts": {k: str(v) for k, v in artifacts.items()},
                    }
            except BamlWorkerError:
                # Prompt evaluation failed, not worktree preparation. Preserve the
                # typed outage; the finally below reclaims this unlaunched wave.
                raise
            except Exception:
                # No child in this wave has started. Do not expose exception text
                # (which can contain host paths) in portable decision metadata.
                # When placement routing is enabled, fail closed as a typed blocker
                # instead of returning serial and falling back to an unplaced launch.
                return LaneExecutionResult(
                    "blocked" if (started or place_lane_worker is not None) else "serial",
                    "worktree_unavailable",
                    journal,
                )
            if stop_requested(repo):
                return LaneExecutionResult("blocked", "operator_halt", journal)
            for lane in lanes:
                journal["lanes"][lane.lane_id]["status"] = "running"
            _write_journal(journal_path, journal)
            for lane in lanes:
                event(lane.lane_id, {"attempt": attempt, "plan_identity": plan_identity, "max_workers": max_workers})
            # Check again immediately before the bounded pool, not only before specs.
            if stop_requested(repo):
                for lane in lanes:
                    journal["lanes"][lane.lane_id]["status"] = "cancelled_before_launch"
                _write_journal(journal_path, journal)
                return LaneExecutionResult("blocked", "operator_halt", journal)
            launched = started = True
            workers = {}
            if placed_items:
                placed_workers, placed_outcomes, return_errors = _run_placed_lane_workers(
                    repo,
                    roadmap,
                    placed_items,
                    phase_prefix=phase,
                    attempt=attempt,
                    place_lane_worker=place_lane_worker,  # type: ignore[arg-type]
                    max_workers=max_workers,
                )
                workers.update(placed_workers)
                refused_reason: str | None = None
                for lane_id, outcome in placed_outcomes.items():
                    record = journal["lanes"][lane_id]
                    if hasattr(outcome, "to_json"):
                        record["placement"] = outcome.to_json()
                    status = getattr(outcome, "status", None)
                    code = getattr(outcome, "code", None)
                    outcome_executor = getattr(outcome, "executor", None)
                    if status == "uncertain":
                        # Preserve running record for reconciliation; worker may still hold a live claim.
                        record["status"] = "running"
                        if refused_reason is None:
                            refused_reason = str(
                                code or getattr(outcome, "reason", None) or "launch_uncertain"
                            )
                    elif status not in _PLACED_SUCCESS_STATUSES or code is not None:
                        record["status"] = "blocked"
                        if refused_reason is None:
                            refused_reason = str(
                                code or getattr(outcome, "reason", None) or "lane_placement_refused"
                            )
                    elif outcome_executor is not None and outcome_executor != executor:
                        record["status"] = "blocked"
                        if on_lane_settled is not None:
                            on_lane_settled(lane_id, "blocked")
                        if refused_reason is None:
                            refused_reason = "executor_binding_mismatch"
                    elif lane_id in return_errors:
                        record["status"] = "blocked"
                        if on_lane_settled is not None:
                            on_lane_settled(lane_id, "blocked")
                        if refused_reason is None:
                            refused_reason = return_errors[lane_id]
                if refused_reason is not None:
                    # Any sibling lane in the same wave whose placement succeeded before a peer
                    # failed closeout/return validation must also settle as blocked (never left
                    # running/complete without transport).
                    if on_lane_settled is not None:
                        for sib_id, sib_outcome in placed_outcomes.items():
                            if getattr(sib_outcome, "status", None) != "uncertain" and journal["lanes"][sib_id].get("status") != "complete":
                                on_lane_settled(sib_id, "blocked")
                    _write_journal(journal_path, journal)
                    return LaneExecutionResult("blocked", refused_reason, journal)
            if jobs:
                pool_results = {worker.phase: worker for worker in pool(repo, roadmap, jobs, max_workers=max_workers)}
                for job in jobs:
                    # Map back to lane_id via prefix/suffix match.
                    for lane in lanes:
                        if job.phase == f"{phase}-{lane.lane_id}-{attempt}":
                            workers[lane.lane_id] = pool_results.get(job.phase)
                            break
            for lane in lanes:
                record = journal["lanes"][lane.lane_id]
                worker = workers.get(lane.lane_id)
                if worker is None or not trusted_closeout(worker.result, specs[lane.lane_id]).get("closeout_trusted"):
                    record["status"] = "blocked"
                    if on_lane_settled is not None:
                        for rem_lane in lanes:
                            if rem_lane.lane_id not in transferred:
                                on_lane_settled(rem_lane.lane_id, "blocked")
                    _write_journal(journal_path, journal)
                    return LaneExecutionResult("blocked", "untrusted_lane_closeout", journal)
                record["status"] = "transport_intent"
                _write_journal(journal_path, journal)
                transfer = transfer_phase_worktree_dirty(
                    repo, handles[lane.lane_id],
                    owns_path=lambda path, patterns=lane.owned_files: path in patterns or any(_owned_pattern_matches(path, pattern) for pattern in patterns),
                )
                if not transfer.applied:
                    record["status"] = "blocked"
                    if on_lane_settled is not None:
                        for rem_lane in lanes:
                            if rem_lane.lane_id not in transferred:
                                on_lane_settled(rem_lane.lane_id, "blocked")
                    _write_journal(journal_path, journal)
                    return LaneExecutionResult("blocked", "lane_transport_refused", journal)
                changed = _git(handles[lane.lane_id].worktree_path, "diff", "--name-only", "-z", base, "HEAD")
                paths = [path for path in changed.split("\0") if path]
                accepted_paths.extend(paths)
                record.update(status="complete", paths=paths)
                if on_lane_settled is not None:
                    on_lane_settled(lane.lane_id, "complete")
                _write_journal(journal_path, journal)
                completed.append(lane.lane_id)
                transferred.add(lane.lane_id)
        except BamlWorkerError:
            raise
        except Exception:
            # Running/intent records deliberately survive both launch and apply errors.
            return LaneExecutionResult("blocked", "lane_recovery_required", journal)
        finally:
            for lane_id, handle in handles.items():
                worker = workers.get(lane_id)
                if lane_id in transferred and worker is not None:
                    teardown_phase_worktree(repo, handle, transferred_to_parent=True,
                                            supervisor_receipt=worker.result.supervisor_receipt)
                authority = handle.lease_authority
                if authority is not None and authority.is_open():
                    authority.close()
                if not launched:
                    reclaim_phase_worktree(repo, handle)
                lane_scratch = scratch_handles.get(lane_id)
                if lane_scratch is not None:
                    lane_record = journal["lanes"].get(lane_id)
                    lane_ok = isinstance(lane_record, dict) and lane_record.get("status") == "complete"
                    cleanup_result = cleanup_run_tmp(
                        lane_scratch,
                        succeeded=lane_ok,
                        keep_run_tmp=keep_tmp,
                    )
                    if isinstance(lane_record, dict) and cleanup_result:
                        lane_record["run_tmp_cleanup"] = cleanup_result
    try:
        journal["integrated_snapshot"] = snapshot_lane_outputs(repo, head, accepted_paths)
        _write_journal(journal_path, journal)
    except (OSError, subprocess.SubprocessError):
        return LaneExecutionResult("blocked", "integrated_snapshot_unavailable", journal)
    return LaneExecutionResult("complete", "accepted", journal)
