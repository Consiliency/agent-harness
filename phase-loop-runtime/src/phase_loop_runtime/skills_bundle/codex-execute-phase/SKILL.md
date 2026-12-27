---
name: codex-execute-phase
description: "Harness-optimized executor for a `<harness>-plan-phase` lane plan. Use when the user wants Harness to implement a planned phase. Executes lanes with clean git preflight, owned-file boundaries, verification, and optional explicit worker-subagent fanout for disjoint lanes."
---

# Harness Execute Phase

Executes a phase plan produced by `<harness>-plan-phase`. The default executor is the main Harness thread; under the runner, verified disjoint lanes run concurrently by default. In a direct session, worker subagents are optional and only used when the user explicitly asks for subagents, delegation, or parallel execution. Write-capable parallel execution also requires machine-verified disjoint lanes and scheduler-owned worktree assignments; prose lane labels are not sufficient.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

- Read the full phase plan before editing.
- Preserve user work. Never revert changes you did not make.
- Use `apply_patch` for manual edits.
- When implementation depends on current external documentation, use PMCP first. Context7 is the preferred path for library docs; Bright Data or other search/scrape tools may be used only when `gateway_catalog_search` shows they are available.
- Before asking the user for credentials, account setup, infrastructure state, admin action, or another access blocker, inspect repo-local docs/config and safe read-only or metadata-only state from available CLIs: `op`, `gh`, `vercel`/`npx vercel`, `supabase`/`npx supabase`, `gcloud`, `wrangler`, `cloudflared`, and `gam`. Never record secret values.
- Keep lane ownership boundaries. If implementation requires touching another lane's files, stop and revise the plan or ask the user.
- Treat ignored, private, raw-data, credential, and evidence-source files as read-protected unless the phase plan or source bundle explicitly allowlists the exact path or glob for read access. Do not infer permission from nearby owned output paths, old memory, or prior phases.
- Before final closeout, compare `git status --short` dirty paths against the active plan's owned files and control artifacts. If any generated path is unowned or derived from unauthorized raw/private inputs, stop with `dirty_worktree_conflict`. For IGNORED paths do not judge by hand: run the closeout audit as "Closeout" below describes, and follow its required action.
- For Pipeline-aware plans, recompute `source_bundle_sha256` from source bundle bytes before implementation or child work; treat `freshness.source_bundle_hash` as Pipeline-owned metadata unless it is a sha256 digest. For pipeline_required execution, validate protected-source hashes and stop before child launch on missing, stale, malformed, or mismatched source bundles.
- Refuse protected Pipeline writes, including `.pipeline/**`, `pipeline.definition.json`, governed-pipeline specs, Portal contracts, Greenfield authority files, private evidence, raw data, raw evidence, credentials, provider-supplied payloads, or legacy `.codex/phase-loop/` state unless the source-bundle write policy and phase-plan owned files both explicitly authorize the output path. The active plan and source bundle explicitly own the exact path or glob before these inputs or outputs may be read or written.
- Preserve standalone execution behavior for local phase plans without Pipeline metadata; governed-pipeline, Portal, Greenfield, `.pipeline/**`, and source bundles are not mandatory for manual dotfiles use.
- Use `## Execution Policy` only for model, effort, work-unit defaults, lane-specific policy, fallback, policy source, or override reason. `Dispatch Hints` remain executor fallback metadata. Supported selectors are `work-unit defaults`, `roadmap`, `plan`, `execute`, `repair`, `review`, `maintain-skills`, and lane selectors such as `SL-2`; reducer and verification work use lane selectors with `work-unit=phase_reducer` or `work-unit=phase_verify`. Policy precedence is CLI/operator override, phase-plan policy, roadmap policy, `Dispatch Hints`, then registry defaults; policy precedence must not allow silent downgrade without explicit fallback or default inheritance.
- Do not run destructive git commands such as `git reset --hard` or `git checkout -- <path>` unless the user explicitly requested that operation.
- Do not commit, push, or merge unless the user asked for those git actions.
- Claude Code CLI exception wording means local Claude Code CLI execution through the phase-loop launcher, not Anthropic API-key execution or PI provider fallback. Harness and Gemini fallback wording must stay CLI-based and reason-coded.

## Runner-Owned Lane Work Units

Injected HARNESSLANE runs may include a `HarnessLaneAssignment` from
`phase-loop-runtime/protocol/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`). Treat that assignment as the work-unit
contract: execute only the selected `lane_id`, write only the listed
`owned_files`, treat `consumed_interfaces` as read-only, and emit one shared
`automation:` closeout for that work unit. Installed-skill drift is
warning-only when the repo-injected context is present.

Review, reducer, verify, and closeout prompts are distinct from implementation
prompts. If the selected policy is unsupported by the active harness, stop with
a typed non-human blocker instead of silently downgrading. Do not spawn peer
harnesses directly; cross-harness execute, repair, or review work must be
externalized as a typed `DelegationRequest`.

## Inputs

- Plan path: default latest `plans/phase-plan-*.md`.
- `--dry-run`: parse and print the lane schedule without editing.
- `--parallel`: accepted for compatibility; it has no effect (see Lane Concurrency).

If no plan path is explicit, read [references/interactive-path.md](references/interactive-path.md) for safe reuse of the `<harness>-plan-phase` handoff.

## Preflight

1. Resolve repo root and plan path.
2. Run `git status --short` and `git branch --show-current`.
3. Run `git status --short -- <plan_path>` and classify the plan as tracked, modified, or untracked. If untracked, warn before editing or executing: `This execution input is untracked and can be deleted by git clean -fd.`
4. If the tree has unrelated dirty files, leave them alone and scope edits around them.
5. Parse:
   - interface gates;
   - lane DAG;
   - owned files;
   - any explicit read allowlists for ignored, private, raw-data, credential, or evidence-source paths;
   - task lists;
   - verification commands.
   - optional dispatch hints from the roadmap or plan `## Dispatch Hints` section, using only:
     `preferred executors`, `allowed executors`, `fallback executors`, `disabled executors`, and `required capabilities`
     with optional action selectors `roadmap`, `plan`, `execute`, `repair`, `review`, and `maintain-skills`.
   Treat lane `**Owned files**` entries as the execution ownership contract:
   repo-relative literals and globs inside backticks are owned paths, `none`
   owns nothing, and the active roadmap plus active plan artifact are always
   control paths. Treat `Interfaces consumed` as read-only contract inputs
   unless the same path is also listed under `Owned files`. If a test or docs
   update pressures execution to rewrite a consumed upstream artifact, first
   adjust the current phase's owned tests/docs to consume the existing
   contract; if that is impossible, stop and route back to `<harness>-plan-phase`
   for an ownership or downstream-roadmap amendment.
   Owned files authorize writes, not unrestricted reads of ignored/private/raw
   inputs. Read ignored data, private evidence, raw corpora, local-only
   exports, credentials, or user data only when the plan/source bundle names
   the path or glob as an allowed read input; otherwise use metadata-only
   fixtures, committed docs, or stop with a non-human plan/contract blocker.
6. Validate producer dependencies:
   - any lane that consumes another lane's findings, interfaces, or artifacts must list that producer lane in `Depends on`;
   - any lane that writes a synthesized artifact must be downstream of every producer lane it summarizes;
   - if dependencies are missing, stop and require a plan correction before execution.
7. For Pipeline-aware plans, run `pipeline_execution_plan_diagnostic`: parse `phase-source-bundle.v1`, recompute `source_bundle_sha256` from source bundle bytes, re-check protected sources, and compare `freshness.source_bundle_hash` only when it is sha256-shaped. Stale source bundles, changed protected sources, missing Pipeline phase artifacts, and unknown Pipeline phase ids are repairable non-human blockers routed to planning or repair with `human_required=false` and `blocker_class=contract_bug`.
8. For `--dry-run`, report the topological lane order and stop.
9. Merge-target safety gate: in a direct session on `main` or a protected branch, STOP before
   any lane work. Create a new feature branch from the current `HEAD` with
   `git switch --no-track -c <name>`, or take explicit instruction. Do not switch to an
   existing branch without asking, because that can overwrite files that Git ignores.

## Execution Workflow

1. Execute lanes in topological order.
2. For each lane:
   - resolve executor policy in this order: CLI/operator override, then phase-plan hints, then roadmap hints, then registry defaults;
   - reject disabled or capability-mismatched preferred executors with a typed non-human blocker instead of silently falling through;
   - read the owned files and related tests;
   - write or update tests first when practical;
   - implement only lane-scoped changes;
   - for Pipeline-aware lanes, keep writes inside both the phase-plan owned files and source-bundle-authorized Pipeline outputs;
   - do not edit consumed-interface artifacts unless they are also owned by
     the active lane;
   - run lane verification (normalize any phase-plan pytest `-k` selector whose prose terms contain spaces — e.g. `remote connect` becomes `'remote and connect'` — and quote the boolean expression; quoting prose alone is not a valid pytest expression. A bare spaced `-k` term is an executor-side normalization, not a plan blocker);
   - run any phase-level checks that cover touched files.
3. After each lane:
   - inspect `git diff -- <owned files>`;
   - confirm no peer-owned files were modified;
   - run `git status --short` and confirm every new or modified path is either lane-owned or a planning/control artifact;
   - for any phase-owned generated path under an ignored parent, confirm the plan/source bundle explicitly allows it to be preserved or force-staged;
   - run `pipeline_write_boundary_diagnostic` when the plan has Pipeline metadata, and fail closed on unauthorized `.pipeline/**`, protected Pipeline, `pipeline.definition.json`, or portal contract writes;
   - record completed gates.
4. After all lanes:
   - Observe the named outcome on the real target within existing authorization and required checks. This grants no new access, deployment, credential or network authority. Report the state reached and what was seen; if observation is unavailable here, say why and who can observe it. Tests alone do not establish the outcome.
   - run the full phase verification commands;
  - if execution discoveries change downstream work, amend the phase roadmap at the nearest downstream phase in the amended roadmap that is not already executing;
  - treat any older downstream phase plan or handoff as stale after a roadmap amendment and route the next step back through `<harness>-plan-phase` for the newly selected downstream phase;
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
- Missing dependency, malformed lane dependency, or unclear interface: stop and route back to `<harness>-plan-phase` with `human_required=false` unless a true product or human decision is missing.
- Verification command unavailable: report the missing tool and run the closest available static check only if it is meaningful.
- True human-required blockers must use the frozen blocker taxonomy from `phase_loop_runtime.models.BLOCKER_CLASSES`: `missing_secret`, `account_or_billing_setup`, `admin_approval`, `destructive_operation`, `ambiguous_roadmap_selection`, `product_decision_missing`, `dirty_worktree_conflict`, `branch_sync_conflict`, `stalled_child_observation`, `repeated_verification_failure`, or `unretryable_external_outage`.
- If the same verification remains failing after one local diagnosis and repair attempt, set `blocker_class=repeated_verification_failure`. If unrelated user work overlaps required lane files, set `blocker_class=dirty_worktree_conflict`.
- If a release plan with `phase_loop_mutation: release_dispatch` discovers that release-affecting files must be edited before dispatch, do not call the external release command. Stop with `automation.status=blocked`, `human_required=true`, `blocker_class=dirty_worktree_conflict`, and a summary telling the operator to complete/commit the prepare work first.
- If a phase is ready to report `complete`, verify that `git status --short` is clean for the target repo. If the repo is dirty only because of phase-owned output and required verification passed, do not report it as a human blocker; report `terminal_status=awaiting_phase_closeout` and preserve the required verification evidence so the runner can apply its selected closeout policy. Use `human_required=true` only when pre-existing unrelated dirty paths overlap the required work, the repo is on the wrong branch/ref, or a true human/product/access decision is needed.


## Runner Verification Evidence

Before reporting a successful closeout, require the runner-owned verification artifact. The closeout must name `verification_artifact_path`, quote the artifact summary line, and must not report `verification_status=passed` unless that artifact exists and supports the executed work. Treat dependency-manifest install refresh and the full suite before closeout as runner-enforced expectations, not optional narrative checks. A blocked gate may be re-verdicted only by rerunning the originally specified runner check; proxy evidence requires a roadmap or plan amendment before the verdict changes. A prior run's terminal-summary is authoritative for reconcile-or-skip only when that closeout was accepted; a rejected or blocked prior closeout — regardless of any self-reported `complete`/`passed` — must not be reconciled against. On a re-run, re-do and re-verify the phase work from scratch rather than skipping on a stale summary.


## Spec Delta Closeout

When reporting `verification_status=passed` for a generic phase, attach the runner verification artifact (the closeout's `artifact_paths.verification`, or a top-level `verification_artifact_path`). If the phase legitimately has no executable verification (docs-only, config-only), record a `verification_evidence_opt_out` reason instead — one of `no_executable_verification`, `verification_deferred_to_later_phase`, or `operator_attested_manual`. This is the input the autonomy-first verification-evidence review gate checks (warn by default); recording the artifact or a typed opt-out keeps the closeout clean with no human.

Before final closeout, when the diff touches a user-visible public surface (CLI flags, exported symbols, config/openapi schema, contract docs, `README.md`, or `CHANGELOG.md`), record a `doc_delta_decision`: `docs_updated` (you updated the matching doc surface in this phase), `docs_follow_up_filed` (tracked for a later phase), or `no_doc_delta` (the change needs no doc update — state why). This is the input the autonomy-first doc-delta review gate checks; the gate defaults to `PHASE_LOOP_REVIEW=warn` (records the finding and the loop continues), so recording the decision keeps the closeout clean and is satisfiable by the agent with no human. Prefer updating the doc surface within the phase's docs lane over deferring.

Before final closeout, when the diff changes a UI/visual surface (`*.tsx`, `*.jsx`, `*.vue`, `*.svelte`, `*.css`/`*.scss`, or `components/**`), capture a screenshot of the rendered result (claude-in-chrome or Playwright-via-PMCP) and record its path as `visual_evidence_path` (a free-text `visual_evidence_observed` note is dropped; describe the result in the report). This is the input the autonomy-first visual-evidence review gate checks; it defaults to warn (recorded, non-blocking) and is satisfiable by the agent capturing the screenshot — no human eyeball needed to pass. The screenshot is the artifact a human spot-checks after a bounded run.

Before final closeout, choose exactly one `spec_delta_closeout.v1` decision: `no_spec_delta`, `roadmap_amendment`, `canonical_spec_update`, `governed_pipeline_refresh`, `mirror_cutover_required`, `dotfiles_skill_source_update`, or `human_source_judgment_required`. Cite metadata-only evidence paths such as the active plan, lane closeouts, targeted pytest output, and `git diff --check` output. Preserve the phase plan's target surfaces and `redaction_posture=metadata_only`; do not include raw specification bodies, raw patch bodies, credentials, provider-supplied payloads, local environment values, or evidence-source contents. Missing or malformed spec-closeout evidence is a repairable automation blocker with `blocker_class=contract_bug` unless the decision is `human_source_judgment_required`.

## Closeout

### Manifest lifecycle

After plan validation and before lane execution, perform a best-effort Python lifecycle update through `phase_loop_runtime.plan_manifest.update_lifecycle` to mark the matching `type=phase` entry `executing` with run metadata. During closeout, update the same entry to `completed` or `failed` with verification metadata, reflection metadata, produced-gate metadata, `if_gates_produced`, and dirty-worktree summary fields as available. A `completed` phase update must also include explicit `issue_inventory` and matching `issue_dispositions` arrays, including explicit empty arrays when no issues were enrolled. `if_gates_produced` must list only the IF gates the active phase produces per its own plan; never carry a prior phase's gate forward into this phase's closeout.
Manifest lifecycle failures are non-fatal during the dual-mode window: emit a ledger warning, mention the warning in the mandatory reflection, and preserve the existing phase closeout JSON, verification, and dirty-worktree behavior.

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

Add a machine-readable automation handoff that agrees with the human-readable next step fields. Closeout payload shape is defined by `EmitPhaseCloseout` in `phase_loop_runtime/baml_src/emit_phase_closeout.baml` (if that path is absent in the checkout, use the operator/prompt-supplied field contract or the installed `phase_loop_runtime` package — the missing vendored BAML source is not a blocker); keep skill text focused on value selection and handoff routing, not duplicated field ceremony.

Before final response, write a reflection for every non-trivial run. Write it to `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-execute-phase)/<repo_hash>/<branch_slug>/<run_id>.md`. The reflection must include `## Run context` with skill name, ISO timestamp, repo, branch, commit, artifact path if any, and `Skills read this run:` (only skills whose `SKILL.md` was actually opened, not ones merely mentioned), followed by `## What worked`, `## What didn't`, and `## Improvements to SKILL.md`. skip only when no artifact was produced AND no decision was made AND the run was pure inspection.

Set `automation.status=complete`, `verification_status=passed`, and `human_required=false` only when acceptance criteria and required verification are satisfied. Set `automation.status=executed` when implementation ran but acceptance reduction, artifact tracking, or a required verification remains unresolved. Use the consumed phase plan as the handoff `artifact`; the autonomous phase loop trusts phase status handoffs only when that plan's phase-loop frontmatter still matches the selected roadmap. For repairable plan gaps such as malformed dependencies or missing lane interfaces, set `automation.status=blocked`, `next_skill=<harness>-plan-phase`, `next_command=<harness>-plan-phase <roadmap_path> <current_alias>`, `next_model_hint=plan`, `next_effort_hint=high`, and `human_required=false`.
For true human blockers, set `human_required=true`, a frozen `blocker_class`, a redacted `blocker_summary`, non-secret `required_human_inputs`, and redacted `access_attempts` when access was involved. Never include secret values.

Manual TUI runs remain valid without the outer phase loop. When `.phase-loop/` exists, treat it as the authoritative runner state; legacy `.codex/phase-loop/` files are compatibility artifacts only and must not block or supersede canonical `.phase-loop/` state. When canonical `.phase-loop/state.json` or `tui-handoff.md` lags behind the newer `.phase-loop/events.jsonl` plus live git topology, reconcile current phase state from the ledger and `git status --short`/HEAD and cite that reconciliation; stale handoff text is not blocking. Only append a legacy `manual` source event to `.codex/phase-loop/events.jsonl` for standalone manual compatibility when no canonical `.phase-loop/` runtime exists, using the same `automation.status`, `next_skill`, `next_command`, `next_model_hint`, `next_effort_hint`, `human_required`, `blocker_class`, `blocker_summary`, `required_human_inputs`, `verification_status`, `artifact`, and `artifact_state` values.
This manual event import must preserve the same machine-readable closeout contract. If execution amended the roadmap downstream, compute `roadmap_sha256` and `phase_sha256` from the amended roadmap for the completed current phase before appending the event; do not reuse stale plan frontmatter, next-phase hashes, or pre-amendment roadmap hashes.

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

If execution is blocked by credentials, account setup, infrastructure state, admin action, or other access prerequisites, write a handoff with `human_required=true` and redacted `access_attempts` entries before asking the user to act. Each `access_attempts` entry must include `source`, `probe`, `result`, `details`, and `timestamp`, and `details` may report only metadata such as command availability, account or project identity, vault/item/field names, environment variable names, presence, and validation status.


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
- (b) For a clearly interactive orchestrator on a clean, non-protected feature branch,
  read [references/interactive-path.md](references/interactive-path.md) before publication.
  Before readiness, follow [PR descriptions on the interactive path](#pr-descriptions-on-the-interactive-path).
- (c) A merge target of `main` or a protected branch stops at the merge-target safety
  gate before any lane merge; re-target a feature branch or take explicit instruction.

This applies only to interactive (non-runner) completion; it never overrides
`awaiting_phase_closeout`, the runner's deliberate non-complete terminal. Allowed runner
hygiene (forced lane-worktree removal, `branch -D`, `sweep_stale_worktrees.sh`) is
unchanged — the destructive-op ban targets publication branches/worktrees holding
unmerged work.

## Draft PR early — push on first commit (visibility)

On the interactive path, read [references/interactive-path.md](references/interactive-path.md)
for first-commit publication. Use [PR descriptions on the interactive path](#pr-descriptions-on-the-interactive-path)
for pending-work draft text and the final description refresh before readiness.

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

## Interactive publication mode (agent-harness#1392)

On the interactive path, run `phase-loop publication-mode --repo .` immediately before each `git push`, `gh pr create`, `gh pr edit`, or `gh pr ready`, including the closeout publication in mode (b). Module form, only when the package is on the ACTIVE python's path: `python -m phase_loop_runtime.publication_mode --repo .`. It prints `publication_mode=<none|draft-only|ready>` and exactly one `PUBLICATION_ACTION:` line. Do what that line says. Never choose the mode yourself, and never read the config files by hand.

Read [references/interactive-path.md](references/interactive-path.md) for each mode's required action, including fail-closed handling of `publication_mode=error`. Runner-managed closeout stays under `--closeout-mode`.

## Worktree lifecycle — prune after merge (standing rule)

At phase start and closeout, read [references/interactive-path.md](references/interactive-path.md) for the worktree sweep, clean/merged classification, and permission-locked fallback.
