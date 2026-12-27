# claude-plan-detailed — reflection and handoff close-out

Reference for `claude-plan-detailed` (linked from its `SKILL.md`, Step 8).

## Contents

- Write the close-out
- Reflection template
- Handoff template
- Consumer-validation preamble
- Fallback for an older runtime

## Write the close-out

Write both bodies yourself in this session, from the templates below. Do not launch an agent for close-out.

1. Use the active runner's `RUN_ID`, or allocate one unique ID for this manual run. Write the two bodies as `reflection.md` and `handoff.md` in a new private directory (`BODY_DIR`) from `mktemp -d`, outside the repo.
2. Set `PLAN_PATH` to the path of the plan written in Step 4. Run the helper, substituting literal values when shell variables do not carry over between commands. It resolves the paths, stamps the handoff frontmatter, checks the inputs (every artifact must exist inside the repo) and writes the run's reflection, its handoff and `latest.md`:

   ```bash
   phase-loop skill-closeout "--harness=claude" --skill "claude-plan-detailed" --repo . \
     --run-id "$RUN_ID" --artifact "$PLAN_PATH" \
     --reflection-body "$BODY_DIR/reflection.md" --handoff-body "$BODY_DIR/handoff.md"
   ```

3. Act on the exit code:
   - `0`: report the paths it printed, then delete the private directory.
   - `2`: it refused and wrote nothing. Fix the input it names and rerun. If you cannot, report the refusal and stop. A runtime without this command also exits `2`; only the check in the fallback below tells them apart.
   - `1`: the write failed and was rolled back. Report it; retry only after the cause is fixed.

   Never write these files by hand after a refusal or a failure.

Repeat `--artifact` for the `_reviews.json.<random>` sibling when `--review-external` produced one. The plan goes first: it becomes `artifact:`, and the rest become `additional_artifacts:`.

## Reflection template

Do NOT reference this project or the specific plan produced.

```markdown
# claude-plan-detailed reflection — <ISO>

## Run context
- Skill: claude-plan-detailed
- Timestamp: <ISO timestamp>
- Repo: <repo>
- Branch: <branch>
- Commit: <commit>
- Artifact: <artifact path if any, or none>
- Skills read this run: <comma-separated skills whose SKILL.md was actually opened this run, or none>

## What worked
- <bullet about the SKILL's instructions>

## What didn't
- <bullet about friction or gaps in the SKILL's instructions>

## Improvements to SKILL.md
- <specific, actionable change, or "None.">
```

## Handoff template

Write only this body. The helper adds the frontmatter and the preamble above it.

```markdown
# Handoff for the implementer

## Summary
<1–2 sentences: task, plan doc path, rough scope.>

## Key decisions made this run
- <numbered, one line each>

## Open items for the implementer
- <concrete, actionable — e.g., "confirm the refresh-token TTL
  matches the session policy in auth-config.ts">

## Repo-specific gotchas surfaced
- <quirks discovered during research — patterns to match, files
   not to touch>

## Files the implementer will touch
- <enumerated from the plan>
```

## Consumer-validation preamble

The handoff's frontmatter starts at the first byte, because consumers read it only there. This comment follows it directly:

```markdown
<!--
  Consumer validation — before acting on this handoff:
  1. Verify `from:` is `claude-plan-detailed`.
  2. Verify `timestamp:` is within the last 7 days.
  3. Verify every `artifact:` and `additional_artifacts:` path resolves
     under your current `$(git rev-parse --show-toplevel)`. If any path
     points to a different repo, stop and surface it to the user — the
     handoff was written against a different workspace.
-->
```

## Fallback for an older runtime

Use the fallback only when the runtime predates the helper: `phase-loop skill-closeout --help` fails while `phase-loop skill-paths handoff-root --repo .` succeeds. If both fail, restore the runtime and stop.

Resolve `REPO_HASH` and `BRANCH_SLUG` from `phase_loop_runtime.discovery.repo_identity(repo_root)` (`repo_hash` and `branch_slug`); `repo_identity` does not generate run IDs.

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=claude) && [ -n "$SKILL_ROOT" ] || exit 1
HANDOFF_ROOT=$(phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
: "${REPO_HASH:?set REPO_HASH}" "${BRANCH_SLUG:?set BRANCH_SLUG}" "${RUN_ID:?set RUN_ID}"
REFLECTION_PATH="$SKILL_ROOT/claude-plan-detailed/reflections/$REPO_HASH/$BRANCH_SLUG/$RUN_ID.md"
RUN_HANDOFF="$HANDOFF_ROOT/claude-plan-detailed/$RUN_ID.md"
REPO_LOCAL_HANDOFF="$HANDOFF_ROOT/claude-plan-detailed/latest.md"
```

Keep the helper's contract:

- Check that every artifact exists and resolves inside the repo; stop if one does not.
- Require a full `RUN_ID` match of `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. Reject `latest` and `archive` in any case.
- Use only the paths above. Stop for an existing run file, a non-file latest pointer, a non-directory parent or any symlink below the bundle or repo root, including the target itself.
- Start the handoff with its frontmatter at the first byte: `from`, `timestamp`, `repo` (the `REPO_HASH`), `repo_root`, `branch`, `branch_slug`, `commit`, `run_id` and `artifact` (plus `additional_artifacts` for a reviews file); then the consumer-validation comment, then the body. Put every value except `from` in double quotes (each `additional_artifacts` path on its own), and write any double quote inside a value as `\"` and any backslash as `\\`.
- Stage all three files privately next to their targets, using identical handoff bytes for the run and `latest.md`. Reserve both run names exclusively (`O_CREAT | O_EXCL`, mode 0600). Use `os.replace` to publish each staged run file, then atomically replace `latest.md` last.
- On failure keep the previous `latest.md`, remove only this attempt's temporary files, reserved or published run files and newly created empty directories, and report any cleanup failure. If these guarantees are unavailable, stop before writing.
