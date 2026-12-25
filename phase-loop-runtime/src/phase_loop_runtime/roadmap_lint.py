"""Mechanical lint for phase-plan roadmap specs.

Single source of truth for roadmap validation. The skill-bundle script
``<harness>-phase-roadmap-builder/scripts/validate_roadmap.py`` is a thin shim
over this module, and the CLI exposes it as ``phase-loop validate-roadmap`` so
validation is always available wherever ``phase_loop_runtime`` is installed —
even on slim skill installs where the bundle ``scripts/`` dir is absent.

Checks (all run even if earlier ones fail so the author sees every issue):

  (A) Required top-level headings present.
  (B) Each ``### Phase N — <Name> (<ALIAS>)`` block carries the required fields.
  (C) Phase numbers non-decreasing; aliases unique.
  (D) IF-gate IDs match ``IF-0-<ALIAS>-\\d+`` and reconcile with phase Produces.
  (E) ``**Depends on**`` references only existing earlier-phase aliases.
  (F) The phase dependency DAG is acyclic.
  (G) Every phase declares a lane-count / partition hint (or is preamble).
  (H) EC-<ALIAS>-<N> goal IDs on exit-criteria reconcile (agent-harness#211):
      all-or-none per phase, alias-scoped, unique (gaps allowed, never renumber).

Zero external deps (stdlib only). Parses by regex on stable headings — not a
full Markdown parser.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import subprocess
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
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Set


# ---------------------------------------------------------------------------
# Data model

@dataclass
class Phase:
    number: int
    name: str
    alias: str
    objective: str = ""
    exit_criteria: List[str] = field(default_factory=list)
    scope_notes: str = ""
    non_goals: str = ""
    key_files: List[str] = field(default_factory=list)
    depends_on: List[str] = field(default_factory=list)  # aliases, or [] if (none)
    produces: List[str] = field(default_factory=list)    # IF-gate ids
    raw_body: str = ""
    # agent-harness#211: parallel to `exit_criteria`, each element is the item-LEADING
    # `EC-<ALIAS>-<N>` goal ID or None. `exit_criteria` stays List[str] for API-compat.
    exit_criteria_ids: List[Optional[str]] = field(default_factory=list)

    @property
    def declared_exit_criteria_ids(self) -> List[str]:
        """The non-None goal IDs declared on this phase's exit-criteria, in order."""
        return [eid for eid in self.exit_criteria_ids if eid]


# ---------------------------------------------------------------------------
# Parsing

TOP_HEADING_RE = re.compile(r"^## +(?P<name>[^\n]+?)\s*$", re.MULTILINE)
PHASE_HEADING_RE = re.compile(
    r"^### +Phase[^\S\r\n]+(?P<num>\d+)(?P<decimal>\.\d+)?(?P<letter>[A-Z]?)[^\S\r\n]*"
    r"[—\-][^\S\r\n]*(?P<name>[^\r\n]+?)[^\S\r\n]*"
    r"\([^\S\r\n]*(?P<alias>[A-Za-z0-9]+)(?:[^\S\r\n]*,[^)\r\n]*)?[^\S\r\n]*\)[^\S\r\n]*\r?$",
    re.MULTILINE,
)
ANY_PHASE_HEADING_RE = re.compile(
    r"^(?:[^\S\n]|\ufeff)*#+[^\S\n]*phase[^\S\n]*\d[^\n]*$",
    re.MULTILINE | re.IGNORECASE,
)
PHASE_BODY_FIELD_RE = re.compile(r"^(?:[^\S\n]|\ufeff)*\*\*Key files\*\*[^\n]*$")
CODE_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\n]*)$")
FIELD_RE_TEMPLATE = r"^\*\*{label}\*\*\s*\n(?P<body>(?:(?!^\*\*|^### |^## ).*\n?)+)"
ALIAS_TOKEN_RE = re.compile(r"`([A-Za-z][A-Za-z0-9]*)`|\b([A-Z][A-Z0-9]{1,40}|[Pp]\d+[A-Za-z]?)\b")

REQUIRED_TOP_HEADINGS = [
    "Context",
    "Phases",
    "Top Interface-Freeze Gates",
    "Phase Dependency DAG",
    "Execution Notes",
    "Verification",
]

IF_GATE_RE = re.compile(r"\bIF-0-([A-Za-z0-9]+)-(\d+)\b")
# agent-harness#211: goal IDs on exit-criteria, mirroring the IF-gate scheme.
# `EC_ID_LEADING_RE` matches only an item-LEADING id (a declaration/reference counts
# only at the start of a checkbox item, never a prose mention elsewhere).
EC_ID_LEADING_RE = re.compile(r"^EC-([A-Za-z0-9]+)-(\d+)\b")
PREAMBLE_MARKER_RE = re.compile(r"preamble\s*/\s*interface-only|interface-freeze-only|preamble phase", re.IGNORECASE)


def _without_fenced_code(text: str) -> str:
    """Blank fenced examples without changing source offsets or line numbers."""
    fence = ""
    lines: List[str] = []
    for line in text.split("\n"):
        match = CODE_FENCE_RE.match(line.removesuffix("\r"))
        if fence:
            if (
                match
                and match.group(1)[0] == fence[0]
                and len(match.group(1)) >= len(fence)
                and not match.group(2).strip(" \t")
            ):
                fence = ""
        elif match and (match.group(1)[0] != "`" or "`" not in match.group(2)):
            fence = match.group(1)
        else:
            lines.append(line)
            continue
        lines.append("".join(char if char in "\r\n" else " " for char in line))
    return "\n".join(lines)


def _extract_top_sections(text: str) -> Dict[str, str]:
    sections: Dict[str, str] = {}
    matches = list(TOP_HEADING_RE.finditer(text))
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        sections[m.group("name").strip()] = text[start:end]
    return sections


def _next_top_heading(text: str, start: int) -> int:
    m = TOP_HEADING_RE.search(text, start)
    return m.start() if m else len(text)


def _extract_phases(text: str) -> List[Phase]:
    phases: List[Phase] = []
    prose = _without_fenced_code(text)
    matches = list(PHASE_HEADING_RE.finditer(prose))
    for i, m in enumerate(matches):
        body_start = m.end()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else _next_top_heading(prose, body_start)
        body = prose[body_start:body_end]
        phase = Phase(
            number=int(m.group("num")),
            name=m.group("name").strip(),
            alias=m.group("alias").strip(),
            raw_body=text[body_start:body_end],
        )
        phase.objective = _field(body, "Objective")
        phase.exit_criteria = _checkbox_items(_field(body, "Exit criteria"))
        phase.exit_criteria_ids = [_leading_ec_id(item) for item in phase.exit_criteria]
        phase.scope_notes = _field(body, "Scope notes")
        phase.non_goals = _field(body, "Non-goals")
        phase.key_files = _bullet_items(_field(body, "Key files"))
        phase.depends_on = _parse_depends_on(_field(body, "Depends on"))
        phase.produces = _parse_produces(_field(body, "Produces"))
        phases.append(phase)
    return phases


def _field(body: str, label: str) -> str:
    pat = re.compile(FIELD_RE_TEMPLATE.format(label=re.escape(label)), re.MULTILINE)
    m = pat.search(body)
    return m.group("body").strip() if m else ""


_CHECKBOX_ITEM_RE = re.compile(r"^- \[[ xX]\]\s*(?P<text>.*)$")


def _checkbox_items(block: str) -> List[str]:
    # agent-harness#211 (CR codex): accept an UPPERCASE ``[X]`` completed checkbox too —
    # a `- [X] EC-P1-1` criterion must not silently vanish (which would omit that goal
    # from coverage). Tolerant of a missing space after ``]``.
    out: List[str] = []
    for line in block.splitlines():
        m = _CHECKBOX_ITEM_RE.match(line.strip())
        if m:
            out.append(m.group("text").strip())
    return out


def _bullet_items(block: str) -> List[str]:
    return [
        line.strip().lstrip("-").strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]


def _parse_depends_on(block: str) -> List[str]:
    stripped = block.strip()
    if not stripped or stripped.lower() in {"(none)", "none"}:
        return []
    items: List[str] = []
    for line in stripped.splitlines():
        line = line.strip().lstrip("-").strip()
        if not line or line.lower() in {"(none)", "none"}:
            continue
        for m in ALIAS_TOKEN_RE.finditer(line):
            token = (m.group(1) or m.group(2) or "").strip()
            if token:
                items.append(token.upper())
    return items


def _parse_produces(block: str) -> List[str]:
    stripped = block.strip()
    if not stripped or stripped.lower() in {"(none)", "none"}:
        return []
    return [f"IF-0-{alias}-{n}" for alias, n in IF_GATE_RE.findall(stripped)]


def _leading_ec_id(criterion_text: str) -> Optional[str]:
    """agent-harness#211: the item-LEADING ``EC-<ALIAS>-<N>`` goal ID of an
    exit-criterion, or None if the criterion is bare prose. Item-leading only —
    an ID mentioned mid-text does not declare/reference a goal."""
    m = EC_ID_LEADING_RE.match(criterion_text.strip())
    return f"EC-{m.group(1)}-{m.group(2)}" if m else None


# ---------------------------------------------------------------------------
# Checks

def check_phase_heading_format(text: str, errors: List[str]) -> None:
    in_phase = False
    body_seen = False
    for line_no, heading in enumerate(_without_fenced_code(text).split("\n"), 1):
        if PHASE_HEADING_RE.fullmatch(heading):
            in_phase = True
            body_seen = False
            continue
        if ANY_PHASE_HEADING_RE.fullmatch(heading):
            errors.append(
                f"(B) line {line_no}: invalid phase heading `{heading}`; "
                "expected `### Phase N — <Name> (<ALIAS>)`"
            )
        if TOP_HEADING_RE.fullmatch(heading):
            in_phase = False
        if PHASE_BODY_FIELD_RE.fullmatch(heading):
            if not in_phase or body_seen:
                errors.append(
                    f"(B) line {line_no}: phase body has no distinct valid phase heading"
                )
            body_seen = True


def check_required_headings(sections: Dict[str, str], errors: List[str]) -> None:
    present_prefixes = [h.split("(", 1)[0].strip().lower() for h in sections.keys()]
    missing: List[str] = []
    for required in REQUIRED_TOP_HEADINGS:
        if not any(p == required.lower() or p.startswith(required.lower()) for p in present_prefixes):
            missing.append(required)
    if missing:
        errors.append(f"(A) missing required level-2 headings: {', '.join(missing)}")


def check_phase_fields(phases: List[Phase], errors: List[str]) -> None:
    if not phases:
        errors.append("(B) no phases found — expected at least one `### Phase N — <Name> (<ALIAS>)`")
        return
    for ph in phases:
        loc = f"Phase {ph.number} ({ph.alias})"
        if not ph.objective:
            errors.append(f"(B) {loc}: missing **Objective**")
        if not ph.exit_criteria:
            errors.append(f"(B) {loc}: **Exit criteria** missing or has no `- [ ]` checkboxes")
        if not ph.scope_notes:
            errors.append(f"(B) {loc}: missing **Scope notes**")
        if not ph.key_files:
            errors.append(f"(B) {loc}: **Key files** missing or empty")
        if "**Depends on**" not in ph.raw_body:
            errors.append(f"(B) {loc}: missing **Depends on** block (use `(none)` for roots)")


def check_numbering_and_aliases(phases: List[Phase], errors: List[str]) -> None:
    seen_aliases: Set[str] = set()
    last_num = 0
    for ph in phases:
        if ph.number < last_num:
            errors.append(f"(C) phase number {ph.number} ({ph.alias}) decreases from previous ({last_num})")
        last_num = max(last_num, ph.number)
        if ph.alias in seen_aliases:
            errors.append(f"(C) duplicate alias: {ph.alias}")
        seen_aliases.add(ph.alias)


def check_if_gates(phases: List[Phase], sections: Dict[str, str], errors: List[str]) -> None:
    gates_section = sections.get("Top Interface-Freeze Gates", "")
    declared: Set[str] = set()
    for m in IF_GATE_RE.finditer(gates_section):
        gate_id = f"IF-0-{m.group(1)}-{m.group(2)}"
        declared.add(gate_id)

    valid_aliases = {ph.alias for ph in phases}
    for g in declared:
        alias = g.split("-")[2]
        if alias not in valid_aliases:
            errors.append(f"(D) gate {g} names alias '{alias}' that is not a defined phase")

    produced_global: Set[str] = set()
    for ph in phases:
        for g in ph.produces:
            owner = g.split("-")[2]
            if owner != ph.alias:
                errors.append(
                    f"(D) Phase {ph.number} ({ph.alias}): produces {g} but its alias segment is '{owner}', "
                    f"not this phase's alias"
                )
            if g in produced_global:
                errors.append(f"(D) gate {g} is declared in multiple phases' **Produces** blocks")
            produced_global.add(g)

    only_declared = declared - produced_global
    for g in sorted(only_declared):
        errors.append(f"(D) gate {g} listed in `## Top Interface-Freeze Gates` but not in any phase's **Produces**")


def check_exit_criteria_ids(phases: List[Phase], errors: List[str]) -> None:
    """agent-harness#211: reconcile `EC-<ALIAS>-<N>` goal IDs on exit-criteria.

    Opt-in ALL-OR-NONE per phase: either every exit-criterion carries a leading goal
    ID (opted in → downstream plan coverage is enforced) or none do (legacy). A phase
    mixing ID'd and bare criteria is an error — a bare criterion would otherwise be an
    ungated dropped-goal hole. Each declared ID's alias segment must equal the phase
    alias, and IDs must be unique within the phase. NOT contiguous: gaps are allowed so
    a deleted criterion never forces renumbering (which would silently re-bind a
    downstream plan's reference)."""
    for ph in phases:
        if not ph.exit_criteria:
            continue
        ids = ph.exit_criteria_ids
        declared = [eid for eid in ids if eid]
        if not declared:
            continue  # legacy bare-prose phase — not opted in, no gate
        if len(declared) != len(ph.exit_criteria):
            errors.append(
                f"(H) Phase {ph.number} ({ph.alias}): mixed exit-criteria — "
                f"{len(declared)}/{len(ph.exit_criteria)} carry an EC-{ph.alias}-<N> goal ID. "
                f"Opt-in is all-or-none: give EVERY exit-criterion an ID or none."
            )
        seen: Set[str] = set()
        for eid in declared:
            alias = eid.split("-")[1]
            if alias != ph.alias:
                errors.append(
                    f"(H) Phase {ph.number} ({ph.alias}): goal ID {eid} names alias '{alias}', "
                    f"not this phase's alias"
                )
            if eid in seen:
                errors.append(f"(H) Phase {ph.number} ({ph.alias}): duplicate goal ID {eid}")
            seen.add(eid)


def check_depends_on(phases: List[Phase], errors: List[str]) -> List[Phase]:
    aliases: Set[str] = {ph.alias for ph in phases}
    seen_so_far: Set[str] = set()
    roots: List[Phase] = []
    for ph in phases:
        for dep in ph.depends_on:
            if dep not in aliases:
                errors.append(f"(E) Phase {ph.number} ({ph.alias}): **Depends on** references unknown alias '{dep}'")
            elif dep not in seen_so_far and dep != ph.alias:
                errors.append(
                    f"(E) Phase {ph.number} ({ph.alias}): **Depends on** references '{dep}' "
                    f"which is not an earlier phase in document order"
                )
        if not ph.depends_on:
            roots.append(ph)
        seen_so_far.add(ph.alias)
    if not roots:
        errors.append("(E) no root phases found — at least one phase must have `**Depends on**` = `(none)`")
    return roots


def check_dag_acyclic(phases: List[Phase], errors: List[str]) -> None:
    edges: Dict[str, List[str]] = {ph.alias: [] for ph in phases}
    indeg: Dict[str, int] = {ph.alias: 0 for ph in phases}
    for ph in phases:
        for dep in ph.depends_on:
            if dep in edges:
                edges[dep].append(ph.alias)
                indeg[ph.alias] += 1
    queue = [a for a, d in indeg.items() if d == 0]
    visited = 0
    while queue:
        cur = queue.pop(0)
        visited += 1
        for nb in edges[cur]:
            indeg[nb] -= 1
            if indeg[nb] == 0:
                queue.append(nb)
    if visited != len(phases):
        unresolved = [a for a, d in indeg.items() if d > 0]
        errors.append(f"(F) cycle detected in phase dependencies; unresolved: {', '.join(unresolved)}")


def check_lane_count_hint(phases: List[Phase], errors: List[str]) -> None:
    word_num = r"(?:two|three|four|five|six|seven|eight|nine|ten)"
    numeric_re = re.compile(
        r"\b(?:\d+(?:\s*[\-–]\s*\d+)?|" + word_num + r"(?:\s*[\-–]\s*" + word_num + r")?)\s+lanes?\b",
        re.IGNORECASE,
    )
    partition_re = re.compile(
        r"\blane\s+[A-Z0-9]+\b|\bpartition|\bdisjoint|\bowns\b|\bsingle lane\b",
        re.IGNORECASE,
    )
    lane_token_re = re.compile(r"\b[A-Z][A-Z0-9]*-lane-[A-Za-z0-9]+\b|\bSL-[A-Za-z0-9]+\b")
    lanes_section_re = re.compile(
        r"^\*\*Lanes\*\*[^\n]*\n(?P<body>(?:(?!^\*\*|^### |^## ).*\n?)+)",
        re.MULTILINE,
    )
    for ph in phases:
        if PREAMBLE_MARKER_RE.search(ph.scope_notes):
            continue
        lanes_match = lanes_section_re.search(ph.raw_body)
        haystack = ph.scope_notes + "\n" + (lanes_match.group("body") if lanes_match else "")
        if numeric_re.search(haystack):
            continue
        if partition_re.search(haystack):
            continue
        if len(set(lane_token_re.findall(haystack))) >= 2:
            continue
        errors.append(
            f"(G) Phase {ph.number} ({ph.alias}): no lane count or partition hint in "
            f"**Scope notes** or **Lanes**. Add e.g., 'decompose into N lanes', "
            f"'Single lane' with justification, or mark as preamble/interface-only."
        )


# ---------------------------------------------------------------------------
# Public API

def lint_roadmap_text(text: str) -> List[str]:
    """Return a list of human-readable issues for roadmap markdown ``text``."""
    text = _without_fenced_code(text)
    errors: List[str] = []
    sections = _extract_top_sections(text)
    phases = _extract_phases(text)
    check_required_headings(sections, errors)
    check_phase_heading_format(text, errors)
    check_phase_fields(phases, errors)
    check_numbering_and_aliases(phases, errors)
    check_if_gates(phases, sections, errors)
    check_exit_criteria_ids(phases, errors)
    check_depends_on(phases, errors)
    check_dag_acyclic(phases, errors)
    check_lane_count_hint(phases, errors)
    return errors


def lint_roadmap(path: Path | str) -> List[str]:
    """Return a list of issues for the roadmap at ``path`` (raises on read error)."""
    return lint_roadmap_text(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Train mode — validate a cross-repo release-train roadmap (P2)

def lint_train_roadmap_text(text: str) -> List[str]:
    """Return validation issues for a cross-repo train roadmap markdown ``text``.

    Validates the cross-repo DAG: acyclic, every depended-on node exists, the
    train is serially orderable (topo-sort), and every dependency edge carries
    a valid consumption-channel descriptor.  A non-orderable, cyclic, or
    channel-less train fails loud (returns non-empty list).

    This is a separate validation path from :func:`lint_roadmap_text` — it
    uses the train-roadmap parser (``train_roadmap.parse_train_roadmap``), not
    the phase-plan regex.
    """
    from .train_roadmap import parse_train_roadmap, validate_train

    try:
        roadmap = parse_train_roadmap(text)
    except ValueError as exc:
        return [f"(T-PARSE) {exc}"]
    return validate_train(roadmap)


def lint_train_roadmap(path: Path | str) -> List[str]:
    """Return validation issues for the train roadmap at ``path``."""
    return lint_train_roadmap_text(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# LEGIBLE (v10 SL-0) — roadmap-status registry + primary-banner lifecycle grammar
#
# `specs/roadmap-status.json` (`roadmap_status_manifest.v1`) is a repo-owned
# registry naming every tracked `specs/phase-plans-*.md` roadmap's lifecycle
# status (`active`/`delivered`/`superseded`/`advisory`), never the sole unchecked
# authority: every registry value must agree with that same roadmap's own
# committed primary-banner declaration (closed grammar below) before any
# status read returns a value. See plans/phase-plan-v10-LEGIBLE.md.

ROADMAP_STATUS_SCHEMA = "roadmap_status_manifest.v1"
ROADMAP_STATUS_REGISTRY_REL = "specs/roadmap-status.json"
ROADMAP_STATUSES = ("active", "delivered", "superseded", "advisory")


class RoadmapStatusError(RuntimeError):
    """Base of the LEGIBLE roadmap-status/banner/coherence/selection error hierarchy."""

    def __init__(
        self,
        *args: object,
        roadmap_path: Optional[str] = None,
        banner_status: Optional[str] = None,
        banner_line: Optional[str] = None,
        shelved_date: Optional[str] = None,
        legacy_shelved: bool = False,
    ) -> None:
        super().__init__(*args)
        self.roadmap_path: Optional[str] = roadmap_path
        self.banner_status: Optional[str] = banner_status
        self.banner_line: Optional[str] = banner_line
        self.shelved_date: Optional[str] = shelved_date
        self.legacy_shelved: bool = legacy_shelved


class MalformedRegistryError(RoadmapStatusError):
    """`specs/roadmap-status.json` is present but malformed (bad JSON, wrong
    schema, missing/extra/duplicate/noncanonical/escaping path, unknown status)."""


class MalformedBannerError(RoadmapStatusError):
    """A roadmap's primary-banner lifecycle declaration is missing, malformed,
    ambiguous (multiple recognized declarations), or misplaced (not at line 3)."""


class StatusCoherenceError(RoadmapStatusError):
    """The registry and a roadmap's own banner declaration disagree, or the
    registry's tracked path set does not exactly equal the Git-tracked set."""


class NonActiveSelectionError(RoadmapStatusError):
    """A selector attempted to return a roadmap that is not the registered and
    banner-declared ``active`` roadmap."""


class LegacyShelvedRoadmapError(NonActiveSelectionError):
    """A roadmap carries an explicit legacy SHELVED banner and is non-runnable (agent-harness#1215)."""

    def __init__(
        self,
        roadmap_path: str,
        banner_line: str,
        *,
        shelved_date: Optional[str] = None,
    ) -> None:
        date_detail = f" ({shelved_date})" if shelved_date else ""
        message = (
            f"{roadmap_path}: legacy shelved roadmap{date_detail} cannot be selected "
            f"(banner: {banner_line!r}). "
            f"Fix: keep this roadmap shelved (do not auto-revive); pass an active roadmap with "
            f"--roadmap, or migrate {roadmap_path} in a reviewed repo-owned change to a canonical "
            f"line-3 lifecycle banner (for example superseded or advisory) and register it in "
            f"{ROADMAP_STATUS_REGISTRY_REL}."
        )
        super().__init__(
            message,
            roadmap_path=roadmap_path,
            banner_status="legacy_shelved",
            banner_line=banner_line,
            shelved_date=shelved_date,
            legacy_shelved=True,
        )


class RoadmapNotFoundError(RoadmapStatusError, FileNotFoundError):
    """Requested or default roadmap file could not be found (agent-harness#1831)."""

    def __new__(
        cls,
        *args: object,
        roadmap_path: Optional[str] = None,
        banner_status: Optional[str] = None,
        banner_line: Optional[str] = None,
        shelved_date: Optional[str] = None,
        legacy_shelved: bool = False,
    ) -> "RoadmapNotFoundError":
        return FileNotFoundError.__new__(cls, *args)


def _display_path(path: Path, repo: Optional[Path] = None) -> str:
    """Format a roadmap or registry path without leaking absolute host directories."""
    raw = Path(path)
    if repo is None and not raw.is_absolute():
        return raw.as_posix()
    base = Path(repo) if repo is not None else Path.cwd()
    raw_abs = Path(os.path.abspath(raw))
    base_abs = Path(os.path.abspath(base))
    try:
        return raw_abs.relative_to(base_abs).as_posix()
    except ValueError:
        pass
    try:
        base_resolved = base.resolve()
    except (OSError, RuntimeError):
        base_resolved = None
    if base_resolved is not None:
        try:
            return raw_abs.relative_to(base_resolved).as_posix()
        except ValueError:
            pass
        try:
            raw_resolved = raw.resolve()
        except (OSError, RuntimeError):
            raw_resolved = None
        if raw_resolved is not None:
            try:
                return raw_resolved.relative_to(base_resolved).as_posix()
            except ValueError:
                pass
    if not raw.is_absolute() and ".." not in raw.parts:
        return raw.as_posix()
    return raw.name or str(raw)


@dataclass(frozen=True)
class RoadmapStatus:
    """One tracked roadmap's reconciled lifecycle record."""

    path: str
    registry_status: str
    banner_status: str
    declaration_line: int
    declaration_sha256: str


# The closed primary-banner grammar. Every pattern is anchored (full-line
# match) and captures an ISO date validated with ``date.fromisoformat`` —
# a status-LIKE line with an invalid date does not count as a recognized
# match (it falls through to "missing"/"malformed" rather than silently
# succeeding on a corrupted date).
_BANNER_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    (
        "advisory",
        re.compile(r"^> # ADVISORY — not runner-selected \((?P<date>\d{4}-\d{2}-\d{2})\)$"),
    ),
    (
        "active",
        re.compile(
            r"^> \*\*Status \((?P<date>\d{4}-\d{2}-\d{2})\): ACTIVE — created this date, "
            r"nothing executed yet\.\*\*$"
        ),
    ),
    (
        "delivered",
        re.compile(r"^> # DELIVERED — CLOSED \(assessed (?P<date>\d{4}-\d{2}-\d{2})\)$"),
    ),
    (
        "superseded",
        re.compile(
            r"^> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v[1-9][0-9]*\.md` "
            r"\((?P<date>\d{4}-\d{2}-\d{2})\)$"
        ),
    ),
    (
        "superseded",
        re.compile(
            r"^> # SUPERSEDED — ABSORBED into `specs/phase-plans-v[1-9][0-9]*\.md` "
            r"\(assessed (?P<date>\d{4}-\d{2}-\d{2}); corrected after CR\)$"
        ),
    ),
)


def has_exact_advisory_banner(text: str) -> bool:
    """Recognize only the exact dated advisory declaration on line 3."""
    pattern = next(pattern for status, pattern in _BANNER_PATTERNS if status == "advisory")
    match = pattern.fullmatch(_declaration_line3(text))
    if match is None:
        return False
    try:
        date.fromisoformat(match.group("date"))
    except ValueError:
        return False
    return True


def advisory_text_warnings(text: str) -> List[str]:
    """Broad, non-blocking author hints; never used by selection."""
    return [
        f"line {number}: advisory-looking text outside the exact line-3 banner; "
        "advisory status requires specs/roadmap-status.json"
        for number, line in enumerate(text.splitlines(), 1)
        if re.search(r"advisory|not[ -]+runner[ -]+selected", line, re.IGNORECASE)
        and not (number == 3 and has_exact_advisory_banner(text))
    ]


def _read_regular_file_text_nonblocking(path: Path) -> str | None:
    """Best-effort non-blocking regular-file UTF-8 read for diagnostic banner checks (agent-harness#1610).

    Uses ``O_NONBLOCK`` and verifies ``S_ISREG`` on the opened descriptor so a
    FIFO / named pipe, socket, device, or directory never blocks a refusal path.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None
    max_bytes = 2 * 1024 * 1024
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > max_bytes:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def non_active_banner_warnings(text: str) -> List[str]:
    """Non-blocking warning when a roadmap carries a recognized non-active line-3 banner (agent-harness#1610)."""
    try:
        status = parse_roadmap_banner_status(text, "<roadmap>")
    except MalformedBannerError:
        return []
    if status == "active":
        return []
    banner = _declaration_line3(text)
    return [
        f"line 3: roadmap carries a non-active ({status}) status banner ({banner!r}); "
        "`phase-loop run` and `phase-loop dry-run` will refuse to select it. "
        "Fix: pass an active roadmap with --roadmap or replace the line-3 banner before running."
    ]


def non_active_banner_warnings_for_path(path: Path) -> List[str]:
    """Best-effort non-active banner warnings from a regular file without blocking on FIFOs."""
    text = _read_regular_file_text_nonblocking(Path(path))
    return non_active_banner_warnings(text) if text else []


def recognized_non_active_banner_for_path(path: Path, display: str) -> tuple[str, str] | None:
    """Return ``(status, line3)`` for a recognized non-active banner on a regular file, or ``None``."""
    text = _read_regular_file_text_nonblocking(Path(path))
    if not text:
        return None
    try:
        status = parse_roadmap_banner_status(text, display)
    except RoadmapStatusError:
        return None
    if status == "active":
        return None
    return status, _declaration_line3(text)


_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_RAW_HTML_TYPE1_OPEN_RE = re.compile(
    r"^ {0,3}<(?:pre|script|style|textarea)(?:[ \t>]|$)",
    re.IGNORECASE,
)
_RAW_HTML_TYPE1_END_RE = re.compile(
    r"</(?:pre|script|style|textarea)>",
    re.IGNORECASE,
)
_RAW_HTML_CDATA_OPEN_RE = re.compile(r"^ {0,3}<!\[CDATA\[")
_RAW_HTML_CDATA_END_RE = re.compile(r"\]\]>")
_HTML_COMMENT_BLOCK_OPEN_RE = re.compile(r"^ {0,3}<!--")
_HTML_COMMENT_BLOCK_END_RE = re.compile(r"-->")
_HTML_PI_BLOCK_OPEN_RE = re.compile(r"^ {0,3}<\?")
_HTML_PI_BLOCK_END_RE = re.compile(r"\?>")
_HTML_DECL_BLOCK_OPEN_RE = re.compile(r"^ {0,3}<![A-Za-z]")
_HTML_DECL_BLOCK_END_RE = re.compile(r">")
_RAW_HTML_TYPE6_OPEN_RE = re.compile(
    r"^ {0,3}</?(?:"
    r"address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|"
    r"dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|"
    r"frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|li|link|main|menu|"
    r"menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|"
    r"tbody|td|tfoot|th|thead|title|tr|track|ul"
    r")(?=[ \t/>]|$)",
    re.IGNORECASE,
)
_RAW_HTML_TYPE7_OPEN_RE = re.compile(
    r"^ {0,3}(?:"
    r"<[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:[ \t]*=[ \t]*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*[ \t]*/?>"
    r"|</[A-Za-z][A-Za-z0-9-]*[ \t]*>"
    r")[ \t]*$"
)
_H2_HEADING_RE = re.compile(r"^ {0,3}##(?:[ \t]|$)")
_ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_THEMATIC_BREAK_RE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_LEADING_DECORATION_RE = re.compile(r"^(?:[^\w\n]|_)+")
_LEGACY_SHELVED_DECL_RE = re.compile(
    r"^(?:STATUS(?:[ \t]*\([^)\n]*\))?[ \t*_~`\]]*:(?:[^\w\n]|_)*)?"
    r"SHELVED"
    r"[*_~`\]]*"
    r"(?:"
    r"[ \t]*\((?P<paren_date>\d{4}-\d{2}-\d{2})\)"
    r"|[ \t]+(?P<bare_date>\d{4}-\d{2}-\d{2})(?=$|[ \t.,;:!?)\]*_~`—–-])"
    r"|(?:[ \t]*:|[ \t]*[—–]|[ \t]+-(?=$|[ \t]))"
    r"(?:[ \t*_~`\]\[]*(?:\((?P<delim_paren_date>\d{4}-\d{2}-\d{2})\)|(?P<delim_bare_date>\d{4}-\d{2}-\d{2})(?=$|[ \t.,;:!?)\]*_~`—–-])))?"
    r"|\.?[ \t]*$"
    r")",
    re.IGNORECASE,
)


def _strip_blockquote_prefix(line: str) -> Optional[str]:
    """Strip a CommonMark blockquote marker `>` (0-3 leading spaces) and expand
    leading tabs after `>` to 4-column tab stops, returning the remaining line
    with its exact expanded leading-space indentation (or ``None`` if not a
    blockquote line)."""
    col = 0
    idx = 0
    while idx < len(line) and line[idx] == " " and col < 4:
        col += 1
        idx += 1
    if col > 3 or idx >= len(line) or line[idx] != ">":
        return None
    idx += 1
    col += 1
    expanded_spaces = 0
    consumed_separator = False
    while idx < len(line) and line[idx] in (" ", "\t"):
        step = 1 if line[idx] == " " else (4 - (col % 4))
        col += step
        if not consumed_separator:
            consumed_separator = True
            expanded_spaces += step - 1
        else:
            expanded_spaces += step
        idx += 1
    return (" " * expanded_spaces) + line[idx:]


def _strip_blockquote_prefixes(
    line: str, *, max_depth: Optional[int] = None
) -> Optional[tuple[int, str]]:
    """Iteratively peel CommonMark blockquote markers ``>`` (up to ``max_depth``
    levels if given), returning ``(depth, remaining)`` or ``None`` if no marker
    was present."""
    depth = 0
    current = line
    while max_depth is None or depth < max_depth:
        nxt = _strip_blockquote_prefix(current)
        if nxt is None:
            break
        depth += 1
        current = nxt
    if depth == 0:
        return None
    return depth, current


_LIST_ITEM_MARKER_RE = re.compile(r"([-+*]|\d{1,9}[.)])(?:[ \t]|$)")


def _parse_link_ref_label(text: str, start: int) -> Optional[int]:
    """Parse a CommonMark §4.7 link label ``[...]`` followed by ``:`` starting at ``start``.
    Returns the index immediately after ``:``, or ``None``."""
    n = len(text)
    if start >= n or text[start] != "[":
        return None
    i = start + 1
    content_len = 0
    has_non_ws = False
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 >= n:
                return None
            content_len += 2
            if content_len > 999:
                return None
            if text[i + 1] not in (" ", "\t", "\n"):
                has_non_ws = True
            i += 2
            continue
        if ch == "[":
            return None
        if ch == "]":
            if not has_non_ws or i + 1 >= n or text[i + 1] != ":":
                return None
            return i + 2
        content_len += 1
        if content_len > 999:
            return None
        if ch not in (" ", "\t", "\n"):
            has_non_ws = True
        i += 1
    return None


def _parse_link_ref_destination(
    text: str, start: int, *, stop_at_unmatched_rparen: bool = False
) -> Optional[int]:
    """Parse a CommonMark §4.7/§6.3 link destination starting at ``start``."""
    n = len(text)
    if start >= n:
        return None
    if text[start] == "<":
        i = start + 1
        while i < n:
            ch = text[i]
            if ch == "\\":
                if i + 1 >= n or text[i + 1] == "\n":
                    return None
                i += 2
                continue
            if ch in ("\n", "<"):
                return None
            if ch == ">":
                return i + 1
            i += 1
        return None
    i = start
    parens = 0
    while i < n:
        ch = text[i]
        if ch in (" ", "\t", "\n") or ord(ch) < 32 or ord(ch) == 127:
            break
        if ch == "\\":
            if i + 1 >= n or text[i + 1] == "\n":
                break
            i += 2
            continue
        if ch == "(":
            parens += 1
            if parens > 32:
                return None
        elif ch == ")":
            if parens == 0:
                if stop_at_unmatched_rparen:
                    break
                return None
            parens -= 1
        i += 1
    if i == start or parens != 0:
        return None
    return i


def _parse_link_ref_title(text: str, start: int) -> Optional[int]:
    """Parse a CommonMark §4.7 link title (``"..."``, ``'...'``, or ``(...)``) at ``start``."""
    n = len(text)
    if start >= n:
        return None
    opener = text[start]
    closer = {'"': '"', "'": "'", "(": ")"}.get(opener)
    if closer is None:
        return None
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 >= n:
                return None
            i += 2
            continue
        if opener == "(" and ch == "(":
            return None
        if ch == closer:
            return i + 1
        i += 1
    return None


def _skip_optional_ws_one_newline(text: str, pos: int) -> tuple[int, bool]:
    """Skip spaces/tabs and at most one ``\\n`` plus trailing spaces/tabs."""
    n = len(text)
    saw_nl = False
    while pos < n and text[pos] in (" ", "\t"):
        pos += 1
    if pos < n and text[pos] == "\n":
        saw_nl = True
        pos += 1
        while pos < n and text[pos] in (" ", "\t"):
            pos += 1
    return pos, saw_nl


def _rest_of_line_blank(text: str, pos: int) -> Optional[int]:
    """Return index of ``\\n`` or ``len(text)`` if only spaces/tabs remain on the line, else ``None``."""
    n = len(text)
    while pos < n and text[pos] in (" ", "\t"):
        pos += 1
    if pos == n or text[pos] == "\n":
        return pos
    return None


def _strip_list_item_prefix(
    line: str, *, interrupting_paragraph: bool = False
) -> Optional[tuple[int, str]]:
    """Strip one CommonMark list-item marker (0-3 leading spaces, ``-``/``*``/``+`` or
    ordered ``1.``/``1)``) and return ``(content_indent_columns, remainder)``.

    When ``interrupting_paragraph`` is ``True``, CommonMark §5.2 applies: empty list
    items and ordered list items whose start number is not ``1`` cannot interrupt a
    paragraph and return ``None``.
    """
    col = 0
    idx = 0
    while idx < len(line) and line[idx] == " " and col < 3:
        col += 1
        idx += 1
    if idx < len(line) and line[idx] in (" ", "\t"):
        return None
    match = _LIST_ITEM_MARKER_RE.match(line, idx)
    if match is None:
        return None
    marker = match.group(1)
    if interrupting_paragraph and marker[0].isdigit() and int(marker[:-1]) != 1:
        return None
    marker_end = match.end(1)
    marker_end_col = col + (marker_end - idx)
    rest_idx = marker_end
    space_cols = 0
    cur_col = marker_end_col
    while rest_idx < len(line) and line[rest_idx] in (" ", "\t"):
        step = 1 if line[rest_idx] == " " else (4 - (cur_col % 4))
        space_cols += step
        cur_col += step
        rest_idx += 1
    if rest_idx == len(line):
        if interrupting_paragraph:
            return None
        return marker_end_col + 1, ""
    if space_cols == 0:
        return None
    if space_cols <= 4:
        return marker_end_col + space_cols, line[rest_idx:]
    # CommonMark: 5+ spaces after marker means indented code starting at marker_end_col + 1.
    return marker_end_col + 1, (" " * (space_cols - 1)) + line[rest_idx:]


def _peel_fence_containers(
    line: str, *, interrupting_paragraph: bool = False
) -> tuple[tuple[tuple[str, int], ...], str]:
    """Iteratively peel enclosing CommonMark blockquote (``>``) and list-item prefixes
    for fenced code-block tracking."""
    containers: list[tuple[str, int]] = []
    cur = line
    cur_interrupting = interrupting_paragraph
    while True:
        after_bq = _strip_blockquote_prefix(cur)
        if after_bq is not None:
            containers.append(("bq", 1))
            cur = after_bq
            cur_interrupting = False
            continue
        # CommonMark §4.1: when both a thematic break and a list item are possible
        # interpretations (e.g. `- - -` or `* * *`), the thematic break takes precedence.
        if _THEMATIC_BREAK_RE.match(cur) is not None:
            break
        after_list = _strip_list_item_prefix(
            cur, interrupting_paragraph=cur_interrupting
        )
        if after_list is not None:
            indent, rem = after_list
            containers.append(("list", indent))
            cur = rem
            cur_interrupting = False
            continue
        break
    return tuple(containers), cur


def _match_active_containers(
    line: str, containers: tuple[tuple[str, int], ...]
) -> Optional[str]:
    """Verify ``line`` remains inside all active ``containers``, returning the remaining
    inner text or ``None`` if any enclosing blockquote or list container ended."""
    cur = line
    for kind, min_indent in containers:
        if kind == "bq":
            nxt = _strip_blockquote_prefix(cur)
            if nxt is None:
                return None
            cur = nxt
            continue
        # kind == "list": blank lines remain inside the list container.
        if cur.strip() == "":
            cur = ""
            continue
        col = 0
        idx = 0
        while idx < len(cur) and cur[idx] in (" ", "\t") and col < min_indent:
            step = 1 if cur[idx] == " " else (4 - (col % 4))
            col += step
            idx += 1
        if col < min_indent:
            return None
        cur = (" " * (col - min_indent)) + cur[idx:]
    return cur


def _leading_indent_columns(text: str) -> int:
    col = 0
    for ch in text:
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - (col % 4)
        else:
            break
    return col


def _advance_containers(
    line: str,
    active_containers: list[tuple[str, int]],
    *,
    in_paragraph: bool = False,
) -> tuple[list[tuple[str, int]], str, bool]:
    """Match surviving CommonMark blockquote/list frames in ``active_containers`` against
    ``line``, truncate ended frames, and peel any new nested frames opened on ``line``.

    Returns ``(containers, inner, opened_new_container)``, where
    ``opened_new_container`` is ``True`` iff any new blockquote or list item
    (including a sibling or nested list item) opened on ``line``.
    """
    surviving: list[tuple[str, int]] = []
    cur = line
    for kind, min_indent in active_containers:
        if kind == "bq":
            nxt = _strip_blockquote_prefix(cur)
            if nxt is None:
                break
            surviving.append((kind, min_indent))
            cur = nxt
            continue
        # kind == "list": blank lines keep the enclosing list frame alive.
        if cur.strip() == "":
            surviving.append((kind, min_indent))
            cur = ""
            continue
        col = 0
        idx = 0
        while idx < len(cur) and cur[idx] in (" ", "\t") and col < min_indent:
            step = 1 if cur[idx] == " " else (4 - (col % 4))
            col += step
            idx += 1
        if col < min_indent:
            break
        surviving.append((kind, min_indent))
        cur = (" " * (col - min_indent)) + cur[idx:]

    ended_list = (
        len(surviving) < len(active_containers)
        and active_containers[len(surviving)][0] == "list"
    )
    opened_new = False
    if cur.strip() != "":
        extra, cur = _peel_fence_containers(
            cur, interrupting_paragraph=(in_paragraph and not ended_list)
        )
        if extra:
            opened_new = True
            surviving.extend(extra)
    return surviving, cur, opened_new


def _link_reference_definition_end_line(
    lines: list[str],
    line_index: int,
    containers: tuple[tuple[str, int], ...],
    inner: str,
) -> Optional[int]:
    """If ``inner`` starts a CommonMark §4.7 link reference definition (including
    multiline labels, split destinations, and continuation titles), return the
    inclusive last line index belonging to that definition; otherwise ``None``."""
    lead = 0
    while lead < len(inner) and inner[lead] == " " and lead < 3:
        lead += 1
    if lead >= len(inner) or inner[lead] != "[":
        return None
    block_lines: list[str] = [inner[lead:]]
    for idx in range(line_index + 1, len(lines)):
        raw = lines[idx]
        if not raw.strip():
            break
        if not containers and _H2_HEADING_RE.match(raw):
            break
        _nxt, rem, opened_new = _advance_containers(
            raw, list(containers), in_paragraph=True
        )
        if opened_new or not rem.strip() or _interrupts_paragraph(rem):
            break
        block_lines.append(rem)
    joined = "\n".join(block_lines)
    pos = _parse_link_ref_label(joined, 0)
    if pos is None:
        return None
    pos, _ = _skip_optional_ws_one_newline(joined, pos)
    dest_end = _parse_link_ref_destination(joined, pos)
    if dest_end is None:
        return None
    # Check optional title.
    ws_start = dest_end
    title_start, saw_nl_before_title = _skip_optional_ws_one_newline(joined, ws_start)
    has_sep = title_start > ws_start
    dest_line_blank_end = _rest_of_line_blank(joined, dest_end)
    if has_sep and title_start < len(joined):
        title_end = _parse_link_ref_title(joined, title_start)
        if title_end is not None:
            title_line_blank_end = _rest_of_line_blank(joined, title_end)
            if title_line_blank_end is not None:
                consumed_newlines = joined[:title_line_blank_end].count("\n")
                return line_index + consumed_newlines
            if not saw_nl_before_title:
                return None
    if dest_line_blank_end is None:
        return None
    consumed_newlines = joined[:dest_line_blank_end].count("\n")
    return line_index + consumed_newlines


_ASCII_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_CODE_SPAN_PLACEHOLDER = "codespan"


def _find_exact_backtick_run(text: str, start: int, tick_len: int) -> int:
    """Return index immediately past the first backtick run of exact length ``tick_len``,
    or ``-1`` if none exists at or after ``start``."""
    n = len(text)
    search = start
    while search < n:
        idx = text.find("`", search)
        if idx == -1:
            return -1
        end = idx
        while end < n and text[end] == "`":
            end += 1
        if end - idx == tick_len:
            return end
        search = end
    return -1


def _interrupts_paragraph(inner: str) -> bool:
    """Return True if normalized container content ``inner`` starts a CommonMark block
    that terminates or cannot continue a paragraph (ATX heading, thematic break,
    setext heading underline, fenced code block, or Type 1–5 raw HTML block)."""
    if (
        _ATX_HEADING_RE.match(inner) is not None
        or _THEMATIC_BREAK_RE.match(inner) is not None
        or _SETEXT_UNDERLINE_RE.match(inner) is not None
        or _RAW_HTML_TYPE1_OPEN_RE.match(inner) is not None
        or _RAW_HTML_CDATA_OPEN_RE.match(inner) is not None
        or _HTML_COMMENT_BLOCK_OPEN_RE.match(inner) is not None
        or _HTML_PI_BLOCK_OPEN_RE.match(inner) is not None
        or _HTML_DECL_BLOCK_OPEN_RE.match(inner) is not None
        or _RAW_HTML_TYPE6_OPEN_RE.match(inner) is not None
    ):
        return True
    fence_match = _FENCE_OPEN_RE.match(inner)
    if fence_match is not None:
        marker = fence_match.group(1)
        if marker[0] == "~" or "`" not in inner[fence_match.end():]:
            return True
    return False


def _has_closing_backticks_in_paragraph(
    lines: list[str],
    next_index: int,
    containers: tuple[tuple[str, int], ...],
    tick_len: int,
) -> bool:
    """Look ahead within the current CommonMark paragraph (including lazy blockquote
    and list continuations, stopping at blank lines, paragraph-interrupting headings/
    thematic breaks/setext underlines/code fences in container-local content, or any
    newly opened container such as a sibling list item or nested blockquote) for a
    matching closing backtick run of exact length ``tick_len``."""
    cur_containers = list(containers)
    for idx in range(next_index, len(lines)):
        raw_line = lines[idx]
        if not raw_line.strip():
            return False
        _next_containers, inner, opened_new = _advance_containers(
            raw_line, cur_containers, in_paragraph=True
        )
        if opened_new or not inner.strip() or _interrupts_paragraph(inner):
            return False
        if _find_exact_backtick_run(inner, 0, tick_len) != -1:
            return True
    return False


def _has_closing_html_comment_in_paragraph(
    lines: list[str],
    next_index: int,
    containers: tuple[tuple[str, int], ...],
) -> bool:
    """Look ahead within the current CommonMark paragraph (stopping at blank lines,
    paragraph-interrupting blocks, or newly opened containers) for a closing ``-->``."""
    cur_containers = list(containers)
    for idx in range(next_index, len(lines)):
        raw_line = lines[idx]
        if not raw_line.strip():
            return False
        _next_containers, inner, opened_new = _advance_containers(
            raw_line, cur_containers, in_paragraph=True
        )
        if opened_new or not inner.strip() or _interrupts_paragraph(inner):
            return False
        if "-->" in inner:
            return True
    return False


def _parse_inline_link_tail(text: str, start: int) -> Optional[int]:
    """Parse the body of a CommonMark §6.3 inline link after ``](`` (optional
    whitespace, optional destination, optional title, optional whitespace, ``)``).
    Returns the index immediately after the closing ``)``, or ``None``."""
    n = len(text)
    pos = start
    while pos < n and text[pos] in (" ", "\t", "\n"):
        pos += 1
    if pos < n and text[pos] == ")":
        return pos + 1
    # CommonMark §6.3: destination is optional even when a title is present, e.g.
    # `[archive](\n"SHELVED: historical version")`.
    if pos < n and text[pos] in ('"', "'", "("):
        title_end = _parse_link_ref_title(text, pos)
        if title_end is not None:
            tpos = title_end
            while tpos < n and text[tpos] in (" ", "\t", "\n"):
                tpos += 1
            if tpos < n and text[tpos] == ")":
                return tpos + 1
    dest_end = _parse_link_ref_destination(text, pos, stop_at_unmatched_rparen=True)
    if dest_end is None:
        return None
    ws_start = dest_end
    pos = ws_start
    while pos < n and text[pos] in (" ", "\t", "\n"):
        pos += 1
    if pos < n and text[pos] == ")":
        return pos + 1
    if pos > ws_start and pos < n:
        title_end = _parse_link_ref_title(text, pos)
        if title_end is not None:
            pos = title_end
            while pos < n and text[pos] in (" ", "\t", "\n"):
                pos += 1
            if pos < n and text[pos] == ")":
                return pos + 1
    return None


def _find_inline_link_close_in_paragraph(
    lines: list[str],
    next_index: int,
    containers: tuple[tuple[str, int], ...],
    first_tail: str,
) -> Optional[tuple[int, int]]:
    """Look ahead within the current CommonMark paragraph for the closing ``)`` of an
    inline link whose ``](`` opened on line ``next_index - 1`` with remainder ``first_tail``.
    Returns ``(close_line_index, close_char_offset_in_inner)`` or ``None``."""
    cur_containers = list(containers)
    block_lines: list[str] = [first_tail]
    for idx in range(next_index, len(lines)):
        raw_line = lines[idx]
        if not raw_line.strip():
            break
        if not containers and _H2_HEADING_RE.match(raw_line):
            break
        _next_containers, inner, opened_new = _advance_containers(
            raw_line, cur_containers, in_paragraph=True
        )
        if opened_new or not inner.strip() or _interrupts_paragraph(inner):
            break
        block_lines.append(inner)
    joined = "\n".join(block_lines)
    end_pos = _parse_inline_link_tail(joined, 0)
    if end_pos is None:
        return None
    consumed_newlines = joined[:end_pos].count("\n")
    if consumed_newlines == 0:
        return None
    last_nl = joined.rfind("\n", 0, end_pos)
    char_offset = end_pos - (last_nl + 1)
    return (next_index - 1) + consumed_newlines, char_offset


_INLINE_HTML_TAG_RE = re.compile(
    r"(?:"
    r"<[A-Za-z][A-Za-z0-9-]*"
    r"(?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*"
    r"\s*/?>"
    r"|</[A-Za-z][A-Za-z0-9-]*\s*>"
    r"|<\?[\s\S]*?\?>"
    r"|<![A-Za-z]+[\s\S]*?>"
    r"|<!\[CDATA\[[\s\S]*?\]\]>"
    r")"
)


def _find_inline_html_close_in_paragraph(
    lines: list[str],
    next_index: int,
    containers: tuple[tuple[str, int], ...],
    first_tail: str,
) -> Optional[tuple[int, int]]:
    """Look ahead within the current CommonMark paragraph for the closing delimiter of an
    inline raw HTML tag (CommonMark §6.6) starting with ``first_tail`` on line ``next_index - 1``.
    Returns ``(close_line_index, close_char_offset_in_inner)`` or ``None``."""
    cur_containers = list(containers)
    block_lines: list[str] = [first_tail]
    for idx in range(next_index, len(lines)):
        raw_line = lines[idx]
        if not raw_line.strip():
            break
        if not containers and _H2_HEADING_RE.match(raw_line):
            break
        _next_containers, inner, opened_new = _advance_containers(
            raw_line, cur_containers, in_paragraph=True
        )
        if opened_new or not inner.strip() or _interrupts_paragraph(inner):
            break
        block_lines.append(inner)
    joined = "\n".join(block_lines)
    m = _INLINE_HTML_TAG_RE.match(joined, 0)
    if m is None:
        return None
    end_pos = m.end()
    consumed_newlines = joined[:end_pos].count("\n")
    if consumed_newlines == 0:
        return None
    last_nl = joined.rfind("\n", 0, end_pos)
    char_offset = end_pos - (last_nl + 1)
    return (next_index - 1) + consumed_newlines, char_offset


def _strip_html_comments_preserving_code_spans(
    text: str,
    *,
    open_code_ticks: int = 0,
    open_link_stack: tuple[bool, ...] = (),
    has_closing_ticks_ahead: Optional[Callable[[int], bool]] = None,
    has_closing_comment_ahead: Optional[Callable[[], bool]] = None,
    find_inline_link_close_ahead: Optional[Callable[[str], Optional[tuple[int, int]]]] = None,
    find_inline_html_close_ahead: Optional[Callable[[str], Optional[tuple[int, int]]]] = None,
) -> tuple[str, bool, int, Optional[tuple[int, int]], tuple[bool, ...]]:
    """Remove inline HTML comments (``<!-- ... -->``) and redact CommonMark code-span
    and inline-link destination/title contents (including multiline spans within a
    paragraph) while preserving backslash escapes and outside-span text for declaration
    matching.

    Each code-span segment (including lines entered with an open multiline span) is
    replaced with a neutral word-character placeholder (``_CODE_SPAN_PLACEHOLDER``)
    so literal ``<!--`` or ``SHELVED`` examples inside code spans or inline-link titles
    neither open HTML comments nor match as shelving declarations, and leading code spans
    cannot be stripped by ``_LEADING_DECORATION_RE`` into a false match.

    ``open_link_stack`` tracks active opener brackets within the current paragraph:
    each entry is ``True`` for an image opener (``![``) or ``False`` for a link opener
    (``[``). Per CommonMark §6.3, recognizing an inline link deactivates all enclosing
    link openers (leaving only enclosing image openers active).

    Returns ``(stripped_text, opened_unclosed_comment, trailing_code_ticks, inline_link_end, open_link_stack)``.
    When an unclosed ``<!--`` appears outside code spans and escapes, ``stripped_text``
    contains only the content preceding it and ``opened_unclosed_comment`` is ``True``.
    """
    out: list[str] = []
    stack = list(open_link_stack)
    i = 0
    n = len(text)
    if open_code_ticks > 0:
        close_pos = _find_exact_backtick_run(text, 0, open_code_ticks)
        if close_pos == -1:
            return _CODE_SPAN_PLACEHOLDER, False, open_code_ticks, None, tuple(stack)
        out.append(_CODE_SPAN_PLACEHOLDER)
        i = close_pos
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCT:
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            tick_len = j - i
            close_pos = _find_exact_backtick_run(text, j, tick_len)
            if close_pos != -1:
                out.append(_CODE_SPAN_PLACEHOLDER)
                i = close_pos
            elif has_closing_ticks_ahead is not None and has_closing_ticks_ahead(tick_len):
                out.append(_CODE_SPAN_PLACEHOLDER)
                return "".join(out), False, tick_len, None, tuple(stack)
            else:
                out.append(text[i:j])
                i = j
            continue
        if text.startswith("<!--", i):
            if text.startswith("<!-->", i):
                i += 5
                continue
            if text.startswith("<!--->", i):
                i += 6
                continue
            close = text.find("-->", i + 4)
            if close != -1:
                i = close + 3
                continue
            if has_closing_comment_ahead is not None and has_closing_comment_ahead():
                return "".join(out), True, 0, None, tuple(stack)
            out.append("<!--")
            i += 4
            continue
        if ch == "<":
            tag_match = _INLINE_HTML_TAG_RE.match(text, i)
            if tag_match is not None:
                i = tag_match.end()
                continue
            if find_inline_html_close_ahead is not None:
                html_end = find_inline_html_close_ahead(text[i:])
                if html_end is not None:
                    return "".join(out), False, 0, html_end, tuple(stack)
        if text.startswith("![", i):
            stack.append(True)
            out.append("![")
            i += 2
            continue
        if ch == "[":
            stack.append(False)
            out.append(ch)
            i += 1
            continue
        if text.startswith("](", i) and stack:
            same_line_end = _parse_inline_link_tail(text, i + 2)
            if same_line_end is not None:
                was_image = stack.pop()
                if not was_image:
                    # CommonMark §6.3: links may not contain links; deactivate enclosing `[` openers.
                    stack = [entry for entry in stack if entry]
                out.append("]" + _CODE_SPAN_PLACEHOLDER)
                i = same_line_end
                continue
            if find_inline_link_close_ahead is not None:
                ml_end = find_inline_link_close_ahead(text[i + 2 :])
                if ml_end is not None:
                    was_image = stack.pop()
                    if not was_image:
                        stack = [entry for entry in stack if entry]
                    out.append("]" + _CODE_SPAN_PLACEHOLDER)
                    return "".join(out), False, 0, ml_end, tuple(stack)
        if ch == "]" and stack:
            stack.pop()
        out.append(ch)
        i += 1
    return "".join(out), False, 0, None, tuple(stack)


def detect_legacy_shelved_banner(text: str) -> Optional[tuple[str, Optional[str]]]:
    """Return ``(banner_line, shelved_date)`` when the leading banner carries an
    explicit legacy SHELVED declaration, else ``None`` (agent-harness#1215).

    Scans only non-fenced, non-HTML-comment lines before the first Markdown H2
    heading and requires an explicit declaration boundary immediately after
    ``SHELVED`` (date, colon/dash delimiter, or end-of-declaration) so ordinary
    blockquote prose (including hyphenated compounds like ``Shelved-in-place``),
    HTML comments, and fenced or indented code examples (including inside nested
    blockquotes and lists) are never misclassified. Extracts ``shelved_date``
    solely from the declaration itself, never from later prose explanations.
    """
    fence_char: Optional[str] = None
    fence_len = 0
    fence_containers: tuple[tuple[str, int], ...] = ()
    raw_html_end_re: Optional[re.Pattern[str]] = None
    raw_html_containers: tuple[tuple[str, int], ...] = ()
    in_blank_terminated_html = False
    blank_html_containers: tuple[tuple[str, int], ...] = ()
    in_paragraph = False
    paragraph_base_containers: tuple[tuple[str, int], ...] = ()
    in_html_comment = False
    html_comment_containers: tuple[tuple[str, int], ...] = ()
    code_span_ticks = 0
    code_span_containers: tuple[tuple[str, int], ...] = ()
    open_link_stack: tuple[bool, ...] = ()
    inline_link_end: Optional[tuple[int, int]] = None
    inline_link_containers: tuple[tuple[str, int], ...] = ()
    active_containers: list[tuple[str, int]] = []
    skip_until_line = -1
    lines = text.splitlines()
    for line_index, line in enumerate(lines):
        if line_index <= skip_until_line:
            continue
        if inline_link_end is not None:
            end_line, end_offset = inline_link_end
            if line_index < end_line:
                continue
            _link_next, link_inner, _link_opened = _advance_containers(
                line, list(inline_link_containers), in_paragraph=True
            )
            inline_link_end = None
            active_containers = list(inline_link_containers)
            inline_link_containers = ()
            reused_tail = link_inner[end_offset:]
            if not reused_tail.strip():
                continue
        else:
            reused_tail = None
        if fence_char is not None:
            code_span_ticks = 0
            code_span_containers = ()
            in_paragraph = False
            paragraph_base_containers = ()
            rem = _match_active_containers(line, fence_containers)
            if rem is not None:
                # CommonMark: a closing code fence may be indented 0-3 spaces only.
                leading_spaces = len(rem) - len(rem.lstrip(" "))
                if leading_spaces <= 3:
                    candidate = rem[leading_spaces:]
                    if (
                        candidate.startswith(fence_char * fence_len)
                        and candidate.rstrip(" \t").strip(fence_char) == ""
                    ):
                        active_containers = list(fence_containers)
                        fence_char = None
                        fence_len = 0
                        fence_containers = ()
                continue
            # Enclosing blockquote or list container ended; close fence and re-evaluate line.
            active_containers = list(fence_containers)
            fence_char = None
            fence_len = 0
            fence_containers = ()
        if raw_html_end_re is not None:
            code_span_ticks = 0
            code_span_containers = ()
            in_paragraph = False
            paragraph_base_containers = ()
            rem = (
                _match_active_containers(line, raw_html_containers)
                if raw_html_containers
                else line
            )
            if rem is not None:
                if raw_html_end_re.search(rem) is not None:
                    active_containers = list(raw_html_containers)
                    raw_html_end_re = None
                    raw_html_containers = ()
                continue
            # Enclosing container ended before closing HTML tag; close block and re-evaluate line.
            active_containers = list(raw_html_containers)
            raw_html_end_re = None
            raw_html_containers = ()
        if in_blank_terminated_html:
            code_span_ticks = 0
            code_span_containers = ()
            in_paragraph = False
            paragraph_base_containers = ()
            rem = (
                _match_active_containers(line, blank_html_containers)
                if blank_html_containers
                else line
            )
            if rem is not None:
                if not rem.strip():
                    active_containers = list(blank_html_containers)
                    in_blank_terminated_html = False
                    blank_html_containers = ()
                continue
            # Enclosing container ended; close Type 6/7 HTML block and re-evaluate line.
            active_containers = list(blank_html_containers)
            in_blank_terminated_html = False
            blank_html_containers = ()
        if in_html_comment and reused_tail is None:
            code_span_ticks = 0
            code_span_containers = ()
            _comment_next, rem, comment_opened_new = _advance_containers(
                line, list(html_comment_containers), in_paragraph=True
            )
            if (
                line.strip()
                and not comment_opened_new
                and rem.strip()
                and not _interrupts_paragraph(rem)
            ):
                close_idx = rem.find("-->")
                if close_idx == -1:
                    continue
                saved_containers = list(html_comment_containers)
                in_html_comment = False
                html_comment_containers = ()
                active_containers = saved_containers
                tail = rem[close_idx + 3 :]
                if not tail.strip():
                    continue
                reused_tail = tail
            else:
                # Enclosing container or paragraph ended before `-->`; close comment and re-evaluate line.
                active_containers = list(html_comment_containers)
                in_html_comment = False
                html_comment_containers = ()
        if reused_tail is None:
            base_containers = (
                list(code_span_containers)
                if code_span_ticks > 0
                else (list(paragraph_base_containers) if in_paragraph else active_containers)
            )
            active_containers, inner_for_fence, opened_new = _advance_containers(
                line, base_containers, in_paragraph=(in_paragraph or code_span_ticks > 0)
            )
            if not active_containers and _H2_HEADING_RE.match(line):
                break
            if (
                code_span_ticks > 0
                and (
                    opened_new
                    or not inner_for_fence.strip()
                    or _interrupts_paragraph(inner_for_fence)
                )
            ):
                code_span_ticks = 0
                code_span_containers = ()
            fence_match = _FENCE_OPEN_RE.match(inner_for_fence)
            if fence_match is not None and code_span_ticks == 0:
                marker = fence_match.group(1)
                # CommonMark: info string for backtick fences cannot contain backticks;
                # info string text (e.g. ```html <!--) is literal, never an HTML comment.
                if marker[0] == "~" or "`" not in inner_for_fence[fence_match.end():]:
                    in_paragraph = False
                    paragraph_base_containers = ()
                    fence_char = marker[0]
                    fence_len = len(marker)
                    fence_containers = tuple(active_containers)
                    continue
            if code_span_ticks == 0:
                raw_end_re: Optional[re.Pattern[str]] = None
                if _RAW_HTML_TYPE1_OPEN_RE.match(inner_for_fence) is not None:
                    raw_end_re = _RAW_HTML_TYPE1_END_RE
                elif _HTML_COMMENT_BLOCK_OPEN_RE.match(inner_for_fence) is not None:
                    raw_end_re = _HTML_COMMENT_BLOCK_END_RE
                elif _RAW_HTML_CDATA_OPEN_RE.match(inner_for_fence) is not None:
                    raw_end_re = _RAW_HTML_CDATA_END_RE
                elif _HTML_PI_BLOCK_OPEN_RE.match(inner_for_fence) is not None:
                    raw_end_re = _HTML_PI_BLOCK_END_RE
                elif _HTML_DECL_BLOCK_OPEN_RE.match(inner_for_fence) is not None:
                    raw_end_re = _HTML_DECL_BLOCK_END_RE
                if raw_end_re is not None:
                    in_paragraph = False
                    paragraph_base_containers = ()
                    if raw_end_re.search(inner_for_fence) is None:
                        raw_html_end_re = raw_end_re
                        raw_html_containers = tuple(active_containers)
                    continue
                if _RAW_HTML_TYPE6_OPEN_RE.match(inner_for_fence) is not None or (
                    (not in_paragraph or opened_new)
                    and _RAW_HTML_TYPE7_OPEN_RE.match(inner_for_fence) is not None
                ):
                    in_paragraph = False
                    paragraph_base_containers = ()
                    in_blank_terminated_html = True
                    blank_html_containers = tuple(active_containers)
                    continue
            if not inner_for_fence.strip():
                in_paragraph = False
                paragraph_base_containers = ()
                continue
            if opened_new:
                in_paragraph = False
                paragraph_base_containers = ()
        else:
            inner_for_fence = reused_tail
        is_indented_code = (
            reused_tail is None
            and code_span_ticks == 0
            and not in_paragraph
            and _leading_indent_columns(inner_for_fence) >= 4
        )
        if is_indented_code:
            continue
        if reused_tail is None and code_span_ticks == 0 and not in_paragraph:
            link_ref_end = _link_reference_definition_end_line(
                lines, line_index, tuple(active_containers), inner_for_fence
            )
            if link_ref_end is not None:
                skip_until_line = link_ref_end
                continue
        is_interrupter = reused_tail is None and _interrupts_paragraph(inner_for_fence)
        if not is_interrupter:
            if not in_paragraph:
                paragraph_base_containers = tuple(active_containers)
                open_link_stack = ()
            in_paragraph = True
        else:
            in_paragraph = False
            paragraph_base_containers = ()
            open_link_stack = ()
        cur_containers_tuple = (
            paragraph_base_containers if in_paragraph else tuple(active_containers)
        )
        was_open = code_span_ticks > 0
        paragraph_containers = code_span_containers if was_open else cur_containers_tuple
        lookahead = (
            None
            if is_interrupter
            else (
                lambda tick_len, _idx=line_index + 1, _c=paragraph_containers: (
                    _has_closing_backticks_in_paragraph(lines, _idx, _c, tick_len)
                )
            )
        )
        comment_lookahead = (
            None
            if is_interrupter
            else (
                lambda _idx=line_index + 1, _c=paragraph_containers: (
                    _has_closing_html_comment_in_paragraph(lines, _idx, _c)
                )
            )
        )
        inline_link_lookahead = (
            None
            if is_interrupter
            else (
                lambda first_tail, _idx=line_index + 1, _c=paragraph_containers: (
                    _find_inline_link_close_in_paragraph(lines, _idx, _c, first_tail)
                )
            )
        )
        inline_html_lookahead = (
            None
            if is_interrupter
            else (
                lambda first_tail, _idx=line_index + 1, _c=paragraph_containers: (
                    _find_inline_html_close_in_paragraph(lines, _idx, _c, first_tail)
                )
            )
        )
        (
            inner_for_fence,
            opened_comment,
            code_span_ticks,
            opened_inline_link,
            open_link_stack,
        ) = _strip_html_comments_preserving_code_spans(
            inner_for_fence,
            open_code_ticks=code_span_ticks,
            open_link_stack=open_link_stack,
            has_closing_ticks_ahead=lookahead,
            has_closing_comment_ahead=comment_lookahead,
            find_inline_link_close_ahead=inline_link_lookahead,
            find_inline_html_close_ahead=inline_html_lookahead,
        )
        if opened_inline_link is not None:
            inline_link_end = opened_inline_link
            inline_link_containers = cur_containers_tuple
        if code_span_ticks == 0:
            code_span_containers = ()
        elif not was_open:
            code_span_containers = cur_containers_tuple
        if opened_comment:
            in_html_comment = True
            html_comment_containers = cur_containers_tuple
            if not inner_for_fence.strip():
                continue
        # Only inspect lines inside at least one surviving blockquote container
        # (including lazy continuation lines of an active blockquote paragraph).
        if not any(kind == "bq" for kind, _indent in cur_containers_tuple):
            continue
        body = _LEADING_DECORATION_RE.sub("", inner_for_fence)
        match = _LEGACY_SHELVED_DECL_RE.match(body)
        if match is None:
            continue
        raw_date = (
            match.group("paren_date")
            or match.group("bare_date")
            or match.group("delim_paren_date")
            or match.group("delim_bare_date")
        )
        shelved_date: Optional[str] = None
        if raw_date is not None:
            try:
                date.fromisoformat(raw_date)
            except ValueError:
                shelved_date = None
            else:
                shelved_date = raw_date
        return line.strip(), shelved_date
    return None


def parse_roadmap_banner_status(text: str, path: str) -> str:
    """Parse the closed primary-banner lifecycle declaration of roadmap ``text``.

    Requires a nonempty Markdown H1 on line 1 and an empty line 2, then scans
    only the leading banner (everything before the first ``## `` body heading)
    for exactly one recognized full-line declaration at line 3. Advisory
    declarations are recognized only on line 3; advisory text elsewhere is
    advisory-text warning material, never a conflicting declaration. Returns
    ``"active"``, ``"delivered"``, ``"superseded"``, or ``"advisory"``; raises
    :class:`MalformedBannerError` on a missing, malformed, ambiguous, or
    misplaced declaration.
    """
    lines = text.splitlines()
    if not lines or not lines[0].startswith("# ") or not lines[0][2:].strip():
        raise MalformedBannerError(
            f"{path}: missing or empty Markdown H1 on line 1",
            roadmap_path=path,
        )
    if len(lines) < 2 or lines[1] != "":
        raise MalformedBannerError(
            f"{path}: line 2 must be blank",
            roadmap_path=path,
        )

    banner_end = len(lines)
    for index, line in enumerate(lines):
        if line.startswith("## "):
            banner_end = index
            break

    matches: List[tuple[int, str]] = []
    for index in range(banner_end):
        line = lines[index]
        for status, pattern in _BANNER_PATTERNS:
            if status == "advisory" and index != 2:
                continue
            match = pattern.match(line)
            if not match:
                continue
            try:
                date.fromisoformat(match.group("date"))
            except ValueError:
                continue
            matches.append((index, status))

    if not matches:
        raise MalformedBannerError(
            f"{path}: no recognized lifecycle declaration found",
            roadmap_path=path,
        )
    if len(matches) > 1:
        raise MalformedBannerError(
            f"{path}: ambiguous lifecycle declaration ({len(matches)} matches)",
            roadmap_path=path,
        )
    line_index, status = matches[0]
    if line_index != 2:
        raise MalformedBannerError(
            f"{path}: recognized lifecycle declaration at line {line_index + 1}, expected line 3",
            roadmap_path=path,
        )
    return status


def _declaration_line3(text: str) -> str:
    lines = text.splitlines()
    return lines[2] if len(lines) > 2 else ""


def parse_roadmap_status_manifest(text: str) -> dict:
    """Parse ``specs/roadmap-status.json`` bytes into a plain dict.

    Requires exactly ``schema``, ``selected_roadmap``, and ``roadmaps``;
    ``roadmaps`` must be a stable path-sorted array of ``{"path", "status"}``
    records with a recognized status. Raises :class:`MalformedRegistryError`
    on any structural defect. Does NOT check tracked-path coverage or
    banner coherence — that is :func:`read_roadmap_status`'s job.
    """
    try:
        data = _loads_strict(text)
    except ValueError as exc:
        raise MalformedRegistryError(f"roadmap-status.json is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {"schema", "selected_roadmap", "roadmaps"}:
        raise MalformedRegistryError("roadmap-status.json must contain exactly schema/selected_roadmap/roadmaps")
    if data.get("schema") != ROADMAP_STATUS_SCHEMA:
        raise MalformedRegistryError(f"unsupported roadmap-status schema: {data.get('schema')!r}")
    selected = data.get("selected_roadmap")
    if not isinstance(selected, str) or not selected:
        raise MalformedRegistryError("selected_roadmap must be a nonempty string")
    roadmaps = data.get("roadmaps")
    if not isinstance(roadmaps, list) or not roadmaps:
        raise MalformedRegistryError("roadmaps must be a nonempty array")
    seen: Set[str] = set()
    paths: List[str] = []
    for entry in roadmaps:
        if not isinstance(entry, dict) or set(entry) != {"path", "status"}:
            raise MalformedRegistryError("each roadmaps[] record must contain exactly path and status")
        path = entry["path"]
        status = entry["status"]
        if not isinstance(path, str) or not path:
            raise MalformedRegistryError("roadmaps[].path must be a nonempty string")
        if _escapes_repo(path) or not path.startswith("specs/") or not path.endswith(".md"):
            raise MalformedRegistryError(f"roadmaps[].path is noncanonical or escaping: {path!r}")
        if status not in ROADMAP_STATUSES:
            raise MalformedRegistryError(f"roadmaps[].status is unrecognized: {status!r}")
        if path in seen:
            raise MalformedRegistryError(f"duplicate roadmaps[] path: {path}")
        seen.add(path)
        paths.append(path)
    if paths != sorted(paths):
        raise MalformedRegistryError("roadmaps[] must be stable path-sorted")
    if selected not in seen:
        raise MalformedRegistryError(f"selected_roadmap {selected!r} is not one of roadmaps[]")
    selected_entry = next(entry for entry in roadmaps if entry["path"] == selected)
    if selected_entry["status"] != "active":
        raise MalformedRegistryError(f"selected_roadmap {selected!r} is not registered active")
    return data


def _escapes_repo(path: str) -> bool:
    if path.startswith("/") or path.startswith("\\"):
        return True
    return any(part in ("..", ".") for part in Path(path).parts)


def _repo_path_is_safely_absent(root_fd: int, rel_path: str) -> bool:
    if _escapes_repo(rel_path):
        return False
    parts = Path(rel_path).parts
    if not parts:
        return False
    nofollow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if nofollow is None or directory is None:
        return False
    directory_flags = (
        os.O_RDONLY | directory | nofollow | getattr(os, "O_CLOEXEC", 0)
    )

    def identity(value: os.stat_result) -> tuple[int, int, int, int, int]:
        return (
            value.st_dev,
            value.st_ino,
            value.st_mode,
            value.st_mtime_ns,
            value.st_ctime_ns,
        )

    opened = [os.dup(root_fd)]
    walked: list[tuple[int, str, int, tuple[int, int, int, int, int]]] = []
    missing: tuple[int, str] | None = None
    try:
        current_fd = opened[0]
        for index, part in enumerate(parts):
            try:
                before = os.stat(part, dir_fd=current_fd, follow_symlinks=False)
            except FileNotFoundError:
                missing = (current_fd, part)
                break
            if index == len(parts) - 1 or not stat.S_ISDIR(before.st_mode):
                return False
            child_fd = os.open(part, directory_flags, dir_fd=current_fd)
            opened.append(child_fd)
            after = os.stat(part, dir_fd=current_fd, follow_symlinks=False)
            expected = identity(before)
            if identity(after) != expected or identity(os.fstat(child_fd)) != expected:
                return False
            walked.append((current_fd, part, child_fd, expected))
            current_fd = child_fd

        if missing is None:
            return False
        for parent_fd, part, child_fd, expected in walked:
            if (
                identity(os.stat(part, dir_fd=parent_fd, follow_symlinks=False))
                != expected
                or identity(os.fstat(child_fd)) != expected
            ):
                return False
        missing_parent_fd, missing_name = missing
        try:
            os.stat(
                missing_name,
                dir_fd=missing_parent_fd,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            return True
        return False
    except OSError:
        return False
    finally:
        for opened_fd in reversed(opened):
            os.close(opened_fd)


@contextmanager
def _pinned_roadmap_sources(
    repo: Path,
    *,
    registry_rel: str = ROADMAP_STATUS_REGISTRY_REL,
    capture_required_marker: bool = True,
) -> Iterator[tuple[Path, int, dict[str, bytes]]]:
    from .plan_manifest import _regular_repo_files_sha256

    try:
        root = Path(repo).resolve(strict=True)
    except OSError as exc:
        raise MalformedRegistryError(
            f"cannot access roadmap repository root: {Path(repo).name or '.'}. "
            "Fix: pass an existing repository directory."
        ) from exc
    nofollow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if nofollow is None or directory is None:
        raise MalformedRegistryError("descriptor-pinned roadmap reads are unavailable")
    cloexec = getattr(os, "O_CLOEXEC", 0)
    directory_flags = os.O_RDONLY | directory | nofollow | cloexec

    def root_identity(value: os.stat_result) -> tuple[int, int, int, int, int]:
        return (
            value.st_dev,
            value.st_ino,
            value.st_mode,
            value.st_mtime_ns,
            value.st_ctime_ns,
        )

    try:
        root_before = os.stat(root, follow_symlinks=False)
    except OSError as exc:
        raise MalformedRegistryError(
            f"cannot access roadmap repository root: {Path(repo).name or '.'}. "
            "Fix: ensure the repository root is a readable directory."
        ) from exc
    if not stat.S_ISDIR(root_before.st_mode):
        raise MalformedRegistryError("roadmap repository root is not a directory")
    try:
        root_fd = os.open(root, directory_flags)
    except OSError as exc:
        raise MalformedRegistryError(
            f"cannot pin roadmap repository root: {Path(repo).name or '.'}. "
            "Fix: ensure the repository root is a readable directory."
        ) from exc
    consumer_exception = False
    try:
        expected_root = root_identity(os.fstat(root_fd))
        if expected_root != root_identity(root_before):
            raise MalformedRegistryError("roadmap repository root changed before read")
        descriptor_repo = next(
            (
                descriptor_root / str(root_fd)
                for descriptor_root in (Path("/proc/self/fd"), Path("/dev/fd"))
                if descriptor_root.is_dir()
            ),
            None,
        )
        if descriptor_repo is None:
            raise MalformedRegistryError(
                "descriptor-backed roadmap paths are unavailable"
            )

        marker_rel = "plans/phase-plan-v10-LEGIBLE.md"
        registry_path = descriptor_repo / registry_rel
        marker_path = descriptor_repo / marker_rel
        sources: dict[str, bytes] = {}
        source_paths: tuple[str, ...] = ()
        registry_present = os.path.lexists(registry_path)
        marker_present = False
        if registry_present:
            registry_source: dict[str, bytes] = {}
            if _regular_repo_files_sha256(
                root,
                (registry_rel,),
                root_fd=root_fd,
                content_out=registry_source,
            ) is None:
                raise MalformedRegistryError(
                    f"{registry_rel}: roadmap-status registry is not a stable regular repository file. "
                    f"Fix: replace {registry_rel} with a regular UTF-8 JSON file."
                )
            try:
                registry_text = registry_source[registry_rel].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MalformedRegistryError(
                    f"{registry_rel}: roadmap-status registry is not valid UTF-8. "
                    f"Fix: write valid UTF-8 JSON to {registry_rel}."
                ) from exc
            if not registry_text.strip():
                raise MalformedRegistryError(
                    f"roadmap-status.json is empty: {registry_rel}. "
                    f"Fix: populate {registry_rel} with a valid roadmap_status_manifest.v1 object."
                )
            registry_data = parse_roadmap_status_manifest(registry_text)
            source_paths = (
                registry_rel,
                *(entry["path"] for entry in registry_data["roadmaps"]),
            )
            if _regular_repo_files_sha256(
                root,
                source_paths,
                root_fd=root_fd,
                content_out=sources,
            ) is None:
                missing_or_bad = [
                    rel
                    for rel in source_paths
                    if _regular_repo_files_sha256(root, (rel,), root_fd=root_fd) is None
                ]
                bad_rel = ", ".join(missing_or_bad) if missing_or_bad else registry_rel
                raise MalformedRegistryError(
                    f"{bad_rel}: roadmap-status sources are not one stable regular-file snapshot. "
                    f"Fix: restore or make readable the regular file(s) ({bad_rel}) or update {registry_rel}."
                )
        else:
            if not _repo_path_is_safely_absent(root_fd, registry_rel):
                raise MalformedRegistryError(
                    f"{registry_rel}: roadmap-status registry is not safely absent. "
                    f"Fix: ensure {registry_rel} and its parent directories are real, readable repository paths."
                )
            if capture_required_marker:
                marker_present = os.path.lexists(marker_path)
                if marker_present and _regular_repo_files_sha256(
                    root,
                    (marker_rel,),
                    root_fd=root_fd,
                    content_out=sources,
                ) is None:
                    raise MalformedRegistryError(
                        f"{marker_rel}: required roadmap marker is not a stable regular repository file. "
                        f"Fix: restore {marker_rel} as a readable regular repository file."
                    )

        try:
            yield descriptor_repo, root_fd, sources
        except BaseException:
            consumer_exception = True
            raise

        if registry_present:
            final_sources: dict[str, bytes] = {}
            if _regular_repo_files_sha256(
                root,
                source_paths,
                root_fd=root_fd,
                content_out=final_sources,
            ) is None or final_sources != sources:
                raise MalformedRegistryError(
                    "roadmap-status sources changed during validation"
                )
        elif not _repo_path_is_safely_absent(root_fd, registry_rel):
            raise MalformedRegistryError(
                "roadmap-status registry appeared or became unsafe during validation"
            )
        elif capture_required_marker and marker_present:
            final_marker: dict[str, bytes] = {}
            if _regular_repo_files_sha256(
                root,
                (marker_rel,),
                root_fd=root_fd,
                content_out=final_marker,
            ) is None or final_marker != sources:
                raise MalformedRegistryError(
                    "required roadmap marker changed during validation"
                )
        elif capture_required_marker and os.path.lexists(marker_path):
            raise MalformedRegistryError(
                "required roadmap marker appeared during validation"
            )
        if root_identity(os.stat(root, follow_symlinks=False)) != expected_root:
            raise MalformedRegistryError(
                "roadmap repository root changed during validation"
            )
    except MalformedRegistryError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        if consumer_exception:
            raise
        raise MalformedRegistryError(
            "roadmap source snapshot failed. "
            f"Fix: ensure the repository root, {registry_rel} and the roadmap files are readable "
            "and not being changed, then retry."
        ) from exc
    finally:
        os.close(root_fd)


def _tracked_roadmap_paths(
    repo: Path, *, root_fd: int | None = None
) -> List[str]:
    """The exact Git-tracked ``specs/phase-plans-*.md`` path set, stable-sorted."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_")
    }
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    try:
        proc = subprocess.run(
            [
                "git",
                "--no-replace-objects",
                "-c",
                "core.commitGraph=false",
                "-C",
                str(repo),
                "ls-files",
                "-z",
                "--",
                "specs/phase-plans-*.md",
            ],
            capture_output=True,
            check=True,
            env=env,
            pass_fds=(root_fd,) if root_fd is not None else (),
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise MalformedRegistryError(
            "unable to list tracked roadmaps from Git index. "
            "Fix: verify the Git repository and index are readable "
            "(`git status` / `git ls-files -- specs/phase-plans-*.md`)."
        ) from exc
    names: List[str] = []
    for chunk in proc.stdout.split(b"\0"):
        if not chunk:
            continue
        try:
            names.append(chunk.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise MalformedRegistryError(
                "tracked roadmap filename under specs/ is not valid UTF-8. "
                "Fix: rename the tracked roadmap path under specs/ to valid UTF-8."
            ) from exc
    return sorted(names)


def _read_roadmap_status_sources(
    repo: Path,
    path: Path,
    *,
    root_fd: int,
    source_bytes: Mapping[str, bytes],
    registry_rel: str,
) -> Optional[dict]:
    """Read and fully coherence-validate ``specs/roadmap-status.json``.

    Returns ``None`` when ``path`` is wholly absent (the only "legacy"
    compatibility shape). When present, requires the registry to parse, its
    tracked-path set to equal the Git-tracked ``specs/phase-plans-*.md`` set
    exactly, and every path's registry status to equal its own parsed
    primary-banner status — all BEFORE returning any value. Raises a typed
    :class:`RoadmapStatusError` subclass on any defect.
    """
    repo = Path(repo)
    path = Path(path)
    registry_bytes = source_bytes.get(registry_rel)
    if registry_bytes is None:
        return None
    try:
        text = registry_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MalformedRegistryError(
            f"{registry_rel}: roadmap-status registry is not valid UTF-8. "
            f"Fix: write valid UTF-8 JSON to {registry_rel}.",
            roadmap_path=registry_rel,
        ) from exc
    if not text.strip():
        raise MalformedRegistryError(
            f"roadmap-status.json is empty: {registry_rel}. "
            f"Fix: populate {registry_rel} with a valid roadmap_status_manifest.v1 object.",
            roadmap_path=registry_rel,
        )
    try:
        data = parse_roadmap_status_manifest(text)
    except MalformedRegistryError as exc:
        if exc.roadmap_path is None:
            exc.roadmap_path = registry_rel
        raise

    registered_paths = sorted(entry["path"] for entry in data["roadmaps"])
    active_paths = [entry["path"] for entry in data["roadmaps"] if entry["status"] == "active"]
    if active_paths != [data["selected_roadmap"]]:
        raise StatusCoherenceError(
            f"roadmap-status.json must declare exactly the selected roadmap active: active={active_paths}. "
            f"Fix: in {registry_rel}, keep only {data['selected_roadmap']} active and give every other "
            "roadmap its non-active status.",
            roadmap_path=registry_rel,
        )
    tracked_paths = _tracked_roadmap_paths(repo, root_fd=root_fd)
    if registered_paths != tracked_paths:
        missing = sorted(set(tracked_paths) - set(registered_paths))
        extra = sorted(set(registered_paths) - set(tracked_paths))
        raise StatusCoherenceError(
            f"roadmap-status.json path coverage drift: missing={missing} extra={extra}. "
            f"Fix: add each missing path to {registry_rel}; for each extra path, track the file in Git "
            "or remove its record.",
            roadmap_path=registry_rel,
        )

    for entry in data["roadmaps"]:
        rel_path = entry["path"]
        try:
            banner_text = source_bytes[rel_path].decode("utf-8")
        except (KeyError, OSError, UnicodeDecodeError) as exc:
            raise StatusCoherenceError(
                f"{rel_path}: cannot read tracked roadmap. "
                f"Fix: ensure {rel_path} is a readable UTF-8 file tracked in Git.",
                roadmap_path=rel_path,
            ) from exc
        try:
            banner_status = parse_roadmap_banner_status(banner_text, rel_path)
        except MalformedBannerError as exc:
            shelved = detect_legacy_shelved_banner(banner_text)
            if shelved is not None:
                banner_line, shelved_date = shelved
                raise MalformedBannerError(
                    str(exc),
                    roadmap_path=rel_path,
                    banner_status="legacy_shelved",
                    banner_line=banner_line,
                    shelved_date=shelved_date,
                    legacy_shelved=True,
                ) from exc
            raise
        if banner_status == "active":
            shelved = detect_legacy_shelved_banner(banner_text)
            if shelved is not None:
                banner_line, shelved_date = shelved
                raise LegacyShelvedRoadmapError(
                    rel_path,
                    banner_line,
                    shelved_date=shelved_date,
                )
        if banner_status != entry["status"]:
            raise StatusCoherenceError(
                f"{rel_path}: registry status {entry['status']!r} disagrees with "
                f"banner status {banner_status!r}. "
                f"Fix: make the line-3 banner in {rel_path} and its status in {registry_rel} match.",
                roadmap_path=rel_path,
                banner_status=banner_status,
                banner_line=_declaration_line3(banner_text),
            )

    if data["selected_roadmap"] not in registered_paths:
        raise StatusCoherenceError(
            f"selected_roadmap {data['selected_roadmap']!r} is not tracked. "
            f"Fix: set selected_roadmap in {registry_rel} to a Git-tracked active roadmap.",
            roadmap_path=registry_rel,
        )

    return data


def read_roadmap_status(repo: Path, path: Path) -> Optional[dict]:
    repo_argument = Path(repo)
    repo_argument_absolute = Path(os.path.abspath(repo_argument))
    try:
        repo = repo_argument.resolve(strict=True)
    except OSError as exc:
        raise MalformedRegistryError(
            f"cannot access roadmap repository root: {repo_argument.name or '.'}. "
            "Fix: pass an existing repository directory."
        ) from exc
    requested = Path(path)
    if requested.is_absolute():
        requested = Path(os.path.abspath(requested))
        try:
            repo_relative = requested.relative_to(repo_argument_absolute)
        except ValueError:
            pass
        else:
            requested = repo / repo_relative
    else:
        repo_parts = repo_argument.parts
        explicitly_repo_prefixed = (
            not repo_argument.is_absolute()
            and bool(repo_parts)
            and requested.parts[: len(repo_parts)] == repo_parts
        )
        if explicitly_repo_prefixed:
            requested = repo.joinpath(*requested.parts[len(repo_parts) :])
        else:
            requested = repo / requested
    requested = Path(os.path.abspath(requested))
    try:
        registry_rel = requested.relative_to(repo).as_posix()
    except ValueError as exc:
        raise MalformedRegistryError(
            f"roadmap-status path escapes repository: {requested.name or requested}. "
            f"Fix: use a path inside the repository (such as {ROADMAP_STATUS_REGISTRY_REL})."
        ) from exc
    with _pinned_roadmap_sources(
        repo,
        registry_rel=registry_rel,
        capture_required_marker=False,
    ) as (descriptor_repo, root_fd, source_bytes):
        return _read_roadmap_status_sources(
            descriptor_repo,
            descriptor_repo / registry_rel,
            root_fd=root_fd,
            source_bytes=source_bytes,
            registry_rel=registry_rel,
        )


def _validate_roadmap_status_sources(
    repo: Path,
    required: bool,
    *,
    root_fd: int,
    source_bytes: Mapping[str, bytes],
) -> Optional[dict]:
    repo = Path(repo)
    registry_path = repo / ROADMAP_STATUS_REGISTRY_REL
    status = _read_roadmap_status_sources(
        repo,
        registry_path,
        root_fd=root_fd,
        source_bytes=source_bytes,
        registry_rel=ROADMAP_STATUS_REGISTRY_REL,
    )
    canonical_marker = "plans/phase-plan-v10-LEGIBLE.md"
    if status is None and required and canonical_marker in source_bytes:
        raise MalformedRegistryError(
            f"required roadmap-status registry is absent: {ROADMAP_STATUS_REGISTRY_REL}. "
            f"Fix: restore {ROADMAP_STATUS_REGISTRY_REL} and declare the active roadmap."
        )
    return status


def validate_roadmap_status_coherence(
    repo: Path, required: bool = False
) -> Optional[dict]:
    """Full coherence validation over ``specs/roadmap-status.json``.

    A wholly absent registry is a no-op for legacy/synthetic repositories.
    When the canonical LEGIBLE phase marker is present, ``required=True`` also
    makes absence a typed failure. Present-but-defective registries always fail.
    """
    status, _sources = _coherent_roadmap_status_sources(repo, required=required)
    return status


def _coherent_roadmap_status_sources(
    repo: Path, *, required: bool
) -> tuple[Optional[dict], dict[str, bytes]]:
    with _pinned_roadmap_sources(repo) as (
        descriptor_repo,
        pinned_root_fd,
        pinned_sources,
    ):
        status = _validate_roadmap_status_sources(
            descriptor_repo,
            required,
            root_fd=pinned_root_fd,
            source_bytes=pinned_sources,
        )
        return status, dict(pinned_sources)


def declared_active_roadmap(repo: Path) -> Path:
    """The sole on-disk roadmap that is both registered and banner-declared
    ``active``. With the registry present this is exactly its
    ``selected_roadmap``. With the registry wholly absent (legacy/synthetic
    repositories), falls back to the historical singleton-glob behavior:
    the sole ``specs/phase-plans-v*.md`` candidate, or the sole one whose own
    banner declares it ``active``."""
    repo = Path(repo)
    registry_path = repo / ROADMAP_STATUS_REGISTRY_REL
    status = read_roadmap_status(repo, registry_path)
    if status is not None:
        return (repo / status["selected_roadmap"]).resolve()

    candidates = sorted((repo / "specs").glob("phase-plans-v*.md"))
    if len(candidates) == 1:
        rel = candidates[0].relative_to(repo).as_posix()
        try:
            text = candidates[0].read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise MalformedBannerError(
                f"{rel}: cannot read roadmap lifecycle banner. "
                f"Fix: ensure {rel} is a readable UTF-8 roadmap markdown file."
            ) from exc
        if has_exact_advisory_banner(text):
            banner = _declaration_line3(text)
            raise NonActiveSelectionError(
                f"{rel}: advisory roadmap cannot be selected (banner line 3: {banner!r}). "
                f"Fix: select an active roadmap in {ROADMAP_STATUS_REGISTRY_REL} or pass --roadmap.",
                roadmap_path=rel,
                banner_status="advisory",
                banner_line=banner,
            )
        shelved = detect_legacy_shelved_banner(text)
        if shelved is not None:
            raise LegacyShelvedRoadmapError(rel, shelved[0], shelved_date=shelved[1])
        return candidates[0].resolve()
    active_candidates: List[Path] = []
    for candidate in candidates:
        rel = candidate.relative_to(repo).as_posix()
        try:
            text = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise MalformedBannerError(
                f"{rel}: cannot read roadmap lifecycle banner. "
                f"Fix: ensure {rel} is a readable UTF-8 roadmap markdown file.",
                roadmap_path=rel,
            ) from exc
        try:
            if parse_roadmap_banner_status(text, rel) == "active" and detect_legacy_shelved_banner(text) is None:
                active_candidates.append(candidate)
        except RoadmapStatusError:
            continue
    if len(active_candidates) == 1:
        return active_candidates[0].resolve()
    raise NonActiveSelectionError(
        "cannot determine the sole active roadmap in specs/. "
        "Fix: give exactly one specs/phase-plans-v*.md roadmap an active line-3 lifecycle banner "
        "or pass --roadmap."
    )


def main(argv: List[str], *, repo: Optional[Path] = None) -> int:
    if len(argv) < 2:
        prog = Path(argv[0]).name if argv else "validate_roadmap"
        print(f"usage: {prog} [--train] <roadmap-path>", file=sys.stderr)
        return 2

    # Handle --train flag
    train_mode = False
    args = list(argv[1:])
    if "--train" in args:
        train_mode = True
        args = [a for a in args if a != "--train"]

    if len(args) != 1:
        prog = Path(argv[0]).name if argv else "validate_roadmap"
        print(f"usage: {prog} [--train] <roadmap-path>", file=sys.stderr)
        return 2

    path = Path(args[0])
    display = _display_path(path, repo=repo)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(
            f"error: file not found: {display}. "
            "Fix: pass an existing roadmap path (for example specs/phase-plans-v*.md).",
            file=sys.stderr,
        )
        return 2
    except (OSError, UnicodeDecodeError):
        print(
            f"error: could not read {display}. "
            f"Fix: ensure {display} is a readable UTF-8 roadmap markdown file.",
            file=sys.stderr,
        )
        return 2

    for warning in (*advisory_text_warnings(text), *non_active_banner_warnings(text)):
        print(f"WARNING: {warning}", file=sys.stderr)

    if train_mode:
        errors = lint_train_roadmap_text(text)
        if errors:
            print(f"validate_roadmap (train): {len(errors)} issue(s) in {display}", file=sys.stderr)
            for e in errors:
                print(f"  • {e}", file=sys.stderr)
            return 1
        print(f"validate_roadmap (train): OK — {display}")
        return 0

    phases = _extract_phases(text)
    errors = lint_roadmap_text(text)
    if errors:
        print(f"validate_roadmap: {len(errors)} issue(s) in {display}", file=sys.stderr)
        for e in errors:
            print(f"  • {e}", file=sys.stderr)
        return 1
    print(f"validate_roadmap: OK — {len(phases)} phase(s) in {display}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
