# claude-execute-phase — Step 9.5 close-out: reflection and handoff

Reference for `claude-execute-phase` (linked from its `SKILL.md`). Read it at Step 9.5, before writing the reflection and handoff.

## Contents

- Step 9.5 — Close-out: Reflection + Handoff

## Step 9.5 — Close-out: Reflection + Handoff

Before close-out, run `git status --short -- <plan_path> <roadmap_path>` for every consumed or updated planning artifact. If any planning artifact is untracked or modified and the user did not explicitly forbid staging, run `git add <path>` for each artifact, with one exception: in a repo that has the registry `specs/roadmap-status.json`, leave an untracked file that matches `specs/phase-plans-*.md` (`*` also matches `/`) untracked unless the registry lists it, because tracking it makes the runner refuse every roadmap in the repo. Rerun status and report `Artifact state: staged|tracked|modified|unstaged|untracked|blocked` for each artifact. Do not commit unless the user explicitly asked for a commit. Repo-local handoff files are operational state: do not `git add` an ignored handoff alongside the plan artifact unless the plan's owned-files/allowlist explicitly includes the handoff directory; leave ignored handoffs ignored and exclude them from artifact-state reporting.

Determine the next step before final response and handoff:

- If the current phase is incomplete or verification failed, set `Next phase: <current alias> - blocked: <blocker>` and `Next command: none - <blocker>`.
- If another generated phase plan is ready, set `Next phase: <next alias> - execution ready` and `Next command: /claude-execute-phase <next-plan-path>`.
- If the roadmap has an unplanned ready phase, set `Next phase: <next alias> - planning ready` and `Next command: /claude-plan-phase <roadmap-path> <next-alias>`.
- If the roadmap needs extension, set `Next phase: none - roadmap extension needed` and `Next command: /claude-phase-roadmap-builder`.
- If all phases are complete, set `Next phase: none - roadmap complete` and `Next command: none - roadmap complete`.

Resolve paths, with an inline fallback for the reflection helper:

Resolve `REPO_HASH` and `BRANCH_SLUG` from `phase_loop_runtime.discovery.repo_identity(repo_root)` (`repo_hash` and `branch_slug`). Use the active runner's `RUN_ID`, or allocate one unique ID for this manual run; `repo_identity` does not generate run IDs.

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=claude) && [ -n "$SKILL_ROOT" ] || exit 1
HANDOFF_ROOT=$(phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
: "${REPO_HASH:?set REPO_HASH}" "${BRANCH_SLUG:?set BRANCH_SLUG}" "${RUN_ID:?set RUN_ID}"
REFLECTION_PATH="$SKILL_ROOT/claude-execute-phase/reflections/$REPO_HASH/$BRANCH_SLUG/$RUN_ID.md"
REPO_ROOT=$(git rev-parse --show-toplevel 2>/dev/null || pwd)
REPO_LOCAL_HANDOFF="$HANDOFF_ROOT/claude-execute-phase/latest.md"
mkdir -p "$(dirname "$REPO_LOCAL_HANDOFF")"
SKILL_MD="$SKILL_ROOT/claude-execute-phase/SKILL.md"
```

**Primary path — orchestrator writes inline.** The orchestrator writes BOTH files directly via the Write tool using the schemas below. This is the default.

**Optional alternative.** The orchestrator MAY instead spawn a frontier-tier agent for fresh-context independent review. Use this only when independent review is desired.

FILE 1 — REPO-AGNOSTIC reflection → write to `<REFLECTION_PATH>`

```
# claude-execute-phase reflection — <ISO timestamp>

## Run context
- Skill: claude-execute-phase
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

Do NOT reference this project, codebase, filenames, or domain.

FILE 2 — REPO-SPECIFIC handoff → write to `<REPO_LOCAL_HANDOFF>` (per-repo slot; overwrites any prior handoff from this skill in the same repo)

Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon followed by a space makes the frontmatter invalid.

```
---
from: claude-execute-phase
timestamp: "<ISO>"
repo: "<REPO_HASH>"
repo_root: "<absolute repository root>"
branch: "<branch>"
branch_slug: "<BRANCH_SLUG>"
commit: "<HEAD commit SHA>"
run_id: "<RUN_ID>"
artifact: "<absolute path to the executed phase plan>"
artifact_state: "<staged|tracked|modified|unstaged|untracked|blocked>"
next_skill: "<claude-execute-phase|claude-plan-phase|claude-phase-roadmap-builder|none>"
next_command: "</claude-execute-phase next-plan-path|/claude-plan-phase roadmap-path next-alias|/claude-phase-roadmap-builder|none - reason>"
next_phase: "<next alias - status|none - reason>"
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

The next skill in the chain is usually `/claude-plan-phase` for the
subsequent phase, or `/claude-phase-roadmap-builder` if the user is
appending new phases to the roadmap.

## Summary
<2-3 sentences: which phase completed, how many lanes merged,
final verification state.>

## Key decisions made this run
- <numbered, one line each — salvaged commits, retry outcomes,
  which lanes needed escalated models>

## Open items for the next skill
- <concrete — e.g., "Phase P2A is next; its Interfaces consumed
  list references IF-0-P1-1 which was frozen with signature X">

## Repo-specific gotchas surfaced
- <surprises this run: slow tests, flaky browser checks,
  unexpected module coupling, quirks worth knowing>

## Files committed this run
- <merge-commit SHAs, with lane ID and brief description>

## Planning artifacts staged this run
- <path> @ <artifact_state>

## Next skill's likely scope
- <forecast of what claude-plan-phase / claude-phase-roadmap-builder will touch next>
```
