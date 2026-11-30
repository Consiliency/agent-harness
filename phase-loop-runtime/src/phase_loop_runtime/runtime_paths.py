from __future__ import annotations

import os
import subprocess
import re
from pathlib import Path


PHASE_LOOP_DIRNAME = ".phase-loop"
LEGACY_PHASE_LOOP_PARENT = ".codex"
LEGACY_PHASE_LOOP_DIRNAME = "phase-loop"
EXCLUDE_ENTRIES = (".phase-loop/", ".codex/phase-loop/")


def _resolve_stored_path(raw_path: str, path: Path) -> Path | None:
    """Resolve an absolute stored ledger path, preserving nonexistent old roots
    (``FileNotFoundError`` for relocated repos) and valid directory ``..`` traversal
    (including across existing directories ahead of a missing old checkout) while
    failing closed on malformed OS paths such as ``ENOTDIR`` (including trailing
    ``/`` or ``/.`` on regular files and ``file/..`` direct or via symlinks on Python
    3.12), ``ENAMETOOLONG``, symlink loops, dangling symlinks, any unpaired UTF-16
    surrogate, embedded null bytes, or ``..`` backtracking through missing components."""
    try:
        if any(len(part.encode("utf-8")) > 255 for part in path.parts):
            return None
        try:
            # Validate the UNNORMALIZED raw string through the OS kernel (follows final
            # symlinks and preserves trailing `/` / `/.`, catching ENOTDIR consistently
            # on Python 3.12 and 3.14) while allowing valid directory `..` traversal.
            os.stat(raw_path)
            return path.resolve(strict=True)
        except FileNotFoundError:
            # Walk left-to-right so `..` through still-existing directories (e.g.
            # `/tmp/hop/../deleted-old-root`) succeeds while `..` after a missing
            # component or a dangling symlink fails closed.
            cur = Path(path.anchor)
            missing = False
            for part in path.parts[1:]:
                if missing:
                    if part == "..":
                        return None
                    cur = cur / part
                    continue
                nxt = cur / part
                try:
                    os.stat(nxt)
                    cur = nxt
                except FileNotFoundError:
                    if part == "..":
                        return None
                    try:
                        os.lstat(nxt)
                    except FileNotFoundError:
                        missing = True
                        cur = nxt
                    else:
                        # Entry exists as a dangling symlink -> fail closed.
                        return None
            resolved = path.resolve(strict=False)
            if ".." in resolved.parts or any(
                len(part.encode("utf-8")) > 255 for part in resolved.parts
            ):
                return None
            return resolved
    except (OSError, ValueError, RuntimeError):
        return None


def roadmap_paths_match(
    stored_repo: object,
    stored_roadmap: object,
    repo: Path,
    roadmap: Path,
) -> tuple[bool, bool]:
    """Decide whether a persisted roadmap path refers to the same roadmap as the
    live ``roadmap``, tolerating a relocated repo root (ah#85 sub-fix C).

    Persisted state/events store ABSOLUTE ``repo``/``roadmap`` paths. When
    ``.phase-loop/`` is replayed from a moved/renamed/copied repo root, an
    absolute-equality gate discards every persisted status (all-unplanned). Both
    ``repo`` and ``roadmap`` are persisted alongside each other, so the roadmap's
    repo-relative subpath is portable across roots.

    Returns ``(matches, relocated)``:
    - ``(True, False)``  — identical absolute paths (unchanged legacy behavior).
    - ``(True, True)``   — matched only via repo-relative subpath (roots differ).
    - ``(False, False)`` — different relative roadmap, or the stored path cannot be
      expressed relative to its stored repo root (conscious no-regression fallback
      to non-match; content-SHA provenance remains the integrity backstop).
    """
    if not isinstance(stored_roadmap, (str, os.PathLike)) or not isinstance(
        stored_repo, (str, os.PathLike)
    ):
        return (False, False)
    try:
        stored_roadmap_str = os.fspath(stored_roadmap)
        stored_repo_str = os.fspath(stored_repo)
    except TypeError:
        return (False, False)
    if (
        not isinstance(stored_roadmap_str, str)
        or not isinstance(stored_repo_str, str)
        or not stored_roadmap_str
        or not stored_repo_str
    ):
        return (False, False)
    # Ledger paths are absolute by contract (Consiliency/agent-harness#264). Validate
    # BOTH `stored_roadmap` and `stored_repo` before the same-roadmap fast path so a
    # relative, empty, or malformed `stored_repo` (e.g. `.`, `/dev/null/repo`,
    # overlong component, or embedded null byte) cannot pass attribution even when
    # `stored_roadmap` resolves to the active roadmap.
    # ah#238 (comprehensive follow-up): untrusted ledger event fields must fall through
    # to `(False, False)` rather than crash reconciliation on malformed paths.
    try:
        stored_roadmap_path = Path(stored_roadmap_str)
        stored_repo_path = Path(stored_repo_str)
        if not stored_roadmap_path.is_absolute() or not stored_repo_path.is_absolute():
            return (False, False)
    except (OSError, ValueError, RuntimeError, TypeError):
        return (False, False)
    resolved_stored_roadmap = _resolve_stored_path(stored_roadmap_str, stored_roadmap_path)
    resolved_stored_repo = _resolve_stored_path(stored_repo_str, stored_repo_path)
    if resolved_stored_roadmap is None or resolved_stored_repo is None:
        return (False, False)
    try:
        current = roadmap.resolve()
    except (OSError, ValueError, RuntimeError):
        current = roadmap
    # Fast path: identical absolute roadmap (existing same-root state matches here).
    if resolved_stored_roadmap == current:
        return (True, False)
    # Portable path: compare repo-relative subpaths. ``relative_to`` is lexical, so a
    # stale stored root that no longer exists on this host still relativizes.
    try:
        stored_rel = resolved_stored_roadmap.relative_to(resolved_stored_repo)
        current_rel = current.relative_to(repo.resolve())
    except (ValueError, OSError, RuntimeError, TypeError):
        return (False, False)
    if stored_rel == current_rel:
        return (True, True)
    return (False, False)


def normalize_roadmap_path(repo: Path, roadmap: Path | str | None) -> Path | None:
    """Normalize a roadmap path against ``repo`` when relative, or return None if blank."""
    if roadmap is None:
        return None
    raw = str(roadmap).strip()
    if not raw:
        return None
    try:
        candidate = roadmap if isinstance(roadmap, Path) else Path(raw)
        if not candidate.is_absolute():
            candidate = repo / candidate
        return candidate
    except (OSError, ValueError, RuntimeError, TypeError):
        return None


def work_unit_roadmap_matches(
    stored_repo: object,
    stored_roadmap: object,
    current_repo: Path,
    current_roadmap: Path | str | None,
) -> tuple[bool, bool]:
    """Compare stored work-unit roadmap attribution against ``(current_repo, current_roadmap)``.

    Normalizes non-empty repo-relative paths on both sides against their respective repos
    before delegating to ``roadmap_paths_match``. Unattributed/blank stored or target
    roadmap paths always fail closed as ``(False, False)``.
    """
    target_path = normalize_roadmap_path(current_repo, current_roadmap)
    if target_path is None:
        return (False, False)
    if not isinstance(stored_roadmap, str) or not stored_roadmap.strip():
        return (False, False)
    if not isinstance(stored_repo, str) or not stored_repo.strip():
        return (False, False)
    normalized_stored_roadmap = stored_roadmap.strip()
    normalized_stored_repo = stored_repo.strip()
    try:
        stored_repo_path = Path(normalized_stored_repo)
        if not stored_repo_path.is_absolute():
            return (False, False)
        stored_roadmap_path = Path(normalized_stored_roadmap)
        if not stored_roadmap_path.is_absolute():
            normalized_stored_roadmap = str(stored_repo_path / stored_roadmap_path)
    except (OSError, ValueError, RuntimeError, TypeError):
        return (False, False)
    return roadmap_paths_match(
        normalized_stored_repo,
        normalized_stored_roadmap,
        current_repo,
        target_path,
    )


def phase_loop_dir(repo: Path) -> Path:
    return repo / PHASE_LOOP_DIRNAME


def legacy_phase_loop_dir(repo: Path) -> Path:
    return repo / LEGACY_PHASE_LOOP_PARENT / LEGACY_PHASE_LOOP_DIRNAME


def phase_loop_read_dir(repo: Path) -> Path:
    canonical = phase_loop_dir(repo)
    if canonical.exists():
        return canonical
    legacy = legacy_phase_loop_dir(repo)
    return legacy if legacy.exists() else canonical


def phase_loop_read_dirs(repo: Path) -> tuple[Path, ...]:
    canonical = phase_loop_dir(repo)
    legacy = legacy_phase_loop_dir(repo)
    dirs = []
    if canonical.exists():
        dirs.append(canonical)
    if legacy.exists():
        dirs.append(legacy)
    return tuple(dirs or (canonical,))


def phase_loop_runs_dir(repo: Path) -> Path:
    return phase_loop_dir(repo) / "runs"


def lane_worktree_root(repo: Path, *, workspace_mount: Path | None = None) -> Path:
    if workspace_mount is None:
        if root := os.environ.get("WORKTREE_ROOT"):
            return Path(root).expanduser()
        if Path("/etc/consiliency/team-host").exists():
            return Path.home() / "workspace" / "worktrees"
    mount = workspace_mount or Path("/mnt/workspace")
    if mount.exists():
        return mount / "worktrees"
    return repo.parent


def lane_worktree_path(
    repo: Path,
    *,
    branch: str,
    lane_id: str,
    project: str | None = None,
    workspace_mount: Path | None = None,
) -> Path:
    project_slug = _path_slug(project or repo.name)
    branch_slug = _path_slug(branch)
    lane_slug = _path_slug(lane_id)
    return lane_worktree_root(repo, workspace_mount=workspace_mount) / f"{project_slug}-{branch_slug}-{lane_slug}"


def phase_loop_runs_dirs(repo: Path) -> tuple[Path, ...]:
    dirs = tuple(path / "runs" for path in phase_loop_read_dirs(repo))
    existing = tuple(path for path in dirs if path.exists())
    return existing or (phase_loop_runs_dir(repo),)


def phase_loop_run_context_file(run_root: Path) -> Path:
    return run_root / "context.md"


def phase_loop_claude_bundle_root(run_root: Path) -> Path:
    return run_root / "claude-bundle"


def phase_loop_claude_plugin_dir(run_root: Path) -> Path:
    return phase_loop_claude_bundle_root(run_root) / "plugin"


def phase_loop_claude_settings_file(run_root: Path) -> Path:
    return phase_loop_claude_bundle_root(run_root) / "settings.json"


def phase_loop_claude_agents_file(run_root: Path) -> Path:
    return phase_loop_claude_bundle_root(run_root) / "agents.json"


def phase_loop_claude_mcp_config_file(run_root: Path) -> Path:
    return phase_loop_claude_bundle_root(run_root) / "mcp.json"


def phase_loop_stop_file(repo: Path) -> Path:
    return phase_loop_dir(repo) / "stop"


def phase_loop_stop_files(repo: Path) -> tuple[Path, ...]:
    canonical = phase_loop_stop_file(repo)
    legacy = legacy_phase_loop_dir(repo) / "stop"
    files = [canonical]
    if legacy.exists():
        files.append(legacy)
    return tuple(files)


def phase_loop_tui_handoff_file(repo: Path) -> Path:
    return phase_loop_dir(repo) / "tui-handoff.md"


def phase_loop_tui_handoff_read_file(repo: Path) -> Path:
    canonical = phase_loop_tui_handoff_file(repo)
    if canonical.exists():
        return canonical
    legacy = legacy_phase_loop_dir(repo) / "tui-handoff.md"
    return legacy if legacy.exists() else canonical


def phase_loop_state_file(repo: Path) -> Path:
    return phase_loop_dir(repo) / "state.json"


def phase_loop_executor_degradation_file(repo: Path) -> Path:
    return phase_loop_dir(repo) / "executor-degradation.json"


def phase_loop_state_read_file(repo: Path) -> Path:
    canonical = phase_loop_state_file(repo)
    if canonical.exists():
        return canonical
    legacy = legacy_phase_loop_dir(repo) / "state.json"
    return legacy if legacy.exists() else canonical


def phase_loop_event_file(repo: Path) -> Path:
    return phase_loop_dir(repo) / "events.jsonl"


def phase_loop_event_read_files(repo: Path) -> tuple[Path, ...]:
    legacy = legacy_phase_loop_dir(repo) / "events.jsonl"
    canonical = phase_loop_event_file(repo)
    if canonical.exists():
        return (canonical,)
    if legacy.exists():
        return (legacy,)
    return (canonical,)


def phase_loop_fleet_metrics_file(repo: Path) -> Path:
    """Append-only sibling ledger for CS-2.1 SA fleet-metric events.

    Kept as a SEPARATE file from ``events.jsonl`` so the existing event ledger's
    bytes and reconcile/fold semantics are provably untouched by this additive
    observability slice. Enforcement-owned (inside ``.phase-loop/``); the Portal
    wall forbids Portal from ever reading it — the sanitized aggregates are
    PUSHED to Portal, never pulled.
    """
    return phase_loop_dir(repo) / "fleet-metrics.jsonl"


def phase_loop_fleet_metrics_read_files(repo: Path) -> tuple[Path, ...]:
    canonical = phase_loop_fleet_metrics_file(repo)
    legacy = legacy_phase_loop_dir(repo) / "fleet-metrics.jsonl"
    if canonical.exists():
        return (canonical,)
    if legacy.exists():
        return (legacy,)
    return (canonical,)


def phase_loop_active_loop_file(repo: Path) -> Path:
    return phase_loop_dir(repo) / "active-loop.json"


def phase_loop_active_loop_read_files(repo: Path) -> tuple[Path, ...]:
    canonical = phase_loop_active_loop_file(repo)
    legacy = legacy_phase_loop_dir(repo) / "active-loop.json"
    if canonical.exists():
        return (canonical,)
    if legacy.exists():
        return (legacy,)
    return (canonical,)


def git_info_exclude(repo: Path) -> Path | None:
    try:
        path_text = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--git-path", "info/exclude"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return None
    if not path_text:
        return None
    path = Path(path_text)
    if not path.is_absolute():
        path = repo / path
    return path


def mkdir_non_group_writable(path: Path, mode: int = 0o755) -> None:
    """Create ``path`` and any missing parents with ``mode`` (default ``0o755``).

    Unlike ``Path.mkdir(parents=True)``, which creates intermediate parents with
    ``0o777`` (yielding group-writable ``0o775`` under Ubuntu/UPG ``umask 0002``),
    every newly created directory receives ``mode`` directly so ``st_mode & 0o022``
    is always 0. Existing directories are left untouched.
    """
    missing: list[Path] = []
    cur = path
    while not cur.exists():
        missing.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    for directory in reversed(missing):
        directory.mkdir(mode=mode, parents=False, exist_ok=True)


def ensure_phase_loop_excluded(repo: Path) -> None:
    exclude = git_info_exclude(repo)
    if exclude is None:
        return
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        text = exclude.read_text() if exclude.exists() else ""
        existing = {line.strip() for line in text.splitlines()}
        missing = [entry for entry in EXCLUDE_ENTRIES if entry not in existing]
        if not missing:
            return
        prefix = "" if not text or text.endswith("\n") else "\n"
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(prefix + "\n".join(missing) + "\n")
    except OSError:
        return


def _path_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip())
    slug = re.sub(r"-+", "-", slug).strip("-._")
    return slug or "unknown"


from .run_scratch import (  # noqa: E402,F401
    KEEP_RUN_TMP_ENV,
    RUN_SCRATCH_LOCK_NAME,
    RUN_SCRATCH_SENTINEL_MAX_BYTES,
    RUN_SCRATCH_SENTINEL_NAME,
    RUN_TMP_ENV_VARS,
    VERIFICATION_TMP_ENV_VARS,
    RunScratchAllocationError,
    RunScratchHandle,
    active_run_tmp_dir,
    allocate_ephemeral_run_tmp,
    allocate_observed_run_tmp,
    allocate_run_tmp_dir,
    apply_run_tmp_env,
    cleanup_run_tmp,
    keep_run_tmp_from_env,
    run_tmp_context,
    run_tmp_dir_str,
)
