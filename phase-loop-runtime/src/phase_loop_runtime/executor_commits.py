"""Hold a governed phase whose executor committed its own work.

The closeout review covers the staged change the runner is about to commit. A commit made
while an executor ran never reaches it, so the phase holds until that work is reviewed or an
operator accepts it. The hold's blocker keeps where the launch began. Later governed runs
measure from there, so a second launch that changes nothing does not complete the phase. The
same facts are on disk while a launch runs, so a run after a crash checks them too. Nothing
here changes a commit, a ref or the working tree.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Collection, Iterable, Mapping

from .runtime_paths import phase_loop_dir

EXECUTOR_COMMITTED = "governed_executor_committed"
MARKER = "governed_executor_commits"
_RUNNER_COMMIT_ACTIONS = frozenset({"commit", "push", "push_refused"})
# Reflog messages of an entry that made a commit. A pull, merge or checkout only moves to one.
_MADE = re.compile(r"(commit|cherry-pick|revert|am)\b"
                   r"|(rebase|pull)\b.*\((pick|reword|edit|squash|fixup|continue)\)")


def _git_lines(repo: Path, *args: str, stdin: str = "") -> list[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args], input=stdin, check=True, capture_output=True,
        text=True, errors="replace",
    ).stdout.splitlines()


def _branch(repo: Path) -> str:
    """The checked-out branch, or ``""`` when ``HEAD`` is detached."""
    try:
        return _git_lines(repo, "symbolic-ref", "-q", "--short", "HEAD")[0]
    except (OSError, subprocess.SubprocessError, IndexError):
        return ""


def _head_log(repo: Path) -> list[tuple[str, str]] | None:
    """This worktree's own ``HEAD`` reflog, newest first, as (digest, entry). ``None`` when there
    is none; git would then answer with the branch's reflog instead."""
    try:
        _git_lines(repo, "reflog", "exists", "HEAD")
        lines = _git_lines(repo, "log", "-g", "--no-show-signature", "--date=unix", "--format=%H %gd %gs", "HEAD")
    except (OSError, subprocess.SubprocessError):
        return None
    return [(hashlib.sha256(line.encode()).hexdigest(), line) for line in lines]


def _made_since(repo: Path, launch: Mapping[str, object]) -> set[str] | None:
    """The commits made in this worktree since the launch, or ``None`` when its reflog cannot say."""
    log = _head_log(repo)
    # Two moves in one second can look the same. Going back to the older one leaves nothing out.
    at = [i for i, (digest, _) in enumerate(log or ()) if digest == launch.get("reflog")]
    if log is None or (launch.get("reflog") and not at):
        return None
    entries = (line.split(" ", 2) for _, line in log[:at[-1] if at else None])
    return {commit for commit, _, note in entries if _MADE.match(note)}


def _records(repo: Path, roadmap: Path, phase: str) -> tuple[Path, str]:
    key = hashlib.sha256(f"{Path(roadmap).resolve()}:{phase.upper()}".encode()).hexdigest()[:16]
    return phase_loop_dir(Path(repo)) / "governed-launches", key


def open_launch(repo: Path, roadmap: Path, phase: str, base: str, dirty: list[str]) -> dict[str, object]:
    """Save where a launch begins. The record outlives a runner that stops before it can check."""
    log, (folder, key) = _head_log(repo), _records(repo, roadmap, phase)
    launch = {"base": base, "branch": _branch(repo), "reflog": log[0][0] if log else "", "dirty": dirty}
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / f"{key}-{time.time_ns()}.json"
    record.write_text(json.dumps(launch), encoding="utf-8")
    return {**launch, "record": str(record)}


def close_launches(launches: Iterable[Mapping[str, object] | None]) -> None:
    for launch in launches:
        if launch is not None:
            Path(str(launch["record"])).unlink(missing_ok=True)


def left_open(repo: Path, roadmap: Path, phase: str) -> list[dict[str, object]]:
    """The phase's launches whose runner stopped before it recorded an outcome, oldest first."""
    folder, key = _records(repo, roadmap, phase)
    found = []
    for record in sorted(folder.glob(f"{key}-*.json")):
        try:
            found.append({**json.loads(record.read_text(encoding="utf-8")), "record": record})
        except (OSError, ValueError, TypeError):
            found.append({"record": record})
    return found


def _runner_commits(events: Iterable[Mapping[str, object]]) -> set[str]:
    found = set()
    for event in events:
        metadata = event.get("metadata")
        closeout = metadata.get("closeout") if isinstance(metadata, dict) else None
        if isinstance(closeout, dict) and closeout.get("closeout_action") in _RUNNER_COMMIT_ACTIONS:
            found.add(str(closeout.get("closeout_commit")))
    return found


def unreviewed_commits(
    repo: Path, launch: Mapping[str, object], events: Iterable[Mapping[str, object]],
) -> tuple[list[str], set[str] | None]:
    """Commits in ``base..HEAD``, newest first, that neither the runner made nor a fetch brought,
    and those the ``HEAD`` reflog shows were made here since the launch.

    A pull moves a remote-tracking branch, and its reflog says so. A push from this clone
    writes ``update by push`` instead. A commit made here counts even when a later fetch
    contains it. Without a usable ``HEAD`` reflog, a commit on a remote-tracking branch does not
    count, because a pushed one and a pulled one then look the same.
    """
    base = str(launch.get("base") or "")
    if not base:
        raise ValueError("the commit before the launch is unknown")
    since = _git_lines(repo, "rev-list", f"{base}..HEAD")
    if not since:
        return [], None
    made = _made_since(repo, launch)
    fetched = {
        commit for commit, _, note in (
            line.partition(" ") for line in _git_lines(
                repo, "log", "-g", "--remotes", "--no-show-signature", "--format=%H %gs")
        ) if note != "update by push"
    }
    if made is None:
        fetched.update(_git_lines(repo, "rev-parse", "--remotes"))
    counted = set(_git_lines(
        repo, "rev-list", "--ignore-missing", "--stdin",
        stdin="".join(f"{line}\n" for line in ("HEAD", f"^{base}", *(f"^{sha}" for sha in sorted(fetched)))),
    )) | (made or set())
    return [commit for commit in since if commit in counted - _runner_commits(events)], made


def _reset_target(
    repo: Path, launch: Mapping[str, object], commits: list[str], proven: Collection[str],
) -> tuple[str | None, str]:
    """The commit whose ``git reset --soft`` undoes exactly ``commits``, or why none is offered."""
    if not launch.get("branch") or _branch(repo) != launch["branch"]:
        return None, "HEAD is not on the branch the launch began on"
    if _git_lines(repo, "rev-list", "-n", "1", f"HEAD..{launch['base']}"):
        return None, "that commit is no longer in the branch's history"
    if not set(commits) <= set(proven):
        return None, "this worktree's reflog and the ledger do not show that the launch made all of them"
    target = next((commit for commit in _git_lines(
        repo, "rev-list", "--first-parent", "-n", str(len(commits) + 1), "HEAD") if commit not in commits), None)
    if target is None or set(_git_lines(repo, "rev-list", f"{target}..HEAD")) != set(commits):
        return None, "other commits are mixed in"
    return target, ""


def executor_commit_hold(
    repo: Path, phase: str, launch: Mapping[str, object], events: Iterable[Mapping[str, object]],
    *, launched: Collection[str] | None = None,
) -> dict[str, object] | None:
    """The phase's blocker while an unreviewed commit follows the launch, else ``None``.
    History that cannot be read holds too. ``launched`` names the commits seen when the phase's
    launches ended; leave it out at the end of a launch, when that is every commit found."""
    began, review, dirty = str(launch.get("base") or ""), "", ""
    try:
        commits, made = unreviewed_commits(repo, launch, events)
        if not commits:
            return None
        launched = commits if launched is None else launched
        target, why = _reset_target(repo, launch, commits, (made or set()) & set(launched))
        head = _git_lines(repo, "rev-parse", "HEAD")[0]
        dirty = " --allow-dirty" if _git_lines(repo, "status", "--short") else ""
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        commits, launched = [], launched or []
        found = f"the commits made since the launch cannot be read ({type(exc).__name__})"
    else:
        named = ", ".join(commit[:12] for commit in commits[:5])
        found = (f"the launch did not begin with {len(commits)} commit(s) now in HEAD, and no closeout "
                 f"review covered them: {named}{', ...' if len(commits) > 5 else ''}")
        review = (
            f"To have them reviewed, run `[ $(git rev-parse HEAD) = {head} ] && git reset --soft {target}`, "
            "which keeps the work as uncommitted changes, then run the phase again. If HEAD has moved the "
            "command does nothing; run the phase again for a current one. "
        ) if target else (
            f"The launch began at {began[:12]} on {launch.get('branch') or 'no branch'}. No reset command is "
            f"given, because {why}. To have them reviewed, put their work on top of reviewed history as "
            "uncommitted changes, then run the phase again. "
        )
    return {
        "human_required": False,
        "blocker_class": "review_gate_block",
        "blocker_summary": (
            f"Governed closeout held {phase} ({EXECUTOR_COMMITTED}): {found}. {review}"
            f"`phase-loop reopen --phase {phase}{dirty} --reason \"<why>\"` accepts them WITHOUT a review, for "
            "example because they are the operator's own. That is the operator's decision, not the agent's. "
            "Then run the phase again."
        ),
        "required_human_inputs": (),
        "access_attempts": (),
        MARKER: {**{name: launch.get(name) for name in ("branch", "reflog", "dirty")}, "base": began,
                 "reason": EXECUTOR_COMMITTED, "commits": commits, "launched": sorted(launched)},
    }


def standing_executor_commit_hold(
    repo: Path, roadmap: Path, phase: str, events: list[dict],
) -> dict[str, object] | None:
    """The hold an earlier launch of this phase left, if it still applies: from the oldest one
    recorded since the phase was last reopened, or from a launch whose runner never reported."""
    held, launched = None, set()
    for event in events:
        if (str(event.get("phase", "")).upper() != phase.upper()
                or Path(str(event.get("roadmap", ""))).resolve() != Path(roadmap).resolve()):
            continue
        blocker = event.get("blocker")
        marker = blocker.get(MARKER) if isinstance(blocker, dict) else None
        if event.get("action") == "phase_reopen":
            held, launched = None, set()
        elif isinstance(marker, dict):
            held = held or marker
            launched.update(marker.get("launched") or ())
    unfinished = left_open(repo, roadmap, phase)
    for launch in ([held] if held else []) + unfinished:
        hold = executor_commit_hold(repo, phase, launch, events, launched=launched)
        if hold is not None:
            return hold
    close_launches(unfinished)
    return None
