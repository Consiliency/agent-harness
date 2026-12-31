"""agent-harness#2812: a plan or roadmap policy never puts an internal model name on argv.

Every launch here is a dry run or a built spec; no vendor CLI is started.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from phase_loop_runtime.discovery import (
    execution_policy_for_action,
    execution_policy_for_lane,
    parse_execution_policy,
)
from phase_loop_runtime.launcher import build_launch_request, build_launch_spec
from phase_loop_runtime.profiles import (
    EXECUTOR_MODEL_OVERRIDES,
    resolve_execution_policy,
    resolve_model_selection_from_policy,
    resolve_profile_for_executor,
    shipped_model_policy_rule,
)
from phase_loop_runtime.prompts import build_prompt
from phase_loop_runtime.runner import run_loop
from phase_loop_test_utils import make_repo, write_phase_plan

PROTOCOL = Path(__file__).resolve().parents[1] / "protocol" / "protocol.md"
INHERIT = "work-unit=`lane_execute`, effort=`medium`, unsupported=`inherit_default`, inherit-default=`true`"


@pytest.fixture(autouse=True)
def _no_local_gemini_preference(monkeypatch):
    monkeypatch.delenv("PHASE_LOOP_GEMINI_MODEL", raising=False)


def _dry_run_argv(tmp_path, line: str, *, layer: str) -> list[str]:
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    policy = f"\n## Execution Policy\n{line}\n"
    if layer == "roadmap":
        roadmap.write_text(roadmap.read_text(encoding="utf-8") + policy, encoding="utf-8")
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    if layer == "plan":
        plan.write_text(plan.read_text(encoding="utf-8") + policy, encoding="utf-8")
    snapshot, results = run_loop(
        repo=repo, roadmap=roadmap, phase="RUNNER", executor="gemini", dry_run=True
    )
    assert len(results) == 1, snapshot.blocker_summary
    assert results[0].dry_run
    return list(results[0].command)


@pytest.mark.parametrize("layer", ["plan", "roadmap"])
@pytest.mark.parametrize(
    ("line", "preference", "expected"),
    [
        (f"- work-unit defaults: {INHERIT}", None, "gemini-4-neon-medium"),
        (f"- execute: model=`gemini-3.8-flash`, {INHERIT}", None, "gemini-3.8-flash-medium"),
        (f"- execute: model=`phase-loop-unknown`, {INHERIT}", None, "gemini-4-neon-medium"),
        (f"- execute: model=`phase-loop-unknown`, {INHERIT}", "gemini-4-argon", "gemini-4-argon-medium"),
        (
            "- execute: effort=`medium`, unsupported=`fallback`, fallback=`phase-loop-execute-medium`",
            None,
            "gemini-4-neon-medium",
        ),
    ],
    ids=["default-model", "policy-model", "unknown-name", "unknown-name-local-preference", "named-fallback"],
)
def test_policy_dry_run_passes_agy_a_real_model(tmp_path, monkeypatch, layer, line, preference, expected):
    if preference:
        monkeypatch.setenv("PHASE_LOOP_GEMINI_MODEL", preference)
    argv = _dry_run_argv(tmp_path, line, layer=layer)
    assert argv[:3] == ["agy", "--model", expected]


def _resolve(executor: str, action: str, plan_policy):
    return resolve_execution_policy(
        action=action,
        executor=executor,
        model_selection=resolve_profile_for_executor(
            action=action, executor=executor, plan_policy=plan_policy
        ),
        plan_policy=plan_policy,
        model_policy_rule=shipped_model_policy_rule(action, executor),
    )


@pytest.mark.parametrize("action", ["roadmap", "plan", "execute", "repair", "review"])
@pytest.mark.parametrize("executor", sorted(EXECUTOR_MODEL_OVERRIDES))
def test_inherit_default_keeps_every_executors_own_default(tmp_path, executor, action):
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    plan.write_text(
        plan.read_text(encoding="utf-8") + f"\n## Execution Policy\n- work-unit defaults: {INHERIT}\n",
        encoding="utf-8",
    )
    policy = execution_policy_for_action(parse_execution_policy(plan, kind="plan"), action)
    resolved = _resolve(executor, action, policy)
    assert resolved.model == EXECUTOR_MODEL_OVERRIDES[executor][action]
    spec = build_launch_spec(
        build_launch_request(
            executor=executor,
            action=action,
            repo=repo,
            roadmap=roadmap,
            phase="RUNNER",
            plan=plan,
            model_selection=resolve_model_selection_from_policy(profile=action, resolved_policy=resolved),
            prompt_bundle=build_prompt(
                action, roadmap=roadmap, phase="RUNNER", plan=plan, harness_target=executor
            ),
            json_output=False,
            bypass_approvals=False,
        )
    )
    assert spec.command
    assert not [part for part in spec.command if part.startswith("phase-loop-")]


def test_the_documented_sample_policy_resolves_to_real_gemini_models(tmp_path):
    section = PROTOCOL.read_text(encoding="utf-8").split("The accepted syntax is line-oriented markdown:", 1)[1]
    sample = tmp_path / "roadmap.md"
    sample.write_text(re.search(r"```markdown\n(.*?)```", section, re.S).group(1), encoding="utf-8")
    document = parse_execution_policy(sample, kind="roadmap")
    assert document.parse_error is None

    lane = execution_policy_for_lane(document, "execute", "SL-2")
    assert lane.executor == "gemini"
    assert _resolve("gemini", "execute", lane).model == "gemini-4-neon"
    defaults = execution_policy_for_action(document, "plan")
    assert _resolve("gemini", "plan", defaults).model == "gemini-4-neon"
