"""Pi lanes for OpenShell while the runner's environment sets ``PI_SANDBOX_PLACEMENT``."""
from __future__ import annotations

import json
import os
import re
import shlex
from types import SimpleNamespace

import pytest

from phase_loop_runtime import launcher, runner, thin_openshell_runner as thin
from phase_loop_runtime.cli import main
from phase_loop_runtime.events import read_events
from phase_loop_runtime.models import HarnessLaneAssignment, PromptBundle
from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan
from test_phase_loop_wave_runner import _concurrent_wave_body
from test_thin_openshell_runner import lane  # noqa: F401 - pytest fixture

pytestmark = pytest.mark.skipif(os.name != "posix", reason="OpenShell runner uses Unix process groups")

VAR = "PI_SANDBOX_PLACEMENT"
INHERITED = ["placement", "local", "local,placement", " "]


@pytest.fixture
def wave(lane, tmp_path, monkeypatch):  # noqa: F811
    """A real two-lane wave with fake lane runners: ``remote`` in OpenShell, ``host`` on this host."""
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))
    pi = tmp_path / "pi-agent-watch"
    pi.write_text("#!/bin/sh\nexit 97\n")
    pi.chmod(0o700)
    settings = json.loads(lane.cfg.read_text())
    settings["ai-test"]["max_sandboxes"] = 2
    lane.cfg.write_text(json.dumps(settings))
    (tmp_path / "wave").mkdir()
    repo = make_repo(tmp_path / "wave")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_concurrent_wave_body())
    commit_fixture_paths(repo, "fixture", plan)
    bundle = PromptBundle("fake", "fixture", "context_file", product_action="execute")
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: bundle)
    monkeypatch.setattr(runner, "_execute_dispatch_preflight_gates", lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda spec: SimpleNamespace(ok=True, metadata={}))
    remote, host, real = [], [], thin.run_lane

    def in_openshell(spec, **kwargs):
        if thin.inherited_placement():
            return real(spec, **kwargs)
        remote.append(spec.harness_lane_assignment.lane_id)
        return launcher.LaunchResult(spec.command, 1, "fake OpenShell lane")

    def on_host(command, **kwargs):
        host.append(kwargs["cwd"])
        return launcher.LaunchResult(command, 1, "fake host lane")

    monkeypatch.setattr(thin, "inherited_placement", getattr(thin, "inherited_placement", lambda: False),
                        raising=False)
    monkeypatch.setattr(thin, "run_lane", in_openshell)
    monkeypatch.setattr(launcher, "launch", on_host)

    def run(**kwargs):
        return runner.run_loop(repo, roadmap, **{
            "phase": "RUNNER", "executor": "pi", "run_mode": "autonomous", "lane_scheduler_mode": "concurrent",
            "max_parallel_lanes": 3, **kwargs})

    def lane_events():
        return [event for event in read_events(repo) if (event.get("metadata") or {}).get("lane_scheduler")]

    return SimpleNamespace(repo=repo, roadmap=roadmap, plan=plan, run=run, remote=remote, host=host,
                           events=lane_events, worktrees=tmp_path / "worktrees")


@pytest.mark.parametrize("value", INHERITED)
def test_lane_is_refused_and_starts_nowhere(lane, monkeypatch, value):  # noqa: F811
    monkeypatch.setenv(VAR, value)
    result = lane.launch(log_path=lane.root / "lane.log")
    assert not lane.local_calls and not lane.calls()
    assert result.returncode == 1
    assert f"Unset {VAR} to run" in result.output and f"unset {thin.CONFIG_ENV} to run" in result.output
    assert (lane.root / "lane.log").read_text() == result.output
    assert (lane.repo / "owned.txt").read_text() == "before\n"


def test_empty_value_counts_as_unset(lane, monkeypatch):  # noqa: F811
    monkeypatch.setenv(VAR, "")
    result = lane.launch()
    assert result.returncode == 0, result.output
    assert not lane.local_calls
    assert (lane.repo / "owned.txt").read_text() == "after\n"


@pytest.mark.parametrize("inherited", [None, "", "other"])
def test_lane_that_its_caller_places_still_uses_the_placement_shim(lane, monkeypatch, inherited):  # noqa: F811
    monkeypatch.delenv(VAR, raising=False)
    if inherited is not None:
        monkeypatch.setenv(VAR, inherited)
    assert lane.launch(extra_env={VAR: "placement"}).output == "local"
    assert not lane.calls()
    assert lane.local_calls[0][1]["env"][VAR] == "placement"


@pytest.mark.parametrize("value", INHERITED)
def test_without_the_openshell_route_an_inherited_value_changes_nothing(lane, monkeypatch, value):  # noqa: F811
    monkeypatch.setenv(VAR, value)
    assert lane.launch(dry_run=True).output == "local"
    monkeypatch.delenv(thin.CONFIG_ENV)
    assert lane.launch().output == "local"
    assert lane.local_calls[-1][1]["env"][VAR] == value


def test_other_extra_environment_does_not_skip_the_refusal(lane, monkeypatch):  # noqa: F811
    monkeypatch.setenv(VAR, "placement")
    assert lane.launch(extra_env={"UNRELATED": "1"}).returncode == 1
    assert not lane.local_calls and not lane.calls()


@pytest.mark.parametrize("value", INHERITED)
def test_wave_is_blocked_before_any_lane_starts(wave, monkeypatch, value):
    monkeypatch.setenv(VAR, value)
    snapshot, results = wave.run()
    assert not wave.host and not wave.remote and not results
    assert snapshot.phases["RUNNER"] == "blocked"
    event = wave.events()[-1]
    assert event["status"] == "blocked"
    assert event["metadata"]["lane_scheduler"]["route"] == "openshell"
    assert event["metadata"]["lane_scheduler"]["reason"] == "placement_conflict"
    assert VAR in event["blocker"]["blocker_summary"] and thin.CONFIG_ENV in event["blocker"]["blocker_summary"]
    assert event["blocker"]["blocker_summary"].count(f"nset {thin.CONFIG_ENV}") == 1, "it names both ways itself"
    # Nothing to recover: no worktree and no lane journal.
    assert not wave.worktrees.exists() or not any(wave.worktrees.iterdir())
    assert not list(wave.repo.glob(".phase-loop/lane-attempts/*.json"))


def test_wave_with_an_empty_value_runs_in_openshell(wave, monkeypatch):
    monkeypatch.setenv(VAR, "")
    wave.run()
    assert sorted(wave.remote) == ["SL-0", "SL-1"] and not wave.host


def test_a_person_reopens_the_phase_and_nothing_starts_before_that(wave, monkeypatch, capsys):
    monkeypatch.setenv(VAR, "placement")
    wave.run()
    blocker = wave.events()[-1]["blocker"]
    assert blocker["human_required"] is True and blocker["required_human_inputs"]
    command = re.search(r"`phase-loop (reopen .*)`", blocker["blocker_summary"]).group(1)
    wave.run()
    monkeypatch.delenv(VAR)
    wave.run()
    assert not wave.host and not wave.remote
    assert main([*shlex.split(command), "--repo", str(wave.repo)]) == 0, capsys.readouterr().err
    wave.run()
    assert sorted(wave.remote) == ["SL-0", "SL-1"] and not wave.host


def test_wave_on_the_host_route_ignores_the_variable(wave, monkeypatch):
    monkeypatch.setenv(VAR, "placement")
    monkeypatch.delenv(thin.CONFIG_ENV)
    wave.run(lane_memory_budget_bytes=1)
    assert len(wave.host) == 2 and not wave.remote


def test_single_lane_launch_is_refused(wave, monkeypatch):
    monkeypatch.setenv(VAR, "placement")
    out = runner.launch_harness_lane_work_unit(
        repo=wave.repo, roadmap=wave.roadmap, plan=wave.plan, executor="pi",
        assignment=HarnessLaneAssignment("RUNNER", "SL-0", "lane_execute", owned_files=("producer-a.py",)),
        run_mode="autonomous", dry_run=False,
    )
    assert not wave.host and not wave.remote
    assert out["result"]["returncode"] == 1
