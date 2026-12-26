"""``maintain-skills`` plans on the heavy model and applies approved edits on the implementer.

Driven through ``cli.main``: the CLI used to pre-fill the planning profile, and its
``--allow-skill`` default crashed argparse, so a test that calls ``run_loop`` sees neither.
``test_phase_loop_maintenance.py`` needs the dotfiles tree; this file runs standalone.
"""
from __future__ import annotations

import pytest

from phase_loop_runtime import cli, maintenance
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.profiles import OPENAI_HEAVY_MODEL, OPENAI_IMPLEMENTER_MODEL
from phase_loop_test_utils import make_repo

PLAN = (OPENAI_HEAVY_MODEL, "high")
EDIT = (OPENAI_IMPLEMENTER_MODEL, "medium")


@pytest.fixture
def maintain(tmp_path, monkeypatch):
    """Run ``phase-loop maintain-skills --dry-run`` and return the Codex commands it built."""
    home = tmp_path / "home"
    for name in ("branch-a", "branch-b"):
        branch = home / ".codex" / "skills" / "codex-plan-phase" / "reflections" / "0123abcd" / name
        branch.mkdir(parents=True)
        (branch / "one.md").write_text(
            f"## What didn't\nfriction {name}\n\n## Improvements to SKILL.md\nNone.\n", encoding="utf-8"
        )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PHASE_LOOP_SKILL_BUNDLE", raising=False)
    repo = make_repo(tmp_path / "work")
    plan = repo / "plans" / "skill-plan.md"
    plan.write_text("# plan\n", encoding="utf-8")
    commands: list[list[str]] = []

    def fake_launch(command, **_kwargs):
        commands.append(list(command))
        return LaunchResult(command=command, returncode=0, output="")

    monkeypatch.setattr(maintenance, "launch", fake_launch)

    def run(*argv: str, edits: bool = False) -> list[list[str]]:
        if edits:
            argv = ("--apply-skill-edits", "--improvement-plan", str(plan), *argv)
        cli.main([
            "maintain-skills", "--repo", str(repo),
            "--roadmap", str(repo / "specs" / "phase-plans-v1.md"), "--dry-run", *argv,
        ])
        return commands

    return run


def _selection(command: list[str]) -> tuple[str, str]:
    prefix = 'model_reasoning_effort="'
    effort = next(item for item in command if item.startswith(prefix))
    return command[command.index("--model") + 1], effort[len(prefix):-1]


def test_planning_keeps_the_heavy_model_at_high_effort(maintain):
    command, = maintain()
    assert _selection(command) == PLAN
    assert "codex-skill-improvement-planner" in command[-1]


def test_applying_an_approved_plan_uses_the_implementer_at_medium_effort(maintain):
    command, = maintain("--allow-skill", "codex-plan-phase", edits=True)
    assert _selection(command) == EDIT
    assert "codex-skill-editor --improvement-plan" in command[-1]


def test_repeated_allow_skill_flags_reach_one_editor_session_in_order(maintain):
    command, = maintain("--allow-skill", "codex-plan-phase", "--allow-skill", "codex-execute-phase", edits=True)
    assert command[-1].endswith("--allow-skill codex-plan-phase --allow-skill codex-execute-phase")


def test_allow_skill_values_do_not_leak_between_parses():
    parser = cli.build_parser()
    first = parser.parse_args(["maintain-skills", "--allow-skill", "codex-plan-phase"])
    second = parser.parse_args(["maintain-skills", "--allow-skill", "codex-run-train"])
    assert (first.allow_skill, second.allow_skill) == (["codex-plan-phase"], ["codex-run-train"])
    assert not parser.parse_args(["maintain-skills"]).allow_skill


@pytest.mark.parametrize("allow", [(), ("--allow-skill", "claude-plan-phase")])
def test_editing_still_needs_a_codex_allowlist(maintain, allow):
    assert maintain(*allow, edits=True) == []


@pytest.mark.parametrize(("flags", "expected"), [
    (("--model-profile", "skill-maintenance"), PLAN),
    (("--effort", "high"), (OPENAI_IMPLEMENTER_MODEL, "high")),
    (("--model", OPENAI_HEAVY_MODEL), (OPENAI_HEAVY_MODEL, "medium")),
])
def test_explicit_model_options_win_when_editing(maintain, flags, expected):
    command, = maintain("--allow-skill", "codex-plan-phase", *flags, edits=True)
    assert _selection(command) == expected


def test_explicit_profile_wins_when_planning(maintain):
    command, = maintain("--model-profile", "skill-edit")
    assert _selection(command) == EDIT
