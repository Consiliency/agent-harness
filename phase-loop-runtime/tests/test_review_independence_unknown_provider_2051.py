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
    with event_path(repo).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(legacy) + "\n")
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
