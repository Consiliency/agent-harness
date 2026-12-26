from __future__ import annotations

import errno
import json
import math
import os
import re
import shutil
import stat
import tempfile
import threading
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from . import discovery, file_lock, reflection_corpus, windows_process
from .events import append_event
from .handoff import write_tui_handoff
from .launcher import LaunchResult, build_codex_command, launch
from .models import Blocker, LoopEvent, StateSnapshot, utc_now
from .observability import operator_halt_metadata, run_artifacts, stop_requested
from .profiles import resolve_profile
from .prompts import build_skill_maintenance_prompt
from .provenance import roadmap_sha256, snapshot_provenance
from .reconcile import reconcile
from .runtime_paths import ensure_phase_loop_excluded, phase_loop_dir
from .skill_inventory import (
    classify_skill_like_directories,
    inspect_bridge_skill_inventory,
    inspect_vestigial_workflow_candidates,
    inspect_workflow_skill_inventory,
)
from .state import preserve_same_roadmap_work_units, write_state


_MAX_JSON_DEPTH = 128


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
                raise ValueError(f"JSON nesting exceeds {max_depth} levels")
        elif ch in "}]":
            depth = max(0, depth - 1)


def _reject_json_constant(token: str) -> object:
    raise ValueError(f"non-standard JSON constant {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float {token!r}")
    return value


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _loads_strict_json(raw: str | bytes | bytearray) -> object:
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8")
    else:
        text = raw
    _check_json_depth(text)
    return json.loads(
        text,
        parse_constant=_reject_json_constant,
        parse_float=_parse_finite_json_float,
        object_pairs_hook=_reject_duplicate_json_keys,
    )


DEFAULT_CORPUS_RETENTION = 5
_CORPUS_DIR_RE = re.compile(r"corpus-(\d{8}T\d{6}Z)(?:-[0-9a-f]+)?")
_STAGING_DIR_RE = re.compile(r"\.staging-(\d+)-.+")
_PLAN_CORPUS_MANIFEST_RE = re.compile(r"^corpus_manifest\s*:\s*(.+?)\s*$")
_IN_USE_LEASE_PREFIX = ".in-use-"
_IN_USE_LEASE_SUFFIX = ".json"
_CORPUS_LOCK_FILENAME = ".corpus.lock"
_WINDOWS_DWORD_MAX = 0xFFFFFFFF

_CORPUS_ROOT_LOCKS_GUARD = threading.Lock()
_CORPUS_ROOT_LOCKS: dict[str, threading.RLock] = {}
_CORPUS_ROOT_LOCK_STATE = threading.local()


@dataclass(frozen=True)
class MaintenanceOptions:
    min_reflections: int = 2
    apply_skill_edits: bool = False
    allow_skills: tuple[str, ...] = ()
    improvement_plan: Path | None = None


def default_maintenance_profile(apply_skill_edits: bool) -> str:
    """The model profile ``maintain-skills`` uses when the operator names none.

    Planning judges the reflection corpus, so it keeps the heavy ``skill-maintenance``
    profile. Applying an approved plan makes edits that are already decided, so it uses
    the implementer profile.
    """
    return "skill-edit" if apply_skill_edits else "skill-maintenance"


@dataclass(frozen=True)
class SyncSkillsOptions:
    harnesses: tuple[str, ...] = ("codex", "claude", "gemini", "opencode")
    apply: bool = False


def _validate_retain(retain: int) -> int:
    if isinstance(retain, bool) or not isinstance(retain, int) or retain < 1:
        raise ValueError(f"retain must be an integer >= 1, got {retain!r}")
    return retain


def _corpus_dir_name() -> str:
    stamp = utc_now().replace(":", "").replace("-", "")
    return f"corpus-{stamp}-{uuid.uuid4().hex[:8]}"


def _get_corpus_root_rlock(key: str) -> threading.RLock:
    with _CORPUS_ROOT_LOCKS_GUARD:
        lock = _CORPUS_ROOT_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _CORPUS_ROOT_LOCKS[key] = lock
        return lock


@contextmanager
def _corpus_root_lock(corpus_root: Path, *, blocking: bool = True) -> Iterator[None]:
    """Serialize corpus publication and pruning for ``corpus_root`` across threads and processes."""
    if corpus_root.is_symlink():
        raise ValueError(f"refusing symlinked skill-maintenance directory: {corpus_root}")
    key = os.fspath(corpus_root.resolve())
    rlock = _get_corpus_root_rlock(key)
    if not rlock.acquire(blocking=blocking):
        raise BlockingIOError(errno.EWOULDBLOCK, f"Corpus root lock is held: {corpus_root}")
    depths: dict[str, int] = getattr(_CORPUS_ROOT_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _CORPUS_ROOT_LOCK_STATE.depths = depths
    depth = depths.get(key, 0)
    fd: int | None = None
    try:
        try:
            if depth == 0:
                lock_path = corpus_root / _CORPUS_LOCK_FILENAME
                if lock_path.is_symlink():
                    raise ValueError(f"refusing symlinked corpus lock file: {lock_path}")
                flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(lock_path, flags, 0o600)
                try:
                    file_lock.acquire_exclusive(fd, blocking=blocking)
                except BaseException:
                    os.close(fd)
                    fd = None
                    raise
            depths[key] = depth + 1
            try:
                yield
            finally:
                remaining = depths.get(key, 1) - 1
                if remaining <= 0:
                    depths.pop(key, None)
                else:
                    depths[key] = remaining
        finally:
            if fd is not None:
                try:
                    file_lock.release_exclusive(fd)
                finally:
                    os.close(fd)
    finally:
        rlock.release()


def _lease_pid_is_live(pid: object) -> bool:
    """Fail-closed PID liveness check for corpus ``.in-use-*.json`` leases."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return True
    if os.name == "nt" and pid > _WINDOWS_DWORD_MAX:
        return True
    return _pid_is_live(pid)


def _corpus_is_in_use(entry: Path) -> bool:
    """True when ``entry`` holds any live or malformed ``.in-use-*.json`` lease."""
    try:
        children = list(entry.iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True
    for child in children:
        name = child.name
        if not (name.startswith(_IN_USE_LEASE_PREFIX) and name.endswith(_IN_USE_LEASE_SUFFIX)):
            continue
        try:
            st = child.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if not stat.S_ISREG(st.st_mode):
            return True
        try:
            data = _loads_strict_json(child.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            return True
        if not isinstance(data, dict) or "pid" not in data:
            return True
        if _lease_pid_is_live(data["pid"]):
            return True
        try:
            child.unlink(missing_ok=True)
        except OSError:
            return True
    return False


def prune_reflection_corpora(
    corpus_root: Path,
    *,
    retain: int = DEFAULT_CORPUS_RETENTION,
    keep: Path | None = None,
) -> list[Path]:
    """Prune old ``corpus-<stamp>[-<id>]`` directories under ``corpus_root`` beyond ``retain``.

    Only real (non-symlink) directories matching ``_CORPUS_DIR_RE.fullmatch`` are eligible.
    In-use corpora (live or malformed ``.in-use-*.json`` leases) and ``keep`` are never pruned.
    """
    _validate_retain(retain)
    if corpus_root.is_symlink() or not corpus_root.is_dir():
        return []
    keep_name = keep.name if keep is not None else None
    pruned: list[Path] = []
    with _corpus_root_lock(corpus_root):
        protected_count = 0
        prunable: list[tuple[str, int, str, Path]] = []
        try:
            entries = list(corpus_root.iterdir())
        except FileNotFoundError:
            return []
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue
            staging_match = _STAGING_DIR_RE.fullmatch(entry.name)
            if staging_match is not None:
                try:
                    owner_pid = int(staging_match.group(1))
                except ValueError:
                    continue
                if _lease_pid_is_live(owner_pid):
                    continue
                try:
                    shutil.rmtree(entry)
                except FileNotFoundError:
                    continue
                pruned.append(entry)
                continue
            match = _CORPUS_DIR_RE.fullmatch(entry.name)
            if match is None:
                continue
            try:
                mtime_ns = entry.stat().st_mtime_ns
            except FileNotFoundError:
                continue
            if (keep_name is not None and entry.name == keep_name) or _corpus_is_in_use(entry):
                protected_count += 1
                continue
            prunable.append((match.group(1), mtime_ns, entry.name, entry))
        prunable.sort(key=lambda item: (item[0], item[1], item[2]))
        remaining_budget = max(0, retain - protected_count)
        to_remove = prunable[:-remaining_budget] if remaining_budget > 0 else prunable
        for _, _, _, candidate in to_remove:
            try:
                shutil.rmtree(candidate)
            except FileNotFoundError:
                continue
            pruned.append(candidate)
    return pruned


def collect_reflection_inventory(repo: Path | None = None, min_reflections: int = 2) -> dict[str, object]:
    """Per-skill reflection counts across every harness root, gated on ``min_reflections``.

    Reflection scanning reads the installed harness skill roots
    (``reflection_corpus.default_roots()``), not ``repo``; ``repo`` is accepted only for
    backward compatibility with older callers and is ignored.

    ``due`` is the threshold trigger: ``maintain-skills`` launches the planner only
    when at least one skill has ``min_reflections`` admitted reflections.
    """
    corpus, _ = reflection_corpus.collect(min_reflections=min_reflections)
    return reflection_corpus.inventory(corpus)


@contextmanager
def _prepared_reflection_corpus(
    repo: Path,
    min_reflections: int,
    *,
    retain: int = DEFAULT_CORPUS_RETENTION,
) -> Iterator[tuple[dict[str, object], Path | None]]:
    """Collect, stage, publish, prune, and hold an in-use lease on the planner corpus."""
    _validate_retain(retain)
    corpus, boilerplate = reflection_corpus.collect(min_reflections=min_reflections)
    inventory = reflection_corpus.inventory(corpus)
    if not corpus.due:
        yield inventory, None
        return
    corpus_root = phase_loop_dir(repo) / "skill-maintenance"
    if corpus_root.is_symlink():
        raise ValueError(f"refusing symlinked skill-maintenance directory: {corpus_root}")
    ensure_phase_loop_excluded(repo)
    corpus_root.mkdir(parents=True, exist_ok=True)
    staging_dir: Path | None = Path(tempfile.mkdtemp(prefix=f".staging-{os.getpid()}-", dir=corpus_root))
    lease_name = f"{_IN_USE_LEASE_PREFIX}{uuid.uuid4().hex[:8]}{_IN_USE_LEASE_SUFFIX}"
    out_dir: Path | None = None
    try:
        reflection_corpus.write_corpus(corpus, boilerplate, staging_dir)
        (staging_dir / lease_name).write_text(
            json.dumps({"pid": os.getpid(), "timestamp": utc_now()}, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        with _corpus_root_lock(corpus_root):
            for _ in range(16):
                candidate = corpus_root / _corpus_dir_name()
                if candidate.exists() or candidate.is_symlink():
                    continue
                try:
                    staging_dir.rename(candidate)
                except FileExistsError:
                    continue
                except OSError as exc:
                    if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                        continue
                    raise
                out_dir = candidate
                staging_dir = None
                break
            if out_dir is None:
                raise RuntimeError(f"failed to allocate unique corpus directory under {corpus_root}")
            prune_reflection_corpora(corpus_root, retain=retain, keep=out_dir)
        inventory["corpus_dir"] = str(out_dir)
        yield inventory, out_dir
    finally:
        if staging_dir is not None:
            shutil.rmtree(staging_dir, ignore_errors=True)
        if out_dir is not None:
            (out_dir / lease_name).unlink(missing_ok=True)


_YAML_SIMPLE_ESCAPES = {
    "0": "\x00",
    "a": "\x07",
    "b": "\x08",
    "t": "\t",
    "\t": "\t",
    "n": "\n",
    "v": "\x0b",
    "f": "\x0c",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\u0085",
    "_": "\u00a0",
    "L": "\u2028",
    "P": "\u2029",
}
_YAML_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}


def _decode_yaml_scalar(raw: str) -> str:
    """Decode a single-line YAML scalar (quoted or plain) stripping trailing comments."""
    value = raw.strip()
    if not value:
        return ""
    if value[0] == '"':
        chars: list[str] = []
        idx = 1
        while idx < len(value):
            ch = value[idx]
            if ch == "\\":
                if idx + 1 >= len(value):
                    return ""
                esc = value[idx + 1]
                if esc in _YAML_SIMPLE_ESCAPES:
                    chars.append(_YAML_SIMPLE_ESCAPES[esc])
                    idx += 2
                elif esc in _YAML_HEX_ESCAPES:
                    width = _YAML_HEX_ESCAPES[esc]
                    hex_digits = value[idx + 2 : idx + 2 + width]
                    if len(hex_digits) != width:
                        return ""
                    try:
                        chars.append(chr(int(hex_digits, 16)))
                    except ValueError:
                        return ""
                    idx += 2 + width
                else:
                    return ""
            elif ch == '"':
                trailing = value[idx + 1:].strip()
                if not trailing or trailing.startswith("#"):
                    return "".join(chars).strip()
                return ""
            else:
                chars.append(ch)
                idx += 1
        return ""
    if value[0] == "'":
        chars = []
        idx = 1
        while idx < len(value):
            ch = value[idx]
            if ch == "'":
                if idx + 1 < len(value) and value[idx + 1] == "'":
                    chars.append("'")
                    idx += 2
                    continue
                trailing = value[idx + 1:].strip()
                if not trailing or trailing.startswith("#"):
                    return "".join(chars).strip()
                return ""
            chars.append(ch)
            idx += 1
        return ""
    # Plain scalar: YAML comment begins at whitespace followed by `#`.
    for idx, ch in enumerate(value):
        if ch == "#" and (idx == 0 or value[idx - 1].isspace()):
            return value[:idx].strip()
    return value


def _plan_managed_corpus_ref(repo: Path, improvement_plan: Path | None) -> tuple[Path, Path, Path] | None:
    """Return ``(corpus_root, corpus_dir, manifest_path)`` if ``improvement_plan`` cites a managed corpus.

    Does not check filesystem existence of ``corpus_dir`` or ``manifest_path`` so callers can
    validate existence and acquire a lease atomically under ``_corpus_root_lock``.
    """
    if improvement_plan is None:
        return None
    corpus_root = phase_loop_dir(repo) / "skill-maintenance"
    if corpus_root.is_symlink():
        return None
    try:
        text = improvement_plan.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    normalized = text.replace("\r\n", "\n")
    raw_manifest: str | None = None
    if getattr(discovery, "yaml", None) is not None:
        frontmatter = discovery.parse_frontmatter_document(normalized)
        value = frontmatter.get("corpus_manifest")
        if isinstance(value, str):
            raw_manifest = value.strip()
    else:
        lines = normalized.split("\n")
        if not lines or lines[0].strip() != "---":
            return None
        for line in lines[1:]:
            if line.strip() == "---":
                break
            match = _PLAN_CORPUS_MANIFEST_RE.match(line)
            if match is not None:
                raw_manifest = _decode_yaml_scalar(match.group(1))
                break
    if not raw_manifest:
        return None
    manifest_path = Path(raw_manifest)
    if not manifest_path.is_absolute():
        manifest_path = repo / manifest_path
    candidate_dir = manifest_path.parent
    if _CORPUS_DIR_RE.fullmatch(candidate_dir.name) is None:
        return None
    try:
        if candidate_dir.parent.resolve(strict=False) != corpus_root.resolve(strict=False):
            return None
    except OSError:
        return None
    managed_dir = corpus_root / candidate_dir.name
    return corpus_root, managed_dir, managed_dir / manifest_path.name


def _plan_corpus_dir(repo: Path, improvement_plan: Path | None) -> Path | None:
    """Resolve the existing managed ``corpus-*`` directory cited by ``corpus_manifest:`` in ``improvement_plan``."""
    ref = _plan_managed_corpus_ref(repo, improvement_plan)
    if ref is None:
        return None
    corpus_root, managed_dir, _ = ref
    if corpus_root.is_symlink() or not corpus_root.is_dir():
        return None
    if managed_dir.is_symlink() or not managed_dir.is_dir():
        return None
    return managed_dir


@contextmanager
def _lease_existing_corpus_dir(repo: Path, improvement_plan: Path | None) -> Iterator[Blocker | None]:
    """Validate and hold a live-PID ``.in-use-*.json`` lease on an approved plan's managed corpus.

    Existence is checked under ``_corpus_root_lock`` atomically with lease creation so a
    concurrent planner cannot prune the corpus between lookup and launch. Yields a ``Blocker``
    when the plan references a managed corpus whose directory or manifest is missing.
    """
    ref = _plan_managed_corpus_ref(repo, improvement_plan)
    if ref is None:
        yield None
        return
    corpus_root, corpus_dir, manifest_path = ref
    missing_blocker = Blocker(
        human_required=True,
        blocker_class="product_decision_missing",
        blocker_summary=f"Approved plan's managed corpus manifest is missing: {manifest_path}",
        required_human_inputs=("re-run maintain-skills planner to regenerate corpus",),
    )
    if corpus_root.is_symlink() or not corpus_root.is_dir():
        yield missing_blocker
        return
    lease_path: Path | None = None
    missing = False
    try:
        with _corpus_root_lock(corpus_root):
            if (
                corpus_dir.is_symlink()
                or not corpus_dir.is_dir()
                or manifest_path.is_symlink()
                or not manifest_path.is_file()
            ):
                missing = True
            else:
                candidate = corpus_dir / f"{_IN_USE_LEASE_PREFIX}{uuid.uuid4().hex[:8]}{_IN_USE_LEASE_SUFFIX}"
                candidate.write_text(
                    json.dumps({"pid": os.getpid(), "timestamp": utc_now()}, sort_keys=True, allow_nan=False) + "\n",
                    encoding="utf-8",
                )
                lease_path = candidate
        yield missing_blocker if missing else None
    finally:
        if lease_path is not None:
            lease_path.unlink(missing_ok=True)


def prepare_reflection_corpus(
    repo: Path,
    min_reflections: int,
    *,
    retain: int = DEFAULT_CORPUS_RETENTION,
) -> tuple[dict[str, object], Path | None]:
    """Collect, filter, write, and prune planner corpora under ``<repo>/.phase-loop/skill-maintenance/``.

    Reflection scanning reads the installed harness skill roots
    (``reflection_corpus.default_roots()``), not ``repo``; ``repo`` specifies only the
    output directory root (and ``.git/info/exclude`` registration).
    """
    with _prepared_reflection_corpus(repo, min_reflections, retain=retain) as result:
        return result


def validate_maintenance_options(options: MaintenanceOptions) -> Blocker | None:
    if options.apply_skill_edits and not options.allow_skills:
        return Blocker(
            human_required=True,
            blocker_class="product_decision_missing",
            blocker_summary="Skill edits require at least one --allow-skill codex-* target.",
            required_human_inputs=("--allow-skill codex-*",),
        )
    if options.apply_skill_edits and options.improvement_plan is None:
        return Blocker(
            human_required=True,
            blocker_class="product_decision_missing",
            blocker_summary="Skill edits require --improvement-plan for the approved planner artifact.",
            required_human_inputs=("--improvement-plan path",),
        )
    invalid = tuple(skill for skill in options.allow_skills if not skill.startswith("codex-"))
    if invalid:
        return Blocker(
            human_required=True,
            blocker_class="product_decision_missing",
            blocker_summary="Skill maintenance allowlist accepts only codex-* skill names.",
            required_human_inputs=("codex-* allowlist only",),
        )
    return None


def sync_bridge_skills(repo: Path, options: SyncSkillsOptions) -> dict[str, object]:
    blocker = active_loop_blocker(repo, desired_mode="sync-skills") if options.apply else None
    records = [record.to_json() for record in inspect_bridge_skill_inventory(repo, options.harnesses)]
    workflow_records = [record.to_json() for record in inspect_workflow_skill_inventory(repo, options.harnesses)]
    vestigial_records = [record.to_json() for record in inspect_vestigial_workflow_candidates(repo)]
    classification_records = [record.to_json() for record in classify_skill_like_directories(repo, options.harnesses)]
    changed: list[dict[str, str]] = []
    unrepaired: list[dict[str, str]] = []
    if blocker:
        return {
            "mode": "apply" if options.apply else "check",
            "repo": str(repo),
            "harnesses": list(options.harnesses),
            "bridge_skills": records,
            "workflow_sources": workflow_records,
            "vestigial_workflow_candidates": vestigial_records,
            "skill_classifications": classification_records,
            "changed": changed,
            "unrepaired": unrepaired,
            "blocked": True,
            "blocker": blocker.to_json(),
        }
    if options.apply:
        for record in records:
            if record.get("parity_status") == "ok":
                continue
            source_dir = record.get("source_dir")
            repair_target = record.get("repair_target")
            if not isinstance(source_dir, str) or not isinstance(repair_target, str):
                # #14: never silently skip — record what could not be repaired so
                # `--apply` cannot mimic `--check` with a clean exit 0.
                unrepaired.append(
                    {
                        "harness_target": str(record.get("harness_target")),
                        "skill_name": str(record.get("skill_name")),
                        "parity_status": str(record.get("parity_status")),
                        "reason": "no_source_resolved" if not isinstance(source_dir, str) else "no_repair_target",
                    }
                )
                continue
            _repair_bridge_skill(Path(source_dir), Path(repair_target))
            changed.append(
                {
                    "harness_target": str(record["harness_target"]),
                    "skill_name": str(record["skill_name"]),
                    "repair_target": repair_target,
                }
            )
        records = [record.to_json() for record in inspect_bridge_skill_inventory(repo, options.harnesses)]
        workflow_records = [record.to_json() for record in inspect_workflow_skill_inventory(repo, options.harnesses)]
        classification_records = [record.to_json() for record in classify_skill_like_directories(repo, options.harnesses)]
    return {
        "mode": "apply" if options.apply else "check",
        "repo": str(repo),
        "harnesses": list(options.harnesses),
        "bridge_skills": records,
        "workflow_sources": workflow_records,
        "vestigial_workflow_candidates": vestigial_records,
        "skill_classifications": classification_records,
        "changed": changed,
        "unrepaired": unrepaired,
        "blocked": False,
        "blocker": None,
    }


def run_maintenance(
    repo: Path,
    roadmap: Path,
    options: MaintenanceOptions,
    model_profile: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    dry_run: bool = False,
    json_output: bool = False,
    observe: bool = True,
    stream_output: bool = False,
    bypass_approvals: bool = False,
    heartbeat_interval_seconds: int = 30,
    quiet_warning_seconds: int = 600,
    quiet_blocker_seconds: int = 1800,
    heartbeat_enabled: bool = True,
) -> tuple[StateSnapshot, list[LaunchResult]]:
    phases = reconcile(repo, roadmap, read_only=dry_run).phases
    selection = resolve_profile(
        model_profile or default_maintenance_profile(options.apply_skill_edits), model=model, effort=effort
    )
    blocker = validate_maintenance_options(options) or active_loop_blocker(repo, desired_mode="skill-maintenance")
    stop = stop_requested(repo)
    corpus_ctx = (
        nullcontext((collect_reflection_inventory(min_reflections=options.min_reflections), None))
        if blocker or options.apply_skill_edits or dry_run or stop
        else _prepared_reflection_corpus(repo, options.min_reflections)
    )
    editor_lease_ctx = (
        _lease_existing_corpus_dir(repo, options.improvement_plan)
        if options.apply_skill_edits and not blocker and not dry_run and not stop
        else nullcontext(None)
    )
    with corpus_ctx as (inventory, corpus_dir), editor_lease_ctx as editor_blocker:
        effective_blocker = blocker or editor_blocker
        if effective_blocker:
            snapshot = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases=phases,
                current_phase=next((phase for phase, status in phases.items() if status != "complete"), None),
                last_action="maintain-skills",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                human_required=effective_blocker.human_required,
                blocker_class=effective_blocker.blocker_class,
                blocker_summary=effective_blocker.blocker_summary,
                required_human_inputs=effective_blocker.required_human_inputs,
                **snapshot_provenance(roadmap),
            )
            _write_state_and_handoff(repo, roadmap, snapshot, results=[])
            append_event(repo, _maintenance_event(repo, roadmap, "blocked", selection, inventory, blocker=effective_blocker))
            return snapshot, []

        if not options.apply_skill_edits and not inventory.get("due"):
            # Threshold not met: launching the planner would aggregate noise (or nothing).
            snapshot = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases=phases,
                current_phase=next((phase for phase, status in phases.items() if status != "complete"), None),
                last_action="maintain-skills",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                **snapshot_provenance(roadmap),
            )
            _write_state_and_handoff(repo, roadmap, snapshot, results=[])
            append_event(repo, _maintenance_event(repo, roadmap, "plan_skipped", selection, inventory))
            return snapshot, []

        prompt = build_skill_maintenance_prompt(options, corpus_dir=corpus_dir)
        command = build_codex_command(repo, selection, prompt, json_output=json_output, bypass_approvals=bypass_approvals)
        if stop or stop_requested(repo):
            metadata = operator_halt_metadata(repo)
            metadata["reflection_inventory"] = inventory
            append_event(repo, _maintenance_event(repo, roadmap, "unknown", selection, inventory, command=command, metadata=metadata))
            snapshot = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases=phases,
                current_phase=next((phase for phase, status in phases.items() if status != "complete"), None),
                last_action="maintain-skills",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                **snapshot_provenance(roadmap),
            )
            _write_state_and_handoff(repo, roadmap, snapshot, results=[])
            return snapshot, []

        artifacts = run_artifacts(repo, "SKILL-MAINTENANCE", "maintain-skills", 1, command) if observe else {}
        if dry_run:
            result = launch(
                command,
                dry_run=True,
                log_path=artifacts.get("log"),
                heartbeat_path=artifacts.get("heartbeat") if heartbeat_enabled else None,
                stream_output=stream_output,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                quiet_warning_seconds=quiet_warning_seconds,
                quiet_blocker_seconds=quiet_blocker_seconds,
            )
        else:
            with active_loop(repo, "skill-maintenance"):
                result = launch(
                    command,
                    dry_run=False,
                    log_path=artifacts.get("log"),
                    heartbeat_path=artifacts.get("heartbeat") if heartbeat_enabled else None,
                    stream_output=stream_output,
                    heartbeat_interval_seconds=heartbeat_interval_seconds,
                    quiet_warning_seconds=quiet_warning_seconds,
                    quiet_blocker_seconds=quiet_blocker_seconds,
                )
        if result.failed:
            append_event(
                repo,
                _maintenance_event(
                    repo,
                    roadmap,
                    "unknown",
                    selection,
                    inventory,
                    command=command,
                    metadata={"launch": result.event_metadata(), "artifacts": {key: str(value) for key, value in artifacts.items()}},
                ),
            )
            snapshot = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases=phases,
                current_phase=next((phase for phase, status in phases.items() if status != "complete"), None),
                last_action="maintain-skills",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                **snapshot_provenance(roadmap),
            )
            _write_state_and_handoff(repo, roadmap, snapshot, results=[result])
            return snapshot, [result]
        status = "planned" if dry_run else "executing"
        append_event(
            repo,
            _maintenance_event(
                repo,
                roadmap,
                status,
                selection,
                inventory,
                command=command,
                metadata={"launch": result.event_metadata(), "artifacts": {key: str(value) for key, value in artifacts.items()}} if artifacts else {"launch": result.event_metadata()},
            ),
        )
        snapshot = StateSnapshot(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phases=phases,
            current_phase=next((phase for phase, status in phases.items() if status != "complete"), None),
            last_action="maintain-skills",
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            **snapshot_provenance(roadmap),
        )
        _write_state_and_handoff(repo, roadmap, snapshot, results=[result])
        return snapshot, [result]


def active_loop_blocker(repo: Path, desired_mode: str) -> Blocker | None:
    data = _read_active_loop(repo)
    if not data:
        return None
    mode = str(data.get("mode", ""))
    if mode and mode != desired_mode:
        return Blocker(
            human_required=True,
            blocker_class="dirty_worktree_conflict",
            blocker_summary=f"Active {mode} loop is running; refusing {desired_mode}.",
            required_human_inputs=("wait for active loop to finish",),
        )
    return None


@contextmanager
def active_loop(repo: Path, mode: str) -> Iterator[None]:
    from .runtime_paths import mkdir_non_group_writable

    ensure_phase_loop_excluded(repo)
    path = _active_loop_path(repo)
    mkdir_non_group_writable(path.parent, mode=0o755)
    path.write_text(
        json.dumps({"mode": mode, "pid": os.getpid(), "timestamp": utc_now()}, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    try:
        yield
    finally:
        try:
            if path.exists():
                data = _loads_strict_json(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("pid") == os.getpid() and data.get("mode") == mode:
                    path.unlink()
        except Exception:
            pass


def _maintenance_event(repo, roadmap, status, selection, inventory, command=None, blocker=None, metadata=None):
    event_metadata = {"reflection_inventory": inventory}
    if metadata:
        event_metadata.update(metadata)
    return LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase="SKILL-MAINTENANCE",
        action="maintain-skills",
        status=status,
        model=selection.model,
        reasoning_effort=selection.effort,
        source=selection.source,
        override_reason=selection.override_reason,
        command=command,
        blocker=blocker.to_json() if blocker else None,
        metadata=event_metadata,
        schema_version=2,
        roadmap_sha256=roadmap_sha256(roadmap),
    )


def _write_state_and_handoff(repo: Path, roadmap: Path, snapshot: StateSnapshot, *, results: list[LaunchResult]) -> None:
    snapshot = preserve_same_roadmap_work_units(repo, snapshot, roadmap=roadmap)
    write_state(repo, snapshot)
    write_tui_handoff(repo, roadmap, snapshot, action="maintain-skills", results=results, mode="skill-maintenance")


def _active_loop_path(repo: Path) -> Path:
    return phase_loop_dir(repo) / "active-loop.json"


def _read_active_loop(repo: Path) -> dict[str, object] | None:
    path = _active_loop_path(repo)
    if not path.exists():
        return None
    try:
        data = _loads_strict_json(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {"mode": "unknown"}
    if not isinstance(data, dict):
        return {"mode": "unknown"}
    pid = data.get("pid")
    if isinstance(pid, int) and not _pid_is_live(pid):
        path.unlink(missing_ok=True)
        return None
    return data


def _pid_is_live(pid: int) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        if pid > _WINDOWS_DWORD_MAX:
            return True
        try:
            return windows_process.process_is_live(pid)
        except (OSError, OverflowError, ValueError):
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, OSError, ValueError):
        return True
    return True


def _repair_bridge_skill(source_dir: Path, repair_target: Path) -> None:
    repair_target.parent.mkdir(parents=True, exist_ok=True)
    if repair_target.exists() or repair_target.is_symlink():
        if repair_target.is_symlink() or repair_target.is_file():
            repair_target.unlink()
        else:
            shutil.rmtree(repair_target)
    repair_target.symlink_to(source_dir, target_is_directory=True)
