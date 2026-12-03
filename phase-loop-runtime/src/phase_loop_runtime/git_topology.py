from __future__ import annotations

import json
import math
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any


_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


def _check_json_depth(raw: str, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )

from .models import LoopEvent, StateSnapshot


def attach_git_topology(
    repo: Path,
    value: LoopEvent | StateSnapshot,
    *,
    no_optional_locks: bool = False,
) -> LoopEvent | StateSnapshot:
    if value.git_topology is not None:
        return value
    return replace(
        value,
        git_topology=collect_git_topology(repo, no_optional_locks=no_optional_locks),
    )


def collect_git_topology(repo: Path, *, no_optional_locks: bool = False) -> dict[str, Any]:
    if not _git_available(repo, no_optional_locks=no_optional_locks):
        return {"available": False, "reason": "not a git worktree"}

    topology: dict[str, Any] = {
        "available": True,
        "branch": _branch(repo, no_optional_locks=no_optional_locks),
        "head": _git(repo, "rev-parse", "HEAD", no_optional_locks=no_optional_locks),
        "status_short_branch": _git(
            repo, "status", "--short", "--branch", no_optional_locks=no_optional_locks
        ),
    }
    topology["clean"] = not bool(_git(repo, "status", "--short", no_optional_locks=no_optional_locks))

    upstream = _git(
        repo,
        "rev-parse",
        "--abbrev-ref",
        "--symbolic-full-name",
        "@{upstream}",
        no_optional_locks=no_optional_locks,
    )
    if upstream:
        topology["upstream_ref"] = upstream
        topology["upstream_head"] = _git(repo, "rev-parse", upstream, no_optional_locks=no_optional_locks)
        behind, ahead = _ahead_behind(repo, upstream, no_optional_locks=no_optional_locks)
        if ahead is not None:
            topology["ahead_of_upstream"] = ahead
        if behind is not None:
            topology["behind_upstream"] = behind

    default_remote = _git(
        repo,
        "symbolic-ref",
        "--quiet",
        "--short",
        "refs/remotes/origin/HEAD",
        no_optional_locks=no_optional_locks,
    )
    if default_remote:
        topology["default_remote_ref"] = default_remote

    base_ref = (
        os.environ.get("PHASE_LOOP_BASE_REF")
        or upstream
        or default_remote
        or _existing_ref(repo, "origin/main", no_optional_locks=no_optional_locks)
    )
    if base_ref:
        topology["base_ref"] = base_ref
        topology["base_head"] = _git(repo, "rev-parse", base_ref, no_optional_locks=no_optional_locks)
        behind, ahead = _ahead_behind(repo, base_ref, no_optional_locks=no_optional_locks)
        if ahead is not None:
            topology["ahead_of_base"] = ahead
        if behind is not None:
            topology["behind_base"] = behind

    target_push_ref = os.environ.get("PHASE_LOOP_TARGET_PUSH_REF")
    if target_push_ref:
        topology["target_push_ref"] = target_push_ref
    pr_head_ref = os.environ.get("PHASE_LOOP_PR_HEAD_REF") or os.environ.get("GITHUB_HEAD_REF")
    if pr_head_ref:
        topology["pr_head_ref"] = pr_head_ref
    pr_base_ref = os.environ.get("PHASE_LOOP_PR_BASE_REF") or os.environ.get("GITHUB_BASE_REF")
    if pr_base_ref:
        topology["pr_base_ref"] = pr_base_ref
    pr_url = os.environ.get("PHASE_LOOP_PR_URL")
    if pr_url:
        topology["pr_url"] = pr_url
    elif "pr_url" not in topology:
        topology.update(
            _matching_pr_metadata(
                repo,
                topology.get("head"),
                default_remote,
                no_optional_locks=no_optional_locks,
            )
        )

    return {key: value for key, value in topology.items() if value not in (None, "")}


def resolve_closeout_push_target(repo: Path, topology: dict[str, Any] | None = None) -> dict[str, Any]:
    topology = dict(topology or collect_git_topology(repo))
    if not topology.get("available"):
        return {"allowed": False, "refusal_reason": "not_a_git_worktree"}

    explicit_target = topology.get("target_push_ref")
    upstream = topology.get("upstream_ref")
    remote = _remote_from_upstream(upstream)
    if explicit_target:
        push_ref = str(explicit_target)
        if remote is None:
            remote = _default_push_remote(repo, topology)
        if remote is None:
            return {"allowed": False, "refusal_reason": "missing_push_remote"}
    elif upstream:
        remote, branch_ref = _split_upstream_ref(str(upstream))
        if remote is None or branch_ref is None:
            return {"allowed": False, "refusal_reason": "ambiguous_upstream_ref"}
        push_ref = branch_ref
    else:
        return {"allowed": False, "refusal_reason": "missing_push_target"}

    if not topology.get("clean", False):
        return {"allowed": False, "remote": remote, "push_ref": push_ref, "refusal_reason": "post_commit_dirty_worktree"}
    if int(topology.get("behind_upstream", 0) or 0) > 0:
        return {"allowed": False, "remote": remote, "push_ref": push_ref, "refusal_reason": "behind_upstream"}

    return {"allowed": True, "remote": remote, "push_ref": push_ref}


def _git_available(repo: Path, *, no_optional_locks: bool = False) -> bool:
    return _git(repo, "rev-parse", "--is-inside-work-tree", no_optional_locks=no_optional_locks) == "true"


def _branch(repo: Path, *, no_optional_locks: bool = False) -> str:
    branch = _git(repo, "branch", "--show-current", no_optional_locks=no_optional_locks)
    if branch:
        return branch
    head = _git(repo, "rev-parse", "--short", "HEAD", no_optional_locks=no_optional_locks)
    return f"detached@{head}" if head else "unknown"


def _existing_ref(repo: Path, ref: str, *, no_optional_locks: bool = False) -> str | None:
    return ref if _git(repo, "rev-parse", "--verify", "--quiet", ref, no_optional_locks=no_optional_locks) else None


def _ahead_behind(repo: Path, base_ref: str, *, no_optional_locks: bool = False) -> tuple[int | None, int | None]:
    counts = _git(repo, "rev-list", "--left-right", "--count", f"{base_ref}...HEAD", no_optional_locks=no_optional_locks)
    if not counts:
        return None, None
    parts = counts.split()
    if len(parts) != 2:
        return None, None
    try:
        behind = int(parts[0])
        ahead = int(parts[1])
    except ValueError:
        return None, None
    return behind, ahead


def _remote_from_upstream(upstream_ref: Any) -> str | None:
    if not isinstance(upstream_ref, str) or "/" not in upstream_ref:
        return None
    return upstream_ref.split("/", 1)[0] or None


def _split_upstream_ref(upstream_ref: str) -> tuple[str | None, str | None]:
    if "/" not in upstream_ref:
        return None, None
    remote, branch = upstream_ref.split("/", 1)
    if not remote or not branch:
        return None, None
    return remote, f"refs/heads/{branch}"


def _default_push_remote(repo: Path, topology: dict[str, Any]) -> str | None:
    upstream_remote = _remote_from_upstream(topology.get("upstream_ref"))
    if upstream_remote:
        return upstream_remote
    default_remote = topology.get("default_remote_ref")
    if isinstance(default_remote, str) and "/" in default_remote:
        return default_remote.split("/", 1)[0]
    remotes = _git(repo, "remote")
    if not remotes:
        return None
    names = [line.strip() for line in remotes.splitlines() if line.strip()]
    if len(names) == 1:
        return names[0]
    if "origin" in names:
        return "origin"
    return None


def _matching_pr_metadata(
    repo: Path,
    head: Any,
    default_remote: str | None,
    *,
    no_optional_locks: bool = False,
) -> dict[str, Any]:
    if not isinstance(head, str) or not head:
        return {}
    default_branch = default_remote.removeprefix("origin/") if default_remote else "main"
    for ref in _remote_refs_at_head(repo, head, no_optional_locks=no_optional_locks):
        if ref == f"origin/{default_branch}":
            continue
        if not ref.startswith("origin/"):
            continue
        metadata = _gh_pr_metadata(repo, ref.removeprefix("origin/"))
        if metadata:
            metadata["matching_remote_ref"] = ref
            return metadata
    return {}


def _remote_refs_at_head(repo: Path, head: str, *, no_optional_locks: bool = False) -> list[str]:
    refs = _git(
        repo,
        "for-each-ref",
        "--format=%(refname:short) %(objectname)",
        "refs/remotes/origin",
        no_optional_locks=no_optional_locks,
    )
    if not refs:
        return []
    matches: list[str] = []
    for line in refs.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == head:
            matches.append(parts[0])
    return matches


def _gh_pr_metadata(repo: Path, branch: str) -> dict[str, Any]:
    payload = _gh(repo, "pr", "list", "--head", branch, "--state", "open", "--limit", "1", "--json", "number,url,headRefName,baseRefName,reviewDecision,mergeable,isDraft")
    if not payload:
        return {}
    try:
        prs = _loads_strict(payload)
    except Exception:
        return {}
    if not isinstance(prs, list) or not prs:
        return {}
    pr = prs[0]
    if not isinstance(pr, dict):
        return {}
    return {
        "pr_number": pr.get("number"),
        "pr_url": pr.get("url"),
        "pr_head_ref": pr.get("headRefName"),
        "pr_base_ref": pr.get("baseRefName"),
        "pr_review_decision": pr.get("reviewDecision"),
        "pr_mergeable": pr.get("mergeable"),
        "pr_is_draft": pr.get("isDraft"),
    }


def _git(repo: Path, *args: str, no_optional_locks: bool = False) -> str | None:
    prefix = ("--no-optional-locks",) if no_optional_locks else ()
    try:
        completed = subprocess.run(
            ["git", *prefix, "-C", str(repo), *args],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def _gh(repo: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["gh", *args],
            cwd=repo,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None
