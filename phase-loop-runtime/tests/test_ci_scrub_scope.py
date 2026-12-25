"""Which commits the required gitleaks check scans (agent-harness#1014).

The scan step runs here for real in throwaway repositories. Only `docker` is
replaced: the stand-in picks commits the way gitleaks v8.21.2 does
(sources/git.go, NewGitLogCmd) and looks for a harmless marker, so these tests
cover the choice of commits and not gitleaks' own rules.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "scrub.yml"

pytestmark = pytest.mark.skipif(
    not WORKFLOW_PATH.is_file(),
    reason="repo-only scrub workflow absent from standalone-from-wheel layout",
)

MARKER = "synthetic-marker-1014"

FAKE_DOCKER = f"""#!{sys.executable} -I
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["DOCKER_CALLS"], "a") as calls:
    calls.write(json.dumps(args) + "\\n")
opts = [a.split("=", 1)[1] for a in args if a.startswith("--log-opts=")]
selection = opts[-1].split(" ") if opts and opts[-1] else ["--full-history", "--all"]
log = subprocess.run(
    ["git", "-C", os.environ["GITHUB_WORKSPACE"], "log", "-p", "-U0", *selection],
    capture_output=True, text=True,
)
sys.exit(1 if log.returncode or log.stderr or "{MARKER}" in log.stdout else 0)
"""


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


def _scan_step() -> dict:
    steps = _workflow()["jobs"]["gitleaks"]["steps"]
    scans = [step for step in steps if "docker run" in step.get("run", "")]
    assert len(scans) == 1
    return scans[0]


def _full_scan(workspace: Path) -> list[str]:
    return [
        "run", "--rm", "-v", f"{workspace}:/repo",
        "ghcr.io/gitleaks/gitleaks:v8.21.2",
        "git", "/repo", "--config", "/repo/.gitleaks.toml",
        "--no-banner", "--redact", "--exit-code", "1",
    ]


class Checkout:
    """main, a pull request branch, its merge candidate, and an unrelated branch."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "repo"
        self.path.mkdir()
        self.calls = root / "docker-calls"
        shim = root / "bin"
        shim.mkdir()
        docker = shim / "docker"
        docker.write_text(FAKE_DOCKER, encoding="utf-8")
        docker.chmod(0o755)
        self.env = {
            "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(root),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "DOCKER_CALLS": str(self.calls),
        }
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.path, env=self.env, check=True,
            capture_output=True, text=True, timeout=60,
        ).stdout.strip()

    def commit(self, name: str, *, marked: bool = False) -> str:
        (self.path / name).write_text(MARKER if marked else "clean", encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def build(self, marked: str = "") -> "Checkout":
        self.commit("base", marked=marked == "base")
        self.git("switch", "-q", "-c", "unrelated")
        self.unrelated = self.commit("unrelated", marked=marked == "unrelated")
        self.git("switch", "-q", "-c", "feature", "main")
        self.commit("feature-1", marked=marked == "feature")
        self.git("rm", "-q", "feature-1")
        self.git("commit", "-q", "-m", "remove feature-1")
        self.head = self.commit("feature-2")
        self.git("switch", "-q", "main")
        self.commit("main-2")
        self.git("switch", "-q", "--detach")
        self.git("merge", "-q", "--no-ff", "-m", "candidate", "feature")
        self.candidate = self.git("rev-parse", "HEAD")
        return self

    def scan(self, event: str = "pull_request", **overrides: str) -> subprocess.CompletedProcess:
        env = {
            **self.env,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_WORKSPACE": str(self.path),
            "GITHUB_SHA": getattr(self, "candidate", "0" * 40),
            # GitHub renders the expression as an empty string on a push.
            "PR_HEAD_SHA": getattr(self, "head", "") if event == "pull_request" else "",
            **overrides,
        }
        script = self.root / "step.sh"
        script.write_text(_scan_step()["run"], encoding="utf-8")
        return subprocess.run(
            [shutil.which("bash"), "-e", str(script)], cwd=self.path, env=env,
            capture_output=True, text=True, timeout=60,
        )

    def docker_calls(self) -> list[list[str]]:
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def test_the_check_always_runs_on_the_whole_history() -> None:
    workflow = _workflow()
    # PyYAML reads the bare key `on` as True.
    triggers = workflow[True]
    assert triggers["push"] == {"branches": ["main"]}
    assert "pull_request" in triggers and not triggers["pull_request"]
    assert triggers["schedule"] == [{"cron": "41 * * * *"}]

    job = workflow["jobs"]["gitleaks"]
    step = _scan_step()
    for part in (job, step):
        assert "if" not in part
        assert "continue-on-error" not in part
    assert "shell" not in step
    assert step["env"] == {"PR_HEAD_SHA": "${{ github.event.pull_request.head.sha }}"}

    checkouts = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
    assert [s["with"] for s in checkouts] == [{"fetch-depth": 0}]


@pytest.mark.parametrize("event", ["push", "schedule"])
@pytest.mark.parametrize(("marked", "code"), [("", 0), ("unrelated", 1), ("base", 1)])
def test_other_events_scan_every_fetched_ref(
    checkout: Checkout, marked: str, code: int, event: str
) -> None:
    result = checkout.build(marked).scan(event)

    assert result.returncode == code, result.stderr
    assert checkout.docker_calls() == [_full_scan(checkout.path)]
    count = checkout.git("rev-list", "--count", "--all")
    assert result.stdout.splitlines() == [
        f"gitleaks scope: event={event} range='--full-history --all' commits={count}"
    ]


@pytest.mark.parametrize(
    ("marked", "code"), [("", 0), ("unrelated", 0), ("feature", 1), ("base", 1)]
)
def test_a_pull_request_scans_its_candidates_ancestry(
    checkout: Checkout, marked: str, code: int
) -> None:
    result = checkout.build(marked).scan()

    assert result.returncode == code, result.stderr
    selection = f"--full-history {checkout.candidate}"
    assert checkout.docker_calls() == [
        [*_full_scan(checkout.path), f"--log-opts={selection}"]
    ]
    count = checkout.git("rev-list", "--count", checkout.candidate)
    assert result.stdout.splitlines() == [
        f"gitleaks scope: event=pull_request range='{selection}' commits={count}"
    ]


def _refused(checkout: Checkout, result: subprocess.CompletedProcess) -> bool:
    return result.returncode != 0 and checkout.docker_calls() == []


def test_a_pull_request_is_refused_when_its_range_is_unknown(checkout: Checkout) -> None:
    checkout.build()
    outside = checkout.unrelated
    assert _refused(checkout, checkout.scan(GITHUB_SHA=outside))
    assert _refused(checkout, checkout.scan(GITHUB_SHA=""))
    assert _refused(checkout, checkout.scan(PR_HEAD_SHA=outside))
    assert _refused(checkout, checkout.scan(PR_HEAD_SHA="0" * 40))
    assert _refused(checkout, checkout.scan(PR_HEAD_SHA=""))
    assert _refused(checkout, checkout.scan(""))


def test_a_shallow_pull_request_checkout_is_refused(checkout: Checkout) -> None:
    checkout.build()
    (checkout.path / ".git" / "shallow").write_text(checkout.head + "\n", encoding="utf-8")
    assert checkout.git("rev-parse", "--is-shallow-repository") == "true"
    result = checkout.scan()
    assert _refused(checkout, result)
    assert "shallow" in result.stdout


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_an_empty_range_is_refused(checkout: Checkout, event: str) -> None:
    assert _refused(checkout, checkout.scan(event, PR_HEAD_SHA="0" * 40))
