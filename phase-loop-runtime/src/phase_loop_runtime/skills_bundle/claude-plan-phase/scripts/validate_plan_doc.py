#!/usr/bin/env python3
"""
validate_plan_doc.py — mechanical lint for phase-plan docs.

Usage:
    validate_plan_doc.py <plan-path>

Checks the plan doc produced by /claude-plan-phase before it's handed off to
/claude-execute-phase. Exit 0 on clean pass; non-zero with a human-readable
failure list on stderr.

Checks (in order; all run even if earlier ones fail so the author sees
every issue at once):

  (A) Required top-level headings present:
        # <anything>
        ## Context
        ## Interface Freeze Gates
        ## Spec Closeout Plan
        ## Lane Index & Dependencies
        ## Lanes
        ## Execution Notes
        ## Acceptance Criteria
        ## Verification
      Optional: ## Cross-Repo Gates

  (B) Lane Index stanzas parse cleanly: each SL-N has
        Depends on:    comma-separated SL-IDs or (none)
        Blocks:        comma-separated SL-IDs or (none)
        Parallel-safe: yes | no | mixed

  (C) DAG has no cycles (topological sort succeeds).

  (D) `Owned files` globs across ### SL-N sections are disjoint.
        If run inside a git repo, expand each glob via `git ls-files`
        and check for overlap. Otherwise check exact glob duplication only; no prefix
        overlap proof is performed without tracked-file expansion.

  (E) Every `impl` task row in a lane's task table has a preceding
      `test` task in the same lane.

  (F) WARN when an `Interfaces consumed` entry is absent from every lane
      and is not tagged "(pre-existing)". The separate (O) runtime-IR
      check validates producer dependency edges when importable.

  (I) `Spec Closeout Plan` declares `spec_delta_closeout.v1`, a valid decision,
      target surfaces, evidence paths, and `metadata_only` redaction.

  (R) WARN when a declared owned file has a tracked conventional companion
      (test, snapshot, lockfile, `.env.example`, migration test) that no lane
      owns, or pins a timestamped migration name the generator will choose.

  (S) WARN when the execution plan exceeds its word budget (frontmatter
      excluded): base + per-lane words, 2000 + 500/lane by default. Set per
      repo or per phase in the committed `.phase-loop-planning.toml`;
      `--word-budget N` overrides. Referenced frozen artifacts are uncapped; move detail there.

Design: zero external deps (stdlib only). Parses markdown by regex on
stable headings produced by the claude-plan-phase template — not a full
Markdown parser, which would be overkill.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Set, Tuple


for _parent in Path(__file__).resolve().parents:
    _checkout_runtime = _parent / "phase-loop-runtime" / "src"
    if _checkout_runtime.is_dir():
        sys.path.insert(0, str(_checkout_runtime))
        break


# ---------------------------------------------------------------------------
# Data model

@dataclass
class Lane:
    sl_id: str                           # e.g. "SL-1"
    name: str                            # free-text after —
    depends_on: List[str] = field(default_factory=list)
    blocks: List[str] = field(default_factory=list)
    parallel_safe: str = ""              # yes | no | mixed
    owned_globs: List[str] = field(default_factory=list)
    interfaces_provided: List[str] = field(default_factory=list)
    interfaces_consumed: List[str] = field(default_factory=list)
    task_rows: List[dict] = field(default_factory=list)  # parsed from the markdown table


# ---------------------------------------------------------------------------
# Helpers

def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception as exc:
        _fail(f"cannot read {path}: {exc}")
        sys.exit(2)


def _top_headings(src: str) -> Set[str]:
    return {
        line[3:].strip()
        for line in src.splitlines()
        if line.startswith("## ")
    }


def _has_h1(src: str) -> bool:
    for line in src.splitlines():
        if line.startswith("# ") and not line.startswith("## "):
            return True
    return False


def _parse_frontmatter(src: str) -> dict:
    lines = src.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    data: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return data
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip().strip('"').strip("'")
    return {}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_section(src: str, heading: str) -> str:
    """Return the body of a ## heading up to the next ## heading or EOF."""
    lines = src.splitlines()
    want = f"## {heading}"
    in_section = False
    out: List[str] = []
    for line in lines:
        if line.startswith("## ") and line.strip() == want:
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if in_section:
            out.append(line)
    return "\n".join(out)


_SL_HEADER_RE = re.compile(r"^(SL-\d+)\s*—\s*(.+?)\s*$")
_KEY_VALUE_RE = re.compile(r"^\s*(Depends on|Blocks|Parallel-safe)\s*:\s*(.*?)\s*$")
_COMMA_SPLIT_RE = re.compile(r"[,\s]+")


def _parse_lane_index(body: str) -> List[Lane]:
    """Parse stanzas of the form:
        SL-1 — name
          Depends on: (none)
          Blocks: SL-3, SL-4
          Parallel-safe: yes
    """
    lanes: List[Lane] = []
    current: Optional[Lane] = None
    for line in body.splitlines():
        if not line.strip():
            continue
        m_header = _SL_HEADER_RE.match(line)
        if m_header:
            if current is not None:
                lanes.append(current)
            current = Lane(sl_id=m_header.group(1), name=m_header.group(2))
            continue
        if current is None:
            continue
        m_kv = _KEY_VALUE_RE.match(line)
        if not m_kv:
            continue
        key, value = m_kv.group(1), m_kv.group(2)
        if key == "Depends on":
            current.depends_on = _parse_sl_list(value)
        elif key == "Blocks":
            current.blocks = _parse_sl_list(value)
        elif key == "Parallel-safe":
            current.parallel_safe = value.split()[0] if value.strip() else ""
    if current is not None:
        lanes.append(current)
    return lanes


def _parse_sl_list(value: str) -> List[str]:
    value = value.strip()
    if not value or value.lower() == "(none)":
        return []
    return [tok.strip() for tok in re.split(r",\s*", value) if tok.strip()]


# Regex for per-lane ### SL-N sections inside ## Lanes
_LANE_SECTION_RE = re.compile(r"^###\s+(SL-\d+)\b.*$", re.MULTILINE)


def _split_lane_sections(lanes_body: str) -> Dict[str, str]:
    """Map SL-N -> section body (text between this ### heading and the next)."""
    matches = list(_LANE_SECTION_RE.finditer(lanes_body))
    out: Dict[str, str] = {}
    for idx, m in enumerate(matches):
        sl_id = m.group(1)
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(lanes_body)
        out[sl_id] = lanes_body[start:end]
    return out


_BULLET_VALUE_RE = re.compile(
    r"^\s*-\s*\*\*(Scope|Owned files|Interfaces provided|Interfaces consumed)\*\*\s*:\s*(.*?)\s*$",
    re.IGNORECASE,
)


def _parse_lane_section(body: str) -> dict:
    """Extract Scope, Owned files, Interfaces provided, Interfaces consumed,
    and task rows from a single ### SL-N section body."""
    out = {
        "owned_globs": [],
        "interfaces_provided": [],
        "interfaces_consumed": [],
        "task_rows": [],
    }
    # Collect bullet values (may span multiple lines if formatted oddly;
    # stick to single-line bullets per the template).
    for line in body.splitlines():
        m = _BULLET_VALUE_RE.match(line)
        if not m:
            continue
        key = m.group(1).lower()
        val = m.group(2)
        items = _split_inline_items(val)
        if key == "owned files":
            out["owned_globs"] = items
        elif key == "interfaces provided":
            out["interfaces_provided"] = items
        elif key == "interfaces consumed":
            out["interfaces_consumed"] = items
    # Parse task table rows. The plan template uses:
    #   | Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
    out["task_rows"] = _parse_task_table(body)
    return out


_CODE_TOKEN_RE = re.compile(r"`([^`]+)`")


def _split_inline_items(raw: str) -> List[str]:
    """Extract items from an inline list. Prefer backtick-quoted tokens; else
    fall back to comma-splitting. Normalizes '(none)' to [].

    Propagates an inline '(pre-existing)' annotation onto EVERY extracted
    token so downstream checks (e.g., _check_f_interfaces_trace) can see
    the annotation even when the user wrote it outside the backticks,
    e.g. ``- **Interfaces consumed**: `IPlugin` (pre-existing)``.
    """
    s = raw.strip()
    if not s or s.lower() in {"(none)", "none", "—"}:
        return []
    has_pre_existing = "(pre-existing)" in s.lower()
    tokens = _CODE_TOKEN_RE.findall(s)
    if tokens:
        items = [t.strip() for t in tokens if t.strip()]
    else:
        items = [tok.strip().strip("`") for tok in re.split(r",\s*", s) if tok.strip()]
    if has_pre_existing:
        items = [f"{t} (pre-existing)" for t in items]
    return items


def _parse_task_table(body: str) -> List[dict]:
    """Parse the markdown task table out of a lane body.

    Expected header (case-sensitive tokens):
      | Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
    """
    rows: List[dict] = []
    lines = body.splitlines()
    header_idx: Optional[int] = None
    for idx, line in enumerate(lines):
        if (
            line.startswith("|")
            and "Task ID" in line
            and "Type" in line
            and "Depends" in line
        ):
            header_idx = idx
            break
    if header_idx is None:
        return rows
    # Skip the separator row (---|---|).
    for line in lines[header_idx + 2:]:
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if len(cells) < 2:
            continue
        task_id = cells[0].strip("`")
        task_type = cells[1].strip("`").lower()
        rows.append({"task_id": task_id, "type": task_type})
    return rows


# ---------------------------------------------------------------------------
# Checks

Findings = List[str]  # human-readable error strings


def _check_a_required_headings(src: str) -> Findings:
    out: Findings = []
    if not _has_h1(src):
        out.append("(A) missing top-level `# <PHASE_ID>:` heading")
    required = [
        "Context",
        "Interface Freeze Gates",
        "Lane Index & Dependencies",
        "Lanes",
        "Execution Notes",
        "Acceptance Criteria",
        "Verification",
    ]
    found = _top_headings(src)
    for heading in required:
        if heading not in found:
            out.append(f"(A) missing required heading: `## {heading}`")
    return out


def _roadmap_stat(path: Path) -> Tuple[Optional[os.stat_result], Optional[OSError]]:
    """Stat ``path`` while distinguishing genuinely absent targets (ENOENT/ENOTDIR) from
    access failures (e.g. EACCES on an unreadable ancestor directory, where ``Path.exists()``
    raises on Python 3.12 and silently returns False on Python 3.14)."""
    try:
        return os.stat(path), None
    except (FileNotFoundError, NotADirectoryError):
        return None, None
    except OSError as exc:
        return None, exc


def _check_frontmatter(src: str, path: Path, repo_root: Optional[Path]) -> Findings:
    out: Findings = []
    metadata = _parse_frontmatter(src)
    required = ("phase_loop_plan_version", "phase", "roadmap", "roadmap_sha256")
    for key in required:
        if not metadata.get(key):
            out.append(f"(FM) missing required frontmatter field: `{key}`")
    if out:
        return out
    if metadata.get("phase_loop_plan_version") != "1":
        out.append("(FM) `phase_loop_plan_version` must be `1`")
    roadmap_value = metadata.get("roadmap", "")
    roadmap_path = Path(roadmap_value)
    if repo_root is not None:
        resolved_roadmap = roadmap_path if roadmap_path.is_absolute() else repo_root / roadmap_path
        roadmap_st, roadmap_stat_err = _roadmap_stat(resolved_roadmap)
        if roadmap_stat_err is not None:
            out.append(
                f"(FM) could not read roadmap `{roadmap_value}` to verify "
                f"`roadmap_sha256`: {type(roadmap_stat_err).__name__}: {roadmap_stat_err}"
            )
        elif roadmap_st is None:
            out.append(f"(FM) `roadmap` does not resolve from repo root: `{roadmap_value}`")
        else:
            try:
                expected_sha = _sha256_file(resolved_roadmap)
            except OSError as exc:
                out.append(
                    f"(FM) could not read roadmap `{roadmap_value}` to verify "
                    f"`roadmap_sha256`: {type(exc).__name__}: {exc}"
                )
            else:
                if metadata.get("roadmap_sha256") != expected_sha:
                    out.append("(FM) `roadmap_sha256` does not match the referenced roadmap")
            try:
                resolved_abs = resolved_roadmap.resolve()
                repo_abs = repo_root.resolve()
            except OSError:
                resolved_abs = None
                repo_abs = None
            if resolved_abs is not None and repo_abs is not None:
                try:
                    expected_rel = str(resolved_abs.relative_to(repo_abs))
                except ValueError:
                    expected_rel = str(resolved_abs)
                if roadmap_value != expected_rel:
                    out.append(f"(FM) `roadmap` must be repo-relative canonical path `{expected_rel}`")
    elif not roadmap_value:
        out.append("(FM) `roadmap` must name the roadmap path")
    if path.name:
        phase = metadata.get("phase", "").upper()
        if phase and "phase-plan-" in path.name.lower() and not path.name.upper().endswith(f"-{phase}.MD"):
            out.append(f"(FM) `phase` `{phase}` does not match plan filename `{path.name}`")
    return out


def _check_govlean_plan_pins(src: str, path: Path, repo_root: Optional[Path]) -> Findings:
    if repo_root is None:
        return []
    runtime_src = repo_root / "phase-loop-runtime" / "src"
    bundled_runtime_src = Path(__file__).resolve().parents[4] / "phase-loop-runtime" / "src"
    for candidate in (runtime_src, bundled_runtime_src):
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
    try:
        from phase_loop_runtime.plan_pin_lint import find_plan_pin_violations
    except ImportError:
        # Fail closed, as Check Q does: a missing lint must not read as a clean plan (agent-harness#552).
        return [
            "(GOVLEAN) contract_bug: plan-pin lint runtime is unavailable; "
            "run this validator with phase_loop_runtime installed"
        ]
    return [
        f"(GOVLEAN) {finding.category} at line {finding.line}: {finding.text.strip()}"
        for finding in find_plan_pin_violations(src, repo_root, path)
    ]


def _check_b_lane_index_parses(lanes: List[Lane]) -> Findings:
    out: Findings = []
    if not lanes:
        out.append("(B) `## Lane Index & Dependencies` has no parseable `SL-N — name` stanzas")
        return out
    for lane in lanes:
        if not lane.parallel_safe:
            out.append(f"(B) {lane.sl_id}: missing `Parallel-safe:` line")
        elif lane.parallel_safe not in {"yes", "no", "mixed"}:
            out.append(
                f"(B) {lane.sl_id}: `Parallel-safe: {lane.parallel_safe}` not in {{yes, no, mixed}}"
            )
    return out


def _check_c_dag_acyclic(lanes: List[Lane]) -> Findings:
    """Kahn's algorithm. Nodes with no incoming edges go first; remove them
    and their outgoing edges; repeat. If we can't drain the graph, there's
    a cycle."""
    out: Findings = []
    if not lanes:
        return out
    # Validate referenced IDs exist.
    known_ids = {lane.sl_id for lane in lanes}
    for lane in lanes:
        for dep in lane.depends_on:
            if dep not in known_ids:
                out.append(f"(C) {lane.sl_id}: depends on unknown lane `{dep}`")
    if out:
        return out
    in_deg: Dict[str, int] = {lane.sl_id: len(lane.depends_on) for lane in lanes}
    reverse_edges: Dict[str, List[str]] = {lane.sl_id: [] for lane in lanes}
    for lane in lanes:
        for dep in lane.depends_on:
            reverse_edges[dep].append(lane.sl_id)
    queue = [sl for sl, d in in_deg.items() if d == 0]
    visited = 0
    while queue:
        node = queue.pop(0)
        visited += 1
        for dependent in reverse_edges[node]:
            in_deg[dependent] -= 1
            if in_deg[dependent] == 0:
                queue.append(dependent)
    if visited != len(lanes):
        unresolved = [sl for sl, d in in_deg.items() if d > 0]
        out.append(f"(C) lane DAG has a cycle; unresolved after topological sort: {unresolved}")
    return out


def _git_ls_files(repo_root: Path) -> Optional[List[str]]:
    try:
        r = subprocess.run(
            ["git", "ls-files"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
    except Exception:
        return None
    return [line for line in r.stdout.splitlines() if line]


def _glob_to_regex(pattern: str) -> re.Pattern:
    """Minimal glob to regex: ** → any depth; * → any chars not /; everything else literal."""
    s = pattern.strip("`").strip()
    # Escape regex specials, then un-escape our own glob metacharacters.
    esc = re.escape(s)
    esc = esc.replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", ".")
    return re.compile("^" + esc + "$")


def _check_d_owned_files_disjoint(
    lane_sections: Dict[str, dict],
    repo_root: Optional[Path],
) -> Findings:
    out: Findings = []
    tracked: Optional[List[str]] = None
    if repo_root is not None:
        tracked = _git_ls_files(repo_root)

    # First: exact glob duplication check.
    glob_origin: Dict[str, str] = {}
    for sl_id, parsed in lane_sections.items():
        for glob in parsed["owned_globs"]:
            norm = glob.strip().strip("`")
            if not norm:
                continue
            if norm in glob_origin and glob_origin[norm] != sl_id:
                out.append(
                    f"(D) duplicate owned glob `{norm}` in {glob_origin[norm]} and {sl_id}"
                )
            else:
                glob_origin[norm] = sl_id

    if tracked is None:
        if repo_root is not None:
            # In a repository but `git ls-files` failed: fail closed rather than skip expansion (agent-harness#552).
            out.append("(D) contract_bug: `git ls-files` failed; owned-file overlap could not be checked")
        # No repo context — skip expansion, only the exact-duplicate check ran.
        return out

    # Expand each lane's globs to a concrete file set, then intersect.
    lane_file_sets: Dict[str, Set[str]] = {}
    for sl_id, parsed in lane_sections.items():
        matched: Set[str] = set()
        for glob in parsed["owned_globs"]:
            norm = glob.strip().strip("`")
            if not norm:
                continue
            rex = _glob_to_regex(norm)
            matched |= {p for p in tracked if rex.match(p)}
        lane_file_sets[sl_id] = matched

    sl_ids = sorted(lane_file_sets.keys())
    for i in range(len(sl_ids)):
        for j in range(i + 1, len(sl_ids)):
            a, b = sl_ids[i], sl_ids[j]
            inter = lane_file_sets[a] & lane_file_sets[b]
            if inter:
                sample = sorted(inter)[:5]
                out.append(
                    f"(D) file-ownership overlap between {a} and {b}: {len(inter)} files "
                    f"(first few: {sample})"
                )
    return out


def _check_owned_files_are_concrete(lane_sections_raw: Dict[str, str]) -> Findings:
    out: Findings = []
    for sl_id, body in lane_sections_raw.items():
        for line in body.splitlines():
            m = _BULLET_VALUE_RE.match(line)
            if not m or m.group(1).lower() != "owned files":
                continue
            raw = m.group(2).strip()
            if raw.lower() in {"(none)", "none", "—"}:
                continue
            for item in [part.strip() for part in raw.split(",") if part.strip()]:
                if not re.fullmatch(r"`[^`]+`", item):
                    out.append(
                        f"(D) {sl_id}: `Owned files` must be comma-separated backticked concrete paths/globs; "
                        f"found prose or unquoted entry `{item}`"
                    )
    return out


def _check_e_test_before_impl(lane_sections: Dict[str, dict]) -> Findings:
    out: Findings = []
    for sl_id, parsed in lane_sections.items():
        seen_test = False
        for row in parsed["task_rows"]:
            tt = row["type"]
            if tt == "test":
                seen_test = True
            elif tt == "impl" and not seen_test:
                out.append(
                    f"(E) {sl_id} task {row['task_id']}: `impl` appears before any `test` in the same lane"
                )
    return out


def _check_f_interfaces_trace(
    lane_sections: Dict[str, dict],
    lane_sections_raw: Optional[Dict[str, str]] = None,
) -> Findings:
    out: Findings = []
    provided: Set[str] = set()
    for parsed in lane_sections.values():
        for sym in parsed["interfaces_provided"]:
            provided.add(_normalize_interface(sym))
    for sl_id, parsed in lane_sections.items():
        # Fall back to raw body scan when the token's annotation was
        # separated from it during parsing (e.g. ``backtick`` (pre-existing)).
        raw_body = (lane_sections_raw or {}).get(sl_id, "")
        for sym in parsed["interfaces_consumed"]:
            norm = _normalize_interface(sym)
            if not norm:
                continue
            if "pre-existing" in sym.lower():
                continue
            # Raw-body fallback: the token itself appears with a (pre-existing)
            # annotation somewhere in the lane body (maybe on a different line).
            if raw_body:
                pattern = rf"`?{re.escape(norm)}`?\s*\(pre-existing\)"
                if re.search(pattern, raw_body, re.IGNORECASE):
                    continue
            if norm not in provided:
                out.append(
                    f"(F) WARN: {sl_id} consumes `{sym}` but no upstream lane provides it "
                    f"(mark '(pre-existing)' if it exists outside P-this-phase)"
                )
    return out


def _check_o_producer_dependency(plan_path: Path) -> Findings:
    """(O) A lane consuming an interface PROVIDED by another in-plan lane must depend on
    that lane directly. Rather than REIMPLEMENT the parse + interface identity (which
    reintroduces the very validator-vs-runtime divergence this closes — different lane
    parsers and a normalized vs exact-string interface identity), DELEGATE to the runtime
    lane IR (`phase_loop_runtime.plan_ir`) — the single source of truth the scheduler
    fails closed on with `missing_producer_dependency`. Parity is then true by
    construction. If the runtime is not importable at plan time, skip: the execute-time
    lane IR still enforces the contract (no regression, and no divergent pre-warn).
    agent-harness#182."""
    try:
        from phase_loop_runtime.plan_ir import parse_phase_plan_ir
    except Exception:
        return []
    try:
        ir = parse_phase_plan_ir(Path(plan_path))
    except Exception:
        # Parse/format errors are other checks' domain (A/B/C); (O) only speaks to the
        # producer-dependency edge and stays silent when the plan cannot be parsed.
        return []
    out: Findings = []
    for diag in getattr(ir, "diagnostics", ()):  # LaneIRDiagnostic
        if getattr(diag, "kind", "") == "missing_producer_dependency":
            out.append(
                f"(O) {diag.message} — add the producer to the consumer's `Depends on` "
                f"(the lane IR fails closed with missing_producer_dependency at execute time)"
            )
    return out


def _check_g_grep_paired_with_tests(src: str) -> Findings:
    """Every acceptance criterion that uses `rg`/`grep` as its sole assertion
    must cite a test file in the same bullet. A bare grep is defeatable by
    renaming a symbol to pass the regex — pair it with a behavioral test."""
    out: Findings = []
    body = _extract_section(src, "Acceptance Criteria")
    if not body:
        return out
    # Iterate top-level bullets. A bullet is a line starting with "- [ ]" or "- [x]".
    # Multi-line bullets continue until the next top-level bullet or blank line.
    lines = body.splitlines()
    current: List[str] = []
    bullets: List[str] = []
    for line in lines:
        if line.lstrip().startswith("- ["):
            if current:
                bullets.append("\n".join(current))
            current = [line]
        elif current:
            if not line.strip():
                bullets.append("\n".join(current))
                current = []
            else:
                current.append(line)
    if current:
        bullets.append("\n".join(current))
    for bullet in bullets:
        low = bullet.lower()
        has_grep = (
            re.search(r"\brg\s+-?\w*\b", bullet) is not None
            or re.search(r"\bgrep\s+-?\w*\b", bullet) is not None
        )
        if not has_grep:
            continue
        # Cite a test file if anything in the bullet looks like a test path:
        # `tests/` or `test_` or a `.py` with a test-ish stem.
        cites_test = (
            "tests/" in low
            or re.search(r"\btest_\w+\.py\b", low) is not None
            or re.search(r"\.py\b", low) is not None
            and ("test" in low or "pytest" in low)
        )
        if not cites_test:
            first_line = bullet.strip().splitlines()[0][:90]
            out.append(
                f"(G) WARN: acceptance criterion uses grep/rg without citing a paired test "
                f"file — rename-defeat risk: {first_line!r}"
            )
    return out


def _check_h_eager_reexport(src: str) -> Findings:
    """If Execution Notes says SL-0 adds re-exports to a __init__.py, require
    the doc to also specify the __getattr__ lazy pattern. Eager top-level
    re-exports break package load when a later lane drops or renames the
    exported symbol."""
    out: Findings = []
    body = _extract_section(src, "Execution Notes")
    if not body:
        return out
    low = body.lower()
    mentions_reexport = ("re-export" in low) or ("reexport" in low)
    mentions_init_py = "__init__.py" in low
    if mentions_reexport and mentions_init_py and "__getattr__" not in low:
        out.append(
            "(H) WARN: Execution Notes mentions re-exports in __init__.py but does not "
            "specify the `__getattr__` lazy pattern — eager top-level imports break "
            "package load when a later lane drops or renames the exported symbol"
        )
    return out


_SPEC_DELTA_DECISIONS = {
    "no_spec_delta",
    "roadmap_amendment",
    "canonical_spec_update",
    "governed_pipeline_refresh",
    "mirror_cutover_required",
    "dotfiles_skill_source_update",
    "human_source_judgment_required",
}


def _check_i_spec_closeout_plan(src: str) -> Findings:
    out: Findings = []
    body = _extract_section(src, "Spec Closeout Plan")
    if not body.strip():
        return ["(I) missing required `## Spec Closeout Plan` section"]
    for token in ("spec_delta_closeout.v1", "target surfaces", "evidence paths", "metadata_only"):
        if token not in body:
            out.append(f"(I) Spec Closeout Plan missing `{token}`")
    decision_match = re.search(r"(?im)^\s*-\s*decision\s*:\s*`?([a-z_]+)`?\s*$", body)
    if not decision_match:
        out.append("(I) Spec Closeout Plan missing `decision: <literal>`")
    elif decision_match.group(1) not in _SPEC_DELTA_DECISIONS:
        allowed = ", ".join(sorted(_SPEC_DELTA_DECISIONS))
        out.append(
            f"(I) invalid Spec Closeout Plan decision `{decision_match.group(1)}`; allowed: {allowed}"
        )
    return out


def _normalize_interface(sym: str) -> str:
    """Strip backticks, parens, and leading/trailing whitespace. Drop annotations like '(pre-existing)'."""
    s = sym.strip().strip("`").strip()
    # Drop any trailing parenthesized annotation.
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s)
    return s.strip()


# ---------------------------------------------------------------------------
# Main

def _fail(msg: str) -> None:
    print(f"validate_plan_doc: {msg}", file=sys.stderr)


def _check_j_docs_lane(src: str) -> Findings:
    """rigor-v1 P2: warn when no terminal docs-sweep lane is present.

    plan-phase requires a no-opt-out docs lane so a public-surface change cannot
    silently skip its doc footprint. Autonomy-first: this is a WARN (recorded,
    non-blocking); promote to an error once adopted across the fleet.
    """
    if "## Lanes" not in src and "### SL-" not in src:
        return []
    for m in re.finditer(r"^###\s+SL-\d+\s*[—-]\s*(.+?)\s*$", src, re.MULTILINE):
        # Word-bounded so "Docker"/"Docusaurus" don't masquerade as a docs lane.
        if re.search(r"\bdocs?\b|\bdocumentation\b", m.group(1), re.IGNORECASE):
            return []
    if re.search(r"SL-docs|docs[-\s]sweep", src, re.IGNORECASE):
        return []
    return [
        "(J) WARN: no terminal docs-sweep lane found (a `### SL-N — …docs…` lane). "
        "plan-phase requires a no-opt-out docs lane; add a terminal "
        "`SL-N — Documentation sweep` lane or promote this check to an error once adopted."
    ]


def _acceptance_bullets(src: str) -> List[str]:
    body = _extract_section(src, "Acceptance Criteria")
    if not body:
        return []
    bullets: List[str] = []
    current: List[str] = []
    for line in body.splitlines():
        if line.lstrip().startswith("- ["):
            if current:
                bullets.append("\n".join(current))
            current = [line]
        elif current:
            if not line.strip():
                bullets.append("\n".join(current))
                current = []
            else:
                current.append(line)
    if current:
        bullets.append("\n".join(current))
    return bullets


def _check_k_acceptance_testable(src: str) -> Findings:
    """rigor-v1 P5: warn on acceptance criteria that name no proving command.

    A testable bullet cites something checkable — a command/path/symbol in
    backticks, a path, an HTTP verb+status, or a comparison/return assertion.
    A prose bullet ("users can log in") is not mechanically checkable.
    Autonomy-first WARN; promotion to error is opt-in.
    """
    out: Findings = []
    # Case-sensitive on purpose: uppercase HTTP verbs are real assertions, but
    # lowercase "get"/"post"/"put" are ordinary English. No bare "/\w" (it matched
    # "and/or", "TCP/IP") and no bare "returns" (matched "user returns home").
    testable = re.compile(
        r"`[^`]+`"                                        # backticked command/path/symbol
        r"|\b(GET|POST|PUT|PATCH|DELETE)\b.*?\b\d{3}\b"   # HTTP verb (uppercase) + status code
        r"|==|!=|>=|<=|->"                                # comparison / return arrow
        r"|\bexit code\b|\bstatus code\b"
        r"|\btests?/|\btest_\w|\bpytest\b"                # cites a test
    )
    for bullet in _acceptance_bullets(src):
        if not testable.search(bullet):
            first = bullet.strip().splitlines()[0][:90]
            out.append(
                f"(K) WARN: acceptance criterion is not mechanically testable — "
                f"name the proving command/path/assertion: {first!r}"
            )
    return out


def _check_l_ui_visual_verification(src: str) -> Findings:
    """rigor-v1 P6: warn when a plan touches UI/visual files but the Verification
    section names no browser/screenshot step. Autonomy-first WARN."""
    if not re.search(r"\.(tsx|jsx|vue|svelte|css|scss)\b|/components/", src, re.IGNORECASE):
        return []
    verif = _extract_section(src, "Verification") or ""
    if re.search(r"playwright|screenshot|browser|in-chrome|visual", verif, re.IGNORECASE):
        return []
    return [
        "(L) WARN: plan touches UI/visual surfaces but `## Verification` names no "
        "browser/screenshot/Playwright step — add a visual check (and a visually "
        "observable acceptance criterion) for UI changes."
    ]


# --- (S) execution-plan word budget -------------------------------------------------------
# agent-harness#1302: the execution plan is capped; the frozen artifacts it references are
# not. The budget scales with lane count because a flat cap penalises a healthy 7-lane
# phase as hard as a bloated 3-lane one. Repo config lives in the committed repo-root
# `.phase-loop-planning.toml` (the runtime git-excludes `.phase-loop/`, so a config there
# could never be reviewed):
#
#   [plan_budget]
#   base_words = 2000
#   per_lane_words = 500
#   mode = "warn"            # warn | error | off
#
#   [plan_budget.phases.EXAMPLE]   # per-phase exception
#   base_words = 8000
#
# Precedence: --word-budget flag > phase entry > repo default > built-in default. The
# budget value is never read from the plan. The plan's frontmatter `phase:` selects which
# committed per-phase entry applies, so an exception is only as strong as review of that
# line. Entries are keyed by alias alone, so one entry covers every roadmap that reuses the
# alias; an entry whose alias no roadmap declares is reported as a WARN.

PLAN_BUDGET_BASE_WORDS = 2000
PLAN_BUDGET_PER_LANE_WORDS = 500
PLAN_BUDGET_MODES = ("warn", "error", "off")
PLANNING_CONFIG = Path(".phase-loop-planning.toml")


@dataclass(frozen=True)
class PlanBudget:
    base_words: int = PLAN_BUDGET_BASE_WORDS
    per_lane_words: int = PLAN_BUDGET_PER_LANE_WORDS
    mode: str = "warn"
    source: str = "default"

    def limit(self, lane_count: int) -> int:
        return self.base_words + self.per_lane_words * max(lane_count, 0)


def _load_toml(path: Path) -> dict:
    try:
        import tomllib as toml  # Python 3.11+
    except ModuleNotFoundError:  # pragma: no cover - 3.10 floor
        try:
            import tomli as toml  # type: ignore[no-redef]
        except ModuleNotFoundError:
            raise RuntimeError("no TOML parser (Python 3.10 needs `tomli`)") from None
    with path.open("rb") as fh:
        return toml.load(fh)


def _apply_budget_table(
    budget: PlanBudget, table: object, where: str, allow_phases: bool = False
) -> PlanBudget:
    if not isinstance(table, dict):
        raise ValueError(f"{where} must be a table")
    fields = {"base_words": budget.base_words, "per_lane_words": budget.per_lane_words,
              "mode": budget.mode}
    for key, value in table.items():
        if key == "phases" and allow_phases:  # only [plan_budget] holds phase entries
            continue
        if key not in fields:
            raise ValueError(f"{where}.{key} is not a known setting")
        if key == "mode":
            if value not in PLAN_BUDGET_MODES:
                raise ValueError(f"{where}.mode must be one of {', '.join(PLAN_BUDGET_MODES)}")
        elif isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{where}.{key} must be a non-negative integer")
        fields[key] = value
    return PlanBudget(source=where, **fields)


def _resolve_plan_budget(
    repo_root: Optional[Path], phase: str, override_words: Optional[int]
) -> "tuple[PlanBudget, Findings]":
    budget = PlanBudget()
    findings: Findings = []
    config = repo_root / PLANNING_CONFIG if repo_root is not None else None
    if config is not None and config.is_file():
        try:
            data = _load_toml(config)
            for key in data:  # the file holds planning settings only
                if key != "plan_budget":
                    raise ValueError(f"{key} is not a known setting")
            table = data.get("plan_budget", {})
            budget = _apply_budget_table(budget, table, "plan_budget", allow_phases=True)
            phases = table.get("phases", {})
            if not isinstance(phases, dict):
                raise ValueError("plan_budget.phases must be a table")
            for alias, entry in phases.items():
                # Validate every entry, so a malformed one cannot hide behind a non-match.
                applied = _apply_budget_table(budget, entry, f"plan_budget.phases.{alias}")
                if alias.strip().upper() == phase.strip().upper() and phase:
                    budget = applied
        except Exception as exc:  # malformed config must be visible, never silently ignored
            findings.append(f"(S) invalid {PLANNING_CONFIG}: {exc}")
            return PlanBudget(), findings
    if override_words is not None:
        # An explicit flag asks for the check, so it re-enables a repo-level `off`.
        mode = "warn" if budget.mode == "off" else budget.mode
        budget = PlanBudget(override_words, 0, mode, "--word-budget")
    return budget, findings


def _declared_phase_aliases(
    repo_root: Path, unreadable: Optional[List[str]] = None
) -> Optional[Set[str]]:
    """Upper-cased aliases declared by every readable roadmap in the repo, whatever its
    status. Walks ``repo_root / "specs"`` on the filesystem and matches relative paths with
    ``fnmatchcase(..., "specs/phase-plans-*.md")`` to mirror the runtime's
    ``specs/phase-plans-*.md`` git pathspec (`*` matches `/`, so nested roadmaps such as
    ``specs/phase-plans-archive/v1.md`` count). Uses the runtime's roadmap parser, as check
    (P) does. Returns None when phase_loop_runtime is not importable; records any roadmap
    directory that cannot be traversed or roadmap file that cannot be read as UTF-8 in
    ``unreadable`` when provided."""
    try:
        from phase_loop_runtime import roadmap_lint as _rl  # type: ignore
    except ImportError:
        return None
    specs_dir = repo_root / "specs"
    specs_st, specs_err = _roadmap_stat(specs_dir)
    if specs_err is not None:
        if unreadable is not None:
            unreadable.append(f"specs ({type(specs_err).__name__})")
        return set()
    if specs_st is None or not stat.S_ISDIR(specs_st.st_mode):
        return set()
    aliases: Set[str] = set()

    def _on_walk_error(exc: OSError) -> None:
        if unreadable is None:
            return
        raw_name = exc.filename
        if raw_name:
            try:
                rel_err = Path(raw_name).relative_to(repo_root).as_posix()
            except ValueError:
                rel_err = str(raw_name)
        else:
            rel_err = "specs"
        unreadable.append(f"{rel_err} ({type(exc).__name__})")

    for dirpath, dirnames, filenames in os.walk(specs_dir, onerror=_on_walk_error):
        cur = Path(dirpath)
        if cur == specs_dir:
            dirnames[:] = sorted(d for d in dirnames if d.startswith("phase-plans-"))
        else:
            dirnames.sort()
        for filename in sorted(filenames):
            if cur == specs_dir and not filename.startswith("phase-plans-"):
                continue
            roadmap = cur / filename
            rel = roadmap.relative_to(repo_root).as_posix()
            if not fnmatchcase(rel, "specs/phase-plans-*.md"):
                # In a listable-but-unsearchable dir (chmod 0400), os.walk cannot tell
                # whether an entry is a subdirectory and places it in filenames. Probe
                # lstat without following symlinks so unrelated symlinks (such as a
                # looping notes.txt) do not abort the scan while unsearchable dirs do.
                try:
                    os.lstat(roadmap)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    if unreadable is not None:
                        unreadable.append(f"{rel} ({type(exc).__name__})")
                continue
            try:
                entry_stat = os.stat(roadmap)
            except FileNotFoundError:
                continue
            except OSError as exc:
                if unreadable is not None:
                    unreadable.append(f"{rel} ({type(exc).__name__})")
                continue
            if not stat.S_ISREG(entry_stat.st_mode):
                continue
            try:
                text = roadmap.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                if unreadable is not None:
                    unreadable.append(f"{rel} ({type(exc).__name__})")
                continue
            aliases.update(p.alias.strip().upper() for p in _rl._extract_phases(text))
    return aliases


def _check_s_undeclared_phase_aliases(repo_root: Optional[Path]) -> Findings:
    """agent-harness#1381: a `[plan_budget.phases.<ALIAS>]` entry whose alias no roadmap
    declares applies to no plan, so a typo would be silently ignored. Always WARN, even
    under `mode = "error"`: a renamed phase would otherwise fail every plan in the repo,
    and a mistyped exception already fails its intended plan through the budget itself.
    Silent when the config is absent or unreadable (`_resolve_plan_budget` reports that)
    and when the repo has no roadmaps."""
    config = repo_root / PLANNING_CONFIG if repo_root is not None else None
    if config is None or not config.is_file():
        return []
    try:
        phases = _load_toml(config).get("plan_budget", {}).get("phases", {})
    except Exception:
        return []
    if not phases or not isinstance(phases, dict):
        return []
    aliases = list(phases)
    unreadable: List[str] = []
    declared = _declared_phase_aliases(repo_root, unreadable=unreadable)
    if declared is None:
        return [f"(S) INFO: {PLANNING_CONFIG} phase aliases not checked here — "
                "phase_loop_runtime is not importable."]
    if unreadable:
        return [
            f"(S) WARN: could not read roadmap path(s) ({', '.join(unreadable)}) — "
            f"skipped undeclared phase-alias check in {PLANNING_CONFIG}."
        ]
    if not declared:
        return []
    return [
        f"(S) WARN: [plan_budget.phases.{alias}] in {PLANNING_CONFIG} names a phase alias "
        "that no roadmap in this repository declares, so it applies to no plan. Check "
        "its spelling against the roadmap's phase headings."
        for alias in aliases
        if alias.strip().upper() not in declared
    ]


def _plan_body(src: str) -> str:
    """Plan text with any leading YAML frontmatter removed."""
    lines = src.splitlines()
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                return "\n".join(lines[i + 1:])
    return src


def _check_s_plan_word_budget(
    src: str, lane_count: int, budget: PlanBudget = PlanBudget()
) -> Findings:
    """Counts whitespace-separated words like `wc -w`. WARN by default; `mode = "error"`
    makes it fatal and `mode = "off"` disables it."""
    if budget.mode == "off":
        return []
    words = len(_plan_body(src).split())
    limit = budget.limit(lane_count)
    if words <= limit:
        return []
    level = "WARN: " if budget.mode == "warn" else ""
    return [
        f"(S) {level}execution plan is {words} words, over its {limit}-word budget "
        f"({budget.base_words} + {budget.per_lane_words} x {lane_count} lanes, "
        f"from {budget.source}). Move frozen detail (contracts, schemas, freeze-gate "
        "payloads) into a referenced artifact, which carries no cap, and point at it."
    ]


# --- severity ------------------------------------------------------------------------------
# A finding is non-fatal only when its prefix says so: `(X) WARN` or `(X) INFO`. The rest of
# the text is never read, because it interpolates plan and config text (aliases, keys, lane
# ids) that would otherwise demote an error to a warning.
_NONFATAL_FINDING = re.compile(r"\([A-Z]+\) (WARN|INFO)\b")


def _is_warning(finding: str) -> bool:
    return _NONFATAL_FINDING.match(finding) is not None


# --- (P) goal-ID coverage: acceptance references the roadmap's EC-<ALIAS>-<N> goals -----
# check (P) uses ONLY the AUTHORITATIVE Increment-1 runtime parse (goal_coverage +
# roadmap_lint), the exact functions the goal-coverage gate calls — so the validator and
# the gate can never disagree. It deliberately does NOT re-implement the roadmap/plan
# parser: a divergent local parse is worse than none for a WARN-level lint (it produces
# false dangling/unreferenced warnings). When phase_loop_runtime is not importable (a bare
# `python validate_plan_doc.py` outside the runtime), the check is INERT but VISIBLE — it
# emits an INFO line rather than silently passing, and the runtime gate still enforces
# coverage downstream.
_P_RUNTIME_UNAVAILABLE = object()
_P_DUPLICATE_ALIAS = object()
_P_UNREADABLE_ROADMAP = object()


def _authoritative_goal_coverage(resolved_roadmap: Path, path: Optional[Path], phase: str):
    """Return ``(declared, refs)`` from the AUTHORITATIVE runtime parse; or
    ``_P_RUNTIME_UNAVAILABLE`` when phase_loop_runtime is not importable; or
    ``_P_DUPLICATE_ALIAS`` when the roadmap has >1 phase with this alias (the gate itself
    fails closed on that — check_goal_coverage returns a duplicate_phase_alias setup
    error); or ``_P_UNREADABLE_ROADMAP`` when the roadmap cannot be read as UTF-8. Only
    ImportError routes to UNAVAILABLE (agent-harness#221: never conflate a missing
    dependency with a parse error — a genuine parse failure surfaces)."""
    try:
        import phase_loop_runtime  # noqa: F401 — package-presence probe ONLY
    except ImportError:
        return _P_RUNTIME_UNAVAILABLE
    # The package is present: symbol imports must FAIL LOUD on API drift (a renamed/moved
    # runtime function), never be masked as "unavailable" (agent-harness#221 — do not conflate a
    # missing dependency with a drifted API). An uncaught ImportError here surfaces the bug.
    from phase_loop_runtime import roadmap_lint as _rl  # type: ignore
    from phase_loop_runtime.goal_coverage import extract_plan_goal_refs  # type: ignore
    try:
        roadmap_text = resolved_roadmap.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return _P_UNREADABLE_ROADMAP
    want = phase.strip().upper()
    matches = [
        p for p in _rl._extract_phases(roadmap_text)
        if str(getattr(p, "alias", "")).upper() == want
    ]
    if len(matches) > 1:
        return _P_DUPLICATE_ALIAS
    declared: set = set()
    for p in matches:
        declared.update(p.declared_exit_criteria_ids or ())
    refs = set(extract_plan_goal_refs(Path(path))) if (path is not None and Path(path).exists()) else set()
    return declared, refs


def _check_p_goal_id_coverage(src: str, path: Optional[Path], repo_root: Optional[Path]) -> Findings:
    """rigor-v1: when the anchored roadmap phase declares `EC-<ALIAS>-<N>` goal IDs, every
    declared ID must be referenced by >=1 acceptance item and every referenced ID must
    exist in the phase (no dangling). A plan that references goal IDs against a phase that
    declares NONE is also flagged dangling — mirrors the runtime rule that every unknown
    EC-ref is a contract bug. A phase with no IDs AND a plan with no refs -> no finding
    (opt-in / legacy). Autonomy-first WARN; the runtime `goal-coverage` gate enforces the
    same set membership. Inert (but visible) when the roadmap can't be resolved or the
    runtime is not importable."""
    metadata = _parse_frontmatter(src)
    roadmap_value = metadata.get("roadmap", "")
    phase = metadata.get("phase", "")
    if not roadmap_value or not phase or repo_root is None:
        return []
    rp = Path(roadmap_value)
    resolved = rp if rp.is_absolute() else repo_root / rp
    roadmap_st, roadmap_stat_err = _roadmap_stat(resolved)
    if roadmap_st is None and roadmap_stat_err is None:
        return []
    result = _authoritative_goal_coverage(resolved, path, phase)
    if result is _P_RUNTIME_UNAVAILABLE:
        return [
            "(P) INFO: goal-coverage not checked here — phase_loop_runtime is not importable "
            "in this environment; the runtime goal-coverage gate still enforces coverage "
            "downstream (run inside the phase-loop runtime to check it at planning time)."
        ]
    if result is _P_DUPLICATE_ALIAS:
        return [
            f"(P) WARN: the roadmap declares more than one phase with alias `{phase}` — goal "
            "coverage is un-auditable until each phase has a unique alias (roadmap_lint also "
            "flags this)."
        ]
    if result is _P_UNREADABLE_ROADMAP:
        return [
            f"(P) WARN: could not read roadmap `{roadmap_value}` as UTF-8 — goal coverage is "
            "un-auditable until the roadmap file is readable UTF-8."
        ]
    declared, refs = result
    out: Findings = []
    if not declared:
        if refs:
            out.append(
                "(P) WARN: acceptance references goal IDs but the roadmap phase declares "
                f"none (dangling — legacy phase, or wrong roadmap/phase?): {', '.join(sorted(refs))}"
            )
        return out
    unref = sorted(declared - refs)
    if unref:
        out.append(
            "(P) WARN: roadmap phase declares goal IDs not referenced by any acceptance "
            f"item — every goal must be proven by the plan: {', '.join(unref)}"
        )
    dangling = sorted(refs - declared)
    if dangling:
        out.append(
            "(P) WARN: acceptance references goal IDs absent from the roadmap phase "
            f"(dangling — renumbered, deleted, or wrong alias?): {', '.join(dangling)}"
        )
    return out


# Release/package signal (issue agent-harness#18). Either the explicit release-dispatch
# mutation in frontmatter, OR a lane owning a release artifact (manifest /
# version file / changelog / release workflow).
_RELEASE_ARTIFACT_RE = re.compile(
    r"package\.json|Cargo\.toml|pyproject\.toml|setup\.cfg|"
    r"(?:^|/)VERSION$|version\.txt|__version__\.py|CHANGELOG|"
    r"\.github/workflows/(?:release|publish)",
    re.IGNORECASE,
)
# Public-doc surfaces a release/package phase's docs lane must own (or record a
# no-doc-change decision for).
_RELEASE_DOC_SURFACE_RE = re.compile(r"README\.md|CHANGELOG|RELEASE", re.IGNORECASE)


def _is_explicit_release_plan(src: str) -> bool:
    """True only when the plan frontmatter *explicitly* declares a release.

    This is the authoritative marker and the ONLY signal that escalates the
    docs-coverage gap to an ERROR. The artifact-glob heuristic deliberately does
    not satisfy it (an ordinary changelog/dep bump must not become an ERROR).
    """
    fm = _parse_frontmatter_block(src)
    if str(fm.get("phase_loop_mutation", "")).strip().lower() == "release_dispatch":
        return True
    return str(fm.get("phase_type", "")).strip().lower() in (
        "release",
        "package",
        "roadmap_completion",
        "roadmap-completion",
    )


def _is_release_plan(src: str, lane_sections_parsed: Dict[str, dict]) -> bool:
    """Release/package *shape* — explicit frontmatter OR a lane owning a release
    artifact. Governs whether the docs-coverage check fires at all; the
    explicit-vs-heuristic distinction (ERROR vs WARN) is made by callers via
    :func:`_is_explicit_release_plan`."""
    if _is_explicit_release_plan(src):
        return True
    for parsed in lane_sections_parsed.values():
        for glob in parsed.get("owned_globs", []):
            if _RELEASE_ARTIFACT_RE.search(glob):
                return True
    return False


def _parse_frontmatter_block(src: str) -> Dict[str, str]:
    if not src.startswith("---\n"):
        return {}
    end = src.find("\n---", 4)
    if end == -1:
        return {}
    data: Dict[str, str] = {}
    for line in src[4:end].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip().strip("'\"")
    return data


def _docs_lane_ids(lanes: List[Lane], lane_sections_parsed: Dict[str, dict]) -> List[str]:
    ids: List[str] = []
    for lane in lanes:
        if re.search(r"\bdocs?\b|\bdocumentation\b", lane.name, re.IGNORECASE):
            ids.append(lane.sl_id)
    return ids


def _check_m_release_docs_coverage(
    src: str,
    lanes: List[Lane],
    lane_sections_parsed: Dict[str, dict],
) -> Findings:
    """issue agent-harness#18: release/package phases must own public-doc surfaces and the
    docs reducer must depend on every producer lane.

    For phases that **explicitly** declare a release (frontmatter
    ``phase_loop_mutation: release_dispatch`` / a release ``phase_type``) this is
    an ERROR (the issue asks for a blocker). For a heuristic-only release shape
    (a lane owns a release artifact but the plan carries no explicit release
    frontmatter) — and for ordinary phases — the same coverage gap is recorded
    as a WARN to preserve autonomy-first: an ordinary changelog/dep bump must
    not be escalated to a blocking ERROR. Skips entirely when the phase is
    neither (no docs lane is a separate concern handled by check (J)).
    """
    release = _is_release_plan(src, lane_sections_parsed)
    explicit = _is_explicit_release_plan(src)
    docs_ids = _docs_lane_ids(lanes, lane_sections_parsed)
    if not docs_ids:
        # check (J) already covers a wholly-missing docs lane; for explicit
        # release phases restate it as an error here. A heuristic-only release
        # shape stays inert here (its gap is WARN-tier, handled below only when a
        # docs lane exists).
        if explicit:
            return [
                "(M) release/package phase has no docs lane that owns README/"
                "CHANGELOG/release-notes — add a terminal docs lane owning the "
                "public-doc surfaces or record a per-surface no-doc-change decision."
            ]
        return []

    tag = "" if explicit else "WARN: "
    out: Findings = []

    # 1) The docs lane(s) must own at least one public-doc surface, OR the plan
    #    records an explicit no-doc-change decision (`no_doc_delta` /
    #    `freshness-ok` / "no doc change").
    owns_doc_surface = False
    for sl_id in docs_ids:
        for glob in lane_sections_parsed.get(sl_id, {}).get("owned_globs", []):
            if _RELEASE_DOC_SURFACE_RE.search(glob):
                owns_doc_surface = True
                break
    records_no_doc_decision = bool(
        re.search(r"no_doc_delta|no doc change|no-doc-change|freshness-ok", src, re.IGNORECASE)
    )
    if not owns_doc_surface and not records_no_doc_decision:
        out.append(
            f"(M) {tag}docs lane(s) {', '.join(docs_ids)} do not own README/"
            "CHANGELOG/release-notes and the plan records no explicit "
            "no-doc-change decision; a release/package phase must own its public-"
            "doc surfaces or justify why each is already current."
        )

    # 2) The docs reducer must depend on every producer lane (the SKILL.md:523
    #    rule). Producers = every non-docs lane.
    producers = {lane.sl_id for lane in lanes if lane.sl_id not in docs_ids}
    by_id = {lane.sl_id: lane for lane in lanes}
    for sl_id in docs_ids:
        lane = by_id.get(sl_id)
        if lane is None:
            continue
        missing = sorted(producers - set(lane.depends_on), key=_sl_sort_key)
        if missing:
            out.append(
                f"(M) {tag}docs reducer {sl_id} does not depend on every producer "
                f"lane; missing `Depends on`: {', '.join(missing)} — a synthesized "
                "docs/release summary must list every producer lane it summarizes."
            )
    return out


def _sl_sort_key(sl_id: str) -> tuple:
    m = re.match(r"SL-(\d+)", sl_id)
    return (int(m.group(1)),) if m else (10**9, sl_id)


# issue agent-harness#18 F4 — post-dispatch evidence-reducer lane.
#
# A release-DISPATCH phase cuts a tag / runs an external release workflow whose
# commit SHA and workflow result are NOT KNOWABLE until *after* dispatch. Any
# evidence doc a pre-dispatch reducer writes therefore carries a placeholder
# (e.g. `recovery commit pending`). F1's docs-freshness scan BLOCKS a release
# closeout if those placeholders survive — that is the backstop. F4 makes the
# back-fill an explicit, *required* planning step: a release-dispatch plan must
# include a post-dispatch lane that re-opens the pre-dispatch evidence docs and
# back-fills the now-known SHA / workflow result, so the placeholder is resolved
# by design rather than tripping the closeout gate.
#
# Tokens that mark a lane as the post-dispatch reducer. Word/phrase signals the
# planner is told to emit (see plan-phase SKILL.md). Matched against the lane
# NAME and its section body.
_POST_DISPATCH_LANE_RE = re.compile(
    r"post[-\s]?dispatch|back[-\s]?fill|backfill|"
    r"reconcile.*(?:sha|commit|workflow|release)|"
    r"(?:sha|commit|workflow|tag).*back[-\s]?fill",
    re.IGNORECASE,
)


def _is_release_dispatch_plan(src: str) -> bool:
    """True only for an explicit ``phase_loop_mutation: release_dispatch`` plan.

    F4 is scoped to the *dispatch* case specifically (not every explicit
    release ``phase_type``): only a dispatch cuts a tag / runs a workflow whose
    SHA + result are unknowable pre-dispatch, which is what creates the
    placeholder a post-dispatch reducer must back-fill.
    """
    fm = _parse_frontmatter_block(src)
    return str(fm.get("phase_loop_mutation", "")).strip().lower() == "release_dispatch"


def _has_post_dispatch_reducer_lane(
    lanes: List[Lane],
    lane_sections_raw: Dict[str, str],
) -> bool:
    """True if some lane is shaped as a post-dispatch evidence-reducer lane.

    Detection is signal-based (mirrors how check (J)/(M) detect a docs lane):
    a lane whose name or body names the post-dispatch back-fill of the
    now-known SHA / workflow result.
    """
    for lane in lanes:
        if _POST_DISPATCH_LANE_RE.search(lane.name):
            return True
    for body in lane_sections_raw.values():
        if _POST_DISPATCH_LANE_RE.search(body):
            return True
    return False


def _check_n_post_dispatch_reducer(
    src: str,
    lanes: List[Lane],
    lane_sections_raw: Dict[str, str],
    lane_sections_parsed: Dict[str, dict],
) -> Findings:
    """issue agent-harness#18 F4: a release-dispatch phase must include a post-dispatch
    evidence-reducer lane.

    A release-dispatch phase writes evidence docs that reference a commit SHA /
    workflow result unknowable before the tag is cut; a pre-dispatch reducer
    necessarily leaves a placeholder. The plan must therefore carry a
    post-dispatch lane that re-opens those evidence docs and back-fills the
    now-known values (otherwise F1's placeholder scan blocks the closeout).

    ERROR for explicit ``release_dispatch`` phases missing the lane (mirrors the
    F2 explicit-release ERROR posture). WARN otherwise — for a non-dispatch
    release shape we record the advisory but never escalate, preserving
    autonomy-first. A non-release plan is inert (no finding)."""
    if _has_post_dispatch_reducer_lane(lanes, lane_sections_raw):
        return []
    if _is_release_dispatch_plan(src):
        return [
            "(N) release-dispatch phase has no post-dispatch evidence-reducer "
            "lane; a dispatch references a commit SHA / workflow result that is "
            "unknowable before the tag is cut, so the plan must include a "
            "terminal lane that re-opens the pre-dispatch evidence docs and "
            "back-fills the now-known SHA / workflow result (otherwise the "
            "docs-freshness placeholder scan blocks the closeout)."
        ]
    # A non-dispatch release *shape* gets a WARN; ordinary phases stay inert.
    if _is_release_plan(src, lane_sections_parsed):
        return [
            "(N) WARN: release-shaped plan has no post-dispatch evidence-reducer "
            "lane; if this phase dispatches an external release (tag/workflow), "
            "add a lane that back-fills the now-known SHA / workflow result into "
            "the pre-dispatch evidence docs."
        ]
    return []


# --- (R) owned-file companions (Pattern A, agent-harness#1304) ---------------------
# The closeout's phase-owned-dirty check fails closed when the executor dirties a path
# no lane owns. Commit 47c772b4 records what planners omitted: test files, snapshots,
# generated migrations, env examples, lockfiles. Each rule below fires only on repo
# evidence (a tracked companion), so a category irrelevant to the repo stays silent.
_R_CODE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_R_NOT_PRIMARY = {"__init__.py", "conftest.py"}
_R_LOCKFILES = {
    "package.json": ("pnpm-lock.yaml", "package-lock.json", "yarn.lock", "bun.lock", "bun.lockb"),
    "pyproject.toml": ("uv.lock", "poetry.lock", "pdm.lock"),
    "Cargo.toml": ("Cargo.lock",),
    "go.mod": ("go.sum",),
    "Gemfile": ("Gemfile.lock",),
    "composer.json": ("composer.lock",),
}
_R_ENV_EXAMPLE_RE = re.compile(r"(?:^|/)\.env(?:\.[\w-]+)*\.(?:example|sample|template)$")
_R_ENV_SIGNAL_RE = re.compile(
    r"process\.env\.|os\.environ|os\.getenv|import\.meta\.env|\benv(?:ironment)?[ -]var",
    re.IGNORECASE,
)
_R_TIMESTAMPED_MIGRATION_RE = re.compile(r"^(?P<dir>(?:.*/)?migrations)/\d{8,14}_(?P<rest>[^/]+)$")


def _r_is_glob(entry: str) -> bool:
    # Only `*` and `?` make an owned entry a glob for the closeout, so a path such as
    # `app/[id]/page.tsx` is concrete (`discovery._owned_pattern_matches`).
    return "*" in entry or "?" in entry


def _r_sibling_owned(path: str, pattern: str) -> bool:
    """The closeout's dirty-output expansion (`discovery._dirty_output_matches_owned_pattern`):
    an owned file also owns its `__tests__/<stem>.test|spec<ext>` and `__fixtures__/<stem>.*`
    siblings, and `vendor/<m>/src/...` owns `vendor/<m>/tests/test_*.py`."""
    owned, target = PurePosixPath(pattern), PurePosixPath(path)
    if not pattern.endswith("/") and not any(t in pattern for t in "*?[") \
            and owned.suffix and target.parent.parent == owned.parent:
        if target.parent.name == "__tests__":
            return target.name in {f"{owned.stem}.test{owned.suffix}", f"{owned.stem}.spec{owned.suffix}"}
        if target.parent.name == "__fixtures__":
            return target.name.startswith(f"{owned.stem}.")
    return (
        len(owned.parts) >= 3 and owned.parts[0] == "vendor" and owned.parts[2] == "src"
        and len(target.parts) == 4 and target.parts[0] == "vendor" and target.parts[1] == owned.parts[1]
        and target.parts[2] == "tests" and target.parts[3].startswith("test_") and target.suffix == ".py"
    )


def _r_owned(path: str, owned: List[str]) -> bool:
    """Mirror the closeout's ownership semantics (`PlanOwnership.matches_dirty_output`):
    exact paths, `dir/` owns its subtree, `*` crosses `/` under fnmatchcase, plus the
    test/fixture sibling expansion."""
    for pattern in owned:
        if path == pattern:
            return True
        if pattern.endswith("/") and path.startswith(pattern):
            return True
        if _r_is_glob(pattern) and fnmatchcase(path, pattern):
            return True
        if _r_sibling_owned(path, pattern):
            return True
    return False


def _r_is_test_path(path: str) -> bool:
    name = posixpath.basename(path)
    return (
        name.startswith("test_")
        or re.search(r"_test\.\w+$|\.(?:test|spec)\.\w+$", name) is not None
        or "/__tests__/" in f"/{path}"
    )


def _r_stem(path: str) -> str:
    name = posixpath.basename(path)
    return name.split(".", 1)[0]


def _r_test_names(stem: str) -> Set[str]:
    names = {f"test_{stem}.py", f"{stem}_test.py", f"{stem}_test.go"}
    for kind in ("test", "spec"):
        for ext in ("ts", "tsx", "js", "jsx", "mjs", "cjs"):
            names.add(f"{stem}.{kind}.{ext}")
    return names


def _r_closest(primary: str, candidates: List[str]) -> List[str]:
    """Candidates sharing the longest leading directory run with `primary`, so a
    common stem (`utils`) does not drag in every same-named test in a monorepo. When
    none shares a directory, only candidates in a top-level test dir count (the
    `src/pkg/m.py` -> `tests/test_m.py` layout), plus root-level ones for a root module."""
    parts = primary.split("/")[:-1]
    top_level = {"test", "tests", "__tests__"}
    if not parts:
        candidates = [c for c in candidates if "/" not in c or c.split("/", 1)[0] in top_level]
    if not candidates:
        return []

    def shared(path: str) -> int:
        n = 0
        for a, b in zip(parts, path.split("/")[:-1]):
            if a != b:
                break
            n += 1
        return n

    best = max(shared(c) for c in candidates)
    if parts and best == 0:
        return sorted(c for c in candidates if c.split("/", 1)[0] in top_level)
    return sorted(c for c in candidates if shared(c) == best)


def _check_r_owned_companions(
    lane_sections_parsed: Dict[str, dict],
    lane_sections_raw: Dict[str, str],
    tracked: List[str],
) -> Findings:
    owned = [
        g.strip().strip("`")
        for parsed in lane_sections_parsed.values()
        for g in parsed["owned_globs"]
        if g.strip().strip("`")
    ]
    tracked_set = set(tracked)
    tracked_by_name: Dict[str, List[str]] = {}
    for path in tracked:
        tracked_by_name.setdefault(posixpath.basename(path), []).append(path)
    snapshots = [
        p for p in tracked
        if "/__snapshots__/" in f"/{p}" and p.endswith((".snap", ".ambr"))
    ]
    env_examples = [p for p in tracked if _R_ENV_EXAMPLE_RE.search(p)]
    sql_tests = [p for p in tracked if p.endswith(".test.sql")]
    out: Findings = []
    warned: Set[str] = set()
    # Lanes writing NEW migrations per migrations dir. Per-lane globs there share a
    # literal prefix, which the lane IR refuses as overlapping_write_ownership.
    # A lane editing an already-tracked migration there would overlap that glob too.
    migration_writers: Dict[str, List[str]] = {}
    migration_editors: Dict[str, List[str]] = {}
    for sl_id, parsed in lane_sections_parsed.items():
        for g in parsed["owned_globs"]:
            entry = g.strip().strip("`")
            md = re.match(r"^((?:.*/)?migrations)/", entry)
            if not md or not (entry.endswith(".sql") or _r_is_glob(entry)):
                continue
            bucket = migration_editors if entry in tracked_set else migration_writers
            lanes = bucket.setdefault(md.group(1), [])
            if sl_id not in lanes:
                lanes.append(sl_id)
    for directory, writers in sorted(migration_writers.items()):
        lanes = writers + [e for e in migration_editors.get(directory, []) if e not in writers]
        migration_writers[directory] = lanes
        if len(lanes) > 1:
            # One new migration needs no broader ownership when every tracked
            # migration companion is already owned somewhere in the phase.
            companions = [p for p in tracked if p.startswith(f"{directory}/") and p.endswith(".sql")]
            if len(writers) == 1 and all(_r_owned(p, owned) for p in companions):
                migration_writers[directory] = writers
                continue
            out.append(
                f"(R) WARN: {', '.join(lanes)} each write migrations under `{directory}/`; the "
                "generator picks new timestamps and per-lane globs there overlap under the lane IR "
                f"— move migration work (new and edited) into one lane (or a preamble lane) that owns `{directory}/*_*.sql`"
            )

    def warn(sl_id: str, primary: str, companion: str, kind: str) -> None:
        if companion in warned:
            return
        warned.add(companion)
        subject = primary if primary.startswith("changes") else f"owns `{primary}`"
        out.append(
            f"(R) WARN: {sl_id} {subject} but no lane owns its {kind} `{companion}` "
            "— add it to `Owned files` (the closeout fails closed on unowned dirty paths)"
        )

    for sl_id, parsed in lane_sections_parsed.items():
        lane_owned = [g.strip().strip("`") for g in parsed["owned_globs"] if g.strip().strip("`")]
        concrete = [p for p in lane_owned if not _r_is_glob(p) and not p.endswith("/")]
        for primary in concrete:
            name = posixpath.basename(primary)
            stem = _r_stem(primary)
            # Tests: a tracked conventional test for this module must be owned.
            if name.endswith(_R_CODE_SUFFIXES) and name not in _R_NOT_PRIMARY and not _r_is_test_path(primary):
                tests = [p for t in _r_test_names(stem) for p in tracked_by_name.get(t, [])]
                closest = _r_closest(primary, tests)
                if closest and not any(_r_owned(t, owned) for t in closest):
                    warn(sl_id, primary, closest[0], "test file")
            # Snapshots: snapshot files named for this module or test.
            if name.endswith(_R_CODE_SUFFIXES):
                snaps = _r_closest(primary, [s for s in snapshots if _r_stem(s) == stem])
                for snap in snaps:
                    if not _r_owned(snap, owned):
                        warn(sl_id, primary, snap, "snapshot")
            # Lockfiles: nearest tracked lockfile at or above the manifest's directory.
            if name in _R_LOCKFILES:
                directory = posixpath.dirname(primary)
                while True:
                    locks = [posixpath.join(directory, lock) for lock in _R_LOCKFILES[name]]
                    present = [lock for lock in locks if lock in tracked_set]
                    if present:
                        for lock in present:
                            if not _r_owned(lock, owned):
                                warn(sl_id, primary, lock, "lockfile")
                        break
                    if not directory:
                        break
                    directory = posixpath.dirname(directory)
            # Migrations: the generator picks a NEW migration's timestamp, so a pinned
            # name will miss. Editing an already-tracked migration involves no generator.
            m = _R_TIMESTAMPED_MIGRATION_RE.match(primary)
            if m and primary not in tracked_set and len(migration_writers.get(m.group("dir"), ())) < 2 \
                    and not _r_owned(primary, [g for g in owned if _r_is_glob(g) or g.endswith("/")]):
                out.append(
                    f"(R) WARN: {sl_id} owns timestamped migration `{primary}`; the generator "
                    f"chooses the timestamp — own the glob `{m.group('dir')}/*_{m.group('rest')}` "
                    "instead (keep it disjoint from every other lane's globs)"
                )
        # Env examples: only when the lane changes env shape.
        env_signal = any(
            re.search(r"(?:^|/)\.env(?:\.[\w-]+)*$", p) and not _R_ENV_EXAMPLE_RE.search(p)
            for p in lane_owned
        ) or bool(_R_ENV_SIGNAL_RE.search(lane_sections_raw.get(sl_id, "")))
        if env_signal:
            for example in env_examples:
                if not _r_owned(example, owned):
                    warn(sl_id, "changes env shape", example, "env example")
        # Migration tests: a lane that writes SQL migrations owns a SQL test when the repo has them.
        writes_migrations = any(
            "migrations/" in p and (p.endswith(".sql") or _r_is_glob(p)) for p in lane_owned
        )
        if writes_migrations and sql_tests and not any(_r_owned(t, owned) for t in sql_tests) \
                and not any(p.endswith(".test.sql") for p in owned):
            out.append(
                f"(R) WARN: {sl_id} writes SQL migrations but no lane owns a `*.test.sql` "
                f"(repo has e.g. `{sorted(sql_tests)[0]}`) — own the matching migration test"
            )
    # New modules: (E) demands a test per impl, so the executor writes a test file even
    # when none is tracked yet. Warn once when the plan owns code but no test path at all.
    tracked_tests = [p for p in tracked if _r_is_test_path(p)]
    owns_a_test = any(
        _r_is_test_path(p) or re.search(r"(?:^|/)(?:tests?|__tests__)/", p) for p in owned
    ) or any(_r_owned(t, owned) for t in tracked_tests)
    if tracked_tests and not owns_a_test and not any(" its test file " in f for f in out):
        for sl_id, parsed in lane_sections_parsed.items():
            code = [
                p for p in (g.strip().strip("`") for g in parsed["owned_globs"])
                if p.endswith(_R_CODE_SUFFIXES) and not _r_is_glob(p)
                and posixpath.basename(p) not in _R_NOT_PRIMARY
            ]
            if code:
                stem = _r_stem(code[0])
                example = f"test_{stem}.py" if code[0].endswith(".py") else f"{stem}.test{posixpath.splitext(code[0])[1]}"
                out.append(
                    f"(R) WARN: {sl_id} owns code (`{code[0]}`) but no lane owns any test path — "
                    f"(E) requires a test per impl, so own the file it will create (e.g. `{example}`)"
                )
                break
    return out


_PROOFGATE_HARD_REASONS = {
    "missing_falsifier",
    "vacuous_falsifier",
    "missing_path_entered_control",
}


def _check_q_acceptance_falsifiers(
    src: str,
    cutoff_commit: Optional[str] = None,
    successor_commit: Optional[str] = None,
    server_attested_date: Optional[str] = None,
    grandfather_source: Optional[str] = None,
) -> Findings:
    try:
        from phase_loop_runtime import goal_coverage
    except ImportError:
        for parent in Path(__file__).resolve().parents:
            source_root = parent / "phase-loop-runtime" / "src"
            if source_root.is_dir():
                sys.path.insert(0, str(source_root))
                break
        try:
            from phase_loop_runtime import goal_coverage
        except ImportError:
            return [
                "(Q) contract_bug: acceptance falsifier runtime is unavailable; "
                "run this validator with phase_loop_runtime installed"
            ]

    if not hasattr(goal_coverage, "extract_acceptance_contracts") or not hasattr(goal_coverage, "check_acceptance_falsifiers"):
        return [
            "(Q) contract_bug: acceptance falsifier runtime API is unavailable; "
            "install the phase_loop_runtime version required by this validator"
        ]

    contracts = goal_coverage.extract_acceptance_contracts(src)
    res = goal_coverage.check_acceptance_falsifiers(
        contracts,
        cutoff_commit_oid=cutoff_commit,
        successor_commit_oid=successor_commit,
        server_attested_date=server_attested_date,
    )

    if res.get("valid"):
        if res.get("disposition") == "grandfathered":
            date_str = server_attested_date or ""
            return [f"(Q) WARN: acceptance criteria are grandfathered ({date_str})"]
        return []

    reason = res.get("reason", "missing_falsifier")
    if reason not in _PROOFGATE_HARD_REASONS:
        reason = "missing_falsifier"
    req_version = res.get("required_verification_schema_version")
    extra = " (requires verification_evidence.v3)" if req_version == 3 else ""
    item_id = contracts[0].get("id", "item") if contracts else "item"
    return [f"(Q) {item_id}: {reason}{extra}"]


def main(argv: List[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="validate_plan_doc.py")
    parser.add_argument("plan_path", type=Path, help="Path to phase plan doc")
    parser.add_argument("--grammar-cutoff-commit", default=None, help="Cutoff commit OID")
    parser.add_argument("--grammar-successor-commit", default=None, help="Successor commit OID")
    parser.add_argument("--server-attested-pre-grammar-date", default=None, help="Server attested date")
    parser.add_argument("--grandfather-source-path", default=None, help="Grandfather source path")
    parser.add_argument("--word-budget", type=int, default=None,
                        help="Flat word budget for check (S); overrides .phase-loop-planning.toml")

    args = parser.parse_args(argv[1:])
    path = args.plan_path
    if not path.exists():
        _fail(f"plan doc not found: {path}")
        return 2

    src = _read(path)

    # Work out if we're inside a git repo for the disjointness expansion.
    repo_root: Optional[Path] = None
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=path.parent,
            capture_output=True,
            text=True,
            check=True,
        )
        repo_root = Path(r.stdout.strip())
    except Exception:
        repo_root = None

    findings: Findings = []
    findings.extend(_check_frontmatter(src, path, repo_root))
    findings.extend(_check_govlean_plan_pins(src, path, repo_root))
    findings.extend(_check_a_required_headings(src))
    findings.extend(_check_p_goal_id_coverage(src, path, repo_root))
    findings.extend(
        _check_q_acceptance_falsifiers(
            src,
            args.grammar_cutoff_commit,
            args.grammar_successor_commit,
            args.server_attested_pre_grammar_date,
            args.grandfather_source_path,
        )
    )

    lane_index_body = _extract_section(src, "Lane Index & Dependencies")
    lanes = _parse_lane_index(lane_index_body)
    findings.extend(_check_b_lane_index_parses(lanes))
    findings.extend(_check_c_dag_acyclic(lanes))

    lanes_body = _extract_section(src, "Lanes")
    lane_sections_raw = _split_lane_sections(lanes_body)
    lane_sections_parsed = {
        sl_id: _parse_lane_section(body) for sl_id, body in lane_sections_raw.items()
    }

    # Every lane listed in the Lane Index should also have a ### section.
    missing_sections = [
        lane.sl_id for lane in lanes if lane.sl_id not in lane_sections_parsed
    ]
    for sl_id in missing_sections:
        findings.append(f"(B) {sl_id}: no matching `### {sl_id}` section under `## Lanes`")

    findings.extend(_check_owned_files_are_concrete(lane_sections_raw))
    findings.extend(_check_d_owned_files_disjoint(lane_sections_parsed, repo_root))
    findings.extend(_check_e_test_before_impl(lane_sections_parsed))
    findings.extend(_check_f_interfaces_trace(lane_sections_parsed, lane_sections_raw))
    findings.extend(_check_o_producer_dependency(path))
    findings.extend(_check_g_grep_paired_with_tests(src))
    findings.extend(_check_h_eager_reexport(src))
    findings.extend(_check_i_spec_closeout_plan(src))
    findings.extend(_check_j_docs_lane(src))
    findings.extend(_check_k_acceptance_testable(src))
    findings.extend(_check_l_ui_visual_verification(src))
    budget, budget_findings = _resolve_plan_budget(
        repo_root, _parse_frontmatter(src).get("phase", ""), args.word_budget
    )
    findings.extend(budget_findings)
    if not budget_findings:
        findings.extend(_check_s_undeclared_phase_aliases(repo_root))
    findings.extend(_check_s_plan_word_budget(src, len(lanes), budget))
    findings.extend(_check_m_release_docs_coverage(src, lanes, lane_sections_parsed))
    findings.extend(_check_n_post_dispatch_reducer(src, lanes, lane_sections_raw, lane_sections_parsed))
    if repo_root is not None:
        findings.extend(
            _check_r_owned_companions(
                lane_sections_parsed, lane_sections_raw, _git_ls_files(repo_root) or []
            )
        )

    # Partition findings into errors vs warnings, by prefix only (see `_is_warning`).
    errors = [f for f in findings if not _is_warning(f)]
    warnings = [f for f in findings if _is_warning(f)]

    if warnings:
        for w in warnings:
            print(w, file=sys.stderr)
    if errors:
        for e in errors:
            print(e, file=sys.stderr)
        print(
            f"validate_plan_doc: {len(errors)} error(s), {len(warnings)} warning(s)",
            file=sys.stderr,
        )
        return 1

    print(
        f"validate_plan_doc: OK — {len(lanes)} lanes, {len(warnings)} warning(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
