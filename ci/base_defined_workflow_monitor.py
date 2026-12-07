"""Report missing or failed-to-start pull_request_target runs in GitHub Actions.

`monitor` (the default) is read-only and exits 1 on any alert or API error. `report` runs in
a separate job with `issues: write` only and mirrors the monitor's result into one labelled
issue, like ci/main-red.sh: alerts open or update it, a clean run closes it.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

# Base-defined workflows to watch. Adding one is a one-line change; the drift test keeps this
# list equal to the workflows that declare `pull_request_target`.
WORKFLOWS = ("claude-sdk-audit.yml", "per-build-vendor-gate-guard.yml")
EVENT = "pull_request_target"
REQUIRED_BASE = "main"
RUN_GRACE = timedelta(minutes=10)
# Latest run for the current head that produced no verdict on the pull request.
NO_VERDICT = ("startup_failure", "cancelled")
ISSUE_LABEL = "base-defined-guard-silent"
ISSUE_TITLE = "Base-defined pull_request_target guard is silent"


def _head(pull: dict) -> tuple[str, str, int | None]:
    head = pull["head"]
    return (head["sha"], head["ref"], (head["repo"] or {}).get("id"))


def _matches(run: dict, pull: dict, head_count: int) -> bool:
    sha, branch, repository = _head(pull)
    if run["head_sha"] != sha or run["created_at"] < pull["created_at"]:
        return False
    if run["pull_requests"]:
        return any(
            link["number"] == pull["number"] and link["base"]["ref"] == pull["base"]["ref"]
            for link in run["pull_requests"]
        )
    # GitHub can omit PR associations, including for runs that fail at startup.
    run_repository = (run["head_repository"] or {}).get("id")
    return head_count == 1 and repository is not None and (
        run["head_branch"], run_repository
    ) == (branch, repository)


def _latest(runs: Iterable[dict]) -> dict | None:
    return max(
        (run for run in runs if run["event"] == EVENT),
        key=lambda run: run["run_number"],
        default=None,
    )


def alerts(
    repo: str,
    pulls: list[dict],
    recent: list[dict],
    runs_by_head: dict[str, list[dict]],
    now: datetime,
    since: datetime,
) -> list[str]:
    """Evaluate one workflow using REST API payloads.

    `since` is when the workflow was registered: a pull request not updated since then
    cannot have a run, so a missing run is not reported for it.
    """
    messages = []
    reported = set()
    # Include PRs targeting other branches when deciding if an unlinked run is ambiguous.
    head_counts = Counter(map(_head, pulls))
    for pull in pulls:
        if pull["base"]["ref"] != REQUIRED_BASE:
            continue
        head = _head(pull)
        sha = head[0]
        latest = _latest(
            run for run in runs_by_head.get(sha, ()) if _matches(run, pull, head_counts[head])
        )
        pr = f"{repo}#{pull['number']} at {sha[:12]}"
        if latest is None:
            updated = datetime.fromisoformat(pull["updated_at"])
            if updated >= since and now - updated >= RUN_GRACE:
                messages.append(f"{pr} has no {EVENT} run for its current head")
        elif latest["conclusion"] in NO_VERDICT:
            messages.append(f"{pr} has {latest['conclusion']} on run {latest['id']}")
            reported.add(latest["id"])

    newest = _latest(recent)
    if newest and newest["conclusion"] == "startup_failure" and newest["id"] not in reported:
        messages.append(f"Latest {EVENT} run {newest['id']} has startup_failure")
    return messages


def _get(endpoint: str, *, paginate: bool = False, **query):
    command = ["gh", "api", "--method", "GET", f"{endpoint}?{urlencode(query)}"]
    if paginate:
        command.extend(("--paginate", "--slurp"))
    return json.loads(subprocess.check_output(command, timeout=30))


def _write_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    delimiter = f"EOF_{secrets.token_hex(16)}"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    now = datetime.now(UTC)
    pages = _get(f"repos/{repo}/pulls", paginate=True, state="open", per_page=100)
    pulls = [pull for page in pages for pull in page]
    heads = {pull["head"]["sha"] for pull in pulls if pull["base"]["ref"] == REQUIRED_BASE}
    found = []
    for workflow in WORKFLOWS:
        endpoint = f"repos/{repo}/actions/workflows/{workflow}"
        meta = _get(endpoint)
        if meta["state"] != "active":
            found.append(f"{workflow}: workflow state is {meta['state']}")
        since = datetime.fromisoformat(meta["created_at"])
        recent = _get(f"{endpoint}/runs", event=EVENT, per_page=1)["workflow_runs"]
        runs_by_head = {}
        for sha in sorted(heads):
            pages = _get(f"{endpoint}/runs", paginate=True, event=EVENT, head_sha=sha, per_page=100)
            runs_by_head[sha] = [run for page in pages for run in page["workflow_runs"]]
        found.extend(
            f"{workflow}: {message}"
            for message in alerts(repo, pulls, recent, runs_by_head, now, since)
        )
    for message in found:
        workflow, _, text = message.partition(": ")
        print(f"::error title={workflow}::{text}")
    _write_output("alerts", "\n".join(found))
    if not found:
        print("No base-defined workflow alerts.")
    return int(bool(found))


def _gh(*args: str, body: dict | None = None) -> dict | list:
    command = ["gh", "api", *args]
    data = None
    if body is not None:
        command.extend(("--input", "-"))
        data = json.dumps(body)
    return json.loads(subprocess.check_output(command, input=data, text=True, timeout=30) or "null")


def report() -> int:
    """Mirror the monitor job's result into one labelled issue."""
    repo = os.environ["GITHUB_REPOSITORY"]
    result = os.environ["MONITOR_RESULT"]
    run_url = os.environ["RUN_URL"]
    open_issues = _gh(
        "--method", "GET",
        f"repos/{repo}/issues?{urlencode({'labels': ISSUE_LABEL, 'state': 'open'})}",
    )
    if result == "success":
        for issue in open_issues:
            _gh("--method", "POST", f"repos/{repo}/issues/{issue['number']}/comments",
                body={"body": f"Cleared by {run_url}."})
            _gh("--method", "PATCH", f"repos/{repo}/issues/{issue['number']}",
                body={"state": "closed", "state_reason": "completed"})
        return 0
    found = os.environ.get("ALERTS", "").strip() or (
        f"The monitor job ended `{result}` before reporting; read the run log."
    )
    stamp = f"<!-- base-defined-monitor: {hashlib.sha256(found.encode()).hexdigest()} -->"
    text = (
        "A base-defined `pull_request_target` workflow is not reporting "
        "(Consiliency/agent-harness#2557).\n\n"
        f"```\n{found}\n```\n\nLatest run: {run_url}\n\n{stamp}"
    )
    if not open_issues:
        subprocess.check_call(
            ["gh", "label", "create", ISSUE_LABEL, "--repo", repo, "--force",
             "--color", "B60205", "--description", "Base-defined workflow monitor alert"],
            timeout=30,
        )
        _gh("--method", "POST", f"repos/{repo}/issues",
            body={"title": ISSUE_TITLE, "body": text, "labels": [ISSUE_LABEL]})
        return 0
    issue = min(open_issues, key=lambda item: item["number"])
    if stamp not in (issue.get("body") or ""):
        _gh("--method", "PATCH", f"repos/{repo}/issues/{issue['number']}", body={"body": text})
        _gh("--method", "POST", f"repos/{repo}/issues/{issue['number']}/comments",
            body={"body": f"Alerts changed in {run_url}."})
    return 0


if __name__ == "__main__":
    raise SystemExit(report() if sys.argv[1:] == ["report"] else main())
