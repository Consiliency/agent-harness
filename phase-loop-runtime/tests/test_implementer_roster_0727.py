"""The 0.7.27 implementer roster (maintainer ruling 2026-10-14).

Implementation (execute / repair, the ``implementer`` class) runs on
``gemini-4-neon`` at high, ``gpt-6.2-sol`` at medium (Sol 6.1 until 2026-11-19), ``claude-sonnet-5-6`` at
medium and ``grok-4.7`` at high. The Gemini worker runs ``gemini-4-neon-high``.
The roster must hold on BOTH resolution paths -- the executor defaults
(``resolve_profile_for_executor``) and the runner's shipped model policy -- and must be
LAUNCHED (the rendered argv), not only spelled (agent-harness#777). Planning, review,
the other workers and explicit operator models are unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

# Imported before phase_loop_runtime: it pins the skill-source root the runner seam needs.
from phase_loop_test_utils import make_repo, write_phase_plan

from phase_loop_runtime import profiles
from phase_loop_runtime.launcher import build_launch_request, build_launch_spec
from phase_loop_runtime.prompts import build_prompt

ROSTER = {  # model-id-source: test pins the 0.7.27 implementer roster under test
    "gemini": ("gemini-4-neon", "high"),
    "codex": ("gpt-6.2-sol", "medium"),
    "claude": ("claude-sonnet-5-6", "medium"),
    "grok": ("grok-4.7", "high"),
}
ARGV = {  # model-id-source: test pins the rendered provider argv
    "gemini": ["--model", "gemini-4-neon-high"],
    "codex": ["--model", "gpt-6.2-sol", "-c", 'model_reasoning_effort="medium"'],
    "claude": ["--model", "claude-sonnet-5-6", "--effort", "medium"],
    "grok": ["-m", "grok-4.7", "--reasoning-effort", "high"],
}
ROADMAP = Path("/repo/specs/phase-plans-v1.md")
PLAN = Path("/repo/plans/phase-plan-v1-RUNNER.md")


def _shipped(executor, action, **kw):
    selection = profiles.resolve_profile_for_executor(action=action, executor=executor, **kw)
    return profiles.resolve_execution_policy(
        action=action, executor=executor, model_selection=selection,
        operator_model=kw.get("model"), operator_effort=kw.get("effort"),
        model_policy_rule=profiles.shipped_model_policy_rule(action, executor),
    )


def _argv(executor, selection, *, action="execute"):
    spec = build_launch_spec(build_launch_request(
        executor=executor, action=action, repo=Path("/repo"), roadmap=ROADMAP, phase="RUNNER",
        plan=PLAN, model_selection=selection,
        prompt_bundle=build_prompt(action, ROADMAP, phase="RUNNER", plan=PLAN, harness_target=executor),
        json_output=False, bypass_approvals=False,
    ))
    return spec.command


def _contains(argv, run):
    return any(argv[i:i + len(run)] == run for i in range(len(argv)))


@pytest.mark.parametrize("executor", sorted(ROSTER))
@pytest.mark.parametrize("action", ["execute", "repair"])
def test_executor_default_path_runs_the_roster(executor, action):
    selection = profiles.resolve_profile_for_executor(action=action, executor=executor)
    assert (selection.model, selection.effort) == ROSTER[executor]


@pytest.mark.parametrize("executor", sorted(ROSTER))
@pytest.mark.parametrize("action", ["execute", "repair"])
def test_runner_shipped_policy_runs_the_roster(executor, action):
    policy = _shipped(executor, action)
    assert (policy.model, policy.effort, policy.model_class) == (*ROSTER[executor], "implementer")


@pytest.mark.parametrize("executor", sorted(ROSTER))
def test_implementer_class_is_the_roster_model(executor):
    assert profiles.resolve_model_class(executor, "implementer") == ROSTER[executor][0]


def test_planner_and_reviewer_classes_are_unchanged_by_the_roster():
    # agent-harness#1695 owns these (Gemini plans and reviews on NEON); the roster
    # moves only the implementer class and the Gemini worker.
    assert profiles.resolve_model_class("gemini", "planner") == "gemini-4-neon"
    assert profiles.resolve_model_class("gemini", "reviewer") == "gemini-4-neon"
    assert profiles.resolve_model_class("claude", "planner") == "claude-opus-5-6"
    assert profiles.resolve_model_class("codex", "planner") == "gpt-6.3-astra"


def test_workers():
    assert profiles.resolve_model_class("gemini", "worker") == "gemini-4-neon-high"
    assert profiles.resolve_model_class("codex", "worker") == "gpt-5.6-luna"
    assert profiles.resolve_model_class("claude", "worker") == "claude-haiku-4-5-20251001"
    assert profiles.resolve_model_class("grok", "worker") == "grok-4.7"


@pytest.mark.parametrize("executor", sorted(ROSTER))
def test_execute_launch_argv_carries_the_roster(executor, monkeypatch):
    # Agent View is the Claude route that binds --model (Channel inherits the session).
    monkeypatch.setenv("PHASE_LOOP_CLAUDE_ROUTE", "agent_view")
    argv = _argv(executor, profiles.resolve_profile_for_executor(action="execute", executor=executor))
    assert _contains(argv, ARGV[executor]), argv


@pytest.mark.parametrize(("executor", "action", "expected"), [
    ("gemini", "plan", ("gemini-4-neon", "high")),
    ("gemini", "review", ("gemini-4-neon", "high")),
    ("codex", "plan", ("gpt-6.3-astra", "high")),
    ("codex", "review", ("gpt-6.3-astra", "high")),
    ("claude", "roadmap", ("claude-opus-5-6", "max")),
    ("claude", "plan", ("claude-opus-5-6", "max")),
    ("claude", "review", ("claude-opus-5-6", "max")),
    ("grok", "plan", ("grok-4.7", "high")),
    ("opencode", "execute", ("openai/gpt-5.6-terra", "medium")),
])
def test_planning_review_and_opencode_routes_are_unchanged(executor, action, expected):
    selection = profiles.resolve_profile_for_executor(action=action, executor=executor)
    assert (selection.model, selection.effort) == expected


@pytest.mark.parametrize(("action", "expected_model"), [
    ("roadmap", "claude-opus-5-6"),
    ("plan", "claude-opus-5-6"),
    ("review", "claude-opus-5-6"),
])
def test_claude_authoring_and_review_pin_max_on_executor_default_path(action, expected_model):
    # agent-harness#1715 (follow-up 6 from agent-harness#1637): pin Claude's
    # roadmap/plan/review `max` effort on the executor-default path.
    selection = profiles.resolve_profile_for_executor(action=action, executor="claude")
    assert (selection.model, selection.effort) == (expected_model, "max")
    assert selection.source == "claude_default"
    assert profiles.EXECUTOR_EFFORT_OVERRIDES["claude"][action] == "max"


def test_shipped_policy_without_an_executor_keeps_its_effort():
    assert profiles.shipped_model_policy_rule("execute").effort == "high"
    assert profiles.shipped_model_policy_rule("execute", "opencode").effort == "high"
    assert profiles.shipped_model_policy_rule("plan", "codex").effort == "max"


@pytest.mark.parametrize(("executor", "model", "effort", "run"), [
    ("gemini", "gemini-3.5-flash-high", "high", ["--model", "gemini-3.5-flash-high"]),
    ("gemini", "gemini-3.8-flash", "medium", ["--model", "gemini-3.8-flash-medium"]),
    ("codex", "gpt-5.6-terra", "high", ["--model", "gpt-5.6-terra", "-c", 'model_reasoning_effort="high"']),
    ("claude", "claude-sonnet-5", "high", ["--model", "claude-sonnet-5", "--effort", "high"]),
    ("claude", "claude-sonnet-5-5", "high", ["--model", "claude-sonnet-5-5", "--effort", "high"]),
])
def test_explicit_operator_settings_still_win(executor, model, effort, run, monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_CLAUDE_ROUTE", "agent_view")
    policy = _shipped(executor, "execute", model=model, effort=effort)
    assert (policy.model, policy.effort) == (model, effort)
    selection = profiles.resolve_profile_for_executor(action="execute", executor=executor, model=model, effort=effort)
    assert _contains(_argv(executor, selection), run)


@pytest.mark.parametrize(("executor", "effort", "run"), [
    ("gemini", "medium", ["--model", "gemini-4-neon-medium"]),
    ("codex", "high", ["--model", "gpt-6.2-sol", "-c", 'model_reasoning_effort="high"']),
    ("claude", "high", ["--model", "claude-sonnet-5-6", "--effort", "high"]),
    ("grok", "medium", ["-m", "grok-4.7", "--reasoning-effort", "medium"]),
])
@pytest.mark.parametrize("action", ["execute", "repair"])
def test_explicit_effort_only_override_wins_on_executor_default_path(
    executor, effort, run, action, monkeypatch
):
    # agent-harness#1714 (follow-up 5 from agent-harness#1637): explicit --effort
    # without --model must skip the `model is not None` early return and still
    # override `effort_default` on the executor-default path, shipped policy, and argv.
    assert effort != ROSTER[executor][1]
    monkeypatch.setenv("PHASE_LOOP_CLAUDE_ROUTE", "agent_view")
    selection = profiles.resolve_profile_for_executor(action=action, executor=executor, effort=effort)
    assert (selection.model, selection.effort) == (ROSTER[executor][0], effort)
    assert selection.source == f"{executor}_default"
    policy = _shipped(executor, action, effort=effort)
    assert (policy.model, policy.effort) == (ROSTER[executor][0], effort)
    assert _contains(_argv(executor, selection, action=action), run)


class _Resolved(Exception):
    pass


@pytest.mark.parametrize("executor", sorted(ROSTER))
def test_runner_seam_resolves_the_roster(executor, tmp_path):
    # The runner's own seam (runner.run_loop -> resolve_execution_policy with the shipped
    # rule), not just the helpers. The resolution is captured and the run stops there,
    # before prompt assembly (which needs a skill-source tree this suite may not have).
    # agent-harness#1713 (claude-F8): also spy on `shipped_model_policy_rule` so every
    # executor (including gemini and grok, whose shipped implementer effort is `high`)
    # proves it passes `executor` into the runner's shipped policy lookup.
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add runner plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    resolved = []
    policy_calls = []
    real_policy_rule = runner.shipped_model_policy_rule
    real = runner.resolve_execution_policy

    def capture_rule(action, rule_executor=None):
        rule = real_policy_rule(action, rule_executor)
        policy_calls.append((action, rule_executor, rule))
        return rule

    def capture(**kwargs):
        policy = real(**kwargs)
        resolved.append((policy.action, policy.executor, policy.model, policy.effort, kwargs.get("model_policy_rule")))
        raise _Resolved

    with patch("phase_loop_runtime.runner.run_auth_preflight",
               return_value=type("Preflight", (), {"ok": True, "metadata": {"probes": []}})()), \
            patch("phase_loop_runtime.runner.shipped_model_policy_rule", side_effect=capture_rule), \
            patch("phase_loop_runtime.runner.resolve_execution_policy", side_effect=capture), \
            pytest.raises(_Resolved):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor=executor)
    assert len(policy_calls) == 1
    assert policy_calls[0][:2] == ("execute", executor)
    assert resolved == [("execute", executor, *ROSTER[executor], policy_calls[0][2])]


@pytest.mark.parametrize(("executor", "sentinel_effort"), [
    ("claude", "low"),
    ("codex", "low"),
    ("gemini", "medium"),
    ("grok", "medium"),
])
def test_runner_seam_distinguishes_every_executor_from_shared_high_effort_1713(
    executor, sentinel_effort, tmp_path, monkeypatch
):
    # agent-harness#1713 (claude-F8): falsifier for M2 across ALL four executors.
    # Giving `executor` a supported sentinel implementer effort distinct from the
    # un-scoped `shipped_model_policy_rule("execute").effort == "high"` makes even
    # `gemini` and `grok` turn red if `runner.run_loop` drops the `executor` argument.
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner

    assert sentinel_effort != profiles.shipped_model_policy_rule("execute").effort
    assert sentinel_effort != ROSTER[executor][1]
    monkeypatch.setitem(profiles.IMPLEMENTER_EFFORTS, executor, sentinel_effort)
    monkeypatch.setitem(
        profiles.EXECUTOR_EFFORT_OVERRIDES,
        executor,
        {**profiles.EXECUTOR_EFFORT_OVERRIDES[executor], "execute": sentinel_effort, "repair": sentinel_effort},
    )

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add runner plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    resolved = []
    real = runner.resolve_execution_policy

    def capture(**kwargs):
        policy = real(**kwargs)
        resolved.append((policy.action, policy.executor, policy.model, policy.effort))
        raise _Resolved

    with patch("phase_loop_runtime.runner.run_auth_preflight",
               return_value=type("Preflight", (), {"ok": True, "metadata": {"probes": []}})()), \
            patch("phase_loop_runtime.runner.resolve_execution_policy", side_effect=capture), \
            pytest.raises(_Resolved):
        runner.run_loop(repo, roadmap, phase="RUNNER", executor=executor)
    assert resolved == [("execute", executor, ROSTER[executor][0], sentinel_effort)]


@pytest.mark.parametrize("executor", sorted(profiles.IMPLEMENTER_EFFORTS))
@pytest.mark.parametrize("action", ["execute", "repair"])
def test_executor_defaults_and_shipped_policy_agree(executor, action):
    # One source (IMPLEMENTER_EFFORTS) for both paths: they cannot drift apart.
    assert (
        profiles.EXECUTOR_EFFORT_OVERRIDES[executor][action]
        == profiles.shipped_model_policy_rule(action, executor).effort
        == profiles.IMPLEMENTER_EFFORTS[executor]
    )
    assert sorted(profiles.IMPLEMENTER_EFFORTS) == sorted(ROSTER)


@pytest.mark.parametrize(("executor", "expected"), [
    ("claude", ("claude-opus-5-6", "high")),
    ("codex", ("gpt-6.3-astra", "high")),
])
def test_governed_repair_escalation_keeps_the_shipped_high_effort(executor, expected, tmp_path):
    # A governed repair that escalates to the planner class keeps main's shipped `high`
    # effort: the roster's per-executor implementer effort applies to the implementer
    # class only. Driven through the run_loop seam; the escalated policy is captured
    # and the run stops before launch.
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner
    from phase_loop_runtime.events import append_event
    from phase_loop_runtime.models import LoopEvent, utc_now
    from phase_loop_runtime.provenance import event_provenance

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "CONTRACT", roadmap, owned_files=("README.md",))
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add repair plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    blocker = {
        "human_required": False,
        "blocker_class": "repeated_verification_failure",
        "blocker_summary": "Repair emitted the same malformed closeout.",
        "required_human_inputs": (),
        "access_attempts": (),
    }
    for _ in range(2):
        append_event(repo, LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase="CONTRACT",
            action="run", status="blocked", model=ROSTER[executor][0], reasoning_effort=ROSTER[executor][1],
            source="fixture", blocker=blocker,
            metadata={
                "launch_request": {"executor": executor, "action": "repair", "repo": str(repo),
                                   "roadmap": str(roadmap), "phase": "CONTRACT", "plan": str(plan)},
                "terminal_summary": {"terminal_status": "blocked", "verification_status": "blocked",
                                     "next_action": "Retry repair on the heavy class.", "dirty_paths": []},
            },
            selected_executor=executor, **event_provenance(roadmap, "CONTRACT"),
        ))
    escalated = []
    real = runner.apply_model_class_escalation

    def capture(policy, **kwargs):
        application = real(policy, **kwargs)
        escalated.append((application.applied, application.policy.model, application.policy.effort))
        raise _Resolved

    with patch("phase_loop_runtime.runner.run_auth_preflight",
               return_value=type("Preflight", (), {"ok": True, "metadata": {"probes": []}})()), \
            patch("phase_loop_runtime.runner.apply_model_class_escalation", side_effect=capture), \
            pytest.raises(_Resolved):
        runner.run_loop(repo, roadmap, phase="CONTRACT", executor=executor, run_mode="governed")
    assert escalated == [(True, *expected)]


@pytest.mark.parametrize(("executor", "expected_argv"), [
    ("claude", ["--model", "claude-opus-5-6", "--effort", "high"]),
    ("codex", ["--model", "gpt-6.3-astra", "-c", 'model_reasoning_effort="high"']),
])
def test_governed_repair_escalation_launch_argv_carries_escalated_high_effort_1713(
    executor, expected_argv, tmp_path, monkeypatch
):
    # agent-harness#1713 (D4 amendment): standalone (laned) pin that governed repair
    # escalation carries the escalated planner model and `high` effort all the way
    # into the rendered provider launch argv (claude `--effort high`, codex
    # `model_reasoning_effort="high"`).
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner
    from phase_loop_runtime.events import append_event
    from phase_loop_runtime.models import LoopEvent, utc_now
    from phase_loop_runtime.provenance import event_provenance

    monkeypatch.setenv("PHASE_LOOP_CLAUDE_ROUTE", "agent_view")
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "phase-loop-skills").is_dir():
        monkeypatch.setenv("PHASE_LOOP_RUNNER_REPO_ROOT", str(repo_root))

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "CONTRACT", roadmap, owned_files=("README.md",))
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add repair plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    blocker = {
        "human_required": False,
        "blocker_class": "repeated_verification_failure",
        "blocker_summary": "Repair emitted the same malformed closeout.",
        "required_human_inputs": (),
        "access_attempts": (),
    }
    for _ in range(2):
        append_event(repo, LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase="CONTRACT",
            action="run", status="blocked", model=ROSTER[executor][0], reasoning_effort=ROSTER[executor][1],
            source="fixture", blocker=blocker,
            metadata={
                "launch_request": {"executor": executor, "action": "repair", "repo": str(repo),
                                   "roadmap": str(roadmap), "phase": "CONTRACT", "plan": str(plan)},
                "terminal_summary": {"terminal_status": "blocked", "verification_status": "blocked",
                                     "next_action": "Retry repair on the heavy class.", "dirty_paths": []},
            },
            selected_executor=executor, **event_provenance(roadmap, "CONTRACT"),
        ))

    # The repair now passes through planning review before launch construction.
    from governed_round_fixtures import ALL_VENDORS, ignore_runtime_state, synthetic_round_patches

    ignore_runtime_state(repo)
    reviewers = tuple(vendor for vendor in ALL_VENDORS if vendor != executor)
    for target, name, value in synthetic_round_patches(vendors=reviewers):
        monkeypatch.setattr(target, name, value)

    captured = []
    real_spec = runner.build_launch_spec

    def capture_spec(request):
        spec = real_spec(request)
        captured.append((request.action, request.executor, spec.executor, list(spec.command)))
        raise _Resolved

    with patch("phase_loop_runtime.runner.run_auth_preflight",
               return_value=type("Preflight", (), {"ok": True, "metadata": {"probes": []}})()), \
            patch("phase_loop_runtime.runner.build_launch_spec", side_effect=capture_spec), \
            pytest.raises(_Resolved):
        runner.run_loop(repo, roadmap, phase="CONTRACT", executor=executor, run_mode="governed")
    assert len(captured) == 1
    action, req_executor, spec_executor, argv = captured[0]
    assert (action, req_executor, spec_executor) == ("repair", executor, executor)
    assert _contains(argv, expected_argv), argv


# agent-harness#1711 (follow-up 2 from agent-harness#1637): when pi flips to
# claude for a Claude model pin, the shipped model_policy rule must be resolved
# for the post-flip executor (claude -> medium on execute/repair), while still
# honoring explicit operator/plan effort pins, explicit pi overrides, and None.
@pytest.mark.parametrize("action", ["execute", "repair"])
@pytest.mark.parametrize("model", ["claude-sonnet-5-6", " claude-sonnet-5-6 ", "anthropic/claude-sonnet-5-6"])
def test_pi_to_claude_flip_resolves_shipped_effort_from_post_flip_executor(action, model):
    policy = _shipped("pi", action, model=model)
    assert (policy.executor, policy.model, policy.effort) == ("claude", model.strip(), "medium")


@pytest.mark.parametrize("launch_mode", ["execute", "repair"])
def test_pi_to_claude_flip_through_runner_seam_builds_claude_launch(launch_mode, tmp_path, monkeypatch):
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner
    from phase_loop_runtime.events import append_event
    from phase_loop_runtime.models import LoopEvent, utc_now
    from phase_loop_runtime.provenance import event_provenance

    monkeypatch.setenv("PHASE_LOOP_CLAUDE_ROUTE", "agent_view")
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "phase-loop-skills").is_dir():
        monkeypatch.setenv("PHASE_LOOP_RUNNER_REPO_ROOT", str(repo_root))
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    phase = "RUNNER" if launch_mode == "execute" else "CONTRACT"
    plan = write_phase_plan(repo, phase, roadmap, owned_files=("README.md",))
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add runner plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    if launch_mode == "repair":
        append_event(repo, LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=phase,
            action="run", status="blocked", model="claude-sonnet-5-5", reasoning_effort="medium",
            source="fixture",
            blocker={
                "human_required": False,
                "blocker_class": "verification_failure",
                "blocker_summary": "Initial verification failed.",
                "required_human_inputs": (),
                "access_attempts": (),
            },
            metadata={
                "launch_request": {"executor": "claude", "action": "execute", "repo": str(repo),
                                   "roadmap": str(roadmap), "phase": phase, "plan": str(plan)},
                "terminal_summary": {"terminal_status": "blocked", "verification_status": "blocked",
                                     "next_action": "Repair verification failure.", "dirty_paths": []},
            },
            selected_executor="claude", **event_provenance(roadmap, phase),
        ))

    captured = []
    real_spec = runner.build_launch_spec

    def capture_spec(request):
        spec = real_spec(request)
        captured.append((
            request.action,
            request.executor,
            request.dispatch_decision.selected_executor if request.dispatch_decision else None,
            request.prompt_bundle.expected_skill_pack,
            spec.executor,
            list(spec.command),
        ))
        raise _Resolved

    with patch("phase_loop_runtime.runner.run_auth_preflight",
               return_value=type("Preflight", (), {"ok": True, "metadata": {"probes": []}})()), \
            patch("phase_loop_runtime.runner.build_launch_spec", side_effect=capture_spec), \
            pytest.raises(_Resolved):
        runner.run_loop(
            repo,
            roadmap,
            phase=phase,
            executor="pi",
            model="claude-sonnet-5-5",
            # agent-harness#2051: a governed run refuses explicit Pi before this flip
            # (test_review_independence_unknown_provider_2051); the flip is autonomous-only.
            run_mode="autonomous",
        )
    assert len(captured) == 1
    action, req_executor, decision_executor, skill_pack, spec_executor, argv = captured[0]
    assert (action, req_executor, decision_executor, spec_executor) == (
        launch_mode, "claude", "claude", "claude",
    )
    assert skill_pack and all(s.startswith("claude-") for s in skill_pack), skill_pack
    assert "pi-agent-watch" not in argv, argv
    assert _contains(argv, ["--model", "claude-sonnet-5-5", "--effort", "medium"]), argv


@pytest.mark.parametrize(("constraint_kwargs", "expected_reason"), [
    ({"disabled_executors": ("claude",)}, "disabled_executor"),
    ({"allowed_executors": ("pi",)}, "executor_not_allowed"),
])
def test_pi_to_claude_flip_respects_dispatch_restrictions(constraint_kwargs, expected_reason, tmp_path):
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner
    from phase_loop_runtime.events import read_events

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add runner plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)

    def must_not_build_launch(request):
        raise AssertionError(f"blocked pi->claude flip must not build launch spec: {request.executor}")

    with patch("phase_loop_runtime.runner.build_launch_spec", side_effect=must_not_build_launch):
        snapshot, results = runner.run_loop(
            repo,
            roadmap,
            phase="RUNNER",
            executor="pi",
            model="claude-sonnet-5-5",
            **constraint_kwargs,
        )
    assert results == []
    assert snapshot.phases["RUNNER"] == "blocked"
    events = read_events(repo)
    assert events and events[-1]["status"] == "blocked"
    decision = events[-1]["metadata"]["dispatch_decision"]
    assert decision.get("selected_executor") is None
    assert decision["blocked_reason"] == expected_reason


@pytest.mark.parametrize("fallback_executors", [(), ("pi",)])
def test_pi_to_claude_flip_repair_blocks_after_repeated_claude_failures(fallback_executors, tmp_path):
    """The repair-loop guard sees the flipped Claude executor. agent-harness#2051: a governed
    run refuses explicit Pi before the flip, so this runs autonomously."""
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner
    from phase_loop_runtime.events import append_event, read_events
    from phase_loop_runtime.models import LoopEvent, utc_now
    from phase_loop_runtime.provenance import event_provenance

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "CONTRACT", roadmap, owned_files=("README.md",))
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add repair plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    blocker = {
        "human_required": False,
        "blocker_class": "repeated_verification_failure",
        "blocker_summary": "Repair emitted the same malformed closeout.",
        "required_human_inputs": (),
        "access_attempts": (),
    }
    for _ in range(2):
        append_event(repo, LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase="CONTRACT",
            action="run", status="blocked", model="claude-sonnet-5-5", reasoning_effort="medium",
            source="fixture", blocker=blocker,
            metadata={
                "launch_request": {"executor": "claude", "action": "repair", "repo": str(repo),
                                   "roadmap": str(roadmap), "phase": "CONTRACT", "plan": str(plan)},
                "terminal_summary": {"terminal_status": "blocked", "verification_status": "blocked",
                                     "next_action": "Retry repair.", "dirty_paths": []},
            },
            selected_executor="claude", **event_provenance(roadmap, "CONTRACT"),
        ))

    def must_not_build_launch(request):
        raise AssertionError(f"repeated Claude repairs must block instead of launching: {request.executor}")

    with patch("phase_loop_runtime.runner.build_launch_spec", side_effect=must_not_build_launch):
        snapshot, results = runner.run_loop(
            repo,
            roadmap,
            phase="CONTRACT",
            executor="pi",
            model="claude-sonnet-5-5",
            fallback_executors=fallback_executors,
            run_mode="autonomous",
        )
    assert results == []
    assert snapshot.phases["CONTRACT"] == "blocked"
    events = read_events(repo)
    assert events[-1]["status"] == "blocked"
    assert events[-1]["blocker"]["blocker_class"] == "repeated_verification_failure"
    guard = events[-1]["metadata"]["repair_loop_guard"]
    assert guard["status"] == "blocked"
    assert guard["from_executor"] == "claude"


def test_post_policy_dispatch_fails_closed_when_degraded_plan_executor_diverts_to_fallback(tmp_path):
    import subprocess
    from unittest.mock import patch

    from phase_loop_runtime import runner
    from phase_loop_runtime.events import read_events
    from phase_loop_runtime.state_degradation import record_degradation

    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    plan.write_text(
        plan.read_text(encoding="utf-8")
        + "\n## Execution Policy\n- execute: executor=`claude`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", str(plan.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add claude-pinned plan"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
    record_degradation(repo, "claude", "account_or_billing_setup", "RUNNER", "Claude degraded for test.", 600)

    def must_not_build_launch(request):
        raise AssertionError(
            f"degraded plan-pinned Claude must fail closed instead of launching: {request.executor}"
        )

    with patch("phase_loop_runtime.runner.build_launch_spec", side_effect=must_not_build_launch):
        snapshot, results = runner.run_loop(repo, roadmap, phase="RUNNER")
    assert results == []
    assert snapshot.phases["RUNNER"] == "blocked"
    events = read_events(repo)
    assert events and events[-1]["status"] == "blocked"
    assert events[-1]["blocker"]["blocker_class"] == "contract_bug"
    assert "instead of execution policy executor `claude`" in events[-1]["blocker"]["blocker_summary"]


@pytest.mark.parametrize("action", ["execute", "repair"])
@pytest.mark.parametrize("policy_kwarg", ["plan_policy", "roadmap_policy"])
def test_pi_to_claude_flip_does_not_leak_claude_effort_to_higher_priority_executor(action, policy_kwarg):
    from phase_loop_runtime.models import ExecutionPolicyRule

    selection = profiles.resolve_profile_for_executor(
        action=action, executor="pi", model="claude-sonnet-5-5",
    )
    kwargs = {
        policy_kwarg: ExecutionPolicyRule(
            executor="grok",
            source="plan" if policy_kwarg == "plan_policy" else "roadmap",
        ),
    }
    policy = profiles.resolve_execution_policy(
        action=action,
        executor="pi",
        model_selection=selection,
        operator_model="claude-sonnet-5-5",
        model_policy_rule=profiles.shipped_model_policy_rule(action, "pi"),
        **kwargs,
    )
    assert (policy.executor, policy.effort) == ("grok", "high")

    unreasoned_pi = profiles.resolve_execution_policy(
        action=action,
        executor="pi",
        model_selection=selection,
        operator_model="claude-sonnet-5-5",
        plan_policy=ExecutionPolicyRule(executor="pi", source="plan"),
        model_policy_rule=profiles.shipped_model_policy_rule(action, "pi"),
    )
    assert (unreasoned_pi.executor, unreasoned_pi.effort) == ("pi", "high")


def test_pi_to_claude_flip_preserves_explicit_effort_plan_pin_and_none_policy():
    from phase_loop_runtime.models import ExecutionPolicyRule

    # Operator --effort still wins.
    op = _shipped("pi", "execute", model="claude-sonnet-5-5", effort="high")
    assert (op.executor, op.model, op.effort) == ("claude", "claude-sonnet-5-5", "high")

    # Explicit plan effort still wins over Claude's shipped medium.
    selection = profiles.resolve_profile_for_executor(
        action="execute", executor="pi", model="claude-sonnet-5-5",
    )
    planned = profiles.resolve_execution_policy(
        action="execute",
        executor="pi",
        model_selection=selection,
        operator_model="claude-sonnet-5-5",
        plan_policy=ExecutionPolicyRule(effort="high", source="plan"),
        model_policy_rule=profiles.shipped_model_policy_rule("execute", "pi"),
    )
    assert (planned.executor, planned.effort) == ("claude", "high")

    # Explicit pi executor override prevents the flip and keeps pi's shipped high.
    pinned_pi = profiles.resolve_execution_policy(
        action="execute",
        executor="pi",
        model_selection=selection,
        operator_model="claude-sonnet-5-5",
        plan_policy=ExecutionPolicyRule(
            executor="pi", source="plan", override_reason="keep pi",
        ),
        model_policy_rule=profiles.shipped_model_policy_rule("execute", "pi"),
    )
    assert (pinned_pi.executor, pinned_pi.effort) == ("pi", "high")

    # Empty-policy back-compat (model_policy_rule=None) is untouched.
    no_policy = profiles.resolve_execution_policy(
        action="execute",
        executor="pi",
        model_selection=selection,
        operator_model="claude-sonnet-5-5",
        model_policy_rule=None,
    )
    assert (no_policy.executor, no_policy.effort) == ("claude", selection.effort)
