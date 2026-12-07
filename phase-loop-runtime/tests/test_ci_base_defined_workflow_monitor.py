"""Offline tests for the Actions monitor using GitHub REST payloads."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ci" / "base_defined_workflow_monitor.py"
pytestmark = pytest.mark.skipif(not SCRIPT.is_file(), reason="monitor script not in this checkout")
REPO = "Consiliency/agent-harness"
SHA = "a" * 40
NOW = datetime.fromisoformat("2026-12-07T12:00:00Z")
SINCE = datetime.fromisoformat("2026-12-01T10:04:30.000-05:00")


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
    assert monitor.alerts(REPO, [pull], runs, {SHA: runs}, NOW, SINCE) == []


def test_unlinked_startup_failure_identifies_the_pull_once(monitor, pull, run):
    failed = dict(run, conclusion="startup_failure", pull_requests=[])
    assert monitor.alerts(REPO, [pull], [failed], {SHA: [failed]}, NOW, SINCE) == [
        f"{REPO}#101 at {SHA[:12]} has startup_failure on run 9001"
    ]


def test_a_cancelled_latest_run_leaves_the_head_without_a_verdict(monitor, pull, run):
    cancelled = dict(run, conclusion="cancelled")
    assert monitor.alerts(REPO, [pull], [cancelled], {SHA: [cancelled]}, NOW, SINCE) == [
        f"{REPO}#101 at {SHA[:12]} has cancelled on run 9001"
    ]


def test_report_latest_workflow_startup_failure_without_open_pulls(monitor, run):
    failed = dict(run, conclusion="startup_failure")
    assert monitor.alerts(REPO, [], [failed], {}, NOW, SINCE) == [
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
    assert monitor.alerts(REPO, [pull], [other], {SHA: [other]}, NOW, SINCE) == [
        f"{REPO}#101 at {SHA[:12]} has no pull_request_target run for its current head"
    ]


def test_an_unlinked_run_needs_a_unique_source_across_open_pulls(monitor, pull, run):
    unlinked = dict(run, pull_requests=[])
    assert monitor.alerts(REPO, [pull], [unlinked], {SHA: [unlinked]}, NOW, SINCE) == []
    stacked = dict(pull, number=102, base={"ref": "other"})
    assert monitor.alerts(REPO, [pull, stacked], [unlinked], {SHA: [unlinked]}, NOW, SINCE) == [
        f"{REPO}#101 at {SHA[:12]} has no pull_request_target run for its current head"
    ]


def test_recent_pull_update_gets_time_to_register_a_run(monitor, pull):
    recent_pull = dict(pull, updated_at="2026-12-07T11:55:00Z")
    assert monitor.alerts(REPO, [recent_pull], [], {}, NOW, SINCE) == []


def test_a_pull_untouched_since_the_workflow_was_added_is_not_reported_missing(monitor, pull):
    stale = dict(pull, created_at="2026-10-01T00:00:00Z", updated_at="2026-12-01T15:04:29Z")
    assert monitor.alerts(REPO, [stale], [], {}, NOW, SINCE) == []
    touched = dict(stale, updated_at="2026-12-01T15:04:30Z")
    assert monitor.alerts(REPO, [touched], [], {}, NOW, SINCE) == [
        f"{REPO}#101 at {SHA[:12]} has no pull_request_target run for its current head"
    ]


def test_the_list_covers_every_workflow_that_declares_pull_request_target(monitor):
    declared = {
        path.name
        for path in (ROOT / ".github" / "workflows").glob("*.y*ml")
        if re.search(r"^\s*pull_request_target\s*:", path.read_text(encoding="utf-8"), re.M)
    }
    assert set(monitor.WORKFLOWS) == declared


def _fixture_gh(pull, run, *, guard_has_run=True, guard_state="active", endpoints=None):
    endpoints = [] if endpoints is None else endpoints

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
        if not url.path.endswith("/runs"):
            assert query == {} and command[5:] == []
            state = guard_state if "per-build" in url.path else "active"
            return json.dumps({"state": state, "created_at": "2026-12-01T10:04:30.000-05:00"})
        assert query["event"] == ["pull_request_target"]
        if "head_sha" not in query:
            assert query["per_page"] == ["1"]
            assert command[5:] == []
            return json.dumps({"total_count": 1, "workflow_runs": [dict(run, head_sha="b" * 40)]})
        assert query == {"event": ["pull_request_target"], "head_sha": [SHA], "per_page": ["100"]}
        assert command[5:] == ["--paginate", "--slurp"]
        runs = [run] if guard_has_run or "claude-sdk-audit.yml" in url.path else []
        return json.dumps([{"workflow_runs": []}, {"workflow_runs": runs}])

    return fixture_response


@pytest.fixture
def cli(monitor, monkeypatch, tmp_path):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW.astimezone(tz)

    monkeypatch.setattr(monitor, "datetime", Clock)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    return SimpleNamespace(monitor=monitor, output=output, monkeypatch=monkeypatch)


@pytest.mark.parametrize("guard_has_run", [True, False])
def test_cli_paginates_and_checks_each_workflow_with_read_only_requests(
    cli, pull, run, guard_has_run, capsys,
):
    endpoints = []
    gh = _fixture_gh(pull, run, guard_has_run=guard_has_run, endpoints=endpoints)
    cli.monkeypatch.setattr(cli.monitor, "subprocess", SimpleNamespace(check_output=gh))
    assert cli.monitor.main() == (0 if guard_has_run else 1)
    assert len(endpoints) == 7
    alert = f"{REPO}#101 at {SHA[:12]} has no pull_request_target run for its current head"
    expected = "No base-defined workflow alerts." if guard_has_run else (
        f"::error title=per-build-vendor-gate-guard.yml::{alert}"
    )
    assert capsys.readouterr().out.splitlines() == [expected]
    written = cli.output.read_text().splitlines()
    assert written[1:-1] == ([""] if guard_has_run else [f"per-build-vendor-gate-guard.yml: {alert}"])


def test_cli_reports_a_disabled_workflow(cli, pull, run):
    gh = _fixture_gh(pull, run, guard_state="disabled_manually")
    cli.monkeypatch.setattr(cli.monitor, "subprocess", SimpleNamespace(check_output=gh))
    assert cli.monitor.main() == 1
    assert "per-build-vendor-gate-guard.yml: workflow state is disabled_manually" in (
        cli.output.read_text()
    )


def test_cli_fails_closed_on_an_api_error(cli):
    def broken(command, *, timeout):
        raise subprocess.CalledProcessError(1, command)

    cli.monkeypatch.setattr(cli.monitor, "subprocess", SimpleNamespace(check_output=broken))
    with pytest.raises(subprocess.CalledProcessError):
        cli.monitor.main()


class _Issues:
    """In-memory issues API behind `gh api` and `gh label create`."""

    def __init__(self, issues):
        self.issues = issues
        self.calls = []

    def check_output(self, command, *, input=None, text=None, timeout):
        assert command[:3] == ["gh", "api", "--method"] and timeout == 30
        method, path = command[3], urlsplit(command[4]).path
        body = json.loads(input) if input else None
        self.calls.append((method, path, body))
        if method == "GET":
            return json.dumps([i for i in self.issues if i["state"] == "open"])
        if method == "POST" and path.endswith("/issues"):
            self.issues.append(dict(body, number=7, state="open"))
        elif method == "PATCH":
            number = int(path.rsplit("/", 1)[1])
            next(i for i in self.issues if i["number"] == number).update(body)
        return "{}"

    def check_call(self, command, *, timeout):
        assert command[:3] == ["gh", "label", "create"]
        self.calls.append(("LABEL", command[3], None))
        return 0


@pytest.fixture
def issues_api(monitor, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("RUN_URL", "https://github.com/run/1")

    def install(issues, result, alerts=""):
        api = _Issues(issues)
        monkeypatch.setattr(monitor, "subprocess", api)
        monkeypatch.setenv("MONITOR_RESULT", result)
        monkeypatch.setenv("ALERTS", alerts)
        return api

    return install


def test_report_opens_one_issue_and_comments_only_when_alerts_change(monitor, issues_api):
    api = issues_api([], "failure", "x.yml: alert one")
    assert monitor.report() == 0
    assert [c[0] for c in api.calls] == ["GET", "LABEL", "POST"]
    assert api.issues[0]["labels"] == [monitor.ISSUE_LABEL]
    assert "x.yml: alert one" in api.issues[0]["body"]

    api = issues_api(api.issues, "failure", "x.yml: alert one")
    monitor.report()
    assert [c[0] for c in api.calls] == ["GET"]

    api = issues_api(api.issues, "failure", "x.yml: alert two")
    monitor.report()
    assert [c[0] for c in api.calls] == ["GET", "PATCH", "POST"]
    assert "alert two" in api.issues[0]["body"]


def test_report_a_crashed_monitor_still_opens_the_issue(monitor, issues_api):
    api = issues_api([], "failure", "")
    monitor.report()
    assert "ended `failure` before reporting" in api.issues[0]["body"]


def test_report_closes_the_issue_when_the_monitor_passes(monitor, issues_api):
    api = issues_api([{"number": 7, "state": "open", "body": ""}], "success")
    assert monitor.report() == 0
    assert [c[0] for c in api.calls] == ["GET", "POST", "PATCH"]
    assert api.issues[0]["state"] == "closed"
