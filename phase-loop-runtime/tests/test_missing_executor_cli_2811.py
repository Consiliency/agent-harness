"""agent-harness#2811: a missing executor CLI is a recorded, blocked preflight failure. No provider
starts here: ``PATH`` holds only ``git``, and a program that is there is a dummy file."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from phase_loop_runtime import agy_integrity, injection, launcher, panel_invoker, runner
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import AuthPreflightResult
from phase_loop_runtime.models import DelegationRequest, HarnessLaneAssignment
from phase_loop_runtime.seat_jail import SeatSandboxRefused
from phase_loop_runtime.state import load_work_unit_state
from phase_loop_runtime.state_degradation import active_degraded_executors
from test_concurrent_blocked_dependencies_2737 import _make, _record
from test_phase_loop_lane_placement import (
    _assignment, _make_lane_repo, _patch_prompt_bundle, _placement_env, _write_pi_placement_json,
)

PROGRAMS = {"codex": "codex", "claude": "claude", "gemini": "agy", "grok": "grok", "opencode": "opencode", "pi": "pi"}
SCHEDULERS = pytest.mark.parametrize("scheduler", ["off", "concurrent"])
EXECUTORS = pytest.mark.parametrize("executor", sorted(PROGRAMS))
READY = AuthPreflightResult(ok=True, metadata={})


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A repository with two independent phases on a host without any executor CLI."""
    made = _make(tmp_path, {"ONE": (), "TWO": ()}, [])
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setattr(agy_integrity, "_PROVIDER_SEARCH_PATH", str(bin_dir))
    monkeypatch.setattr(panel_invoker, "_PROVIDER_SEARCH_PATH", None)
    monkeypatch.setattr(injection, "_resolve_pack_skill_dirs", lambda *_args, **_kwargs: {})
    real_create = runner.create_phase_worktree
    monkeypatch.setattr(runner, "create_phase_worktree", lambda *args, **kwargs: real_create(
        *args, workspace_mount=tmp_path / "worktrees", **kwargs))
    return (*made, bin_dir)


def _run(host, executor, scheduler="off", **options):
    repo, roadmap, _plans, _bin = host
    snapshot, results = runner.run_loop(
        repo, roadmap, executor=executor, phase_scheduler_mode=scheduler,
        **{"closeout_mode": "manual", "max_phases": 1, **options})
    return snapshot, results, [event for event in read_events(repo) if event.get("blocker")]


def _assert_not_installed(event, program):
    assert (event["status"], event["blocker"]["blocker_class"]) == ("blocked", "account_or_billing_setup")
    # Pi is checked as `pi` and launched through its wrapper, which is installed separately.
    what = "Pi launch wrapper" if program == "pi-agent-watch" else "CLI"
    assert f"{what} is not installed: `{program}` " in event["blocker"]["blocker_summary"]
    assert ("Pi Agent CLI" in event["blocker"]["blocker_summary"]) is (program == "pi")


@SCHEDULERS
@EXECUTORS
def test_a_missing_cli_blocks_the_phase_and_names_the_program(host, executor, scheduler):
    snapshot, results, blocked = _run(host, executor, scheduler)
    assert (results, snapshot.phases) == ([], {"ONE": "blocked", "TWO": "planned"})
    assert len(blocked) == 1
    _assert_not_installed(blocked[0], PROGRAMS[executor])


@pytest.mark.parametrize("action", ["repair", "review"])
def test_the_other_launches_of_a_phase_do_the_same(host, action):
    repo, roadmap, _plans, _bin = host
    if action == "repair":
        _record(repo, roadmap, "ONE", "blocked")
    _snapshot, results, blocked = _run(
        host, "codex", **({"action": "review", "phase": "ONE"} if action == "review" else {}))
    assert results == []
    _assert_not_installed(blocked[-1], "codex")


@SCHEDULERS
@pytest.mark.parametrize("executor", [*sorted(PROGRAMS), "command"])
def test_a_cli_that_disappears_after_the_preflight_blocks_the_phase(host, executor, scheduler, monkeypatch):
    """The command adapter has no preflight, so its program is missed only at launch."""
    monkeypatch.setattr(runner, "run_auth_preflight", lambda _spec: READY)
    options = {"command_adapter_name": "mine", "command_template": "my-cli {context_file}"} if executor == "command" else {}
    snapshot, results, blocked = _run(host, executor, scheduler, **options)
    assert [(item.returncode, item.available) for item in results] == [(127, False)] * len(results) != []
    assert "blocked" in snapshot.phases.values()
    for event in blocked:
        _assert_not_installed(event, {**PROGRAMS, "pi": "pi-agent-watch", "command": "my-cli"}[executor])


@pytest.mark.parametrize("code", ["seat_provider_unavailable", "grok_tool_surface_unverified"])
@pytest.mark.parametrize("installed", [False, True])
def test_a_refusal_that_a_missing_cli_can_cause_is_judged_by_the_program(host, code, installed, monkeypatch):
    """A review launch reports a missing program with such a refusal."""
    if installed:
        (host[3] / "codex").write_text("", encoding="utf-8")

    def refuse(*_args, **_kwargs):
        raise SeatSandboxRefused(code)

    monkeypatch.setattr(runner, "run_auth_preflight", lambda _spec: READY)
    monkeypatch.setattr(launcher, "launch", refuse)
    if installed:
        with pytest.raises(SeatSandboxRefused):
            _run(host, "codex", action="review", phase="ONE")
        return
    _snapshot, _results, blocked = _run(host, "codex", action="review", phase="ONE")
    _assert_not_installed(blocked[-1], "codex")


@pytest.mark.parametrize("found", ["program", "no-execute-bit", "broken-link"])
@pytest.mark.parametrize("stage", ["preflight", "launch"])
def test_the_same_error_from_another_cause_is_not_called_not_installed(host, stage, found, monkeypatch):
    """For example a missing interpreter, or a helper of the sandbox."""
    program = host[3] / "codex"
    if found == "broken-link":
        program.symlink_to(host[3] / "gone")
    else:
        program.write_text("#!/no/such/interpreter\n", encoding="utf-8")
        program.chmod(0o755 if found == "program" else 0o644)

    def missing_file(*_args, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory", "/private/place")

    if stage == "launch":
        monkeypatch.setattr(runner, "run_auth_preflight", lambda _spec: READY)
        monkeypatch.setattr(launcher, "launch", missing_file)
        with pytest.raises(FileNotFoundError):
            _run(host, "codex")
        return
    monkeypatch.setattr(panel_invoker, "run_provider", missing_file)
    _snapshot, _results, blocked = _run(host, "codex")
    summary = blocked[0]["blocker"]["blocker_summary"]
    assert "could not be started" in summary and "not installed" not in summary
    assert "/private/place" not in str(blocked)


@pytest.mark.parametrize("stage", ["preflight", "launch"])
def test_an_unrelated_error_is_not_hidden_when_the_cli_is_missing_too(host, stage, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise RuntimeError("something else")

    if stage == "launch":
        monkeypatch.setattr(runner, "run_auth_preflight", lambda _spec: READY)
        monkeypatch.setattr(launcher, "launch", refuse)
    else:
        monkeypatch.setattr(panel_invoker, "run_provider", refuse)
    with pytest.raises(RuntimeError, match="something else"):
        _run(host, "codex")


@pytest.mark.parametrize("stage", ["preflight", "launch"])
def test_a_delegated_child_is_blocked_too(host, stage, monkeypatch):
    repo, roadmap, plans, _bin = host
    if stage == "launch":
        monkeypatch.setattr(runner, "run_auth_preflight", lambda _spec: READY)
    with patch.object(runner, "validate_delegation_request", return_value=Mock(
        approved=True, status="approved", selected_executor="codex", to_json=lambda: {"status": "approved"},
    )):
        outcome = runner.launch_delegated_child(
            repo=repo, roadmap=roadmap, parent_phase="ONE", parent_action="execute", plan=plans["ONE"], dry_run=False,
            request=DelegationRequest(
                request_id="one", product_action="execute", target_executor="codex", reason="check",
                owned_files=("src/one.py",), expected_output="code"))
    summary = outcome["terminal_summary"]
    assert summary["terminal_status"] == "blocked"
    assert summary["terminal_blocker"]["blocker_class"] == "account_or_billing_setup"
    assert "`codex` was not found on PATH" in summary["terminal_blocker"]["blocker_summary"]


def test_a_lane_work_unit_is_blocked_too(host):
    repo, roadmap, plans, _bin = host
    outcome = runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plans["ONE"], executor="codex", dry_run=False,
        assignment=HarnessLaneAssignment(
            phase="ONE", lane_id="SL-0", work_unit_kind="lane_execute", owned_files=("src/one.py",)))
    assert (outcome["state"]["status"], outcome["terminal_summary"]["terminal_status"]) == ("blocked", "blocked")
    assert "`codex` was not found on PATH" in outcome["terminal_summary"]["terminal_blocker"]["blocker_summary"]


def test_dispatch_skips_the_missing_cli_for_a_while_as_after_a_failed_sign_in(host):
    repo, roadmap, _plans, _bin = host
    _run(host, "codex", fallback_executors=("grok",))
    assert active_degraded_executors(repo) == {"codex"}
    _record(repo, roadmap, "ONE", "reopened")
    _snapshot, _results, blocked = _run(host, "codex", fallback_executors=("grok",))
    _assert_not_installed(blocked[-1], "grok")


def test_the_command_reports_a_blocked_phase_and_no_traceback(host):
    repo, roadmap, _plans, bin_dir = host
    done = subprocess.run(
        [sys.executable, "-m", "phase_loop_runtime.cli", "run", "--repo", str(repo), "--roadmap", str(roadmap),
         "--executor", "opencode", "--closeout-mode", "manual"],
        env={**os.environ, "PATH": str(bin_dir)}, capture_output=True, text=True, timeout=120)
    assert "Traceback" not in done.stderr
    assert done.returncode == 5
    _assert_not_installed([event for event in read_events(repo) if event.get("blocker")][-1], "opencode")


def test_a_placed_pi_lane_is_blocked_too(tmp_path, monkeypatch):
    """With placement enabled the lane keeps its state for a later closeout, but nothing was started."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    config = _placement_env(tmp_path, lane_placement="enabled")[0]
    _write_pi_placement_json(tmp_path / "pi-agent", {
        "version": 1, "targets": ["placement"],
        "endpoints": {"placement": {"engine": "agent-harness", "enabled": True}}})
    bin_dir = tmp_path / "only-git"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setattr(panel_invoker, "_PROVIDER_SEARCH_PATH", None)
    outcome = runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plan, assignment=_assignment(), executor="pi", dry_run=False,
        placement_config_root=config, placement_pi_agent_dir=tmp_path / "pi-agent")
    summary = outcome["terminal_summary"]
    assert outcome["placement"]["route"] == "pi_shim"
    assert (outcome["state"]["status"], summary["terminal_status"], summary["verification_status"]) == ("blocked",) * 3
    assert [item.status for item in load_work_unit_state(repo, roadmap=roadmap).values()] == ["blocked"]
    assert summary["terminal_blocker"]["blocker_class"] == "account_or_billing_setup"
    assert "`pi-agent-watch` was not found on PATH" in summary["next_action"]


@pytest.mark.parametrize("stage", ["preflight", "launch"])
def test_the_next_action_names_the_way_on_after_an_install(host, stage, monkeypatch):
    if stage == "launch":
        monkeypatch.setattr(runner, "run_auth_preflight", lambda _spec: READY)
    snapshot, _results, blocked = _run(host, "codex")
    assert snapshot.current_phase == "ONE"
    way_on = (
        'or select another executor. Then run `phase-loop reopen --phase ONE --reason "<why>"` and '
        "`phase-loop run --reset-capability` with the same options as before (or with the other executor).")
    for summary in (snapshot.terminal_summary, blocked[-1]["metadata"]["terminal_summary"]):
        assert summary["next_action"].startswith("Install the Codex CLI" if stage == "preflight" else "Codex CLI is not")
        assert summary["next_action"].endswith(way_on)


def test_the_named_commands_let_the_executor_be_checked_again(host):
    """The program is still missing here, so the second check says so and nothing starts."""
    repo, roadmap, _plans, bin_dir = host
    snapshot, _results, _blocked = _run(host, "codex")
    commands = snapshot.terminal_summary["next_action"].split("`")[1::2]
    assert [command.split()[1] for command in commands] == ["reopen", "run"]
    for command, more in zip(commands, ([], ["--executor", "codex", "--closeout-mode", "manual"])):
        done = subprocess.run(
            [sys.executable, "-m", "phase_loop_runtime.cli", *shlex.split(command)[1:], "--repo", str(repo),
             "--roadmap", str(roadmap), *more],
            env={**os.environ, "PATH": str(bin_dir)}, capture_output=True, text=True, timeout=120)
        assert done.returncode == (5 if more else 0), done.stderr
    blocked = [event for event in read_events(repo) if event.get("blocker")]
    assert len(blocked) == 2
    _assert_not_installed(blocked[-1], "codex")


def test_a_program_that_cannot_be_started_is_not_said_to_miss_a_file(host):
    """Without the execute bit nothing is missing. The real check runs here and starts nothing."""
    program = host[3] / "codex"
    program.write_text("", encoding="utf-8")
    program.chmod(0o644)
    snapshot, _results, blocked = _run(host, "codex")
    summary = blocked[0]["blocker"]["blocker_summary"]
    assert "could not be started" in summary and "Check that it is executable" in summary
    assert "missing" not in summary and "not installed" not in summary
    assert snapshot.terminal_summary["next_action"].startswith("Repair the Codex CLI installation")


@pytest.mark.parametrize("there", [False, True])
def test_a_program_given_as_a_path_is_looked_up_at_that_path(host, there):
    program = host[3].parent / "tools" / "my-cli"
    if there:
        program.parent.mkdir()
        program.write_text("#!/no/such/interpreter\n", encoding="utf-8")
        program.chmod(0o755)
    options = {"command_adapter_name": "mine", "command_template": f"{program} {{context_file}}"}
    if there:
        with pytest.raises(FileNotFoundError):
            _run(host, "command", **options)
        return
    _snapshot, _results, blocked = _run(host, "command", **options)
    _assert_not_installed(blocked[-1], str(program))
    assert blocked[-1]["blocker"]["blocker_summary"].endswith("does not exist.")
