"""Report missing or failed-to-start pull_request_target runs in GitHub Actions."""

from __future__ import annotations

import json
import os
import subprocess
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

WORKFLOWS = ("claude-sdk-audit.yml", "per-build-vendor-gate-guard.yml")
EVENT = "pull_request_target"
REQUIRED_BASE = "main"
RUN_GRACE = timedelta(minutes=10)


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
) -> list[str]:
    """Evaluate one workflow using REST API payloads."""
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
            if now - datetime.fromisoformat(pull["updated_at"]) >= RUN_GRACE:
                messages.append(f"{pr} has no {EVENT} run for its current head")
        elif latest["conclusion"] == "startup_failure":
            messages.append(f"{pr} has startup_failure on run {latest['id']}")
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


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    now = datetime.now(UTC)
    pages = _get(f"repos/{repo}/pulls", paginate=True, state="open", per_page=100)
    pulls = [pull for page in pages for pull in page]
    heads = {pull["head"]["sha"] for pull in pulls if pull["base"]["ref"] == REQUIRED_BASE}
    failed = False
    for workflow in WORKFLOWS:
        endpoint = f"repos/{repo}/actions/workflows/{workflow}/runs"
        recent = _get(endpoint, event=EVENT, per_page=1)["workflow_runs"]
        runs_by_head = {}
        for sha in sorted(heads):
            pages = _get(endpoint, paginate=True, event=EVENT, head_sha=sha, per_page=100)
            runs_by_head[sha] = [run for page in pages for run in page["workflow_runs"]]
        for message in alerts(repo, pulls, recent, runs_by_head, now):
            print(f"::error title={workflow}::{message}")
            failed = True
    if not failed:
        print("No base-defined workflow alerts.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
