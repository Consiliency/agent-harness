from __future__ import annotations

from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, NamedTuple, Sequence

if TYPE_CHECKING:
    from .discovery import PlanOwnership
    from .models import PhaseSourceBundle


def expand_dir_dirty_paths(repo: Path, paths: Sequence[str] | tuple[str, ...] | list[str]) -> list[str]:
    """Replace any dirty-path entry naming a directory with its member files.

    An executor may self-report a *collapsed* bare directory (``pkg/newmod/``)
    instead of the untracked files inside it. File-level owned globs
    (``pkg/newmod/*.py``) never match a bare-directory string, so the collapsed
    entry routes to the unowned remainder and trips a spurious
    ``closeout_scope_violation`` (agent-harness#218). Normalizing to file
    granularity here — via the same ``git status --porcelain
    --untracked-files=all`` that already produces file-level output for the
    runtime's own dirty collection (:func:`snapshot_git_dirty_paths`) — lets
    ownership matching see the members.

    A directory entry (ends ``/`` or resolves to a directory in ``repo``) is
    expanded to its tracked-and-untracked members; a file entry passes through
    unchanged. A directory git reports no members for (absent on disk / empty)
    passes through unchanged rather than being silently dropped, so an entry can
    never disappear. Order is preserved and duplicates are collapsed.
    """
    expanded: list[str] = []

    def _append(value: str) -> None:
        if value and value not in expanded:
            expanded.append(value)

    for raw in paths:
        path = str(raw)
        is_dir = path.endswith("/") or (repo / path).is_dir()
        if not is_dir:
            _append(path)
            continue
        members = _dir_member_paths(repo, path)
        if members:
            for member in members:
                _append(member)
        else:
            _append(path)
    return expanded


def _dir_member_paths(repo: Path, dir_path: str) -> list[str]:
    spec = dir_path.rstrip("/")
    if not spec:
        return []
    try:
        return both_sides(read_git_status(repo, spec))
    except (OSError, subprocess.SubprocessError):
        return []


class GitStatusEntry(NamedTuple):
    """One line of ``git status``: ``xy`` is its status, ``path`` the file's name now. ``origin``
    is the other name of a staged rename or copy, else ``None``."""

    xy: str
    path: str
    origin: str | None


def read_git_status(repo: Path, *names: str) -> list[GitStatusEntry]:
    """Every dirty or untracked file under ``names``, or in the repository. Raises if Git fails.

    A reader of ``git status`` without ``-z`` gets names that Git quoted and escaped, and cannot
    tell a rename from a name that contains `` -> ``. A caller chooses the names it wants with
    :func:`both_sides` or, for the new names only, ``entry.path``."""
    # Without ``--find-renames`` a person's Git settings can turn the pairs off.
    command = ["git", "-C", str(repo), "--literal-pathspecs", "status", "--porcelain=v1", "-z",
               "--untracked-files=all", "--find-renames"]
    if names:
        command += ["--", *names]
    output = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    records = iter(output.split(b"\0"))
    entries = []
    for record in records:
        if len(record) < 4:
            continue
        xy = record[:2].decode("ascii")
        origin = _status_name(next(records, b"")) if "R" in xy or "C" in xy else None
        entries.append(GitStatusEntry(xy, _status_name(record[3:]), origin))
    return entries


def both_sides(entries: Sequence[GitStatusEntry]) -> list[str]:
    """The names whose content differs from HEAD: also the old name of a rename, which is deleted,
    but not the file that a copy was made from."""
    names = []
    for entry in entries:
        names.append(entry.path)
        if entry.origin is not None and "R" in entry.xy:
            names.append(entry.origin)
    return list(dict.fromkeys(names))


def _status_name(raw: bytes) -> str:
    # A name that is not valid text would fail when an event or a report is written. It keeps the
    # escaped spelling, as in Git's own output, so its phase stops and names it.
    try:
        name = os.fsdecode(raw)
        name.encode("utf-8")
    except UnicodeError:
        return escaped_path_name(raw)
    return name


_NAMED_ESCAPES = {7: "\\a", 8: "\\b", 9: "\\t", 10: "\\n", 11: "\\v", 12: "\\f", 13: "\\r", 34: '\\"', 92: "\\\\"}


def escaped_path_name(name: str | bytes) -> str:
    """``name`` with the escapes that Git uses in a quoted name, without the quotes."""
    raw = name if isinstance(name, bytes) else os.fsencode(name)
    return "".join(_NAMED_ESCAPES.get(byte) or (chr(byte) if 32 <= byte < 127 else f"\\{byte:03o}") for byte in raw)


def live_path_names(paths: Iterable[str]) -> dict[str, str]:
    """The real name of each of ``paths``, by every spelling that a recorded event can hold.

    Before agent-harness#2834 an event held the escaped spelling of a name with a quote, a control
    character or a letter outside ASCII. A child that copies Git's output keeps the quotes too."""
    paths = tuple(paths)
    names = {f'"{escaped_path_name(path)}"': path for path in paths}
    names |= {escaped.strip('"'): path for escaped, path in names.items()}
    return names | {path: path for path in paths}


def shown_paths(paths: Iterable[object]) -> str:
    """``paths`` as one line of text for a person. A name with a line break or another character
    that does not print is shown escaped and in quotes."""
    return ", ".join(
        text if text.isprintable() else f'"{escaped_path_name(text)}"' for text in map(str, paths)
    )


def snapshot_git_dirty_paths(repo: Path) -> tuple[str, ...]:
    """The dirty files by the name they have now; not the old name of a rename."""
    try:
        entries = read_git_status(repo)
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(dict.fromkeys(entry.path for entry in entries))


@dataclass(frozen=True)
class PipelineWriteBoundaryDiagnostic:
    kind: str
    message: str
    path: str
    blocker_class: str = "contract_bug"
    human_required: bool = False

    def to_json(self) -> dict[str, object]:
        return {key: value for key, value in asdict(self).items() if value not in (None, "")}


def pipeline_authorized_write_patterns(bundle: "PhaseSourceBundle") -> tuple[str, ...]:
    policy = bundle.delegated_write_policy if isinstance(bundle.delegated_write_policy, dict) else {}
    patterns: list[str] = []
    for value in policy.get("owned_files") or ():
        if isinstance(value, str) and value.strip():
            patterns.append(value.strip())
    if bundle.artifact_target_root:
        root = bundle.artifact_target_root.strip().rstrip("/")
        if root:
            patterns.append(root)
            patterns.append(f"{root}/**")
    return tuple(dict.fromkeys(patterns))


def pipeline_write_boundary_diagnostic(
    repo: Path,
    dirty_paths: tuple[str, ...] | list[str],
    *,
    plan_ownership: "PlanOwnership",
    bundle: "PhaseSourceBundle | None",
) -> PipelineWriteBoundaryDiagnostic | None:
    if bundle is None:
        return None
    protected_paths = {source.path for source in bundle.protected_sources}
    authorized = pipeline_authorized_write_patterns(bundle)
    for path in dirty_paths:
        rel_path = _repo_relative_path(repo, path)
        if rel_path in protected_paths:
            if not (plan_ownership.matches(rel_path) and _matches_any(rel_path, authorized)):
                return PipelineWriteBoundaryDiagnostic(
                    kind="protected_pipeline_source_write",
                    message="Protected Pipeline source write is not authorized by both the phase plan and source bundle",
                    path=rel_path,
                )
            continue
        if _is_pipeline_owned(rel_path, bundle):
            if not (plan_ownership.matches(rel_path) and _matches_any(rel_path, authorized)):
                return PipelineWriteBoundaryDiagnostic(
                    kind="unauthorized_pipeline_write",
                    message="Pipeline-owned write is outside the combined phase-plan and source-bundle boundary",
                    path=rel_path,
                )
    return None


def _repo_relative_path(repo: Path, path: str) -> str:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(repo.resolve()).as_posix()
        except ValueError:
            return candidate.as_posix()
    return candidate.as_posix()


def _is_pipeline_owned(path: str, bundle: "PhaseSourceBundle") -> bool:
    if path.startswith(".pipeline/") or path == ".pipeline":
        return True
    if path == "pipeline.definition.json":
        return True
    if path in {source.path for source in bundle.protected_sources}:
        return True
    portal_contracts = {
        source.path for source in bundle.protected_sources if source.category == "portal_contracts"
    }
    return path in portal_contracts


def _matches_any(path: str, patterns: tuple[str, ...]) -> bool:
    return any(path == pattern or fnmatchcase(path, pattern) or _globstar_match(path, pattern) for pattern in patterns)


def _globstar_match(path: str, pattern: str) -> bool:
    if not pattern.endswith("/**"):
        return False
    return path.startswith(pattern[:-3].rstrip("/") + "/")
