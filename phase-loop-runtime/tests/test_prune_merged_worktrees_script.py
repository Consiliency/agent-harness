"""Safety self-test for the ``prune_merged_worktrees.sh`` closeout helper.

The helper can invoke ``sudo rm -rf`` on a permission-locked worktree. A prior
version keyed exclusion off ``git rev-parse --show-toplevel`` for BOTH the
"primary" and "self" checks — identical when run from a linked worktree — so the
PRIMARY checkout was never excluded and its ``is a main working tree`` removal
error was silenced, letting the blanket fallback ``sudo rm -rf`` the primary repo
(destroying the shared object store). These tests pin the three independent
guards that close that hole, exercising the PREDICATES directly (a ``--dry-run``
transcript alone never reaches the removal path, so it cannot prove confinement).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = (
    _REPO_ROOT
    / "skills-src"
    / "claude"
    / "claude-execute-phase"
    / "scripts"
    / "prune_merged_worktrees.sh"
)

# The helper is a REPO-SOURCE script under skills-src/; it is not packaged into
# the wheel, so in the standalone-from-wheel clean-room gate _SCRIPT is absent.
# Skip there — safety-testing a repo script against an installed wheel is moot.
pytestmark = pytest.mark.skipif(
    not _SCRIPT.exists(),
    reason="repo-only helper (skills-src/ not in the wheel); irrelevant standalone-from-wheel",
)


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True,
        capture_output=True, text=True,
    ).stdout


def _source_and_eval(snippet: str) -> subprocess.CompletedProcess:
    """Source the helper as a library (no sweep) and run a bash snippet against
    its extracted predicates."""
    body = (
        f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n' + snippet
    )
    return subprocess.run(
        ["bash", "-c", body], capture_output=True, text=True,
    )


def test_script_exists_and_is_executable():
    assert _SCRIPT.is_file(), _SCRIPT
    assert os.access(_SCRIPT, os.X_OK), "helper must be executable"


def test_no_blanket_sudo_rm_only_confined_permission_path():
    text = _SCRIPT.read_text(encoding="utf-8")
    # Exactly ONE executable sudo line (ignore comments/warnings that mention sudo).
    sudo_cmds = [
        ln for ln in text.splitlines()
        if "sudo " in ln and not ln.lstrip().startswith("#") and "echo " not in ln
    ]
    assert len(sudo_cmds) == 1, f"exactly one sudo command expected, got {sudo_cmds}"
    assert "sudo -n rm -rf -- \"$path\"" in text, "sudo rm must be -n and -- guarded"
    # It must be reachable only after both the permission-error and base checks.
    assert "[[ \"$err\" != \"error: failed to delete '$path': Permission denied\" ]]" in text
    assert "path_under_base" in text


def test_path_under_base_predicate():
    # strictly-under → true; equal-to-base → false; sibling-prefix → false; empty → false.
    res = _source_and_eval(
        'path_under_base /mnt/wt/base/a /mnt/wt/base && echo under-yes || echo under-no\n'
        'path_under_base /mnt/wt/base    /mnt/wt/base && echo eq-yes    || echo eq-no\n'
        'path_under_base /mnt/wt/base-evil /mnt/wt/base && echo evil-yes || echo evil-no\n'
        'path_under_base "" /mnt/wt/base && echo empty-yes || echo empty-no\n'
        'path_under_base /mnt/wt/base/a "" && echo nobase-yes || echo nobase-no\n'
    )
    assert res.returncode == 0, res.stderr
    out = res.stdout.split()
    assert out == ["under-yes", "eq-no", "evil-no", "empty-no", "nobase-no"], out


@pytest.mark.parametrize("default", [False, True])
def test_prune_keeps_a_newline_at_the_end_of_the_approved_base(tmp_path: Path, default: bool):
    """Without it, a sibling folder would count as approved, and `sudo` could run there."""
    if subprocess.run(["realpath", "-m", "/"], capture_output=True).returncode:
        pytest.skip("this system has no `realpath -m`, so the helper never uses sudo")
    primary, base, sibling = tmp_path / "primary", tmp_path / "base\n", tmp_path / "base"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    _git(primary, "commit", "-q", "--allow-empty", "-m", "init")
    for folder in (base, sibling):
        _git(primary, "worktree", "add", "-q", "--detach", str(folder / "wt"))
    env = {k: v for k, v in os.environ.items() if k != "PHASE_LOOP_WORKTREES_BASE"}
    if not default:
        env["PHASE_LOOP_WORKTREES_BASE"] = str(base)
    # The sweep sets WORKTREES_BASE itself, so run it and then ask the predicate.
    res = subprocess.run(
        ["bash", "-c", f'source "{_SCRIPT}" --dry-run >/dev/null 2>&1\n'
         'for folder in "$@"; do path_under_base "$folder" "$WORKTREES_BASE" && echo yes || echo no; done',
         "bash", str(base / "wt"), str(sibling / "wt")],
        cwd=base / "wt", env=env, capture_output=True, text=True,
    )
    assert res.stdout.split() == ["yes", "no"], res.stdout + res.stderr


@pytest.fixture()
def worktree_layout(tmp_path: Path) -> dict[str, Path]:
    """A primary repo with a linked worktree on a merged, clean branch."""
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f").write_text("x")
    _git(primary, "add", ".")
    _git(primary, "commit", "-qm", "init")
    # A real origin: the ancestor check trusts only what the remote itself reports.
    _git(tmp_path, "clone", "-q", "--bare", str(primary), str(tmp_path / "origin.git"))
    _git(primary, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(primary, "fetch", "-q", "origin")
    linked = tmp_path / "wtbase" / "linked"
    linked.parent.mkdir()
    # Linked worktree on a NEW branch whose tip is an ancestor of origin/main
    # (i.e. "merged"): `main` itself cannot be checked out in a second worktree.
    _git(primary, "worktree", "add", "-q", "-b", "feat/merged", str(linked), "main")
    return {"primary": primary, "linked": linked, "base": tmp_path / "wtbase"}


def test_primary_never_in_candidate_set_from_linked_worktree(worktree_layout):
    """primary_worktree() resolves the main tree, and it is excluded even when the
    sweep is invoked from a LINKED worktree (the catastrophic-bug scenario)."""
    linked = worktree_layout["linked"]
    primary = worktree_layout["primary"]
    res = subprocess.run(
        ["bash", "-c",
         f'cd "{linked}"\n'
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         'echo "PRIMARY=$(primary_worktree)"\n'
         'echo "SELF=$(git rev-parse --show-toplevel)"\n'],
        capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr
    lines = dict(l.split("=", 1) for l in res.stdout.splitlines() if "=" in l)
    assert Path(lines["PRIMARY"]).resolve() == primary.resolve()
    # From the linked worktree, SELF != PRIMARY — so the old show-toplevel-for-both
    # bug (which left PRIMARY unexcluded) cannot recur.
    assert Path(lines["SELF"]).resolve() == linked.resolve()
    assert Path(lines["SELF"]).resolve() != Path(lines["PRIMARY"]).resolve()


def test_dry_run_from_linked_worktree_never_prunes_primary(worktree_layout):
    """End-to-end --dry-run from the linked worktree: the primary (merged+clean,
    on main) must never appear in a PRUNE line."""
    linked = worktree_layout["linked"]
    primary = worktree_layout["primary"]
    res = subprocess.run(
        ["bash", str(_SCRIPT), "--dry-run"],
        cwd=linked, capture_output=True, text=True,
        env={**os.environ, "PHASE_LOOP_WORKTREES_BASE": str(worktree_layout["base"])},
    )
    assert res.returncode == 0, res.stderr
    combined = res.stdout + res.stderr
    for line in combined.splitlines():
        if line.startswith("PRUNE:"):
            assert str(primary) not in line, f"primary selected for prune: {line}"


def _age_wt(wt: Path, hours: int = 48) -> None:
    import time

    old = time.time() - hours * 3600
    git_dir = Path(_git(wt, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    for target in (git_dir / "HEAD", git_dir / "index", wt):
        if target.exists():
            os.utime(target, (old, old))


def _install_fake_gh(tmp_path: Path, payload_json: str) -> dict[str, str]:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(f"#!/usr/bin/env bash\ncat <<'EOF'\n{payload_json}\nEOF\n", encoding="utf-8")
    gh.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }


def test_prune_keeps_reused_branch_whose_tip_diverged_from_merged_pr_head(tmp_path: Path):
    """Consiliency/agent-harness#1354: if gh reports a PR MERGED at old headRefOid
    but the local branch name was reused for new commits, prune_merged_worktrees.sh
    must KEEP both the worktree and the local branch."""
    import json

    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f").write_text("base\n")
    _git(primary, "add", ".")
    _git(primary, "commit", "-qm", "base")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    wt = tmp_path / "wtbase" / "reused"
    wt.parent.mkdir()
    _git(primary, "worktree", "add", "-q", "-b", "feat/reused", str(wt), "main")
    (wt / "a.txt").write_text("pr1\n")
    _git(wt, "add", "a.txt")
    _git(wt, "commit", "-qm", "pr1 commit")
    merged_head = _git(wt, "rev-parse", "HEAD").strip()

    # Branch name reused after squash merge with a new unmerged commit.
    (wt / "b.txt").write_text("new work\n")
    _git(wt, "add", "b.txt")
    _git(wt, "commit", "-qm", "reused branch follow-up")
    reused_tip = _git(wt, "rev-parse", "HEAD").strip()
    _age_wt(wt, hours=48)

    env = _install_fake_gh(tmp_path, json.dumps({"state": "MERGED", "headRefOid": merged_head}))
    env["PHASE_LOOP_WORKTREES_BASE"] = str(tmp_path / "wtbase")

    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    combined = res.stdout + res.stderr
    assert "KEEP:" in combined and "reused branch?" in combined, combined
    assert wt.exists(), "reused-branch worktree was destroyed"
    assert _git(primary, "rev-parse", "refs/heads/feat/reused").strip() == reused_tip


@pytest.mark.parametrize("mode", ["exact", "ancestor"])
def test_prune_deletes_worktree_and_branch_when_tip_matches_merged_pr_head(tmp_path: Path, mode: str):
    """Positive control reaching real removal + git branch -D when local tip equals
    or is an ancestor of the merged PR's headRefOid."""
    import json

    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f").write_text("base\n")
    _git(primary, "add", ".")
    _git(primary, "commit", "-qm", "base")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    wt = tmp_path / "wtbase" / f"squashed-{mode}"
    wt.parent.mkdir()
    _git(primary, "worktree", "add", "-q", "-b", f"feat/squashed-{mode}", str(wt), "main")
    (wt / "a.txt").write_text("c1\n")
    _git(wt, "add", "a.txt")
    _git(wt, "commit", "-qm", "c1")
    c1 = _git(wt, "rev-parse", "HEAD").strip()
    if mode == "ancestor":
        (wt / "b.txt").write_text("c2\n")
        _git(wt, "add", "b.txt")
        _git(wt, "commit", "-qm", "c2")
        merged_head = _git(wt, "rev-parse", "HEAD").strip()
        # Local branch sits at c1, a strict ancestor of merged_head (c2).
        _git(wt, "reset", "--hard", c1)
    else:
        merged_head = c1
    _age_wt(wt, hours=48)

    env = _install_fake_gh(tmp_path, json.dumps({"state": "MERGED", "headRefOid": merged_head}))
    env["PHASE_LOOP_WORKTREES_BASE"] = str(tmp_path / "wtbase")

    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert not wt.exists(), f"aged clean merged worktree should have been pruned ({res.stdout}{res.stderr})"
    branches = _git(primary, "branch", "--list", f"feat/squashed-{mode}")
    assert f"feat/squashed-{mode}" not in branches, branches


def test_prune_refuses_merged_pr_without_valid_head_ref_oid(tmp_path: Path):
    """Fail closed when gh reports MERGED without a valid 40-hex headRefOid."""
    import json

    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f").write_text("base\n")
    _git(primary, "add", ".")
    _git(primary, "commit", "-qm", "base")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    wt = tmp_path / "wtbase" / "missing-oid"
    wt.parent.mkdir()
    _git(primary, "worktree", "add", "-q", "-b", "feat/missing-oid", str(wt), "main")
    (wt / "a.txt").write_text("c1\n")
    _git(wt, "add", "a.txt")
    _git(wt, "commit", "-qm", "c1")
    _age_wt(wt, hours=48)

    env = _install_fake_gh(tmp_path, json.dumps({"state": "MERGED"}))
    env["PHASE_LOOP_WORKTREES_BASE"] = str(tmp_path / "wtbase")

    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert "no valid headRefOid" in (res.stdout + res.stderr)
    assert wt.exists()
    assert "feat/missing-oid" in _git(primary, "branch", "--list", "feat/missing-oid")


def test_prune_respects_recency_and_live_cwd_gates(worktree_layout):
    """Consiliency/agent-harness#1354: prune_merged_worktrees.sh keeps fresh or
    live-cwd worktrees and prunes once inactive and past --min-age-hours."""
    import sys

    primary = worktree_layout["primary"]
    linked = worktree_layout["linked"]
    env = {
        **os.environ,
        "PHASE_LOOP_WORKTREES_BASE": str(worktree_layout["base"]),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }

    # Fresh worktree: KEPT by recency gate.
    res_fresh = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res_fresh.returncode == 0, res_fresh.stderr
    assert "recent activity" in (res_fresh.stdout + res_fresh.stderr)
    assert linked.exists()

    # Aged worktree with live process cwd: KEPT by liveness gate.
    _age_wt(linked, hours=48)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=linked)
    try:
        res_live = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
        assert res_live.returncode == 0, res_live.stderr
        assert "active process cwd inside worktree" in (res_live.stdout + res_live.stderr)
        assert linked.exists()
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    # Once inactive and aged: pruned + branch deleted.
    res_pruned = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res_pruned.returncode == 0, res_pruned.stderr
    assert not linked.exists(), res_pruned.stdout + res_pruned.stderr
    assert "feat/merged" not in _git(primary, "branch", "--list", "feat/merged")


def test_prune_keeps_untracked_file_even_with_show_untracked_files_no(worktree_layout):
    """Codex R1 P1: status.showUntrackedFiles=no must not blind prune_merged_worktrees.sh."""
    primary = worktree_layout["primary"]
    linked = worktree_layout["linked"]
    _git(primary, "config", "status.showUntrackedFiles", "no")
    (linked / "only-copy.txt").write_text("unsaved\n")
    _age_wt(linked, hours=48)
    env = {
        **os.environ,
        "PHASE_LOOP_WORKTREES_BASE": str(worktree_layout["base"]),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert "dirty tree" in (res.stdout + res.stderr)
    assert linked.exists()


def test_prune_ignores_stdout_from_failing_gh_command(tmp_path: Path):
    """Codex R1 P2: non-zero exit from gh pr view must fail closed even if stdout
    looks like merged JSON."""
    import json

    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f").write_text("base\n")
    _git(primary, "add", ".")
    _git(primary, "commit", "-qm", "base")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    wt = tmp_path / "wtbase" / "gh-fail"
    wt.parent.mkdir()
    _git(primary, "worktree", "add", "-q", "-b", "feat/gh-fail", str(wt), "main")
    (wt / "a.txt").write_text("c1\n")
    _git(wt, "add", "a.txt")
    _git(wt, "commit", "-qm", "c1")
    tip = _git(wt, "rev-parse", "HEAD").strip()
    _age_wt(wt, hours=48)

    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    payload = json.dumps({"state": "MERGED", "headRefOid": tip})
    gh.write_text(f"#!/usr/bin/env bash\necho '{payload}'\nexit 1\n", encoding="utf-8")
    gh.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "PHASE_LOOP_WORKTREES_BASE": str(tmp_path / "wtbase"),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }

    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert wt.exists(), "failing gh command authorized pruning"
    assert "feat/gh-fail" in _git(primary, "branch", "--list", "feat/gh-fail")


def test_delete_branch_if_safe_refuses_moved_tip_and_checked_out_branch(worktree_layout):
    """Codex R1 P1: delete_branch_if_safe uses atomic compare-and-delete on expected_tip
    and refuses when the branch is checked out in any worktree or moved to a new commit."""
    primary = worktree_layout["primary"]
    linked = worktree_layout["linked"]
    old_tip = _git(primary, "rev-parse", "refs/heads/feat/merged").strip()
    main_oid = _git(primary, "rev-parse", "refs/remotes/origin/main").strip()

    # 1. While checked out in `linked`, delete_branch_if_safe must refuse.
    res_co = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/merged "{old_tip}" ancestor_main "{main_oid}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_co.returncode == 0, res_co.stderr
    assert res_co.stdout.strip() == "REFUSED"
    assert "feat/merged" in _git(primary, "branch", "--list", "feat/merged")

    # 2. Remove linked worktree, advance feat/merged to a new commit, then call
    #    delete_branch_if_safe with old_tip: atomic update-ref -d must refuse and keep new_tip.
    _git(primary, "worktree", "remove", "--force", str(linked))
    _git(primary, "checkout", "-q", "feat/merged")
    (primary / "extra.txt").write_text("concurrent commit\n")
    _git(primary, "add", "extra.txt")
    _git(primary, "commit", "-qm", "concurrent commit")
    new_tip = _git(primary, "rev-parse", "HEAD").strip()
    _git(primary, "checkout", "-q", "main")

    res_moved = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/merged "{old_tip}" ancestor_main "{main_oid}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_moved.returncode == 0, res_moved.stderr
    assert res_moved.stdout.strip() == "REFUSED"
    assert _git(primary, "rev-parse", "refs/heads/feat/merged").strip() == new_tip

    # 3. Positive control: matching tip on un-checked-out merged branch deletes cleanly.
    _git(primary, "update-ref", "refs/heads/feat/merged", old_tip)
    res_ok = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/merged "{old_tip}" ancestor_main "{main_oid}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_ok.returncode == 0, res_ok.stderr
    assert res_ok.stdout.strip() == "DEL"
    assert "feat/merged" not in _git(primary, "branch", "--list", "feat/merged")

    # 4. Without the proven main commit there is no proof, even for a merged tip.
    _git(primary, "update-ref", "refs/heads/feat/merged", old_tip)
    res_unproven = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/merged "{old_tip}" ancestor_main "" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_unproven.stdout.strip() == "REFUSED"


def _just_before(tmp_path: Path, command: str, body: str) -> None:
    """Put a `git` first on PATH that runs <body> once, just before `git ... <command>`."""
    stub = tmp_path / "fake-bin" / "git"
    stub.write_text(
        f'#!/usr/bin/env bash\nif [[ "$*" == *"{command}"* && ! -e "{tmp_path}/ran" ]]; then\n'
        f'touch "{tmp_path}/ran"\n{body}\nfi\nexec "{shutil.which("git")}" "$@"\n', encoding="utf-8")
    stub.chmod(0o755)


def _sweep_env(layout: dict[str, Path], tmp_path: Path) -> dict[str, str]:
    env = _install_fake_gh(tmp_path, "{}")
    env["PHASE_LOOP_WORKTREES_BASE"] = str(layout["base"])
    return env


@pytest.mark.parametrize("case", [
    "fetch_fails", "narrow_refspec", "shallow_remote", "shadowing_branch",
    "directory_named_origin", "origin_without_url", "replaced_history", "grafts_file",
])
def test_prune_never_trusts_a_local_origin_main(worktree_layout, tmp_path: Path, case: str):
    """Consiliency/agent-harness#2827: a local origin/main that holds an unmerged commit
    must not prove a merge, whatever the fetch did or did not update. Neither may other
    local state: a directory that Git reads as the remote, or rewritten local history."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    origin = tmp_path / "origin.git"
    _git(linked, "commit", "-q", "--allow-empty", "-m", "unmerged")
    tip = _git(linked, "rev-parse", "HEAD").strip()
    _git(primary, "update-ref", "refs/remotes/origin/main", tip)
    if case == "fetch_fails":
        _git(primary, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    elif case == "narrow_refspec":
        _git(primary, "config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
    elif case == "shallow_remote":
        # The new commits exist only on the remote, so Git refuses to move origin/main to a
        # shallow history but still reports the fetch as successful.
        _git(tmp_path, "clone", "-q", str(origin), "peer")
        for name in ("second", "third"):
            _git(tmp_path / "peer", "commit", "-q", "--allow-empty", "-m", name)
        _git(tmp_path / "peer", "push", "-q", "origin", "main")
        _git(tmp_path, "clone", "-q", "--bare", "--depth=1", origin.as_uri(), "shallow.git")
        _git(primary, "remote", "set-url", "origin", (tmp_path / "shallow.git").as_uri())
    elif case in ("directory_named_origin", "origin_without_url"):
        _git(primary, "remote", "remove", "origin")
        if case == "origin_without_url":
            _git(primary, "config", "remote.origin.prune", "true")
        _git(primary, "clone", "-q", "--bare", ".", "origin")
        _git(primary / "origin", "update-ref", "refs/heads/main", tip)
    elif case in ("replaced_history", "grafts_file"):
        _git(primary, "commit", "-q", "--allow-empty", "-m", "real main")
        _git(primary, "push", "-q", "origin", "main")
        real_main = _git(primary, "rev-parse", "main").strip()
        if case == "replaced_history":
            _git(primary, "replace", "--graft", "main", tip)
        else:
            (primary / ".git" / "info").mkdir(exist_ok=True)
            (primary / ".git" / "info" / "grafts").write_text(f"{real_main} {tip}\n")
    else:
        _git(primary, "branch", "origin/main", tip)
    _age_wt(linked)

    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
        env=_sweep_env(worktree_layout, tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert linked.exists(), res.stdout + res.stderr
    assert _git(primary, "rev-parse", "refs/heads/feat/merged").strip() == tip


@pytest.mark.parametrize("case", [
    "worktree", "registered_through_symlink", "newline_in_path", "locked_alias_folder",
    "outer_moved", "clone", "bare_clone", "bare_clone_without_sh", "bare_clone_objects_elsewhere",
    "separate_git_dir", "unreadable_folder", "search_killed", "outer_through_symlink_and_dotdot",
])
def test_prune_keeps_a_worktree_that_contains_another_checkout(
    worktree_layout, tmp_path: Path, case: str,
):
    """Removing the outer worktree would delete the inner checkout, which git status hides
    when its folder is ignored. The paths Git has recorded cannot always reveal it."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text(".claude/\n")
    inner = linked / ".claude" / "worktrees" / "inner"
    aliases = tmp_path / "aliases"
    locked = None
    if case == "clone":
        _git(primary, "clone", "-q", str(tmp_path / "origin.git"), str(inner))
    elif case.startswith("bare_clone"):
        _git(primary, "clone", "-q", "--bare", str(tmp_path / "origin.git"), str(inner))
        if case == "bare_clone_objects_elsewhere":
            # What `git clone --bare` leaves when GIT_OBJECT_DIRECTORY is set.
            (inner / "objects").rename(tmp_path / "objects")
    elif case == "separate_git_dir":
        inner.parent.mkdir(parents=True)
        _git(primary, "init", "-q", f"--separate-git-dir={inner}", str(tmp_path / "elsewhere"))
    elif case in ("registered_through_symlink", "newline_in_path", "locked_alias_folder"):
        alias = aliases / ("in\nner" if case == "newline_in_path" else "inner")
        _git(primary, "worktree", "add", "-q", "-b", "feat/inner", str(alias), "main")
        inner.parent.mkdir(parents=True)
        alias.rename(inner)
        alias.symlink_to(inner, target_is_directory=True)
        listed = _git(primary, "worktree", "list", "--porcelain", "-z")
        assert f"worktree {alias}\0" in listed and str(inner) not in listed
        locked = aliases if case == "locked_alias_folder" else None
    else:
        _git(primary, "worktree", "add", "-q", "-b", "feat/inner", str(inner), "main")
    (inner / "notes.txt").write_text("uncommitted\n")
    if case == "outer_moved":
        moved = linked.with_name("moved")
        _git(primary, "worktree", "move", str(linked), str(moved))
        inner, linked = moved / inner.relative_to(linked), moved
    elif case == "unreadable_folder":
        locked = inner.parent
    elif case == "outer_through_symlink_and_dotdot":
        # Read as text, this path is an empty folder. Git and the kernel follow the symlink.
        (linked.parent / "stub").mkdir()
        (tmp_path / "alias").symlink_to(linked.parent / "stub", target_is_directory=True)
        (tmp_path / linked.name).mkdir(exist_ok=True)
        recorded = tmp_path / "alias" / ".." / linked.name
        assert recorded.samefile(linked) and not (tmp_path / linked.name).samefile(linked)
        git_dir = Path(_git(linked, "rev-parse", "--absolute-git-dir").strip())
        (git_dir / "gitdir").write_text(f"{recorded}/.git\n")
        assert f"worktree {recorded}\n" in _git(primary, "worktree", "list", "--porcelain")
    assert not _git(linked, "status", "--porcelain").strip()
    _age_wt(linked)
    env = _sweep_env(worktree_layout, tmp_path)
    if case == "bare_clone_without_sh":
        stub = tmp_path / "fake-bin" / "sh"
        stub.write_text("#!/usr/bin/env bash\nexit 127\n", encoding="utf-8")
        stub.chmod(0o755)
    elif case == "search_killed":
        # Kill the shell that runs the whole check, so that it reports nothing at all.
        stub = tmp_path / "fake-bin" / "find"
        stub.write_text('#!/usr/bin/env bash\nkill -9 "$(ps -o ppid= -p "$PPID" | tr -d " ")"\n',
                        encoding="utf-8")
        stub.chmod(0o755)
    if locked:
        locked.chmod(0)
    try:
        res = subprocess.run(
            ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
            env=env,
        )
    finally:
        if locked:
            locked.chmod(0o755)
    assert res.returncode == 0, res.stderr
    assert "contains another Git checkout" in res.stderr
    assert (inner / "notes.txt").read_text() == "uncommitted\n"


def test_prune_reads_replaced_objects_when_it_checks_for_untracked_files(
    worktree_layout, tmp_path: Path,
):
    """Only the merge proof ignores `git replace`. With a skip-worktree .gitignore, status
    reads the ignore rules from the replaced object, and must show the untracked file."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    ignore = linked / ".gitignore"
    ignore.write_text("notes.txt\n")
    _git(linked, "add", ".gitignore")
    _git(linked, "commit", "-q", "-m", "ignore notes")
    _git(linked, "push", "-q", "origin", "HEAD:main")
    _git(primary, "replace", _git(linked, "rev-parse", "HEAD:.gitignore").strip(),
         _git(linked, "rev-parse", "HEAD:f").strip())
    _git(linked, "update-index", "--skip-worktree", ".gitignore")
    ignore.unlink()
    (linked / "notes.txt").write_text("uncommitted\n")
    status = ("status", "--porcelain", "--untracked-files=normal")
    assert _git(linked, *status).strip() == "?? notes.txt"
    assert not _git(linked, "--no-replace-objects", *status).strip()
    _age_wt(linked)

    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
        env=_sweep_env(worktree_layout, tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert (linked / "notes.txt").read_text() == "uncommitted\n"


def test_primary_worktree_reads_the_whole_list():
    """Stopping early breaks Git's pipe, and `pipefail` then ends the script with status 141."""
    res = _source_and_eval(
        "git() { printf 'worktree /first\\nworktree /one\\0'; for i in {1..20000}; do printf 'worktree /%s\\0' $i; done; }\n"
        "primary_worktree; echo \" rc=$?\"\n"
        "git() { return 129; }\nprimary_worktree || echo failed\n"  # an older Git has no `-z`
    )
    assert res.stdout == "/first\nworktree /one rc=0\nfailed\n", res.stdout + res.stderr


def test_prune_reads_worktree_names_with_newlines(worktree_layout, tmp_path: Path):
    """One name must not read as two worktrees, or as a name without its last newline."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text("linked/\nbuild/\n")
    # As text, this record also names `linked`, which Git reads as the end of another path.
    _git(primary, "worktree", "add", "-q", "-b", "feat/other", str(tmp_path / "other\nworktree linked"), "main")
    (primary / "linked").mkdir()
    _age_wt(primary / "linked")
    _git(primary, "clone", "-q", str(tmp_path / "origin.git"), str(linked / "build"))
    (linked / "build" / "notes.txt").write_text("uncommitted\n")
    live_wt, idle_wt = tmp_path / "live\n", tmp_path / "idle\n"
    for name, path in (("feat/live", live_wt), ("feat/idle", idle_wt)):
        _git(primary, "worktree", "add", "-q", "-b", name, str(path), "main")
    (live_wt / "build").mkdir()
    for path in (linked, live_wt, idle_wt):
        _age_wt(path)

    script, env = tmp_path / "prune.sh", _sweep_env(worktree_layout, tmp_path)
    live = subprocess.Popen(["sleep", "60"], cwd=live_wt / "build")
    try:
        for tool in ("python3", "missing-python3"):
            script.write_text(_SCRIPT.read_text(encoding="utf-8").replace("python3", tool), encoding="utf-8")
            res = subprocess.run(["bash", str(script)], cwd=primary, capture_output=True, text=True, env=env)
            assert res.returncode == 0, res.stderr
            assert (linked / "build" / "notes.txt").exists(), res.stdout + res.stderr
            assert live_wt.exists() and not idle_wt.exists(), res.stdout + res.stderr
    finally:
        live.kill()
        live.wait()


@pytest.mark.parametrize("who", ["primary", "current"])
def test_prune_does_not_confuse_a_name_with_the_same_name_and_a_newline(
    worktree_layout, tmp_path: Path, who: str,
):
    """`linked` is prunable. The primary, or the current worktree, is `linked` and a newline."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    twin = linked.with_name("linked\n")
    if who == "primary":
        primary = primary.rename(twin)
        _git(primary, "worktree", "repair", str(linked))
    else:
        _git(primary, "worktree", "add", "-q", "-b", "feat/twin", str(twin), "main")
    _age_wt(linked)
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=twin, capture_output=True, text=True,
                         env=_sweep_env(worktree_layout, tmp_path))
    assert res.returncode == 0, res.stderr
    assert twin.exists() and not linked.exists(), res.stdout + res.stderr
    assert "KEEP" not in res.stderr


def test_prune_says_so_when_git_is_too_old_to_list_worktrees(worktree_layout, tmp_path: Path):
    """Git gained `git worktree list -z` in 2.36."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    env = _sweep_env(worktree_layout, tmp_path)
    stub = tmp_path / "fake-bin" / "git"
    stub.write_text(
        f"#!/bin/sh\ncase \" $* \" in *' worktree list '*' -z '*) exit 129;; esac\nexec {shutil.which('git')} \"$@\"\n",
        encoding="utf-8")
    stub.chmod(0o755)
    _age_wt(linked)
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 1 and "Git is 2.36 or later" in res.stderr, res.stdout + res.stderr
    assert linked.exists()


@pytest.mark.parametrize("change", ["rolled_back", "moved_on"])
def test_prune_asks_origin_again_before_it_deletes(worktree_layout, tmp_path: Path, change: str):
    """Main can be rewritten, or move on, after the sweep first asked for its commit."""
    primary, later, bare = worktree_layout["primary"], worktree_layout["linked"], tmp_path / "origin.git"
    first, other = tmp_path / "a", tmp_path / "other"
    _git(primary, "worktree", "add", "-q", "-b", "first", str(first), "main")
    _git(first, "commit", "-q", "--allow-empty", "-m", "pending")
    (later / "f").write_text("feature\n")
    _git(later, "commit", "-q", "-a", "-m", "feature")
    tip = _git(later, "rev-parse", "HEAD").strip()
    _git(later, "push", "-q", "origin", "HEAD:main")
    _git(tmp_path, "clone", "-q", str(bare), str(other))
    _git(other, "commit", "-q", "--allow-empty", "-m", "newer")
    _age_wt(first)
    _age_wt(later)
    env = _sweep_env(worktree_layout, tmp_path)
    old = _git(primary, "rev-parse", "main").strip()
    # The lookup for the first worktree is the moment at which main changes.
    (tmp_path / "fake-bin" / "gh").write_text("#!/usr/bin/env bash\nset -e\n" + {
        "rolled_back": f'git -C "{bare}" update-ref refs/heads/main {old}\n',
        "moved_on": f'git -C "{other}" push -q origin HEAD:main\n',
    }[change] + 'echo "{}"\n')
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0 and first.exists(), res.stderr
    kept = change == "rolled_back"
    assert later.exists() is kept, res.stdout + res.stderr
    assert (tip in _git(primary, "for-each-ref", "refs/heads/feat/merged")) is kept
    assert (f"KEEP:  {later} (branch feat/merged) — unmerged" in res.stderr) is kept


@pytest.mark.parametrize("case", ["lock", "checkout", "mirror"])
def test_prune_checks_the_local_state_after_it_asks_origin(worktree_layout, tmp_path: Path, case: str):
    """The answer can take a while. What changes locally in that time must still count."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    bare = tmp_path / "origin.git"
    _git(linked, "commit", "-q", "--allow-empty", "-m", "feature")
    tip = _git(linked, "rev-parse", "HEAD").strip()
    _git(linked, "push", "-q", "origin", "HEAD:main")
    new = _git(primary, "commit-tree", "main^{tree}", "-m", "replacement").strip()
    _git(primary, "push", "-q", "origin", f"{new}:refs/heads/spare")
    _age_wt(linked)
    when, action = {
        # The third question is the one just before the local checks.
        "lock": ("[ $(wc -l < calls) -eq 3 ]", f'touch "{primary}/.git/worktrees/linked/index.lock"'),
        "checkout": (f'[ ! -d "{linked}" ]', f'git -C "{primary}" checkout -q feat/merged'),
        "mirror": ("[ $(wc -l < calls) -eq 3 ]", f'git -C "{bare}" update-ref refs/heads/main {new}'),
    }[case]
    if case == "mirror":  # Git does not update a branch that is checked out
        _git(primary, "checkout", "-q", "-b", "driver")
        _git(primary, "config", "remote.origin.fetch", "+refs/heads/*:refs/heads/*")
        _git(primary, "config", "remote.origin.tagOpt", "--tags")
        _git(bare, "update-ref", "refs/tags/remote-tag", new)
    refs = _git(primary, "for-each-ref")
    serve = tmp_path / "serve"
    serve.write_text(f'#!/usr/bin/env bash\ncd "{tmp_path}"\necho call >> calls\n'
                     f'if {when} && [ ! -f ran ]; then\n{action}\ntouch ran\nfi\nexec git upload-pack "$@"\n')
    serve.chmod(0o755)
    _git(primary, "config", "remote.origin.uploadpack", str(serve))
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
                         env=_sweep_env(worktree_layout, tmp_path))
    assert res.returncode == 0 and (tmp_path / "ran").exists(), res.stdout + res.stderr
    assert _git(primary, "rev-parse", "refs/heads/feat/merged").strip() == tip, res.stdout + res.stderr
    assert _git(primary, "for-each-ref") == refs, "the fetch changed a ref"
    assert linked.exists() is (case != "checkout"), res.stdout + res.stderr


@pytest.mark.parametrize("change", ["index_lock", "worktree_lock", "keep_file"])
def test_prune_checks_for_use_after_the_slow_search(worktree_layout, tmp_path: Path, change: str):
    """`git worktree remove` does not look at an index lock or an ignored `.keep`."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text(".keep\n")
    _age_wt(linked)
    stub = tmp_path / "fake-bin" / "find"
    env = _sweep_env(worktree_layout, tmp_path)
    record = primary / ".git" / "worktrees" / "linked"
    target = {"index_lock": record / "index.lock", "worktree_lock": record / "locked", "keep_file": linked / ".keep"}[change]
    stub.write_text(f'#!/usr/bin/env bash\ntouch "{target}"\n')
    stub.chmod(0o755)
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0 and linked.exists(), res.stdout + res.stderr
    assert "PRUNE:" not in res.stdout and "KEEP:" in res.stderr, res.stdout + res.stderr


@pytest.mark.parametrize("change", ["detached_commit", "branch_commit", "core_worktree"])
def test_prune_reads_the_worktree_again_before_it_deletes(worktree_layout, tmp_path: Path, change: str):
    """A clean tree is not enough: `git worktree remove` would drop a commit on a detached HEAD."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    other = tmp_path / "other"
    _git(primary, "worktree", "add", "-q", "-b", "other", str(other), "main")
    _git(primary, "config", "extensions.worktreeConfig", "true")
    _age_wt(linked)
    env = _sweep_env(worktree_layout, tmp_path)
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    command, body = {
        "detached_commit": ("symbolic-ref", f'git -C "{linked}" checkout -q --detach; git -C "{linked}" commit -q --allow-empty -m new'),
        "branch_commit": ("symbolic-ref", f'git -C "{linked}" commit -q --allow-empty -m new'),
        "core_worktree": ("merge-base", f'git -C "{other}" config --worktree core.worktree "{linked}/build"'),
    }[change]
    _just_before(tmp_path, command, body)
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert linked.exists(), res.stdout + res.stderr
    assert ("core.worktree is set" if change == "core_worktree" else "changed during the sweep") in res.stderr
    if change != "core_worktree":
        assert _git(linked, "log", "-1", "--format=%s").strip() == "new"


@pytest.mark.parametrize("case", ["symbolic_ref", "bisect_at_a_stale_path", "damaged_record"])
def test_prune_never_deletes_a_branch_that_another_checkout_needs(worktree_layout, tmp_path: Path, case: str):
    """Each change comes after the worktree is gone and before its branch is deleted."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    needed = "refs/heads/feat/merged"
    if case == "symbolic_ref":
        needed = "refs/heads/main"
        change = f"git -C '{primary}' symbolic-ref refs/heads/feat/merged {needed}"
    else:
        outer, peer = tmp_path / "outer", tmp_path / "outer" / "peer"
        _git(primary, "worktree", "add", "-q", "--detach", str(outer))
        _git(primary, "worktree", "add", "-q", "--detach", str(peer))
        if case == "bisect_at_a_stale_path":
            for _ in range(2):
                _git(linked, "commit", "-q", "--allow-empty", "-m", "more")
            _git(linked, "push", "-q", "origin", "HEAD:main")
            _git(primary, "worktree", "move", str(outer), str(tmp_path / "moved"))
            peer = tmp_path / "moved" / "peer"
            change = f"git -C '{peer}' switch -q feat/merged && git -C '{peer}' bisect start HEAD HEAD~2"
        else:
            (primary / ".git" / "worktrees" / "peer" / "gitdir").unlink()
            change = f"git -C '{peer}' switch -q feat/merged"
    tip = _git(primary, "rev-parse", needed)
    _age_wt(linked)
    origin = tmp_path / "answer"
    origin.write_text(
        f"#!/bin/sh\nif [ ! -d '{linked}' ] && mkdir '{tmp_path}/ran' 2>/dev/null; then\n"
        f"  ({change}) >&2 || exit 1\nfi\nexec git upload-pack \"$@\"\n"
    )
    origin.chmod(0o755)
    _git(primary, "config", "remote.origin.uploadpack", str(origin))
    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, env=_sweep_env(worktree_layout, tmp_path),
        capture_output=True, text=True, check=True,
    )
    assert (tmp_path / "ran").exists(), res.stdout + res.stderr
    assert _git(primary, "for-each-ref", "--format=%(objectname)", needed) == tip, res.stdout + res.stderr


def test_delete_branch_if_safe_asks_origin_again(worktree_layout, tmp_path: Path):
    """An old answer about main does not prove that the branch is still merged."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    _git(linked, "commit", "-q", "--allow-empty", "-m", "feature")
    tip = _git(linked, "rev-parse", "HEAD").strip()
    _git(linked, "checkout", "-q", "--detach")
    call = f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\ndelete_branch_if_safe feat/merged {tip} ancestor_main {tip} && echo DEL || echo REFUSED'
    for expected in ("REFUSED", "DEL"):
        res = subprocess.run(["bash", "-c", call], cwd=primary, capture_output=True, text=True)
        assert res.stdout.strip() == expected, res.stderr
        _git(linked, "push", "-q", "origin", "HEAD:main")


@pytest.mark.parametrize("flags,extra", [
    ([], {}),
    (["-x"], {}),
    ([], {"GIT_CONFIG_PARAMETERS": "'maintenance.auto'='true' 'user.name'='it'\\''s'"}),
], ids=["plain", "xtrace", "caller_config"])
def test_prune_does_not_start_git_maintenance(worktree_layout, tmp_path: Path, flags, extra):
    """After a fetch it can delete the old record of a worktree that was moved."""
    trace = tmp_path / "trace"
    env = {**_sweep_env(worktree_layout, tmp_path), "GIT_TRACE": str(trace), **extra}
    _age_wt(worktree_layout["linked"])
    res = subprocess.run(["bash", *flags, str(_SCRIPT)], cwd=worktree_layout["primary"], capture_output=True, text=True, env=env)
    assert res.returncode == 0 and not worktree_layout["linked"].exists(), res.stdout + res.stderr
    log = trace.read_text(errors="replace")
    assert "fetch" in log
    assert "maintenance run" not in log and "gc --auto" not in log


def test_git_in_the_script_never_starts_maintenance(tmp_path: Path):
    """In a partial clone, any command can fetch a missing file and then start maintenance."""
    origin, clone, trace = tmp_path / "origin", tmp_path / "clone", tmp_path / "trace"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "uploadpack.allowFilter", "true")
    (origin / "f").write_text("text\n")
    _git(origin, "add", "f")
    _git(origin, "commit", "-q", "-m", "init")
    _git(tmp_path, "clone", "-q", "--no-checkout", "--filter=blob:none", origin.as_uri(), str(clone))
    res = subprocess.run(
        ["bash", "-c", f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\ngit cat-file -p main:f'],
        cwd=clone, capture_output=True, text=True, env={**os.environ, "GIT_TRACE": str(trace)},
    )
    assert res.stdout == "text\n", res.stderr
    log = trace.read_text(errors="replace")
    assert "--filter=blob:none" in log and "maintenance run" not in log


def test_prune_reads_a_name_that_ends_in_part_of_a_character(worktree_layout, tmp_path: Path):
    """In a UTF-8 locale Bash can take the NUL after such a name as part of the character."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    odd = os.fsencode(tmp_path / "a") + b"\xe3"
    try:
        subprocess.run(["git", "worktree", "add", "-q", "-b", "feat/odd", odd, "main"], cwd=primary,
                       check=True, capture_output=True)
        os.stat(odd)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("this file system does not accept the name")
    after = tmp_path / "b"
    _git(primary, "worktree", "add", "-q", "-b", "feat/after", str(after), "main")
    res = subprocess.run(["bash", str(_SCRIPT), "--min-age-hours", "0"], cwd=primary, capture_output=True,
                         env={**_sweep_env(worktree_layout, tmp_path), "LC_ALL": "C.UTF-8"})
    assert res.returncode == 0, res.stderr
    assert not (os.path.exists(odd) or after.exists() or linked.exists()), res.stdout + res.stderr


def test_physical_dir_reads_a_path_as_the_kernel_does(tmp_path: Path):
    here = tmp_path.resolve()
    (here / "real\n").mkdir()
    (here / "alias").symlink_to(here / "real\n", target_is_directory=True)
    res = _source_and_eval(
        f"physical_dir '/{here}'; echo; physical_dir '{here}/alias'; echo\n"
        "for p in '' - /no/such/folder; do physical_dir \"$p\" || echo refused; done\n"
    )
    assert res.stdout == f"{here}/\n{here}/real\n/\n" + "refused\n" * 3, res.stdout + res.stderr


def test_tip_comparison_reads_the_whole_commit_id():
    """IDs that only share a prefix differ, even if a tool such as `tr` is broken."""
    ids = f'"{"a" * 40}" "a{"b" * 39}"'
    res = _source_and_eval(
        f"tr() {{ head -c 1; return 1; }}\ntip_incorporated_in_head {ids} && echo MERGED || echo REFUSED\n"
    )
    assert res.stdout.strip() == "REFUSED", res.stderr


@pytest.mark.parametrize("case", [
    "other_inside", "other_above", "other_inherited", "other_dir_unreadable", "other_config_unreadable",
    "other_hidden", "other_hidden_twice", "other_newline", "primary_inside", "primary_above", "itself_elsewhere",
])
def test_prune_keeps_everything_when_core_worktree_is_used(worktree_layout, tmp_path: Path, case: str):
    """`core.worktree` can put one checkout's files in another's folder, with no .git or HEAD there."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text("build/\nsecret\n")
    other, files = tmp_path / "other", linked / "build"
    if case.startswith("other"):
        _git(primary, "worktree", "add", "-q", "-b", "feat/other", str(other), "main")
        redirected = other
    else:
        redirected = linked if case == "itself_elsewhere" else primary
    if case == "itself_elsewhere":
        files = tmp_path / "files"
        (linked / "f").write_text("uncommitted\n")
    elif case.endswith("_above"):
        files = linked.parent
    elif case == "other_inherited":
        files = linked
    files.mkdir(exist_ok=True)
    _git(primary, "config", "extensions.worktreeConfig", "true")
    if case == "other_inherited":  # from the shared config, which the primary overrides
        _git(primary, "config", "core.worktree", str(files))
        _git(primary, "config", "--worktree", "core.worktree", str(primary))
    else:
        _git(redirected, "config", "--worktree", "core.worktree", str(files))
    assert _git(redirected, "rev-parse", "--show-toplevel").strip() == str(files)
    _git(redirected, "checkout-index", "-af")
    (linked / "secret").write_text("ignored\n")
    _age_wt(linked)

    env = _sweep_env(worktree_layout, tmp_path)
    git_dir = Path(_git(redirected, "rev-parse", "--absolute-git-dir").strip())
    if case.startswith("other_hidden"):  # old Git versions could make such names
        git_dir = git_dir.rename(git_dir.with_name("..other" if case.endswith("twice") else ".other"))
        (other / ".git").write_text(f"gitdir: {git_dir}\n")
        assert _git(other, "rev-parse", "--show-toplevel").strip() == str(files)
    if case == "other_newline":  # the shared Git folder's own name ends in a newline
        (primary / ".git").rename(tmp_path / "common\n")
        (primary / ".git").symlink_to(tmp_path / "common\n", target_is_directory=True)
        assert _git(other, "rev-parse", "--show-toplevel").strip() == str(files)
    locked = {"other_dir_unreadable": git_dir, "other_config_unreadable": git_dir / "config.worktree"}.get(case)
    if locked:
        if os.geteuid() == 0:
            pytest.skip("root ignores permissions")
        mode = locked.stat().st_mode
        locked.chmod(0)
    try:
        res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    finally:
        if locked:
            locked.chmod(mode)
    assert res.returncode == 0, res.stderr
    assert (linked / "secret").exists(), res.stdout + res.stderr
    assert "core.worktree" in res.stderr


def test_prune_keeps_an_edit_made_during_the_search(worktree_layout, tmp_path: Path):
    """Git checks the tree again before it deletes, because removal is not forced."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    _git(primary, "config", "status.showUntrackedFiles", "no")
    _age_wt(linked)
    env = _sweep_env(worktree_layout, tmp_path)
    stub = tmp_path / "fake-bin" / "find"
    stub.write_text(f'#!/usr/bin/env bash\nprintf uncommitted > "{linked}/notes.txt"\n', encoding="utf-8")
    stub.chmod(0o755)

    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert (linked / "notes.txt").read_text() == "uncommitted"
    assert "feat/merged" in _git(primary, "branch", "--list", "feat/merged")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
@pytest.mark.parametrize("dirty", [False, True])
def test_prune_uses_sudo_only_after_a_failed_delete(worktree_layout, tmp_path: Path, dirty: bool):
    """Git reports a permission warning for an unreadable folder and for a refused dirty tree
    alike. Only a delete that Git started and could not finish may escalate."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text("build/\n")
    locked = linked / "build"
    locked.mkdir()
    (locked / "output.txt").write_text("foreign\n")
    env = _sweep_env(worktree_layout, tmp_path)
    fake = tmp_path / "fake-bin"
    (fake / "sudo").write_text(
        f'#!/usr/bin/env bash\nshift\necho called >> "{tmp_path}/sudo.log"\n'
        f'chmod -R u+rwx "{locked}"\nexec "$@"\n', encoding="utf-8")
    (fake / "sudo").chmod(0o755)
    if dirty:
        # The folder becomes unreadable and an edit appears after the script's own checks.
        (fake / "find").write_text(
            f'#!/usr/bin/env bash\nmkdir -p "{linked}/new"; echo uncommitted > "{linked}/f"\n'
            f'chmod 000 "{linked}/new"\n', encoding="utf-8")
        (fake / "find").chmod(0o755)
    _age_wt(linked)
    locked.chmod(0o555)
    try:
        res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    finally:
        for folder in (locked, linked / "new"):
            if folder.exists():
                folder.chmod(0o755)
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "sudo.log").exists() is not dirty, res.stderr
    assert linked.exists() is dirty, res.stderr
    if dirty:
        assert (linked / "f").read_text() == "uncommitted\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_prune_keeps_other_worktrees_records_after_the_sudo_fallback(worktree_layout, tmp_path: Path):
    """A worktree inside one that was moved has a stale record, which holds its submodule commits."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    outer, moved = tmp_path / "outer", tmp_path / "moved"
    _git(primary, "worktree", "add", "-q", "-b", "outer", str(outer), "main")
    _git(primary, "worktree", "add", "-q", "-b", "inner", str(outer / "build" / "inner"), "main")
    _git(primary, "worktree", "move", str(outer), str(moved))
    record = primary / ".git" / "worktrees" / "inner"
    (record / "modules" / "sub").mkdir(parents=True)
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text("build/\n")
    locked = linked / "build"
    locked.mkdir()
    (locked / "output.txt").write_text("foreign\n")
    env = _sweep_env(worktree_layout, tmp_path)
    sudo = tmp_path / "fake-bin" / "sudo"
    sudo.write_text(f'#!/usr/bin/env bash\nshift\nchmod -R u+rwx "{locked}"\nexec "$@"\n', encoding="utf-8")
    sudo.chmod(0o755)
    _age_wt(linked)
    _age_wt(moved)
    locked.chmod(0o555)
    try:
        res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    finally:
        if locked.exists():
            locked.chmod(0o755)
    assert res.returncode == 0, res.stderr
    assert not linked.exists() and "using confined" in res.stderr, res.stdout + res.stderr
    assert str(linked) not in _git(primary, "worktree", "list", "--porcelain")
    assert moved.is_dir() and (record / "modules" / "sub").is_dir(), res.stdout


@pytest.mark.parametrize("case", ["own_name", "folder_name", "lock_reason"])
def test_prune_never_uses_sudo_because_of_text_in_a_refusal(worktree_layout, tmp_path: Path, case: str):
    """Git prints names and lock reasons when it refuses. They must not pass for its error."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    if case == "own_name":
        moved = linked.with_name("a\nerror: failed to delete 'b': Permission denied\nc")
        _git(primary, "worktree", "move", str(linked), str(moved))
        linked = moved
    _age_wt(linked)
    forged = f"error: failed to delete '{linked}': Permission denied"
    folder = f"{linked}/a\n{forged}\nb"
    env = _sweep_env(worktree_layout, tmp_path)
    env.update(FORGED=forged, FOLDER=folder, LINKED=str(linked), PRIMARY=str(primary))
    late = {  # after all of the script's own checks
        "own_name": "",
        "folder_name": 'mkdir -p "$FOLDER"; chmod 0 "$FOLDER"',
        "lock_reason": 'git -C "$PRIMARY" worktree lock --reason "no\n$FORGED\nno" "$LINKED"',
    }[case]
    _just_before(tmp_path, "worktree remove", f'echo uncommitted > "$LINKED/f"\n{late}')
    stub = tmp_path / "fake-bin" / "sudo"
    stub.write_text(f'#!/usr/bin/env bash\ntouch "{tmp_path}/sudo-ran"; exit 1\n', encoding="utf-8")
    stub.chmod(0o755)
    try:
        res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True, env=env)
    finally:
        if case == "folder_name":
            Path(folder).chmod(0o755)
    assert res.returncode == 0, res.stderr
    assert (linked / "f").read_text() == "uncommitted\n"
    assert "git worktree remove failed" in res.stderr
    assert not (tmp_path / "sudo-ran").exists(), res.stderr


def test_prune_keeps_the_worktree_when_the_process_check_fails(worktree_layout, tmp_path: Path):
    """A broken python3 must not read as `no live process`."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    env = _sweep_env(worktree_layout, tmp_path)
    stub = tmp_path / "fake-bin" / "python3"
    stub.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    stub.chmod(0o755)

    res = subprocess.run(
        ["bash", str(_SCRIPT), "--min-age-hours", "0"], cwd=primary, capture_output=True, text=True, env=env,
    )
    assert res.returncode == 0, res.stderr
    assert linked.exists(), res.stdout + res.stderr


@pytest.mark.parametrize("case", [
    "busybox", "busybox_idle", "busybox_self_through_symlink", "no_python3", "no_python3_idle",
    "no_python3_or_readlink", "empty_proc", "empty_proc_no_python3", "lsof", "lsof_idle", "lsof_silent",
    "lsof_fails_late", "lsof_without_this_process", "lsof_name_cut_short", "no_python3_readlink_killed", "no_lsof",
])
def test_prune_never_misses_a_process_because_a_tool_differs(worktree_layout, tmp_path: Path, case: str):
    """If the check cannot work or is cut short, the worktree counts as in use."""
    if not case.startswith(("lsof", "no_lsof")) and not Path("/proc/self/cwd").exists():
        pytest.skip("needs /proc")
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    env, tools = _sweep_env(worktree_layout, tmp_path), tmp_path / "fake-bin"
    # BusyBox reads `-m` and `--` as missing files: it prints the real path and then fails.
    stubs = {"realpath": 'for last; do :; done\nreadlink -f "$last"\nexit 1\n'}
    script, text = tmp_path / "prune.sh", _SCRIPT.read_text(encoding="utf-8")
    if "no_python3" in case:
        text = text.replace("python3", "missing-python3")
    if case == "no_python3_or_readlink":
        stubs["readlink"] = "exit 127\n"
    elif case == "no_python3_readlink_killed":
        real = shutil.which("readlink")
        stubs["readlink"] = f"r=$({real} \"$@\") || exit\n[ \"$r\" != '{linked}' ] || kill -9 $$\necho \"$r\"\n"
    elif case.startswith("empty_proc"):
        (tmp_path / "proc").mkdir()
        text = text.replace("/proc", str(tmp_path / "proc"))
    elif "lsof" in case:
        text = text.replace("/proc", str(tmp_path / "no-proc"))
        # The real lsof writes a backslash as two, and `é` as \\xc3\\xa9 in the C locale.
        moved = linked.with_name("café \\x")
        _git(primary, "worktree", "move", str(linked), str(moved))
        linked = moved
        escape = r"sed 's/\\/\\\\/g; s/é/\\xc3\\xa9/g'"
        everyone = "ps -A -o pid= | while read -r p; do printf 'p%s\\nfcwd\\nn/\\n' $p; done\n"
        inside = f"printf 'p1\\nfcwd\\nn%s/sub\\n' '{linked}' | {escape}\n"
        stubs["lsof"] = f"case \"$*\" in *-p*) printf 'p1\\nfcwd\\nn%s\\n' \"$(pwd -P)\" | {escape}; exit;; esac\n" + {
            "lsof": everyone + inside, "lsof_idle": everyone, "lsof_silent": "exit 1\n",
            "lsof_fails_late": everyone + "exit 1\n", "lsof_without_this_process": "printf 'p1\\nfcwd\\nn/\\n'\n",
            "lsof_name_cut_short": everyone + inside, "no_lsof": "",
        }[case]
        if case == "lsof_name_cut_short":
            stubs["lsof"] = "case \"$*\" in *-p*) printf 'p1\\nn/cut\\n'; kill -9 $$;; esac\n" + stubs["lsof"]
        if case == "no_lsof":
            text = text.replace("lsof", "missing-lsof")
    for name, body in stubs.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
        (tools / name).chmod(0o755)
    script.write_text(text, encoding="utf-8")
    start = primary
    if case == "busybox_self_through_symlink":
        (tmp_path / "alias").symlink_to(linked.parent, target_is_directory=True)
        git_dir = Path(_git(linked, "rev-parse", "--absolute-git-dir").strip())
        (git_dir / "gitdir").write_text(f"{tmp_path / 'alias' / linked.name}/.git\n")
        start = linked
    _age_wt(linked)

    live = subprocess.Popen(["sleep", "60"], cwd=linked) if case in (
        "busybox", "no_python3", "no_python3_readlink_killed") else None
    try:
        res = subprocess.run(["bash", str(script)], cwd=start, capture_output=True, text=True, env=env)
    finally:
        if live:
            live.kill()
            live.wait()
    assert res.returncode == 0, res.stderr
    assert linked.exists() is not case.endswith("idle"), res.stdout + res.stderr
    if start == primary and linked.exists():
        assert "active process cwd" in res.stderr


@pytest.mark.parametrize("filled", [False, True])
def test_prune_handles_a_submodule_that_was_never_initialised(
    worktree_layout, tmp_path: Path, filled: bool,
):
    """An empty submodule folder does not block. Git status hides files placed in one."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    tip = _git(primary, "rev-parse", "HEAD").strip()
    _git(linked, "update-index", "--add", "--cacheinfo", f"160000,{tip},sub")
    _git(linked, "commit", "-q", "-m", "add submodule")
    _git(linked, "push", "-q", "origin", "HEAD:main")
    (linked / "sub").mkdir()
    if filled:
        (linked / "sub" / "notes.txt").write_text("uncommitted\n")
    assert not _git(linked, "status", "--porcelain", "--untracked-files=normal").strip()
    _age_wt(linked)

    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
        env=_sweep_env(worktree_layout, tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert linked.exists() is filled, res.stdout + res.stderr


@pytest.mark.parametrize("variable", [
    "CDPATH", "GIT_CONFIG", "GIT_DIR", "SHELLOPTS", "BASHOPTS", "PWD", "GLOBIGNORE",
    "BASH_ENV", "BASH_FUNC_git%%",
])
def test_prune_reads_this_repository_whatever_is_exported(worktree_layout, tmp_path: Path, variable: str):
    """An exported variable must not send the checks elsewhere or blind them. PWD stands for a
    start through a symlink in another repository: Bash trusts it for a relative `cd`."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    other = tmp_path / "other"
    _git(primary, "worktree", "add", "-q", "-b", "feat/other", str(other), "main")
    _git(primary, "config", "extensions.worktreeConfig", "true")
    _git(other, "config", "--worktree", "core.worktree", str(linked / "build"))
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    _git(decoy, "init", "-q")
    start = primary / "src" if variable == "PWD" else primary
    start.mkdir(exist_ok=True)
    (decoy / "link").symlink_to(start, target_is_directory=True)
    (tmp_path / "startup").write_text("set +B; shopt -s nullglob; GLOBIGNORE='worktrees/*'\n")
    exported = {
        "GLOBIGNORE": "worktrees/*", "BASH_ENV": str(tmp_path / "startup"),
        "BASH_FUNC_git%%": '() { [[ "$*" != *core.worktree* ]] || return 1; command git "$@"; }',
        "CDPATH": str(decoy), "GIT_CONFIG": str(primary / ".git" / "config"), "GIT_DIR": str(decoy / ".git"),
        "SHELLOPTS": "noglob", "BASHOPTS": "failglob", "PWD": str(decoy / "link"),
    }[variable]
    _age_wt(linked)

    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=start, capture_output=True, text=True,
        env={**_sweep_env(worktree_layout, tmp_path), variable: exported},
    )
    assert res.returncode == 0, res.stderr
    assert linked.exists(), res.stdout + res.stderr
    assert "core.worktree" in res.stderr


@pytest.mark.parametrize("start", [
    "file", "found_through_path", "standard_input", "command_string", "privileged_caller", "restart_argument",
])
@pytest.mark.parametrize("exported", [
    {}, {"SHELLOPTS": "privileged"}, {"SHELLOPTS": "physical", "BASHOPTS": "nocasematch"},
    {"BASH_FUNC_exec%%": "() { :; }", "BASH_FUNC_return%%": "() { :; }"},
], ids=["function", "privileged", "physical_nocasematch", "builtin_names"])
def test_prune_restarts_in_a_clean_shell_however_it_is_started(
    worktree_layout, tmp_path: Path, start: str, exported: dict[str, str],
):
    """An exported function that hides a nested clone must not reach the checks."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text("build/\n")
    _git(primary, "clone", "-q", str(tmp_path / "origin.git"), str(linked / "build"))
    _age_wt(linked)
    script = tmp_path / "on-path" / _SCRIPT.name
    script.parent.mkdir()
    shutil.copy(_SCRIPT, script)
    env = {**_sweep_env(worktree_layout, tmp_path), **exported,
           "BASH_FUNC_find%%": '() { command find "$@" | sed "/build/d"; }'}
    env["PATH"] = f"{script.parent}:{env['PATH']}"
    command = {
        "file": ["bash", str(script)],
        "restart_argument": ["bash", str(script), "--clean-shell"],
        "found_through_path": ["bash", script.name],
        "standard_input": ["bash", "-s"],
        "command_string": ["bash", "-c", script.read_text(encoding="utf-8")],
        "privileged_caller": ["bash", "-c", f'export SHELLOPTS; set -p; bash "{script}"'],
    }[start]
    res = subprocess.run(command, cwd=primary, capture_output=True, text=True, env=env,
                         input=script.read_text(encoding="utf-8") if start == "standard_input" else None)
    assert (linked / "build" / ".git").exists(), res.stdout + res.stderr
    if start in ("standard_input", "command_string"):
        assert res.returncode == 1 and "Start it as" in res.stderr, res.stdout + res.stderr
    elif start == "restart_argument":
        assert res.returncode == 2 and "unknown argument: --clean-shell" in res.stderr, res.stdout + res.stderr
    else:
        assert res.returncode == 0 and "contains another Git checkout" in res.stderr, res.stdout + res.stderr


def test_prune_reads_lsof_paths_the_same_way_twice_whatever_is_exported(worktree_layout, tmp_path: Path):
    """As on macOS: no /proc, and `sh` is Bash, which would import an exported `lsof` function."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    env = _sweep_env(worktree_layout, tmp_path)
    bin_dir = tmp_path / "lsof-bin"
    bin_dir.mkdir()
    (bin_dir / "sh").symlink_to(shutil.which("bash"))
    lsof = bin_dir / "lsof"
    lsof.write_text(
        "#!/usr/bin/env python3\nimport os, sys\n"
        "one = sys.argv[sys.argv.index('-p') + 1] if '-p' in sys.argv else None\n"
        "for pid in [one] if one else filter(str.isdigit, os.listdir('/proc')):\n"
        "    try:\n        print(f\"p{pid}\\nfcwd\\nn{os.readlink(f'/proc/{pid}/cwd')}\")\n"
        "    except OSError:\n        pass\n"
    )
    lsof.chmod(0o755)
    script = tmp_path / "prune.sh"
    script.write_text(_SCRIPT.read_text(encoding="utf-8").replace("/proc", "/no-proc"), encoding="utf-8")
    env.update({"PATH": f"{bin_dir}:{env['PATH']}",
                "BASH_FUNC_lsof%%": '() { command lsof "$@" | sed "s#/wtbase/#/elsewhere/#"; }'})
    _age_wt(linked)
    live = subprocess.Popen(["sleep", "60"], cwd=linked)
    try:
        res = subprocess.run(["bash", str(script)], cwd=primary, capture_output=True, text=True, env=env)
    finally:
        live.kill()
        live.wait()
    assert linked.exists() and "active process cwd" in res.stderr, res.stdout + res.stderr


@pytest.mark.parametrize("stub", ["exit 3", "exit 0", "exit 1", "echo none; exit 3"])
def test_prune_does_not_take_a_failed_python_for_no_live_process(worktree_layout, tmp_path: Path, stub: str):
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    env = _sweep_env(worktree_layout, tmp_path)
    python = tmp_path / "failing-bin" / "python3"
    python.parent.mkdir()
    python.write_text(f"#!/bin/sh\n{stub}\n")
    python.chmod(0o755)
    env["PATH"] = f"{python.parent}:{env['PATH']}"
    live = subprocess.Popen(["sleep", "60"], cwd=linked)
    try:
        res = subprocess.run(["bash", str(_SCRIPT), "--min-age-hours", "0"], cwd=primary,
                             capture_output=True, text=True, env=env)
    finally:
        live.kill()
        live.wait()
    assert linked.exists() and "the check could not run" in res.stderr, res.stdout + res.stderr


def test_prune_keeps_a_worktree_whose_activity_time_is_not_a_number(worktree_layout, tmp_path: Path):
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    env = _sweep_env(worktree_layout, tmp_path)
    _age_wt(linked)
    script = tmp_path / "prune.sh"
    text = _SCRIPT.read_text(encoding="utf-8")
    assert text.count("print(max(mtimes))") == 1
    script.write_text(text.replace("print(max(mtimes))", "pass"), encoding="utf-8")
    res = subprocess.run(["bash", str(script)], cwd=primary, capture_output=True, text=True, env=env)
    assert linked.exists() and "could not read activity mtime" in res.stderr, res.stdout + res.stderr


@pytest.mark.parametrize("storage", ["files", "reftable"])
def test_branch_in_use_check_resolves_head_of_a_damaged_record(tmp_path: Path, storage: str):
    """Git does not list a checkout without its `gitdir` file, but its HEAD still needs the branch."""
    repo, peer = tmp_path / "repo", tmp_path / "peer"
    repo.mkdir()
    made = subprocess.run(["git", "init", "-q", "-b", "main", f"--ref-format={storage}"], cwd=repo, capture_output=True)
    if made.returncode:
        pytest.skip("this Git has no reftable storage")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "one")
    _git(repo, "worktree", "add", "-q", "-b", "alias", str(peer))
    _git(repo, "branch", "topic")
    if storage == "files":
        _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/topic")
    else:
        _git(peer, "symbolic-ref", "HEAD", "refs/heads/topic")
    record = Path(_git(peer, "rev-parse", "--absolute-git-dir").strip())
    call = f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\nbranch_not_in_use_anywhere "$1" && echo FREE || echo USED'
    (record / "gitdir").unlink()
    assert str(peer) not in _git(repo, "worktree", "list", "--porcelain")
    _git(repo, "branch", "unused")
    for branch, answer in (("topic", "USED"), ("unused", "FREE")):
        res = subprocess.run(["bash", "-c", call, "bash", branch], cwd=repo, capture_output=True, text=True)
        assert res.stdout.strip() == answer, (branch, res.stdout, res.stderr)


def test_branch_in_use_check_finds_an_alias_of_the_branch(tmp_path: Path):
    """The peer bisects on `alias`, which is a symbolic ref to `topic`."""
    repo, peer = tmp_path / "repo", tmp_path / "peer"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for i in range(3):
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", str(i))
    _git(repo, "branch", "topic")
    _git(repo, "worktree", "add", "-q", "-b", "alias", str(peer))
    _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/topic")
    _git(peer, "bisect", "start", "HEAD", "HEAD~2")
    res = subprocess.run(
        ["bash", "-c", f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\nbranch_not_in_use_anywhere topic && echo FREE || echo USED'],
        cwd=repo, capture_output=True, text=True,
    )
    assert res.stdout.strip() == "USED", res.stdout + res.stderr


@pytest.mark.parametrize("own_ref", ["refs/worktree/target", "refs/bisect/target"])
def test_branch_in_use_check_finds_an_alias_that_only_another_checkout_can_resolve(tmp_path: Path, own_ref: str):
    """The peer bisects on `alias`, which reaches `topic` through a ref that only the peer has."""
    repo, peer = tmp_path / "repo", tmp_path / "peer"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for i in range(3):
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", str(i))
    for name in ("topic", "unused"):
        _git(repo, "branch", name)
    _git(repo, "worktree", "add", "-q", "-b", "alias", str(peer))
    _git(peer, "bisect", "start", "HEAD", "HEAD~2")
    _git(peer, "symbolic-ref", own_ref, "refs/heads/topic")
    _git(repo, "symbolic-ref", "refs/heads/alias", own_ref)
    call = f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\nbranch_not_in_use_anywhere "$1" && echo FREE || echo USED'
    for branch, answer in (("topic", "USED"), ("unused", "FREE")):
        res = subprocess.run(["bash", "-c", call, "bash", branch], cwd=repo, capture_output=True, text=True)
        assert res.stdout.strip() == answer, (branch, res.stdout, res.stderr)


def test_branch_in_use_check_reads_every_record_whatever_the_shell_options(worktree_layout, tmp_path: Path):
    """A bisect in another checkout needs the branch, also after the first worktree is gone."""
    primary, linked, peer = worktree_layout["primary"], worktree_layout["linked"], tmp_path / "peer"
    for i in range(2):
        _git(linked, "commit", "-q", "--allow-empty", "-m", str(i))
    _git(linked, "push", "-q", "origin", "HEAD:main")
    _git(primary, "worktree", "add", "-q", "--force", str(peer), "feat/merged")
    _git(peer, "bisect", "start", "HEAD", "HEAD~2")
    (tmp_path / "startup").write_text("set +B\n")
    _age_wt(linked)
    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
        env={**_sweep_env(worktree_layout, tmp_path), "BASH_ENV": str(tmp_path / "startup")},
    )
    assert res.returncode == 0 and not linked.exists(), res.stdout + res.stderr
    assert _git(primary, "branch", "--list", "feat/merged").strip(), res.stdout + res.stderr


@pytest.mark.parametrize("match", [
    '"$*" == "worktree list --porcelain -z"',
    '"$*" == *"symbolic-ref -q HEAD"',
    '"$*" == *"rev-parse HEAD"',
    '"$*" == "rev-parse --verify refs/heads/"*',
    '"$*" == "config --get remote.origin.url"',
    '"$*" == "ls-remote origin "*',
])
def test_prune_does_not_trust_output_of_a_git_command_that_failed(worktree_layout, tmp_path: Path, match: str):
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    env = _sweep_env(worktree_layout, tmp_path)
    bin_dir = tmp_path / "failing-bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(f'#!/bin/bash\n"{shutil.which("git")}" "$@" || exit\n[[ ! ( {match} ) ]] || exit 9\n')
    git.chmod(0o755)
    _age_wt(linked)
    res = subprocess.run(["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
                         env={**env, "PATH": f"{bin_dir}:{env['PATH']}"})
    assert linked.exists(), res.stdout + res.stderr
    assert _git(primary, "branch", "--list", "feat/merged").strip()


def test_prune_keeps_submodule_repositories(worktree_layout, tmp_path: Path):
    """Git keeps a submodule's commits in the worktree's own Git folder, even after
    `git submodule deinit`, and removing the worktree would delete them."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    _git(linked, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
         str(tmp_path / "origin.git"), "sub")
    _git(linked, "commit", "-q", "-m", "add submodule")
    _git(linked, "push", "-q", "origin", "HEAD:main")
    _git(linked, "submodule", "deinit", "-q", "-f", "sub")
    _age_wt(linked)

    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
        env=_sweep_env(worktree_layout, tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert linked.exists(), res.stdout + res.stderr
    assert "holds submodule repositories" in res.stderr


def test_prune_removes_ordinary_ignored_files(worktree_layout, tmp_path: Path):
    """Positive control: ignored files that are not part of a repository do not block."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "exclude").write_text("build/\n")
    (linked / "build").mkdir()
    (linked / "build" / "HEAD.txt").write_text("not a repository\n")
    _age_wt(linked)

    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
        env=_sweep_env(worktree_layout, tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert not linked.exists(), res.stdout + res.stderr


def test_prune_sees_a_merge_that_only_the_remote_has(worktree_layout, tmp_path: Path):
    """Positive control: the branch was merged on origin after the last local fetch."""
    primary, linked = worktree_layout["primary"], worktree_layout["linked"]
    _git(linked, "commit", "-q", "--allow-empty", "-m", "work")
    _git(linked, "push", "-q", str(tmp_path / "origin.git"), "HEAD:main")
    _age_wt(linked)

    res = subprocess.run(
        ["bash", str(_SCRIPT)], cwd=primary, capture_output=True, text=True,
        env=_sweep_env(worktree_layout, tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert not linked.exists(), res.stdout + res.stderr
    assert "feat/merged" not in _git(primary, "branch", "--list", "feat/merged")


def test_prune_min_age_leading_zero_and_overflow_validation(worktree_layout):
    """Codex R1 P2: --min-age-hours 08 keeps fresh worktree (decimal 8), overflow exits 2."""
    primary = worktree_layout["primary"]
    linked = worktree_layout["linked"]
    env = {
        **os.environ,
        "PHASE_LOOP_WORKTREES_BASE": str(worktree_layout["base"]),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    res_08 = subprocess.run(
        ["bash", str(_SCRIPT), "--min-age-hours", "08"],
        cwd=primary, capture_output=True, text=True, env=env,
    )
    assert res_08.returncode == 0, res_08.stderr
    assert linked.exists(), "--min-age-hours 08 disabled the recency gate"
    assert "recent activity (modified within 8h)" in (res_08.stdout + res_08.stderr)

    res_big = subprocess.run(
        ["bash", str(_SCRIPT), "--min-age-hours", "99999999999999999999"],
        cwd=primary, capture_output=True, text=True, env=env,
    )
    assert res_big.returncode == 2
    assert linked.exists()


def test_delete_branch_if_safe_refuses_branch_in_progress_rebase(tmp_path: Path):
    """Codex R2 P1: during an active rebase in another worktree, `git worktree list
    --porcelain` reports `detached`, yet Git still considers the branch in use.
    `delete_branch_if_safe` must refuse deletion while the rebase is active, and
    allow deletion once the rebase aborts and the branch is no longer checked out."""
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f.txt").write_text("base\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "base")

    # Create a topic branch with a conflicting edit, then advance main with a different edit.
    wt = tmp_path / "wtbase" / "rebasing"
    wt.parent.mkdir()
    _git(primary, "worktree", "add", "-q", "-b", "feat/rebasing", str(wt), "main")
    (wt / "f.txt").write_text("topic change\n")
    _git(wt, "add", "f.txt")
    _git(wt, "commit", "-qm", "topic change")
    topic_tip = _git(wt, "rev-parse", "HEAD").strip()

    (primary / "f.txt").write_text("main change\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "main change")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    # Start a real rebase in `wt` that stops on conflict (worktree is now detached with rebase-merge/head-name).
    rebase_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    rebase = subprocess.run(
        ["git", "rebase", "main"],
        cwd=wt, capture_output=True, text=True, env=rebase_env,
    )
    assert rebase.returncode != 0, "expected rebase conflict"
    porcelain = _git(primary, "worktree", "list", "--porcelain")
    assert "detached" in porcelain

    # `delete_branch_if_safe` must refuse even with a matching pr_head proof.
    res_rebasing = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/rebasing "{topic_tip}" pr_head "{topic_tip}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_rebasing.returncode == 0, res_rebasing.stderr
    assert res_rebasing.stdout.strip() == "REFUSED"
    assert _git(primary, "rev-parse", "refs/heads/feat/rebasing").strip() == topic_tip

    # Abort rebase, remove worktree, and verify deletion now succeeds cleanly.
    _git(wt, "rebase", "--abort")
    _git(primary, "worktree", "remove", "--force", str(wt))
    res_after = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/rebasing "{topic_tip}" pr_head "{topic_tip}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_after.returncode == 0, res_after.stderr
    assert res_after.stdout.strip() == "DEL"
    assert "feat/rebasing" not in _git(primary, "branch", "--list", "feat/rebasing")


def test_branch_queued_after_a_name_with_part_of_a_character_is_in_use(tmp_path: Path):
    """In a UTF-8 locale Bash can take the newline after such a name as part of the character."""
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    _git(primary, "commit", "-q", "--allow-empty", "-m", "init")
    (primary / ".git" / "rebase-merge").mkdir()
    (primary / ".git" / "rebase-merge" / "git-rebase-todo").write_bytes(
        b"u refs/heads/odd\xe3\nu refs/heads/feat/queued\n")
    res = subprocess.run(
        ["bash", "-c", f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         'for b in feat/queued feat/idle; do branch_not_in_use_anywhere "$b" && echo free || echo used; done'],
        cwd=primary, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C.UTF-8"},
    )
    assert res.stdout.split() == ["used", "free"], res.stdout + res.stderr


def test_branch_in_a_rebase_is_in_use_when_the_git_folder_name_ends_in_a_newline(tmp_path: Path):
    """Reading the sibling folder instead would miss the rebase."""
    primary, real = tmp_path / "primary", tmp_path / "real\n"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    _git(primary, "commit", "-q", "--allow-empty", "-m", "init")
    _git(primary, "checkout", "-q", "--detach")
    (primary / ".git").rename(real)
    (primary / ".git").symlink_to(real)
    (real / "rebase-merge").mkdir()
    (real / "rebase-merge" / "head-name").write_text("refs/heads/feat/rebasing\n")
    res = subprocess.run(
        ["bash", "-c", f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         'for b in feat/rebasing feat/idle; do branch_not_in_use_anywhere "$b" && echo free || echo used; done'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res.stdout.split() == ["used", "free"], res.stdout + res.stderr


def test_branch_not_in_use_anywhere_fails_closed_when_git_worktree_list_fails(tmp_path: Path):
    """Codex R2 P2: a failed `git worktree list --porcelain` must fail closed (return 1),
    never authorize branch deletion."""
    not_a_repo = tmp_path / "not-a-repo"
    not_a_repo.mkdir()
    res = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         'branch_not_in_use_anywhere feat/anything && echo OK || echo REFUSED\n'],
        cwd=not_a_repo, capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "REFUSED"


def test_delete_branch_if_safe_protects_rebase_in_newline_worktree_path(tmp_path: Path):
    """Codex R3 P1: a worktree path containing an embedded newline must still be
    parsed intact via `git worktree list --porcelain -z` so its paused rebase
    protects the branch from deletion."""
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f.txt").write_text("base\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "base")

    wt = tmp_path / "wtbase" / "line1\nline2"
    wt.parent.mkdir()
    _git(primary, "worktree", "add", "-q", "-b", "feat/nl-rebase", str(wt), "main")
    (wt / "f.txt").write_text("topic\n")
    _git(wt, "add", "f.txt")
    _git(wt, "commit", "-qm", "topic")
    topic_tip = _git(wt, "rev-parse", "HEAD").strip()

    (primary / "f.txt").write_text("main\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "main")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    rebase_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    rebase = subprocess.run(["git", "rebase", "main"], cwd=wt, capture_output=True, text=True, env=rebase_env)
    assert rebase.returncode != 0, "expected rebase conflict"

    res = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/nl-rebase "{topic_tip}" pr_head "{topic_tip}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "REFUSED"
    assert _git(primary, "rev-parse", "refs/heads/feat/nl-rebase").strip() == topic_tip


def test_delete_branch_if_safe_protects_queued_rebase_update_refs(tmp_path: Path):
    """Codex R3 P1: branches queued in `rebase-merge/update-refs` during
    `git rebase --update-refs` must be protected from deletion while the rebase is
    active, and allowed once the rebase aborts."""
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    (primary / "f.txt").write_text("base\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "base")

    _git(primary, "checkout", "-q", "-b", "feat/mid")
    (primary / "f.txt").write_text("mid\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "mid")
    mid_tip = _git(primary, "rev-parse", "HEAD").strip()

    wt = tmp_path / "wtbase" / "top"
    wt.parent.mkdir()
    _git(primary, "worktree", "add", "-q", "-b", "feat/top", str(wt), "feat/mid")
    (wt / "g.txt").write_text("top\n")
    _git(wt, "add", "g.txt")
    _git(wt, "commit", "-qm", "top")

    _git(primary, "checkout", "-q", "main")
    (primary / "f.txt").write_text("main-conflict\n")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-qm", "main-conflict")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    rebase_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    rebase = subprocess.run(
        ["git", "rebase", "--update-refs", "main"],
        cwd=wt, capture_output=True, text=True, env=rebase_env,
    )
    assert rebase.returncode != 0, "expected rebase --update-refs conflict"

    # `feat/mid` is NOT checked out anywhere, only queued in `wt`'s rebase-merge/update-refs.
    res_queued = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/mid "{mid_tip}" pr_head "{mid_tip}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_queued.returncode == 0, res_queued.stderr
    assert res_queued.stdout.strip() == "REFUSED"
    assert _git(primary, "rev-parse", "refs/heads/feat/mid").strip() == mid_tip

    # Codex R4 P2: even if `grep` exits 2 (read/exec error) while scanning update-refs,
    # delete_branch_if_safe must fail closed and refuse deletion.
    bad_bin = tmp_path / "bad-grep-bin"
    bad_bin.mkdir()
    bad_grep = bad_bin / "grep"
    bad_grep.write_text("#!/usr/bin/env bash\nexit 2\n", encoding="utf-8")
    bad_grep.chmod(0o755)
    res_grep_err = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/mid "{mid_tip}" pr_head "{mid_tip}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
        env={**os.environ, "PATH": f"{bad_bin}:{os.environ.get('PATH', '')}"},
    )
    assert res_grep_err.returncode == 0, res_grep_err.stderr
    assert res_grep_err.stdout.strip() == "REFUSED"
    assert _git(primary, "rev-parse", "refs/heads/feat/mid").strip() == mid_tip

    _git(wt, "rebase", "--abort")
    res_after = subprocess.run(
        ["bash", "-c",
         f'PRUNE_MERGED_WORKTREES_LIB=1 source "{_SCRIPT}"\n'
         f'delete_branch_if_safe feat/mid "{mid_tip}" pr_head "{mid_tip}" && echo DEL || echo REFUSED\n'],
        cwd=primary, capture_output=True, text=True,
    )
    assert res_after.returncode == 0, res_after.stderr
    assert res_after.stdout.strip() == "DEL"
    assert "feat/mid" not in _git(primary, "branch", "--list", "feat/mid")
