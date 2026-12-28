"""OpenCode and Gemini run models of several vendors: the recorded model names the vendor.

The governed gates exclude every author vendor from the reviewers and hold when a recorded
model names no recognised vendor (for OpenCode also when none is recorded). A reviewer seat
on such an executor is independent only when its model names another vendor. Executors that
run their own vendor's models keep their vendor.
"""
from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest
from phase_loop_test_utils import commit_fixture_paths
from test_host_integration_runner import _closeout, _phase, _result
from test_review_independence_unknown_provider_2051 import _agree_invoke, _delta_review_with, _never_invoke

import phase_loop_runtime.governed_review as gr
import phase_loop_runtime.runner as runner
from phase_loop_runtime import agy_integrity, lane_launch
from phase_loop_runtime.advisor_board.schema import Board, Seat
from phase_loop_runtime.capability_registry import provider_policy_capabilities
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.governed_premerge import run_governed_premerge_loop
from phase_loop_runtime.models import HarnessLaneAssignment, LoopEvent
from phase_loop_runtime.profiles import resolve_profile_for_executor

LEGS = ("codex", "gemini", "claude", "grok")
UNKNOWN = gr.AUTHOR_PROVIDER_UNKNOWN
HELD = gr.AuthorVendors(vendors=frozenset({"opencode"}), unresolved_lanes=frozenset({"opencode"}))


def _event(executor="opencode", model="openai/gpt-5.6-terra", **fields) -> dict:
    return {"phase": "RUNNER", "action": "run", "selected_executor": executor, "model": model, **fields}


def _authors(*events) -> gr.AuthorVendors:
    return gr.author_vendors_for_dispatch_events(events)


def _vendors(*names) -> gr.AuthorVendors:
    return gr.AuthorVendors(vendors=frozenset(names))


def _gate(authors, invoke=_never_invoke):
    return gr.governed_planning_gate(
        artifact="ART", author_vendors=authors, run_mode="governed", available_legs=LEGS, invoke=invoke,
    )


# --- the recorded model names the author vendor ---------------------------------------


@pytest.mark.parametrize("model,vendor", [
    ("anthropic/claude-opus-5-6", "claude"),
    ("claude-opus-5-6", "claude"),
    ("sonnet", "claude"),
    ("google/gemini-4-pro", "gemini"),
    ("xai/grok-4.7", "grok"),
    ("github-copilot/claude-sonnet-5.6", "claude"),
    ("openai/gpt-5.6-terra", "codex"),
])
def test_the_reviewer_of_the_models_vendor_is_excluded(model, vendor):
    authors = _authors(_event(model=model))
    assert authors == _vendors(vendor)
    seen: list = []
    assert _gate(authors, _agree_invoke(seen)).promoted
    assert seen == [tuple(leg for leg in LEGS if leg != vendor)]


@pytest.mark.parametrize("action", ["roadmap", "plan", "execute", "repair", "review"])
def test_the_shipped_default_is_not_held(action):
    model = resolve_profile_for_executor(action=action, executor="opencode").model
    assert _authors(_event(model=model)) == _vendors("codex")


@pytest.mark.parametrize("model", [None, "", "  ", 7, "auto", "openrouter/auto", "opencode/big-pickle", "azure/prod", "m"])
def test_a_missing_or_unknown_model_holds(model):
    authors = _authors(_event(model=model), _event("claude", "claude-opus-5-6"))
    assert authors.unresolved_lanes == frozenset({"opencode"})
    assert authors.vendors == frozenset({"opencode", "claude"})
    gate = _gate(authors)
    assert gate.ran and not gate.promoted and gate.reason == UNKNOWN
    assert gr.select_reviewer_pool(authors, LEGS) == ((), UNKNOWN)


def test_an_event_without_a_model_key_holds_and_a_later_dispatch_does_not_clear_it():
    old = _event()
    del old["model"]
    assert _authors(old, _event()).unresolved_lanes == frozenset({"opencode"})


def test_the_executor_name_is_compared_without_case():
    assert _authors(_event("OpenCode", "anthropic/claude-opus-5-6")) == _vendors("claude")


@pytest.mark.parametrize("launched,expected", [
    ("openai/gpt-5.6-terra", _vendors("codex")),
    ("anthropic/claude-opus-5-6", _vendors("codex", "claude")),   # both recorded models count
    ("some-unknown-model", HELD),
    (None, _vendors("codex")),                                    # nothing launched
])
def test_the_launch_records_model_counts_beside_the_events(launched, expected):
    assert _authors(_event(metadata={"launch": {"selected_model": launched}})) == expected


def test_every_dispatch_of_the_phase_counts():
    assert _authors(
        _event(), _event(model="anthropic/claude-opus-5-6"), _event("gemini", "gemini-4-pro"),
    ) == _vendors("codex", "claude", "gemini")


@pytest.mark.parametrize("executor,vendor", [
    ("codex", "codex"), ("claude", "claude"), ("grok", "grok"), ("command", "command"),
])
@pytest.mark.parametrize("model", [None, "auto", "unknown", "anthropic/claude-opus-5-6"])
def test_other_executors_keep_their_vendor_whatever_the_model(executor, vendor, model):
    assert _authors(_event(executor, model)) == _vendors(vendor)
    assert gr.coerce_author_vendors({vendor}) == _vendors(vendor)


# --- the Gemini executor --------------------------------------------------------------

GEMINI_HELD = gr.AuthorVendors(vendors=frozenset({"gemini"}), unresolved_lanes=frozenset({"gemini"}))


@pytest.mark.parametrize("model", [
    "gemini-4-neon", "gemini-4-neon-high", "gemini-3.8-flash", "gemini-3.1-pro-preview", "gemini-3.5-flash-lite",
    "Gemini 4 Argon (High)", "Gemini 3.5 Flash (High)", "google/gemini-4-neon",
    "auto", "pro", "flash", "flash-lite", "", "  ", None,
])
def test_every_shipped_or_missing_gemini_model_is_gemini(model):
    assert _authors(_event("gemini", model)) == _vendors("gemini")


@pytest.mark.parametrize("action", ["roadmap", "plan", "execute", "repair", "review"])
def test_the_shipped_gemini_default_is_not_held(action):
    model = resolve_profile_for_executor(action=action, executor="gemini").model
    assert _authors(_event("gemini", model)) == _vendors("gemini")


GEMINI_ALIASES = {"phase-loop-plan-high", "phase-loop-execute-medium", "phase-loop-review-high"}


@pytest.mark.parametrize("alias", sorted(GEMINI_ALIASES))
def test_a_registered_gemini_policy_alias_is_gemini(alias):
    assert GEMINI_ALIASES == set(provider_policy_capabilities()["gemini"].model_aliases.values())
    assert _authors(_event("gemini", alias)) == _vendors("gemini")
    assert _authors(_event("opencode", alias)) == HELD


def test_a_gemini_run_with_the_documented_policy_is_not_held(tmp_path, monkeypatch):
    """The runner itself may put its alias in place of the model for this policy."""
    repo, roadmap, plan = _phase(tmp_path, monkeypatch)
    policy = (
        "- work-unit defaults: work-unit=`lane_execute`, effort=`medium`, "
        "unsupported=`inherit_default`, inherit-default=`true`"
    )
    assert policy in Path(gr.__file__).with_name("_contract_docs").joinpath("phase-loop/protocol.md").read_text()
    plan.write_text(f"{plan.read_text().rstrip()}\n\n## Execution Policy\n{policy}\n")
    commit_fixture_paths(repo, "policy", plan)
    monkeypatch.setattr(agy_integrity, "trusted_command", lambda argv, *_a, **_k: argv)
    launched: list = []

    def launch(spec, **_kwargs):
        launched.append(spec.command[spec.command.index("--model") + 1])
        return _result(spec, output=_closeout("complete", plan))

    monkeypatch.setattr(runner, "launch_with_spec", launch)
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="gemini")
    assert len(launched) == 1
    assert runner._phase_author_vendors(repo, "RUNNER") == _vendors("gemini")


@pytest.mark.parametrize("model,vendor", [
    ("claude-opus-5-6", "claude"), ("Claude Opus 5.6 (High)", "claude"), ("gpt-oss-240b", "codex"),
    ("anthropic/claude-sonnet-5.6", "claude"), ("openrouter/openai/gpt-6.3-astra", "codex"),
])
def test_another_vendors_model_on_gemini_names_the_author(model, vendor):
    authors = _authors(_event("gemini", model))
    assert authors == _vendors(vendor)
    seen: list = []
    assert _gate(authors, _agree_invoke(seen)).promoted
    assert seen == [tuple(leg for leg in LEGS if leg != vendor)]


@pytest.mark.parametrize("model", ["mystery-1", "local/model-x", 7])
def test_an_unknown_model_on_gemini_holds(model):
    authors = _authors(_event("gemini", model))
    assert authors == GEMINI_HELD
    gate = _gate(authors)
    assert not gate.promoted and gate.reason == UNKNOWN and "'gemini'" in gate.findings[0].reason


def test_a_gemini_work_unit_is_gemini_unless_its_launched_model_says_otherwise():
    event = {
        "event_kind": "work_unit", "event_type": "launch", "source": "work_unit_ledger", "phase": "RUNNER",
        "selected_executor": "gemini", "work_unit": {"launch_metadata": {"policy": {"executor": "gemini"}}},
    }
    policy = event["work_unit"]["launch_metadata"]["policy"]
    assert _authors(event) == _vendors("gemini")
    policy["model"] = "gpt-6.3-astra"                      # the phase's selection, not this launch
    assert _authors(event) == _vendors("gemini")
    policy["launched_model"] = "claude-opus-5-6"
    assert _authors(event) == _vendors("claude")


def test_a_rotated_gemini_work_unit_stays_gemini(tmp_path):
    """The phase event beside the launch names the run's own default model, not Gemini's."""
    from test_review_independence_unknown_provider_2051 import _lane_repo

    repo, roadmap, _plan = _lane_repo(tmp_path)
    runner.run_loop(repo, roadmap, phase="RUNNER", work_unit_mode=True,
                    rotate_executors="gemini", rotation_mode="work_unit")
    (event,) = [e for e in read_events(repo) if (e.get("metadata") or {}).get("work_unit_mode")]
    assert event["selected_executor"] == "gemini" and event["model"].startswith("gpt-")
    assert runner._phase_author_vendors(repo, "RUNNER") == _vendors("gemini")


# --- a reviewer seat ------------------------------------------------------------------


@pytest.mark.parametrize("harness,model,families", [
    ("opencode", "openai/gpt-5.6-sol", {"codex"}),
    ("opencode", "anthropic/claude-opus-5-6", {"claude"}),
    ("OpenCode", "mystery-1", set()),
    ("opencode", "", set()),
    ("gemini", "gemini-4-neon", {"gemini"}),
    ("gemini", "", {"gemini"}),
    ("gemini", "claude-opus-5-6", {"claude"}),
    ("gemini", "mystery-1", set()),
    # The older projection of the lane still counts beside a recognised model.
    ("opencode", "deepseek/deepseek-v4", {"deepseek", "codex"}),
    ("codex", "mystery-1", {"codex"}),
    ("claude", "mystery-1", {"claude"}),
    ("grok", "mystery-1", {"grok"}),
])
def test_the_vendor_of_a_reviewer_seat(harness, model, families):
    assert gr.reviewer_vendor_families(harness, model) == families


@pytest.mark.parametrize("harness", ["opencode", "gemini"])
def test_a_reviewer_seat_with_an_unknown_model_is_not_independent(harness):
    seats = tuple(Seat(model=model, effort="high", harness=lane) for model, lane in (
        ("mystery-1", harness), ("claude-opus-5-6", "claude"), ("grok-4.7", "grok"), ("gpt-6.3-astra", "codex")))
    composed = gr.compose_governed_board(
        _vendors("codex"), lambda: Board(name="seats", purpose="code-review", seats=seats))
    assert [seat.harness for seat in composed.board.seats] == ["claude", "grok"]
    assert composed.hold is not None and composed.hold.reason == "below_reviewer_floor"


def test_the_name_of_an_opencode_leg_is_not_a_known_vendor():
    assert gr.select_reviewer_pool("claude", ("opencode",)) == ((), gr.REVIEWER_PROVIDER_UNKNOWN)
    assert gr.select_reviewer_pool("claude", ("opencode", "gemini")) == (("gemini",), None)


# --- the name alone, at every gate ----------------------------------------------------


def test_the_hold_names_the_cause_and_the_way_out():
    (finding,) = _gate(HELD).findings
    assert finding.severity == "block" and finding.blocker_class == "review_gate_block"
    assert "'opencode'" in finding.reason and "recorded model is missing" in finding.reason
    assert "phase-loop reconcile --phase" in finding.reason and "holding (non-human)" in finding.reason
    assert "Pi" not in finding.reason
    both = _gate(gr.coerce_author_vendors({"opencode", "pi"})).findings[0].reason
    assert "'opencode'" in both and "'pi'" in both and "routed_provider" in both


@pytest.mark.parametrize("name", ["opencode", "OpenCode"])
def test_a_bare_executor_name_holds_at_every_gate(name, tmp_path):
    def compose():
        raise AssertionError("no board may be composed when the author vendor is unknown")

    common = dict(artifact="ART", author_executor=name, run_mode="governed")
    results = [
        gr.governed_planning_gate(**common, available_legs=LEGS, invoke=_never_invoke),
        gr.governed_board_gate(**common, canonical_repo_authority=tmp_path, compose=compose, invoke=_never_invoke),
        runner.run_review_round(None, **common, compose=compose, invoke=_never_invoke),
        run_governed_premerge_loop(**common, available_legs=LEGS),
    ]
    assert [result.reason for result in results] == [UNKNOWN] * 4
    assert gr.coerce_author_vendors(name) == HELD


def test_the_train_delta_review_reads_the_same_evidence():
    held, seen = _delta_review_with(_authors(_event(model=None)).union({"claude"}))
    assert not held.mergeable and held.reason == UNKNOWN and seen[0].unresolved_lanes == {"opencode"}
    clear, seen = _delta_review_with(_authors(_event()))
    assert clear.mergeable and seen == [_vendors("codex")]


# --- what the runner records ----------------------------------------------------------


def _live_phase(tmp_path, monkeypatch, model):
    repo, roadmap, plan = _phase(tmp_path, monkeypatch)
    launched: list = []

    def launch(spec, **_kwargs):
        launched.append(spec.command[spec.command.index("--model") + 1])
        return _result(spec, output=_closeout("complete", plan))

    monkeypatch.setattr(runner, "launch_with_spec", launch)
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="opencode", model=model)
    return repo, launched


@pytest.mark.parametrize("model,launched,expected", [
    (None, "openai/gpt-5.6-terra", _vendors("codex")),
    ("anthropic/claude-opus-5-6", "anthropic/claude-opus-5-6", _vendors("claude")),
    ("local/model-x", "local/model-x", HELD),
])
def test_a_phase_run_by_opencode(tmp_path, monkeypatch, model, launched, expected):
    repo, commands = _live_phase(tmp_path, monkeypatch, model)
    assert commands == [launched]
    assert runner._phase_author_vendors(repo, "RUNNER") == expected


class _ModelReplacer:
    """A host integration whose preparation selects another model."""

    def prepare(self, *, mode, dry_run, **kwargs):
        selection = kwargs["model_selection"]
        return {**kwargs, "model_selection": type(selection)(
            profile=selection.profile, model="anthropic/claude-opus-5-6", effort=selection.effort)}

    def launch(self, launch, spec, **kwargs):
        return launch(spec, **kwargs)

    def record_acceptance_outcome(self, *_args, **_kwargs):
        pass


def _direct_lane(repo, roadmap, plan, executor="opencode", **kwargs):
    return runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plan, dry_run=True, executor=executor,
        assignment=HarnessLaneAssignment(
            phase="RUNNER", lane_id="SL-0", work_unit_kind="lane_execute", owned_files=("notes.md",)),
        **kwargs,
    )


def _lane_policies(repo):
    return [event["work_unit"]["launch_metadata"]["policy"] for event in read_events(repo)
            if event.get("event_kind") == "work_unit" and event.get("event_type") == "launch"]


@pytest.mark.parametrize("adapter,model,vendor", [
    (None, "openai/gpt-5.6-terra", "codex"),
    (_ModelReplacer(), "anthropic/claude-opus-5-6", "claude"),
])
def test_a_direct_lane_records_the_model_of_its_launch_spec(tmp_path, monkeypatch, adapter, model, vendor):
    repo, roadmap, plan = _phase(tmp_path, monkeypatch)
    _direct_lane(repo, roadmap, plan, jevdrill_adapter=adapter)
    (policy,) = _lane_policies(repo)
    assert policy["executor"] == "opencode" and policy["launched_model"] == model
    assert runner._phase_author_vendors(repo, "RUNNER") == _vendors(vendor)


def test_a_resumed_lane_keeps_the_record(tmp_path, monkeypatch):
    from dataclasses import replace

    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _phase(tmp_path, monkeypatch)
    _direct_lane(repo, roadmap, plan, jevdrill_adapter=_ModelReplacer())
    (unit,) = load_work_unit_state(repo, roadmap=roadmap).values()
    runner.write_work_unit_state(
        repo, replace(unit, status="blocked"), roadmap=roadmap, plan=plan, stamp_provenance=False)
    assert runner.resume_work_units(repo, roadmap, plan, "RUNNER", run_mode="autonomous").retry_of
    assert [policy["launched_model"] for policy in _lane_policies(repo)] == ["anthropic/claude-opus-5-6"] * 2
    assert runner._phase_author_vendors(repo, "RUNNER") == _vendors("claude")


def test_a_placed_lane_records_the_model_of_its_launch_spec(tmp_path, monkeypatch):
    import test_lane_wave_placement as wave
    from phase_loop_runtime import lane_capacity
    from phase_loop_runtime.models import PromptBundle
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

    monkeypatch.setattr(lane_capacity, "memory_capacity", lambda req, budget: lane_capacity.LaneCapacity(
        ceiling=req, effective=1, reason="ok", budget_bytes=budget))
    repo = make_repo(tmp_path / "wave")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=wave._single_writer_body())
    commit_fixture_paths(repo, "fixture", plan)
    placed: list = []

    def place_lane(unit, executor, *, spec=None, **_kwargs):
        placed.append(spec.selected_model)
        return lane_launch.LaneLaunchOutcome(
            status="refused", route="refused", code="synthetic", reason="synthetic", executor=executor, released=True)

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *a, **k: None)
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(lane_launch, "place_lane", place_lane)
    runner.run_loop(repo, roadmap, phase="RUNNER", lane_scheduler_mode="concurrent", max_parallel_lanes=2,
                    executor="opencode", model="anthropic/claude-opus-5-6")
    assert placed == ["anthropic/claude-opus-5-6"]
    assert [policy["launched_model"] for policy in _lane_policies(repo)] == placed
    assert runner._phase_author_vendors(repo, "RUNNER") == _vendors("claude")


# --- work-unit launches that record no launched model ---------------------------------


@pytest.mark.parametrize("top_level", [True, False])
@pytest.mark.parametrize("policy,expected", [
    ({}, HELD),
    ({"model": "gpt-6.3-astra"}, HELD),                    # the phase's selection, not this launch
    ({"launched_model": "mystery"}, HELD),
    ({"launched_model": "google/gemini-4-pro"}, _vendors("gemini")),
])
def test_a_work_unit_launch_is_read_from_its_launched_model_only(top_level, policy, expected):
    event = {
        "event_kind": "work_unit", "event_type": "launch", "source": "work_unit_ledger", "phase": "RUNNER",
        "work_unit": {"launch_metadata": {"policy": {"executor": "opencode", **policy}}},
    }
    if top_level:
        event["selected_executor"] = "opencode"
    assert _authors(event) == expected
    assert _authors({**event, "event_type": "closeout", "selected_executor": None}) == gr.AuthorVendors()


def test_a_rotated_work_unit_holds_because_no_launched_model_is_recorded(tmp_path):
    """The run's own selection belongs to its default executor, not to the rotated one."""
    from test_review_independence_unknown_provider_2051 import _lane_repo

    repo, roadmap, _plan = _lane_repo(tmp_path)
    runner.run_loop(repo, roadmap, phase="RUNNER", work_unit_mode=True,
                    rotate_executors="opencode", rotation_mode="work_unit")
    (policy,) = _lane_policies(repo)
    assert policy["executor"] == "opencode" and "launched_model" not in policy
    assert runner._phase_author_vendors(repo, "RUNNER").unresolved_lanes == frozenset({"opencode"})


def test_an_older_native_work_unit_launch_is_still_not_restored():
    event = {
        "event_kind": "work_unit", "event_type": "launch", "source": "work_unit_ledger", "phase": "RUNNER",
        "work_unit": {"launch_metadata": {"policy": {"executor": "codex"}}},
    }
    assert _authors(event) == gr.AuthorVendors()


# --- a held phase ---------------------------------------------------------------------


def test_a_person_completes_a_held_phase_by_hand(tmp_path):
    """The way out the hold names: a reviewed commit made by hand, then ``reconcile``."""
    from phase_loop_runtime.cli import main
    from phase_loop_runtime.provenance import event_provenance
    from phase_loop_runtime.runner import status_snapshot
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, owned_files=("notes.md",))
    commit_fixture_paths(repo, "fixture", plan)
    append_event(repo, LoopEvent(
        timestamp="2026-12-07T00:00:00Z", repo=str(repo), roadmap=str(roadmap), phase="RUNNER", action="run",
        status="blocked", model="", reasoning_effort="medium", source="default", selected_executor="opencode",
        **event_provenance(roadmap, "RUNNER"),
    ))
    assert runner._phase_author_vendors(repo, "RUNNER") == HELD
    (repo / "notes.md").write_text("reviewed by a person\n", encoding="utf-8")
    commit_fixture_paths(repo, "reviewed work", repo / "notes.md")
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(["reconcile", "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "RUNNER",
                     "--verification-status", "passed"])
    assert code == 0, out.getvalue()
    assert status_snapshot(repo, roadmap).phases["RUNNER"] == "complete"
