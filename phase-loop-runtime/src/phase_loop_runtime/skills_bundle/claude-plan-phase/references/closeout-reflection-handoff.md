# claude-plan-phase — reflection and handoff close-out

Reference for `claude-plan-phase` (linked from its `SKILL.md`, section
`Close-out — Reflection + Handoff`). Interactive runs only: adapter mode must
not write `~/.claude/**` reflection or handoff files.

## Contents

- Resolve paths
- FILE 1 — reflection template
- FILE 2 — repo-local handoff template
- Optional close-out agent
- Final message to the user

## Resolve paths

After artifacts are staged or confirmed tracked, resolve paths. The block below sets the reflection path from `RUN_ID`; do not use the legacy `_shared/next_reflection_path.py` helper or a date-based filename.

Resolve `REPO_HASH` and `BRANCH_SLUG` from `phase_loop_runtime.discovery.repo_identity(repo_root)` (`repo_hash` and `branch_slug`). Use the active runner's `RUN_ID`, or allocate one unique ID for this manual run; `repo_identity` does not generate run IDs.

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=claude) && [ -n "$SKILL_ROOT" ] || exit 1
HANDOFF_ROOT=$(phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
: "${REPO_HASH:?set REPO_HASH}" "${BRANCH_SLUG:?set BRANCH_SLUG}" "${RUN_ID:?set RUN_ID}"
REFLECTION_PATH="$SKILL_ROOT/claude-plan-phase/reflections/$REPO_HASH/$BRANCH_SLUG/$RUN_ID.md"
REPO_ROOT=$(git rev-parse --show-toplevel 2>/dev/null || pwd)
REPO_LOCAL_HANDOFF="$HANDOFF_ROOT/claude-plan-phase/latest.md"
mkdir -p "$(dirname "$REPO_LOCAL_HANDOFF")"
SKILL_MD="$SKILL_ROOT/claude-plan-phase/SKILL.md"
```

Primary path: the orchestrator writes BOTH files directly with the Write tool. Before writing either file, ensure the plan doc has been staged in the preceding Close-out "Stage artifact" section unless the user explicitly forbade staging.

## FILE 1 — reflection template

FILE 1 — REPO-AGNOSTIC reflection → `<REFLECTION_PATH>`:

```markdown
# claude-plan-phase reflection — <ISO timestamp>

## Run context
- Skill: claude-plan-phase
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

Apart from the fields under `## Run context`, do NOT reference this project, codebase, filenames, or domain in FILE 1. Feedback is about how the skill's instructions performed, for a future meta-skill that digests reflections across runs.

## FILE 2 — repo-local handoff template

FILE 2 — REPO-SPECIFIC handoff → `<REPO_LOCAL_HANDOFF>` (per-repo slot; overwrites any prior handoff from this skill in the same repo):

Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon followed by a space makes the frontmatter invalid.

```markdown
---
from: claude-plan-phase
timestamp: "<ISO>"
repo: "<REPO_HASH>"
repo_root: "<absolute repository root>"
branch: "<branch>"
branch_slug: "<BRANCH_SLUG>"
commit: "<HEAD commit SHA>"
run_id: "<RUN_ID>"
artifact: "<absolute path to plan doc + reviews if any>"
artifact_state: "<staged|tracked|modified|unstaged|blocked>"
next_skill: "<claude-execute-phase|none>"
next_command: "</claude-execute-phase <plan-doc-path>|none - reason>"
next_phase: "<PHASE_ALIAS - execution ready|PHASE_ALIAS - blocked: reason>"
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

# Handoff for claude-execute-phase

## Summary
<2-3 sentences: phase planned, lanes count, plan doc path.>

## Key decisions made this run
- <numbered, one line each — lane boundaries, IF-freeze signatures, consensus outcomes if --consensus was used>

## Open items for claude-execute-phase
- <concrete — e.g., "SL-2 depends on SL-1's StoreRegistry.get signature; ensure lane ordering in dispatch">

## Repo-specific gotchas surfaced
- <quirks of THIS codebase discovered during planning>

## Planning artifacts staged this run
- <path> @ <artifact_state>

## Execute-phase's likely scope
- <file globs from Owned files across lanes>
```

## Optional close-out agent

Optional alternative: when fresh-context independent review is desired, the orchestrator MAY instead spawn ONE close-out agent using the `frontier` tier with the prompt below. Use this only when the orchestrator wants a clean-context review of the transcript before writing.

```
Agent(
  subagent_type: "general-purpose",
  model: "<frontier-model-id>",
  name: "claude-plan-phase-closeout",
  prompt: """
    Review the skill at <SKILL_MD> and the current execution transcript.
    Produce the two files above (same schemas) via the Write tool to
    <REFLECTION_PATH> and <REPO_LOCAL_HANDOFF>.
  """
)
```

## Final message to the user

After the files are written, print to the user:

> Plan written to `<plan-doc-path>`.
> Reflection saved to `<REFLECTION_PATH>`.
> Handoff written to `<REPO_LOCAL_HANDOFF>`.
>
> Recommended next step: run `/clear` to reset your context window, then invoke `/claude-execute-phase <plan-doc-path>`. The next skill reads the handoff automatically.
