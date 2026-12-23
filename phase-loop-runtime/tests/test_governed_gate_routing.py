"""The planning, closeout and train-delta gates reach the authorized review round.

``run_loop`` and the train coordinator run for real. The round itself, the launcher and
the provider entry points are replaced, so no reviewer or executor starts.
"""
from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from governed_round_fixtures import (
    ALL_VENDORS,
    approve_fixture_plan,
    git,
    ignore_runtime_state,
    synthetic_round_patches,
)

from phase_loop_runtime import governed_review as gr
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import review_rounds as rr
from phase_loop_runtime import runner
from phase_loop_runtime import train_runner as tr
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.governed_premerge import LoopResult, run_governed_premerge_loop
from phase_loop_runtime.launcher import LaunchResult


def _never(*_args, **_kwargs):
    raise AssertionError("must not be reached")


@pytest.fixture(autouse=True)
def _no_provider(monkeypatch):
    for name in ("invoke_board", "invoke_panel"):
        monkeypatch.setattr(pi, name, _never)


class Rounds:
    """Stands in for ``run_review_round`` and records every bound request."""

    def __init__(self, reason=None):
        self.reason, self.requests, self.kwargs = reason, [], []

    def __call__(self, request, **kwargs):
        self.requests.append(request)
        self.kwargs.append(kwargs)
        if self.reason is None:
            return gr.GateResult(ran=True, promoted=True)
        return gr.governed_hold(self.reason, "synthetic hold")


@pytest.fixture
def phase(tmp_path, monkeypatch):
    from test_host_integration_runner import _phase

    repo, roadmap, plan = _phase(tmp_path, monkeypatch)
    launched = []

    def launch(spec, **kwargs):
        launched.append(spec.executor)
        return LaunchResult(command=list(spec.command), returncode=0, executor=spec.executor,
                            output="", dry_run=bool(kwargs.get("dry_run")))

    monkeypatch.setattr(runner, "launch_with_spec", launch)
    return SimpleNamespace(repo=repo, roadmap=roadmap, plan=plan, launched=launched)


def _loop(phase, **options):
    return runner.run_loop(phase.repo, phase.roadmap, phase="RUNNER", executor="codex",
                           **{"run_mode": "governed", **options})


def _use(monkeypatch, rounds):
    monkeypatch.setattr(runner, "run_review_round", rounds)
    return rounds


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _planning_holds(phase):
    return [event for event in read_events(phase.repo) if "governed_planning" in (event.get("metadata") or {})]


def _event(phase, status, **metadata):
    from phase_loop_test_utils import provenanced_event

    append_event(phase.repo, replace(
        provenanced_event(phase.repo, phase.roadmap, "RUNNER", status, action="run"), metadata=metadata,
    ))


# --- which executions are reviewed ---------------------------------------------------------


@pytest.mark.parametrize("route", ["first execution", "current plan", "explicit execute"])
def test_every_first_execution_route_is_reviewed_once(phase, monkeypatch, route):
    rounds = _use(monkeypatch, Rounds())
    options = {}
    if route == "current plan":
        _event(phase, "planned")
    elif route == "explicit execute":
        options["product_action_override"] = "execute"
    _loop(phase, **options)
    (request,) = rounds.requests
    assert isinstance(request, rr.PlanReview)
    assert (request.phase, request.expected_sha256) == ("RUNNER", _digest(phase.plan))
    assert phase.launched == ["codex"]
    assert rounds.kwargs[0]["run_mode"] == "governed"
    assert rounds.kwargs[0]["artifact"] == phase.plan.read_bytes().decode()


@pytest.mark.parametrize("route", ["first execution", "current plan", "explicit execute"])
def test_a_held_plan_never_launches(phase, monkeypatch, route):
    _use(monkeypatch, Rounds("governed_tier_lineup_unavailable"))
    options = {}
    if route == "current plan":
        _event(phase, "planned")
    elif route == "explicit execute":
        options["product_action_override"] = "execute"
    snapshot, _results = _loop(phase, **options)
    assert phase.launched == [] and snapshot.phases["RUNNER"] == "blocked"
    (event,) = _planning_holds(phase)
    assert event["metadata"]["governed_planning"]["reason"] == "governed_tier_lineup_unavailable"
    assert event["blocker"]["human_required"] is False
    assert not runner._phase_already_dispatched(phase.repo, "RUNNER"), "a held plan never executed"


def test_autonomous_mode_reviews_nothing(phase, monkeypatch):
    _use(monkeypatch, _never)
    monkeypatch.setattr(runner, "_planning_review_needed", _never)
    _loop(phase, run_mode="autonomous")
    assert phase.launched == ["codex"]


def test_a_governed_dry_run_reviews_nothing_and_is_no_dispatch(phase, monkeypatch):
    _use(monkeypatch, _never)
    _loop(phase, dry_run=True)
    assert not runner._phase_already_dispatched(phase.repo, "RUNNER")
    rounds = _use(monkeypatch, Rounds())
    _loop(phase)
    assert len(rounds.requests) == 1, "the first real execution is still reviewed"


def test_a_real_launch_is_a_dispatch(phase, monkeypatch):
    _use(monkeypatch, Rounds())
    _loop(phase)
    assert phase.launched == ["codex"]
    launches = [e for e in read_events(phase.repo) if (e.get("metadata") or {}).get("launch")]
    assert launches and {e["action"] for e in launches} == {"run"}, "the verb is not at the top level"
    assert runner._phase_already_dispatched(phase.repo, "RUNNER")


def test_a_work_unit_is_reviewed_before_it_launches(phase, monkeypatch):
    from phase_loop_runtime.models import WorkUnitIdentity

    identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
    monkeypatch.setattr(runner, "select_next_work_unit",
                        lambda *_a, **_k: SimpleNamespace(identity=identity, policy={}))
    monkeypatch.setattr(runner, "launch_work_unit_attempt", _never)
    rounds = _use(monkeypatch, Rounds("governed_dissent_standing"))
    snapshot, _results = _loop(phase, work_unit_mode=True)
    assert len(rounds.requests) == 1 and snapshot.phases["RUNNER"] == "blocked"


def test_a_governed_repair_checks_the_plan_before_launch(phase, monkeypatch):
    rounds = _use(monkeypatch, Rounds("governed_dissent_standing"))
    monkeypatch.setattr(runner, "_recover_verified_dirty_closeout", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "repair_precondition_for_snapshot", lambda *_a: {"status": "retry"})
    monkeypatch.setattr(runner, "_build_repair_context", lambda *_a: ({"reason": "retry"}, []))
    _loop(phase, product_action_override="repair")
    assert len(rounds.requests) == 1 and phase.launched == []
    assert _planning_holds(phase)[-1]["metadata"]["governed_planning"]["reason"] == "governed_dissent_standing"


@pytest.mark.parametrize("kind", ["lane_execute", "repair"])
def test_governed_resume_needs_approval_before_superseding(phase, monkeypatch, kind):
    from phase_loop_runtime.models import WorkUnitIdentity
    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = phase.repo, phase.roadmap, phase.plan
    identity = WorkUnitIdentity(phase="RUNNER", kind=kind, lane_id="SL-0", attempt=1)
    first = runner.launch_work_unit_attempt(repo, roadmap, plan, identity, policy={"executor": "codex"}, artifacts={})
    runner.write_work_unit_state(repo, replace(first, status="blocked"), roadmap=roadmap, plan=plan,
                                 stamp_provenance=False)
    before = load_work_unit_state(repo, roadmap=roadmap)
    with pytest.raises(rr.ReviewHold) as refused:
        runner.resume_work_units(repo, roadmap, plan, "RUNNER", run_mode="governed")
    assert refused.value.result.reason == "governed_review_record_unavailable"
    assert load_work_unit_state(repo, roadmap=roadmap) == before
    approve_fixture_plan(repo, roadmap, plan, monkeypatch)
    retry = runner.resume_work_units(repo, roadmap, plan, "RUNNER", run_mode="governed")
    assert retry.identity.attempt == 2


def _settled(placement=None, **lanes):
    """The metadata of a concurrent wave's settled event: its lane journal."""
    placed = {"placement": placement} if placement is not None else {}
    return {"lane_scheduler": {
        "reason": "synthetic", "attempt": "a", "plan_identity": "p", "head": "h",
        "lanes": {lane_id: {"status": status, **placed} for lane_id, status in lanes.items()},
    }}


@pytest.mark.parametrize("event, dispatched", [
    # Live events: the run's verb is at the top level, the launched verb in the metadata.
    ({"action": "run", "metadata": {"launch": {"returncode": 0},
                                    "launch_request": {"action": "execute"}}}, True),
    ({"action": "run", "metadata": {"launch": {"returncode": 0},
                                    "dispatch_decision": {"action": "repair"}}}, True),
    ({"action": "run", "metadata": {"launch": {"returncode": 0},
                                    "launch_request": {"action": "plan"}}}, False),
    ({"action": "execute", "metadata": {"launch": {"returncode": 0},
                                        "launch_request": {"action": "plan"}}}, False),
    ({"action": "run", "metadata": {"launch": {"dry_run": True},
                                    "launch_request": {"action": "execute"}}}, False),
    ({"action": "run", "metadata": {"launch": {"available": False},
                                    "launch_request": {"action": "execute"}}}, False),
    ({"action": "run", "metadata": {"launch": {"returncode": 0}, "dry_run_only": True,
                                    "launch_request": {"action": "execute"}}}, False),
    ({"action": "execute", "metadata": {"governed_planning": {"reason": "held"}}}, False),
    ({"action": "execute", "metadata": {"dispatch_decision": {"action": "execute"}}}, False),
    ({"action": "run", "metadata": {"work_unit_mode": True,
                                    "latest_work_unit": {"status": "running"}}}, True),
    ({"action": "run", "metadata": {"lane_scheduler": {"launched_work_units": ["SL-0"]}}}, True),
    ({"action": "run", "metadata": {"lane_scheduler": {"launched_work_units": ["SL-0"],
                                                       "dry_run": True}}}, False),
    # A work unit records its own dry run in its policy.
    ({"action": "run", "metadata": {"work_unit_mode": True, "latest_work_unit": {
        "status": "running", "policy": {"source": "work_unit_mode", "dry_run": True}}}}, False),
    ({"action": "run", "metadata": {"work_unit_mode": True, "latest_work_unit": {
        "status": "running", "policy": {"source": "work_unit_mode", "dry_run": False}}}}, True),
    ({"action": "run", "metadata": {"lane_scheduler": {"launched_work_units": [
        {"identity": {"lane_id": "SL-0"}, "status": "preview"}]}}}, False),
    ({"action": "run", "metadata": {"lane_scheduler": {"launched_work_units": [
        {"status": "running", "policy": {"dry_run": False}}]}}}, True),
    # A concurrent lane's own event is written before the wave's last stop check.
    ({"action": "run", "metadata": {"lane_scheduler": {
        "lane_id": "SL-0", "attempt": "a", "plan_identity": "p", "max_workers": 2}}}, False),
    ({"action": "run", "metadata": {"lane_scheduler": {"reason": "capacity", "lane_id": None}}}, False),
    # The wave's settled event says what became of each lane.
    ({"action": "run", "metadata": _settled(SL0="cancelled_before_launch", SL1="cancelled_before_launch")}, False),
    ({"action": "run", "metadata": _settled(SL0="prepared")}, False),
    ({"action": "run", "metadata": _settled(SL0="complete", SL1="cancelled_before_launch")}, True),
    ({"action": "run", "metadata": _settled(SL0="running")}, True),
    ({"action": "run", "metadata": _settled(SL0="transport_intent")}, True),
    ({"action": "run", "metadata": _settled(SL0="blocked")}, True),
    ({"action": "run", "metadata": _settled({"status": "refused"}, SL0="blocked")}, False),
    ({"action": "run", "metadata": _settled({"status": "failed", "reason": "failed_to_start"}, SL0="blocked")}, False),
    ({"action": "run", "metadata": _settled({"status": "failed", "reason": "timed_out"}, SL0="blocked")}, True),
    ({"action": "run", "metadata": _settled({"status": "uncertain"}, SL0="running")}, True),
    # Legacy events carry no metadata.
    ({"action": "execute"}, True),
    ({"action": "repair", "metadata": {}}, True),
    ({"action": "run"}, False),
    ({"action": "plan", "metadata": None}, False),
])
def test_execution_dispatches_are_recognised_from_real_and_legacy_events(event, dispatched):
    assert runner._is_execution_dispatch(event) is dispatched


@pytest.mark.parametrize("dry_run", [True, False])
def test_only_a_real_work_unit_run_is_a_dispatch(phase, monkeypatch, dry_run):
    from phase_loop_runtime.models import WorkUnitIdentity

    identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
    monkeypatch.setattr(runner, "select_next_work_unit",
                        lambda *_a, **_k: SimpleNamespace(identity=identity, policy={}))
    rounds = _use(monkeypatch, Rounds())
    _loop(phase, work_unit_mode=True, dry_run=dry_run)
    (unit,) = [e["metadata"]["latest_work_unit"] for e in read_events(phase.repo)
               if (e.get("metadata") or {}).get("latest_work_unit")]
    assert (unit["status"], unit["policy"]["dry_run"]) == ("running", dry_run)
    assert len(rounds.requests) == (0 if dry_run else 1)
    assert runner._phase_already_dispatched(phase.repo, "RUNNER") is not dry_run


def _lane_wave(tmp_path, monkeypatch, body, *, placement):
    """A governed concurrent lane wave through the real run loop and lane executor."""
    from phase_loop_runtime import lane_capacity, lane_launch
    from phase_loop_runtime.models import PromptBundle
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan
    from test_lane_wave_placement import _make_spec

    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))
    repo = make_repo(tmp_path / "wave")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    commit_fixture_paths(repo, "fixture", write_phase_plan(repo, "RUNNER", roadmap, body=body))
    monkeypatch.setattr(runner, "build_prompt",
                        lambda *_a, **_k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "build_launch_spec", lambda request: _make_spec(request.repo, request.executor))
    monkeypatch.setattr(runner, "launch_with_spec", _never)
    monkeypatch.setattr(lane_capacity, "memory_capacity", lambda requested, budget: lane_capacity.LaneCapacity(
        ceiling=requested, effective=2, reason="ok", budget_bytes=budget))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **_k: placement)
    _use(monkeypatch, Rounds())

    def run():
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", run_mode="governed",
                        lane_scheduler_mode="concurrent", max_parallel_lanes=2)
        return repo, [e["metadata"]["lane_scheduler"] for e in read_events(repo)
                      if (e.get("metadata") or {}).get("lane_scheduler")]

    return run


def test_a_plan_changed_during_wave_preparation_holds_without_serial_fallback(tmp_path, monkeypatch):
    from test_phase_loop_wave_runner import _concurrent_wave_body

    run = _lane_wave(tmp_path, monkeypatch, _concurrent_wave_body(), placement="disabled")
    build = runner.build_launch_spec

    def change_lane_plan(request):
        if request.harness_lane_assignment is not None:
            request.plan.write_text(request.plan.read_text() + "\nchanged while preparing the wave\n")
        return build(request)

    monkeypatch.setattr(runner, "build_launch_spec", change_lane_plan)
    repo, _ = run()
    holds = [e["metadata"]["governed_planning"] for e in read_events(repo)
             if "governed_planning" in (e.get("metadata") or {})]
    assert [hold["reason"] for hold in holds] == ["governed_plan_changed"]


@pytest.mark.parametrize("failure", ["journal", "event"])
def test_a_lane_wave_that_fails_to_record_intent_is_no_dispatch(tmp_path, monkeypatch, failure):
    from phase_loop_runtime import lane_wave_executor
    from test_phase_loop_wave_runner import _concurrent_wave_body

    run = _lane_wave(tmp_path, monkeypatch, _concurrent_wave_body(), placement="disabled")
    write = lane_wave_executor._write_journal

    def fail_at_intent(path, journal):
        if any(lane["status"] == "running" for lane in journal["lanes"].values()):
            raise OSError("synthetic journal failure")
        return write(path, journal)

    def fail_at_event(repo, event):
        if "lane_id" in (event.metadata or {}).get("lane_scheduler", {}):
            raise OSError("synthetic event failure")
        return append_event(repo, event)

    if failure == "journal":
        monkeypatch.setattr(lane_wave_executor, "_write_journal", fail_at_intent)
    else:
        monkeypatch.setattr(runner, "append_event", fail_at_event)
    repo, events = run()
    settled = events[-1]
    assert settled["reason"] == "lane_recovery_required"
    assert {lane["status"] for lane in settled["lanes"].values()} == {"running"}
    assert all(lane["launch_attempted"] is False for lane in settled["lanes"].values())
    assert not runner._phase_already_dispatched(repo, "RUNNER")


def test_a_lane_wave_cancelled_after_its_lane_events_is_no_dispatch(tmp_path, monkeypatch):
    from phase_loop_runtime import lane_wave_executor
    from test_phase_loop_wave_runner import _concurrent_wave_body

    run = _lane_wave(tmp_path, monkeypatch, _concurrent_wave_body(), placement="disabled")
    checks = iter([False, True])  # clear before the lane events, stopped after them
    monkeypatch.setattr(lane_wave_executor, "stop_requested", lambda _repo: next(checks))
    repo, events = run()
    assert [event["lane_id"] for event in events if "lane_id" in event] == ["SL-0", "SL-1"]
    settled = events[-1]
    assert settled["reason"] == "operator_halt"
    assert {lane["status"] for lane in settled["lanes"].values()} == {"cancelled_before_launch"}
    assert not runner._phase_already_dispatched(repo, "RUNNER")


@pytest.mark.parametrize("status, dispatched", [("refused", False), ("uncertain", True)])
def test_a_placed_lane_is_a_dispatch_once_its_worker_may_have_started(
    tmp_path, monkeypatch, status, dispatched,
):
    from phase_loop_runtime import lane_launch
    from test_lane_wave_placement import _single_writer_body

    run = _lane_wave(tmp_path, monkeypatch, _single_writer_body(), placement="enabled")
    monkeypatch.setattr(lane_launch, "place_lane", lambda _unit, executor, **_k: lane_launch.LaneLaunchOutcome(
        status=status, route="laneexec", code="synthetic", reason="synthetic", executor=executor,
        released=status == "refused"))
    repo, events = run()
    assert [event["lane_id"] for event in events if "lane_id" in event] == ["SL-0"]
    assert events[-1]["lanes"]["SL-0"]["placement"]["status"] == status
    assert runner._phase_already_dispatched(repo, "RUNNER") is dispatched


# --- which plan is executed -----------------------------------------------------------------------


def _dispatched(phase):
    _event(phase, "blocked", launch={"returncode": 1}, launch_request={"action": "execute"})


@pytest.mark.parametrize("approved, needed", [("same", False), ("other", True), (None, True)])
def test_a_later_attempt_needs_a_matching_approval(phase, monkeypatch, approved, needed):
    _dispatched(phase)
    digest = _digest(phase.plan)
    recorded = {"same": digest, "other": "0" * 64, None: None}[approved]
    monkeypatch.setattr(runner, "approved_plan_sha256", lambda *_a: recorded)
    found = runner._planning_review_needed(phase.repo, phase.roadmap, "RUNNER", phase.plan)
    assert found == (needed, digest)


def test_a_dispatch_without_a_plan_or_approval_cannot_skip_review(phase, monkeypatch):
    _dispatched(phase)
    monkeypatch.setattr(runner, "approved_plan_sha256", lambda *_a: None)
    assert runner._planning_review_needed(phase.repo, phase.roadmap, "RUNNER", None) == (True, None)


def test_an_unreadable_approval_record_is_reviewed_again(phase, monkeypatch):
    def unreadable(*_args):
        raise rr.ReviewHold(gr.governed_hold("governed_review_record_unavailable", "corrupt"))

    _dispatched(phase)
    monkeypatch.setattr(runner, "approved_plan_sha256", unreadable)
    assert runner._planning_review_needed(phase.repo, phase.roadmap, "RUNNER", phase.plan) == (
        True, _digest(phase.plan))


def test_a_plan_swapped_after_its_approval_is_not_executed(phase, monkeypatch):
    _use(monkeypatch, Rounds())
    real_build = runner.build_launch_spec

    def swapping(request):
        phase.plan.write_text(phase.plan.read_text() + "\nunreviewed step\n")
        return real_build(request)

    monkeypatch.setattr(runner, "build_launch_spec", swapping)
    snapshot, _results = _loop(phase)
    assert phase.launched == [] and snapshot.phases["RUNNER"] == "blocked"
    (event,) = _planning_holds(phase)
    assert event["metadata"]["governed_planning"]["reason"] == "governed_plan_changed"


class PlanReplacer:
    """A host integration with optional substitutions during preparation."""

    def __init__(self, plan=..., *, preflight=False, **changes):
        self.changes, self.launched = changes, []
        if plan is not ...:
            self.changes["plan"] = plan
        if preflight:
            self.preflight_executor = lambda *, mode, dry_run, **kwargs: kwargs["executor"]

    def prepare(self, *, mode, dry_run, **kwargs):
        return {**kwargs, **self.changes}

    def launch(self, launch, spec, **kwargs):
        self.launched.append(spec)
        return launch(spec, **kwargs)

    def record_acceptance_outcome(self, *_args, **_kwargs):
        pass


def _other_plan(phase, tmp_path, kind):
    if kind == "none":
        return None
    other = tmp_path / "other-plan.md"
    other.write_bytes(phase.plan.read_bytes() + (b"" if kind == "same bytes" else b"\nunreviewed step\n"))
    return other


@pytest.mark.parametrize("preflight", [False, True])
@pytest.mark.parametrize("kind", ["other bytes", "same bytes", "none"])
def test_a_host_that_changes_only_the_plan_path_never_launches(phase, monkeypatch, tmp_path, kind, preflight):
    rounds = _use(monkeypatch, Rounds())
    monkeypatch.setattr(runner, "build_launch_spec", _never)
    host = PlanReplacer(_other_plan(phase, tmp_path, kind), preflight=preflight)
    snapshot, results = _loop(phase, jevdrill_adapter=host)
    assert results == [] and phase.launched == [] and host.launched == []
    assert snapshot.phases["RUNNER"] == "blocked"
    (event,) = _planning_holds(phase)
    assert event["metadata"]["governed_planning"]["reason"] == "governed_plan_changed"
    # A host with a preflight is reviewed before it prepares; otherwise no review is spent.
    assert len(rounds.requests) == int(preflight)
    assert not runner._phase_already_dispatched(phase.repo, "RUNNER")


@pytest.mark.parametrize("field", ["repo", "action"])
def test_a_governed_host_cannot_redirect_a_phase_dispatch(phase, monkeypatch, tmp_path, field):
    _use(monkeypatch, _never)
    host = PlanReplacer(repo=tmp_path) if field == "repo" else PlanReplacer(action="execute")
    options = {} if field == "repo" else {"product_action_override": "review"}
    snapshot, results = _loop(phase, jevdrill_adapter=host, **options)
    assert snapshot.phases["RUNNER"] == "blocked"
    assert results == phase.launched == host.launched == []
    (event,) = _planning_holds(phase)
    assert event["metadata"]["governed_planning"]["reason"] == "governed_plan_changed"


@pytest.mark.parametrize("preflight", [False, True])
def test_a_host_that_keeps_the_plan_launches_it(phase, monkeypatch, preflight):
    rounds = _use(monkeypatch, Rounds())
    _loop(phase, jevdrill_adapter=PlanReplacer(preflight=preflight))
    assert len(rounds.requests) == 1 and phase.launched == ["codex"]


def test_an_autonomous_host_may_still_choose_the_plan(phase, monkeypatch, tmp_path):
    _use(monkeypatch, _never)
    built = []
    real_build = runner.build_launch_spec
    monkeypatch.setattr(runner, "build_launch_spec",
                        lambda request: built.append(request.plan) or real_build(request))
    other = _other_plan(phase, tmp_path, "same bytes")
    _loop(phase, run_mode="autonomous", jevdrill_adapter=PlanReplacer(other))
    assert built == [other] and phase.launched == ["codex"]


# --- routes that cannot run the planning gate: direct lanes and delegated children ----------


@pytest.fixture
def direct(phase, monkeypatch):
    """Launch a lane or a delegated child directly. Neither may start a review."""
    from phase_loop_runtime.models import DelegationBudget, DelegationRequest, HarnessLaneAssignment

    _use(monkeypatch, _never)
    monkeypatch.setattr(runner, "_parsed_child_automation", lambda *_a, **_k: {})

    def launch(route, *, action="execute", **options):
        options = {"dry_run": False, "run_mode": "governed", **options}
        common = dict(repo=phase.repo, roadmap=phase.roadmap, plan=phase.plan)
        if route == "lane":
            return runner.launch_harness_lane_work_unit(**common, executor="codex", action=action, assignment=(
                HarnessLaneAssignment(
                    phase="RUNNER", lane_id="SL-0", owned_files=("notes.md",),
                    work_unit_kind="lane_review" if action == "review" else "lane_execute",
                )), **options)
        return runner.launch_delegated_child(**common, parent_phase="RUNNER", parent_action="execute", request=(
            DelegationRequest(
                request_id="child-1", product_action=action, target_executor="codex", reason="synthetic",
                owned_files=("notes.md",), expected_output="synthetic", budget=DelegationBudget(max_seconds=60),
            )), **options)

    return launch


def _assert_held(phase, route, out, reason, *, recorded=False):
    from phase_loop_runtime.state import load_work_unit_state

    assert phase.launched == [] and out["result"] is None
    assert out["governed_planning"]["reason"] == reason
    blocker = out["terminal_summary"]["terminal_blocker"]
    assert (blocker["blocker_class"], blocker["human_required"]) == ("review_gate_block", False)
    assert reason in blocker["blocker_summary"]
    if route == "lane":
        assert (out["placement"]["status"], out["placement"]["code"]) == ("refused", reason)
        assert out["state"] is None
    else:
        closeout = out["launch_metadata"]["parent_child"]["child_closeout_result"]
        status, reduced = runner._delegated_child_status_and_blocker(closeout)
        assert (status, reduced["blocker_class"]) == ("blocked", "review_gate_block")
    assert load_work_unit_state(phase.repo, roadmap=phase.roadmap) == {}
    assert bool(list((phase.repo / ".phase-loop").rglob("launch.json"))) is recorded


ROUTES = pytest.mark.parametrize("route", ["lane", "child"])


@ROUTES
@pytest.mark.parametrize("mode", ["explicit", "environment", "enclosing run"])
def test_a_governed_direct_launch_without_an_approval_is_held(phase, direct, monkeypatch, route, mode):
    _dispatched(phase)  # an earlier dispatch is no approval
    monkeypatch.delenv("PHASE_LOOP_RUN_MODE", raising=False)
    if mode == "explicit":
        out = direct(route)
    elif mode == "environment":
        monkeypatch.setenv("PHASE_LOOP_RUN_MODE", "governed")
        out = direct(route, run_mode=None)
    else:
        with gr.run_mode_scope("governed"):
            out = direct(route, run_mode=None)
    _assert_held(phase, route, out, "governed_review_record_unavailable")


@ROUTES
@pytest.mark.parametrize("action", ["execute", "repair"])
def test_a_governed_direct_launch_of_a_changed_plan_is_held(phase, direct, monkeypatch, route, action):
    approve_fixture_plan(phase.repo, phase.roadmap, phase.plan, monkeypatch)
    phase.plan.write_text(phase.plan.read_text() + "\nunreviewed step\n")
    _assert_held(phase, route, direct(route, action=action), "governed_plan_changed")


@ROUTES
def test_a_governed_direct_launch_of_the_approved_plan_runs_without_a_review(phase, direct, monkeypatch, route):
    approve_fixture_plan(phase.repo, phase.roadmap, phase.plan, monkeypatch)
    out = direct(route)
    assert phase.launched == ["codex"] and "governed_planning" not in out


@ROUTES
@pytest.mark.parametrize("field", ["repo", "action"])
def test_a_governed_host_cannot_redirect_a_direct_dispatch(phase, direct, tmp_path, route, field):
    host = PlanReplacer(repo=tmp_path) if field == "repo" else PlanReplacer(action="execute")
    out = direct(route, action="execute" if field == "repo" else "review", jevdrill_adapter=host)
    assert host.launched == []
    _assert_held(phase, route, out, "governed_plan_changed")


@ROUTES
@pytest.mark.parametrize("kind", ["other bytes", "same bytes", "none"])
def test_a_host_may_not_replace_the_approved_plan_of_a_direct_launch(
    phase, direct, monkeypatch, tmp_path, route, kind,
):
    approve_fixture_plan(phase.repo, phase.roadmap, phase.plan, monkeypatch)
    host = PlanReplacer(_other_plan(phase, tmp_path, kind))
    out = direct(route, jevdrill_adapter=host)
    assert host.launched == []
    _assert_held(phase, route, out, "governed_plan_changed")


@pytest.mark.parametrize("route, step", [("lane", "_next_work_unit_attempt"), ("child", "run_auth_preflight")])
def test_a_plan_changed_while_a_direct_launch_is_prepared_is_held(phase, direct, monkeypatch, route, step):
    approve_fixture_plan(phase.repo, phase.roadmap, phase.plan, monkeypatch)
    real = getattr(runner, step)

    def swapping(*args, **kwargs):
        phase.plan.write_text(phase.plan.read_text() + "\nunreviewed step\n")
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, step, swapping)
    _assert_held(phase, route, direct(route), "governed_plan_changed", recorded=True)


@ROUTES
@pytest.mark.parametrize("options", [
    {"run_mode": "autonomous"}, {"dry_run": True}, {"action": "review"},
], ids=["autonomous", "dry run", "review action"])
def test_a_direct_launch_that_executes_no_governed_plan_needs_no_approval(
    phase, direct, monkeypatch, route, options,
):
    monkeypatch.setenv("PHASE_LOOP_RUN_MODE", "governed")  # an explicit mode wins
    monkeypatch.setattr(runner, "approved_plan_sha256", _never)
    out = direct(route, **options)
    assert phase.launched == ["codex"] and "governed_planning" not in out


def test_a_delegated_child_rejects_an_unknown_run_mode(direct):
    with pytest.raises(ValueError, match="invalid run mode"):
        direct("child", run_mode="supervised")


def test_a_run_reports_its_held_child_with_the_typed_reason(phase, monkeypatch):
    """The child inherits the governed run. The parent's own review is synthetic here and
    records no approval, so its execute child is held and the parent says why."""
    from phase_loop_test_utils import build_fake_delegation_request

    _use(monkeypatch, Rounds())
    request = build_fake_delegation_request(
        request_id="child-1", target_executor="codex", product_action="execute")
    monkeypatch.setattr(runner, "_parsed_child_automation", lambda *_a, **_k: {
        "automation_status": "delegated", "delegation_request": request})
    snapshot, _results = _loop(phase)
    assert phase.launched == ["codex"], "only the parent launched"
    assert snapshot.phases["RUNNER"] == "blocked"
    event = [e for e in read_events(phase.repo) if (e.get("metadata") or {}).get("child_automation")][-1]
    child = event["metadata"]["child_automation"]["delegated_child"]
    assert child["governed_planning"]["reason"] == "governed_review_record_unavailable"
    assert event["blocker"]["blocker_class"] == "review_gate_block"
    assert "governed_review_record_unavailable" in event["blocker"]["blocker_summary"]


def test_parallel_reads_of_one_approval_do_not_hold_each_other(phase, monkeypatch):
    approve_fixture_plan(phase.repo, phase.roadmap, phase.plan, monkeypatch)
    start, found = threading.Barrier(2), []

    def read():
        start.wait(30)
        found.append(runner._direct_launch_plan_hold(
            phase.repo, phase.roadmap, "RUNNER", selected=phase.plan, effective=phase.plan))

    threads = [threading.Thread(target=read) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert found == [None] * 2


@pytest.mark.parametrize("busy, held", [(1, False), (99, True)])
def test_a_busy_approval_record_gets_a_bounded_wait(phase, monkeypatch, busy, held):
    calls = []

    def reading(*_args):
        calls.append(1)
        if len(calls) <= busy:
            raise rr.ReviewHold(gr.governed_hold("governed_review_record_unavailable", "busy"))
        return _digest(phase.plan)

    monkeypatch.setattr(runner, "approved_plan_sha256", reading)
    monkeypatch.setattr(runner, "_APPROVAL_READ_WAIT_S", 0)
    hold = runner._direct_launch_plan_hold(
        phase.repo, phase.roadmap, "RUNNER", selected=phase.plan, effective=phase.plan)
    assert (hold is not None) is held
    assert len(calls) == (1 + runner._APPROVAL_READ_RETRIES if held else 2)


def test_the_planning_gate_holds_an_unusable_plan(phase):
    selection = SimpleNamespace(model="m", effort="medium", source="test", override_reason=None)
    with patch.object(runner, "_phase_author_vendors", return_value=frozenset({"codex"})):
        status, event = runner._governed_planning_gate(
            phase.repo, phase.roadmap, "RUNNER", phase.repo / "plans" / "missing.md", None, selection, "run")
    assert status == "blocked"
    assert event.metadata["governed_planning"]["reason"] == "governed_plan_unusable"


# --- closeouts -----------------------------------------------------------------------------------


def _closeout_repo(tmp_path):
    repo = tmp_path / "closeout"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@example.com"), ("user.name", "T"), ("commit.gpgsign", "false")):
        git(repo, "config", key, value)
    ignore_runtime_state(repo)
    (repo / "a.py").write_text("one\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    (repo / "a.py").write_text("two\n")
    git(repo, "add", "-A")
    plan = tmp_path / "plan.md"
    plan.write_text("# plan\n")
    return repo, plan


def _review_closeout(repo, plan, monkeypatch, **overrides):
    monkeypatch.setattr(runner, "available_panel_legs", lambda *a, **k: ALL_VENDORS)
    monkeypatch.setattr(runner, "_phase_author_vendors", lambda *a, **k: frozenset({"claude"}))
    pinned = {"reviewed_base": git(repo, "rev-parse", "HEAD"), "reviewed_tree": git(repo, "write-tree")}
    return runner._governed_premerge_review(
        repo, repo / "roadmap.md", "P1", plan, "complete", ("a.py",), {}, "governed",
        **{**pinned, **overrides},
    )


def test_a_closeout_is_reviewed_as_its_pinned_base_and_tree(tmp_path, monkeypatch):
    repo, plan = _closeout_repo(tmp_path)
    boards = []
    for patch_args in synthetic_round_patches():
        monkeypatch.setattr(*patch_args)
    real = runner.run_review_round

    def observed(request, **kwargs):
        boards.append(request)
        return real(request, **kwargs)

    monkeypatch.setattr(runner, "run_review_round", observed)
    assert _review_closeout(repo, plan, monkeypatch) is None
    (request,) = boards
    assert isinstance(request, rr.CloseoutReview)
    assert (request.base, request.tree) == (git(repo, "rev-parse", "HEAD"), git(repo, "write-tree"))


@pytest.mark.parametrize("overrides", [
    {"reviewed_base": None}, {"reviewed_tree": None}, {"reviewed_base": None, "reviewed_tree": None},
])
def test_an_unpinned_closeout_holds(tmp_path, monkeypatch, overrides):
    repo, plan = _closeout_repo(tmp_path)
    held = _review_closeout(repo, plan, monkeypatch, **overrides)
    assert held is not None and "governed_review_evidence_incomplete" in repr(held)


@pytest.mark.parametrize("reason", sorted(gr.GOVERNED_REVIEW_HOLD_REASONS))
def test_the_premerge_loop_reports_each_typed_hold_verbatim_and_stops(reason):
    calls = []

    def held(**_kwargs):
        calls.append(1)
        return gr.governed_hold(reason, "synthetic")

    result = run_governed_premerge_loop(
        artifact="ART", author_executor="claude", run_mode="governed", invoke=held, apply_fix=_never,
    )
    assert (result.mergeable, result.reason, calls) == (False, reason, [1])


def test_the_default_premerge_gate_needs_a_named_repository():
    result = run_governed_premerge_loop(artifact="ART", author_executor="claude", run_mode="governed")
    assert (result.mergeable, result.reason) == (False, "review_isolation_unavailable")


def test_an_unknown_hold_reason_is_a_programming_error():
    with pytest.raises(ValueError, match="unknown governed review hold"):
        gr.governed_hold("something_else", "detail")


# --- train deltas -----------------------------------------------------------------------------------


def test_the_default_delta_review_binds_the_pair_it_was_given(tmp_path, monkeypatch):
    seen = {}

    def premerge(**kwargs):
        seen.update(kwargs)
        return LoopResult(mergeable=False, ran=True, rounds=1)

    monkeypatch.setattr(runner, "governed_premerge_for_run", premerge)
    monkeypatch.setattr(pi, "available_panel_legs", lambda *a, **k: ())
    tr._default_delta_review(tmp_path, "DIFF", frozenset({"codex"}), base_sha="a" * 40, head_sha="b" * 40)
    assert seen["review_round"] == rr.DeltaReview(
        workspace=tmp_path, base="a" * 40, head="b" * 40, diff_text="DIFF")
    tr._default_delta_review(tmp_path, "DIFF", frozenset({"codex"}))
    assert seen["review_round"] is None, "without the pair the authorized gate holds before any launch"


def test_a_delta_without_a_known_author_is_a_typed_refusal(monkeypatch):
    from test_fab_delta_consumer import DeltaReadmitTransactionTest

    fixture = DeltaReadmitTransactionTest()
    fixture.setUp()
    try:
        ledger, _base, candidate, delta = fixture._setup_candidate_and_advance()
        monkeypatch.setattr(tr, "_delta_commit_author_vendors", lambda *_a: frozenset())
        refusal: dict = {}
        admitted = tr._fab_delta_readmit(
            fixture.repo, ledger, node_id="n1", run_id=fixture.RUN, branch="feat/pr1", pr_url="u",
            merge_order=0, admitted_head_sha=candidate, live_head_sha=delta, delta_review_fn=_never,
            owned_paths=fixture.OWNED, fab_fetch_origin="fetchsrc", refusal_out=refusal,
        )
        assert admitted is None and refusal["reason"] == "unknown_author"
        assert refusal["reason"] in tr._TYPED_DELTA_REFUSALS
    finally:
        fixture.doCleanups()


def test_the_train_binds_the_admitted_and_live_heads(tmp_path, monkeypatch):
    import test_fab_delta_consumer as consumer
    from _fabreadmit_tdd_guard import FABREADMIT_SKIP_REASON, fabreadmit_capability_active

    if not fabreadmit_capability_active():
        pytest.skip(FABREADMIT_SKIP_REASON)
    fixture = consumer.DeltaReadmitTransactionTest()
    fixture.tmp_path = tmp_path / "train"
    fixture.setUp()
    try:
        seeded = fixture._setup_broker_readmit_candidate(node_id="repo-a/specs/plan-a.md", branch="feat/repo-a")
        consumer._seed_fabreadmit_two_node_resume(seeded["ledger_path"], seeded["candidate_head"])
        approve, bound = fixture._review_fn, []

        def default_review(workspace, diff_text, author_vendors, **pair):
            bound.append((Path(workspace), pair))
            return approve(workspace, diff_text, author_vendors)

        monkeypatch.setattr(tr, "_default_delta_review", default_review)
        monkeypatch.setitem(os.environ, consumer.FAB_PROMOTION_ENV, "1")
        fixture._review_fn = None  # the coordinator uses its production default
        result = consumer._run_fabreadmit_two_node_resume(
            tr, fixture, seeded, live_head_sha=seeded["delta_head"], captured={})
        assert result["status"] == "merged"
        assert bound == [(fixture.repo, {
            "base_sha": seeded["candidate_head"], "head_sha": seeded["delta_head"],
            "train": str(Path(seeded["ledger_path"]).resolve()),
            "node_id": "repo-a/specs/plan-a.md",
        })]
    finally:
        fixture.tearDown()
        fixture.doCleanups()
