"""Interactive planners should select the same roadmap as the installed runner."""

import os
from importlib import resources
from pathlib import Path
import subprocess
import sys
import venv

import pytest

from test_advisory_roadmap_status import ACTIVE, ADVISORY, paired_repo
from test_legible_roadmap_contract import (
    _build_source_fixture,
    _commit_all,
    _write_banner_roadmap,
    _write_status_registry,
)

BUNDLE = resources.files("phase_loop_runtime").joinpath("skills_bundle")
SELECTOR = """entry=$(command -v phase-loop) && entry=$(realpath "$entry") &&
  "${entry%/*}/python" -IB -c 'import sys; from pathlib import Path; from phase_loop_runtime.discovery import select_roadmap; print(select_roadmap(Path.cwd(), *sys.argv[1:]))'"""


@pytest.mark.parametrize("harness", ["claude", "codex", "gemini", "opencode"])
def test_shipped_plan_phase_default_and_manual_drafts(harness):
    planner = BUNDLE.joinpath(f"{harness}-plan-phase")
    text = planner.joinpath("SKILL.md").read_text(encoding="utf-8")
    assert SELECTOR in text
    assert text.index("Keep the runner-supplied roadmap and phase") < text.index(SELECTOR)
    assert "skip interactive selection" in text
    assert "repo-relative" in text.split(SELECTOR, 1)[1].split("For explicit manual authoring", 1)[0]
    assert "default highest" not in text.lower()
    assert "pick the highest version" not in text.lower()
    assert "first check the current repo and branch handoff" not in text
    assert "context only" in text
    assert "manual authoring" in text
    assert "Next command: none" in text and "automation.status=blocked" in text
    assert "next_skill: none" in text and "next_command: none" in text
    if harness == "claude":
        assert text.index("Resolve the roadmap and phase from the first command line") < text.index(SELECTOR)
        step = text.split("### Step 1", 1)[1]
        assert step.index("$PLAN_SPEC") < step.index("<spec-path>") < step.index(SELECTOR)
        assert "Skip lane task creation" in step
        closeout = planner.joinpath("references", "closeout-reflection-handoff.md").read_text(encoding="utf-8")
        assert "Next command: none" in closeout.split("## Final message to the user")[-1]


def test_active_registry_beats_newer_handoff(tmp_path, monkeypatch):
    fixture = _build_source_fixture(
        tmp_path / "repo", "handoff", monkeypatch, ADVISORY,
        home=tmp_path / "home", rel_path="specs/phase-plans-v13.md",
    )
    repo = fixture.repo
    active = "specs/phase-plans-v11.md"
    advisory = fixture.target.relative_to(repo).as_posix()
    _write_banner_roadmap(repo, active, ACTIVE)
    _write_status_registry(repo, {active: "active", advisory: "advisory"}, selected=active)
    _commit_all(repo, "register older active roadmap")
    assert fixture.reach_source() == fixture.target
    assert fixture.select() == repo / active


@pytest.mark.skipif(os.name != "posix", reason="POSIX console-script layout")
def test_installed_selector_round_trip(tmp_path, monkeypatch):
    """Model an isolated installation with only the phase-loop symlink on PATH."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    repo, advisory, registry = paired_repo(tmp_path)
    active = repo / "specs/phase-plans-v1.md"
    runtime = tmp_path / "tools with spaces"
    venv.EnvBuilder(symlinks=True).create(runtime)
    # Expose the test installation inside this disposable venv, independently of
    # the calling shell's Python, cwd and PYTHONPATH. No package installation.
    site = runtime / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    paths = [str(Path(p).resolve()) for p in sys.path if p and Path(p).is_dir()]
    (site / "fixture.pth").write_text("\n".join(paths), encoding="utf-8")
    entry = runtime / "bin" / "phase-loop"
    entry.touch(mode=0o755)
    front = tmp_path / "bin"
    front.mkdir()
    (front / "phase-loop").symlink_to(entry)
    monkeypatch.setenv("PATH", f"{front}:{os.environ['PATH']}")
    monkeypatch.delenv("PYTHONPATH", raising=False)

    def select(*args):
        return subprocess.run(
            ["sh", "-c", SELECTOR + ' "$@"', "select", *args],
            cwd=repo, capture_output=True, text=True, timeout=15,
        )

    result = select()
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()) == active
    assert select(active.relative_to(repo)).stdout.strip() == str(active)
    refused = select(advisory)
    assert refused.returncode != 0 and "NonActiveSelectionError" in refused.stderr
    registry.unlink()
    ambiguous = select()
    assert ambiguous.returncode != 0 and "AmbiguousRoadmapError" in ambiguous.stderr
    assert select(active).stdout.strip() == str(active)
    advisory.unlink()
    assert select().stdout.strip() == str(active)
    assert not (repo / ".phase-loop" / "state.json").exists()


def test_shipped_claude_executor_selects_only_for_implicit_version():
    executor = BUNDLE.joinpath("claude-execute-phase")
    text = executor.joinpath("references", "interactive-steps.md").read_text(encoding="utf-8")
    assert "auto-detected highest" not in text.lower()
    step = text.split("## Step 1 — Resolve + parse plan doc", 1)[1].split("\n## ", 1)[0]
    assert step.index("skip interactive selection in adapter mode") < step.index("$PLAN_DOC")
    assert step.index("$PLAN_DOC") < step.index("<plan-path>") < step.index("$PLAN_VERSION") < step.index(SELECTOR)
    assert 'with `"$PLAN_SPEC"`' in step and "repo root" in step
    assert "nonzero exit" in step and "empty output" in step and "missing file" in step
    assert r"exactly one `v\d+`" in step and "basename" in step and "never default to `v1`" in step
    assert "do not authorize execution" in step


@pytest.mark.skipif(os.name != "posix", reason="POSIX console-script layout")
def test_selector_without_runtime_cannot_supply_a_version(tmp_path):
    result = subprocess.run(
        ["/bin/sh", "-c", SELECTOR], cwd=tmp_path, env={"PATH": str(tmp_path)},
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode != 0 and not result.stdout.strip()
