"""Offline tests for the Actions monitor using GitHub REST payloads."""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ci" / "base_defined_workflow_monitor.py"
pytestmark = pytest.mark.skipif(not SCRIPT.is_file(), reason="monitor script not in this checkout")
REPO = "Consiliency/agent-harness"
SHA = "a" * 40
NOW = datetime.fromisoformat("2026-12-07T12:00:00Z")


@pytest.fixture
def monitor():
    spec = importlib.util.spec_from_file_location("base_defined_workflow_monitor", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pull():
    return {
        "number": 101,
        "created_at": "2026-12-07T10:00:00Z",
        "updated_at": "2026-12-07T11:00:00Z",
        "head": {"sha": SHA, "ref": "feature", "repo": {"id": 20}},
        "base": {"ref": "main"},
    }


@pytest.fixture
def run():
    return {
        "id": 9001,
        "run_number": 43,
        "event": "pull_request_target",
        "head_sha": SHA,
        "head_branch": "feature",
        "head_repository": {"id": 20},
        "created_at": "2026-12-07T11:01:00Z",
        "pull_requests": [{"number": 101, "base": {"ref": "main"}}],
        "status": "completed",
        "conclusion": "success",
    }


@pytest.mark.parametrize("conclusion", ["success", "failure", None])
def test_a_newer_run_supersedes_startup_failure(monitor, pull, run, conclusion):
    older = dict(run, id=9000, run_number=42, conclusion="startup_failure")
    newer = dict(run, conclusion=conclusion, status="queued" if conclusion is None else "completed")
    runs = [newer, older]
    assert monitor.alerts(REPO, [pull], runs, {SHA: runs}, NOW) == []


def test_unlinked_startup_failure_identifies_the_pull_once(monitor, pull, run):
    failed = dict(run, conclusion="startup_failure", pull_requests=[])
    assert monitor.alerts(REPO, [pull], [failed], {SHA: [failed]}, NOW) == [
        f"{REPO}#101 at {SHA[:12]} has startup_failure on run 9001"
    ]


def test_report_latest_workflow_startup_failure_without_open_pulls(monitor, run):
    failed = dict(run, conclusion="startup_failure")
    assert monitor.alerts(REPO, [], [failed], {}, NOW) == [
        "Latest pull_request_target run 9001 has startup_failure"
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"head_sha": "b" * 40},
        {"event": "workflow_dispatch"},
        {"pull_requests": [{"number": 102, "base": {"ref": "main"}}]},
        {"pull_requests": [{"number": 101, "base": {"ref": "other"}}]},
        {"pull_requests": [], "head_branch": "other"},
        {"pull_requests": [], "head_repository": {"id": 21}},
        {"pull_requests": [], "created_at": "2026-12-07T09:00:00Z"},
    ],
)
def test_an_unrelated_run_does_not_cover_the_current_head(monitor, pull, run, changes):
    other = dict(run, **changes)
    assert monitor.alerts(REPO, [pull], [other], {SHA: [other]}, NOW) == [
        f"{REPO}#101 at {SHA[:12]} has no pull_request_target run for its current head"
    ]


def test_an_unlinked_run_needs_a_unique_source_across_open_pulls(monitor, pull, run):
    unlinked = dict(run, pull_requests=[])
    assert monitor.alerts(REPO, [pull], [unlinked], {SHA: [unlinked]}, NOW) == []
    stacked = dict(pull, number=102, base={"ref": "other"})
    assert monitor.alerts(REPO, [pull, stacked], [unlinked], {SHA: [unlinked]}, NOW) == [
        f"{REPO}#101 at {SHA[:12]} has no pull_request_target run for its current head"
    ]


def test_recent_pull_update_gets_time_to_register_a_run(monitor, pull):
    recent_pull = dict(pull, updated_at="2026-12-07T11:55:00Z")
    assert monitor.alerts(REPO, [recent_pull], [], {}, NOW) == []


@pytest.mark.parametrize("guard_has_run", [True, False])
def test_cli_paginates_and_checks_each_workflow_with_read_only_requests(
    monitor, pull, run, guard_has_run, monkeypatch, capsys,
):
    endpoints = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW.astimezone(tz)

    def fixture_response(command, *, timeout):
        assert timeout == 30
        assert command[:4] == ["gh", "api", "--method", "GET"]
        url = urlsplit(command[4])
        query = parse_qs(url.query)
        endpoints.append((url.path, query))
        if url.path == f"repos/{REPO}/pulls":
            assert query == {"state": ["open"], "per_page": ["100"]}
            assert command[5:] == ["--paginate", "--slurp"]
            return json.dumps([[], [pull]])
        assert query["event"] == ["pull_request_target"]
        if "head_sha" not in query:
            assert query["per_page"] == ["1"]
            assert command[5:] == []
            return json.dumps({"total_count": 1, "workflow_runs": [dict(run, head_sha="b" * 40)]})
        assert query == {"event": ["pull_request_target"], "head_sha": [SHA], "per_page": ["100"]}
        assert command[5:] == ["--paginate", "--slurp"]
        runs = [run] if guard_has_run or "claude-sdk-audit.yml" in url.path else []
        return json.dumps([{"workflow_runs": []}, {"workflow_runs": runs}])

    monkeypatch.setattr(monitor, "datetime", Clock)
    monkeypatch.setattr(monitor, "subprocess", SimpleNamespace(check_output=fixture_response))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    assert monitor.main() == (0 if guard_has_run else 1)
    assert len(endpoints) == 5
    expected = "No base-defined workflow alerts." if guard_has_run else (
        "::error title=per-build-vendor-gate-guard.yml::"
        f"{REPO}#101 at {SHA[:12]} has no pull_request_target run for its current head"
    )
    assert capsys.readouterr().out.splitlines() == [expected]
