"""Owner Decision 4(b): block NEW per-build vendor gates and enforce monotonic allowlist shrinkage.

Enforces the newest-version harness rule (2026-12-01) across source code, packaged data,
helper scripts, CI scripts, and GitHub Actions workflows:

- (i) No NEW version- or digest-specific approval/allowlist per vendor CLI build.
- (ii) No NEW attended human slot, TTY-only credential publisher, or manual per-build grant.
- (iii) No NEW requirement to ship a wheel/runtime release per vendor CLI build.

Existing gates are recorded in ``tests/data/per_build_vendor_gate_allowlist.json``. That
allowlist may ONLY shrink: adding new entries, increasing match counts, or widening
``pinned_literals`` / ``pinned_versions`` in place fails this suite.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = Path(__file__).resolve().parent / "data" / "per_build_vendor_gate_allowlist.json"

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

VENDOR_FILE_TOKENS = (
    "grok",
    "agy",
    "gemini",
    "codex",
    "claude",
    "seat_profile_",
    "seat_subject",
    "seat_window",
    "seat_grok_credential",
    "seat_codex_",
    "seat_credentials",
    "cli_qualification",
)

# Patterns whose appearance in vendor/qualification/CI paths signals a category (ii) or (iii) gate.
ATTENDED_AND_MANUAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("attendance_required", re.compile(r"attendance_required")),
    ("GROK_SLOT_END_EPOCH", re.compile(r"\bGROK_SLOT_END_EPOCH\b")),
    ("GROK_INSTALLED_HEAD", re.compile(r"\bGROK_INSTALLED_HEAD\b")),
    ("OWNER_W1_", re.compile(r"\bOWNER_W1_(?:GRANT_SHA256|PACKET_SHA256|APPROVED_UNTIL)\b")),
    ("ROW_GRANTS", re.compile(r"\bROW_GRANTS\b")),
)
_PATTERN_BY_NAME = dict(ATTENDED_AND_MANUAL_PATTERNS)

# Non-qualification TTY usages (interactive CLI presentation / terminal detection, not attended vendor gates).
NON_GATE_ISATTY_FILES = frozenset({
    "phase-loop-runtime/src/phase_loop_runtime/cli.py",
    "phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py",
})


def _is_vendor_python(rel_posix: str) -> bool:
    name = Path(rel_posix).name
    return (
        any(tok in name for tok in VENDOR_FILE_TOKENS)
        or "/grok_roll/" in rel_posix
        or "/claude_sdk/" in rel_posix
    )


def _load_allowlist() -> dict[str, Any]:
    return json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))


def _check_string_assignment(name: str, value: str, out: dict[str, list[str]]) -> None:
    if HEX64_RE.match(value) and any(tok in name for tok in ("SHA256", "DIGEST", "PIN", "GRANT")):
        out["assign_hex64"].append(f"{name}={value}")
    elif SEMVER_RE.match(value) and "VERSION" in name:
        out["assign_semver"].append(f"{name}={value}")


def scan_python_source_for_vendor_pins(source: str, rel_posix: str) -> dict[str, list[str]]:
    """Return AST-detected per-build vendor digest/version pins in one Python file.

    Keys:
    - ``dict_hex64``: 64-hex string keys inside dict literals
    - ``assign_hex64``: 64-hex string literals assigned (plain or annotated) to SHA256/DIGEST/PIN/GRANT names (formatted ``NAME=value``)
    - ``assign_semver``: semver literals assigned (plain or annotated) to VERSION names (formatted ``NAME=value``)
    - ``compare_literal``: exact semver or 64-hex literals compared via ``==``, ``!=``, ``in``, ``not in``
    - ``isatty_calls``: ``.isatty()`` calls
    """
    tree = ast.parse(source, filename=rel_posix)
    out: dict[str, list[str]] = {
        "dict_hex64": [],
        "assign_hex64": [],
        "assign_semver": [],
        "compare_literal": [],
        "isatty_calls": [],
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and HEX64_RE.match(key.value):
                    out["dict_hex64"].append(key.value)
        elif isinstance(node, ast.Assign):
            val = node.value
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        _check_string_assignment(target.id, val.value, out)
        elif isinstance(node, ast.AnnAssign):
            val = node.value
            if (
                isinstance(node.target, ast.Name)
                and isinstance(val, ast.Constant)
                and isinstance(val.value, str)
            ):
                _check_string_assignment(node.target.id, val.value, out)
        elif isinstance(node, ast.Compare):
            if any(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in node.ops):
                for comp in node.comparators:
                    if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                        if SEMVER_RE.match(comp.value) or HEX64_RE.match(comp.value):
                            out["compare_literal"].append(comp.value)
                    elif isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                        for elt in comp.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                if SEMVER_RE.match(elt.value) or HEX64_RE.match(elt.value):
                                    out["compare_literal"].append(elt.value)
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "isatty":
                out["isatty_calls"].append(f"L{node.lineno}")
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
        added = sorted(
            set(row.get("pinned_literals", [])) - set(base_ruling[ruling_id].get("pinned_literals", []))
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

    base_rg = base_doc.get("row_grants_table", {})
    curr_rg = current_doc.get("row_grants_table", {})
    if curr_rg:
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


def test_allowlist_schema_is_well_formed() -> None:
    doc = _load_allowlist()
    assert doc["schema"] == "per_build_vendor_gate_allowlist.v1"
    seen: set[str] = set()
    for row in doc["entries"]:
        assert row["id"] not in seen, f"duplicate allowlist id {row['id']}"
        seen.add(row["id"])
        assert set(row["categories"]) <= {"i", "ii", "iii"} and row["categories"]
        assert row["disposition"].strip()
        assert row["deletion_criterion"].strip()
        assert (REPO_ROOT / row["path"]).is_file(), f"allowlisted file missing: {row['path']}"


def test_no_new_per_build_vendor_pins_in_python_sources() -> None:
    doc = _load_allowlist()
    non_vendor = doc.get("non_vendor_harness_constants", {})

    allowed_literals_by_file: dict[str, set[str]] = {}
    for row in (*doc["entries"], *doc.get("pending_owner_ruling", [])):
        allowed_literals_by_file.setdefault(row["path"], set()).update(row.get("pinned_literals", []))
    for rel, cfg in non_vendor.items():
        allowed_literals_by_file.setdefault(rel, set()).update(cfg.get("pinned_literals", []))

    allowed_non_vendor_symbols: dict[str, set[str]] = {
        rel: set(cfg.get("symbols", [])) for rel, cfg in non_vendor.items()
    }
    allowed_isatty_files = set(NON_GATE_ISATTY_FILES)
    for row in doc["entries"]:
        if row.get("detector") == "attended_gate" and row.get("pattern") == "isatty":
            allowed_isatty_files.add(row["path"])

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
            if not _is_vendor_python(rel):
                continue
            hits = scan_python_source_for_vendor_pins(path.read_text(encoding="utf-8"), rel)
            allowed_lits = allowed_literals_by_file.get(rel, set())
            non_vendor_syms = allowed_non_vendor_symbols.get(rel, set())

            for digest in hits["dict_hex64"]:
                if digest not in allowed_lits:
                    violations.append(f"{rel}: unallowlisted dict SHA-256 vendor pin {digest}")
            for item in hits["assign_hex64"]:
                sym, digest = item.split("=", 1)
                if sym in non_vendor_syms:
                    continue
                if digest not in allowed_lits:
                    violations.append(f"{rel}: unallowlisted SHA-256 constant {sym}={digest}")
            for item in hits["assign_semver"]:
                sym, ver = item.split("=", 1)
                if sym in non_vendor_syms:
                    continue
                if ver not in allowed_lits:
                    violations.append(f"{rel}: unallowlisted vendor version constant {sym}={ver}")
            for lit in hits["compare_literal"]:
                if lit not in allowed_lits:
                    violations.append(f"{rel}: unallowlisted vendor version/digest comparison {lit!r}")
            if hits["isatty_calls"] and rel not in allowed_isatty_files:
                violations.append(
                    f"{rel}: unallowlisted .isatty() gate in vendor module ({hits['isatty_calls']})"
                )

    assert not violations, "New per-build vendor gate(s) detected (Owner Decision 4(b)):\n" + "\n".join(violations)


def test_no_new_attended_or_manual_gate_patterns_across_code_and_workflows() -> None:
    doc = _load_allowlist()
    # Map (rel_path, pattern_name) -> max allowed hits from shrink-only allowlist.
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
    doc = _load_allowlist()
    violations: list[str] = []
    for row in doc["entries"]:
        path = REPO_ROOT / row["path"]
        text = path.read_text(encoding="utf-8")
        detector = row["detector"]
        if detector == "vendor_pin_literal":
            hits = scan_python_source_for_vendor_pins(text, row["path"])
            vals = [item.split("=", 1)[1] for item in hits["assign_hex64"] if item.split("=", 1)[0] == "GROK_1_0_92_SHA256"]
            actual = len(vals)
            extra = sorted(set(vals) - set(row["pinned_literals"]))
            if extra:
                violations.append(f"{row['id']}: widened literal(s) {extra}")
        elif detector == "vendor_pin_dict":
            hits = scan_python_source_for_vendor_pins(text, row["path"])
            actual = len(hits["dict_hex64"])
            extra = sorted(set(hits["dict_hex64"]) - set(row["pinned_literals"]))
            if extra:
                violations.append(f"{row['id']}: widened dict SHA-256 key(s) {extra}")
        elif detector == "vendor_version_compare":
            hits = scan_python_source_for_vendor_pins(text, row["path"])
            vals = [v for v in hits["compare_literal"] if v in set(row["pinned_literals"])]
            actual = len(vals)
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
    doc = _load_allowlist()
    cfg = doc["row_grants_table"]
    grants_path = REPO_ROOT / cfg["path"]
    assert grants_path.is_file(), f"missing {grants_path}"
    errors = validate_row_grants_source(grants_path.read_text(encoding="utf-8"), cfg)
    assert not errors, "Manual ROW_GRANTS table widened:\n" + "\n".join(errors)


def test_allowlist_monotonically_shrinks_against_base_ref() -> None:
    """When the allowlist exists on origin/main, verify current file strictly shrinks or equals it."""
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
    assert not errors, "Allowlist widened relative to origin/main:\n" + "\n".join(errors)


# --- Falsifier self-tests proving every detector catches newly introduced gates ---


def test_falsifier_detects_new_hardcoded_sha256_dict_and_version_compare() -> None:
    snippet = (
        'NEW_PIN = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"\n'
        'TABLE = {"fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210": True}\n'
        'def admit(ver):\n'
        '    return ver == "1.0.97"\n'
    )
    hits = scan_python_source_for_vendor_pins(snippet, "phase-loop-runtime/src/phase_loop_runtime/grok_new.py")
    assert hits["assign_hex64"] == ["NEW_PIN=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"]
    assert hits["dict_hex64"] == ["fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"]
    assert hits["compare_literal"] == ["1.0.97"]


def test_falsifier_detects_annotated_version_and_digest_assignments() -> None:
    """Annotated assignments (ast.AnnAssign) used in version/digest gates are caught."""
    snippet = (
        'VENDOR_VERSION: str = "9.9.9"\n'
        'VENDOR_PIN_SHA256: str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"\n'
        'def admit(running_version: str) -> bool:\n'
        '    return running_version == VENDOR_VERSION\n'
    )
    hits = scan_python_source_for_vendor_pins(snippet, "phase-loop-runtime/src/phase_loop_runtime/grok_typed.py")
    assert hits["assign_semver"] == ["VENDOR_VERSION=9.9.9"]
    assert hits["assign_hex64"] == [
        "VENDOR_PIN_SHA256=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    ]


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


def test_falsifier_detects_new_isatty_and_attended_workflow_patterns() -> None:
    py_snippet = "import sys\ndef gate():\n    if not sys.stdin.isatty(): return False\n"
    hits = scan_python_source_for_vendor_pins(py_snippet, "phase-loop-runtime/src/phase_loop_runtime/codex_gate.py")
    assert len(hits["isatty_calls"]) == 1

    yml_snippet = "env:\n  GROK_SLOT_END_EPOCH: 1700000000\n  GROK_INSTALLED_HEAD: deadbeef\n"
    pat_hits = _scan_text_patterns(yml_snippet)
    assert pat_hits["GROK_SLOT_END_EPOCH"] == 1
    assert pat_hits["GROK_INSTALLED_HEAD"] == 1


def test_falsifier_monotonic_shrinkage_blocks_additions_and_widening_and_allows_deletion() -> None:
    base = {
        "entries": [
            {"id": "K1", "max_matches": 1, "pinned_literals": ["aaaa" * 16]},
            {"id": "K2", "max_matches": 1, "pinned_literals": ["1.0.92"]},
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
            "phase-loop-runtime/src/phase_loop_runtime/seat_window.py": {
                "symbols": ["CONTAINMENT_CONTRACT_SHA256"],
            },
        },
        "row_grants_table": {
            "max_row_grants": 0,
            "max_retired_row_grants": 0,
            "allowed_row_grants": {},
            "allowed_retired_row_grants": {},
        },
    }
    # Deleting K2 and shrinking non_vendor_harness_constants -> accepted.
    shrunk = {
        "entries": [base["entries"][0]],
        "pending_owner_ruling": base["pending_owner_ruling"],
        "wheel_vendor_data_files": base["wheel_vendor_data_files"],
        "non_vendor_harness_constants": {
            "phase-loop-runtime/src/phase_loop_runtime/seat_window.py": {
                "symbols": ["CONTAINMENT_CONTRACT_SHA256"],
            },
        },
        "row_grants_table": base["row_grants_table"],
    }
    assert check_monotonic_shrinkage(base, shrunk) == []

    # Widening entries, pending_owner_ruling, wheel data, non_vendor_harness_constants, or row_grants_table -> rejected.
    widened = {
        "entries": [
            {"id": "K1", "max_matches": 2, "pinned_literals": ["aaaa" * 16, "bbbb" * 16]},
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
            "phase-loop-runtime/src/phase_loop_runtime/seat_window.py": {
                "symbols": ["CONTAINMENT_CONTRACT_SHA256", "FAKE_SYM"],
            },
            "phase-loop-runtime/src/phase_loop_runtime/seat_subject.py": {
                "pinned_literals": ["9.9.9"],
            },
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
    assert any("widened symbols with ['FAKE_SYM']" in e for e in errors)
    assert any("row_grants_table.max_row_grants widened" in e for e in errors)
    assert any("row_grants_table.allowed_row_grants added key 'grok'" in e for e in errors)
