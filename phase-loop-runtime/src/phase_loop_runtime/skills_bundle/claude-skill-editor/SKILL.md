---
name: claude-skill-editor
description: "Claude Code skill editor. Applies plans from <harness>-skill-improvement-planner, updates targeted skills, and archives consumed reflections after successful edits."
---

# <harness>-skill-editor

## Runtime State

For reflections, handoffs, and latest handoff pointers, follow the repo/branch/run-isolated layout from `phase_loop_runtime.skill_paths`. That contract supersedes any older flat closeout examples retained for historical context in this skill.

Applies the plan produced by `<harness>-skill-improvement-planner` to the target SKILL.md files. Interprets each recommendation, edits the canonical source, regenerates the bundle, and archives the reflections the plan consumed so they won't drive another pass.

## Pipeline

Canonical source for every `<harness>-*` workflow skill is `skills-src/claude/<harness>-<skill>/SKILL.md` in the agent-harness checkout (IF-0-CANON-1, `docs/phase-loop/skills-canonical-source.md`):

1. Canonical source: `skills-src/claude/<harness>-<skill>/` (edit here, nowhere else).
2. Generated bundle: `python3 phase-loop-runtime/scripts/regenerate_skills_bundle.py` → `phase-loop-skills/`, then `python3 phase-loop-runtime/scripts/sync_skills_bundle.py` → packaged `skills_bundle/`. A hand edit to a generated copy fails the parity gate.
3. Installed runtime roots: `~/.claude/skills/`, `~/.codex/skills/`, `~/.gemini/skills/`, and `~/.config/opencode/skills/`.

## When to use

- Right after a `<harness>-skill-improvement-planner` run. Its handoff points here.
- The user names a plan file explicitly and wants it applied.

## When NOT to use

- No plan file exists → run `/<harness>-skill-improvement-planner` first.
- User wants to edit a skill's instructions by hand → this skill is for applying a structured plan, not arbitrary edits.

## Inputs

| Arg | Required | Meaning |
|---|---|---|
| `<plan-path>` | no | Absolute path to a plan produced by `<harness>-skill-improvement-planner`. Default: read `$(phase-loop skill-paths handoff-root --repo .)/<harness>-skill-improvement-planner/latest.md`'s `artifact:` field. |
| `--dry-run` | no | Parse the plan and print what WOULD change without editing any files. |
| `--no-push` | no | Commit but skip `git push`. Default: push the feature branch. |

## Workflow

### Step 0 — Resolve plan path

If `<plan-path>` passed, use it verbatim.

Else read `$(phase-loop skill-paths handoff-root --repo .)/<harness>-skill-improvement-planner/latest.md`:

- Validate YAML frontmatter `from: <harness>-skill-improvement-planner`. On mismatch → flag via `AskUserQuestion` with `[use anyway, provide plan path, abort]`.
- Validate timestamp < 7 days old. On staleness → same AskUserQuestion.
- Extract `artifact:` → this is the plan path.

If neither source yields a path, stop and ask the user to provide one via `AskUserQuestion`.

### Step 1 — Parse the plan

Read the plan file. Extract:

- **Frontmatter** — YAML block at top. Fields:
  - `from: <harness>-skill-improvement-planner` (validate)
  - `timestamp:`
  - `min_reflections:`
  - `corpus_manifest:` — the collector manifest the archive step reads
  - `reflections_consumed:` — list of absolute paths (this is the archival worklist)
- **Recommendations per skill** — `### <skill-name>` subheadings under `## Recommendations by skill`. For each subheading, collect every `**Change**:` bullet with its `**Rationale**:`, `**Target**:` and `**Supporting reflections**:` lines.
- **Cross-cutting recommendations** — same structure under `## Cross-cutting recommendations`; these name multiple skills each.
- **Speculative / low-confidence notes** — record but do not act on.
- **Contradictions surfaced** — record and print to user; do not auto-resolve. If contradictions exist, surface before applying and offer to skip affected recommendations.

Give every recommendation an ID in plan order: `REC-001`, `REC-002` and so on, per-skill recommendations first, then cross-cutting ones. The same plan always yields the same IDs. A cross-cutting recommendation has one ID, shared by every skill it targets.

Build a per-skill work list in ID order. Each entry: `(id, skill_name, change_text, rationale, supporting_reflection_ids, user_decision)`. `user_decision` holds the user's answer when the plan surfaced a contradiction about it. A recommendation whose contradiction the user has not resolved is not dispatched; mark it failed.

### Step 2 — Validate

- Every `reflections_consumed` path exists on disk. If any are missing → warn the user; skip them for archival but continue with edits.
- Every target skill named in recommendations has a canonical SKILL.md at `skills-src/claude/<harness>-<skill>/SKILL.md` under the agent-harness checkout. If missing → fail that recommendation and note it in the outcome report; never edit an installed or generated copy instead.
- Detect double-application: if the plan's timestamp is already recorded in `$(phase-loop skill-paths bundle-root --harness=<harness>)/<harness>-skill-editor/applied-plans.log`, ask via `AskUserQuestion` with `[apply again, abort]` — applying twice is usually wrong.

On `--dry-run`, print the worklist and exit. Skip Steps 3 to 7; a dry run writes no close-out files.

### Step 3 — Apply recommendations (one implementer pass per skill)

The plan already made the decisions, so its edits run on the implementer tier. Resolve `CLAUDE_REGULAR_MODEL` from `phase_loop_runtime.capability_registry`; do not copy a model ID from this file. If the Agent tool's `model` field accepts only family aliases (`opus`, `sonnet`, `haiku`, `fable`), pass the alias of that model's family. The same applies to the escalation launch below. A model or effort the user names wins.

Launch one Agent per target skill, with that skill's whole ordered list:

```
Agent(
  subagent_type: "general-purpose",
  model: "<CLAUDE_REGULAR_MODEL>",
  name: "<harness>-skill-editor-<skill>",
  prompt: <contents of assets/editor_prompt.md>
        + "\n\n# Effort\nMedium. The changes are already decided; apply them, do not redesign them."
        + "\n\n# Target skill\n<skill-name>"
        + "\n\n# Target SKILL.md path\n<absolute path>"
        + "\n\n# Recommendations, in order\n<for each: ID, change text, rationale, user decision or none>"
)
```

If the Agent tool offers an effort setting, set it to `medium`. Otherwise the effort line is guidance, not an enforced setting.

Passes for different skills may run in parallel. Never run two passes on the same skill at once.

Each pass returns a JSON array with one outcome per ID: `{id, applied, needs_decision, files_modified, diff_summary, error}`. Check that every ID you sent came back exactly once. Compare a missing, repeated or malformed outcome with the file's diff, and mark it failed unless the change is plainly there. Don't stop on individual failures; collect them all for the final report.

**Escalate at most once per skill per run**, to one Agent on the frontier model, `CLAUDE_HEAVY_MODEL` in `phase_loop_runtime.capability_registry` (the `heavy` tier). Use it when an outcome has `needs_decision: true`, or when a gate still fails in Step 4 after one local fix. Reuse the launch above with only the unresolved IDs and their errors. Add the outcomes already applied, which it must not redo or revert, and this permission: it may choose between readings that all carry out the recommendation, and names its choice in `diff_summary`.

- A frontier pass may settle how to apply a change. It may not make a policy choice the user has not made. When a recommendation conflicts with an existing instruction and the plan does not acknowledge it, ask via `AskUserQuestion` first. Without an answer, mark the recommendation failed.
- Do not escalate a missing skill, a missing anchor, a vague change, repo-specific text or a target outside `skills-src/`. Those are recorded failures.
- Whatever the frontier pass leaves unresolved is failed.

**Reconcile cross-cutting recommendations** after all passes return. One counts as applied only when every target skill applied it. Otherwise it is failed as a whole: keep the edits that landed, and report which targets have it and which do not.

### Step 4 — Regenerate and gate

From the agent-harness checkout root:

```bash
python3 phase-loop-runtime/scripts/regenerate_skills_bundle.py
python3 phase-loop-runtime/scripts/sync_skills_bundle.py
timeout 180 uv run --project phase-loop-runtime --locked python -m pytest \
  phase-loop-runtime/tests/test_skills_canon_parity.py phase-loop-runtime/tests/test_skills_bundle_drift.py -q
```

Use the locked runtime environment (`uv sync --locked` in `phase-loop-runtime`)
and run serially with no `-n`; check shared-host headroom before this narrow check.

If either gate fails, make one local fix in `skills-src/`, regenerate and rerun both gates. If a gate still fails, use the frontier pass for the skill at fault, unless that skill already had one. After every corrective pass, including a frontier pass from Step 3, regenerate and rerun **both** gates.

If either gate still fails at the end, treat every recommendation applied this run as failed for archival purposes, not only those of the skill at fault.

### Step 5 — Archive consumed reflections

Per the plan's archival directive:

1. Collect the reflections cited (via `**Supporting reflections**`) by any recommendation that failed, plus any consumed reflection whose only themes in the plan were deferred under `## Speculative / low-confidence notes` (whether deferred by rule 1, `convergence`, or `existing-skill-first` — i.e., cited under `## Speculative / low-confidence notes` and not cited by any applied recommendation, mechanism candidate, or rejected theme). The plan cites manifest ids (`R0012`) and `--exclude` takes paths, so look up each id's `path` in the manifest's `reflections` list.
2. From the agent-harness checkout root, archive everything else the manifest consumed:
   ```bash
   PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.reflection_corpus archive --manifest <corpus_manifest> \
     --exclude <path-cited-by-a-failed-or-deferred-only-reflection> ...
   ```
   Run it with `--dry-run` first and check the count. If it refuses, it has moved nothing: drop any `--exclude` for a path the manifest did not consume (that reflection already stays in place), fix any other cause it names, and rerun.
3. Excluded paths (and any consumed `duplicate_of` copies of those reflections, which `archive --exclude` preserves automatically) stay in place so the next cycle can reconsider them and accumulate independent support.

The manifest decides what is consumed: the admitted reflections of ready skills, reflections excluded with no friction and no proposal (`no_friction_or_proposal`), and duplicates (`duplicate_of`) whose kept twin is also consumed. Repo-specific proposal lines are dropped without discarding generic sibling proposals or usable friction. All other reflections stay in place, including capped or oversized ones and those of skills still below the threshold, so their friction can count in a later pass. An admitted reflection of a ready skill whose themes were neither failed nor solely deferred is still archived; it has been considered.

A reflection with only a rejected repo-specific (`improvements_repo_specific`) or ledger-only (`improvements_ledger_only`) proposal stays in place; it is not consumed as empty.

### Step 6 — Commit + push

Commit in the agent-harness checkout on a feature branch, never on `main`:

```bash
git add skills-src/ phase-loop-skills/ phase-loop-runtime/src/phase_loop_runtime/skills_bundle/
git commit -m "chore(skills): apply improvement plan <plan-timestamp>

Applied N of M recommendations from <plan-path>. skills-src/ is the edit;
phase-loop-skills/ and skills_bundle/ are regenerated output. Consumed
reflections moved to each skill's reflections/<repo_hash>/<branch_slug>/archive/.

Co-Authored-By: <actual contributing model name> <noreply@anthropic.com>"
```

Use the actual contributing model in attribution; for example, `Claude Opus 4.8` applies only to a historical run made with that model.

`git push` the feature branch unless `--no-push`. Opening and merging the PR follow the repo's own review rules.

Append the plan's timestamp + path to `$(phase-loop skill-paths bundle-root --harness=<harness>)/<harness>-skill-editor/applied-plans.log` so Step 2's double-apply check has state to read. Reinstalling the skills (an applied `phase-loop install`, or `install-agent-harness.sh`) deletes this log and each skill's `reflections/` and `plans/`; back them up first and restore them afterwards.

### Step 7 — Close-out (standard pattern)

Write both bodies yourself in this session, from the templates below. Do not launch an agent for close-out.

1. Use the active runner's `RUN_ID`, or allocate one unique ID for this manual run. Write the two bodies as `reflection.md` and `handoff.md` in a new private directory (`BODY_DIR`) from `mktemp -d`, outside the repo.
2. Set `PLAN_PATH` to the plan path resolved in Step 0. Run the helper, substituting literal values when shell variables do not carry over between commands. It resolves the paths, stamps the handoff frontmatter, checks the inputs (the artifact may live outside the repo) and writes the run's reflection, its handoff and `latest.md`:

   ```bash
   phase-loop skill-closeout "--harness=<harness>" --skill "<harness>-skill-editor" --repo . \
     --run-id "$RUN_ID" --artifact "$PLAN_PATH" \
     --reflection-body "$BODY_DIR/reflection.md" --handoff-body "$BODY_DIR/handoff.md"
   ```

3. Act on the exit code:
   - `0`: report the paths it printed, then delete the private directory.
   - `2`: it refused and wrote nothing. Fix the input it names and rerun. If you cannot, report the refusal and stop. A runtime without this command also exits `2`; only the check in the fallback below tells them apart.
   - `1`: the write failed and was rolled back. Report it; retry only after the cause is fixed.

   Never write these files by hand after a refusal or a failure.

Reflection body, repo-agnostic. Do NOT reference this project or the specific plan applied:

```markdown
# <harness>-skill-editor reflection — <ISO>

## Run context
- Skill: <harness>-skill-editor
- Timestamp: <ISO>
- Skills read this run: <comma-separated skills whose SKILL.md was actually opened this run, or none>

## What worked
- <bullet about the SKILL's instructions>

## What didn't
- <friction the SKILL's instructions caused or failed to prevent>

## Improvements to SKILL.md
- <specific, actionable change, or "None.">
```

Handoff body, repo-specific. The helper adds the frontmatter above it (`from: <harness>-skill-editor`, `timestamp`, `artifact` and the repo, branch and run fields):

```markdown
# Handoff

## Summary
<applied N of M recommendations from the plan; archived K reflections.>

## Key decisions made this run
- <which recommendation IDs were skipped, failed or escalated and why, e.g.,
   contradictions surfaced, target skill missing, agent error>

## Files changed this run
- <SKILL.md paths + commit SHAs>

## Next skill
- Usually no immediate next skill — the pipeline has closed the loop.
  A new `/<harness>-phase-roadmap-builder` run uses the improved instructions
  only after the skills are reinstalled from a checkout or release that has them.
```

Use the fallback only when the runtime predates the helper: `phase-loop skill-closeout --help` fails while `phase-loop skill-paths handoff-root --repo .` succeeds. If both fail, restore the runtime and stop.

Resolve `REPO_HASH` and `BRANCH_SLUG` from `phase_loop_runtime.discovery.repo_identity(repo_root)` (`repo_hash` and `branch_slug`); `repo_identity` does not generate run IDs.

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=<harness>) && [ -n "$SKILL_ROOT" ] || exit 1
HANDOFF_ROOT=$(phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
: "${REPO_HASH:?set REPO_HASH}" "${BRANCH_SLUG:?set BRANCH_SLUG}" "${RUN_ID:?set RUN_ID}"
REFLECTION_PATH="$SKILL_ROOT/<harness>-skill-editor/reflections/$REPO_HASH/$BRANCH_SLUG/$RUN_ID.md"
RUN_HANDOFF="$HANDOFF_ROOT/<harness>-skill-editor/$RUN_ID.md"
REPO_LOCAL_HANDOFF="$HANDOFF_ROOT/<harness>-skill-editor/latest.md"
```

Keep the helper's contract:

- Check that the artifact exists.
- Require a full `RUN_ID` match of `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. Reject `latest` and `archive` in any case.
- Use only the paths above. Stop for an existing run file, a non-file latest pointer, a non-directory parent or any symlink below the bundle or repo root, including the target itself.
- Start the handoff with its frontmatter at the first byte: `from`, `timestamp`, `repo` (the `REPO_HASH`), `repo_root`, `branch`, `branch_slug`, `commit`, `run_id` and `artifact`; then the body. Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`.
- Stage all three files privately next to their targets, using identical handoff bytes for the run and `latest.md`. Reserve both run names exclusively (`O_CREAT | O_EXCL`, mode 0600). Use `os.replace` to publish each staged run file, then atomically replace `latest.md` last.
- On failure keep the previous `latest.md`, remove only this attempt's temporary files, reserved or published run files and newly created empty directories, and report any cleanup failure. If these guarantees are unavailable, stop before writing.

Exit message to user:

> Applied `<N>` of `<M>` recommendations from `<plan-path>`.
> `<K>` reflections archived.
> Reflection saved to `<REFLECTION_PATH>`.
> Handoff written to `<REPO_LOCAL_HANDOFF>`.
> Bundle regenerated; parity and drift gates `<pass|fail>`.
>
> Recommended next step: review and merge the branch. The improved skill instructions take effect only after the skills are reinstalled; back up their `reflections/`, `plans/` and `applied-plans.log` first.

## Failure policy

- **An edit needs a decision** → one frontier pass for that skill's unresolved IDs (Step 3); an open policy choice goes to the user instead.
- **Agent can't apply an edit** → mark recommendation failed, preserve its supporting reflections, continue with others.
- **A cross-cutting recommendation lands in only some targets** → mark it failed, preserve its supporting reflections, report the targets.
- **A gate still fails after the corrective passes** → preserve the supporting reflections of every recommendation applied this run.
- **Target skill missing** → mark failed, preserve its reflections, continue.
- **Plan file malformed** → surface to user via `AskUserQuestion`, offer abort.
- **Contradictions in plan** → print both sides, ask user which (or neither) to apply, continue with the rest.
- **Commit or push fails** → report to user; leave the working tree as-is for inspection.

## Reference files

- `assets/editor_prompt.md` — the full prompt given to each per-skill edit Agent.


Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

## Closeout

Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.
