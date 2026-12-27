---
name: gemini-execute-phase
description: "Harness-optimized executor for a `<harness>-plan-phase` lane plan. Use when the user wants Harness to implement a planned phase. Executes lanes with clean git preflight, owned-file boundaries, verification, and optional explicit worker-subagent fanout for disjoint lanes."
---

# Harness Execute Phase

Executes a phase plan produced by `<harness>-plan-phase`. The default executor is the main Harness thread; under the runner, verified disjoint lanes run concurrently by default. In a direct session, worker subagents are optional and only used when the user explicitly asks for subagents, delegation, or parallel execution.

Runner-managed Harness execute and repair launches default to Harness 4 Neon
(`gemini-4-neon` at high effort). Explicit model selections and
`PHASE_LOOP_GEMINI_MODEL` can override the default.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

- Read the full phase plan before editing.
- Preserve user work. Never revert changes you did not make.
- Use the active session's file-editing tool for manual edits.
- When implementation depends on current external documentation, use PMCP first. Context7 is the preferred path for library docs; Bright Data or other search/scrape tools may be used only when `gateway_catalog_search` shows they are available.
- Follow `phase-loop-runtime/protocol/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`) for shared closeout, manual event, installed-skill drift, and roadmap amendment behavior.
- In injected phase-loop repair launches, do not edit `.phase-loop/` or claim `manual_repair` ledger writes unless the launch explicitly permits and confirms them; emit one valid shared `automation:` closeout so the parent runner can reconcile state.
- Keep lane ownership boundaries. If implementation requires touching another lane's files, stop and revise the plan or ask the user.
- Treat ignored, private, raw-data, credential, and evidence-source files as read-protected unless the phase plan or source bundle explicitly allowlists the exact path or glob for read access. Do not infer permission from nearby owned output paths, old memory, or prior phases.
- Before final closeout, compare `git status --short` dirty paths against the active plan's owned files and control artifacts. If any generated path is unowned or derived from unauthorized raw/private inputs, stop with `dirty_worktree_conflict`. For IGNORED paths do not judge by hand: run the closeout audit as "Closeout" below describes, and follow its required action.
- Do not run destructive git commands such as `git reset --hard` or `git checkout -- <path>` unless the user explicitly requested that operation.
- Do not commit, push, or merge unless the user asked for those git actions. PR text follows [PR descriptions on the interactive path](#pr-descriptions-on-the-interactive-path).

## Runner-Owned Lane Work Units

Injected HARNESSLANE runs may include a `HarnessLaneAssignment` from
`phase-loop-runtime/protocol/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`). Treat that assignment as the work-unit
contract: execute only the selected `lane_id`, write only the listed
`owned_files`, treat `consumed_interfaces` as read-only, and emit one shared
`automation:` closeout for that work unit. Installed-skill drift is
warning-only when the repo-injected context is present.

The runner sets Harness thinking by adding the effort, at most `high`, to the
`agy` model ID (for example `gemini-4-neon-high`). `phase-loop-*` aliases are
not `agy` model IDs; do not select them. Review, reducer,
verify, and closeout prompts are distinct from implementation prompts. If the
selected policy is unsupported by the active harness, stop with a typed
non-human blocker instead of silently downgrading.

## Inputs

- Plan path: default latest `plans/phase-plan-*.md`.
- `--dry-run`: parse and print the lane schedule without editing.
- `--parallel`: accepted for compatibility; it has no effect (see Lane Concurrency).

Interactive only: before execution read [references/interactive-path.md](references/interactive-path.md) for handoff reuse (no explicit plan), first-commit drafts and per-push/PR publication-mode checks.

## Preflight

1. Resolve repo root and plan path.
2. Run `git status --short` and `git branch --show-current`.
3. Run `git status --short -- <plan_path>` and warn if the plan is untracked.
4. If the tree has unrelated dirty files, leave them alone and scope edits around them.
5. Parse:
   - interface gates;
   - lane DAG;
   - owned files;
   - any explicit read allowlists for ignored, private, raw-data, credential, or evidence-source paths;
   - task lists;
   - verification commands;
   - optional `Dispatch Hints` from the roadmap or plan using the frozen
     vocabulary from `phase-loop-runtime/protocol/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`).
6. Validate producer dependencies:
   - any lane that consumes another lane's findings, interfaces, or artifacts must list that producer lane in `Depends on`;
   - any lane that writes a synthesized artifact must be downstream of every producer lane it summarizes;
   - if dependencies are missing, stop and require a plan correction before execution.
7. For `--dry-run`, report the topological lane order and stop.
8. Merge-target safety gate: in a direct session on `main` or a protected branch, STOP before
   any lane work. Create a new feature branch from the current `HEAD` with
   `git switch --no-track -c <name>`, or take explicit instruction. Do not switch to an
   existing branch without asking, because that can overwrite files that Git ignores.

## Execution Workflow

1. Execute lanes in topological order.
2. For each lane:
   - read the owned files and related tests;
   - write or update tests first when practical;
   - implement only lane-scoped changes;
   - run lane verification (normalize any phase-plan pytest `-k` selector whose prose terms contain spaces — e.g. `remote connect` becomes `'remote and connect'` — and quote the boolean expression; quoting prose alone is not a valid pytest expression. A bare spaced `-k` term is an executor-side normalization, not a plan blocker);
   - run any phase-level checks that cover touched files.
3. After each lane:
   - inspect `git diff -- <owned files>`;
   - confirm no peer-owned files were modified;
   - run `git status --short` and confirm every new or modified path is either lane-owned or a planning/control artifact;
   - for any phase-owned generated path under an ignored parent, confirm the plan/source bundle explicitly allows it to be preserved or force-staged;
   - record completed gates.
4. After all lanes:
   - Observe the named outcome on the real target within existing authorization and required checks. This grants no new access, deployment, credential or network authority. Report the state reached and what was seen; if observation is unavailable here, say why and who can observe it. Tests alone do not establish the outcome.
   - run the full phase verification commands;
   - if execution discoveries change downstream work, amend the nearest
     downstream roadmap phase that is not already executing;
   - treat any older downstream phase plan or handoff as stale after a roadmap
     amendment and route the next step back through `<harness>-plan-phase`;
   - describe the change explicitly as a roadmap amendment in the final
     closeout;
   - summarize changed files, tests run, and any residual risks.

## Lane Concurrency

Under the runner (`phase-loop run`), after its ordinary execute gates, ready lanes with machine-verified disjoint ownership run concurrently in isolated worktrees by default: at most four, lowered to fit a provisional 2 GiB per-lane memory budget (policy, not measured usage). Ownership, executor-pin, worktree or capacity problems fall back to serial with a recorded reason before launch. After a child starts, failures block with `lane_recovery_required`; nothing relaunches automatically.

- Serial runner execution: `--lane-scheduler off`, `PHASE_LOOP_LANE_SCHEDULER=off` or `--max-parallel-lanes 1`; `serialized` is record-only. Unreadable capacity records `capacity_unknown` and authorizes no heavy work.
- A lane child executes only its assignment and never publishes or closes the phase; the parent verifies the combined tree and closes out.
- A direct session runs lanes serially or hands the phase to the runner; no direct-session command executes a lane wave. Worker subagents also need explicit user authorization and scheduler-owned worktree assignments, which no direct-session command provides. Brief them as [references/worker-fanout.md](references/worker-fanout.md) says. The main thread owns integration, diff review, final verification and conflicts.
- Lane concurrency adds no test capacity: heavy verification stays one admitted run. Adaptive admission is not implemented.

## Failure Policy

Report newly discovered prerequisites with their source: an owner instruction, standing rule, reproduced defect, or concrete harm and its cheapest existing control. Otherwise record them as LATER in the closeout and continue authorized work. At the existing one-repair bound, retain the stop and explain whether the failed check protects the outcome or a blocking requirement. Evidence is not waived: rerun the check or follow the required plan-amendment route before changing its verdict.

- Test failure in a lane: diagnose once, fix within the lane if the cause is local, otherwise stop and report.
- Ownership violation: stop and revise the plan before continuing.
- Missing dependency or unclear interface: stop and route back through planning.
- Verification command unavailable: report the missing tool and run the closest available static check only if it is meaningful.
- Use only the frozen blocker taxonomy from `phase-loop-runtime/protocol/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`),
  including `missing_secret`, `dirty_worktree_conflict`,
  `branch_sync_conflict`, and `repeated_verification_failure`.
- Installed-skill conflicts are warnings when the injected repo bundle was
  delivered successfully; they do not block an otherwise valid shared closeout.


## Runner Verification Evidence

Before reporting a successful closeout, require the runner-owned verification artifact. The closeout must name `verification_artifact_path`, quote the artifact summary line, and must not report `verification_status=passed` unless that artifact exists and supports the executed work. Treat dependency-manifest install refresh and the full suite before closeout as runner-enforced expectations, not optional narrative checks. A blocked gate may be re-verdicted only by rerunning the originally specified runner check; proxy evidence requires a roadmap or plan amendment before the verdict changes. A prior run's terminal-summary is authoritative for reconcile-or-skip only when that closeout was accepted; a rejected or blocked prior closeout — regardless of any self-reported `complete`/`passed` — must not be reconciled against. On a re-run, re-do and re-verify the phase work from scratch rather than skipping on a stale summary.


## Spec Delta Closeout

Before final closeout, choose exactly one `spec_delta_closeout.v1` decision: `no_spec_delta`, `roadmap_amendment`, `canonical_spec_update`, `governed_pipeline_refresh`, `mirror_cutover_required`, `dotfiles_skill_source_update`, or `human_source_judgment_required`. Cite metadata-only evidence paths such as the active plan, lane closeouts, targeted pytest output, and `git diff --check` output. Preserve the phase plan's target surfaces and `redaction_posture=metadata_only`; do not include raw specification bodies, raw patch bodies, credentials, provider-supplied payloads, local environment values, or evidence-source contents. Missing or malformed spec-closeout evidence is a repairable automation blocker with `blocker_class=contract_bug` unless the decision is `human_source_judgment_required`.

## Closeout

### Manifest lifecycle

After plan validation and before lane execution, perform a best-effort Python lifecycle update through `phase_loop_runtime.plan_manifest.update_lifecycle` to mark the matching `type=phase` entry `executing` with run metadata. During closeout, update the same entry to `completed` or `failed` with verification metadata, reflection metadata, produced-gate metadata, `if_gates_produced`, and dirty-worktree summary fields as available.
A `completed` phase update must also include explicit `issue_inventory` and matching `issue_dispositions` arrays, including explicit empty arrays when no issues were enrolled. `if_gates_produced` must list only the IF gates the active phase produces per its own plan; never carry a prior phase's gate forward into this phase's closeout.
Manifest lifecycle failures are non-fatal during the dual-mode window: emit a ledger warning, mention the warning in the mandatory reflection, and preserve the existing phase closeout JSON, verification, active-session file-editing tool language, and dirty-worktree behavior.

Before final closeout, run `git status --short -- <plan_path> <roadmap_path>` for every consumed or updated planning artifact. If any planning artifact is untracked or modified and the user did not explicitly forbid staging, run `git add <path>` for each artifact, with one exception: in a repo that has the registry `specs/roadmap-status.json`, leave an untracked file that matches `specs/phase-plans-*.md` (`*` also matches `/`) untracked unless the registry lists it, because tracking it makes the runner refuse every roadmap in the repo. Rerun status and report `Artifact state: staged|tracked|modified|unstaged|untracked|blocked` for each artifact. Do not commit unless requested. Repo-local handoff files are operational state: do not `git add` an ignored handoff alongside the plan artifact unless the plan's owned-files/allowlist explicitly includes the handoff directory; leave ignored handoffs ignored and exclude them from artifact-state reporting.

Also run a whole-tree `git status --short` dirty-path classification. Classify every dirty path as phase-owned, planning/control, pre-existing unrelated, or unowned. For ignored phase-owned outputs that must be preserved, verify an explicit plan/source-bundle allowlist or staging policy before using `git add -f`; otherwise report a repairable `dirty_worktree_conflict`.

For IGNORED paths do not judge by hand: run the closeout audit, `phase-loop-closeout-audit --repo . --record-outputs --phase "<ALIAS>"`; replace `<ALIAS>` with the alias of the phase you are executing, exactly as your plan and runner prompt name it. Pasted unchanged it is still valid shell; `--phase` matters only in a repo that commits `.phase-loop-generated-outputs.json`, and there a missing or unsubstituted `<ALIAS>` records and accepts nothing and exits 2 directing a single re-run with `--phase "<your alias>"` (blocking with `dirty_worktree_conflict` if it still exits 2). The closeout audit's last output line (`action: exit N ... -> ...`) states the required action; follow it. If there is no `action:` line, or the line disagrees with the exit code, the exit code governs:

- exit 0 (every ignored path was produced by the runner or its own toolchain -- `.phase-loop/**`, pytest/Ruff caches, `__pycache__`, egg-info, `.venv` -- is a harness handoff, or was written by a producer the committed `.phase-loop-generated-outputs.json` declares, re-run and recorded by `--record-outputs`, agent-harness#1139): ignored paths are not a blocker and must never block a verified owned diff (agent-harness#670); the rest of closeout still decides the terminal status.
- exit 1 (unknown ignored outputs): stop with `dirty_worktree_conflict`.
- exit 2 (missing or unsubstituted `--phase`): re-run once with `--phase "<your alias>"` and follow that re-run's result (stop with `dirty_worktree_conflict` if it still exits 2). Any other exit 2 (probe failed): stop with `dirty_worktree_conflict`.
- any failure to run the closeout audit at all (command not found on a pinned runtime that predates it, non-zero for any other reason): stop with `dirty_worktree_conflict` -- inability to measure is never evidence of a clean tree.

Precedence for a verified phase: when required verification passed, the closeout audit exited 0 (including after a single `--phase` re-run), and the ONLY uncommitted paths are phase-owned outputs this run was not authorized to commit, report `terminal_status=awaiting_phase_closeout` and let the runner's graduated closeout gate commit them — do NOT report `dirty_worktree_conflict`; reserve that conflict for unowned paths, ignored paths the closeout audit typed as unknown, a closeout audit that exited 2 (other than a recovered missing/unsubstituted `--phase` re-run) or failed to run, or overlapping-unrelated dirty paths. Never report `complete` while unowned generated files, ignored outputs the closeout audit typed as unknown, or outputs derived from unauthorized raw/private reads remain in the worktree.

Determine the next step before final response and handoff:

- If the current phase is incomplete or verification failed, report `Next phase: <current alias> - blocked: <blocker>` and `Next command: none - <blocker>`.
- If another generated phase plan is ready, report `Next phase: <next alias> - execution ready` and `Next command: <harness>-execute-phase <next_plan_path>`.
- If the roadmap has an unplanned ready phase, report `Next phase: <next alias> - planning ready` and `Next command: <harness>-plan-phase <roadmap_path> <next_alias>`.
- If the roadmap needs extension, report `Next phase: none - roadmap extension needed` and `Next command: <harness>-phase-roadmap-builder <roadmap_path>`.
- If all phases are complete, report `Next phase: none - roadmap complete` and `Next command: none - roadmap complete`.

Add a machine-readable `automation:` handoff with `verification_status` that agrees with the human-readable next step fields. Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.

Before final response, write a reflection for every non-trivial run. Write it to `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-execute-phase)/<repo_hash>/<branch_slug>/<run_id>.md`. The reflection must include `## Run context` with skill name, ISO timestamp, repo, branch, commit, artifact path if any, and `Skills read this run:` (only skills whose `SKILL.md` was actually opened, not ones merely mentioned), followed by `## What worked`, `## What didn't`, and `## Improvements to SKILL.md`. skip only when no artifact was produced AND no decision was made AND the run was pure inspection.

Report:

- outcome criterion, state reached, observed target or limitation and responsible observer;

- lanes completed;
- files changed;
- planning artifact tracking state;
- next phase and next command;
- verification commands and results;
- commands not run and why;
- follow-up risks or manual checks.

In every report, handoff, and closeout above — and in any PR/issue body or commit message this run writes — reference issues and PRs as `repo#N` (or `owner/repo#N`), never a bare `#N`; the fleet is multi-repo, so a lone number is ambiguous.

Resolve closeout writes through `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) as the primary source — `phase-loop skill-paths handoff-root --repo .` for the handoff root and `phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-execute-phase` for reflection roots; if `phase-loop` is unavailable, restore the pinned runtime before writing state. Legacy harness handoff roots are read only for migration. Follow `phase_loop_runtime.models` and `phase_loop_runtime.skill_paths` and use Harness paths only:

- Reflection: `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-execute-phase)/<repo_hash>/<branch_slug>/<run_id>.md`
- Handoff: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-execute-phase/<run_id>.md`
- Latest handoff pointer: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-execute-phase/latest.md`

Handoff frontmatter must include `from: <harness>-execute-phase`, `timestamp:`, `repo:`, `repo_root:`, `branch:`, `branch_slug:`, `commit:`, `run_id:`, `artifact:`, `artifact_state:`, `next_skill:`, `next_command:`, and `next_phase:`. Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon followed by a space makes the frontmatter invalid. Put open follow-up items in the body, and update `latest.md` with the same handoff content.


## Publication mode

After verified phase work, select exactly one of three modes. **Default to (a) unless a
clear interactive signal is present** — a run missing BOTH the adapter prompt prefix AND
`PHASE_LOOP_RUN_MODE` is AMBIGUOUS and MUST be treated as (a) (fail safe toward the runner).

- (a) Runner-managed closeout (incl. governed mode), OR ambiguous mode. If this is the
  phase-loop adapter (the prompt begins with `<harness>-execute-phase <plan>` from a
  pipeline run dir), or `PHASE_LOOP_RUN_MODE` is set (the `phase-loop` CLI ignores it;
  here it only means that you must not publish), OR neither
  interactive signal is clearly present, the RUNNER owns closeout and commit. Do NOT
  independently publish — defer entirely to runner closeout (`awaiting_phase_closeout` /
  runner commit). Publishing here would bypass the governed pre-merge review panel.
- (b) Interactive orchestrator on a clean, non-protected feature branch (a clear
  interactive signal, and the merge target passed the merge-target safety gate): publish as
  [references/interactive-path.md](references/interactive-path.md) says, and follow [PR descriptions on the interactive path](#pr-descriptions-on-the-interactive-path).
- (c) Merge target is `main` or a protected branch. Already STOPPED at the merge-target
  safety gate before any lane merge — never merge lanes onto `main`/protected. Re-target a
  feature branch or take explicit instruction.

## PR descriptions on the interactive path

Before creating or refreshing an agent-owned PR, read `references/pr-writing.md`
from the installed `<harness>-execute-detailed` directory, located with
`$(phase-loop skill-paths bundle-root --harness=<harness>)`. Draft text identifies pending work and verification.
Create with an explicit title and `--body-file`; before readiness, reassess the title
and body against the final PR diff and current verification artifact, then update
with `gh pr edit <pr> --body-file <file>`. Ownership is this session's created PR,
recorded by URL in its repository-matching handoff. Read `gh pr view <pr> --json title,body`
before composing and again immediately before editing. Preserve human additions and
machine-readable trailers; replace only the unchanged delimited agent block. On
concurrent change, append to the latest body. Add `--title` only if the title still
equals this session's last authored title; preserve a human-changed title.
A failed pre-readiness update leaves the initial PR in draft. For an already-ready
PR, report `description refresh failed`, identify it, and do not claim freshness
or proceed to merge; a failed edit does not change its draft status.

Repeat the reassessment after material implementation, verification, or comparison-base
changes before merge; refresh stale agent-owned text through the same mode check.
This is description upkeep, not a new advisor round or merge authorization. Runner
and broker-owned descriptions remain with their publication owner.

## Worktree pruning

At phase start and closeout, prune merged, clean sibling worktrees per [references/worktree-pruning.md](references/worktree-pruning.md).
