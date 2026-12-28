---
name: claude-phase-loop
description: "Claude Code bridge for the repo-local phase-loop runner. Use when the user wants phase-loop status, resume, bounded run, dry-run, or monitor flows from Harness."
---

# Harness Phase Loop

Thin bridge for the repo-local phase-loop runner. This skill points Harness
operators at the shared loop state and command surface; it does not reimplement
phase selection, reconciliation, event writing, or execution logic.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

- Use the repo-local phase-loop CLI or wrapper documented by the repo; do not invent a second runner.
- Preserve manual Harness use of `<harness>-phase-roadmap-builder`, `<harness>-plan-phase`, and `<harness>-execute-phase`.
- Inspect `phase-loop-runtime/src/phase_loop_runtime/_contract_docs/phase-loop/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`) and `phase_loop_runtime.models` and `phase_loop_runtime.skill_paths` before describing artifact or blocker semantics.
- Before reporting a human-required access blocker, inspect repo-local docs/config and safe metadata from available CLIs. Never print secret values.

## Inputs

- `handoff`: print the canonical TUI recovery handoff.
- `status`: report reconciled or current loop state.
- `monitor`: observe state/heartbeat/terminal summaries without launching phases.
- `resume`: continue the loop. It launches the next phase action exactly as `run` does and also pushes by default, so bound it and set the closeout mode the same way. To refresh the snapshot without launching anything, use `status`.
- `run`: execute a bounded loop run. Prefer `--max-phases 1` unless the user names another bound. The bound counts dispatched actions (planning and executing a phase are two); add `--full-phase` to count complete phases.
- `dry-run`: show the commands the runner would launch without executing them.
- `sync-skills`: audit or repair the installed `<harness>-phase-loop` bridge skill used for local manual reentry.

Keep `run` bounded. If the user asks for an unbounded TUI run, clamp it to
`--max-phases 1` and say that the bridge keeps interactive runs bounded.

## Shared State Surface

- `.phase-loop/state.json`
- `.phase-loop/events.jsonl`
- `.phase-loop/tui-handoff.md`
- `.phase-loop/runs/<run-id>/heartbeat.json`
- `.phase-loop/runs/<run-id>/terminal-summary.json`

Use CLI output such as `status --json` and `monitor --once --json` when exact
machine state is needed.

## What This Bridge Must Cover

- bounded `run`, `dry-run`, `resume`, `status`, and `monitor` flows
- manual event import expectations from `phase-loop-runtime/src/phase_loop_runtime/_contract_docs/phase-loop/protocol.md` (installed copy: `phase_loop_runtime/_contract_docs/phase-loop/protocol.md`)
- injected-skill metadata and installed-skill drift guidance from the shared loop state
- downstream roadmap amendments that invalidate older downstream phase plans or handoffs

## Operator Notes

Repo-sourced injected workflow bundles remain authoritative for autonomous
phase-loop child launches. Installed workflow skills under `$(phase-loop skill-paths bundle-root --harness=<harness>)/`
are the recommended manual reentry surface, but they are not required for the
runner to launch or continue work. If the advisory bridge record reports
`missing_root`, `missing_skill`, or `drifted`, repair the local bridge with
`codex-phase-loop sync-skills --apply --harness=<harness>` before trusting manual Harness reentry. If the installed
`SKILL.md` differs from the source, `--apply` deletes that bridge-skill directory,
including any `reflections/` in it, and links to the source instead. Without
`--harness` it does this for all four harnesses.
The injected Harness bundle carries the full workflow pack
(`<harness>-phase-roadmap-builder`, `<harness>-plan-phase`,
`<harness>-execute-phase`, and `<harness>-phase-loop`) from the repo-owned source
tree under `.phase-loop/runs/<run-id>/<harness>-bundle/`.

Use the shared loop state to reason about:

- current `automation` status and `verification_status`
- whether a blocker is `dirty_worktree_conflict`, `branch_sync_conflict`, or another frozen blocker literal
- whether the selected harness skill pack matches injected metadata or shows installed-skill drift

If the local TUI may be stale because another harness or shell session drove
the loop, start from `handoff` or `monitor --once --json` before resuming.
Manual imports must append shared-protocol events instead of inventing
harness-private state.

If a downstream roadmap amendment lands, route the next step back through the
planner and treat older downstream plans as stale.

## Branch-governance preflight

In pipeline-mode with branchgov on (the default), a dispatch switches
to `consiliency/pipeline/<v>` cut from the resolved base ref (typically `origin/main`). If the
roadmap is committed only on the operator's own branch (unpushed / ahead of that base ref), the
runtime guard refuses cleanly with a `branch_sync_conflict` blocker rather than
crashing — push the roadmap to the base, or (when no active authorized roadmap is present) pass
`--allow-branchgov` to bypass the orphan preflight (it then still fails cleanly if the roadmap
isn't on the base). The runtime guard is the authoritative fail-safe
(`phase_loop_runtime.pipeline_adapter.branch_ops` and `phase-loop run --help`).


## Runner Evidence Contract

Use artifact-backed re-verdicting for blocked gates: a gate changes verdict only by rerunning the originally specified runner check and reading the runner-owned artifact. proxy evidence requires a roadmap amendment before the bridge reports the gate as passed. When both canonical `.phase-loop/` state and legacy `.codex/phase-loop/` compatibility files exist, canonical `.phase-loop/` state takes precedence for status, monitor, resume, reconcile, and repair decisions.


## Spec Delta Closeout

Phase-loop handoffs and terminal closeouts must preserve one `spec_delta_closeout.v1` decision from the executor: `no_spec_delta`, `roadmap_amendment`, `canonical_spec_update`, `governed_pipeline_refresh`, `mirror_cutover_required`, `dotfiles_skill_source_update`, or `human_source_judgment_required`. Treat missing or malformed spec-closeout evidence as a repairable automation blocker with `blocker_class=contract_bug`, unless the decision is `human_source_judgment_required`. The record is metadata-only with `redaction_posture=metadata_only`: keep target surfaces, evidence paths, decision literals, IF gates, and artifact names, but never raw specs, raw diffs, credentials, provider payloads, local env values, or ignored/private evidence-source contents.

## Command Mapping

- `<harness>-phase-loop handoff`: use `phase-loop handoff` or `codex-phase-loop handoff`.
- `<harness>-phase-loop status`: use `phase-loop status` or `codex-phase-loop status`.
- `<harness>-phase-loop state`: use `phase-loop state --json` when exact machine state is needed.
- `<harness>-phase-loop monitor`: use `phase-loop monitor --once --json`.
- `<harness>-phase-loop run`: use `phase-loop run --max-phases <N> --closeout-mode manual` unless the operator explicitly chooses another closeout mode.
- `<harness>-phase-loop resume`: use `phase-loop resume --max-phases <N> --closeout-mode manual` unless the operator explicitly chooses another closeout mode. It launches the next phase action, like `run`; use `phase-loop status` to refresh state without launching.
- `<harness>-phase-loop dry-run`: use `phase-loop dry-run --max-phases <N>`.
- `<harness>-phase-loop sync-skills`: use `phase-loop sync-skills --check --harness=<harness>`, and replace `--check` with `--apply` only when the operator explicitly wants bridge repair. Without `--harness` the command covers all four harnesses.

Claude Code uses the shared runner contract, but autonomous live dispatch stays
proof-blocked until a disposable roadmap proof completes on the Agent View route
(`PHASE_LOOP_CLAUDE_ROUTE=agent_view`). That is also the route when the variable is
unset, except in CI, where an unset route is always refused. The Channel route is
used instead when the sidecar reports the session in `PHASE_LOOP_CHANNEL_SESSION_ID` or
`PHASE_LOOP_CLAUDE_CHANNEL_SESSION_ID`; with `PHASE_LOOP_CLAUDE_ROUTE=channel` a launch
without that session is blocked. The Agent View route binds the session it launches
(proven by a per-launch nonce in the session's own first turn), waits for it to
finish with no deadline, and reduces its final message
(agent-harness#409). A session that stops for input is reported blocked and left
attachable. The route passes a permission mode only when explicitly requested, so
unattended runs must pass `--bypass-approvals`; without it the session inherits the
operator's configured mode and stops at the first prompt that mode requires. Never
fall back to the billing-sensitive print route. The route honors the operator's own
Harness settings and workspace trust as-is: it adds no allow rules, directory grants,
settings files, trust or implicit permission mode. It never grants what the operator's
`claude` would not, and it also refuses up front, with the fix, when the folder is not
trusted (run `claude` in that folder once and accept the trust prompt; see
agent-harness#1104) or when the run's context file would lie outside the workspace. Manual TUI reentry and manual-import closeout remain
supported through `.phase-loop/` state. ThawedCode stays grouped with
Harness only for docs and manual imports; do not claim a separate live
ThawedCode automation contract unless a later roadmap proves it.
