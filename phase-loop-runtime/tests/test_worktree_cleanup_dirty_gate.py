"""Regression tests for the dirty-tree gate in the two worktree cleanup helpers.

``sweep_stale_worktrees.sh`` and ``cleanup_lane_worktrees.sh`` both force-removed a
worktree on a merge/pattern test alone, with no check for uncommitted work. A worktree
whose commits are already on the target while uncommitted edits sit on top is the normal
post-merge follow-up state, so ``MERGED`` (or a matching branch name) never implies the
tree is finished. On a live team host this selected three worktrees holding 60
uncommitted files for ``git worktree remove -f -f`` (Consiliency/agent-harness#1300).

Each gate is pinned together with a positive control: a merged-and-clean worktree must
still be removed. Without the control a blanket "always KEEP" regression would pass.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO_ROOT / "skills-src" / "claude" / "claude-execute-phase" / "scripts"
_SWEEP = _SCRIPTS / "sweep_stale_worktrees.sh"
_CLEANUP = _SCRIPTS / "cleanup_lane_worktrees.sh"

# Repo-source helpers under skills-src/ are not packaged into the wheel; skip in the
# standalone-from-wheel gate where they are absent.
pytestmark = pytest.mark.skipif(
    not _SWEEP.exists() or not _CLEANUP.exists(),
    reason="repo-only helpers (skills-src/ not in the wheel)",
)

_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True
    ).stdout


def _run(
    script: Path,
    cwd: Path,
    *args: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    env = {**_ENV, **(extra_env or {})}
    return subprocess.run(
        ["bash", str(script), *args], cwd=cwd, env=env, capture_output=True, text=True
    )


def _age_worktree(wt: Path, hours: int = 48) -> None:
    """Backdate a worktree's HEAD, index, and root directory mtimes by ``hours``."""
    old = time.time() - hours * 3600
    git_dir = Path(_git(wt, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    for target in (git_dir / "HEAD", git_dir / "index", wt):
        if target.exists():
            os.utime(target, (old, old))


def _repo_with_worktree(tmp_path: Path, branch: str, *, dirty: str | None) -> tuple[Path, Path]:
    """A primary checkout plus a linked worktree on ``branch`` already merged into HEAD.

    ``dirty`` selects the uncommitted state: ``None`` clean, ``"tracked"`` a modified
    tracked file, ``"untracked"`` a new unversioned file.
    """
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f.txt").write_text("base\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "base")

    # Branch from main with no new commits, so its HEAD is an ancestor of main's HEAD
    # (MERGED) and it matches the lane pattern used by cleanup_lane.
    wt = tmp_path / "wt"
    _git(primary, "worktree", "add", "-q", str(wt), "-b", branch)

    if dirty == "tracked":
        (wt / "f.txt").write_text("uncommitted edit\n")
    elif dirty == "untracked":
        (wt / "only-copy.txt").write_text("sole artifact\n")
    return primary, wt


# --- sweep_stale_worktrees.sh -------------------------------------------------------

@pytest.mark.parametrize("dirty", ["tracked", "untracked"])
def test_sweep_keeps_merged_but_dirty_worktree(tmp_path: Path, dirty: str) -> None:
    primary, wt = _repo_with_worktree(tmp_path, "codex/followup", dirty=dirty)
    res = _run(_SWEEP, primary, "--dry-run")
    assert res.returncode == 0, res.stderr
    out = res.stdout + res.stderr
    assert "KEEP:" in out and str(wt) in out, out
    assert "dirty tree" in out, out
    assert "PRUNE:" not in out, out


def test_sweep_prunes_merged_and_clean_worktree(tmp_path: Path) -> None:
    """Positive control: the gate must not degrade into an unconditional KEEP."""
    primary, wt = _repo_with_worktree(tmp_path, "codex/finished", dirty=None)
    _age_worktree(wt, hours=48)
    res = _run(_SWEEP, primary, "--dry-run")
    assert res.returncode == 0, res.stderr
    out = res.stdout + res.stderr
    assert "PRUNE:" in out and str(wt) in out, out
    assert "tree clean" in out, out


def test_sweep_removes_only_the_clean_worktree_for_real(tmp_path: Path) -> None:
    """Non-dry-run: the dirty worktree survives, the clean aged one is gone."""
    primary, dirty_wt = _repo_with_worktree(tmp_path, "codex/followup", dirty="tracked")
    _age_worktree(dirty_wt, hours=48)
    clean_wt = tmp_path / "clean"
    _git(primary, "worktree", "add", "-q", str(clean_wt), "-b", "codex/finished")
    _age_worktree(clean_wt, hours=48)

    res = _run(_SWEEP, primary)
    assert res.returncode == 0, res.stderr
    assert dirty_wt.exists(), "merged-but-dirty worktree was destroyed"
    assert (dirty_wt / "f.txt").read_text() == "uncommitted edit\n"
    assert not clean_wt.exists(), "merged-and-clean worktree should have been pruned"


def test_sweep_never_classifies_the_primary_checkout(tmp_path: Path) -> None:
    """Invoked from a linked worktree, the primary checkout must be skipped, not targeted."""
    primary, wt = _repo_with_worktree(tmp_path, "codex/followup", dirty=None)
    res = _run(_SWEEP, wt, "--dry-run")
    assert res.returncode == 0, res.stderr
    out = res.stdout + res.stderr
    assert str(primary) not in out.replace(str(wt), ""), out
    assert "skipped" in out, out


def test_sweep_recency_gate_keeps_fresh_and_prunes_aged(tmp_path: Path) -> None:
    """Consiliency/agent-harness#1354: a brand-new merged+clean worktree is KEPT
    by the recency gate (with an explicit KEEP reason in --dry-run and preserved
    on real runs), and pruned once past the configured --min-age-hours threshold."""
    primary, wt = _repo_with_worktree(tmp_path, "codex/fresh-peer", dirty=None)

    dry = _run(_SWEEP, primary, "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "KEEP:" in dry.stdout and "recent activity" in dry.stdout, dry.stdout
    assert "PRUNE:" not in dry.stdout, dry.stdout

    # Real run must also keep the fresh worktree.
    real_fresh = _run(_SWEEP, primary)
    assert real_fresh.returncode == 0, real_fresh.stderr
    assert wt.exists(), "fresh clean worktree was pruned under an active peer"

    # Age to 30h: kept under --min-age-hours 48, pruned under default 24h.
    _age_worktree(wt, hours=30)
    kept_48 = _run(_SWEEP, primary, "--min-age-hours", "48")
    assert kept_48.returncode == 0, kept_48.stderr
    assert wt.exists(), "30h worktree should be kept under --min-age-hours 48"
    assert "recent activity" in kept_48.stdout, kept_48.stdout

    pruned_24 = _run(_SWEEP, primary, extra_env={"PHASE_LOOP_WORKTREE_MIN_AGE_HOURS": "24"})
    assert pruned_24.returncode == 0, pruned_24.stderr
    assert not wt.exists(), "30h clean worktree should be pruned once past 24h threshold"


def test_sweep_min_age_zero_disables_age_check_only(tmp_path: Path) -> None:
    """Positive control: --min-age-hours 0 allows pruning a fresh worktree."""
    primary, wt = _repo_with_worktree(tmp_path, "codex/immediate", dirty=None)
    res = _run(_SWEEP, primary, "--min-age-hours=0")
    assert res.returncode == 0, res.stderr
    assert not wt.exists(), "fresh worktree should be pruned when --min-age-hours=0"


def test_sweep_keeps_locked_and_pinned_aged_worktrees(tmp_path: Path) -> None:
    """Consiliency/agent-harness#1354: git worktree lock, index.lock, and gitignored
    .keep pins all keep an aged clean worktree with explicit KEEP reasons."""
    primary, locked_wt = _repo_with_worktree(tmp_path, "codex/locked", dirty=None)
    (primary / ".gitignore").write_text(".keep\n")
    _git(primary, "add", ".gitignore")
    _git(primary, "commit", "-qm", "ignore .keep")
    _git(primary, "worktree", "lock", str(locked_wt))
    _age_worktree(locked_wt, hours=48)

    index_lock_wt = tmp_path / "idx-lock"
    _git(primary, "worktree", "add", "-q", str(index_lock_wt), "-b", "codex/idx-lock")
    idx_git_dir = Path(_git(index_lock_wt, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    (idx_git_dir / "index.lock").write_text("busy\n")
    _age_worktree(index_lock_wt, hours=48)

    pinned_wt = tmp_path / "pinned"
    _git(primary, "worktree", "add", "-q", str(pinned_wt), "-b", "codex/pinned")
    (pinned_wt / ".keep").write_text("owner=test\n")
    _age_worktree(pinned_wt, hours=48)

    dry = _run(_SWEEP, primary, "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "locked worktree" in dry.stdout, dry.stdout
    assert "active git lock" in dry.stdout, dry.stdout
    assert "pinned (.keep)" in dry.stdout, dry.stdout
    assert "PRUNE:" not in dry.stdout, dry.stdout

    real = _run(_SWEEP, primary)
    assert real.returncode == 0, real.stderr
    assert locked_wt.exists() and index_lock_wt.exists() and pinned_wt.exists()


def test_sweep_keeps_worktree_with_live_process_cwd_and_prunes_after_exit(tmp_path: Path) -> None:
    """Consiliency/agent-harness#1354: an aged clean worktree whose directory is the
    cwd of a live process is KEPT on both --dry-run and real runs, and pruned once
    the process exits."""
    primary, wt = _repo_with_worktree(tmp_path, "codex/live-cwd", dirty=None)
    _age_worktree(wt, hours=48)

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=wt,
    )
    try:
        dry = _run(_SWEEP, primary, "--dry-run")
        assert dry.returncode == 0, dry.stderr
        assert "KEEP:" in dry.stdout and "active process cwd inside worktree" in dry.stdout, dry.stdout
        assert "PRUNE:" not in dry.stdout, dry.stdout

        real_live = _run(_SWEEP, primary)
        assert real_live.returncode == 0, real_live.stderr
        assert wt.exists(), "worktree with live process cwd was destroyed"
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    real_after = _run(_SWEEP, primary)
    assert real_after.returncode == 0, real_after.stderr
    assert not wt.exists(), "aged clean worktree should be pruned after process exits"


# --- cleanup_lane_worktrees.sh -----------------------------------------------------

@pytest.mark.parametrize("dirty", ["tracked", "untracked"])
def test_cleanup_lane_keeps_dirty_worktree(tmp_path: Path, dirty: str) -> None:
    primary, wt = _repo_with_worktree(tmp_path, "worktree-sl-1", dirty=dirty)
    res = _run(_CLEANUP, primary, "worktree-*")
    assert res.returncode == 0, res.stderr
    assert wt.exists(), "lane worktree with uncommitted work was destroyed"
    assert "dirty tree" in (res.stdout + res.stderr)


def test_cleanup_lane_removes_clean_worktree(tmp_path: Path) -> None:
    """Positive control: a finished lane worktree is still reclaimed."""
    primary, wt = _repo_with_worktree(tmp_path, "worktree-sl-1", dirty=None)
    res = _run(_CLEANUP, primary, "worktree-*")
    assert res.returncode == 0, res.stderr
    assert not wt.exists(), "clean lane worktree should have been removed"


@pytest.mark.parametrize("args", [("--dry-run", "worktree-*"), ("worktree-*", "--dry-run")])
def test_cleanup_lane_dry_run_preserves_clean_worktree_and_branch(tmp_path: Path, args: tuple[str, ...]) -> None:
    """Consiliency/agent-harness#1354: cleanup_lane_worktrees.sh --dry-run reports
    PRUNE/KEEP decisions without removing worktrees or deleting branches, and a
    subsequent non-dry-run reaches the real removal path."""
    primary, clean_wt = _repo_with_worktree(tmp_path, "worktree-sl-1", dirty=None)
    dirty_wt = tmp_path / "dirty"
    _git(primary, "worktree", "add", "-q", str(dirty_wt), "-b", "worktree-sl-2")
    (dirty_wt / "wip.txt").write_text("unsaved\n")

    dry = _run(_CLEANUP, primary, *args)
    assert dry.returncode == 0, dry.stderr
    combined = dry.stdout + dry.stderr
    assert "PRUNE" in combined and str(clean_wt) in combined, combined
    assert "KEEP" in combined and "dirty tree" in combined and str(dirty_wt) in combined, combined
    assert clean_wt.exists(), "--dry-run removed the clean worktree"
    assert dirty_wt.exists(), "--dry-run removed the dirty worktree"
    branches = _git(primary, "branch", "--list", "worktree-*")
    assert "worktree-sl-1" in branches and "worktree-sl-2" in branches, branches

    # Positive control: running without --dry-run removes only the clean lane + its branch.
    real = _run(_CLEANUP, primary, "worktree-*")
    assert real.returncode == 0, real.stderr
    assert not clean_wt.exists()
    assert dirty_wt.exists()
    branches_after = _git(primary, "branch", "--list", "worktree-*")
    assert "worktree-sl-1" not in branches_after
    assert "worktree-sl-2" in branches_after


def test_cleanup_lane_has_no_dead_first_parsing_loop() -> None:
    """Consiliency/agent-harness#1354: the dead first porcelain parsing loop is removed."""
    text = _CLEANUP.read_text(encoding="utf-8")
    assert "the above was an artifact" not in text
    code_lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    assert sum("git worktree list --porcelain" in ln for ln in code_lines) == 2


def test_status_show_untracked_files_no_cannot_hide_untracked_work(tmp_path: Path) -> None:
    """Codex R1 P1: status.showUntrackedFiles=no must never make sweep_stale_worktrees.sh
    or cleanup_lane_worktrees.sh treat an untracked file as a clean tree."""
    primary, sweep_wt = _repo_with_worktree(tmp_path, "codex/untracked-hidden", dirty="untracked")
    _git(primary, "config", "status.showUntrackedFiles", "no")
    _age_worktree(sweep_wt, hours=48)

    lane_wt = tmp_path / "lane-hidden"
    _git(primary, "worktree", "add", "-q", str(lane_wt), "-b", "worktree-sl-9")
    (lane_wt / "secret-wip.txt").write_text("unsaved\n")

    res_sweep = _run(_SWEEP, primary)
    assert res_sweep.returncode == 0, res_sweep.stderr
    assert sweep_wt.exists(), "sweep deleted worktree with untracked file when showUntrackedFiles=no"
    assert "dirty tree" in (res_sweep.stdout + res_sweep.stderr)

    res_lane = _run(_CLEANUP, primary, "worktree-*")
    assert res_lane.returncode == 0, res_lane.stderr
    assert lane_wt.exists(), "cleanup_lane deleted worktree with untracked file when showUntrackedFiles=no"
    assert "dirty tree" in (res_lane.stdout + res_lane.stderr)


def test_sweep_min_age_leading_zero_and_overflow_validation(tmp_path: Path) -> None:
    """Codex R1 P2: --min-age-hours 08 must parse as decimal 8 (not invalid octal that
    disables the gate), and out-of-range values must exit 2."""
    primary, wt = _repo_with_worktree(tmp_path, "codex/octal", dirty=None)

    res_08 = _run(_SWEEP, primary, "--min-age-hours", "08")
    assert res_08.returncode == 0, res_08.stderr
    assert wt.exists(), "--min-age-hours 08 silently disabled the recency gate"
    assert "recent activity (modified within 8h)" in res_08.stdout, res_08.stdout

    res_big = _run(_SWEEP, primary, "--min-age-hours", "99999999999999999999")
    assert res_big.returncode == 2
    assert wt.exists()


def test_cleanup_lane_dry_run_reports_locked_worktree_as_keep(tmp_path: Path) -> None:
    """Codex R1 P2: cleanup_lane_worktrees.sh --dry-run must report a locked clean
    lane worktree as KEEP (would_remove 0), matching real-run refusal."""
    primary, wt = _repo_with_worktree(tmp_path, "worktree-sl-lock", dirty=None)
    _git(primary, "worktree", "lock", str(wt))

    dry = _run(_CLEANUP, primary, "--dry-run", "worktree-*")
    assert dry.returncode == 0, dry.stderr
    combined = dry.stdout + dry.stderr
    assert "KEEP" in combined and "locked worktree" in combined, combined
    assert "PRUNE" not in combined, combined
    assert "would_remove 0" in combined, combined
    assert wt.exists()

    real = _run(_CLEANUP, primary, "worktree-*")
    assert real.returncode == 0, real.stderr
    assert wt.exists()
