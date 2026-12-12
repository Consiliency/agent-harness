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

For interactive runs, resolve the plan path in Step 1.

| Variable | Default | Meaning |
|---|---|---|
| `PLAN_SPEC` | Active roadmap (Step 1) | Path to spec file (used only for version extraction here). |
| `PLAN_VERSION` | Derived from the selected basename (Step 1) | Version token embedded in plan-doc filename. |
| `PLAN_PHASE_ALIASES` | Built-in alias table | Path to alias-map JSON. |
| `PLAN_DOC` | `plans/phase-plan-<VERSION>-<PHASE_ALIAS>.md` | Override the resolved plan-doc path directly. |
| `EXECUTE_MERGE_TARGET` | Current branch at invocation | Branch lanes merge into. |
| `EXECUTE_WORKTREE_ROOT` | `.worktrees/` (inside repo; ignore coverage is checked, not added automatically) | Root dir for per-lane worktrees. |
| `EXECUTE_MAX_PARALLEL_LANES` | `4` | Max concurrent lane dispatches per wave; `--serial` dispatches one lane per wave. Runner lane waves use `--max-parallel-lanes` / `PHASE_LOOP_MAX_PARALLEL_LANES` instead. Parallel execution still requires authorization, machine-verified disjoint ownership and scheduler-owned worktrees. Check shared-host capacity and cap inner test workers separately. |

## Expected helpers

Helpers under `$(phase-loop skill-paths helper-root --harness=claude)/` may be absent on some hosts. Each helper degrades as listed:

- `_shared/next_reflection_path.py` — legacy helper only; current closeout writes reflections to `$(phase-loop skill-paths reflection-root --harness=claude --skill claude-execute-phase)/<repo_hash>/<branch_slug>/<run_id>.md`.
- Review uses the runtime `phase-loop advisor-board` entrypoint; no `_shared/review_with_cli.py` is shipped.

## Deferred tool preloading

Several tools this skill uses are deferred and must be registered via `ToolSearch` before first call. Load them in a single query at the top of Step 1 so mid-workflow calls (especially `TaskUpdate` on every dispatch and `AskUserQuestion` on preflight failures) don't pay a round-trip:

```
ToolSearch(query: "select:TaskCreate,TaskUpdate,TaskList,TeamCreate,AskUserQuestion")
```


## Teamwork posture (hard rules)

- **Main thread = dispatcher.** Read plan doc + TaskList + git state. Do not Grep/Read source code during execution, except for the Step 7 destructiveness check and file-touch audit.
- **Parallel-by-default.** Ready lanes dispatch in a single message, every round.
- **Name every teammate via the allocator.** Bare `lane-<sl-id>` names collide in rapid dispatch.
- **TaskCreate tasks are the source of truth for lane status.** Update them as lanes transition.
- **No speculative refactoring.** Lane teammates must stay within their `Owned files` globs; reject their work at gate verification if they wandered. Use the file-touch audit to catch this pre-merge.
- **Never trust a branch name.** Resolve work by `commit_sha` from the reply envelope.
- **Never `--no-ff` merge without the destructiveness check.**
- **Never resume a STOPped teammate with no commits.** Kill + respawn.
- **Never override the dirty-tree preflight.** `verify_harness.sh` is the gate. Only paths forward: (a) commit as `chore:`, (b) `git stash push -u` and restore post-phase, (c) abort.
- **Never rely on implicit shell CWD.** Every orchestrator git/script invocation MUST either wrap as `bash -c 'cd "$(git rev-parse --show-toplevel)" && <cmd>'` or pass `git -C <repo-root>`. `git worktree remove` on the shell's current CWD bricks subsequent Bash calls.

## Step 0 — Read predecessor handoff (if present)

Handoffs are keyed on the current repo so each workspace has its own slot. Resolve the predecessor path first:

```bash
REPO_ROOT=$(git rev-parse --show-toplevel 2>/dev/null)
if [ -z "$REPO_ROOT" ]; then
  REPO_KEY="_no-git-$(pwd | sha1sum | cut -c1-12)"
else
  REPO_KEY="$(basename "$REPO_ROOT")-$(printf '%s' "$REPO_ROOT" | sha1sum | cut -c1-12)"
fi
HANDOFF_ROOT=$(phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
PREDECESSOR_HANDOFF="$HANDOFF_ROOT/claude-plan-phase/latest.md"
```

If `$PREDECESSOR_HANDOFF` exists, `Read` it in full — `claude-plan-phase` just produced the lane plan and may have flagged gotchas the dispatch loop needs to know about.

Defense-in-depth checks (the repo-key scheme prevents the common cross-project case, but these still catch symlink-shared workspaces, manual file copies, and stale handoffs):

- `from:` must be `claude-plan-phase`.
- Timestamp must be <7 days.
- Every `artifact:` path must resolve under `$(git rev-parse --show-toplevel)`.

On any failure, flag via `AskUserQuestion` with `[use anyway, ignore, abort]`.

Fold the handoff's "Open items" and "Repo-specific gotchas" into each lane teammate's brief (Step 5's Teammate brief contents) so they carry the same context without the user having to reinject it.

If absent, proceed standalone — the plan doc is authoritative either way.

## Step 1 — Resolve + parse plan doc

Keep the runner-supplied plan and skip interactive selection in adapter mode.

For interactive runs, use `$PLAN_DOC` first, then the `<plan-path>` argument.
If neither is supplied, use an explicit `$PLAN_VERSION` with the phase alias.
These overrides bypass roadmap selection and do not authorize execution.

Only when deriving the version, run the planner's selector from the repo root
(POSIX virtual environment shown). For an explicit spec, end the command
with `"$PLAN_SPEC"` as an extra argument. Otherwise run it as shown.

```sh
entry=$(command -v phase-loop) && entry=$(realpath "$entry") &&
  "${entry%/*}/python" -IB -c 'import sys; from pathlib import Path; from phase_loop_runtime.discovery import select_roadmap; print(select_roadmap(Path.cwd(), *sys.argv[1:]))'
```

Stop on a nonzero exit, empty output, an ambiguous result or a missing file.
Report the reason and any selector diagnostics. Extract exactly one `v\d+`
from the selected file's basename. Stop if there are zero or multiple matches,
and never default to `v1` or guess by version. For either version source,
use `plans/phase-plan-<VERSION>-<PHASE_ALIAS>.md`.

`Read` the plan doc. Parse these sections (headings are stable IDs from `claude-plan-phase`):

- `## Interface Freeze Gates` — list of `IF-0-<PHASE>-<N>` items with descriptions.
- `## Cross-Repo Gates` (optional) — `IF-XR-<N>`.
- `## Lane Index & Dependencies` — machine-readable DAG block (`SL-N`, `Depends on:`, `Blocks:`, `Parallel-safe:`).
- `## Lanes` — per-lane: `Scope`, `Owned files`, `Interfaces provided`, `Interfaces consumed`, task table.
- `## Verification` — final end-to-end commands.

Build the lane graph. Topologically sort it; reject on cycle with a clear error.

## Step 2 — Preflight

- **Run `scripts/verify_harness.sh <merge-target>`.** Enforces the hard gates: git + git-worktree available, inside a work tree, merge-target branch exists locally, working tree clean (allowlist: `.claude/worktrees/`, `.claude/claude-execute-phase-state.json`). Missing `.gitignore` worktree coverage is a warning only; the helper does not edit it. **Non-zero exit from a hard-gate failure blocks dispatch.** On dirty-tree failure, invoke `AskUserQuestion` with `[commit the changes as a chore, stash for the duration of the phase, abort /claude-execute-phase]` and take the user's answer. No override.
- Record merge target = current branch (or `$EXECUTE_MERGE_TARGET`).
- Apply the merge-target safety gate in `SKILL.md` (Step 2) before any lane dispatch or merge.
- Sanity check: every symbol appearing in any lane's `Interfaces consumed` must either be produced by an upstream lane's `Interfaces provided` OR be pre-existing (skip unknown symbols with a warning, don't hard-fail).
- Producer-dependency check: if a lane consumes another lane's findings, interfaces, or artifacts, that producer lane must appear in `Depends on`. If a lane writes a synthesized artifact, it must be downstream of every producer lane it summarizes. Missing dependencies block execution until the plan is corrected.
- If `--dry-run`: print the topological schedule with per-lane model/thinking assignments (see Step 3) and stop here.

## Step 2.5 — Baseline-capture

Run admitted verification against the pre-phase tip under the repo's shared-compute rules. On shared hosts use a named narrow serial check under `timeout`; leave whole-suite gates to hosted CI. Cache the failing-test list to `.claude/claude-execute-phase-state.json#baseline_fails`. Step 9 diffs against this cached list rather than reconstructing it.

Before hypothesizing test pollution on a post-merge failure, run the failing test in isolation (fresh process) to distinguish a direct regression from fixture pollution.

## Step 2a — Worktree hygiene preflight

Prune stale worktrees in `.claude/worktrees/` at phase start. Skip on `--resume`.

```bash
bash "$SKILL_DIR/scripts/sweep_stale_worktrees.sh"
# Pass --dry-run to preview decisions without removing anything.
```

The helper removes only clean incorporated worktrees and preserves intentional
locks. Do not add `unlock` or double-force removal after the helper: a lock or
failed removal is a reason to keep the tree and report it. It deletes only the
auto-named branch patterns encoded by the helper; human-named branches remain.

Worktrees marked `KEEP` are left alone; log a one-line warning per worktree.
