"""Consiliency/agent-harness#2051: reviewer independence needs positive evidence.

A routed executor lane (Pi) names a router, not a model vendor. An author or
reviewer whose routed provider is not recorded is UNKNOWN, and an unknown vendor is
never counted as different from the other side's vendor.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

import phase_loop_runtime.governed_review as gr
import phase_loop_runtime.runner as runner
from phase_loop_runtime.advisor_board.schema import Board, Seat
from phase_loop_runtime.governed_premerge import run_governed_premerge_loop
from phase_loop_runtime.panel_invoker import PanelLegResult, PanelResult

NATIVE_LEGS = ("codex", "gemini", "claude")


def _dispatch(executor: str, provider: str | None = None, *, phase: str = "PX", nested: bool = False) -> dict:
    event: dict = {"phase": phase, "action": "run", "selected_executor": executor}
    if provider is not None:
        if nested:
            event["metadata"] = {"routed_provider": provider}
        else:
            event["routed_provider"] = provider
    return event


def _agree_invoke(seen: list):
    def invoke(artifact, pool, **_kwargs):
        seen.append(tuple(pool))
        return PanelResult(legs=[PanelLegResult(leg=leg, status="ok", text="AGREE") for leg in pool])

    return invoke


def _never_invoke(*_args, **_kwargs):
    raise AssertionError("no reviewer may be launched when independence is not established")


# --- the defect: unknown author provider --------------------------------------------


def test_router_author_with_unrecorded_provider_is_not_independent_of_a_native_reviewer():
    """The reproduction: a Pi-executor author, routed provider not recorded, reviewed by
    native legs. Before the fix the pool was all three native legs and the gate promoted."""
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi")])
    assert authors == frozenset({"pi"}), "the unknown state must survive, never become a vendor"

    gate = gr.governed_planning_gate(
        artifact="ART", author_vendors=authors, run_mode="governed",
        available_legs=NATIVE_LEGS, invoke=_never_invoke,
    )

    assert gate.ran and not gate.promoted
    assert gate.reason == gr.AUTHOR_PROVIDER_UNKNOWN
    (finding,) = gate.findings
    assert finding.code == "governed_author_provider_unknown"
    assert finding.severity == "block" and finding.blocker_class == "review_gate_block"
    # The typed reason names the missing evidence and how to supply it.
    assert "'pi'" in finding.reason and "'routed_provider'" in finding.reason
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
    [_dispatch("pi", "some-unrecognised-provider")],              # a record that names no vendor
])
def test_any_unresolved_routed_dispatch_keeps_the_phase_unknown(events):
    authors = gr.author_vendors_for_dispatch_events(events)
    assert gr.routed_provider_evidence("pi") not in authors
    gate = gr.governed_planning_gate(
        artifact="ART", author_vendors=authors, run_mode="governed",
        available_legs=NATIVE_LEGS, invoke=_never_invoke,
    )
    assert not gate.promoted and gate.reason == gr.AUTHOR_PROVIDER_UNKNOWN
    assert gr.select_reviewer_pool(authors, NATIVE_LEGS) == ((), gr.AUTHOR_PROVIDER_UNKNOWN)


def test_the_evidence_token_alone_is_not_evidence():
    forged = frozenset({"pi", gr.routed_provider_evidence("pi")})
    assert gr.select_reviewer_pool(forged, NATIVE_LEGS) == ((), gr.AUTHOR_PROVIDER_UNKNOWN)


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


def test_phase_author_vendors_keeps_the_unknown_state_and_reads_the_record():
    events = [_dispatch("claude"), _dispatch("pi"), _dispatch("codex", phase="OTHER")]
    with patch.object(runner, "read_events", return_value=events):
        assert runner._phase_author_vendors("repo", "px") == frozenset({"claude", "pi"})
    recorded = [_dispatch("claude"), _dispatch("pi", "xai", nested=True)]
    with patch.object(runner, "read_events", return_value=recorded):
        assert runner._phase_author_vendors("repo", "PX") == frozenset(
            {"claude", "pi", "grok", gr.routed_provider_evidence("pi")})


# --- same vendor through different routes -------------------------------------------


@pytest.mark.parametrize("provider,same_vendor_leg", [
    ("openai", "codex"), ("openai/gpt-6-astra", "codex"), ("anthropic", "claude"),
    ("claude-opus-5-5", "claude"), ("google", "gemini"),
])
def test_a_recorded_routed_provider_excludes_its_native_reviewer(provider, same_vendor_leg):
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", provider)])
    seen: list = []
    gate = gr.governed_planning_gate(
        artifact="ART", author_vendors=authors, run_mode="governed",
        available_legs=NATIVE_LEGS, invoke=_agree_invoke(seen),
    )
    assert gate.promoted
    (pool,) = seen
    assert same_vendor_leg not in pool
    assert set(pool) == set(NATIVE_LEGS) - {same_vendor_leg}


def test_a_recorded_routed_author_still_excludes_the_routers_own_review_lane():
    authors = gr.author_vendors_for_dispatch_events([_dispatch("pi", "openai")])
    assert "pi" in authors, "the router's own lane stays an author"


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


def test_reviewer_vendor_family_needs_a_model_that_names_a_vendor_on_a_routed_lane():
    assert gr.reviewer_vendor_family("pi") == ""
    assert gr.reviewer_vendor_family("pi", "auto") == ""
    assert gr.reviewer_vendor_family("pi", "openai/gpt-6-astra") == "codex"
    assert gr.reviewer_vendor_family("opencode", "gpt-6-astra") == "codex"
    assert gr.reviewer_vendor_family("claude") == "claude"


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


# --- genuinely different vendors still pass -----------------------------------------


def test_genuinely_different_native_vendors_are_independent():
    seen: list = []
    gate = gr.governed_planning_gate(
        artifact="ART", author_executor="codex", run_mode="governed",
        available_legs=NATIVE_LEGS, invoke=_agree_invoke(seen),
    )
    assert gate.promoted and gate.reason is None
    assert seen == [("gemini", "claude")]
    assert gr.select_reviewer_pool({"codex", "claude"}, NATIVE_LEGS) == (("gemini",), None)
