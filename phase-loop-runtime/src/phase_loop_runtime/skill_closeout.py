"""Write a workflow skill's closeout files (``phase-loop skill-closeout``).

The running session writes the prose: a reflection and a handoff body. This module does
the mechanical part, so no extra agent is needed for it. It resolves the paths, stamps the
handoff frontmatter, checks the inputs and writes three files:

- ``<reflection-root>/<repo_hash>/<branch_slug>/<run_id>.md``
- ``<handoff-root>/<skill>/<run_id>.md``
- ``<handoff-root>/<skill>/latest.md`` (the same bytes as the run's handoff)

It never edits, summarizes or judges the prose, and it starts no agent or provider.

Everything is validated before anything is written. The files live under two roots, so one
atomic commit is impossible. Instead each file is staged beside its target, the two run
files are published first and ``latest.md`` is replaced last. A failure removes what this
run created and leaves the previous ``latest.md`` alone. A killed process can leave run
files behind, never a changed ``latest.md``; retry with a new run ID.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from . import reflection_corpus
from .discovery import RepoIdentity, repo_identity
from .handoff_path import resolve_handoff_path
from .review_stage import host_git_env
from .skill_paths import current_harness, resolve_reflection_root, resolve_skill_bundle_root

SCHEMA = "phase-loop-skill-closeout.v1"

# These skills hand over an improvement plan, which lives under the skill root by default.
# Every other skill's artifacts must be inside the repository.
EXTERNAL_ARTIFACT_SKILLS = frozenset({"skill-improvement-planner", "skill-editor"})

# (parsed section, heading to name in a refusal)
_REQUIRED_SECTIONS = (
    ("run_context", "## Run context"),
    ("worked", "## What worked"),
    ("didnt", "## What didn't"),
    ("improvements", "## Improvements to SKILL.md"),
)
_SKILL_RE = re.compile(r"[a-z]+(?:-[a-z0-9]+)+")
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_RESERVED_RUN_IDS = frozenset({"latest", "archive"})


class CloseoutRefused(ValueError):
    """The inputs or targets are not acceptable. Nothing was written."""


class CloseoutWriteFailed(RuntimeError):
    """A write failed. This run's files were rolled back and ``latest.md`` was kept."""


@dataclass(frozen=True)
class CloseoutResult:
    reflection: Path
    handoff: Path
    latest: Path


def consumer_validation_preamble(skill: str) -> str:
    """The checks a plan-detailed handoff puts directly after its frontmatter."""
    return (
        "<!--\n"
        "  Consumer validation — before acting on this handoff:\n"
        f"  1. Verify `from:` is `{skill}`.\n"
        "  2. Verify `timestamp:` is within the last 7 days.\n"
        "  3. Verify every `artifact:` and `additional_artifacts:` path resolves\n"
        "     under your current `$(git rev-parse --show-toplevel)`. If any path\n"
        "     points to a different repo, stop and surface it to the user — the\n"
        "     handoff was written against a different workspace.\n"
        "-->\n"
    )


def write_closeout(
    *,
    harness: str,
    skill: str,
    repo: str | Path,
    run_id: str,
    artifacts: Sequence[str | Path],
    reflection_body: str,
    handoff_body: str,
    now: datetime | None = None,
) -> CloseoutResult:
    """Validate the inputs, then write the reflection, the handoff and ``latest.md``.

    Raises ``CloseoutRefused`` before any write, or ``CloseoutWriteFailed`` after a rollback.
    """
    try:
        harness = current_harness(harness)
    except ValueError:
        raise CloseoutRefused("unsupported harness") from None
    if not _SKILL_RE.fullmatch(skill) or not skill.startswith(f"{harness}-"):
        raise CloseoutRefused("the skill name must be a plain name with the harness prefix")
    if not _RUN_ID_RE.fullmatch(run_id) or run_id.lower() in _RESERVED_RUN_IDS:
        raise CloseoutRefused("the run ID must be a plain file name and not a reserved word")
    try:
        repository = Path(repo).expanduser()
        bundle = resolve_skill_bundle_root(harness)
    except RuntimeError:
        raise CloseoutRefused("a home directory could not be resolved") from None
    if not repository.is_dir():
        raise CloseoutRefused("the repository directory does not exist")

    selected = repository.resolve()
    checkout = next((p for p in (selected, *selected.parents) if os.path.lexists(p / ".git")), None)
    try:
        identity = repo_identity(selected, git_env=host_git_env(offline=True), strict=checkout is not None)
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise CloseoutRefused("the repository identity could not be verified") from None
    if checkout is not None and (identity.root != checkout or not identity.branch):
        raise CloseoutRefused("the repository identity could not be verified")
    bare_skill = skill.removeprefix(f"{harness}-")
    artifact_paths = _validated_artifacts(
        artifacts, identity.root, allow_external=bare_skill in EXTERNAL_ARTIFACT_SKILLS
    )
    reflection = _validated_reflection(reflection_body, skill)
    handoff = _render_handoff(
        skill=skill,
        identity=identity,
        run_id=run_id,
        artifacts=artifact_paths,
        body=_validated_handoff_body(handoff_body),
        preamble=consumer_validation_preamble(skill) if bare_skill == "plan-detailed" else "",
        now=now or datetime.now(timezone.utc),
    )

    reflection_root = resolve_reflection_root(skill, harness)
    latest = resolve_handoff_path(identity.root, skill)
    result = CloseoutResult(
        reflection=reflection_root / identity.repo_hash / identity.branch_slug / f"{run_id}.md",
        handoff=latest.with_name(f"{run_id}.md"),
        latest=latest,
    )
    # A harness may install its skill root as a symlink, so only paths below it are checked.
    _check_target(result.reflection, bundle, must_be_new=True)
    _check_target(result.handoff, identity.root, must_be_new=True)
    _check_target(result.latest, identity.root, must_be_new=False)
    _publish(result, reflection=reflection.encode("utf-8"), handoff=handoff.encode("utf-8"))
    return result


def _validated_artifacts(
    artifacts: Sequence[str | Path], root: Path, *, allow_external: bool
) -> tuple[Path, ...]:
    if not artifacts:
        raise CloseoutRefused("at least one artifact is required")
    resolved: list[Path] = []
    for artifact in artifacts:
        try:
            path = Path(artifact).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            raise CloseoutRefused("an artifact does not exist") from None
        if not path.is_file():
            raise CloseoutRefused("an artifact is not a regular file")
        if not allow_external and not path.is_relative_to(root):
            raise CloseoutRefused("an artifact is outside the repository")
        if path not in resolved:
            resolved.append(path)
    return tuple(resolved)


def _validated_reflection(body: str, skill: str) -> str:
    text = _normalized(body, "reflection")
    if len(text.encode("utf-8")) > reflection_corpus.MAX_REFLECTION_BYTES:
        raise CloseoutRefused("the reflection is larger than the collector reads")
    sections = reflection_corpus.parse_sections(text)
    for key, heading in _REQUIRED_SECTIONS:
        if not sections.get(key, "").strip():
            raise CloseoutRefused(f"the reflection has no `{heading}` content")
    run_context = sections["run_context"]
    if not reflection_corpus.extract_skills_read(run_context):
        raise CloseoutRefused("the reflection has no `Skills read this run:` value")
    if not re.search(rf"(?m)^- Skill: `?{re.escape(skill)}`?\s*$", run_context):
        raise CloseoutRefused("the reflection's `- Skill:` line does not name this skill")
    return text


def _validated_handoff_body(body: str) -> str:
    text = _normalized(body, "handoff")
    if text.startswith(("---", "<!--")):
        raise CloseoutRefused("the handoff body must start with its heading; frontmatter is added for you")
    return text


def _normalized(body: str, label: str) -> str:
    text = body.replace("\r\n", "\n").strip("\n") + "\n"
    if not text.strip():
        raise CloseoutRefused(f"the {label} body is empty")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise CloseoutRefused(f"the {label} body is not valid UTF-8 text") from None
    return text


def _render_handoff(
    *,
    skill: str,
    identity: RepoIdentity,
    run_id: str,
    artifacts: tuple[Path, ...],
    body: str,
    preamble: str,
    now: datetime,
) -> str:
    timestamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Consumers parse frontmatter only at byte zero, so it always comes first.
    lines = [
        "---",
        f"from: {skill}",
        f"timestamp: {_scalar(timestamp)}",
        f"repo: {_scalar(identity.repo_hash)}",
        f"repo_root: {_scalar(str(identity.root))}",
        f"branch: {_scalar(identity.branch or identity.branch_slug)}",
        f"branch_slug: {_scalar(identity.branch_slug)}",
        f"commit: {_scalar(identity.commit)}",
        f"run_id: {_scalar(run_id)}",
        f"artifact: {_scalar(str(artifacts[0]))}",
    ]
    if artifacts[1:]:
        lines.append("additional_artifacts: [" + ", ".join(_scalar(str(p)) for p in artifacts[1:]) + "]")
    return "\n".join(lines) + "\n---\n" + preamble + "\n" + body


def _scalar(value: str) -> str:
    """Quote one value so the YAML and the line-based frontmatter readers agree on it."""
    if value and value.isprintable() and value == value.strip() and value.strip("'\"") == value:
        if "'" not in value:
            return f"'{value}'"
        if '"' not in value and "\\" not in value:
            return f'"{value}"'
    raise CloseoutRefused("a repository, branch or artifact value cannot be written as frontmatter")


def _check_target(target: Path, trusted_root: Path, *, must_be_new: bool) -> None:
    if trusted_root not in target.parents:
        raise CloseoutRefused("a closeout target is outside its root")
    parent = target.parent
    while parent != trusted_root:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise CloseoutRefused("a closeout directory is a symlink or not a directory")
        parent = parent.parent
    if target.is_symlink():
        raise CloseoutRefused("a closeout target is a symlink")
    if not target.exists():
        return
    if must_be_new:
        raise CloseoutRefused("this run ID already has a closeout file; use a new run ID")
    if not target.is_file():
        raise CloseoutRefused("the latest handoff is not a regular file")


def _publish(result: CloseoutResult, *, reflection: bytes, handoff: bytes) -> None:
    created_dirs: list[Path] = []
    staged: list[Path] = []
    published: list[Path] = []
    try:
        for target in (result.reflection, result.handoff):
            _make_parents(target.parent, created_dirs)
        reflection_tmp = _stage(result.reflection, reflection, staged)
        handoff_tmp = _stage(result.handoff, handoff, staged)
        latest_tmp = _stage(result.latest, handoff, staged)
        for tmp, target in ((reflection_tmp, result.reflection), (handoff_tmp, result.handoff)):
            # Reserve the name exclusively first: a plain rename would replace another run's file.
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            published.append(target)
            os.replace(tmp, target)
        # Last, so every earlier failure leaves the previous pointer in place.
        os.replace(latest_tmp, result.latest)
    except BaseException as exc:
        clean = _roll_back([*staged, *published], created_dirs)
        if not isinstance(exc, OSError):
            raise
        message = "the closeout write failed; the previous latest handoff is unchanged"
        if not clean:
            message += ", but some files from this run could not be removed"
        raise CloseoutWriteFailed(message) from exc


def _make_parents(directory: Path, created: list[Path]) -> None:
    missing: list[Path] = []
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    for path in reversed(missing):
        try:
            path.mkdir()
        except FileExistsError:
            continue  # another run created it
        created.append(path)


def _stage(target: Path, content: bytes, staged: list[Path]) -> Path:
    descriptor, name = tempfile.mkstemp(prefix=".closeout-", suffix=".tmp", dir=target.parent)
    path = Path(name)
    staged.append(path)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    return path


def _roll_back(files: Sequence[Path], created_dirs: Sequence[Path]) -> bool:
    clean = True
    for path in files:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            clean = False
    for directory in reversed(created_dirs):
        try:
            directory.rmdir()
        except OSError:
            pass  # another run is using it
    return clean


def _read_body(path: str, label: str) -> str:
    try:
        source = Path(path).expanduser()
        if not source.is_file():
            raise CloseoutRefused(f"the {label} body file does not exist")
        return source.read_bytes().decode("utf-8-sig")
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, CloseoutRefused):
            raise
        raise CloseoutRefused(f"the {label} body file is not readable UTF-8 text") from None


def cli_main(
    *,
    harness: str,
    skill: str,
    repo: str | None,
    run_id: str,
    artifacts: Sequence[str],
    reflection_body: str,
    handoff_body: str,
    as_json: bool = False,
) -> int:
    """CLI entrypoint. Exit 0 written, 2 refused before any write, 1 failed and rolled back.

    Messages are fixed text and never repeat input values or paths.
    """
    try:
        result = write_closeout(
            harness=harness,
            skill=skill,
            repo=repo or ".",
            run_id=run_id,
            artifacts=artifacts,
            reflection_body=_read_body(reflection_body, "reflection"),
            handoff_body=_read_body(handoff_body, "handoff"),
        )
    except CloseoutRefused as exc:
        print(f"skill-closeout refused: {exc}. Nothing was written.", file=sys.stderr)
        return 2
    except (CloseoutWriteFailed, OSError) as exc:
        reason = exc if isinstance(exc, CloseoutWriteFailed) else "a closeout path could not be read"
        print(f"skill-closeout failed: {reason}.", file=sys.stderr)
        return 1
    paths = {"reflection": str(result.reflection), "handoff": str(result.handoff), "latest": str(result.latest)}
    if as_json:
        print(json.dumps({"schema": SCHEMA, **paths}))
    else:
        for label, path in paths.items():
            print(f"{label}: {path}")
    return 0
