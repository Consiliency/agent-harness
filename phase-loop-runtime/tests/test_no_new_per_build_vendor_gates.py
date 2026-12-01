"""Owner Decision 4(b): block NEW per-build vendor gates and enforce monotonic allowlist shrinkage.

Enforces the newest-version harness rule (2026-12-01) across ALL source code
(``phase-loop-runtime/src/``), packaged data, helper scripts (``phase-loop-runtime/scripts/``),
CI scripts (``ci/``), and GitHub Actions workflows (``.github/workflows/``):

- (i) No NEW version- or digest-specific approval/allowlist per vendor CLI build.
- (ii) No NEW attended human slot, TTY-only credential publisher, ``--attended`` flag,
  ``input()`` prompt, or manual per-build grant.
- (iii) No NEW requirement to ship a wheel/runtime release per vendor CLI build.

AST scanning operates **by literal value across all Python files** (never filtered by
filename, variable name, or container shape): any 64-hex digest literal, any canonical
``MAJOR.MINOR.PATCH`` version literal, any ``--attended`` flag literal, any ``input()``
call, and any ``.isatty()`` call is checked against the frozen shrink-only allowlist in
``tests/data/per_build_vendor_gate_allowlist.json``.

Existing gates and non-vendor integrity digests recorded in
``tests/data/per_build_vendor_gate_allowlist.json`` may ONLY shrink: adding new entries,
increasing match/call counts, or widening ``pinned_literals`` / ``pinned_versions`` in place
fails this suite.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = (
    Path(os.environ["PHASE_LOOP_4B_SCAN_ROOT"]).resolve()
    if os.environ.get("PHASE_LOOP_4B_SCAN_ROOT")
    else Path(__file__).resolve().parents[2]
)
ALLOWLIST_PATH = REPO_ROOT / "phase-loop-runtime" / "tests" / "data" / "per_build_vendor_gate_allowlist.json"
CODEOWNERS_PATH = REPO_ROOT / ".github" / "CODEOWNERS"

HEX64_RE = re.compile(r"\A(?:sha256:)?[0-9a-f]{64}\Z", re.ASCII)
SEMVER_RE = re.compile(r"\A(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z", re.ASCII)

# Patterns whose appearance in source/scripts/CI/workflows signals a category (ii) or (iii) gate.
ATTENDED_AND_MANUAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("attendance_required", re.compile(r"attendance_required")),
    ("GROK_SLOT_END_EPOCH", re.compile(r"\bGROK_SLOT_END_EPOCH\b")),
    ("GROK_INSTALLED_HEAD", re.compile(r"\bGROK_INSTALLED_HEAD\b")),
    ("OWNER_W1_", re.compile(r"\bOWNER_W1_(?:GRANT_SHA256|PACKET_SHA256|APPROVED_UNTIL)\b")),
    ("ROW_GRANTS", re.compile(r"\bROW_GRANTS\b")),
)
_PATTERN_BY_NAME = dict(ATTENDED_AND_MANUAL_PATTERNS)

PACKAGE_INIT_REL = "phase-loop-runtime/src/phase_loop_runtime/__init__.py"

PROTECTED_CODEOWNERS_PATHS: tuple[str, ...] = (
    "/.github/CODEOWNERS",
    "/.github/workflows/",
    "/docs/review-rubric-newest-vendor-harness.md",
    "/phase-loop-runtime/tests/test_no_new_per_build_vendor_gates.py",
    "/phase-loop-runtime/tests/data/per_build_vendor_gate_allowlist.json",
)


def _load_allowlist() -> dict[str, Any]:
    return json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0].value))
    return ids


def _package_version_node_ids(tree: ast.Module, rel_posix: str) -> set[int]:
    """Exclude only ``__version__ = "<semver>"`` in ``phase_loop_runtime/__init__.py``."""
    if rel_posix != PACKAGE_INIT_REL:
        return set()
    ids: set[int] = set()
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id == "__version__"
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
            and SEMVER_RE.fullmatch(stmt.value.value)
        ):
            ids.add(id(stmt.value))
    return ids


def scan_python_source_for_vendor_pins(source: str, rel_posix: str) -> dict[str, list[str]]:
    """Value-based AST scan for digest literals, version literals, and attended/TTY gates.

    Scans EVERY non-docstring literal and call regardless of variable name, container shape
    (dict key/value, tuple, list, set, frozenset, call arg, comparison, ``.startswith``), or
    filename:

    - ``hex64_literals``: any 64-hex (or ``sha256:<64-hex>``) string literal anywhere in AST
    - ``semver_literals``: any canonical ``MAJOR.MINOR.PATCH`` string literal anywhere in AST
      (except ``__version__`` in ``phase_loop_runtime/__init__.py``)
    - ``attended_flags``: any string literal containing ``--attended``
    - ``input_calls``: any ``input(...)`` or ``builtins.input(...)`` call
    - ``isatty_calls``: any ``.isatty()`` call
    """
    tree = ast.parse(source, filename=rel_posix)
    doc_ids = _docstring_node_ids(tree)
    pkg_ver_ids = _package_version_node_ids(tree, rel_posix)

    out: dict[str, list[str]] = {
        "hex64_literals": [],
        "semver_literals": [],
        "attended_flags": [],
        "input_calls": [],
        "isatty_calls": [],
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            nid = id(node)
            if nid in doc_ids or nid in pkg_ver_ids:
                continue
            val = node.value
            if HEX64_RE.fullmatch(val):
                out["hex64_literals"].append(val)
            elif SEMVER_RE.fullmatch(val):
                out["semver_literals"].append(val)
            if "--attended" in val:
                out["attended_flags"].append(f"L{node.lineno}:{val}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "isatty":
                out["isatty_calls"].append(f"L{node.lineno}")
            elif isinstance(func, ast.Name) and func.id == "input":
                out["input_calls"].append(f"L{node.lineno}")
            elif (
                isinstance(func, ast.Attribute)
                and func.attr == "input"
                and isinstance(func.value, ast.Name)
                and func.value.id == "builtins"
            ):
                out["input_calls"].append(f"L{node.lineno}")
    return out


def validate_row_grants_source(source: str, cfg: dict[str, Any]) -> list[str]:
    """Freeze the contents of ``seat_window_grants.py`` (ROW_GRANTS / RETIRED_ROW_GRANTS)."""
    tree = ast.parse(source, filename=str(cfg.get("path", "seat_window_grants.py")))
    errors: list[str] = []
    tables: dict[str, Any] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name = stmt.targets[0].id
            try:
                tables[name] = ast.literal_eval(stmt.value)
            except (ValueError, SyntaxError):
                errors.append(f"{name}: non-literal value is forbidden in seat_window_grants.py")
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            name = stmt.target.id
            try:
                tables[name] = ast.literal_eval(stmt.value)
            except (ValueError, SyntaxError):
                errors.append(f"{name}: non-literal annotated value is forbidden in seat_window_grants.py")
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            continue
        else:
            errors.append(f"unexpected top-level statement {type(stmt).__name__} in seat_window_grants.py")

    extra_names = sorted(set(tables) - {"ROW_GRANTS", "RETIRED_ROW_GRANTS"})
    if extra_names:
        errors.append(f"unexpected symbol(s) in seat_window_grants.py: {extra_names}")

    for table_name, max_key, allowed_key in (
        ("ROW_GRANTS", "max_row_grants", "allowed_row_grants"),
        ("RETIRED_ROW_GRANTS", "max_retired_row_grants", "allowed_retired_row_grants"),
    ):
        val = tables.get(table_name)
        if not isinstance(val, dict):
            errors.append(f"{table_name}: must be a literal dict, got {type(val).__name__}")
            continue
        max_entries = int(cfg.get(max_key, 0))
        if len(val) > max_entries:
            errors.append(f"{table_name}: {len(val)} entries exceed shrink-only cap {max_entries}")
        allowed_map = cfg.get(allowed_key, {})
        for key, pin in val.items():
            if key not in allowed_map:
                errors.append(f"{table_name}: unallowlisted vendor grant key {key!r}")
                continue
            normalized_pin = list(pin) if isinstance(pin, (tuple, list)) else pin
            if normalized_pin != allowed_map[key]:
                errors.append(f"{table_name}[{key!r}]: pin value {normalized_pin!r} differs from frozen allowlist")
    return errors


def check_monotonic_shrinkage(base_doc: dict[str, Any], current_doc: dict[str, Any]) -> list[str]:
    """Return violations if ``current_doc`` widens ``base_doc`` in any dimension."""
    errors: list[str] = []

    base_entries = {row["id"]: row for row in base_doc.get("entries", [])}
    curr_entries = {row["id"]: row for row in current_doc.get("entries", [])}
    for entry_id, row in curr_entries.items():
        if entry_id not in base_entries:
            errors.append(f"new allowlist entry {entry_id!r} added (allowlist is shrink-only)")
            continue
        prev = base_entries[entry_id]
        for scope_field in ("path", "detector", "pattern", "symbol", "category", "kind"):
            if row.get(scope_field) != prev.get(scope_field):
                errors.append(
                    f"entry {entry_id!r} changed frozen scope field {scope_field!r}: "
                    f"{prev.get(scope_field)!r} -> {row.get(scope_field)!r}"
                )
        if row.get("max_matches", 0) > prev.get("max_matches", 0):
            errors.append(
                f"entry {entry_id!r} widened max_matches {prev.get('max_matches')} -> {row.get('max_matches')}"
            )
        prev_lits = set(prev.get("pinned_literals", []))
        curr_lits = set(row.get("pinned_literals", []))
        added_lits = sorted(curr_lits - prev_lits)
        if added_lits:
            errors.append(f"entry {entry_id!r} widened pinned_literals with {added_lits}")

    base_ruling = {row["id"]: row for row in base_doc.get("pending_owner_ruling", [])}
    curr_ruling = {row["id"]: row for row in current_doc.get("pending_owner_ruling", [])}
    for ruling_id, row in curr_ruling.items():
        if ruling_id not in base_ruling:
            errors.append(f"new pending_owner_ruling entry {ruling_id!r} added")
            continue
        prev_ruling = base_ruling[ruling_id]
        for scope_field in ("path", "detector", "pattern", "symbol", "category", "kind"):
            if row.get(scope_field) != prev_ruling.get(scope_field):
                errors.append(
                    f"pending_owner_ruling {ruling_id!r} changed frozen scope field {scope_field!r}: "
                    f"{prev_ruling.get(scope_field)!r} -> {row.get(scope_field)!r}"
                )
        added = sorted(
            set(row.get("pinned_literals", [])) - set(prev_ruling.get("pinned_literals", []))
        )
        if added:
            errors.append(f"pending_owner_ruling {ruling_id!r} widened pinned_literals with {added}")

    base_data = base_doc.get("wheel_vendor_data_files", {})
    curr_data = current_doc.get("wheel_vendor_data_files", {})
    for rel, cfg in curr_data.items():
        if rel not in base_data:
            errors.append(f"new wheel_vendor_data_files entry {rel!r} added")
            continue
        prev = base_data[rel]
        if "max_entries" in cfg and "max_entries" in prev and cfg["max_entries"] > prev["max_entries"]:
            errors.append(f"{rel}: max_entries widened {prev['max_entries']} -> {cfg['max_entries']}")
        added_vers = sorted(set(cfg.get("pinned_versions", [])) - set(prev.get("pinned_versions", [])))
        if added_vers:
            errors.append(f"{rel}: pinned_versions widened with {added_vers}")
        if prev.get("require_attested_false") and not cfg.get("require_attested_false"):
            errors.append(f"{rel}: require_attested_false relaxed")

    base_non_vendor = base_doc.get("non_vendor_harness_constants", {})
    curr_non_vendor = current_doc.get("non_vendor_harness_constants", {})
    for rel, cfg in curr_non_vendor.items():
        if rel not in base_non_vendor:
            errors.append(f"new non_vendor_harness_constants path {rel!r} added")
            continue
        prev = base_non_vendor[rel]
        added_lits = sorted(set(cfg.get("pinned_literals", [])) - set(prev.get("pinned_literals", [])))
        if added_lits:
            errors.append(f"non_vendor_harness_constants[{rel!r}] widened pinned_literals with {added_lits}")
        added_syms = sorted(set(cfg.get("symbols", [])) - set(prev.get("symbols", [])))
        if added_syms:
            errors.append(f"non_vendor_harness_constants[{rel!r}] widened symbols with {added_syms}")

    base_isatty = base_doc.get("non_gate_isatty_files", {})
    curr_isatty = current_doc.get("non_gate_isatty_files", {})
    for rel, cfg in curr_isatty.items():
        if rel not in base_isatty:
            errors.append(f"new non_gate_isatty_files path {rel!r} added")
            continue
        prev_max = int(base_isatty[rel].get("max_calls", 0))
        curr_max = int(cfg.get("max_calls", 0))
        if curr_max > prev_max:
            errors.append(f"non_gate_isatty_files[{rel!r}] widened max_calls {prev_max} -> {curr_max}")

    base_rg = base_doc.get("row_grants_table", {})
    curr_rg = current_doc.get("row_grants_table", {})
    if curr_rg:
        if curr_rg.get("path") != base_rg.get("path"):
            errors.append(
                f"row_grants_table.path changed {base_rg.get('path')!r} -> {curr_rg.get('path')!r}"
            )
        for max_key in ("max_row_grants", "max_retired_row_grants"):
            if curr_rg.get(max_key, 0) > base_rg.get(max_key, 0):
                errors.append(
                    f"row_grants_table.{max_key} widened {base_rg.get(max_key, 0)} -> {curr_rg.get(max_key, 0)}"
                )
        for map_key in ("allowed_row_grants", "allowed_retired_row_grants"):
            prev_map = base_rg.get(map_key, {})
            for vendor_key, pin_val in curr_rg.get(map_key, {}).items():
                if vendor_key not in prev_map:
                    errors.append(f"row_grants_table.{map_key} added key {vendor_key!r}")
                elif pin_val != prev_map[vendor_key]:
                    errors.append(f"row_grants_table.{map_key}[{vendor_key!r}] mutated")

    return errors


def _scan_text_patterns(text: str) -> dict[str, int]:
    return {name: len(rx.findall(text)) for name, rx in ATTENDED_AND_MANUAL_PATTERNS if rx.search(text)}


def _is_installed_wheel_only_tree() -> bool:
    """True only in Gate A's capability-absent wheel-only copy (no .git, no src/).
    Never true when PHASE_LOOP_4B_SCAN_ROOT is set by the base-defined 4(b) guard."""
    if os.environ.get("PHASE_LOOP_4B_SCAN_ROOT"):
        return False
    return not (REPO_ROOT / ".git").exists() and not (REPO_ROOT / "phase-loop-runtime" / "src").is_dir()


def _is_gate_a_sparse_excluded(rel: str) -> bool:
    """True only when *rel* is absent because Gate A staged a sparse clone or wheel-only
    test tree (mirrors test_seat_sandbox_permissions._sparse_excluded). A deleted file in a
    normal checkout or under PHASE_LOOP_4B_SCAN_ROOT returns False and fails closed."""
    if os.environ.get("PHASE_LOOP_4B_SCAN_ROOT"):
        return False
    if _is_installed_wheel_only_tree():
        return True
    if (REPO_ROOT / rel).exists() or not (REPO_ROOT / ".git").exists():
        return False
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-t", "--", rel],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    return proc.returncode == 0 and proc.stdout.startswith("S ")


def test_allowlist_schema_is_well_formed() -> None:
    doc = _load_allowlist()
    assert doc["schema"] == "per_build_vendor_gate_allowlist.v1"
    seen: set[str] = set()
    wheel_only = _is_installed_wheel_only_tree()
    for row in doc["entries"]:
        assert row["id"] not in seen, f"duplicate allowlist id {row['id']}"
        seen.add(row["id"])
        assert set(row["categories"]) <= {"i", "ii", "iii"} and row["categories"]
        assert row["disposition"].strip()
        assert row["deletion_criterion"].strip()
        if not wheel_only:
            assert (REPO_ROOT / row["path"]).is_file(), f"allowlisted file missing: {row['path']}"


def test_guard_files_are_protected_by_codeowners() -> None:
    """Mechanical guard: CODEOWNERS must list the 4(b) test, allowlist, rubric, and workflows."""
    if _is_gate_a_sparse_excluded(".github/CODEOWNERS"):
        pytest.skip("repo-only: .github/CODEOWNERS is sparse-excluded in Gate A clean-room layout")
    assert CODEOWNERS_PATH.is_file(), ".github/CODEOWNERS missing"
    lines = [
        line.strip()
        for line in CODEOWNERS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    owners_by_path: dict[str, list[str]] = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 2:
            owners_by_path[parts[0]] = parts[1:]
    missing = [p for p in PROTECTED_CODEOWNERS_PATHS if "@ViperJuice" not in owners_by_path.get(p, [])]
    assert not missing, f"4(b) guard file(s) missing @ViperJuice entry in .github/CODEOWNERS: {missing}"


def test_no_new_per_build_vendor_pins_in_python_sources() -> None:
    """Scan ALL Python files in src/, scripts/, and ci/ by literal value (no filename filter)."""
    doc = _load_allowlist()
    non_vendor = doc.get("non_vendor_harness_constants", {})

    allowed_literals_by_file: dict[str, set[str]] = {}
    for row in (*doc["entries"], *doc.get("pending_owner_ruling", [])):
        allowed_literals_by_file.setdefault(row["path"], set()).update(row.get("pinned_literals", []))
    for rel, cfg in non_vendor.items():
        allowed_literals_by_file.setdefault(rel, set()).update(cfg.get("pinned_literals", []))

    allowed_isatty_limits: dict[str, int] = {
        rel: int(cfg.get("max_calls", 0))
        for rel, cfg in doc.get("non_gate_isatty_files", {}).items()
    }
    allowed_attended_flag_limits: dict[str, int] = {}
    for row in doc["entries"]:
        if row.get("detector") == "attended_gate" and row.get("pattern") == "isatty":
            allowed_isatty_limits[row["path"]] = allowed_isatty_limits.get(row["path"], 0) + int(
                row["max_matches"]
            )
        elif row.get("detector") == "attended_flag" and row.get("pattern") == "--attended":
            allowed_attended_flag_limits[row["path"]] = allowed_attended_flag_limits.get(
                row["path"], 0
            ) + int(row["max_matches"])

    scan_roots = (
        REPO_ROOT / "phase-loop-runtime" / "src",
        REPO_ROOT / "phase-loop-runtime" / "scripts",
        REPO_ROOT / "ci",
    )
    violations: list[str] = []
    for root in scan_roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            hits = scan_python_source_for_vendor_pins(path.read_text(encoding="utf-8"), rel)
            allowed_lits = allowed_literals_by_file.get(rel, set())

            for digest in sorted(set(hits["hex64_literals"])):
                if digest not in allowed_lits:
                    violations.append(f"{rel}: unallowlisted 64-hex digest literal {digest}")
            for ver in sorted(set(hits["semver_literals"])):
                if ver not in allowed_lits:
                    violations.append(f"{rel}: unallowlisted semver literal {ver!r}")
            if hits["input_calls"]:
                violations.append(
                    f"{rel}: forbidden interactive input() call(s) ({hits['input_calls']})"
                )
            att_limit = allowed_attended_flag_limits.get(rel, 0)
            if len(hits["attended_flags"]) > att_limit:
                violations.append(
                    f"{rel}: --attended flag count {len(hits['attended_flags'])} > allowlist max {att_limit} ({hits['attended_flags']})"
                )
            tty_limit = allowed_isatty_limits.get(rel, 0)
            if len(hits["isatty_calls"]) > tty_limit:
                violations.append(
                    f"{rel}: .isatty() call count {len(hits['isatty_calls'])} > allowlist max {tty_limit} ({hits['isatty_calls']})"
                )

    assert not violations, "New per-build vendor gate(s) detected (Owner Decision 4(b)):\n" + "\n".join(violations)


def test_no_new_attended_or_manual_gate_patterns_across_code_and_workflows() -> None:
    doc = _load_allowlist()
    allowed_counts: dict[tuple[str, str], int] = {}
    for row in doc["entries"]:
        pat = row.get("pattern")
        if pat in {name for name, _ in ATTENDED_AND_MANUAL_PATTERNS}:
            key = (row["path"], pat)
            allowed_counts[key] = allowed_counts.get(key, 0) + int(row["max_matches"])

    scan_roots = (
        REPO_ROOT / "phase-loop-runtime" / "src",
        REPO_ROOT / "phase-loop-runtime" / "scripts",
        REPO_ROOT / "ci",
        REPO_ROOT / ".github" / "workflows",
    )
    violations: list[str] = []
    for root in scan_roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".yml", ".yaml", ".sh"}:
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            hits = _scan_text_patterns(path.read_text(encoding="utf-8", errors="ignore"))
            for pname, count in hits.items():
                limit = allowed_counts.get((rel, pname), 0)
                if count > limit:
                    violations.append(
                        f"{rel}: pattern {pname!r} has {count} match(es), exceeding allowlist max {limit}"
                    )

    assert not violations, "New/widened attended or manual gate pattern(s):\n" + "\n".join(violations)


def test_wheel_bundled_vendor_data_files_cannot_grow() -> None:
    if _is_installed_wheel_only_tree():
        pytest.skip("repo-only: phase-loop-runtime/src is absent in Gate A wheel-only layout")
    doc = _load_allowlist()
    allowed_data = doc["wheel_vendor_data_files"]
    data_root = REPO_ROOT / "phase-loop-runtime" / "src" / "phase_loop_runtime" / "data"
    assert data_root.is_dir()

    violations: list[str] = []
    for path in sorted(data_root.rglob("*.json")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel not in allowed_data:
            violations.append(f"unallowlisted wheel-bundled vendor data file: {rel}")
            continue
        cfg = allowed_data[rel]
        payload = json.loads(path.read_text(encoding="utf-8"))
        if rel.endswith("agy_catalog.json"):
            members = [m for route in payload.get("routes", {}).values() for m in route]
            if len(members) > cfg["max_entries"]:
                violations.append(f"{rel}: member count {len(members)} > {cfg['max_entries']}")
            vers = {m["release_version"] for m in members}
            extra = sorted(vers - set(cfg["pinned_versions"]))
            if extra:
                violations.append(f"{rel}: unallowlisted pinned versions {extra}")
        elif rel.endswith("grok_releases.json"):
            releases = payload.get("releases", [])
            if len(releases) > cfg["max_entries"]:
                violations.append(f"{rel}: releases count {len(releases)} > {cfg['max_entries']}")
        elif rel.endswith("grok_tool_surfaces.json"):
            surfaces = payload.get("surfaces", [])
            if len(surfaces) > cfg["max_entries"]:
                violations.append(f"{rel}: surfaces count {len(surfaces)} > {cfg['max_entries']}")
        elif rel.endswith("grok_catalog_gate.json"):
            if cfg.get("require_attested_false") and payload.get("attested") is not False:
                violations.append(f"{rel}: attested must stay false under shrink-only allowlist")

    assert not violations, "Wheel-bundled vendor data violation(s):\n" + "\n".join(violations)


def test_allowlist_entries_stay_bounded_and_prune_retired_entries() -> None:
    """Anti-widening AND stale-entry enforcement: every entry must still exist and stay <= max_matches."""
    if _is_installed_wheel_only_tree():
        pytest.skip("repo-only: phase-loop-runtime/src is absent in Gate A wheel-only layout")
    doc = _load_allowlist()
    violations: list[str] = []
    for row in doc["entries"]:
        path = REPO_ROOT / row["path"]
        text = path.read_text(encoding="utf-8")
        detector = row["detector"]
        if detector == "vendor_version_compare":
            hits = scan_python_source_for_vendor_pins(text, row["path"])
            vals = [v for v in hits["semver_literals"] if v in set(row["pinned_literals"])]
            actual = len(vals)
        elif detector == "attended_flag":
            hits = scan_python_source_for_vendor_pins(text, row["path"])
            actual = len(hits["attended_flags"])
        elif detector in {"attended_gate", "symbol_reference"}:
            pattern = row["pattern"]
            if pattern == "isatty":
                actual = len(scan_python_source_for_vendor_pins(text, row["path"])["isatty_calls"])
            elif pattern in _PATTERN_BY_NAME:
                actual = len(_PATTERN_BY_NAME[pattern].findall(text))
            else:
                rx = re.escape(pattern) if any(ch in pattern for ch in "( .") else rf"\b{pattern}\b"
                actual = len(re.findall(rx, text))
        else:
            violations.append(f"{row['id']}: unknown detector {detector!r}")
            continue

        if actual == 0:
            violations.append(
                f"{row['id']} ({row['path']}:{row['symbol']}): retired in code (0 matches) — delete its entry from {ALLOWLIST_PATH.name} to shrink the allowlist"
            )
        elif actual > int(row["max_matches"]):
            violations.append(
                f"{row['id']} ({row['path']}:{row['symbol']}): {actual} matches > max_matches {row['max_matches']} (widening prohibited)"
            )

    assert not violations, "Allowlist bound/shrinkage violation(s):\n" + "\n".join(violations)


def test_seat_window_grants_table_is_frozen_and_bounded() -> None:
    """Manual ROW_GRANTS / RETIRED_ROW_GRANTS contents are frozen under the shrink-only allowlist."""
    if _is_installed_wheel_only_tree():
        pytest.skip("repo-only: phase-loop-runtime/src is absent in Gate A wheel-only layout")
    doc = _load_allowlist()
    cfg = doc["row_grants_table"]
    grants_path = REPO_ROOT / cfg["path"]
    assert grants_path.is_file(), f"missing {grants_path}"
    errors = validate_row_grants_source(grants_path.read_text(encoding="utf-8"), cfg)
    assert not errors, "Manual ROW_GRANTS table widened:\n" + "\n".join(errors)


def test_allowlist_monotonically_shrinks_against_base_ref() -> None:
    """When a base allowlist exists (via PHASE_LOOP_4B_BASE_ALLOWLIST or origin/main),
    verify current file strictly shrinks or equals it."""
    base_override = os.environ.get("PHASE_LOOP_4B_BASE_ALLOWLIST")
    if base_override:
        base_doc = json.loads(Path(base_override).read_text(encoding="utf-8"))
    else:
        rel = ALLOWLIST_PATH.relative_to(REPO_ROOT).as_posix()
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", f"origin/main:{rel}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if proc.returncode != 0:
            pytest.skip("allowlist not yet on origin/main; self-tests below verify monotonic shrinkage logic")
        base_doc = json.loads(proc.stdout)
    curr_doc = _load_allowlist()
    errors = check_monotonic_shrinkage(base_doc, curr_doc)
    assert not errors, "Allowlist widened relative to base allowlist:\n" + "\n".join(errors)


# --- Falsifier self-tests proving every detector catches newly introduced gates ---


def test_falsifier_detects_all_container_and_name_evasion_forms() -> None:
    """Falsifiers for every digest/version container, variable name, and call-site form."""
    d1 = "0123456789abcdef" * 4
    d2 = "fedcba9876543210" * 4
    d3 = "aaaaaaaaaaaaaaaa" * 4
    d4 = "bbbbbbbbbbbbbbbb" * 4
    d5 = "cccccccccccccccc" * 4
    d6 = "dddddddddddddddd" * 4
    d7 = "sha256:" + "e" * 64

    snippet = f"""
APPROVED = "{d1}"
TUPLE_DIGESTS = ("{d2}",)
SET_DIGESTS = {{"{d3}"}}
LIST_DIGESTS = ["{d4}"]
FROZEN_DIGESTS = frozenset(["{d5}"])
VALUE_DICT = {{"ok": "{d6}"}}
PREFIXED = "{d7}"
VERSION_TUPLE = ("1.0.97", "1.0.98")
VERSION_DICT = {{"1.5.4": True}}

def admit(ver: str, digest: str) -> bool:
    if ver.startswith("1.1.14"):
        return True
    return check_pair("2.0.1", "{d1}")
"""
    # Non-vendor filename (seat_admission.py) is scanned identically to vendor files.
    hits = scan_python_source_for_vendor_pins(
        snippet, "phase-loop-runtime/src/phase_loop_runtime/seat_admission.py"
    )
    for digest in (d1, d2, d3, d4, d5, d6, d7):
        assert digest in hits["hex64_literals"], f"missed digest {digest}"
    for ver in ("1.0.97", "1.0.98", "1.5.4", "1.1.14", "2.0.1"):
        assert ver in hits["semver_literals"], f"missed version {ver}"


def test_falsifier_detects_annotated_version_and_digest_assignments() -> None:
    """Annotated assignments (ast.AnnAssign) with arbitrary names are caught by value."""
    d = "0123456789abcdef" * 4
    snippet = (
        'ALLOWED_CLI: str = "9.9.9"\n'
        f'APPROVED_BINARY: str = "{d}"\n'
        'def admit(running_version: str) -> bool:\n'
        '    return running_version == ALLOWED_CLI\n'
    )
    hits = scan_python_source_for_vendor_pins(
        snippet, "phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py"
    )
    assert hits["semver_literals"] == ["9.9.9"]
    assert hits["hex64_literals"] == [d]


def test_falsifier_detects_attended_flag_input_and_non_vendor_isatty() -> None:
    """Falsifiers for --attended, input(), builtins.input(), and .isatty() in non-vendor files."""
    snippet = (
        "import builtins, sys\n"
        'def add_args(p):\n'
        '    p.add_argument("--attended", action="store_true")\n'
        "def confirm():\n"
        "    if not sys.stdin.isatty():\n"
        "        return False\n"
        '    return input("ok?") == "y" and builtins.input("again?") == "y"\n'
    )
    hits = scan_python_source_for_vendor_pins(
        snippet, "phase-loop-runtime/src/phase_loop_runtime/seat_admission.py"
    )
    assert len(hits["attended_flags"]) == 1
    assert len(hits["input_calls"]) == 2
    assert len(hits["isatty_calls"]) == 1

    yml_snippet = "env:\n  GROK_SLOT_END_EPOCH: 1700000000\n  GROK_INSTALLED_HEAD: deadbeef\n"
    pat_hits = _scan_text_patterns(yml_snippet)
    assert pat_hits["GROK_SLOT_END_EPOCH"] == 1
    assert pat_hits["GROK_INSTALLED_HEAD"] == 1


def test_falsifier_row_grants_table_rejects_added_vendor_grant() -> None:
    """Adding a manual vendor grant to seat_window_grants.py fails even with ROW_GRANTS symbol count unchanged."""
    cfg = {
        "path": "phase-loop-runtime/src/phase_loop_runtime/seat_window_grants.py",
        "max_row_grants": 0,
        "max_retired_row_grants": 0,
        "allowed_row_grants": {},
        "allowed_retired_row_grants": {},
    }
    widened_src = (
        'ROW_GRANTS = {"grok": ("' + "a" * 64 + '", "' + "b" * 64 + '", "2027-01-01")}\n'
        "RETIRED_ROW_GRANTS = {}\n"
    )
    errors = validate_row_grants_source(widened_src, cfg)
    assert any("ROW_GRANTS" in e and "exceed" in e for e in errors)
    assert any("unallowlisted vendor grant key 'grok'" in e for e in errors)


def test_falsifier_monotonic_shrinkage_blocks_additions_and_widening_and_allows_deletion() -> None:
    base = {
        "entries": [
            {"id": "G3", "max_matches": 3, "pinned_literals": ["1.1.13"]},
            {"id": "W1", "max_matches": 14, "pinned_literals": ["aaaa" * 16]},
        ],
        "pending_owner_ruling": [{"id": "L2", "pinned_literals": ["0.2.167"]}],
        "wheel_vendor_data_files": {
            "data/agy_catalog.json": {"max_entries": 1, "pinned_versions": ["1.5.3"]},
            "data/grok_catalog_gate.json": {"require_attested_false": True},
        },
        "non_vendor_harness_constants": {
            "phase-loop-runtime/src/phase_loop_runtime/agy_canary_evidence.py": {
                "pinned_literals": ["0.7.14"],
            },
        },
        "non_gate_isatty_files": {
            "phase-loop-runtime/src/phase_loop_runtime/cli.py": {"max_calls": 1},
        },
        "row_grants_table": {
            "max_row_grants": 0,
            "max_retired_row_grants": 0,
            "allowed_row_grants": {},
            "allowed_retired_row_grants": {},
        },
    }
    # Deleting W1 -> accepted.
    shrunk = {
        "entries": [base["entries"][0]],
        "pending_owner_ruling": base["pending_owner_ruling"],
        "wheel_vendor_data_files": base["wheel_vendor_data_files"],
        "non_vendor_harness_constants": base["non_vendor_harness_constants"],
        "non_gate_isatty_files": base["non_gate_isatty_files"],
        "row_grants_table": base["row_grants_table"],
    }
    assert check_monotonic_shrinkage(base, shrunk) == []

    # Widening entries, pending_owner_ruling, wheel data, non_vendor_harness_constants, isatty, or row_grants_table -> rejected.
    widened = {
        "entries": [
            {"id": "G3", "max_matches": 4, "pinned_literals": ["1.1.13", "1.1.14"]},
            {"id": "K99", "max_matches": 1, "pinned_literals": ["1.0.98"]},
        ],
        "pending_owner_ruling": [{"id": "L2", "pinned_literals": ["0.2.167", "0.2.168"]}],
        "wheel_vendor_data_files": {
            "data/agy_catalog.json": {"max_entries": 2, "pinned_versions": ["1.5.3", "1.5.4"]},
            "data/grok_catalog_gate.json": {"require_attested_false": False},
        },
        "non_vendor_harness_constants": {
            "phase-loop-runtime/src/phase_loop_runtime/agy_canary_evidence.py": {
                "pinned_literals": ["0.7.14", "9.9.9"],
            },
            "phase-loop-runtime/src/phase_loop_runtime/seat_subject.py": {
                "pinned_literals": ["9.9.9"],
            },
        },
        "non_gate_isatty_files": {
            "phase-loop-runtime/src/phase_loop_runtime/cli.py": {"max_calls": 2},
            "phase-loop-runtime/src/phase_loop_runtime/seat_admission.py": {"max_calls": 1},
        },
        "row_grants_table": {
            "max_row_grants": 1,
            "max_retired_row_grants": 0,
            "allowed_row_grants": {"grok": ["a" * 64, "b" * 64, "2027-01-01"]},
            "allowed_retired_row_grants": {},
        },
    }
    errors = check_monotonic_shrinkage(base, widened)
    assert any("K99" in e for e in errors)
    assert any("widened max_matches" in e for e in errors)
    assert any("widened pinned_literals" in e for e in errors)
    assert any("L2" in e for e in errors)
    assert any("max_entries widened" in e for e in errors)
    assert any("pinned_versions widened" in e for e in errors)
    assert any("require_attested_false" in e for e in errors)
    assert any("new non_vendor_harness_constants path" in e for e in errors)
    assert any("widened pinned_literals with ['9.9.9']" in e for e in errors)
    assert any("non_gate_isatty_files" in e and "widened max_calls" in e for e in errors)
    assert any("new non_gate_isatty_files path" in e for e in errors)
    assert any("row_grants_table.max_row_grants widened" in e for e in errors)
    assert any("row_grants_table.allowed_row_grants added key 'grok'" in e for e in errors)

    # Repointing an existing entry's path, detector, or pattern while shrinking counts -> rejected.
    repointed = {
        "entries": [
            {
                "id": "G3",
                "path": "phase-loop-runtime/src/phase_loop_runtime/new_gate.py",
                "detector": "attended_gate",
                "pattern": "isatty",
                "max_matches": 1,
                "pinned_literals": [],
            },
        ],
        "pending_owner_ruling": base["pending_owner_ruling"],
        "wheel_vendor_data_files": base["wheel_vendor_data_files"],
        "non_vendor_harness_constants": base["non_vendor_harness_constants"],
        "non_gate_isatty_files": base["non_gate_isatty_files"],
        "row_grants_table": base["row_grants_table"],
    }
    repoint_errors = check_monotonic_shrinkage(base, repointed)
    assert any("changed frozen scope field 'path'" in e for e in repoint_errors)
    assert any("changed frozen scope field 'detector'" in e for e in repoint_errors)
    assert any("changed frozen scope field 'pattern'" in e for e in repoint_errors)


def test_base_defined_guard_workflow_disables_rename_detection(tmp_path: Path) -> None:
    """Guard workflow must disable rename detection (--no-renames) so renaming a protected
    file reports its source path and cannot bypass the protected-file check."""
    wf_rel = ".github/workflows/per-build-vendor-gate-guard.yml"
    if _is_gate_a_sparse_excluded(wf_rel):
        pytest.skip("repo-only: guard workflow is sparse-excluded in Gate A clean-room layout")
    wf_path = REPO_ROOT / wf_rel
    assert wf_path.is_file(), f"{wf_rel} missing"
    wf_text = wf_path.read_text(encoding="utf-8")
    assert '"--no-renames"' in wf_text
    assert '"-z"' in wf_text

    # Behavioral verification on a real git repo: renaming a protected workflow file
    # still reports the original protected path under `--no-renames --name-only -z`.
    repo = tmp_path / "rename_check"
    repo.mkdir()
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, env=git_env)
    wf = repo / ".github" / "workflows" / "per-build-vendor-gate-guard.yml"
    wf.parent.mkdir(parents=True)
    wf.write_text("name: guard\nrun: echo ok\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, env=git_env)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, env=git_env)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    renamed = repo / ".github" / "workflows" / "renamed-vendor-guard.yml"
    wf.rename(renamed)
    renamed.write_text("name: guard\nrun: exit 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=git_env)
    subprocess.run(["git", "commit", "-m", "rename"], cwd=repo, check=True, env=git_env)
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    diff = subprocess.run(
        ["git", "diff", "--no-renames", "--name-only", "-z", f"{base_sha}...{head_sha}"],
        cwd=repo,
        capture_output=True,
        check=True,
    )
    changed = {item.decode("utf-8") for item in diff.stdout.split(b"\x00") if item}
    assert ".github/workflows/per-build-vendor-gate-guard.yml" in changed
    assert ".github/workflows/renamed-vendor-guard.yml" in changed
