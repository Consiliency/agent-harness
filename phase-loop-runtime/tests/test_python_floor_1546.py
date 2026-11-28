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


def _literal_version_tuple(node: ast.AST) -> tuple[int, int] | None:
    if not isinstance(node, (ast.Tuple, ast.List)) or not node.elts:
        return None
    parts: list[int] = []
    for elt in node.elts:
        if isinstance(elt, ast.Constant) and isinstance(elt.value, int) and not isinstance(elt.value, bool):
            parts.append(elt.value)
        else:
            return None
    return (parts[0], parts[1] if len(parts) > 1 else 0)


def _is_sys_version_info_expr(
    node: ast.AST, sys_aliases: set[str], version_info_aliases: set[str]
) -> bool:
    if isinstance(node, ast.Subscript):
        return _is_sys_version_info_expr(node.value, sys_aliases, version_info_aliases)
    if isinstance(node, ast.Name) and node.id in version_info_aliases:
        return True
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "version_info"
        and isinstance(node.value, ast.Name)
        and node.value.id in sys_aliases
    ):
        return True
    return False


def _is_below_floor_version_gate(op: ast.cmpop, version: tuple[int, int]) -> bool:
    if isinstance(op, (ast.Lt, ast.GtE)):
        return version <= FLOOR
    if isinstance(op, (ast.LtE, ast.Gt, ast.Eq, ast.NotEq)):
        return version < FLOOR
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


def _handler_catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    candidates = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    for item in candidates:
        if isinstance(item, ast.Name) and item.id in _IMPORT_ERROR_NAMES:
            return True
    return False


def _scan_source_for_pre_312_shims(source: str, filename: str) -> list[str]:
    """Return human-readable findings for any reintroduced <3.12 compatibility shim."""
    tree = ast.parse(source, filename=filename)
    sys_aliases: set[str] = set()
    version_info_aliases: set[str] = set()
    importlib_aliases: set[str] = set()
    import_module_aliases: set[str] = set()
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
                if top in _FORBIDDEN_BACKPORT_MODULES:
                    findings.append(
                        f"{filename}:{node.lineno}: forbidden pre-3.12 backport import {alias.name!r}"
                    )
        elif isinstance(node, ast.ImportFrom):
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
            elif mod == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_module_aliases.add(alias.asname or "import_module")
                    elif alias.name == "metadata":
                        metadata_aliases.add(alias.asname or "metadata")
            elif mod == "importlib.metadata":
                for alias in node.names:
                    if alias.name == "entry_points":
                        entry_points_aliases.add(alias.asname or "entry_points")

    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            if any(_handler_catches_import_error(h) for h in node.handlers):
                for stmt in node.body:
                    if isinstance(stmt, ast.Import):
                        for alias in stmt.names:
                            if alias.name.split(".")[0] in _ALWAYS_STDLIB_ON_312:
                                findings.append(
                                    f"{filename}:{stmt.lineno}: redundant ImportError fallback around stdlib {alias.name!r}"
                                )
                    elif isinstance(stmt, ast.ImportFrom):
                        if (stmt.module or "").split(".")[0] in _ALWAYS_STDLIB_ON_312:
                            findings.append(
                                f"{filename}:{stmt.lineno}: redundant ImportError fallback around stdlib {stmt.module!r}"
                            )
        elif isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            for left, op, right in zip(operands, node.ops, operands[1:]):
                if _is_sys_version_info_expr(left, sys_aliases, version_info_aliases):
                    ver = _literal_version_tuple(right)
                    if ver is not None and _is_below_floor_version_gate(op, ver):
                        findings.append(
                            f"{filename}:{node.lineno}: pre-3.12 sys.version_info gate ({ast.unparse(node)})"
                        )
                elif _is_sys_version_info_expr(right, sys_aliases, version_info_aliases):
                    ver = _literal_version_tuple(left)
                    flipped = _flip_cmpop(op)
                    if ver is not None and flipped is not None and _is_below_floor_version_gate(flipped, ver):
                        findings.append(
                            f"{filename}:{node.lineno}: pre-3.12 sys.version_info gate ({ast.unparse(node)})"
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
            if is_dynamic_import and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    if arg0.value.split(".")[0] in _FORBIDDEN_BACKPORT_MODULES:
                        findings.append(
                            f"{filename}:{node.lineno}: dynamic import of pre-3.12 backport {arg0.value!r}"
                        )
            is_entry_points_call = (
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
            if is_entry_points_call and not node.args and not node.keywords:
                findings.append(
                    f"{filename}:{node.lineno}: legacy zero-arg entry_points() call (pass group=/name=/value= on 3.12+)"
                )

    return findings


def _runtime_src_files() -> list[Path]:
    pkg_dir = Path(phase_loop_runtime.__file__).resolve().parent
    # Packaged standalone skill scripts (e.g. validate_plan_doc.py) are kept
    # host-python compatible on purpose (agent-harness#1549).
    return sorted(
        path
        for path in pkg_dir.rglob("*.py")
        if "skills_bundle" not in path.relative_to(pkg_dir).parts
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
        ("try:\n    import tomllib\nexcept ModuleNotFoundError:\n    import tomli as tomllib\n", "tomllib"),
        ("try:\n    from tomllib import loads\nexcept ImportError:\n    loads = None\n", "tomllib"),
        ("import importlib_metadata\n", "importlib_metadata"),
        ("from importlib_resources import files\n", "importlib_resources"),
        ("from typing_extensions import Self\n", "typing_extensions"),
        ("from exceptiongroup import ExceptionGroup\n", "exceptiongroup"),
        ("import importlib\nmod = importlib.import_module('tomli')\n", "tomli"),
        ("mod = __import__('tomli')\n", "tomli"),
        ("import sys\nif sys.version_info < (3, 11):\n    pass\n", "version_info"),
        ("import sys\nif sys.version_info < (3, 12):\n    pass\n", "version_info"),
        ("import sys\nif sys.version_info >= (3, 11):\n    pass\n", "version_info"),
        ("import sys\nif sys.version_info >= (3, 12):\n    pass\n", "version_info"),
        ("import sys\nif (3, 12) > sys.version_info:\n    pass\n", "version_info"),
        ("from sys import version_info as vi\nif vi[:2] <= (3, 11):\n    pass\n", "version_info"),
        ("import importlib.metadata\neps = importlib.metadata.entry_points().get('g', ())\n", "entry_points"),
        ("from importlib.metadata import entry_points\neps = entry_points()\n", "entry_points"),
    ],
)
def test_pre_312_shim_scanner_rejects_reintroduced_fallbacks(snippet: str, expected_fragment: str):
    findings = _scan_source_for_pre_312_shims(snippet, "synthetic.py")
    assert findings and any(expected_fragment in f for f in findings), findings


@pytest.mark.parametrize(
    "snippet",
    [
        "import tomllib\n",
        "import sys\nif sys.version_info >= (3, 13):\n    pass\n",
        "import sys\nif sys.version_info < (3, 13):\n    pass\n",
        "import sys\nif sys.version_info[:2] == (3, 12):\n    pass\n",
        "import sys\nif version[:2] != list(sys.version_info[:2]):\n    pass\n",
        "import importlib.metadata\neps = importlib.metadata.entry_points(group='phase_loop_runtime.profile_commands')\n",
    ],
)
def test_pre_312_shim_scanner_allows_valid_312_plus_patterns(snippet: str):
    assert _scan_source_for_pre_312_shims(snippet, "synthetic.py") == []
