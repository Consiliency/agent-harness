"""Staged review trees, source identity, manifests and bounded falsifier execution.

For a Git source, ``stage_review_tree`` makes an independent shallow clone
(default ``CLONE_DEPTH`` = 50), records the source commit and overlays the selected
working-tree changes. It avoids shared object alternates and refuses escaping
symlinks. Non-Git sources use a contained copy. Cleanup removes the private stage.

``review_tree_manifest_sha256`` binds selected paths and bytes for authorization
revalidation; it does not prove which files a reviewer actually read. Launch and
jail code in ``panel_invoker`` controls delivery of that staged tree to seats.
Falsifier helpers independently revalidate the staged source and run bounded checks.
This module does not import ``advisor_board`` or ``launcher``.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
from functools import lru_cache
from contextvars import ContextVar
import importlib.metadata
import json
import os
import posixpath
import re
import selectors
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from threading import Event
import time
from pathlib import Path
from pathlib import PurePosixPath

from packaging.markers import default_environment
from packaging.requirements import Requirement

import tomllib

__all__ = [
    "REVIEW_STAGE_DIR_PREFIX",
    "review_tree_paths",
    "review_tree_manifest_sha256",
    "revalidate_falsifier_staged_tree",
    "run_bounded_falsifier_node",
    "stage_review_tree",
    "remove_review_stage",
    "staged_source_commit",
    "is_stale",
    "CLONE_DEPTH",
    "REVIEW_STAGE_TREE_DIRNAME",
]

REVIEW_STAGE_DIR_PREFIX = "pl-panel-stage-"
_FALSIFIER_SYSTEM_ROOTS = (Path("/usr"), Path("/lib"), Path("/lib64"), Path("/bin"))

# Fixed name of the staged tree INSIDE the authorized staged dir. Fixed, not
# caller-chosen, so the authorization's digest and the validator refer to the same
# path by construction -- a caller-supplied name could point the check at one
# directory while the seat reads another.
REVIEW_STAGE_TREE_DIRNAME = "reviewed-tree"

# The stage is WRITABLE on purpose: a panelist has to be able to run tests in it, and
# pytest writes caches before it does anything. Cleanup still restores modes on the way
# down, because a panelist may create read-only directories of its own.


def review_tree_paths(repo: Path) -> list[str] | None:
    """Repo-relative paths a reviewer should see: tracked, plus untracked-but-not-ignored.

    ``None`` when ``repo`` is not a git checkout or git is unavailable, so the
    caller can fall back to a contained full copy.
    """
    try:
        tracked = host_git(repo, "ls-files", "-z",
            capture_output=True, text=True, check=False, timeout=30.0, offline=True,
        )
        if tracked.returncode != 0:
            return None
        untracked = host_git(repo, "ls-files", "-z", "--others", "--exclude-standard",
            capture_output=True, text=True, check=False, timeout=30.0, offline=True,
        )
        if untracked.returncode != 0:
            return None
    except OSError:
        return None
    seen: set[str] = set()
    for chunk in (tracked.stdout, untracked.stdout):
        for rel in chunk.split("\0"):
            if rel:
                seen.add(rel)
    return sorted(seen)


def _refuse_escaping_symlinks(repo: Path, root: Path) -> None:
    """Fail closed on any symlink that could leave the tree, at any mount point.

    Containment is decided TEXTUALLY on the link target rather than by resolving it:
    an absolute target is refused, and a relative target may never traverse above the
    tree root. A textual rule is relocation invariant, so the verdict does not change
    when the stage is bind-mounted at ``/run/phase-loop-review/reviewed-tree``, and it
    does not depend on resolving through intermediate symlinks (each of which is itself
    checked by this same pass, so the whole link graph is covered inductively).

    Note a target that leaves and RE-ENTERS the tree -- e.g.
    ``proc/sys/kernel/leak -> ../../../proc/sys/kernel/hostname`` from three levels down
    -- normalizes back inside and is allowed: ``../../../`` lands exactly on the root,
    not above it. It is in-tree under any mount point. A real escape needs more ``..``
    components than the link's depth.
    """
    # Scoped to the SELECTED paths, not the whole tree. Walking `rglob` scanned
    # gitignored paths that staging would never copy, so an ordinary `.venv/bin/python
    # -> /usr/bin/python3` (absolute, ignored, never staged) refused the entire stage and
    # degraded every seat in the round -- on this repo, which gitignores `.venv`.
    for rel in _selected_paths(repo):
        candidate = repo / rel
        if not candidate.is_symlink():
            continue
        target = os.readlink(candidate)
        if Path(target).is_absolute():
            raise ValueError(f"review staging refuses absolute symlink: {candidate}")
        rel_dir = candidate.parent.relative_to(root)
        normalized = os.path.normpath(os.path.join(str(rel_dir), target))
        if normalized == ".." or normalized.startswith(".." + os.sep):
            raise ValueError(
                f"review staging refuses symlink escaping source tree: {candidate}"
                f" -> {target} (normalizes to {normalized})"
            )
        # Belt and braces: also refuse anything that RESOLVES outside. The two rules
        # catch different things and the board split on which to keep, so both are
        # applied. Lexical is relocation invariant and does not read the filesystem;
        # resolution catches a target reached through an intermediate symlink. A
        # dangling in-tree link is fine -- the stage is a partial copy by design, so
        # absence is expected and is not an escape.
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(
                f"review staging refuses symlink escaping source tree: {candidate}"
                f" -> {target} (resolves to {resolved})"
            ) from exc


def is_review_stage(root: Path) -> bool:
    """Is this directory a stage this runtime produced, rather than a source repo?

    Keyed on the marker `stage_review_tree` writes into the clone's own gitdir, so it
    cannot be confused with an ordinary checkout that happens to sit under the same root.
    """
    return (Path(root) / ".git" / "phase-loop-source-commit").is_file()


def _selected_paths(root: Path) -> list[str]:
    """The path set to hash, on EITHER side of the copy.

    A stage has no ``.git``, so ``review_tree_paths`` returns ``None`` there and the
    walk below is used. The source uses git selection. Both must therefore agree on a
    faithful copy, which means only MATERIALIZED files may be hashed: a tracked file
    deleted from the working tree is listed by ``git ls-files`` but cannot exist in the
    stage, and hashing it on one side only made an honest tree fail validation.
    Dropping it loses nothing -- a deletion still removes the path from the set, which
    still moves the digest.
    """
    # A REVIEW STAGE is enumerated from the FILESYSTEM, never from git. This docstring
    # used to say "a stage has no `.git`, so the walk below is used" -- true when staging
    # was a file copy, false since it became a git CLONE. The clone's index describes the
    # COMMIT, so anything staged that git would not list there is silently dropped from
    # the digest: board round 11, codex, a force-added file matching an ignore rule
    # reached the stage correctly and then failed revalidation because only the SOURCE
    # side counted it. The premise went stale under a change three rounds earlier.
    rel_paths = None if is_review_stage(root) else review_tree_paths(root)
    if rel_paths is None:
        rel_paths = [
            str(p.relative_to(root))
            for p in root.rglob("*")
            if (p.is_file() or p.is_symlink()) and ".git" not in p.relative_to(root).parts
        ]
    return sorted(
        rel for rel in rel_paths
        if (root / rel).is_symlink() or (root / rel).is_file()
    )


# Read size for streaming a file into its manifest digest (bounded memory).
_MANIFEST_CHUNK_BYTES = 1 << 20


def review_tree_manifest_sha256(root: Path) -> str:
    """Digest binding the reviewed PATH SET and its BYTES.

    Both halves matter: hashing content alone would let a rename pass unnoticed, and
    hashing paths alone would let a length-preserving edit pass.

    **Every field is fixed width.** A delimited record such as
    ``blob <sha> <len> <path>\n`` is NOT injective, because a path may contain a
    newline (git permits it and ``ls-files -z`` preserves it), so a single file named
    ``"a\nblob <sha-of-empty> 0 b"`` serialized byte-identically to two empty files
    ``a`` and ``b``. Hashing the path instead of embedding it makes every record the
    same length, so the concatenation can be parsed exactly one way.

    Symlinks are recorded by their target text rather than followed, so a stage cannot
    be made to hash like its source by pointing at different bytes.
    """
    root = Path(root).resolve(strict=True)
    digest = hashlib.sha256()
    for rel in _selected_paths(root):
        target = root / rel
        if target.is_symlink():
            payload = os.readlink(target).encode("utf-8")
            content = hashlib.sha256(payload)
            length = len(payload)
            kind = b"link"
        else:
            # Streamed in bounded chunks: only the digest and length are kept, so peak
            # memory does not grow with the file. Identical to hashing the whole payload.
            content = hashlib.sha256()
            length = 0
            with open(target, "rb") as handle:
                while chunk := handle.read(_MANIFEST_CHUNK_BYTES):
                    content.update(chunk)
                    length += len(chunk)
            kind = b"blob"
        # The EXECUTABLE BIT is execution-relevant state, so it belongs in the digest.
        # Without it a stage that silently dropped `chmod +x` still matched the source and
        # the authorization accepted it -- the reviewer got a script it could not run and
        # nothing said so (board round 9, codex). One bit, fixed width, and a mode change
        # now moves the digest instead of hiding inside it. Only the executable bit: the
        # rest of the mode is noise that would make the digest depend on umask.
        executable = b"1" if (not target.is_symlink() and os.access(target, os.X_OK)) else b"0"
        digest.update(
            kind                                                    # 4 bytes, fixed
            + executable                                            # 1 byte, fixed
            + content.hexdigest().encode("ascii")                   # 64 bytes, fixed
            + b"%020d" % length                                     # 20 bytes, fixed
            + hashlib.sha256(rel.encode("utf-8")).hexdigest().encode("ascii")  # 64, fixed
        )
    return digest.hexdigest()


def revalidate_falsifier_staged_tree(
    *, staged: Path, reviewed_sha: str, timeout: float = 30.0,
) -> None:
    """Refuse any materialized stage path or byte absent from the reviewed Git tree."""
    staged = Path(staged).resolve(strict=True)
    deadline = time.monotonic() + float(timeout)

    def _remaining() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(
                cmd=["git", "-C", str(staged), "revalidate_falsifier_staged_tree"],
                timeout=timeout,
            )
        return remaining

    if _git(staged, "rev-parse", "HEAD", timeout=_remaining()).strip() != reviewed_sha:
        raise ValueError("falsifier staged HEAD differs from reviewed SHA")
    object_format = _git(staged, "rev-parse", "--show-object-format", timeout=_remaining()).strip()
    if object_format not in ("sha1", "sha256"):
        raise ValueError("unsupported falsifier Git object format")
    tree = host_git(staged, "ls-tree", "-rz", "--full-tree", reviewed_sha,
        capture_output=True, check=True, timeout=_remaining(), offline=True,
    ).stdout
    expected: dict[str, tuple[str, str]] = {}
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        header, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split(" ")
        path = raw_path.decode("utf-8", "surrogateescape")
        if kind != "blob" or mode not in ("100644", "100755", "120000"):
            raise ValueError("unsupported falsifier Git tree entry")
        expected[path] = (mode, oid)
    observed: set[str] = set()
    def reject_unenumerable(error):
        raise ValueError("falsifier staged tree cannot be enumerated") from error

    for directory, dirs, files in os.walk(
        staged, topdown=True, followlinks=False, onerror=reject_unenumerable,
    ):
        current = Path(directory)
        if current == staged and ".git" in dirs:
            dirs.remove(".git")
        for name in list(dirs):
            if (current / name).is_symlink():
                dirs.remove(name)
                files.append(name)
        for name in files:
            target = current / name
            rel = target.relative_to(staged).as_posix()
            observed.add(rel)
            if rel not in expected:
                raise ValueError("falsifier staged tree has an extra path")
            mode, oid = expected[rel]
            if target.is_symlink():
                if mode != "120000":
                    raise ValueError("falsifier staged file became a symlink")
                payload = os.readlink(target).encode("utf-8", "surrogateescape")
            elif target.is_file():
                actual_mode = "100755" if target.stat().st_mode & stat.S_IXUSR else "100644"
                if actual_mode != mode:
                    raise ValueError("falsifier staged executable bit changed")
                payload = target.read_bytes()
            else:
                raise ValueError("falsifier staged path is not a regular file")
            blob = b"blob " + str(len(payload)).encode("ascii") + b"\0" + payload
            if hashlib.new(object_format, blob).hexdigest() != oid:
                raise ValueError("falsifier staged bytes differ from reviewed Git tree")
    if observed != expected.keys():
        raise ValueError("falsifier staged tree is missing reviewed paths")


def _snapshot_falsifier_dependencies(stage: Path, destination: Path) -> None:
    """Copy only installed distribution-owned files into a disposable import root."""
    inventory = subprocess.run(
        ["/usr/bin/python3", "-S", "-c",
         "import json,site,sys; print(json.dumps({'paths':site.getsitepackages()+"
         "[site.getusersitepackages()], "
         "'version':list(sys.version_info[:3])}))"],
        capture_output=True, text=True, check=True, timeout=3,
        cwd="/",
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"},
    )
    interpreter = json.loads(inventory.stdout)
    paths = [path for path in interpreter["paths"] if isinstance(path, str) and path.startswith("/")]
    version = interpreter["version"]
    cross_minor = version[:2] != list(sys.version_info[:2])
    prefixes = (Path(sys.prefix), Path(sys.base_prefix))
    paths = list(dict.fromkeys([
        *(path for path in sys.path
          if path.startswith("/")
          and any(part in ("site-packages", "dist-packages") for part in Path(path).parts)
          and any(Path(path).is_relative_to(prefix) for prefix in prefixes)),
        *paths,
    ]))
    marker_environment = default_environment()
    marker_environment["python_version"] = f"{version[0]}.{version[1]}"
    marker_environment["python_full_version"] = ".".join(map(str, version))
    marker_environment["extra"] = ""
    available: dict[str, importlib.metadata.Distribution] = {}
    for distribution in importlib.metadata.distributions(path=paths):
        declared_name = distribution.metadata.get("Name")
        if declared_name:
            available.setdefault(re.sub(r"[-_.]+", "-", declared_name).lower(), distribution)
    requirements = ["pytest"]
    project = stage / "phase-loop-runtime" / "pyproject.toml"
    if project.is_file():
        if not project.resolve(strict=True).is_relative_to(stage.resolve(strict=True)):
            raise ValueError("falsifier project path outside staged tree")
        payload = tomllib.loads(project.read_text(encoding="utf-8"))
        project_metadata = payload.get("project", {})
        if not isinstance(project_metadata, dict):
            raise ValueError("falsifier project metadata is invalid")
        declared = project_metadata.get("dependencies", [])
        if not isinstance(declared, list) or not all(isinstance(item, str) for item in declared):
            raise ValueError("falsifier project dependencies are invalid")
        requirements.extend(declared)
    pending = list(requirements)
    seen: set[str] = set()
    copied_bytes = 0
    while pending:
        requirement = Requirement(pending.pop())
        try:
            selected = requirement.marker is None or requirement.marker.evaluate(marker_environment)
        except KeyError as exc:
            raise ValueError("falsifier dependency marker context is unsupported") from exc
        if not selected:
            continue
        name = re.sub(r"[-_.]+", "-", requirement.name).lower()
        if name in seen:
            continue
        seen.add(name)
        distribution = available.get(name)
        if distribution is None:
            continue  # An unavailable import remains a typed test-run error.
        pending.extend(distribution.requires or ())
        root = Path(distribution.locate_file("")).resolve(strict=True)
        # Runs execute without site processing, so every dependency must be staged
        # here. A distribution without a RECORD (a distro-packaged egg-info) is
        # staged from its declared top-level modules instead.
        for entry in distribution.files or _falsifier_top_level_files(distribution, root):
            parts = entry.parts
            if (not parts or entry.is_absolute() or ".." in parts
                    or "__pycache__" in parts or entry.suffix == ".pth"):
                continue
            if cross_minor and entry.suffix in (".so", ".pyd", ".dll", ".dylib"):
                continue
            if any(part.startswith(".env") or part.endswith((".key", ".pem")) for part in parts):
                continue
            original = Path(distribution.locate_file(entry))
            if original.is_symlink() or not original.is_file():
                continue
            source = original.resolve(strict=True)
            if not source.is_relative_to(root):
                continue
            target = destination.joinpath(*parts)
            if target.exists():
                if target.read_bytes() != source.read_bytes():
                    raise ValueError("falsifier dependency file collision")
                continue
            copied_bytes += source.stat().st_size
            if copied_bytes > 268_435_456:
                raise ValueError("falsifier dependency snapshot exceeds 256 MiB")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def _is_eligible_falsifier_entry(entry: PurePosixPath, *, cross_minor: bool) -> bool:
    parts = entry.parts
    if (not parts or entry.is_absolute() or ".." in parts
            or "__pycache__" in parts or entry.suffix == ".pth"):
        return False
    if cross_minor and entry.suffix in (".so", ".pyd", ".dll", ".dylib"):
        return False
    if any(part.startswith(".env") or part.endswith((".key", ".pem")) for part in parts):
        return False
    if parts[0].endswith((".dist-info", ".egg-info")):
        return False
    return True


def _raw_inventory_entries(
    distribution: importlib.metadata.Distribution,
    root: Path,
) -> list[PurePosixPath] | None:
    text = distribution.read_text("RECORD")
    if text:
        return [
            PurePosixPath(row[0])
            for row in csv.reader(text.splitlines())
            if row and row[0]
        ]
    installed = distribution.read_text("installed-files.txt")
    subdir = getattr(distribution, "_path", None)
    if installed and subdir is not None:
        base_dir = Path(distribution.locate_file(""))
        try:
            rel_subdir = Path(subdir).relative_to(base_dir).as_posix()
        except ValueError:
            try:
                rel_subdir = Path(subdir).resolve(strict=True).relative_to(root).as_posix()
            except ValueError:
                return None
        entries: list[PurePosixPath] = []
        root_prefixes = tuple(dict.fromkeys((root.as_posix(), base_dir.as_posix())))
        for raw_line in installed.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if posixpath.isabs(line):
                norm_abs = PurePosixPath(posixpath.normpath(line))
                rel_entry: PurePosixPath | None = None
                for prefix in root_prefixes:
                    try:
                        rel_entry = norm_abs.relative_to(prefix)
                        break
                    except ValueError:
                        continue
                entries.append(rel_entry if rel_entry is not None else norm_abs)
            else:
                entries.append(PurePosixPath(posixpath.normpath(posixpath.join(rel_subdir, line))))
        return entries
    return None


def falsifier_distribution_state(name: str) -> str:
    """Whether the falsifier's dependency snapshot can stage ``name`` and its dependencies.

    Returns:
      * ``"present"``: ``name`` (and its marker-selected dependencies) are installed where
        ``_snapshot_falsifier_dependencies`` reads and all eligible non-metadata files are
        readable regular files without symlinked leaves or ancestor directories inside their
        distribution roots (e.g. ``uv`` ``copy``, ``hardlink``, or ``clone`` modes).
      * ``"symlink_linked"``: the winning distribution for ``name`` (or one of its
        marker-selected dependencies) contains eligible non-metadata files or directories
        that are symlinks (including dangling or nested directory links) or resolve outside
        the distribution root (e.g. ``UV_LINK_MODE=symlink``), which
        ``_snapshot_falsifier_dependencies`` skips.
      * ``"missing"``: ``name`` (or a marker-selected dependency) is absent, carries no
        stageable non-metadata files, or has missing, non-regular, or unreadable eligible
        files.

    Raises ``OSError``, ``subprocess.SubprocessError`` or ``ValueError`` when the inventory
    itself cannot run (no ``/usr/bin/python3``) or returns malformed data: that is
    "cannot tell", not "missing".

    This deliberately repeats the snapshot's path discovery and file filtering instead of
    sharing it: the falsifier layout identity (``seat_jail.falsifier_layout_identity``)
    hashes ``_snapshot_falsifier_dependencies``'s source, so touching that function would
    invalidate every host's recorded jail pass. ``test_seat_jail_prerequisites_1357`` pins
    the two to the same answer across search paths, file shapes, and ``uv`` link modes."""
    inventory = subprocess.run(
        ["/usr/bin/python3", "-S", "-c",
         "import json,site,sys; print(json.dumps({'paths':site.getsitepackages()+"
         "[site.getusersitepackages()], "
         "'version':list(sys.version_info[:3])}))"],
        capture_output=True, text=True, check=True, timeout=3,
        cwd="/",
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"},
    )
    interpreter = json.loads(inventory.stdout)
    if (not isinstance(interpreter, dict)
            or not isinstance(interpreter.get("paths"), list)
            or not isinstance(interpreter.get("version"), list)
            or len(interpreter["version"]) < 2
            or not all(isinstance(part, int) for part in interpreter["version"][:2])):
        raise ValueError("falsifier interpreter inventory is invalid")
    system_paths = [path for path in interpreter["paths"]
                    if isinstance(path, str) and path.startswith("/")]
    version = interpreter["version"]
    cross_minor = version[:2] != list(sys.version_info[:2])
    prefixes = (Path(sys.prefix), Path(sys.base_prefix))
    paths = list(dict.fromkeys([
        *(path for path in sys.path
          if path.startswith("/")
          and any(part in ("site-packages", "dist-packages") for part in Path(path).parts)
          and any(Path(path).is_relative_to(prefix) for prefix in prefixes)),
        *system_paths,
    ]))
    marker_environment = default_environment()
    marker_environment["python_version"] = f"{version[0]}.{version[1]}"
    marker_environment["python_full_version"] = ".".join(map(str, version))
    marker_environment["extra"] = ""
    available: dict[str, importlib.metadata.Distribution] = {}
    for distribution in importlib.metadata.distributions(path=paths):
        declared_name = distribution.metadata.get("Name")
        if declared_name:
            available.setdefault(re.sub(r"[-_.]+", "-", declared_name).lower(), distribution)
    pending = [name]
    seen: set[str] = set()
    missing_dependency = False
    while pending:
        requirement = Requirement(pending.pop())
        try:
            selected = requirement.marker is None or requirement.marker.evaluate(marker_environment)
        except KeyError as exc:
            raise ValueError("falsifier dependency marker context is unsupported") from exc
        if not selected:
            continue
        dist_name = re.sub(r"[-_.]+", "-", requirement.name).lower()
        if dist_name in seen:
            continue
        seen.add(dist_name)
        distribution = available.get(dist_name)
        if distribution is None:
            missing_dependency = True
            continue
        pending.extend(distribution.requires or ())
        try:
            root = Path(distribution.locate_file("")).resolve(strict=True)
            recorded = distribution.files
            raw_inventory = _raw_inventory_entries(distribution, root)
        except OSError:
            missing_dependency = True
            continue
        eligible_raw = (
            [entry for entry in raw_inventory
             if _is_eligible_falsifier_entry(entry, cross_minor=cross_minor)]
            if raw_inventory is not None else []
        )
        if raw_inventory is not None and (recorded or eligible_raw):
            entries = eligible_raw
        elif recorded:
            entries = [entry for entry in recorded
                       if _is_eligible_falsifier_entry(entry, cross_minor=cross_minor)]
        else:
            # Mirror ``distribution.files or _falsifier_top_level_files(distribution, root)``:
            # fall back for both ``None`` and ``[]`` when no eligible inventory entries exist,
            # and detect top-level or nested directory symlinks skipped by ``os.walk``.
            top_level_unreadable = False
            try:
                top_level_names = (distribution.read_text("top_level.txt") or "").split()
            except OSError:
                missing_dependency = True
                continue
            for mod_name in top_level_names:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", mod_name):
                    continue
                package = root / mod_name
                if package.is_symlink():
                    return "symlink_linked"
                if package.is_dir():
                    def _on_walk_error(_exc: OSError) -> None:
                        nonlocal top_level_unreadable
                        top_level_unreadable = True

                    for directory, dirs, _found in os.walk(
                        package, followlinks=False, onerror=_on_walk_error,
                    ):
                        dirs[:] = sorted(
                            item for item in dirs
                            if item != "__pycache__"
                            and not item.startswith(".env")
                            and not item.endswith((".key", ".pem"))
                        )
                        for dir_name in dirs:
                            if (Path(directory) / dir_name).is_symlink():
                                return "symlink_linked"
            if top_level_unreadable:
                missing_dependency = True
            entries = [entry for entry in _falsifier_top_level_files(distribution, root)
                       if _is_eligible_falsifier_entry(entry, cross_minor=cross_minor)]
        staged_files = 0
        for entry in entries:
            current = root
            for part in entry.parts:
                current = current / part
                if current.is_symlink():
                    return "symlink_linked"
            original = Path(distribution.locate_file(entry))
            try:
                info = os.lstat(original)
            except OSError:
                missing_dependency = True
                continue
            if stat.S_ISLNK(info.st_mode):
                return "symlink_linked"
            if not stat.S_ISREG(info.st_mode):
                missing_dependency = True
                continue
            try:
                source = original.resolve(strict=True)
            except OSError:
                missing_dependency = True
                continue
            if not source.is_relative_to(root):
                return "symlink_linked"
            try:
                with source.open("rb"):
                    pass
            except OSError:
                missing_dependency = True
                continue
            staged_files += 1
        if staged_files == 0:
            missing_dependency = True
    return "missing" if missing_dependency else "present"


def falsifier_distribution_available(name: str) -> bool:
    """Whether the falsifier's dependency snapshot can stage an installed distribution ``name``."""
    return falsifier_distribution_state(name) == "present"


_DEFAULT_FALSIFIER_DISTRIBUTION_AVAILABLE = falsifier_distribution_available


def _falsifier_top_level_files(
    distribution: importlib.metadata.Distribution, root: Path,
) -> list[PurePosixPath]:
    """Relative files of a RECORD-less distribution's declared top-level modules."""
    names = (distribution.read_text("top_level.txt") or "").split()
    files: list[PurePosixPath] = []
    for name in names:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue
        package = root / name
        if package.is_dir() and not package.is_symlink():
            for directory, dirs, found in os.walk(package, followlinks=False):
                dirs[:] = sorted(item for item in dirs if item != "__pycache__")
                files.extend(PurePosixPath(Path(directory, item).relative_to(root).as_posix())
                             for item in sorted(found))
        else:
            files.extend(PurePosixPath(candidate.name) for candidate in sorted(root.glob(f"{name}.*"))
                         if candidate.suffix in (".py", ".so") or candidate.name.startswith(f"{name}.cpython"))
    return files


def run_bounded_falsifier_node(
    *, staged: Path, nodeid: str, wall_clock_s: float, output_cap_bytes: int,
) -> tuple[int | None, bytes, bytes, str | None, dict[str, object] | None]:
    """Run one pytest node in a credentialless, networkless staged-tree mount."""
    stage = Path(staged).resolve(strict=True)
    # agent-harness#1134 (EC-EXECFIND-2): the stage and the copied dependency root are
    # this run's protected objects, so every regular file in them must have exactly
    # one link before and after the run. The shared system interpreter is read-only
    # to the run and only digested; a change during the run is an error. The child
    # launches the exact resolved executable the digest measures.
    executable, entries, identity = _falsifier_interpreter_scope()
    interpreter = _falsifier_interpreter_digest(executable, entries)
    from .sandbox_policy import staging_root

    from .sandbox_retention import claim_scratch_dir, release_scratch_dir

    with tempfile.TemporaryDirectory(prefix="pl-falsifier-deps-",
                                     dir=str(staging_root())) as temporary:
        dependencies = Path(temporary)
        claim_scratch_dir(dependencies)  # swept only once this process is gone
        _snapshot_falsifier_dependencies(stage, dependencies)
        _require_single_link_files((stage, dependencies))
        result = _run_bounded_falsifier_node(
            staged=stage, dependencies=dependencies, nodeid=nodeid,
            wall_clock_s=wall_clock_s, output_cap_bytes=output_cap_bytes,
            interpreter=executable,
        )
        _require_single_link_files((stage, dependencies))
    release_scratch_dir(dependencies)
    if (_falsifier_interpreter_scope() != (executable, entries, identity)
            or _falsifier_interpreter_digest(executable, entries) != interpreter):
        raise ValueError("falsifier system interpreter changed during the run")
    return result


def _falsifier_resolved_interpreter() -> Path:
    """Resolve the canonical interpreter once; the run launches and measures this path."""
    executable = Path(os.path.realpath("/usr/bin/python3"))
    if (not executable.is_absolute() or executable.is_symlink() or not executable.is_file()
            or not any(executable.is_relative_to(root.resolve())
                       for root in _FALSIFIER_SYSTEM_ROOTS if root.exists())):
        raise ValueError("falsifier interpreter is not a system-mounted file")
    return executable


# The child's interpreter flags and environment, less the run's own PYTHONPATH (its
# staged tree and copied dependencies, which are protected objects checked by link).
# ``-S``: falsifier runs execute without site processing, so no ``.pth``,
# ``sitecustomize`` or ``usercustomize`` runs and no host site directory is on
# ``sys.path``. The interpreter's inputs are its stdlib entries plus the run's
# explicit staged paths (PYTHONPATH), which the link check covers.
_FALSIFIER_PYTHON_FLAGS = ("-s", "-S")
FALSIFIER_HOST_SITE_REFUSED = "falsifier_host_site_packages_refused"
_FALSIFIER_PYTHON_ENV = {
    "PATH": "/usr/bin:/bin", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
}


def _falsifier_interpreter_scope(
    executable: Path | None = None,
) -> tuple[Path, tuple[Path, ...], str]:
    """Ask the resolved interpreter, launched exactly as the run launches it, what it imports from.

    The run executes without site processing, so this report and the launch are
    identical by construction: the measured set is the interpreter's own
    ``sys.path`` under ``_FALSIFIER_PYTHON_FLAGS`` and the run's environment (less
    the run's staged PYTHONPATH). A host site-packages directory on that path is
    refused; dependencies come only from the staged dependency root.
    """
    executable = executable or _falsifier_resolved_interpreter()
    completed = subprocess.run(
        [str(executable), *_FALSIFIER_PYTHON_FLAGS, "-c",
         "import json,sys; print(json.dumps({'path':sys.path,'prefix':sys.prefix,"
         "'exec_prefix':sys.exec_prefix,'base_prefix':sys.base_prefix,"
         "'no_site':sys.flags.no_site,'site_loaded':'site' in sys.modules}))"],
        capture_output=True, text=True, check=True, timeout=5,
        cwd="/", env=dict(_FALSIFIER_PYTHON_ENV),
    )
    scope = json.loads(completed.stdout)
    paths = scope.get("path") if isinstance(scope, dict) else None
    if (not isinstance(paths, list) or not all(isinstance(item, str) for item in paths)
            or not all(isinstance(scope.get(key), str)
                       for key in ("prefix", "exec_prefix", "base_prefix"))):
        raise ValueError("falsifier system interpreter scope is invalid")
    if scope.get("no_site") != 1 or scope.get("site_loaded") is not False:
        raise ValueError("falsifier interpreter did not start without site processing")
    # "" is the child's working directory, the staged tree; any other relative entry
    # has no fixed meaning and is refused.
    if any(item and not item.startswith("/") for item in paths):
        raise ValueError("falsifier system interpreter scope has a relative entry")
    if any(part in ("site-packages", "dist-packages")
           for item in paths for part in Path(item).parts):
        raise ValueError(f"{FALSIFIER_HOST_SITE_REFUSED}: host site directory on the falsifier path")
    entries = tuple(dict.fromkeys(Path(item) for item in paths if item))
    return executable, entries, json.dumps(scope, sort_keys=True)


_FALSIFIER_INTERPRETER_ENTRY_LIMIT = 1_000_000
# Files the import system executes or opens as a path entry are hashed by content.
_FALSIFIER_CONTENT_SUFFIXES = (".pth", ".zip", ".egg", ".whl")
_FALSIFIER_CONTENT_NAMES = frozenset({"sitecustomize.py", "usercustomize.py"})


def _falsifier_interpreter_digest(executable: Path, directories: tuple[Path, ...]) -> str:
    """Digest the interpreter binary and every path entry it imports from.

    The binary, every file path entry (an archive), every ``.pth``/archive/customize
    file and every file reached through a symlink that leaves the measured entries
    are hashed by content; directories are digested by an lstat manifest whose
    ctime changes on any content or metadata write. An entry of any other type
    fails closed.
    """
    def reject_unenumerable(error):
        raise ValueError("falsifier system interpreter cannot be enumerated") from error

    measured = tuple(Path(os.path.realpath(root)) for root in directories)

    def is_measured(path: Path) -> bool:
        return any(path == root or root in path.parents for root in measured)

    digest = hashlib.sha256()
    entries = 0

    def record(path: str, details: os.stat_result, *, content: bool) -> None:
        nonlocal entries
        entries += 1
        if entries > _FALSIFIER_INTERPRETER_ENTRY_LIMIT:
            raise ValueError("falsifier system interpreter scope is too large")
        digest.update(repr((path, details.st_mode, details.st_size, details.st_dev,
                            details.st_ino, details.st_mtime_ns,
                            details.st_ctime_ns)).encode())
        if content:
            digest.update(hashlib.sha256(Path(path).read_bytes()).digest())

    details = executable.lstat()
    if not stat.S_ISREG(details.st_mode):
        raise ValueError("falsifier interpreter is not a regular file")
    record(str(executable), details, content=True)
    pending: list[tuple[Path, bool]] = [(root, False) for root in measured]
    visited: set[Path] = set()
    while pending:
        root, external = pending.pop(0)
        if root in visited:
            continue
        visited.add(root)
        try:
            details = os.stat(root)
        except FileNotFoundError:
            digest.update(repr((str(root), None)).encode())
            continue
        if not stat.S_ISDIR(details.st_mode):
            if not stat.S_ISREG(details.st_mode):
                raise ValueError("falsifier interpreter path entry cannot be digested")
            record(str(root), details, content=True)
            continue
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=reject_unenumerable):
            dirs.sort()
            for name in sorted((*dirs, *files)):
                path = os.path.join(directory, name)
                details = os.lstat(path)
                if not (stat.S_ISREG(details.st_mode) or stat.S_ISDIR(details.st_mode)
                        or stat.S_ISLNK(details.st_mode)):
                    raise ValueError("falsifier interpreter path entry cannot be digested")
                record(path, details, content=stat.S_ISREG(details.st_mode) and (
                    external or name.endswith(_FALSIFIER_CONTENT_SUFFIXES)
                    or name in _FALSIFIER_CONTENT_NAMES))
                if stat.S_ISLNK(details.st_mode):
                    digest.update(os.readlink(path).encode("utf-8", "surrogateescape"))
                    target = Path(os.path.realpath(path))
                    if not is_measured(target):
                        pending.append((target, True))
    return digest.hexdigest()


def _require_single_link_files(roots: tuple[Path, ...]) -> None:
    """Refuse a protected regular file that shares its inode with any other path."""
    def reject_unenumerable(error):
        raise ValueError("falsifier protected tree cannot be enumerated") from error

    for root in roots:
        for directory, _dirs, files in os.walk(root, followlinks=False, onerror=reject_unenumerable):
            for name in files:
                details = os.lstat(os.path.join(directory, name))
                if stat.S_ISREG(details.st_mode) and details.st_nlink != 1:
                    raise ValueError("falsifier protected file has more than one hard link")


def _mountinfo_field(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)


def _falsifier_mounts() -> list[tuple[str, PurePosixPath, Path]]:
    """(device, root within that filesystem, mount point) for every visible mount."""
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        fields = line.split(" ")
        mounts.append((
            fields[2], PurePosixPath(_mountinfo_field(fields[3])),
            Path(_mountinfo_field(fields[4])),
        ))
    if not mounts:
        raise ValueError("falsifier mount table is unavailable")
    return mounts


def _filesystem_location(
    path: Path, mounts: list[tuple[str, PurePosixPath, Path]],
) -> tuple[str, PurePosixPath]:
    """Where ``path`` lives: its device and its path within that filesystem."""
    containing = [
        (len(point.parts), index, device, root, point)
        for index, (device, root, point) in enumerate(mounts)
        if path == point or point in path.parents
    ]
    if not containing:
        raise ValueError("falsifier path has no containing mount")
    _depth, _index, device, root, point = max(containing)
    return device, root / path.relative_to(point).as_posix()


FALSIFIER_REPOSITORY_SUBMOUNT = "falsifier_repository_submount_refused"


def _falsifier_repo_has_submount(repo: Path) -> bool:
    """Whether any mount point is at or under the repository.

    A repository that contains a mount is refused as a layout, rather than by
    enumerating where else that mount's content might be reachable.
    """
    source = Path(repo).resolve()
    return any(point == source or source in point.parents
               for _device, _root, point in _falsifier_mounts())


def _falsifier_repo_exposed_by_system_mount(repo: Path) -> bool:
    """Whether any part of the live tree is reachable through a system-root mount.

    Checked by identity, not pathname: each exposed root and every mount beneath it
    is located by device and path within its filesystem (``/proc/self/mountinfo``),
    so a bind alias of the repository, an ancestor or a descendant is refused.
    """
    source = Path(repo).resolve()
    roots = [root.resolve() for root in _FALSIFIER_SYSTEM_ROOTS if root.exists()]
    if any(source.is_relative_to(root) for root in roots):
        return True
    mounts = _falsifier_mounts()
    device, location = _filesystem_location(source, mounts)
    exposed = [_filesystem_location(root, mounts) for root in roots]
    exposed += [
        (mount_device, mount_root) for mount_device, mount_root, point in mounts
        if any(point == root or root in point.parents for root in roots)
    ]
    return any(mount_device == device
               and (location == mount_root or mount_root in location.parents
                    or location in mount_root.parents)
               for mount_device, mount_root in exposed)


def _run_bounded_falsifier_node(
    *, staged: Path, dependencies: Path, nodeid: str,
    wall_clock_s: float, output_cap_bytes: int, interpreter: Path | None = None,
    cancel: Event | None = None,
) -> tuple[int | None, bytes, bytes, str | None, dict[str, object] | None]:
    if wall_clock_s <= 0 or output_cap_bytes <= 0:
        raise ValueError("falsifier bounds must be positive")
    bwrap = Path("/usr/bin/bwrap")
    python = interpreter if interpreter is not None else _falsifier_resolved_interpreter()
    if not bwrap.is_file() or not python.is_file():
        raise ValueError("falsifier requires canonical bwrap and python3")
    stage = Path(staged).resolve(strict=True)
    argv = [str(bwrap), "--unshare-all", "--die-with-parent", "--new-session", "--clearenv"]
    for system_root in _FALSIFIER_SYSTEM_ROOTS:
        if system_root.exists():
            argv.extend(("--ro-bind", str(system_root), str(system_root)))
    argv.extend(("--ro-bind", str(dependencies), "/deps"))
    token = secrets.token_hex(24)
    reporting_key = secrets.token_hex(32).encode("ascii")
    # This trusted wrapper reads pytest's call-phase reports before interpreter
    # shutdown. Test-registered atexit handlers never run; a test that aborts the
    # process before pytest returns leaves no completed report and is an error.
    wrapper = (
        "import hashlib,hmac,json,os,pytest,sys\n"
        "def main():\n"
        " secret=sys.stdin.buffer.readline().rstrip(b'\\n')\n"
        " sys.stdin=open('/dev/null')\n"
        " calls=[]\n"
        " collection_failed=[False]\n"
        " collection_skipped=[False]\n"
        " root_match_count=[None]\n"
        " collection_hook_failed=[False]\n"
        " session_started=[False]\n"
        " selected_count=[None]\n"
        " selection_exact=[False]\n"
        " class Reporter:\n"
        "  def pytest_sessionstart(self, session):\n"
        "   session_started[0]=True\n"
        "  @pytest.hookimpl(hookwrapper=True, tryfirst=True)\n"
        "  def pytest_make_collect_report(self, collector):\n"
        "   outcome=yield\n"
        "   if outcome.excinfo is None:\n"
        "    report=outcome.get_result()\n"
        "    if report.nodeid=='' and report.passed: root_match_count[0]=len(report.result)\n"
        "  @pytest.hookimpl(hookwrapper=True, tryfirst=True)\n"
        "  def pytest_collectreport(self, report):\n"
        "   outcome=yield\n"
        "   if outcome.excinfo is not None: collection_hook_failed[0]=True\n"
        "   if report.failed: collection_failed[0]=True\n"
        "   if report.skipped: collection_skipped[0]=True\n"
        "  @pytest.hookimpl(hookwrapper=True, tryfirst=True)\n"
        "  def pytest_collection_modifyitems(self, session, config, items):\n"
        "   outcome=yield\n"
        "   if outcome.excinfo is not None: collection_hook_failed[0]=True\n"
        "  @pytest.hookimpl(hookwrapper=True, tryfirst=True)\n"
        "  def pytest_collection_finish(self, session):\n"
        "   outcome=yield\n"
        "   if outcome.excinfo is not None: collection_hook_failed[0]=True\n"
        "   selected_count[0]=len(session.items)\n"
        "   selection_exact[0]=(selected_count[0]==1 and session.items[0].nodeid==sys.argv[1])\n"
        "   if selected_count[0] and not selection_exact[0]:\n"
        "    raise pytest.UsageError('falsifier selector must name exactly one collected item')\n"
        "  @pytest.hookimpl(tryfirst=True)\n"
        "  def pytest_runtestloop(self, session):\n"
        "   if len(session.items)!=1 or session.items[0].nodeid!=sys.argv[1]:\n"
        "    raise pytest.UsageError('falsifier final selection is not the named item')\n"
        "  @pytest.hookimpl(tryfirst=True)\n"
        "  def pytest_runtest_protocol(self, item, nextitem):\n"
        "   if item.nodeid!=sys.argv[1]:\n"
        "    raise pytest.UsageError('falsifier dispatched an unnamed item')\n"
        "  def pytest_runtest_logreport(self, report):\n"
        "   if report.when == 'call':\n"
        "    calls.append({'nodeid': report.nodeid, 'outcome': report.outcome, "
        "'wasxfail': hasattr(report, 'wasxfail')})\n"
        " code=pytest.main(['-q','-c','/dev/null','--rootdir=/work','-o','addopts=',"
        "'-p','no:cacheprovider','--junitxml=/work/.falsifier-junit.xml',"
        "sys.argv[1]], plugins=[Reporter()])\n"
        " sys.stdout.flush(); sys.stderr.flush()\n"
        " payload=json.dumps({'schema':'falsifier_pytest_report.v1',"
        "'exit':int(code),'calls':calls,'collection_failed':collection_failed[0],"
        "'collection_skipped':collection_skipped[0],"
        "'root_match_count':root_match_count[0],"
        "'collection_hook_failed':collection_hook_failed[0],"
        "'session_started':session_started[0],'selected_count':selected_count[0],"
        "'selection_exact':selection_exact[0]},separators=(',',':'))\n"
        " signature=hmac.new(secret,payload.encode(),hashlib.sha256).hexdigest()\n"
        " os.write(1, ('\\nFALSIFIER_RESULT::'+sys.argv[2]+':'+signature+':'+payload+'\\n').encode())\n"
        " os._exit(0)\n"
        "main()\n"
    )
    argv.extend((
        "--bind", str(stage), "/work", "--tmpfs", "/tmp", "--proc", "/proc",
        "--dev", "/dev", "--dir", "/home", "--dir", "/home/falsifier",
        "--chdir", "/work", "--setenv", "HOME", "/home/falsifier",
        "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "PYTHONPATH",
        "/work/phase-loop-runtime/src:/work/phase-loop-runtime/tests:/deps",
        "--setenv", "PYTHONNOUSERSITE", "1", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1",
        str(python), *_FALSIFIER_PYTHON_FLAGS, "-c", wrapper, nodeid, token,
    ))
    proc = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, start_new_session=True,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    try:
        proc.stdin.write(reporting_key + b"\n")
        proc.stdin.flush()
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    streams = {proc.stdout: bytearray(), proc.stderr: bytearray()}
    selector = selectors.DefaultSelector()
    for stream in streams:
        os.set_blocking(stream.fileno(), False)
        selector.register(stream, selectors.EVENT_READ)
    deadline = time.monotonic() + wall_clock_s
    failure: str | None = None
    try:
        while selector.get_map():
            if cancel is not None and cancel.is_set():
                failure = "falsifier cancelled"
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure = "falsifier wall-clock bound expired"
                break
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fileobj.fileno(), min(65536, output_cap_bytes + 1))
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                streams[key.fileobj].extend(chunk)
                if sum(len(data) for data in streams.values()) > output_cap_bytes:
                    failure = "falsifier output cap exceeded"
                    break
            if failure:
                break
        while failure is None and proc.poll() is None:
            if cancel is not None and cancel.is_set():
                failure = "falsifier cancelled"
            elif (remaining := deadline - time.monotonic()) <= 0:
                failure = "falsifier wall-clock bound expired"
            else:
                try:
                    proc.wait(timeout=min(remaining, 0.1))
                except subprocess.TimeoutExpired:
                    continue
    finally:
        selector.close()
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()
    stdout = bytes(streams[proc.stdout])
    stderr = bytes(streams[proc.stderr])
    report: dict[str, object] | None = None
    if failure is None and proc.returncode == 0:
        marker = ("\nFALSIFIER_RESULT::" + token + ":").encode()
        if stdout.count(marker) == 1:
            body, framed = stdout.split(marker, 1)
            if framed.endswith(b"\n") and b"\n" not in framed[:-1]:
                try:
                    signature, payload = framed[:-1].split(b":", 1)
                    authenticated = hmac.compare_digest(
                        signature, hmac.new(reporting_key, payload, hashlib.sha256).hexdigest().encode(),
                    )
                    parsed = json.loads(payload) if authenticated else None
                except (ValueError, RecursionError):
                    parsed = None
                if isinstance(parsed, dict):
                    report = parsed
                    stdout = body
    return proc.returncode, stdout, stderr, failure, report


CLONE_DEPTH = 50


_HOST_HELPER_PATH = os.environ.get("PATH", os.defpath)
_HOST_HELPER_VERSIONS = {}


def _trusted_helper_path(path: Path) -> bool:
    try:
        path = path.resolve(strict=True)
        temporary = Path(tempfile.gettempdir()).resolve()
        if path == temporary or temporary in path.parents:
            return False
        if any(part.startswith(REVIEW_STAGE_DIR_PREFIX) for part in path.parts):
            return False
        for entry in (path, *path.parents):
            info = entry.stat()
            if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
                return False
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


@lru_cache(maxsize=None)
def trusted_host_executable(name: str, *, require_conform=False) -> str:
    candidates = []
    for directory in (*_HOST_HELPER_PATH.split(os.pathsep), *os.defpath.split(os.pathsep)):
        if not directory or not os.path.isabs(directory):
            continue
        candidate = Path(directory) / name
        if not _trusted_helper_path(candidate):
            continue
        resolved = str(candidate.resolve() if name == "git" else candidate.parent.resolve() / candidate.name)
        version = (0, 0, 0)
        if name == "git":
            probe = subprocess.run([resolved, "--version"], capture_output=True, text=True,
                                   check=False, env=host_git_env())
            match = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", probe.stdout)
            if probe.returncode or match is None:
                continue
            version = tuple(int(part) for part in match.groups())
        candidates.append((version, resolved))
        _HOST_HELPER_VERSIONS[resolved] = version
    if not candidates:
        raise ValueError("host_helper_unavailable")
    version, executable = max(candidates) if name == "git" else candidates[0]
    if require_conform and version < (2, 38, 0):
        raise ValueError("host_git_version_unavailable")
    return executable


def host_git_env(*, offline: bool = False) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ATTR_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_TERMINAL_PROMPT="0")
    if offline:
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="file")
    return env


_HOST_GIT_DEADLINE_AT: ContextVar[float | None] = ContextVar("_HOST_GIT_DEADLINE_AT", default=None)


def host_git(repo: Path, *args: str, **kwargs):
    executable = trusted_host_executable(
        "git", require_conform=bool(args and args[0] == "merge-tree" and "--write-tree" in args),
    )
    offline = bool(kwargs.pop("offline", False))
    timeout = kwargs.pop("timeout", None)
    deadline = None if timeout is None else time.monotonic() + float(timeout)

    def _remaining_timeout() -> float | None:
        if deadline is None:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(
                cmd=[executable, "-C", str(repo), *args], timeout=timeout,
            )
        return remaining

    env = host_git_env(offline=offline)
    is_clone = bool(args and args[0] == "clone")
    env["GIT_ALLOW_PROTOCOL"] = "" if (offline and not is_clone) else "file"
    options = [
        "--no-pager",
        "--no-replace-objects",
        "-c", "core.pager=cat",
        "-c", "core.hooksPath=" + os.devnull,
        "-c", "core.fsmonitor=false",
        "-c", "core.sshCommand=false",
        "-c", "core.editor=false",
        "-c", "core.askPass=",
        "-c", "core.gitProxy=",
        "-c", "core.alternateRefsCommand=",
        "-c", "credential.helper=",
        "-c", "gpg.program=false",
        "-c", "gpg.openpgp.program=false",
        "-c", "gpg.ssh.program=false",
        "-c", "gpg.x509.program=false",
        "-c", "log.showSignature=false",
        "-c", "uploadpack.packObjectsHook=",
        "-c", "safe.bareRepository=explicit",
        "-c", "diff.external=",
        "-c", "core.attributesFile=" + os.devnull,
    ]
    if offline:
        options += ["-c", "protocol.allow=never"]
        if is_clone:
            options += ["-c", "protocol.file.allow=always"]
    if _HOST_HELPER_VERSIONS.get(executable, ()) >= (2, 40, 0):
        object_format = subprocess.run(
            [executable, *options, "-C", str(repo), "rev-parse", "--show-object-format"],
            capture_output=True, text=True, check=False, env=env,
            timeout=_remaining_timeout(),
        ).stdout.strip()
        empty_tree = (hashlib.sha256(b"tree 0\0").hexdigest() if object_format == "sha256"
                      else "4b825dc642cb6eb9a060e54bf8d69288fbee4904")
        options.insert(0, "--attr-source=" + empty_tree)
    configured = subprocess.run(
        [executable, *options, "-C", str(repo), "config", "--null", "--get-regexp",
         r"^(filter|diff|merge|remote|protocol|pager|credential|gpg)\."],
        capture_output=True, text=True, check=False, env=env,
        timeout=_remaining_timeout(),
    )
    if configured.returncode not in (0, 1):
        raise ValueError("host_git_config_unavailable")
    seen_keys: set[str] = set()
    block_transport = False
    for entry in configured.stdout.split("\0"):
        if not entry:
            continue
        key = entry.split("\n", 1)[0]
        if key in seen_keys:
            continue
        seen_keys.add(key)
        section = key.split(".", 1)[0].lower()
        leaf = key.rsplit(".", 1)[-1].lower()
        if section in {"filter", "diff", "merge"} and leaf in {
                "clean", "smudge", "process", "textconv", "command", "driver"}:
            options += ["-c", key + "="]
        elif section == "remote" and leaf in {"uploadpack", "receivepack", "proxy"}:
            # Git treats remote.<name>.uploadpack as first-wins, so `-c` cannot override
            # a repo-local value; disable lazy fetches and non-clone transport instead.
            block_transport = True
            options += ["-c", key + "=false"]
        elif section == "protocol" and leaf == "allow":
            if key.lower() == "protocol.file.allow" and (is_clone or not offline):
                continue
            options += ["-c", key + "=never"]
        elif section == "pager":
            options += ["-c", key + "=false"]
        elif section == "credential" and leaf == "helper":
            options += ["-c", key + "="]
        elif section == "gpg" and leaf == "program":
            options += ["-c", key + "=false"]
    if block_transport:
        env["GIT_NO_LAZY_FETCH"] = "1"
        if not is_clone:
            env["GIT_ALLOW_PROTOCOL"] = ""
            options += ["-c", "protocol.allow=never", "-c", "protocol.file.allow=never"]
    command = list(args)
    if command and command[0] in {"diff", "log", "show"}:
        extra = ["--no-textconv", "--no-ext-diff"]
        if command[0] in {"log", "show"}:
            extra.append("--no-show-signature")
        command[1:1] = extra
    kwargs["env"] = env
    final_timeout = _remaining_timeout()
    if final_timeout is not None:
        kwargs["timeout"] = final_timeout
    # Offline review diffs must retain internal CRLF for FAB's committed-byte comparison.
    # subprocess text mode would silently translate those line endings.
    diff_text = offline and command[:1] == ["diff"] and kwargs.get("capture_output") and kwargs.get("text")
    if diff_text:
        kwargs["text"] = False
    result = subprocess.run([executable, *options, "-C", str(repo), *command], **kwargs)
    if diff_text:
        result.stdout = result.stdout.decode("utf-8")
        result.stderr = result.stderr.decode("utf-8")
    return result


def _stage_host_git(repo: Path, *args: str, timeout: float | None = None, **kwargs):
    deadline = _HOST_GIT_DEADLINE_AT.get()
    if deadline is not None:
        remaining = max(0, deadline - time.monotonic())
        timeout = remaining if timeout is None else min(timeout, remaining)
    return host_git(repo, *args, timeout=timeout, **kwargs)


def _git(repo: Path, *args: str, check: bool = True, timeout: float | None = 30.0) -> str:
    return _stage_host_git(
        repo, *args, capture_output=True, text=True, check=check, timeout=timeout, offline=True,
    ).stdout


def trusted_review_control(repo: Path, relative: str) -> bytes | None:
    """Read control data from the main commit, without opening candidate files."""
    base = None
    for reference in ("refs/remotes/origin/main", "refs/heads/main", "refs/heads/master"):
        result = host_git(repo, "rev-parse", "--verify", reference + "^{commit}",
                          capture_output=True, text=True, timeout=3, offline=True)
        if result.returncode == 0:
            base = result.stdout.strip()
            break
    if base is None or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base) is None:
        raise ValueError("review_base_unavailable")
    # ``--full-tree``: ``relative`` starts at the repository root, also when ``repo`` is a folder in it.
    entry = host_git(repo, "ls-tree", "--full-tree", "-z", base, "--", relative,
                     capture_output=True, check=True, timeout=3, offline=True).stdout
    if not entry:
        return None
    metadata, name = entry.rstrip(b"\0").split(b"\t", 1)
    mode, kind, identity = metadata.split()
    if name != relative.encode() or mode not in {b"100644", b"100755"} or kind != b"blob":
        raise ValueError("review_control_invalid")
    return host_git(repo, "cat-file", "blob", identity.decode("ascii"),
                    capture_output=True, check=True, timeout=3, offline=True).stdout


def staged_source_commit(staged: Path) -> str | None:
    """The commit this sandbox was staged from, or ``None`` if it is not a clone."""
    marker = Path(staged) / ".git" / "phase-loop-source-commit"
    if marker.is_file():
        return marker.read_text(encoding="utf-8").strip() or None
    return None


def is_stale(staged: Path, source: Path) -> bool:
    """Has the source moved since this sandbox was staged?

    Resuming a sandbox against code that has changed underneath it is not a cosmetic
    problem: the panelist reports on lines that no longer exist, with citations, and
    nothing in its output signals that it is out of date.
    """
    recorded = staged_source_commit(staged)
    if recorded is None:
        return False
    try:
        current = _git(Path(source), "rev-parse", "HEAD").strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(current) and current != recorded


def stage_review_tree(repo: Path, parent: Path | None = None) -> Path:
    """Materialize a writable, independent shallow clone of ``repo`` for a review seat.

    A clone rather than a copy, so a panelist can run ``git log``/``blame``/``diff`` --
    the cheapest way to answer "when did this change and why". Depth is bounded
    (:data:`CLONE_DEPTH`) because full history costs ~8x more for history a review will
    not read.

    Independent by construction: cloned from a ``file://`` URL, which forces a real object
    copy. A plain path clone would hardlink into the source object store, and ``--shared``
    or a linked worktree would leave the sandbox resolving objects through the LIVE gitdir
    -- at which point it is not a copy at all.

    The clone lands at the source's HEAD, so the working tree is then overlaid: a reviewer
    is shown the working tree, and a sandbox that silently showed the last commit instead
    would have the panelist review code nobody proposed.

    Writable on purpose. ``pytest`` writes caches before it does anything, so a read-only
    tree cannot host the test run this sandbox exists for.
    """
    root = Path(repo).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"review root is not a directory: {repo}")

    if parent is None:
        # The sandbox staging root: never a RAM-backed temp dir while a disk one is
        # usable (agent-harness#1147).
        from .sandbox_policy import staging_root

        parent = staging_root()
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=REVIEW_STAGE_DIR_PREFIX, dir=str(parent)))

    try:
        _refuse_escaping_symlinks(root, root)
        resolved_head = _stage_host_git(
            root, "rev-parse", "--verify", "HEAD",
            capture_output=True, text=True, check=False, offline=True,
        )
        head = resolved_head.stdout.strip() if resolved_head.returncode == 0 else ""
        if not head:
            # Not a git checkout (or no commits yet): fall back to a contained copy so a
            # non-git tree is still reviewable, just without history.
            _copy_selected(root, staged)
            return staged

        promisor = _stage_host_git(
            root, "config", "--get-regexp", r"^(remote\..*\.promisor|extensions\.partialclone)$",
            capture_output=True, text=True, check=False, offline=True,
        )
        depth = 1 if promisor.stdout.strip() else CLONE_DEPTH
        try:
            _stage_host_git(
                root, "clone", "--quiet", "--no-checkout", "--depth", str(depth),
                "--single-branch", f"file://{root}", str(staged),
                capture_output=True, text=True, check=True, offline=True,
            )
        except subprocess.CalledProcessError:
            if promisor.stdout.strip():
                raise RuntimeError("sandbox_source_partial_clone") from None
            raise
        # The staged checkout is independent and has no remotes or promisor source.
        remotes = _git(staged, "remote").splitlines()
        for remote in remotes:
            _git(staged, "remote", "remove", remote)
        _git(staged, "config", "--unset-all", "extensions.partialClone", check=False)
        _git(staged, "read-tree", head)
        _git(staged, "checkout-index", "-a")
        _git(staged, "update-ref", "--no-deref", "HEAD", head)
        _overlay_working_tree(root, staged)
        shutil.rmtree(staged / ".git" / "logs", ignore_errors=True)
        # Inside `.git` on purpose: the marker describes the clone, and anything in the
        # tree itself would be hashed into the manifest and break source/stage equality.
        (staged / ".git" / "phase-loop-source-commit").write_text(head + "\n", encoding="utf-8")
    except Exception:
        remove_review_stage(staged)
        raise
    return staged


def _copy_selected(root: Path, staged: Path) -> None:
    """Copy the selected paths verbatim (the no-git fallback)."""
    for rel in _selected_paths(root):
        source = root / rel
        destination = staged / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            if destination.is_symlink() or destination.exists():
                destination.unlink()
            os.symlink(os.readlink(source), destination)
        else:
            # Same class as `_overlay_working_tree`: never follow a destination link.
            if destination.is_symlink():
                destination.unlink()
            shutil.copy2(source, destination)


def _overlay_working_tree(root: Path, staged: Path) -> None:
    """Make the clone match the source's WORKING TREE, not just its last commit.

    Three kinds of divergence, all of which a reviewer is shown and a bare clone would
    hide: modified tracked files, tracked files deleted but not yet committed, and
    untracked-but-not-ignored additions.
    """
    selected = set(_selected_paths(root))

    # `-z`, like the source side. Plain `ls-files` QUOTES any name containing a tab or a
    # newline (`"docs\there"`), so the clone set and the source set spelled the same path
    # differently -- stale removal looked for the quoted form, missed the real entry, and
    # left a committed symlink standing for the overlay to write through. Board round 8,
    # codex; reproduced with a tabbed directory name (agent-harness#890).
    tracked_in_clone = {
        rel for rel in _git(staged, "ls-files", "-z", check=False).split("\0") if rel
    }
    for rel in tracked_in_clone - selected:
        stale_path = staged / rel
        if stale_path.is_file() or stale_path.is_symlink():
            stale_path.unlink()

    # A committed DIRECTORY replaced by a regular file in the working tree. Stale removal
    # above unlinks files and leaves their directories, so `slot/` survived and
    # `copy2(source, staged/"slot")` wrote `slot/slot` -- the staged tree diverged from
    # the source and the leg refused its own faithful copy (board round 11, codex;
    # reproduced). Clear a destination whose TYPE no longer matches the source.
    for rel in selected:
        source, destination = root / rel, staged / rel
        if destination.is_dir() and not destination.is_symlink() and not source.is_dir():
            shutil.rmtree(destination)

    stage_root = staged.resolve()
    for rel in selected:
        source = root / rel
        destination = staged / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        # CONTAINMENT, checked on the RESOLVED parent. Unlinking a symlink at the LEAF is
        # not enough: the escape can sit at any ANCESTOR. A committed directory symlink
        # pointing outside is recreated by the clone, `mkdir(exist_ok=True)` happily
        # accepts it, the leaf check sees an ordinary name, and `copy2` writes through it
        # to wherever the ancestor points. Resolving the parent catches every spelling and
        # every depth at once, instead of another special case per shape.
        resolved_parent = destination.parent.resolve()
        if resolved_parent != stage_root and stage_root not in resolved_parent.parents:
            raise ValueError(
                f"refusing to stage {rel!r}: its destination resolves outside the "
                f"sandbox ({resolved_parent}). A committed symlink is pointing out of "
                "the tree."
            )
        if source.is_symlink():
            if destination.is_symlink() or destination.exists():
                destination.unlink()
            os.symlink(os.readlink(source), destination)
        elif source.is_file():
            # NEVER write THROUGH a destination symlink. The clone recreates whatever the
            # COMMIT held, so a committed symlink pointing outside the repo can still be
            # sitting at `destination` when the working tree has since replaced it with a
            # regular file. `_refuse_escaping_symlinks` inspects the SOURCE, where the
            # symlink no longer exists, so it accepts -- and `shutil.copy2` then follows
            # the destination link and overwrites the victim with the parent's
            # permissions. Demonstrated on agent-harness#890 board round 5: staging wrote
            # outside the clone, before any reviewer acted.
            #
            # `is_symlink()` MUST be tested before `is_file()`, which follows links: the
            # content short-circuit below would otherwise compare the VICTIM's bytes.
            if destination.is_symlink():
                destination.unlink()
            elif destination.is_file() and destination.read_bytes() == source.read_bytes():
                # Bytes match, so the CONTENT copy is unnecessary -- but `copy2` also
                # carries the MODE, and skipping it dropped an executable bit the working
                # tree had and the commit did not. Board round 9, codex; reproduced:
                #
                #     source mode 0o755 executable      staged mode 0o664 NOT executable
                #     ./check.sh -> PermissionError
                #
                # A reviewer could not run a script its author can, in a sandbox whose
                # whole purpose is "form a hypothesis and RUN it". Copy the mode anyway.
                shutil.copymode(source, destination)
                continue
            shutil.copy2(source, destination)


def remove_review_stage(staged: Path) -> None:
    """Remove a stage created by :func:`stage_review_tree`.

    Walk iteratively through directory descriptors so a seat-created deep tree
    cannot exceed Python's recursion limit or escape through a symlink.

    Never raises: cleanup runs on failure paths, where losing the original error to
    a cleanup error would be worse. Callers that need proof of removal must check
    the path after this best-effort operation.
    """
    staged = Path(staged)
    try:
        mode = staged.lstat().st_mode
    except OSError:
        return
    if not stat.S_ISDIR(mode):
        try:
            staged.unlink()
        except OSError:
            pass
        return

    if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
            and os.open in os.supports_dir_fd):
        for path in sorted(staged.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if not path.is_symlink():
                try:
                    path.chmod(0o700)
                except OSError:
                    pass
        try:
            staged.chmod(0o700)
        except OSError:
            pass
        shutil.rmtree(staged, ignore_errors=True)
        return

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    anchor: int | None = None
    current: int | None = None

    def identity(fd: int) -> tuple[int, int]:
        details = os.fstat(fd)
        return details.st_dev, details.st_ino

    try:
        # The isolated child has exited before cleanup, so it cannot swap the root.
        staged.chmod(0o700)
        anchor = os.open(staged, flags)
        os.fchmod(anchor, 0o700)
        current = os.dup(anchor)
        stack: list[tuple[str | None, tuple[int, int], list[str]]] = [
            (None, identity(current), os.listdir(current)),
        ]
        while stack:
            name_in_parent, directory_identity, names = stack[-1]
            if names:
                name = names.pop()
                try:
                    child_mode = os.stat(name, dir_fd=current, follow_symlinks=False).st_mode
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(child_mode):
                    try:
                        child = os.open(name, flags, dir_fd=current)
                    except PermissionError:
                        os.chmod(name, 0o700, dir_fd=current)
                        child = os.open(name, flags, dir_fd=current)
                    os.fchmod(child, 0o700)
                    os.close(current)
                    current = child
                    stack.append((name, identity(current), os.listdir(current)))
                else:
                    os.unlink(name, dir_fd=current)
                continue
            if len(stack) == 1:
                os.close(current)
                current = None
                stack.pop()
                break
            parent = os.open("..", flags, dir_fd=current)
            try:
                if identity(parent) != stack[-2][1]:
                    raise OSError("stage parent changed during cleanup")
                child_identity = os.stat(name_in_parent, dir_fd=parent, follow_symlinks=False)
                if (child_identity.st_dev, child_identity.st_ino) != directory_identity:
                    raise OSError("stage child changed during cleanup")
            except OSError:
                os.close(parent)
                raise
            os.close(current)
            current = parent
            stack.pop()
            os.rmdir(name_in_parent, dir_fd=current)
        os.close(anchor)
        anchor = None
        staged.rmdir()
    except (OSError, MemoryError):
        pass
    finally:
        if current is not None:
            os.close(current)
        if anchor is not None:
            os.close(anchor)
