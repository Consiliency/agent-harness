"""Consiliency/agent-harness#2051: every executor resolution goes through the governed resolver.

Owner decision (2026-12-07): governed runs refuse the Pi executor where it is resolved,
before any launch spec, launch.json, host request, journal or handoff exists. This static
guard finds every call that resolves an executor or lane executor in
``phase_loop_runtime`` and requires the governed resolver to run after it, in the same
function, before any launch or persistence step. A new resolution site fails until it is
routed through the resolver (or added to ``EXEMPT`` with the reason it cannot select Pi).
"""
from __future__ import annotations

import ast
from pathlib import Path

import phase_loop_runtime

SRC = Path(phase_loop_runtime.__file__).parent

# Calls that resolve, re-resolve or override the executor for a run.
RESOLUTION_CALLS = {"resolve_dispatch_decision", "default_executor_for_work_unit", "resolve_execution_policy"}
# ``rotation_state.current()``: the rotation's executor pick.
ROTATION_ATTR = ("rotation_state", "current")
RESOLVER_CALLS = {"governed_executor_refusal", "_governed_executor_refused", "_governed_lane_refusal"}
SIDE_EFFECT_CALLS = {
    "build_host_request", "build_launch_spec", "run_artifacts", "launch_work_unit_attempt",
    "place_lane", "launch_jevdrill", "launch_with_spec", "execute_lane_waves",
    "run_phase_worker_pool", "_launch_ready_lane_wave", "write_work_unit_state",
    "append_work_unit_event", "supersede_work_unit_attempt", "_write_journal",
    "allocate_observed_run_tmp", "launch_harness_lane_work_unit",
}
# (module, function) -> why it cannot select a routed executor.
EXEMPT = {
    ("broker.py", "validate_delegation_request"): "delegated children are limited to DELEGATION_CHILD_EXECUTORS (codex, claude)",
}


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _is_rotation_pick(node: ast.Call) -> bool:
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr == ROTATION_ATTR[1]
            and isinstance(func.value, ast.Name) and func.value.id == ROTATION_ATTR[0])


def _persists_a_selection(node: ast.Call) -> bool:
    """An event built with a ``selected_executor`` records a selection."""
    return _call_name(node) in {"LoopEvent", "WorkUnitEventMetadata"} and any(
        k.arg == "selected_executor" for k in node.keywords)


def _direct_calls(fn: ast.FunctionDef) -> list[ast.Call]:
    """Calls in ``fn``'s own body, not in nested function definitions."""
    calls: list[ast.Call] = []
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            calls.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return calls


def _functions():
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield str(path.relative_to(SRC)), node


def test_every_executor_resolution_reaches_the_governed_resolver_before_any_side_effect():
    problems: list[str] = []
    for module, fn in _functions():
        if module == "capability_registry.py" or (module, fn.name) in EXEMPT:
            continue
        calls = _direct_calls(fn)
        resolutions = [c for c in calls if _call_name(c) in RESOLUTION_CALLS or _is_rotation_pick(c)]
        if not resolutions:
            continue
        resolvers = sorted(c.lineno for c in calls if _call_name(c) in RESOLVER_CALLS)
        effects = sorted(c.lineno for c in calls
                         if _call_name(c) in SIDE_EFFECT_CALLS or _persists_a_selection(c))
        for call in resolutions:
            after = [line for line in resolvers if line > call.lineno]
            if not after:
                problems.append(f"{module}:{fn.name}:{call.lineno} resolves an executor with no governed check after it")
                continue
            between = [line for line in effects if call.lineno < line < after[0]]
            if between:
                problems.append(f"{module}:{fn.name}:{call.lineno} reaches a side effect at {between[0]} "
                                f"before the governed check at {after[0]}")
    assert not problems, "\n".join(problems)


def _named(module: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def test_entry_points_with_a_caller_supplied_executor_check_it_first():
    """An executor passed in (direct lanes) or re-selected from history (resume) is
    checked before the first launch or persistence step in that function."""
    for module, name in (("runner.py", "launch_harness_lane_work_unit"), ("runner.py", "resume_work_units")):
        calls = _direct_calls(_named(module, name))
        first_resolver = min(c.lineno for c in calls if _call_name(c) in RESOLVER_CALLS)
        first_effect = min(c.lineno for c in calls if _call_name(c) in SIDE_EFFECT_CALLS)
        assert first_resolver < first_effect, (module, name, first_resolver, first_effect)


def test_the_exempt_delegation_route_cannot_select_pi():
    from phase_loop_runtime.broker import DELEGATION_CHILD_EXECUTORS

    assert "pi" not in DELEGATION_CHILD_EXECUTORS
    tree = ast.parse((SRC / "broker.py").read_text(encoding="utf-8"))
    callers = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        and any(isinstance(c, ast.Call) and _call_name(c) == "resolve_dispatch_decision" for c in ast.walk(node))
    }
    assert callers <= {name for module, name in EXEMPT if module == "broker.py"}, callers


def test_the_guard_sees_a_resolution_that_skips_the_resolver():
    """Self-check: a resolution followed by a launch-state write and no check is caught."""
    sample = ast.parse(
        "def f(kind):\n"
        "    executor = default_executor_for_work_unit(kind, scheduler_assigned=True)\n"
        "    run_artifacts(repo, phase, action, 1, spec)\n"
        "    governed_executor_refusal(executor, run_mode=run_mode)\n"
    ).body[0]
    calls = _direct_calls(sample)
    resolution = next(c for c in calls if _call_name(c) in RESOLUTION_CALLS)
    resolver = next(c.lineno for c in calls if _call_name(c) in RESOLVER_CALLS)
    effect = next(c.lineno for c in calls if _call_name(c) in SIDE_EFFECT_CALLS)
    assert resolution.lineno < effect < resolver
