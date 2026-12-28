from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # no POSIX locks on this platform
    fcntl = None  # type: ignore[assignment]

from .skill_paths import current_harness, resolve_skill_bundle_root


REQUIRED_SKILLS: tuple[str, ...] = (
    "advisor-board",
    "execute-detailed",
    "execute-phase",
    "plan-phase",
    "plan-detailed",
    "phase-roadmap-builder",
    "phase-loop",
    "run-train",
    "skill-editor",
    "skill-improvement-planner",
    "task-contextualizer",
)

# Prior skill names kept resolvable as ALIASES so existing agent instructions do
# not break across a rename (ABDRESOLVE: advisor-panel -> advisor-board). The
# canonical installed skill is ``<harness>-<canonical>``; the alias installs the
# SAME skill under the historical prefixed name ``<harness>-<alias>`` so a
# maintainer's ``/<harness>-advisor-panel`` invocation resolves to the CURRENT
# canonical skill. The alias is installed FROM the canonical source on every run,
# so a reinstall refreshes it (and overwrites a stale pre-rename dir) rather than
# leaving it dangling. ``canonical_skill_name`` maps a typed alias back to the
# canonical name for callers that resolve by string.
SKILL_ALIASES: dict[str, str] = {
    "advisor-panel": "advisor-board",
}


def canonical_skill_name(name: str) -> str:
    """Map a (possibly aliased, possibly harness-prefixed) skill name to its
    canonical unprefixed skill name. ``advisor-panel`` and any
    ``<harness>-advisor-panel`` resolve to ``advisor-board``."""
    raw = (name or "").strip()
    for harness in ("claude", "codex", "gemini", "opencode"):
        prefix = f"{harness}-"
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    return SKILL_ALIASES.get(raw, raw)


# Written by the skills while they run, not by the installer. An upgrade never
# touches these entries of an installed skill folder.
KEPT_ENTRIES: tuple[str, ...] = ("reflections", "plans", "applied-plans.log")
# Hashes of the files the installer wrote, so the next upgrade can tell an edited
# file from an old one.
INSTALL_RECORD = ".phase-loop-install.json"
_STAGING_PREFIX = ".phase-loop-staging-"
# In a staging folder: links and files moved out of the way until their replacement is in.
_ASIDE = ".aside"
_GENERATED_NAMES = frozenset({"__pycache__", ".DS_Store"})


@dataclass(frozen=True)
class InstallAction:
    harness: str
    skill_name: str
    installed_name: str
    source: str
    destination: str
    mode: str
    action: str
    overlay: str | None = None
    # Where the edited installed folder is copied before it is replaced (planned
    # path on a dry run); None when the installed files were not edited.
    backup: str | None = None


def install_skills(
    *,
    harness: str,
    source: Path,
    destination: Path | None = None,
    mode: str = "symlink",
    apply: bool = False,
    expand_body: bool = True,
) -> list[InstallAction]:
    normalized = current_harness(harness)
    if mode not in {"symlink", "copy"}:
        raise ValueError("mode must be 'symlink' or 'copy'")

    source_root = Path(source).expanduser().resolve()
    destination_root = Path(destination).expanduser() if destination else resolve_skill_bundle_root(normalized)
    _validate_bundle(source_root)

    actions: list[InstallAction] = []

    def _install_one(skill_name: str, source_skill: str, installed_name: str) -> None:
        source_dir = source_root / source_skill
        destination_dir = destination_root / installed_name
        overlay_dir = source_dir / "_overrides" / normalized
        overlay = str(overlay_dir) if overlay_dir.exists() else None
        action = _planned_action(source_dir, destination_dir, mode, overlay_dir if overlay else None)
        backup: Path | None = None
        # The new files are complete in staging before the installed ones change.
        staged = staging / installed_name
        _assemble(source_dir, staged, installed_name, normalized, overlay_dir if overlay else None, expand_body=expand_body)
        if _is_edited(destination_dir, staged):
            backup = _backup_path(destination_root, installed_name)
        if apply:
            if backup is not None:
                _back_up(destination_dir, backup)
            _replace(staged, destination_dir, staging / _ASIDE)
        record = InstallAction(
            harness=normalized,
            skill_name=skill_name,
            installed_name=installed_name,
            source=str(source_dir),
            destination=str(destination_dir),
            mode=mode,
            action=action,
            overlay=overlay,
            backup=str(backup) if backup else None,
        )
        actions.append(record)

    with _staging_folder(destination_root, apply=apply) as staging:
        for skill_name in REQUIRED_SKILLS:
            _install_one(skill_name, skill_name, f"{normalized}-{skill_name}")

        # Historical-name aliases: install the canonical skill a second time under the
        # prefixed alias name so ``/<harness>-advisor-panel`` resolves to today's
        # advisor-board. Installed FROM the canonical source, so each run refreshes the
        # alias (a stale pre-rename dir is overwritten, not orphaned).
        for alias, canonical in SKILL_ALIASES.items():
            _install_one(alias, canonical, f"{normalized}-{alias}")

    return actions


@contextmanager
def _staging_folder(destination_root: Path, *, apply: bool) -> Iterator[Path]:
    """Yield this run's staging folder, holding the skill root's lock on an apply.

    A dry run stages outside the skill root, which it must not write to.
    """
    if not apply:
        with tempfile.TemporaryDirectory(prefix="phase-loop-install-") as folder:
            yield Path(folder)
        return
    destination_root.mkdir(parents=True, exist_ok=True)
    with _install_lock(destination_root) as locked:
        if locked:  # nobody else is installing here, so these are from interrupted runs
            for leftover in destination_root.glob(f"{_STAGING_PREFIX}*"):
                _clear_staging(leftover, destination_root)
        staging = Path(tempfile.mkdtemp(prefix=_STAGING_PREFIX, dir=destination_root))
        try:
            yield staging
        finally:
            _clear_staging(staging, destination_root)


@contextmanager
def _install_lock(destination_root: Path) -> Iterator[bool]:
    """Let one install at a time change a skill root; yield False where that is impossible.

    The lock is on the folder itself, so no lock file is left behind, and the system
    releases it when the process ends, however it ends.
    """
    descriptor = os.open(destination_root, os.O_RDONLY) if fcntl is not None else None
    try:
        locked = False
        if descriptor is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError:
                print(f"phase-loop install: waiting for another install in {destination_root}", file=sys.stderr)
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                locked = True
            except OSError as exc:
                if exc.errno not in {errno.EBADF, errno.EINVAL, errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP}:
                    raise
        if not locked:
            print(
                f"phase-loop install: cannot lock {destination_root} on this system; "
                "do not run two installs at once. If an install is interrupted, its "
                f"{_STAGING_PREFIX}* folder stays there; a skill link that it had moved is in the "
                f"folder's {_ASIDE}, and you must move it back yourself",
                file=sys.stderr,
            )
        yield locked
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _clear_staging(staging: Path, destination_root: Path) -> None:
    """Put back what an unfinished swap moved aside, then delete the staging folder."""
    aside = staging / _ASIDE
    if aside.is_dir():
        for path in aside.iterdir():
            if not os.path.lexists(destination_root / path.name):
                os.replace(path, destination_root / path.name)
    shutil.rmtree(staging, ignore_errors=True)


def actions_to_json(actions: list[InstallAction]) -> str:
    return json.dumps([asdict(action) for action in actions], indent=2, sort_keys=True)


def _validate_bundle(source_root: Path) -> None:
    missing = [name for name in REQUIRED_SKILLS if not (source_root / name / "SKILL.md").is_file()]
    if missing:
        raise FileNotFoundError(f"missing required phase-loop skills: {', '.join(missing)}")


def _planned_action(source_dir: Path, destination_dir: Path, mode: str, overlay_dir: Path | None) -> str:
    if destination_dir.is_symlink() and destination_dir.resolve() == source_dir and mode == "symlink" and overlay_dir is None:
        return "unchanged"
    if destination_dir.exists() or destination_dir.is_symlink():
        return "replace"
    return "create"


def _assemble(source_dir: Path, staged: Path, installed_name: str, harness: str, overlay_dir: Path | None, *, expand_body: bool) -> None:
    shutil.copytree(source_dir, staged, ignore=shutil.ignore_patterns("_overrides"))
    if overlay_dir is not None:
        _copy_overlay(overlay_dir, staged)
    _rewrite_skill_name(staged / "SKILL.md", installed_name, harness, expand_body=expand_body)
    if expand_body:
        _expand_aux_markdown_harness(staged, harness)
        # The package-data bundle (expand_body=False) is not an install: no record.
        record = {"files": _file_hashes(staged)}
        (staged / INSTALL_RECORD).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _file_hashes(root: Path) -> dict[str, str]:
    """Hash every installer-owned file below ``root``. A symlink is hashed by its
    target, with a prefix no file hash has, because the installer never writes one."""
    hashes: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if (
            relative.parts[0] in KEPT_ENTRIES
            or relative.parts[0] == INSTALL_RECORD
            or _GENERATED_NAMES.intersection(relative.parts)
        ):
            continue
        if path.is_symlink():
            hashes[relative.as_posix()] = f"symlink:{os.readlink(path)}"
        elif path.is_file():
            hashes[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def _is_edited(destination_dir: Path, staged: Path) -> bool:
    """True when replacing the installed files could lose somebody's edit.

    A folder from a release that wrote no record counts as edited unless it already
    matches the new files: nothing shows whether a difference is an edit.
    """
    if destination_dir.is_symlink() or not destination_dir.exists():
        return False  # only the link is replaced; its target stays as it is
    if not destination_dir.is_dir():
        return True
    try:
        recorded = json.loads((destination_dir / INSTALL_RECORD).read_text(encoding="utf-8"))["files"]
        recorded = dict(recorded)
    except (OSError, ValueError, KeyError, TypeError):
        recorded = {}
    new = _file_hashes(staged)
    return any(
        digest not in (recorded.get(name), new.get(name))
        for name, digest in _file_hashes(destination_dir).items()
    )


def _backup_path(destination_root: Path, installed_name: str) -> Path:
    # Beside the skill root, not in it: some harnesses load every SKILL.md below it.
    root = Path(os.path.abspath(destination_root))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return root.parent / f"{root.name}-backup" / f"{installed_name}-{stamp}"


def _back_up(destination_dir: Path, backup: Path) -> None:
    backup.parent.mkdir(parents=True, exist_ok=True)
    partial = backup.with_name(f"{backup.name}.partial")
    try:
        if destination_dir.is_dir():
            shutil.copytree(destination_dir, partial, symlinks=True)
        else:
            shutil.copy2(destination_dir, partial)
        os.replace(partial, backup)
    except BaseException:
        _remove(partial)
        raise


def _replace(staged: Path, destination_dir: Path, aside: Path) -> None:
    """Put the staged files in ``destination_dir``, leaving ``KEPT_ENTRIES`` where they are.

    The notes in an installed folder are never moved or copied, so an interruption cannot
    lose them; it leaves a partly upgraded skill that the next install completes. A linked
    skill becomes a folder with a copy of the notes. Its link is moved to ``aside`` first,
    from where ``_clear_staging`` puts it back if the folder does not take its place.
    """
    if destination_dir.is_symlink() or not destination_dir.is_dir():
        if destination_dir.is_symlink():
            # The notes stay in the link's target too; carry them so they are still found.
            for name in KEPT_ENTRIES:
                kept = destination_dir / name
                if kept.is_dir():
                    shutil.rmtree(staged / name, ignore_errors=True)
                    shutil.copytree(kept, staged / name, symlinks=True)
                elif kept.is_file():
                    shutil.copy2(kept, staged / name)
        if destination_dir.is_symlink() or destination_dir.exists():
            aside.mkdir(exist_ok=True)
            os.replace(destination_dir, aside / destination_dir.name)
        os.replace(staged, destination_dir)
        return

    new_names = {path.name for path in staged.iterdir()}
    for path in list(destination_dir.iterdir()):
        if path.name not in new_names and path.name not in KEPT_ENTRIES:
            _remove(path)
    # The record goes last: until then the old one still describes the old files.
    for path in sorted(staged.iterdir(), key=lambda item: item.name == INSTALL_RECORD):
        target = destination_dir / path.name
        if path.name in KEPT_ENTRIES and os.path.lexists(target):
            continue
        if path.is_dir() or (target.is_dir() and not target.is_symlink()):
            _remove(target)
        os.replace(path, target)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif os.path.lexists(path):
        path.unlink()


def _expand_aux_markdown_harness(destination_dir: Path, harness: str) -> None:
    """Expand ``--harness=<harness>`` inside auxiliary Markdown assets/references on
    final installation only (leaving ``sync_skills_bundle`` neutral and keeping
    untouched files such as ``references/pr-writing.md`` byte-identical)."""
    placeholder = "--harness=<harness>"
    replacement = f"--harness={harness}"
    for subdir in ("assets", "references"):
        root = destination_dir / subdir
        if not root.is_dir():
            continue
        for md_path in sorted(root.rglob("*.md")):
            if not md_path.is_file():
                continue
            text = md_path.read_text(encoding="utf-8")
            if placeholder in text:
                md_path.write_text(text.replace(placeholder, replacement), encoding="utf-8")


def _copy_overlay(overlay_dir: Path, destination_dir: Path) -> None:
    for path in overlay_dir.rglob("*"):
        relative = path.relative_to(overlay_dir)
        target = destination_dir / relative
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _rewrite_skill_name(path: Path, installed_name: str, harness: str, *, expand_body: bool = True) -> None:
    text = path.read_text(encoding="utf-8")
    # #26 item 2: the canonical bundle keeps skill-name references harness-neutral
    # as the ``<harness>-<skill>`` placeholder in prose (so the base collapses and
    # avoids per-harness override bloat). On the FINAL install to a harness's skill
    # root, re-expand it to the concrete per-harness form so the installed body
    # references its real sibling skills (e.g. ``claude-execute-phase``), not the
    # literal ``<harness>-execute-phase``. The package-data bundle build
    # (``sync_skills_bundle``) passes ``expand_body=False`` so the shipped bundle
    # stays harness-neutral (and the #12 drift guard stays byte-identical).
    if expand_body:
        text = text.replace("<harness>-", f"{harness}-")
        text = text.replace("--harness=<harness>", f"--harness={harness}")
    lines = text.splitlines()
    for index, line in enumerate(lines[:8]):
        if line.startswith("name: "):
            lines[index] = f"name: {installed_name}"
            break
    path.write_text("\n".join(lines) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
