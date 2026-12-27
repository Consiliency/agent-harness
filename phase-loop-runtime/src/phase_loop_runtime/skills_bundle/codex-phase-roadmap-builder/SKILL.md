---
name: codex-phase-roadmap-builder
description: "Harness-optimized roadmap planner. Use when the user wants to turn a conversation, architecture discussion, or markdown spec into a multi-phase roadmap for later Harness planning and execution. Creates or extends versioned phase roadmap specs in execution mode, but in Plan Mode returns a proposed plan only. Do not use for single bounded changes; use <harness>-plan-detailed instead."
---

# Harness Phase Roadmap Builder

Builds a multi-phase roadmap that downstream `<harness>-plan-phase` can turn into implementation lanes. This is the Harness port of the Claude-oriented roadmap builder; do not edit or depend on the original skill at runtime.

`phase-loop-runtime/protocol/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`) is the canonical shared contract for roadmap
closeout `automation:` metadata, including `next_skill`, `next_command`, and
`verification_status`.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

- Preserve Plan Mode boundaries. In Plan Mode, inspect files and produce a `<proposed_plan>` roadmap only; do not create or edit repo-tracked files.
- In Default mode, write the roadmap artifact only after enough context is available.
- During planning-only roadmap creation, do not execute test suites, builds, formatters, generators, or migrations. Capture end-to-end verification commands in the roadmap without running them.
- Use local truth first: read named specs, `AGENTS.md`, and repo docs the user explicitly points at. Do not invent phases from vague context.
- Use PMCP for external capability research when current docs or third-party tooling facts affect the roadmap. Prefer `gateway_catalog_search`, then `gateway_describe`, then `gateway_invoke`; use Context7 for library/product docs. Use Bright Data only if PMCP exposes it in the current environment.
- Before asking the user for credentials, account setup, infrastructure state, admin action, or another access blocker, inspect repo-local docs/config and safe read-only or metadata-only state from available CLIs: `op`, `gh`, `vercel`/`npx vercel`, `supabase`/`npx supabase`, `gcloud`, `wrangler`, `cloudflared`, and `gam`. Never record secret values.
- Use `request_user_input` only when available; in Default mode ask one concise plain-text question only if a missing decision would make the roadmap wrong.
- Prefer fewer serial phases and more parallel work inside each phase. A phase boundary exists only when a contract must freeze before downstream work starts.
- Keep release preparation and release dispatch in separate phases when a workflow needs both. The prepare phase owns version, changelog, release-doc, workflow-input, and evidence edits; the dispatch phase owns clean-tree preflight and external release triggering, and downstream plans should mark it with `phase_loop_mutation: release_dispatch`.
- Do not spawn subagents unless the user explicitly asks for agents, subagents, delegation, or parallel agent work.

## Inputs

- Optional spec path: markdown file to fold into the roadmap.
- Optional output path: default is `selected_roadmap` in `specs/roadmap-status.json` if that file exists; otherwise the highest existing `specs/phase-plans-v<N>.md`, or `v1` if none exists. A new initiative uses the next unused version.
- Append mode: if the output roadmap exists, add phases without rewriting prior phases unless the user explicitly requests a replacement.
- Multi-roadmap disambiguation: when several `specs/phase-plans-v*.md` exist, use the default above but confirm the intended target before writing. Each roadmap file is its own alias namespace — create mode starts a fresh namespace for a new version, and append mode must reuse the existing file's aliases without renumbering or colliding with them. Never fold a new initiative into an unrelated newer roadmap just because it is the latest version; a new initiative is a new roadmap (create mode), not an append.

## Workflow

1. Resolve repo root with `git rev-parse --show-toplevel`, then inspect:
   - the named spec, if any;
   - `AGENTS.md` and `CLAUDE.md`, if present;
   - existing `specs/phase-plans-v*.md`;
   - markdown files the user named.
2. Choose create or append mode:
   - Create mode writes a full roadmap.
   - Append mode reads existing aliases, phase numbers, dependencies, and interface gates, then appends only new phases.
3. Write top-level context:
   - `Context`
   - `First Working Outcome`: the outcome line, the observation proving it, the carrying `EC-<ALIAS>-<N>`, and what deliberately remains rough in the first slice. For security, performance or technical-debt work, name that property as the outcome.
   - `Architecture North Star` when structural
   - `Assumptions`
   - `Non-Goals`
   - `Cross-Cutting Principles`
4. Decompose into phases:
   - serial phases only at interface-freeze boundaries;
   - sibling phases for independent subtrees;
   - at least two likely lanes per implementation phase unless it is a preamble or interface-only phase;
   - explicit `Depends on` and `Produces` entries.
5. Add:
   - `Top Interface-Freeze Gates`;
   - `Phase Dependency DAG`;
   - `Execution Notes` that name which phases can be planned or executed concurrently;
   - end-to-end `Verification` commands.
6. Validate mechanically, then by eye:
   - run `phase-loop validate-roadmap <output-path>` (or, without the CLI, `python3 -m phase_loop_runtime.roadmap_lint <output-path>`, which skips the `specs/roadmap-status.json` check) — always available wherever the phase-loop runtime is installed; it mechanically checks stable headings, unique aliases, acyclic DAG, IF-gate reconciliation, and the lane-count hint. Fix every reported issue, then confirm by eye:
   - stable headings are present;
   - implementation units use `## Phases` and `### Phase N — <Name> (<ALIAS>)` consistently;
   - implementation-unit headings and suggested next commands do not use `Step`, `Slice`, `Stage`, `Phase Flow`, or other non-phase synonyms unless the user explicitly requested a different taxonomy;
   - aliases are unique;
   - dependency graph is acyclic;
   - every produced gate has a producing phase;
   - append mode did not silently rewrite old phases.

## Validator Format Contract

`phase-loop validate-roadmap` (the `phase_loop_runtime.roadmap_lint` module) parses by regex on stable headings, not a full Markdown parser, so these formatting rules are load-bearing — a violation drops the phase, mis-parses a field, or trips a structural check rather than warning politely:

- Phase heading shape is `### Phase N — <Name> (<ALIAS>)`. The alias must match `[A-Za-z0-9]+` — letters and digits only, no spaces, hyphens, underscores, or punctuation — and nothing may follow the closing `)` on that line. Trailing decoration after `(ALIAS)` makes the heading malformed. Use UPPERCASE aliases (`SKILLREF`, `P2A`), the convention every roadmap follows. Start with a letter and use at least two characters. The validator accepts a lowercase or digit-first alias (`auth`, `6A`), but the runner skips that phase, and a `Depends on` reference to it, or to a one-letter alias, is usually dropped without an error, which turns the dependent phase into a root.
- A malformed heading cascades — fix the heading first. A heading that fails the phase regex is not parsed as a phase at all, so its fields, alias, `Depends on`, and produced gates disappear and downstream checks (unknown-alias, IF-gate reconciliation, DAG acyclicity) light up with secondary errors. When a heading error appears, correct it and re-run before chasing the rest.
- Each `**Field**` label sits on its own line, with the field body on the following lines. `**Objective** text on the same line` is not recognized and reads as a missing field. `Depends on` and `Produces` are worse: the value is ignored without a missing-field error, so the phase becomes a root or publishes no gate.
- Lists are bulleted: `Key files` uses `- ` bullets and `Exit criteria` uses `- [ ]` / `- [x]` checkboxes. Prose in place of bullets reads as empty.
- Each exit-criterion leads with a stable goal ID `EC-<ALIAS>-<N>` (alias = the phase alias): `- [ ] EC-<ALIAS>-1 — <assertion>`. A downstream plan REFERENCES the ID instead of restating (and drifting from) the goal. Rules: **all-or-none per phase** (every criterion carries an ID or none do — a mixed phase is a `phase-loop validate-roadmap` (H) error); **unique + alias-scoped**; **gaps allowed — never reuse or renumber** a deleted ID (a plan references it by ID). Runtime `goal-coverage` checks each ID is referenced by ≥1 plan acceptance item.
- Every implementation phase declares a lane hint in `Scope notes` (or a `**Lanes**` block): a literal such as `decompose into N lanes`, `Single lane` (with justification), or partition words (`disjoint`, `owns`, `partition`, `lane A`/`lane B`), unless the phase is marked preamble/interface-only.
- Required top-level headings, unique aliases, non-decreasing phase numbers, every `IF-0-<ALIAS>-<n>` gate in `Top Interface-Freeze Gates` listed in its phase's `Produces` (the reverse is not checked, so confirm it by eye), `(none)` roots, and an acyclic DAG are enforced too. Run the validator and fix every reported issue before hand review.

## Artifact Contract

Use this shape so `<harness>-plan-phase` can parse it:

```markdown
# Phase roadmap v<N>

## Context

## First Working Outcome

<Outcome line; observation proving it; carrying EC-<ALIAS>-<N>; what deliberately remains rough in the first slice. For security, performance or technical-debt work, name that property as the outcome.>

## Architecture North Star

## Assumptions

## Non-Goals

## Cross-Cutting Principles

## Top Interface-Freeze Gates
- IF-0-<ALIAS>-<N> — <frozen contract>

## Phases

### Phase N — <Name> (<ALIAS>)
**Objective**

**Exit criteria**
- [ ] EC-<ALIAS>-1 — <testable criterion>

**Scope notes**

**Non-goals**

**Key files**

**Depends on**
- (none)

**Produces**
- IF-0-<ALIAS>-<N> — <contract>

**Spec closeout policy**
- schema: `spec_delta_closeout.v1`
- decision: `<literal>`
- target surfaces: `<repo-relative paths or globs>`
- evidence paths: `<repo-relative metadata-only artifacts>`
- redaction posture: `metadata_only`

## Phase Dependency DAG

## Execution Notes

## Verification
```



## Spec Delta Policy

Every roadmap phase must declare its expected `spec_delta_closeout.v1` policy. Add a phase-local `**Spec closeout policy**` block that names `schema: spec_delta_closeout.v1`, the expected decision (`no_spec_delta`, `roadmap_amendment`, `canonical_spec_update`, `governed_pipeline_refresh`, `mirror_cutover_required`, `dotfiles_skill_source_update`, or `human_source_judgment_required`), target surfaces, evidence paths, `redaction_posture: metadata_only`, and any non-human `blocker_class=contract_bug` routing for missing or malformed evidence. Use `no_spec_delta` for phases that do not change reusable specs, `dotfiles_skill_source_update` for dotfiles-owned skill/source updates, and downstream routing decisions such as `governed_pipeline_refresh` or `mirror_cutover_required` only as metadata-only deferrals, not as write authorization.

## Verification Contract

Roadmap phases must set the expectation that downstream plans include machine-checkable verification commands and an effective `automation.suite_command`. If a phase depends on operational evidence that cannot be machine-checked directly, name the operational evidence artifact and the runner-stamped amendment mechanism that records it. proxy evidence requires a roadmap amendment before any downstream plan treats it as a gate verdict.

## Optional external planning review (`--review-external`)

When requested, follow [the external-review procedure](assets/external-review.md).
Stage this skill's `assets/review_prompt.md` verbatim as `## Panel charter` in a
single bundle alongside the roadmap or plan, then run:

```bash
phase-loop advisor-board "$REVIEW_BUNDLE" --advisory --json > "${ARTIFACT_PATH}_reviews.md"
```

This is non-gating pre-implementation advice. Do not combine it with
`--landing-tier` or use it to satisfy the separate gating plan-landing review.

## Closeout

In Default mode, write the roadmap with `apply_patch`, then run `git status --short -- <artifact>`. If the user explicitly forbade staging, stage nothing and leave `specs/roadmap-status.json` unchanged: an entry for an untracked roadmap makes the runner refuse every roadmap in the repo. Otherwise, if the roadmap is untracked or modified, stage it:

- **The repo has no `specs/roadmap-status.json`:** run `git add <artifact>`, and also stage the `_reviews.md` sibling if one was produced.
- **The repo has `specs/roadmap-status.json`:** never stage the `_reviews.md` sibling, because once tracked it counts as an unlisted roadmap and the runner refuses every roadmap. Leave it in place and report its path. If the roadmap is already listed there, or is not a `specs/phase-plans-*.md` file, run `git add <artifact>`. A new `specs/phase-plans-*.md` file also needs an entry there and a matching lifecycle banner on line 3 (line 1 is the H1, line 2 is blank):
  1. Before you edit `specs/roadmap-status.json`, or the old roadmap if you replace the active one, run `git status --short` on it. If it already has uncommitted changes, ask the user first, because staging the file includes them. If they decline, change neither file, leave the new roadmap unstaged and report that.
  2. Register the new roadmap as `advisory` with the banner `> # ADVISORY — not runner-selected (YYYY-MM-DD)` unless the user wants it to replace the active roadmap; the runner never selects or dispatches an advisory roadmap. To replace the active one, use status `active` and the banner `> **Status (YYYY-MM-DD): ACTIVE — created this date, nothing executed yet.**`, update `selected_roadmap`, and change the old roadmap's entry and banner too, for example to `superseded` with ``> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v<N>.md` (YYYY-MM-DD)``: exactly one entry may be `active`.
  3. Stage the roadmap and every file you changed for it with one `git add`. If the roadmap is staged without its entry, or listed without being staged, the runner refuses every roadmap in the repo, including the active one.
  4. Rerun `phase-loop validate-roadmap <artifact>`.

Rerun `git status --short -- <artifact>` and report `Artifact state: staged|tracked|modified|unstaged|untracked|blocked`. Do not commit unless the user asked for a commit.

Before final response and handoff, choose the next phase to plan from the roadmap DAG. If at least one phase is ready, report `Next phase: <alias> - <phase name>` and `Next command: <harness>-plan-phase <artifact> <alias>`. If no phase should be planned next, report `Next phase: none - <reason>` and `Next command: none - <reason>`.

Add a machine-readable automation handoff that agrees with the human-readable next step fields. Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.

Before final response, write a reflection for every non-trivial run. Write it to `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-phase-roadmap-builder)/<repo_hash>/<branch_slug>/<run_id>.md`. The reflection must include `## Run context` with skill name, ISO timestamp, repo, branch, commit, artifact path if any, and `Skills read this run:` (only skills whose `SKILL.md` was actually opened, not ones merely mentioned), followed by `## What worked`, `## What didn't`, and `## Improvements to SKILL.md`. skip only when no artifact was produced AND no decision was made AND the run was pure inspection.

If no phase should be planned next, set `next_skill: none`, `next_command: none`, `next_model_hint: none`, and keep `automation.status=complete` when the roadmap is complete or `automation.status=blocked` when progress needs a human decision. Blocked access or decision cases must use the frozen blocker taxonomy from `phase_loop_runtime.models.BLOCKER_CLASSES`, include redacted `access_attempts` when relevant, and set `required_human_inputs` to non-secret requested inputs only.

Manual TUI runs remain valid without the outer phase loop. When `.phase-loop/` exists, treat it as the authoritative runner state; legacy `.codex/phase-loop/` files are compatibility artifacts only and must not block or supersede canonical `.phase-loop/` state. When canonical `.phase-loop/state.json` or `tui-handoff.md` lags behind the newer `.phase-loop/events.jsonl` plus live git topology, reconcile current phase state from the ledger and `git status --short`/HEAD and cite that reconciliation; stale handoff text is not blocking. Only append a legacy `manual` source event to `.codex/phase-loop/events.jsonl` for standalone manual compatibility when no canonical `.phase-loop/` runtime exists, using the same `automation.status`, `next_skill`, `next_command`, `next_model_hint`, `next_effort_hint`, `human_required`, `blocker_class`, `blocker_summary`, `required_human_inputs`, `verification_status`, `artifact`, and `artifact_state` values.

Resolve closeout writes through `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) as the primary source — `phase-loop skill-paths handoff-root --repo .` for the handoff root and `phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-phase-roadmap-builder` for reflection roots; if `phase-loop` is unavailable, restore the pinned runtime before writing state. Legacy harness handoff roots are read only for migration. Follow `phase_loop_runtime.models` and `phase_loop_runtime.skill_paths` and use Harness paths only:

- Reflection: `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-phase-roadmap-builder)/<repo_hash>/<branch_slug>/<run_id>.md`
- Handoff: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-phase-roadmap-builder/<run_id>.md`
- Latest handoff pointer: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-phase-roadmap-builder/latest.md`

Handoff frontmatter must include `from: <harness>-phase-roadmap-builder`, `timestamp:`, `repo:`, `repo_root:`, `branch:`, `branch_slug:`, `commit:`, `run_id:`, `artifact:`, `artifact_state:`, `next_skill:`, `next_command:`, and `next_phase:`. Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon makes the frontmatter invalid. Update `latest.md` with the same handoff content.

If roadmap creation is blocked by credentials, account setup, infrastructure state, admin action, or other access prerequisites, write a handoff with `human_required=true` and redacted `access_attempts` entries before asking the user to act. Each `access_attempts` entry must include `source`, `probe`, `result`, `details`, and `timestamp`, and `details` may report only metadata such as command availability, account or project identity, vault/item/field names, environment variable names, presence, and validation status.

## GOVLEAN Policy

- **Content & Behavior Falsifiers**: Runtime evidence primitives evaluate content and behavior bound properties; never commit topology or future-history pins to plan specifications.
- **External-Only Pins**: Pinned inputs are restricted strictly to declared external inputs in a dedicated section.
- **Plan Budget**: The execution plan document has a word budget that scales with lane count: 2000 words plus 500 per lane by default, configurable per repo or per phase in `.phase-loop-planning.toml` (keys: `docs/phase-loop/plan-budget.md`). `validate_plan_doc.py` check (S) warns above it. Frozen artifacts the plan references (contracts, schemas, freeze-gate payloads) have no cap: move long detail there and point at it rather than inlining it.
- **Review Policy**: Ratified review requires cross-vendor ablation evidence for all Sol-authored plans.
- **Proof-Cost Findings**: Flag proof-cost findings when evaluation is constrained to a single node over roughly five minutes or when a test run is unable to report multiple failures.
