"""Local Gemini defaults must reach argv without changing explicit selections."""
from pathlib import Path

import pytest

from phase_loop_runtime.advisor_board import Seat, render_seat_invocation
from phase_loop_runtime.advisor_board.composition import (
    compose_review_board,
    compose_review_board_report,
)
from phase_loop_runtime.advisor_board.config import load_boards
from phase_loop_runtime.advisor_board.harness_mapping import GeminiReviewOnlyModelError, render_agy_model
from phase_loop_runtime.advisor_board.registries import DEFAULT_MODEL_REGISTRY
from phase_loop_runtime.launcher import build_gemini_command
from phase_loop_runtime.models import ExecutionPolicyRule
from phase_loop_runtime.profiles import (
    resolve_execution_policy,
    resolve_model_class,
    resolve_model_selection_from_policy,
    resolve_profile_for_executor,
    shipped_model_policy_rule,
)


def _launch(action, *, model=None, plan=None, roadmap=None):
    selection = resolve_profile_for_executor(
        action=action, executor="gemini", model=model, plan_policy=plan, roadmap_policy=roadmap,
    )
    policy = resolve_execution_policy(
        action=action, executor="gemini", model_selection=selection,
        operator_model=model, plan_policy=plan, roadmap_policy=roadmap,
        model_policy_rule=shipped_model_policy_rule(action),
    )
    selection = resolve_model_selection_from_policy(profile=selection.profile, resolved_policy=policy)
    return build_gemini_command(Path("/repo"), selection, action=action, context_file="workflow.md")


@pytest.mark.parametrize("action", ["roadmap", "plan", "execute", "repair", "review"])
def test_local_argon_default_reaches_each_real_launcher_argv(monkeypatch, action):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "gemini-4-argon")
    command = _launch(action)
    assert command[command.index("--model") + 1] == "gemini-4-argon-high"
    assert ("--dangerously-skip-permissions" in command) == (action != "review")
    if action == "review":
        assert command[command.index("--add-dir") + 1].endswith("/repo")
        assert command[command.index("--add-dir") + 1] != "/repo"


@pytest.mark.parametrize("model", ["gemini-3.8-flash", "Gemini 3.1 Pro (High)", "gpt-oss-120b-medium"])
def test_explicit_task_model_survives_even_an_invalid_local_preference(monkeypatch, model):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "not-a-model")
    command = _launch("review", model=model)
    assert command[command.index("--model") + 1] == render_agy_model(model, "high")


def test_explicit_plan_model_wins_over_valid_local_preference(monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "gemini-4-argon")
    command = _launch("execute", plan=ExecutionPolicyRule(model="gemini-3.8-flash"))
    assert command[command.index("--model") + 1] == "gemini-3.8-flash-high"


def test_board_default_preserves_effort_auth_lenses_and_other_vendors(monkeypatch):
    probes = {"is_available": lambda _: True, "auth_ok": lambda _: True}
    monkeypatch.delenv("PHASE_LOOP_GEMINI_MODEL", raising=False)
    baseline = compose_review_board_report(**probes).board
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "gemini-3.8-flash")
    board = compose_review_board_report(**probes).board
    assert [s for s in board.seats if s.harness != "gemini"] == [s for s in baseline.seats if s.harness != "gemini"]
    seat = next(s for s in board.seats if s.harness == "gemini")
    assert render_seat_invocation(seat.harness, seat.model, seat.effort).model == "gemini-3.8-flash-high"
    assert (seat.auth, seat.backing, seat.lens) == ("subscription", "homebrew", "alternative-approach")


def test_excluded_seat_names_the_effective_local_model(monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "gemini-3.8-flash")
    report = compose_review_board_report(is_available=lambda v: v != "gemini", auth_ok=lambda _: True)
    assert next(s for s in report.excluded if s.vendor == "gemini").seat_key.startswith("gemini:gemini-3.8-flash:")


def test_configured_board_seat_wins_over_local_defaults(tmp_path, monkeypatch):
    # agent-harness#1722: use a non-default env preference (distinct from both the
    # shipped default and the custom board's explicit seat) and set a conflicting
    # process env var so load_boards' env= plumbing and preset-rewrite loop are
    # genuinely exercised on non-review presets too.
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "not-a-model")
    config = tmp_path / "boards.toml"
    config.write_text('default_board = "custom"\n[[boards]]\nname = "custom"\npurpose = "review"\n'
                      '[[boards.seats]]\nmodel = "gemini-4-argon"\neffort = "low"\nharness = "gemini"\n')
    result = load_boards(config, env={"PHASE_LOOP_GEMINI_MODEL": "gemini-3.8-flash"},
                         is_available=lambda _: True, auth_ok=lambda _: True)
    assert result.get().seats[0] == Seat(model="gemini-4-argon", effort="low", harness="gemini")
    assert next(s for s in result.get("default").seats if s.harness == "gemini").model == "gemini-3.8-flash"
    for preset_name in ("brainstorm", "general"):
        gemini_seats = [s for s in result.get(preset_name).seats if s.harness == "gemini"]
        assert gemini_seats, preset_name
        assert all(s.model == "gemini-3.8-flash" for s in gemini_seats), (preset_name, gemini_seats)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "gpt-6-astra",
        "gemini-4-argon-high",
        "gemini-5-argon",
        # agent-harness#1722: registered Gemini display names must be rejected by
        # the canonical base-id regex (_AGY_BASE_GEMINI), not just registry lookup.
        "Gemini 3.1 Pro",
        "Gemini 4 Argon",
    ],
)
def test_invalid_local_preference_fails_before_board_probes(monkeypatch, value):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", value)
    calls = []
    with pytest.raises(ValueError, match="PHASE_LOOP_GEMINI_MODEL"):
        compose_review_board_report(is_available=lambda v: calls.append(v) or True, auth_ok=lambda _: True)
    assert calls == []
    with pytest.raises(ValueError, match="PHASE_LOOP_GEMINI_MODEL"):
        resolve_profile_for_executor(action="execute", executor="gemini")
    assert resolve_profile_for_executor(action="execute", executor="codex").model == "gpt-6.2-sol"


def test_unset_preference_keeps_authored_gemini_tiers(monkeypatch):
    monkeypatch.delenv("PHASE_LOOP_GEMINI_MODEL", raising=False)
    assert resolve_model_class("gemini", "worker") == "gemini-3.8-flash-high"
    assert resolve_model_class("gemini", "implementer") == "gemini-4-neon"


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_display_argon_registration_and_rendering_match_canonical_argv(effort):
    assert DEFAULT_MODEL_REGISTRY.get("Gemini 4 Argon").effort_ceiling == "high"
    assert render_seat_invocation("gemini", "Gemini 4 Argon", effort).model == f"gemini-4-argon-{effort}"
    assert render_agy_model(f"Gemini 4 Argon ({effort.title()})") == f"gemini-4-argon-{effort}"


@pytest.mark.parametrize("model", ["Gemini 4 Argon (Max)", "Gemini 4 Argon (Thinking)"])
def test_unqualified_display_argon_effort_is_rejected(model):
    with pytest.raises(ValueError):
        render_agy_model(model)


def test_display_argon_rejects_a_separate_thinking_effort():
    with pytest.raises(ValueError):
        render_agy_model("Gemini 4 Argon", "thinking")


def test_argon_embedded_effort_conflict_is_rejected():
    with pytest.raises(ValueError, match="conflicts"):
        render_agy_model("Gemini 4 Argon (High)", "low")


# Port of agent-harness#1615 onto main: the preference must respect the shipped roster.
# The preference applies to all unpinned Gemini action defaults.
_ACTIONS = ("roadmap", "plan", "execute", "repair", "review")


def test_unset_preference_keeps_the_shipped_roster(monkeypatch):
    monkeypatch.delenv("PHASE_LOOP_GEMINI_MODEL", raising=False)
    for action in _ACTIONS:
        command = _launch(action)
        assert command[command.index("--model") + 1] == "gemini-4-neon-high", action


def test_set_preference_moves_only_unpinned_gemini_routes(monkeypatch):
    monkeypatch.delenv("PHASE_LOOP_GEMINI_MODEL", raising=False)
    codex_plan = resolve_profile_for_executor(action="plan", executor="codex")
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "gemini-3.8-flash")
    for action in _ACTIONS:
        command = _launch(action)
        assert command[command.index("--model") + 1] == "gemini-3.8-flash-high", action
        pinned = _launch(action, model="gemini-4-argon")
        assert pinned[pinned.index("--model") + 1] == "gemini-4-argon-high", action
    plan_pin = _launch("plan", plan=ExecutionPolicyRule(model="gemini-4-argon"))
    assert plan_pin[plan_pin.index("--model") + 1] == "gemini-4-argon-high"
    assert resolve_profile_for_executor(action="plan", executor="codex") == codex_plan


# agent-harness#1724: explicit gemini_model= kwargs on compose_review_board(_report)
# must be validated against the same registered canonical Gemini base-model contract
# as PHASE_LOOP_GEMINI_MODEL, before any availability/auth probes execute.
@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "not-a-model",
        "gpt-6-astra",
        "gemini-4-argon-high",
        "gemini-4-neon-high",
        "gemini-5-argon",
        "Gemini 4 Argon",
        "Gemini 4 Argon (High)",
        "gemini-3.1-pro-preview",
        123,
    ],
)
@pytest.mark.parametrize("fn", [compose_review_board, compose_review_board_report])
def test_invalid_explicit_gemini_model_fails_before_board_probes(fn, value):
    calls: list[str] = []
    with pytest.raises(ValueError, match="gemini_model must name a registered Gemini base model"):
        fn(
            is_available=lambda v: calls.append(v) or True,
            auth_ok=lambda _: True,
            gemini_model=value,
        )
    assert calls == []


def test_valid_explicit_gemini_model_normalizes_and_ignores_invalid_env(monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", "not-a-model")
    probes = {"is_available": lambda _: True, "auth_ok": lambda _: True}
    board = compose_review_board(**probes, gemini_model=" gemini-4-argon ")
    seat = next(s for s in board.seats if s.harness == "gemini")
    assert seat.model == "gemini-4-argon"
    report = compose_review_board_report(
        is_available=lambda v: v != "gemini",
        auth_ok=lambda _: True,
        gemini_model=" gemini-3.8-flash ",
    )
    excluded = next(s for s in report.excluded if s.vendor == "gemini")
    assert excluded.seat_key.startswith("gemini:gemini-3.8-flash:")


CARBON = "gemini-4-carbon"  # model-id-source: review-only preference under test


@pytest.mark.parametrize("role", ["planner", "implementer", "worker"])
def test_carbon_environment_preference_refuses_non_review_model_classes(monkeypatch, role):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", CARBON)
    with pytest.raises(GeminiReviewOnlyModelError, match="gemini_preference_review_only"):
        resolve_model_class("gemini", role)


@pytest.mark.parametrize("action", ["roadmap", "plan", "execute", "repair"])
def test_carbon_environment_preference_refuses_non_review_executor_defaults(monkeypatch, action):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", CARBON)
    with pytest.raises(GeminiReviewOnlyModelError, match="gemini_preference_review_only"):
        _launch(action)


def test_carbon_environment_preference_remains_valid_for_reviews(monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", CARBON)
    assert resolve_model_class("gemini", "reviewer") == CARBON
    assert resolve_profile_for_executor(action="review", executor="gemini").model == CARBON
    boards = load_boards(is_available=lambda _: True, auth_ok=lambda _: True)
    seats = [seat for seat in boards.get("code-review").seats if seat.harness == "gemini"]
    assert seats and all(seat.model == CARBON for seat in seats)

@pytest.mark.parametrize("scope", ["plan", "roadmap"])
def test_policy_pin_ignores_carbon_preference_for_execute(monkeypatch, scope):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", CARBON)
    pin = ExecutionPolicyRule(model="gemini-4-neon")  # model-id-source: explicit policy pin under test
    command = _launch("execute", **{scope: pin})
    assert command[command.index("--model") + 1] == render_agy_model(pin.model, "high")


@pytest.mark.parametrize("action", ["execute", "plan", "repair"])
@pytest.mark.parametrize("pin_source", ["operator", "plan"])
def test_explicit_carbon_pin_remains_valid_outside_reviews(monkeypatch, action, pin_source):
    monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", CARBON)
    kwargs = {"model": CARBON} if pin_source == "operator" else {"plan": ExecutionPolicyRule(model=CARBON)}
    command = _launch(action, **kwargs)
    assert command[command.index("--model") + 1] == render_agy_model(CARBON, "high")
