"""Python 3.12 is the floor (agent-harness#1546).

Three properties:

* every first-party ``pyproject.toml`` admits no interpreter below 3.12, in
  ``requires-python`` and in its classifiers;
* every CI lane that names an interpreter names 3.12 or newer: the workflows' literal
  ``python-version`` values and the Dagger module's lanes, whose chronology lane must be
  one of the lanes it runs;
* the code the runtime hands to the HOST's ``/usr/bin/python3`` still compiles there.
  That interpreter is not the runtime's: on some hosts it is older than the floor
  (Ubuntu 22.04 ships 3.10), so raising ``requires-python`` does not raise it.

The first two read repository source, which Gate A's standalone-from-wheel tree does not
carry, so they skip there.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest
import yaml
from packaging.specifiers import SpecifierSet

import phase_loop_runtime
from phase_loop_runtime import panel_invoker, seat_jail, seat_jail_qualification, seat_keyring_exec

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DAGGER_MODULE = REPO_ROOT / "ci" / "dagger" / "src" / "agent_harness_ci" / "main.py"
FLOOR = (3, 12)
BELOW_FLOOR = ("3.8", "3.9", "3.10", "3.11")
SYSTEM_PYTHON = Path("/usr/bin/python3")

source_checkout = pytest.mark.skipif(
    not (REPO_ROOT / ".git").exists() or not WORKFLOWS.is_dir(),
    reason="repository source absent from the standalone-from-wheel layout",
)


def _first_party_pyprojects() -> list[Path]:
    listed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "--", "*pyproject.toml"],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    # Test fixtures model other repositories; they are not packages of this one.
    return [REPO_ROOT / p for p in listed if "/fixtures/" not in f"/{p}"]


@source_checkout
def test_every_first_party_pyproject_admits_nothing_below_the_floor():
    import tomllib

    pyprojects = _first_party_pyprojects()
    names = {p.parent.name for p in pyprojects}
    assert {"phase-loop-runtime", "consiliency-harness"} <= names, names
    offenders = []
    for path in pyprojects:
        project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
        requires = project.get("requires-python")
        if requires is None:
            offenders.append(f"{path}: no requires-python")
            continue
        spec = SpecifierSet(requires)
        admitted = [v for v in BELOW_FLOOR if spec.contains(f"{v}.99")]
        if admitted or not spec.contains("3.14.0"):
            offenders.append(f"{path}: requires-python {requires!r} admits {admitted}")
        for classifier in project.get("classifiers", []):
            if any(classifier == f"Programming Language :: Python :: {v}" for v in BELOW_FLOOR):
                offenders.append(f"{path}: classifier {classifier!r}")
    assert not offenders, offenders


def _python_versions(node) -> list[str]:
    """Every literal value of a ``python-version`` key anywhere in a workflow document."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "python-version":
                found += [str(v) for v in (value if isinstance(value, list) else [value])]
            else:
                found += _python_versions(value)
    elif isinstance(node, list):
        for item in node:
            found += _python_versions(item)
    return found


def _at_least_floor(version: str) -> bool:
    major, minor = (int(part) for part in version.split(".")[:2])
    return (major, minor) >= FLOOR


@source_checkout
def test_every_workflow_interpreter_is_at_least_the_floor():
    seen, below = 0, []
    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        for version in _python_versions(yaml.safe_load(workflow.read_text(encoding="utf-8"))):
            if version.startswith("${{"):
                continue  # an expression: its literal is checked where it is defined (a matrix)
            seen += 1
            if not _at_least_floor(version):
                below.append(f"{workflow.name}: {version}")
    assert seen, "no literal python-version found: the walk no longer reads the workflows"
    assert not below, below


@source_checkout
def test_the_baml_sweep_runs_one_lane_on_the_floor():
    sweep = yaml.safe_load((WORKFLOWS / "baml-i1-sweep.yml").read_text(encoding="utf-8"))
    assert sweep["jobs"]["sweep"]["strategy"]["matrix"]["python-version"] == ["3.12"]


@pytest.mark.skipif(not DAGGER_MODULE.is_file(), reason="Dagger module absent outside a source checkout")
def test_the_dagger_lanes_are_at_least_the_floor_and_keep_the_chronology_lane():
    values = {}
    for node in ast.parse(DAGGER_MODULE.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("PYTHON_VERSIONS", "CHRONOLOGY_PYTHON"):
                values[node.targets[0].id] = ast.literal_eval(node.value)
    assert set(values) == {"PYTHON_VERSIONS", "CHRONOLOGY_PYTHON"}, values
    assert values["PYTHON_VERSIONS"] and all(_at_least_floor(v) for v in values["PYTHON_VERSIONS"])
    assert values["CHRONOLOGY_PYTHON"] in values["PYTHON_VERSIONS"]


# The programs the runtime runs under the host's /usr/bin/python3 rather than its own
# interpreter: the seat-side descriptor closers, the journal collector, the jail
# qualification's probe and the keyring step's bound file.
HOST_INTERPRETER_SOURCES = {
    "seat_jail._FD_CLOSER": lambda: seat_jail._FD_CLOSER,
    "panel_invoker._SEAT_FD_CLOSER": lambda: panel_invoker._SEAT_FD_CLOSER,
    "panel_invoker._CLAUDE_JOURNAL_COLLECTOR": lambda: panel_invoker._CLAUDE_JOURNAL_COLLECTOR,
    "seat_jail_qualification._PROBE_SOURCE": lambda: seat_jail_qualification._PROBE_SOURCE,
    "seat_keyring_exec.py": lambda: Path(seat_keyring_exec.__file__).read_text(encoding="utf-8"),
}
OLDEST_HOST_INTERPRETER = (3, 10)


@pytest.mark.parametrize("name", sorted(HOST_INTERPRETER_SOURCES))
def test_host_interpreter_programs_keep_the_oldest_host_grammar(name):
    ast.parse(HOST_INTERPRETER_SOURCES[name](), filename=name, feature_version=OLDEST_HOST_INTERPRETER)


@pytest.mark.skipif(not SYSTEM_PYTHON.is_file(), reason="no /usr/bin/python3 on this host")
@pytest.mark.parametrize("name", sorted(HOST_INTERPRETER_SOURCES))
def test_host_interpreter_programs_compile_under_this_hosts_system_python(name):
    result = subprocess.run(
        [str(SYSTEM_PYTHON), "-I", "-S", "-c",
         "import sys; compile(sys.stdin.read(), sys.argv[1], 'exec')", name],
        input=HOST_INTERPRETER_SOURCES[name](), capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# Source sweep rejecting reintroduced <3.12 compatibility shims (agent-harness#1597)
# ---------------------------------------------------------------------------

_FORBIDDEN_BACKPORT_MODULES = frozenset({
    "backports",
    "exceptiongroup",
    "importlib_metadata",
    "importlib_resources",
    "tomli",
    "typing_extensions",
})
_ALWAYS_STDLIB_ON_312 = frozenset({"tomllib"})
_IMPORT_ERROR_NAMES = frozenset({"ImportError", "ModuleNotFoundError"})
_BROAD_ERROR_NAMES = frozenset({"Exception", "BaseException"})
_FLOOR_TRIPLE = (FLOOR[0], FLOOR[1], 0)


def _literal_int(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    return None


def _literal_version_tuple(node: ast.AST) -> tuple[int, ...] | None:
    if not isinstance(node, (ast.Tuple, ast.List)) or not node.elts:
        return None
    parts: list[int] = []
    for elt in node.elts:
        val = _literal_int(elt)
        if val is None:
            return None
        parts.append(val)
    return tuple(parts)


def _is_version_info_root(
    node: ast.AST, sys_aliases: set[str], version_info_aliases: set[str]
) -> bool:
    if isinstance(node, ast.Name) and node.id in version_info_aliases:
        return True
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "version_info"
        and isinstance(node.value, ast.Name)
        and node.value.id in sys_aliases
    )


def _is_sys_version_info_tuple_expr(
    node: ast.AST, sys_aliases: set[str], version_info_aliases: set[str]
) -> bool:
    if _is_version_info_root(node, sys_aliases, version_info_aliases):
        return True
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Slice)
        and _is_version_info_root(node.value, sys_aliases, version_info_aliases)
    )


def _version_info_scalar_component(
    node: ast.AST, sys_aliases: set[str], version_info_aliases: set[str]
) -> str | None:
    if isinstance(node, ast.Attribute) and node.attr in {"major", "minor"}:
        if _is_version_info_root(node.value, sys_aliases, version_info_aliases):
            return node.attr
    if isinstance(node, ast.Subscript) and _is_version_info_root(
        node.value, sys_aliases, version_info_aliases
    ):
        idx = _literal_int(node.slice)
        if idx == 0:
            return "major"
        if idx == 1:
            return "minor"
    return None


def _is_below_floor_version_gate(op: ast.cmpop, version: tuple[int, ...]) -> bool:
    padded = (version + (0, 0, 0))[:3]
    if isinstance(op, (ast.Lt, ast.GtE)):
        return padded <= _FLOOR_TRIPLE
    if isinstance(op, (ast.LtE, ast.Gt, ast.Eq, ast.NotEq)):
        return padded < _FLOOR_TRIPLE
    return False


def _is_below_floor_scalar_gate(component: str, op: ast.cmpop, value: int) -> bool:
    if component == "minor":
        if isinstance(op, (ast.Lt, ast.GtE)):
            return value <= FLOOR[1]
        if isinstance(op, (ast.LtE, ast.Gt, ast.Eq, ast.NotEq)):
            return value < FLOOR[1]
    elif component == "major":
        if isinstance(op, (ast.Lt, ast.GtE)):
            return value <= FLOOR[0]
        if isinstance(op, (ast.LtE, ast.Gt, ast.Eq, ast.NotEq)):
            return value < FLOOR[0]
    return False


def _flip_cmpop(op: ast.cmpop) -> ast.cmpop | None:
    return {
        ast.Lt: ast.Gt(),
        ast.LtE: ast.GtE(),
        ast.Gt: ast.Lt(),
        ast.GtE: ast.LtE(),
        ast.Eq: ast.Eq(),
        ast.NotEq: ast.NotEq(),
    }.get(type(op))


def _handler_exception_names(handler: ast.ExceptHandler) -> set[str] | None:
    if handler.type is None:
        return None
    candidates = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names: set[str] = set()
    for item in candidates:
        if isinstance(item, ast.Name):
            names.add(item.id)
    return names


def _inner_try_catches_import_error(node: ast.Try) -> bool:
    for handler in node.handlers:
        exc_names = _handler_exception_names(handler)
        if exc_names is None or bool(exc_names & (_IMPORT_ERROR_NAMES | _BROAD_ERROR_NAMES)):
            return True
    return False


def _direct_try_body_stmts(stmts: list[ast.stmt]) -> list[ast.stmt]:
    """Walk statements guarded by a ``try`` without descending into nested defs.

    Descends into inner ``try`` blocks whose handlers cannot swallow an
    ``ImportError`` (such as ``try ... finally``) as well as inner ``orelse``
    and ``finalbody`` clauses whose exceptions propagate to the outer ``try``.
    """
    found: list[ast.stmt] = []
    for stmt in stmts:
        found.append(stmt)
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.Try):
            if not _inner_try_catches_import_error(stmt):
                found.extend(_direct_try_body_stmts(stmt.body))
            found.extend(_direct_try_body_stmts(stmt.orelse))
            found.extend(_direct_try_body_stmts(stmt.finalbody))
            continue
        for field in ("body", "orelse"):
            child = getattr(stmt, field, None)
            if isinstance(child, list):
                found.extend(_direct_try_body_stmts(child))
        if isinstance(stmt, ast.Match):
            for case in stmt.cases:
                found.extend(_direct_try_body_stmts(case.body))
    return found


def _stdlib_imports_in_stmts(stmts: list[ast.stmt]) -> list[tuple[int, str, set[str]]]:
    """Return ``(lineno, module_name, bound_names)`` for stdlib-on-3.12 imports in ``stmts``."""
    found: list[tuple[int, str, set[str]]] = []
    for stmt in stmts:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                top = alias.name.split(".")[0]
                if top in _ALWAYS_STDLIB_ON_312:
                    found.append((stmt.lineno, alias.name, {alias.asname or top}))
        elif isinstance(stmt, ast.ImportFrom) and stmt.level == 0:
            mod = stmt.module or ""
            if mod.split(".")[0] in _ALWAYS_STDLIB_ON_312:
                bound = {alias.asname or alias.name for alias in stmt.names if alias.name != "*"}
                found.append((stmt.lineno, mod, bound))
    return found


def _handler_rebinds_or_imports(handler: ast.ExceptHandler, names: set[str]) -> bool:
    for node in ast.walk(handler):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return True
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in names:
            return True
    return False


def _call_string_arg(call: ast.Call, keyword_name: str) -> str | None:
    candidate: ast.AST | None = call.args[0] if call.args else None
    if candidate is None:
        for kw in call.keywords:
            if kw.arg == keyword_name:
                candidate = kw.value
                break
    if isinstance(candidate, ast.Constant) and isinstance(candidate.value, str):
        return candidate.value
    return None


def _is_entry_points_call(
    node: ast.AST,
    entry_points_aliases: set[str],
    metadata_aliases: set[str],
    importlib_aliases: set[str],
) -> bool:
    if not isinstance(node, ast.Call):
        return False
    return (
        (isinstance(node.func, ast.Name) and node.func.id in entry_points_aliases)
        or (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "entry_points"
            and (
                (isinstance(node.func.value, ast.Name) and node.func.value.id in metadata_aliases)
                or (
                    isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr == "metadata"
                    and isinstance(node.func.value.value, ast.Name)
                    and node.func.value.value.id in importlib_aliases
                )
            )
        )
    )


def _is_zero_arg_entry_points_call(
    node: ast.AST,
    entry_points_aliases: set[str],
    metadata_aliases: set[str],
    importlib_aliases: set[str],
) -> bool:
    return (
        isinstance(node, ast.Call)
        and not node.args
        and not node.keywords
        and _is_entry_points_call(node, entry_points_aliases, metadata_aliases, importlib_aliases)
    )


def _scan_source_for_pre_312_shims(source: str, filename: str) -> list[str]:
    """Return human-readable findings for any reintroduced <3.12 compatibility shim."""
    tree = ast.parse(source, filename=filename)
    sys_aliases: set[str] = set()
    version_info_aliases: set[str] = set()
    importlib_aliases: set[str] = set()
    import_module_aliases: set[str] = set()
    util_aliases: set[str] = set()
    find_spec_aliases: set[str] = set()
    metadata_aliases: set[str] = set()
    entry_points_aliases: set[str] = set()
    findings: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                bound = alias.asname or top
                if alias.name == "sys":
                    sys_aliases.add(bound)
                elif alias.name == "importlib":
                    importlib_aliases.add(bound)
                elif alias.name == "importlib.metadata":
                    if alias.asname:
                        metadata_aliases.add(alias.asname)
                    else:
                        importlib_aliases.add("importlib")
                elif alias.name == "importlib.util":
                    if alias.asname:
                        util_aliases.add(alias.asname)
                    else:
                        importlib_aliases.add("importlib")
                if top in _FORBIDDEN_BACKPORT_MODULES:
                    findings.append(
                        f"{filename}:{node.lineno}: forbidden pre-3.12 backport import {alias.name!r}"
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                continue
            mod = node.module or ""
            top = mod.split(".")[0]
            if top in _FORBIDDEN_BACKPORT_MODULES:
                findings.append(
                    f"{filename}:{node.lineno}: forbidden pre-3.12 backport import from {mod!r}"
                )
            if mod == "sys":
                for alias in node.names:
                    if alias.name == "version_info":
                        version_info_aliases.add(alias.asname or "version_info")
                    elif alias.name == "*":
                        version_info_aliases.add("version_info")
            elif mod == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_module_aliases.add(alias.asname or "import_module")
                    elif alias.name == "metadata":
                        metadata_aliases.add(alias.asname or "metadata")
                    elif alias.name == "util":
                        util_aliases.add(alias.asname or "util")
            elif mod == "importlib.util":
                for alias in node.names:
                    if alias.name == "find_spec":
                        find_spec_aliases.add(alias.asname or "find_spec")
                    elif alias.name == "*":
                        find_spec_aliases.add("find_spec")
            elif mod == "importlib.metadata":
                for alias in node.names:
                    if alias.name == "entry_points":
                        entry_points_aliases.add(alias.asname or "entry_points")
                    elif alias.name == "*":
                        entry_points_aliases.add("entry_points")

    _LEGACY_EP_MAPPING_METHODS = frozenset({"get", "keys", "items", "values"})

    def _param_names(func_node: ast.AST) -> set[str]:
        if not isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return set()
        args = func_node.args
        names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
        if args.vararg is not None:
            names.add(args.vararg.arg)
        if args.kwarg is not None:
            names.add(args.kwarg.arg)
        return names

    def _scan_ep_scope(scope_node: ast.AST, inherited_ep_vars: frozenset[str] = frozenset()) -> None:
        """Track zero-arg ``entry_points()`` bindings lexically across enclosing scopes,
        respecting local shadowing (parameters and local assignments)."""
        local_ep_vars: set[str] = set()
        local_bound: set[str] = _param_names(scope_node)
        declared_nonlocal: set[str] = set()

        def _collect_local_bindings(node: ast.AST) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    local_bound.add(child.name)
                    continue
                if isinstance(child, ast.Lambda):
                    continue
                if isinstance(child, (ast.Global, ast.Nonlocal)):
                    declared_nonlocal.update(child.names)
                elif isinstance(child, ast.ExceptHandler) and child.name:
                    local_bound.add(child.name)
                elif isinstance(child, ast.Import):
                    for alias in child.names:
                        local_bound.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(child, ast.ImportFrom):
                    for alias in child.names:
                        if alias.name != "*":
                            local_bound.add(alias.asname or alias.name)
                elif isinstance(child, ast.Assign) and _is_zero_arg_entry_points_call(
                    child.value, entry_points_aliases, metadata_aliases, importlib_aliases
                ):
                    for target in child.targets:
                        if isinstance(target, ast.Name):
                            local_ep_vars.add(target.id)
                            local_bound.add(target.id)
                elif (
                    isinstance(child, ast.AnnAssign)
                    and child.value is not None
                    and isinstance(child.target, ast.Name)
                    and _is_zero_arg_entry_points_call(
                        child.value, entry_points_aliases, metadata_aliases, importlib_aliases
                    )
                ):
                    local_ep_vars.add(child.target.id)
                    local_bound.add(child.target.id)
                elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                    local_bound.add(child.id)
                _collect_local_bindings(child)

        _collect_local_bindings(scope_node)
        shadowed = local_bound - declared_nonlocal
        effective_ep_vars = frozenset((inherited_ep_vars - shadowed) | local_ep_vars)
        # Python class bodies do not act as enclosing closure scopes for nested defs.
        child_inherited = inherited_ep_vars if isinstance(scope_node, ast.ClassDef) else effective_ep_vars

        def _is_zero_arg_ep_expr(expr: ast.AST) -> bool:
            return (
                _is_zero_arg_entry_points_call(
                    expr, entry_points_aliases, metadata_aliases, importlib_aliases
                )
                or (isinstance(expr, ast.Name) and expr.id in effective_ep_vars)
            )

        def _walk_scope(node: ast.AST) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    _scan_ep_scope(child, child_inherited)
                    continue
                if isinstance(child, ast.Subscript) and _is_zero_arg_ep_expr(child.value):
                    findings.append(
                        f"{filename}:{child.lineno}: legacy pre-3.10 entry_points()[...] mapping lookup"
                    )
                elif isinstance(child, ast.Call):
                    if (
                        isinstance(child.func, ast.Attribute)
                        and child.func.attr in _LEGACY_EP_MAPPING_METHODS
                        and _is_zero_arg_ep_expr(child.func.value)
                    ):
                        findings.append(
                            f"{filename}:{child.lineno}: legacy pre-3.10 entry_points().{child.func.attr}(...) mapping lookup"
                        )
                    elif (
                        isinstance(child.func, ast.Name)
                        and child.func.id == "hasattr"
                        and len(child.args) == 2
                        and _is_zero_arg_ep_expr(child.args[0])
                        and isinstance(child.args[1], ast.Constant)
                        and child.args[1].value == "select"
                    ):
                        findings.append(
                            f"{filename}:{child.lineno}: legacy pre-3.10 hasattr(entry_points(), 'select') shim"
                        )
                _walk_scope(child)

        _walk_scope(scope_node)

    _scan_ep_scope(tree)

    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            guarded = _direct_try_body_stmts(node.body)
            stdlib_imports = _stdlib_imports_in_stmts(guarded)
            if stdlib_imports:
                import_only = all(
                    isinstance(stmt, (ast.Import, ast.ImportFrom, ast.If, ast.Pass, ast.Try))
                    for stmt in guarded
                )
                for handler in node.handlers:
                    exc_names = _handler_exception_names(handler)
                    catches_import = exc_names is None or bool(exc_names & _IMPORT_ERROR_NAMES)
                    catches_broad = exc_names is not None and bool(exc_names & _BROAD_ERROR_NAMES)
                    for lineno, mod_name, bound_names in stdlib_imports:
                        if catches_import or (
                            catches_broad
                            and (import_only or _handler_rebinds_or_imports(handler, bound_names))
                        ):
                            findings.append(
                                f"{filename}:{lineno}: redundant fallback around stdlib {mod_name!r}"
                            )
                            break
        elif isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            for left, op, right in zip(operands, node.ops, operands[1:]):
                if _is_sys_version_info_tuple_expr(left, sys_aliases, version_info_aliases):
                    ver = _literal_version_tuple(right)
                    if ver is not None and _is_below_floor_version_gate(op, ver):
                        findings.append(
                            f"{filename}:{node.lineno}: pre-3.12 sys.version_info gate ({ast.unparse(node)})"
                        )
                elif _is_sys_version_info_tuple_expr(right, sys_aliases, version_info_aliases):
                    ver = _literal_version_tuple(left)
                    flipped = _flip_cmpop(op)
                    if ver is not None and flipped is not None and _is_below_floor_version_gate(flipped, ver):
                        findings.append(
                            f"{filename}:{node.lineno}: pre-3.12 sys.version_info gate ({ast.unparse(node)})"
                        )
                else:
                    left_comp = _version_info_scalar_component(left, sys_aliases, version_info_aliases)
                    right_comp = _version_info_scalar_component(right, sys_aliases, version_info_aliases)
                    if left_comp is not None:
                        val = _literal_int(right)
                        if val is not None and _is_below_floor_scalar_gate(left_comp, op, val):
                            findings.append(
                                f"{filename}:{node.lineno}: pre-3.12 sys.version_info.{left_comp} gate ({ast.unparse(node)})"
                            )
                    elif right_comp is not None:
                        val = _literal_int(left)
                        flipped = _flip_cmpop(op)
                        if val is not None and flipped is not None and _is_below_floor_scalar_gate(right_comp, flipped, val):
                            findings.append(
                                f"{filename}:{node.lineno}: pre-3.12 sys.version_info.{right_comp} gate ({ast.unparse(node)})"
                            )
        elif isinstance(node, ast.Call):
            is_dynamic_import = (
                (isinstance(node.func, ast.Name) and node.func.id in ({"__import__"} | import_module_aliases))
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "import_module"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in importlib_aliases
                )
            )
            if is_dynamic_import:
                target_mod = _call_string_arg(node, "name")
                if target_mod and target_mod.split(".")[0] in _FORBIDDEN_BACKPORT_MODULES:
                    findings.append(
                        f"{filename}:{node.lineno}: dynamic import of pre-3.12 backport {target_mod!r}"
                    )
            is_find_spec = (
                (isinstance(node.func, ast.Name) and node.func.id in find_spec_aliases)
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "find_spec"
                    and (
                        (isinstance(node.func.value, ast.Name) and node.func.value.id in util_aliases)
                        or (
                            isinstance(node.func.value, ast.Attribute)
                            and node.func.value.attr == "util"
                            and isinstance(node.func.value.value, ast.Name)
                            and node.func.value.value.id in importlib_aliases
                        )
                    )
                )
            )
            if is_find_spec:
                target_mod = _call_string_arg(node, "name")
                if target_mod and target_mod.split(".")[0] in (_FORBIDDEN_BACKPORT_MODULES | _ALWAYS_STDLIB_ON_312):
                    findings.append(
                        f"{filename}:{node.lineno}: pre-3.12 find_spec({target_mod!r}) fallback probe"
                    )

    return findings


def _runtime_src_files() -> list[Path]:
    pkg_dir = Path(phase_loop_runtime.__file__).resolve().parent
    # Top-level generated standalone skill scripts (e.g. skills_bundle/*/scripts/validate_plan_doc.py)
    # are kept host-python compatible on purpose (agent-harness#1549).
    return sorted(
        path
        for path in pkg_dir.rglob("*.py")
        if path.relative_to(pkg_dir).parts[0] != "skills_bundle"
    )


def test_runtime_src_has_no_pre_312_compatibility_shims():
    pkg_dir = Path(phase_loop_runtime.__file__).resolve().parent
    files = _runtime_src_files()
    rel_paths = {p.relative_to(pkg_dir).as_posix() for p in files}
    assert len(files) >= 50, f"expected >= 50 runtime source modules, got {len(files)}"
    assert {"advisor_board/config.py", "cli.py", "doctor.py", "skill_inventory.py"} <= rel_paths

    offenders: list[str] = []
    for path in files:
        rel = path.relative_to(pkg_dir).as_posix()
        offenders.extend(_scan_source_for_pre_312_shims(path.read_text(encoding="utf-8"), rel))
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize(
    ("snippet", "expected_fragment"),
    [
        ("import tomli\n", "tomli"),
        ("from tomli import loads\n", "tomli"),
        ("from backports import *\n", "backports"),
        ("try:\n    import tomllib\nexcept ModuleNotFoundError:\n    import tomli as tomllib\n", "tomllib"),
        ("try:\n    from tomllib import loads\nexcept ImportError:\n    loads = None\n", "tomllib"),
        ("try:\n    if flag:\n        import tomllib\nexcept ModuleNotFoundError:\n    pass\n", "tomllib"),
        ("try:\n    import tomllib\nexcept Exception:\n    tomllib = None\n", "tomllib"),
        ("try:\n    import tomllib\n    x = 1\nexcept Exception:\n    tomllib = None\n", "tomllib"),
        ("try:\n    try:\n        import tomllib\n    finally:\n        pass\nexcept ImportError:\n    tomllib = None\n", "tomllib"),
        ("import importlib_metadata\n", "importlib_metadata"),
        ("from importlib_resources import files\n", "importlib_resources"),
        ("from typing_extensions import Self\n", "typing_extensions"),
        ("from exceptiongroup import ExceptionGroup\n", "exceptiongroup"),
        ("import importlib\nmod = importlib.import_module('tomli')\n", "tomli"),
        ("import importlib\nmod = importlib.import_module(name='tomli')\n", "tomli"),
        ("mod = __import__('tomli')\n", "tomli"),
        ("import importlib.util\nhas_toml = importlib.util.find_spec('tomllib')\n", "find_spec"),
        ("from importlib.util import find_spec\nhas_tomli = find_spec(name='tomli')\n", "find_spec"),
        ("import sys\nif sys.version_info < (3, 11):\n    pass\n", "version_info"),
        ("import sys\nif sys.version_info < (3, 12):\n    pass\n", "version_info"),
        ("import sys\nif sys.version_info >= (3, 11):\n    pass\n", "version_info"),
        ("import sys\nif sys.version_info >= (3, 12):\n    pass\n", "version_info"),
        ("import sys\nif (3, 12) > sys.version_info:\n    pass\n", "version_info"),
        ("from sys import version_info as vi\nif vi[:2] <= (3, 11):\n    pass\n", "version_info"),
        ("import sys\nif sys.version_info.major == 3 and sys.version_info.minor < 12:\n    pass\n", "minor"),
        ("import sys\nif sys.version_info[1] < 12:\n    pass\n", "minor"),
        ("import sys\nif sys.version_info.major < 3:\n    pass\n", "major"),
        ("import sys\nif sys.version_info.major >= 3:\n    pass\nelse:\n    legacy()\n", "major"),
        ("import importlib.metadata\neps = importlib.metadata.entry_points().get('g', ())\n", "entry_points"),
        ("import importlib.metadata\ngroups = importlib.metadata.entry_points().keys()\n", "keys"),
        ("import importlib.metadata\npairs = importlib.metadata.entry_points().items()\n", "items"),
        ("import importlib.metadata\nvals = importlib.metadata.entry_points().values()\n", "values"),
        ("from importlib.metadata import *\neps = entry_points().get('g', ())\n", "entry_points"),
        ("from importlib.metadata import entry_points\neps = entry_points()\nselected = eps['g']\n", "entry_points"),
        ("from importlib.metadata import entry_points\neps = entry_points()\nif hasattr(eps, 'select'):\n    pass\n", "select"),
        (
            "from importlib.metadata import entry_points\n"
            "EPS = entry_points()\n"
            "def f():\n"
            "    return EPS.get('plugins', ())\n",
            "get",
        ),
        (
            "from importlib.metadata import entry_points\n"
            "def outer():\n"
            "    eps = entry_points()\n"
            "    def inner():\n"
            "        return eps.get('plugins', ())\n"
            "    return inner\n",
            "get",
        ),
    ],
)
def test_pre_312_shim_scanner_rejects_reintroduced_fallbacks(snippet: str, expected_fragment: str):
    findings = _scan_source_for_pre_312_shims(snippet, "synthetic.py")
    assert findings and any(expected_fragment in f for f in findings), findings


@pytest.mark.parametrize(
    "snippet",
    [
        "import tomllib\n",
        "from .tomli import load\n",
        "try:\n    import tomllib\n    data = tomllib.loads(text)\nexcept Exception:\n    data = {}\n",
        "import sys\nif sys.version_info < (3, 12, 1):\n    pass\n",
        "import sys\nif sys.version_info >= (3, 13):\n    pass\n",
        "import sys\nif sys.version_info < (3, 13):\n    pass\n",
        "import sys\nif sys.version_info[:2] == (3, 12):\n    pass\n",
        "import sys\nif sys.version_info.major == 3 and sys.version_info.minor >= 13:\n    pass\n",
        "import sys\nif version[:2] != list(sys.version_info[:2]):\n    pass\n",
        "import importlib.metadata\neps = importlib.metadata.entry_points(group='phase_loop_runtime.profile_commands')\n",
        "import importlib.metadata\nfor ep in importlib.metadata.entry_points():\n    pass\n",
        (
            "from importlib.metadata import entry_points\n"
            "def f():\n"
            "    eps = entry_points()\n"
            "    return list(eps)\n"
            "def g(eps: dict):\n"
            "    return eps.get('group')\n"
        ),
        (
            "from importlib.metadata import entry_points\n"
            "EPS = entry_points()\n"
            "def g(EPS: dict):\n"
            "    return EPS.get('group')\n"
            "def h():\n"
            "    EPS = {}\n"
            "    return EPS.get('group')\n"
        ),
    ],
)
def test_pre_312_shim_scanner_allows_valid_312_plus_patterns(snippet: str):
    assert _scan_source_for_pre_312_shims(snippet, "synthetic.py") == []
