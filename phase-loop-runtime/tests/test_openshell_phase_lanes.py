"""With the OpenShell route on, the lanes of a Pi phase run in OpenShell. Fakes only."""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import lane_wave_executor, launcher, runner, thin_openshell_runner as thin
from phase_loop_runtime.cli import main
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.runtime_paths import phase_loop_dir
from phase_loop_test_utils import (
    build_fake_automation_output, commit_fixture_paths, provenanced_event, write_named_roadmap, write_phase_plan,
)
from test_openshell_inherited_placement import wave  # noqa: F401 - pytest fixture
from test_thin_openshell_runner import lane  # noqa: F401 - pytest fixture

pytestmark = pytest.mark.skipif(os.name != "posix", reason="OpenShell runner uses Unix process groups")


def _plan(*lanes, index=True):
    """``lanes``: (id, owned file or None, depends on or None)."""
    text = "# X\n\n"
    if index:
        text += "## Lane Index & Dependencies\n\n"
        for name, _owned, needs in lanes:
            blocks = next((other for other, _file, on in lanes if on == name), "(none)")
            text += f"- {name} - {name}; Depends on: {needs or '(none)'}; Blocks: {blocks}; Parallel-safe: yes\n"
    text += "\n## Lanes\n\n"
    for name, owned, needs in lanes:
        text += (f"### {name} - {name}\n- **Owned files**: {f'`{owned}`' if owned else 'none'}\n"
                 f"- **Interfaces provided**: `{name}.out`\n- **Interfaces consumed**: {f'`{needs}.out`' if needs else 'none'}\n\n")
    return text


PAIR = [("SL-0", "a.py", None), ("SL-1", "b.py", None)]
PLANS = {
    "one lane": _plan(("SL-0", "a.py", None)),
    "a chain": _plan(("SL-0", "a.py", None), ("SL-1", "b.py", "SL-0")),
    "two lanes": _plan(*PAIR),
    "a reducer": _plan(("SL-0", "a.py", None), ("SL-1", None, "SL-0")),
}


@pytest.fixture
def route(wave, lane, monkeypatch):  # noqa: F811
    """Lanes that succeed: ``remote`` in OpenShell, ``host`` for every launch on this host."""
    remote, running = [], []

    def in_openshell(spec, **_kwargs):
        assignment = spec.harness_lane_assignment
        running.append(assignment.lane_id)
        remote.append((assignment.lane_id, len(running), sorted(p.name for p in Path(spec.wrapped_cwd).glob("[ab].py"))))
        for path in assignment.owned_files:
            (Path(spec.wrapped_cwd) / path).write_text("done\n", encoding="utf-8")
        running.remove(assignment.lane_id)
        return launcher.LaunchResult(spec.command, 0, build_fake_automation_output(
            status="complete", verification_status="passed", artifact=str(wave.plan), artifact_state="tracked"))

    monkeypatch.setattr(thin, "run_lane", in_openshell)
    monkeypatch.setattr(runner, "_run_execute_verification", lambda **_kwargs: {"ok": True})

    def capacity(count):
        settings = json.loads(lane.cfg.read_text())
        settings["ai-test"]["max_sandboxes"] = count
        lane.cfg.write_text(json.dumps(settings))

    def plan(text):
        write_phase_plan(wave.repo, "RUNNER", wave.roadmap, body=text)
        commit_fixture_paths(wave.repo, "another plan", wave.plan)

    def reopen():
        text = [event["blocker"]["blocker_summary"] for event in read_events(wave.repo) if event.get("blocker")][-1]
        command = shlex.split(re.search(r"`phase-loop (reopen [^`]*)`", text).group(1))
        assert main([*command, "--repo", str(wave.repo), "--allow-dirty"]) == 0

    capacity(1)
    return SimpleNamespace(repo=wave.repo, roadmap=wave.roadmap, run=wave.run, remote=remote, host=wave.host,
                           capacity=capacity, plan=plan, reopen=reopen, events=wave.events)


def _stopped(route, text):
    """A person is asked, and no later run puts Pi on this host."""
    blocker = [event["blocker"] for event in read_events(route.repo) if event.get("blocker")][-1]
    assert text in blocker["blocker_summary"], blocker["blocker_summary"]
    assert blocker["human_required"] is True and blocker["required_human_inputs"]
    assert f"unset {thin.CONFIG_ENV} to run the phase on this host" in blocker["blocker_summary"]
    before = list(route.remote)
    for _again in range(2):
        assert route.run()[0].phases["RUNNER"] == "blocked"
    assert route.host == [] and route.remote == before


@pytest.mark.parametrize("capacity", [1, 3])
@pytest.mark.parametrize("name", PLANS)
def test_every_lane_runs_in_openshell(route, name, capacity):
    route.capacity(capacity)
    route.plan(PLANS[name])
    snapshot, _results = route.run()
    assert route.host == []
    assert sorted(item[0] for item in route.remote) == re.findall(r"### (SL-\d)", PLANS[name])
    assert snapshot.phases["RUNNER"] in {"awaiting_phase_closeout", "complete"}
    if capacity == 1:
        assert [item[1] for item in route.remote] == [1] * len(route.remote), "one after another"
        assert route.remote[-1][2] == (["a.py"] if len(route.remote) == 2 else []), "on the work of the lane before"


def test_no_gateway_stops_the_phase(route, monkeypatch):
    settings = os.environ[thin.CONFIG_ENV]
    monkeypatch.setenv(thin.CONFIG_ENV, "/nonexistent.json")
    route.run()
    _stopped(route, "no usable gateway is configured")
    monkeypatch.setenv(thin.CONFIG_ENV, settings)
    route.reopen()
    route.run()
    assert len(route.remote) == 3 and not route.host


def test_lanes_without_worktrees_stop_the_phase(route, monkeypatch):
    make = lane_wave_executor.create_phase_worktree

    def fail(*_args, **_kwargs):
        raise OSError("no space")

    monkeypatch.setattr(lane_wave_executor, "create_phase_worktree", fail)
    route.run()
    _stopped(route, "worktrees for the Pi lanes could not be made")
    monkeypatch.setattr(lane_wave_executor, "create_phase_worktree", make)
    route.reopen()
    route.run()
    assert len(route.remote) == 3 and not route.host


@pytest.mark.parametrize("reason, text", [
    ("ownership_ambiguous", "which lane owns which file"), ("executor_pin_conflict", "another executor than Pi")])
def test_lanes_that_cannot_start_stop_the_phase(route, monkeypatch, reason, text):
    monkeypatch.setattr(lane_wave_executor, "execute_lane_waves",
                        lambda **_kwargs: lane_wave_executor.LaneExecutionResult("serial", reason, {}))
    route.run()
    _stopped(route, text)


def _red_check(monkeypatch):
    monkeypatch.setattr(runner, "_run_execute_verification", lambda **_kwargs: {
        "ok": False, "status": "failed", "enforcement": "hard", "blocker_summary": "the check is red"})
    monkeypatch.setattr(runner, "_runner_verification_fails_closed", lambda result: bool(result) and not result["ok"])


def test_a_repair_of_lanes_does_not_start_on_the_host(route, monkeypatch):
    _red_check(monkeypatch)
    assert route.run()[0].phases["RUNNER"] == "blocked"
    ran = list(route.remote)
    route.run()
    _stopped(route, "a repair of the whole phase would start Pi on this host")
    assert route.remote == ran
    assert "It was blocked by: the check is red" in [
        event["blocker"]["blocker_summary"] for event in read_events(route.repo) if event.get("blocker")][-1]
    monkeypatch.setattr(runner, "_run_execute_verification", lambda **_kwargs: {"ok": True})
    left = [route.repo / name for name in subprocess.run(
        ["git", "ls-files", "--others", "--modified", "--exclude-standard", "*.py"],
        cwd=route.repo, capture_output=True, text=True, check=True).stdout.split()]
    assert left
    commit_fixture_paths(route.repo, "corrected by hand", *left)
    route.reopen()
    snapshot, _results = route.run()
    assert snapshot.phases["RUNNER"] in {"awaiting_phase_closeout", "complete"}, read_events(route.repo)[-1]["blocker"]
    assert not route.host and len(route.remote) == 2 * len(ran)


def test_phases_side_by_side_run_their_lanes_in_openshell(route, monkeypatch):
    """The concurrent phase scheduler would launch each phase as a whole on this host."""
    roadmap = write_named_roadmap(route.repo, (("RUNNER", "One"), ("OTHER", "Two")), version="v7")
    plans = [write_phase_plan(route.repo, phase, roadmap, body=PLANS["one lane"].replace("a.py", f"{phase.lower()}.py"))
             for phase in ("RUNNER", "OTHER")]
    commit_fixture_paths(route.repo, "two phases", roadmap, *plans)
    options = dict(executor="pi", run_mode="autonomous", phase_scheduler_mode="concurrent", closeout_mode="commit",
                   lane_scheduler_mode="concurrent", max_parallel_lanes=3)
    runner.run_loop(route.repo, roadmap, max_phases=2, max_phases_explicit=True, **options)
    assert len(route.remote) >= 1 and not route.host


# --- what stays on the host ---------------------------------------------------------------------


@pytest.mark.parametrize("case", ["no lanes", "one lane at a time asked for", "scheduler off", "route off"])
def test_the_documented_host_cases_stay(route, monkeypatch, case):
    options = {}
    if case == "no lanes":
        route.plan("# X\n\nNo lanes here.\n")
    elif case == "one lane at a time asked for":
        options["max_parallel_lanes"] = 1
    elif case == "scheduler off":
        options["lane_scheduler_mode"] = "off"
    else:
        monkeypatch.delenv(thin.CONFIG_ENV)
        route.plan(PLANS["one lane"])
    run = {"phase": "RUNNER", "executor": "pi", "run_mode": "autonomous", "lane_scheduler_mode": "concurrent",
           "max_parallel_lanes": 3, **options}
    runner.run_loop(route.repo, route.roadmap, **run)
    assert len(route.host) == 1 and not route.remote


@pytest.mark.parametrize("way", ["route off", "scheduler off", "one lane at a time"])
def test_a_person_who_chooses_the_host_gets_the_repair_there(route, monkeypatch, way):
    _red_check(monkeypatch)
    assert route.run()[0].phases["RUNNER"] == "blocked"
    ran, options = list(route.remote), {"lane_scheduler_mode": "concurrent", "max_parallel_lanes": 3}
    if way == "route off":
        monkeypatch.delenv(thin.CONFIG_ENV)
    elif way == "scheduler off":
        options["lane_scheduler_mode"] = "off"
    else:
        options["max_parallel_lanes"] = 1
    runner.run_loop(route.repo, route.roadmap, phase="RUNNER", executor="pi", run_mode="autonomous", **options)
    assert len(route.host) == 1 and route.remote == ran


def test_a_phase_without_lanes_is_repaired_where_it_ran(route, monkeypatch):
    def blocked(command, **kwargs):
        route.host.append(kwargs["cwd"])
        return launcher.LaunchResult(command, 0, build_fake_automation_output(
            status="blocked", verification_status="blocked", blocker_class="contract_bug", blocker_summary="not done",
            artifact="plans/phase-plan-v1-RUNNER.md", artifact_state="tracked"))

    monkeypatch.setattr(launcher, "launch", blocked)
    route.plan("# X\n\nNo lanes here.\n")
    route.run()
    assert route.run()[0].human_required is False
    requests = [event["metadata"]["launch_request"]["action"] for event in read_events(route.repo)
                if (event.get("metadata") or {}).get("launch_request")]
    assert requests == ["execute", "repair"] and len(route.host) == 2 and not route.remote


@pytest.mark.parametrize("last", ["no lanes", "reopened", "coarse", "lanes on this host"])
def test_a_repair_of_a_phase_that_ran_on_the_host_stays_there(route, last):
    """Its newest execution was one launch on this host, or a person has reopened it since."""
    def record(status, blocker=None, **metadata):
        event = provenanced_event(route.repo, route.roadmap, "RUNNER", status, action="run")
        append_event(route.repo, dataclasses.replace(event, blocker=blocker, metadata=metadata))

    openshell = {"reason": "openshell"}
    record("blocked", lane_scheduler={"reason": "untrusted_lane_closeout", "capacity": openshell})
    assert runner._ran_in_openshell(route.repo, route.roadmap, "RUNNER") is True
    if last == "no lanes":
        record("executing", lane_scheduler={"reason": "no_verified_lanes", "capacity": openshell})
    elif last == "lanes on this host":
        record("blocked", lane_scheduler={"reason": "untrusted_lane_closeout", "capacity": {"reason": "memory"}})
    elif last == "reopened":
        event = provenanced_event(route.repo, route.roadmap, "RUNNER", "planned", action="phase_reopen")
        append_event(route.repo, event)
    else:
        record("blocked", launch_request={"action": "execute"}, launch={})
    assert runner._ran_in_openshell(route.repo, route.roadmap, "RUNNER") is False


def test_a_reducer_that_changes_a_file_is_refused(lane):  # noqa: F811
    """It owns none, and OpenShell returns only owned files."""
    assignment = dataclasses.replace(lane.spec.harness_lane_assignment, work_unit_kind="phase_reducer", owned_files=())
    result = lane.launch(dataclasses.replace(lane.spec, harness_lane_assignment=assignment))
    assert result.returncode == 1 and not lane.local_calls
    assert (lane.repo / "owned.txt").read_text() == "before\n"


def test_nothing_is_left_of_a_stop(route, monkeypatch):
    monkeypatch.setenv(thin.CONFIG_ENV, "/nonexistent.json")
    route.run()
    assert not list((phase_loop_dir(route.repo) / "lane-attempts").glob("*.json"))
