"""Consiliency/agent-harness#2051: governed runs refuse the Pi executor where it is resolved.

Owner decision (2026-12-07): governed runs refuse the Pi executor before any launch spec,
launch.json, host request, journal or handoff exists. Two layers hold this:

* **Enforcement: runtime boundary checks.** The host-request builder (as called and as host
  preparation returns it), launch-spec builder, launch-artifact writer, launchers, work-unit
  launch, lane placement and lane journal each call ``require_executor_allowed``, which
  refuses a routed executor when the effective run mode is governed. ``run_loop`` and the
  standalone lane and resume APIs set that mode for their whole call. These checks see the
  value that actually reaches the boundary, whatever alias, branch or helper produced it.
  ``tests/test_review_independence_unknown_provider_2051.py`` exercises them.
* **This module: a deliberately limited static seam lint.** It keeps the runner's own
  resolution sites typed: each call that resolves an executor must be followed by a governed
  check of that value before any launch or persistence step, so the runner returns its typed
  blocked result instead of reaching a boundary refusal. It resolves import and assignment
  aliases, follows the resolved value through later assignments and through functions that
  return it, requires the check to dominate the rest of the function (same or enclosing
  block, with an exiting branch), rejects constant executor or mode arguments, and treats
  any helper that transitively reaches a launch or write as a side effect. It does not model
  data flow through containers, attributes, other modules or runtime dispatch, and it does
  not inventory executor values read back from history or policy fields (``resume_work_units``
  and the boundary checks cover those). New resolution primitives must be added to
  ``RESOLUTION_CALLS``.
"""
from __future__ import annotations

import ast
import functools
from dataclasses import dataclass, field
from pathlib import Path

import phase_loop_runtime
import pytest

SRC = Path(phase_loop_runtime.__file__).parent

# Calls that resolve, re-resolve or override the executor for a run. (The Claude-model
# flip target is only an input to ``resolve_dispatch_decision``, whose result is checked.)
RESOLUTION_CALLS = frozenset({
    "resolve_dispatch_decision", "default_executor_for_work_unit", "resolve_execution_policy",
    "resolve_default_executor",
})
# ``rotation_state.current()``: the rotation's executor pick.
ROTATION_ATTR = ("rotation_state", "current")
# Checked wrappers. Each returns a refusal (the caller must exit on it) ...
BRANCH_CHECKS = frozenset({
    "governed_executor_refusal", "_governed_executor_refused", "_governed_lane_refusal",
    "_lane_wave_governed_refusal",
})
# ... or raises one.
RAISING_CHECKS = frozenset({"require_executor_allowed"})
CHECKS = BRANCH_CHECKS | RAISING_CHECKS
SIDE_EFFECT_CALLS = frozenset({
    "build_host_request", "build_launch_request", "build_launch_spec", "run_artifacts",
    "launch_work_unit_attempt", "place_lane", "launch_jevdrill", "launch_with_spec",
    "execute_lane_waves", "run_phase_worker_pool", "_launch_ready_lane_wave",
    "write_work_unit_state", "append_work_unit_event", "supersede_work_unit_attempt",
    "_write_journal", "allocate_observed_run_tmp", "launch_harness_lane_work_unit",
    "write_tui_handoff", "_write_state_and_handoff", "run_auth_preflight", "_governed_planning_gate",
})
# (module, function) -> why it cannot select a routed executor.
EXEMPT = {
    ("broker.py", "validate_delegation_request"): "delegated children are limited to DELEGATION_CHILD_EXECUTORS (codex, claude)",
}
# The boundaries that refuse a routed executor at runtime, and the module defining each.
BOUNDARIES = {
    ("host_integration.py", "prepare_host_request"),
    ("worker_pool.py", "_run_one"),
    ("launcher.py", "build_launch_spec"),
    ("launcher.py", "launch_with_spec"),
    ("observability.py", "run_artifacts"),
    ("jevdrill_adapter.py", "launch_jevdrill"),
    ("lane_launch.py", "place_lane"),
    ("lane_wave_executor.py", "_write_journal"),
    ("runner.py", "launch_work_unit_attempt"),
}

FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def _raw_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _aliases(tree: ast.AST, known: frozenset[str]) -> dict[str, str]:
    """``from m import x as y`` aliases (any name, so an aliased exception class resolves too)
    and ``y = x`` aliases (any scope) of the names this lint tracks."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                value = node.value
                source = value.id if isinstance(value, ast.Name) else value.attr if isinstance(value, ast.Attribute) else None
                source = aliases.get(source, source)
                if source in known and aliases.get(node.targets[0].id) != source:
                    aliases[node.targets[0].id] = source
                    changed = True
    return aliases


def _direct_nodes(fn: FunctionNode) -> list[ast.AST]:
    """Nodes in ``fn``'s own body, not in nested function definitions. Kept on ``fn``: the
    fixpoints below visit every function on each pass."""
    cached = getattr(fn, "_own_nodes", None)
    if cached is not None:
        return cached
    nodes: list[ast.AST] = []
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        nodes.append(node)
        stack.extend(ast.iter_child_nodes(node))
    fn._own_nodes = nodes
    return nodes


def _names(node: ast.AST | None) -> set[str]:
    if node is None:
        return set()
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _target_names(stmt: ast.stmt) -> set[str]:
    if isinstance(stmt, ast.Assign):
        return set().union(*(_names(t) for t in stmt.targets))
    if isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
        return _names(stmt.target)
    return set()


@dataclass
class _Module:
    name: str
    tree: ast.Module
    aliases: dict[str, str] = field(default_factory=dict)
    parents: dict[ast.AST, ast.AST] = field(default_factory=dict)

    @functools.cached_property
    def functions(self) -> list[FunctionNode]:
        return [node for node in ast.walk(self.tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]

    def canon(self, call: ast.Call) -> str | None:
        raw = _raw_name(call)
        return self.aliases.get(raw, raw)


def _load(sources: dict[str, str]) -> list[_Module]:
    known = RESOLUTION_CALLS | CHECKS | SIDE_EFFECT_CALLS | frozenset(_CATCHES_REFUSAL)
    modules = []
    for name, text in sorted(sources.items()):
        tree = ast.parse(text)
        module = _Module(name, tree, _aliases(tree, known))
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                module.parents[child] = parent
        modules.append(module)
    return modules


def _functions(modules: list[_Module]):
    for module in modules:
        for node in module.functions:
            yield module, node


def _effect_closure(modules: list[_Module]) -> frozenset[str]:
    """Side-effect calls plus every function (by name) that transitively reaches one. A
    helper reaches one through a plain-name call (``helper(...)``) or a listed call; method
    names are not propagated, so ``value.get()`` never inherits another ``get``'s writes."""
    effects = set(SIDE_EFFECT_CALLS)

    def reaches(module: _Module, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        name = module.canon(node)
        return name in SIDE_EFFECT_CALLS or (isinstance(node.func, ast.Name) and name in effects)

    changed = True
    while changed:
        changed = False
        for module, fn in _functions(modules):
            if fn.name in effects or fn.name in CHECKS:
                continue
            if any(reaches(module, n) for n in _direct_nodes(fn)):
                effects.add(fn.name)
                changed = True
    return frozenset(effects)


def _is_effect(module: _Module, call: ast.Call, effects: frozenset[str]) -> bool:
    name = module.canon(call)
    return name in SIDE_EFFECT_CALLS or (isinstance(call.func, ast.Name) and name in effects)


def _is_rotation_pick(call: ast.Call) -> bool:
    func = call.func
    return (isinstance(func, ast.Attribute) and func.attr == ROTATION_ATTR[1]
            and isinstance(func.value, ast.Name) and func.value.id == ROTATION_ATTR[0])


def _enclosing_stmt(module: _Module, node: ast.AST) -> ast.stmt:
    while not isinstance(node, ast.stmt):
        node = module.parents[node]
    return node


def _following(module: _Module, stmt: ast.stmt, fn: FunctionNode):
    """Statements that run after ``stmt`` on every path that stays in the function: later
    siblings in its block, then later siblings of each enclosing statement up to ``fn``."""
    node: ast.AST = stmt
    while node is not fn:
        parent = module.parents[node]
        for field_name in ("body", "orelse", "finalbody", "handlers"):
            block = getattr(parent, field_name, None)
            if isinstance(block, list) and node in block:
                yield from block[block.index(node) + 1:]
                break
        node = parent


def _statement_nodes(stmt: ast.stmt) -> list[ast.AST]:
    """``stmt`` and the nodes inside it, not inside nested function definitions."""
    nodes: list[ast.AST] = []
    stack: list[ast.AST] = [stmt]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        nodes.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return nodes


def _in_order(statements):
    """Statements in execution order on the normal path: a ``try`` or ``with`` body runs
    in sequence, so its statements are visited before what follows it."""
    for stmt in statements:
        yield stmt
        if isinstance(stmt, (ast.Try, ast.With)):
            yield from _in_order(stmt.body)


def _exits(block: list[ast.stmt]) -> bool:
    return bool(block) and isinstance(block[-1], (ast.Return, ast.Raise))


def _refusal_predicate(module: _Module, test: ast.expr) -> ast.Call | None:
    """The check in a supported refusal predicate, ``<check>(...) is not None`` or
    ``(<name> := <check>(...)) is not None``. An inverted (``not``, ``is None``),
    short-circuited (``and``/``or``) or bare truthiness test is not a supported check."""
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.IsNot)
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None):
        return None
    left = test.left.value if isinstance(test.left, ast.NamedExpr) else test.left
    return left if isinstance(left, ast.Call) and module.canon(left) in BRANCH_CHECKS else None


_CATCHES_REFUSAL = {"Exception", "BaseException", "ValueError", "GovernedExecutorRefused"}


def _swallowed(module: _Module, stmt: ast.stmt, fn: FunctionNode, raised: frozenset[str] = frozenset()) -> bool:
    """A raising check (or a refusal branch's terminal ``raise`` of ``raised``) inside a
    ``try`` body whose handler can catch it and then carry on (the handler does not end by
    returning or raising)."""
    node: ast.AST = stmt
    while node is not fn:
        parent = module.parents[node]
        if isinstance(parent, ast.Try) and node in parent.body:
            for handler in parent.handlers:
                names = (set() if handler.type is None
                         else {n.id for n in ast.walk(handler.type) if isinstance(n, ast.Name)}
                         | {n.attr for n in ast.walk(handler.type) if isinstance(n, ast.Attribute)})
                caught = {module.aliases.get(name, name) for name in names}
                if (handler.type is None or caught & (_CATCHES_REFUSAL | raised)) and not _exits(handler.body):
                    return True
        node = parent
    return False


def _check_call(module: _Module, stmt: ast.stmt, fn: FunctionNode) -> ast.Call | None:
    """The governed check ``stmt`` performs, if it is a supported one: an ``if`` on a
    supported refusal predicate whose refusal branch exits, or a raising
    ``require_executor_allowed(...)`` statement that no enclosing handler swallows."""
    if isinstance(stmt, ast.If) and _exits(stmt.body):
        terminal = stmt.body[-1]
        if isinstance(terminal, ast.Raise):
            exc = terminal.exc.func if isinstance(terminal.exc, ast.Call) else terminal.exc
            name = exc.id if isinstance(exc, ast.Name) else exc.attr if isinstance(exc, ast.Attribute) else None
            name = module.aliases.get(name, name) if name else None
            if _swallowed(module, stmt, fn, frozenset({name} if name else ())):
                return None
        return _refusal_predicate(module, stmt.test)
    if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
            and module.canon(stmt.value) in RAISING_CHECKS and not _swallowed(module, stmt, fn)):
        return stmt.value
    return None


def _is_check(module: _Module, node: ast.AST | None) -> bool:
    return isinstance(node, ast.Call) and module.canon(node) in CHECKS


def _argument_problem(call: ast.Call) -> str | None:
    executor = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg in {"executor", "candidate"}), None)
    if executor is None or isinstance(executor, ast.Constant):
        return "checks a constant or missing executor"
    mode = next((k.value for k in call.keywords if k.arg == "run_mode"), None)
    if isinstance(mode, ast.Constant):
        return "checks a constant run mode"
    return None


def _analyse_resolution(module, fn, call, effects, problems, returning, resolution) -> None:
    stmt = _enclosing_stmt(module, call)
    where = f"{module.name}:{fn.name}:{call.lineno}"
    if isinstance(stmt, ast.Return):
        returning.add(fn.name)
        return
    tainted = _target_names(stmt)
    for node in ast.walk(stmt):
        if isinstance(node, ast.NamedExpr):
            tainted |= _names(node.target)
    if not tainted:
        problems.append(f"{where} does not bind the executor it resolves")
        return
    direct_calls = [n for n in _direct_nodes(fn) if isinstance(n, ast.Call)]
    for later in _in_order(_following(module, stmt, fn)):
        check = _check_call(module, later, fn)
        if check is not None:
            argument = check.args[0] if check.args else None
            if not (_names(argument) & tainted):
                tainted |= _target_names(later)
                continue
            if (problem := _argument_problem(check)) is not None:
                problems.append(f"{where} {problem} at {check.lineno}")
                return
            # Checked before another resolver can replace it (a later re-resolution, such
            # as the Claude-model flip, must not stand between a value and its check).
            replaced = sorted(c.lineno for c in direct_calls if call.lineno < c.lineno < check.lineno
                              and (module.canon(c) in resolution or _is_rotation_pick(c)))
            if replaced:
                problems.append(f"{where} is re-resolved at {replaced[0]} before its governed check at {check.lineno}")
                return
            between = sorted(c.lineno for c in direct_calls
                             if call.lineno < c.lineno < check.lineno and _is_effect(module, c, effects))
            if between:
                problems.append(f"{where} reaches a side effect at {between[0]} before the governed check at {check.lineno}")
            return
        returned = next((n for n in _statement_nodes(later) if isinstance(n, ast.Return) and _names(n.value) & tainted), None)
        if returned is not None:
            between = sorted(c.lineno for c in direct_calls
                             if call.lineno < c.lineno < returned.lineno and _is_effect(module, c, effects))
            if between:
                problems.append(f"{where} reaches a side effect at {between[0]} before the resolution is checked or returned")
            else:
                returning.add(fn.name)
            return
        for node in _statement_nodes(later):
            # A check's own result is a refusal, not an executor: it carries no taint.
            if isinstance(node, ast.stmt) and _names(getattr(node, "value", None)) & tainted and not _is_check(module, getattr(node, "value", None)):
                tainted |= _target_names(node)
            if isinstance(node, ast.NamedExpr) and _names(node.value) & tainted and not _is_check(module, node.value):
                tainted |= _names(node.target)
    problems.append(f"{where} resolves an executor with no governed check on it that dominates the rest of the function")


def guard_problems(sources: dict[str, str]) -> list[str]:
    modules = _load(sources)
    return _module_problems(modules, _effect_closure(modules))


def _module_problems(modules: list[_Module], effects: frozenset[str]) -> list[str]:
    resolution = set(RESOLUTION_CALLS)
    while True:
        problems: list[str] = []
        returning: set[str] = set()
        for module, fn in _functions(modules):
            if (module.name, fn.name) in EXEMPT or fn.name in resolution:
                continue
            for node in _direct_nodes(fn):
                if isinstance(node, ast.Call) and (module.canon(node) in resolution or _is_rotation_pick(node)):
                    _analyse_resolution(module, fn, node, effects, problems, returning, resolution)
        if returning <= resolution:
            return problems
        # A function returning an unchecked resolution is itself a resolution source.
        resolution |= returning


def _repo_sources() -> dict[str, str]:
    return {str(path.relative_to(SRC)): path.read_text(encoding="utf-8") for path in sorted(SRC.rglob("*.py"))}


@pytest.fixture(scope="module")
def package() -> tuple[list[_Module], frozenset[str]]:
    """The package's modules and side-effect closure, solved once for this file."""
    modules = _load(_repo_sources())
    return modules, _effect_closure(modules)


def test_every_executor_resolution_reaches_a_governed_check_before_any_side_effect(package):
    problems = _module_problems(*package)
    assert not problems, "\n".join(problems)


def _function(module: str, name: str) -> FunctionNode:
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def test_entry_points_with_a_caller_supplied_executor_check_it_first(package):
    """An executor passed in (direct lanes) or re-selected from history (resume) is
    checked before the first launch or persistence step in that function."""
    modules, effects = package
    runner = next(m for m in modules if m.name == "runner.py")
    for name in ("launch_harness_lane_work_unit", "resume_work_units"):
        fn = next(f for m, f in _functions([runner]) if f.name == name)
        calls = [n for n in _direct_nodes(fn) if isinstance(n, ast.Call)]
        first_check = min(c.lineno for c in calls if runner.canon(c) in CHECKS)
        first_effect = min(c.lineno for c in calls if _is_effect(runner, c, effects))
        assert first_check < first_effect, (name, first_check, first_effect)


def test_every_boundary_refuses_before_it_does_anything_else():
    """Each runtime boundary calls ``require_executor_allowed`` as its first effectful step."""
    for module, name in sorted(BOUNDARIES):
        fn = _function(module, name)
        calls = sorted((n for n in _direct_nodes(fn) if isinstance(n, ast.Call)), key=lambda c: (c.lineno, c.col_offset))
        checks = [c for c in calls if _raw_name(c) in {"require_executor_allowed", "_check_executor"}]
        assert checks, (module, name)
        first = checks[0].lineno
        earlier = [c for c in calls if c.lineno < first and _raw_name(c) not in {"isinstance", "getattr", "LaneLaunchOutcome", "active_run_mode"}]
        assert not earlier, (module, name, [ast.unparse(c) for c in earlier])


def test_every_host_request_validates_the_prepared_executor(package):
    """Every ``build_host_request`` / ``prepare_host_request`` call passes an
    ``executor_check`` (the compatibility helper forwards its caller's); the delegated one
    pins the broker-approved executor (the delegation exemption holds across preparation)."""
    calls = []
    modules, _effects = package
    for module, fn in _functions(modules):
        for node in _direct_nodes(fn):
            if isinstance(node, ast.Call) and _raw_name(node) in {"build_host_request", "prepare_host_request",
                                                                   "preflight_host_executor"}:
                calls.append((Path(module.name).name, fn.name, node))
    assert len(calls) >= 4
    for module, caller, call in calls:
        keywords = {k.arg: k.value for k in call.keywords}
        if (module, caller) == ("jevdrill_adapter.py", "build_jevdrill_request"):
            assert None in keywords, "the compatibility helper forwards its caller's arguments"
            continue
        assert "executor_check" in keywords, (module, caller, call.lineno)
        if any(isinstance(k.value, ast.Constant) and k.value.value == "delegated" for k in call.keywords):
            pin = keywords["executor_check"]
            assert isinstance(pin, ast.Call) and _raw_name(pin) == "pin_executor", (module, call.lineno)
            assert ast.dump(pin.args[0]) == ast.dump(keywords["executor"]), (module, call.lineno)


def test_checked_wrappers_pass_the_candidate_and_the_runs_mode(package):
    """Each wrapper hands its own candidate and a non-constant run mode to the resolver."""
    found = 0
    modules, _effects = package
    for module, fn in _functions(modules):
        if not (isinstance(fn, ast.FunctionDef) and fn.name in {"_governed_executor_refused", "_governed_lane_refusal"}):
            continue
        found += 1
        inner = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and _raw_name(n) == "governed_executor_refusal"]
        assert len(inner) == 1, (module.name, fn.name)
        assert isinstance(inner[0].args[0], ast.Name) and inner[0].args[0].id == fn.args.args[0].arg, (module.name, fn.name)
        mode = next(k.value for k in inner[0].keywords if k.arg == "run_mode")
        assert isinstance(mode, ast.Name), (module.name, fn.name)
    assert found == 2


def test_the_exempt_delegation_route_cannot_select_pi():
    from phase_loop_runtime.broker import DELEGATION_CHILD_EXECUTORS

    assert "pi" not in DELEGATION_CHILD_EXECUTORS
    tree = ast.parse((SRC / "broker.py").read_text(encoding="utf-8"))
    callers = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        and any(isinstance(c, ast.Call) and _raw_name(c) == "resolve_dispatch_decision" for c in ast.walk(node))
    }
    assert callers <= {name for module, name in EXEMPT if module == "broker.py"}, callers


# -- negative and positive fixtures for the lint itself ----------------------------------

_CHECKED = '''
from .capability_registry import resolve_dispatch_decision
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    if (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:
        return refused
    run_artifacts(repo, phase, action, 1, spec)
'''


def _problems(source: str) -> list[str]:
    return guard_problems({"fixture.py": source})


def test_lint_accepts_a_checked_resolution():
    assert _problems(_CHECKED) == []


def test_lint_rejects_an_unchecked_resolution_followed_by_a_write():
    problems = _problems('''
def f(kind):
    executor = default_executor_for_work_unit(kind, scheduler_assigned=True)
    run_artifacts(repo, phase, action, 1, spec)
    governed_executor_refusal(executor, run_mode=run_mode)
''')
    assert problems and "no governed check" in problems[0]


def test_lint_resolves_import_and_assignment_aliases_of_the_selector():
    imported = _problems('''
from .capability_registry import resolve_dispatch_decision as pick
def f():
    decision = pick(action="execute")
    run_artifacts(repo, phase, action, 1, spec)
''')
    assigned = _problems('''
pick = resolve_dispatch_decision
def f():
    decision = pick(action="execute")
    run_artifacts(repo, phase, action, 1, spec)
''')
    assert imported and assigned


def test_lint_accepts_a_check_called_through_an_alias():
    assert _problems('''
from .governed_review import governed_executor_refusal as gate
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    if (refused := gate(decision.selected_executor, run_mode=run_mode)) is not None:
        return refused
    run_artifacts(repo, phase, action, 1, spec)
''') == []


def test_lint_rejects_a_check_on_a_branch_that_does_not_dominate():
    problems = _problems('''
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    if run_mode == "autonomous":
        if (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:
            return refused
    run_artifacts(repo, phase, action, 1, spec)
''')
    assert problems and "dominates" in problems[0]


def test_lint_rejects_a_check_that_does_not_exit():
    assert _problems('''
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    if governed_executor_refusal(decision.selected_executor, run_mode=run_mode) is not None:
        print("refused")
    run_artifacts(repo, phase, action, 1, spec)
''')


def test_lint_rejects_a_write_hidden_in_a_helper_before_the_check():
    problems = _problems('''
def _record(spec):
    return run_artifacts(repo, phase, action, 1, spec)
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    _record(spec)
    if (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:
        return refused
''')
    assert problems and "side effect" in problems[0]


def test_lint_rejects_constant_or_unrelated_arguments():
    constant = _problems('''
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    if (refused := governed_executor_refusal(decision.selected_executor, run_mode="autonomous")) is not None:
        return refused
''')
    unrelated = _problems('''
def f(run_mode, other):
    decision = resolve_dispatch_decision(action="execute")
    if (refused := governed_executor_refusal(other, run_mode=run_mode)) is not None:
        return refused
    run_artifacts(repo, phase, action, 1, spec)
''')
    codex = _problems('''
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    if (refused := governed_executor_refusal("codex", run_mode=run_mode)) is not None:
        return refused
''')
    assert constant and "constant run mode" in constant[0]
    assert unrelated and "dominates" in unrelated[0]
    assert codex


def test_lint_follows_a_resolution_through_assignments_and_returns():
    # The resolved value flows into a later binding; the check on that binding counts.
    assert _problems('''
def f(kind, run_mode):
    seed = default_executor_for_work_unit(kind, scheduler_assigned=True)
    chosen = seed or "codex"
    if (refused := governed_executor_refusal(chosen, run_mode=run_mode)) is not None:
        return refused
''') == []
    # ... but not through another resolver: a seed fed to dispatch is checked first.
    seeded = _problems('''
def f(kind, run_mode):
    seed = default_executor_for_work_unit(kind, scheduler_assigned=True)
    hints = DispatchHints(preferred_executors=(seed,))
    decision = resolve_dispatch_decision(operator=hints)
    if (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:
        return refused
''')
    assert seeded and "re-resolved" in seeded[0]
    # A helper returning a resolution makes its callers resolution sites.
    unchecked_caller = _problems('''
def plan(kind):
    executors = {kind: default_executor_for_work_unit(kind, scheduler_assigned=True)}
    return {"lane_executors": executors}
def f(kind, run_mode):
    planned = plan(kind)
    run_artifacts(repo, phase, action, 1, spec)
''')
    checked_caller = _problems('''
def plan(kind):
    executors = {kind: default_executor_for_work_unit(kind, scheduler_assigned=True)}
    return {"lane_executors": executors}
def f(kind, run_mode):
    planned = plan(kind)
    if (refused := _lane_wave_governed_refusal(planned, run_mode=run_mode)) is not None:
        return refused
    run_artifacts(repo, phase, action, 1, spec)
''')
    assert unchecked_caller and "fixture.py:f:" in unchecked_caller[0]
    assert checked_caller == []


def test_lane_placement_threads_inherit_the_run_mode():
    """Placement workers run in a copy of the submitting context, so the boundary checks in
    those threads see the run's mode (a new thread otherwise starts with no scope)."""
    tree = ast.parse((SRC / "lane_wave_executor.py").read_text(encoding="utf-8"))
    submits = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _raw_name(n) == "submit"]
    assert submits and all(ast.unparse(n.args[0]) == "contextvars.copy_context().run" for n in submits)


# -- r8: only supported, terminating check shapes count ------------------------------------

_DISPATCH_THEN = '''
def f(run_mode, dry_run, fallback):
    decision = resolve_dispatch_decision(action="execute")
{check}
    run_artifacts(repo, phase, action, 1, spec)
'''


@pytest.mark.parametrize("check", [
    # inverted predicates
    "    if (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is None:\n"
    "        return None",
    "    if not governed_executor_refusal(decision.selected_executor, run_mode=run_mode):\n"
    "        return None",
    # short-circuits that can skip the predicate or its branch
    "    if dry_run and (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:\n"
    "        return refused",
    "    if (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) or fallback:\n"
    "        return refused",
    # a refusal branch whose terminal raise is caught while execution continues
    "    try:\n"
    "        if (refusal := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:\n"
    "            raise GovernedExecutorRefused(refusal)\n"
    "    except GovernedExecutorRefused:\n"
    "        pass",
    "    try:\n"
    "        if governed_executor_refusal(decision.selected_executor, run_mode=run_mode) is not None:\n"
    "            raise RuntimeError(\"refused\")\n"
    "    except RuntimeError:\n"
    "        fallback = True",
    # a raising check whose refusal is swallowed
    "    try:\n"
    "        require_executor_allowed(decision.selected_executor, boundary=\"x\", run_mode=run_mode)\n"
    "    except ValueError:\n"
    "        pass",
    "    try:\n"
    "        require_executor_allowed(decision.selected_executor, boundary=\"x\", run_mode=run_mode)\n"
    "    except Exception:\n"
    "        fallback = True",
], ids=["is-None", "not", "and-short-circuit", "or-short-circuit", "caught-terminal-raise",
        "caught-terminal-raise-own-type", "swallowed-ValueError", "swallowed-Exception"])
def test_lint_rejects_inverted_short_circuited_and_swallowed_checks(check):
    assert _problems(_DISPATCH_THEN.format(check=check)), check


@pytest.mark.parametrize("check", [
    "    if governed_executor_refusal(decision.selected_executor, run_mode=run_mode) is not None:\n"
    "        raise RuntimeError(\"refused\")",
    "    require_executor_allowed(decision.selected_executor, boundary=\"x\", run_mode=run_mode)",
    "    try:\n"
    "        require_executor_allowed(decision.selected_executor, boundary=\"x\", run_mode=run_mode)\n"
    "    except ValueError:\n"
    "        raise",
    "    if (refusal := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:\n"
    "        raise GovernedExecutorRefused(refusal)",
    "    try:\n"
    "        if (refusal := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:\n"
    "            raise GovernedExecutorRefused(refusal)\n"
    "    except KeyError:\n"
    "        pass",
], ids=["direct-predicate", "raising", "raising-reraised", "terminal-raise", "terminal-raise-other-handler"])
def test_lint_accepts_the_supported_terminating_checks(check):
    assert _problems(_DISPATCH_THEN.format(check=check)) == [], check


def test_lint_rejects_a_check_that_follows_a_re_resolution():
    """The first selection must be checked before a later resolver (the Claude-model flip's
    re-dispatch) can replace it; a check of the replacement does not cover it."""
    problems = _problems('''
def f(run_mode, flip):
    decision = resolve_dispatch_decision(action="execute")
    if flip:
        decision = resolve_dispatch_decision(action="execute", operator=flip)
        if (refused := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:
            return refused
    policy = resolve_execution_policy(executor=decision.selected_executor)
    if (refused := governed_executor_refusal(policy.executor, run_mode=run_mode)) is not None:
        return refused
    run_artifacts(repo, phase, action, 1, spec)
''')
    assert problems and "re-resolved" in problems[0]


@pytest.mark.parametrize("prelude,handler", [
    ("from .governed_review import GovernedExecutorRefused as Refused\n", "Refused"),
    ("from .governed_review import GovernedExecutorRefused\nRefused = GovernedExecutorRefused\n", "Refused"),
    ("from .errors import Halt as Stop\n", "Stop"),
], ids=["import-alias", "assignment-alias", "aliased-raised-type"])
def test_lint_resolves_exception_aliases_when_a_terminal_raise_is_caught(prelude, handler):
    raised = "Halt" if handler == "Stop" else "GovernedExecutorRefused"
    source = prelude + f'''
def f(run_mode):
    decision = resolve_dispatch_decision(action="execute")
    try:
        if (refusal := governed_executor_refusal(decision.selected_executor, run_mode=run_mode)) is not None:
            raise {raised}(refusal)
    except {handler}:
        pass
    run_artifacts(repo, phase, action, 1, spec)
'''
    assert _problems(source), source
