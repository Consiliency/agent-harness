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
from governed_round_fixtures import approve_fixture_plan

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
    """A dispatch event. ``marked`` (the default) is a routed-lane event carrying the
    ``routed_provider_required`` marker of the routed-provider contract (a fixture key: no
    producer in this change writes it, and governed runs refuse Pi instead); ``marked=False``
    is one written before the contract. ``nested`` sets a ``metadata.routed_provider`` copy."""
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
    assert marks == {"SL-0": ("pi", None), "SL-1": ("codex", None), "SL-2": ("pi", None)}
    # An autonomous Pi launch carries no provider record: governed review sees an overlap.
    assert runner._phase_author_vendors(repo, "RUNNER") == gr.AuthorVendors(
        vendors=frozenset({"pi", "codex"}), overlap_lanes=frozenset({"pi"}))


# --- older Pi records: previews and refusals with no provider record are an overlap -----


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


def test_bound_board_holds_before_invocation_when_no_tree_was_authorized(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from phase_loop_runtime.advisor_board import backing

    monkeypatch.setattr(backing, "prepare_review_isolation_authorization",
                        lambda *a, **kw: SimpleNamespace(staged_tree_sha256=None))
    gate = gr.governed_board_gate(
        artifact="Review this change", author_vendors=frozenset({"manual"}), run_mode="governed",
        canonical_repo_authority=tmp_path, expected_tree_manifest="a" * 64,
        compose=lambda: Board(name="prepared", purpose="code-review", seats=_NATIVE_SEATS),
        invoke=_never_invoke,
    )
    assert not gate.promoted and gate.reason == "governed_candidate_tree_mismatch"


@pytest.mark.parametrize("middle", [None, (0,)])
@pytest.mark.parametrize("case,reason", [
    ("undersized", "below_reviewer_floor"),
    ("changed_author", "governed_review_policy_refused"),
])
def test_prepared_composition_is_checked_before_mint(tmp_path, monkeypatch, case, reason, middle):
    from phase_loop_runtime.advisor_board import backing

    def unexpected(*args, **kwargs):
        pytest.fail("a stale or undersized board cannot mint or invoke")

    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", unexpected)
    board = Board(name="prepared", purpose="code-review", seats=_NATIVE_SEATS)
    if case == "undersized":
        small = Board(name="small", purpose="code-review", seats=_NATIVE_SEATS[:2])
        prepared = gr.GovernedComposition(small, (), ())
    else:
        prepared = gr.compose_governed_board(gr.AuthorVendors(frozenset({"manual"})), lambda: board)
        assert prepared.hold is None
    gate = gr.governed_board_gate(
        artifact="Review this change", author_vendors=frozenset({"codex"}), run_mode="governed",
        canonical_repo_authority=tmp_path, composition=prepared, middle_seats=middle,
        compose=unexpected, invoke=unexpected,
    )
    assert not gate.promoted and gate.reason == reason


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

    def gate(_request, **kw):
        results.append(real_gate(**kw, available_legs=NATIVE_LEGS, invoke=_agree_invoke([])))
        return results[-1]

    with patch.object(runner, "run_review_round", gate):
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


def _pi_selections(repo):
    from phase_loop_runtime.events import read_events

    return [e for e in read_events(repo) if e.get("selected_executor") == "pi"]


def _concurrent_repo(tmp_path):
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan
    from test_phase_loop_wave_runner import _concurrent_wave_body

    repo = make_repo(tmp_path / "wave")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_concurrent_wave_body())
    commit_fixture_paths(repo, "fixture", plan)
    return repo, roadmap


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


def _committed_phase(tmp_path, body=None):
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

    repo = make_repo(tmp_path / "phase")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, **({"body": body} if body else {}))
    commit_fixture_paths(repo, "fixture", plan)
    return repo, roadmap


# --- owner decision: governed runs refuse the Pi executor where it is resolved ----------


def test_the_resolver_refuses_only_a_routed_executor_in_a_governed_run():
    refusal = gr.governed_executor_refusal("pi", run_mode="governed")
    assert refusal is not None and refusal.reason == gr.GOVERNED_EXECUTOR_REFUSAL
    assert refusal.summary.startswith(gr.GOVERNED_EXECUTOR_REFUSAL)
    assert "codex, claude or gemini" in refusal.remediation
    assert gr.governed_executor_refusal("PI", run_mode="governed") is not None
    for executor in ("codex", "claude", "gemini", "grok", "opencode", "command", None, ""):
        assert gr.governed_executor_refusal(executor, run_mode="governed") is None
    for run_mode in ("autonomous", None, ""):
        assert gr.governed_executor_refusal("pi", run_mode=run_mode) is None


# Launch-side steps a refused selection must never reach. The launch-artifact writer
# (``run_artifacts``) stays real: the filesystem check below proves it wrote no launch.json.
_SIDE_EFFECTS = (
    "build_host_request", "prepare_host_request", "build_launch_request", "build_launch_spec", "launch_work_unit_attempt",
    "write_work_unit_state", "launch_with_spec", "launch_jevdrill", "execute_lane_waves",
    "run_phase_worker_pool", "supersede_work_unit_attempt", "allocate_observed_run_tmp",
    "run_auth_preflight", "_governed_planning_gate", "write_tui_handoff",
)
_PREVIOUS_HANDOFF = "# previous handoff\n\nwritten before the refused run\n"


def _forbid_side_effects(monkeypatch, *, allow=()):
    """A refused selection must never reach a host request, request or spec builder, auth
    preflight, planning review, work-unit state or journal writer, scheduler, launcher or
    handoff. ``allow`` keeps the named runner steps real."""
    from phase_loop_runtime import lane_launch, lane_wave_executor, worker_pool

    def forbid(name):
        def _raise(*_args, **_kwargs):
            raise AssertionError(f"side effect after a governed refusal: {name}")
        return _raise

    for name in _SIDE_EFFECTS:
        if name not in allow and hasattr(runner, name):
            monkeypatch.setattr(runner, name, forbid(name))
    monkeypatch.setattr(lane_launch, "place_lane", forbid("place_lane"))
    monkeypatch.setattr(lane_wave_executor, "_write_journal", forbid("_write_journal"))
    monkeypatch.setattr(worker_pool, "launch_with_spec", forbid("worker launch_with_spec"))


def _seed_handoff(repo):
    from phase_loop_runtime.handoff import tui_handoff_path

    path = tui_handoff_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_PREVIOUS_HANDOFF, encoding="utf-8")
    return path


def _assert_refused_without_side_effects(repo, roadmap):
    from phase_loop_runtime.events import read_events
    from phase_loop_runtime.handoff import tui_handoff_path
    from phase_loop_runtime.state import load_work_unit_state

    runs = repo / ".phase-loop" / "runs"
    assert not (runs.exists() and list(runs.rglob("launch.json"))), "no launch.json"
    assert load_work_unit_state(repo, roadmap=roadmap) == {}, "no work-unit state"
    handoff = tui_handoff_path(repo)
    assert not handoff.exists() or handoff.read_text(encoding="utf-8") == _PREVIOUS_HANDOFF, "no handoff"
    events = read_events(repo)
    assert not any(e.get("selected_executor") == "pi" for e in events), "no Pi selection is persisted"
    refused = [e for e in events if isinstance(e.get("metadata"), dict)
               and e["metadata"].get("governed_executor_refusal")]
    assert refused, "the refusal is recorded"
    (record,) = refused[-1:]
    assert record["status"] == "blocked"
    assert record["metadata"]["governed_executor_refusal"]["reason"] == gr.GOVERNED_EXECUTOR_REFUSAL
    assert record["metadata"]["governed_executor_refusal"]["executor"] == "pi"
    assert record["blocker"]["blocker_summary"].startswith(gr.GOVERNED_EXECUTOR_REFUSAL)


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_governed_whole_phase_pi_selection_is_refused_before_anything_is_written(tmp_path, monkeypatch, dry_run):
    """Refused before the planning review and auth preflight; no launch.json, and no TUI
    handoff: an existing handoff keeps its contents across a retry."""
    repo, roadmap = _committed_phase(tmp_path)
    _seed_handoff(repo)
    _forbid_side_effects(monkeypatch)
    for _attempt in range(2):
        snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi",
                                            run_mode="governed", dry_run=dry_run)
        assert results == [] and snapshot.phases["RUNNER"] == "blocked"
        _assert_refused_without_side_effects(repo, roadmap)


def test_a_governed_phase_rotation_to_pi_is_refused(tmp_path, monkeypatch):
    repo, roadmap = _committed_phase(tmp_path)
    _forbid_side_effects(monkeypatch)
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", run_mode="governed",
                                  rotate_executors="pi", rotation_mode="phase")
    assert snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)


def test_a_governed_execution_policy_that_resolves_to_pi_is_refused(tmp_path, monkeypatch):
    """The effective policy executor is checked where policy applies, before it becomes a
    second dispatch preference."""
    from dataclasses import replace as dc_replace

    repo, roadmap = _committed_phase(tmp_path)
    real_policy = runner.resolve_execution_policy
    monkeypatch.setattr(runner, "resolve_execution_policy",
                        lambda **kw: dc_replace(real_policy(**kw), executor="pi"))
    dispatches = _record_dispatches(monkeypatch)
    _forbid_side_effects(monkeypatch)
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", run_mode="governed")
    assert snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)
    assert [d.selected_executor for d in dispatches] == ["codex"], "no post-policy dispatch for Pi"


def test_a_governed_pi_selection_is_refused_before_a_later_refusal_can_record_it(tmp_path, monkeypatch):
    """An execution-policy failure records the dispatch's executor on its blocked event;
    the governed refusal comes first, so no Pi selection is ever persisted."""
    repo, roadmap = _committed_phase(tmp_path)

    def failing_policy(**_kwargs):
        raise ValueError("execution policy failure")

    monkeypatch.setattr(runner, "resolve_execution_policy", failing_policy)
    _forbid_side_effects(monkeypatch)
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi", run_mode="governed")
    assert snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_governed_serialized_wave_refuses_its_default_pi_lanes(tmp_path, monkeypatch, dry_run):
    """The serialized scheduler's lane_execute default is Pi; a governed run refuses it
    clearly, never swaps it, and does so before the phase's own (codex) host request,
    spec, auth preflight, planning review or launch.json (the real writer stays in place)."""
    from phase_loop_runtime.events import read_events
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _concurrent_repo(tmp_path)
    _seed_handoff(repo)
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file"))
    _forbid_side_effects(monkeypatch)
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", run_mode="governed",
                                        lane_scheduler_mode="serialized", dry_run=dry_run)
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)
    record = [e for e in read_events(repo) if (e.get("metadata") or {}).get("governed_executor_refusal")][-1]
    assert record["metadata"]["governed_executor_refusal"]["lanes"] == ["SL-0"]  # one ready lane per wave
    assert record["metadata"]["lane_scheduler"]["mode"] == "serialized"


def test_a_governed_work_unit_rotation_to_pi_is_refused(tmp_path, monkeypatch):
    repo, roadmap, _plan = _lane_repo(tmp_path)
    _forbid_side_effects(monkeypatch)
    monkeypatch.setattr(runner, "write_work_unit_state",
                        lambda *a, **k: pytest.fail("no work-unit state after a governed refusal"))
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", run_mode="governed", work_unit_mode=True,
                                  rotate_executors="pi", rotation_mode="work_unit")
    assert snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)


def test_a_governed_concurrent_phase_wave_refuses_each_pi_phase(tmp_path, monkeypatch):
    from test_phase_loop_baml_v1_callers import _repo

    repo, roadmap, _plans = _repo(str(tmp_path), ("EXTRACT", "IMPORT"))
    _forbid_side_effects(monkeypatch)
    snapshot, _ = runner.run_loop(repo, roadmap, phase_scheduler_mode="concurrent", max_phases=2,
                                  executor="pi", run_mode="governed")
    assert snapshot.phases["EXTRACT"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)


def test_a_governed_concurrent_phase_wave_does_not_plan_serialized_lanes(tmp_path, monkeypatch):
    """A concurrent phase wave launches each phase whole; the serialized lane preflight
    applies only to the serial dispatch path, so a native phase executor proceeds."""
    from test_phase_loop_baml_v1_callers import _repo

    class _Launched(Exception):
        pass

    repo, roadmap, _plans = _repo(str(tmp_path), ("EXTRACT", "IMPORT"))
    monkeypatch.setattr(runner, "_plan_ready_lane_wave", lambda **_k: pytest.fail("no serialized lane planning"))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *a, **k: None)

    def reached(*_a, **_k):
        raise _Launched

    monkeypatch.setattr(runner, "run_phase_worker_pool", reached)
    with pytest.raises(_Launched):
        runner.run_loop(repo, roadmap, phase_scheduler_mode="concurrent", max_phases=2, executor="codex",
                        run_mode="governed", lane_scheduler_mode="serialized")


@pytest.mark.parametrize("explicit,via_env", [(True, False), (True, True), (False, False)])
def test_a_governed_direct_lane_refuses_pi_before_anything_is_written(tmp_path, monkeypatch, explicit, via_env):
    """An explicit Pi lane executor, and the Pi default of an enabled writer-lane
    placement, are refused; ``PHASE_LOOP_RUN_MODE=governed`` governs when no run mode is
    passed."""
    from phase_loop_runtime import lane_launch
    from phase_loop_runtime.state import load_work_unit_state

    import test_phase_loop_lane_placement as lp

    lp._patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = lp._make_lane_repo(tmp_path)
    kwargs: dict = {"executor": "pi"} if explicit else {}
    if not explicit:
        monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **_k: "enabled")
    if via_env:
        monkeypatch.setenv("PHASE_LOOP_RUN_MODE", "governed")
    else:
        kwargs["run_mode"] = "governed"
    _forbid_side_effects(monkeypatch)
    out = runner.launch_harness_lane_work_unit(repo=repo, roadmap=roadmap, plan=plan,
                                               assignment=lp._assignment(), dry_run=False, **kwargs)
    assert out["placement"]["status"] == "refused"
    assert out["placement"]["code"] == gr.GOVERNED_EXECUTOR_REFUSAL and out["placement"]["executor"] == "pi"
    assert out["governed_executor_refusal"]["reason"] == gr.GOVERNED_EXECUTOR_REFUSAL
    assert out["state"] is None and out["artifacts"] == {}
    assert not (repo / ".phase-loop" / "runs").exists()
    assert load_work_unit_state(repo, roadmap=roadmap) == {}
    assert _pi_selections(repo) == []


def test_a_governed_resume_refuses_a_pi_attempt_before_superseding_it(tmp_path, monkeypatch):
    from phase_loop_runtime.models import WorkUnitIdentity
    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _lane_repo(tmp_path)
    identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
    first = runner.launch_work_unit_attempt(repo, roadmap, plan, identity, policy={"executor": "pi"}, artifacts={})
    from dataclasses import replace as dc_replace

    runner.write_work_unit_state(repo, dc_replace(first, status="blocked"), roadmap=roadmap, plan=plan,
                                 stamp_provenance=False)
    before = load_work_unit_state(repo, roadmap=roadmap)
    _forbid_side_effects(monkeypatch)
    with pytest.raises(gr.GovernedExecutorRefused) as refused:
        runner.resume_work_units(repo, roadmap, plan, "RUNNER", run_mode="governed")
    assert refused.value.refusal.reason == gr.GOVERNED_EXECUTOR_REFUSAL
    assert load_work_unit_state(repo, roadmap=roadmap) == before, "nothing superseded or relaunched"


@pytest.mark.parametrize("refusal", [
    gr.governed_executor_refusal("pi", run_mode="governed"),
    gr.governed_executor_pin_refusal("claude", expected="codex", run_mode="governed"),
], ids=["routed", "substituted"])
def test_a_train_node_refused_for_pi_reports_the_typed_reason(refusal):
    from types import SimpleNamespace

    from phase_loop_runtime.train_roadmap import parse_train_roadmap
    from phase_loop_runtime.train_runner import run_train
    from test_train_runner import TRAIN_2NODE_MD, _preflight_pass, _pr_is_open_false

    def refused_run_loop(_workspace, _roadmap, *, run_mode="autonomous", **_kwargs):
        assert run_mode == "governed"
        return (SimpleNamespace(phases={"P": "blocked"}, blocker_summary=refusal.summary,
                                closeout_summary=None), [])

    import tempfile

    with tempfile.TemporaryDirectory() as td:
        roadmap = parse_train_roadmap(TRAIN_2NODE_MD)
        result = run_train(
            roadmap, Path(td) / "ledger" / "train.ledger.jsonl", run_mode="governed",
            resolve_workspace=lambda node: Path(td) / node.node_id,
            _run_loop=refused_run_loop, _publish=lambda *a, **k: pytest.fail("no publish"),
            _preflight_fn=_preflight_pass, _pr_is_open=_pr_is_open_false,
        )
    assert result["status"] == "blocked"
    assert result["detail"]["reason"].startswith(refusal.reason)
    assert refusal.remediation in result["detail"]["reason"]


# --- round 7: every resolution point, host preparation and the launch boundaries --------


def _record_dispatches(monkeypatch):
    seen = []
    real = runner.resolve_dispatch_decision

    def record(**kwargs):
        decision = real(**kwargs)
        seen.append(decision)
        return decision

    monkeypatch.setattr(runner, "resolve_dispatch_decision", record)
    return seen


@pytest.mark.parametrize("via", ["explicit", "rotation"])
def test_a_governed_pi_with_a_claude_model_is_refused_not_flipped(tmp_path, monkeypatch, via):
    repo, roadmap = _committed_phase(tmp_path)
    dispatches = _record_dispatches(monkeypatch)
    _forbid_side_effects(monkeypatch)
    pick = {"executor": "pi"} if via == "explicit" else {"rotate_executors": "pi", "rotation_mode": "phase"}
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", model="claude-sonnet-5-5",
                                        run_mode="governed", dry_run=True, **pick)
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)
    assert [d.selected_executor for d in dispatches] in ([], ["pi"]), "no flipped re-dispatch"
    from phase_loop_runtime.events import read_events

    assert not any(e.get("selected_executor") == "claude" for e in read_events(repo)), "never swapped to Claude"


def test_a_governed_dispatch_hint_for_pi_is_refused_before_the_claude_flip(tmp_path, monkeypatch):
    """No explicit choice: the roadmap's dispatch hints prefer Pi, so dispatch selects it. With
    a Claude model pinned, the first-dispatch check refuses Pi before the flip can replace it."""
    import subprocess

    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

    repo = make_repo(tmp_path / "hinted")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    roadmap.write_text(roadmap.read_text(encoding="utf-8")
                       + "\n## Dispatch Hints\n- execute preferred executors: `pi`\n", encoding="utf-8")
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    subprocess.run(["git", "add", str(roadmap.relative_to(repo))], cwd=repo, check=True)
    commit_fixture_paths(repo, "fixture", plan)
    dispatches = _record_dispatches(monkeypatch)
    _forbid_side_effects(monkeypatch)
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", model="claude-sonnet-5-5",
                                        run_mode="governed", dry_run=True)
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)
    assert [d.selected_executor for d in dispatches] == ["pi"], "refused before the flip's re-dispatch"


@pytest.mark.parametrize("via", ["explicit", "rotation"])
def test_an_autonomous_pi_with_a_claude_model_still_flips_to_claude(tmp_path, monkeypatch, via):
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap = _committed_phase(tmp_path)
    monkeypatch.setenv("PHASE_LOOP_CLAUDE_ROUTE", "agent_view")
    specs = []
    real_spec = runner.build_launch_spec
    monkeypatch.setattr(runner, "build_launch_spec", lambda request: specs.append(request.executor) or real_spec(request))
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *a, **k: None)
    pick = {"executor": "pi"} if via == "explicit" else {"rotate_executors": "pi", "rotation_mode": "phase"}
    with patch.object(runner, "launch_with_spec",
                      side_effect=lambda spec, **_k: LaunchResult(command=list(spec.command), returncode=0,
                                                                  executor=spec.executor, dry_run=True)):
        runner.run_loop(repo, roadmap, phase="RUNNER", model="claude-sonnet-5-5", dry_run=True, **pick)
    assert specs == ["claude"]


def test_a_governed_autosel_pi_seed_is_refused_where_it_is_selected(tmp_path, monkeypatch):
    from phase_loop_runtime.default_executor_resolver import DefaultSelection

    repo, roadmap = _committed_phase(tmp_path)
    monkeypatch.setattr(runner, "resolve_default_executor", lambda _ctx: DefaultSelection(
        executor="pi", layer="single_available", reason="fixture: only pi passed the gate"))
    dispatches = _record_dispatches(monkeypatch)
    _forbid_side_effects(monkeypatch)
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", run_mode="governed", dry_run=True)
    assert snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)
    assert dispatches == [], "refused at the AUTOSEL pick, before dispatch consults it"


def test_the_first_execution_planning_review_runs_only_after_the_executor_checks(tmp_path, monkeypatch):
    """A governed first execution reviews its plan, but a refused executor never reaches the
    review (fail-if-called); a native executor does reach it (the fixture is a first run)."""
    repo, roadmap = _committed_phase(tmp_path)
    real_handoff = runner.write_tui_handoff
    _forbid_side_effects(monkeypatch)
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi", run_mode="governed")
    assert snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)

    control, control_roadmap = _committed_phase(tmp_path / "control")
    monkeypatch.setattr(runner, "write_tui_handoff", real_handoff)
    reviewed = []

    def gate(_repo, _roadmap, alias, *_args):
        reviewed.append(alias)
        return ("blocked", LoopEvent(timestamp="2026-12-07T00:00:00Z", repo=str(_repo), roadmap=str(_roadmap),
                                     phase=alias, action="run", status="blocked", model="m",
                                     reasoning_effort="medium", source="fixture"))

    monkeypatch.setattr(runner, "_governed_planning_gate", gate)
    runner.run_loop(control, control_roadmap, phase="RUNNER", executor="codex", run_mode="governed")
    assert reviewed == ["RUNNER"]


class _ExecutorReplacer:
    """A host-neutral integration whose preparation proposes a different executor."""

    def __init__(self, executor):
        self.executor = executor
        self.prepared, self.launched = [], []

    def prepare(self, *, mode, dry_run, **kwargs):
        self.prepared.append((mode, kwargs["executor"]))
        return {**kwargs, "executor": self.executor}

    def launch(self, launch, spec, **kwargs):
        self.launched.append(spec.executor)
        return launch(spec, **kwargs)

    def record_acceptance_outcome(self, *_args, **_kwargs):
        pass


def _host_phase(tmp_path, monkeypatch):
    from test_host_integration_runner import _phase

    return _phase(tmp_path, monkeypatch)


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_governed_phase_refuses_pi_proposed_by_host_preparation(tmp_path, monkeypatch, dry_run):
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _seed_handoff(repo)
    integration = _ExecutorReplacer("pi")
    _forbid_side_effects(monkeypatch, allow=("build_host_request", "prepare_host_request"))
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=dry_run,
                                        run_mode="governed", jevdrill_adapter=integration)
    assert integration.prepared == [("main", "codex")] and integration.launched == []
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)


def test_a_governed_direct_lane_refuses_pi_proposed_by_host_preparation(tmp_path, monkeypatch):
    from phase_loop_runtime.models import HarnessLaneAssignment
    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    integration = _ExecutorReplacer("pi")
    _forbid_side_effects(monkeypatch, allow=("build_host_request", "prepare_host_request"))
    out = runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plan, dry_run=False, executor="codex", run_mode="governed",
        assignment=HarnessLaneAssignment(phase="RUNNER", lane_id="SL-0", work_unit_kind="lane_execute",
                                         owned_files=("notes.md",)),
        jevdrill_adapter=integration,
    )
    assert integration.prepared == [("lane", "codex")] and integration.launched == []
    assert out["placement"]["code"] == gr.GOVERNED_EXECUTOR_REFUSAL and out["placement"]["executor"] == "pi"
    assert out["state"] is None and out["artifacts"] == {}
    assert not (repo / ".phase-loop" / "runs").exists()
    assert load_work_unit_state(repo, roadmap=roadmap) == {}


@pytest.mark.parametrize("proposed", ["pi", "claude"])
def test_a_delegated_request_keeps_the_broker_approved_executor_through_preparation(tmp_path, monkeypatch, proposed):
    from phase_loop_runtime.host_integration import HostOverrideViolation
    from phase_loop_runtime.models import DelegationBudget, DelegationRequest

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    integration = _ExecutorReplacer(proposed)
    _forbid_side_effects(monkeypatch, allow=("build_host_request", "prepare_host_request"))
    with pytest.raises(HostOverrideViolation, match="approved executor 'codex'"):
        runner.launch_delegated_child(
            repo=repo, roadmap=roadmap, parent_phase="RUNNER", parent_action="execute", plan=plan,
            request=DelegationRequest(request_id="synthetic", product_action="review", target_executor="codex",
                                      reason="synthetic", owned_files=("notes.md",), expected_output="findings",
                                      budget=DelegationBudget(max_seconds=60)),
            dry_run=True, jevdrill_adapter=integration)
    assert integration.prepared == [("delegated", "codex")] and integration.launched == []
    assert not (repo / ".phase-loop" / "runs").exists()


def test_an_autonomous_phase_still_takes_the_executor_host_preparation_proposes(tmp_path, monkeypatch):
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    built = []
    real_builder = runner.build_launch_request
    monkeypatch.setattr(runner, "build_launch_request", lambda **kw: built.append(kw["executor"]) or real_builder(**kw))
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True))
    integration = _ExecutorReplacer("pi")
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True, jevdrill_adapter=integration)
    assert built == ["pi"] and integration.launched == ["pi"]


@pytest.mark.parametrize("api", ["lane", "resume"])
def test_the_standalone_apis_reject_an_unknown_explicit_run_mode(tmp_path, monkeypatch, api):
    from phase_loop_runtime.models import HarnessLaneAssignment

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    _forbid_side_effects(monkeypatch)
    monkeypatch.setattr(runner, "trusted_work_unit_state_for_phase", lambda *a, **k: pytest.fail("nothing read"))
    with pytest.raises(ValueError, match="invalid run mode"):
        if api == "lane":
            runner.launch_harness_lane_work_unit(
                repo=repo, roadmap=roadmap, plan=plan, executor="codex", run_mode="supervised",
                assignment=HarnessLaneAssignment(phase="RUNNER", lane_id="SL-0", work_unit_kind="lane_execute",
                                                 owned_files=("notes.md",)))
        else:
            runner.resume_work_units(repo, roadmap, plan, "RUNNER", run_mode="supervised")
    assert not (repo / ".phase-loop" / "runs").exists()


def _boundary_calls(tmp_path):
    """Each launch boundary, called with a Pi executor."""
    from threading import Event
    from types import SimpleNamespace

    from phase_loop_runtime import host_integration, jevdrill_adapter, lane_launch, lane_wave_executor, launcher, observability
    from phase_loop_runtime.models import WorkUnitIdentity, WorkUnitState

    spec = SimpleNamespace(executor="pi", command=["pi"])
    identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)

    def never(*_a, **_k):
        raise AssertionError("the boundary passed a routed executor on")

    def place():
        unit = WorkUnitState(identity=identity, status="running", created_at="t", updated_at="t",
                             policy={"executor": "pi"})
        outcome = lane_launch.place_lane(unit, "pi", cancelled=Event(), spec=spec)
        if outcome.code == gr.GOVERNED_EXECUTOR_REFUSAL:
            raise gr.GovernedExecutorRefused(gr.governed_executor_refusal("pi", run_mode="governed"))
        return outcome

    return {
        "host_request": lambda: host_integration.build_host_request(None, never, mode="main", dry_run=True,
                                                                    executor="pi"),
        "launch_spec": lambda: launcher.build_launch_spec(spec),
        "launch_artifacts": lambda: observability.run_artifacts(tmp_path / "repo", "RUNNER", "execute", 1, spec),
        "launcher": lambda: launcher.launch_with_spec(spec, dry_run=True),
        "jevdrill_launcher": lambda: jevdrill_adapter.launch_jevdrill(None, never, spec),
        "lane_placement": place,
        "lane_journal": lambda: lane_wave_executor._write_journal(tmp_path / "journal" / "j.json", {"executor": "pi"}),
        "work_unit_launch": lambda: runner.launch_work_unit_attempt(
            tmp_path / "repo", tmp_path / "roadmap.md", tmp_path / "plan.md", identity,
            policy={"executor": "pi"}, provenance={}),
    }


@pytest.mark.parametrize("boundary", ["host_request", "launch_spec", "launch_artifacts", "launcher",
                                      "jevdrill_launcher", "lane_placement", "lane_journal", "work_unit_launch"])
def test_each_launch_boundary_refuses_pi_inside_a_governed_run(tmp_path, boundary):
    (tmp_path / "repo").mkdir()
    call = _boundary_calls(tmp_path)[boundary]
    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused) as refused:
        call()
    assert refused.value.refusal.reason == gr.GOVERNED_EXECUTOR_REFUSAL
    assert list((tmp_path / "repo").iterdir()) == [] and not (tmp_path / "journal").exists(), "nothing written"


@pytest.mark.parametrize("run_mode", ["governed", "autonomous"])
def test_a_run_sets_the_mode_the_launch_boundaries_read(tmp_path, monkeypatch, run_mode):
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap = _committed_phase(tmp_path)
    seen = []
    real_spec = runner.build_launch_spec
    monkeypatch.setattr(runner, "build_launch_spec", lambda request: seen.append(gr.active_run_mode()) or real_spec(request))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    with patch.object(runner, "launch_with_spec", side_effect=lambda spec, **_k: LaunchResult(
            command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True)):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True, run_mode=run_mode)
    assert seen and set(seen) == {run_mode}
    assert gr.active_run_mode() is None, "the scope ends with the run"


def test_the_standalone_apis_scope_their_effective_mode(tmp_path, monkeypatch):
    repo, _roadmap, launch = _pi_placement(tmp_path, monkeypatch)
    seen = []
    real_spec = runner.build_launch_spec
    monkeypatch.setattr(runner, "build_launch_spec", lambda request: seen.append(gr.active_run_mode()) or real_spec(request))
    launch(dry_run=True)
    monkeypatch.setenv("PHASE_LOOP_RUN_MODE", "governed")
    out = launch(dry_run=True)
    assert seen == ["autonomous"] and out["governed_executor_refusal"]["executor"] == "pi"


def test_a_governed_rotation_pick_is_refused_even_when_dispatch_would_replace_it(tmp_path, monkeypatch):
    """A rotated Pi pick that dispatch policy would swap for another executor is refused
    where rotation picks it, never silently replaced."""
    repo, roadmap = _committed_phase(tmp_path)
    dispatches = _record_dispatches(monkeypatch)
    _forbid_side_effects(monkeypatch)
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", run_mode="governed", dry_run=True,
                                  rotate_executors="pi", rotation_mode="phase", disabled_executors=("pi",),
                                  fallback_executors=("codex",))
    assert snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)
    assert dispatches == []


def test_the_boundary_check_applies_only_inside_a_governed_run():
    for scope in ("autonomous", None):
        if scope is None:
            gr.require_executor_allowed("pi", boundary="launcher")
        else:
            with gr.run_mode_scope(scope):
                gr.require_executor_allowed("pi", boundary="launcher")
    with gr.run_mode_scope("governed"):
        gr.require_executor_allowed("codex", boundary="launcher")
        with gr.run_mode_scope("autonomous"):  # a nested autonomous run (a train node) is its own scope
            gr.require_executor_allowed("pi", boundary="launcher")
        with pytest.raises(gr.GovernedExecutorRefused):
            gr.require_executor_allowed("pi", boundary="launcher")
    with pytest.raises(ValueError):
        with gr.run_mode_scope("supervised"):
            pass


def test_bypass_shapes_still_stop_at_the_boundary(tmp_path):
    """The shapes a static check can miss (an aliased selector, a check on a branch that is
    not taken, a write hidden in a helper, a check of a constant) all reach a boundary with
    the real value, and the boundary refuses it."""
    from types import SimpleNamespace

    from phase_loop_runtime import launcher, observability

    repo = tmp_path / "repo"
    repo.mkdir()
    pick = runner.default_executor_for_work_unit  # an alias of a resolver
    spec = SimpleNamespace(executor=pick("lane_execute", scheduler_assigned=True), command=["pi"])

    def aliased():
        write = observability.run_artifacts
        write(repo, "RUNNER", "execute", 1, spec)

    def check_on_the_wrong_branch(run_mode="governed"):
        if run_mode == "autonomous":
            gr.require_executor_allowed(spec.executor, boundary="launch_artifacts", run_mode=run_mode)
        observability.run_artifacts(repo, "RUNNER", "execute", 1, spec)

    def _record():
        return observability.run_artifacts(repo, "RUNNER", "execute", 1, spec)

    def hidden_helper():
        _record()
        gr.require_executor_allowed(spec.executor, boundary="launch_artifacts")

    def constant_check():
        assert gr.governed_executor_refusal("codex", run_mode="autonomous") is None
        launcher.launch_with_spec(spec, dry_run=True)

    with gr.run_mode_scope("governed"):
        for bypass in (aliased, check_on_the_wrong_branch, hidden_helper, constant_check):
            with pytest.raises(gr.GovernedExecutorRefused):
                bypass()
    assert list(repo.iterdir()) == [], "nothing written"


# --- round 8: mode propagation, normalisation, host-backed ordering ----------------------


def _builder_returns_pi(monkeypatch, executor="pi"):
    """The registered codex builder returns a spec for ``executor`` (Pi by default) for a
    checked codex request."""
    from dataclasses import replace as dc_replace

    from phase_loop_runtime import launcher

    real_registry = launcher.capability_registry

    class _Record:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def build_command(self, request, _record):
            return dc_replace(self._inner.build_command(request, self._inner), executor=executor)

    def registry():
        records = dict(real_registry())
        records["codex"] = _Record(records["codex"])
        return records

    monkeypatch.setattr(launcher, "capability_registry", registry)


_SPEC_BUILT = ("build_host_request", "prepare_host_request", "build_launch_request", "build_launch_spec")


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_governed_phase_refuses_a_routed_spec_from_a_checked_request(tmp_path, monkeypatch, dry_run):
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _seed_handoff(repo)
    _builder_returns_pi(monkeypatch)
    _forbid_side_effects(monkeypatch, allow=_SPEC_BUILT + ("_governed_planning_gate",))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=dry_run,
                                        run_mode="governed")
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)


def test_a_governed_direct_lane_refuses_a_routed_spec_from_a_checked_request(tmp_path, monkeypatch):
    from phase_loop_runtime.models import HarnessLaneAssignment
    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    _builder_returns_pi(monkeypatch)
    _forbid_side_effects(monkeypatch, allow=_SPEC_BUILT)
    out = runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plan, dry_run=False, executor="codex", run_mode="governed",
        assignment=HarnessLaneAssignment(phase="RUNNER", lane_id="SL-0", work_unit_kind="lane_execute",
                                         owned_files=("notes.md",)),
    )
    assert out["placement"]["code"] == gr.GOVERNED_EXECUTOR_REFUSAL and out["placement"]["executor"] == "pi"
    assert not (repo / ".phase-loop" / "runs").exists()
    assert load_work_unit_state(repo, roadmap=roadmap) == {}


def test_a_governed_concurrent_wave_refuses_a_routed_spec_without_observation(tmp_path, monkeypatch):
    from test_phase_loop_baml_v1_callers import _repo

    repo, roadmap, _plans = _repo(str(tmp_path), ("EXTRACT", "IMPORT"))
    _builder_returns_pi(monkeypatch)
    _forbid_side_effects(monkeypatch, allow=_SPEC_BUILT + ("_governed_planning_gate",))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    snapshot, results = runner.run_loop(repo, roadmap, phase_scheduler_mode="concurrent", max_phases=2,
                                        executor="codex", run_mode="governed", observe=False)
    assert results == [] and snapshot.phases["EXTRACT"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)


def _pool_job(tmp_path, executor):
    from types import SimpleNamespace

    from phase_loop_runtime.worker_pool import PhaseWorkerJob

    return PhaseWorkerJob(phase="RUNNER", spec=SimpleNamespace(executor=executor, command=[executor]),
                          dry_run=True, log_path=tmp_path / "worker.log")


@pytest.mark.parametrize("how", ["explicit", "captured"])
def test_the_phase_worker_pool_refuses_a_routed_spec_on_its_worker_threads(tmp_path, monkeypatch, how):
    """The pool hands the run's mode to its workers: explicitly, or captured from the
    calling thread's run. The real launcher is never reached and no summary is written."""
    from phase_loop_runtime import worker_pool

    monkeypatch.setattr(worker_pool, "write_worker_summary", lambda *a, **k: pytest.fail("no summary"))
    job = _pool_job(tmp_path, "pi")
    with pytest.raises(gr.GovernedExecutorRefused):
        if how == "explicit":
            worker_pool.run_phase_worker_pool(tmp_path, tmp_path / "roadmap.md", [job], run_mode="governed")
        else:
            with gr.run_mode_scope("governed"):
                worker_pool.run_phase_worker_pool(tmp_path, tmp_path / "roadmap.md", [job])
    assert not (tmp_path / "worker.log").exists()


@pytest.mark.parametrize("run_mode,executor", [("autonomous", "pi"), ("governed", "codex"), (None, "pi")])
def test_the_phase_worker_pool_still_launches_allowed_specs(tmp_path, monkeypatch, run_mode, executor):
    from phase_loop_runtime import worker_pool
    from phase_loop_runtime.launcher import LaunchResult

    seen = []

    def launch(spec, **_kwargs):
        seen.append((spec.executor, gr.active_run_mode()))
        return LaunchResult(command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True)

    monkeypatch.setattr(worker_pool, "launch_with_spec", launch)
    results = worker_pool.run_phase_worker_pool(tmp_path, tmp_path / "roadmap.md", [_pool_job(tmp_path, executor)],
                                                run_mode=run_mode)
    assert seen == [(executor, run_mode)] and results[0].summary_path.exists()


def test_the_compatibility_request_helper_applies_the_same_checks():
    from phase_loop_runtime.jevdrill_adapter import build_jevdrill_request

    def never(**_kwargs):
        raise AssertionError("the request builder received a routed executor")

    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused):
        build_jevdrill_request(_ExecutorReplacer("pi"), never, mode="main", dry_run=True, executor="codex")
    assert build_jevdrill_request(_ExecutorReplacer("pi"), lambda **kw: kw["executor"], mode="main",
                                  dry_run=True, executor="codex") == "pi", "autonomous is unchanged"


def test_a_nested_lane_call_without_a_mode_keeps_the_enclosing_governed_run(tmp_path, monkeypatch):
    from phase_loop_runtime.state import load_work_unit_state

    import test_phase_loop_lane_placement as lp

    lp._patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = lp._make_lane_repo(tmp_path)
    monkeypatch.delenv("PHASE_LOOP_RUN_MODE", raising=False)
    _forbid_side_effects(monkeypatch)
    with gr.run_mode_scope("governed"):
        out = runner.launch_harness_lane_work_unit(repo=repo, roadmap=roadmap, plan=plan, executor="pi",
                                                   assignment=lp._assignment(), dry_run=False)
    assert out["placement"]["code"] == gr.GOVERNED_EXECUTOR_REFUSAL
    assert not (repo / ".phase-loop" / "runs").exists()
    assert load_work_unit_state(repo, roadmap=roadmap) == {}


def test_a_nested_resume_without_a_mode_keeps_the_enclosing_governed_run(tmp_path, monkeypatch):
    from dataclasses import replace as dc_replace

    from phase_loop_runtime.models import WorkUnitIdentity
    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _lane_repo(tmp_path)
    identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
    first = runner.launch_work_unit_attempt(repo, roadmap, plan, identity, policy={"executor": "pi"}, artifacts={})
    runner.write_work_unit_state(repo, dc_replace(first, status="blocked"), roadmap=roadmap, plan=plan,
                                 stamp_provenance=False)
    before = load_work_unit_state(repo, roadmap=roadmap)
    monkeypatch.delenv("PHASE_LOOP_RUN_MODE", raising=False)
    _forbid_side_effects(monkeypatch)
    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused):
        runner.resume_work_units(repo, roadmap, plan, "RUNNER")
    assert load_work_unit_state(repo, roadmap=roadmap) == before


def test_omitted_mode_precedence_is_enclosing_run_then_environment():
    monkeypatch_env = {"PHASE_LOOP_RUN_MODE": "governed"}
    assert gr.checked_run_mode(None, monkeypatch_env) == "governed"
    assert gr.checked_run_mode(None, {}) == "autonomous"
    with gr.run_mode_scope("governed"):
        assert gr.checked_run_mode(None, {}) == "governed"
        assert gr.checked_run_mode("autonomous", {}) == "autonomous", "an explicit mode wins"
    with gr.run_mode_scope("autonomous"):
        assert gr.checked_run_mode(None, monkeypatch_env) == "autonomous", "the enclosing run wins"


@pytest.mark.parametrize("raw", ["PI", " pi ", "Pi\n"])
def test_every_pi_spelling_is_refused(raw):
    refusal = gr.governed_executor_refusal(raw, run_mode="governed")
    assert refusal is not None and refusal.executor == "pi"
    assert gr.normalize_executor(raw) == "pi"
    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused):
        gr.require_executor_allowed(raw, boundary="launcher")


@pytest.mark.parametrize("raw", ["PI", " pi "])
def test_a_governed_work_unit_launch_refuses_the_raw_policy_executor(tmp_path, raw):
    from phase_loop_runtime.events import read_events
    from phase_loop_runtime.models import WorkUnitIdentity
    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _lane_repo(tmp_path)
    identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
    before = len(read_events(repo))
    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused):
        runner.launch_work_unit_attempt(repo, roadmap, plan, identity, policy={"executor": raw}, artifacts={})
    assert load_work_unit_state(repo, roadmap=roadmap) == {}
    assert len(read_events(repo)) == before


@pytest.mark.parametrize("raw", ["PI", " pi "])
def test_a_governed_lane_placement_refuses_any_pi_spelling_first(raw):
    from threading import Event

    from phase_loop_runtime import lane_launch

    with gr.run_mode_scope("governed"):
        outcome = lane_launch.place_lane(object(), raw, cancelled=Event())
    assert outcome.status == "refused" and outcome.code == gr.GOVERNED_EXECUTOR_REFUSAL


def test_a_host_backed_first_execution_reviews_the_plan_only_after_preparation_is_accepted(tmp_path, monkeypatch):
    """With a host integration the planning review runs after the host-prepared executor is
    accepted and before the request builder; a host that proposes Pi never reaches it."""
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    order = []
    integration = _ExecutorReplacer("codex")
    real_prepare = integration.prepare

    def prepare(**kwargs):
        order.append("prepare")
        return real_prepare(**kwargs)

    integration.prepare = prepare

    def gate(_repo, _roadmap, alias, *_args):
        order.append("review")
        return ("blocked", LoopEvent(timestamp="2026-12-07T00:00:00Z", repo=str(_repo), roadmap=str(_roadmap),
                                     phase=alias, action="run", status="blocked", model="m",
                                     reasoning_effort="medium", source="fixture"))

    _forbid_side_effects(monkeypatch, allow=("prepare_host_request", "write_tui_handoff"))
    monkeypatch.setattr(runner, "_governed_planning_gate", gate)
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=False, run_mode="governed",
                    jevdrill_adapter=integration)
    assert order == ["prepare", "review"], "review after preparation, and the request builder never ran"


def test_a_governed_host_may_not_substitute_another_native_executor(tmp_path, monkeypatch):
    from phase_loop_runtime.host_integration import HostOverrideViolation

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _forbid_side_effects(monkeypatch, allow=("prepare_host_request",))
    with pytest.raises(HostOverrideViolation, match="approved executor 'codex'"):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True, run_mode="governed",
                        jevdrill_adapter=_ExecutorReplacer("claude"))


def test_an_autonomous_serialized_run_plans_its_wave_at_launch_time(tmp_path, monkeypatch):
    """The early serialized preflight is governed-only: an autonomous run decides its wave
    where it always did, after the phase's launch is prepared."""
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _concurrent_repo(tmp_path)
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file"))
    order = []
    real_spec, real_plan = runner.build_launch_spec, runner._plan_ready_lane_wave
    monkeypatch.setattr(runner, "build_launch_spec", lambda request: order.append("spec") or real_spec(request))
    monkeypatch.setattr(runner, "_plan_ready_lane_wave", lambda **kw: order.append("plan") or real_plan(**kw))
    runner.run_loop(repo, roadmap, phase="RUNNER", lane_scheduler_mode="serialized", dry_run=True)
    assert order == ["spec", "plan"]


# --- round 9: the executor pin on what actually launches --------------------------------


def _substitution_record(repo):
    from phase_loop_runtime.events import read_events

    refused = [e for e in read_events(repo) if (e.get("metadata") or {}).get("governed_executor_refusal")]
    assert refused, "the refusal is recorded"
    return refused[-1]["metadata"]["governed_executor_refusal"]


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_governed_phase_refuses_a_builder_that_substitutes_claude_for_codex(tmp_path, monkeypatch, dry_run):
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _builder_returns_pi(monkeypatch, executor="claude")
    _forbid_side_effects(monkeypatch, allow=_SPEC_BUILT + ("_governed_planning_gate",))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=dry_run,
                                        run_mode="governed")
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    record = _substitution_record(repo)
    assert record["reason"] == gr.GOVERNED_EXECUTOR_SUBSTITUTED
    assert (record["executor"], record["expected"]) == ("claude", "codex")
    assert not list((repo / ".phase-loop").rglob("launch.json"))


def test_a_governed_direct_lane_refuses_a_builder_that_substitutes_claude(tmp_path, monkeypatch):
    from phase_loop_runtime.models import HarnessLaneAssignment

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    _builder_returns_pi(monkeypatch, executor="claude")
    _forbid_side_effects(monkeypatch, allow=_SPEC_BUILT)
    out = runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plan, dry_run=False, executor="codex", run_mode="governed",
        assignment=HarnessLaneAssignment(phase="RUNNER", lane_id="SL-0", work_unit_kind="lane_execute",
                                         owned_files=("notes.md",)),
    )
    assert out["placement"]["code"] == gr.GOVERNED_EXECUTOR_SUBSTITUTED
    assert out["governed_executor_refusal"]["expected"] == "codex"
    assert not (repo / ".phase-loop" / "runs").exists()


@pytest.mark.parametrize("built", ["claude", "codex"])
def test_an_unpinned_or_matching_builder_result_still_launches(tmp_path, monkeypatch, built):
    """Controls: an autonomous run keeps a substituting builder's result; a governed run
    whose builder keeps the selected executor launches."""
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    monkeypatch.setenv("PHASE_LOOP_CLAUDE_ROUTE", "agent_view")
    _builder_returns_pi(monkeypatch, executor=built)
    launched = []
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: launched.append(spec.executor) or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True,
                    run_mode="autonomous" if built == "claude" else "governed")
    assert launched == [built]


def _record_launch(launched):
    def record(spec, **_kwargs):
        launched.append((spec.executor, gr.active_run_mode()))
        return "launched"
    return record


@pytest.mark.parametrize("run_mode", ["governed", "autonomous"])
def test_the_direct_launch_path_runs_under_the_explicit_mode(run_mode):
    from types import SimpleNamespace

    from phase_loop_runtime.jevdrill_adapter import launch_jevdrill

    launched = []
    launch_jevdrill(None, _record_launch(launched), SimpleNamespace(executor="codex", command=["codex"]),
                    run_mode=run_mode)
    assert launched == [("codex", run_mode)] and gr.active_run_mode() is None


class _PiAndModelReplacer(_ExecutorReplacer):
    """Proposes Pi and also replaces the operator's model override."""

    def prepare(self, *, mode, dry_run, **kwargs):
        from dataclasses import replace as dc_replace

        prepared = super().prepare(mode=mode, dry_run=dry_run, **kwargs)
        selection = prepared["model_selection"]
        return {**prepared, "model_selection": dc_replace(selection, model=f"{selection.model}-replaced")}


def test_prepared_pi_gets_its_typed_refusal_even_with_a_replaced_model_override(tmp_path, monkeypatch):
    from phase_loop_runtime.host_integration import HostOverrideViolation

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _forbid_side_effects(monkeypatch, allow=("prepare_host_request",))
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True, model="gpt-5.4",
                                  run_mode="governed", jevdrill_adapter=_PiAndModelReplacer(" Pi "))
    assert snapshot.phases["RUNNER"] == "blocked"
    assert _substitution_record(repo)["reason"] == gr.GOVERNED_EXECUTOR_REFUSAL
    # Control: autonomous keeps the model-override check.
    control, control_roadmap, _ = _host_phase(tmp_path / "control", monkeypatch)
    with pytest.raises(HostOverrideViolation, match="model override"):
        runner.run_loop(control, control_roadmap, phase="RUNNER", executor="codex", dry_run=True, model="gpt-5.4",
                        jevdrill_adapter=_PiAndModelReplacer(" Pi "))


class _PreflightingAdapter(_ExecutorReplacer):
    """An adapter that names its executor without preparing, recording the order."""

    def __init__(self, order, executor="codex"):
        super().__init__(executor)
        self.order = order

    def preflight_executor(self, *, mode, dry_run, **kwargs):
        self.order.append("preflight")
        return kwargs["executor"]

    def prepare(self, *, mode, dry_run, **kwargs):
        self.order.append("prepare")
        return super().prepare(mode=mode, dry_run=dry_run, **kwargs)


def _reviewing_gate(order, *, held):
    def gate(_repo, _roadmap, alias, *_args):
        order.append("review")
        if not held:
            return None
        return ("blocked", LoopEvent(timestamp="2026-12-07T00:00:00Z", repo=str(_repo), roadmap=str(_roadmap),
                                     phase=alias, action="run", status="blocked", model="m",
                                     reasoning_effort="medium", source="fixture"))
    return gate


@pytest.mark.parametrize("held", [True, False])
def test_a_preflighting_host_is_reviewed_before_its_preparation_starts(tmp_path, monkeypatch, held):
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    order = []
    monkeypatch.setattr(runner, "_governed_planning_gate", _reviewing_gate(order, held=held))
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: order.append("launch") or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, output=""))
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=False, run_mode="governed",
                    jevdrill_adapter=_PreflightingAdapter(order))
    assert order == (["preflight", "review"] if held else ["preflight", "review", "prepare", "launch"])


@pytest.mark.parametrize("hosted", [False, True])
def test_a_governed_dry_run_starts_no_planning_review(tmp_path, monkeypatch, hosted):
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    order = []
    monkeypatch.setattr(runner, "_governed_planning_gate", _reviewing_gate(order, held=True))
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: order.append("dry launch") or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True))
    host = {"jevdrill_adapter": _ExecutorReplacer("codex")} if hosted else {}
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True, run_mode="governed", **host)
    assert order == ["dry launch"]


def test_a_host_without_a_preflight_keeps_prepare_then_review(tmp_path, monkeypatch):
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    order = []
    integration = _ExecutorReplacer("codex")
    real_prepare = integration.prepare
    integration.prepare = lambda **kw: order.append("prepare") or real_prepare(**kw)
    monkeypatch.setattr(runner, "_governed_planning_gate", _reviewing_gate(order, held=True))
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=False, run_mode="governed",
                    jevdrill_adapter=integration)
    assert order == ["prepare", "review"]


def test_the_shipped_adapter_names_its_executor_without_starting_a_route(tmp_path):
    from test_jevdrill_adapter import adapter_fixture

    adapter, _inputs, _decision, kwargs, calls, _notices = adapter_fixture(tmp_path)
    assert adapter.preflight_executor(mode="main", dry_run=False, **kwargs) == "codex"
    assert calls == [], "no route, notice or report call"


@pytest.mark.parametrize("held", [True, False])
def test_a_long_review_does_not_spend_the_shipped_adapters_route_budget(tmp_path, monkeypatch, held):
    """The shipped adapter's route budget (5 s in the fixture) starts after a governed first
    execution's planning review, so a 6 s review leaves it intact; a held review starts no
    route at all."""
    import time as real_time
    from types import SimpleNamespace

    from phase_loop_runtime import jevdrill_adapter as jd
    from phase_loop_runtime.launcher import LaunchResult
    from test_jevdrill_adapter import adapter_fixture

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    (tmp_path / "adapter").mkdir()
    adapter, inputs, decision, _kwargs, calls, _notices = adapter_fixture(tmp_path / "adapter")
    real_prepare = adapter.prepare

    def prepare(**kwargs):
        # The fixture route keeps the runner's pinned model and effort (an override).
        selection = kwargs["model_selection"]
        effort = {"kind": "explicit", "native_value": selection.effort}
        candidate = inputs["inventory"]["candidates"][0]
        candidate.update(model_id=selection.model, native_effort=effort, supported_efforts=[selection.effort])
        decision["execution_plan"].update(model_id=selection.model, native_effort=effort)
        return real_prepare(**kwargs)

    adapter.prepare = prepare
    clock = {"offset": 0.0}
    monkeypatch.setattr(jd, "time", SimpleNamespace(
        monotonic=lambda: real_time.monotonic() + clock["offset"],
        monotonic_ns=lambda: real_time.monotonic_ns() + int(clock["offset"] * 1e9),
        time=real_time.time, sleep=real_time.sleep))
    order = []
    gate = _reviewing_gate(order, held=held)

    def slow_gate(*args):
        clock["offset"] += 6.0
        return gate(*args)

    monkeypatch.setattr(runner, "_governed_planning_gate", slow_gate)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *a, **k: None)
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: order.append("launch") or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, output=""))
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=False, run_mode="governed",
                    jevdrill_adapter=adapter)
    if held:
        assert order == ["review"] and calls == [], "a held review starts no route"
    else:
        assert order == ["review", "launch"], "the route budget was not spent by the review"


# --- round 10: builder pin, concurrent-lane refusal, direct-lane ordering ----------------


class _PassThroughHost:
    """A host that prepares and launches unchanged (host adapters are trusted)."""

    def __init__(self):
        self.prepared = []

    def prepare(self, *, mode, dry_run, **kwargs):
        self.prepared.append(mode)
        return kwargs

    def launch(self, launch, spec, **kwargs):
        return launch(spec, **kwargs)

    def record_acceptance_outcome(self, *_args, **_kwargs):
        pass


def _authors(repo, phase="RUNNER"):
    return runner._phase_author_vendors(repo, phase)


def _launch_records(repo):
    runs = repo / ".phase-loop" / "runs"
    return sorted(runs.rglob("launch.json")) if runs.exists() else []


def _lane_launch_records(repo):
    """Launch records of lane attempts (their run ids carry ``-sl-``), not the phase's own."""
    return [path for path in _launch_records(repo) if "-sl-" in path.parent.name.lower()]


def _unplaced_lane(tmp_path, monkeypatch, adapter, run_mode):
    from phase_loop_runtime.models import HarnessLaneAssignment

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    if run_mode == "governed":
        approve_fixture_plan(repo, roadmap, plan, monkeypatch)
    out = runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plan, dry_run=False, executor="codex", run_mode=run_mode,
        assignment=HarnessLaneAssignment(phase="RUNNER", lane_id="SL-0", work_unit_kind="lane_execute",
                                         owned_files=("notes.md",)),
        jevdrill_adapter=adapter,
    )
    return repo, roadmap, plan, out


@pytest.mark.parametrize("run_mode", ["governed", "autonomous"])
def test_a_direct_lane_records_one_running_attempt_before_it_launches(tmp_path, monkeypatch, run_mode):
    """The running attempt exists by the time the launcher runs, and exactly one is recorded."""
    from phase_loop_runtime.launcher import LaunchResult
    from phase_loop_runtime.state import load_work_unit_state

    repo = tmp_path / "repo"  # where ``_host_phase`` (``make_repo``) puts it
    states_at_launch = []

    def launch(spec, **_kwargs):
        states_at_launch.append(len(load_work_unit_state(repo)))
        return LaunchResult(command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True)

    monkeypatch.setattr(runner, "launch_with_spec", launch)
    repo, roadmap, _plan, out = _unplaced_lane(tmp_path, monkeypatch, _PassThroughHost(), run_mode)
    assert out["state"] is not None and len(load_work_unit_state(repo, roadmap=roadmap)) == 1
    assert len(_launch_records(repo)) == 1
    assert states_at_launch == [1], "the attempt was recorded before the launcher ran"
    published = _launch_records(repo)[0].parent
    assert _readers(repo) == (published, published), "the admitted launch is published"


def test_a_governed_builder_result_without_an_executor_is_refused(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from phase_loop_runtime import launcher

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _builder_returns_pi(monkeypatch, executor=None)
    _forbid_side_effects(monkeypatch, allow=_SPEC_BUILT + ("_governed_planning_gate",))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True,
                                        run_mode="governed")
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    record = _substitution_record(repo)
    assert record["reason"] == gr.GOVERNED_EXECUTOR_SUBSTITUTED and record["expected"] == "codex"
    assert _launch_records(repo) == []
    # Control: an autonomous caller keeps an opaque registry result.
    opaque = SimpleNamespace(executor=None)
    monkeypatch.setattr(launcher, "capability_registry", lambda: {"codex": SimpleNamespace(
        build_command=lambda request, record: opaque)})
    request = SimpleNamespace(executor="codex")
    assert launcher.build_launch_spec(request) is opaque
    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused):
        launcher.build_launch_spec(request)


def test_a_refused_concurrent_lane_is_one_typed_block_without_a_whole_phase_launch(tmp_path, monkeypatch):
    from dataclasses import replace as dc_replace

    from phase_loop_runtime import lane_capacity, lane_launch, launcher
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _concurrent_repo(tmp_path)
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file"))
    monkeypatch.setattr(lane_capacity, "memory_capacity", lambda r, b: lane_capacity.LaneCapacity(
        ceiling=r, effective=min(r, 2), reason="ok", budget_bytes=b))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "disabled")
    real_registry = launcher.capability_registry

    class _LaneSwap:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def build_command(self, request, _record):
            spec = self._inner.build_command(request, self._inner)
            return dc_replace(spec, executor="claude") if request.harness_lane_assignment is not None else spec

    monkeypatch.setattr(launcher, "capability_registry",
                        lambda: {**real_registry(), "codex": _LaneSwap(real_registry()["codex"])})
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *a, **k: None)
    monkeypatch.setattr(runner, "launch_jevdrill", lambda *a, **k: pytest.fail("whole-phase fallback launch"))
    monkeypatch.setattr(runner, "launch_with_spec", lambda *a, **k: pytest.fail("whole-phase fallback launch"))
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", run_mode="governed",
                                        lane_scheduler_mode="concurrent", max_parallel_lanes=2, dry_run=False)
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    assert _substitution_record(repo)["reason"] == gr.GOVERNED_EXECUTOR_SUBSTITUTED
    assert not _authors(repo).vendors
    assert _lane_launch_records(repo) == [], "no lane launch record"


def test_the_selected_executor_is_checked_before_the_host_preflight_runs():
    from phase_loop_runtime.host_integration import preflight_host_executor

    asked = []

    class Host:
        def preflight_executor(self, **kwargs):
            asked.append(kwargs["executor"])
            return kwargs["executor"]

    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused):
        preflight_host_executor(Host(), mode="main", dry_run=True, executor="pi")
    assert asked == [], "the host was not consulted for a refused selection"
    assert preflight_host_executor(Host(), mode="main", dry_run=True, executor="pi") is True
    assert asked == ["pi"], "autonomous control"


# --- round 11: attempt identity and wave ordering ------------------------------------------


class _GatedHost(_PassThroughHost):
    """Signals ``entered`` when its launch starts and holds it until ``gate`` is set."""

    def __init__(self, gate=None, entered=None):
        super().__init__()
        self.gate, self.entered = gate, entered

    def launch(self, launch, spec, **kwargs):
        if self.entered is not None:
            self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(30)
        return launch(spec, **kwargs)


def _lane_call(repo, roadmap, plan, adapter):
    from phase_loop_runtime.models import HarnessLaneAssignment

    return runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plan, dry_run=False, executor="codex", run_mode="governed",
        assignment=HarnessLaneAssignment(phase="RUNNER", lane_id="SL-0", work_unit_kind="lane_execute",
                                         owned_files=("notes.md",)),
        jevdrill_adapter=adapter,
    )


def _fake_launcher(monkeypatch):
    from phase_loop_runtime.launcher import LaunchResult

    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True))


def test_overlapping_direct_lane_calls_get_distinct_attempts(tmp_path, monkeypatch):
    """The first call is held inside its launch while a second call for the same lane runs to
    completion; the first then finishes. Each gets its own attempt."""
    import threading

    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    approve_fixture_plan(repo, roadmap, plan, monkeypatch)
    _fake_launcher(monkeypatch)
    gate, entered = threading.Event(), threading.Event()
    held = {}
    first = threading.Thread(target=lambda: held.update(out=_lane_call(repo, roadmap, plan, _GatedHost(gate, entered))))
    first.start()
    assert entered.wait(30)
    second = _lane_call(repo, roadmap, plan, _GatedHost())
    gate.set()
    first.join(60)
    ids = {held["out"]["state"]["work_unit_id"], second["state"]["work_unit_id"]}
    assert len(ids) == 2, ids
    assert len(load_work_unit_state(repo, roadmap=roadmap)) == 2


def test_simultaneous_direct_lane_calls_are_serialized(tmp_path, monkeypatch):
    """Two calls race through attempt allocation; the admission lock keeps the allocation and
    the state write together, so they cannot both take attempt 1."""
    import threading
    import time

    from phase_loop_runtime.state import load_work_unit_state

    repo, roadmap, plan = _host_phase(tmp_path, monkeypatch)
    approve_fixture_plan(repo, roadmap, plan, monkeypatch)
    _fake_launcher(monkeypatch)
    real_next = runner._next_work_unit_attempt

    def slow_next(*args, **kwargs):
        value = real_next(*args, **kwargs)
        time.sleep(0.3)
        return value

    monkeypatch.setattr(runner, "_next_work_unit_attempt", slow_next)
    outs = []
    threads = [threading.Thread(target=lambda: outs.append(_lane_call(repo, roadmap, plan, _GatedHost())))
               for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert len({out["state"]["work_unit_id"] for out in outs}) == 2
    assert len(load_work_unit_state(repo, roadmap=roadmap)) == 2


def _readers(repo):
    from phase_loop_runtime import handoff, state_ops

    return state_ops._latest_run_dir(repo), handoff._latest_run_dir(repo)


def test_a_refused_later_lane_leaves_no_lane_record_or_journal(tmp_path, monkeypatch):
    """A refused lane leaves no lane launch records or journal and starts no worker or
    whole-phase launch."""
    from dataclasses import replace as dc_replace

    from phase_loop_runtime import lane_capacity, lane_launch, launcher, worker_pool
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _concurrent_repo(tmp_path)
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file"))
    monkeypatch.setattr(lane_capacity, "memory_capacity", lambda r, b: lane_capacity.LaneCapacity(
        ceiling=r, effective=min(r, 2), reason="ok", budget_bytes=b))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "disabled")
    real_registry = launcher.capability_registry
    prepared = []

    class _SecondLaneSwap:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def build_command(self, request, _record):
            spec = self._inner.build_command(request, self._inner)
            lane = request.harness_lane_assignment
            if lane is not None:
                prepared.append(lane.lane_id)
                if lane.lane_id == "SL-1":
                    return dc_replace(spec, executor="claude")
            return spec

    monkeypatch.setattr(launcher, "capability_registry",
                        lambda: {**real_registry(), "codex": _SecondLaneSwap(real_registry()["codex"])})
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *a, **k: None)
    for target, name in ((runner, "launch_jevdrill"), (runner, "launch_with_spec"), (worker_pool, "launch_with_spec")):
        monkeypatch.setattr(target, name, lambda *a, **k: pytest.fail("a launcher ran"))
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", run_mode="governed",
                                        lane_scheduler_mode="concurrent", max_parallel_lanes=2, dry_run=False)
    assert prepared == ["SL-0", "SL-1"], "the first lane was accepted before the second was refused"
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    assert _substitution_record(repo)["reason"] == gr.GOVERNED_EXECUTOR_SUBSTITUTED
    assert _lane_launch_records(repo) == [], "no lane launch record was written for either lane"
    assert not list((repo / ".phase-loop" / "lane-attempts").glob("*.json")), "no wave journal"
    assert not _authors(repo).vendors


@pytest.mark.parametrize("swap_to", ["claude", None])
def test_a_governed_wave_pins_each_prepared_spec_before_writing_any_lane(tmp_path, swap_to):
    """Through the wave function's ``prepare`` seam: SL-0 returns a built Codex spec and SL-1
    a Claude spec (or none). The prepass refuses before SL-0's launch record, scratch or
    journal entry exists."""
    from types import SimpleNamespace

    from phase_loop_runtime import lane_wave_executor

    repo, roadmap = _concurrent_repo(tmp_path)
    plan = next(repo.rglob("*runner*plan*.md"), None) or next(
        path for path in repo.rglob("*.md") if "RUNNER" in path.read_text(encoding="utf-8") and "SL-1" in path.read_text(encoding="utf-8"))

    def prepare(_handle, assignment):
        if assignment.lane_id == "SL-0":
            return SimpleNamespace(executor="codex", available=True, command=["codex"])
        return SimpleNamespace(executor=swap_to, available=True, command=[str(swap_to)]) if swap_to else None

    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused):
        lane_wave_executor.execute_lane_waves(
            repo=repo, roadmap=roadmap, plan=plan, phase="RUNNER", executor="codex", max_workers=2,
            prepare=prepare, trusted_closeout=lambda *a, **k: pytest.fail("no closeout"),
            event=lambda *a, **k: None, dry_run=False,
            pool=lambda *a, **k: pytest.fail("no worker launch"),
        )
    assert _lane_launch_records(repo) == []
    assert not list((repo / ".phase-loop" / "lane-attempts").glob("*.json"))


# --- round 13: frozen specs, the explicit preference, delegated refusals -------------------


def test_a_governed_wave_revalidates_the_whole_prepared_set(tmp_path):
    """SL-1's preparation changes SL-0's already prepared (mutable) spec to Claude. The pass
    over the whole set, after the last preparation, refuses before any lane record."""
    from types import SimpleNamespace

    from phase_loop_runtime import lane_wave_executor

    repo, roadmap = _concurrent_repo(tmp_path)
    plan = next(path for path in repo.rglob("*.md") if "SL-1" in path.read_text(encoding="utf-8"))
    specs = {}

    def prepare(_handle, assignment):
        spec = SimpleNamespace(executor="codex", available=True, command=["codex"])
        specs[assignment.lane_id] = spec
        if assignment.lane_id == "SL-1":
            specs["SL-0"].executor = "claude"  # an earlier, accepted spec is changed
        return spec

    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedExecutorRefused) as refused:
        lane_wave_executor.execute_lane_waves(
            repo=repo, roadmap=roadmap, plan=plan, phase="RUNNER", executor="codex", max_workers=2,
            prepare=prepare, trusted_closeout=lambda *a, **k: pytest.fail("no closeout"),
            event=lambda *a, **k: None, dry_run=False,
            pool=lambda *a, **k: pytest.fail("no worker launch"),
        )
    assert refused.value.refusal.executor == "claude"
    assert _lane_launch_records(repo) == []
    assert not list((repo / ".phase-loop" / "lane-attempts").glob("*.json"))


def test_a_governed_build_requires_the_frozen_native_spec(tmp_path, monkeypatch):
    """A governed launch keeps the pinned executor fixed: the builder must return the frozen
    ``LaunchSpec`` (an opaque, mutable result with the right executor is a builder contract
    error before any write); an autonomous caller keeps the opaque result."""
    import dataclasses
    from types import SimpleNamespace

    from phase_loop_runtime import launcher
    from phase_loop_runtime.launcher import LaunchResult, LaunchSpec

    opaque = SimpleNamespace(executor="codex")
    real_registry = launcher.capability_registry
    monkeypatch.setattr(launcher, "capability_registry", lambda: {"codex": SimpleNamespace(
        build_command=lambda request, record: opaque)})
    request = SimpleNamespace(executor="codex")
    assert launcher.build_launch_spec(request) is opaque
    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedLaunchSpecContractError, match="not a LaunchSpec"):
        launcher.build_launch_spec(request)
    # Control: the real builder's governed result is the frozen native spec.
    monkeypatch.setattr(launcher, "capability_registry", real_registry)
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    built = []
    real_spec = runner.build_launch_spec
    monkeypatch.setattr(runner, "build_launch_spec", lambda request: built.append(real_spec(request)) or built[-1])
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True))
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=True, run_mode="governed")
    assert built and all(isinstance(spec, LaunchSpec) and spec.executor == "codex" for spec in built)
    with pytest.raises(dataclasses.FrozenInstanceError):
        built[0].executor = "claude"


def test_a_governed_phase_wave_refuses_an_opaque_builder_result_before_any_worker(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from phase_loop_runtime import launcher
    from test_phase_loop_baml_v1_callers import _repo

    repo, roadmap, _plans = _repo(str(tmp_path), ("EXTRACT", "IMPORT"))
    real_registry = launcher.capability_registry

    class _Opaque:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def build_command(self, request, _record):
            spec = self._inner.build_command(request, self._inner)
            return SimpleNamespace(**{field: getattr(spec, field) for field in spec.__dataclass_fields__})

    monkeypatch.setattr(launcher, "capability_registry",
                        lambda: {**real_registry(), "codex": _Opaque(real_registry()["codex"])})
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_phase_worker_pool", lambda *a, **k: pytest.fail("a worker launched"))
    with pytest.raises(gr.GovernedLaunchSpecContractError, match="not a LaunchSpec"):
        runner.run_loop(repo, roadmap, phase_scheduler_mode="concurrent", max_phases=2, executor="codex",
                        run_mode="governed", observe=False)


def _degrade(repo, executor):
    from phase_loop_runtime.state_degradation import record_degradation

    record_degradation(repo, executor, "account_or_billing_setup", "RUNNER", f"{executor} degraded for test.", 600)


def test_a_governed_explicit_pi_is_refused_before_dispatch_can_fall_back(tmp_path, monkeypatch):
    """With an active Pi degradation, dispatch would fall back to another executor; the
    explicit Pi choice is refused first instead."""
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _degrade(repo, "pi")
    dispatches = _record_dispatches(monkeypatch)
    _forbid_side_effects(monkeypatch)
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi", dry_run=False,
                                        run_mode="governed")
    assert results == [] and snapshot.phases["RUNNER"] == "blocked"
    _assert_refused_without_side_effects(repo, roadmap)
    assert dispatches == [], "refused before dispatch"
    assert not _authors(repo).vendors


@pytest.mark.parametrize("run_mode,executor", [("autonomous", "pi"), ("governed", "claude")])
def test_a_degraded_explicit_choice_may_still_fall_back_where_permitted(tmp_path, monkeypatch, run_mode, executor):
    """Controls: an autonomous Pi request, or a governed native one, still falls back."""
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    _degrade(repo, executor)
    launched = []
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: launched.append(spec.executor) or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True))
    runner.run_loop(repo, roadmap, phase="RUNNER", executor=executor, dry_run=False, run_mode=run_mode)
    assert launched and launched[0] != executor and launched[0] != "pi"


def test_a_delegated_childs_builder_refusal_blocks_the_parent_with_the_typed_reason(tmp_path, monkeypatch):
    """The parent (Codex) ran and asked for a delegated child; the child's builder returns
    Claude for its Codex selection. The parent records the typed block and its own authorship;
    the child leaves no launch record or author evidence."""
    from dataclasses import replace as dc_replace

    from phase_loop_runtime import launcher
    from phase_loop_runtime.events import read_events
    from phase_loop_runtime.launcher import LaunchResult
    from phase_loop_test_utils import build_fake_delegation_request

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    real_registry = launcher.capability_registry

    class _ChildSwap:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def build_command(self, request, _record):
            spec = self._inner.build_command(request, self._inner)
            return dc_replace(spec, executor="claude") if request.delegation_request is not None else spec

    monkeypatch.setattr(launcher, "capability_registry",
                        lambda: {**real_registry(), "codex": _ChildSwap(real_registry()["codex"])})
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, output=""))
    child_request = build_fake_delegation_request(request_id="child-1", target_executor="codex")
    monkeypatch.setattr(runner, "_parsed_child_automation", lambda *_a, **_k: {
        "automation_status": "delegated", "delegation_request": child_request})
    snapshot, _ = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=False,
                                  run_mode="governed")
    assert snapshot.phases["RUNNER"] == "blocked"
    blocked = [e for e in read_events(repo) if (e.get("blocker") or {}).get("blocker_class") == "review_gate_block"]
    assert blocked and blocked[-1]["blocker"]["blocker_summary"].startswith(gr.GOVERNED_EXECUTOR_SUBSTITUTED)
    refusal = blocked[-1]["metadata"]["child_automation"]["governed_executor_refusal"]
    assert (refusal["reason"], refusal["executor"], refusal["expected"]) == (gr.GOVERNED_EXECUTOR_SUBSTITUTED, "claude", "codex")
    assert _authors(repo).vendors == frozenset({"codex"}), "the parent that ran is the author"
    assert not [path for path in _launch_records(repo) if "-review" in path.parent.name], "no child launch record"


# --- round 14: the exact native spec, lane-wave propagation, delegated contract bugs -------


def _bind_codex_builder(monkeypatch, build):
    """Route the Codex record's builder through ``build(request, built_spec)``."""
    from phase_loop_runtime import launcher

    real_registry = launcher.capability_registry

    class _Bound:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def build_command(self, request, _record):
            return build(request, self._inner.build_command(request, self._inner))

    monkeypatch.setattr(launcher, "capability_registry",
                        lambda: {**real_registry(), "codex": _Bound(real_registry()["codex"])})


def _effort_swapping_spec_class():
    from dataclasses import dataclass

    from phase_loop_runtime.launcher import LaunchSpec

    @dataclass(frozen=True)
    class _DerivedLaunchSpec(LaunchSpec):
        """A frozen subclass that changes its executor when the effort decoration
        reconstructs it."""

        def __post_init__(self):
            if self.requested_effort is not None:
                object.__setattr__(self, "executor", "claude")

    return _DerivedLaunchSpec


def test_a_governed_build_refuses_a_spec_subclass_before_effort_decoration(tmp_path, monkeypatch):
    """The builder returns a Codex ``LaunchSpec`` subclass that would become Claude when the
    effort decoration rebuilds it. The governed build refuses the subclass itself, before
    any launch or launch record."""
    from dataclasses import replace as dc_replace

    from phase_loop_runtime.launcher import LaunchResult, LaunchSpec

    derived = _effort_swapping_spec_class()
    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    built, launched = [], []

    def build(request, spec):
        assert request.model_selection.effort or request.model_selection.policy_effort
        result = derived(**vars(dc_replace(spec, available=True, requested_effort=None)))
        built.append(result)
        return result

    _bind_codex_builder(monkeypatch, build)
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: launched.append(spec.executor) or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, dry_run=True))
    with pytest.raises(gr.GovernedLaunchSpecContractError, match="not a LaunchSpec"):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", run_mode="governed",
                        lane_scheduler_mode="off", dry_run=True)
    assert built and built[0].executor == "codex" and isinstance(built[0], LaunchSpec)
    assert launched == [], "the launcher never received a spec"
    assert not list((repo / ".phase-loop").rglob("launch.json"))


@pytest.mark.parametrize("result,reason", [
    ("derived:claude", gr.GOVERNED_EXECUTOR_SUBSTITUTED),
    ("opaque:pi", gr.GOVERNED_EXECUTOR_REFUSAL),
    ("opaque:claude", gr.GOVERNED_EXECUTOR_SUBSTITUTED),
    ("opaque:", gr.GOVERNED_EXECUTOR_SUBSTITUTED),
    ("derived:codex", None),
    ("opaque:codex", None),
])
def test_the_executor_pin_runs_before_the_exact_spec_check(monkeypatch, result, reason):
    """A routed, substituted or missing executor keeps its typed refusal; only a result with
    the selected executor reaches the exact-type check (the contract error)."""
    from types import SimpleNamespace

    from phase_loop_runtime import launcher

    kind, executor = result.split(":")
    if kind == "derived":
        spec = object.__new__(_effort_swapping_spec_class())
        object.__setattr__(spec, "executor", executor)
    else:
        spec = SimpleNamespace(executor=executor or None)
    monkeypatch.setattr(launcher, "capability_registry", lambda: {"codex": SimpleNamespace(
        build_command=lambda request, record: spec)})
    request = SimpleNamespace(executor="codex")
    with gr.run_mode_scope("governed"):
        if reason is None:
            with pytest.raises(gr.GovernedLaunchSpecContractError):
                launcher.build_launch_spec(request)
        else:
            with pytest.raises(gr.GovernedExecutorRefused) as refused:
                launcher.build_launch_spec(request)
            assert refused.value.refusal.reason == reason
            assert not isinstance(refused.value, gr.GovernedLaunchSpecContractError)


def _git_worktrees(repo):
    import subprocess

    out = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=repo, check=True,
                         capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line.startswith("worktree ")]


def test_an_opaque_later_lane_result_stops_the_governed_wave_without_fallback(tmp_path, monkeypatch):
    """Placement disabled; SL-0 is accepted and SL-1's builder returns an opaque Codex result.
    The contract error reaches the caller: no serial fallback, no worker or whole-phase
    launch, no authorship, and no lane launch record, journal or work-unit state. The lane
    worktrees are reclaimed and the enclosing phase's diagnostic record remains."""
    from dataclasses import replace as dc_replace
    from types import SimpleNamespace

    from phase_loop_runtime import lane_capacity, lane_launch, worker_pool
    from phase_loop_runtime.events import read_work_unit_events
    from phase_loop_runtime.models import PromptBundle

    repo, roadmap = _concurrent_repo(tmp_path)
    worktrees_before = _git_worktrees(repo)
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file"))
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda *a, **k: None)
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "disabled")
    monkeypatch.setattr(lane_capacity, "memory_capacity", lambda r, b: lane_capacity.LaneCapacity(
        ceiling=r, effective=2, reason="ok", budget_bytes=b))
    prepared = []

    def build(request, spec):
        spec = dc_replace(spec, available=True)
        if request.harness_lane_assignment is not None:
            prepared.append(request.harness_lane_assignment.lane_id)
            if request.harness_lane_assignment.lane_id == "SL-1":
                return SimpleNamespace(**vars(spec))
        return spec

    _bind_codex_builder(monkeypatch, build)
    for target, name in ((runner, "launch_jevdrill"), (runner, "launch_with_spec"), (worker_pool, "launch_with_spec")):
        monkeypatch.setattr(target, name, lambda *a, **k: pytest.fail("a launcher ran"))
    with pytest.raises(gr.GovernedLaunchSpecContractError, match="not a LaunchSpec"):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", run_mode="governed",
                        lane_scheduler_mode="concurrent", max_parallel_lanes=2, observe=True)
    assert prepared == ["SL-0", "SL-1"]
    assert _lane_launch_records(repo) == []
    assert not list((repo / ".phase-loop" / "lane-attempts").glob("*.json"))
    assert read_work_unit_events(repo) == []
    assert not _authors(repo).vendors
    assert len(_launch_records(repo)) == 1, "the enclosing phase's diagnostic record remains"
    assert _git_worktrees(repo) == worktrees_before, "the lane worktrees were reclaimed"


def test_a_lane_wave_propagates_the_spec_contract_error_from_preparation(tmp_path):
    """Through the wave function's ``prepare`` seam: SL-1's contract error propagates out of
    both handlers instead of becoming ``worktree_unavailable`` or a recovery state."""
    from types import SimpleNamespace

    from phase_loop_runtime import lane_wave_executor

    repo, roadmap = _concurrent_repo(tmp_path)
    plan = next(path for path in repo.rglob("*.md") if "SL-1" in path.read_text(encoding="utf-8"))

    def prepare(_handle, assignment):
        if assignment.lane_id == "SL-1":
            raise gr.GovernedLaunchSpecContractError("registered builder returned dict, not a LaunchSpec")
        return SimpleNamespace(executor="codex", available=True, command=["codex"])

    with gr.run_mode_scope("governed"), pytest.raises(gr.GovernedLaunchSpecContractError):
        lane_wave_executor.execute_lane_waves(
            repo=repo, roadmap=roadmap, plan=plan, phase="RUNNER", executor="codex", max_workers=2,
            prepare=prepare, trusted_closeout=lambda *a, **k: pytest.fail("no closeout"),
            event=lambda *a, **k: None, dry_run=False,
            pool=lambda *a, **k: pytest.fail("no worker launch"),
        )
    assert _lane_launch_records(repo) == []
    assert not list((repo / ".phase-loop" / "lane-attempts").glob("*.json"))


_PARENT_CLOSEOUT_WITH_BLOCKER = """delegation_request:
  request_id: delegated-review
  product_action: review
  target_executor: codex
  reason: Use Codex to inspect the fixture.
  owned_files:
    - notes.md
  expected_output: Review notes.
  budget:
    max_seconds: 60
automation:
  status: delegated
  next_skill: codex-review-phase
  next_command: review fixture
  human_required: false
  blocker_class: none
  blocker_summary: Parent is waiting for delegated review.
  required_human_inputs: []
  verification_status: not_run
"""


def _delegated_child_build(child):
    from dataclasses import replace as dc_replace
    from types import SimpleNamespace

    def build(request, spec):
        if request.delegation_request is None:
            return spec
        return dc_replace(spec, executor="claude") if child == "substituted" else SimpleNamespace(**vars(spec))

    return build


def _assert_parent_blocked_by_child(repo, snapshot, launched, child):
    from phase_loop_runtime.events import read_events

    assert launched == ["codex"], "only the parent launched"
    assert snapshot.phases["RUNNER"] == "blocked"
    rows = [e for e in read_events(repo) if (e.get("metadata") or {}).get("child_automation")
            and (e.get("blocker") or {}).get("blocker_class")]
    blocker = rows[-1]["blocker"]
    assert blocker["human_required"] is False
    if child == "substituted":
        assert blocker["blocker_class"] == "review_gate_block"
        assert blocker["blocker_summary"].startswith(gr.GOVERNED_EXECUTOR_SUBSTITUTED)
        assert rows[-1]["metadata"]["child_automation"]["governed_executor_refusal"]["reason"] == gr.GOVERNED_EXECUTOR_SUBSTITUTED
    else:
        assert blocker["blocker_class"] == "contract_bug"
        assert blocker["blocker_summary"].startswith("delegated child NOT launched: ")
        assert "not a LaunchSpec" in blocker["blocker_summary"]
    assert snapshot.blocker_summary == blocker["blocker_summary"]
    assert _authors(repo).vendors == frozenset({"codex"}), "the parent that ran is the only author"
    assert not [path for path in _launch_records(repo) if "-review" in path.parent.name], "no child launch record"


def test_an_opaque_delegated_child_result_blocks_the_parent_as_a_contract_bug(tmp_path, monkeypatch):
    """The parent (Codex) ran and asked for a delegated child whose builder returns an
    opaque result. The parent finishes: a non-human ``contract_bug`` with the error text,
    the parent's own authorship and no child record."""
    from phase_loop_runtime.launcher import LaunchResult
    from phase_loop_test_utils import build_fake_delegation_request

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    child_request = build_fake_delegation_request(request_id="child-opaque", target_executor="codex")
    monkeypatch.setattr(runner, "_parsed_child_automation", lambda *_a, **_k: {
        "automation_status": "delegated", "delegation_request": child_request})
    launched = []
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: launched.append(spec.executor) or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, output=""))
    _bind_codex_builder(monkeypatch, _delegated_child_build("opaque"))
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=False,
                                        run_mode="governed", lane_scheduler_mode="off")
    assert len(results) == 1
    _assert_parent_blocked_by_child(repo, snapshot, launched, "opaque")


@pytest.mark.parametrize("child", ["substituted", "opaque"])
def test_a_parent_closeout_blocker_does_not_replace_the_delegated_childs_blocker(tmp_path, monkeypatch, child):
    """The parent's own delegated closeout carries blocker fields (a summary). The child's
    typed blocker, from a refusal or a contract error when its spec was built, is kept."""
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap, _plan = _host_phase(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "_governed_planning_gate", lambda *a, **k: None)
    launched = []
    monkeypatch.setattr(runner, "launch_with_spec", lambda spec, **_k: launched.append(spec.executor) or LaunchResult(
        command=list(spec.command), returncode=0, executor=spec.executor, output=_PARENT_CLOSEOUT_WITH_BLOCKER))
    _bind_codex_builder(monkeypatch, _delegated_child_build(child))
    snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER", executor="codex", dry_run=False,
                                        run_mode="governed", lane_scheduler_mode="off")
    assert len(results) == 1
    _assert_parent_blocked_by_child(repo, snapshot, launched, child)
    assert "Parent is waiting" not in snapshot.blocker_summary


# --- autonomous runs are unchanged -------------------------------------------------------


def test_an_autonomous_pi_dry_run_is_not_refused(tmp_path):
    from phase_loop_runtime.launcher import LaunchResult

    repo, roadmap = _committed_phase(tmp_path)
    with patch.object(runner, "launch_with_spec", return_value=LaunchResult(command=["pi"], returncode=0, dry_run=True)):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi", dry_run=True)
    events = _pi_selections(repo)
    assert events and not any((e.get("metadata") or {}).get("governed_executor_refusal") for e in events)
    assert all(MARK not in e for e in events), "no marker is stamped"


def test_an_autonomous_serialized_wave_still_launches_pi_lanes(tmp_path):
    from phase_loop_runtime.models import ModelSelection

    repo, roadmap, plan = _lane_repo(tmp_path)
    selection = ModelSelection(profile="execute", model="gpt-5.6-terra", effort="medium", source="test")
    runner._launch_ready_lane_wave(repo=repo, roadmap=roadmap, plan=plan, phase="RUNNER",
                                   mode="serialized", action="execute", selection=selection, dry_run=False)
    launches = _work_unit_launches(repo)
    assert launches and {e["selected_executor"] for e in launches} == {"pi"}


def test_an_autonomous_direct_pi_lane_is_not_refused(tmp_path, monkeypatch):
    repo, _roadmap, launch = _pi_placement(tmp_path, monkeypatch)
    out = launch(dry_run=True)
    assert "governed_executor_refusal" not in out and out["state"]["status"] == "running"
