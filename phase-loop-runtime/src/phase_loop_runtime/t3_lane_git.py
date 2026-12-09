"""Forced SSH command for an operator-owned T3 lane clone."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from .review_stage import host_git_env, trusted_host_executable
from .thin_openshell_runner import _MAX_PATCH_BYTES

BRANCH = re.compile(r"phase-loop-t3-[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _git(repo: Path, *args: str, fetch: bool = False, env=None) -> bytes:
    git = trusted_host_executable("git")
    environment = host_git_env(offline=not fetch) if env is None else env
    if fetch:
        environment["GIT_ALLOW_PROTOCOL"] = "https:ssh"
    return subprocess.run(
        [git, "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args],
        env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=20, check=True,
    ).stdout


def _safe_policy(settings: dict, project: str, instance: str) -> bool:
    # Native thread/settings/updated evidence from a supervised scratch turn.
    policy = settings.get("sandboxPolicy")
    return (
        settings.get("projectId") == project
        and settings.get("providerInstanceId") == instance
        and isinstance(policy, dict)
        and policy.get("type") == "workspaceWrite"
        and policy.get("networkAccess", False) is False
        and policy.get("writableRoots", []) == []
        and settings.get("approvalPolicy") == "on-request"
        and settings.get("approvalsReviewer") == "user"
    )


def _project_file_safe(config: bytes) -> bool:
    if len(config) > 64 * 1024:
        return False
    # T3 reads project files as JSONC. Refuse forms outside the strict JSON
    # subset so an unreadable configuration cannot pass this check.
    data = json.loads(config)
    return (
        isinstance(data, dict)
        and "worktreeLayout" not in data
        and "worktreeSparsePatternsPath" not in data
        and not data.get("scripts")
    )


def _prepare(repo: Path, base: str) -> None:
    try:
        _git(repo, "cat-file", "-e", f"{base}^{{commit}}")
    except subprocess.CalledProcessError:
        _git(repo, "fetch", "--no-tags", "--no-recurse-submodules", "origin", base, fetch=True)
        _git(repo, "cat-file", "-e", f"{base}^{{commit}}")

    # T3 reads the registered checkout as well as the selected commit.
    project_file = repo / "t3.json"
    if project_file.is_symlink():
        raise ValueError("lane project has an unsafe t3.json")
    if project_file.exists() and not _project_file_safe(project_file.read_bytes()):
        raise ValueError("lane project uses unsupported setup")
    entry = _git(repo, "ls-tree", base, "--", "t3.json")
    if entry and (
        not entry.startswith((b"100644 blob ", b"100755 blob "))
        or not _project_file_safe(_git(repo, "show", f"{base}:t3.json"))
    ):
        raise ValueError("lane base uses unsupported setup")
    if _git(repo, "ls-tree", base, "--", ".gitmodules"):
        raise ValueError("lane base has submodule setup")


def _worktree(repo: Path, branch: str) -> Path | None:
    selected = []
    for record in _git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        path, _, fields = record.partition(b"\0")
        if path.startswith(b"worktree ") and os.fsencode(f"branch refs/heads/{branch}") in fields.split(b"\0"):
            selected.append(Path(os.fsdecode(path.removeprefix(b"worktree "))))
    if not selected:
        return None
    path, = selected
    if not path.is_absolute() or path.resolve(strict=True) != path or path == repo:
        raise ValueError("invalid registered lane worktree")
    return path


def _export(repo: Path, worktree: Path, base: str) -> None:
    # Stage against a fresh index and config, away from the agent's Git state and
    # the project's filters. Read only trusted objects from the shared clone.
    with tempfile.TemporaryDirectory(prefix="t3-lane-git-") as temporary:
        scratch = Path(temporary)
        _git(scratch, "init", "--bare", "--template=")
        objects = _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
        environment = host_git_env(offline=True)
        environment["GIT_ALLOW_PROTOCOL"] = ""
        environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.fsdecode(objects.rstrip(b"\n"))
        args = (f"--git-dir={scratch}", f"--work-tree={worktree}")
        _git(worktree, *args, "read-tree", base, env=environment)
        _git(worktree, *args, "add", "-A", env=environment)
        # The caller independently caps and validates what it applies.
        git = trusted_host_executable("git")
        with subprocess.Popen(
            [git, "-C", str(worktree), *args, "diff", "--cached", "--binary",
             "--no-ext-diff", "--no-textconv", "--no-renames", base, "--"],
            env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process:
            try:
                patch = process.stdout.read(_MAX_PATCH_BYTES + 1)
                if len(patch) > _MAX_PATCH_BYTES or process.wait(timeout=20):
                    raise ValueError("lane patch export failed")
            finally:
                if process.poll() is None:
                    process.kill()
        sys.stdout.buffer.write(patch)


def _room() -> bool:
    # The first supported helper host is Linux.
    available = next(
        int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemAvailable:")
    )
    return available >= 6 * 1024 * 1024 and os.getloadavg()[0] < len(os.sched_getaffinity(0))


def _run(repo: Path, state: Path, qualification: Path, cap: int, command: str) -> None:
    verb, branch, base, *args = shlex.split(command)
    if not BRANCH.fullmatch(branch) or not SHA.fullmatch(base):
        raise ValueError("invalid lane branch or SHA")
    if not state.is_absolute() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise ValueError("lane state directory is not private")
    if state.resolve(strict=True) != state:
        raise ValueError("invalid lane state path")
    marker = state / branch
    if verb == "prepare":
        project, instance, requested_cap = args
        if int(requested_cap) != cap or cap < 1:
            raise ValueError("target lane cap mismatch")
        if not _safe_policy(json.loads(qualification.read_bytes()), project, instance):
            raise ValueError("effective Codex turn policy has not been qualified")
        with (state / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not _room() or sum(bool(BRANCH.fullmatch(path.name)) for path in state.iterdir()) >= cap:
                raise ValueError("target has no lane slots")
            if _worktree(repo, branch) is not None:
                raise ValueError("lane branch already has a worktree")
            _prepare(repo, base)
            with marker.open("x") as reserved:
                reserved.write(base)
        print(repo)
        return

    if marker.read_text() != base:
        raise ValueError("lane reservation does not match base")
    worktree = _worktree(repo, branch)
    if verb == "verify":
        expected, = args
        if (worktree is None or str(worktree) != expected
                or _git(worktree, "rev-parse", "HEAD").strip() != base.encode()
                or _git(worktree, "status", "--porcelain", "--untracked-files=all")):
            raise ValueError("lane worktree does not match its clean base")
    elif verb == "export" and not args and worktree is not None:
        _export(repo, worktree, base)
    elif verb == "release" and not args:
        if worktree is not None:
            _git(repo, "worktree", "remove", "--force", str(worktree))
        if _git(repo, "for-each-ref", "--format=%(refname)", f"refs/heads/{branch}").strip():
            _git(repo, "branch", "-D", "--", branch)
        marker.unlink()
    else:
        raise ValueError("invalid lane command")


def main() -> int:
    try:
        repo, state, qualification, cap = sys.argv[1:]
        _run(Path(repo).resolve(strict=True), Path(state), Path(qualification), int(cap),
             os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    except (OSError, ValueError, subprocess.SubprocessError, StopIteration):
        print("T3 lane Git helper refused or failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
