"""Consiliency/agent-harness#1511 (grok-G9) — v10 -> v11 goal coverage guard.

Verifies that every open goal ID (`EC-<ALIAS>-<N>`) in `specs/phase-plans-v10.md`
as of `9eb77a3d` is either carried in `specs/phase-plans-v11.md`'s exit criteria,
explicitly recorded as met (and not carried) in that phase's scope notes, or
explicitly retired with an agreeing carried replacement goal ID, so no goal can
silently drop out of the active roadmap.

Two layers:
- ARM 0 parser and negative-control unit tests carry no file dependency and run
  everywhere (including Gate A clean-room runs where `specs/` is absent).
- Live-doc arms gate whenever the repository's `specs/` directory is present
  (failing loudly if any individual roadmap or manifest file is missing in a
  repository checkout, and skipping visibly only in clean-room layouts without
  `specs/`), pinning the `9eb77a3d` v10 goal set both by frozen canonical
  SHA-256 (for shallow CI checkouts) and directly against
  `git show 9eb77a3d:specs/phase-plans-v10.md` when git history includes `9eb77a3d`.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import roadmap_lint as _rl

REPO_ROOT = Path(__file__).resolve().parents[2]
SPECS_DIR = REPO_ROOT / "specs"
V10_PATH = SPECS_DIR / "phase-plans-v10.md"
V11_PATH = SPECS_DIR / "phase-plans-v11.md"
MANIFEST_PATH = REPO_ROOT / "plans" / "manifest.json"

V10_PIN_COMMIT = "9eb77a3d"
# SHA-256 of canonical JSON of `_extract_v10_goals` over `9eb77a3d:specs/phase-plans-v10.md`
# (19 phases, 159 declared EC-<ALIAS>-<N> exit criteria).
V10_PIN_GOALS_SHA256 = "412f9352cd519fe379432dfe638f81f027a7c87397efb0535eecd35fc7788499"
V10_DELIVERED_AT_PIN = frozenset(
    {"LEGIBLE", "CONFORM", "PROOFGATE", "GOVLEAN", "FABPUB", "FABREADMIT"}
)

# Only skip in standalone clean-room layouts where only `tests/` is copied (no repo root
# markers like `.git` or `CHANGELOG.md` at REPO_ROOT). Inside a repository checkout, even
# removing the entire `specs/` directory fails loud inside the live tests.
_IS_REPO_CHECKOUT = (REPO_ROOT / ".git").exists() or (REPO_ROOT / "CHANGELOG.md").is_file()
_needs_repo_checkout = pytest.mark.skipif(
    not _IS_REPO_CHECKOUT,
    reason="not a repository checkout (e.g. Gate A clean-room copies only tests/); "
    "live-doc arms gate only in repo-rooted runs",
)

_PHASE_HEADING_RE = re.compile(r"^###\s+Phase\s+\d+\s+[—-]\s+.*?\(([A-Z0-9]+)\)\s*$")
_SECTION_BOUNDARY_RE = re.compile(r"^##\s+")
_EXIT_CRITERIA_HEADING_RE = re.compile(r"^(?:\*\*Exit [Cc]riteria\*\*|####\s+Exit [Cc]riteria)")
_SCOPE_NOTES_HEADING_RE = re.compile(r"^(?:\*\*Scope notes\*\*|####\s+Scope notes)")
_SUBSECTION_HEADING_RE = re.compile(r"^(?:\*\*[A-Z]|####\s+|---\s*$)")
_DELIVERED_DISPOSITION_RE = re.compile(
    r"^Delivered\s*\(ledger\s*`?completed`?\)\.\s*Not carried\.?$"
)


def _goal_sort_key(goal_id: str) -> tuple[str, int]:
    prefix, num = goal_id.rsplit("-", 1)
    return (prefix, int(num))


def _canonical_goals_sha256(goals_by_phase: dict[str, list[str]]) -> str:
    canonical = json.dumps(goals_by_phase, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _strip_non_rendered_markdown(text: str) -> str:
    """Remove fenced code blocks and HTML comments before extracting active Markdown."""
    return _HTML_COMMENT_RE.sub("", _rl._without_fenced_code(text))


def _extract_v10_goals(text: str) -> dict[str, list[str]]:
    """Return `{alias: [EC-<ALIAS>-<N>, ...]}` for every phase in a roadmap, ignoring
    fenced code blocks and HTML comments."""
    stripped = _strip_non_rendered_markdown(text)
    phases: dict[str, set[str]] = {}
    current: str | None = None
    in_exit_criteria = False
    for line in stripped.splitlines():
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
    """Extract v10 phase aliases with an affirmative `Delivered (ledger completed). Not carried.`
    disposition in `## Absorbed work`, ignoring fenced code blocks and HTML comments."""
    stripped = _strip_non_rendered_markdown(v11_text)
    delivered: set[str] = set()
    in_absorbed = False
    for line in stripped.splitlines():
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
        if _DELIVERED_DISPOSITION_RE.fullmatch(right):
            delivered.update(re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", left))
    return delivered


def _extract_v11_phase_sections(v11_text: str) -> dict[str, str]:
    """Return `{alias: section_text}` for each phase heading in v11, with fenced code
    blocks and HTML comments already stripped."""
    stripped = _strip_non_rendered_markdown(v11_text)
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in stripped.splitlines():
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


def _completed_v10_phases_in_manifest(manifest: dict) -> set[str]:
    """Return aliases of phases marked `completed` specifically on `specs/phase-plans-v10.md`."""
    return {
        entry["phase_alias"]
        for entry in manifest.get("plans", [])
        if isinstance(entry, dict)
        and entry.get("status") == "completed"
        and isinstance(entry.get("roadmap_ref"), dict)
        and entry["roadmap_ref"].get("file") == "specs/phase-plans-v10.md"
        and isinstance(entry.get("phase_alias"), str)
    }


def _extract_v11_phase_accounting(
    alias: str, section_text: str
) -> tuple[set[str], set[str], dict[str, str], list[str]]:
    """Parse one fence-stripped v11 phase section into
    `(carried, met_not_carried, retired_replacements, errors)`.

    - `carried`: `EC-<ALIAS>-<N>` checkboxes under `**Exit criteria**`.
    - `met_not_carried`: `EC-<ALIAS>-<N>` IDs from a contiguous goal-ID list directly
      before `is/are met ... and not carried` under `**Scope notes**` (single IDs,
      comma lists like `EC-X-1, -3, -4, -5`, and ranges like `EC-X-1 to -4 and -6`).
    - `retired_replacements`: `{old_ec: new_ec}` where `**Exit criteria**` declares
      `EC-<ALIAS>-<NEW> — Replaces EC-<ALIAS>-<OLD>` and `**Scope notes**` states
      `EC-<ALIAS>-<OLD> is retired` with no conflicting replacement ID.
    """
    carried: set[str] = set()
    met_not_carried: set[str] = set()
    replaces_in_ec: dict[str, str] = {}
    retired_in_notes: dict[str, str | None] = {}
    errors: list[str] = []

    mode: str | None = None
    ec_re = re.compile(
        rf"^\s*-\s+\[[ xX]\]\s+(?:\*\*)?(EC-{re.escape(alias)}-\d+)(?:\*\*)?\b(.*)$"
    )
    replaces_re = re.compile(rf"\bReplaces\s+(EC-{re.escape(alias)}-\d+)\b")
    retired_re = re.compile(rf"\b(EC-{re.escape(alias)}-\d+)\s+is\s+retired\b")
    note_replacement_re = re.compile(rf"\b(EC-{re.escape(alias)}-\d+)\s+is\s+the\s+replacement\b")
    # Match ONLY an affirmative scope-note bullet opening with a contiguous goal-ID list
    # directly before `is/are met ... and not carried.` (cannot match embedded/hedged
    # clauses like `Whether EC-... are met ... and not carried is still under review.`).
    met_clause_re = re.compile(
        rf"^\s*-\s+EC-{re.escape(alias)}-(\d+)"
        rf"((?:\s+to\s+-\d+|(?:\s*,\s*|\s+and\s+)-\d+)*)"
        rf"\s+(?:is|are)\s+met\b[^.;]*\band\s+not\s+carried\.(?:\s|$)"
    )
    token_re = re.compile(r"\s+to\s+-(\d+)|(?:\s*,\s*|\s+and\s+)-(\d+)")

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
                old_id = retired_match.group(1)
                rep_match = note_replacement_re.search(line, retired_match.end())
                named_rep = rep_match.group(1) if rep_match else None
                retired_in_notes[old_id] = named_rep
            for met_match in met_clause_re.finditer(line):
                first_num = int(met_match.group(1))
                tail = met_match.group(2)
                nums = {first_num}
                pos = 0
                prev = first_num
                for tok in token_re.finditer(tail):
                    if tok.start() != pos:
                        errors.append(f"{alias}: non-contiguous goal list in scope note: {line!r}")
                        break
                    if tok.group(1) is not None:
                        end = int(tok.group(1))
                        if end < prev:
                            errors.append(f"{alias}: invalid range in scope note: {line!r}")
                            break
                        nums.update(range(prev, end + 1))
                        prev = end
                    else:
                        val = int(tok.group(2))
                        nums.add(val)
                        prev = val
                    pos = tok.end()
                else:
                    if pos != len(tail):
                        errors.append(f"{alias}: unparsed goal-ID tail in scope note: {line!r}")
                    else:
                        met_not_carried.update(f"EC-{alias}-{n}" for n in nums)

    retired_replacements: dict[str, str] = {}
    for old_id, new_id in replaces_in_ec.items():
        if old_id not in retired_in_notes or new_id not in carried:
            continue
        note_rep = retired_in_notes[old_id]
        if note_rep is not None and note_rep != new_id:
            errors.append(
                f"{alias}: conflicting replacement IDs for retired {old_id}: "
                f"exit criteria names {new_id} but scope notes name {note_rep}"
            )
            continue
        retired_replacements[old_id] = new_id
    return carried, met_not_carried, retired_replacements, errors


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
        carried, met, retired_replacements, errors = _extract_v11_phase_accounting(
            alias, v11_sections[alias]
        )
        violations.extend(errors)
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


def test_synthetic_fenced_exit_criterion_does_not_count_as_carried():
    """Codex R1 P1: wrapping an exit criterion in a Markdown code fence hides it from
    the roadmap parser, so this guard must treat it as dropped."""
    mutated = _SYNTHETIC_V11.replace(
        "- [ ] EC-ALPHA-5 — Carried; as defined in V10.\n",
        "```markdown\n- [ ] EC-ALPHA-5 — Carried; as defined in V10.\n```\n",
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("EC-ALPHA-5" in v for v in violations), violations


def test_synthetic_html_commented_exit_criterion_does_not_count_as_carried():
    """Codex R2 P1: wrapping an exit criterion in a multiline HTML comment hides it from
    rendered Markdown, so this guard must treat it as dropped."""
    mutated = _SYNTHETIC_V11.replace(
        "- [ ] EC-ALPHA-5 — Carried; as defined in V10.\n",
        "<!--\n- [ ] EC-ALPHA-5 — Carried; as defined in V10.\n-->\n",
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("EC-ALPHA-5" in v for v in violations), violations


def test_synthetic_hedged_met_claim_does_not_count_as_confirmed():
    """Codex R2 P1: an embedded/unresolved claim (`Whether EC-... are met ... and not
    carried is still under review.`) must not credit any goals as met."""
    mutated = _SYNTHETIC_V11.replace(
        "- EC-ALPHA-1 to -4 and -6 are met (agent-harness#1) and not carried.",
        "- Whether EC-ALPHA-1 to -4 and -6 are met (agent-harness#1) and not carried is still under review.",
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("EC-ALPHA-1" in v and "EC-ALPHA-6" in v for v in violations), violations


def test_synthetic_open_goal_before_met_clause_is_not_absorbed_into_range():
    """Codex R1 P1: `EC-ALPHA-1 remains open; EC-ALPHA-2 to -4 and -6 are met ...` must
    NOT mark EC-ALPHA-1 as met."""
    mutated = _SYNTHETIC_V11.replace(
        "EC-ALPHA-1 to -4 and -6 are met (agent-harness#1) and not carried.",
        "EC-ALPHA-1 remains open; EC-ALPHA-2 to -4 and -6 are met (agent-harness#1) and not carried.",
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("EC-ALPHA-1" in v for v in violations), violations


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


def test_synthetic_conflicting_replacement_ids_are_caught():
    """Codex R1 P2: if scope notes name a different replacement ID than exit criteria, fail."""
    mutated = _SYNTHETIC_V11.replace(
        "EC-BETA-4 is the replacement.",
        "EC-BETA-9 is the replacement.",
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("conflicting replacement IDs" in v and "EC-BETA-3" in v for v in violations), violations


def test_synthetic_missing_open_phase_is_caught():
    mutated = _SYNTHETIC_V11.split("### Phase 1 — Retired Replacement Phase (BETA)")[0]
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("open v10 phase BETA missing from v11" in v for v in violations), violations


def test_synthetic_ambiguous_delivered_disposition_is_rejected():
    """Codex R1 P2: ambiguous text like `Delivered status is disputed. Not carried pending decision.`
    must NOT be parsed as an affirmative delivered disposition."""
    mutated = _SYNTHETIC_V11.replace(
        "| DONEPH | Delivered (ledger `completed`). Not carried. |",
        "| DONEPH | Delivered status is disputed. Not carried pending decision. |",
    )
    assert mutated != _SYNTHETIC_V11
    violations = check_v10_goals_accounted_in_v11(
        _SYNTHETIC_V10, mutated, expected_delivered={"DONEPH"}
    )
    assert any("v11 delivered v10 phases" in v for v in violations), violations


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


def test_completed_v10_phases_in_manifest_scopes_by_roadmap_file():
    """Codex R1 P2: completed rows from other roadmaps (e.g. convergence-v1 INTEG) must
    not be treated as completed v10 phases."""
    manifest = {
        "plans": [
            {
                "phase_alias": "CONFORM",
                "status": "completed",
                "roadmap_ref": {"file": "specs/phase-plans-v10.md"},
            },
            {
                "phase_alias": "INTEG",
                "status": "completed",
                "roadmap_ref": {"file": "specs/phase-plans-convergence-v1.md"},
            },
            {
                "phase_alias": "INTEG",
                "status": "orphaned",
                "roadmap_ref": {"file": "specs/phase-plans-v10.md"},
            },
        ]
    }
    assert _completed_v10_phases_in_manifest(manifest) == {"CONFORM"}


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


def _require_repo_inputs() -> tuple[str, str, dict]:
    assert V10_PATH.is_file(), f"missing {V10_PATH}"
    assert V11_PATH.is_file(), f"missing {V11_PATH}"
    assert MANIFEST_PATH.is_file(), f"missing {MANIFEST_PATH}"
    v10_text = _load_v10_at_9eb77a3d_if_reachable() or V10_PATH.read_text(encoding="utf-8")
    v11_text = V11_PATH.read_text(encoding="utf-8")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return v10_text, v11_text, manifest


@_needs_repo_checkout
def test_v10_goal_set_matches_pinned_9eb77a3d_baseline():
    """The v10 declared goal map on disk must match `9eb77a3d` (by frozen digest always,
    and directly against `git show 9eb77a3d:specs/phase-plans-v10.md` when history is present)."""
    assert V10_PATH.is_file(), f"missing {V10_PATH}"
    disk_goals = _extract_v10_goals(V10_PATH.read_text(encoding="utf-8"))
    assert len(disk_goals) == 19
    assert sum(len(g) for g in disk_goals.values()) == 159
    assert _canonical_goals_sha256(disk_goals) == V10_PIN_GOALS_SHA256

    pinned_text = _load_v10_at_9eb77a3d_if_reachable()
    if pinned_text is not None:
        pinned_goals = _extract_v10_goals(pinned_text)
        assert pinned_goals == disk_goals


from source_checkout import is_source_checkout

_needs_source_checkout = pytest.mark.skipif(
    not is_source_checkout(),
    reason="requires repo-tree plans/manifest.json; absent in standalone-from-wheel clean room",
)


@_needs_repo_checkout
@_needs_source_checkout
def test_every_open_v10_goal_at_9eb77a3d_is_carried_or_recorded_met_in_v11():
    """Consiliency/agent-harness#1511: every open goal ID in v10 at `9eb77a3d` must be
    carried by v11 or explicitly recorded as met (or retired with an agreeing carried
    replacement)."""
    v10_text, v11_text, manifest = _require_repo_inputs()
    assert _completed_v10_phases_in_manifest(manifest) == set(V10_DELIVERED_AT_PIN)

    v10_goals = _extract_v10_goals(v10_text)
    open_v10_goal_count = sum(
        len(gids) for alias, gids in v10_goals.items() if alias not in V10_DELIVERED_AT_PIN
    )
    assert open_v10_goal_count == 104

    violations = check_v10_goals_accounted_in_v11(
        v10_text, v11_text, expected_delivered=V10_DELIVERED_AT_PIN
    )
    assert violations == [], "\n".join(violations)


@_needs_repo_checkout
@_needs_source_checkout
@pytest.mark.parametrize(
    ("anchor", "replacement", "expected_goal"),
    [
        ("- [ ] EC-SCHED-5 — Carried; as defined in V10.\n", "", "EC-SCHED-5"),
        (
            "- [ ] EC-LEGLIFE-1 — Carried; as defined in V10.\n",
            "```markdown\n- [ ] EC-LEGLIFE-1 — Carried; as defined in V10.\n```\n",
            "EC-LEGLIFE-1",
        ),
        (
            "- [ ] EC-LEGLIFE-2 — Carried; as defined in V10.\n",
            "<!--\n- [ ] EC-LEGLIFE-2 — Carried; as defined in V10.\n-->\n",
            "EC-LEGLIFE-2",
        ),
        (
            "- EC-RUNTIME-1, -3, -4, -5 are met (agent-harness#719, agent-harness#863, agent-harness#908) and not carried.",
            "- Whether EC-RUNTIME-1, -3, -4, -5 are met (agent-harness#719, agent-harness#863, agent-harness#908) and not carried is still under review.",
            "EC-RUNTIME-1",
        ),
        (
            "EC-HARDEN-1 to -4 are met (agent-harness#737) and not carried.",
            "EC-HARDEN-1 remains open; EC-HARDEN-2 to -4 are met (agent-harness#737) and not carried.",
            "EC-HARDEN-1",
        ),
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
        (
            "EC-HARDEN-6 is the replacement",
            "EC-HARDEN-7 is the replacement",
            "EC-HARDEN-5",
        ),
    ],
)
def test_live_v11_dropped_goal_mutations_fail(anchor, replacement, expected_goal):
    """Negative controls against the live v11 document: silently dropping any carried,
    fenced, clause-prefixed, range-met, single-met, or retired-replacement goal must turn
    the guard red."""
    v10_text, v11_text, _manifest = _require_repo_inputs()
    assert anchor in v11_text, f"live v11 mutation anchor not found: {anchor!r}"
    mutated = v11_text.replace(anchor, replacement, 1)
    violations = check_v10_goals_accounted_in_v11(
        v10_text, mutated, expected_delivered=V10_DELIVERED_AT_PIN
    )
    assert any(expected_goal in v for v in violations), violations
