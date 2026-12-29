"""agent-harness#293: a dry run must not rewrite the tracked plan manifest."""
from __future__ import annotations

import subprocess
from dataclasses import replace
from unittest.mock import patch

import pytest

import phase_loop_runtime.plan_manifest as pm
from phase_loop_runtime.cli import main as cli_main
from phase_loop_runtime.events import append_event
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.maintenance import MaintenanceOptions, run_maintenance
from phase_loop_runtime.runner import run_loop
from phase_loop_test_utils import make_repo, provenanced_event, write_phase_plan


def _tracked_changes(repo):
    return subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=repo, check=True, text=True, capture_output=True,
    ).stdout


@pytest.fixture
def seeded(tmp_path):
    """A committed repo with both pending manifest writes: a plan no entry names, and an
    entry whose plan file is missing."""
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    write_phase_plan(repo, "RUNNER", roadmap)
    gone = write_phase_plan(repo, "ACCESS", roadmap)
    orphan = next(e for e in pm.import_existing_phase_plans(repo).plans if e.phase_alias == "ACCESS")
    gone.unlink()
    pm._write_manifest(repo, pm.DotfilesPlanManifest(plans=(orphan,)))
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "seed"], cwd=repo, check=True)
    assert _tracked_changes(repo) == ""
    return repo, roadmap


def _statuses(repo):
    return {entry.phase_alias: entry.status for entry in pm.read_manifest(repo).plans}


@pytest.mark.parametrize("extra", [
    {"phase": "RUNNER"},
    {},
    {"rotate_executors": "no-such-executor"},  # refused before the loop starts
])
def test_dry_run_leaves_the_manifest_untouched(seeded, extra):
    repo, roadmap = seeded
    before = (repo / "plans" / "manifest.json").read_bytes()
    run_loop(repo, roadmap, dry_run=True, **extra)
    assert (repo / "plans" / "manifest.json").read_bytes() == before
    assert _tracked_changes(repo) == ""


def test_dry_run_command_leaves_the_manifest_untouched(seeded):
    repo, roadmap = seeded
    before = (repo / "plans" / "manifest.json").read_bytes()
    returncode = cli_main(["dry-run", "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "RUNNER"])
    assert returncode == 0
    assert (repo / "plans" / "manifest.json").read_bytes() == before
    assert _tracked_changes(repo) == ""


@pytest.mark.parametrize("person", [True, False], ids=["person", "no_person"])
@pytest.mark.parametrize("status", ["blocked", "awaiting_phase_closeout"])
def test_dry_run_of_a_stopped_phase_that_is_not_current_leaves_the_manifest_untouched(seeded, status, person):
    repo, roadmap = seeded
    blocker = {
        "human_required": person, "blocker_class": "admin_approval" if person else "contract_bug",
        "blocker_summary": "fixture", "required_human_inputs": (), "access_attempts": (),
    }
    for second, (phase, state) in enumerate((("ACCESS", "blocked"), ("RUNNER", status)), start=1):
        append_event(repo, replace(
            provenanced_event(repo, roadmap, phase, state), timestamp=f"2026-01-01T00:00:0{second}Z",
            blocker=blocker if state == "blocked" else None,
        ))
    before = (repo / "plans" / "manifest.json").read_bytes()
    snapshot, _results = run_loop(repo, roadmap, phase="RUNNER", dry_run=True)
    assert (snapshot.current_phase, snapshot.phases["RUNNER"]) == ("ACCESS", status)
    assert (repo / "plans" / "manifest.json").read_bytes() == before
    assert _tracked_changes(repo) == ""


def test_maintenance_dry_run_leaves_the_manifest_untouched(seeded):
    repo, roadmap = seeded
    before = (repo / "plans" / "manifest.json").read_bytes()
    with patch("phase_loop_runtime.maintenance.collect_reflection_inventory", return_value={"due": False}):
        _, results = run_maintenance(repo, roadmap, MaintenanceOptions(), dry_run=True)
    assert results == []
    assert (repo / "plans" / "manifest.json").read_bytes() == before


def test_dry_run_does_not_create_a_manifest(tmp_path):
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    write_phase_plan(repo, "RUNNER", roadmap)
    run_loop(repo, roadmap, phase="RUNNER", dry_run=True)
    assert not (repo / "plans" / "manifest.json").exists()


def test_normal_run_still_updates_the_manifest(seeded):
    # Control: the same repo has manifest writes waiting, and a real run makes them.
    repo, roadmap = seeded
    assert _statuses(repo) == {"ACCESS": "imported"}
    with patch(
        "phase_loop_runtime.runner.run_auth_preflight",
        return_value=type("Preflight", (), {"ok": True, "metadata": {"probes": []}})(),
    ), patch(
        "phase_loop_runtime.runner.launch_with_spec",
        return_value=LaunchResult(command=["codex"], returncode=1, output="boom", executor="codex"),
    ):
        run_loop(repo, roadmap, phase="RUNNER", executor="codex")
    assert _statuses(repo) == {"ACCESS": "orphaned", "RUNNER": "imported"}
