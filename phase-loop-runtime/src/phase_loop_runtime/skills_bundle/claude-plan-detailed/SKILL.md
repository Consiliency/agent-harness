---
name: claude-plan-detailed
description: "Claude Code detailed planner for one bounded change. Researches the repo, writes an immediately implementable plan, documents verification, and records a handoff."
---

# <harness>-plan-detailed

## Runtime State

For reflections, handoffs, and latest handoff pointers, follow `phase_loop_runtime.skill_paths` and `phase-loop skill-closeout` (Step 8).

Standalone planner for one bounded change. Not part of the `<harness>-phase-roadmap-builder` → `<harness>-plan-phase` → `<harness>-execute-phase` loop. Used **by exception, outside the pipeline**, when a change is single-concern and the pipeline's roadmap/phase/lane overhead costs more than the change deserves.

## When to use

- The change is bounded — a bug fix, a small feature, a targeted refactor with obvious blast radius.
- One agent (or one developer) will carry the work end-to-end.
- Producing a full phase roadmap would be disproportionate.

## When NOT to use

- Work spans multiple concerns that would benefit from parallel execution → use `/<harness>-phase-roadmap-builder` (for the roadmap) then `/<harness>-plan-phase` (per phase).
- Pure research / "how does X work" → use `Agent(subagent_type: "Explore")` directly.
- Task is trivial and one-step ("rename this variable") → just do it; a plan doc is noise.

## Inputs

| Arg | Required | Meaning |
|---|---|---|
| `<task>` | no | Free-form task description. Falls back to prior conversation context if omitted. |
| `--output <path>` | no | Override the generated plan path. It must be inside the repository. Default: `.consiliency/plans/detailed-<slug>-<YYYYMMDD-HHMM>.md` (dir auto-created). |
| `--review-external` | no | Run the advisory planning review after writing the plan, with the skill rubric as bundle charter. Requires the selected subscription CLIs and broker prerequisites. |

## Deferred tool preloading

```
ToolSearch(query: "select:AskUserQuestion,ExitPlanMode")
```

## Workflow

### Step 1 — Extract the task + gather implicit context

Task source, in order: invocation args → preceding conversation → `AskUserQuestion` if still unclear. A thin plan is worse than one more question.

Implicit context:

```bash
git status --porcelain 2>/dev/null | head -20
git log --oneline -5 2>/dev/null
git rev-parse --show-toplevel 2>/dev/null || pwd
```

Also read `CLAUDE.md` / `AGENTS.md` at repo root if present.

Keep the full starting `git status --short --untracked-files=all` output in the run notes. Before closeout, compare it to the ending status; any pre-existing untracked file must be called out in the handoff as "not an artifact of this plan — do not commit as part of implementation."

### Step 2 — Parallel reconnaissance via Explore teammates

**Scope reconnaissance by what you can NAME, not by how much you already know.**

- **You can name the file and the symbol you need** → read it directly. Briefing a
  teammate costs more than the read, and this is not a violation of the orchestrator
  posture below.
- **The search space is open** — you know the area but not the files, or you need to
  surface what you do not yet know to look for → spawn Explore teammates.

These are not alternatives. A run that holds most of its context but is missing two
exact names should do BOTH: read the two, and send a teammate over the surrounding
area. Partial context is the common case, and the two failure modes are asymmetric —
an unnecessary read costs seconds, while a survey never run costs the findings you
had no reason to request.

**Do NOT judge a teammate by whether you beat it to an answer.** A direct read
resolves questions you already knew to ask; a survey returns the ones you did not.
If a teammate reports after you have finished, read its findings anyway and amend —
late corrections to a written plan are cheap, and a plan that shipped with a missing
file is not.

Still skip reconnaissance entirely when the caller supplied the file map or the
change is genuinely one file you have already read.

Launch up to 3 `Agent(subagent_type: "Explore")` calls in a single message (1–2 is usual for single-concern work). Each Agent call MUST set `name:` for `SendMessage` addressability.

Teammate-naming template: `explore-<area>` (e.g., `explore-auth`, `explore-schema`).

Apply the `/<harness>-task-contextualizer` checklist to every brief. Each must include:

- The task statement verbatim.
- 1–2 sentences of architecture context: how the relevant module fits the larger system.
- Specific file paths to start from, when known; otherwise a glob to search.
- A scoped question: "Map existing code in `<paths>`. Surface: (a) utilities/patterns to reuse, (b) types/schemas/contracts that constrain the design, (c) places that must change, (d) hidden coupling."
- A length cap: "Report in under 400 words."
- Expected output format.

Block until all return. Findings populate the plan's `## Research summary` section.

### Step 3 — Architect the plan

Synthesize into a concrete change list. Follow these rules rigorously — they're the core of what this skill exists to enforce.

**Research first.** Never propose a change without having located, in this research pass or prior context, the file and pattern it relates to.

**Explicit change enumeration.** Every change names: file path, entity (class/method/function/table/column/config/migration), action (add/modify/delete), reason (one clause).

**Modification over creation.** Prefer editing existing code. Only create new files/functions when separation of concerns demands it or the change has no existing home.

**Scope discipline.** No features beyond what was requested. No refactors of surrounding code unless broken or directly blocking. No speculative error handling, type annotations, or comments on unchanged code.

The plan leaves no decision open that changes what the user gets. Details found during implementation are recorded as bounded deviations.

**Bounded-plan threshold.** If the plan would touch more than ~8 source files or require more than ~3 conceptually distinct changes, recommend splitting it into multiple bounded plans instead of producing one oversized detailed plan.

**line-number-fabrication guard.** do not fabricate line numbers. Cite `module.py:NNN` only when that exact line was read in this session or captured in the Explore transcript; otherwise hedge the citation with "around line NNN" or tell the implementer to search for the relevant symbol.

**Frozen vocabulary / protocol rule.** If the plan touches a file with a frozen vocabulary or protocol contract, quote the relevant protocol line range in the plan and explicitly confirm that no new vocabulary is introduced.

**Documentation impact enumerated inline.** Every cross-cutting doc (`README.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `AGENTS.md`, `CLAUDE.md`, `llm.txt`, `llms.txt`, `llms-full.txt`, `services.json`, `openapi.*`, `ARCHITECTURE.md`, `DESIGN.md`, `docs/**`, `rfcs/**`, `adrs/**`) that needs updating gets a bullet with file + entity + action + reason like any other change. If none applies, state `Documentation impact: none — internal refactor, no doc footprint.` Force a conscious decision every run.

**Dependencies & order.** Identify which changes must happen first. Name blocking external dependencies (migrations that must run before a column is read, type definitions others consume, etc.).

**Verification.** Concrete shell/test commands (`pnpm test path/to/foo`, `cargo check`, `psql -c '…'`, `curl …`), behaviors to observe, edge cases to check. No "manually verify that it works" items.

**Acceptance criteria.** 2–5 `- [ ]` items. Testable assertions, not prose. "Users can log in" fails. "`POST /api/auth` returns 200 with a valid session cookie for a registered user" passes. If this bounded change implements a roadmap phase's `EC-<ALIAS>-<N>` goal, reference that ID instead of restating it (`- [ ] EC-<ALIAS>-<N> — proven by \`<command>\``) — the roadmap goal is the single source of truth; a standalone change with no roadmap goal uses plain testable assertions.

### Step 4 — Write the plan doc

Derive `<slug>` from the task (kebab-case, 3–5 words: `add-refresh-token-endpoint`, `fix-stale-cache-eviction`). Default path: `.consiliency/plans/detailed-<slug>-<YYYYMMDD-HHMM>.md` (create the `.consiliency/plans/` dir if missing). Override via `--output`.

If Plan Mode is active, also write to the plan-mode scratch file (path in the plan-mode system reminder — do not guess). Outside Plan Mode there is no such reminder; skip this.

Use the template in `## Plan document template` below verbatim.

Plan Mode is not required. The artifact and handoff are the deliverables either way — Step 6 handles the two paths (Plan-Mode approval vs. planning-artifact-only / continue-to-implementation).

### Step 5 — External CLI review (only if `--review-external`)

When requested, follow [the external-review procedure](assets/external-review.md).
Stage this skill's `assets/review_prompt.md` verbatim as `## Panel charter` in a
single bundle alongside the roadmap or plan. Under Claude Code, follow that
procedure's emit → fill → invoke steps; otherwise run:

```bash
REVIEW_OUT="${ARTIFACT_PATH}_reviews-$(date -u +%Y%m%dT%H%M%SZ).json"
echo "$REVIEW_OUT"
(set -C; [ -z "$(git ls-files -- "$REVIEW_OUT" 2>/dev/null)" ] &&
  phase-loop advisor-board "$REVIEW_BUNDLE" --advisory --json > "$REVIEW_OUT")
```

Each review gets its own file. The command stops if that name is already on disk or in Git's index;
run it again for a new name. Use the printed path wherever these instructions name the
`_reviews-<time>.json` file.

This is non-gating pre-implementation advice. Do not combine it with
`--landing-tier` or use it to satisfy the separate gating plan-landing review.


### Step 6 — Resolve the approval path (Plan Mode is optional)

Two first-class paths; branch on whether a plan-mode system reminder is present:

- **Plan Mode active** (a plan-mode system reminder is present): call `ExitPlanMode`. The plan doc is the approval surface, and implementation waits for the operator's approval.
- **Plan Mode not active** (no plan-mode reminder): do **not** call `ExitPlanMode` and do **not** reference an "approval surface" — there is no approval gate to clear. The artifact and handoff are the deliverables. Then:
  - If the operator's request asked to **implement** (e.g. "plan and implement …", "…then build it"), continue into implementation after the Step 7/8 close-out.
  - Otherwise, stop after close-out and tell the user, in one line, that Plan Mode was not active and the output is a planning artifact only.

### Step 7 — Close-out: Commit artifact (clean-tree guarantee)

Run this close-out on **either** path — in Plan Mode after `ExitPlanMode` approval, outside Plan Mode after Step 6 without waiting on approval — before exiting or continuing to implementation:

```bash
# <plan-path> is the file written in Step 4: the .consiliency/plans/ default OR the --output override.
git add <plan-path>
# Plus the _reviews-<time>.json sibling if --review-external produced one.
git commit -m "chore(plan): detailed plan for <short task summary>"
```

`git status` must be clean. On dirty outside the skill's artifacts, surface via `AskUserQuestion` with `[commit as chore, stash, abort]`.

### Step 8 — Close-out: Reflection + Handoff

Write the plan first, then write the reflection and handoff serially. The handoff should reference the final plan path and may quote final decisions verbatim; do not parallelize handoff writing with the final plan-body write.

Write both bodies yourself in this session, then run `phase-loop skill-closeout`. Do not launch an agent for close-out.

- **Reflection**, repo-agnostic, with `## Run context`, `## What worked`, `## What didn't` and `## Improvements to SKILL.md`. `Skills read this run:` in the run context lists only skills whose `SKILL.md` was actually opened, or `none`. It must not reference this project or the specific plan produced.
- **Handoff**, repo-specific. The helper adds the frontmatter (`from: <harness>-plan-detailed`, `timestamp`, `artifact` and the repo, branch and run fields) and the consumer-validation preamble described under `## Consumer contract`.

The reflection goes under `phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-plan-detailed`, the handoff under `phase-loop skill-paths handoff-root --repo .` (both backed by `phase_loop_runtime.skill_paths`). Both templates, the command, its exit codes and the older-runtime fallback are in [references/closeout-reflection-handoff.md](references/closeout-reflection-handoff.md). A refusal is never a reason to write the files by hand.

Exit message to user:

> Plan written to `<plan-path>`.
> Reflection saved to `<REFLECTION_PATH>`.
> Handoff written to `<REPO_LOCAL_HANDOFF>`.

Then the recommended next step depends on the Step 6 path:

- **Fresh-implementer path** (Plan-Mode approval, or a planning-artifact-only run with no implement ask): recommend `> Recommended next step: run /clear to reset your context window, then implement the plan. The implementing agent should verify the handoff's from: field, timestamp (<7 days), and artifact: paths against the current repo before acting.`
- **Continue-to-implementation path** (Plan Mode not active and the operator asked to implement): do **not** recommend `/clear` — proceed into implementing the plan in this same session, using the just-written plan doc as the spec.

## Consumer contract

`<harness>-execute-detailed` is the paired executor; a fresh Claude Code session can invoke it after `/clear` (except on the continue-to-implementation path of Step 6, where Plan Mode was inactive and the operator asked to implement — then this same session implements the plan directly). The handoff is the only channel carrying pre-`/clear` context forward, so validation has to be self-serve. Every handoff this skill writes carries the consumer-validation preamble directly after its frontmatter (see [references/closeout-reflection-handoff.md](references/closeout-reflection-handoff.md)); a fresh implementer sees those instructions before the body and should apply them before acting on it:

1. **`from:` check** — must be `<harness>-plan-detailed`. A mismatch means the file belongs to a different skill and should not be consumed as a <harness>-plan-detailed handoff.
2. **Timestamp check** — must be within the last 7 days. Older handoffs are likely stale; the plan artifact may already be merged, abandoned, or superseded.
3. **`artifact:` containment check** — every path in `artifact:` and, when present, `additional_artifacts:` must resolve under the current `$(git rev-parse --show-toplevel)`. A path pointing elsewhere means the handoff was written against a different workspace (repo-key collision on a symlink-shared volume, manual file copy, or stale entry from a prior invocation in a renamed/moved repo).

On any failure, stop and surface to the user — do not silently proceed. The per-repo handoff path already filters out most cross-project bleed, but these checks catch the residual cases the path scheme can't.

## Plan document template

Emit this structure verbatim.

```markdown
# Detailed plan: <one-line task summary>

## Task
**Outcome served:** <outcome line, or "standalone: what the user can do after">

<task statement — from args or conversation synthesis>

## Research summary
<2–5 sentences synthesized from Explore teammates. Cite the files,
utilities, and patterns worth reusing.>

## Changes

### `<file-path>` (<create|modify|delete>)
- `<entity>` — <add|modify|delete> — <reason>
- `<entity>` — <add|modify|delete> — <reason>

### `<file-path>` (<create|modify|delete>)
…

## Documentation impact
- `<doc-path>` — <add|modify> — <reason>
- …

(If no docs need changes: `None — internal refactor, no doc footprint.`)

## Dependencies & order
<Which changes must happen first. Name blocking relationships.>

## Verification
<Concrete shell/test commands, behaviors, edge cases. Runnable.>

## Acceptance criteria
- [ ] <testable assertion>
- [ ] <testable assertion>
```

## Teamwork posture

- **Main thread = orchestrator.** Brief Explore teammates, synthesize, write the plan, commit. Delegate BREADTH — open-ended search across an area you cannot enumerate. Reading a file you can name by path and symbol is NOT a Step 2 violation; see Step 2 for the naming test.
- **Parallel-by-default.** Step 2 launches all Explore teammates in a single message.
- **Name every teammate.** Set `name:` on every `Agent` call.

## Model & effort tiering

**Reasoning effort is the usual cost dial** (ladder, cheapest first: `minimal` <
`low` < `medium` < `high` < `xhigh` < `max`). Size it to *this* change: a
mechanical edit, config bump, or docs-only change is usually `low`/`minimal`;
reserve `high`+ for subtle logic, concurrency, or security-sensitive code. An
optional `## Execution Policy` line, e.g. `- execute: effort=low,
reason=mechanical change`, is only advice to whoever starts the implementer: the
runtime applies that section from roadmaps and phase plans, not detailed plans.

## Reference files

- `assets/review_prompt.md` — used by `--review-external` as the charter for the optional advisory planning review.


Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.


## Verification Contract

Detailed plans must contain machine-checkable verification commands. The runner executes only phase plans; those also need an effective `automation.suite_command` in their own or the roadmap's YAML frontmatter. If an acceptance item depends on operational evidence that cannot be machine-checked directly, the plan must name the operational evidence artifact and the runner-stamped amendment mechanism that records it. proxy evidence requires a roadmap or plan amendment before downstream execution relies on it.

## Closeout

Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.

### Manifest write

After the plan artifact path and repo-local handoff path are known, best-effort append a `type=detailed` entry to `plans/manifest.json` through `phase_loop_runtime.plan_manifest.append_entry`. `append_entry(repo, entry)` takes a typed `phase_loop_runtime.plan_manifest.DotfilesPlanEntry` constructed with keyword fields (`slug`, `file`, `type`, `status`, `created_at`, `updated_at`, `owner_skill`, …), NOT a plain dict — passing a dict fails. Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for any reflection or handoff paths needed by the metadata. The manifest entry must record `status=committed`, `slug`, `file`, `created_at`, `updated_at`, `owner_skill=<harness>-plan-detailed`, `task_summary`, `acceptance_criteria_count`, and the handoff path metadata (`handoff_ref`). Include a committed lifecycle event with `by=<harness>-plan-detailed` when the helper contract requires lifecycle provenance.

Use a slug that no other row has, such as `<slug>-<YYYYMMDD-HHMM>`; `append_entry` replaces a row with the same `slug`.

Manifest write failures are non-fatal during the dual-mode window: emit a ledger warning, add the failure to the mandatory reflection, and preserve the existing closeout, handoff, and final response behavior.

Before final response, write a reflection for every non-trivial run. `phase-loop skill-closeout` (Step 8) saves it to `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-plan-detailed)/<repo_hash>/<branch_slug>/<run_id>.md`. The reflection must include `## Run context` with skill name, ISO timestamp, repo, branch, commit, artifact path if any, and `Skills read this run:` (only skills whose `SKILL.md` was actually opened, not ones merely mentioned), followed by `## What worked`, `## What didn't`, and `## Improvements to SKILL.md`. skip only when no artifact was produced AND no decision was made AND the run was pure inspection.
