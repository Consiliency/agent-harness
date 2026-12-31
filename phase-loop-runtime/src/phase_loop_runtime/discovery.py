from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Sequence

try:  # Optional in stripped adapter runtimes; normal installs and tests provide it.
    import yaml
except Exception:  # pragma: no cover
    yaml = None

from .events import read_events
from .models import (
    BLOCKER_CLASSES,
    DispatchHints,
    ExecutionPolicyDocument,
    ExecutionPolicyParseError,
    ExecutionPolicyRule,
    LaneIRDiagnostic,
    PHASE_SOURCE_BUNDLE_SCHEMA,
    PHASE_STATUSES,
    PhaseSourceBundle,
    PhaseTeamEligibility,
    PipelineMetadataDiagnostic,
    PipelinePlanMetadata,
    PipelineProtectedSource,
    PIPELINE_PROTECTED_SOURCE_ROLES,
    PRODUCT_LOOP_ACTIONS,
    require_literal,
)
from .pipeline_adapter.flag import reconcile_git_reality_enabled
from .provenance import phase_sha256, roadmap_sha256
from .roadmap_authority import active_authorized_roadmap, assert_roadmap_authorized
from .runtime_paths import phase_loop_state_read_file
from . import roadmap_lint


PHASE_RE = re.compile(
    r"^###\s+Phase\s+\d+(?:\.\d+)?[A-Z]?\s+.*?\(([A-Z][A-Z0-9._-]*)(?:\s*,[^)]*)?\)[ \t]*(?:\S[^\n]*)?$",
    re.MULTILINE,
)
PLAN_RE = re.compile(r"phase-plan-(v[\w.-]+?)-([A-Z][A-Za-z0-9._-]*?)\.md$")
LANE_SECTION_RE = re.compile(
    r"^###\s+(?:SL-\d+[A-Z]?|[A-Z][A-Z0-9]*-\d+[A-Z]?|Lane\s+\d+|Swim\s*lane\s+\d+)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
OWNED_FILES_RE = re.compile(r"^\s*(?:-\s+)?\*\*Owned files\*\*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
DISPATCH_SECTION_RE = re.compile(
    r"^#{2,3}\s+Dispatch Hints\s*$\n(?P<body>.*?)(?=^#{1,3}\s+\S|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
DISPATCH_SUBSECTION_RE = re.compile(
    r"^#{3,4}\s+(?P<label>default|roadmap|plan|roadmap default|plan default|"
    r"roadmap|plan|execute|repair|review|maintain-skills)\s*$\n(?P<body>.*?)(?=^#{3,4}\s+\S|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
DISPATCH_LINE_RE = re.compile(
    r"^\s*-\s*(?:(?P<action>roadmap|plan|execute|repair|review|maintain-skills)\s+)?"
    r"(?P<label>preferred executors|allowed executors|fallback executors|disabled executors|required capabilities)\s*:\s*(?P<value>.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
EXECUTION_POLICY_SECTION_RE = re.compile(
    r"^#{2,3}\s+Execution Policy\s*$\n(?P<body>.*?)(?=^#{1,3}\s+\S|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
EXECUTION_POLICY_LINE_RE = re.compile(
    r"^[ \t]*-(?P<selector>[^:\r\n]+):(?P<value>[^\r\n]+)$",
    re.MULTILINE,
)
EXECUTION_POLICY_ASSIGNMENT_RE = re.compile(
    r"(?P<key>executor|model|effort|work-unit|work_unit|unsupported|fallback|inherit-default|inherit_default|reason)"
    r"\s*=\s*(?P<value>`[^`]+`|[^,;]+)",
    re.IGNORECASE,
)

WORKFLOW_PLAN_SKILLS = (
    "codex-plan-phase",
    "claude-plan-phase",
    "gemini-plan-phase",
    "opencode-plan-phase",
)

WORKFLOW_EXECUTE_SKILLS = (
    "codex-execute-phase",
    "claude-execute-phase",
    "gemini-execute-phase",
    "opencode-execute-phase",
)


@dataclass(frozen=True)
class RepoIdentity:
    root: Path
    repo_hash: str
    branch: str
    branch_slug: str
    commit: str


@dataclass(frozen=True)
class PlanOwnership:
    owned_patterns: tuple[str, ...]
    control_paths: tuple[str, ...]
    valid: bool
    errors: tuple[str, ...] = ()

    @property
    def is_control_only(self) -> bool:
        """A legitimate control/backfill phase: a *valid* plan that owns no
        files (all lanes read-only or declared ``(none)``). IF-0-FOUND-2.

        Distinct from an *invalid* empty-owned plan (one whose lanes carry
        ``missing_owned_files``/``malformed_owned_files`` diagnostics), for which
        ``valid`` is False — those are genuinely misconfigured and must keep
        refusing closeout.
        """
        return self.valid and self.owned_patterns == ()

    def matches(self, repo_path: str) -> bool:
        return (
            repo_path in self.control_paths
            or repo_path in self.owned_patterns
            or any(_owned_pattern_matches(repo_path, pattern) for pattern in self.owned_patterns)
        )

    def matches_dirty_output(self, repo_path: str) -> bool:
        return self.matches(repo_path) or expanded_dirty_ownership_matches(self, repo_path)


@dataclass(frozen=True)
class PlanLane:
    heading: str
    owned_patterns: tuple[str, ...]
    read_only: bool
    text: str


DIRTY_WORKTREE_METADATA_KEYS = (
    "completion_dirty_worktree",
    "plan_dirty_worktree",
    "incomplete_execute_dirty_worktree",
)


def previous_phase_owned_dirty_paths(repo: Path, phase: str | None) -> tuple[str, ...]:
    if not phase:
        return ()
    phase_alias = phase.upper()
    for event in reversed(read_events(repo)):
        if str(event.get("phase", "")).upper() != phase_alias:
            continue
        metadata = event.get("metadata")
        if not isinstance(metadata, dict):
            continue
        for key in DIRTY_WORKTREE_METADATA_KEYS:
            dirty = metadata.get(key)
            if isinstance(dirty, dict) and "dirty_paths" in dirty:
                return _normalized_path_tuple(dirty.get("phase_owned_dirty_paths"))
        terminal = metadata.get("terminal_summary")
        if isinstance(terminal, dict) and "dirty_paths" in terminal:
            return _normalized_path_tuple(terminal.get("phase_owned_dirty_paths"))
    return ()


def _normalized_path_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    paths: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        # Not stripped: a file name can begin or end with a space.
        if not item.strip() or item in seen:
            continue
        paths.append(item)
        seen.add(item)
    return tuple(paths)


@dataclass(frozen=True)
class DispatchHintsParseError:
    """Surfaced when ``## Dispatch Hints`` emits a literal not in the runner's
    DISPATCH_CAPABILITIES / EXECUTORS allowlist. Mirrors F3's
    ExecutionPolicyParseError pattern: callers convert this to a
    contract_bug blocker instead of crashing on raw ValueError."""

    path: str
    bucket: str  # e.g., "default", "execute", "plan"
    raw_message: str  # the original ValueError from require_literal
    invalid_literal: str | None = None  # extracted from raw_message when possible


@dataclass(frozen=True)
class CloseoutParseError:
    """Native closeout literal drift surfaced before BAML schema parsing.

    The runner converts these diagnostics to repairable non-human
    ``contract_bug`` blockers, preserving the original invalid literal.
    """

    source: str
    field: str
    raw_message: str
    invalid_literal: str | None = None


@dataclass(frozen=True)
class SuiteCommandFinding:
    code: str
    message: str
    source: str
    value: object = None


def _extract_invalid_literal(message: str) -> str | None:
    """Best-effort extraction of the offending literal from a require_literal
    ValueError message. Format is typically: 'invalid {label}: {value}'."""
    if ":" in message:
        candidate = message.rsplit(":", 1)[-1].strip()
        if candidate:
            return candidate
    return None


CLOSEOUT_VERIFICATION_STATUSES = ("not_run", "passed", "failed", "blocked")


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


def _check_json_value_depth(raw: str, *, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    started = False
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
            started = True
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON nesting exceeds {max_depth} levels")
        elif ch in "}]":
            depth -= 1
            if depth < 0:
                return
            if started and depth == 0:
                return


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float {token!r}")
    return value


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _loads_strict_json(raw: str | bytes | bytearray) -> Any:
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


def parse_closeout_payload(text: str, *, kind: str = "closeout") -> dict[str, Any] | None:
    """Backward-compatible payload-only closeout parser.

    Literal drift returns ``None`` so existing callers can keep using a simple
    truthy payload check. Schema/type errors still follow the BAML validation
    path and raise ``BamlValidationError``.
    """
    payload, errors = parse_closeout_payload_doc(text, kind=kind)
    return None if errors else payload


def parse_closeout_payload_doc(
    text: str, *, kind: str
) -> tuple[dict[str, Any] | None, tuple[CloseoutParseError, ...]]:
    """Parse native closeout JSON with graceful soft-fail for enum drift.

    Unknown ``terminal_status``, ``verification_status``, and
    ``blocker_class`` literals become structured diagnostics instead of raw
    ``ValueError`` crashes. Valid payloads still pass through the canonical
    ``EmitPhaseCloseout`` BAML validation path for schema and type checks.
    """
    from .baml_modular import parse_baml_response

    extracted = _find_closeout_payload_doc(text)
    parse_text = json.dumps(extracted, allow_nan=False) if extracted is not None else str(text or "")
    literal_source = extracted if extracted is not None else {}
    errors = _closeout_literal_errors(literal_source, kind=kind) if isinstance(literal_source, dict) else []
    if errors:
        return None, tuple(errors)
    return parse_baml_response("EmitPhaseCloseout", parse_text).payload, ()


def _find_closeout_payload_doc(text: str, *, _depth: int = 0) -> dict[str, Any] | None:
    if _depth > 8:
        return None
    decoder = json.JSONDecoder(
        parse_constant=_reject_json_constant,
        parse_float=_parse_finite_json_float,
        object_pairs_hook=_reject_duplicate_json_keys,
    )
    raw = str(text or "")
    try:
        data = _loads_strict_json(raw)
    except ValueError:
        data = None
    if isinstance(data, str):
        return _find_closeout_payload_doc(data, _depth=_depth + 1)
    if isinstance(data, dict) and {"terminal_status", "verification_status", "dirty_paths"}.issubset(data):
        return data
    for index, char in enumerate(raw):
        if char != "{":
            continue
        candidate = raw[index:]
        try:
            _check_json_value_depth(candidate)
            data, _end = decoder.raw_decode(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and {"terminal_status", "verification_status", "dirty_paths"}.issubset(data):
            return data
    return None


def _closeout_literal_errors(payload: dict[str, Any], *, kind: str) -> list[CloseoutParseError]:
    errors: list[CloseoutParseError] = []
    terminal_status = payload.get("terminal_status")
    verification_status = payload.get("verification_status")
    blocker_class = payload.get("blocker_class")

    _append_literal_error(errors, kind=kind, field="terminal_status", value=terminal_status, allowed=PHASE_STATUSES)
    _append_literal_error(
        errors,
        kind=kind,
        field="verification_status",
        value=verification_status,
        allowed=CLOSEOUT_VERIFICATION_STATUSES,
    )
    if blocker_class is not None:
        _append_literal_error(
            errors,
            kind=kind,
            field="blocker_class",
            value=blocker_class,
            allowed=(*BLOCKER_CLASSES, "none"),
        )
    if errors:
        return errors

    terminal_text = str(terminal_status)
    verification_text = str(verification_status)
    if terminal_text == "complete" and verification_text != "passed":
        errors.append(
            CloseoutParseError(
                source=kind,
                field="terminal_status+verification_status",
                raw_message="invalid closeout field-pair: terminal_status complete requires verification_status passed",
                invalid_literal=f"{terminal_text}/{verification_text}",
            )
        )
    elif terminal_text in {"planned", "unplanned"} and verification_text != "not_run":
        errors.append(
            CloseoutParseError(
                source=kind,
                field="terminal_status+verification_status",
                raw_message=f"invalid closeout field-pair: terminal_status {terminal_text} requires verification_status not_run",
                invalid_literal=f"{terminal_text}/{verification_text}",
            )
        )
    elif terminal_text == "blocked" and verification_text not in {"failed", "blocked"}:
        errors.append(
            CloseoutParseError(
                source=kind,
                field="terminal_status+verification_status",
                raw_message="invalid closeout field-pair: terminal_status blocked requires verification_status failed or blocked",
                invalid_literal=f"{terminal_text}/{verification_text}",
            )
        )
    return errors


def _append_literal_error(
    errors: list[CloseoutParseError], *, kind: str, field: str, value: Any, allowed: tuple[str, ...]
) -> None:
    try:
        require_literal(str(value), allowed, field)
    except ValueError as exc:
        errors.append(
            CloseoutParseError(
                source=kind,
                field=field,
                raw_message=str(exc),
                invalid_literal=_extract_invalid_literal(str(exc)),
            )
        )


def resolve_repo(repo: str | Path | None = None, *, git_env=None, strict=False) -> Path:
    raw = Path(repo or os.getcwd()).expanduser()
    try:
        base = raw.resolve()
    except (OSError, RuntimeError):
        base = Path(os.path.abspath(raw))
    try:
        out = subprocess.check_output(
            ["git", "-C", str(base), "rev-parse", "--show-toplevel"],
            env=git_env,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return Path(out.removesuffix("\n") if strict else out.strip()).resolve()
    except Exception:
        if strict:
            raise
        return base


def slug_branch(branch: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-").lower()
    slug = re.sub(r"-+", "-", slug)
    return slug or "unknown"


def repo_identity(repo: str | Path | None = None, *, git_env=None, strict=False) -> RepoIdentity:
    root = resolve_repo(repo, git_env=git_env, strict=strict)
    repo_hash = hashlib.sha256(str(root).encode()).hexdigest()[:8]
    flags = ("--verify", "--quiet") if strict else ()
    try:
        revision = _git(root, "rev-parse", *flags, "--short", "HEAD", env=git_env, strict=strict)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
        revision = ""  # An unborn branch has no HEAD commit.
    branch = _git(root, "branch", "--show-current", env=git_env, strict=strict) or revision
    commit = revision or "unknown"
    branch_slug = slug_branch(branch if branch else f"detached-{commit}")
    return RepoIdentity(root=root, repo_hash=repo_hash, branch=branch, branch_slug=branch_slug, commit=commit)


def _git(root: Path, *args: str, env=None, strict=False) -> str:
    try:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True, stderr=subprocess.DEVNULL, env=env).strip()
    except Exception:
        if strict:
            raise
        return ""


class AmbiguousRoadmapError(RuntimeError):
    """Multiple ``specs/phase-plans-v*.md`` are plausible and nothing disambiguates.

    LEGACY (CLEANSHIP P7): raised by ``select_roadmap`` when the glob fall-through
    finds >1 roadmap and there is no explicit ``--roadmap``, no active state file,
    no manifest-backed roadmap, and no handoff. The CLI converts this into a
    RECOVERABLE ``blocker_class="ambiguous_roadmap_selection"`` snapshot ("pass
    ``--roadmap``") rather than letting a bare ``RuntimeError`` escape as an uncaught
    traceback — agent-harness itself ships ``v1``–``v9``, so once the frozen-at-v4
    manifest stops resolving, a bare run reaches exactly this branch. Subclasses
    ``RuntimeError`` (and keeps the historical message substring) so any legacy
    ``except RuntimeError``/string-match caller keeps working. ``candidates`` carries
    the resolved roadmap paths for diagnostics."""

    def __init__(self, candidates: Sequence[Path] = ()):
        self.candidates: tuple[Path, ...] = tuple(candidates)
        super().__init__("ambiguous roadmap selection")


_STATE_NON_ACTIVE_REMEDY = (
    ". Fix: Run `phase-loop archive-state` to archive stale state "
    "(archives are dot-prefixed—e.g. `.phase-loop__state.json` / "
    "`.phase-loop__events.jsonl` for the current `.phase-loop/` layout, "
    "or `.codex__phase-loop__*` for legacy `.codex/phase-loop/` state—visible "
    "with `ls -a`) and fall through to the active roadmap."
)


class SupersededRoadmapStateError(RuntimeError):
    """agent-harness#375: the phase-loop state file selects a roadmap whose manifest
    entries are ALL retired (``orphaned`` / ``completed``-unless-hatch). After a roadmap
    flip, an existing checkout's stale ``.phase-loop/state.json`` would otherwise select a
    superseded roadmap that ``manifest_backed_roadmap`` already refuses — the state lever
    is the one selector that bypasses the manifest retirement filter AND is reachable on an
    existing checkout. Fail closed and name the remedy so the operator clears the stale
    state and the chain falls through to the active roadmap. Subclasses ``RuntimeError``
    (keeps ``except RuntimeError`` callers working), mirroring ``AmbiguousRoadmapError``."""

    def __init__(
        self,
        roadmap: Path,
        *,
        repo: Path | None = None,
        state_path: Path | str | None = None,
        banner_status: str | None = None,
        banner_line: str | None = None,
    ):
        self.roadmap = roadmap
        resolved_repo: Path | None = (
            Path(repo).expanduser().absolute() if repo is not None else None
        )
        resolved_state_path: Path | None = None
        if state_path is not None:
            candidate = Path(state_path).expanduser()
            if not candidate.is_absolute() and resolved_repo is not None:
                candidate = resolved_repo / candidate
            resolved_state_path = candidate.absolute()
        elif resolved_repo is not None:
            resolved_state_path = phase_loop_state_read_file(resolved_repo).absolute()
        self.state_path: Path | None = resolved_state_path
        display = roadmap_lint._display_path(roadmap, repo=repo)
        self.roadmap_path: str = display
        self.state_display_path: str = (
            roadmap_lint._display_path(resolved_state_path, repo=repo)
            if resolved_state_path is not None
            else ".phase-loop/state.json"
        )
        self.banner_status: str | None = banner_status
        self.banner_line: str | None = banner_line
        banner_detail = (
            f"; {banner_status} banner line 3: {banner_line!r}"
            if banner_status and banner_line
            else ""
        )
        archive_cmd = (
            f"phase-loop archive-state --repo {shlex.quote(str(resolved_repo))}"
            if resolved_repo is not None
            else "phase-loop archive-state"
        )
        rm_target = (
            shlex.quote(str(resolved_state_path))
            if resolved_state_path is not None
            else ".phase-loop/state.json"
        )
        super().__init__(
            f"phase-loop state selects a superseded roadmap: {display} "
            f"(all manifest entries are retired{banner_detail}). Fix: Run `{archive_cmd}` "
            "(archives are dot-prefixed—e.g. `.phase-loop__state.json` / "
            "`.phase-loop__events.jsonl` for the current `.phase-loop/` layout, "
            "or `.codex__phase-loop__*` for legacy `.codex/phase-loop/` state—visible "
            "with `ls -a`) or remove stale state to fall through "
            f"to the active roadmap: rm {rm_target}"
        )


def select_roadmap(repo: Path, explicit: str | Path | None = None) -> Path:
    """Select the active roadmap in fixed source precedence order:
    ``explicit`` -> ``authority`` -> ``state`` -> ``registry`` -> ``manifest``
    -> ``handoff`` -> ``singleton-glob`` (agent-harness#1510).

    ``state`` intentionally precedes ``registry`` so a checkout whose
    ``.phase-loop/state.json`` still points at a superseded or otherwise
    non-active roadmap fails closed with the ``phase-loop archive-state``
    remedy instead of silently switching to the newly registered active
    roadmap."""
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            path = repo / path
        authorized = assert_roadmap_authorized(repo, path)
        try:
            os.stat(path)
        except FileNotFoundError as exc:
            rel = roadmap_lint._display_path(path, repo)
            raise roadmap_lint.RoadmapNotFoundError(
                f"roadmap not found: {rel}. "
                "Fix: pass an existing roadmap path via --roadmap (for example specs/phase-plans-v*.md).",
                roadmap_path=rel,
            ) from exc
        except OSError as exc:
            rel = roadmap_lint._display_path(path, repo)
            raise roadmap_lint.MalformedBannerError(
                f"{rel}: cannot read roadmap lifecycle banner. "
                f"Fix: ensure {rel} is a readable UTF-8 roadmap markdown file.",
                roadmap_path=rel,
            ) from exc
        return _return_selectable_roadmap(repo, authorized, "explicit")

    authority_roadmap = active_authorized_roadmap(repo)
    if authority_roadmap is not None:
        return _return_selectable_roadmap(repo, authority_roadmap, "authority")

    consulted_state: list[Path] = []
    state_roadmap = active_state_roadmap(repo, state_path_out=consulted_state)
    if state_roadmap is not None:
        if _state_roadmap_is_superseded(repo, state_roadmap):
            banner = roadmap_lint.recognized_non_active_banner_for_path(
                state_roadmap, roadmap_lint._display_path(state_roadmap, repo=repo)
            )
            banner_status, banner_line = banner if banner is not None else (None, None)
            raise SupersededRoadmapStateError(
                state_roadmap,
                repo=repo,
                state_path=consulted_state[0] if consulted_state else None,
                banner_status=banner_status,
                banner_line=banner_line,
            )
        return _return_selectable_roadmap(repo, assert_roadmap_authorized(repo, state_roadmap), "state")

    roadmap_status = roadmap_lint.validate_roadmap_status_coherence(repo, required=False)
    if roadmap_status is not None:
        registered_roadmap = repo / roadmap_status["selected_roadmap"]
        return _return_selectable_roadmap(
            repo,
            assert_roadmap_authorized(repo, registered_roadmap),
            "registry",
        )

    manifest_roadmap = manifest_backed_roadmap(repo)
    if manifest_roadmap is not None:
        return _return_selectable_roadmap(repo, assert_roadmap_authorized(repo, manifest_roadmap), "manifest")

    handoff = latest_handoff_roadmap(repo_identity(repo), "codex-phase-roadmap-builder")
    if handoff is not None:
        return _return_selectable_roadmap(repo, assert_roadmap_authorized(repo, handoff), "handoff")

    candidates = sorted((repo / "specs").glob("phase-plans-v*.md"))
    if not candidates:
        raise roadmap_lint.RoadmapNotFoundError(
            "no specs/phase-plans-v*.md roadmap found. "
            "Fix: create a roadmap under specs/phase-plans-v*.md or pass --roadmap."
        )
    if len(candidates) != 1:
        raise AmbiguousRoadmapError([c.resolve() for c in candidates])
    assert_roadmap_authorized(repo, candidates[0])
    return _return_selectable_roadmap(repo, candidates[0], "singleton-glob")


_BANNER_DECLARATION_ATTEMPT = re.compile(
    r"^\s*>\s*[#*_~`\s]*(?:STATUS|ACTIVE|DELIVERED|SUPERSEDED)\b",
    re.IGNORECASE,
)


def _banner_has_no_declaration(text: str) -> bool:
    """True only for a roadmap that carries NO lifecycle declaration ATTEMPT at
    all anywhere in its banner (the sole shape LEGIBLE's legacy-compatibility
    branch may still select) — an arbitrary pre-LEGIBLE roadmap's ordinary
    prose/headings never happen to start with a recognized-status prefix. A
    status-LIKE but malformed/ambiguous/misplaced declaration (a line that DOES
    start with one of those prefixes) is NOT this — it must fail typed via
    :func:`roadmap_lint.parse_roadmap_banner_status` instead."""
    try:
        lines = text.splitlines()
        banner_end = len(lines)
        for index, line in enumerate(lines):
            if line.startswith("## "):
                banner_end = index
                break
        return (
            not roadmap_lint.has_exact_advisory_banner(text)
            and roadmap_lint.detect_legacy_shelved_banner(text) is None
            and not any(_BANNER_DECLARATION_ATTEMPT.match(line) for line in lines[:banner_end])
        )
    except Exception:
        return False


def _return_selectable_roadmap(repo: Path, candidate: Path, source: str) -> Path:
    """The one common gate every :func:`select_roadmap` return routes through
    (plans/phase-plan-v10-LEGIBLE.md, IF-0-LEGIBLE-1). Always parses the
    candidate's own lifecycle declaration and rejects every recognized
    non-active one; when ``specs/roadmap-status.json`` is present, additionally
    requires the candidate to be the registered and banner-declared ``active``
    roadmap. Legacy compatibility applies only when the candidate carries no
    lifecycle declaration at all."""
    repo_root = Path(repo).resolve()
    candidate = Path(os.path.abspath(candidate))
    try:
        rel = candidate.relative_to(repo_root).as_posix()
    except ValueError:
        rel = candidate.name

    try:
        text = candidate.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise roadmap_lint.MalformedBannerError(
            f"{rel}: cannot read roadmap lifecycle banner. "
            f"Fix: ensure {rel} is a readable UTF-8 roadmap markdown file.",
            roadmap_path=rel,
        ) from exc

    shelved = roadmap_lint.detect_legacy_shelved_banner(text)
    banner_status: str | None
    try:
        banner_status = roadmap_lint.parse_roadmap_banner_status(text, rel)
    except roadmap_lint.MalformedBannerError:
        if shelved is not None:
            raise roadmap_lint.LegacyShelvedRoadmapError(
                rel,
                shelved[0],
                shelved_date=shelved[1],
            )
        if _banner_has_no_declaration(text):
            banner_status = None
        else:
            raise

    if banner_status == "active" and shelved is not None:
        raise roadmap_lint.LegacyShelvedRoadmapError(
            rel,
            shelved[0],
            shelved_date=shelved[1],
        )

    if banner_status is not None and banner_status != "active":
        banner_line = roadmap_lint._declaration_line3(text)
        banner_detail = f" (banner line 3: {banner_line!r})" if banner_line else ""
        if source == "state":
            remedy = _STATE_NON_ACTIVE_REMEDY
        else:
            remedy = (
                f". Fix: pass an active roadmap with --roadmap, update "
                f"{roadmap_lint.ROADMAP_STATUS_REGISTRY_REL} if tracked, or replace "
                f"the {banner_status} banner on line 3 of {rel}."
            )
        raise roadmap_lint.NonActiveSelectionError(
            f"{rel}: recognized non-active roadmap ({banner_status}) cannot be selected"
            f"{banner_detail}{remedy}",
            roadmap_path=rel,
            banner_status=banner_status,
            banner_line=banner_line or None,
        )

    status = roadmap_lint.validate_roadmap_status_coherence(repo_root, required=True)
    if status is not None:
        registered_paths = {entry["path"] for entry in status["roadmaps"]}
        if rel not in registered_paths:
            raise roadmap_lint.StatusCoherenceError(
                f"{rel}: roadmap is not registered",
                roadmap_path=rel,
            )
        if banner_status is None:
            raise roadmap_lint.StatusCoherenceError(
                f"{rel}: tracked roadmap carries no lifecycle declaration",
                roadmap_path=rel,
            )
        elif rel != status["selected_roadmap"]:
            remedy = (
                _STATE_NON_ACTIVE_REMEDY
                if source == "state"
                else f". Fix: pass --roadmap {status['selected_roadmap']} or update {roadmap_lint.ROADMAP_STATUS_REGISTRY_REL}."
            )
            raise roadmap_lint.NonActiveSelectionError(
                f"{rel} is not the registered active roadmap ({status['selected_roadmap']}){remedy}",
                roadmap_path=rel,
                banner_status=banner_status,
            )

    return candidate.resolve()


def active_state_roadmap(
    repo: Path, *, state_path_out: list[Path] | None = None
) -> Path | None:
    path = phase_loop_state_read_file(repo)
    if not path.exists():
        return None
    try:
        data = _loads_strict_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    roadmap = data.get("roadmap")
    if not isinstance(roadmap, str) or not roadmap:
        return None
    roadmap_path = Path(roadmap).expanduser()
    if not roadmap_path.is_absolute():
        roadmap_path = repo / roadmap_path
    try:
        resolved = roadmap_path.resolve()
        resolved.relative_to(repo.resolve())
    except (OSError, ValueError):
        return None
    if resolved.exists():
        if state_path_out is not None:
            state_path_out.append(path.absolute())
        return resolved
    return None


def _entry_is_retired(entry: object, allow_completed: bool) -> bool:
    """Mirror ``manifest_backed_roadmap``'s own skip filter so both the manifest lever
    and the state-lever guard (agent-harness#375) share ONE definition of "retired"
    rather than re-deriving it from banner prose. ``orphaned`` is always retired.
    LEGACY (CLEANSHIP P7): ``completed`` is retired by default too, so an all-completed
    manifest FALLS THROUGH to the glob branch instead of silently auto-selecting a
    finished roadmap (this is why agent-harness's own frozen-at-v4 manifest used to pick
    a stale completed roadmap); the one-release escape hatch restores the pre-change
    behavior. ``failed``/``imported``/``committed``/``executing`` are NOT retired."""
    if entry.status == "orphaned":
        return True
    if entry.status == "completed" and not allow_completed:
        return True
    return False


def manifest_backed_roadmap(repo: Path) -> Path | None:
    if _phase_manifest_disabled():
        return None
    allow_completed = _discovery_allow_completed()
    roadmap_status = roadmap_lint.validate_roadmap_status_coherence(repo, required=False)
    registered_active = (
        (repo / roadmap_status["selected_roadmap"]).resolve()
        if roadmap_status is not None
        else None
    )
    candidates: list[Path] = []
    for entry in _phase_manifest_entries(repo):
        if entry.roadmap_ref is None or _entry_is_retired(entry, allow_completed):
            continue
        resolved = _resolve_roadmap_ref(repo, entry.roadmap_ref.file)
        if resolved is None:
            continue
        try:
            resolved.relative_to(repo.resolve())
        except (OSError, ValueError):
            continue
        if registered_active is not None and resolved != registered_active:
            continue
        if resolved.exists() and resolved not in candidates:
            candidates.append(resolved)
    return candidates[0] if len(candidates) == 1 else None


def _state_roadmap_is_superseded(repo: Path, roadmap: Path) -> bool:
    """agent-harness#375: True iff the manifest REGISTERS this roadmap (>=1 entry whose
    ``roadmap_ref`` resolves to it) AND every such entry is retired. Reuses
    ``_entry_is_retired`` so the guard inherits the manifest lever's meaning instead of
    re-deriving a terminal-set from prose. Fires ONLY when the manifest knows the roadmap,
    so an un-manifested state roadmap is never refused. Manifest-disabled -> never fires
    (no structured signal to key on)."""
    if _phase_manifest_disabled():
        return False
    allow_completed = _discovery_allow_completed()
    target = roadmap.resolve()
    entries = [
        entry
        for entry in _phase_manifest_entries(repo)
        if entry.roadmap_ref is not None
        and _resolve_roadmap_ref(repo, entry.roadmap_ref.file) == target
    ]
    if not entries:
        return False
    return all(_entry_is_retired(entry, allow_completed) for entry in entries)


def _resolve_roadmap_ref(repo: Path, ref_file: str) -> Path | None:
    if not isinstance(ref_file, str) or not ref_file:
        return None
    if is_windows_drive_relative_or_root_only(ref_file, windows_repo=_is_windows_repo_path(repo)):
        return None
    try:
        return (repo / normalize_roadmap_ref(ref_file)).resolve()
    except OSError:
        return None


def latest_handoff_roadmap(identity: RepoIdentity, predecessor: str) -> Path | None:
    path = Path.home() / ".codex" / "skills" / predecessor / "handoffs" / identity.repo_hash / identity.branch_slug / "latest.md"
    if not path.exists():
        return None
    frontmatter = parse_frontmatter(path.read_text())
    if frontmatter.get("from") != predecessor:
        return None
    if frontmatter.get("repo") != identity.repo_hash:
        return None
    if Path(frontmatter.get("repo_root", "")).resolve() != identity.root:
        return None
    if frontmatter.get("branch_slug") != identity.branch_slug:
        return None
    artifact = frontmatter.get("artifact")
    if not artifact:
        return None
    artifact_path = Path(artifact).expanduser().resolve()
    try:
        artifact_path.relative_to(identity.root)
    except ValueError:
        return None
    return artifact_path if artifact_path.exists() else None


def parse_frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end == -1:
        return {}
    data: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip().strip("'\"")
    return data


def parse_frontmatter_document(text: str) -> dict[str, Any]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end == -1:
        return {}
    body = text[4:end]
    if yaml is not None:
        try:
            data = yaml.safe_load(body)
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}
    data: dict[str, Any] = {}
    current_mapping: dict[str, Any] | None = None
    for line in body.splitlines():
        if not line.strip():
            continue
        if line.startswith((" ", "\t")) and current_mapping is not None and ":" in line:
            key, value = line.split(":", 1)
            current_mapping[key.strip()] = _plain_frontmatter_scalar(value.strip())
            continue
        current_mapping = None
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if value:
            data[key] = _plain_frontmatter_scalar(value)
        else:
            nested: dict[str, Any] = {}
            data[key] = nested
            current_mapping = nested
    return data


def resolve_suite_command(repo: Path, roadmap: Path, plan: Path | None = None) -> list[str] | None:
    command, _findings = resolve_suite_command_doc(repo, roadmap, plan)
    return command


def resolve_suite_command_doc(repo: Path, roadmap: Path, plan: Path | None = None) -> tuple[list[str] | None, tuple[SuiteCommandFinding, ...]]:
    findings: list[SuiteCommandFinding] = []
    roadmap_value = _automation_suite_command(roadmap)
    plan_value = _automation_suite_command(plan) if plan is not None else None
    source = str(plan) if plan_value is not None and plan is not None else str(roadmap)
    raw_value = plan_value if plan_value is not None else roadmap_value
    if raw_value is None:
        return None, ()
    command, finding = _normalize_suite_command(raw_value, source=source)
    if finding is not None:
        findings.append(finding)
    return command, tuple(findings)


def _acceptance_selector_commands_from_text(text: str) -> list[list[str]]:
    """Extract inline backticked pytest `-k` commands from `## Acceptance Criteria`
    (agent-harness#1825), so colliding EC 'proven by' selectors are caught at intake."""
    match = re.search(
        r"^##\s+Acceptance\s+Criteria\s*$\n(?P<body>.*?)(?=^##\s+\S|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    if not match:
        return []
    commands: list[list[str]] = []
    for raw_code in re.findall(r"`([^`\n]+)`", match.group("body")):
        candidate = raw_code.strip()
        if "pytest" not in candidate or "-k" not in candidate:
            continue
        for chunk in _split_shell_and(candidate):
            try:
                argv = shlex.split(chunk)
            except ValueError:
                continue
            if argv:
                commands.append(argv)
    return commands


def _owned_patterns_from_plan_text(text: str) -> tuple[str, ...]:
    patterns: list[str] = []
    for raw_match in OWNED_FILES_RE.finditer(text):
        for token in re.findall(r"`([^`\n]+)`", raw_match.group(1)):
            cleaned = token.strip()
            if cleaned and cleaned not in patterns:
                patterns.append(cleaned)
    # Multiline lists and frontmatter ownership are part of the same union.
    for match in re.finditer(r"(?im)^\s*(?:-\s+)?\*\*Owned files\*\*:\s*$\n((?:[ \t]+[^\n]*\n?)+)", text):
        patterns.extend(re.findall(r"`([^`\n]+)`", match.group(1)))
    frontmatter = parse_frontmatter_document(text)
    for key in ("owned_files", "owned_paths"):
        value = frontmatter.get(key, [])
        if isinstance(value, list):
            patterns.extend(p for p in value if isinstance(p, str))
    return tuple(dict.fromkeys(patterns))


def validate_plan_verification_commands_for_intake(repo: Path, plan: Path) -> list[Any]:
    from .verification_evidence import (
        ValidationFinding,
        _resolve_phase_baseline_ref,
        _validate_verification_commands_impl,
    )

    try:
        plan_text = plan.read_text(encoding="utf-8")
    except OSError:
        plan_text = ""
    owned_patterns = _owned_patterns_from_plan_text(plan_text)
    baseline_ref = _resolve_phase_baseline_ref(repo, plan, plan_text)
    commands, _operational = _verification_commands_from_text(plan_text)
    findings = list(
        _validate_verification_commands_impl(
            repo,
            commands,
            owned_test_paths=owned_patterns,
            baseline_ref=baseline_ref,
        )
    )
    suite, suite_findings = resolve_suite_command_doc(repo, _roadmap_from_plan(repo, plan), plan)
    for suite_finding in suite_findings:
        findings.append(
            ValidationFinding(
                code=suite_finding.code,
                message=suite_finding.message,
                command_index=-1,
                value=str(suite_finding.value) if suite_finding.value is not None else None,
            )
        )
    if suite is not None and not suite_findings:
        for finding in _validate_verification_commands_impl(repo, [suite], owned_test_paths=owned_patterns):
            findings.append(
                ValidationFinding(
                    code=finding.code,
                    message=f"automation.suite_command: {finding.message}",
                    command_index=-1,
                    argument_index=finding.argument_index,
                    value=finding.value,
                )
            )
    from .phase_test_outcomes import AttributionError, regression_bindings
    try:
        regression_bindings(plan_text)
    except AttributionError as exc:
        findings.append(ValidationFinding(exc.code, str(exc), -1))
    return findings


def plan_verification_advisories(repo: Path, plan: Path) -> list[Any]:
    """Executable stages only. Acceptance examples neither block nor earn proof."""
    from .verification_evidence import ValidationFinding, _resolve_phase_baseline_ref, verification_command_advisories
    try:
        text = plan.read_text(encoding="utf-8")
    except OSError as exc:
        return [ValidationFinding("phase_attribution_unverifiable", f"plan unreadable: {type(exc).__name__}", -1)]
    commands, _ = _verification_commands_from_text(text)
    suite, _ = resolve_suite_command_doc(repo, _roadmap_from_plan(repo, plan), plan)
    result = verification_command_advisories(repo, commands, owned_test_paths=_owned_patterns_from_plan_text(text),
        baseline_ref=_resolve_phase_baseline_ref(repo, plan, text))
    if suite:
        result.extend(replace(f, command_index=-1) for f in verification_command_advisories(repo, [suite],
            owned_test_paths=_owned_patterns_from_plan_text(text), baseline_ref=_resolve_phase_baseline_ref(repo, plan, text)))
    return result


def _verification_commands_from_text(text: str) -> tuple[list[list[str]], list[dict[str, Any]]]:
    match = re.search(r"^##\s+Verification\s*$\n(?P<body>.*?)(?=^##\s+\S|\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        return [], []
    commands: list[list[str]] = []
    operational: list[dict[str, Any]] = []
    for line_number, line in enumerate(match.group("body").splitlines(), start=text[: match.start("body")].count("\n") + 1):
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        raw = stripped[2:].strip()
        parsed = _strip_markdown_command(raw)
        if parsed is None:
            continue
        command_text, trailing_text = parsed
        if not command_text:
            continue
        if re.search(r"\bevidence\s*:\s*operational\b", raw, re.IGNORECASE):
            operational.append({"line": line_number, "command": command_text, "reason": "evidence: operational"})
            continue
        if trailing_text.strip():
            continue
        for chunk in _split_shell_and(command_text):
            try:
                argv = shlex.split(chunk)
            except ValueError:
                argv = []
            if argv:
                commands.append(argv)
    return commands, operational


def verification_commands_from_plan(plan: Path) -> tuple[list[list[str]], list[dict[str, Any]]]:
    try:
        text = plan.read_text(encoding="utf-8")
    except OSError:
        return [], []
    return _verification_commands_from_text(text)


def _automation_suite_command(path: Path | None) -> object:
    if path is None:
        return None
    try:
        data = parse_frontmatter_document(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    automation = data.get("automation")
    if not isinstance(automation, dict):
        return None
    return automation.get("suite_command")


def _automation_python_pin(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        data = parse_frontmatter_document(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    automation = data.get("automation")
    if not isinstance(automation, dict):
        return None
    value = automation.get("python")
    return str(value).strip() if isinstance(value, str) and value.strip() else None


def resolve_python_pin(roadmap: Path, plan: Path | None = None) -> str | None:
    """agent-harness#219(a): the optional per-phase ``automation.python``
    interpreter pin. A plan-level pin overrides a roadmap-level one."""
    plan_pin = _automation_python_pin(plan) if plan is not None else None
    return plan_pin if plan_pin is not None else _automation_python_pin(roadmap)


def _normalize_suite_command(value: object, *, source: str) -> tuple[list[str] | None, SuiteCommandFinding | None]:
    if isinstance(value, str):
        try:
            argv = shlex.split(value)
        except ValueError as exc:
            return None, SuiteCommandFinding("malformed_suite_command", str(exc), source, value)
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        argv = list(value)
    elif isinstance(value, list):
        return None, SuiteCommandFinding(
            "malformed_suite_command",
            "automation.suite_command list entries must be strings",
            source,
            value,
        )
    else:
        return None, SuiteCommandFinding(
            "malformed_suite_command",
            "automation.suite_command must be a shell string or list of strings",
            source,
            value,
        )
    if not argv or any(not part for part in argv):
        return None, SuiteCommandFinding("empty_suite_command", "automation.suite_command must not be empty", source, value)
    return argv, None


def _strip_markdown_command(value: str) -> tuple[str, str] | None:
    text = value.strip()
    if text.startswith("`") and "`" in text[1:]:
        end = text.find("`", 1)
        return text[1:end].strip(), text[end + 1 :].strip()
    return None


def _split_shell_and(command: str) -> list[str]:
    return [part.strip() for part in re.split(r"\s+&&\s+", command) if part.strip()]


def _plain_frontmatter_scalar(value: str) -> Any:
    value = value.strip().strip("'\"")
    if value.startswith("[") and value.endswith("]"):
        try:
            data = _loads_strict_json(value)
            return data
        except ValueError:
            return [item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()]
    return value


def _roadmap_from_plan(repo: Path, plan: Path) -> Path:
    metadata = plan_metadata(plan)
    roadmap = metadata.get("roadmap")
    return (repo / roadmap) if roadmap else repo / "specs" / "phase-plans-v1.md"


def parse_roadmap_phases(roadmap: Path) -> list[str]:
    text = roadmap.read_text()
    aliases = [match.group(1).strip() for match in PHASE_RE.finditer(text)]
    return aliases


def roadmap_closeout_evidence_audit_enabled(roadmap: Path) -> bool:
    text = roadmap.read_text(encoding="utf-8")
    frontmatter = parse_frontmatter(text)
    if _truthy_metadata_value(frontmatter.get("closeout_evidence_audit")):
        return True
    body_start = 0
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            body_start = end + len("\n---")
    body = text[body_start:]
    first_h2 = re.search(r"^##\s+.*$", body, re.MULTILINE)
    if first_h2 is None:
        return False
    second_h2 = re.search(r"^##\s+.*$", body[first_h2.end() :], re.MULTILINE)
    first_h2_body = (
        body[first_h2.end() :]
        if second_h2 is None
        else body[first_h2.end() : first_h2.end() + second_h2.start()]
    )
    return bool(
        re.search(
            r"^\s*(?:-\s*)?closeout_evidence_audit\s*:\s*true\s*$",
            first_h2_body,
            re.IGNORECASE | re.MULTILINE,
        )
    )


def _truthy_metadata_value(value: object) -> bool:
    return str(value or "").strip().lower() in {"true", "yes", "1", "on"}


def parse_dispatch_hints(path: Path, *, kind: str) -> dict[str, DispatchHints]:
    """Backward-compat entry: returns just the hints dict, silently dropping
    buckets that contain unknown literals (which used to crash). For the
    diagnostic-aware version that surfaces a parse_error for the runner to
    convert to a contract_bug blocker, use ``parse_dispatch_hints_doc``."""
    hints, _ = parse_dispatch_hints_doc(path, kind=kind)
    return hints


def parse_dispatch_hints_doc(
    path: Path, *, kind: str
) -> tuple[dict[str, DispatchHints], tuple[DispatchHintsParseError, ...]]:
    """Parse ## Dispatch Hints with graceful soft-fail.

    Per-bucket DispatchHints construction wrapped in try/except so a planner
    that invented an unknown literal (e.g. ``browser_automation`` before it
    was allowlisted) surfaces a structured DispatchHintsParseError rather
    than crashing the whole runner. Mirrors F3's parse_execution_policy
    pattern (parse_error field → runner converts to contract_bug blocker).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}, ()
    section_match = DISPATCH_SECTION_RE.search(text)
    if not section_match:
        return {}, ()
    section_body = section_match.group("body")
    buckets: dict[str, dict[str, list[str]]] = {}
    subsection_matches = list(DISPATCH_SUBSECTION_RE.finditer(section_body))
    if subsection_matches:
        for match in subsection_matches:
            label = match.group("label").strip().lower()
            key = "default" if label in {"default", "roadmap", "plan", "roadmap default", "plan default"} else label
            _collect_dispatch_lines(match.group("body"), buckets, default_key=key)
    else:
        _collect_dispatch_lines(section_body, buckets, default_key="default")
    result: dict[str, DispatchHints] = {}
    errors: list[DispatchHintsParseError] = []
    for action_key, values in buckets.items():
        action = None if action_key == "default" else action_key
        try:
            result[action_key] = DispatchHints(
                preferred_executors=tuple(values.get("preferred_executors", ())),
                allowed_executors=tuple(values.get("allowed_executors", ())),
                fallback_executors=tuple(values.get("fallback_executors", ())),
                disabled_executors=tuple(values.get("disabled_executors", ())),
                required_capabilities=tuple(values.get("required_capabilities", ())),
                source=kind if action is None else f"{kind}:{action}",
                action=action,
            )
        except ValueError as exc:
            errors.append(
                DispatchHintsParseError(
                    path=str(path),
                    bucket=action_key,
                    raw_message=str(exc),
                    invalid_literal=_extract_invalid_literal(str(exc)),
                )
            )
            # Skip the bucket — downstream callers see no hints for this
            # action_key, which is preferable to crashing the whole loop.
    return result, tuple(errors)


def dispatch_hints_for_action(hints: dict[str, DispatchHints], action: str) -> DispatchHints | None:
    action_key = action.lower()
    specific = hints.get(action_key)
    default = hints.get("default")
    if specific and default:
        return DispatchHints(
            preferred_executors=specific.preferred_executors or default.preferred_executors,
            allowed_executors=specific.allowed_executors or default.allowed_executors,
            fallback_executors=specific.fallback_executors or default.fallback_executors,
            disabled_executors=tuple(dict.fromkeys((*default.disabled_executors, *specific.disabled_executors))),
            required_capabilities=tuple(dict.fromkeys((*default.required_capabilities, *specific.required_capabilities))),
            source=specific.source,
            action=action_key,
        )
    if specific:
        return specific
    if default:
        return DispatchHints(
            preferred_executors=default.preferred_executors,
            allowed_executors=default.allowed_executors,
            fallback_executors=default.fallback_executors,
            disabled_executors=default.disabled_executors,
            required_capabilities=default.required_capabilities,
            source=default.source,
            action=action_key,
        )
    return None


def parse_execution_policy(path: Path, *, kind: str) -> ExecutionPolicyDocument:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ExecutionPolicyDocument(source=kind)
    section_match = EXECUTION_POLICY_SECTION_RE.search(text)
    if not section_match:
        return ExecutionPolicyDocument(source=kind)
    body = section_match.group("body")
    body_offset = section_match.start("body")
    rules: list[ExecutionPolicyRule] = []
    for match in EXECUTION_POLICY_LINE_RE.finditer(body):
        selector = match.group("selector").strip()
        raw_value = match.group("value").strip()
        if not selector or not raw_value:
            continue
        try:
            assignments = _execution_policy_assignments(raw_value)
            rules.append(_execution_policy_rule(selector, assignments, source=kind))
        except ValueError as exc:
            raw_line = text[match.start() + body_offset : match.end() + body_offset]
            line_number = text.count("\n", 0, match.start() + body_offset) + 1
            return ExecutionPolicyDocument(
                rules=(),
                source=kind,
                parse_error=ExecutionPolicyParseError(
                    path=str(path),
                    line_number=line_number,
                    raw_line=raw_line.strip(),
                    detail=str(exc),
                ),
            )
    return ExecutionPolicyDocument(rules=tuple(rules), source=kind)


def execution_policy_for_action(document: ExecutionPolicyDocument, action: str) -> ExecutionPolicyRule | None:
    action_key = action.lower()
    default_rule: ExecutionPolicyRule | None = None
    specific_rule: ExecutionPolicyRule | None = None
    for rule in document.rules:
        if rule.lane is not None:
            continue
        if rule.action == action_key:
            specific_rule = rule
        elif rule.selector == "default":
            default_rule = rule
    if specific_rule and default_rule:
        return _merge_execution_policy_rules(default_rule, specific_rule, selector=action_key, action=action_key)
    if specific_rule:
        return specific_rule
    if default_rule:
        return _merge_execution_policy_rules(default_rule, None, selector=action_key, action=action_key)
    return None


def execution_policy_for_lane(document: ExecutionPolicyDocument, action: str, lane: str) -> ExecutionPolicyRule | None:
    action_rule = execution_policy_for_action(document, action)
    lane_key = lane.strip().upper()
    lane_rule = next((rule for rule in document.rules if rule.lane == lane_key), None)
    if lane_rule and action_rule:
        return _merge_execution_policy_rules(action_rule, lane_rule, selector=lane_key, action=action.lower(), lane=lane_key)
    if lane_rule:
        return _merge_execution_policy_rules(lane_rule, None, selector=lane_key, action=action.lower(), lane=lane_key)
    return action_rule


def execution_policy_dispatch_hints(rule: ExecutionPolicyRule | None) -> DispatchHints | None:
    if rule is None or not rule.executor:
        return None
    fallbacks = (rule.fallback,) if rule.fallback in {"codex", "claude", "gemini", "opencode", "command", "manual"} else ()
    return DispatchHints(
        preferred_executors=(rule.executor,),
        fallback_executors=fallbacks,
        source=f"{rule.source}-policy",
        action=rule.action,
    )


def _execution_policy_assignments(value: str) -> dict[str, str]:
    assignments: dict[str, str] = {}
    for match in EXECUTION_POLICY_ASSIGNMENT_RE.finditer(value):
        key = match.group("key").lower().replace("-", "_")
        raw_value = match.group("value").strip().strip("`").strip()
        assignments[key] = raw_value
    if not assignments:
        raise ValueError(f"malformed execution policy line: {value}")
    return assignments


def _execution_policy_rule(selector: str, assignments: dict[str, str], *, source: str) -> ExecutionPolicyRule:
    selector_key = selector.strip().lower()
    action = selector_key if selector_key in PRODUCT_LOOP_ACTIONS else None
    lane = None
    normalized_selector = selector_key
    if selector_key.startswith("lane "):
        lane = selector_key.split(None, 1)[1].strip().upper()
        normalized_selector = lane
    elif re.match(r"^[a-z]+-\d+[a-z]?$", selector_key, re.IGNORECASE):
        lane = selector_key.upper()
        normalized_selector = lane
    elif selector_key in {"default", "work-unit defaults", "work unit defaults"}:
        normalized_selector = "default"
    elif action is None:
        raise ValueError(f"invalid execution policy selector: {selector}")
    inherit_default = assignments.get("inherit_default", "false").lower() in {"true", "yes", "1"}
    return ExecutionPolicyRule(
        selector=normalized_selector,
        action=action,
        lane=lane,
        executor=assignments.get("executor"),
        model=assignments.get("model"),
        effort=assignments.get("effort"),
        work_unit_kind=assignments.get("work_unit"),
        unsupported_policy_behavior=assignments.get("unsupported", "block"),
        fallback=assignments.get("fallback"),
        inherit_default=inherit_default,
        source=source if action is None and lane is None else f"{source}:{normalized_selector}",
        override_reason=assignments.get("reason"),
    )


def _merge_execution_policy_rules(
    base: ExecutionPolicyRule,
    override: ExecutionPolicyRule | None,
    *,
    selector: str,
    action: str | None,
    lane: str | None = None,
) -> ExecutionPolicyRule:
    if override is None:
        return ExecutionPolicyRule(
            selector=selector,
            action=action,
            lane=lane,
            executor=base.executor,
            model=base.model,
            effort=base.effort,
            work_unit_kind=base.work_unit_kind,
            unsupported_policy_behavior=base.unsupported_policy_behavior,
            fallback=base.fallback,
            inherit_default=base.inherit_default,
            source=base.source,
            override_reason=base.override_reason,
        )
    return ExecutionPolicyRule(
        selector=selector,
        action=action,
        lane=lane,
        executor=override.executor or base.executor,
        model=override.model or base.model,
        effort=override.effort or base.effort,
        work_unit_kind=override.work_unit_kind or base.work_unit_kind,
        unsupported_policy_behavior=override.unsupported_policy_behavior
        if override.unsupported_policy_behavior != "block" or override.fallback or override.inherit_default
        else base.unsupported_policy_behavior,
        fallback=override.fallback or base.fallback,
        inherit_default=override.inherit_default or base.inherit_default,
        source=override.source,
        override_reason=override.override_reason or base.override_reason,
    )


def find_plan_artifact(repo: Path, phase: str, roadmap: Path | None = None) -> Path | None:
    manifest_plan, regex_conflict = manifest_plan_artifact(repo, phase, roadmap=roadmap)
    if manifest_plan is not None:
        return manifest_plan
    if regex_conflict is not None:
        return None

    # Fast path: when we know the roadmap, construct the exact expected
    # plan-doc filename and check it directly. This handles cases the legacy
    # glob+regex iteration can't disambiguate, including hyphenated aliases
    # (e.g. SL-1 in v32) and suffix-bearing spec names (e.g.
    # phase-plans-v32-VISUALPARITY.md → phase-plan-v32-VISUALPARITY-SL-1.md).
    # Surfaced by the regen 2026-05-22/23 v32-VISUALPARITY incident; see
    # plans/detailed-phase-loop-plan-discovery-bugs-20260523-0224.md.
    if roadmap is not None:
        m = re.fullmatch(r"phase-plans-(v[\w.-]+)\.md", roadmap.name)
        if m:
            version = m.group(1)
            expected = repo / "plans" / f"phase-plan-{version}-{phase}.md"
            if expected.is_file():
                if plan_matches_roadmap(repo, expected, roadmap, phase):
                    return expected.resolve()
    # Fallback: glob+regex iteration (back-compat for case-folded matching
    # or when roadmap is None). PLAN_RE captures (version, alias);
    # group(2) is the alias.
    phase_lower = phase.lower()
    plans = sorted((repo / "plans").glob("phase-plan-v*-*.md"))
    for plan in plans:
        match = PLAN_RE.search(plan.name)
        if not match:
            continue
        if match.group(2).lower() != phase_lower:
            continue
        if roadmap is not None and not plan_matches_roadmap(repo, plan, roadmap, phase):
            continue
        return plan.resolve()
    return None


def manifest_plan_artifact(repo: Path, phase: str, roadmap: Path | None = None) -> tuple[Path | None, dict[str, object] | None]:
    if _phase_manifest_disabled():
        return None, None
    phase_upper = phase.upper()
    candidates: list[tuple[object, Path]] = []
    for entry in _phase_manifest_entries(repo):
        if str(entry.phase_alias or "").upper() != phase_upper:
            continue
        if entry.status == "orphaned":
            continue
        plan = repo / entry.file
        if not plan.exists():
            return None, {
                "source": "manifest",
                "phase": phase_upper,
                "status": entry.status,
                "reason": "manifest_plan_file_missing",
                "file": entry.file,
                "slug": entry.slug,
            }
        if roadmap is not None:
            roadmap_ref = entry.roadmap_ref.file if entry.roadmap_ref else None
            if not isinstance(roadmap_ref, str) or normalize_roadmap_ref(roadmap_ref) != roadmap_repo_relative_path(repo, roadmap):
                continue
            if not plan_matches_roadmap(repo, plan, roadmap, phase):
                continue
        candidates.append((entry.updated_at, plan.resolve()))
    if not candidates:
        return None, None
    candidates.sort(key=lambda item: str(item[0]))
    manifest_plan = candidates[-1][1]
    regex_plan = _regex_plan_artifact(repo, phase, roadmap=roadmap)
    if regex_plan is not None and regex_plan.resolve() != manifest_plan.resolve():
        return manifest_plan, {
            "source": "manifest",
            "phase": phase_upper,
            "status": "conflict",
            "reason": "manifest_regex_plan_conflict",
            "manifest_file": str(manifest_plan.relative_to(repo.resolve())),
            "regex_file": str(regex_plan.relative_to(repo.resolve())),
        }
    return manifest_plan, None


def _regex_plan_artifact(repo: Path, phase: str, roadmap: Path | None = None) -> Path | None:
    if roadmap is not None:
        m = re.fullmatch(r"phase-plans-(v[\w.-]+)\.md", roadmap.name)
        if m:
            version = m.group(1)
            expected = repo / "plans" / f"phase-plan-{version}-{phase}.md"
            if expected.is_file() and plan_matches_roadmap(repo, expected, roadmap, phase):
                return expected.resolve()
    phase_lower = phase.lower()
    for plan in sorted((repo / "plans").glob("phase-plan-v*-*.md")):
        match = PLAN_RE.search(plan.name)
        if not match or match.group(2).lower() != phase_lower:
            continue
        if roadmap is not None and not plan_matches_roadmap(repo, plan, roadmap, phase):
            continue
        return plan.resolve()
    return None


def _phase_manifest_disabled() -> bool:
    return os.environ.get("PHASE_LOOP_MANIFEST_DISABLED") == "1"


def _discovery_allow_completed() -> bool:
    """One-release escape hatch (LEGACY / CLEANSHIP P7).

    By default ``manifest_backed_roadmap`` skips ``status == "completed"`` entries so
    a bare run never silently auto-selects a finished roadmap. Setting
    ``PHASE_LOOP_DISCOVERY_ALLOW_COMPLETED=1`` restores the pre-change behavior for
    one release (completed entries are candidates again). Genuine resumption never
    needed this hatch — the state-file ladder (``active_state_roadmap``) precedes the
    manifest branch in ``select_roadmap``."""
    return os.environ.get("PHASE_LOOP_DISCOVERY_ALLOW_COMPLETED") == "1"


def _phase_manifest_entries(repo: Path) -> tuple[object, ...]:
    # agent-harness#164 (IF-0-MANIFEST-1): consume the manifest PER-ENTRY. A
    # structural failure (unparseable / bad schema / plans-not-array) hides the
    # whole manifest, but a single stale/renamed/missing/parse-hostile entry is
    # skipped (treated orphaned) instead of silently degrading ALL entries to
    # regex discovery. `valid_phase_entries` materializes only the valid rows,
    # tolerating an unparseable sibling; the skipped entry's operator signal
    # (manifest_plan_file_missing) is emitted independently by
    # reconcile._reconcile_plan_manifest.
    try:
        from .plan_manifest import valid_phase_entries
    except Exception:
        return ()
    manifest_path = repo / "plans" / "manifest.json"
    if not manifest_path.exists():
        return ()
    entries = valid_phase_entries(manifest_path)
    return entries if entries is not None else ()


def plan_is_stale(plan: Path, roadmap: Path) -> bool:
    repo = plan.resolve().parents[1] if plan.parent.name == "plans" else plan.parent
    return not plan_matches_roadmap(repo, plan, roadmap)


def plan_metadata(plan: Path) -> dict[str, str]:
    try:
        return parse_frontmatter(plan.read_text())
    except OSError:
        return {}


def roadmap_fingerprint(roadmap: Path) -> str:
    return roadmap_sha256(roadmap)


def _is_windows_repo_path(repo: PurePath) -> bool:
    if isinstance(repo, PureWindowsPath):
        return True
    if isinstance(repo, PurePosixPath):
        return False
    return os.name == "nt"


def is_windows_drive_relative_or_root_only(ref: str, *, windows_repo: bool = False) -> bool:
    """True for Windows drive-relative (``C:foo``) or root-only (``\\foo``, or ``/foo`` on Windows repos).

    Fully qualified POSIX absolute paths (``/abs/roadmap.md`` on POSIX repos), Windows
    drive-absolute paths (``C:\\shared\\roadmap.md``, ``C:/shared/roadmap.md``), UNC paths
    (``\\\\server\\share\\roadmap.md``, ``//server/share/roadmap.md``), and relative
    references return False.
    """
    if not ref:
        return False
    wp = PureWindowsPath(ref)
    if wp.drive and not wp.root and not wp.is_absolute():
        return True
    if ref.startswith("\\") and not ref.startswith("\\\\"):
        return True
    if windows_repo and ref.startswith("/") and not ref.startswith("//"):
        return True
    return False


def _is_windows_anchored_or_drive_ref(ref: str) -> bool:
    """True if ``ref`` is absolute, rooted, or drive-qualified on POSIX or Windows."""
    if not ref:
        return False
    if ref.startswith(("/", "\\")):
        return True
    wp = PureWindowsPath(ref)
    if wp.is_absolute() or bool(wp.drive) or bool(wp.root):
        return True
    return PurePosixPath(ref).is_absolute()


def normalize_roadmap_ref(ref: str) -> str:
    """Normalize legacy Windows relative path separators to POSIX forward slashes.

    Absolute, rooted, and drive-qualified references (including Windows drive-relative
    ``C:foo`` and root-only ``\\foo``) are returned unchanged. Leading ``./`` segments
    and ``..`` segments are intentionally not stripped or collapsed.
    """
    if not ref or _is_windows_anchored_or_drive_ref(ref):
        return ref
    return ref.replace("\\", "/")


def roadmap_repo_relative_path(repo: Path, roadmap: Path) -> str:
    return _relative_repo_path(repo, roadmap)


def plan_matches_roadmap(repo: Path, plan: Path, roadmap: Path, phase: str | None = None) -> bool:
    return plan_artifact_diagnostic(repo, plan, roadmap, phase) is None


def plan_artifact_diagnostic(repo: Path, plan: Path, roadmap: Path, phase: str | None = None) -> str | None:
    metadata = plan_metadata(plan)
    if metadata.get("phase_loop_plan_version") != "1":
        return "missing_or_invalid_phase_loop_plan_version"
    if phase is not None and metadata.get("phase", "").upper() != phase.upper():
        return "mismatched_phase"
    raw_roadmap = metadata.get("roadmap")
    if not isinstance(raw_roadmap, str) or normalize_roadmap_ref(raw_roadmap) != roadmap_repo_relative_path(repo, roadmap):
        return "mismatched_roadmap_path"
    try:
        if metadata.get("roadmap_sha256") != roadmap_fingerprint(roadmap):
            return "mismatched_roadmap_sha256"
    except OSError:
        return "roadmap_unreadable"
    pipeline_diagnostic = pipeline_plan_metadata_diagnostic(repo, plan, roadmap=roadmap)
    if pipeline_diagnostic is not None:
        return f"pipeline_metadata:{pipeline_diagnostic.kind}"
    return None


def parse_pipeline_plan_metadata(plan_or_frontmatter: Path | dict[str, str]) -> PipelinePlanMetadata:
    metadata = plan_metadata(plan_or_frontmatter) if isinstance(plan_or_frontmatter, Path) else dict(plan_or_frontmatter)
    return PipelinePlanMetadata(
        source_bundle=metadata.get("source_bundle") or None,
        source_bundle_sha256=metadata.get("source_bundle_sha256") or None,
        pipeline_phase_id=metadata.get("pipeline_phase_id") or None,
        pipeline_mode=metadata.get("pipeline_mode") or None,
    )


def pipeline_plan_metadata_diagnostic(
    repo: Path,
    plan: Path,
    *,
    pipeline_required: bool = False,
    roadmap: Path | None = None,
) -> PipelineMetadataDiagnostic | None:
    try:
        metadata = parse_pipeline_plan_metadata(plan)
    except ValueError as exc:
        return PipelineMetadataDiagnostic(kind="invalid_pipeline_mode", message=str(exc))

    if not pipeline_required and not metadata.required:
        return None
    if not metadata.source_bundle:
        return PipelineMetadataDiagnostic(
            kind="missing_source_bundle",
            message="pipeline-required plan is missing source_bundle frontmatter",
            metadata=metadata,
        )
    if not metadata.source_bundle_sha256:
        return PipelineMetadataDiagnostic(
            kind="missing_source_bundle_sha256",
            message="pipeline-required plan is missing source_bundle_sha256 frontmatter",
            metadata=metadata,
        )

    source_bundle = Path(metadata.source_bundle).expanduser()
    if not source_bundle.is_absolute():
        source_bundle = repo / source_bundle
    if not source_bundle.exists():
        return PipelineMetadataDiagnostic(
            kind="missing_source_bundle_file",
            message="pipeline-required source_bundle does not exist",
            metadata=metadata,
            expected_sha256=metadata.source_bundle_sha256,
        )
    try:
        actual_sha256 = hashlib.sha256(source_bundle.read_bytes()).hexdigest()
    except OSError as exc:  # a folder, or no permission
        return PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message=f"Pipeline source bundle cannot be read: {exc.strerror}",
            metadata=metadata,
            expected_sha256=metadata.source_bundle_sha256,
        )
    if actual_sha256 != metadata.source_bundle_sha256:
        return PipelineMetadataDiagnostic(
            kind="mismatched_source_bundle_sha256",
            message="pipeline-required source_bundle_sha256 does not match the source bundle file",
            metadata=metadata,
            expected_sha256=metadata.source_bundle_sha256,
            actual_sha256=actual_sha256,
        )
    bundle_diagnostic = phase_source_bundle_diagnostic(
        repo,
        source_bundle,
        roadmap=roadmap,
        pipeline_mode=metadata.pipeline_mode,
    )
    if bundle_diagnostic is not None:
        return bundle_diagnostic
    return None


def pipeline_execution_plan_diagnostic(
    repo: Path,
    plan: Path,
    *,
    phase: str | None = None,
    roadmap: Path | None = None,
    pipeline_mode: str | None = None,
) -> PipelineMetadataDiagnostic | None:
    """``pipeline_mode`` is the run's own mode. A ``pipeline_required`` run holds the bundle
    that the plan names to that mode, whatever mode the plan records."""
    try:
        metadata = parse_pipeline_plan_metadata(plan)
    except ValueError as exc:
        return PipelineMetadataDiagnostic(kind="invalid_pipeline_mode", message=str(exc))

    if metadata.empty:
        return None
    if not metadata.source_bundle:
        return PipelineMetadataDiagnostic(
            kind="missing_source_bundle",
            message="Pipeline-aware execution plan is missing source_bundle frontmatter",
            metadata=metadata,
        )
    if not metadata.source_bundle_sha256:
        return PipelineMetadataDiagnostic(
            kind="missing_source_bundle_sha256",
            message="Pipeline-aware execution plan is missing source_bundle_sha256 frontmatter",
            metadata=metadata,
        )

    source_bundle = _resolve_bundle_path(repo, metadata.source_bundle)
    if not source_bundle.exists():
        return PipelineMetadataDiagnostic(
            kind="missing_source_bundle_file",
            message="Pipeline-aware execution source_bundle does not exist",
            metadata=metadata,
            expected_sha256=metadata.source_bundle_sha256,
        )
    bundle_diagnostic = phase_source_bundle_diagnostic(
        repo,
        source_bundle,
        phase=phase,
        roadmap=roadmap,
        pipeline_mode=pipeline_mode if pipeline_mode == "pipeline_required" else metadata.pipeline_mode,
    )
    if bundle_diagnostic is not None and bundle_diagnostic.kind == "mismatched_roadmap_sha256":
        return bundle_diagnostic  # also if the file is no longer the one the plan recorded
    try:
        actual_sha256 = hashlib.sha256(source_bundle.read_bytes()).hexdigest()
    except OSError as exc:  # a folder, or no permission
        return PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message=f"Pipeline source bundle cannot be read: {exc.strerror}",
            metadata=metadata,
            expected_sha256=metadata.source_bundle_sha256,
        )
    if actual_sha256 != metadata.source_bundle_sha256:
        return PipelineMetadataDiagnostic(
            kind="mismatched_source_bundle_sha256",
            message="Pipeline-aware execution source_bundle_sha256 does not match the source bundle file",
            metadata=metadata,
            expected_sha256=metadata.source_bundle_sha256,
            actual_sha256=actual_sha256,
        )
    return bundle_diagnostic


def pipeline_execution_blocker(diagnostic: PipelineMetadataDiagnostic) -> dict[str, object]:
    return {
        "human_required": diagnostic.human_required,
        "blocker_class": diagnostic.blocker_class,
        "blocker_summary": f"Pipeline execution freshness validation failed: {diagnostic.kind}. {diagnostic.message}",
        "required_human_inputs": (),
        "access_attempts": (),
    }


def load_execution_phase_source_bundle(
    repo: Path,
    plan: Path,
    *,
    phase: str | None = None,
    roadmap: Path | None = None,
    limits_only: bool = False,
) -> PhaseSourceBundle | None:
    """``limits_only``: as below, but the file must still be the one that the plan records."""
    try:
        metadata = parse_pipeline_plan_metadata(plan)
    except ValueError:
        return None
    if metadata.empty or not metadata.source_bundle:
        return None
    bundle = load_phase_source_bundle(
        repo,
        metadata.source_bundle,
        phase=phase,
        roadmap=roadmap,
        pipeline_mode=metadata.pipeline_mode,
        limits_only=limits_only,
    )
    if limits_only and bundle is not None and bundle.sha256 != metadata.source_bundle_sha256:
        return None
    return bundle


def load_phase_source_bundle(
    repo: Path,
    bundle_path: str | Path | None,
    *,
    phase: str | None = None,
    roadmap: Path | None = None,
    pipeline_mode: str | None = None,
    limits_only: bool = False,
) -> PhaseSourceBundle | None:
    """``limits_only``: for the write limits of a phase that has started. Its own work may have
    changed protected files, so those are not compared."""
    bundle, diagnostic = _read_phase_source_bundle(
        repo,
        bundle_path,
        phase=phase,
        roadmap=roadmap,
        pipeline_mode=pipeline_mode,
        protected_files=not limits_only,
    )
    return None if diagnostic is not None else bundle


def phase_source_bundle_diagnostic(
    repo: Path,
    bundle_path: str | Path | None,
    *,
    phase: str | None = None,
    roadmap: Path | None = None,
    pipeline_mode: str | None = None,
) -> PipelineMetadataDiagnostic | None:
    _bundle, diagnostic = _read_phase_source_bundle(
        repo,
        bundle_path,
        phase=phase,
        roadmap=roadmap,
        pipeline_mode=pipeline_mode,
    )
    return diagnostic


def _path_for_a_message(repo: Path, value: object) -> object:
    """Without this computer's folders: a closeout with an absolute path is refused."""
    if not isinstance(value, str) or not Path(value).is_absolute():
        return value
    try:
        return Path(value).resolve().relative_to(repo.resolve()).as_posix()
    except (OSError, ValueError):
        return f".../{Path(value).name}"


def _read_phase_source_bundle(
    repo: Path,
    bundle_path: str | Path | None,
    *,
    phase: str | None,
    roadmap: Path | None,
    pipeline_mode: str | None,
    protected_files: bool = True,
) -> tuple[PhaseSourceBundle | None, PipelineMetadataDiagnostic | None]:
    try:
        mode = pipeline_mode or ("pipeline_optional" if bundle_path else "standalone")
        PipelinePlanMetadata(pipeline_mode=mode)
    except ValueError as exc:
        return None, PipelineMetadataDiagnostic(kind="invalid_pipeline_mode", message=str(exc))

    if not bundle_path:
        if mode == "pipeline_required":
            return None, PipelineMetadataDiagnostic(
                kind="missing_source_bundle",
                message="pipeline-required planning run is missing a source bundle",
                metadata=PipelinePlanMetadata(pipeline_mode=mode),
            )
        return None, None

    source_bundle = _resolve_bundle_path(repo, bundle_path)
    metadata = PipelinePlanMetadata(source_bundle=_relative_repo_path(repo, source_bundle), pipeline_mode=mode)
    if not source_bundle.exists():
        return None, PipelineMetadataDiagnostic(
            kind="missing_source_bundle_file",
            message="Pipeline source bundle does not exist",
            metadata=metadata,
        )
    try:
        raw = source_bundle.read_bytes()
        data = _loads_strict_json(raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message=f"Pipeline source bundle is not valid JSON: {exc}",
            metadata=metadata,
        )
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if not isinstance(data, dict):
        return None, PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message="Pipeline source bundle root must be an object",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )
    if data.get("schema") != PHASE_SOURCE_BUNDLE_SCHEMA:
        return None, PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message=f"Pipeline source bundle schema must be {PHASE_SOURCE_BUNDLE_SCHEMA}",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )

    required = ("phase", "roadmap", "protected_sources", "delegated_write_policy", "source_files", "artifact_target_root", "freshness")
    missing = [field for field in required if field not in data]
    if missing:
        return None, PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message=f"Pipeline source bundle is missing required fields: {', '.join(missing)}",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )

    phase_data = data.get("phase")
    roadmap_data = data.get("roadmap")
    protected_data = data.get("protected_sources")
    if not isinstance(phase_data, dict) or not isinstance(roadmap_data, dict) or not isinstance(protected_data, dict):
        return None, PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message="Pipeline source bundle phase, roadmap, and protected_sources fields must be objects",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )
    phase_missing = [field for field in ("phase_id", "phase_alias", "phase_plan_path") if not phase_data.get(field)]
    roadmap_missing = [field for field in ("path", "sha256") if not roadmap_data.get(field)]
    if phase_missing or roadmap_missing:
        missing_text = ", ".join([*(f"phase.{field}" for field in phase_missing), *(f"roadmap.{field}" for field in roadmap_missing)])
        return None, PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message=f"Pipeline source bundle is missing required nested fields: {missing_text}",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )

    if metadata.required and roadmap is not None and protected_files:
        # First, so that no other problem of the bundle hides this one from a repair or a work unit.
        # By content: a renamed or moved roadmap keeps its bundle, an amended one needs a new bundle.
        selected_sha256 = roadmap_fingerprint(roadmap) if roadmap.is_file() else None
        if roadmap_data["sha256"] != selected_sha256:
            return None, PipelineMetadataDiagnostic(
                kind="mismatched_roadmap_sha256",
                message=(
                    "Pipeline source bundle was made for another roadmap, or for another version of the selected "
                    f"one. It names {_path_for_a_message(repo, roadmap_data['path'])!r} with sha256 {roadmap_data['sha256']!r}; the selected "
                    f"roadmap has {selected_sha256}"
                ),
                metadata=metadata,
                actual_sha256=actual_sha256,
            )

    freshness = data.get("freshness") if isinstance(data.get("freshness"), dict) else {}
    expected_bundle_hash = freshness.get("source_bundle_hash")
    if isinstance(expected_bundle_hash, str) and _looks_like_sha256(expected_bundle_hash) and expected_bundle_hash != actual_sha256:
        return None, PipelineMetadataDiagnostic(
            kind="mismatched_source_bundle_sha256",
            message="Pipeline source bundle freshness.source_bundle_hash does not match the source bundle file",
            metadata=metadata,
            expected_sha256=expected_bundle_hash,
            actual_sha256=actual_sha256,
        )

    phase_id = str(phase_data["phase_id"])
    phase_alias = str(phase_data["phase_alias"])
    if _phase_is_unknown(repo, roadmap, roadmap_data, phase, phase_id, phase_alias):
        return None, PipelineMetadataDiagnostic(
            kind="unknown_phase_id",
            message=f"Pipeline source bundle phase does not match the selected roadmap phase: {phase_id}/{phase_alias}",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )

    protected_entries = protected_data.get("entries")
    if not isinstance(protected_entries, list) or not protected_entries:
        return None, PipelineMetadataDiagnostic(
            kind="missing_protected_source_entries",
            message="Pipeline source bundle protected_sources.entries must contain at least one entry",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )
    require_roles = bool(protected_data.get("requires_roles") or protected_data.get("role_required"))
    protected_sources: list[PipelineProtectedSource] = []
    for entry in protected_entries:
        if not isinstance(entry, dict):
            return None, PipelineMetadataDiagnostic(
                kind="malformed_source_bundle",
                message="Pipeline source bundle protected source entries must be objects",
                metadata=metadata,
                actual_sha256=actual_sha256,
            )
        if require_roles and not entry.get("role"):
            return None, PipelineMetadataDiagnostic(
                kind="malformed_source_bundle",
                message="Pipeline source bundle requires adoption-sensitive protected source role metadata",
                metadata=metadata,
                actual_sha256=actual_sha256,
            )
        try:
            protected_source = PipelineProtectedSource(
                path=str(entry.get("path", "")),
                category=str(entry.get("category", "")),
                sha256=str(entry["sha256"]) if entry.get("sha256") is not None else None,
                role=str(entry["role"]) if entry.get("role") is not None else None,
                # PSCAT-PL: accept the optional free-form producer subtype.
                subtype=str(entry["subtype"]) if entry.get("subtype") is not None else None,
            )
        except ValueError as exc:
            return None, PipelineMetadataDiagnostic(
                kind="malformed_source_bundle",
                message=f"Pipeline source bundle has invalid protected source entry: {exc}",
                metadata=metadata,
                actual_sha256=actual_sha256,
            )
        if require_roles and protected_source.role not in PIPELINE_PROTECTED_SOURCE_ROLES:
            return None, PipelineMetadataDiagnostic(
                kind="malformed_source_bundle",
                message="Pipeline source bundle requires adoption-sensitive protected source role metadata",
                metadata=metadata,
                actual_sha256=actual_sha256,
            )
        protected_diagnostic = (
            _protected_source_file_diagnostic(repo, protected_source, metadata, actual_sha256) if protected_files else None
        )
        if protected_diagnostic is not None:
            return None, protected_diagnostic
        protected_sources.append(protected_source)

    source_files = data.get("source_files")
    if not isinstance(source_files, list):
        return None, PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message="Pipeline source bundle source_files must be a list",
            metadata=metadata,
            actual_sha256=actual_sha256,
        )

    bundle = PhaseSourceBundle(
        path=_relative_repo_path(repo, source_bundle),
        sha256=actual_sha256,
        phase_id=phase_id,
        phase_alias=phase_alias,
        phase_plan_path=str(phase_data["phase_plan_path"]),
        roadmap_path=str(roadmap_data["path"]),
        roadmap_sha256=str(roadmap_data["sha256"]),
        protected_sources=tuple(protected_sources),
        delegated_write_policy=dict(data.get("delegated_write_policy") if isinstance(data.get("delegated_write_policy"), dict) else {}),
        source_files=tuple(item for item in source_files if isinstance(item, dict)),
        artifact_target_root=str(data.get("artifact_target_root") or ""),
        freshness=dict(freshness),
        pipeline_mode=mode if mode != "standalone" else "pipeline_optional",
    )
    return bundle, None


def _resolve_bundle_path(repo: Path, bundle_path: str | Path) -> Path:
    path = Path(bundle_path).expanduser()
    if not path.is_absolute():
        path = repo / path
    return path.resolve()


def _looks_like_sha256(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F]{64}", value.strip()))


def _phase_is_unknown(
    repo: Path,
    roadmap: Path | None,
    roadmap_data: dict[str, Any],
    selected_phase: str | None,
    phase_id: str,
    phase_alias: str,
) -> bool:
    candidates = {phase_id.upper(), phase_alias.upper()}
    if selected_phase:
        return selected_phase.upper() not in candidates
    roadmap_path = roadmap
    if roadmap_path is None:
        raw_roadmap = roadmap_data.get("path")
        if isinstance(raw_roadmap, str) and raw_roadmap:
            roadmap_path = Path(raw_roadmap).expanduser()
            if not roadmap_path.is_absolute():
                roadmap_path = repo / roadmap_path
    if roadmap_path is None or not roadmap_path.exists():
        return False
    aliases = {alias.upper() for alias in parse_roadmap_phases(roadmap_path)}
    return not bool(candidates & aliases)


def _protected_source_file_diagnostic(
    repo: Path,
    source: PipelineProtectedSource,
    metadata: PipelinePlanMetadata,
    bundle_sha256: str,
) -> PipelineMetadataDiagnostic | None:
    source_path = Path(source.path).expanduser()
    if not source_path.is_absolute():
        source_path = repo / source_path
    if not source_path.exists():
        return PipelineMetadataDiagnostic(
            kind="missing_protected_source_file",
            message=f"Pipeline protected source does not exist: {_path_for_a_message(repo, source.path)}",
            metadata=metadata,
            actual_sha256=bundle_sha256,
        )
    if source.sha256 and _looks_like_sha256(source.sha256):
        if not source_path.is_file():
            return PipelineMetadataDiagnostic(
                kind="missing_protected_source_file",
                message=f"Pipeline protected source is not a file any more: {_path_for_a_message(repo, source.path)}",
                metadata=metadata,
                actual_sha256=bundle_sha256,
            )
        actual = hashlib.sha256(source_path.read_bytes()).hexdigest()
        if actual != source.sha256:
            return PipelineMetadataDiagnostic(
                kind="mismatched_protected_source_sha256",
                message=f"Pipeline protected source sha256 does not match: {_path_for_a_message(repo, source.path)}",
                metadata=metadata,
                expected_sha256=source.sha256,
                actual_sha256=actual,
            )
    elif metadata.required and source_path.is_file():
        return PipelineMetadataDiagnostic(
            kind="malformed_source_bundle",
            message=f"Pipeline protected source needs a bare SHA-256 digest (64 hexadecimal digits): {_path_for_a_message(repo, source.path)}",
            metadata=metadata,
            actual_sha256=bundle_sha256,
        )
    return None


def parse_plan_ownership(repo: Path, roadmap: Path, plan: Path | None) -> PlanOwnership:
    # plans/manifest.json is written by the runtime's own skill bundle and read
    # back for plan discovery in every repo, so the closeout classifier must
    # treat it as a control path (phase-owned) rather than an unowned dirty file.
    runtime_control = ("plans/manifest.json",)
    control_paths = (_relative_repo_path(repo, roadmap), *runtime_control)
    if plan is None:
        return PlanOwnership(owned_patterns=(), control_paths=control_paths, valid=False, errors=("missing_plan_artifact",))

    control_paths = (_relative_repo_path(repo, roadmap), _relative_repo_path(repo, plan), *runtime_control)
    try:
        text = plan.read_text(encoding="utf-8")
    except OSError:
        return PlanOwnership(owned_patterns=(), control_paths=control_paths, valid=False, errors=("plan_unreadable",))

    from .plan_ir import parse_phase_plan_ir

    lane_ir = parse_phase_plan_ir(plan)
    if lane_ir.lanes:
        errors = []
        for diagnostic in lane_ir.diagnostics:
            if diagnostic.kind in {"missing_owned_files", "malformed_owned_files"}:
                errors.append(f"{diagnostic.kind}:{diagnostic.details.get('heading', diagnostic.lane_id or 'plan')}")
            else:
                errors.append(f"{diagnostic.kind}:{diagnostic.lane_id or 'plan'}")
        return PlanOwnership(
            owned_patterns=tuple(
                dict.fromkeys(
                    pattern
                    for lane in lane_ir.lanes
                    if not lane.read_only
                    for pattern in lane.owned_files
                )
            ),
            control_paths=control_paths,
            valid=lane_ir.valid,
            errors=tuple(errors),
        )

    lane_starts = list(LANE_SECTION_RE.finditer(text))
    if not lane_starts:
        return PlanOwnership(owned_patterns=(), control_paths=control_paths, valid=False, errors=("missing_lane_sections",))

    owned_patterns: list[str] = []
    errors: list[str] = []
    for index, lane_start in enumerate(lane_starts):
        end = lane_starts[index + 1].start() if index + 1 < len(lane_starts) else len(text)
        section = text[lane_start.start() : end]
        raw = _owned_files_text(section)
        if raw is None:
            errors.append(f"missing_owned_files:{lane_start.group(0).strip()}")
            continue
        normalized = raw.strip("`").strip().lower()
        if normalized.startswith("none") or normalized.startswith("(none"):
            continue
        entries = [item.strip() for item in re.findall(r"`([^`]+)`", raw)]
        if not entries:
            errors.append(f"malformed_owned_files:{lane_start.group(0).strip()}")
            continue
        for entry in entries:
            if entry:
                owned_patterns.append(entry)

    return PlanOwnership(
        owned_patterns=tuple(dict.fromkeys(owned_patterns)),
        control_paths=control_paths,
        valid=not errors,
        errors=tuple(errors),
    )


# --- v45 FOUND: cross-phase scheduling, ownership, and reconciliation ----------
# Frozen contracts for runner hardening (IF-0-FOUND-1..4). These are pure
# functions plus the no-op reconcile hook; the runner main-loop wiring that
# consumes select_ready_phase_wave lands in v45 Phase 3 (SCHED).


def phase_owned_files(repo: Path, roadmap: Path, alias: str) -> tuple[str, ...]:
    """IF-0-FOUND-2. Owned-file patterns a phase declares across its plan's
    writer lanes. Returns ``()`` when the phase is unplanned (no plan artifact)
    or genuinely owns nothing — the same empty-owned condition that makes a
    verified plan ``is_control_only``. Ownership is sourced from the resolved
    plan artifact via :func:`parse_plan_ownership`; roadmaps carry no lane
    ownership, so an unplanned phase is correctly empty-owned here."""
    plan = find_plan_artifact(repo, alias, roadmap)
    return parse_plan_ownership(repo, roadmap, plan).owned_patterns


def compute_ready_phases(
    roadmap: Path,
    classifications: dict[str, str],
    completed: set[str],
) -> tuple[str, ...]:
    """IF-0-FOUND-3. Roadmap phases whose ``**Depends on**`` aliases are all in
    ``completed`` and whose own status in ``classifications`` is neither
    ``complete`` nor ``blocked``. Order follows the roadmap's phase order."""
    from .roadmap_lint import _extract_phases

    try:
        text = roadmap.read_text(encoding="utf-8")
    except OSError:
        return ()
    ready: list[str] = []
    for phase in _extract_phases(text):
        if classifications.get(phase.alias) in {"complete", "blocked"}:
            continue
        if all(dependency in completed for dependency in phase.depends_on):
            ready.append(phase.alias)
    return tuple(ready)


def select_ready_phase_wave(
    waves: tuple[tuple[str, ...], ...],
    classifications: dict[str, str],
    mode: str,
) -> tuple[str, ...]:
    """IF-0-FOUND-1. Given precomputed topological ``waves`` of phase aliases,
    return the aliases to dispatch next, skipping any already ``complete`` or
    ``blocked``. ``off``/``serialized`` return at most one alias (today's
    one-phase-at-a-time behavior); ``concurrent`` returns the full ready wave.
    Selects from the first wave that still has ready phases."""
    for wave in waves:
        ready = tuple(
            alias
            for alias in wave
            if classifications.get(alias) not in {"complete", "blocked"}
        )
        if not ready:
            continue
        return ready if mode == "concurrent" else ready[:1]
    return ()


def validate_concurrent_phase_ownership(
    repo: Path,
    roadmap: Path,
    aliases: tuple[str, ...],
) -> tuple[LaneIRDiagnostic, ...]:
    """IF-0-FOUND-2. Phase-level analog of
    ``lane_scheduler.validate_concurrent_lane_ownership``: emit an
    ``overlapping_write_ownership`` diagnostic for any pair of phases in
    ``aliases`` whose declared owned files overlap, which would make them unsafe
    to execute concurrently."""
    owned = {alias: phase_owned_files(repo, roadmap, alias) for alias in aliases}
    diagnostics: list[LaneIRDiagnostic] = []
    ordered = list(aliases)
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            if _lane_patterns_overlap(owned[left], owned[right]):
                diagnostics.append(
                    LaneIRDiagnostic(
                        kind="overlapping_write_ownership",
                        lane_id=right,
                        message=(
                            f"phases {left} and {right} cannot run concurrently "
                            "with overlapping owned files"
                        ),
                        details={"left": left, "right": right},
                    )
                )
    return tuple(diagnostics)


def reconcile_against_git_reality(
    repo: Path,
    roadmap: Path,
    classifications: dict[str, str],
) -> dict[str, str]:
    """IF-0-RECONCILE-1. Promote a phase to ``complete`` when merged git history
    proves it was completed against a roadmap section byte-identical to the
    current one (the roadmap was renamed/advanced, not the phase edited) AND the
    phase's own work still exists at HEAD.

    Conservative by construction (criterion 4 dominates criterion 3): only
    ``unplanned`` phases are candidates, the function never demotes, and any
    uncertainty — no completion-trailer commit, an *edited* section, or owned
    work that was reverted/modified since closeout — leaves the classification
    untouched so a phase that really needs to run is never falsely marked done.

    Gated behind ``PHASE_LOOP_RECONCILE_GIT_REALITY`` (default off → identity
    no-op), the safe cutover point for landing on the live runtime."""
    if not reconcile_git_reality_enabled():
        return dict(classifications)
    result = dict(classifications)
    for alias, status in classifications.items():
        if status != "unplanned":
            continue
        if _phase_complete_in_git_reality(repo, roadmap, alias):
            result[alias] = "complete"
    return result


def _phase_complete_in_git_reality(repo: Path, roadmap: Path, alias: str) -> bool:
    """Shared predicate for both ``reconcile_against_git_reality`` and
    ``classify_phase`` (single source of truth — the two entry points cannot
    drift into different safety postures).

    True when HEAD-reachable history holds a completion commit for ``alias``
    whose (1) ``Terminal-Status`` parsed trailer is ``complete`` and ``Plan``
    trailer resolves to ``alias``, (2) roadmap section is byte-identical
    (``phase_sha256``) to the current roadmap's (rename, not edit), and (3) every
    owned file from that plan is unchanged between the completion commit and HEAD
    (the work still exists — a later revert/modify makes the diff non-empty)."""
    if not reconcile_git_reality_enabled():
        return False
    current_sha = phase_sha256(roadmap, alias)
    if current_sha is None:
        return False
    alias_upper = alias.upper()
    # Extract the Plan / Terminal-Status values with git's OWN trailer parser
    # (`%(trailers:key=...,valueonly)`), not a body scan — so a commit whose prose
    # merely mentions "Terminal-Status: complete" cannot forge a completion (B2).
    # Records: <sha> US <plan-values> US <status-values> RS; multi-valued trailers
    # are GS-separated (paths/statuses never contain these control bytes).
    log = _git(
        repo,
        "log",
        "--format=%H%x1f%(trailers:key=Plan,valueonly,separator=%x1d)"
        "%x1f%(trailers:key=Terminal-Status,valueonly,separator=%x1d)%x1e",
    )
    if not log:
        return False
    for record in log.split("\x1e"):
        parts = record.split("\x1f")
        if len(parts) != 3:
            continue
        commit = parts[0].strip()
        if not commit:
            continue
        statuses = {value.strip() for value in parts[2].split("\x1d") if value.strip()}
        if "complete" not in statuses:
            continue
        plan_rel = next((value.strip() for value in parts[1].split("\x1d") if value.strip()), "")
        if not plan_rel or not _plan_rel_matches_alias(plan_rel, alias_upper):
            continue
        historical_sha = _historical_phase_sha256(repo, commit, plan_rel, alias)
        if historical_sha is None or historical_sha != current_sha:
            continue
        # B1: the work must still exist at HEAD, not merely have existed once.
        if not _owned_work_persists_to_head(repo, commit, plan_rel, roadmap):
            continue
        return True
    return False


def _plan_rel_matches_alias(plan_rel: str, alias_upper: str) -> bool:
    match = PLAN_RE.search(plan_rel)
    return bool(match and match.group(2).upper() == alias_upper)


def _historical_phase_sha256(repo: Path, commit: str, plan_rel: str, alias: str) -> str | None:
    """Recompute the phase-section sha256 from the roadmap as it stood at the
    completion commit, so a rename (new filename, identical section) matches while
    an edit (changed section) does not."""
    plan_text = _git_show_blob(repo, commit, plan_rel)
    if not plan_text:
        return None
    roadmap_rel = parse_frontmatter(plan_text).get("roadmap")
    if not roadmap_rel:
        return None
    roadmap_text = _git_show_blob(repo, commit, roadmap_rel)
    if not roadmap_text:
        return None
    tmp = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
    try:
        tmp.write(roadmap_text)
        tmp.close()
        return phase_sha256(Path(tmp.name), alias)
    finally:
        os.unlink(tmp.name)


def _owned_work_persists_to_head(repo: Path, commit: str, plan_rel: str, roadmap: Path) -> bool:
    """True when every owned file declared in the plan at ``commit`` is unchanged
    between ``commit`` and HEAD. A reverted or rewritten owned file yields a
    non-empty diff → the work no longer matches the closeout → no promotion.

    Scope: the *phase's own* artifacts persisting, not global repo consistency (a
    reverted dependency owned by another phase is verification's concern). A
    control-only plan (no owned files) has no artifacts to revert and passes."""
    plan_text = _git_show_blob(repo, commit, plan_rel)
    if not plan_text:
        return False
    tmp = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
    try:
        tmp.write(plan_text)
        tmp.close()
        ownership = parse_plan_ownership(repo, roadmap, Path(tmp.name))
    finally:
        os.unlink(tmp.name)
    if not ownership.owned_patterns:
        # A *valid* control-only plan owns no files → nothing to revert → persists.
        # An *invalid*/unparseable plan (valid=False, empty owned) is genuinely
        # misconfigured and must NOT promote — is_control_only is False for it.
        return ownership.is_control_only
    # Resolve owned patterns to the EXACT files present in the completion commit's
    # tree using the codebase's OWN ownership matcher (globstar-aware), then diff
    # those literal paths. We cannot hand the glob patterns to git pathspec: git's
    # default pathspec mis-handles `**` (e.g. `dir/**/*.ext` matches neither the
    # file in `ls-tree` nor a deletion in `diff`), which would silently miss a
    # reverted file. Literal paths diff reliably — a reverted/deleted/modified
    # owned file yields rc=1 → no promotion.
    listed = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", commit],
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        return False
    exact = [
        line.strip()
        for line in listed.stdout.splitlines()
        if line.strip() and ownership.matches_dirty_output(line.strip())
    ]
    if not exact:
        # The plan declares owned files but none exist in the completion commit's
        # tree — the completion did not actually produce them → do not promote.
        return False
    proc = subprocess.run(
        ["git", "-C", str(repo), "diff", "--quiet", commit, "HEAD", "--", *exact],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def _git_show_blob(repo: Path, ref: str, rel_path: str) -> str | None:
    """``git show <ref>:<path>`` without ``_git``'s trailing-whitespace strip, so
    the recomputed ``phase_sha256`` matches the committed bytes exactly."""
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo), "show", f"{ref}:{rel_path}"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return None


def classify_phase_team_eligibility(repo: Path, roadmap: Path, plan: Path | None) -> PhaseTeamEligibility:
    ownership = parse_plan_ownership(repo, roadmap, plan)
    if plan is None:
        return PhaseTeamEligibility(
            allowed_execution_modes=("solo",),
            default_execution_mode="solo",
            eligible_for_native_team=False,
            has_disjoint_write_lanes=False,
            has_only_read_only_lanes=False,
            unmanaged_write_risk=True,
            reason="missing_phase_plan",
            invalid_reasons=("missing_phase_plan",),
        )
    from .plan_ir import parse_phase_plan_ir

    lane_ir = parse_phase_plan_ir(plan) if plan is not None else None
    if (
        lane_ir is not None
        and lane_ir.lanes
        and lane_ir.diagnostics
        and all(diagnostic.kind == "overlapping_write_ownership" for diagnostic in lane_ir.diagnostics)
    ):
        lanes = tuple(
            PlanLane(
                heading=lane.heading,
                owned_patterns=lane.owned_files,
                read_only=lane.read_only,
                text="",
            )
            for lane in lane_ir.lanes
        )
        write_lanes = [lane for lane in lanes if not lane.read_only]
        overlaps = _overlapping_lane_pairs(write_lanes)
        return PhaseTeamEligibility(
            allowed_execution_modes=("solo",),
            default_execution_mode="solo",
            eligible_for_native_team=False,
            has_disjoint_write_lanes=False,
            has_only_read_only_lanes=False,
            unmanaged_write_risk=True,
            reason="overlapping_owned_files",
            invalid_reasons=tuple(f"overlap:{left}<->{right}" for left, right in overlaps),
            lane_summaries=tuple(
                {
                    "heading": lane.heading,
                    "read_only": lane.read_only,
                    "owned_patterns": list(lane.owned_patterns),
                }
                for lane in lanes
            ),
        )

    if not ownership.valid:
        return PhaseTeamEligibility(
            allowed_execution_modes=("solo",),
            default_execution_mode="solo",
            eligible_for_native_team=False,
            has_disjoint_write_lanes=False,
            has_only_read_only_lanes=False,
            unmanaged_write_risk=True,
            reason="invalid_owned_files_contract",
            invalid_reasons=ownership.errors,
        )

    if lane_ir is not None and lane_ir.lanes:
        lanes = tuple(
            PlanLane(
                heading=lane.heading,
                owned_patterns=lane.owned_files,
                read_only=lane.read_only,
                text="",
            )
            for lane in lane_ir.lanes
        )
    else:
        lanes = _parse_plan_lanes(plan)
    if not lanes:
        return PhaseTeamEligibility(
            allowed_execution_modes=("solo",),
            default_execution_mode="solo",
            eligible_for_native_team=False,
            has_disjoint_write_lanes=False,
            has_only_read_only_lanes=False,
            unmanaged_write_risk=True,
            reason="missing_lane_sections",
            invalid_reasons=("missing_lane_sections",),
        )

    write_lanes = [lane for lane in lanes if not lane.read_only]
    read_only_lanes = [lane for lane in lanes if lane.read_only]
    overlaps = _overlapping_lane_pairs(write_lanes)
    unmanaged_write_risk = bool(overlaps)
    has_disjoint_write_lanes = bool(write_lanes) and not unmanaged_write_risk
    has_only_read_only_lanes = bool(lanes) and len(read_only_lanes) == len(lanes)
    eligible = has_only_read_only_lanes or has_disjoint_write_lanes
    allowed_modes = ("solo", "subagent", "agent_team") if eligible else ("solo",)
    reason = (
        "read_only_lanes_only"
        if has_only_read_only_lanes
        else "disjoint_write_lanes"
        if has_disjoint_write_lanes
        else "overlapping_owned_files"
    )
    invalid_reasons = tuple(f"overlap:{left}<->{right}" for left, right in overlaps)
    lane_summaries = tuple(
        {
            "heading": lane.heading,
            "read_only": lane.read_only,
            "owned_patterns": list(lane.owned_patterns),
        }
        for lane in lanes
    )
    return PhaseTeamEligibility(
        allowed_execution_modes=allowed_modes,
        default_execution_mode="solo",
        eligible_for_native_team=eligible,
        has_disjoint_write_lanes=has_disjoint_write_lanes,
        has_only_read_only_lanes=has_only_read_only_lanes,
        unmanaged_write_risk=unmanaged_write_risk,
        reason=reason,
        invalid_reasons=invalid_reasons,
        lane_summaries=lane_summaries,
    )


def _owned_files_text(section: str) -> str | None:
    lines = section.splitlines()
    for index, line in enumerate(lines):
        owned_match = re.match(r"^\s*(?:-\s+)?\*\*Owned files\*\*:\s*(.+?)\s*$", line, re.IGNORECASE)
        if not owned_match:
            continue
        parts = [owned_match.group(1).strip()]
        for continuation in lines[index + 1 :]:
            stripped = continuation.strip()
            if not stripped:
                break
            if re.match(r"^(?:-\s+)?\*\*[^*]+\*\*:", stripped) or stripped.startswith("#"):
                break
            if "`" not in stripped:
                break
            parts.append(stripped)
        return " ".join(parts)
    return None


def _parse_plan_lanes(plan: Path) -> tuple[PlanLane, ...]:
    try:
        text = plan.read_text(encoding="utf-8")
    except OSError:
        return ()
    lane_starts = list(LANE_SECTION_RE.finditer(text))
    lanes: list[PlanLane] = []
    for index, lane_start in enumerate(lane_starts):
        end = lane_starts[index + 1].start() if index + 1 < len(lane_starts) else len(text)
        section = text[lane_start.start() : end]
        raw = _owned_files_text(section)
        if raw is None:
            continue
        normalized = raw.strip().lower()
        if normalized.startswith("none"):
            lanes.append(
                PlanLane(
                    heading=lane_start.group(0).strip(),
                    owned_patterns=(),
                    read_only=True,
                    text=section,
                )
            )
            continue
        entries = tuple(item.strip() for item in re.findall(r"`([^`]+)`", raw) if item.strip())
        if not entries:
            continue
        lanes.append(
            PlanLane(
                heading=lane_start.group(0).strip(),
                owned_patterns=entries,
                read_only=False,
                text=section,
            )
        )
    return tuple(lanes)


def _overlapping_lane_pairs(lanes: list[PlanLane]) -> tuple[tuple[str, str], ...]:
    overlaps: list[tuple[str, str]] = []
    for index, left in enumerate(lanes):
        for right in lanes[index + 1 :]:
            if _lane_patterns_overlap(left.owned_patterns, right.owned_patterns):
                overlaps.append((left.heading, right.heading))
    return tuple(overlaps)


def _lane_patterns_overlap(left_patterns: tuple[str, ...], right_patterns: tuple[str, ...]) -> bool:
    for left in left_patterns:
        for right in right_patterns:
            if _patterns_overlap(left, right):
                return True
    return False


def _patterns_overlap(left: str, right: str) -> bool:
    if left == right:
        return True
    left_has_glob = _has_glob(left)
    right_has_glob = _has_glob(right)
    if not left_has_glob and fnmatchcase(left, right):
        return True
    if not right_has_glob and fnmatchcase(right, left):
        return True
    if left_has_glob and right_has_glob:
        left_prefix = _pattern_prefix(left)
        right_prefix = _pattern_prefix(right)
        return bool(left_prefix and right_prefix and (left_prefix.startswith(right_prefix) or right_prefix.startswith(left_prefix)))
    return False


def _owned_pattern_matches(repo_path: str, pattern: str) -> bool:
    if pattern.endswith("/"):
        return repo_path.startswith(pattern)
    if "*" not in pattern and "?" not in pattern:
        return False
    # agent-harness#218 defense-in-depth: a collapsed bare-directory dirty path
    # (ends "/") is owned when an owned glob targets files strictly inside it.
    # The runner/closeout expand collapsed dirs to member files (the primary
    # fix); this keeps the matcher correct if a caller forgets to expand.
    if repo_path.endswith("/") and pattern.startswith(repo_path):
        return True
    return fnmatchcase(repo_path, pattern)


def expanded_dirty_ownership_matches(ownership: PlanOwnership, repo_path: str) -> bool:
    if not _valid_relative_posix_path(repo_path):
        return False
    return any(_dirty_output_matches_owned_pattern(repo_path, pattern) for pattern in ownership.owned_patterns)


def _dirty_output_matches_owned_pattern(repo_path: str, pattern: str) -> bool:
    if not _valid_relative_posix_path(pattern):
        return False
    return _matches_test_or_fixture_sibling(repo_path, pattern) or _matches_vendor_module_test(repo_path, pattern)


def _valid_relative_posix_path(repo_path: str) -> bool:
    path = PurePosixPath(repo_path)
    return bool(repo_path) and not path.is_absolute() and ".." not in path.parts


def _matches_test_or_fixture_sibling(repo_path: str, pattern: str) -> bool:
    if pattern.endswith("/") or _has_glob(pattern):
        return False
    owned = PurePosixPath(pattern)
    target = PurePosixPath(repo_path)
    if not owned.suffix or target.parent.parent != owned.parent:
        return False
    if target.parent.name == "__tests__":
        return target.name in {f"{owned.stem}.test{owned.suffix}", f"{owned.stem}.spec{owned.suffix}"}
    if target.parent.name == "__fixtures__":
        return target.name.startswith(f"{owned.stem}.")
    return False


def _matches_vendor_module_test(repo_path: str, pattern: str) -> bool:
    owned = PurePosixPath(pattern)
    target = PurePosixPath(repo_path)
    if len(owned.parts) < 3 or owned.parts[0] != "vendor" or owned.parts[2] != "src":
        return False
    return (
        len(target.parts) == 4
        and target.parts[0] == "vendor"
        and target.parts[1] == owned.parts[1]
        and target.parts[2] == "tests"
        and target.parts[3].startswith("test_")
        and target.suffix == ".py"
    )


def _has_glob(pattern: str) -> bool:
    return any(token in pattern for token in ("*", "?", "["))


def _pattern_prefix(pattern: str) -> str:
    match = re.match(r"^[^*?\[]+", pattern)
    return match.group(0).rstrip("/") if match else ""


def handoff_matches_roadmap(repo: Path, phase: str, roadmap: Path, handoff: dict[str, str] | None) -> bool:
    if not handoff:
        return False
    artifact = handoff.get("artifact")
    if not artifact:
        return False
    artifact_path = Path(artifact).expanduser().resolve()
    try:
        artifact_path.relative_to(repo.resolve())
    except ValueError:
        return False
    if not artifact_path.exists() or PLAN_RE.search(artifact_path.name) is None:
        return False
    return plan_matches_roadmap(repo, artifact_path, roadmap, phase)


def list_plan_artifacts(repo: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for plan in sorted((repo / "plans").glob("phase-plan-v*-*.md")):
        match = PLAN_RE.search(plan.name)
        if match:
            result[match.group(2).upper()] = plan.resolve()
    return result


def latest_skill_handoff(identity: RepoIdentity, skill: str) -> dict[str, str] | None:
    path = Path.home() / ".codex" / "skills" / skill / "handoffs" / identity.repo_hash / identity.branch_slug / "latest.md"
    if not path.exists():
        return None
    text = path.read_text()
    frontmatter = parse_frontmatter(text)
    if frontmatter.get("from") != skill:
        return None
    if frontmatter.get("repo") != identity.repo_hash:
        return None
    if Path(frontmatter.get("repo_root", "")).expanduser().resolve() != identity.root:
        return None
    if frontmatter.get("branch_slug") != identity.branch_slug:
        return None
    if frontmatter.get("branch") != identity.branch:
        return None
    if not frontmatter.get("commit"):
        return None
    artifact = frontmatter.get("artifact")
    if not artifact:
        return None
    artifact_path = Path(artifact).expanduser().resolve()
    try:
        artifact_path.relative_to(identity.root)
    except ValueError:
        return None
    if not artifact_path.exists():
        return None
    automation = parse_automation_status(text)
    return {
        **frontmatter,
        **automation,
        "workflow_skill": skill,
        "originating_harness": skill.split("-", 1)[0],
    }


def latest_workflow_handoff(
    identity: RepoIdentity,
    repo: Path,
    roadmap: Path,
    skills: Iterable[str],
) -> dict[str, str] | None:
    candidates: list[tuple[str, int, dict[str, str]]] = []
    for index, skill in enumerate(skills):
        handoff = latest_skill_handoff(identity, skill)
        if not handoff:
            continue
        artifact = handoff.get("artifact")
        if not artifact:
            continue
        artifact_path = Path(artifact).expanduser().resolve()
        if not plan_matches_roadmap(repo, artifact_path, roadmap):
            continue
        candidates.append((handoff.get("timestamp", ""), -index, handoff))
    if not candidates:
        return None
    candidates.sort()
    return candidates[-1][2]


def parse_automation_status(text: str) -> dict[str, object]:
    text = _last_automation_block(text)
    values: dict[str, object] = {}
    for key in ("status", "next_skill", "next_command", "human_required", "blocker_class", "blocker_summary", "verification_status"):
        match = re.search(rf"^\s*{re.escape(key)}:\s*(.+?)\s*$", text, re.MULTILINE)
        if match:
            values[f"automation_{key}"] = match.group(1).strip().strip("'\"")
    list_match = re.search(r"^\s*required_human_inputs:\s*(?:\n(?P<items>(?:\s+-\s+.+\n?)+)|(?P<inline>\[\]))", text, re.MULTILINE)
    if list_match:
        if list_match.group("inline") == "[]":
            values["automation_required_human_inputs"] = []
        else:
            items = []
            for line in (list_match.group("items") or "").splitlines():
                item = re.sub(r"^\s+-\s+", "", line).strip().strip("'\"")
                if item:
                    items.append(item)
            values["automation_required_human_inputs"] = items
    return values


def _last_automation_block(text: str) -> str:
    normalized_marker = "Normalized shared automation closeout:"
    normalized_index = text.rfind(normalized_marker)
    if normalized_index >= 0:
        original_index = text.find("\n\nOriginal child output:", normalized_index)
        if original_index >= 0:
            text = text[normalized_index:original_index]
        else:
            text = text[normalized_index:]
    matches = list(re.finditer(r"(?m)^(?P<indent>[ \t]*)automation:\s*$", text))
    if not matches:
        return text
    match = matches[-1]
    base_indent = len(match.group("indent"))
    selected: list[str] = []
    for index, line in enumerate(text[match.start() :].splitlines()):
        if index == 0 or not line.strip():
            selected.append(line)
            continue
        indent = len(line) - len(line.lstrip())
        if indent > base_indent:
            selected.append(line)
            continue
        break
    return "\n".join(selected)


def phase_after(phases: Iterable[str], current: str) -> str | None:
    items = list(phases)
    for index, phase in enumerate(items):
        if phase.lower() == current.lower() and index + 1 < len(items):
            return items[index + 1]
    return None


def _collect_dispatch_lines(section: str, buckets: dict[str, dict[str, list[str]]], *, default_key: str) -> None:
    for match in DISPATCH_LINE_RE.finditer(section):
        action = (match.group("action") or default_key).strip().lower()
        if action != "default":
            _validate_action(action)
        label = match.group("label").strip().lower().replace(" ", "_")
        values = _parse_dispatch_values(match.group("value"))
        bucket = buckets.setdefault(action, {})
        current = bucket.setdefault(label, [])
        for value in values:
            if value not in current:
                current.append(value)


def _parse_dispatch_values(raw: str) -> list[str]:
    quoted = re.findall(r"`([^`]+)`", raw)
    values = quoted or [part.strip() for part in raw.split(",")]
    cleaned = [value.strip().lower() for value in values if value.strip()]
    return cleaned


def _validate_action(action: str) -> None:
    if action not in PRODUCT_LOOP_ACTIONS:
        raise ValueError(f"invalid dispatch hint action: {action}")


def _relative_repo_path(repo: Path, path: Path) -> str:
    resolved_repo = repo.resolve()
    resolved_path = path.resolve()
    try:
        return resolved_path.relative_to(resolved_repo).as_posix()
    except ValueError:
        return str(resolved_path)
