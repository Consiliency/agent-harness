# claude-execute-phase — gates, merge and final verification (Steps 6–9)

Reference for `claude-execute-phase` (linked from its `SKILL.md`). Read it when a lane reports done and through final verification. Read "Browser verification" earlier, at plan intake in both modes, when any test needs a browser.

Resolve the installed helper directory before running shell examples:

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=claude) && [ -n "$SKILL_ROOT" ] || exit 1
SKILL_DIR="$SKILL_ROOT/claude-execute-phase"
```

## Contents

- Step 6 — Gate verification
- Step 6.5 — Parent-tree leakage check
- Step 7 — Auto-merge
- Step 8 — Retry-once, then halt
- Step 9 — Final verification, cleanup, and summary
- Worktree lifecycle — prune after merge (standing rule)
- Output contract
- Worktree layout
- Browser verification

## Step 6 — Gate verification

For each gate the lane provides:

1. If the plan doc's `## Verification` section has a command that names this gate's artifact (e.g., `psql` for schema gates, `grep` for symbol gates), run it against the lane's worktree.
2. Else fall back:
   - Files listed under `Owned files` exist.
   - Symbols listed under `Interfaces provided` are grep-visible at expected paths.
   - Lane's own verify command exited 0.

Any failure here counts as a lane failure and triggers retry-once.

## Step 6.5 — Parent-tree leakage check

Detects two isolation failure modes before merge: (a) teammate writes landing in the parent checkout, (b) `EnterWorktree` falling back to in-place branch creation on the parent.

Run:
```bash
bash "$SKILL_DIR/scripts/parent_tree_leakage_check.sh" <lane-id> <owned-globs-file> <merge-target>
```

Verdicts (emitted on stdout; details on stderr):

- **`CLEAN`** — proceed to Step 7.
- **`LEAKAGE_DETECTED`** (dirty files overlap the lane's owned globs):
  1. Verify byte-equality: for each leaked path, `git diff <lane-sha> -- <path>` must be zero lines (confirms the leak is a redundant copy of committed lane work). If non-zero, treat as independent uncommitted work and STOP.
  2. Clean the parent: `git checkout -- <modified>` for tracked changes; `rm <untracked>` for new files. Do NOT `git stash`.
  3. Record in `.claude/claude-execute-phase-state.json` under the lane's `notes`.
  4. If `git status --porcelain` still prints anything, follow `UNRELATED_DIRTY_TREE`. Otherwise confirm that `git branch --show-current` prints the merge target, because this verdict hides a wrong branch. If it does, proceed to Step 7; otherwise follow `PARENT_ON_WRONG_BRANCH`.
- **`UNRELATED_DIRTY_TREE`** (dirty files outside the lane's globs) → STOP. Ask via `AskUserQuestion` whether to stash, commit, or abort. Do not commit a file that matches `specs/phase-plans-*.md` (`*` also matches `/`) in a repo that has the registry `specs/roadmap-status.json`, unless the registry lists it: once tracked, it makes the runner refuse every roadmap in the repo. The script has no allowlist, so it also returns this for `.claude/worktrees/` and `.claude/claude-execute-phase-state.json` when Git does not ignore them. If those are the only entries, say so. This verdict hides a wrong branch: if the user lets you continue, first confirm that `git branch --show-current` prints the merge target. If it does not, STOP.
- **`PARENT_ON_WRONG_BRANCH`** (tree clean but parent on a non-merge-target branch — `EnterWorktree` fell back to in-place branch creation):
  1. STOP. Do not merge, switch branches or clean up. A merge now would merge the lane into its own branch and leave the target unchanged, and a switch or a merge in the parent can overwrite files that Git ignores.
  2. Report the parent's current branch, the lane's `commit_sha` and the merge target, and ask via `AskUserQuestion` how to continue. Keep the lane's worktree and branch until `git merge-base --is-ancestor <lane-sha> refs/heads/<merge-target>` succeeds, and do not use Step 7's `CONFLICT` salvage for this lane without asking again.
  3. Record the parent-fallback note in state.
- **`PARENT_ON_MERGE_TARGET`** (alias `LANE_BYPASSED_ISOLATION`) — the script never prints this one. It means that the lane's commit landed directly on the target via an `EnterWorktree` fallback. You see it in Step 7, when `git merge` reports that it is already up to date:
  1. There is nothing to merge or commit. Everything else in Step 7 still applies: the checks before the merge, the post-merge import smoke and the cleanup checks.
  2. Record the fallback in `.claude/claude-execute-phase-state.json` and note it in the close-out.

## Step 7 — Auto-merge

**Branch discovery.** Resolve the lane's branch/worktree from the reply envelope's `commit_sha` via `git log --oneline -1 <commit_sha>` + `git worktree list`. Never trust the briefed branch name.

**Cross-lane file-touch audit.** Before the destructiveness check, run:

```bash
python "$SKILL_DIR/scripts/audit_lane_file_touches.py" <lane-sha> <plan-doc-path> <this-lane-id>
```

**Parser contract.** The shipped auditor reads backticked tokens on the same
line as `- **Owned files**:` and numeric `### SL-N` sections. Nested bullets
are not supported. Check the command's exit status first: missing input or an
unknown lane is an error, not a verdict.

Verdicts:

- **`CLEAN`** → every file in the lane's **last commit** is within this lane's `Owned files` globs. Earlier commits and the old path of a rename are not checked, so also run `git diff --no-renames --name-only "$(git merge-base refs/heads/<merge-target> <lane-sha>)" <lane-sha>`. If that command fails, STOP; treat a path this lane does not own as `PEER_INTRUSION` or `ORPHAN_FILES`. Otherwise proceed.
- **`PEER_INTRUSION`** → the lane touched files owned by another lane. Stderr lists peer + files. Pause on `AskUserQuestion`: merge anyway, bounce the lane, or ask the teammate to revert the peer edits.
- **`ORPHAN_FILES`** → the lane touched files outside every lane's globs. Surface to user — likely plan or impl bug.

**Pre-merge destructiveness check** — inspect lane-side deletions separately from tip-to-tip differences; a stale tip difference alone does not establish the result of a three-way merge. Use the three-outcome script:

```bash
bash "$SKILL_DIR/scripts/pre_merge_destructiveness_check.sh" <lane-sha> <merge-target> <whitelist-path>
```

Where `<whitelist-path>` is a file (one path per line) of deletions the lane legitimately performs per its plan section; `/dev/null` if the lane is purely additive.

The shipped helper compares deletion lists only; it does not implement an
addition-count or added-line threshold. Use the owned-file auditor for scope.
Validate both Git refs and the merge base before invoking the deletion helper;
its verdict alone is not proof that a three-way merge is safe.

The helper does not list a file that the lane renamed away. Before you act on `SAFE` or
`STALE_BASE_DETECTED`, run `git diff --no-renames --diff-filter=D --name-only "$(git merge-base refs/heads/<merge-target> <lane-sha>)" <lane-sha>`. If it fails, or lists a path that the plan does not remove or rename, STOP and ask the user; do not use the `CONFLICT` salvage for it.

Verdicts:

- **`SAFE`** — deletion list empty or all whitelisted. Merge with `git merge --no-ff <lane-sha>`.
- **`STALE_BASE_DETECTED`** — lane branched from a pre-peer-merge main but did not actively delete. Preview, then finalize with the 3-way merge:
  ```bash
  git merge --no-ff --no-commit <lane-sha>
  ls <peer-lane-owned-paths>   # must exist
  git commit --no-edit
  ```
  Do NOT salvage — salvage loses commit lineage.
- **`CONFLICT`** — lane actively removed files. DO NOT `--no-ff` merge. Salvage:
  ```bash
  git checkout <lane-sha> -- <lane's owned paths from the plan doc>
  git commit -m "feat(<phase>,<sl-id>): <subject>

  Salvage of <SL-ID> lane work: lane commit was based on stale main and
  would have deleted <peer lanes' files>. Cherry-picked in-scope additions only."
  ```
  Count this as a successful completion — no retry.

**Merge conflict** (non-destructive case) → treat as lane failure: `git merge --abort`, surface the conflict to the teammate via `SendMessage` asking it to rebase inside its worktree, then retry the merge.

**Post-merge import smoke** — run immediately after `git merge --no-ff` and before dispatching the next wave:

```bash
packages="$(git diff --name-only HEAD~..HEAD \
    | grep '__init__\.py$' \
    | sed 's|/__init__\.py$||; s|/|.|g' \
    | sort -u)"
if [[ -n "$packages" ]]; then
    bash "$SKILL_DIR/scripts/post_merge_import_smoke.sh" $packages
fi
```

On non-zero exit, diagnose the import failure against the merge and base. Preserve the failed state and report it; do not reset away work. Repair within the active lane or follow explicitly authorized recovery, then re-run the same check. A second failure halts the phase.

**Post-merge cleanup.** First, `cd "$(git rev-parse --show-toplevel)"` so subsequent Bash calls survive. Then check each worktree the lane used, because the parent's status does not show uncommitted work inside one: `git worktree list` must show no other worktree inside it; `git -C <path> rev-parse HEAD` and `git rev-parse refs/heads/<lane-branch>` must each print the lane's `commit_sha` that you merged or salvaged, or a commit already on `refs/heads/<merge-target>`; and `git -C <path> status --porcelain --untracked-files=normal --ignore-submodules=none` must succeed and print nothing. If any check fails, keep that worktree and its branch, STOP and report what is in it. Otherwise run `git worktree remove --force <path>` and then `git branch -D` (not `-d`) every lane branch — salvaged work leaves branches unreachable from the merge target. If Step 6.5 returned `PARENT_ON_WRONG_BRANCH`, do this only after the check in its step 2 has confirmed that the lane's work is on the merge target.

## Step 8 — Retry-once, then halt

On first failure for a lane, decide between SendMessage-resume and kill-and-respawn based on whether the lane committed anything:

- **`commit_sha` empty AND `verify_exit_code != 0`** (teammate STOPped during preflight, no work done): kill via `TaskStop` and re-`Agent`-spawn fresh. Never resume a STOPped teammate with no commits — the worktree may be reaped and the resumed instance writes into the parent.
- **`commit_sha` populated AND verify failed** (teammate did work but it broke): re-address the same named teammate via `SendMessage` to preserve branch-state context.

In either case, the brief includes: the failure log, the escalated model+thinking hint, and the instruction to fix the failing task and re-run verify.

On second failure:

- Cancel all still-running lane Agents via their task IDs.
- Emit a diagnostic report naming the failing lane, the failing task, the last ~30 log lines, and which lanes were merged vs pending.
- State whether the failed check protects the outcome or a blocking requirement; retain the stop and required evidence.
- Persist state to `.claude/claude-execute-phase-state.json` and exit cleanly. User can fix and re-run with `--resume`.

## Step 9 — Final verification, cleanup, and summary

For the phase's outcome criterion: Observe the named outcome on the real target within existing authorization and required checks. This grants no new access, deployment, credential or network authority. Report the state reached and what was seen; if observation is unavailable here, say why and who can observe it. Tests alone do not establish the outcome.

After all lanes merged:

1. Run every command under the plan doc's `## Verification` section against the merged tree.
2. Run every assertion under `## Acceptance Criteria` that can be mechanically checked.
3. **Lane agent shutdown**. Stop any lane agent that is still running with `TaskStop`, by name or ID. `TeamDelete` no longer exists, and `team_teardown.sh phase-<alias>` finds nothing: Claude Code names team directories after the session.
4. **Kill leftover background processes**. Stop only recorded process/job handles created by this run; do not identify ownership from a broad process-name match.
5. **Clean-tree verification**. Run `git status`. After successful completion the tree must be clean (lane merges are the only changes, and they're committed). Allowlist: `.claude/worktrees/`, `.claude/claude-execute-phase-state.json`. Anything else → stop and surface.
6. Emit final summary:
   - Lanes merged (with merge-commit SHAs)
   - Gates closed
   - Final verification pass/fail
   - Total wall-clock duration
   - Per-lane breakdown: model used, duration, token spend, retry count
7. Mark the phase's parent TaskCreate (if one exists) as completed.

**Halt exception**: on Step 8 second-failure halt, `.claude/claude-execute-phase-state.json` persists for `--resume`. This is the documented dirty-tree exception; no commit required.

## Worktree lifecycle — prune after merge (standing rule)

**Standing rule: prune a lane's git worktree — and delete its now-dead branch — as soon as its PR merges. Never leave merged or abandoned worktrees behind.** Step 7 covers only this run's lanes, and Step 2a removes only worktrees whose HEAD is already in the current branch. This rule covers the **sibling worktrees under the shared workspace volume** (`/mnt/workspace/worktrees/<project>-<branch>`, or the repo-sibling `../<project>-<branch>` fallback on hosts without it) that outlive a single run. Left unpruned, these accumulate without bound — the shared volume has reached thousands of stale merged worktrees because nothing swept them.

This is a **sweep**, not a "delete the tree you're standing in." At closeout you have just *opened* this run's PR, so the current run's own branch/worktree is still unmerged — it is KEPT by the criterion below, which is exactly what you want. Run the sweep at closeout (and, cheaply, at phase start).

For each sibling worktree from `git worktree list` (excluding the primary checkout and this run's own worktree), classify:

- **SAFE to prune** — the branch is MERGED, the tree is CLEAN **and** the worktree is INACTIVE. MERGED means the local tip is in the commit that `git ls-remote origin refs/heads/main` reports now (the local `origin/main` can be wrong and is not proof), or `gh pr view <branch> --json state,headRefOid` reports `MERGED` and the local tip is that `headRefOid` or an ancestor of it; a reused branch name is not MERGED. CLEAN means `git -C <path> status --porcelain --untracked-files=normal` succeeds with empty output. INACTIVE means no git lock, no `.keep` file, no process found with its working folder inside, and no change to its HEAD, index or top folder for 24 hours.
- **KEEP** — anything else: unmerged, reused branch, dirty, locked, pinned, live or recently active, containing another `.git` entry or a file named `HEAD` (another worktree, clone or submodule), holding a submodule's files or repository, or a check that could not run. While `core.worktree` is set for any checkout of the repository, the helper keeps every worktree. Leave it and log one line. This preserves the current run's own worktree and any in-flight peer work.

Prune SAFE worktrees with the helper named below, not by hand. It removes the worktree, then deletes the branch only if its tip is still the proven one and no other worktree uses it; `git branch -D` does not check the tip. **This is distinct from Step 2a**, which keeps human-named branches (`skills/*`, `feature/*`, `fix/*`) precisely because that case is *local incorporation before the PR merges* and the ref may still be wanted. Once the proven tip is merged on `origin`, the helper deletes the branch regardless of naming.

**Permission-locked fallback (gotcha).** Worktrees whose `node_modules` (or other build output) was installed under a **different uid** — e.g. CI-offload / rootless-docker runs — are permission-locked. `git worktree remove` and a plain `rm -rf` will FAIL with `Permission denied`. When removal fails on permissions, the helper uses `sudo -n rm -rf` only for a path strictly under its approved worktree base (`PHASE_LOOP_WORKTREES_BASE`, by default the parent of the current worktree). Git has already removed the worktree's administrative entry by then. Do not run `sudo rm -rf` or `git branch -D` by hand. If the helper refuses, leave the tree and report it.

An idempotent helper is available: `bash "$SKILL_DIR/scripts/prune_merged_worktrees.sh" --min-age-hours 24` (pass `--dry-run` to preview; use a larger number if `PHASE_LOOP_WORKTREE_MIN_AGE_HOURS` sets one). It checks origin's `main` only. It applies the MERGED, CLEAN and INACTIVE checks above to every linked worktree except the primary and current ones and confines the permission-only `sudo -n` fallback to its approved worktree base; intentional locks and other errors are preserved.


## Output contract

On successful completion:

1. Every lane's branch merged into the target branch with a `--no-ff` commit, in topological order.
2. All lane worktrees removed; lane branches deleted.
3. All `TaskCreate`'d lane tasks marked `completed`.
4. `.claude/claude-execute-phase-state.json` deleted (or the `status` field set to `complete`).
5. No lane agent of this run is still running.
6. Final summary message to the user.

On halt:

1. Lanes that completed remain merged; their state is preserved.
2. `.claude/claude-execute-phase-state.json` contains the failing lane's name, task, log tail, and which gates/lanes were green vs open.
3. User can `/claude-execute-phase --resume` after fixing the blocker.

## Worktree layout

```
<repo>/
├── .claude/
│   ├── worktrees/
│   │   ├── lane-sl-1-<timestamp>-<random>/
│   │   └── …
│   └── claude-execute-phase-state.json
```

The preflight checks `.gitignore` but does not edit it. Add only the run-owned operational paths when the active workflow authorizes that edit.

## Browser verification

Read this at plan intake, in adapter and interactive mode, before implementation or lane dispatch. Put the setup it requires in each affected lane brief.

When a plan's `## Verification` section includes Playwright/e2e commands or lane tasks ask for browser smoke-testing, run them:

- **Playwright via PMCP** — `gateway_invoke(tool_id="playwright::browser_navigate", ...)` and related `playwright::*` tools. Default.
- **Chrome DevTools Protocol (CDP)** — low-level debugging (performance traces, CPU profiling).
- **`claude-in-chrome`** — extension-context automation only.

The PMCP Playwright server provisions on demand. If the repo lacks a Playwright config, add one in the lane rather than deferring the test.
