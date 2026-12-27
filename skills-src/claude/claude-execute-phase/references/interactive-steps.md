# claude-execute-phase — setup and Steps 0–2a

Reference for `claude-execute-phase` (linked from its `SKILL.md`). Read it at the start of an interactive run, before Step 3.

Resolve the installed helper directory before running shell examples:

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=claude) && [ -n "$SKILL_ROOT" ] || exit 1
SKILL_DIR="$SKILL_ROOT/claude-execute-phase"
```

## Contents

- Environment variables
- Expected helpers
- Deferred tool preloading
- Teamwork posture (hard rules)
- Step 0 — Read predecessor handoff (if present)
- Step 1 — Resolve + parse plan doc
- Step 2 — Preflight
- Step 2.5 — Baseline-capture
- Step 2a — Worktree hygiene preflight

## Environment variables

Plan-location variables are inherited from `claude-plan-phase` so the two skills resolve the same defaults:

| Variable | Default | Meaning |
|---|---|---|
| `PLAN_SPEC` | Auto-detected highest `specs/phase-plans-v*.md` | Path to spec file (used only for version extraction here). |
| `PLAN_VERSION` | Extracted `v\d+` from spec filename | Version token embedded in plan-doc filename. |
| `PLAN_PHASE_ALIASES` | Built-in alias table | Path to alias-map JSON. |
| `PLAN_DOC` | `plans/phase-plan-<VERSION>-<PHASE_ALIAS>.md` | Override the resolved plan-doc path directly. |
| `EXECUTE_MERGE_TARGET` | Current branch at invocation | Branch lanes merge into. |
| `EXECUTE_MAX_PARALLEL_LANES` | `4` | Max concurrent lane dispatches per wave; `--serial` dispatches one lane per wave. Runner lane waves use `--max-parallel-lanes` / `PHASE_LOOP_MAX_PARALLEL_LANES` instead. Parallel execution still requires authorization, machine-verified disjoint ownership and scheduler-owned worktrees. A direct session has no command that provides the last two: dispatch one lane per wave (`--serial`) or hand the phase to the runner with `--closeout-mode manual` unless the user chooses another mode. A clean `validate_plan_doc.py` run is not that proof: check D misses, for example, a glob that covers a file which does not exist yet. Check shared-host capacity and cap inner test workers separately. |

## Expected helpers

Helpers under `$(phase-loop skill-paths helper-root --harness=claude)/` may be absent on some hosts. Each helper degrades as listed:

- `_shared/next_reflection_path.py` — legacy helper only; current closeout writes reflections to `$(phase-loop skill-paths reflection-root --harness=claude --skill claude-execute-phase)/<repo_hash>/<branch_slug>/<run_id>.md`.
- Review uses the runtime `phase-loop advisor-board` entrypoint; no `_shared/review_with_cli.py` is shipped.

## Deferred tool preloading

Several tools this skill uses are deferred and must be registered via `ToolSearch` before first call. Load them in a single query at the top of Step 1 so mid-workflow calls (especially `TaskUpdate` on every dispatch and `AskUserQuestion` on preflight failures) don't pay a round-trip:

```
ToolSearch(query: "select:TaskCreate,TaskUpdate,TaskList,SendMessage,TaskStop,AskUserQuestion")
```

On current models `TaskCreate`, `TaskUpdate` and `TaskList` may be absent; starting Claude Code with `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` provides them. Without them, keep lane status only in `.claude/claude-execute-phase-state.json` through `state.py` in `$SKILL_DIR/scripts/`.


## Teamwork posture (hard rules)

- **Main thread = dispatcher.** Read plan doc + TaskList + git state. Do not Grep/Read source code during execution, except for the Step 7 destructiveness check and file-touch audit.
- **One message per round.** When the parallel-execution requirements above are met, all ready lanes dispatch in a single message; otherwise dispatch one lane per round.
- **Name every teammate via the allocator.** Bare `lane-<sl-id>` names collide in rapid dispatch.
- **The state file is the source of truth for lane status.** Update `.claude/claude-execute-phase-state.json` as lanes transition, and mirror it to the `TaskCreate` tasks when those tools are available.
- **No speculative refactoring.** Lane teammates must stay within their `Owned files` globs; reject their work at gate verification if they wandered. Use the file-touch audit to catch this pre-merge.
- **Never trust a branch name.** Resolve work by `commit_sha` from the reply envelope.
- **Never `--no-ff` merge without the destructiveness check.**
- **Never resume a STOPped teammate with no commits.** Kill + respawn.
- **Never override the dirty-tree preflight.** `verify_harness.sh` is the gate. Only paths forward: (a) commit as `chore:`, (b) `git stash push -u` and restore post-phase, (c) abort. Do not commit a file that matches `specs/phase-plans-*.md` (`*` also matches `/`) in a repo that has the registry `specs/roadmap-status.json`, unless the registry lists it: once tracked, it makes the runner refuse every roadmap in the repo.
- **Never rely on implicit shell CWD.** Every orchestrator git/script invocation MUST either wrap as `bash -c 'cd "$(git rev-parse --show-toplevel)" && <cmd>'` or pass `git -C <repo-root>`. `git worktree remove` on the shell's current CWD bricks subsequent Bash calls.

## Step 0 — Read predecessor handoff (if present)

Handoffs are keyed on the current repo so each workspace has its own slot. Resolve the predecessor path first:

```bash
HANDOFF_ROOT=$(phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
PREDECESSOR_HANDOFF="$HANDOFF_ROOT/claude-plan-phase/latest.md"
```

If `$PREDECESSOR_HANDOFF` exists, `Read` it in full — `claude-plan-phase` just produced the lane plan and may have flagged gotchas the dispatch loop needs to know about.

Defense-in-depth checks (repo-local storage prevents the common cross-project case, but these still catch symlink-shared workspaces, manual file copies, and stale handoffs):

- `from:` must be `claude-plan-phase`.
- Timestamp must be <7 days.
- Every `artifact:` path must resolve under `$(git rev-parse --show-toplevel)`.

On any failure, flag via `AskUserQuestion` with `[use anyway, ignore, abort]`.

Fold the handoff's "Open items" and "Repo-specific gotchas" into each lane teammate's brief (Step 5's Teammate brief contents) so they carry the same context without the user having to reinject it.

If absent, proceed standalone — the plan doc is authoritative either way.

## Step 1 — Resolve + parse plan doc

Resolve in order: `$PLAN_DOC` → `<plan-path>` arg → default path built from `$PLAN_VERSION` + phase alias argument.

`Read` the plan doc. Parse these sections (headings are stable IDs from `claude-plan-phase`):

- `## Interface Freeze Gates` — list of `IF-0-<PHASE>-<N>` items with descriptions.
- `## Cross-Repo Gates` (optional) — `IF-XR-<N>`.
- `## Lane Index & Dependencies` — machine-readable DAG block (`SL-N`, `Depends on:`, `Blocks:`, `Parallel-safe:`).
- `## Lanes` — per-lane: `Scope`, `Owned files`, `Interfaces provided`, `Interfaces consumed`, task table.
- `## Verification` — final end-to-end commands.

Build the lane graph. Topologically sort it; reject on cycle with a clear error.

## Step 2 — Preflight

- **Run `bash "$SKILL_DIR/scripts/verify_harness.sh" <merge-target>`.** Enforces the hard gates: git + git-worktree available, inside a work tree, merge-target branch exists locally, working tree clean (allowlist: `.claude/worktrees/`, `.claude/claude-execute-phase-state.json`; if nothing under `.claude/` is tracked, git reports only `?? .claude/` and this check fails unless those two paths are ignored). Missing `.gitignore` worktree coverage is a warning only; the helper does not edit it. **Non-zero exit from a hard-gate failure blocks dispatch.** On dirty-tree failure, invoke `AskUserQuestion` with `[commit the changes as a chore, stash for the duration of the phase, abort /claude-execute-phase]` and take the user's answer. No override. The limit on what may be committed, under the dirty-tree rule above, applies to the first option.
- Record merge target = current branch (or `$EXECUTE_MERGE_TARGET`).
- Apply the merge-target safety gate in `SKILL.md` (Step 2) before any lane dispatch or merge.
- Sanity check: every symbol appearing in any lane's `Interfaces consumed` must either be produced by an upstream lane's `Interfaces provided` OR be pre-existing (skip unknown symbols with a warning, don't hard-fail).
- Producer-dependency check: if a lane consumes another lane's findings, interfaces, or artifacts, that producer lane must appear in `Depends on`. If a lane writes a synthesized artifact, it must be downstream of every producer lane it summarizes. Missing dependencies block execution until the plan is corrected.
- If `--dry-run`: print the topological schedule with per-lane model/thinking assignments (see Step 3) and stop here.

## Step 2.5 — Baseline-capture

Run admitted verification against the pre-phase tip under the repo's shared-compute rules. On shared hosts use a named narrow serial check under `timeout`; leave whole-suite gates to hosted CI. Cache the failing-test list to `.claude/claude-execute-phase-state.json#baseline_fails`. Step 9 diffs against this cached list rather than reconstructing it.

Before hypothesizing test pollution on a post-merge failure, run the failing test in isolation (fresh process) to distinguish a direct regression from fixture pollution.

## Step 2a — Worktree hygiene preflight

Prune stale worktrees at phase start. Skip on `--resume`. The helper examines **every** linked worktree of this repository except the primary and current ones, not only `.claude/worktrees/`; a `.keep` file or `git worktree lock` protects one.

```bash
bash "$SKILL_DIR/scripts/sweep_stale_worktrees.sh"
# Pass --dry-run to preview decisions without removing anything.
```

The helper removes only clean incorporated worktrees that have no lock, no `.keep`
file, no live process found inside and no recent activity: none for 24 hours, or for the number
of hours in `PHASE_LOOP_WORKTREE_MIN_AGE_HOURS` (`0` turns this check off). Do not add `unlock` or double-force removal after the helper: a lock or
failed removal is a reason to keep the tree and report it. It deletes only the
auto-named branch patterns encoded by the helper; human-named branches remain.

Worktrees marked `KEEP` are left alone; log a one-line warning per worktree.
