"""The default Claude route launches without a registered Channel session."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
from unittest.mock import Mock, patch

import pytest

from _launchspec_golden_cases import _base_request, _pinned_claude_eligibility
from phase_loop_runtime import runner
from phase_loop_runtime.claude_agent_view import AgentViewSession, ClaudeAgentViewAdapter, _lifecycle_from_session
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import AuthPreflightResult, LaunchResult, build_launch_spec, launch_with_spec
from phase_loop_runtime.models import DelegationRequest, HarnessLaneAssignment
from test_concurrent_blocked_dependencies_2737 import _make

ROUTE_ENV = (
    "PHASE_LOOP_CLAUDE_ROUTE",
    "PHASE_LOOP_CHANNEL_SESSION_ID",
    "PHASE_LOOP_CLAUDE_CHANNEL_SESSION_ID",
    "PHASE_LOOP_CLAUDE_CHANNEL_URL",
    "CI",
)


@pytest.fixture
def build(monkeypatch):
    def _build(**env):
        for name in ROUTE_ENV:
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        return build_launch_spec(
            _base_request(
                "claude",
                claude_execution_mode="solo",
                phase_team_eligibility=_pinned_claude_eligibility(),
            )
        )

    return _build


def test_unset_route_launches_agent_view(build, capsys):
    spec = build()

    assert spec.available
    assert (spec.claude_route, spec.claude_route_reason) == ("claude_agent_view", "default_agent_view")
    assert spec.command[:2] == ["claude", "--bg"]
    assert "-p" not in spec.command
    assert spec.claude_route_warnings == ()
    assert "[claude-route]" not in capsys.readouterr().err


def test_a_channel_session_id_alone_does_not_select_channel_and_says_so(build, capsys):
    spec = build(PHASE_LOOP_CHANNEL_SESSION_ID="not-registered")

    assert spec.available
    assert spec.claude_route == "claude_agent_view"
    (warning,) = spec.claude_route_warnings
    assert "PHASE_LOOP_CLAUDE_ROUTE=channel" in warning
    assert warning in capsys.readouterr().err


def test_explicit_channel_without_a_session_id_is_refused(build):
    spec = build(PHASE_LOOP_CLAUDE_ROUTE="channel")

    assert not spec.available
    assert spec.claude_route == "claude_channel"
    assert "requires PHASE_LOOP_CHANNEL_SESSION_ID" in spec.reason


@pytest.fixture
def sidecar():
    from phase_loop_runtime.claude_channel_sidecar import ChannelSidecar, build_server

    channel = ChannelSidecar()
    server = build_server("127.0.0.1", 0, sidecar=channel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield channel, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_explicit_channel_with_an_unregistered_session_fails(build, sidecar):
    spec = build(
        PHASE_LOOP_CLAUDE_ROUTE="channel",
        PHASE_LOOP_CHANNEL_SESSION_ID="not-registered",
        PHASE_LOOP_CLAUDE_CHANNEL_URL=sidecar[1],
    )
    result = launch_with_spec(spec)

    assert result.returncode == 1
    assert result.claude_route_result["status"] == "blocked"
    assert "channel session not found" in result.output


def test_an_unset_route_keeps_using_a_registered_channel_session(build, sidecar, capsys):
    channel, url = sidecar
    channel.register_session({"session_id": "mine", "adapter": "test", "cwd": "/work"})
    env = {"PHASE_LOOP_CHANNEL_SESSION_ID": "mine", "PHASE_LOOP_CLAUDE_CHANNEL_URL": url}

    spec = build(**env)
    assert (spec.claude_route, spec.claude_route_reason) == ("claude_channel", "default_channel")
    assert (spec.claude_channel_session_id, spec.claude_sidecar_url) == ("mine", url)
    assert "[claude-route]" not in capsys.readouterr().err

    assert build(**{**env, "PHASE_LOOP_CHANNEL_SESSION_ID": "other"}).claude_route == "claude_agent_view"
    assert build(**env, PHASE_LOOP_CLAUDE_ROUTE="agent_view").claude_route == "claude_agent_view"
    assert not build(**env, CI="true").available


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A repository with one planned phase, a dummy `claude`, and no trusted folder."""
    for name in ROUTE_ENV:
        monkeypatch.delenv(name, raising=False)
    repo, roadmap, plans = _make(tmp_path, {"ONE": ()}, [])
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    program = bin_dir / "claude"
    program.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path / 'calls'}\nexit 1\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(runner, "run_auth_preflight", lambda _spec: AuthPreflightResult(ok=True, metadata={}))
    return repo, roadmap, plans


def test_an_untrusted_folder_blocks_the_phase_and_says_why(host, tmp_path):
    repo, roadmap, _plans = host

    snapshot, results = runner.run_loop(repo, roadmap, executor="claude", closeout_mode="manual", max_phases=1)

    assert [result.claude_route for result in results] == ["claude_agent_view"]
    assert snapshot.phases == {"ONE": "blocked"}
    event = [event for event in read_events(repo) if event.get("blocker")][-1]
    blocker = event["blocker"]
    assert (event["status"], blocker["blocker_class"], blocker["human_required"]) == ("blocked", "admin_approval", True)
    assert f"Workspace {repo} is not trusted in your Claude settings" in blocker["blocker_summary"]
    assert "phase-loop reopen --phase ONE" in blocker["blocker_summary"]
    assert snapshot.terminal_summary["next_action"] == blocker["blocker_summary"]
    assert "--bg --model" not in ((tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else "")


@pytest.mark.parametrize("answer", [None, b"SSH-2.0-other\r\n"])
def test_a_sidecar_request_that_cannot_work_falls_back_to_agent_view(build, sidecar, answer):
    """A session id with a space, and a port where something else than HTTP listens."""
    url = sidecar[1]
    with socket.create_server(("127.0.0.1", 0)) as other:
        if answer is not None:
            url = f"http://127.0.0.1:{other.getsockname()[1]}"

            def serve():
                while True:
                    try:
                        connection, _address = other.accept()
                    except OSError:
                        return
                    with connection:
                        connection.recv(65536)
                        connection.sendall(answer)

            threading.Thread(target=serve, daemon=True).start()
        env = {
            "PHASE_LOOP_CHANNEL_SESSION_ID": "my session" if answer is None else "mine",
            "PHASE_LOOP_CLAUDE_CHANNEL_URL": url,
        }
        spec = build(**env)
        assert spec.claude_route == "claude_agent_view"
        assert spec.claude_route_warnings
        result = launch_with_spec(build(**env, PHASE_LOOP_CLAUDE_ROUTE="channel"))
    assert (result.returncode, result.claude_route_result["status"]) == (1, "blocked")
    assert "channel sidecar request failed" in result.output


def _end_session_as(monkeypatch, state):
    session = AgentViewSession(
        id="a1", session_id="a1", cwd=None, kind=None, state=state, status=None, name=None,
        started_at=None, completed_at=None, pid=None, metadata={},
    )
    monkeypatch.setattr(
        ClaudeAgentViewAdapter, "launch_background", lambda *_args, **_kwargs: _lifecycle_from_session(session))


@pytest.mark.parametrize("planned", [True, False])
def test_the_next_run_starts_a_stopped_session_again(host, monkeypatch, planned):
    repo, roadmap, plans = host
    if not planned:
        plans["ONE"].unlink()
        subprocess.run(["git", "commit", "-qam", "no plan"], cwd=repo, check=True)
    _end_session_as(monkeypatch, "stopped")
    for _run in range(2):
        snapshot, results = runner.run_loop(repo, roadmap, executor="claude", closeout_mode="manual", max_phases=1)
        assert (len(results), snapshot.phases, snapshot.blocker_class) == (1, {"ONE": "unknown"}, None)


def test_a_failed_session_without_a_plan_names_the_way_on(host, monkeypatch):
    repo, roadmap, plans = host
    plans["ONE"].unlink()
    subprocess.run(["git", "commit", "-qam", "no plan"], cwd=repo, check=True)
    _end_session_as(monkeypatch, "failed")
    snapshot, _results = runner.run_loop(repo, roadmap, executor="claude", closeout_mode="manual", max_phases=1)
    assert snapshot.phases == {"ONE": "blocked"}
    assert "terminal failed state. ONE has no plan" in snapshot.blocker_summary
    assert "phase-loop reopen" in snapshot.blocker_summary


def test_an_untrusted_folder_blocks_a_delegated_child_and_a_lane_too(host):
    repo, roadmap, plans = host
    with patch.object(runner, "validate_delegation_request", return_value=Mock(
        approved=True, status="approved", selected_executor="claude", to_json=lambda: {"status": "approved"},
    )):
        child = runner.launch_delegated_child(
            repo=repo, roadmap=roadmap, parent_phase="ONE", parent_action="execute", plan=plans["ONE"], dry_run=False,
            request=DelegationRequest(
                request_id="one", product_action="execute", target_executor="claude", reason="check",
                owned_files=("src/one.py",), expected_output="code"))
    lane = runner.launch_harness_lane_work_unit(
        repo=repo, roadmap=roadmap, plan=plans["ONE"], executor="claude", dry_run=False,
        assignment=HarnessLaneAssignment(
            phase="ONE", lane_id="SL-0", work_unit_kind="lane_execute", owned_files=("src/one.py",)))

    assert lane["state"]["status"] == "blocked"
    for outcome in (child, lane):
        assert outcome["terminal_summary"]["terminal_status"] == "blocked"
        assert "is not trusted" in outcome["terminal_summary"]["terminal_blocker"]["blocker_summary"]


@pytest.mark.parametrize(
    ("reason", "text", "expected"),
    [
        ("agent_view_needs_input", "waiting for input", ("admin_approval", True)),
        ("agent_view_session_missing", "may still be running", ("admin_approval", True)),
        ("agent_view_failed", "terminal failed state", ("repeated_verification_failure", False)),
        ("agent_view_launch_failed", "not logged in", None),  # reported as an account problem instead
    ],
)
def test_only_a_launch_that_left_nothing_running_is_retried_without_a_person(reason, text, expected):
    result = LaunchResult(
        command=[], returncode=1, output=text, claude_route="claude_agent_view",
        claude_route_result={"artifacts": [{"kind": "claude_agent_view_lifecycle", "blocker_reason": reason}]},
    )
    blocker = runner._agent_view_blocker(result, "ONE")
    assert (blocker and (blocker["blocker_class"], blocker["human_required"])) == expected
    assert blocker is None or f"{text}." in blocker["blocker_summary"]
