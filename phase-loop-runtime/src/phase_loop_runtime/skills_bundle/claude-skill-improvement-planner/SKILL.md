---
name: claude-skill-improvement-planner
description: "Claude Code skill feedback aggregator. Reads workflow skill reflections, groups recurring recommendations, and writes an improvement plan for <harness>-skill-editor."
---

# <harness>-skill-improvement-planner

## Runtime State

For reflections, handoffs, and latest handoff pointers, use the roots from `phase-loop skill-paths` and the paths that `phase-loop skill-closeout` builds (Step 6). Reflections are separated by repo, branch and run; handoffs share one `latest.md` per skill in each checkout, across branches.

Reads reflection files produced by every workflow skill's close-out step — plus reflections emitted by the meta-skills (`<harness>-skill-improvement-planner`, `<harness>-skill-editor`) themselves — aggregates recurring themes across runs, and writes an improvement plan. Does not edit skills. A separate `<harness>-skill-editor` skill ingests the plan and performs the edits. Including the meta-skills' own reflections closes the self-improvement loop so this planner and the editor can be iterated on with the same pipeline they drive.

## Pipeline

Canonical source for every `<harness>-*` workflow skill is `skills-src/claude/<harness>-<skill>/SKILL.md` in the agent-harness checkout (IF-0-CANON-1, `docs/phase-loop/skills-canonical-source.md`):

1. Canonical source: `skills-src/claude/<harness>-<skill>/` (edit here).
2. Generated bundle: `python3 phase-loop-runtime/scripts/regenerate_skills_bundle.py` → `phase-loop-skills/`, then `python3 phase-loop-runtime/scripts/sync_skills_bundle.py` → packaged `skills_bundle/`.
3. Installed runtime roots: `~/.claude/skills/`, `~/.codex/skills/`, `~/.gemini/skills/`, and `~/.config/opencode/skills/`.

Name target files under `skills-src/` only; generated and installed copies are never the source of truth.

## When to use

- The user wants to audit accumulated reflections and decide what to change.
- Several phases have executed; reflections have built up at `$(phase-loop skill-paths bundle-root --harness=<harness>)/<skill>/reflections/`.
- The user asks about updating skills based on past runs.

## When NOT to use

- User wants to edit a skill directly — they want `/<harness>-skill-editor` or manual edits.
- No reflections exist yet — the skill will exit with a user-facing message.

## Inputs

| Arg | Required | Meaning |
|---|---|---|
| `--target <skill-name>` | no | Plan only for one skill; skip the rest. Default: every in-scope skill (Step 1). |
| `--corpus <dir>` | no | A collector output directory (`bundle.md`, `manifest.json`, `rule_enforcement.md`). Default: run the collector in Step 1. |
| `--min-reflections <N>` | no | Default 2. Skip skills with fewer admitted reflections (un-archived, and left after the quality filter and its per-branch cap) to avoid acting on noise. |
| `--output <path>` | no | Override the generated plan path. |

## Workflow

### Step 1 — Collect the corpus

Do not hand-glob. Run the collector, which scans every harness skill root (the roots resolved for Codex, Harness, Gemini and OpenCode), excludes `archive/`, and applies the capture quality filter. Run it from the agent-harness checkout root:

```bash
PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.reflection_corpus collect --out-dir <dir> --min-reflections <N>
```

It writes `<dir>/bundle.md` (the aggregator input, grouped by bare skill) and `<dir>/manifest.json` (`reflections_consumed`, per-reflection exclusions, `ready_skills`), and `<dir>/rule_enforcement.md` (the shipped rule→enforcer registry, trusted package data that the admission gates read). In scope, for every harness prefix:

- `<harness>-phase-roadmap-builder`
- `<harness>-plan-phase`
- `<harness>-execute-phase`
- `<harness>-plan-detailed`
- `<harness>-execute-detailed`
- `<harness>-task-contextualizer`
- `<harness>-skill-improvement-planner`
- `<harness>-skill-editor`
- `<harness>-advisor-board`
- `<harness>-phase-loop`
- `<harness>-run-train`

`advisor-panel` reflections count as `advisor-board`. The meta-skills close the self-improvement loop: this planner and the editor write reflections on their own runs, and those must be aggregated here or the meta-skills can never be improved by their own pipeline.

The quality filter collapses exact and near copies of the same recorded run, strips recognized closeout-ledger lines except from `What didn't`, strips boilerplate lines repeated within one repo, redacts credentials that it recognises by pattern (check the text for others before you quote it), JSON blobs and ledger detail (absolute paths under common roots, URLs, full 40-character SHAs and `repo#N` refs, but not relative paths, short SHAs or bare `#N` refs), drops `Improvements` items holding such a path, URL or ref while keeping generic sibling proposals and usable friction, drops structured reflections with neither friction nor a proposal, excludes reflections over 32 KiB, and keeps the newest three per harness skill, repo and branch. Recurring actionable text from distinct runs is retained. The manifest records every exclusion and every repo-specific or boilerplate drop, but not each stripped ledger line.

If `--target <skill>` is set, limit aggregation to that skill and write a copy of `manifest.json` beside it (for example `manifest-<skill>.json`) whose `reflections_consumed` keeps only the paths of `reflections` entries with that `bare_skill` (`plan-phase`, not `<harness>-plan-phase`). Use the copy as the plan's `corpus_manifest` and copy its `reflections_consumed` into the frontmatter; the original would archive every other ready skill's reflections unread.

### Step 2 — Read the parse

Each bundle entry carries its manifest id (`R0001`), skill and timestamp, a `Source` line with opaque repo, branch and run tokens, a `Skills read this run` line when the reflection recorded one, and the sections `What worked`, `What didn't` (also headed `What did not`), and `Improvements to SKILL.md`. Entries without those headings are tagged `unstructured`. `What didn't` is the primary friction evidence; a recommendation may rest on it alone.

### Step 3 — Gate on minimum

- Admitted reflections = 0 → print "No reflections to aggregate: none written, all archived, or all filtered (see manifest exclusions)." Exit 0.
- Skills whose bare name (`plan-phase`, not `<harness>-plan-phase`) is absent from manifest `inventory.ready_skills` → skip; note in the plan summary.

### Step 4 — Aggregate via frontier-tier Agent

Use the frontier model, `CLAUDE_HEAVY_MODEL` in `phase_loop_runtime.capability_registry` (the `heavy` tier). If the Agent tool's `model` field accepts only family aliases (`opus`, `sonnet`, `haiku`, `fable`), pass the alias of that model's family. Spawn one Agent:

```
Agent(
  subagent_type: "general-purpose",
  model: "<frontier-model-id>",
  name: "skill-improvement-aggregator",
  prompt: <contents of assets/aggregator_prompt.md>
        + "\n\n" + <contents of <dir>/rule_enforcement.md>
        + "\n\n" + <contents of <dir>/bundle.md>
)
```

When the bundle exceeds one context, spawn one aggregator per skill section, then one cross-cutting pass over their outputs. Every aggregator gets `rule_enforcement.md`.

The aggregator prompt (in `assets/aggregator_prompt.md`) instructs the Agent to:

- Identify recurring themes (≥ `--min-reflections` distinct reflections per skill, or ≥ 2 across skills for cross-cutting).
- Separate high-confidence actionable from speculative one-offs.
- Flag contradictions.
- Propose concrete SKILL.md edits in directive-only style.
- Enforce repo-agnostic output — reject or rewrite any recommendation that names a specific project, codebase, domain, or filename.
- Apply the eight admission gates (durability, specificity, convergence, skill-was-used, existing-skill-first, already-covered, decision-changing, structural-mechanism), checking the last against the registry, and list rejected themes with their gate.
- Give every recommendation its ladder level; levels 1 to 3 and repeats on an `enforced` or `unenforced/gap` registry row become mechanism candidates, not prose.
- Cite supporting manifest ids per theme.

### Step 5 — Write the plan file

Resolve the next plan path:

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=<harness>) && [ -n "$SKILL_ROOT" ] || exit 1
PLAN_PATH=$(PLAN_ROOT="$SKILL_ROOT/<harness>-skill-improvement-planner/plans" python3 - <<'PYPLAN'
import os
from datetime import datetime, timezone
from pathlib import Path
root = Path(os.environ["PLAN_ROOT"])
root.mkdir(parents=True, exist_ok=True)
versions = [int(p.name.split("-", 2)[1][1:]) for p in root.glob("plan-v[0-9]*-*.md") if p.name.split("-", 2)[1][1:].isdigit()]
print(root / f"plan-v{max(versions, default=0) + 1}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.md")
PYPLAN
)
```

Write the plan using the template in `## Plan file format` below. Copy the manifest's `reflections_consumed` into the frontmatter and record `corpus_manifest:` — this is how the downstream <harness>-skill-editor knows what to archive.

### Step 6 — Close-out (standard artifact-producing pattern)

The default plan is operational state under the installed skill root, outside this checkout. Compare starting and ending `git status`; preserve unrelated dirty files. If `--output` targets the repo, classify that artifact explicitly rather than assuming `plans/` is ignored.

Write both bodies yourself in this session, from the templates below. Do not launch an agent for close-out.

1. Use the active runner's `RUN_ID`, or allocate one unique ID for this manual run. Write the two bodies as `reflection.md` and `handoff.md` in a new private directory (`BODY_DIR`) from `mktemp -d`, outside the repo.
2. Run the helper, substituting literal values when shell variables do not carry over between commands. It resolves the paths, stamps the handoff frontmatter, checks the inputs (the artifact may live outside the repo) and writes the run's reflection, its handoff and `latest.md`:

   ```bash
   phase-loop skill-closeout "--harness=<harness>" --skill "<harness>-skill-improvement-planner" --repo . \
     --run-id "$RUN_ID" --artifact "$PLAN_PATH" \
     --reflection-body "$BODY_DIR/reflection.md" --handoff-body "$BODY_DIR/handoff.md"
   ```

3. Act on the exit code:
   - `0`: report the paths it printed, then delete the private directory.
   - `2`: it refused and wrote nothing. Fix the input it names and rerun. If you cannot, report the refusal and stop. A runtime without this command also exits `2`; only the check in the fallback below tells them apart.
   - `1`: the write failed and was rolled back. Report it; retry only after the cause is fixed.

   Never write these files by hand after a refusal or a failure.

Reflection body, repo-agnostic. Do NOT reference this project or the specific reflections aggregated this run:

```markdown
# <harness>-skill-improvement-planner reflection — <ISO>

## Run context
- Skill: <harness>-skill-improvement-planner
- Timestamp: <ISO>
- Skills read this run: <comma-separated skills whose SKILL.md was actually opened this run, or none>

## What worked
- <bullet about the SKILL's instructions>

## What didn't
- <friction the SKILL's instructions caused or failed to prevent>

## Improvements to SKILL.md
- <specific, actionable change, or "None.">
```

Handoff body, repo-specific. The helper adds the frontmatter above it (`from: <harness>-skill-improvement-planner`, `timestamp`, `artifact` and the repo, branch and run fields):

```markdown
# Handoff for <harness>-skill-editor

## Summary
<1–2 sentences: plan path, how many reflections aggregated,
 how many recommendations produced>

## Key decisions made this run
- <what themes were promoted vs deferred>

## Open items for <harness>-skill-editor
- <read the plan at <path>; apply recommendations in order;
   archive consumed reflections per the plan's directive>

## Files to watch for <harness>-skill-editor
- <target SKILL.md files named in the plan>
```

Use the fallback only when the runtime predates the helper: `phase-loop skill-closeout --help` fails while `phase-loop skill-paths handoff-root --repo .` succeeds. If both fail, restore the runtime and stop.

Resolve `REPO_HASH` and `BRANCH_SLUG` from `phase_loop_runtime.discovery.repo_identity(repo_root)` (`repo_hash` and `branch_slug`); `repo_identity` does not generate run IDs.

```bash
SKILL_ROOT=$(phase-loop skill-paths bundle-root --harness=<harness>) && [ -n "$SKILL_ROOT" ] || exit 1
HANDOFF_ROOT=$(phase-loop skill-paths handoff-root --repo .) && [ -n "$HANDOFF_ROOT" ] || exit 1
: "${REPO_HASH:?set REPO_HASH}" "${BRANCH_SLUG:?set BRANCH_SLUG}" "${RUN_ID:?set RUN_ID}"
REFLECTION_PATH="$SKILL_ROOT/<harness>-skill-improvement-planner/reflections/$REPO_HASH/$BRANCH_SLUG/$RUN_ID.md"
RUN_HANDOFF="$HANDOFF_ROOT/<harness>-skill-improvement-planner/$RUN_ID.md"
REPO_LOCAL_HANDOFF="$HANDOFF_ROOT/<harness>-skill-improvement-planner/latest.md"
```

Keep the helper's contract:

- Check that the artifact exists.
- Require a full `RUN_ID` match of `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. Reject `latest` and `archive` in any case.
- Use only the paths above. Stop for an existing run file, a non-file latest pointer, a non-directory parent or any symlink below the bundle or repo root, including the target itself.
- Start the handoff with its frontmatter at the first byte: `from`, `timestamp`, `repo` (the `REPO_HASH`), `repo_root`, `branch`, `branch_slug`, `commit`, `run_id` and `artifact`; then the body. Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`.
- Stage all three files privately next to their targets, using identical handoff bytes for the run and `latest.md`. Reserve both run names exclusively (`O_CREAT | O_EXCL`, mode 0600). Use `os.replace` to publish each staged run file, then atomically replace `latest.md` last.
- On failure keep the previous `latest.md`, remove only this attempt's temporary files, reserved or published run files and newly created empty directories, and report any cleanup failure. If these guarantees are unavailable, stop before writing.

Exit message to user:

> Plan written to `<PLAN_PATH>`.
> Reflection saved to `<REFLECTION_PATH>`.
> Handoff written to `<REPO_LOCAL_HANDOFF>`.
>
> Recommended next step: run `/clear`, then invoke `/<harness>-skill-editor <PLAN_PATH>`. The editor will apply the recommendations and archive the reflections this plan consumed. If `/<harness>-skill-editor` isn't installed yet, the plan is still readable and actionable by hand.

## Plan file format

```markdown
---
from: <harness>-skill-improvement-planner
timestamp: <ISO>
min_reflections: <N>
corpus_manifest: /absolute/path/to/manifest.json
reflections_consumed:
  - /absolute/path/to/reflection1.md
  - /absolute/path/to/reflection2.md
  - …
---

# Skill improvement plan — <ISO>

## Summary
<1–2 paragraphs: reflections read, skills covered, headline themes, contradictions surfaced.>

## Recommendations by skill

### <skill-name>
- **Change**: <specific SKILL.md edit, directive-only imperative form>
  - **Rationale**: <recurring theme this addresses>
  - **Ladder level**: 4 (prose) — <why no check at level 3 can enforce this>
  - **Target**: `skills-src/claude/<harness>-<skill>/SKILL.md`
  - **Supporting reflections**: R0012, R0040, R0101
- …

(Repeat per skill. If a skill had no actionable themes, write: "No recurring themes above the `--min-reflections` threshold.")

## Cross-cutting recommendations

<Use the recommendation fields above, including ladder level, for every cross-cutting theme.>
## Mechanism candidates

<For each: ladder level and why the level above fails, proposed mechanism, registry row and tracking issue if matched, and supporting reflections. Route to a filed issue, not a SKILL.md edit.>

## Rejected themes

<For each: theme, rejecting gate and supporting reflections.>

## Speculative / low-confidence notes
<below-threshold (rule 1), `convergence`-deferred, or `existing-skill-first`-deferred feedback worth recording but not acting on yet, each citing its supporting reflection manifest ids>

## Contradictions surfaced
<reflections that disagreed; surface for user judgment>

## Archival directive for <harness>-skill-editor

After applying the recommendations above, from the agent-harness checkout root, run `PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.reflection_corpus archive --manifest <corpus_manifest>`, adding `--exclude <path>` for each reflection that supports a failed recommendation or whose only themes in this plan were deferred to `## Speculative / low-confidence notes` (by rule 1, `convergence`, or `existing-skill-first`). It moves each remaining file listed under `reflections_consumed` to `<reflections-dir>/<repo_hash>/<branch_slug>/archive/<original-filename>` (reflections in the older flat layouts go under `<reflections-dir>/archive/`). This prevents re-aggregating the same feedback next cycle while leaving failed and solely deferred reflections in place so the next planning pass can reconsider them.
```

## Archive convention

New convention introduced by this skill (the downstream editor performs the move):

- Path: `$(phase-loop skill-paths bundle-root --harness=<harness>)/<skill>/reflections/<repo_hash>/<branch_slug>/archive/<original-filename>`
- Directory created lazily on first archive.
- The collector excludes `archive/` when scanning.
- Reflections live only in installed runtime roots, never in `skills-src/`.
- Reinstalling the skills (an applied `phase-loop install`, or `install-agent-harness.sh`) keeps each skill's `reflections/` and `plans/`, and copies a skill whose other files were edited to `<skill root>-backup/` before replacing it.

## Best practices followed

- Directive-only: imperative form, no narratives, no stats.
- Progressive disclosure: the long aggregator prompt lives in `assets/aggregator_prompt.md`, not inline.
- Close-out pattern matches the pipeline skills so this skill's own corpus feeds future self-improvement passes.
- Repo-agnostic enforcement is load-bearing — aggregated reflections drive changes to SKILL.md files that ship to every repo, so any repo-specific leakage would propagate.

## Reference files

- `assets/aggregator_prompt.md` — the full prompt given to the aggregation Agent.


Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

## Closeout

Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.
