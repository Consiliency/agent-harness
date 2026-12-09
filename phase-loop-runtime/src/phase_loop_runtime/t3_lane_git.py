"""Forced SSH command for an operator-owned T3 lane clone."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import BinaryIO

try:
    import fcntl
except ImportError:  # native Windows: this forced command is POSIX-only and fails closed there
    fcntl = None

from .openshell_artifacts import Bound, run_process
from .review_stage import host_git, host_git_env
from .t3_lane_bundle import BASE_UNAVAILABLE_EXIT, MAX_BASE_BUNDLE_BYTES, SHA, BaseUnavailable, isolated_git
from .thin_openshell_runner import _MAX_PATCH_BYTES

BRANCH = re.compile(r"phase-loop-t3-[0-9a-f]{32}")


def _git(repo: Path, *args: str) -> bytes:
    return host_git(repo, *args, offline=True, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=20, check=True).stdout


def _has_commit(repo: Path, sha: str) -> bool:
    try:
        return _git(repo, "rev-parse", "--verify", f"{sha}^{{commit}}").strip() == sha.encode("ascii")
    except subprocess.CalledProcessError:
        return False


def _receive_bundle(stream: BinaryIO, path: Path) -> None:
    remaining = MAX_BASE_BUNDLE_BYTES
    with path.open("xb") as output:
        while chunk := stream.read(min(65536, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("assigned base bundle exceeds 64 MiB")
            output.write(chunk)


def _import_bundle(repo: Path, path: Path, base: str) -> None:
    if _git(repo, "bundle", "list-heads", str(path)).splitlines() != [f"{base} HEAD".encode("ascii")]:
        raise ValueError("bundle does not name the exact assigned base")
    _git(repo, "bundle", "verify", str(path))
    _git(repo, "bundle", "unbundle", str(path))
    if not _has_commit(repo, base):
        raise ValueError("imported bundle does not resolve the assigned base commit")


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
        object_format = _git(repo, "rev-parse", "--show-object-format").strip().decode("ascii")
        _git(scratch, "init", "--bare", "--template=", f"--object-format={object_format}")
        objects = _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
        environment = host_git_env(offline=True)
        environment["GIT_ALLOW_PROTOCOL"] = ""
        environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.fsdecode(objects.rstrip(b"\n"))
        args = (f"--git-dir={scratch}", f"--work-tree={worktree}")

        def git(*command: str, cap: int = 16384) -> bytes:
            code, output, _ = run_process(
                isolated_git(*args, *command), cwd=worktree, env=environment,
                data=b"", cap=cap, bound=Bound(time.monotonic() + 20, lambda: False),
            )
            if code:
                raise ValueError("lane patch export failed")
            return output

        git("read-tree", base)
        git("add", "-A")
        patch = git("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv",
                    "--no-renames", base, "--", cap=_MAX_PATCH_BYTES)
        sys.stdout.buffer.write(patch)


def _room() -> bool:
    # The first supported helper host is Linux.
    available = next(
        int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemAvailable:")
    )
    return available >= 6 * 1024 * 1024 and os.getloadavg()[0] < len(os.sched_getaffinity(0))


def _run(repo: Path, state: Path, qualification: Path, cap: int, command: str,
         payload: BinaryIO | None = None) -> None:
    verb, branch, base, *args = shlex.split(command)
    if not BRANCH.fullmatch(branch) or not SHA.fullmatch(base):
        raise ValueError("invalid lane branch or SHA")
    if not state.is_absolute() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise ValueError("lane state directory is not private")
    if state.resolve(strict=True) != state:
        raise ValueError("invalid lane state path")
    marker = state / branch
    released = state / (branch + ".released")
    base_ref = f"refs/phase-loop/t3/{branch}"
    if verb in {"prepare", "prepare-bundle"}:
        project, instance, requested_cap, *candidates = args
        if int(requested_cap) != cap or cap < 1:
            raise ValueError("target lane cap mismatch")
        if not _safe_policy(json.loads(qualification.read_bytes()), project, instance):
            raise ValueError("effective Codex turn policy has not been qualified")
        if len(candidates) > 32 or any(not SHA.fullmatch(sha) for sha in candidates):
            raise ValueError("invalid bundle prerequisites")
        # Receive before locking so a slow stream cannot hold up other lanes.
        with tempfile.TemporaryDirectory(dir=state, prefix="bundle-") as temporary:
            bundle = Path(temporary) / "lane.bundle"
            if verb == "prepare-bundle":
                if payload is None or candidates:
                    raise ValueError("invalid base bundle request")
                _receive_bundle(payload, bundle)
            with (state / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if released.exists():
                    raise ValueError("lane reservation was reconciled")
                if not _room() or sum(bool(BRANCH.fullmatch(path.name)) for path in state.iterdir()) >= cap:
                    raise ValueError("target has no lane slots")
                if _worktree(repo, branch) is not None or marker.exists():
                    raise ValueError("lane branch already reserved or has a worktree")
                if verb == "prepare-bundle":
                    _import_bundle(repo, bundle, base)
                elif not _has_commit(repo, base):
                    prerequisite = next((sha for sha in candidates if _has_commit(repo, sha)), None)
                    raise BaseUnavailable(str(repo), prerequisite)
                _prepare(repo, base)
                _git(repo, "update-ref", base_ref, base, "0" * len(base))
                try:
                    pending = Path(temporary) / "reservation"
                    pending.write_text(base)
                    pending.replace(marker)
                except OSError:
                    _git(repo, "update-ref", "-d", base_ref, base)
                    raise
        print(repo)
        return

    if verb == "release" and args in ([], ["--reconcile"]):
        with (state / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            reserved = marker.exists()
            if reserved and marker.read_text() != base:
                raise ValueError("lane reservation does not match base")
            if args:
                # Fence off a prepare that is still in transit or receiving a bundle.
                released.touch()
            if reserved:
                worktree = _worktree(repo, branch)
                if worktree is not None:
                    _git(repo, "worktree", "remove", "--force", str(worktree))
                if _git(repo, "for-each-ref", "--format=%(refname)", f"refs/heads/{branch}").strip():
                    _git(repo, "branch", "-D", "--", branch)
            if _git(repo, "for-each-ref", "--format=%(refname)", base_ref).strip():
                _git(repo, "update-ref", "-d", base_ref, base)
            marker.unlink(missing_ok=True)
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
    else:
        raise ValueError("invalid lane command")


def main() -> int:
    if fcntl is None:
        print("T3 lane Git helper requires POSIX", file=sys.stderr)
        return 1
    try:
        repo, state, qualification, cap = sys.argv[1:]
        _run(Path(repo).resolve(strict=True), Path(state), Path(qualification), int(cap),
             os.environ.get("SSH_ORIGINAL_COMMAND", ""), sys.stdin.buffer)
    except BaseUnavailable as error:
        print(json.dumps({"root": error.root, "prerequisite": error.prerequisite}))
        print(str(error), file=sys.stderr)
        return BASE_UNAVAILABLE_EXIT
    except (OSError, ValueError, subprocess.SubprocessError, StopIteration):
        print("T3 lane Git helper refused or failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
