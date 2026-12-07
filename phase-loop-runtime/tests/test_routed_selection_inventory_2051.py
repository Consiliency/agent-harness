"""Consiliency/agent-harness#2051: every executor selection reaches the stamped ledger.

A static guard over ``phase_loop_runtime``. It pins the inventory of code sites that
persist or act on an executor selection (event writes carrying ``selected_executor``,
launch-state writes such as ``launch.json`` and work-unit state, and scheduler or
launcher handoffs). A new site fails this test until it is added to the inventory with
the stamped record that covers it. It also checks the single ledger writer stamps every
append, and that the selection is recorded before launch state or a handoff at the
sites that persist a selection before their own event.
"""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import phase_loop_runtime

SRC = Path(phase_loop_runtime.__file__).parent

SELECTION_CALLS = {
    "run_artifacts", "launch_work_unit_attempt", "write_work_unit_state", "launch_with_spec",
    "launch_jevdrill", "place_lane", "run_phase_worker_pool", "execute_lane_waves",
    "_launch_ready_lane_wave", "launch_harness_lane_work_unit", "append_work_unit_event",
}
SELECTION_CTORS = {"LoopEvent", "WorkUnitEventMetadata"}

# (file, enclosing function, kind) -> count. The PR body carries the same inventory with
# the stamped record covering each site.
INVENTORY: Counter = Counter({
    ("cli.py", "_hotfix_command", "LoopEvent(selected_executor=)"): 1,
    ("lane_wave_executor.py", "execute_lane_waves", "run_artifacts"): 1,
    ("maintenance.py", "run_maintenance", "run_artifacts"): 1,
    ("models.py", "to_json", 'dict["selected_executor"]'): 1,
    ("runner.py", "_delegated_child_closeout_result", 'dict["selected_executor"]'): 1,
    ("runner.py", "_executor_closeout_event", "LoopEvent(selected_executor=)"): 1,
    ("runner.py", "launch_delegated_child", "launch_jevdrill"): 1,
    ("runner.py", "launch_delegated_child", "run_artifacts"): 2,
    ("runner.py", "launch_harness_lane_work_unit", "launch_jevdrill"): 1,
    ("runner.py", "launch_harness_lane_work_unit", "launch_work_unit_attempt"): 1,
    ("runner.py", "launch_harness_lane_work_unit", "place_lane"): 1,
    ("runner.py", "launch_harness_lane_work_unit", "run_artifacts"): 1,
    ("runner.py", "launch_harness_lane_work_unit._settle_blocked", "append_work_unit_event"): 1,
    ("runner.py", "launch_harness_lane_work_unit._settle_blocked", "write_work_unit_state"): 1,
    ("runner.py", "_launch_ready_lane_wave", "launch_work_unit_attempt"): 1,
    ("runner.py", "launch_work_unit_attempt", "append_work_unit_event"): 1,
    ("runner.py", "launch_work_unit_attempt", "WorkUnitEventMetadata(selected_executor=)"): 1,
    ("runner.py", "launch_work_unit_attempt", "write_work_unit_state"): 2,
    ("runner.py", "_record_routed_lane_selection", 'dict["selected_executor"]'): 1,
    ("runner.py", "_record_routed_phase_selection", 'dict["selected_executor"]'): 1,
    ("runner.py", "record_work_unit_closeout", "append_work_unit_event"): 1,
    ("runner.py", "record_work_unit_closeout", "write_work_unit_state"): 1,
    ("runner.py", "resume_work_units", "launch_work_unit_attempt"): 1,
    ("runner.py", "run_loop._dispatch_concurrent_wave", "run_phase_worker_pool"): 1,
    ("runner.py", "run_loop._dispatch_phase", "execute_lane_waves"): 2,
    ("runner.py", "run_loop._dispatch_phase", "launch_jevdrill"): 1,
    ("runner.py", "run_loop._dispatch_phase", "_launch_ready_lane_wave"): 1,
    ("runner.py", "run_loop._dispatch_phase", "LoopEvent(selected_executor=)"): 1,
    ("runner.py", "run_loop._dispatch_phase.lane_event", "LoopEvent(selected_executor=)"): 1,
    ("runner.py", "run_loop._dispatch_phase.place_wave_lane", "launch_work_unit_attempt"): 1,
    ("runner.py", "run_loop._dispatch_phase.place_wave_lane", "place_lane"): 1,
    ("runner.py", "run_loop._dispatch_phase.place_wave_lane", "write_work_unit_state"): 1,
    ("runner.py", "run_loop._dispatch_phase.place_wave_lane._mark_reconciliation_required",
     "write_work_unit_state"): 1,
    ("runner.py", "run_loop._dispatch_phase.settle_wave_lane", "write_work_unit_state"): 1,
    ("runner.py", "run_loop._finalize_phase_launch", "LoopEvent(selected_executor=)"): 5,
    ("runner.py", "run_loop._prepare_phase_launch", 'dict["selected_executor"]'): 1,
    ("runner.py", "run_loop._prepare_phase_launch", "launch_work_unit_attempt"): 1,
    ("runner.py", "run_loop._prepare_phase_launch", "LoopEvent(selected_executor=)"): 9,
    ("runner.py", "run_loop._prepare_phase_launch", "run_artifacts"): 2,
    ("runner.py", "supersede_work_unit_attempt", "append_work_unit_event"): 1,
    ("runner.py", "supersede_work_unit_attempt", "write_work_unit_state"): 1,
    ("state_ops.py", "_monitor_status", 'dict["selected_executor"]'): 1,
    ("worker_pool.py", "_run_one", "launch_with_spec"): 1,
})


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _scan() -> list[tuple[str, str, str, int]]:
    rows: list[tuple[str, str, str, int]] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = str(path.relative_to(SRC))
        stack: list[str] = []

        class Visitor(ast.NodeVisitor):
            def visit_FunctionDef(self, node):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Call(self, node):
                name = _call_name(node)
                where = ".".join(stack) or "<module>"
                if name in SELECTION_CTORS and any(k.arg == "selected_executor" for k in node.keywords):
                    rows.append((rel, where, f"{name}(selected_executor=)", node.lineno))
                elif name in SELECTION_CALLS:
                    rows.append((rel, where, name, node.lineno))
                self.generic_visit(node)

            def visit_Dict(self, node):
                if any(isinstance(k, ast.Constant) and k.value == "selected_executor" for k in node.keys):
                    rows.append((rel, ".".join(stack) or "<module>", 'dict["selected_executor"]', node.lineno))
                self.generic_visit(node)

        Visitor().visit(tree)
    return rows


def test_every_executor_selection_site_is_in_the_inventory():
    found = Counter((rel, where, kind) for rel, where, kind, _line in _scan())
    added = found - INVENTORY
    removed = INVENTORY - found
    assert not added, (
        "new executor-selection site(s); record the selection through the stamped ledger "
        f"path before it is persisted or acted on, then add it to INVENTORY: {sorted(added)}"
    )
    assert not removed, f"inventory entries no longer present; update INVENTORY: {sorted(removed)}"


def _function(module: str, qualname: str) -> ast.FunctionDef:
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    parts = qualname.split(".")
    scope: list[ast.AST] = [tree]
    node: ast.AST | None = None
    for part in parts:
        node = next(
            child for parent in scope for child in ast.walk(parent)
            if isinstance(child, ast.FunctionDef) and child.name == part
        )
        scope = [node]
    assert isinstance(node, ast.FunctionDef)
    return node


def _call_lines(fn: ast.FunctionDef, name: str) -> list[int]:
    return sorted(n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call) and _call_name(n) == name)


def test_the_ledger_has_one_writer_and_it_stamps():
    events = _function("events.py", "append_payload")
    assert _call_lines(events, "_with_routed_provider_marker"), "append_payload must stamp"
    writers = [
        (str(path.relative_to(SRC)), node.lineno)
        for path in sorted(SRC.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and _call_name(node) == "_append_jsonl"
    ]
    assert writers == [("events.py", _call_lines(events, "_append_jsonl")[0])]


def test_selection_is_recorded_before_launch_state_or_handoff():
    prepare = _function("runner.py", "run_loop._prepare_phase_launch")
    (record,) = _call_lines(prepare, "_record_routed_phase_selection")
    assert all(record < line for line in _call_lines(prepare, "run_artifacts"))

    direct = _function("runner.py", "launch_harness_lane_work_unit")
    first_record = min(_call_lines(direct, "_record_lane_selection_once"))
    later = [*_call_lines(direct, "run_artifacts"), *_call_lines(direct, "launch_work_unit_attempt"),
             *_call_lines(direct, "place_lane"), *_call_lines(direct, "launch_jevdrill")]
    assert later and all(first_record < line for line in later)

    attempt = _function("runner.py", "launch_work_unit_attempt")
    (record,) = _call_lines(attempt, "_record_routed_lane_selection")
    assert all(record < line for line in _call_lines(attempt, "write_work_unit_state"))
