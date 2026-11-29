"""Consiliency/agent-harness#1511 (grok-G9) — v10 -> v11 goal coverage guard.

Verifies that every open goal ID (`EC-<ALIAS>-<N>`) in `specs/phase-plans-v10.md`
as of `9eb77a3d` is either carried in `specs/phase-plans-v11.md`'s exit criteria,
explicitly recorded as met (and not carried) in that phase's scope notes, or
explicitly retired with a carried replacement goal ID, so no goal can silently
drop out of the active roadmap.

Two layers:
- ARM 0 parser and negative-control unit tests carry no file dependency and run
  everywhere (including Gate A clean-room runs where `specs/` is absent).
- Live-doc arms gate whenever `specs/` and `plans/manifest.json` are present
  (skipping visibly in clean-room runs), pinning the `9eb77a3d` v10 goal set both
  by frozen canonical SHA-256 (for shallow CI checkouts) and directly against
  `git show 9eb77a3d:specs/phase-plans-v10.md` when git history includes `9eb77a3d`.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
V10_PATH = REPO_ROOT / "specs" / "phase-plans-v10.md"
V11_PATH = REPO_ROOT / "specs" / "phase-plans-v11.md"
MANIFEST_PATH = REPO_ROOT / "plans" / "manifest.json"

V10_PIN_COMMIT = "9eb77a3d"
# SHA-256 of canonical JSON of `_extract_v10_goals` over `9eb77a3d:specs/phase-plans-v10.md`
# (19 phases, 159 declared EC-<ALIAS>-<N> exit criteria).
V10_PIN_GOALS_SHA256 = "412f9352cd519fe379432dfe638f81f027a7c87397efb0535eecd35fc7788499"
V10_DELIVERED_AT_PIN = frozenset(
    {"LEGIBLE", "CONFORM", "PROOFGATE", "GOVLEAN", "FABPUB", "FABREADMIT"}
)

_needs_roadmaps = pytest.mark.skipif(
    not (V10_PATH.is_file() and V11_PATH.is_file() and MANIFEST_PATH.is_file()),
    reason="specs/phase-plans-v10.md, specs/phase-plans-v11.md, or plans/manifest.json "
    "absent (e.g. Gate A clean-room); live-doc arms gate only in repo-rooted runs",
)

_PHASE_HEADING_RE = re.compile(r"^###\s+Phase\s+\d+\s+[—-]\s+.*?\(([A-Z0-9]+)\)\s*$")
_SECTION_BOUNDARY_RE = re.compile(r"^##\s+")
_EXIT_CRITERIA_HEADING_RE = re.compile(r"^(?:\*\*Exit [Cc]riteria\*\*|####\s+Exit [Cc]riteria)")
_SCOPE_NOTES_HEADING_RE = re.compile(r"^(?:\*\*Scope notes\*\*|####\s+Scope notes)")
_SUBSECTION_HEADING_RE = re.compile(r"^(?:\*\*[A-Z]|####\s+|---\s*$)")


def _goal_sort_key(goal_id: str) -> tuple[str, int]:
    prefix, num = goal_id.rsplit("-", 1)
    return (prefix, int(num))


def _canonical_goals_sha256(goals_by_phase: dict[str, list[str]]) -> str:
    canonical = json.dumps(goals_by_phase, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _extract_v10_goals(text: str) -> dict[str, list[str]]:
    """Return `{alias: [EC-<ALIAS>-<N>, ...]}` for every phase in a roadmap."""
    phases: dict[str, set[str]] = {}
    current: str | None = None
    in_exit_criteria = False
    for line in text.splitlines():
        heading = _PHASE_HEADING_RE.match(line)
        if heading:
            current = heading.group(1)
            phases.setdefault(current, set())
            in_exit_criteria = False
            continue
        if _SECTION_BOUNDARY_RE.match(line):
            current = None
            in_exit_criteria = False
            continue
        if current is None:
            continue
        if _EXIT_CRITERIA_HEADING_RE.match(line):
            in_exit_criteria = True
            continue
        if in_exit_criteria and _SUBSECTION_HEADING_RE.match(line):
            in_exit_criteria = False
            continue
        if in_exit_criteria:
            match = re.match(
                rf"^\s*-\s+\[[ xX]\]\s+(?:\*\*)?(EC-{re.escape(current)}-\d+)(?:\*\*)?\b",
                line,
            )
            if match:
                phases[current].add(match.group(1))
    return {
        alias: sorted(gids, key=_goal_sort_key)
        for alias, gids in sorted(phases.items())
    }


def _extract_v11_delivered_phases(v11_text: str) -> set[str]:
    """Extract v10 phase aliases marked `Delivered ... Not carried` in `## Absorbed work`."""
    delivered: set[str] = set()
    in_absorbed = False
    for line in v11_text.splitlines():
        if re.match(r"^##\s+Absorbed work\b", line):
            in_absorbed = True
            continue
        if in_absorbed and _SECTION_BOUNDARY_RE.match(line):
            break
        if not in_absorbed or not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        left, right = cells[0], cells[1]
        if "Delivered" in right and "Not carried" in right:
            delivered.update(re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", left))
    return delivered


def _extract_v11_phase_sections(v11_text: str) -> dict[str, str]:
    """Return `{alias: section_text}` for each phase heading in v11."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in v11_text.splitlines():
        heading = _PHASE_HEADING_RE.match(line)
        if heading:
            current = heading.group(1)
            sections[current] = [line]
            continue
        if _SECTION_BOUNDARY_RE.match(line):
            current = None
            continue
        if current is not None:
            sections[current].append(line)
    return {alias: "\n".join(lines) for alias, lines in sections.items()}


def _extract_v11_phase_accounting(
    alias: str, section_text: str
) -> tuple[set[str], set[str], dict[str, str]]:
    """Parse one v11 phase section into `(carried, met_not_carried, retired_replacements)`.

    - `carried`: `EC-<ALIAS>-<N>` checkboxes under `**Exit criteria**`.
    - `met_not_carried`: `EC-<ALIAS>-<N>` IDs explicitly recorded as `met ... and not carried`
      under `**Scope notes**` (supporting single IDs, comma lists like `EC-X-1, -3, -4, -5`,
      and ranges like `EC-X-1 to -4 and -6`).
    - `retired_replacements`: `{old_ec: new_ec}` where `**Exit criteria**` declares
      `EC-<ALIAS>-<NEW> — Replaces EC-<ALIAS>-<OLD>` and `**Scope notes**` states
      `EC-<ALIAS>-<OLD> is retired`.
    """
    carried: set[str] = set()
    met_not_carried: set[str] = set()
    replaces_in_ec: dict[str, str] = {}
    retired_in_notes: set[str] = set()

    mode: str | None = None
    ec_re = re.compile(
        rf"^\s*-\s+\[[ xX]\]\s+(?:\*\*)?(EC-{re.escape(alias)}-\d+)(?:\*\*)?\b(.*)$"
    )
    replaces_re = re.compile(rf"\bReplaces\s+(EC-{re.escape(alias)}-\d+)\b")
    retired_re = re.compile(rf"\b(EC-{re.escape(alias)}-\d+)\s+is\s+retired\b")
    met_sentence_re = re.compile(
        rf"\bEC-{re.escape(alias)}-(\d+)([^.]*?)\s+(?:is|are)\s+met\b[^.]*\band\s+not\s+carried\b"
    )

    for line in section_text.splitlines():
        if _EXIT_CRITERIA_HEADING_RE.match(line):
            mode = "exit_criteria"
            continue
        if _SCOPE_NOTES_HEADING_RE.match(line):
            mode = "scope_notes"
            continue
        if mode is not None and _SUBSECTION_HEADING_RE.match(line):
            mode = None
            continue

        if mode == "exit_criteria":
            match = ec_re.match(line)
            if match:
                gid, rest = match.group(1), match.group(2)
                carried.add(gid)
                rep = replaces_re.search(rest)
                if rep:
                    replaces_in_ec[rep.group(1)] = gid
        elif mode == "scope_notes":
            for retired_match in retired_re.finditer(line):
                retired_in_notes.add(retired_match.group(1))
            for met_match in met_sentence_re.finditer(line):
                first_num = int(met_match.group(1))
                tail = met_match.group(2)
                nums = {first_num}
                pos = 0
                prev = first_num
                token_re = re.compile(r"\bto\s+-(\d+)\b|(?:,\s*|\band\s+)-(\d+)\b")
                for tok in token_re.finditer(tail):
                    if tok.group(1) is not None:
                        end = int(tok.group(1))
                        assert end >= prev, f"invalid range in scope note: {line!r}"
                        nums.update(range(prev, end + 1))
                        prev = end
                    else:
                        val = int(tok.group(2))
                        nums.add(val)
                        prev = val
                    pos = tok.end()
                remainder = tail[pos:].strip()
                assert not remainder, f"unparsed goal-ID clause {remainder!r} in {line!r}"
                met_not_carried.update(f"EC-{alias}-{n}" for n in nums)

    retired_replacements = {
        old_id: new_id
        for old_id, new_id in replaces_in_ec.items()
        if old_id in retired_in_notes and new_id in carried
    }
    return carried, met_not_carried, retired_replacements


def check_v10_goals_accounted_in_v11(
    v10_text: str,
    v11_text: str,
    *,
    expected_delivered: frozenset[str] | set[str] | None = None,
) -> list[str]:
    """Return a list of violations; empty means every open v10 goal is accounted for in v11."""
    violations: list[str] = []
    v10_goals = _extract_v10_goals(v10_text)
    if not v10_goals:
        return ["v10 roadmap parsed zero phases/goals"]

    delivered = _extract_v11_delivered_phases(v11_text)
    if expected_delivered is not None and delivered != set(expected_delivered):
        violations.append(
            f"v11 delivered v10 phases {sorted(delivered)} != expected {sorted(expected_delivered)}"
        )

    v11_sections = _extract_v11_phase_sections(v11_text)
    for alias, goals in v10_goals.items():
        if alias in delivered:
            continue
        if alias not in v11_sections:
            violations.append(
                f"open v10 phase {alias} missing from v11 (unaccounted goals: {', '.join(goals)})"
            )
            continue
        carried, met, retired_replacements = _extract_v11_phase_accounting(
            alias, v11_sections[alias]
        )
        overlap = sorted(carried & met, key=_goal_sort_key)
        if overlap:
            violations.append(
                f"{alias}: goal(s) listed as both carried and met-not-carried: {', '.join(overlap)}"
            )
        accounted = carried | met | set(retired_replacements)
        missing = [gid for gid in goals if gid not in accounted]
        if missing:
            violations.append(
                f"{alias}: open v10 goal(s) neither carried nor recorded met/retired in v11: "
                + ", ".join(missing)
            )
    return violations


# --- ARM 0: pure unit & negative-control arms (run everywhere, including clean-room) ---

_SYNTHETIC_V10 = """\
# Phase roadmap v10

### Phase 0 — Delivered Phase (DONEPH)

**Exit criteria**
- [ ] EC-DONEPH-0 — done zero.
- [ ] EC-DONEPH-1 — done one.

### Phase 1 — Carried Phase (ALPHA)

**Exit criteria**
- [ ] EC-ALPHA-0 — alpha zero.
- [ ] EC-ALPHA-1 — alpha one.
- [ ] EC-ALPHA-2 — alpha two.
- [ ] EC-ALPHA-3 — alpha three.
- [ ] EC-ALPHA-4 — alpha four.
- [ ] EC-ALPHA-5 — alpha five.
- [ ] EC-ALPHA-6 — alpha six.

### Phase 2 — Retired Replacement Phase (BETA)

**Exit criteria**
- [ ] EC-BETA-0 — beta zero.
- [ ] EC-BETA-1 — beta one.
- [ ] EC-BETA-2 — beta two.
- [ ] EC-BETA-3 — beta three.
"""

_SYNTHETIC_V11 = """\
# Phase roadmap v11

## Absorbed work

| v10 phase | Disposition in v11 |
|---|---|
| DONEPH | Delivered (ledger `completed`). Not carried. |
| ALPHA, BETA | Carried, partly delivered. |

## Phases

### Phase 0 — Carried Phase (ALPHA)

**Exit criteria**
- [ ] EC-ALPHA-0 — Carried; as defined in V10.
- [ ] EC-ALPHA-5 — Carried; as defined in V10.

**Scope notes**
- EC-ALPHA-1 to -4 and -6 are met (agent-harness#1) and not carried.

### Phase 1 — Retired Replacement Phase (BETA)

**Exit criteria**
- [ ] EC-BETA-0 — Carried; as defined in V10.
- [ ] EC-BETA-4 — Replaces EC-BETA-3: tightened invariant.

**Scope notes**
- EC-BETA-1, -2 are met (agent-harness#2) and not carried.
- EC-BETA-3 is retired as written; EC-BETA-4 is the replacement.
"""


def test_synthetic_v10_v11_accounting_passes_when_complete():
    assert (
        check_v10_goals_accounted_in_v11(
            _SYNTHETIC_V10, _SYNTHETIC_V11, expected_delivered={"DONEPH"}
        )
        == []
    )


def test_synthetic_dropped_carried_goal_is_caught():
    mutated = _SYNTHETIC_V11.replace("- [ ] EC-ALPHA-5 — Carried; as defined in V10.\n", "")
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("EC-ALPHA-5" in v for v in violations), violations


def test_synthetic_shrunk_met_range_is_caught():
    mutated = _SYNTHETIC_V11.replace("EC-ALPHA-1 to -4 and -6", "EC-ALPHA-1 to -3 and -6")
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("EC-ALPHA-4" in v for v in violations), violations


def test_synthetic_contradictory_carried_and_met_goal_is_caught():
    mutated = _SYNTHETIC_V11.replace(
        "EC-ALPHA-1 to -4 and -6 are met", "EC-ALPHA-1 to -5 and -6 are met"
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("both carried and met-not-carried" in v and "EC-ALPHA-5" in v for v in violations)


def test_synthetic_retired_goal_without_carried_replacement_is_caught():
    mutated = _SYNTHETIC_V11.replace("- [ ] EC-BETA-4 — Replaces EC-BETA-3: tightened invariant.\n", "")
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("EC-BETA-3" in v for v in violations), violations


def test_synthetic_missing_open_phase_is_caught():
    mutated = _SYNTHETIC_V11.split("### Phase 1 — Retired Replacement Phase (BETA)")[0]
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("open v10 phase BETA missing from v11" in v for v in violations), violations


def test_synthetic_uncompleted_phase_claimed_delivered_is_caught():
    mutated = _SYNTHETIC_V11.replace(
        "| DONEPH | Delivered (ledger `completed`). Not carried. |",
        "| DONEPH, BETA | Delivered (ledger `completed`). Not carried. |",
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("v11 delivered v10 phases" in v and "BETA" in v for v in violations), violations


# --- Live-doc arms (gate in repo-rooted checkouts; skip visibly in clean-room) ---

def _load_v10_at_9eb77a3d_if_reachable() -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "show", f"{V10_PIN_COMMIT}:specs/phase-plans-v10.md"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout:
        return proc.stdout
    return None


@_needs_roadmaps
def test_v10_goal_set_matches_pinned_9eb77a3d_baseline():
    """The v10 declared goal map on disk must match `9eb77a3d` (by frozen digest always,
    and directly against `git show 9eb77a3d:specs/phase-plans-v10.md` when history is present)."""
    disk_goals = _extract_v10_goals(V10_PATH.read_text(encoding="utf-8"))
    assert len(disk_goals) == 19
    assert sum(len(g) for g in disk_goals.values()) == 159
    assert _canonical_goals_sha256(disk_goals) == V10_PIN_GOALS_SHA256

    pinned_text = _load_v10_at_9eb77a3d_if_reachable()
    if pinned_text is not None:
        pinned_goals = _extract_v10_goals(pinned_text)
        assert pinned_goals == disk_goals


@_needs_roadmaps
def test_every_open_v10_goal_at_9eb77a3d_is_carried_or_recorded_met_in_v11():
    """Consiliency/agent-harness#1511: every open goal ID in v10 at `9eb77a3d` must be
    carried by v11 or explicitly recorded as met (or retired with a carried replacement)."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    completed_v10 = {
        entry["phase_alias"]
        for entry in manifest.get("plans", [])
        if isinstance(entry, dict)
        and entry.get("status") == "completed"
        and entry.get("phase_alias") in V10_DELIVERED_AT_PIN
    }
    assert completed_v10 == set(V10_DELIVERED_AT_PIN)

    v10_text = _load_v10_at_9eb77a3d_if_reachable() or V10_PATH.read_text(encoding="utf-8")
    v11_text = V11_PATH.read_text(encoding="utf-8")

    v10_goals = _extract_v10_goals(v10_text)
    open_v10_goal_count = sum(
        len(gids) for alias, gids in v10_goals.items() if alias not in V10_DELIVERED_AT_PIN
    )
    assert open_v10_goal_count == 104

    violations = check_v10_goals_accounted_in_v11(
        v10_text, v11_text, expected_delivered=V10_DELIVERED_AT_PIN
    )
    assert violations == [], "\n".join(violations)


@_needs_roadmaps
@pytest.mark.parametrize(
    ("anchor", "replacement", "expected_goal"),
    [
        ("- [ ] EC-SCHED-5 — Carried; as defined in V10.\n", "", "EC-SCHED-5"),
        ("EC-SCHED-1 to -4 and -6 are met", "EC-SCHED-1 to -3 and -6 are met", "EC-SCHED-4"),
        (
            "EC-REVIEWTRUTH-14 is met (agent-harness#921) and not carried.",
            "EC-REVIEWTRUTH-14 note removed.",
            "EC-REVIEWTRUTH-14",
        ),
        (
            "- [ ] EC-HARDEN-6 — Replaces EC-HARDEN-5:",
            "- [ ] EC-HARDEN-6 — Unrelated goal:",
            "EC-HARDEN-5",
        ),
    ],
)
def test_live_v11_dropped_goal_mutations_fail(anchor, replacement, expected_goal):
    """Negative controls against the live v11 document: silently dropping any carried,
    range-met, single-met, or retired-replacement goal must turn the guard red."""
    v10_text = _load_v10_at_9eb77a3d_if_reachable() or V10_PATH.read_text(encoding="utf-8")
    v11_text = V11_PATH.read_text(encoding="utf-8")
    assert anchor in v11_text, f"live v11 mutation anchor not found: {anchor!r}"
    mutated = v11_text.replace(anchor, replacement, 1)
    violations = check_v10_goals_accounted_in_v11(
        v10_text, mutated, expected_delivered=V10_DELIVERED_AT_PIN
    )
    assert any(expected_goal in v for v in violations), violations
