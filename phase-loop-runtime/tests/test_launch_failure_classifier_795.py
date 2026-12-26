"""agent-harness#795: a failed launch is an account problem only on positive evidence."""
from __future__ import annotations

import itertools
import json
import re
import shlex
from unittest.mock import patch

import pytest

from phase_loop_runtime.cli import main as cli_main
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.reconcile import reconcile
from phase_loop_runtime.runner import _executor_launch_failure_blocker, run_loop
from phase_loop_runtime.state import load_state
from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

_CODEX_USAGE_EVENT = json.dumps({
    "type": "turn.completed",
    "usage": {"input_tokens": 25967, "cached_input_tokens": 0, "output_tokens": 12},
})


@pytest.mark.parametrize("output", [
    "",
    "Killed",
    _CODEX_USAGE_EVENT,
    '{"type":"rate_limit_event","rate_limit_info":{"status":"allowed","isUsingOverage":false}}',
    "error: unexpected argument '--foo' found\n\nUsage: codex exec [OPTIONS] [PROMPT]",
    "Author: panel",
    "repository authority refused",
    "FAILED tests/test_accounting.py::test_total - AssertionError",
    "FAILED tests/test_limits.py::test_quota_exceeded - AssertionError",
    "FAILED tests/test_api.py: returns 401 for unauthenticated requests",
    "RESOURCE_EXHAUSTED: Received message larger than max (5000000 vs. 4194304)",
    "blocker_class: one of missing_secret, account_or_billing_setup, admin_approval",
    "logged in using ChatGPT",
])
def test_unrelated_failure_output_is_not_an_account_problem(output):
    assert _executor_launch_failure_blocker("codex", "RUNNER", output, returncode=1) is None


@pytest.mark.parametrize("output", [
    # login and authentication
    "Error: not logged in; please login",
    "Not signed in. Run `grok login`.",
    "Invalid API key · Please run /login",
    "Gemini CLI auth error: please log in to continue.",
    "Please set an Auth method in your settings.json",
    "ProviderAuthError: missing key",
    "unexpected status 401 Unauthorized: Missing bearer or basic authentication in header",
    "Your access token could not be refreshed. Please log out and sign in again.",
    "OAuth token has expired",
    "You are not logged into Antigravity.",
    "Error: authentication timed out.",
    "Verify your account to continue using Antigravity.",
    "Please verify your account in your browser to continue:",
    'oauth2: "invalid_grant" "Bad Request"',
    "code: 401 Unauthenticated",
    "OAuth authentication is currently not allowed for this organization",
    "oauth token does not meet scope requirement",
    # quota, rate and usage limits
    "STOP_REASON_QUOTA_EXHAUSTED",
    "MODEL_QUOTA_EXHAUSTED",
    "code: 429, RESOURCE_EXHAUSTED",
    "You've hit your usage limit. Try again at 5pm.",
    '{"type":"turn.failed","error":{"message":"The usage limit has been reached"}}',
    "You've reached your Fable limit.",
    "You've hit the rate limit for your plan.",
    "You hit your spend cap",
    "Quota exceeded. Check your plan and billing details.",
    "exceeded retry limit, last status: 429 Too Many Requests",
    "You're out of extra usage. Add more at claude.ai/settings/usage and keep going.",
    # billing and subscription
    '{"error":{"type":"billing_error"}}',
    "Credit balance is too low",
    "subscription required for this account\n",
    # a phrase after an escaped newline, and one beside ordinary usage events
    r'{"type":"error","message":"request failed\nNot logged in"}',
    _CODEX_USAGE_EVENT + "\nError: You've hit your usage limit.",
])
def test_real_account_failure_is_still_an_account_problem(output):
    blocker = _executor_launch_failure_blocker("codex", "RUNNER", output, returncode=1)
    assert blocker is not None
    assert blocker["blocker_class"] == "account_or_billing_setup"


@pytest.mark.parametrize("returncode, name", [(-9, "SIGKILL"), (-15, "SIGTERM"), (-250, "signal 250")])
@pytest.mark.parametrize("output", ["", _CODEX_USAGE_EVENT, "please log in"])
def test_signal_death_names_the_signal(returncode, name, output):
    blocker = _executor_launch_failure_blocker("codex", "RUNNER", output, returncode=returncode)
    assert blocker is not None
    assert blocker["blocker_class"] == "repeated_verification_failure"
    assert blocker["human_required"] is False
    assert name in blocker["blocker_summary"]
    assert str(returncode) in blocker["blocker_summary"]


def test_run_loop_reports_a_terminated_child_by_its_signal(tmp_path):
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    write_phase_plan(repo, "RUNNER", roadmap)
    with patch(
        "phase_loop_runtime.runner.run_auth_preflight",
        return_value=type("Preflight", (), {"ok": True, "metadata": {"probes": []}})(),
    ), patch(
        "phase_loop_runtime.runner.launch_with_spec",
        return_value=LaunchResult(
            command=["codex", "exec"], returncode=-15, output=_CODEX_USAGE_EVENT, executor="codex",
        ),
    ):
        snapshot, _ = run_loop(repo, roadmap, phase="RUNNER", executor="codex")
    assert snapshot.phases["RUNNER"] == "blocked"
    blocker = read_events(repo)[-1]["blocker"]
    assert blocker["blocker_class"] == "repeated_verification_failure"
    assert "SIGTERM" in blocker["blocker_summary"]
    # The next run repairs a phase that has a plan, so it needs no reopen.
    assert "reopen" not in blocker["blocker_summary"]


@pytest.fixture
def killed_launches(tmp_path, monkeypatch, request):
    """A repository where the planning launch is always killed; `launched` lists every launch.
    With a true `left_behind` parameter the launch also leaves an untracked file."""
    left_behind = "left_behind" in request.fixturenames and request.getfixturevalue("left_behind")
    repo = make_repo(tmp_path)
    commit_fixture_paths(repo, "ignore the run state", _ignore_run_state(repo))
    # Two events of one phase in the same second count as one, so every event gets its own.
    ticks = itertools.count()
    for module in ("runner", "cli"):
        monkeypatch.setattr(
            f"phase_loop_runtime.{module}.utc_now",
            lambda: "2026-01-01T{:02}:{:02}:{:02}Z".format(*(lambda n: (n // 3600, n // 60 % 60, n % 60))(next(ticks))),
        )
    launched = []

    def killed(spec, **_kwargs):
        launched.append(spec)
        if left_behind:
            (repo / "notes.txt").write_text("half a plan\n", encoding="utf-8")
        return LaunchResult(command=["codex", "exec"], returncode=-9, output="", executor="codex")

    monkeypatch.setattr("phase_loop_runtime.runner.launch_with_spec", killed)
    monkeypatch.setattr(
        "phase_loop_runtime.runner.run_auth_preflight",
        lambda *_a, **_k: type("Preflight", (), {"ok": True, "metadata": {"probes": []}})(),
    )
    return repo, launched


def _run_contract(repo, roadmap) -> str:
    run_loop(repo, roadmap, phase="CONTRACT", executor="codex")
    return read_events(repo)[-1]["blocker"]["blocker_summary"]


def _printed_reopen(summary) -> str:
    [command] = re.findall(r"`phase-loop (reopen [^`]*)`", summary)
    return command


@pytest.mark.parametrize("left_behind", [False, True], ids=["clean", "dirty"])
def test_a_killed_planning_launch_names_the_command_that_clears_it(killed_launches, capsys, left_behind):
    repo, launched = killed_launches
    roadmap = repo / "specs" / "phase-plans-v1.md"

    first = _run_contract(repo, roadmap)
    assert "SIGKILL" in first
    second = _run_contract(repo, roadmap)  # refuses to repair a phase without a plan
    assert len(launched) == 1
    assert "Repair launch skipped" in second
    for summary in (first, second):
        assert _printed_reopen(summary) == (
            'reopen --roadmap specs/phase-plans-v1.md --phase CONTRACT --reason "<why>"'
        )
        assert "commit or stash those files first, or add `--allow-dirty`" in summary

    command = shlex.split(_printed_reopen(second))
    code = cli_main([*command, "--repo", str(repo)])
    if left_behind:
        assert code == 2
        assert "--allow-dirty" in capsys.readouterr().err
        code = cli_main([*command, "--allow-dirty", "--repo", str(repo)])
    assert code == 0
    _run_contract(repo, roadmap)
    assert len(launched) == 2  # planned again


@pytest.mark.parametrize("name", ["phase-plans-v2.md", "phase-plans-v2 it's $HOME; a draft.md"])
def test_the_printed_reopen_acts_on_its_own_roadmap(killed_launches, name):
    """Another roadmap with a phase of the same name ran last; the command must not reopen that one."""
    repo, launched = killed_launches
    other = repo / "specs" / "phase-plans-v1.md"
    roadmap = repo / "specs" / name
    roadmap.write_text(other.read_text(encoding="utf-8"), encoding="utf-8")
    commit_fixture_paths(repo, "add a second roadmap", roadmap)

    command = shlex.split(_printed_reopen(_run_contract(repo, roadmap)))
    assert command[:3] == ["reopen", "--roadmap", f"specs/{name}"]
    _run_contract(repo, other)
    assert load_state(repo).roadmap == str(other)

    assert cli_main([*command, "--repo", str(repo)]) == 0
    assert reconcile(repo, roadmap, read_only=True).phases["CONTRACT"] != "blocked"
    assert reconcile(repo, other, read_only=True).phases["CONTRACT"] == "blocked"
    _run_contract(repo, roadmap)
    assert len(launched) == 3  # one for each roadmap, then this phase planned again


def _ignore_run_state(repo):
    ignore = repo / ".gitignore"
    ignore.write_text(".phase-loop/\n", encoding="utf-8")
    return ignore
