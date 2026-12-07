"""Consiliency/agent-harness#2051: reviewer independence needs positive evidence.

A routed executor lane (Pi) names a router, not a model vendor. A Pi dispatch written
under the routed-provider contract (marked ``routed_provider_required``) with no usable
``routed_provider`` holds governed review. A Pi dispatch written before the contract
existed can never gain a record: it is recorded as an author overlap, never a hold.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import phase_loop_runtime.governed_review as gr
import phase_loop_runtime.runner as runner
from phase_loop_runtime.advisor_board.schema import Board, Seat
from phase_loop_runtime.events import append_event, event_path
from phase_loop_runtime.governed_premerge import run_governed_premerge_loop
from phase_loop_runtime.models import LoopEvent
from phase_loop_runtime.panel_invoker import PanelLegResult, PanelResult

NATIVE_LEGS = ("codex", "gemini", "claude")
MARK = gr.ROUTED_PROVIDER_REQUIRED_EVENT_KEY


def _dispatch(
    executor: str,
    provider: str | None = None,
    *,
    phase: str = "PX",
    marked: bool = True,
    nested: str | None = None,
) -> dict:
    """A dispatch event. ``marked`` (the default) is a post-cutover event as
    ``events.append_event`` writes it for a routed lane; ``marked=False`` is one written
    before the cutover. ``nested`` sets a ``metadata.routed_provider`` copy."""
    event: dict = {"phase": phase, "action": "run", "selected_executor": executor}
    if marked and executor in gr.ROUTED_EXECUTOR_LANES:
        event[MARK] = True
    if provider is not None:
        event["routed_provider"] = provider
    if nested is not None:
        event["metadata"] = {"routed_provider": nested}
    return event


def _agree_invoke(seen: list):
    def invoke(artifact, pool, **_kwargs):
        seen.append(tuple(pool))
        return PanelResult(legs=[PanelLegResult(leg=leg, status="ok", text="AGREE") for leg in pool])

    return invoke


def _never_invoke(*_args, **_kwargs):
    raise AssertionError("no reviewer may be launched when independence is not established")


def _plan_gate(authors, legs=NATIVE_LEGS, invoke=_never_invoke):
    return gr.governed_planning_gate(
        artifact="ART", author_vendors=authors, run_mode="governed",
        available_legs=legs, invoke=invoke,
    )


# --- the defect: unknown author provider (post-cutover) -------------------------------


def test_router_author_with_unrecorded_provider_is_not_independent_of_a_native_reviewer():
    """The reproduction: a Pi-executor author, routed provider not recorded, reviewed by
    native legs. Before the fix the pool was all three native legs and the gate promoted."""
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi")])
    assert authors == gr.AuthorVendors(vendors=frozenset({"pi"}), unresolved_lanes=frozenset({"pi"}))

    gate = _plan_gate(authors)

    assert gate.ran and not gate.promoted
    assert gate.reason == gr.AUTHOR_PROVIDER_UNKNOWN
    (finding,) = gate.findings
    assert finding.code == "governed_author_provider_unknown"
    assert finding.severity == "block" and finding.blocker_class == "review_gate_block"
    # The typed reason names the missing evidence and how to supply it.
    assert "'pi'" in finding.reason and "'routed_provider'" in finding.reason
    assert "'routed_provider_required'" in finding.reason
    assert "holding (non-human)" in finding.reason


def test_a_bare_router_author_executor_holds_too():
    gate = gr.governed_planning_gate(
        artifact="ART", author_executor="pi", run_mode="governed",
        available_legs=NATIVE_LEGS, invoke=_never_invoke,
    )
    assert not gate.promoted and gate.reason == gr.AUTHOR_PROVIDER_UNKNOWN


@pytest.mark.parametrize("events", [
    [_dispatch("claude"), _dispatch("pi")],                       # native author plus unknown
    [_dispatch("pi", "openai"), _dispatch("pi")],                 # one routed dispatch unrecorded
    [_dispatch("pi", "auto")],                                    # a routing instruction, not a provider
    [_dispatch("pi", "openrouter/auto")],                         # a router plus a routing instruction
    [_dispatch("pi", "some-unrecognised-provider")],              # a record that names no vendor
    [_dispatch("pi", marked=False), _dispatch("pi")],             # old history does not excuse a new gap
])
def test_any_unresolved_post_cutover_routed_dispatch_holds(events):
    authors = gr.author_vendors_for_dispatch_events(events)
    assert authors.unresolved_lanes == frozenset({"pi"})
    gate = _plan_gate(authors)
    assert not gate.promoted and gate.reason == gr.AUTHOR_PROVIDER_UNKNOWN
    assert gr.select_reviewer_pool(authors, NATIVE_LEGS) == ((), gr.AUTHOR_PROVIDER_UNKNOWN)


def test_a_plain_vendor_set_naming_a_routed_lane_carries_no_provider_record():
    """Finding 6: only the typed result carries provider evidence. No string in a plain
    set can mark a routed lane resolved."""
    for plain in ({"pi", "codex"}, {"pi", "pi:routed-provider-recorded", "x"}, ("pi",), "pi"):
        assert gr.coerce_author_vendors(plain).unresolved_lanes == frozenset({"pi"})
        assert gr.select_reviewer_pool(plain, NATIVE_LEGS) == ((), gr.AUTHOR_PROVIDER_UNKNOWN)


def test_board_gate_holds_an_unknown_author_provider_before_composition():
    def compose():
        raise AssertionError("composition must not run for an unknown author provider")

    gate = gr.governed_board_gate(
        artifact="ART", author_executor="pi", run_mode="governed",
        canonical_repo_authority="/nonexistent", compose=compose, invoke=_never_invoke,
    )
    assert not gate.promoted and gate.reason == gr.AUTHOR_PROVIDER_UNKNOWN
    assert gate.findings[0].code == "governed_author_provider_unknown"


def test_premerge_loop_reports_the_structural_hold_not_non_convergence():
    result = run_governed_premerge_loop(
        artifact="ART", author_executor="pi", run_mode="governed", available_legs=NATIVE_LEGS,
    )
    assert not result.mergeable
    assert result.reason == gr.AUTHOR_PROVIDER_UNKNOWN
    assert any(f.code == "governed_author_provider_unknown" for f in result.findings)


def test_phase_author_vendors_is_typed_and_phase_scoped():
    events = [_dispatch("claude"), _dispatch("pi"), _dispatch("codex", phase="OTHER")]
    with patch.object(runner, "read_events", return_value=events):
        assert runner._phase_author_vendors("repo", "px") == gr.AuthorVendors(
            vendors=frozenset({"claude", "pi"}), unresolved_lanes=frozenset({"pi"}))
    recorded = [_dispatch("claude"), _dispatch("pi", "xai")]
    with patch.object(runner, "read_events", return_value=recorded):
        assert runner._phase_author_vendors("repo", "PX") == gr.AuthorVendors(
            vendors=frozenset({"claude", "pi", "grok"}))


# --- the cutover: pre-cutover history overlaps, never holds ---------------------------


def test_a_pre_cutover_unrecorded_dispatch_is_an_overlap_not_a_hold():
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", marked=False)])
    assert authors == gr.AuthorVendors(vendors=frozenset({"pi"}), overlap_lanes=frozenset({"pi"}))

    seen: list = []
    gate = _plan_gate(authors, invoke=_agree_invoke(seen))

    assert gate.promoted and gate.reason is None
    assert seen == [NATIVE_LEGS], "every available native reviewer runs"
    (overlap,) = [f for f in gate.findings if f.code == gr.AUTHOR_PROVIDER_OVERLAP]
    assert overlap.severity == "warn" and overlap.blocker_class is None
    assert "'pi'" in overlap.reason and "not a hold" in overlap.reason


def test_an_old_unrecorded_dispatch_plus_a_new_recorded_one_clears():
    """Pre-review finding 2: a phase with last week's unrecorded Pi dispatch is
    re-dispatched with the provider recorded. It clears; the old dispatch stays
    recorded as an overlap, and the new provider's native reviewer is excluded."""
    events = [_dispatch("pi", marked=False), _dispatch("pi", "openai")]
    authors = gr.author_vendors_for_dispatch_events(events)
    assert authors == gr.AuthorVendors(
        vendors=frozenset({"pi", "codex"}), overlap_lanes=frozenset({"pi"}))

    seen: list = []
    gate = _plan_gate(authors, invoke=_agree_invoke(seen))

    assert gate.promoted
    assert seen == [("gemini", "claude")]
    assert any(f.code == gr.AUTHOR_PROVIDER_OVERLAP for f in gate.findings)


def test_board_gate_does_not_hold_on_pre_cutover_history(tmp_path):
    board = Board(name="legacy-2051", purpose="code-review", seats=(
        Seat(model="gemini-4-neon", effort="high", harness="gemini"),
        Seat(model="claude-opus-5-5", effort="high", harness="claude"),
    ))
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", marked=False)])
    gate = gr.governed_board_gate(
        artifact="ART", author_vendors=authors, run_mode="governed",
        canonical_repo_authority=tmp_path, compose=lambda: board, invoke=_never_invoke,
    )
    # Past the author check and into composition: the board is short of the floor.
    assert gate.reason == "below_reviewer_floor"


def _events_repo(tmp_path: Path, *executors: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for executor in executors:
        append_event(repo, LoopEvent(
            timestamp="2026-12-07T00:00:00Z", repo=str(repo), roadmap="r.md",
            phase="P1", action="run", status="executing", model="m",
            reasoning_effort="medium", source="default", selected_executor=executor,
        ))
    return repo


def test_the_runner_marks_routed_dispatch_events_it_writes(tmp_path):
    repo = _events_repo(tmp_path, "pi", "codex")
    written = [json.loads(line) for line in event_path(repo).read_text(encoding="utf-8").splitlines()]
    assert [e.get(MARK) for e in written] == [True, None], "only the routed lane is marked"
    assert runner._phase_author_vendors(repo, "P1").unresolved_lanes == frozenset({"pi"})


def test_pre_cutover_history_in_a_real_event_log_does_not_hold(tmp_path):
    repo = _events_repo(tmp_path, "codex")
    legacy = {"phase": "P1", "action": "run", "status": "executing", "selected_executor": "pi"}
    _append_raw(repo, legacy)
    authors = runner._phase_author_vendors(repo, "P1")
    assert authors == gr.AuthorVendors(
        vendors=frozenset({"codex", "pi"}), overlap_lanes=frozenset({"pi"}))


# --- the provider record: top-level only, conflicts hold ------------------------------


@pytest.mark.parametrize("event", [
    _dispatch("pi", "openai", nested="anthropic"),            # top-level and metadata disagree
    _dispatch("pi", None, nested="openai"),                   # metadata only: not the runner's key
    _dispatch("pi", "openai", nested="anthropic", marked=False),  # a conflict holds even pre-cutover
])
def test_a_conflicting_or_metadata_only_record_holds(event):
    authors = gr.author_vendors_for_dispatch_events([event])
    assert authors.unresolved_lanes == frozenset({"pi"})
    assert "codex" not in authors.vendors
    assert _plan_gate(authors).reason == gr.AUTHOR_PROVIDER_UNKNOWN


def test_a_matching_metadata_copy_is_not_a_conflict():
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", "OpenAI", nested=" openai ")])
    assert authors == gr.AuthorVendors(vendors=frozenset({"pi", "codex"}))


# --- resolving a recorded provider -----------------------------------------------------


@pytest.mark.parametrize("provider,vendors", [
    # finding 3: the provider prefix and the model part resolve separately
    ("openai/claude-sonnet-5", {"codex", "claude"}),
    ("google/claude-opus-5", {"gemini", "claude"}),
    # finding 4: a vendor named in any path segment
    ("openrouter/openai/gpt-6", {"codex"}),
    ("azure/gpt-6", {"codex"}),
    ("github-copilot/gpt-6", {"codex"}),
    ("bedrock/anthropic.claude-sonnet-5", {"claude"}),
    ("x-ai/grok-4.7", {"grok"}),
    # finding 4: a recognised vendor with no native leg is its own family
    ("deepseek", {"deepseek"}),
    ("deepseek/deepseek-v4", {"deepseek"}),
    ("mistral/devstral-2", {"mistral"}),
    ("openrouter/qwen/qwen3-coder", {"qwen"}),
    # no vendor named
    ("auto", set()),
    ("openrouter/auto", set()),
    ("azure", set()),
    ("", set()),
])
def test_routed_provider_vendors(provider, vendors):
    assert gr.routed_provider_vendors(provider) == frozenset(vendors)


@pytest.mark.parametrize("provider,excluded", [
    ("openai/claude-sonnet-5", {"codex", "claude"}),
    ("google/claude-opus-5", {"gemini", "claude"}),
])
def test_a_prefix_never_outvotes_the_model(provider, excluded):
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", provider)])
    assert authors.vendors == frozenset({"pi"} | excluded)
    seen: list = []
    gate = _plan_gate(authors, invoke=_agree_invoke(seen))
    assert gate.promoted
    (pool,) = seen
    assert set(pool) == set(NATIVE_LEGS) - excluded


@pytest.mark.parametrize("provider", [
    "openrouter/openai/gpt-6", "azure/gpt-6", "github-copilot/gpt-6",
])
def test_a_vendor_in_any_path_segment_clears_and_excludes_its_reviewer(provider):
    seen: list = []
    gate = _plan_gate(
        gr.author_vendors_for_dispatch_events([_dispatch("pi", provider)]),
        invoke=_agree_invoke(seen),
    )
    assert gate.promoted and seen == [("gemini", "claude")]


@pytest.mark.parametrize("provider", ["deepseek", "mistral/devstral-2", "qwen/qwen3-coder"])
def test_another_recognised_vendor_is_independent_of_every_native_leg(provider):
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", provider)])
    assert not authors.unresolved_lanes
    assert authors.vendors.isdisjoint(gr.NATIVE_VENDOR_FAMILIES)
    seen: list = []
    gate = _plan_gate(authors, invoke=_agree_invoke(seen))
    assert gate.promoted and seen == [NATIVE_LEGS]


@pytest.mark.parametrize("provider,same_vendor_leg", [
    ("openai", "codex"), ("openai/gpt-6-astra", "codex"), ("anthropic", "claude"),
    ("claude-opus-5-5", "claude"), ("google", "gemini"),
])
def test_a_recorded_routed_provider_excludes_its_native_reviewer(provider, same_vendor_leg):
    seen: list = []
    gate = _plan_gate(
        gr.author_vendors_for_dispatch_events([_dispatch("pi", provider)]),
        invoke=_agree_invoke(seen),
    )
    assert gate.promoted
    (pool,) = seen
    assert set(pool) == set(NATIVE_LEGS) - {same_vendor_leg}


def test_a_recorded_routed_author_still_excludes_the_routers_own_review_lane():
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", "openai")])
    assert "pi" in authors, "the router's own lane stays an author"


# --- the typed result -------------------------------------------------------------------


def test_author_vendors_union_keeps_each_sides_provider_state():
    dispatch = gr.author_vendors_for_dispatch_events(
        [_dispatch("pi", marked=False), _dispatch("pi", "openai")])
    merged = dispatch.union(frozenset({"gemini"}))
    assert merged == gr.AuthorVendors(
        vendors=frozenset({"pi", "codex", "gemini"}), overlap_lanes=frozenset({"pi"}))
    assert sorted(merged) == ["codex", "gemini", "pi"], "iteration yields the vendors"
    # A plain set brings no provider record for a routed lane it names.
    assert dispatch.union({"pi"}).unresolved_lanes == frozenset({"pi"})


# --- same vendor through different routes -------------------------------------------


def test_same_vendor_reviewer_on_another_lane_is_excluded():
    assert gr.select_reviewer_pool("codex", ("opencode", "gemini")) == (("gemini",), None)
    assert gr.select_reviewer_pool("codex", ("opencode", "codex")) == ((), "author_vendor_only")


def test_board_gate_drops_a_same_vendor_seat_on_another_lane(tmp_path):
    board = Board(name="routes-2051", purpose="code-review", seats=(
        Seat(model="gpt-6-astra", effort="high", harness="codex"),
        Seat(model="gpt-6-astra", effort="high", harness="opencode"),
        Seat(model="gemini-4-neon", effort="high", harness="gemini"),
        Seat(model="claude-opus-5-5", effort="high", harness="claude"),
        Seat(model="grok-4.7", effort="high", harness="grok"),
    ))
    gate = gr.governed_board_gate(
        artifact="ART", author_vendors=("codex", "grok"), run_mode="governed",
        canonical_repo_authority=tmp_path, compose=lambda: board, invoke=_never_invoke,
    )
    # codex + opencode (both the codex family) and grok are dropped: two seats remain,
    # below the floor of three. Before the fix opencode stayed and the floor was met.
    assert not gate.promoted and gate.reason == "below_reviewer_floor"
    assert "['codex', 'grok', 'opencode']" in gate.findings[0].reason


# --- the symmetric case: unknown reviewer provider ----------------------------------


def test_a_router_leg_name_is_never_an_independent_reviewer():
    assert gr.select_reviewer_pool("codex", ("pi",)) == ((), gr.REVIEWER_PROVIDER_UNKNOWN)
    assert gr.select_reviewer_pool("codex", ("pi", "gemini")) == (("gemini",), None)
    gate = gr.governed_planning_gate(
        artifact="ART", author_executor="codex", run_mode="governed",
        available_legs=("pi",), invoke=_never_invoke,
    )
    assert not gate.promoted and gate.reason == gr.REVIEWER_PROVIDER_UNKNOWN


def test_reviewer_vendor_families_need_a_model_that_names_a_vendor_on_a_routed_lane():
    assert gr.reviewer_vendor_families("pi") == frozenset()
    assert gr.reviewer_vendor_families("pi", "auto") == frozenset()
    assert gr.reviewer_vendor_families("pi", "openai/gpt-6-astra") == {"codex"}
    assert gr.reviewer_vendor_families("pi", "google/claude-opus-5") == {"gemini", "claude"}
    assert gr.reviewer_vendor_families("pi", "deepseek-v4") == {"deepseek"}
    assert gr.reviewer_vendor_families("opencode", "gpt-6-astra") == {"codex"}
    assert gr.reviewer_vendor_families("claude") == {"claude"}


def test_board_gate_drops_a_routed_seat_whose_model_names_no_vendor(tmp_path):
    board = Board(name="unknown-reviewer-2051", purpose="code-review", seats=(
        Seat(model="auto", effort="high", harness="pi"),
        Seat(model="gemini-4-neon", effort="high", harness="gemini"),
        Seat(model="claude-opus-5-5", effort="high", harness="claude"),
    ))
    gate = gr.governed_board_gate(
        artifact="ART", author_executor="codex", run_mode="governed",
        canonical_repo_authority=tmp_path, compose=lambda: board, invoke=_never_invoke,
    )
    assert not gate.promoted and gate.reason == "below_reviewer_floor"
    assert "excluded ['pi']" in gate.findings[0].reason


def test_board_gate_drops_a_routed_seat_that_shares_any_author_vendor(tmp_path):
    board = Board(name="shared-reviewer-2051", purpose="code-review", seats=(
        Seat(model="google/claude-opus-5", effort="high", harness="pi"),
        Seat(model="gemini-4-neon", effort="high", harness="gemini"),
        Seat(model="gpt-6-astra", effort="high", harness="codex"),
    ))
    gate = gr.governed_board_gate(
        artifact="ART", author_executor="claude", run_mode="governed",
        canonical_repo_authority=tmp_path, compose=lambda: board, invoke=_never_invoke,
    )
    assert not gate.promoted and gate.reason == "below_reviewer_floor"
    assert "excluded ['pi']" in gate.findings[0].reason


# --- genuinely different vendors still pass -----------------------------------------


def test_genuinely_different_native_vendors_are_independent():
    seen: list = []
    gate = gr.governed_planning_gate(
        artifact="ART", author_executor="codex", run_mode="governed",
        available_legs=NATIVE_LEGS, invoke=_agree_invoke(seen),
    )
    assert gate.promoted and gate.reason is None
    assert seen == [("gemini", "claude")]
    assert not any(f.code == gr.AUTHOR_PROVIDER_OVERLAP for f in gate.findings)
    assert gr.select_reviewer_pool({"codex", "claude"}, NATIVE_LEGS) == (("gemini",), None)


# --- the train delta review path ----------------------------------------------------


def _delta_review_with(authors, legs=NATIVE_LEGS):
    """Run the REAL ``train_runner._default_delta_review`` -> ``governed_premerge_for_run``
    -> planning gate, with an in-process AGREE panel instead of launching CLIs."""
    from phase_loop_runtime import panel_invoker
    from phase_loop_runtime import train_runner as tr

    seen: list = []
    real = runner.governed_premerge_for_run

    def premerge(**kwargs):
        seen.append(kwargs["author_vendors"])
        return real(**kwargs, invoke=lambda **g: gr.governed_planning_gate(**g, invoke=_agree_invoke([])))

    with patch.object(runner, "governed_premerge_for_run", premerge), \
            patch.object(panel_invoker, "available_panel_legs", return_value=legs):
        result = tr._default_delta_review(Path("."), "diff --git a/x b/x\n@@\n+y\n", authors)
    return result, seen


def test_train_delta_review_passes_typed_evidence_and_holds_a_post_cutover_gap():
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi")]).union({"claude"})
    result, seen = _delta_review_with(authors)
    assert seen == [authors], "the typed evidence reaches the gate unchanged"
    assert not result.mergeable and result.reason == gr.AUTHOR_PROVIDER_UNKNOWN


def test_train_delta_review_does_not_hold_on_pre_cutover_history():
    """Pre-review finding 2 for trains: the delta path reads the WHOLE workspace's
    history. An old unrecorded Pi dispatch there is an overlap, not a permanent hold."""
    authors = gr.author_vendors_for_dispatch_events(
        [_dispatch("pi", marked=False, phase="OLD")]).union({"claude"})
    result, _ = _delta_review_with(authors)
    assert result.mergeable
    assert any(f.code == gr.AUTHOR_PROVIDER_OVERLAP for f in result.findings)


# --- round 1: work-unit launches are authoring dispatches ----------------------------


def _lane_repo(tmp_path):
    from phase_loop_test_utils import make_repo
    from test_reconcile_work_units_1207 import _write_two_lane_plan

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    return repo, roadmap, _write_two_lane_plan(repo, roadmap)


def _append_raw(repo, *events):
    """Append event lines as an older writer left them (no marker stamping)."""
    path = event_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event) + "\n")


def _work_unit_launches(repo):
    from phase_loop_runtime.events import read_events

    return [e for e in read_events(repo)
            if e.get("event_kind") == "work_unit" and e.get("event_type") == "launch"]


def _native_dispatch(repo, roadmap, executor="codex", **metadata):
    append_event(repo, LoopEvent(
        timestamp="2026-12-07T00:00:00Z", repo=str(repo), roadmap=str(roadmap),
        phase="RUNNER", action="run", status="executing", model="m",
        reasoning_effort="medium", source="default", selected_executor=executor,
        metadata=metadata or None,
    ))


def test_serialized_lane_wave_records_pi_authorship_and_both_consumers_hold(tmp_path):
    """The serialized scheduler picks Pi for lane_execute. Its work-unit launch records
    now carry the top-level selection and the marker, so a mixed native/Pi phase holds
    at the runner's planning gate and at pre-merge."""
    from phase_loop_runtime.models import ModelSelection

    repo, roadmap, plan = _lane_repo(tmp_path)
    selection = ModelSelection(profile="execute", model="gpt-5.6-terra", effort="medium", source="test")
    runner._launch_ready_lane_wave(repo=repo, roadmap=roadmap, plan=plan, phase="RUNNER",
                                   mode="serialized", action="execute", selection=selection, dry_run=False)
    launches = _work_unit_launches(repo)
    assert launches
    assert all(e["selected_executor"] == "pi" and e[MARK] is True for e in launches)

    _native_dispatch(repo, roadmap, "codex", launch={"ok": True})
    authors = runner._phase_author_vendors(repo, "RUNNER")
    assert {"codex", "pi"} <= authors.vendors
    assert authors.unresolved_lanes == frozenset({"pi"})

    with patch.object(runner, "available_panel_legs", return_value=NATIVE_LEGS):
        held = runner._governed_planning_gate(repo, roadmap, "RUNNER", plan, None, selection, "execute")
    assert held is not None and held[0] == "blocked"
    assert held[1].metadata["governed_planning"]["reason"] == gr.AUTHOR_PROVIDER_UNKNOWN
    premerge = runner.governed_premerge_for_run(
        artifact="ART", author_executor="", author_vendors=authors, run_mode="governed",
        available_legs=NATIVE_LEGS, invoke=lambda **g: gr.governed_planning_gate(**g, invoke=_never_invoke),
    )
    assert not premerge.mergeable and premerge.reason == gr.AUTHOR_PROVIDER_UNKNOWN


def test_a_legacy_work_unit_launch_through_pi_is_an_overlap(tmp_path):
    """A launch record written before launches carried a top-level selection is read
    from its runner launch policy only, and a Pi lane there, a preview included, is an
    overlap."""
    repo, roadmap, _plan = _lane_repo(tmp_path)
    legacy = {
        "event_kind": "work_unit", "event_type": "launch", "source": "work_unit_ledger",
        "phase": "RUNNER", "action": "work_unit", "status": "running",
        "work_unit": {"launch_metadata": {"policy": {"executor": "pi", "source": "lane_scheduler"}}},
    }
    not_launch = {**legacy, "event_type": "closeout"}
    not_runner = {**legacy, "source": "executor_report"}
    _append_raw(repo, not_launch, not_runner)
    assert runner._phase_author_vendors(repo, "RUNNER") == gr.AuthorVendors()
    preview = {**legacy, "work_unit": {"launch_metadata": {"policy": {"executor": "pi", "dry_run": True}}}}
    _append_raw(repo, preview, legacy)
    _native_dispatch(repo, roadmap, "claude", launch={"ok": True})
    assert runner._phase_author_vendors(repo, "RUNNER") == gr.AuthorVendors(
        vendors=frozenset({"claude", "pi"}), overlap_lanes=frozenset({"pi"}))


def test_a_direct_work_unit_launch_records_its_executor(tmp_path):
    from phase_loop_runtime.models import WorkUnitIdentity

    repo, roadmap, plan = _lane_repo(tmp_path)
    for lane, executor in (("SL-0", "pi"), ("SL-1", "codex")):
        runner.launch_work_unit_attempt(
            repo, roadmap, plan, WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id=lane, attempt=1),
            policy={"executor": executor, "source": "lane_scheduler"}, artifacts={},
        )
    runner.launch_work_unit_attempt(
        repo, roadmap, plan, WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-2", attempt=1),
        policy={"executor": "pi", "dry_run": True}, artifacts={},
    )
    marks = {e["work_unit"]["lane_id"]: (e.get("selected_executor"), e.get(MARK)) for e in _work_unit_launches(repo)}
    assert marks == {"SL-0": ("pi", True), "SL-1": ("codex", None), "SL-2": ("pi", True)}
    assert runner._phase_author_vendors(repo, "RUNNER") == gr.AuthorVendors(
        vendors=frozenset({"pi", "codex"}), unresolved_lanes=frozenset({"pi"}))


# --- owner decision: every Pi selection in a governed phase holds ----------------------


@pytest.mark.parametrize("metadata", [
    {"dry_run_only": True, "launch": {"executor": "pi"}},                          # preview
    {"launch_spec": {"available": False, "executor": "pi"}, "launch_request": {}},  # spec unavailable
    {"dispatch_no_start": "release_approval"},                                     # a refusal of any shape
])
def test_a_pi_preview_or_refusal_selection_is_marked_and_holds(tmp_path, metadata):
    repo = tmp_path / "repo"
    repo.mkdir()
    _native_dispatch(repo, "r.md", "pi", **metadata)
    (written,) = [json.loads(line) for line in event_path(repo).read_text(encoding="utf-8").splitlines()]
    assert written["selected_executor"] == "pi" and written[MARK] is True
    _native_dispatch(repo, "r.md", "codex", launch={"ok": True})
    authors = runner._phase_author_vendors(repo, "RUNNER")
    assert authors.unresolved_lanes == frozenset({"pi"}) and "codex" in authors.vendors
    assert _plan_gate(authors).reason == gr.AUTHOR_PROVIDER_UNKNOWN


def test_a_real_pi_dispatch_still_holds_after_later_native_work(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _native_dispatch(repo, "r.md", "pi", launch={"executor": "pi"})
    _native_dispatch(repo, "r.md", "codex", launch={"ok": True})
    authors = runner._phase_author_vendors(repo, "RUNNER")
    assert authors.unresolved_lanes == frozenset({"pi"})
    assert _plan_gate(authors).reason == gr.AUTHOR_PROVIDER_UNKNOWN


@pytest.mark.parametrize("metadata", [
    {"dry_run_only": True},
    {"launch_spec": {"available": False}},
    {"verification_preflight": {"status": "blocked"}},
    {"guard": "release_dispatch"},
    {"lane_scheduler": {"reason": "ready", "decision": {}}},
])
def test_older_unmarked_pi_previews_and_refusals_are_legacy_overlap(metadata):
    event = {"selected_executor": "pi", "phase": "RUNNER", "status": "blocked", "metadata": metadata}
    assert gr.author_vendors_for_dispatch_events([event]) == gr.AuthorVendors(
        vendors=frozenset({"pi"}), overlap_lanes=frozenset({"pi"}))


# --- round 1: every vendor a board seat's model names counts ------------------------


def _board_gate_with(seats, authors, tmp_path):
    from test_execfind_falsifier import _source_repo

    repo, head = _source_repo(tmp_path)
    invoked: list = []

    def invoke(board, _artifact, **_kwargs):
        invoked.append(tuple((s.harness, s.model) for s in board.seats))
        return PanelResult(tuple(
            PanelLegResult(s.harness, "OK", "AGREE", seat_key=f"{s.harness}:{s.model}:{s.effort}:{s.lens}")
            for s in board.seats
        ))

    gate = gr.governed_board_gate(
        artifact="Review the exact committed head.", author_vendors=authors, run_mode="governed",
        reviewed_sha=head, canonical_repo_authority=repo,
        compose=lambda: Board(name="seat-vendors-2051", purpose="code-review", seats=seats), invoke=invoke,
    )
    return gate, invoked


_NATIVE_SEATS = (
    Seat(model="gpt-6-astra", effort="high", harness="codex"),
    Seat(model="gemini-4-neon", effort="high", harness="gemini"),
    Seat(model="claude-opus-5-5", effort="high", harness="claude"),
    Seat(model="grok-4.7", effort="high", harness="grok"),
)


@pytest.mark.parametrize("provider,seat_model,legacy_family", [
    ("openai", "openai/claude-sonnet-5", "claude"),
    ("deepseek", "openrouter/deepseek/deepseek-v4", "codex"),
])
def test_a_non_pi_seat_naming_an_author_vendor_in_any_segment_is_dropped(tmp_path, provider, seat_model, legacy_family):
    from phase_loop_runtime.advisor_board.schema import vendor_family

    # The legacy model-first projection is unchanged, and on its own misses the author.
    assert vendor_family(seat_model, "opencode") == legacy_family
    seat = Seat(model=seat_model, effort="high", harness="opencode")
    assert gr.reviewer_vendor_families("opencode", seat_model) >= {legacy_family} | gr.routed_provider_vendors(seat_model)

    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", provider)])
    gate, invoked = _board_gate_with((*_NATIVE_SEATS, seat), authors, tmp_path)
    assert gate.promoted, gate.findings
    (seated,) = invoked
    assert ("opencode", seat_model) not in seated
    assert not any(gr.reviewer_vendor_families(h, m) & authors.vendors for h, m in seated)


def test_a_passing_board_records_the_legacy_overlap(tmp_path):
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", marked=False)])
    gate, invoked = _board_gate_with(_NATIVE_SEATS[1:], authors, tmp_path)
    assert gate.promoted and len(invoked) == 1
    assert [f.code for f in gate.findings].count(gr.AUTHOR_PROVIDER_OVERLAP) == 1


def test_a_board_falsifier_hold_keeps_the_legacy_overlap(tmp_path):
    from test_execfind_falsifier import _source_repo

    repo, head = _source_repo(tmp_path)
    seats = _NATIVE_SEATS[1:]
    panel = PanelResult(tuple(
        PanelLegResult(s.harness, "OK",
                       "FINDING F001: bad attachment\n```falsifier bad\nDISAGREE" if s.harness == "claude" else "AGREE",
                       seat_key=f"{s.harness}:{s.model}:{s.effort}:{s.lens}")
        for s in seats
    ))
    gate = gr.governed_board_gate(
        artifact="Review the exact committed head.",
        author_vendors=gr.author_vendors_for_dispatch_events([_dispatch("pi", marked=False)]),
        run_mode="governed", reviewed_sha=head, canonical_repo_authority=repo,
        compose=lambda: Board(name="overlap-hold-2051", purpose="code-review", seats=seats),
        invoke=lambda _board, _artifact, **_kwargs: panel,
    )
    assert gate.reason == "invalid_falsifier"
    assert any(f.code == gr.AUTHOR_PROVIDER_OVERLAP for f in gate.findings)


# --- round 1: the whole provider record is validated ---------------------------------


@pytest.mark.parametrize("provider,vendors", [
    ("OpenRouter/OpenAI/GPT-6", {"codex"}),               # mixed ASCII case
    ("  openai/gpt-6  ", {"codex"}),                      # outer whitespace
    ("azure/gpt-6", {"codex"}),
    ("github-copilot/gpt-6", {"codex"}),
    ("openrouter/openai/gpt-6", {"codex"}),
    ("deepseek/deepseek-v4:free", {"deepseek"}),          # model suffix separator
    ("vertex/claude-sonnet-4@20250514", {"claude"}),      # version suffix separator
    ("bedrock/anthropic.claude-sonnet-5-v1:0", {"claude"}),
    ("x-ai/grok-4.7", {"grok"}),                          # hyphenated alias
    ("meta-llama/llama-4-scout", {"meta"}),
    ("z-ai/glm-4.6", {"zhipu"}),
    ("openrouter/qwen/qwen3-coder", {"qwen"}),
])
def test_valid_provider_routes_resolve(provider, vendors):
    assert gr.routed_provider_vendors(provider) == frozenset(vendors)


@pytest.mark.parametrize("provider", [
    "/", ":", "@", "//", " / ",                           # separators only
    "openai//gpt-6", "/openai/gpt-6", "openai/gpt-6/",    # empty segments
    "openai:", "@gpt-6", "openai/gpt--6", "openai/.gpt-6",
    "openai/gpt 6",                                       # inner whitespace
    "оpenai/gpt-6",                                  # Cyrillic o, recognised-looking prefix
    "openai/gpt‐6",                                  # Unicode hyphen after a valid prefix
    "openai/ｇpt-6",                                  # fullwidth letter
    "xai/grok-4K",                                   # Kelvin sign lowercases to ASCII k
    "auto", "openai/auto", "openrouter/auto:free", "openai/gpt-6-auto",
])
def test_malformed_provider_routes_resolve_nothing(provider):
    assert gr.routed_provider_vendors(provider) == frozenset()


@pytest.mark.parametrize("value", [["openai"], {"provider": "openai"}, 1, None, b"openai", ("openai",)])
def test_a_non_string_provider_resolves_nothing(value):
    assert gr.routed_provider_vendors(value) == frozenset()


@pytest.mark.parametrize("event", [
    {"selected_executor": "pi", MARK: "true", "routed_provider": "openai"},    # malformed marker
    {"selected_executor": "pi", MARK: 1, "routed_provider": "openai"},
    {"selected_executor": "pi", MARK: False},
    {"selected_executor": "pi", MARK: None},
    {"selected_executor": "pi", "routed_provider": "openai", "metadata": {"routed_provider": None}},
    {"selected_executor": "pi", "routed_provider": "openai", "metadata": {"routed_provider": ["openai"]}},
    {"selected_executor": "pi", "routed_provider": ["openai"]},               # object/array record
    {"selected_executor": "pi", "routed_provider": {"vendor": "openai"}},
    {"selected_executor": "pi", "routed_provider": None},                     # present but null
    {"selected_executor": "pi", "routed_provider": "оpenai/gpt-6"},
    {"selected_executor": "pi", "routed_provider": "openai/auto"},
])
def test_malformed_evidence_holds_marked_or_not(event):
    authors = gr.author_vendors_for_dispatch_events([event])
    assert authors.unresolved_lanes == frozenset({"pi"})
    assert authors.vendors == frozenset({"pi"}), "no vendor from a rejected record"
    assert _plan_gate(authors).reason == gr.AUTHOR_PROVIDER_UNKNOWN


# --- the overlap warning stays on the review result, never in the event ledger --------


def _ledger_lines(repo):
    path = event_path(repo)
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_a_passing_planning_gate_carries_the_overlap_on_its_result(tmp_path):
    from phase_loop_runtime.models import ModelSelection

    repo, roadmap, plan = _lane_repo(tmp_path)
    _append_raw(repo, {"phase": "RUNNER", "action": "run", "selected_executor": "pi"})
    before = _ledger_lines(repo)
    results: list = []
    real_gate = gr.governed_planning_gate

    def gate(**kw):
        results.append(real_gate(**kw, invoke=_agree_invoke([])))
        return results[-1]

    with patch.object(runner, "available_panel_legs", return_value=NATIVE_LEGS), \
            patch.object(runner, "governed_planning_gate", gate):
        selection = ModelSelection(profile="plan", model="m", effort="medium", source="test")
        assert runner._governed_planning_gate(repo, roadmap, "RUNNER", plan, None, selection, "plan") is None
    (result,) = results
    assert result.promoted
    assert [f.code for f in result.findings if f.code == gr.AUTHOR_PROVIDER_OVERLAP] == [gr.AUTHOR_PROVIDER_OVERLAP]
    assert _ledger_lines(repo) == before, "the warning is not written as an event"


def test_a_passing_premerge_review_carries_the_overlap_on_its_result(tmp_path):
    repo, roadmap, plan = _lane_repo(tmp_path)
    _append_raw(repo, {"phase": "RUNNER", "action": "run", "selected_executor": "pi"})
    before = _ledger_lines(repo)
    results: list = []
    real = runner.governed_premerge_for_run

    def premerge(**kw):
        results.append(real(**kw, invoke=lambda **g: gr.governed_planning_gate(**g, invoke=_agree_invoke([]))))
        return results[-1]

    with patch.object(runner, "available_panel_legs", return_value=NATIVE_LEGS), \
            patch.object(runner, "staged_index_diff", return_value="diff --git a/x b/x\n+y\n"), \
            patch.object(runner, "governed_premerge_for_run", premerge):
        assert runner._governed_premerge_review(
            repo, roadmap, "RUNNER", plan, "complete", ("x",), {}, "governed") is None
    (result,) = results
    assert result.mergeable
    assert any(f.code == gr.AUTHOR_PROVIDER_OVERLAP and f.severity == "warn" for f in result.findings)
    assert _ledger_lines(repo) == before, "the warning is not written as an event"


def test_premerge_stops_on_missing_provider_evidence_before_any_repair():
    repairs: list = []

    def apply_fix(*args):
        repairs.append(args)
        return "repaired"

    result = run_governed_premerge_loop(
        artifact="ART", author_executor="pi", run_mode="governed", available_legs=NATIVE_LEGS,
        apply_fix=apply_fix, max_rounds=3,
    )
    assert not result.mergeable and result.reason == gr.AUTHOR_PROVIDER_UNKNOWN
    assert result.rounds == 1 and repairs == []


# --- owner decision, real writers: a Pi preview, refusal or lane selection holds --------


def _assert_held_after_native_work(repo, roadmap, phase):
    """After the Pi selection, a Codex dispatch: the phase and the workspace both keep
    the unresolved Pi selection, so governed review holds."""
    from phase_loop_runtime.events import read_events

    append_event(repo, LoopEvent(
        timestamp="2026-12-07T00:00:00Z", repo=str(repo), roadmap=str(roadmap), phase=phase,
        action="run", status="executing", model="m", reasoning_effort="medium",
        source="default", selected_executor="codex", metadata={"launch": {"ok": True}},
    ))
    authors = runner._phase_author_vendors(repo, phase)
    assert authors.unresolved_lanes == frozenset({"pi"}) and "codex" in authors.vendors
    assert _plan_gate(authors).reason == gr.AUTHOR_PROVIDER_UNKNOWN
    assert gr.author_vendors_for_dispatch_events(read_events(repo)).unresolved_lanes == frozenset({"pi"})


def _pi_selections(repo):
    from phase_loop_runtime.events import read_events

    return [e for e in read_events(repo) if e.get("selected_executor") == "pi"]


def test_a_pi_release_approval_refusal_holds(tmp_path):
    from phase_loop_runtime.launcher import LaunchResult
    from phase_loop_test_utils import make_repo, write_named_roadmap, write_phase_plan

    repo = make_repo(tmp_path)
    roadmap = write_named_roadmap(repo, (("SHIP", "Ship"),))
    write_phase_plan(repo, "SHIP", roadmap, extra_frontmatter={
        "phase_loop_mutation": "release_dispatch", "phase_loop_requires_operator_approval": "true"})
    with patch.object(runner, "launch_with_spec", return_value=LaunchResult(command=["pi"], returncode=0)) as launch:
        snapshot, _ = runner.run_loop(repo, roadmap, phase="SHIP", executor="pi")
    assert not launch.called and snapshot.blocker_class == "admin_approval"
    (selection,) = _pi_selections(repo)
    assert selection[MARK] is True
    _assert_held_after_native_work(repo, roadmap, "SHIP")


def _concurrent_repo(tmp_path):
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan
    from test_phase_loop_wave_runner import _concurrent_wave_body

    repo = make_repo(tmp_path / "wave")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_concurrent_wave_body())
    commit_fixture_paths(repo, "fixture", plan)
    return repo, roadmap


def test_a_pi_concurrent_lane_preview_holds(tmp_path):
    from phase_loop_runtime.lane_capacity import LaneCapacity
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _concurrent_repo(tmp_path)
    with patch.object(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file")), \
            patch("phase_loop_runtime.lane_capacity.memory_capacity",
                  lambda ceiling, budget: LaneCapacity(ceiling, ceiling, "available", 2 * 1024**3)), \
            patch.object(runner, "launch_with_spec", side_effect=AssertionError("a preview launches nothing")):
        snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", dry_run=True, executor="pi")
    assert snapshot.phases["RUNNER"] == "planned"
    selections = _pi_selections(repo)
    assert {e["action"] for e in selections} == {runner.ROUTED_PHASE_SELECTION_ACTION, "run"}
    assert all(e[MARK] is True for e in selections)
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


def _pi_placement(tmp_path, monkeypatch):
    import test_phase_loop_lane_placement as lp

    lp._patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = lp._make_lane_repo(tmp_path)
    cfg_dir, *_ = lp._placement_env(tmp_path, lane_placement="enabled")
    pi_dir = tmp_path / "pi-agent"
    lp._write_pi_placement_json(pi_dir, {
        "version": 1, "targets": ["placement"],
        "endpoints": {"placement": {"engine": "agent-harness", "enabled": True}},
    })

    def launch(dry_run):
        from phase_loop_runtime.launcher import LaunchResult

        return runner.launch_harness_lane_work_unit(
            repo=repo, roadmap=roadmap, plan=plan, assignment=lp._assignment(), dry_run=dry_run,
            placement_config_root=cfg_dir, placement_pi_agent_dir=pi_dir,
            placement_pi_launcher=lambda spec, **_k: LaunchResult(command=list(spec.command), returncode=0, dry_run=True),
        )

    return repo, roadmap, launch


def test_a_direct_pi_lane_dry_run_holds(tmp_path, monkeypatch):
    repo, roadmap, launch = _pi_placement(tmp_path, monkeypatch)
    launch(dry_run=True)
    (record,) = _work_unit_launches(repo)
    assert record["selected_executor"] == "pi" and record[MARK] is True
    _assert_held_after_native_work(repo, roadmap, "LANEPLACE")


def test_a_work_unit_mode_preview_rotated_to_pi_holds(tmp_path):
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap, _plan = _lane_repo(tmp_path)
    with patch.object(runner, "launch_with_spec", return_value=LaunchResult(command=["pi"], returncode=0, dry_run=True)):
        runner.run_loop(repo, roadmap, phase="RUNNER", dry_run=True, work_unit_mode=True,
                        rotate_executors="pi", rotation_mode="work_unit")
    selections = _pi_selections(repo)
    assert {e.get("event_kind") or e["action"] for e in selections} == {
        runner.ROUTED_LANE_SELECTION_ACTION, "work_unit", "run"}
    assert all(e[MARK] is True for e in selections)
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


def _outcome(status, executor, *, enter=None):
    from phase_loop_runtime import lane_launch

    def place(*_args, **kwargs):
        if enter:
            kwargs["on_launch_entered"]()
        return lane_launch.LaneLaunchOutcome(
            status=status, route="refused" if status == "refused" else "pi_shim",
            code=f"sandbox_{status}", reason="test", executor=executor, released=status == "refused",
        )

    return place


@pytest.mark.parametrize("status,enter", [
    ("refused", False),                                  # refused before any worker started
    ("uncertain", False), ("failed", True), ("dispatched", False),
])
def test_a_placed_pi_lane_selection_holds_whatever_its_outcome(tmp_path, monkeypatch, status, enter):
    from phase_loop_runtime import lane_launch

    repo, roadmap, launch = _pi_placement(tmp_path, monkeypatch)
    monkeypatch.setattr(lane_launch, "place_lane", _outcome(status, "pi", enter=enter))
    launch(dry_run=False)
    (record,) = _work_unit_launches(repo)
    assert record["selected_executor"] == "pi" and record[MARK] is True
    _assert_held_after_native_work(repo, roadmap, "LANEPLACE")


def _concurrent_placement(tmp_path, monkeypatch, place):
    from phase_loop_runtime import lane_capacity, lane_launch
    from phase_loop_runtime.models import PromptBundle
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan
    import test_lane_wave_placement as lwp

    repo = make_repo(tmp_path / "placed-wave")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=lwp._single_writer_body())
    commit_fixture_paths(repo, "fixture", plan)
    monkeypatch.setattr(lane_capacity, "memory_capacity", lambda r, b: lane_capacity.LaneCapacity(
        ceiling=r, effective=min(r, 2), reason="ok", budget_bytes=b))
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(lane_launch, "place_lane", place)
    monkeypatch.setattr(runner, "build_launch_spec", lambda req: lwp._make_spec(req.repo, req.executor))
    monkeypatch.setattr(runner, "launch_with_spec", lambda *a, **k: pytest.fail("no unplaced fallback"))
    runner.run_loop(repo, roadmap, phase="RUNNER", dry_run=False, lane_scheduler_mode="concurrent",
                    max_parallel_lanes=4, executor="pi")
    return repo, roadmap


@pytest.mark.parametrize("status", ["refused", "uncertain"])
def test_a_concurrent_placed_pi_lane_selection_holds(tmp_path, monkeypatch, status):
    repo, roadmap = _concurrent_placement(tmp_path, monkeypatch, _outcome(status, "pi"))
    selections = _pi_selections(repo)
    assert selections and all(e[MARK] is True for e in selections)
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


# --- round 2: an older work-unit launch takes the same provider validation ----------------


def _legacy_launch(**fields):
    event = {
        "event_kind": "work_unit", "event_type": "launch", "source": "work_unit_ledger",
        "phase": "RUNNER", "action": "work_unit", "status": "running",
        "work_unit": {"launch_metadata": {"policy": {"executor": "pi", "source": "lane_scheduler"}}},
    }
    event.update(fields)
    return event


@pytest.mark.parametrize("fields,state", [
    ({}, "overlap"),                                                     # no marker, no record
    ({MARK: True}, "unresolved"),                                        # marked gap
    ({MARK: False}, "unresolved"),                                       # malformed marker
    ({MARK: "true", "routed_provider": "openai"}, "unresolved"),
    ({"routed_provider": None}, "unresolved"),                           # null record
    ({"routed_provider": "openai", "metadata": {"routed_provider": "anthropic"}}, "unresolved"),
    ({"metadata": {"routed_provider": "openai"}}, "unresolved"),         # metadata-only copy
    ({"routed_provider": "openai/auto"}, "unresolved"),
    ({MARK: True, "routed_provider": "openai"}, "resolved"),             # a valid record
])
def test_an_older_pi_work_unit_launch_is_validated_like_any_other(fields, state):
    authors = gr.author_vendors_for_dispatch_events([_legacy_launch(**fields)])
    expected = {
        "overlap": gr.AuthorVendors(vendors=frozenset({"pi"}), overlap_lanes=frozenset({"pi"})),
        "unresolved": gr.AuthorVendors(vendors=frozenset({"pi"}), unresolved_lanes=frozenset({"pi"})),
        "resolved": gr.AuthorVendors(vendors=frozenset({"pi", "codex"})),
    }[state]
    assert authors == expected


# --- round 4: every Pi selection reaches the ledger and is stamped ----------------------


def test_a_repeated_repair_refusal_records_its_pi_selection(tmp_path):
    """The repeated-repair guard refuses before any launch; its event carries the runner's
    final selection, so a routed one is stamped. The earlier repair records carry no
    top-level selection, so the refusal alone holds the phase."""
    import subprocess

    from phase_loop_runtime.models import utc_now
    from phase_loop_runtime.provenance import event_provenance
    from phase_loop_test_utils import make_repo, write_phase_plan

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "CONTRACT", roadmap, owned_files=("README.md",))
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "add repair plan"], cwd=repo, check=True)
    blocker = {"human_required": False, "blocker_class": "repeated_verification_failure",
               "blocker_summary": "Repair emitted the same malformed closeout.",
               "required_human_inputs": (), "access_attempts": ()}
    for _ in range(2):
        append_event(repo, LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase="CONTRACT",
            action="run", status="blocked", model="m", reasoning_effort="medium", source="fixture",
            blocker=blocker,
            metadata={"launch_request": {"executor": "pi", "action": "repair", "repo": str(repo),
                                         "roadmap": str(roadmap), "phase": "CONTRACT", "plan": str(plan)},
                      "terminal_summary": {"terminal_status": "blocked", "verification_status": "blocked",
                                           "next_action": "Retry repair.", "dirty_paths": []}},
            **event_provenance(roadmap, "CONTRACT"),
        ))
    assert runner._phase_author_vendors(repo, "CONTRACT") == gr.AuthorVendors()
    with patch.object(runner, "build_launch_spec", side_effect=AssertionError("the guard launches nothing")):
        snapshot, results = runner.run_loop(repo, roadmap, phase="CONTRACT", executor="pi",
                                            model="gpt-6-astra", run_mode="governed")
    assert results == [] and snapshot.blocker_class == "repeated_verification_failure"
    (refusal,) = _pi_selections(repo)
    assert refusal["metadata"]["repair_loop_guard"]["status"] == "blocked" and refusal[MARK] is True
    _assert_held_after_native_work(repo, roadmap, "CONTRACT")


def _assert_no_work_unit_state_from(repo, roadmap):
    from phase_loop_runtime.reconcile import DIAGNOSTIC_EVENT_ACTIONS
    from phase_loop_runtime.state import load_work_unit_state

    assert runner.ROUTED_LANE_SELECTION_ACTION in DIAGNOSTIC_EVENT_ACTIONS
    assert load_work_unit_state(repo, roadmap=roadmap) == {}


def test_a_serialized_pi_lane_preview_records_its_selection(tmp_path):
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _concurrent_repo(tmp_path)
    with patch.object(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file")), \
            patch.object(runner, "launch_with_spec", side_effect=AssertionError("a preview launches nothing")):
        runner.run_loop(repo, roadmap, phase="RUNNER", dry_run=True, lane_scheduler_mode="serialized")
    (selection,) = _pi_selections(repo)
    assert selection["action"] == runner.ROUTED_LANE_SELECTION_ACTION and selection[MARK] is True
    assert selection["metadata"][runner.ROUTED_LANE_SELECTION_ACTION]["reason"] == "serialized_preview"
    _assert_no_work_unit_state_from(repo, roadmap)
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


def test_a_direct_pi_lane_refused_for_an_unavailable_spec_records_its_selection(tmp_path, monkeypatch):
    from dataclasses import replace as dc_replace

    import test_phase_loop_lane_placement as lp

    lp._patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = lp._make_lane_repo(tmp_path)
    real_spec = runner.build_launch_spec
    monkeypatch.setattr(runner, "build_launch_spec",
                        lambda req: dc_replace(real_spec(req), available=False, reason="pi unavailable"))
    out = runner.launch_harness_lane_work_unit(repo=repo, roadmap=roadmap, plan=plan,
                                               assignment=lp._assignment(), executor="pi", dry_run=False)
    assert out["state"] is None and out["terminal_summary"]["terminal_status"] == "blocked"
    (selection,) = _pi_selections(repo)
    assert selection[MARK] is True
    assert selection["metadata"][runner.ROUTED_LANE_SELECTION_ACTION]["reason"] == "lane_launch_prepared"
    _assert_no_work_unit_state_from(repo, roadmap)
    _assert_held_after_native_work(repo, roadmap, "LANEPLACE")


def test_a_direct_pi_lane_refused_by_its_scheduler_context_records_its_selection(tmp_path, monkeypatch):
    from phase_loop_runtime import lane_launch

    import test_phase_loop_lane_placement as lp

    lp._patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = lp._make_lane_repo(tmp_path)
    cfg_dir, *_ = lp._placement_env(tmp_path, lane_placement="enabled")

    def refuse(**_kwargs):
        raise lane_launch.LaneContextError("scheduler_context_missing")

    monkeypatch.setattr(lane_launch, "capture_lane_scheduler_context", refuse)
    out = runner.launch_harness_lane_work_unit(repo=repo, roadmap=roadmap, plan=plan, assignment=lp._assignment(),
                                               dry_run=False, placement_config_root=cfg_dir)
    assert out["placement"]["status"] == "refused" and out["placement"]["executor"] == "pi"
    (selection,) = _pi_selections(repo)
    assert selection[MARK] is True
    _assert_no_work_unit_state_from(repo, roadmap)
    _assert_held_after_native_work(repo, roadmap, "LANEPLACE")


def test_a_fresh_nested_only_pi_launch_is_promoted_and_stamped(tmp_path):
    """A launch appended now with its selection only in the runner's launch policy is
    promoted and stamped; the same shape written before the cutover (raw, unmarked) is
    still the legacy overlap."""
    from phase_loop_runtime.events import append_work_unit_event
    from phase_loop_runtime.models import WorkUnitEventMetadata, WorkUnitIdentity

    repo, roadmap, plan = _lane_repo(tmp_path)
    append_work_unit_event(repo, WorkUnitEventMetadata(
        identity=WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1),
        status="running", event_type="launch",
        launch_metadata={"plan": str(plan), "policy": {"executor": "pi"}},
    ), roadmap=roadmap, plan=plan)
    (fresh,) = _work_unit_launches(repo)
    assert fresh["selected_executor"] == "pi" and fresh[MARK] is True
    _assert_held_after_native_work(repo, roadmap, "RUNNER")

    historical = _legacy_launch()
    assert "selected_executor" not in historical and MARK not in historical
    assert gr.author_vendors_for_dispatch_events([historical]).overlap_lanes == frozenset({"pi"})


def test_closeout_data_never_supplies_a_selection():
    from phase_loop_runtime.events import _with_routed_provider_marker

    closeout = {"event_kind": "work_unit", "event_type": "closeout", "source": "work_unit_ledger",
                "work_unit": {"launch_metadata": {"policy": {"executor": "pi"}}}}
    assert "selected_executor" not in _with_routed_provider_marker(dict(closeout))
    nested_metadata = {"action": "run", "metadata": {"selected_executor": "pi"}}
    assert MARK not in _with_routed_provider_marker(dict(nested_metadata))


# --- round 5: whole-phase selections, early refusals, the dirty gate, roadmap scope ------

_REDUCER_ONLY_PLAN = (
    "# REDUCE\n\n## Lane Index & Dependencies\n\n"
    "- SL-0 - Reducer; Depends on: (none); Blocks: (none); Parallel-safe: no\n\n"
    "## Lanes\n\n### SL-0 - Reducer\n- **Owned files**: none\n"
    "- **Interfaces provided**: `done.out`\n- **Interfaces consumed**: none\n- **Parallel-safe**: no\n"
)


def _committed_phase(tmp_path, body=None):
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

    repo = make_repo(tmp_path / "phase")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, **({"body": body} if body else {}))
    commit_fixture_paths(repo, "fixture", plan)
    return repo, roadmap


def test_a_serialized_pi_phase_whose_ready_lane_is_native_records_the_phase_selection(tmp_path):
    """The scheduler previews a native reducer lane; the phase dispatch itself selected
    Pi, and that selection is in the ledger before launch.json or the scheduler."""
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _committed_phase(tmp_path, _REDUCER_ONLY_PLAN)
    with patch.object(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file")), \
            patch.object(runner, "launch_with_spec", side_effect=AssertionError("a preview launches nothing")):
        runner.run_loop(repo, roadmap, phase="RUNNER", dry_run=True, executor="pi", lane_scheduler_mode="serialized")
    (selection,) = _pi_selections(repo)
    assert selection["action"] == runner.ROUTED_PHASE_SELECTION_ACTION and selection[MARK] is True
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


def test_a_pi_launch_that_fails_to_spawn_still_leaves_a_stamped_selection(tmp_path):
    from dataclasses import replace as dc_replace

    repo, roadmap = _committed_phase(tmp_path)
    real_spec = runner.build_launch_spec
    preflight_ok = type("Preflight", (), {"ok": True, "metadata": {"probes": []}})()
    with patch.object(runner, "build_launch_spec", lambda req: dc_replace(real_spec(req), available=True, reason=None)), \
            patch.object(runner, "run_auth_preflight", return_value=preflight_ok), \
            patch.object(runner, "launch_with_spec", side_effect=FileNotFoundError("pi-agent-watch")), \
            pytest.raises(FileNotFoundError):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi")
    assert list((repo / ".phase-loop" / "runs").rglob("launch.json")), "launch.json was written"
    selection = next(e for e in _pi_selections(repo) if e["action"] == runner.ROUTED_PHASE_SELECTION_ACTION)
    assert selection[MARK] is True
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


def test_a_live_whole_phase_pi_dispatch_holds(tmp_path):
    from dataclasses import replace as dc_replace

    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap = _committed_phase(tmp_path)
    real_spec = runner.build_launch_spec
    preflight_ok = type("Preflight", (), {"ok": True, "metadata": {"probes": []}})()
    with patch.object(runner, "build_launch_spec", lambda req: dc_replace(real_spec(req), available=True, reason=None)), \
            patch.object(runner, "run_auth_preflight", return_value=preflight_ok), \
            patch.object(runner, "launch_with_spec", return_value=LaunchResult(command=["pi"], returncode=0)):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi")
    selections = _pi_selections(repo)
    assert selections and all(e[MARK] is True for e in selections)
    assert selections[0]["action"] == runner.ROUTED_PHASE_SELECTION_ACTION, "recorded before the launch"
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


def test_a_resumed_pi_work_unit_holds(tmp_path):
    from phase_loop_runtime.models import WorkUnitIdentity

    repo, roadmap, plan = _lane_repo(tmp_path)
    identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
    first = runner.launch_work_unit_attempt(repo, roadmap, plan, identity, policy={"executor": "pi"}, artifacts={})
    runner.write_work_unit_state(repo, replace_state(first, status="blocked"), roadmap=roadmap, plan=plan,
                                 stamp_provenance=False)
    before = len(_pi_selections(repo))
    resumed = runner.resume_work_units(repo, roadmap, plan, "RUNNER")
    assert resumed is not None and resumed.identity.attempt == 2
    assert len(_pi_selections(repo)) > before and all(e[MARK] is True for e in _pi_selections(repo))
    _assert_held_after_native_work(repo, roadmap, "RUNNER")


def replace_state(state, **changes):
    from dataclasses import replace as dc_replace

    return dc_replace(state, **changes)


@pytest.mark.parametrize("guard", ["invalid_placement_config", "jevdrill_adapter"])
def test_an_early_direct_lane_refusal_records_an_explicit_pi_executor_once(tmp_path, monkeypatch, guard):
    from phase_loop_runtime import lane_launch
    from phase_loop_runtime.sandbox_policy import PlacementConfigError

    import test_phase_loop_lane_placement as lp

    lp._patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = lp._make_lane_repo(tmp_path)
    kwargs: dict = {}
    if guard == "invalid_placement_config":
        def invalid(**_k):
            raise PlacementConfigError("invalid")
        monkeypatch.setattr(lane_launch, "lane_placement_mode", invalid)
    else:
        monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **_k: "enabled")
        kwargs["jevdrill_adapter"] = object()
    out = runner.launch_harness_lane_work_unit(repo=repo, roadmap=roadmap, plan=plan, assignment=lp._assignment(),
                                               executor="pi", dry_run=False, **kwargs)
    assert out["placement"]["status"] == "refused" and out["placement"]["executor"] == "pi"
    (selection,) = _pi_selections(repo)
    assert selection[MARK] is True
    _assert_no_work_unit_state_from(repo, roadmap)
    _assert_held_after_native_work(repo, roadmap, "LANEPLACE")


def test_an_early_refusal_with_no_executor_records_no_selection(tmp_path, monkeypatch):
    from phase_loop_runtime import lane_launch
    from phase_loop_runtime.sandbox_policy import PlacementConfigError

    import test_phase_loop_lane_placement as lp

    lp._patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = lp._make_lane_repo(tmp_path)

    def invalid(**_k):
        raise PlacementConfigError("invalid")

    monkeypatch.setattr(lane_launch, "lane_placement_mode", invalid)
    out = runner.launch_harness_lane_work_unit(repo=repo, roadmap=roadmap, plan=plan, assignment=lp._assignment(),
                                               dry_run=False)
    assert out["placement"]["status"] == "refused" and _pi_selections(repo) == []


def test_routed_selections_do_not_displace_dirty_path_ownership_from_the_scan_window(tmp_path):
    from phase_loop_test_utils import make_repo, write_named_roadmap
    from test_phase_loop_start_gate_phase_status import _seed_owner_dirty

    repo = make_repo(tmp_path / "dirty")
    roadmap = write_named_roadmap(repo, (("ALPHA", "Alpha"), ("BETA", "Beta")))
    _seed_owner_dirty(repo, roadmap, "ALPHA", "README.md")
    for _ in range(49):  # BETA rows fill the window; the ownership record is the 50th row
        append_event(repo, LoopEvent(
            timestamp="2026-12-07T00:00:00Z", repo=str(repo), roadmap=str(roadmap), phase="BETA",
            action="run", status="planned", model="m", reasoning_effort="medium", source="fixture",
        ))
    status = {"ALPHA": "executed", "BETA": "planned"}

    def gate():
        return runner._cross_phase_dirty_start_gate(repo, "BETA", status)

    assert gate() is not None and gate()["offending_phase"] == "ALPHA"
    runner._record_routed_lane_selection(
        repo, roadmap, gr_identity("BETA"), "pi", "serialized_preview")
    refusal = gate()
    assert refusal is not None and refusal["offending_phase"] == "ALPHA"


def gr_identity(phase):
    from phase_loop_runtime.models import WorkUnitIdentity

    return WorkUnitIdentity(phase=phase, kind="lane_execute", lane_id="SL-0", attempt=1)


def test_phase_evidence_is_scoped_to_its_roadmap(tmp_path):
    from phase_loop_runtime.events import read_events
    from phase_loop_runtime.models import ModelSelection
    from test_reconcile_work_units_1207 import _write_second_roadmap

    repo, roadmap_a, plan = _lane_repo(tmp_path)
    roadmap_b = _write_second_roadmap(repo, "phase-plans-v2.md")
    runner._record_routed_lane_selection(repo, roadmap_a, gr_identity("RUNNER"), "pi", "serialized_preview")
    _native_dispatch(repo, roadmap_b, "codex", launch={"ok": True})

    assert runner._phase_author_vendors(repo, "RUNNER", roadmap_b) == gr.AuthorVendors(vendors=frozenset({"codex"}))
    assert runner._phase_author_vendors(repo, "RUNNER", roadmap_a).unresolved_lanes == frozenset({"pi"})
    assert gr.author_vendors_for_dispatch_events(read_events(repo)).unresolved_lanes == frozenset({"pi"}), \
        "the train's delta review stays workspace-wide"

    real_gate = gr.governed_planning_gate
    selection = ModelSelection(profile="plan", model="m", effort="medium", source="test")
    with patch.object(runner, "available_panel_legs", return_value=NATIVE_LEGS), \
            patch.object(runner, "governed_planning_gate", lambda **kw: real_gate(**kw, invoke=_agree_invoke([]))):
        assert runner._governed_planning_gate(repo, roadmap_b, "RUNNER", plan, None, selection, "plan") is None
        held = runner._governed_planning_gate(repo, roadmap_a, "RUNNER", plan, None, selection, "plan")
    assert held is not None and held[1].metadata["governed_planning"]["reason"] == gr.AUTHOR_PROVIDER_UNKNOWN


def test_a_record_without_roadmap_identity_still_counts_for_the_phase():
    event = {"phase": "RUNNER", "selected_executor": "pi", MARK: True}
    with patch.object(runner, "read_events", return_value=[event]):
        authors = runner._phase_author_vendors("repo", "RUNNER", "/elsewhere/roadmap.md")
    assert authors.unresolved_lanes == frozenset({"pi"})


def test_a_concurrent_pi_phase_wave_whose_workers_fail_still_holds(tmp_path):
    """A phase wave hands each prepared phase to the worker pool; a worker exception
    prevents the parent from finalizing results, and each phase's Pi selection is still
    in the ledger."""
    from dataclasses import replace as dc_replace

    from test_phase_loop_baml_v1_callers import _repo, _runner_seams

    repo, roadmap, _plans = _repo(str(tmp_path), ("EXTRACT", "IMPORT"))
    real_spec = runner.build_launch_spec

    def launch(_spec, **_kwargs):
        raise FileNotFoundError("pi-agent-watch")

    with _runner_seams(launch), patch("phase_loop_runtime.worker_pool.os.cpu_count", return_value=4), \
            patch.object(runner, "build_launch_spec", lambda req: dc_replace(real_spec(req), available=True, reason=None)), \
            pytest.raises(FileNotFoundError):
        runner.run_loop(repo, roadmap, phase_scheduler_mode="concurrent", max_phases=2, executor="pi")
    assert {e["phase"] for e in _pi_selections(repo)} == {"EXTRACT", "IMPORT"}
    assert all(e[MARK] is True for e in _pi_selections(repo))
    for phase in ("EXTRACT", "IMPORT"):
        _assert_held_after_native_work(repo, roadmap, phase)
