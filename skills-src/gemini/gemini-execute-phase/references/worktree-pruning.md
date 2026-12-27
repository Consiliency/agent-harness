# Worktree pruning (gemini-execute-phase)

Read this at closeout and, cheaply, at phase start.

## Worktree lifecycle — prune after merge (standing rule)

**Prune a worktree — and delete its now-dead branch — as soon as its PR merges. Never leave merged or abandoned worktrees behind.** Forced removal of the run's own lane worktrees at merge time is already allowed runner hygiene; this rule additionally covers the **sibling worktrees under the shared workspace volume** (`/mnt/workspace/worktrees/<project>-<branch>`, or the repo-sibling `../<project>-<branch>` fallback on hosts without it) that outlive a single run. Left unpruned they accumulate without bound — the shared volume has reached thousands of stale merged worktrees because nothing swept them.

This is a **sweep**, not "delete the tree you are standing in." At closeout the current run's own branch/worktree is still unmerged, so it is KEPT by the criterion below — which is exactly right. Run the sweep at closeout (and, cheaply, at phase start).

For each sibling worktree from `git worktree list` (excluding the primary checkout and this run's own worktree), classify:

- **SAFE to prune** — the branch is MERGED, the tree is CLEAN **and** the worktree is INACTIVE. MERGED means the local tip is in the commit that `git ls-remote origin refs/heads/main` reports now (the local `origin/main` can be wrong and is not proof), or `gh pr view <branch> --json state,headRefOid` reports `MERGED` and the local tip is that `headRefOid` or an ancestor of it; a reused branch name is not MERGED. CLEAN means `git -C <path> status --porcelain --untracked-files=normal` succeeds with empty output. INACTIVE means no git lock, no `.keep` file, no process found with its working folder inside, and no change to its HEAD, index or top folder for 24 hours. Prune with the installed helper, not by hand; it makes these checks and deletes only the proven branch tip: `bash "$(phase-loop skill-paths bundle-root --harness=gemini)/gemini-execute-phase/scripts/prune_merged_worktrees.sh" --min-age-hours 24` (`--dry-run` previews; use a larger number if `PHASE_LOOP_WORKTREE_MIN_AGE_HOURS` sets one).
- **KEEP** — anything else: unmerged, reused branch, dirty, locked, pinned, live or recently active, containing another `.git` entry or a file named `HEAD` (another worktree, clone or submodule), or a check that could not run. Leave it and log one line. This preserves the current run's own worktree and any in-flight peer work.

**Permission-locked fallback (gotcha).** A worktree whose `node_modules` (or other build output) was installed under a **different uid** — e.g. CI-offload / rootless-docker runs — is permission-locked. `git worktree remove` and a plain `rm -rf` will FAIL with `Permission denied`. When removal fails on permissions, the helper uses `sudo -n rm -rf` only for a path strictly under its approved worktree base (`PHASE_LOOP_WORKTREES_BASE`, by default the parent of the current worktree). Git has already removed the worktree's administrative entry by then. Do not run `sudo rm -rf` or `git branch -D` by hand. If the helper refuses, leave the tree and report it.
