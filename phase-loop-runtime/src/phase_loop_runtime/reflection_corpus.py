"""Reflection corpus collector for the skill-improvement loop (agent-harness#1301).

Every phase-loop workflow skill writes a reflection at closeout to
``<skill-root>/<skill>/reflections/<repo_hash>/<branch_slug>/<run_id>.md``. This
module is the deterministic front half of the loop that consumes them:

    enumerate -> parse -> quality-filter -> emit (bundle + manifest) -> archive

The planner skill aggregates the emitted bundle; the editor skill applies the
plan and then archives the manifest's consumed paths through ``archive``. Keeping
enumeration, parsing and filtering here (not in skill prose) means the scope and
the filter rules can be tested and cannot silently drift between harnesses.

CLI::

    python3 -m phase_loop_runtime.reflection_corpus collect --out-dir DIR [--root R ...]
        (writes DIR/bundle.md, DIR/manifest.json and DIR/rule_enforcement.md)
    python3 -m phase_loop_runtime.reflection_corpus archive --manifest DIR/manifest.json [--root R ...] [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys


_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


def _check_json_depth(raw: str, max_depth: int = _MAX_JSON_DEPTH) -> None:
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
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from . import credential_redaction
from .credential_redaction import redact_text as redact_text
from .rule_enforcement import Rule, load_registry
from .skill_paths import HARNESS_DEFAULT_SKILL_ROOTS, resolve_skill_bundle_root

HARNESS_PREFIXES = tuple(HARNESS_DEFAULT_SKILL_ROOTS)

# Bare workflow skills whose reflections feed the loop. ``execute-detailed`` is the
# largest producer; ``advisor-panel`` is the legacy alias of ``advisor-board``.
IN_SCOPE_SKILLS = (
    "phase-roadmap-builder",
    "plan-phase",
    "execute-phase",
    "plan-detailed",
    "execute-detailed",
    "task-contextualizer",
    "skill-improvement-planner",
    "skill-editor",
    "advisor-board",
    "phase-loop",
    "run-train",
)
SKILL_ALIASES = {"advisor-panel": "advisor-board"}

SECTION_KEYS = {
    "run context": "run_context",
    "what worked": "worked",
    "what didn't": "didnt",
    "what didn’t": "didnt",
    "what did not": "didnt",
    "improvements to skill.md": "improvements",
    "skill improvements": "improvements",
}

DEFAULT_PER_BRANCH_CAP = 3
# About 4x the largest real reflection. A larger file is excluded without being read,
# so one runaway reflection cannot stall collection or flood the bundle.
MAX_REFLECTION_BYTES = 32 * 1024
DEFAULT_BOILERPLATE_MIN = 3
BOILERPLATE_MIN_CHARS = 40
# agent-harness#1661 (carried from agent-harness#1622 r3): bound each manifest
# boilerplate_lines_stripped item to 500 characters plus an ellipsis.
MAX_MANIFEST_BOILERPLATE_LINE_CHARS = 500

# Deliberately broad: bare `repo#N` refs are how this fleet names issues, so an
# occasional false hit (`step#3`) is the cheaper error than leaking a real ref.
_ORG_REF = re.compile(r"\b[\w.-]+/[\w.-]+#\d+\b|\b[a-z][\w.-]*#\d+\b")
_ABS_PATH = re.compile(r"(?<![\w.])(?:~|/(?:home|mnt|tmp|Users|var|opt|srv|workspace))/[^\s,;)\]`'\"<]+(?![^\s]*<)")
_URL = re.compile(r"https?://\S+")
_SHA = re.compile(r"\b[0-9a-f]{40}\b")
_JSON_BLOB = re.compile(r"\{\".*\}")
_LEDGER_PREFIXES = ("publication result:", "hosted ci:", "lifecycle warning:")
_NONE_LEAD = re.compile(
    r"^\s*(?:[-*+]|\d+[.)])?\s*(?:none(?: required| proposed| needed)?|no (?:skill )?(?:edits?|changes?|improvements?)(?: (?:are |is )?(?:proposed|required|needed))?|n/?a)\b[.:;,]?\s*",
    re.IGNORECASE,
)
_LIST_ITEM_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<marker>(?:[-*+]|\d+[.)]))(?:\s+|$)")
_FENCE_OPEN_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
_THEMATIC_BREAK_RE = re.compile(r"^[ \t]*(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}(?:\s|$)")
_SETEXT_UNDERLINE_RE = re.compile(r"^[ \t]{0,3}(?:=+|-+)[ \t]*$")
_ANY_SETEXT_UNDERLINE_RE = re.compile(r"^[ \t]*(?:=+|-+)[ \t]*$")
_PLACEHOLDER_ONLY_RE = re.compile(r"^(?:<(?:sha|json|url|path|ref)>|[\s.,;:!?()\[\]{}`\"'/-])*$")
# Unicode General Category Cc (C0 U+0000..U+001F, DEL U+007F, C1 U+0080..U+009F) minus \t and \n.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# Linear-time SGR matcher tolerating non-ESC controls before `[` and any removable control
# (including stray ESC) inside the parameter run, used only for credential-detection View 3.
_SGR_WITH_CONTROLS_RE = re.compile(
    r"\x1b[\x00-\x08\x0b-\x1a\x1c-\x1f\x7f-\x9f]*\[[0-9;:\x00-\x08\x0b-\x1f\x7f-\x9f]*m"
)
_CONTROL_NOTE_PREFIX = "control_chars_stripped:"


def _strip_control_chars(text: str) -> tuple[str, int]:
    """Normalize CRLF -> LF and strip all remaining Unicode Cc control chars except ``\\t`` and ``\\n``."""
    return _CONTROL_CHARS_RE.subn("", (text or "").replace("\r\n", "\n"))


def _collect_redaction_spans(
    raw: str,
    identity: tuple[tuple[str, ...], tuple[str, ...]],
    *,
    include_forbidden: bool = True,
) -> list[tuple[int, int, str]]:
    """Run ``credential_redaction`` detectors over ``raw`` without replacing ``raw``."""
    norm = credential_redaction.normalize(raw)
    previous = credential_redaction._previous_leg_spans(norm, (), identity)
    hidden: list[tuple[int, int]] = []
    if include_forbidden:
        _output, hidden = credential_redaction._previous_leg_redaction(norm, previous)
    return previous + [(s, e, "credential") for s, e in hidden] + credential_redaction._spans(raw, norm)


def _strip_with_map(text: str, *, strip_sgr: bool = False) -> tuple[str, list[int], int]:
    """Strip removable control chars (and optionally SGR sequences) while recording ``view -> raw`` offsets."""
    removed_controls = 0
    if not strip_sgr:
        kept: list[str] = []
        to_raw: list[int] = []
        for idx, ch in enumerate(text):
            if _CONTROL_CHARS_RE.match(ch):
                removed_controls += 1
            else:
                kept.append(ch)
                to_raw.append(idx)
        return "".join(kept), to_raw, removed_controls

    skip_ranges: list[tuple[int, int]] = [(m.start(), m.end()) for m in _SGR_WITH_CONTROLS_RE.finditer(text)]
    kept = []
    to_raw = []
    range_idx = 0
    idx = 0
    n = len(text)
    while idx < n:
        if range_idx < len(skip_ranges) and idx == skip_ranges[range_idx][0]:
            end = skip_ranges[range_idx][1]
            removed_controls += len(_CONTROL_CHARS_RE.findall(text[idx:end]))
            idx = end
            range_idx += 1
            continue
        ch = text[idx]
        if _CONTROL_CHARS_RE.match(ch):
            removed_controls += 1
        else:
            kept.append(ch)
            to_raw.append(idx)
        idx += 1
    return "".join(kept), to_raw, removed_controls


def _collect_merged_redaction_spans(
    normalized_eol: str, *, redact_identity: bool = True
) -> tuple[list[tuple[int, int, str]], int]:
    """Return ``(merged_spans, removed_control_count)`` across all three detection views."""
    identity = credential_redaction.redaction_identity() if redact_identity else ((), ())
    view2_text, view2_to_raw, removed_count = _strip_with_map(normalized_eol, strip_sgr=False)

    spans = _collect_redaction_spans(normalized_eol, identity, include_forbidden=redact_identity)
    if removed_count > 0 and view2_text:
        for vs, ve, kind in _collect_redaction_spans(view2_text, identity, include_forbidden=redact_identity):
            spans.append((view2_to_raw[vs], view2_to_raw[ve - 1] + 1, kind))
    if removed_count > 0 and "\x1b" in normalized_eol:
        view3_text, view3_to_raw, _ = _strip_with_map(normalized_eol, strip_sgr=True)
        if view3_text and view3_text != normalized_eol and view3_text != view2_text:
            for vs, ve, kind in _collect_redaction_spans(view3_text, identity, include_forbidden=redact_identity):
                spans.append((view3_to_raw[vs], view3_to_raw[ve - 1] + 1, kind))

    return credential_redaction._merge(spans), removed_count


def _assemble_sanitized_with_line_map(
    normalized_eol: str, merged: Sequence[tuple[int, int, str]]
) -> tuple[str, list[tuple[int, int]]]:
    """Apply ``merged`` spans and strip non-``\\t``/``\\n`` controls, returning ``(text, line_ranges)``."""
    pieces: list[str] = []
    line_ranges: list[list[int]] = [[0, 0]]
    orig_line = 0
    cursor = 0

    def _extend_range(lo: int, hi: int) -> None:
        cur = line_ranges[-1]
        if lo < cur[0]:
            cur[0] = lo
        if hi > cur[1]:
            cur[1] = hi

    def _emit_literal(chunk: str) -> None:
        nonlocal orig_line
        if not chunk:
            return
        cleaned = _CONTROL_CHARS_RE.sub("", chunk)
        parts = cleaned.split("\n")
        pieces.append(parts[0])
        _extend_range(orig_line, orig_line)
        for part in parts[1:]:
            orig_line += 1
            pieces.append("\n")
            pieces.append(part)
            line_ranges.append([orig_line, orig_line])

    for start, end, placeholder in merged:
        _emit_literal(normalized_eol[cursor:start])
        span_newlines = normalized_eol.count("\n", start, end)
        span_start_line = orig_line
        span_end_line = orig_line + span_newlines
        pieces.append(placeholder)
        _extend_range(span_start_line, span_end_line)
        orig_line = span_end_line
        cursor = end
    _emit_literal(normalized_eol[cursor:])

    return "".join(pieces), [(lo, hi) for lo, hi in line_ranges]


def _sanitize_text_with_line_map(
    text: str, *, redact_identity: bool = True
) -> tuple[str, int, list[tuple[int, int]]]:
    """Three-view credential redaction + control-char removal preserving ``\\t`` and ``\\n``.

    - View 1 (separator-preserving): catches credentials whose sole scheme separator is a
      removable whitespace control (e.g. ``Bearer\\x0b<secret>``) and intact SGR splits.
    - View 2 (control-deleted): catches credentials reconstructed when controls are removed
      (e.g. ``ghp\\x00_<secret>``).
    - View 3 (SGR + control deleted): catches credentials split by intact or control-bearing
      SGR sequences (e.g. ``ghp\\x1b[31m\\x00_<secret>``, ``ghp\\x1b[3\\x001m_<secret>``,
      ``ghp\\x1b[3\\x1b1m_<secret>``).

    Returns ``(sanitized, removed_control_count, line_ranges)`` where ``line_ranges[j]`` is the
    inclusive ``(orig_lo, orig_hi)`` line-index range in ``text.replace("\\r\\n", "\\n").split("\\n")``
    that contributed to ``sanitized.split("\\n")[j]``.
    """
    normalized_eol = (text or "").replace("\r\n", "\n")
    merged, removed_count = _collect_merged_redaction_spans(
        normalized_eol, redact_identity=redact_identity
    )
    assembled, line_ranges = _assemble_sanitized_with_line_map(normalized_eol, merged)
    if not redact_identity:
        return assembled, removed_count, line_ranges
    final = credential_redaction._forbidden_pass(assembled)
    if final != assembled and final.count("\n") != assembled.count("\n"):
        # Conservative line-map rebuild if a forbidden pattern ever collapsed newlines.
        final_line_count = final.count("\n") + 1
        max_orig = normalized_eol.count("\n")
        return final, removed_count, [(0, max_orig) for _ in range(final_line_count)]
    return final, removed_count, line_ranges


def _sanitize_text(text: str, *, redact_identity: bool = True) -> tuple[str, int]:
    """Sanitize ``text`` returning ``(sanitized, removed_control_count)``."""
    sanitized, removed_count, _line_map = _sanitize_text_with_line_map(
        text, redact_identity=redact_identity
    )
    return sanitized, removed_count


def _record_control_chars_note(notes: list[str], count: int) -> None:
    """Idempotently record ``control_chars_stripped:<count>`` on ``notes`` when ``count > 0``."""
    existing_idx: int | None = None
    filtered: list[str] = []
    for note in notes:
        if note.startswith(_CONTROL_NOTE_PREFIX):
            if existing_idx is None:
                existing_idx = len(filtered)
            continue
        filtered.append(note)
    if count > 0:
        entry = f"{_CONTROL_NOTE_PREFIX}{count}"
        if existing_idx is not None:
            filtered.insert(existing_idx, entry)
        else:
            filtered.append(entry)
    notes[:] = filtered


@dataclass
class Reflection:
    path: Path
    root: Path
    skill: str
    harness: str
    bare_skill: str
    repo_hash: str
    branch_slug: str
    run_id: str
    timestamp: str
    sections: dict[str, str]
    raw: str
    id: str = ""
    improvements_class: str = ""
    excluded: str | None = None
    notes: list[str] = field(default_factory=list)
    # False when the real location leaves the resolved scan root (a symlinked skill or
    # reflections dir): still read, but never consumed, since archive refuses it.
    in_root: bool = True
    # Redacted/quoted `Skills read this run` extracted from Run context (agent-harness#1586);
    # preserved when a later same-run duplicate carries richer evidence.
    skills_read: str = ""
    # True once `extract_skills_read` has run for this reflection, distinguishing an explicit
    # empty/control-only extraction from an unattempted synthetic `Reflection` (agent-harness#1376).
    skills_read_extracted: bool = False
    # True once `read_reflection` has already stripped recognized `## Run context` sections
    # from `raw` using intact fence boundaries, avoiding reparsing redacted Markdown at render time.
    raw_run_context_stripped: bool = False
    # Control characters removed from this reflection's own file/fields before render time.
    ingested_control_chars: int = 0
    # Internal per-line control-cleaned (pre-credential-redaction) source lines and pre-split
    # Markdown proposal units for `improvements`, used only to preserve repo-specific
    # classification and unit/fence boundaries across redaction (never emitted directly).
    _improvement_source_lines: tuple[tuple[str, ...], ...] = ()
    _improvement_units: tuple[tuple[str, ...], ...] = ()

    @property
    def group(self) -> tuple[str, str, str]:
        return (self.skill, self.repo_hash, self.branch_slug)

    @property
    def structured(self) -> bool:
        return "didnt" in self.sections or "improvements" in self.sections


@dataclass
class Corpus:
    roots: list[Path]
    scanned: list[Reflection]
    out_of_scope: list[Path]
    min_reflections: int

    @property
    def admitted(self) -> list[Reflection]:
        return [r for r in self.scanned if r.excluded is None]

    def admitted_by_skill(self) -> dict[str, list[Reflection]]:
        grouped: dict[str, list[Reflection]] = defaultdict(list)
        for reflection in self.admitted:
            grouped[reflection.bare_skill].append(reflection)
        return dict(sorted(grouped.items()))

    def ready_skills(self) -> list[str]:
        return [skill for skill, items in self.admitted_by_skill().items() if len(items) >= self.min_reflections]

    @property
    def due(self) -> bool:
        return bool(self.ready_skills())


def _configured_default_roots() -> list[Path]:
    roots = [root.expanduser() for root in HARNESS_DEFAULT_SKILL_ROOTS.values()]
    if os.environ.get("PHASE_LOOP_SKILL_BUNDLE"):
        override = resolve_skill_bundle_root()
        if override not in roots:
            roots.append(override)
    return roots


def _root_key(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(path))


def _dedup_roots(roots: Iterable[Path]) -> list[Path]:
    """Deduplicate scan roots by resolved canonical path, preserving first-seen order.

    When two paths collide on the same resolved key (for example
    ``parent/missing/../skills`` followed by ``parent/skills``), prefer a
    traversable directory over an unusable path so a non-existent alias cannot
    suppress a valid scan root.
    """
    deduped: list[Path] = []
    index_by_key: dict[Path, int] = {}
    for raw in roots:
        expanded = Path(raw).expanduser()
        key = _root_key(expanded)
        existing = index_by_key.get(key)
        if existing is not None:
            if not deduped[existing].is_dir() and expanded.is_dir():
                deduped[existing] = expanded
            continue
        index_by_key[key] = len(deduped)
        deduped.append(expanded)
    return deduped


def default_roots() -> list[Path]:
    """Every harness's installed skill root; reflections land in more than one.

    A ``PHASE_LOOP_SKILL_BUNDLE`` override is where writers put reflections, so it
    is scanned too. Roots that resolve to the same directory are deduplicated so an
    aliased root is never scanned twice (agent-harness#1657).
    """
    return _dedup_roots(_configured_default_roots())


def split_skill(skill: str) -> tuple[str, str] | None:
    for prefix in HARNESS_PREFIXES:
        if skill.startswith(prefix + "-"):
            bare = skill[len(prefix) + 1:]
            return prefix, SKILL_ALIASES.get(bare, bare)
    return None


def _strip_blank_edges(lines: Sequence[str]) -> str:
    """Drop leading/trailing blank lines while preserving first-line indentation."""
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    end = len(lines)
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[start:end]).rstrip()


def _strip_blank_edges_with_indices(pairs: Sequence[tuple[str, int]]) -> tuple[str, list[int]]:
    """Drop leading/trailing blank lines while preserving original line indices."""
    start = 0
    while start < len(pairs) and not pairs[start][0].strip():
        start += 1
    end = len(pairs)
    while end > start and not pairs[end - 1][0].strip():
        end -= 1
    kept = pairs[start:end]
    return "\n".join(line for line, _ in kept).rstrip(), [idx for _, idx in kept]


def _parse_sections_with_lines(text: str) -> tuple[dict[str, str], dict[str, list[int]]]:
    if not text:
        return {}, {}
    sections: dict[str, list[tuple[str, int]]] = {}
    current: str | None = None
    # (fence_char, fence_len, min_indent_or_None): track fences across the entire
    # document (including preamble and unknown `##` sections) so fenced examples
    # cannot inject fake headings, while bounding list-contained fences to their
    # enclosing list item's content column so unclosed list fences close on dedent.
    open_fence: tuple[str, int, int | None] | None = None
    list_indents: list[int] = []
    saw_blank = False
    for line_idx, line in enumerate(text.replace("\r\n", "\n").split("\n")):
        if open_fence is not None:
            char, length, min_indent = open_fence
            if min_indent is not None and line.strip() and _indent_width(line) < min_indent:
                open_fence = None
                cur_indent = _indent_width(line)
                while list_indents and cur_indent < list_indents[-1]:
                    list_indents.pop()
            else:
                if current is not None:
                    sections[current].append((line, line_idx))
                close_min = min_indent or 0
                if _fence_close(line, char, length, min_indent=close_min, max_indent=close_min + 3):
                    open_fence = None
                continue
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            key = SECTION_KEYS.get(heading.group(1).strip().lower())
            # An unknown second-level heading ends the current section; trailing
            # ledger/successor sections are not reflection content.
            current = key
            list_indents.clear()
            saw_blank = False
            if key is not None:
                sections.setdefault(key, [])
            continue
        if current is not None:
            sections[current].append((line, line_idx))
        if not line.strip():
            saw_blank = True
            continue
        cur_indent = _indent_width(line)
        if saw_blank:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
        saw_blank = False
        item_indent = _list_item_content_indent(line)
        if item_indent is not None:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
            list_indents.append(item_indent)
            inline_fence = _fence_open_after_list_marker(line)
            if inline_fence is not None:
                open_fence = (inline_fence[0], inline_fence[1], list_indents[-1])
            continue
        active_indent = list_indents[-1] if list_indents else None
        if active_indent is not None and cur_indent >= active_indent:
            opener = _fence_open(line, min_indent=active_indent, max_indent=active_indent + 3)
            if opener is not None:
                open_fence = (opener[0], opener[1], active_indent)
        else:
            opener = _fence_open(line, min_indent=0, max_indent=3)
            if opener is not None:
                open_fence = (opener[0], opener[1], None)
    parsed: dict[str, str] = {}
    line_indices: dict[str, list[int]] = {}
    for key, pairs in sections.items():
        text_val, idx_list = _strip_blank_edges_with_indices(pairs)
        parsed[key] = text_val
        line_indices[key] = idx_list
    return parsed, line_indices


def parse_sections(text: str) -> dict[str, str]:
    parsed, _ = _parse_sections_with_lines(text)
    return parsed


def _strip_run_context_with_indices(text: str) -> tuple[str, list[int]]:
    """Remove recognized ``## Run context`` sections from raw Markdown (agent-harness#1586).

    Uses the same CommonMark list-aware fence tracking as ``parse_sections`` so
    fenced examples containing ``## Run context`` are left intact, and returns
    both the stripped text and the retained original line indices.
    """
    if not text:
        return "", []
    kept: list[tuple[str, int]] = []
    skipping = False
    open_fence: tuple[str, int, int | None] | None = None
    list_indents: list[int] = []
    saw_blank = False
    for line_idx, line in enumerate(text.replace("\r\n", "\n").split("\n")):
        if open_fence is not None:
            char, length, min_indent = open_fence
            if min_indent is not None and line.strip() and _indent_width(line) < min_indent:
                open_fence = None
                cur_indent = _indent_width(line)
                while list_indents and cur_indent < list_indents[-1]:
                    list_indents.pop()
            else:
                if not skipping:
                    kept.append((line, line_idx))
                close_min = min_indent or 0
                if _fence_close(line, char, length, min_indent=close_min, max_indent=close_min + 3):
                    open_fence = None
                continue
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            key = SECTION_KEYS.get(heading.group(1).strip().lower())
            skipping = key == "run_context"
            list_indents.clear()
            saw_blank = False
            if not skipping:
                kept.append((line, line_idx))
            continue
        if not skipping:
            kept.append((line, line_idx))
        if not line.strip():
            saw_blank = True
            continue
        cur_indent = _indent_width(line)
        if saw_blank:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
        saw_blank = False
        item_indent = _list_item_content_indent(line)
        if item_indent is not None:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
            list_indents.append(item_indent)
            inline_fence = _fence_open_after_list_marker(line)
            if inline_fence is not None:
                open_fence = (inline_fence[0], inline_fence[1], list_indents[-1])
            continue
        active_indent = list_indents[-1] if list_indents else None
        if active_indent is not None and cur_indent >= active_indent:
            opener = _fence_open(line, min_indent=active_indent, max_indent=active_indent + 3)
            if opener is not None:
                open_fence = (opener[0], opener[1], active_indent)
        else:
            opener = _fence_open(line, min_indent=0, max_indent=3)
            if opener is not None:
                open_fence = (opener[0], opener[1], None)
    return _strip_blank_edges_with_indices(kept)


def _strip_run_context_section(text: str) -> str:
    """Remove recognized ``## Run context`` sections from raw Markdown (agent-harness#1586)."""
    stripped, _ = _strip_run_context_with_indices(text)
    return stripped


def _run_context_value(run_context: str, name: str) -> str:
    match = re.search(rf"\b{name}\s*:\s*(\S+)", run_context, re.IGNORECASE)
    return match.group(1).rstrip(".") if match else ""


_SKILLS_READ_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:[-*+]\s+)?(?:\*\*|__)?skills?\s+read(?:\s+this\s+run)?(?:\*\*|__)?\s*:\s*(?P<value>.*)$",
    re.IGNORECASE,
)


def _is_none_skill_entry(item: str) -> bool:
    return item.strip().strip("`*_.").lower() == "none"


def _dedupe_skill_items(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _merge_skills_read(existing: str, incoming: str) -> str:
    """Merge redacted ``Skills read this run`` strings from duplicates of the same run."""
    if not incoming:
        return existing
    if not existing:
        return incoming
    existing_items = [p.strip() for p in existing.split(",") if p.strip()]
    incoming_items = [p.strip() for p in incoming.split(",") if p.strip()]
    existing_concrete = [item for item in existing_items if not _is_none_skill_entry(item)]
    incoming_concrete = [item for item in incoming_items if not _is_none_skill_entry(item)]
    if existing_concrete or incoming_concrete:
        return ", ".join(_dedupe_skill_items((*existing_concrete, *incoming_concrete)))
    return ", ".join(_dedupe_skill_items((*existing_items, *incoming_items)))


def _project_sanitized_slice(
    normalized_eol: str,
    merged_spans: Sequence[tuple[int, int, str]],
    slice_start: int,
    slice_end: int,
) -> str:
    """Project whole-context ``merged_spans`` onto ``normalized_eol[slice_start:slice_end]``."""
    if slice_start >= slice_end:
        return ""
    local_spans: list[tuple[int, int, str]] = []
    for s, e, placeholder in merged_spans:
        if e <= slice_start or s >= slice_end:
            continue
        ls = max(s, slice_start) - slice_start
        le = min(e, slice_end) - slice_start
        if ls < le:
            local_spans.append((ls, le, placeholder))
    assembled, _ = _assemble_sanitized_with_line_map(
        normalized_eol[slice_start:slice_end], local_spans
    )
    return credential_redaction._forbidden_pass(assembled).strip()


def _raw_offset_for_cleaned_col(raw_line: str, cleaned_col: int) -> int | None:
    """Return the index in ``raw_line`` corresponding to ``cleaned_col`` after control removal."""
    _, to_raw, _ = _strip_with_map(raw_line, strip_sgr=False)
    if cleaned_col >= len(to_raw):
        return None
    return to_raw[cleaned_col]


def _extract_skills_read_counted(run_context: str) -> tuple[str, int]:
    """Extract and sanitize ``Skills read this run``, returning ``(value, controls_stripped)``."""
    if not run_context:
        return "", 0
    # Compute merged redaction spans ONCE over the intact Run context (catching both
    # scheme-separated and multiline credentials such as a PEM block split across the
    # field line and sub-bullets), while parsing CommonMark fences on the control-cleaned
    # lines so multiline credential matches (e.g. `--token\n``` `) cannot consume closing
    # fences and hide real fields (Consiliency/agent-harness#1376).
    normalized_eol = run_context.replace("\r\n", "\n")
    merged_spans, removed = _collect_merged_redaction_spans(normalized_eol, redact_identity=True)
    raw_lines = normalized_eol.split("\n")
    line_starts: list[int] = []
    pos = 0
    for rl in raw_lines:
        line_starts.append(pos)
        pos += len(rl) + 1
    cleaned_ctx, _ = _strip_control_chars(normalized_eol)
    cleaned_lines = cleaned_ctx.split("\n")
    collected: list[str] = []
    open_fence: tuple[str, int, int | None] | None = None
    list_indents: list[int] = []
    saw_blank = False
    skills_sub_min_indent: int | None = None

    def _collect_from_line(l_idx: int, cleaned_col: int) -> None:
        raw_col = _raw_offset_for_cleaned_col(raw_lines[l_idx], cleaned_col)
        if raw_col is None:
            return
        start = line_starts[l_idx] + raw_col
        end = line_starts[l_idx] + len(raw_lines[l_idx])
        projected = _project_sanitized_slice(normalized_eol, merged_spans, start, end)
        if projected:
            collected.append(projected)

    for line_idx, line in enumerate(cleaned_lines):
        if open_fence is not None:
            char, length, min_indent = open_fence
            if min_indent is not None and line.strip() and _indent_width(line) < min_indent:
                open_fence = None
                cur_indent = _indent_width(line)
                while list_indents and cur_indent < list_indents[-1]:
                    list_indents.pop()
                if skills_sub_min_indent is not None and cur_indent < skills_sub_min_indent:
                    skills_sub_min_indent = None
            else:
                close_min = min_indent or 0
                if _fence_close(line, char, length, min_indent=close_min, max_indent=close_min + 3):
                    open_fence = None
                continue
        if not line.strip():
            saw_blank = True
            continue
        cur_indent = _indent_width(line)
        if saw_blank:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
        saw_blank = False
        if skills_sub_min_indent is not None and cur_indent < skills_sub_min_indent:
            skills_sub_min_indent = None

        item_indent = _list_item_content_indent(line)
        if item_indent is not None:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
            parent_is_top_level = not list_indents
            # CommonMark: 4+ leading spaces outside a list is an indented code block
            # (or paragraph continuation), never a top-level or plain-field list item.
            if parent_is_top_level and cur_indent >= 4:
                skills_sub_min_indent = None
                continue
            list_indents.append(item_indent)
            inline_fence = _fence_open_after_list_marker(line)
            if inline_fence is not None:
                open_fence = (inline_fence[0], inline_fence[1], list_indents[-1])
                continue
            if skills_sub_min_indent is not None and cur_indent >= skills_sub_min_indent:
                if _strip_list_marker(line):
                    lead_ws = len(line) - len(line.lstrip())
                    marker = _LIST_ITEM_RE.match(line[lead_ws:])
                    body_offset = lead_ws + (marker.end() if marker is not None and not _THEMATIC_BREAK_RE.match(line.strip()) else 0)
                    _collect_from_line(line_idx, body_offset)
                continue
            if parent_is_top_level and cur_indent <= 3:
                match = _SKILLS_READ_LINE_RE.match(line)
                if match is not None:
                    if match.group("value").strip():
                        _collect_from_line(line_idx, match.start("value"))
                    skills_sub_min_indent = item_indent
            continue

        while list_indents and cur_indent < list_indents[-1]:
            list_indents.pop()
        active_indent = list_indents[-1] if list_indents else None
        if active_indent is not None and cur_indent >= active_indent:
            opener = _fence_open(line, min_indent=active_indent, max_indent=active_indent + 3)
            if opener is not None:
                open_fence = (opener[0], opener[1], active_indent)
            else:
                # A deeper-indented non-bullet line (e.g., a misindented `Artifact:`
                # sibling field) is never a sub-bullet and closes sub-bullet collection.
                skills_sub_min_indent = None
            continue

        opener = _fence_open(line, min_indent=0, max_indent=3)
        if opener is not None:
            open_fence = (opener[0], opener[1], None)
            skills_sub_min_indent = None
            continue

        skills_sub_min_indent = None
        # CommonMark: 4+ leading spaces outside a list is an indented code block.
        if not list_indents and cur_indent <= 3:
            match = _SKILLS_READ_LINE_RE.match(line)
            if match is not None:
                if match.group("value").strip():
                    _collect_from_line(line_idx, match.start("value"))
                skills_sub_min_indent = cur_indent + 1

    if not collected:
        return "", removed
    cleaned_items: list[str] = []
    for item in collected:
        # Whole-context redaction spans were already projected onto each item above;
        # run a final sanitize pass before URL/path redaction and comma splitting.
        sanitized_item, _ = _sanitize_text(item)
        redacted = redact(sanitized_item, drop_ledger=False)
        for part in redacted.split(","):
            piece = part.strip()
            if not piece:
                continue
            quoted, _ = _header_field_counted(piece)
            if quoted:
                cleaned_items.append(quoted)
    return ", ".join(_dedupe_skill_items(cleaned_items)), removed


def extract_skills_read(run_context: str) -> str:
    """Extract and redact ``Skills read this run`` from ``## Run context`` (agent-harness#1586).

    Returns ``""`` when the field is absent or empty so historical reflections remain
    inconclusive for the aggregator's ``skill-was-used`` gate, while passing explicit
    values (including ``none``) through the same redaction and quoting pipeline as
    other bundle sections without exposing any other ``Run context`` metadata.

    Reuses CommonMark list-aware fence tracking so fenced examples under other
    Run context bullets cannot become skills-read evidence, and accepts only actual
    sub-bullet list items as continuation values (never misindented sibling fields).
    """
    extracted, _ = _extract_skills_read_counted(run_context)
    return extracted


def _within(path: Path, directory: Path) -> bool:
    return path == directory or directory in path.parents


def _contained(path: Path, reflections: Path) -> bool:
    """A regular, non-symlink file whose real location is inside its reflections dir.

    ``is_symlink`` runs first because every later check (and the size ``stat``) follows
    links.
    """
    if path.is_symlink() or not path.is_file():
        return False
    return _within(path.resolve(), reflections.resolve())


_REPO_HASH_RE = re.compile(r"^[0-9a-f]{8}$")


def _is_archived_rel(rel_parts: Sequence[str]) -> bool:
    """True when ``rel_parts`` (relative to ``<skill>/reflections/``) is inside an archive directory.

    Produced unarchived reflection layouts are:
    - Standard: ``<repo_hash>/<branch_slug>/<run>.md`` (3 parts; ``repo_hash`` is the exact
      8-character lowercase hex digest from ``discovery.repo_identity()`` and ``branch_slug``
      is a single segment from ``discovery.slug_branch()``, which may itself be ``"archive"``).
    - Legacy flat: ``<run>.md`` (1 part).

    Archive exclusion covers:
    - Root archive subtrees: ``rel_parts[0] == "archive"`` (archived legacy flat and archived
      2-part legacy paths such as ``archive/<run>.md`` or ``archive/<dir>/<run>.md``).
    - Branch-level archive directories and subtrees: any ``"archive"`` directory component at
      index ``>= 2`` (``"archive" in dirs[2:]``), covering ``<repo_hash>/<branch>/archive/<run>.md``,
      ``<repo_hash>/archive/archive/<run>.md``, nested files inside an archive subtree
      (``<repo_hash>/<branch>/archive/subdir/<run>.md``), and ``<repo_hash>/feat/archive/<run>.md``.
    - Pre-existing 2-part legacy archives at ``<dir>/archive/<run>.md`` where ``<dir>`` is not
      an exact 8-character lowercase hex ``repo_hash``.

    Collision policy for exact 8-char lowercase hex ``<8-hex>/archive/<run>.md``: a manually
    created 2-part file previously moved by the old archiver shares this exact path with an
    active canonical reflection on branch ``"archive"``. Because no producer ever emitted
    2-part ``<8-hex>/<run>.md``, this tie is resolved in favor of active branch ``"archive"``
    (Consiliency/agent-harness#1373), while all future 2-part moves route to
    ``reflections/archive/<dir>/<run>.md`` so new archives never collide.
    """
    if len(rel_parts) < 2:
        return False
    dirs = rel_parts[:-1]
    if dirs[0] == "archive" or "archive" in dirs[2:]:
        return True
    if len(dirs) >= 2 and dirs[1] == "archive":
        return not bool(_REPO_HASH_RE.fullmatch(dirs[0]))
    return False


def _archive_destination(reflections_dir: Path, rel_parts: Sequence[str]) -> Path:
    """Compute the archive destination for an unarchived reflection relative to ``reflections_dir``."""
    if len(rel_parts) == 2:
        return reflections_dir / "archive" / rel_parts[0] / rel_parts[1]
    return reflections_dir.joinpath(*rel_parts[:-1], "archive", rel_parts[-1])


def iter_reflection_paths(root: Path, skipped: list[Path] | None = None) -> Iterable[tuple[str, Path]]:
    if not root.is_dir():
        return
    for reflections in sorted(root.glob("*/reflections")):
        for path in sorted(reflections.rglob("*.md")):
            if _is_archived_rel(path.relative_to(reflections).parts):
                continue
            if _contained(path, reflections):
                yield reflections.parent.name, path
            elif skipped is not None:
                skipped.append(path)


def read_reflection(root: Path, skill: str, path: Path) -> Reflection | None:
    split = split_skill(skill)
    if split is None:
        return None
    harness, bare = split
    rel = path.relative_to(root / skill / "reflections").parts
    repo_hash = rel[0] if len(rel) >= 3 else ""
    branch_slug = "/".join(rel[1:-1]) if len(rel) >= 3 else ""
    size = path.stat().st_size
    oversized = size > MAX_REFLECTION_BYTES
    ingested_control_chars = 0
    improvement_source_lines: tuple[tuple[str, ...], ...] = ()
    improvement_units: tuple[tuple[str, ...], ...] = ()
    raw_run_context = ""
    if oversized:
        raw = ""
        sections: dict[str, str] = {}
    else:
        # Read raw bytes so universal-newline translation never hides isolated CR (\r).
        # Strip C0/C1 controls first so Markdown section/fence and proposal-unit boundaries
        # are parsed intact before per-section/per-unit credential redaction (avoiding a
        # multiline credential match such as `--token\n``` ` consuming a closing fence and
        # merging later sections or proposal units). Identity/private-path redaction stays
        # deferred to render/manifest time so known-home paths survive repo-specific
        # classification (Consiliency/agent-harness#1376).
        decoded = path.read_bytes().decode("utf-8", errors="replace")
        raw_lines = decoded.replace("\r\n", "\n").split("\n")
        cleaned_raw, ingested_control_chars = _strip_control_chars(decoded)
        cleaned_lines = cleaned_raw.split("\n")
        _, section_line_indices = _parse_sections_with_lines(cleaned_raw)
        sections = {}
        for key, indices in section_line_indices.items():
            if not indices:
                sections[key] = ""
                continue
            if key == "improvements":
                sec_cleaned_lines = [cleaned_lines[i] for i in indices]
                sec_raw_lines = [raw_lines[i] for i in indices]
                cleaned_units = _split_improvement_units("\n".join(sec_cleaned_lines))
                sec_raw = "\n".join(sec_raw_lines)
                merged_spans, _ = _collect_merged_redaction_spans(sec_raw, redact_identity=False)
                sanitized_units: list[tuple[str, ...]] = []
                mapped: list[tuple[str, ...]] = []
                line_offset = 0
                char_offset = 0
                for cleaned_unit in cleaned_units:
                    unit_len = len(cleaned_unit)
                    unit_raw = "\n".join(sec_raw_lines[line_offset : line_offset + unit_len])
                    u_start = char_offset
                    u_end = u_start + len(unit_raw)
                    char_offset = u_end + 1
                    if all(not ln.strip() for ln in cleaned_unit):
                        sanitized_units.append(tuple("" for _ in cleaned_unit))
                        for ln in cleaned_unit:
                            mapped.append((ln,))
                        line_offset += unit_len
                        continue
                    local_spans: list[tuple[int, int, str]] = []
                    for s, e, placeholder in merged_spans:
                        if e <= u_start or s >= u_end:
                            continue
                        ls = max(s, u_start) - u_start
                        le = min(e, u_end) - u_start
                        if ls < le:
                            local_spans.append((ls, le, placeholder))
                    unit_sanitized, unit_line_ranges = _assemble_sanitized_with_line_map(
                        unit_raw, local_spans
                    )
                    sanitized_unit_lines = unit_sanitized.split("\n")
                    sanitized_units.append(tuple(sanitized_unit_lines))
                    for lo, hi in unit_line_ranges:
                        mapped.append(
                            tuple(sec_cleaned_lines[line_offset + lo : line_offset + hi + 1])
                        )
                    line_offset += unit_len
                if sanitized_units:
                    last_unit = list(sanitized_units[-1])
                    last_unit[-1] = last_unit[-1].rstrip()
                    sanitized_units[-1] = tuple(last_unit)
                sections[key] = "\n".join(line for u in sanitized_units for line in u)
                improvement_units = tuple(sanitized_units)
                improvement_source_lines = tuple(mapped)
            else:
                sec_raw = "\n".join(raw_lines[i] for i in indices)
                if key == "run_context":
                    raw_run_context = sec_raw
                sec_sanitized, _ = _sanitize_text(sec_raw, redact_identity=False)
                sections[key] = sec_sanitized.rstrip()
        _, kept_raw_indices = _strip_run_context_with_indices(cleaned_raw)
        if kept_raw_indices:
            kept_raw = "\n".join(raw_lines[i] for i in kept_raw_indices)
            raw, _ = _sanitize_text(kept_raw, redact_identity=False)
            raw = raw.rstrip()
        else:
            raw = ""
    timestamp = _run_context_value(sections.get("run_context", ""), "Timestamp") or path.stem
    # Extract skills_read from the pre-redaction run_context lines so a fenced `--token`
    # example in Run context cannot swallow a closing fence and hide a real field; all
    # controls in raw_run_context were already counted in `ingested_control_chars`.
    skills_read, _ = _extract_skills_read_counted(raw_run_context)
    return Reflection(
        path=path,
        root=root,
        skill=skill,
        harness=harness,
        bare_skill=bare,
        repo_hash=repo_hash,
        branch_slug=branch_slug,
        run_id=path.stem,
        timestamp=timestamp,
        sections=sections,
        raw=raw,
        excluded=f"oversized:{size}" if oversized else None,
        skills_read=skills_read,
        skills_read_extracted=True,
        raw_run_context_stripped=True,
        ingested_control_chars=ingested_control_chars,
        _improvement_source_lines=improvement_source_lines,
        _improvement_units=improvement_units,
    )


def redact(text: str, *, drop_ledger: bool = True, bulleted_ledger: bool = False) -> str:
    """Redact ledger detail; friction keeps ledger-labelled observations."""
    if not text:
        return ""
    kept = []
    for line in text.replace("\r\n", "\n").split("\n"):
        head = line.strip()
        if bulleted_ledger:
            head = re.sub(r"^[-*+]\s+", "", head)
        if drop_ledger and head.lower().startswith(_LEDGER_PREFIXES):
            continue
        line = _URL.sub("<url>", line)
        line = _JSON_BLOB.sub("<json>", line)
        line = _ABS_PATH.sub("<path>", line)
        line = _SHA.sub("<sha>", line)
        line = _ORG_REF.sub("<ref>", line)
        kept.append(line)
    return "\n".join(kept).strip()


def classify_improvements(text: str) -> str:
    """``none`` | ``agnostic`` | ``repo_specific`` | ``missing``."""
    if not text.strip():
        return "missing"
    remainder = _NONE_LEAD.sub("", text.strip(), count=1).strip()
    if not remainder:
        return "none"
    if _ORG_REF.search(text) or _ABS_PATH.search(text) or _URL.search(text):
        return "repo_specific"
    return "agnostic"


def _indent_width(line: str) -> int:
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def _list_item_content_indent(line: str) -> int | None:
    """CommonMark content column for a list item, or ``None`` if not a list item."""
    if _THEMATIC_BREAK_RE.match(line):
        return None
    expanded = line.expandtabs(4)
    match = _LIST_ITEM_RE.match(expanded)
    if match is None:
        return None
    marker_end = len(match.group("indent")) + len(match.group("marker"))
    rest = expanded[marker_end:]
    if not rest.strip():
        return marker_end + 1
    spaces = len(rest) - len(rest.lstrip(" "))
    return marker_end + (1 if spaces >= 5 else spaces)


def _fence_open(
    line: str, *, min_indent: int = 0, max_indent: int = 3
) -> tuple[str, int] | None:
    indent = _indent_width(line)
    if indent < min_indent or indent > max_indent:
        return None
    match = _FENCE_OPEN_RE.match(line)
    if not match:
        return None
    fence = match.group("fence")
    info = match.group("info")
    # CommonMark: backtick fence info strings cannot contain backticks.
    if fence[0] == "`" and "`" in info:
        return None
    return fence[0], len(fence)


def _fence_open_after_list_marker(line: str) -> tuple[str, int] | None:
    """Detect a fence opener directly after a list marker (``- ```sh``), respecting CommonMark's 4-space code rule."""
    if _THEMATIC_BREAK_RE.match(line):
        return None
    expanded = line.expandtabs(4)
    match = _LIST_ITEM_RE.match(expanded)
    if match is None:
        return None
    marker_end = len(match.group("indent")) + len(match.group("marker"))
    rest = expanded[marker_end:]
    if not rest.strip():
        return None
    spaces = len(rest) - len(rest.lstrip(" "))
    # 1 space separates the marker from item content; up to 3 more spaces are
    # allowed before a fence opener (5+ spaces is an indented code block).
    if spaces > 4:
        return None
    return _fence_open(rest.lstrip(" "), min_indent=0, max_indent=0)


def _fence_open_or_list_fence(
    line: str, *, min_indent: int = 0, max_indent: int = 3
) -> tuple[str, int] | None:
    """Detect a fence opener on ``line`` itself or right after a list marker (``- ```sh``)."""
    opener = _fence_open(line, min_indent=min_indent, max_indent=max_indent)
    if opener is not None:
        return opener
    return _fence_open_after_list_marker(line)


def _fence_close(
    line: str, char: str, length: int, *, min_indent: int = 0, max_indent: int = 3
) -> bool:
    indent = _indent_width(line)
    if indent < min_indent or indent > max_indent:
        return False
    stripped = line.strip()
    return len(stripped) >= length and set(stripped) == {char}


def _consume_fence(
    lines: Sequence[str],
    start: int,
    opener: tuple[str, int] | None = None,
    *,
    min_indent: int | None = None,
) -> tuple[list[str], int]:
    resolved = opener if opener is not None else _fence_open_or_list_fence(lines[start])
    assert resolved is not None
    char, length = resolved
    close_min = min_indent or 0
    block = [lines[start]]
    idx = start + 1
    while idx < len(lines):
        cur = lines[idx]
        if min_indent is not None and cur.strip() and _indent_width(cur) < min_indent:
            return block, idx
        block.append(cur)
        if _fence_close(cur, char, length, min_indent=close_min, max_indent=close_min + 3):
            return block, idx + 1
        idx += 1
    return block, idx


def _split_improvement_units(text: str) -> list[list[str]]:
    """Group ``Improvements`` lines into atomic Markdown proposal units.

    List items use CommonMark content indentation (not marker indentation) to
    distinguish sibling items from nested sub-items and continuation paragraphs,
    and keep lazy continuations and fenced blocks (including ``- ```...``)
    atomic and bounded to their containing list item so dropping a repo-specific
    entry never leaks fragments or swallows a generic sibling (agent-harness#1654).
    """
    lines = text.replace("\r\n", "\n").split("\n") if text else []
    units: list[list[str]] = []
    idx = 0
    no_setext_before = 0
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            units.append([line])
            idx += 1
            continue
        top_fence = _fence_open(line, min_indent=0, max_indent=3)
        if top_fence is not None:
            block, idx = _consume_fence(lines, idx, top_fence)
            units.append(block)
            continue
        content_indent = _list_item_content_indent(line)
        if content_indent is not None:
            inline_fence = _fence_open_after_list_marker(line)
            if inline_fence is not None:
                item, idx = _consume_fence(lines, idx, inline_fence, min_indent=content_indent)
            else:
                item = [line]
                idx += 1
            while idx < len(lines):
                cur = lines[idx]
                if not cur.strip():
                    # Look ahead past blank lines: a line indented to at least
                    # the item's content column continues this list item.
                    look = idx
                    while look < len(lines) and not lines[look].strip():
                        look += 1
                    if look < len(lines) and _indent_width(lines[look]) >= content_indent:
                        item.extend(lines[idx:look])
                        idx = look
                        continue
                    break
                cur_indent = _indent_width(cur)
                if cur_indent >= content_indent:
                    cur_fence = _fence_open(cur, min_indent=content_indent, max_indent=content_indent + 3)
                    if cur_fence is not None:
                        block, idx = _consume_fence(lines, idx, cur_fence, min_indent=content_indent)
                        item.extend(block)
                        continue
                else:
                    if _fence_open(cur, min_indent=0, max_indent=3) is not None:
                        break
                    if _HEADING_RE.match(cur) or _THEMATIC_BREAK_RE.match(cur):
                        break
                if _list_item_content_indent(cur) is not None:
                    if cur_indent < content_indent:
                        break
                    nested_fence = _fence_open_after_list_marker(cur)
                    if nested_fence is not None:
                        block, idx = _consume_fence(lines, idx, nested_fence, min_indent=content_indent)
                        item.extend(block)
                        continue
                # Either indented content (>= content_indent) or a CommonMark lazy
                # continuation line directly following the item with no blank line.
                item.append(cur)
                idx += 1
            units.append(item)
            continue
        # Plain (non-bullet, non-fence) line: recognize a single- or multi-line
        # Setext heading (contiguous plain paragraph immediately followed by
        # `===` / `---`), otherwise keep strictly more-indented continuations
        # attached while keeping same-indent sibling lines separate.
        base_indent = _indent_width(line)
        if (
            idx >= no_setext_before
            and base_indent <= 3
            and not _THEMATIC_BREAK_RE.match(line)
            and not _HEADING_RE.match(line)
            and not _SETEXT_UNDERLINE_RE.match(line)
        ):
            look = idx + 1
            while look < len(lines) and lines[look].strip():
                cand = lines[look]
                if _SETEXT_UNDERLINE_RE.match(cand):
                    units.append(list(lines[idx : look + 1]))
                    idx = look + 1
                    break
                if (
                    _fence_open(cand, min_indent=0, max_indent=3) is not None
                    or _HEADING_RE.match(cand)
                    or _THEMATIC_BREAK_RE.match(cand)
                    or _list_item_content_indent(cand) is not None
                ):
                    break
                look += 1
            if idx == look + 1:
                continue
            no_setext_before = look
        item = [line]
        idx += 1
        while idx < len(lines) and lines[idx].strip():
            cur = lines[idx]
            if _indent_width(cur) > base_indent:
                cur_fence = _fence_open_or_list_fence(cur, min_indent=base_indent + 1, max_indent=base_indent + 4)
                if cur_fence is not None:
                    block, idx = _consume_fence(lines, idx, cur_fence, min_indent=base_indent + 1)
                    item.extend(block)
                else:
                    item.append(cur)
                    idx += 1
            else:
                break
        units.append(item)
    return units


def _strip_list_marker(line: str) -> str:
    stripped = line.strip()
    match = _LIST_ITEM_RE.match(stripped)
    if match is not None and not _THEMATIC_BREAK_RE.match(stripped):
        return stripped[match.end():].strip()
    return stripped


def _line_is_ledger(line: str) -> bool:
    return bool(line.strip()) and _strip_list_marker(line).lower().startswith(_LEDGER_PREFIXES)


def _unit_is_ledger(unit: Sequence[str]) -> bool:
    for line in unit:
        if line.strip():
            return _line_is_ledger(line)
    return False


def _fence_close_any_indent(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) >= 3 and len(set(stripped)) == 1 and stripped[0] in {"`", "~"}


def _strip_nested_ledger_lines_indexed(
    unit: Sequence[str],
) -> tuple[list[tuple[str, int | None]], list[tuple[str, int]]]:
    """Remove ledger sub-lines (and continuations) while tracking each line's index inside ``unit``."""
    kept: list[tuple[str, int | None]] = []
    removed: list[tuple[str, int]] = []
    idx = 0
    while idx < len(unit):
        line = unit[idx]
        if _line_is_ledger(line):
            base_indent = _indent_width(line)
            content_indent = _list_item_content_indent(line)
            removed.append((line, idx))
            idx += 1
            while idx < len(unit):
                cur = unit[idx]
                if not cur.strip():
                    if content_indent is None:
                        break
                    look = idx
                    while look < len(unit) and not unit[look].strip():
                        look += 1
                    if look < len(unit) and _indent_width(unit[look]) >= content_indent:
                        removed.extend((unit[k], k) for k in range(idx, look))
                        idx = look
                        continue
                    break
                cur_indent = _indent_width(cur)
                if content_indent is not None and cur_indent >= content_indent:
                    cur_fence = _fence_open(cur, min_indent=content_indent, max_indent=content_indent + 3)
                    if cur_fence is not None:
                        block, next_idx = _consume_fence(unit, idx, cur_fence, min_indent=content_indent)
                        removed.extend((block[k], idx + k) for k in range(len(block)))
                        idx = next_idx
                        continue
                elif _fence_open(cur, min_indent=0, max_indent=3) is not None:
                    break
                if _fence_close_any_indent(cur) and cur_indent <= base_indent:
                    break
                if content_indent is not None:
                    if cur_indent < content_indent and (_HEADING_RE.match(cur) or _THEMATIC_BREAK_RE.match(cur)):
                        break
                    if _list_item_content_indent(cur) is not None and cur_indent < content_indent:
                        break
                else:
                    if _HEADING_RE.match(cur) or _THEMATIC_BREAK_RE.match(cur):
                        break
                    if _list_item_content_indent(cur) is not None and cur_indent <= base_indent:
                        break
                    if cur_indent < base_indent:
                        break
                removed.append((cur, idx))
                idx += 1
            if kept and kept[-1][0].strip():
                kept.append(("", None))
            continue
        kept.append((line, idx))
        idx += 1
    return kept, removed


def _strip_nested_ledger_lines(unit: Sequence[str]) -> tuple[list[str], list[str]]:
    """Remove ledger sub-lines (and their wrapped/multi-paragraph continuations) inside a unit.

    Returns ``(kept_lines, removed_ledger_lines)``.
    """
    kept_pairs, removed_pairs = _strip_nested_ledger_lines_indexed(unit)
    return [line for line, _ in kept_pairs], [line for line, _ in removed_pairs]


def _line_or_source_is_repo_specific(
    line: str,
    local_idx: int | None,
    unit_offset: int,
    source_lines: Sequence[Sequence[str]] | None,
) -> bool:
    """True when ``line`` or its associated pre-credential-redaction source line is repo-specific."""
    if classify_improvements(line) == "repo_specific":
        return True
    if source_lines is not None and local_idx is not None:
        global_idx = unit_offset + local_idx
        if 0 <= global_idx < len(source_lines):
            return any(classify_improvements(raw) == "repo_specific" for raw in source_lines[global_idx])
    return False


def _unit_is_empty_fence(unit: Sequence[str]) -> bool:
    non_blank = [line for line in unit if line.strip()]
    if not non_blank:
        return False
    lead = _indent_width(non_blank[0])
    opener = _fence_open(non_blank[0], min_indent=lead, max_indent=lead)
    if opener is None:
        return False
    char, length = opener
    body = non_blank[1:]
    if body and _fence_close(body[-1], char, length, min_indent=0, max_indent=lead + 3):
        body = body[:-1]
    return not body


def _line_is_non_proposal_marker(line: str) -> bool:
    stripped = line.strip()
    if not stripped or _THEMATIC_BREAK_RE.match(line) or re.match(r"^[ \t]*#{1,6}(?:\s|$)", line):
        return True
    if _list_item_content_indent(line) is not None and not _strip_list_marker(line):
        return True
    if classify_improvements(line) in {"none", "missing"}:
        return True
    redacted = redact(line, drop_ledger=True, bulleted_ledger=True)
    if not redacted:
        return True
    body = _strip_list_marker(redacted)
    return not body or bool(_PLACEHOLDER_ONLY_RE.fullmatch(body))


def _unit_is_non_proposal(unit: Sequence[str]) -> bool:
    """True when ``unit`` carries no substantive proposal content."""
    if not any(line.strip() for line in unit) or _unit_is_empty_fence(unit):
        return True
    # Walk original lines preserving blank-line boundaries so a paragraph
    # followed by a blank line and `---` is never misread as a Setext heading,
    # while using the same list-relative fence bounds as `_split_improvement_units`.
    idx = 0
    residual: list[str] = []
    list_indents: list[int] = []
    saw_blank = False
    while idx < len(unit):
        line = unit[idx]
        if not line.strip():
            saw_blank = True
            residual.append(line)
            idx += 1
            continue
        cur_indent = _indent_width(line)
        if saw_blank:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
        saw_blank = False
        item_indent = _list_item_content_indent(line)
        if item_indent is not None:
            while list_indents and cur_indent < list_indents[-1]:
                list_indents.pop()
            list_indents.append(item_indent)
            opener = _fence_open_after_list_marker(line)
            if opener is not None:
                min_ind = list_indents[-1]
                block, next_idx = _consume_fence(unit, idx, opener, min_indent=min_ind)
                char, length = opener
                body = [b for b in block[1:] if b.strip()]
                if body and _fence_close(body[-1], char, length, min_indent=min_ind, max_indent=min_ind + 3):
                    body = body[:-1]
                if body:
                    return False
                residual.append("")
                idx = next_idx
                continue
        else:
            active_indent = list_indents[-1] if list_indents else None
            if active_indent is not None and cur_indent >= active_indent:
                fence_min = active_indent
                bound: int | None = active_indent
            else:
                fence_min = 0
                bound = None
            opener = _fence_open(line, min_indent=fence_min, max_indent=fence_min + 3)
            if opener is None and cur_indent >= fence_min + 4:
                opener = _fence_open(line, min_indent=cur_indent, max_indent=cur_indent)
                if opener is not None:
                    fence_min = cur_indent
                    bound = cur_indent
            if opener is not None:
                block, next_idx = _consume_fence(unit, idx, opener, min_indent=bound)
                char, length = opener
                body = [b for b in block[1:] if b.strip()]
                if body and _fence_close(body[-1], char, length, min_indent=0 if bound else fence_min, max_indent=fence_min + 3):
                    body = body[:-1]
                if body:
                    return False
                residual.append("")
                idx = next_idx
                continue
        residual.append(line)
        idx += 1
    # Drop single- or multi-line Setext headings (contiguous non-blank plain
    # paragraph lines immediately underlined by `===` / `---` with no blank line).
    filtered_residual: list[str] = []
    r_idx = 0
    no_setext_before = 0
    while r_idx < len(residual):
        line = residual[r_idx]
        if (
            r_idx >= no_setext_before
            and line.strip()
            and _list_item_content_indent(line) is None
            and not _THEMATIC_BREAK_RE.match(line)
            and not re.match(r"^[ \t]*#{1,6}(?:\s|$)", line)
            and not _ANY_SETEXT_UNDERLINE_RE.match(line)
        ):
            look = r_idx + 1
            while look < len(residual) and residual[look].strip():
                cand = residual[look]
                if _ANY_SETEXT_UNDERLINE_RE.match(cand):
                    r_idx = look + 1
                    break
                if (
                    _list_item_content_indent(cand) is not None
                    or _THEMATIC_BREAK_RE.match(cand)
                    or re.match(r"^[ \t]*#{1,6}(?:\s|$)", cand)
                ):
                    break
                look += 1
            if r_idx == look + 1:
                continue
            no_setext_before = look
        filtered_residual.append(line)
        r_idx += 1
    return all(_line_is_non_proposal_marker(line) for line in filtered_residual)


CONTENT_KEYS = ("worked", "didnt", "improvements")
NEAR_DUPLICATE_OVERLAP = 0.8


def _norm_line(line: str) -> str:
    return " ".join(re.sub(r"^[-*+]\s+", "", line.strip()).split())


def _content_lines(reflection: Reflection) -> set[str]:
    if not reflection.structured:
        lines = reflection.raw.splitlines()
    else:
        lines = [line for key in CONTENT_KEYS for line in reflection.sections.get(key, "").splitlines()]
    return {norm for norm in map(_norm_line, lines) if norm}


def _didnt_lines(reflection: Reflection) -> set[str]:
    if not reflection.structured:
        return set()
    return {
        norm
        for line in reflection.sections.get("didnt", "").splitlines()
        if (norm := _norm_line(line))
    }


def _actionable_improvement_items(reflection: Reflection) -> set[tuple[str, str]]:
    """Return ``(kind, normalized_line)`` items from ``Improvements``.

    Kinds are ``"agnostic"`` (surviving generic proposals), ``"repo_specific"``
    (filtered repo-specific units/lines), and ``"ledger"`` (ledger-only lines).
    Tagging by kind ensures a line slated to be dropped inside a repo-specific
    unit can never cover a surviving generic proposal in a later copy, while
    reusing the unit-level parser keeps non-proposal headings (such as Setext
    headings) from inflating overlap (agent-harness#1631).
    """
    if not reflection.structured:
        return set()
    raw_imp = reflection.sections.get("improvements", "")
    if not raw_imp:
        return set()
    source_lines = reflection._improvement_source_lines or None
    units = (
        [list(unit) for unit in reflection._improvement_units]
        if reflection._improvement_units
        else _split_improvement_units(raw_imp)
    )
    out: set[tuple[str, str]] = set()
    unit_offset = 0
    for unit in units:
        cur_offset = unit_offset
        unit_offset += len(unit)
        if _unit_is_ledger(unit):
            out.update(("ledger", norm) for line in unit if (norm := _norm_line(line)))
            continue
        kept_pairs, removed_pairs = _strip_nested_ledger_lines_indexed(unit)
        without_ledger = [line for line, _ in kept_pairs]
        has_none_marker = any(
            classify_improvements(line) == "none" for line in without_ledger if line.strip()
        )
        for line, local_idx in removed_pairs:
            norm = _norm_line(line)
            if not norm:
                continue
            if _line_or_source_is_repo_specific(line, local_idx, cur_offset, source_lines):
                out.add(("repo_specific", norm))
            elif not has_none_marker:
                out.add(("ledger", norm))
        if any(
            _line_or_source_is_repo_specific(line, local_idx, cur_offset, source_lines)
            for line, local_idx in kept_pairs
        ):
            out.update(("repo_specific", norm) for line in without_ledger if (norm := _norm_line(line)))
            continue
        if not _unit_is_non_proposal(without_ledger):
            out.update(("agnostic", norm) for line in without_ledger if (norm := _norm_line(line)))
    return out


def _actionable_lines(reflection: Reflection) -> set[tuple[str, str]]:
    """Tagged items from friction and actionable proposal sections only.

    Tagging by section/disposition prevents lines from ``What worked`` (or
    filtered repo-specific units) from hiding new ``What didn't`` friction or
    surviving proposals during near-duplicate collapse (agent-harness#1631).
    """
    if not reflection.structured:
        return set()
    return {("didnt", line) for line in _didnt_lines(reflection)} | {
        (f"improvements:{kind}", line) for kind, line in _actionable_improvement_items(reflection)
    }


def _improvements_add_uncovered_evidence(
    reflection: Reflection, kept_actionable_imp_items: set[tuple[str, str]]
) -> bool:
    """True when ``reflection`` adds actionable Improvements items absent from ``kept``.

    Prevents a reflection carrying ledger-only, repo-specific, or surviving
    generic ``Improvements`` content from being collapsed into an earlier copy
    as a near-duplicate and archived (agent-harness#1655, agent-harness#1631).
    """
    return bool(_actionable_improvement_items(reflection) - kept_actionable_imp_items)


def _evaluate_improvements(
    text: str,
    skill_boilerplate: set[str] | frozenset[str] = frozenset(),
    *,
    source_lines: Sequence[Sequence[str]] | None = None,
    pre_split_units: Sequence[Sequence[str]] | None = None,
) -> tuple[str, str, int, int]:
    """Classify and filter an ``Improvements`` section.

    Returns ``(improvements_class, cleaned_text, bp_stripped_count, dropped_repo_specific)``.
    """
    stripped_repo_specific = False
    dropped_repo_specific = 0
    stripped_ledger = False
    units = (
        [list(unit) for unit in pre_split_units]
        if pre_split_units is not None
        else _split_improvement_units(text)
    )
    bp_stripped_count = 0
    surviving_units: list[list[str]] = []
    unit_offset = 0
    for unit in units:
        cur_offset = unit_offset
        unit_offset += len(unit)
        bp_pairs = [(line, idx) for idx, line in enumerate(unit) if _norm_line(line) in skill_boilerplate]
        bp_stripped_count += len(bp_pairs)
        if any(
            _line_or_source_is_repo_specific(line, idx, cur_offset, source_lines)
            for line, idx in bp_pairs
        ):
            stripped_repo_specific = True
        if _unit_is_ledger(unit):
            stripped_ledger = True
            if any(
                _line_or_source_is_repo_specific(line, idx, cur_offset, source_lines)
                for idx, line in enumerate(unit)
            ):
                stripped_repo_specific = True
            continue
        # Strip nested/wrapped ledger entries BEFORE classifying proposal content
        # or stripping boilerplate so a nested ledger ref cannot discard a generic
        # proposal and boilerplate removal cannot orphan a ledger continuation.
        kept_pairs, removed_pairs = _strip_nested_ledger_lines_indexed(unit)
        without_ledger = [line for line, _ in kept_pairs]
        if removed_pairs:
            stripped_ledger = True
        if any(
            _line_or_source_is_repo_specific(line, local_idx, cur_offset, source_lines)
            for line, local_idx in removed_pairs
        ):
            stripped_repo_specific = True
        if any(
            _line_or_source_is_repo_specific(line, local_idx, cur_offset, source_lines)
            for line, local_idx in kept_pairs
        ):
            bp_in_non_ledger = sum(
                1 for line in without_ledger if _norm_line(line) in skill_boilerplate
            )
            dropped_repo_specific += len(without_ledger) - bp_in_non_ledger
            continue
        kept_unit = [line for line in without_ledger if _norm_line(line) not in skill_boilerplate]
        if _unit_is_empty_fence(kept_unit):
            continue
        if kept_unit:
            surviving_units.append(kept_unit)
    # Decide substantive survival AFTER ledger/boilerplate removal so a
    # non-proposal marker paired with an indented ledger line cannot be
    # classified as agnostic and archived (agent-harness#1654).
    substantive_units = [unit for unit in surviving_units if not _unit_is_non_proposal(unit)]
    if substantive_units:
        cleaned = _strip_blank_edges([line for unit in surviving_units for line in unit])
        return "agnostic", cleaned, bp_stripped_count, dropped_repo_specific
    if dropped_repo_specific or stripped_repo_specific:
        return "repo_specific", "", bp_stripped_count, dropped_repo_specific
    non_blank_remaining = [
        line for unit in surviving_units for line in unit if line.strip()
    ]
    has_none_marker = any(
        classify_improvements(line) == "none" for line in non_blank_remaining
    )
    if stripped_ledger and not has_none_marker:
        return "ledger_only", "", bp_stripped_count, dropped_repo_specific
    cleaned = (
        _strip_blank_edges([line for unit in surviving_units for line in unit])
        if has_none_marker
        else ""
    )
    return ("none" if has_none_marker else "missing"), cleaned, bp_stripped_count, dropped_repo_specific


_DISPOSITION_RANK = {
    "missing": 0,
    "none": 0,
    "ledger_only": 1,
    "repo_specific": 1,
    "agnostic": 2,
}


def _dedup_signature(reflection: Reflection) -> tuple[bool, str]:
    """Return ``(has_didnt_friction, raw_improvements_class)`` for duplicate-preservation checks."""
    if not reflection.structured:
        return False, "missing"
    has_didnt = bool(redact(reflection.sections.get("didnt", ""), drop_ledger=False))
    raw_imp = reflection.sections.get("improvements", "")
    imp_class = (
        _evaluate_improvements(
            raw_imp,
            source_lines=reflection._improvement_source_lines or None,
            pre_split_units=reflection._improvement_units or None,
        )[0]
        if raw_imp
        else "missing"
    )
    return has_didnt, imp_class


def _mark_duplicates(reflections: list[Reflection]) -> None:
    """Collapse exact and near copies of the same skill/repo/branch/run.

    A near-copy is a re-emitted reflection (same run re-closed) whose own
    actionable lines (``What didn't`` and substantive/ledger/repo-specific
    ``Improvements to SKILL.md``, falling back to full content only when both
    are empty or the reflection is unstructured) are at least
    ``NEAR_DUPLICATE_OVERLAP`` contained in an earlier kept one, without adding
    new friction or uncovered proposal lines (agent-harness#1631). Copies are
    never collapsed across runs: identical reports from independent runs are
    recurring evidence, not duplicates.

    Because the grouping key is ``(skill, repo_hash, branch_slug, run_id)``
    (harness-prefixed skill, without the scan root), deduplication is effectively
    cross-root across different roots for the same harness skill. Legacy flat
    reflections that lack ``repo_hash`` or ``branch_slug`` are skipped so
    unidentifiable legacy copies are never falsely collapsed.
    """
    kept_by_group: dict[
        tuple[str, str, str, str],
        list[tuple[Reflection, set[str], set[tuple[str, str]], set[str], set[tuple[str, str]], bool, str]],
    ] = defaultdict(list)
    for reflection in reflections:
        if reflection.excluded or not reflection.repo_hash or not reflection.branch_slug:
            continue
        group = (*reflection.group, reflection.run_id)
        lines = _content_lines(reflection)
        didnt_lines = _didnt_lines(reflection)
        actionable_imp_items = _actionable_improvement_items(reflection)
        actionable = _actionable_lines(reflection)
        has_didnt, imp_class = _dedup_signature(reflection)
        reflection_non_archivable = not has_didnt and imp_class in {"ledger_only", "repo_specific"}
        for (
            kept_reflection,
            kept_lines,
            kept_actionable,
            kept_didnt_lines,
            kept_actionable_imp_items,
            kept_has_didnt,
            kept_imp_class,
        ) in kept_by_group[group]:
            if actionable:
                if len(actionable & kept_actionable) / len(actionable) < NEAR_DUPLICATE_OVERLAP:
                    continue
            elif not lines or len(lines & kept_lines) / len(lines) < NEAR_DUPLICATE_OVERLAP:
                continue
            if has_didnt and not kept_has_didnt:
                continue
            if didnt_lines - kept_didnt_lines:
                continue
            if _DISPOSITION_RANK[imp_class] > _DISPOSITION_RANK[kept_imp_class]:
                continue
            kept_non_archivable = (
                not kept_has_didnt and kept_imp_class in {"ledger_only", "repo_specific"}
            )
            if reflection_non_archivable and not kept_non_archivable:
                continue
            if _improvements_add_uncovered_evidence(reflection, kept_actionable_imp_items):
                continue
            # Preserve richer `Skills read this run` evidence from the duplicate on
            # the kept twin without counting the run twice (agent-harness#1586).
            if kept_reflection.skills_read:
                kept_skills, kept_extra = _header_field_counted(kept_reflection.skills_read)
                kept_reflection.ingested_control_chars += kept_extra
                kept_reflection.skills_read = kept_skills
                kept_reflection.skills_read_extracted = True
            elif not kept_reflection.skills_read_extracted:
                kept_skills, kept_extra = _extract_skills_read_counted(
                    kept_reflection.sections.get("run_context", "")
                )
                kept_reflection.ingested_control_chars += kept_extra
                kept_reflection.skills_read = kept_skills
                kept_reflection.skills_read_extracted = True
            else:
                kept_skills = ""

            if reflection.skills_read:
                incoming_skills, inc_extra = _header_field_counted(reflection.skills_read)
                reflection.ingested_control_chars += inc_extra
                reflection.skills_read = incoming_skills
                reflection.skills_read_extracted = True
            elif not reflection.skills_read_extracted:
                incoming_skills, inc_extra = _extract_skills_read_counted(
                    reflection.sections.get("run_context", "")
                )
                reflection.ingested_control_chars += inc_extra
                reflection.skills_read = incoming_skills
                reflection.skills_read_extracted = True
            else:
                incoming_skills = ""

            merged_skills = _merge_skills_read(kept_skills, incoming_skills)
            if merged_skills:
                kept_reflection.skills_read = merged_skills
                kept_reflection.skills_read_extracted = True
            reflection.excluded = f"duplicate_of:{kept_reflection.id}"
            break
        if reflection.excluded:
            continue
        kept_by_group[group].append(
            (reflection, lines, actionable, didnt_lines, actionable_imp_items, has_didnt, imp_class)
        )


def apply_quality_filter(
    reflections: list[Reflection],
    *,
    per_branch_cap: int = DEFAULT_PER_BRANCH_CAP,
    boilerplate_min: int = DEFAULT_BOILERPLATE_MIN,
) -> list[str]:
    """Mark exclusions in place and strip boilerplate; returns the boilerplate lines removed.

    Order matters. Duplicates collapse first so one copied reflection cannot make
    its own lines look like cross-run boilerplate. Repeated one-repo ledger lines
    and repeated one-repo lines carrying a ref, path or URL within the same skill
    are stripped from What worked and Improvements before classification.
    Repo-specific proposal lines are dropped at line granularity so generic
    sibling proposals still reach the aggregator; when no agnostic proposal
    survives, the Improvements section is dropped while usable friction stays
    intact, and the per-branch cap keeps the newest usable reflections.
    """
    _mark_duplicates(reflections)

    line_counts: Counter[tuple[str, str]] = Counter()
    line_repos: dict[tuple[str, str], set[str]] = defaultdict(set)
    for reflection in reflections:
        if not reflection.excluded:
            ledger_lines = {
                _norm_line(line)
                for key in ("worked", "improvements")
                for line in reflection.sections.get(key, "").splitlines()
            }
            for line in ledger_lines:
                if len(line) >= BOILERPLATE_MIN_CHARS and (
                    line.lower().startswith(_LEDGER_PREFIXES) or classify_improvements(line) == "repo_specific"
                ):
                    skill_line = (reflection.bare_skill, line)
                    line_counts[skill_line] += 1
                    line_repos[skill_line].add(reflection.repo_hash)
    boilerplate_by_skill: dict[str, set[str]] = defaultdict(set)
    for (bare_skill, line), count in line_counts.items():
        if count >= boilerplate_min and len(line_repos[(bare_skill, line)]) == 1:
            boilerplate_by_skill[bare_skill].add(line)

    for reflection in reflections:
        if reflection.excluded:
            continue
        skill_boilerplate = boilerplate_by_skill.get(reflection.bare_skill, ())
        if "worked" in reflection.sections:
            original = reflection.sections["worked"].splitlines()
            kept = [line for line in original if _norm_line(line) not in skill_boilerplate]
            if len(kept) != len(original):
                reflection.notes.append(f"boilerplate_stripped:worked:{len(original) - len(kept)}")
            reflection.sections["worked"] = _strip_blank_edges(kept)

        if "improvements" in reflection.sections:
            # Group into Markdown proposal units BEFORE stripping boilerplate lines so
            # boilerplate removal cannot split a wrapped repo-specific bullet and leave
            # its continuation behind as a false generic proposal (agent-harness#1654).
            imp_class, cleaned, bp_stripped_count, dropped_repo_specific = _evaluate_improvements(
                reflection.sections["improvements"],
                skill_boilerplate,
                source_lines=reflection._improvement_source_lines or None,
                pre_split_units=reflection._improvement_units or None,
            )
            reflection._improvement_source_lines = ()
            reflection._improvement_units = ()
            if bp_stripped_count:
                reflection.notes.append(f"boilerplate_stripped:improvements:{bp_stripped_count}")
            reflection.sections["improvements"] = cleaned
            reflection.improvements_class = imp_class
            if imp_class == "agnostic" and dropped_repo_specific:
                reflection.notes.append(
                    f"lines_dropped:improvements:repo_specific:{dropped_repo_specific}"
                )
            elif imp_class == "repo_specific":
                reflection.notes.append("improvements_repo_specific")
                reflection.notes.append("section_dropped:improvements:repo_specific")
            elif imp_class == "ledger_only":
                reflection.notes.append("improvements_ledger_only")
        else:
            reflection.improvements_class = "missing"
        for key in CONTENT_KEYS:
            if key in reflection.sections:
                reflection.sections[key] = redact(
                    reflection.sections[key], drop_ledger=key != "didnt", bulleted_ledger=key == "improvements",
                )
        eligible_proposal = reflection.improvements_class == "agnostic" and bool(reflection.sections.get("improvements"))
        if reflection.structured and not reflection.sections.get("didnt") and not eligible_proposal:
            if reflection.improvements_class == "repo_specific":
                reflection.excluded = "improvements_repo_specific"
            elif reflection.improvements_class == "ledger_only":
                reflection.excluded = "improvements_ledger_only"
            else:
                reflection.excluded = "no_friction_or_proposal"

    groups: dict[tuple[str, str, str], list[Reflection]] = defaultdict(list)
    for reflection in reflections:
        if not reflection.excluded:
            groups[reflection.group].append(reflection)
    for members in groups.values():
        members.sort(key=lambda r: (r.timestamp, r.run_id), reverse=True)
        for reflection in members[per_branch_cap:]:
            reflection.excluded = f"per_branch_cap:{per_branch_cap}"
    return sorted({line for lines in boilerplate_by_skill.values() for line in lines})


def collect(
    roots: Sequence[Path] | None = None,
    *,
    min_reflections: int = 2,
    per_branch_cap: int = DEFAULT_PER_BRANCH_CAP,
    boilerplate_min: int = DEFAULT_BOILERPLATE_MIN,
) -> tuple[Corpus, list[str]]:
    roots = _dedup_roots(roots if roots is not None else default_roots())
    scanned: list[Reflection] = []
    out_of_scope: list[Path] = []
    for root in roots:
        # A symlinked file, or one whose real location leaves its reflections dir, is
        # never read; it counts as out of scope.
        for skill, path in iter_reflection_paths(root, skipped=out_of_scope):
            reflection = read_reflection(root, skill, path)
            if reflection is None or reflection.bare_skill not in IN_SCOPE_SKILLS:
                out_of_scope.append(path)
                continue
            if not _within(path.resolve(), root.resolve()):
                reflection.in_root = False
                reflection.notes.append("outside_root:not_archivable")
            scanned.append(reflection)
    scanned.sort(key=lambda r: (r.bare_skill, r.skill, r.repo_hash, r.branch_slug, r.timestamp, str(r.path)))
    for index, reflection in enumerate(scanned, start=1):
        reflection.id = f"R{index:04d}"
    boilerplate = apply_quality_filter(scanned, per_branch_cap=per_branch_cap, boilerplate_min=boilerplate_min)
    return Corpus(roots=roots, scanned=scanned, out_of_scope=out_of_scope, min_reflections=min_reflections), boilerplate


def inventory(corpus: Corpus) -> dict[str, object]:
    by_root: list[dict[str, object]] = []
    for root in corpus.roots:
        count = sum(1 for r in corpus.scanned if r.root == root)
        by_root.append({"root": str(root), "count": count})
    exclusions = Counter((r.excluded or "").split(":")[0] for r in corpus.scanned if r.excluded)
    return {
        "total": len(corpus.scanned),
        "admitted": len(corpus.admitted),
        "roots": by_root,
        "by_skill": {skill: len(items) for skill, items in corpus.admitted_by_skill().items()},
        "excluded": dict(sorted(exclusions.items())),
        "out_of_scope": len(corpus.out_of_scope),
        "min_reflections": corpus.min_reflections,
        "ready_skills": corpus.ready_skills(),
        "due": corpus.due,
    }


_HEADING_LINE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+(.*?))?[ \t]*$")
_FENCE_LINE = re.compile(r"^ {0,3}(?:`{3,}|~{3,})")


def quote_body(text: str) -> str:
    """Reflection text as inert bundle content: it cannot open a heading or a fence.

    Control characters other than ``\\n`` and ``\\t`` are removed first so a leading control
    byte cannot hide a heading or fence opener. A heading line (up to three leading spaces)
    is then demoted to bold text, and a line that would open a code fence is indented so it
    is literal text, so one entry can neither forge another entry's header nor swallow the
    entries after it.
    """
    cleaned, _ = _strip_control_chars(text)
    lines = []
    for line in cleaned.split("\n"):
        heading = _HEADING_LINE.match(line)
        if heading:
            line = f"**{heading.group(1)}**" if heading.group(1) else ""
        elif _FENCE_LINE.match(line):
            line = "    " + line
        lines.append(line)
    return "\n".join(lines)


def _header_field_counted(value: str) -> tuple[str, int]:
    """One inert line with control-char count: sanitize before collapsing whitespace and quoting."""
    sanitized, removed = _sanitize_text(value)
    return quote_body(" ".join(sanitized.split())), removed


def _header_field(value: str) -> str:
    """One inert line: a file name can carry any line separator, so collapse all whitespace."""
    return _header_field_counted(value)[0]


def _source_token(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, allow_nan=False).encode()).hexdigest()[:16] if all(parts) else "unknown"


_BUNDLE_SECTION_LABELS = (
    ("worked", "What worked"),
    ("didnt", "What didn't"),
    ("improvements", "Improvements to SKILL.md"),
)


def _render_reflection_entry(reflection: Reflection) -> tuple[list[str], int]:
    """Render one admitted reflection into inert Markdown lines and return ``(lines, render_controls_stripped)``."""
    removed = 0
    skill_hdr, n_skill = _header_field_counted(reflection.skill)
    ts_hdr, n_ts = _header_field_counted(reflection.timestamp)
    removed += n_skill + n_ts
    entry = [
        f"### {reflection.id} — {skill_hdr} — {ts_hdr}",
        (
            f"**Source**: repo {_source_token(reflection.repo_hash)}; "
            f"branch {_source_token(reflection.repo_hash, reflection.branch_slug)}; "
            f"run {_source_token(reflection.repo_hash, reflection.branch_slug, reflection.run_id)}"
        ),
    ]
    if reflection.skills_read:
        skills_read, n_skills = _header_field_counted(reflection.skills_read)
        removed += n_skills
    elif not reflection.skills_read_extracted:
        skills_read, n_skills = _extract_skills_read_counted(
            reflection.sections.get("run_context", "")
        )
        removed += n_skills
    else:
        skills_read = ""
    if skills_read:
        entry.append(f"**Skills read this run**: {skills_read}")
    if reflection.structured:
        for key, label in _BUNDLE_SECTION_LABELS:
            body = reflection.sections.get(key, "")
            if body:
                sanitized_body, n_body = _sanitize_text(body)
                removed += n_body
                quoted = quote_body(sanitized_body)
                if quoted.strip():
                    entry += [f"**{label}**", quoted, ""]
    else:
        if reflection.raw_run_context_stripped:
            sanitized_raw, n_raw = _sanitize_text(reflection.raw)
            removed += n_raw
        else:
            raw_lines = (reflection.raw or "").replace("\r\n", "\n").split("\n")
            cleaned_raw, n_raw = _strip_control_chars(reflection.raw)
            removed += n_raw
            _, kept_indices = _strip_run_context_with_indices(cleaned_raw)
            if kept_indices:
                kept_raw = "\n".join(raw_lines[i] for i in kept_indices)
                sanitized_raw, _ = _sanitize_text(kept_raw)
            else:
                sanitized_raw = ""
        if sanitized_raw:
            redacted_raw = redact(sanitized_raw)
            final_raw, n_extra = _sanitize_text(redacted_raw)
            removed += n_extra
            body = quote_body(final_raw)
        else:
            body = ""
        if body.strip():
            entry += ["**unstructured**", body, ""]
        else:
            entry.append("")
    return entry, removed


def render_bundle(corpus: Corpus) -> str:
    """The aggregator's input: admitted reflections grouped by bare skill.

    Every reflection-derived string passes three-view credential redaction and C0/C1
    control-character removal (preserving ``\\n`` and ``\\t``) before ``quote_body``;
    entry headers and group headings are forced onto one line, and control-character
    removals are recorded idempotently on each reflection's manifest notes
    (Consiliency/agent-harness#1376).
    """
    lines = ["# Reflections to aggregate", "", f"min_reflections: {corpus.min_reflections}", ""]
    for skill, items in corpus.admitted_by_skill().items():
        lines += [f"## {_header_field(skill)} ({len(items)} reflections)", ""]
        for reflection in items:
            entry_lines, render_removed = _render_reflection_entry(reflection)
            total_removed = reflection.ingested_control_chars + render_removed
            _record_control_chars_note(reflection.notes, total_removed)
            lines.extend(entry_lines)
    return "\n".join(lines).rstrip() + "\n"


# Exclusions whose reflection carries no evidence a later pass could use.
# ``duplicate_of`` is conditional: a duplicate is consumed only when its kept twin
# is also consumed in this pass (agent-harness#1657).
ARCHIVABLE_EXCLUSIONS = ("duplicate_of", "no_friction_or_proposal")
_UNCONDITIONAL_ARCHIVABLE_EXCLUSIONS = frozenset(ARCHIVABLE_EXCLUSIONS) - {"duplicate_of"}


def _duplicate_target_id(excluded: str | None) -> str | None:
    if not excluded:
        return None
    prefix, sep, target = excluded.partition(":")
    if prefix == "duplicate_of" and sep and target:
        return target
    return None


def consumed(corpus: Corpus) -> list[Reflection]:
    """Reflections this pass uses up, so the editor may archive them.

    That is the admitted reflections of ready skills (they feed the plan),
    reflections excluded as having no friction and no proposal, and duplicates
    (``duplicate_of:<id>``) whose kept twin is also consumed in this pass. Every
    other reflection stays in place: admitted ones of a skill below the threshold
    (and their duplicates) so evidence can accumulate, duplicates of non-consumed
    reflections, and the rest of the excluded ones (a dropped repo-specific or
    ledger-only proposal with no friction, per-branch cap, oversized) because they
    may still be evidence. Repo-specific Improvements are removed without dropping usable
    friction. A reflection whose real location leaves its scan root is never
    consumed, because ``archive`` would refuse it.
    """
    ready = set(corpus.ready_skills())
    consumed_indices: set[int] = set()
    consumed_ids: set[str] = set()
    for idx, reflection in enumerate(corpus.scanned):
        if not reflection.in_root:
            continue
        reason = (reflection.excluded or "").split(":", 1)[0]
        if (reflection.excluded is None and reflection.bare_skill in ready) or (
            reason in _UNCONDITIONAL_ARCHIVABLE_EXCLUSIONS
        ):
            consumed_indices.add(idx)
            if reflection.id:
                consumed_ids.add(reflection.id)
    changed = True
    while changed:
        changed = False
        for idx, reflection in enumerate(corpus.scanned):
            if idx in consumed_indices or not reflection.in_root:
                continue
            target_id = _duplicate_target_id(reflection.excluded)
            if target_id is not None and target_id in consumed_ids:
                consumed_indices.add(idx)
                if reflection.id:
                    consumed_ids.add(reflection.id)
                changed = True
    return [reflection for idx, reflection in enumerate(corpus.scanned) if idx in consumed_indices]


def _cap_manifest_line(text: str) -> str:
    if len(text) <= MAX_MANIFEST_BOILERPLATE_LINE_CHARS:
        return text
    return text[:MAX_MANIFEST_BOILERPLATE_LINE_CHARS].rstrip() + "…"


def _sanitize_boilerplate_line(line: str) -> str:
    """Sanitize intact boilerplate line before URL/path redaction and manifest capping."""
    sanitized, _ = _sanitize_text(line)
    redacted = redact(sanitized)
    final, _ = _sanitize_text(redacted)
    return _cap_manifest_line(final)


def _manifest_notes(reflection: Reflection) -> list[str]:
    notes = list(reflection.notes)
    render_removed = _render_reflection_entry(reflection)[1] if reflection.excluded is None else 0
    total_removed = reflection.ingested_control_chars + render_removed
    _record_control_chars_note(notes, total_removed)
    return notes


def manifest(corpus: Corpus, boilerplate: list[str]) -> dict[str, object]:
    inv = inventory(corpus)
    sanitized_by_skill: dict[str, int] = {}
    for bare_skill, count in inv["by_skill"].items():  # type: ignore[union-attr]
        key = _header_field(str(bare_skill))
        sanitized_by_skill[key] = sanitized_by_skill.get(key, 0) + int(count)
    inv["by_skill"] = sanitized_by_skill
    inv["ready_skills"] = list(dict.fromkeys(_header_field(str(s)) for s in inv["ready_skills"]))  # type: ignore[union-attr]
    return {
        "inventory": inv,
        # The planner reads this file too, so stripped lines get the same redaction
        # and are capped at MAX_MANIFEST_BOILERPLATE_LINE_CHARS plus an ellipsis.
        "boilerplate_lines_stripped": [_sanitize_boilerplate_line(line) for line in boilerplate],
        "reflections_consumed": [str(r.path) for r in consumed(corpus)],
        "reflections": [
            {
                "id": r.id,
                "path": str(r.path),
                "skill": _header_field(r.skill),
                "bare_skill": _header_field(r.bare_skill),
                "repo_hash": _header_field(r.repo_hash),
                "branch_slug": _header_field(r.branch_slug),
                "improvements": r.improvements_class,
                "excluded": r.excluded,
                "notes": _manifest_notes(r),
            }
            for r in corpus.scanned
        ],
    }


def render_rule_registry(rules: Sequence[Rule]) -> str:
    """agent-harness#1321 (REPORT 1.14/1.15): the shipped rule->enforcer registry as
    the aggregator reads it. Unlike ``bundle.md`` this is trusted package data, so it
    is a separate artifact; the aggregator's structural-mechanism gate and ladder
    level are decided against it."""
    lines = [
        "# Rule enforcement registry",
        "",
        "Shipped skill rules and what refuses a violation of each "
        "(`phase_loop_runtime/rule_enforcement.json`). Statuses: `enforced` (named code "
        "refuses a violation), `unenforced/gap` (a mechanism could exist and does not "
        "yet; `tracking` names its issue), `unenforced/judgment` (prose is the correct, "
        "final level).",
        "",
    ]
    for rule in sorted(rules, key=lambda r: r.id):
        status = rule.status if rule.status == "enforced" else f"{rule.status}/{rule.unenforced_reason}"
        lines.append(f"- `{rule.id}` — skill `{rule.skill}` — **{status}**")
        lines.append(f"  - rule: {json.dumps(rule.quote, ensure_ascii=False, allow_nan=False)}")
        for enforcer in rule.enforcers:
            where = enforcer.module if enforcer.kind == "module" else enforcer.path
            lines.append(f"  - enforcer: {enforcer.kind} `{where}:{enforcer.symbol}`")
        if rule.tracking:
            lines.append(f"  - tracking: {rule.tracking}")
    return "\n".join(lines) + "\n"


def write_corpus(corpus: Corpus, boilerplate: list[str], out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle = out_dir / "bundle.md"
    manifest_path = out_dir / "manifest.json"
    registry = out_dir / "rule_enforcement.md"
    bundle.write_text(render_bundle(corpus), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest(corpus, boilerplate), indent=2, allow_nan=False) + "\n", encoding="utf-8")
    registry.write_text(render_rule_registry(load_registry()), encoding="utf-8")
    return {"bundle": bundle, "manifest": manifest_path, "rule_registry": registry}


def _allowed_archive_roots(roots: Sequence[Path] | None) -> list[Path]:
    """Authorized archive roots in deterministic precedence order (explicit ``roots`` first, then configured defaults)."""
    return [
        Path(os.path.abspath(Path(root).expanduser()))
        for root in [*(roots or ()), *_configured_default_roots()]
    ]


def archive_target(path: Path, *, roots: Sequence[Path] | None = None) -> Path:
    if roots is not None:
        allowed = _allowed_archive_roots(roots)
        candidate = Path(os.path.abspath(Path(path).expanduser()))
        location = _archivable_location(candidate, allowed)
        if location is None:
            raise ValueError(f"not an unarchived reflection: {path}")
        reflections_dir, rel_parts = location
        return _archive_destination(reflections_dir, rel_parts)
    parts = path.parts
    skill_matches = [
        i for i in range(1, len(parts)) if parts[i] == "reflections" and split_skill(parts[i - 1]) is not None
    ]
    if len(skill_matches) > 1:
        raise ValueError(f"ambiguous reflections root in path: {path}")
    if len(skill_matches) == 1:
        reflections_idx = skill_matches[0]
    else:
        plain_matches = [i for i, part in enumerate(parts) if part == "reflections"]
        if len(plain_matches) != 1:
            raise ValueError(f"not an unarchived reflection: {path}")
        reflections_idx = plain_matches[0]
    rel_parts = parts[reflections_idx + 1:]
    if not rel_parts or _is_archived_rel(rel_parts):
        raise ValueError(f"not an unarchived reflection: {path}")
    return _archive_destination(Path(*parts[:reflections_idx + 1]), rel_parts)


def _archivable_location(path: Path, roots: Sequence[Path]) -> tuple[Path, tuple[str, ...]] | None:
    """Return ``(reflections_dir, rel_parts)`` if ``path`` is an unarchived reflection under ``roots``."""
    if path.suffix != ".md" or path.is_symlink():
        return None
    for root in roots:
        try:
            rel = path.relative_to(root).parts
        except ValueError:
            continue
        split = split_skill(rel[0]) if rel else None
        if len(rel) < 3 or split is None or split[1] not in IN_SCOPE_SKILLS or rel[1] != "reflections" or _is_archived_rel(rel[2:]):
            continue
        reflections_dir = root / rel[0] / "reflections"
        if not path.exists():
            return reflections_dir, rel[2:]
        real = path.resolve()
        if _within(real, reflections_dir.resolve()) and _within(real, root.resolve()):
            return reflections_dir, rel[2:]
    return None


def _archivable(path: Path, roots: Sequence[Path]) -> bool:
    """``path`` is an unarchived ``<root>/<harness>-<skill>/reflections/**.md`` for one of ``roots``.

    The skill must be one the loop covers. The path is never a symlink, and its real
    location stays inside both that skill's reflections dir and the resolved root, so
    a symlinked skill or reflections dir cannot carry the move outside the root.
    """
    return _archivable_location(path, roots) is not None


def archive(
    paths: Iterable[Path], *, roots: Sequence[Path] | None = None, dry_run: bool = False
) -> list[tuple[Path, Path]]:
    """Move consumed reflections to a sibling ``archive/`` (same repo/branch subtree).

    Every path must lie under ``default_roots()`` or one of ``roots`` (never a root
    named by the manifest being archived). All paths are checked before anything
    moves, so one out-of-root path moves nothing and raises ``ValueError``. A path
    that no longer exists (already archived) is skipped.
    """
    allowed = _allowed_archive_roots(roots)
    candidates = [Path(os.path.abspath(Path(path).expanduser())) for path in paths]
    locations = [(path, _archivable_location(path, allowed)) for path in candidates]
    refused = [path for path, loc in locations if loc is None]
    if refused:
        raise ValueError(f"refusing to archive {len(refused)} path(s) outside every skill reflections root: {refused[0]}")
    moves = []
    for path, loc in locations:
        assert loc is not None
        if not path.is_file():
            continue
        reflections_dir, rel_parts = loc
        target = _archive_destination(reflections_dir, rel_parts)
        cur = reflections_dir
        for part in target.parent.relative_to(reflections_dir).parts:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"archive directory is a symlink: {cur}")
        if target.exists():
            raise FileExistsError(f"archive target already exists: {target}")
        moves.append((path, target))
    if not dry_run:
        for source, target in moves:
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
    return moves


def _expand_excluded_duplicates(data: Mapping[str, object], excludes: set[Path]) -> set[Path]:
    """Keep consumed ``duplicate_of:<id>`` copies in place when their kept twin is excluded."""
    entries = data.get("reflections")
    if not isinstance(entries, list) or not excludes:
        return set(excludes)
    expanded = set(excludes)
    id_to_path: dict[str, Path] = {}
    dup_edges: list[tuple[str, str, Path]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rid = entry.get("id")
        raw_path = entry.get("path")
        if not isinstance(raw_path, str):
            continue
        resolved = Path(raw_path).resolve()
        if isinstance(rid, str) and rid:
            id_to_path[rid] = resolved
        raw_excluded = entry.get("excluded")
        target = _duplicate_target_id(raw_excluded if isinstance(raw_excluded, str) else None)
        if target is not None:
            dup_edges.append((rid if isinstance(rid, str) else "", target, resolved))
    excluded_ids = {rid for rid, path in id_to_path.items() if path in expanded}
    changed = True
    while changed:
        changed = False
        for rid, target, path in dup_edges:
            if target in excluded_ids and path not in expanded:
                expanded.add(path)
                if rid:
                    excluded_ids.add(rid)
                changed = True
    return expanded


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m phase_loop_runtime.reflection_corpus")
    sub = parser.add_subparsers(dest="command", required=True)
    collect_cmd = sub.add_parser("collect", help="Enumerate, parse and filter reflections; with --out-dir, write bundle.md, manifest.json and rule_enforcement.md.")
    collect_cmd.add_argument("--root", action="append", type=Path, help="Skill root to scan (repeatable). Default: every harness root.")
    collect_cmd.add_argument("--out-dir", type=Path)
    collect_cmd.add_argument("--min-reflections", type=int, default=2)
    collect_cmd.add_argument("--per-branch-cap", type=int, default=DEFAULT_PER_BRANCH_CAP)
    collect_cmd.add_argument("--boilerplate-min", type=int, default=DEFAULT_BOILERPLATE_MIN)
    archive_cmd = sub.add_parser("archive", help="Archive consumed paths from a manifest, except those named with --exclude.")
    archive_cmd.add_argument("--manifest", type=Path, required=True)
    archive_cmd.add_argument(
        "--root", action="append", type=Path, default=[],
        help="Extra skill root the consumed paths may live under (repeatable). Every harness root and PHASE_LOOP_SKILL_BUNDLE are always allowed.",
    )
    archive_cmd.add_argument(
        "--exclude", type=Path, action="append", default=[],
        help="Leave this consumed path (and its consumed duplicate_of copies) in place.",
    )
    archive_cmd.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "collect":
        corpus, boilerplate = collect(
            args.root,
            min_reflections=args.min_reflections,
            per_branch_cap=args.per_branch_cap,
            boilerplate_min=args.boilerplate_min,
        )
        summary: dict[str, object] = inventory(corpus)
        if args.out_dir:
            summary["artifacts"] = {key: str(path) for key, path in write_corpus(corpus, boilerplate, args.out_dir).items()}
        print(json.dumps(summary, indent=2, allow_nan=False))
        return 0

    data = _loads_strict(args.manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("reflection corpus manifest must be a JSON object")
    consumed_paths = [Path(p) for p in data.get("reflections_consumed", [])]
    excludes = {path.resolve() for path in args.exclude}
    unmatched = excludes - {path.resolve() for path in consumed_paths}
    if unmatched:
        print(json.dumps({"error": "--exclude matches no consumed reflection", "paths": sorted(map(str, unmatched))}, allow_nan=False), file=sys.stderr)
        return 1
    effective_excludes = _expand_excluded_duplicates(data, excludes)
    paths = [path for path in consumed_paths if path.resolve() not in effective_excludes]
    try:
        moves = archive(paths, roots=args.root, dry_run=args.dry_run)
    except (ValueError, FileExistsError) as exc:
        print(json.dumps({"error": str(exc)}, allow_nan=False), file=sys.stderr)
        return 1
    left = len(consumed_paths) - len(paths)
    print(json.dumps({"dry_run": args.dry_run, "archived": len(moves), "left_in_place": left}, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
