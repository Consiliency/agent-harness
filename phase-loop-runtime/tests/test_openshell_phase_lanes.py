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

from phase_loop_runtime import (
    lane_launch, lane_wave_executor, launcher, runner, sandbox_policy, thin_openshell_runner as thin,
)
from phase_loop_runtime.cli import main
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.models import PromptBundle
from phase_loop_runtime.runtime_paths import phase_loop_dir
from phase_loop_test_utils import (
    build_fake_automation_output, commit_fixture_paths, provenanced_event, write_named_roadmap, write_phase_plan,
)
from test_openshell_inherited_placement import wave  # noqa: F401 - pytest fixture
from test_repair_write_limits import BUNDLE, PROTECTED, _forget, _write_bundle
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

    def git(*args):
        return subprocess.run(["git", *args], cwd=wave.repo, capture_output=True, text=True, check=True).stdout.strip()

    def reopen():
        """As a stop says: commit, then run the printed command as it stands."""
        text = blocker()["blocker_summary"]
        assert text.index("Commit everything that is not committed yet") < text.index("`phase-loop reopen")
        left = [wave.repo / name for name in git("ls-files", "--others", "--modified", "--exclude-standard").splitlines()]
        if left:
            commit_fixture_paths(wave.repo, "by hand", *left)
        command = shlex.split(re.search(r"`phase-loop (reopen [^`]*)`", text).group(1))
        assert main([*command, "--repo", str(wave.repo)]) == 0

    def blocker():
        return [event["blocker"] for event in read_events(wave.repo) if event.get("blocker")][-1]

    capacity(1)
    return SimpleNamespace(repo=wave.repo, roadmap=wave.roadmap, run=wave.run, remote=remote, host=wave.host,
                           capacity=capacity, plan=plan, reopen=reopen, events=wave.events, git=git, blocker=blocker)


def _stopped(route, text, unset=True, host=0):
    """A person is asked, and no later run puts Pi on this host."""
    blocker = route.blocker()
    assert text in blocker["blocker_summary"], blocker["blocker_summary"]
    assert blocker["human_required"] is True and blocker["required_human_inputs"]
    other_way = f"If you unset {thin.CONFIG_ENV} first, the phase runs on this host instead."
    assert (other_way in blocker["blocker_summary"]) is unset
    assert not unset or blocker["blocker_summary"].index("`phase-loop reopen") < blocker["blocker_summary"].index(other_way)
    before = list(route.remote)
    for _again in range(2):
        assert route.run()[0].phases["RUNNER"] == "blocked"
    assert len(route.host) == host and route.remote == before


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


@pytest.mark.parametrize("plan", ["no lanes", "one file in two lanes"])
def test_a_plan_without_usable_lanes_stops_the_phase(route, plan):
    route.plan("# X\n\nNo lanes here.\n" if plan == "no lanes" else _plan(("SL-0", "a.py", None), ("SL-1", "a.py", None)))
    route.run()
    _stopped(route, "no lanes that can be used, or a mistake in them")
    route.plan(PLANS["two lanes"])
    route.reopen()
    route.run()
    assert len(route.remote) == 2 and not route.host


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


def _green_check(monkeypatch):
    monkeypatch.setattr(runner, "_run_execute_verification", lambda **_kwargs: {"ok": True})


def test_a_repair_of_lanes_does_not_start_on_the_host(route, monkeypatch):
    _red_check(monkeypatch)
    assert route.run()[0].phases["RUNNER"] == "blocked"
    ran = list(route.remote)
    route.run()
    _stopped(route, "a repair of the whole phase would start Pi on this host")
    assert route.remote == ran
    assert "phase-loop run" not in route.blocker()["blocker_summary"], "the phase has its plan"
    assert "It was blocked by: the check is red" in [
        event["blocker"]["blocker_summary"] for event in read_events(route.repo) if event.get("blocker")][-1]
    _green_check(monkeypatch)
    assert route.git("status", "--porcelain")
    route.reopen()
    snapshot, _results = route.run()
    assert snapshot.phases["RUNNER"] in {"awaiting_phase_closeout", "complete"}, route.blocker()
    assert not route.host and len(route.remote) == 2 * len(ran)


def _early_block(route, monkeypatch):
    """A run that ends before any launch, for a cause that then goes away."""
    with monkeypatch.context() as patch:
        patch.setattr(runner, "run_auth_preflight", lambda _spec: SimpleNamespace(
            ok=False, metadata={}, blocker_class="unretryable_external_outage", blocker_summary="no answer"))
        assert route.run()[0].phases["RUNNER"] == "blocked"
    assert route.blocker()["blocker_summary"] == "no answer"


@pytest.mark.parametrize("before", ["nothing", "lanes in OpenShell", "a launch on this host"])
def test_lanes_that_never_ran_start_instead_of_a_repair(route, monkeypatch, before):
    """Also after a reopen: what it asks for is a new execution."""
    if before != "nothing":
        _red_check(monkeypatch)
        route.run(**({} if before == "lanes in OpenShell" else {"lane_scheduler_mode": "off"}))
        with monkeypatch.context() as patch:
            patch.setenv("PI_SANDBOX_PLACEMENT", "local")
            route.run()
        if before == "lanes in OpenShell":
            route.reopen()
        else:
            assert main(["reopen", "--roadmap", "specs/phase-plans-v1.md", "--phase", "RUNNER", "--reason", "x",
                         "--repo", str(route.repo)]) == 0
        _green_check(monkeypatch)
    ran, host = len(route.remote), len(route.host)
    for _twice in range(2):
        _early_block(route, monkeypatch)
    assert (len(route.remote), len(route.host)) == (ran, host)
    snapshot, _results = route.run()
    assert (len(route.remote), len(route.host)) == (ran + 3, host)
    assert snapshot.phases["RUNNER"] in {"awaiting_phase_closeout", "complete"}


def test_a_stop_does_not_name_an_earlier_cause_that_is_gone(route, monkeypatch):
    route.plan("# X\n\nNo lanes here.\n")
    _early_block(route, monkeypatch)
    route.run()
    text = route.blocker()["blocker_summary"]
    assert "no lanes that can be used" in text and "no answer" not in text


@pytest.mark.parametrize("case", ["route off", "another executor"])
def test_a_phase_that_never_ran_is_repaired_as_before_without_this_route(route, monkeypatch, case):
    options = {"executor": "codex"} if case == "another executor" else {}
    if case == "route off":
        monkeypatch.delenv(thin.CONFIG_ENV)
    with monkeypatch.context() as patch:
        patch.setattr(runner, "run_auth_preflight", lambda _spec: SimpleNamespace(
            ok=False, metadata={}, blocker_class="unretryable_external_outage", blocker_summary="no answer"))
        route.run(**options)
    assert route.blocker()["blocker_summary"] == "no answer"
    route.run(**options)
    requests = [event["metadata"]["launch_request"] for event in read_events(route.repo)
                if (event.get("metadata") or {}).get("launch_request")]
    assert requests[-1]["action"] == "repair" and not route.remote


def test_a_repair_that_is_asked_for_does_not_start_lanes_or_pi(route, monkeypatch):
    _early_block(route, monkeypatch)
    route.run(product_action_override="repair")
    _stopped(route, "there is nothing to repair")
    route.reopen()
    route.run()
    assert len(route.remote) == 3 and not route.host


def test_pi_does_not_repair_here_what_another_executor_did_here(route):
    blocker = {"human_required": False, "blocker_class": "repeated_verification_failure", "blocker_summary": "red",
               "required_human_inputs": ()}
    event = provenanced_event(route.repo, route.roadmap, "RUNNER", "blocked", action="run")
    append_event(route.repo, dataclasses.replace(event, blocker=blocker, metadata={
        "launch": {}, "launch_request": {"action": "execute", "executor": "codex"},
        "terminal_summary": {"terminal_status": "blocked", "phase": "RUNNER", "terminal_blocker": blocker}}))
    route.run()
    _stopped(route, "Another executor ran this phase on this host")
    route.reopen()
    route.run()
    assert len(route.remote) == 3 and not route.host


@pytest.fixture
def placement(tmp_path, monkeypatch):
    root = tmp_path / "placement"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(sandbox_policy, "placement_config_root", lambda: root)
    good = {"agent-harness.json": {"schema": sandbox_policy.PLACEMENT_CLIENT_CONFIG_SCHEMA, "client": "agent-harness"},
            "host.json": {"schema": sandbox_policy.PLACEMENT_HOST_CONFIG_SCHEMA}}

    def write(kind="good", name="agent-harness.json"):
        file = root / name
        file.unlink(missing_ok=True)
        if kind == "link":
            file.symlink_to(root / "elsewhere.json")
            return
        text = {"typo": "{ typo", "too large": " " * 2**21}.get(kind)
        file.write_text(text or json.dumps({**good[name], **({"unknown": 1} if kind == "unknown name" else {})}))
        file.chmod(0o664 if kind == "group-writable" else 0o600)

    return write


@pytest.mark.parametrize("name", ["agent-harness.json", "host.json"])
@pytest.mark.parametrize("kind, cause", [
    ("typo", "{} is not a valid JSON object"), ("group-writable", "other users may change {}"),
    ("link", "{} is not a regular file"), ("too large", "{} cannot be read, is too large"), ("unknown name", "{}")])
def test_placement_settings_that_cannot_be_read_stop_the_phase(route, placement, name, kind, cause):
    placement(kind, name)
    route.run()
    text = cause.format(f"~/.config/agent-harness/placement/{name}")
    _stopped(route, text, unset=False)
    if kind == "unknown name":
        assert "has a name or value that this version does not know" in route.blocker()["blocker_summary"]
        assert ("or a file that it names" in route.blocker()["blocker_summary"]) is (name == "agent-harness.json")
    placement("good", name)
    route.reopen()
    route.run()
    assert len(route.remote) == 3 and not route.host


@pytest.mark.parametrize("folder", ["a file in its place", "a link to itself"])
def test_a_placement_folder_that_cannot_be_used_stops_the_phase(route, tmp_path, monkeypatch, folder):
    root = tmp_path / "placement"
    root.write_text("") if folder == "a file in its place" else root.symlink_to(root)
    monkeypatch.setattr(sandbox_policy, "placement_config_root", lambda: root)
    route.run()
    _stopped(route, "host.json cannot be read, because its folder cannot be used", unset=False)
    root.unlink()
    route.reopen()
    route.run()
    assert len(route.remote) == 3 and not route.host


@pytest.mark.parametrize("where", ["lanes in OpenShell", "a launch on this host"])
def test_no_repair_with_placement_settings_that_cannot_be_read(route, placement, monkeypatch, where):
    _red_check(monkeypatch)
    route.run(**({} if where == "lanes in OpenShell" else {"lane_scheduler_mode": "off"}))
    host = len(route.host)
    placement("typo")
    route.run()
    _stopped(route, "agent-harness.json is not a valid JSON object", unset=False, host=host)


def test_other_executors_keep_their_own_answer_to_bad_placement_settings(route, placement):
    placement("typo")
    route.run(executor="codex")
    events = [event for event in route.events() if event.get("blocker")]
    assert events[-1]["blocker"]["blocker_summary"] == "placement_config_invalid"
    assert events[-1]["blocker"]["human_required"] is False


def _two_phases(route, extra=""):
    roadmap = write_named_roadmap(route.repo, (("RUNNER", "One"), ("OTHER", "Two")), version="v7")
    plans = [write_phase_plan(route.repo, phase, roadmap,
                              body=PLANS["one lane"].replace("a.py", f"{phase.lower()}.py") + extra)
             for phase in ("RUNNER", "OTHER")]
    commit_fixture_paths(route.repo, "two phases", roadmap, *plans)

    def run(**options):
        return runner.run_loop(route.repo, roadmap, **{
            "max_phases": 2, "max_phases_explicit": True, "executor": "pi", "run_mode": "autonomous",
            "phase_scheduler_mode": "concurrent", "closeout_mode": "commit", "lane_scheduler_mode": "concurrent",
            "max_parallel_lanes": 3, **options})

    return run


@pytest.mark.parametrize("executor", ["pi", None, "codex"])
def test_phases_side_by_side_run_their_lanes_in_openshell(route, executor):
    """The concurrent phase scheduler would launch each phase as a whole on this host."""
    run = _two_phases(route, "" if executor == "pi" else "\n## Execution Policy\n- execute: executor=`pi`\n")
    run(executor=executor)
    assert len(route.remote) >= 1 and not route.host


def test_phases_side_by_side_stop_without_readable_placement_settings(route, placement):
    placement("typo")
    _two_phases(route)()
    assert not route.remote and not route.host
    assert "is not a valid JSON object" in route.blocker()["blocker_summary"]


# --- a phase without a current plan ---------------------------------------------------------------


@pytest.fixture
def command(route, bare, monkeypatch):
    """The real command line. A launch on this host is planning: it writes a plan with two lanes."""
    monkeypatch.setattr(runner, "build_prompt", lambda action, **_options: PromptBundle(
        "fake", "fixture", "context_file", product_action=action))
    started = []

    def plans(command, **kwargs):
        if kwargs["dry_run"]:
            return launcher.LaunchResult(command, 0, "a preview")
        route.host.append(kwargs["cwd"])
        (route.repo / "plans").mkdir(exist_ok=True)
        write_phase_plan(route.repo, "RUNNER", route.roadmap, body=PLANS["a chain"])
        return launcher.LaunchResult(command, 0, json.dumps({
            "terminal_status": "planned", "verification_status": "not_run", "produced_if_gates": [], "next_action": None,
            "dirty_paths": ["plans/phase-plan-v1-RUNNER.md"], "blocker_class": None, "blocker_summary": None,
            "human_required": False, "required_human_inputs": []}))

    def run(line, *options):
        code = main([*shlex.split(line), "--repo", str(route.repo), *options])
        started[:] = [request["action"] for event in read_events(route.repo) if "launch" in (event.get("metadata") or {})
                      and (request := event["metadata"].get("launch_request"))]
        return code

    monkeypatch.setattr(launcher, "launch", plans)
    execute = "execute RUNNER --executor pi --roadmap specs/phase-plans-v1.md --output", str(route.repo.parent / "out.json")
    return SimpleNamespace(run=run, execute=lambda *options: run(" ".join(execute), *options), started=started)


def _edit_roadmap(route):
    route.roadmap.write_text(route.roadmap.read_text(encoding="utf-8") + "\nA later remark.\n", encoding="utf-8")
    commit_fixture_paths(route.repo, "a remark", route.roadmap)


@pytest.mark.parametrize("case", ["current", "no plan", "roadmap edited", "roadmap edited after a red check"])
def test_an_execution_without_a_current_plan_does_not_start_pi_here(route, command, monkeypatch, case):
    if case == "roadmap edited after a red check":
        _red_check(monkeypatch)
        command.execute()
        commit_fixture_paths(route.repo, "by hand", *(route.repo / name for name in route.git(
            "ls-files", "--others", "--modified", "--exclude-standard").splitlines()))
        _green_check(monkeypatch)
    if case == "no plan":
        route.git("rm", "-q", "plans/phase-plan-v1-RUNNER.md")
        route.git("commit", "-qm", "no plan")
    elif case != "current":
        _edit_roadmap(route)
    lanes = len(route.remote)
    code = command.execute()
    if case == "current":
        assert len(route.remote) == 3 and not route.host
        return
    text = route.blocker()["blocker_summary"]
    assert code != 0 and route.blocker()["human_required"] is True
    assert (len(route.remote), route.host, command.started) == (lanes, [], [])
    assert text.startswith("The phase has no plan for the present roadmap")
    assert "It was blocked by" not in text, "the new roadmap ended an earlier blocker"
    assert command.execute() != 0 and not route.host, "it stays stopped"
    printed = re.findall(r"`phase-loop ([^`]*)`", text)
    assert [line.split()[0] for line in printed] == ["reopen", "run"]
    assert command.run(printed[0]) == 0
    command.run(printed[1], "--executor", "pi")
    assert command.started == ["plan"] and len(route.host) == 1, "planning by Pi stays on this host"
    if route.git("status", "--porcelain"):
        commit_fixture_paths(route.repo, "the plan", route.repo / "plans" / "phase-plan-v1-RUNNER.md")
    command.execute()
    assert [item[0] for item in route.remote[lanes:]] == ["SL-0", "SL-1"] and len(route.host) == 1


def test_unusable_placement_settings_are_named_first_without_a_plan(route, command, placement):
    placement("typo")
    _edit_roadmap(route)
    command.execute()
    text = route.blocker()["blocker_summary"]
    assert "agent-harness.json is not a valid JSON object" in text and "on this host" not in text and not route.host


def test_without_a_plan_other_runs_stay_as_they_are(route, command, monkeypatch):
    _edit_roadmap(route)
    command.execute("--dry-run")
    assert not route.host and "no plan for the present roadmap" not in str(read_events(route.repo))
    monkeypatch.delenv(thin.CONFIG_ENV)
    command.execute()
    assert command.started[-1] == "execute" and len(route.host) == 1


def test_a_blocked_phase_that_lost_its_plan_names_the_run_that_plans_it(route, command, monkeypatch):
    _early_block(route, monkeypatch)
    route.git("rm", "-q", "plans/phase-plan-v1-RUNNER.md")
    route.git("commit", "-qm", "no plan")
    command.execute()
    printed = re.findall(r"`phase-loop (re[^`]*|run[^`]*)`", route.blocker()["blocker_summary"])
    assert [line.split()[0] for line in printed] == ["reopen", "run"], route.blocker()
    assert command.run(printed[0]) == 0
    command.run(printed[1], "--executor", "pi")
    assert command.started[-1] == "plan" and len(route.host) == 1


# --- lanes that have nothing left to change -----------------------------------------------------


@pytest.fixture
def bare(route):
    path = route.repo.parent / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(path)], check=True)
    if "origin" in route.git("remote").split():
        route.git("remote", "remove", "origin")
    route.git("config", "user.email", "dev@agent-harness-tests.dev")
    route.git("config", "user.name", "Dev")
    route.git("remote", "add", "origin", str(path))
    branch = route.git("rev-parse", "--abbrev-ref", "HEAD")
    route.git("push", "-q", "-u", "origin", branch)
    return lambda: subprocess.run(["git", "rev-parse", branch], cwd=path, capture_output=True, text=True,
                                  check=True).stdout.strip()


def _closeout(route):
    return [event["metadata"]["closeout"] for event in read_events(route.repo)
            if "closeout" in (event.get("metadata") or {})][-1]


def _lanes_write(monkeypatch, names, status=0):
    """From now on only the lanes that own ``names`` write something new; ``status`` is their exit status."""
    real = thin.run_lane

    def run_lane(spec, **kwargs):
        result = real(spec, **kwargs)
        for name in set(spec.harness_lane_assignment.owned_files) & set(names):
            (Path(spec.wrapped_cwd) / name).write_text("more\n" if status == 0 else "done\n", encoding="utf-8")
            result = dataclasses.replace(result, returncode=status)
        return result

    monkeypatch.setattr(thin, "run_lane", run_lane)


@pytest.mark.parametrize("mode", ["commit", "push", "manual"])
@pytest.mark.parametrize("again", ["nothing", "one lane", "a failure"])
def test_a_phase_closes_after_a_person_corrected_a_red_check(route, bare, monkeypatch, mode, again):
    route.plan(PLANS["two lanes"])
    _red_check(monkeypatch)
    route.run(closeout_mode=mode)
    route.run(closeout_mode=mode)
    _green_check(monkeypatch)
    route.reopen()
    head = route.git("rev-parse", "HEAD")
    assert route.git("status", "--porcelain") == "" and bare() != head
    if again != "nothing":
        _lanes_write(monkeypatch, ["b.py"], status=0 if again == "one lane" else 1)
    snapshot, _results = route.run(closeout_mode=mode)
    if again == "a failure":
        assert snapshot.phases["RUNNER"] == "blocked" and "failed or was interrupted" in route.blocker()["blocker_summary"]
        assert bare() != head and not route.host
        return
    if mode == "manual":  # a later run closes it
        assert snapshot.phases["RUNNER"] == "awaiting_phase_closeout"
        ran = list(route.remote)
        snapshot, _results = route.run(closeout_mode="commit")
        assert route.remote == ran
    assert snapshot.phases["RUNNER"] == "complete", route.blocker()
    if again == "nothing":
        assert route.git("rev-parse", "HEAD") == head, "no commit of its own"
        assert _closeout(route)["closeout_action"] == ("push" if mode == "push" else "noop_lanes_unchanged")
        assert _closeout(route)["verification_status"] == "passed" and _closeout(route)["closeout_commit"] == head
    else:
        assert route.git("rev-parse", "HEAD") != head and route.git("show", "HEAD:b.py") == "more"
    assert (bare() == route.git("rev-parse", "HEAD")) is (mode == "push")
    assert not route.host and route.git("status", "--porcelain") == ""


@pytest.mark.parametrize("change", [
    "none", "check failed", "no check", "a lane failed", "a lane changed a file", "no lanes", "blocked", "another reason",
    "lanes on this host", "another commit", "a launch since", "another phase", "another roadmap", "an event between"])
def test_what_counts_as_lanes_that_changed_nothing(route, change):
    lanes = {"reason": "accepted", "capacity": {"reason": "openshell"}, "head": route.git("rev-parse", "HEAD"),
             "lanes": {"SL-0": {"status": "complete", "paths": []}, "SL-1": {"status": "complete", "paths": []}}}
    metadata, status = {"lane_scheduler": lanes, "runner_verification": {"ok": True}}, "awaiting_phase_closeout"
    if change == "check failed":
        metadata["runner_verification"] = {"ok": False}
    elif change == "no check":
        metadata["runner_verification"] = None
    elif change == "a lane failed":
        lanes["lanes"]["SL-1"]["status"] = "blocked"
    elif change == "a lane changed a file":
        lanes["lanes"]["SL-1"]["paths"] = ["b.py"]
    elif change == "no lanes":
        lanes["lanes"] = {}
    elif change == "blocked":
        status = "blocked"
    elif change == "another reason":
        lanes["reason"] = "integrated_snapshot_unavailable"
    elif change == "lanes on this host":
        lanes["capacity"] = {"reason": "memory"}
    elif change == "another commit":
        lanes["head"] = "0" * 40
    event = provenanced_event(route.repo, route.roadmap, "OTHER" if change == "another phase" else "RUNNER", status)
    if change == "another roadmap":
        event = dataclasses.replace(event, roadmap=str(route.repo / "specs" / "phase-plans-v9.md"))
    append_event(route.repo, dataclasses.replace(event, metadata=metadata))
    if change in {"a launch since", "an event between"}:
        append_event(route.repo, provenanced_event(
            route.repo, route.roadmap, "RUNNER", "awaiting_phase_closeout" if change == "an event between" else "executed"))
    answer = runner._openshell_lanes_changed_nothing(route.repo, route.roadmap, "RUNNER")
    assert answer is (change in {"none", "an event between"})


@pytest.mark.parametrize("events, answer", [
    (["lanes", "reopen", "lanes"], True),
    (["lanes", "manual_recovery", "lanes"], True),
    (["lanes", "reopen", "halted", "lanes"], True),
    (["lanes", "complete", "reopen", "lanes"], True),
    (["lanes"], False),
    (["lanes", "blocked", "lanes"], False),
    (["reopen", "lanes"], False),
    (["never started", "reopen", "lanes"], False),
    (["lanes", "reopen", "lanes", "complete", "lanes"], False),
])
def test_whose_work_may_be_in_a_commit(route, events, answer):
    for number, name in enumerate(events):
        event = provenanced_event(route.repo, route.roadmap, "RUNNER", "complete" if name == "complete" else "blocked", action={
            "reopen": "phase_reopen", "manual_recovery": "manual_recovery"}.get(name, "run"))
        records = [event]
        if name in {"lanes", "never started", "halted"}:
            state = "prepared" if name == "never started" else "complete"
            records = [dataclasses.replace(event, metadata=metadata) for metadata in (
                _lane_start(OPENSHELL, str(number)), _wave_end(OPENSHELL, "accepted", state, attempt=str(number)))]
        for record in records:
            append_event(route.repo, record)
    assert runner._reopened_after_its_lanes_ran(route.repo, route.roadmap, "RUNNER") is answer


def _lanes_do_nothing(monkeypatch):
    real = thin.run_lane

    def idle(spec, **kwargs):
        result = real(spec, **kwargs)
        for path in spec.harness_lane_assignment.owned_files:
            (Path(spec.wrapped_cwd) / path).unlink()
        return result

    monkeypatch.setattr(thin, "run_lane", idle)


def _pause_after_the_first_lane(route, patch, cause):
    if cause == "halt":
        patch.setattr(lane_wave_executor, "stop_requested", lambda _repo: bool(route.remote))
        return
    if cause == "halt right before the start":
        asked = []
        patch.setattr(lane_wave_executor, "stop_requested",
                      lambda _repo: bool(route.remote) and (asked.append(1) or len(asked) > 1))
        return
    make = lane_wave_executor.create_phase_worktree

    def fail(*args, **kwargs):
        if route.remote:
            raise OSError("no space")
        return make(*args, **kwargs)

    patch.setattr(lane_wave_executor, "create_phase_worktree", fail)


REOPEN = "reopen", "--roadmap", "specs/phase-plans-v1.md", "--phase", "RUNNER", "--reason", "x"


def _reopen_as_printed(route):
    text = route.blocker()["blocker_summary"]
    assert main([*shlex.split(re.search(r"`phase-loop (reopen [^`]*)`", text).group(1)), "--repo", str(route.repo)]) == 0


@pytest.mark.parametrize("second", ["nothing again", "work"])
@pytest.mark.parametrize("mode", ["commit", "push"])
@pytest.mark.parametrize("name", ["one lane", "two lanes", "a chain"])
def test_lanes_that_did_nothing_do_not_finish_a_phase(route, bare, monkeypatch, mode, name, second):
    """Nobody said that the work is done already, so this stops as a wave on this host does."""
    route.plan(PLANS[name])
    before, head = bare(), route.git("rev-parse", "HEAD")
    if second == "work":
        with monkeypatch.context() as patch:
            _lanes_do_nothing(patch)
            assert route.run(closeout_mode=mode)[0].phases["RUNNER"] == "blocked"
    else:
        _lanes_do_nothing(monkeypatch)
        assert route.run(closeout_mode=mode)[0].phases["RUNNER"] == "blocked"
    ran = list(route.remote)
    text = route.blocker()["blocker_summary"]
    assert _closeout(route)["closeout_refusal_reason"] == "missing_phase_owned_dirty_paths"
    assert "no changed file came back. If the work was not done, find out why" in text
    assert "a file that Git ignores never comes back" in text and route.blocker()["human_required"] is False
    _reopen_as_printed(route)
    assert route.run(closeout_mode=mode)[0].phases["RUNNER"] == "complete", "a person asked for it"
    assert sorted(item[0] for item in route.remote[len(ran):]) == sorted(item[0] for item in ran), "every lane ran again"
    assert (route.git("rev-parse", "HEAD") != head) is (second == "work")
    assert not route.host and (bare() != before) is (mode == "push")


def test_finished_lanes_do_not_run_again_without_a_reopen(route, monkeypatch):
    route.plan(PLANS["two lanes"])
    _lanes_do_nothing(monkeypatch)
    for _twice in range(2):
        assert route.run(closeout_mode="commit")[0].phases["RUNNER"] != "complete"
        assert _closeout(route)["closeout_refusal_reason"] == "missing_phase_owned_dirty_paths" and len(route.remote) == 2


def test_an_ignored_output_comes_back_once_git_sees_it(route):
    """The rule is in no commit, so neither is its removal: plan and commit stay the same."""
    rules = route.repo / ".git" / "info" / "exclude"
    rules.parent.mkdir(exist_ok=True)
    with rules.open("a", encoding="utf-8") as file:
        file.write("\na.py\n")
    route.plan(PLANS["one lane"])
    assert route.run(closeout_mode="commit")[0].phases["RUNNER"] == "blocked" and len(route.remote) == 1
    rules.write_text(rules.read_text(encoding="utf-8").replace("\na.py\n", "\n"), encoding="utf-8")
    _reopen_as_printed(route)
    assert route.run(closeout_mode="commit")[0].phases["RUNNER"] == "complete" and len(route.remote) == 2
    assert route.git("ls-files", "a.py") == "a.py" and not route.host


def test_lanes_run_again_on_the_command_line_too(route, command, monkeypatch):
    line = "run --roadmap specs/phase-plans-v1.md --phase RUNNER --executor pi"
    route.plan(PLANS["two lanes"])
    with monkeypatch.context() as patch:
        _lanes_do_nothing(patch)
        assert command.run(line) != 0
    _reopen_as_printed(route)
    assert command.run(line) == 0
    assert len(route.remote) == 4 and route.git("ls-files", "a.py", "b.py").split() == ["a.py", "b.py"] and not route.host


def test_after_a_red_check_lanes_that_did_nothing_run_again_too(route, monkeypatch):
    """What the check missed was not in the repository, so there is nothing to commit."""
    route.plan(PLANS["two lanes"])
    _lanes_do_nothing(monkeypatch)
    _red_check(monkeypatch)
    route.run(closeout_mode="commit")
    route.run(closeout_mode="commit")
    _green_check(monkeypatch)
    _reopen_as_printed(route)
    assert route.run(closeout_mode="commit")[0].phases["RUNNER"] == "complete" and len(route.remote) == 4


@pytest.mark.parametrize("cause", ["halt", "halt right before the start", "no worktree"])
def test_a_reopen_keeps_the_finished_lane_of_a_halted_run(route, monkeypatch, cause):
    route.plan(PLANS["a chain"])
    _lanes_do_nothing(monkeypatch)
    with monkeypatch.context() as patch:
        _pause_after_the_first_lane(route, patch, cause)
        route.run()
    assert main([*REOPEN, "--repo", str(route.repo)]) == 0
    route.run()
    assert [item[0] for item in route.remote] == ["SL-0", "SL-1"] and not route.host


def test_a_reopen_keeps_lanes_that_changed_a_file(route, monkeypatch):
    route.plan(PLANS["two lanes"])
    _red_check(monkeypatch)
    route.run()
    assert route.git("status", "--porcelain") and len(route.remote) == 2
    assert main([*REOPEN, "--allow-dirty", "--repo", str(route.repo)]) == 0
    route.run()
    assert len(route.remote) == 2 and not route.host


@pytest.mark.parametrize("events, answer", [
    ([], ""), (["1"], ""), (["1", "reopen"], "1"), (["1", "manual_recovery", "2"], "1"),
    (["1", "reopen", "2"], "1"), (["1", "reopen", "2", "reopen", "3"], "12"), (["other", "reopen"], ""),
])
def test_which_attempts_are_from_before_a_reopen(route, events, answer):
    for name in events:
        event = provenanced_event(route.repo, route.roadmap, "OTHER" if name == "other" else "RUNNER", "blocked", action={
            "reopen": "phase_reopen", "manual_recovery": "manual_recovery"}.get(name, "run"))
        if name not in {"reopen", "manual_recovery"}:
            event = dataclasses.replace(event, metadata=_wave_end(OPENSHELL, "accepted", "complete", attempt=name))
        append_event(route.repo, event)
    assert runner._lane_attempts_before_a_reopen(route.repo, route.roadmap, "RUNNER") == set(answer)


def test_files_that_nobody_committed_still_stop_the_closeout(route, monkeypatch):
    route.plan(PLANS["two lanes"])
    _red_check(monkeypatch)
    route.run()
    route.run()
    _green_check(monkeypatch)
    route.reopen()
    assert route.run(closeout_mode="manual")[0].phases["RUNNER"] == "awaiting_phase_closeout"
    (route.repo / "notes.txt").write_text("not committed\n", encoding="utf-8")
    assert route.run(closeout_mode="commit")[0].phases["RUNNER"] == "blocked"
    assert _closeout(route)["closeout_refusal_reason"] == "missing_phase_owned_dirty_paths"


def test_lanes_on_this_host_that_change_nothing_are_refused_as_before(route, monkeypatch):
    monkeypatch.delenv(thin.CONFIG_ENV)

    def on_host(command, **kwargs):
        route.host.append(kwargs["cwd"])
        return launcher.LaunchResult(command, 0, build_fake_automation_output(
            status="complete", verification_status="passed", artifact="plans/phase-plan-v1-RUNNER.md", artifact_state="tracked"))

    monkeypatch.setattr(launcher, "launch", on_host)
    snapshot, _results = route.run(closeout_mode="commit", lane_memory_budget_bytes=1)
    assert len(route.host) == 3, "each lane, not one launch for the phase"
    assert snapshot.phases["RUNNER"] == "blocked"
    assert _closeout(route)["closeout_refusal_reason"] == "missing_phase_owned_dirty_paths"
    assert route.blocker()["blocker_summary"] == "Trusted phase-owned dirty paths are missing for closeout."
    assert main(["reopen", "--roadmap", "specs/phase-plans-v1.md", "--phase", "RUNNER", "--reason", "x",
                 "--repo", str(route.repo)]) == 0
    snapshot, _results = route.run(closeout_mode="commit", lane_memory_budget_bytes=1)
    assert snapshot.phases["RUNNER"] == "blocked" and len(route.host) == 3, "a reopen changes nothing here"
    assert _closeout(route)["closeout_refusal_reason"] == "missing_phase_owned_dirty_paths"


# --- lanes that did not finish ------------------------------------------------------------------


@pytest.mark.parametrize("status", [1, 130])
def test_a_failed_lane_names_its_record_and_the_way_out(route, monkeypatch, status):
    route.plan(PLANS["a chain"])
    with monkeypatch.context() as patch:
        _lanes_write(patch, ["b.py"], status=status)
        route.run()
    folder = phase_loop_dir(route.repo) / "lane-attempts"
    (record,) = folder.glob("*.json")
    for reason in ("untrusted_lane_closeout", "lane_recovery_required"):
        blocker = route.blocker()
        assert f"({reason})" in blocker["blocker_summary"] and str(record.relative_to(route.repo)) in blocker["blocker_summary"]
        assert '"Deliberate recovery" in docs/phase-loop/lane-scheduler.md' in blocker["blocker_summary"]
        assert blocker["human_required"] is False
        route.run()
    assert [item[0] for item in route.remote] == ["SL-0", "SL-1"] and not route.host
    record.rename(route.repo.parent / record.name)
    route.reopen()
    assert route.run()[0].phases["RUNNER"] in {"awaiting_phase_closeout", "complete"}
    assert [item[0] for item in route.remote] == ["SL-0", "SL-1"] * 2 and not route.host


def test_a_record_that_is_settled_without_a_reopen_does_not_bring_a_repair_here(route, monkeypatch):
    with monkeypatch.context() as patch:
        _lanes_write(patch, ["producer-a.py", "a.py"], status=1)
        route.plan(PLANS["one lane"])
        route.run()
    for record in (phase_loop_dir(route.repo) / "lane-attempts").glob("*.json"):
        record.rename(route.repo.parent / record.name)
    route.run()
    _stopped(route, "This phase ran in OpenShell")


def test_a_record_that_is_settled_after_the_reopen_leads_out_too(route, monkeypatch):
    with monkeypatch.context() as patch:
        _lanes_write(patch, ["a.py"], status=1)
        route.plan(PLANS["one lane"])
        route.run()
    route.reopen()
    route.run()
    for record in (phase_loop_dir(route.repo) / "lane-attempts").glob("*.json"):
        record.rename(route.repo.parent / record.name)
    with monkeypatch.context() as patch:
        patch.delenv(thin.CONFIG_ENV)
        route.run()
        assert route.blocker()["blocker_summary"].endswith("before retrying repair.")
    route.run()
    assert "trusted repair context is incomplete" in route.blocker()["blocker_summary"]
    route.reopen()
    assert route.run()[0].phases["RUNNER"] in {"awaiting_phase_closeout", "complete"}
    assert len(route.remote) == 2 and not route.host


def test_the_recovery_text_is_only_for_this_route(route, monkeypatch):
    route.plan(PLANS["one lane"])
    with monkeypatch.context() as patch:
        _lanes_write(patch, ["a.py"], status=1)
        route.run()
    monkeypatch.delenv(thin.CONFIG_ENV)
    route.run()
    assert route.blocker()["blocker_summary"] == "lane_recovery_required" and not route.host


def test_the_failed_lane_of_another_executor_is_reported_as_before(route):
    route.run(executor="codex")
    assert route.blocker()["blocker_summary"] == "untrusted_lane_closeout" and not route.remote


@pytest.mark.parametrize("cause, text", [("halt", "halted before all lanes had run"),
                                         ("no worktree", "worktrees for the next lanes could not be made")])
def test_lanes_that_paused_go_on(route, monkeypatch, cause, text):
    route.plan(PLANS["a chain"])
    with monkeypatch.context() as patch:
        _pause_after_the_first_lane(route, patch, cause)
        assert route.run()[0].phases["RUNNER"] == "blocked"
    assert text in route.blocker()["blocker_summary"] and route.blocker()["human_required"] is False
    assert "Run the phase again before you commit anything" in route.blocker()["blocker_summary"].replace("then run", "Run")
    assert [item[0] for item in route.remote] == ["SL-0"]
    assert route.run()[0].phases["RUNNER"] in {"awaiting_phase_closeout", "complete"}
    assert [item[0] for item in route.remote] == ["SL-0", "SL-1"], "a finished lane does not run again"
    assert not route.host


def test_a_halt_before_the_first_lane_leaves_nothing_to_repair(route, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(lane_wave_executor, "stop_requested", lambda _repo: True)
        route.run()
    assert not route.remote
    route.run()
    assert len(route.remote) == 3 and not route.host


# --- the write limits of lanes that go on after a pause -----------------------------------------


@pytest.fixture
def limits(route, bare, monkeypatch):
    """The second lane owns a file that the source bundle protects. ``give`` sets the bundle of the next runs."""
    route.plan(_plan(("SL-0", "a.py", None), ("SL-1", PROTECTED, "SL-0")))
    source = route.repo / PROTECTED
    source.parent.mkdir(exist_ok=True)
    source.write_text("protected\n", encoding="utf-8")
    commit_fixture_paths(route.repo, "a protected file", source)
    folder = route.repo / BUNDLE
    folder.parent.mkdir()
    with (route.repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
        exclude.write("\nbundles/\n")

    def give(which):
        if which == "none":
            monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE", raising=False)
            return
        path = folder.with_name(f"{which}.json")
        _write_bundle(route.repo, route.roadmap, path, phase="OTHER" if which == "foreign" else "RUNNER",
                      allowed=[PROTECTED] if which == "looser" else [])
        monkeypatch.setenv("PHASE_LOOP_SOURCE_BUNDLE", f"bundles/{which}.json")

    def run():
        return route.run(closeout_mode="commit")[0].phases["RUNNER"]

    def pause(cause):
        with monkeypatch.context() as patch:
            if cause == "halt before the first":
                patch.setattr(lane_wave_executor, "stop_requested", lambda _repo: True)
            else:
                _pause_after_the_first_lane(route, patch, cause)
            assert run() == "blocked"
        assert _ids(route) == ([] if cause == "halt before the first" else ["SL-0"])

    return SimpleNamespace(give=give, run=run, pause=pause, committed=lambda: route.git("show", f"HEAD:{PROTECTED}"))


def _ids(route):
    return [item[0] for item in route.remote]


PAUSED = pytest.mark.parametrize("cause", ["halt before the first", "halt", "no worktree"])


@PAUSED
@pytest.mark.parametrize("given", ["same", "none", "looser"])
def test_lanes_that_go_on_keep_the_limits_of_their_execution(route, limits, cause, given):
    limits.give("same")
    limits.pause(cause)
    limits.give(given)
    for _again in range(2):
        assert (limits.run(), limits.committed()) == ("blocked", "protected")
        assert _ids(route) == ["SL-0", "SL-1"] and not route.host
    assert PROTECTED in route.blocker()["blocker_summary"]


@PAUSED
@pytest.mark.parametrize("given", ["looser", "none"])
def test_lanes_keep_their_limits_after_a_run_that_ended_at_the_quota_check(route, limits, monkeypatch, cause, given):
    limits.give("same")
    limits.pause(cause)
    limits.give("looser")
    _early_block(route, monkeypatch)
    limits.give(given)
    for _again in range(2):
        limits.run()  # its status is not asked: equal events of one second count once in the ledger
        assert limits.committed() == "protected"


@PAUSED
def test_lanes_do_not_go_on_with_the_bundle_of_another_phase(route, limits, cause):
    limits.give("same")
    limits.pause(cause)
    ran = _ids(route)
    limits.give("foreign")
    for _again in range(2):
        assert (limits.run(), _ids(route)) == ("blocked", ran)
    limits.give("none")
    assert (limits.run(), limits.committed(), _ids(route)) == ("blocked", "protected", ["SL-0", "SL-1"])


@PAUSED
def test_lanes_do_not_go_on_with_unknown_limits(route, limits, cause):
    limits.give("same")
    limits.pause(cause)
    ran = _ids(route)
    _forget(route.repo, broken=True)
    for given in ("same", "looser"):
        limits.give(given)
        assert (limits.run(), _ids(route)) == ("blocked", ran)
        assert "cannot be read, so its write limits are unknown" in route.blocker()["blocker_summary"]
    assert route.blocker()["human_required"] is False and not route.host


def test_lanes_do_not_start_after_a_refused_bundle_without_a_fitting_one(route, limits):
    limits.give("foreign")
    for _again in range(3):
        assert (limits.run(), _ids(route)) == ("blocked", [])
    assert "Give the run the source bundle of RUNNER." in route.blocker()["blocker_summary"]
    limits.give("same")
    assert (limits.run(), limits.committed(), _ids(route)) == ("blocked", "protected", ["SL-0", "SL-1"])


@PAUSED
def test_a_reopen_ends_the_limits_of_a_pause(route, limits, cause):
    limits.give("same")
    limits.pause(cause)
    if route.git("status", "--porcelain"):
        commit_fixture_paths(route.repo, "by hand", route.repo / "a.py")
    assert main([*REOPEN, "--repo", str(route.repo)]) == 0
    limits.give("looser")
    assert (limits.run(), limits.committed(), route.host) == ("complete", "done", [])


@PAUSED
@pytest.mark.parametrize("given, end", [("none", ("complete", "done")), ("same", ("blocked", "protected")),
                                        ("looser", ("complete", "done"))])
def test_lanes_without_a_bundle_go_on_with_the_one_of_this_run(route, limits, cause, given, end):
    limits.give("none")
    limits.pause(cause)
    limits.give(given)
    assert (limits.run(), limits.committed()) == end
    assert _ids(route) == ["SL-0", "SL-1"] and not route.host


def test_the_details_of_a_refused_lane_follow_the_way_out(route, monkeypatch):
    real = thin.run_lane

    def run_lane(spec, **kwargs):
        (Path(spec.wrapped_cwd) / "x.py").write_text("of no lane\n", encoding="utf-8")
        return real(spec, **kwargs)

    monkeypatch.setattr(thin, "run_lane", run_lane)
    route.run()
    text = route.blocker()["blocker_summary"]
    assert "lane_transport_refused" in text and "The work is kept in " in text
    assert " and the phase again. " in text and ".:" not in text


# --- what stays on the host ---------------------------------------------------------------------


@pytest.mark.parametrize("case", ["one lane at a time asked for", "scheduler off", "route off"])
def test_the_documented_host_cases_stay(route, monkeypatch, case):
    options = {}
    if case == "one lane at a time asked for":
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


def test_a_phase_that_ran_on_the_host_is_repaired_there(route, monkeypatch):
    def blocked(command, **kwargs):
        route.host.append(kwargs["cwd"])
        return launcher.LaunchResult(command, 0, build_fake_automation_output(
            status="blocked", verification_status="blocked", blocker_class="contract_bug", blocker_summary="not done",
            artifact="plans/phase-plan-v1-RUNNER.md", artifact_state="tracked"))

    monkeypatch.setattr(launcher, "launch", blocked)
    runner.run_loop(route.repo, route.roadmap, phase="RUNNER", executor="pi", run_mode="autonomous", lane_scheduler_mode="off")
    assert route.run()[0].human_required is False
    requests = [event["metadata"]["launch_request"]["action"] for event in read_events(route.repo)
                if (event.get("metadata") or {}).get("launch_request")]
    assert requests == ["execute", "repair"] and len(route.host) == 2 and not route.remote


OPENSHELL, HERE = {"capacity": {"reason": "openshell"}}, {"capacity": {"reason": "memory"}}


def _wave_end(where, reason="untrusted_lane_closeout", status="blocked", executor="pi", **extra):
    return {"lane_scheduler": {"reason": reason, "attempt": "1", "executor": executor,
                               "lanes": {"SL-0": {"status": status}}, **where, **extra}}


def _lane_start(where, attempt="1", **extra):
    return {"lane_scheduler": {"lane_id": "SL-0", "attempt": attempt, **where, **extra}}


def _launch(action="execute", executor="pi", **extra):
    return {"launch": {}, "launch_request": {"action": action, "executor": executor}, **extra}


@pytest.mark.parametrize("place, newest", [
    ("openshell", _wave_end(OPENSHELL)),
    ("openshell", _wave_end(HERE, route="lane_placement")),
    ("openshell", _lane_start(OPENSHELL)),  # the runner was killed before the end of the wave
    ("host", _wave_end(HERE)),
    ("host", _lane_start(HERE)),
    ("other", _wave_end(HERE, executor="codex")),
    ("other", _wave_end(OPENSHELL, "executor_pin_conflict", executor="codex")),
    ("host", _launch()),
    ("other", _launch(executor="codex")),
    # What did not run says nothing, so the event before it counts.
    ("before", {"launch_request": {"action": "execute", "executor": "pi"}}),
    ("before", _launch(dry_run_only=True)),
    ("before", _launch("plan")),
    ("before", _launch("repair")),
    ("before", _wave_end(HERE, "ownership_ambiguous", "prepared")),
    ("before", {"lane_scheduler": {"reason": "placement_config_invalid", "route": "refused", **HERE}}),
    ("before", {"lane_scheduler": {"reason": "no_verified_lanes", **OPENSHELL}}),
    ("before", None),
    ("nowhere", _wave_end(OPENSHELL, "operator_halt", "complete")),
    ("nowhere", _wave_end(OPENSHELL, "worktree_unavailable", "complete")),
    ("nowhere", "phase_reopen"),
    ("nowhere", "manual_recovery"),
    ("before", "another phase"),
    ("before", "another roadmap"),
])
@pytest.mark.parametrize("before", ["openshell", "host", "nowhere"])
def test_where_a_phase_ran(route, before, place, newest):
    """A repair by Pi may start on this host only after a real run of Pi on this host."""
    def record(metadata):
        event = provenanced_event(route.repo, route.roadmap, "RUNNER", "blocked", action="run")
        if isinstance(metadata, str):
            other = _launch(executor="codex")
            event = {
                "another phase": dataclasses.replace(event, phase="OTHER", metadata=other),
                "another roadmap": dataclasses.replace(
                    event, roadmap=str(route.repo / "specs" / "phase-plans-v9.md"), metadata=other),
            }.get(metadata) or dataclasses.replace(event, action=metadata)
        else:
            event = dataclasses.replace(event, metadata=metadata or {}, selected_executor="pi")
        append_event(route.repo, event)

    if before != "nowhere":
        record(_wave_end(OPENSHELL if before == "openshell" else HERE, attempt="0"))
    record(newest)
    assert runner._where_the_phase_ran(route.repo, route.roadmap, "RUNNER") == (before if place == "before" else place)


def test_lanes_that_were_cancelled_before_they_started_did_not_run(route):
    for metadata in (_wave_end(HERE, attempt="0"), _lane_start(OPENSHELL),
                     _wave_end(OPENSHELL, "lane_recovery_required", "cancelled_before_launch")):
        event = provenanced_event(route.repo, route.roadmap, "RUNNER", "blocked", action="run")
        append_event(route.repo, dataclasses.replace(event, metadata=metadata, selected_executor="pi"))
    assert runner._where_the_phase_ran(route.repo, route.roadmap, "RUNNER") == "host"


def test_a_reducer_that_changes_a_file_is_refused(lane):  # noqa: F811
    """It owns none, and OpenShell returns only owned files."""
    assignment = dataclasses.replace(lane.spec.harness_lane_assignment, work_unit_kind="phase_reducer", owned_files=())
    result = lane.launch(dataclasses.replace(lane.spec, harness_lane_assignment=assignment))
    assert result.returncode == 1 and not lane.local_calls
    assert (lane.repo / "owned.txt").read_text() == "before\n"


@pytest.mark.parametrize("case, options, says", [
    ("one lane at a time", {"max_parallel_lanes": 1}, True),
    ("scheduler off", {"lane_scheduler_mode": "off"}, True),
    ("records only", {"lane_scheduler_mode": "serialized"}, False),
    ("side by side", {"lane_scheduler_mode": "off", "phase_scheduler_mode": "concurrent", "phase": None}, True),
    ("side by side", {"lane_scheduler_mode": "serialized", "phase_scheduler_mode": "concurrent", "phase": None}, True),
    ("a preview", {"lane_scheduler_mode": "off", "dry_run": True}, False),
    ("route off", {"lane_scheduler_mode": "off"}, False),
    ("lanes", {}, False),
    ("another sandbox", {"lane_scheduler_mode": "off"}, False),
])
def test_a_launch_on_the_host_is_said(route, monkeypatch, capsys, case, options, says):
    if case == "route off":
        monkeypatch.delenv(thin.CONFIG_ENV)
    if case == "another sandbox":
        monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **_kwargs: "enabled")
    if case == "side by side":
        _two_phases(route)(**options)
    else:
        runner.run_loop(route.repo, route.roadmap, **{
            "phase": "RUNNER", "executor": "pi", "run_mode": "autonomous", "lane_scheduler_mode": "concurrent",
            "max_parallel_lanes": 3, **options})
    said = capsys.readouterr().err.count("runs as one Pi launch on this host")
    assert (said > 0) is says and said == (len(route.host) if says else 0)


def test_with_lane_placement_enabled_phases_still_run_side_by_side(route, monkeypatch):
    """That setting has its own route, which this one leaves alone."""
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **_kwargs: "enabled")
    _two_phases(route)()
    assert len(route.host) == 2 and not route.remote


def test_a_repair_on_the_host_is_said_also_when_lanes_are_only_recorded(route, monkeypatch, capsys):
    def blocked(command, **kwargs):
        route.host.append(kwargs["cwd"])
        return launcher.LaunchResult(command, 0, build_fake_automation_output(
            status="blocked", verification_status="blocked", blocker_class="contract_bug", blocker_summary="not done",
            artifact="plans/phase-plan-v1-RUNNER.md", artifact_state="tracked"))

    monkeypatch.setattr(launcher, "launch", blocked)
    for launches, mode in enumerate(("off", "serialized"), 1):
        runner.run_loop(route.repo, route.roadmap, phase="RUNNER", executor="pi", run_mode="autonomous", lane_scheduler_mode=mode)
        assert capsys.readouterr().err.count("runs as one Pi launch on this host") == 1 and len(route.host) == launches


def test_an_execution_here_without_a_plan_is_said_with_serialized_lanes(route, command, capsys):
    """That scheduler only records lanes, but without a plan the phase starts as one launch."""
    _edit_roadmap(route)
    command.execute("--lane-scheduler", "serialized")
    assert len(route.host) == 1 and capsys.readouterr().err.count("runs as one Pi launch on this host") == 1


def test_nothing_is_left_of_a_stop(route, monkeypatch):
    monkeypatch.setenv(thin.CONFIG_ENV, "/nonexistent.json")
    route.run()
    assert not list((phase_loop_dir(route.repo) / "lane-attempts").glob("*.json"))


def test_a_refused_push_of_unchanged_lanes_is_pushed_again_without_running_them(route, bare, monkeypatch):
    """With agent-harness#2842: the phase waits for a person, as after any other push that failed."""
    route.plan(PLANS["two lanes"])
    _red_check(monkeypatch)
    route.run(closeout_mode="push")
    route.run(closeout_mode="push")
    _green_check(monkeypatch)
    route.reopen()
    hook = Path(route.git("remote", "get-url", "origin")) / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    assert route.run(closeout_mode="push")[0].phases["RUNNER"] == "blocked"
    closeout, ran = _closeout(route), list(route.remote)
    assert closeout["closeout_refusal_reason"] == "push_failed" and route.blocker()["human_required"] is True
    hook.unlink()
    assert route.run(closeout_mode="push")[0].phases["RUNNER"] == "complete"
    assert bare() == route.git("rev-parse", "HEAD") and route.remote == ran and not route.host
