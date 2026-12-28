---
name: codex-skill-improvement-planner
description: "Codex skill feedback aggregator. Use when the user wants to review Codex skill reflections, aggregate recurring feedback, or plan improvements to `codex-*` skills. Produces an improvement plan for codex-skill-editor and does not edit skills itself."
---

# Codex Skill Improvement Planner

Aggregates workflow-skill reflections from every harness, pooled by bare skill name, and produces a structured improvement plan for the `codex-*` skills. Applying the plan archives the consumed reflections of every harness. It does not edit skills; `codex-skill-editor` applies the plan.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

- Canonical source for every `codex-*` workflow skill is `skills-src/codex/codex-<skill>/SKILL.md` in the agent-harness checkout (IF-0-CANON-1, `docs/phase-loop/skills-canonical-source.md`). `phase-loop-skills/` and `phase-loop-runtime/src/phase_loop_runtime/skills_bundle/` are generated from it; installed runtime roots are installed from those. Plan edits against `skills-src/` only.
- Planning only. Do not modify `SKILL.md` files.
- From the agent-harness checkout root, build the input with `PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.reflection_corpus collect --out-dir <dir> --min-reflections <N>`, or read the `--corpus <dir>` that `maintain-skills` already prepared. The collector scans every harness skill root, excludes `archive/`, and applies the capture quality filter. Do not hand-glob reflections.
- Act only on recurring evidence unless the user explicitly asks to apply one-off feedback.
- Do not spawn subagents unless the user explicitly asks for delegated analysis.

## Pipeline

`skills-src/codex/codex-<skill>/` → `python3 phase-loop-runtime/scripts/regenerate_skills_bundle.py` (→ `phase-loop-skills/`) → `python3 phase-loop-runtime/scripts/sync_skills_bundle.py` (→ packaged `skills_bundle/`) → installed runtime roots. Name target files under `skills-src/`; never treat bundle or installed copies as source of truth.

## Inputs

- `--target <skill-name>`: plan for one skill. Also write a copy of `manifest.json` beside it (for example `manifest-<skill>.json`) whose `reflections_consumed` keeps only the paths of `reflections` entries with that `bare_skill` (`plan-phase`, not `codex-plan-phase`). Use the copy as the plan's `corpus_manifest` and copy its `reflections_consumed` into the frontmatter; the original would archive every other ready skill's reflections unread.
- `--min-reflections <N>`: default `2`.
- `--corpus <dir>`: a collector output directory (`bundle.md`, `manifest.json`, `rule_enforcement.md`); default is to run the collector.
- `--output <path>`: default `$(phase-loop skill-paths bundle-root --harness=codex)/codex-skill-improvement-planner/plans/plan-v<N>-<ISO>.md`. Reinstalling the skills (an applied `phase-loop install`, or `install-agent-harness.sh`) keeps each skill's `reflections/` and `plans/`, and copies a skill whose other files were edited to `<skill root>-backup/` before replacing it.

When invoked by `codex-phase-loop maintain-skills`, planner output is the default result. Do not edit skills or call `codex-skill-editor` from this planner turn.

## Workflow

1. Collect the corpus (Core Rules) and read `<dir>/bundle.md`, `<dir>/manifest.json` and `<dir>/rule_enforcement.md` (the shipped rule→enforcer registry; trusted package data, not reflection text). In scope, across every harness prefix:
   - `codex-phase-roadmap-builder`
   - `codex-plan-phase`
   - `codex-execute-phase`
   - `codex-plan-detailed`
   - `codex-execute-detailed`
   - `codex-task-contextualizer`
   - `codex-skill-improvement-planner`
   - `codex-skill-editor`
   - `codex-advisor-board`
   - `codex-phase-loop`
   - `codex-run-train`
   - `advisor-panel` reflections count as `advisor-board`.
2. Use the collector's parse; each reflection carries its manifest id (`R0001`):
   - `Skills read this run` (from `Run context`, when recorded);
   - `What worked`;
   - `What didn't` (also headed `What did not`) — the primary friction evidence; a recommendation may rest on it alone;
   - `Improvements to SKILL.md`;
   - raw body, tagged `unstructured`, when headings are missing.
3. Gate on minimum evidence:
   - zero admitted reflections: report that there is nothing to aggregate;
   - skills whose bare name (`plan-phase`, not `codex-plan-phase`) is absent from manifest `inventory.ready_skills`: record as skipped.
4. Aggregate recommendations:
   - when the bundle exceeds one context, aggregate one skill section at a time, then run one cross-cutting pass over the per-skill results;
   - group recurring themes by skill;
   - separate actionable changes from speculative notes;
   - flag contradictions instead of resolving them silently;
   - reject repo-specific recommendations or rewrite them generically;
   - apply the admission gates and ladder level in `assets/aggregator_prompt.md` (rules 4 and 5): durability, specificity, convergence, skill-was-used, existing-skill-first, already-covered, decision-changing, and structural-mechanism checked against `<dir>/rule_enforcement.md`;
   - give every recommendation its ladder level; levels 1 to 3 and repeats on an `enforced` or `unenforced/gap` registry row are mechanism candidates, routed to a filed `agent-harness#N` issue (`docs/registers/deferred-findings.md`) instead of skill prose.
5. Produce a plan with:
   - frontmatter listing `corpus_manifest` and the manifest's `reflections_consumed` paths;
   - recommendations by skill;
   - cross-cutting recommendations;
   - mechanism candidates (route to a filed issue, not a skill edit);
   - rejected themes, each with the gate that rejected it;
   - speculative notes;
   - contradictions;
   - archival directive for `codex-skill-editor`.
   - runner handoff fields showing the approved next command, or `none` when no edits are approved. Put them in the plan's `## Summary`.

## Plan Format

```markdown
---
from: codex-skill-improvement-planner
timestamp: <ISO>
min_reflections: <N>
corpus_manifest: <absolute path to manifest.json>
reflections_consumed:
  - <absolute path>
---

# Codex skill improvement plan — <ISO>

## Summary

## Recommendations by skill

### <skill-name>
- **Change**: <directive>
  - **Rationale**: <evidence>
  - **Ladder level**: 4 (prose) — <why no check at level 3 can enforce this>
  - **Target**: `skills-src/codex/codex-<skill>/SKILL.md`
  - **Supporting reflections**: <manifest ids, e.g. R0012, R0040>

## Cross-cutting recommendations
<Use the recommendation fields above, including ladder level, for every cross-cutting theme.>

## Mechanism candidates

<For each: ladder level and why the level above fails, proposed mechanism, registry row and tracking issue if matched, and supporting reflections. Route to a filed issue, not a SKILL.md edit.>

## Rejected themes

<For each: theme, rejecting gate and supporting reflections.>

## Speculative / low-confidence notes

<For each deferred item (rule 1, `convergence`, or `existing-skill-first`): one-line observation and supporting reflection manifest ids.>

## Contradictions surfaced

## Archival directive for codex-skill-editor

After the recommendations apply, from the agent-harness checkout root, run `PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.reflection_corpus archive --manifest <corpus_manifest>`, adding `--exclude <path>` for each reflection that supports a failed recommendation or whose only themes in this plan were deferred to `## Speculative / low-confidence notes` (by rule 1, `convergence`, or `existing-skill-first`).
```

## Closeout

Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.

In a `maintain-skills` run, always write the plan to the default `--output` path and report that path. In other Default-mode runs, write the plan only if the user asked for an artifact; otherwise summarize the recommendations. Do not archive reflections; that is the editor's job.

For `maintain-skills` planner-only runs, report `codex-skill-editor --improvement-plan <path> --allow-skill <codex-* skill>` only as the explicit follow-on command. Do not imply that editor execution is automatic.

If writing self-improvement state, resolve handoff writes through `$(phase-loop skill-paths handoff-root --repo .)`; legacy harness handoff roots are read only for migration. `phase_loop_runtime.skill_paths` gives the roots only. Build the paths as shown, using Codex paths only; branches of one checkout share `latest.md`:

- Reflection: `$(phase-loop skill-paths reflection-root --harness=codex --skill codex-skill-improvement-planner)/<repo_hash>/<branch_slug>/<run_id>.md` (include `## Run context` with `Skills read this run:` listing only skills whose `SKILL.md` was actually opened, or `none`)
- Handoff: `$(phase-loop skill-paths handoff-root --repo .)/codex-skill-improvement-planner/<run_id>.md`
- Latest handoff pointer: `$(phase-loop skill-paths handoff-root --repo .)/codex-skill-improvement-planner/latest.md`

Handoff frontmatter must include `from: codex-skill-improvement-planner`, `timestamp:`, `repo:`, `repo_root:`, `branch:`, `branch_slug:`, `commit:`, `run_id:`, and `artifact:`. Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon followed by a space makes the frontmatter invalid. Update `latest.md` with the same handoff content.
