---
name: claude-phase-roadmap-builder
description: "Claude Code roadmap planner. Produces or extends a multi-phase roadmap spec that <harness>-plan-phase can ingest, with phase dependencies and interface-freeze gates."
---

# <harness>-phase-roadmap-builder

## Runtime State

For reflections, handoffs, and latest handoff pointers, follow `phase_loop_runtime.skill_paths` for the roots and `phase_loop_runtime.skill_closeout` for the file layout. This repo/branch/run-isolated contract supersedes any older flat closeout examples retained for historical context in this skill.

`phase-loop-runtime/protocol/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`) is the canonical shared contract for
`automation:`, `next_skill`, `next_command`, `verification_status`, and
downstream roadmap-amendment semantics. Harness-specific closeout text must
agree with that shared protocol.

When this skill runs through the phase-loop Harness adapter, the repo-owned
injected plugin bundle is authoritative. That bundle carries the full Harness
workflow pack (`<harness>-phase-roadmap-builder`, `<harness>-plan-phase`,
`<harness>-execute-phase`, and `<harness>-phase-loop`) even if installed bridge
skills under `$(phase-loop skill-paths bundle-root --harness=<harness>)/` are missing or drifted.

Produces the `specs/phase-plans-v<N>.md` roadmap that `/<harness>-plan-phase` consumes. Digests the prior conversation and any markdown files the user points at, then writes a phased roadmap whose structure maximizes parallel execution. Creates a new roadmap if none exists; appends phases (never edits existing phases) if one does.

## When to use

- User wants to formalize a conversation's plan into a phased roadmap.
- User points at a markdown spec and asks to "phase it."
- User wants to add phases to an existing `specs/phase-plans-v*.md`.
- User wants the output to be ingestible by `/<harness>-plan-phase`.

## When NOT to use

- Single-phase or single-concern change → use `/<harness>-plan-detailed`.
- Lane-level planning for one phase → the user wants `/<harness>-plan-phase`, not this skill.
- Pure research / "how does X work" → use `Agent(subagent_type: "Explore")` directly.

## Inputs

| Arg | Required | Meaning |
|---|---|---|
| `<spec-path>` | no | Path to an input markdown spec to fold into the roadmap. Optional; conversation context is the primary source. |
| `--output <path>` | no | Override the default output path. Default: `specs/phase-plans-v<N>.md` at the repo root. |
| `--append` | no | Force append mode even if the resolved output path is new (rare). |
| `--review-external` | no | After writing the roadmap, run the advisory planning review with the skill rubric as bundle charter. Follow `<harness>-advisor-board` for subscription CLI prerequisites and native fills. Produces a `_reviews.md` sibling file. |

## Prerequisites

Helpers and entry points. Nothing is shipped under `$(phase-loop skill-paths helper-root --harness=<harness>)/`, so check that a helper exists and fall back inline when it does not:

- Use an existing repo-maintained docs catalog when present; otherwise inspect the relevant repo documentation. Do not create an empty catalog as a substitute for an inventory.
- `_shared/next_reflection_path.py` — legacy helper only; current closeout writes reflections to `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-phase-roadmap-builder)/<repo_hash>/<branch_slug>/<run_id>.md`.
- `phase-loop advisor-board` — the runtime entrypoint used with `--review-external`; no separate review helper is shipped.

## Mode detection

Resolve the output path in this order:
1. `--output` override.
2. For a new initiative when roadmaps already exist, the next unused version: `specs/phase-plans-v<highest+1>.md` (create mode).
3. `selected_roadmap` in `specs/roadmap-status.json` if that file exists; otherwise the highest version matching `specs/phase-plans-v*.md`.
4. If none found, default to `specs/phase-plans-v1.md` (create mode).

If the resolved path exists → **append mode**. Otherwise → **create mode**.

Multi-roadmap disambiguation: when several `specs/phase-plans-v*.md` exist, the default target is the one named in step 3 above, but confirm the intended file before writing. Each roadmap file is its own alias namespace — create mode starts a fresh namespace for a new version, and append mode must reuse the existing file's aliases without renumbering or colliding with them. Never fold a new initiative into an unrelated newer roadmap just because it is the latest version; a new initiative is a new roadmap (create mode), not an append.

## Deferred tool preloading

Load tools used later in a single query:

```
ToolSearch(query: "select:AskUserQuestion,ExitPlanMode")
```

## Workflow — create mode

### Step 0 — Read predecessor handoff (if present)

Read the repo-keyed `<harness>-execute-phase` handoff (`latest.md`, resolved via `phase-loop skill-paths handoff-root --repo .`, backed by `phase_loop_runtime.skill_paths`). If it exists, `Read` it in full and treat it as additional input to Step 1 — a prior `/<harness>-execute-phase` run may have left completed phases, decisions and gotchas. If its `from:` is not `<harness>-execute-phase`, its timestamp is older than 7 days, or none of its `artifact:` paths resolves under `$(git rev-parse --show-toplevel)`, ask via `AskUserQuestion` with `[use anyway, ignore, abort]`. If absent, proceed — this run is standalone. The path-resolution script is in [references/handoff-review-closeout.md](references/handoff-review-closeout.md).

### Step 1 — Gather inputs

Sources (permissive but bounded):

1. The current conversation's user turns, assistant plans, and any committed architectural decisions.
2. The spec path argument, if supplied — `Read` it in full.
3. `CLAUDE.md` and `AGENTS.md` at the repo root, if present.
4. Markdown files the user has explicitly named anywhere in the conversation.

Do not grep the repo for additional material. If context is insufficient, stop and ask the user via `AskUserQuestion` — a thin roadmap is worse than one more question.

### Step 1a — Inspect existing docs inventory

Use a repo-maintained docs catalog when present; otherwise inspect the named
repo documentation. The runtime does not ship `_shared/scaffold_docs_catalog.py`.
Do not manufacture an empty catalog and treat it as an authoritative inventory.
The downstream docs reducer owns exact disjoint paths and uses the repo's checks.

### Step 2 — Synthesize top-of-document sections

Fill these sections before touching phase decomposition:

- **Context** — one-page synthesis: the problem, current state, the thesis of the refactor/build.
- **Architecture North Star** — ASCII diagram of the target architecture if the work is structural. Omit if not load-bearing.
- **Assumptions (fail-loud if wrong)** — numbered list of preconditions; each is something that, if false, invalidates the plan.
- **Non-Goals** — explicit deferrals. Use to cut scope; silence here causes scope creep later.
- **Cross-Cutting Principles** — rules that apply across every phase (e.g., "single-writer-per-SQLite-file", "no mocks in integration tests").

### Step 3 — Decompose into phases (parallelization-maximizing)

Write `## First Working Outcome` after `## Context`: the outcome line, the observation proving it, the carrying `EC-<ALIAS>-<N>`, and what deliberately remains rough in the first slice. For security, performance or technical-debt work, name that property as the outcome.

Apply the heuristics in `references/parallelization-heuristics.md` in order:

1. **Phases are serial checkpoints; lanes within a phase are parallel.** Minimize total wall time by minimizing phase count and maximizing lanes per phase.
2. **A phase boundary exists only at a necessary interface freeze.** If two bodies of work share no freeze dependency and have disjoint files, they are sibling lanes inside one phase, not sequential phases.
3. **Prefer narrow, early freezes.** Each phase's `Produces:` lists the tightest contract that unblocks the next phase.
4. **Split fat phases into parallel sibling phases** when they contain independent subtrees (the `P6A || P6B` pattern).
5. **Every phase decomposes into ≥2 lanes** unless it is a preamble / interface-freeze-only phase (Phase 1 / P0 are the common exceptions). Single-lane phases are a code smell — merge or split.
6. **Each phase's `Scope notes` lists explicit parallelism hints**: suggested lane count, candidate disjoint-file partitions, and any single-writer files that would serialize lanes if ignored.
7. **Identify cross-phase parallelism.** Phases with no dependency path between them in the DAG can run concurrently. Call these out in the DAG.
8. **Day-1 intra-phase freeze publication.** When one lane's output shape can be published before its implementation lands, declare the shape as an intra-phase freeze so sibling lanes start against the contract rather than waiting.
9. **Soft upper bound on lanes per phase.** When a phase would contain more than 6–8 lanes AND the lanes partition into independent subtrees sharing no intra-phase freeze, split into sibling phases. When the lanes share intra-phase freezes, keep them in one phase regardless of count.

### Step 4 — Draft Top Interface-Freeze Gates

For each inter-phase freeze, write one `IF-0-<ALIAS>-<N>` entry naming the concrete symbol, schema, or endpoint being frozen. Narrow is better — a gate that names "a dataclass with fields `{a, b, c}`" lets downstream lanes start; "the data model" does not.

### Step 5 — Write each phase section

Use the skeleton from `references/roadmap-template.md`. Each phase MUST contain:

- `**Objective**` — one or two sentences.
- `**Exit criteria**` — checkbox list, each item testable and **led by a stable goal
  ID** `EC-<ALIAS>-<N>` (alias = this phase's alias): `- [ ] EC-<ALIAS>-1 — <assertion>`.
  Goal IDs are the single source of truth a downstream plan REFERENCES instead of
  restating (and drifting from) the goal. Rules: **all-or-none per phase** (every
  exit-criterion carries an ID, or none do — a mixed phase is a `phase-loop
  validate-roadmap` (H) error); **unique + alias-scoped**; **gaps allowed — never reuse
  or renumber** a deleted ID (a downstream plan references it by ID, so renumbering
  would silently re-bind it; the lint allows gaps precisely so a deletion never forces a
  renumber). Runtime `goal-coverage` then checks every ID is referenced by ≥1 plan
  acceptance item.
- `**Scope notes**` — lane decomposition hints, parallelism advice, edge cases.
- `**Non-goals**` — explicitly deferred.
- `**Key files**` — paths the phase touches.
- `**Depends on**` — upstream phase aliases, or `(none)` for roots. Root phases use the exact form `- (none)` with no trailing prose; put explanatory notes in `Scope notes`: every line under `Depends on` is scanned for aliases, so a word such as `API` is read as an unknown phase.
- `**Produces**` — `IF-0-<ALIAS>-<N>` entries for freezes this phase publishes.
- `**Spec closeout policy**` — see Spec Delta Policy below. The validator does not check for it.

Phase heading format: `### Phase N — <Name> (<ALIAS>)`. Alias is short, mnemonic, alphanumeric (`P1`, `P2A`, `P2B`, `P3`, …). It becomes the filename token, unchanged, in `phase-plan-v<N>-<ALIAS>.md`.

Runner compatibility hard requirement: every `### Phase ...` heading MUST include `(<ALIAS>)`, even when `--output` writes an alternate path such as `planning/**/phase-roadmap.md` instead of `specs/phase-plans-v<N>.md`. Never write prose-only headings like `### Phase 1 — Foundation`; `phase-loop` and `<harness>-plan-phase` use the alias as the stable phase identifier.

Before writing the artifact, perform an explicit alias-assignment pass:

1. List every runnable phase heading you are about to emit.
2. Assign one unique uppercase alias per phase.
3. Rewrite each heading into the exact `### Phase N — <Name> (<ALIAS>)` form.
4. Ensure the `## Phase Dependency DAG`, `**Depends on**`, `**Produces**`, and `## Execution Notes` sections refer to phases by those aliases, not by prose names or workstream IDs.

Do not substitute `## Phase Decomposition`, `## Workstreams`, or prose "Done when" sections for the canonical `## Phases` structure. Narrative context may exist above the phase list, but runnable roadmap content must be under `## Phases` with aliased phase headings.

Keep release preparation and release dispatch in separate phases when a workflow needs both. The prepare phase owns version, changelog, release-doc, workflow-input and evidence edits. The dispatch phase owns the clean-tree check and the external release trigger; its plan is marked `phase_loop_mutation: release_dispatch`.

### Step 6 — Build Phase Dependency DAG

Render as ASCII. Show serial arrows (`P1 → P2A → P2B`) and parallel branches (`P6A  parallel after P1`). This is the source of truth for the wall-clock schedule.

### Step 7 — Write Execution Notes and Verification

- **Execution Notes**: how to invoke `/<harness>-plan-phase <output-path> <ALIAS>` for each phase, and `/<harness>-execute-phase <plan-doc-path>` once its plan exists. Call out which phases can be planned and executed concurrently.
- **Verification**: end-to-end shell commands that prove the whole roadmap delivered its goals. These are the integration tests the user will run after the last phase merges.

### Step 8 — Validate

The validator ships in the always-installed phase-loop runtime, so it does not
depend on the skill bundle's `scripts/` directory being present. Prefer the CLI:

```bash
phase-loop validate-roadmap <output-path>
# fallback if only the runtime is importable; skips the CLI's roadmap-status.json check:
python3 -m phase_loop_runtime.roadmap_lint <output-path>
```

Both wrap `phase_loop_runtime.roadmap_lint` (the single source of truth; the
bundle's `scripts/validate_roadmap.py` is a thin shim over it). Run against the
exact artifact path written by this invocation, including custom paths such as
`planning/**/phase-roadmap.md`; do not validate a default
`specs/phase-plans-v<N>.md` path unless that is the actual output. Fix every
reported error before handing off. The validator enforces: required headings,
phase-heading aliases, alias uniqueness, DAG acyclicity, IF-gate ID format,
Depends-on correctness, and a lane-count / partition hint per phase (with a
preamble/interface-only escape hatch) — a single justified `Single lane` phase
satisfies it; it is not a hard ≥2-lanes rule.

If neither the `phase-loop` console script nor the `phase_loop_runtime` package
is importable (an incomplete install), do not hand off a roadmap checked only by
eye: install the runtime from the public agent-harness
(`install-agent-harness.sh`, or `uv tool install
phase-loop-runtime`)
or report a blocker. The validator itself is always available once the runtime is
installed — there is no "validator script missing" blocker.

**Validator Format Contract** — the checks above are regex-based on stable headings, not a full Markdown parse, so the formatting rules are load-bearing: a violation drops the phase, mis-parses a field, or trips a structural check rather than warning politely. In short:

- The phase heading is exactly `### Phase N — <Name> (<ALIAS>)`, with an UPPERCASE `[A-Za-z0-9]+` alias and nothing after the `)`. Fix a malformed heading first: it cascades into secondary errors.
- Each `**Field**` label sits on its own line; `Key files` uses `- ` bullets and `Exit criteria` uses `- [ ]` checkboxes.
- Every implementation phase declares a lane hint unless it is preamble/interface-only.

The full contract, with the reasons, is in [references/validator-format-contract.md](references/validator-format-contract.md).

### Step 8.5 — External CLI review (only if `--review-external`)

When requested, follow [the external-review procedure](assets/external-review.md). Under Claude Code the single command below leaves the Harness seat unavailable; use that procedure's native-fill steps instead.
Stage this skill's `assets/review_prompt.md` verbatim as `## Panel charter` in a
single bundle alongside the roadmap or plan, then run:

```bash
phase-loop advisor-board "$REVIEW_BUNDLE" --advisory --json > "${ARTIFACT_PATH}_reviews.md"
```

This is non-gating pre-implementation advice. Do not combine it with
`--landing-tier` or use it to satisfy the separate gating plan-landing review.


### Step 9 — Write and exit

Outside plan mode, write the roadmap to the resolved output path before Step 8. In plan mode (a plan-mode system reminder is present), draft it in the plan-mode scratch file, run Step 8 on that file, then call `ExitPlanMode` — the roadmap is the approval surface. After approval, write it to the resolved output path and rerun Step 8. If you are NOT in plan mode (adapter/non-interactive or default invocation), do not call `ExitPlanMode`; the written roadmap file is itself the deliverable — present its path and a one-line summary instead. After approval (or after writing, when not in plan mode), the hand-off message is: "Run `/<harness>-plan-phase <output-path> <ALIAS>` for each phase. Phases with no dependency path between them in the DAG (e.g., `<list them>`) can be planned concurrently."

## Workflow — append mode

### Step A1 — Read existing roadmap

`Read` the existing `specs/phase-plans-v*.md`. Extract:

- The highest `### Phase N` number.
- The full existing alias set.
- The highest `IF-0-<ALIAS>-<N>` sequence number per phase.
- The existing Phase Dependency DAG edges.

### Step A2 — Identify new phases from context

Apply Step 1 above to gather new context. Then apply Step 3's heuristics to decide which new phases are needed. Do not modify existing phases — additions only. If the new context implies that an existing phase is wrong, stop and tell the user; do not silently edit.

### Step A3 — Assign numbers and aliases

- Phase numbers continue strictly increasing (highest existing + 1, +2, …).
- New aliases must not collide with existing ones. Extend the convention (`P8`, `P9`, or `P4B` if it branches from an existing `P4`).

### Step A4 — Wire Depends on

For each new phase, list every existing phase it depends on by alias. A new phase that depends on nothing existing is either a new root (rare — possible when introducing a parallel initiative) or misidentified.

### Step A5 — Splice into the document

Insert new phase sections under `## Phases`, after the last existing phase, before `## Execution Notes`. Update two other sections:

- `## Phase Dependency DAG` — add the new nodes and edges.
- `## Top Interface-Freeze Gates` — append any new `IF-0-<ALIAS>-<N>` entries.

Leave `## Context`, `## Architecture North Star`, `## Assumptions`, `## Non-Goals`, `## Cross-Cutting Principles`, `## Execution Notes`, and `## Verification` alone unless the new phases invalidate a stated assumption — in which case surface the conflict to the user and stop.

### Step A6 — Validate + exit

Same as Step 8, Step 8.5 (if `--review-external`), and Step 9. Validator must pass.

## Output contract

The output file must match `references/roadmap-template.md` structurally. `<harness>-plan-phase` parses stable headings (`## Context`, `### Phase N — <Name> (<ALIAS>)`, `**Objective**`, `**Exit criteria**`, etc.) by regex; non-standard formatting breaks downstream.

## Hand-off

After approval, invoke `/<harness>-plan-phase <output-path> <ALIAS>` per phase; without the path, that skill plans from the highest-numbered roadmap. Phases with no dependency path between them in the DAG can be planned and executed in parallel — note which ones in the hand-off message. The wall-clock critical path is the longest DAG path through the roadmap.

## Close-out — Stage artifact (preservation guarantee)

After `ExitPlanMode` is approved (or, when not in plan mode, after the roadmap file is written), before exiting:

1. Run `git status --short -- <output-path>`.
2. If the user explicitly forbade staging, stage nothing and leave `specs/roadmap-status.json` unchanged: an entry for an untracked roadmap makes the runner refuse every roadmap in the repo. Otherwise, if the roadmap is untracked or modified, stage it:

   - **The repo has no `specs/roadmap-status.json`:** run `git add <output-path>`, and also stage the `_reviews.md` sibling if one was produced.
   - **The repo has `specs/roadmap-status.json`:** never stage the `_reviews.md` sibling, because once tracked it counts as an unlisted roadmap and the runner refuses every roadmap. Leave it in place and report its path. If the roadmap is already listed there, or is not a `specs/phase-plans-*.md` file, run `git add <output-path>`. A new `specs/phase-plans-*.md` file also needs an entry there and a matching lifecycle banner on line 3 (line 1 is the H1, line 2 is blank):
     1. Before you edit `specs/roadmap-status.json`, or the old roadmap if you replace the active one, run `git status --short` on it. If it already has uncommitted changes, ask the user first, because staging the file includes them. If they decline, change neither file, leave the new roadmap unstaged and report that.
     2. Register the new roadmap as `advisory` with the banner `> # ADVISORY — not runner-selected (YYYY-MM-DD)` unless the user wants it to replace the active roadmap; the runner never selects or dispatches an advisory roadmap. To replace the active one, use status `active` and the banner `> **Status (YYYY-MM-DD): ACTIVE — created this date, nothing executed yet.**`, update `selected_roadmap`, and change the old roadmap's entry and banner too, for example to `superseded` with ``> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v<N>.md` (YYYY-MM-DD)``: exactly one entry may be `active`.
     3. Stage the roadmap and every file you changed for it with one `git add`. If the roadmap is staged without its entry, or listed without being staged, the runner refuses every roadmap in the repo, including the active one.
     4. Rerun `phase-loop validate-roadmap <output-path>`.
3. Rerun `git status --short -- <output-path>` and report `Artifact state: staged|tracked|modified|unstaged|untracked|blocked`.
4. Do not commit unless the user explicitly asked for a commit.

Before final response and handoff, choose the next phase to plan from the roadmap DAG. If at least one phase is ready, set `Next phase: <ALIAS> - <phase name>` and `Next command: /<harness>-plan-phase <output-path> <ALIAS>`. If no phase should be planned next, set `Next phase: none - <reason>` and `Next command: none - <reason>`.

## Close-out — Reflection + Handoff

Stage the roadmap/plan artifacts before writing either close-out file so the deliverable is preserved in the index unless the user explicitly forbade staging. Then write BOTH files directly via the Write tool (the primary path):

- FILE 1, a repo-agnostic reflection to `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-phase-roadmap-builder)/<repo_hash>/<branch_slug>/<run_id>.md`, with `## Run context`, `## What worked`, `## What didn't` and `## Improvements to SKILL.md`. Outside `## Run context`, it must not name this project, codebase, filenames or domain.
- FILE 2, the repo-specific handoff in the per-repo `latest.md` slot for this skill (`phase-loop skill-paths handoff-root --repo .`, backed by `phase_loop_runtime.skill_paths`). It opens with frontmatter that carries `from`, `timestamp`, the repo, branch, commit and run fields, `artifact`, `artifact_state`, `next_skill`, `next_command` and `next_phase`; the consumer-validation comment follows it.

Path resolution, both templates, the optional fresh-context close-out agent and the final message to the user are in [references/handoff-review-closeout.md](references/handoff-review-closeout.md).

## Reference files

- `references/roadmap-template.md` — exact structural skeleton to emit.
- `references/parallelization-heuristics.md` — extended rules for edge cases in phase/lane decomposition.
- `references/validator-format-contract.md` — the heading and field formatting rules the roadmap validator relies on.
- `references/handoff-review-closeout.md` — the predecessor-handoff script, the external review command and the close-out templates.


Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.



## Spec Delta Policy

Every roadmap phase must declare its expected `spec_delta_closeout.v1` policy. Add a phase-local `**Spec closeout policy**` block that names `schema: spec_delta_closeout.v1`, the expected decision (`no_spec_delta`, `roadmap_amendment`, `canonical_spec_update`, `governed_pipeline_refresh`, `mirror_cutover_required`, `dotfiles_skill_source_update`, or `human_source_judgment_required`), target surfaces, evidence paths, `redaction_posture: metadata_only`, and any non-human `blocker_class=contract_bug` routing for missing or malformed evidence. Use `no_spec_delta` for phases that do not change reusable specs, `dotfiles_skill_source_update` for dotfiles-owned skill/source updates, and downstream routing decisions such as `governed_pipeline_refresh` or `mirror_cutover_required` only as metadata-only deferrals, not as write authorization.

## Verification Contract

Roadmap phases must set the expectation that downstream plans include machine-checkable verification commands and an effective `automation.suite_command`. If a phase depends on operational evidence that cannot be machine-checked directly, name the operational evidence artifact and the runner-stamped amendment mechanism that records it. proxy evidence requires a roadmap amendment before any downstream plan treats it as a gate verdict.

## Closeout

Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.

Before final response, write a reflection for every non-trivial run. Write it to `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-phase-roadmap-builder)/<repo_hash>/<branch_slug>/<run_id>.md`. The reflection must include `## Run context` with skill name, ISO timestamp, repo, branch, commit, artifact path if any, and `Skills read this run:` (only skills whose `SKILL.md` was actually opened, not ones merely mentioned), followed by `## What worked`, `## What didn't`, and `## Improvements to SKILL.md`. skip only when no artifact was produced AND no decision was made AND the run was pure inspection.

## GOVLEAN Policy

- **Content & Behavior Falsifiers**: Runtime evidence primitives evaluate content and behavior bound properties; never commit topology or future-history pins to plan specifications.
- **External-Only Pins**: Pinned inputs are restricted strictly to declared external inputs in a dedicated section.
- **Plan Budget**: The execution plan document has a word budget that scales with lane count: 2000 words plus 500 per lane by default, configurable per repo or per phase in `.phase-loop-planning.toml` (keys: `docs/phase-loop/plan-budget.md`). `validate_plan_doc.py` check (S) warns above it. Frozen artifacts the plan references (contracts, schemas, freeze-gate payloads) have no cap: move long detail there and point at it rather than inlining it.
- **Review Policy**: Ratified review requires cross-vendor ablation evidence for all Sol-authored plans.
- **Proof-Cost Findings**: Flag proof-cost findings when evaluation is constrained to a single node over roughly five minutes or when a test run is unable to report multiple failures.
