---
name: codex-skill-editor
description: "Harness skill editor. Use when the user wants to apply an improvement plan produced by <harness>-skill-improvement-planner to Harness skill files. Edits only targeted `<harness>-*` skills by default, archives consumed reflections after successful edits, and uses apply_patch for manual changes."
---

# Harness Skill Editor

Applies a structured improvement plan to Harness skill files. It is deliberately narrower than arbitrary skill editing: it consumes plans from `<harness>-skill-improvement-planner` and updates the named target skills.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

- Canonical source for every `<harness>-*` workflow skill is `skills-src/codex/<harness>-<skill>/SKILL.md` in the agent-harness checkout (IF-0-CANON-1, `docs/phase-loop/skills-canonical-source.md`). Edit only there; `phase-loop-skills/` and the packaged `skills_bundle/` are generated, and a hand edit to them fails the parity gate.
- After edits, run `python3 phase-loop-runtime/scripts/regenerate_skills_bundle.py` then `python3 phase-loop-runtime/scripts/sync_skills_bundle.py`; one source edit fans out to every generated copy.
- Read the improvement plan and target `SKILL.md` before editing.
- Use `apply_patch` for manual edits.
- Edit only skills named by the plan.
- Default target set is `<harness>-*` skills. Do not edit the original Claude-oriented skills unless the plan explicitly names them and the user confirms that scope.
- Preserve skill frontmatter validity.
- Do not push or commit unless the user explicitly requests it.
- Archive consumed reflections only after all recommendations citing them succeeded.

## Pipeline

`skills-src/codex/<harness>-<skill>/` → `regenerate_skills_bundle.py` (→ `phase-loop-skills/`) → `sync_skills_bundle.py` (→ packaged `skills_bundle/`) → installed runtime roots. Edit only the first tier during this skill-editor workflow.

## Inputs

- Plan path: explicit path, or latest `$(phase-loop skill-paths bundle-root --harness=<harness>)/<harness>-skill-improvement-planner/plans/plan-v*.md` (the highest number after `v`, compared as a number: `v10` is later than `v9`).
- `--improvement-plan <path>`: explicit approved planner artifact from `maintain-skills`.
- `--allow-skill <<harness>-* skill>`: repeatable target allowlist. Required when the editor is launched by `<harness>-phase-loop maintain-skills`.
- `--dry-run`: parse and report intended edits without changing files.

If no plan path is explicit, first check the current repo and branch handoff from `<harness>-skill-improvement-planner` using the repo/branch/run-isolated layout from `phase_loop_runtime.skill_paths`: read the repo-local handoff resolver target `$(phase-loop skill-paths handoff-root --repo .)/<harness>-skill-improvement-planner/latest.md`, validate `from`, `repo`, `repo_root`, `branch`, `branch_slug`, `commit`, and `artifact`, then use the artifact only if it exists under the current repo root or under `$(phase-loop skill-paths bundle-root --harness=<harness>)/<harness>-skill-improvement-planner/plans/`, where the planner writes by default. Ignore missing or mismatched handoffs unless the user explicitly asks to reuse cross-branch state.

## Workflow

1. Resolve and read the plan.
2. Parse:
   - `corpus_manifest` and `reflections_consumed`;
   - recommendations by skill;
   - cross-cutting recommendations;
   - contradictions.
3. If contradictions exist, stop and ask the user how to resolve them unless the plan already contains a resolution.
4. Validate target skills:
   - source path `skills-src/codex/<harness>-<skill>/SKILL.md` under the agent-harness checkout must exist; when it does not, mark the recommendation failed (never edit an installed or generated copy instead);
   - when an allowlist is present, every edited skill must be on that allowlist and must start with `<harness>-`.
5. For `--dry-run`, report the target files and recommendation summaries, then stop.
6. Apply recommendations:
   - give each one an ID in plan order (`REC-001`, `REC-002`, …; per-skill first, then cross-cutting) and report outcomes by ID, or keep the IDs an `unresolved-*.md` plan already carries;
   - group changes per target skill to avoid conflicting edits, in this one session;
   - do not decide what the plan left open: when a change contradicts an existing instruction without acknowledging it, or could be applied in ways that mean different things, leave it out and mark it unresolved (see `## Unresolved Edits`);
   - count a cross-cutting recommendation as applied only when every target has it; otherwise mark it failed and report the targets;
   - a change that begins `tune description: <skill>` replaces only the frontmatter `description:` value with the text it gives; leave the body untouched and mark it failed when no replacement text is given;
   - keep `SKILL.md` concise;
   - move lengthy examples into `references/`;
7. Validate:
   - YAML frontmatter parses;
   - `name` matches the skill directory intent;
   - `description` clearly states trigger scope and non-scope;
   - referenced files exist;
   - `phase-loop-runtime/tests/test_skills_canon_parity.py` and `test_skills_bundle_drift.py` pass after regeneration.
   - after any corrective edit, regenerate and rerun both tests; if either still fails at the end, archive no reflection that supports a recommendation applied this run.
8. Archive reflections:
   - from the agent-harness checkout root, run `PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.reflection_corpus archive --manifest <corpus_manifest>`, adding `--exclude <path>` for every consumed reflection supporting a failed recommendation or whose only themes in the plan were deferred to `## Speculative / low-confidence notes` (whether by rule 1, `convergence`, or `existing-skill-first`); the plan cites manifest ids (`R0012`), so look up each id's `path` in the manifest's `reflections` list; `archive` also keeps any consumed `duplicate_of` copies of an excluded reflection in place and moves each remaining consumed file to `archive/` under the same repo and branch subtree;
   - an unresolved recommendation counts as failed here; also pass `--exclude` for every path in the plan's `preserve_reflections:`, when it has one;
   - if `archive` refuses, it has moved nothing: drop any `--exclude` for a path the manifest did not consume (that reflection already stays in place), fix any other cause it names, and rerun;
   - the manifest decides what is consumed: the admitted reflections of ready skills, reflections excluded with no friction and no proposal (`no_friction_or_proposal`), and duplicates (`duplicate_of`) whose kept twin is also consumed;
   - repo-specific proposal lines are dropped without discarding generic sibling proposals or usable friction; all other reflections stay in place, including capped or oversized ones and those of skills still below the threshold, so their friction can count in a later pass. Reinstalling the skills (an applied `phase-loop install`, or `install-agent-harness.sh`) keeps each skill's `reflections/` and `plans/`, and copies a skill whose other files were edited to `<skill root>-backup/` before replacing it.
   - a reflection with only a rejected repo-specific (`improvements_repo_specific`) or ledger-only (`improvements_ledger_only`) proposal stays in place; it is not consumed as empty.

## Unresolved Edits

`maintain-skills --apply-skill-edits` runs this skill on the implementer model at medium effort, because the approved plan already made the decisions. Hand what it could not settle to the frontier profile without replaying what succeeded:

1. Write `unresolved-<plan-file-stem>.md` in `$(phase-loop skill-paths bundle-root --harness=<harness>)/<harness>-skill-improvement-planner/plans/`. That name keeps it out of the default `plan-v*.md` lookup. Never overwrite an existing file; add a numeric suffix.
2. Copy only the unresolved recommendations, with their IDs, text, targets and supporting reflections, plus why each is unresolved. For a cross-cutting one, name only the targets that still need it.
3. Keep the source plan's `from`, `corpus_manifest` and `reflections_consumed`, set a new `timestamp`, and list under `preserve_reflections:` every reflection with an independent reason to stay, even if an unresolved recommendation also cites it. Keep prior exclusions, failed edits, failed gates and solely deferred feedback. Omit only paths excluded solely because of the unresolved items being retried.
4. Report the exact follow-up command. Do not run it yourself:

   ```bash
   phase-loop maintain-skills --apply-skill-edits --improvement-plan <unresolved-plan> \
     --allow-skill <<harness>-skill> --model-profile skill-maintenance
   ```

The frontier run may settle how to apply an edit. It may not make a policy choice. When an item needs one, ask the user, and record the answer in the unresolved plan before anyone runs the command. If the frontier run also leaves an item unresolved, mark it failed and stop; do not write another unresolved plan.

## Failure Policy

- Malformed plan: stop and report exact parse failure.
- Missing or empty `--allow-skill` from a `maintain-skills` editor prompt: refuse edits.
- Non-`<harness>-*` allowlist target from a `maintain-skills` editor prompt: refuse edits.
- Missing target skill: mark that recommendation failed; continue only if other independent targets remain.
- Patch conflict: re-read the file, adjust once, then report if still blocked.
- Validation failure: fix if local to the edit; otherwise roll forward with a clear report and do not archive affected reflections.

## Closeout

Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.

Report:

- applied recommendations;
- skipped or failed recommendations;
- files changed;
- reflections archived;
- validation commands run.

When launched from `<harness>-phase-loop maintain-skills`, do not edit Claude, OpenCode, Gemini, Antigravity, PI, or any non-`<harness>-*` skill even if the improvement plan mentions one. Archive consumed reflections only after editor validation succeeds.

If writing self-improvement state, resolve handoff writes through `$(phase-loop skill-paths handoff-root --repo .)`; legacy harness handoff roots are read only for migration. Follow the repo/branch/run-isolated layout from `phase_loop_runtime.skill_paths` and use Harness paths only:

- Reflection: `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-skill-editor)/<repo_hash>/<branch_slug>/<run_id>.md` (include `## Run context` with `Skills read this run:` listing only skills whose `SKILL.md` was actually opened, or `none`)
- Handoff: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-skill-editor/<run_id>.md`
- Latest handoff pointer: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-skill-editor/latest.md`

Handoff frontmatter must include `from: <harness>-skill-editor`, `timestamp:`, `repo:`, `repo_root:`, `branch:`, `branch_slug:`, `commit:`, `run_id:`, and `artifact:`. Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon followed by a space makes the frontmatter invalid. Update `latest.md` with the same handoff content.
