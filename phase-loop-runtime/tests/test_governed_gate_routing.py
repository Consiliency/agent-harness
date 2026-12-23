"""The planning, closeout and train-delta gates reach the authorized review round.

``run_loop`` and the train coordinator run for real. The round itself, the launcher and
the provider entry points are replaced, so no reviewer or executor starts.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from governed_round_fixtures import ALL_VENDORS, git, ignore_runtime_state, synthetic_round_patches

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
    # Legacy events carry no metadata.
    ({"action": "execute"}, True),
    ({"action": "repair", "metadata": {}}, True),
    ({"action": "run"}, False),
    ({"action": "plan", "metadata": None}, False),
])
def test_execution_dispatches_are_recognised_from_real_and_legacy_events(event, dispatched):
    assert runner._is_execution_dispatch(event) is dispatched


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
