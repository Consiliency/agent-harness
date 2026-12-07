from __future__ import annotations

import json
import math
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from time import time
from typing import Any

from .launcher import LaunchResult, LaunchSpec, launch_with_spec
from .observability import write_terminal_summary
from .runtime_paths import phase_loop_dir

_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _check_json_depth(raw: str, *, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON nesting depth exceeds {max_depth}")
        elif ch in "}]" and depth > 0:
            depth -= 1


def _loads_strict_json(raw: str) -> Any:
    _check_json_depth(raw)
    return json.loads(
        raw,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


@dataclass(frozen=True)
class PhaseWorkerJob:
    phase: str
    spec: LaunchSpec
    log_path: Path | None = None
    heartbeat_path: Path | None = None
    dry_run: bool = False
    stream_output: bool = False
    heartbeat_interval_seconds: float = 30.0
    quiet_warning_seconds: float = 300.0
    quiet_blocker_seconds: float = 900.0
    worktree_handle: object | None = None
    caller_run_id: str | None = None
    lease_authority: object | None = None
    dependency_task: object | None = None
    closeout_mode: str = "manual"
    run_tmp_dir: Path | None = None


@dataclass(frozen=True)
class PhaseWorkerResult:
    phase: str
    result: LaunchResult
    summary_path: Path
    terminal_summary: dict[str, object]


def worker_summary_path(repo: Path, roadmap: Path, phase: str) -> Path:
    return phase_loop_dir(repo) / _roadmap_slug(repo, roadmap) / "workers" / f"{phase}.summary.json"


def write_worker_summary(repo: Path, roadmap: Path, phase: str, summary: dict[str, Any]) -> Path:
    path = worker_summary_path(repo, roadmap, phase)
    write_terminal_summary(path, {"phase": phase, **summary})
    return path


def read_worker_summary(
    repo: Path,
    roadmap: Path,
    phase: str,
    *,
    stale_after_seconds: float = 1.0,
) -> dict[str, Any]:
    path = worker_summary_path(repo, roadmap, phase)
    if not path.exists():
        return {"status": "missing", "path": str(path)}
    try:
        data = _loads_strict_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return {"status": "missing", "path": str(path)}
        age_seconds = max(0.0, time() - stat.st_mtime)
        status = "torn" if age_seconds >= stale_after_seconds and stat.st_size > 0 else "pending"
        return {
            "status": status,
            "path": str(path),
            "size": stat.st_size,
            "age_seconds": age_seconds,
            "error": str(exc),
        }
    if not isinstance(data, dict):
        return {"status": "malformed", "path": str(path), "summary": data}
    return {"status": "ok", "path": str(path), "summary": data}


def run_phase_worker_pool(
    repo: Path,
    roadmap: Path,
    jobs: tuple[PhaseWorkerJob, ...] | list[PhaseWorkerJob],
    *,
    max_workers: int | None = None,
    run_mode: str | None = None,
) -> tuple[PhaseWorkerResult, ...]:
    """Launch ``jobs`` on worker threads. agent-harness#2051: ``run_mode`` (or the enclosing
    run's mode, captured in this thread) is handed to every worker, which checks its spec
    and runs under that mode; a worker thread does not inherit it otherwise."""
    from .governed_review import active_run_mode

    if not jobs:
        return ()
    mode = run_mode if run_mode is not None else active_run_mode()
    worker_count = max_workers or min(len(jobs), os.cpu_count() or 1)
    worker_count = max(1, min(worker_count, len(jobs)))
    by_phase = {job.phase: index for index, job in enumerate(jobs)}
    results: list[PhaseWorkerResult] = []
    try:
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {executor.submit(_run_one, repo, roadmap, job, mode): job for job in jobs}
            for future in as_completed(futures):
                results.append(future.result())
    finally:
        from .executable_dependency_startup import release_unstarted_dependency_task

        for job in jobs:
            release_unstarted_dependency_task(job.dependency_task)  # type: ignore[arg-type]
    return tuple(sorted(results, key=lambda item: by_phase[item.phase]))


def _run_one(repo: Path, roadmap: Path, job: PhaseWorkerJob, run_mode: str | None = None) -> PhaseWorkerResult:
    import contextlib

    from .executable_dependency_startup import bind_child_dependency_task
    from .governed_review import require_executor_allowed, run_mode_scope
    from .run_scratch import run_tmp_context

    # agent-harness#2051: refuse a routed spec under the run's mode before anything runs or
    # is summarised.
    require_executor_allowed(getattr(job.spec, "executor", None), boundary="launcher", run_mode=run_mode)
    scope = run_mode_scope(run_mode) if run_mode is not None else contextlib.nullcontext()
    with scope, bind_child_dependency_task(job.dependency_task), run_tmp_context(job.run_tmp_dir):  # type: ignore[arg-type]
        result = launch_with_spec(
            job.spec,
            dry_run=job.dry_run,
            log_path=job.log_path,
            heartbeat_path=job.heartbeat_path,
            stream_output=job.stream_output,
            heartbeat_interval_seconds=job.heartbeat_interval_seconds,
            quiet_warning_seconds=job.quiet_warning_seconds,
            quiet_blocker_seconds=job.quiet_blocker_seconds,
            caller_run_id=job.caller_run_id,
            lease_authority=job.lease_authority,
        )
    summary = {
        "phase": job.phase,
        "returncode": result.returncode,
        "executor": result.executor,
        "log_path": result.log_path,
        "supervisor_receipt": result.supervisor_receipt,
    }
    if job.worktree_handle is None:
        summary.update(
            {
                "terminal_status": "blocked" if result.failed else "complete",
                "verification_status": "blocked" if result.failed else "passed",
                "status_source": "legacy_returncode",
            }
        )
    else:
        summary.update(
            {
                "terminal_status": "blocked" if result.failed else "unknown",
                "verification_status": "blocked" if result.failed else "not_run",
                "status_source": "launch_failure" if result.failed else "awaiting_trusted_closeout",
            }
        )
    if result.failed and job.worktree_handle is not None:
        handle = job.worktree_handle
        if isinstance(handle, dict):
            recoverable_generation = {
                key: handle.get(key)
                for key in ("generation", "worktree_path", "temp_branch")
            }
        else:
            recoverable_generation = {
                key: getattr(handle, key, None)
                for key in ("generation", "worktree_path", "temp_branch")
            }
        worktree_path = recoverable_generation.get("worktree_path")
        if isinstance(worktree_path, Path):
            recoverable_generation["worktree_path"] = str(worktree_path)
        summary["recoverable_generation"] = recoverable_generation
    path = write_worker_summary(repo, roadmap, job.phase, summary)
    return PhaseWorkerResult(phase=job.phase, result=result, summary_path=path, terminal_summary=summary)


def _roadmap_slug(repo: Path, roadmap: Path) -> str:
    try:
        value = str(roadmap.relative_to(repo))
    except ValueError:
        value = roadmap.name
    return "".join(char if char.isalnum() or char in "._-" else "-" for char in value).strip("-") or "roadmap"
