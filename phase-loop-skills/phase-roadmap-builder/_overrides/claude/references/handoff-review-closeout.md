# claude-phase-roadmap-builder — handoff, review and close-out detail

Reference for `claude-phase-roadmap-builder` (linked from its `SKILL.md`).

## Contents

- Step 0 — Predecessor handoff path and checks
- Step 8.5 — External CLI review
- Close-out — Reflection + Handoff templates

## Step 0 — Predecessor handoff path and checks

Handoffs are keyed on the current repo so each workspace has its own slot. Resolve the predecessor path first:

```bash
REPO_ROOT=$(git rev-parse --show-toplevel 2>/dev/null || pwd)
HANDOFF_ROOT=$(cd "$REPO_ROOT" && phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
PREDECESSOR_HANDOFF="$HANDOFF_ROOT/claude-execute-phase/latest.md"
```

If `$PREDECESSOR_HANDOFF` exists, `Read` it in full — a prior `/claude-execute-phase` run may have left context useful for the next roadmap (completed phases, decisions made, gotchas discovered mid-execution). Treat its contents as additional input to Step 1.

Defense-in-depth checks (handoffs are stored inside each repo, which prevents the common cross-project case, but these still catch symlink-shared workspaces, manual file copies, and stale handoffs):

- If the handoff's `from:` field is not `claude-execute-phase` or its timestamp is older than 7 days, flag via `AskUserQuestion` with `[use anyway, ignore, abort]`.
- Parse the handoff's `artifact:` field and verify at least one referenced path resolves under `$(git rev-parse --show-toplevel)`. On mismatch, surface `AskUserQuestion` with `[use anyway, ignore, abort]`.

If absent, proceed — this run is standalone.
## Step 8.5 — External CLI review

Follow [external-review.md](../assets/external-review.md): stage `assets/review_prompt.md`
verbatim under `## Panel charter` and the roadmap or plan under
`## Planning artifact` in the same `REVIEW_BUNDLE`, then run:

```bash
REVIEW_OUT="${ARTIFACT_PATH}_reviews-$(date -u +%Y%m%dT%H%M%SZ).json"
echo "$REVIEW_OUT"
(set -C; [ -z "$(git ls-files -- "$REVIEW_OUT" 2>/dev/null)" ] &&
  phase-loop advisor-board "$REVIEW_BUNDLE" --advisory --json > "$REVIEW_OUT")
```

Each review gets its own file. The command stops if that name is already on disk or in Git's index;
run it again for a new name. Use the printed path wherever these instructions name the
`_reviews-<time>.json` file.

Keep `--advisory` on native-fill emit and invoke calls as that procedure
requires. This optional review is non-gating and cannot use `--landing-tier`;
it does not replace the gating plan-landing review.

## Close-out — Reflection + Handoff templates

Stage the roadmap/plan artifacts before writing either close-out file so the deliverable is preserved in the index unless the user explicitly forbade staging.

After artifacts are staged or confirmed tracked, resolve paths:

Resolve `REPO_HASH` and `BRANCH_SLUG` from `phase_loop_runtime.discovery.repo_identity(repo_root)` (`repo_hash` and `branch_slug`). Use the active runner's `RUN_ID`, or allocate one unique ID for this manual run; `repo_identity` does not generate run IDs.

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=claude) && [ -n "$SKILL_ROOT" ] || exit 1
HANDOFF_ROOT=$(cd "$(git rev-parse --show-toplevel 2>/dev/null || pwd)" && phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
: "${REPO_HASH:?set REPO_HASH}" "${BRANCH_SLUG:?set BRANCH_SLUG}" "${RUN_ID:?set RUN_ID}"
REFLECTION_PATH="$SKILL_ROOT/claude-phase-roadmap-builder/reflections/$REPO_HASH/$BRANCH_SLUG/$RUN_ID.md"
REPO_ROOT=$(git rev-parse --show-toplevel 2>/dev/null || pwd)
REPO_LOCAL_HANDOFF="$HANDOFF_ROOT/claude-phase-roadmap-builder/latest.md"
mkdir -p "$(dirname "$REPO_LOCAL_HANDOFF")"
SKILL_MD="$SKILL_ROOT/claude-phase-roadmap-builder/SKILL.md"
```

Write BOTH files directly via the Write tool — this is the primary path.

FILE 1 — REPO-AGNOSTIC reflection → write to `<REFLECTION_PATH>`

```
# claude-phase-roadmap-builder reflection — <ISO timestamp>

## Run context
- Skill: claude-phase-roadmap-builder
- Timestamp: <ISO timestamp>
- Repo: <repo>
- Branch: <branch>
- Commit: <commit>
- Artifact: <artifact path if any, or none>
- Skills read this run: <comma-separated skills whose SKILL.md was actually opened this run, or none>

## What worked
- <bullet, about the SKILL's instructions>

## What didn't
- <bullet, about friction or gaps in the SKILL's instructions>

## Improvements to SKILL.md
- <specific, actionable change to the instructions>
```

Outside `## Run context`, do NOT reference this project, codebase, filenames, or domain in FILE 1. Feedback is about how the skill's instructions performed, for a future meta-skill that digests reflections across runs.

FILE 2 — REPO-SPECIFIC handoff → write to `<REPO_LOCAL_HANDOFF>` (per-repo slot; overwrites any prior handoff from this skill in the same repo)

Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon makes the frontmatter invalid.

```
---
from: claude-phase-roadmap-builder
timestamp: "<ISO>"
repo: "<REPO_HASH>"
repo_root: "<absolute repository root>"
branch: "<branch>"
branch_slug: "<BRANCH_SLUG>"
commit: "<HEAD commit SHA>"
run_id: "<RUN_ID>"
artifact: "<absolute path(s) to roadmap spec + any reviews written>"
artifact_state: "<staged|tracked|modified|unstaged|untracked|blocked>"
next_skill: "<claude-plan-phase|none>"
next_command: "</claude-plan-phase roadmap-path ALIAS|none - reason>"
next_phase: "<ALIAS - phase name|none - reason>"
---
<!--
  Consumer validation — before acting on this handoff:
  1. Verify `from:` matches the expected predecessor skill.
  2. Verify `timestamp:` is within the last 7 days.
  3. Verify every `artifact:` path resolves under your current
     `$(git rev-parse --show-toplevel)`. If any path points to a
     different repo, stop and surface it to the user — the handoff
     was written against a different workspace.
-->

# Handoff for the next skill

## Summary
<2-3 sentences: what was produced, where to find it.>

## Key decisions made this run
- <numbered, one line each>

## Open items for the next skill
- <concrete, actionable — e.g., "Lane SL-3 expects the
  plugins_for(repo_id) signature from IF-0-P3-1; verify it
  before planning P4">

## Repo-specific gotchas surfaced
- <things that surprised this run; quirks of THIS codebase>

## Planning artifacts staged this run
- <path> @ <artifact_state>

## Next skill's likely scope
- <best-effort forecast of which files/paths the next skill will touch>
```

Optionally delegate to a spawned frontier-tier Agent instead when independent review with a fresh context window is desired (e.g., after complex runs). Resolve the model from the active executor/model policy:

```
Agent(
  subagent_type: "general-purpose",
  model: "<frontier-model-id>",
  name: "claude-phase-roadmap-builder-closeout",
  prompt: """
    Review the skill at <SKILL_MD> and the current execution transcript.
    Write FILE 1 to <REFLECTION_PATH> and FILE 2 to <REPO_LOCAL_HANDOFF> using
    the FILE 1 and FILE 2 templates in this reference file.
  """
)
```

After the files are written, print to the user:

> Roadmap written to `<spec-path>`.
> Reflection saved to `<REFLECTION_PATH>`.
> Handoff written to `<REPO_LOCAL_HANDOFF>`.
>
> Recommended next step: run `/clear` to reset your context window, then invoke `/claude-plan-phase <spec-path> <ALIAS>`. The next skill reads the handoff automatically.
