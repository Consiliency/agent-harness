# Granular Execution Policy

PROFILEDOC froze the v8 policy posture: high -> medium -> high. The shipped model policy has since replaced it. Roadmap, plan and review request `max` effort, clamped to the provider ceiling: `high` for Gemini and Pi, and `xhigh` at the Codex and Grok CLIs. Execute and repair use `medium` on Codex and Claude, and `high` on Gemini, Grok, OpenCode and Pi. Skill-maintenance planning uses high effort. Applying an approved skill plan (`maintain-skills --apply-skill-edits`) uses medium effort. The runtime source is authoritative where this document differs.

## Default profiles

| Product action | Work unit | Requested effort | Gemini executor default model |
| --- | --- | --- | --- |
| `roadmap` | `roadmap_build` | max, clamped to the provider ceiling | `gemini-4-neon` at high |
| `plan` | `phase_plan` | max, clamped to the provider ceiling | `gemini-4-neon` at high |
| `execute` | `lane_execute` | medium on Codex and Claude, high elsewhere | `gemini-4-neon` at high |
| `repair` | `repair` | medium on Codex and Claude, high elsewhere | `gemini-4-neon` at high |
| `review` | `lane_review` | max, clamped to the provider ceiling | `gemini-4-neon` at high |
| `maintain-skills` | `phase_verify` | high | none (Codex only) |
| `maintain-skills --apply-skill-edits` | `phase_verify` | medium implementation | none (Codex only) |

`maintain-skills` always runs on Codex. Planning uses the `skill-maintenance` profile (heavy model, high effort). `--apply-skill-edits` uses `skill-edit` (implementer model, medium effort), because the approved plan has already decided the edits. It also requires `--improvement-plan <path>` and at least one `--allow-skill codex-<skill>`; other skill names are refused. An explicit `--model-profile`, `--model` or `--effort` wins in both modes. Rerun edits that still need judgment with `--model-profile skill-maintenance`.

Closeout stays runner-owned. `phase-loop run` and `resume` default to `--closeout-mode push`: verified phase-owned work is committed and pushed to the branch's upstream, or to the ref in `PHASE_LOOP_TARGET_PUSH_REF` when that is set. When its own check refuses the push, for example because there is no target or the local remote-tracking ref shows the branch behind its upstream, the runner records `push_refused` instead of failing. It does not fetch first; if `git push` itself fails, the commit stays local, the runner records `push_refused` with the reason `push_failed`, and the phase is blocked until a person has integrated the remote branch and a later run has pushed the commit or finds it pushed. `dry-run` has the same default but only previews the closeout; it commits and pushes nothing. Pass `--no-push` for a manual closeout, or `--closeout-mode manual|commit|push` to choose explicitly; the explicit mode wins over `--no-push`. Other commands that reach the run loop, such as `execute` and `maintain-skills`, keep the `manual` default.

## Policy precedence

Execution policy resolution is deliberately boring and fail-closed:

1. CLI/operator override.
2. phase-plan policy.
3. roadmap policy.
4. the shipped model policy (`SHIPPED_MODEL_POLICY`).
5. registry defaults.

The layers merge field by field: a plan policy that sets only `executor` or `effort` still inherits the model class from the layer below. The shipped policy also carries a fallback to `high` for `roadmap`, `plan` and `review`, and `unsupported=block` in a plan does not displace it. `Dispatch Hints` choose the executor only, never the model or effort, and a policy line that names an executor outranks them.

`--executor` outranks an `executor` named in a plan or roadmap policy. The model on that policy line is dropped with it, because it was chosen for the other executor; its effort, work unit and fallback still apply. If the executor that runs does not support that effort and the line names no fallback effort that it supports, the next layer's effort applies, normally the executor's default. The runner prints the override on stderr and records `executor_source` as `CLI/operator override`.

An unsupported model, effort, executor, or capability blocks unless the active policy names an explicit fallback or says to inherit the provider default. Silent provider fallback is not allowed.

## Provider selection

When no operator, plan or roadmap setting names an executor, the runner picks one: the harness it is running from, then the only available executor, then Codex. Set `EXECDISPATCH_DISABLE_AUTOSEL=1` to always fall back to Codex. `maintain-skills` always uses Codex. Codex accepts normalized model and effort metadata directly through the phase-loop launcher.

In `phase-loop run`, concurrent lanes use the executor resolved for the phase. Pi Agent is the lane default only for the record-only `serialized` scheduler and for direct lane launches with lane placement enabled. Governed runs refuse Pi. A Pi dispatch whose `--model` starts with (ignoring case) `claude` or `anthropic/claude` makes Claude Code CLI the preferred executor instead, unless a phase-plan or roadmap policy names an executor. Dispatch constraints and executor degradation still apply, so another executor can be selected or the dispatch can be blocked. A Claude model set only in a policy does not move the dispatch off Pi. Record a reason when a policy keeps a Claude model on Pi; the runtime does not enforce it.

Claude Code is proof-blocked for autonomous live closeout. Operators may use Claude Code bridge skills for manual reentry, and runner-brokered Claude child work must stay typed, bounded, and limited to approved `execute`, `repair`, or `review` work.

The `gemini` executor is live-supported and launches the Antigravity CLI (`agy`); the standalone `gemini` CLI was sunset and is not launched. It needs a local `agy` subscription login. Every action defaults to `gemini-4-neon` at high effort, passed as `gemini-4-neon-high`. Set `PHASE_LOOP_GEMINI_MODEL` to change the local default (`gemini-4-carbon` there works for `review` only; other actions fail), or pass `--model`. The old routing aliases `pro` and `auto` are still accepted, but both select `Gemini 3.1 Pro (High)`. Write actions run with `--dangerously-skip-permissions`; `review` omits it and runs against a staged copy of the tree. Codex and Gemini fallback routes are CLI-based and reason-coded; they must not silently switch to API-key command adapters unless policy explicitly selects `executor=command`. Future Gemini API adapter work is a separate roadmap decision if the CLI route stops meeting the contract.

Pi Agent is the preferred simple bounded lane runner when the phase-loop policy
selects `executor=pi`. It launches `pi-agent-watch` with a context file, so that
wrapper must be on `PATH` as well as `pi`. The wrapper, `phase-loop-pi/**` and
`pi-config/**` are not published in this repository. It supports low/medium/high
effort mapping, and fails closed for unsupported effort or tool-policy requests
unless the phase policy explicitly provides fallback behavior.

OpenCode is live-supported with explicit permission posture and model provenance recorded in launch metadata. Use it for bounded child work only when the phase policy allows that executor.

Grok is a launchable executor (`--executor grok`) with registry status `proof_gated`. It runs headless `grok -p` with a context file and defaults to `grok-4.7`. Write actions auto-approve; `review` is limited to read-only tools. There is no Grok workflow skill pack.

The generic command adapter is experimental. It is context-file only, opt-in, and must not pretend arbitrary subprocesses support the same model, effort, auth, or closeout semantics as first-class harnesses.

## Provider rotation examples

Use Codex for the normal bounded path:

```bash
# Omit --no-push to commit and push verified work.
# --max-phases counts dispatched actions; add --full-phase to count whole phases.
phase-loop run --repo <repo> --roadmap <roadmap> --executor codex --max-phases 1 --no-push
```

Use the Gemini executor, which launches the Antigravity CLI (`agy`):

```bash
phase-loop run --repo <repo> --roadmap <roadmap> --executor gemini --max-phases 1 --closeout-mode manual
```

Use OpenCode for an explicitly allowed phase:

```bash
phase-loop run --repo <repo> --roadmap <roadmap> --executor opencode --max-phases 1 --closeout-mode commit
```

Use Claude Code only with the current proof-blocked closeout posture:

```bash
# With PHASE_LOOP_CLAUDE_ROUTE unset the route is `channel`, which needs a running
# loopback sidecar and PHASE_LOOP_CHANNEL_SESSION_ID. `agent_view` starts a background
# session: trust the workspace in Claude first, and add --bypass-approvals for
# unattended runs. `print` runs billing-sensitive `claude -p`. In CI, name a route.
PHASE_LOOP_CLAUDE_ROUTE=agent_view phase-loop run --repo <repo> --roadmap <roadmap> --executor claude --max-phases 1 --closeout-mode manual
```

Use a generic command adapter only when the roadmap or phase plan names the wrapper and owned files:

```bash
phase-loop run --repo <repo> --roadmap <roadmap> --executor command --command-name <name> --command-template '<wrapper> {context_file}' --max-phases 1 --closeout-mode manual
```

## Metrics and provenance

Every launched work unit records selected harness, model, effort, profile source, policy source, override reason, fallback status, fallback reason, duration, and blocker class in `.phase-loop/metrics.jsonl` and run launch metadata. The metrics prove what was attempted; they do not expose prompts, secrets, OAuth material, command stdout that may contain credentials, or raw provider payloads.

During MIGRATELOOP, review `.phase-loop/metrics.jsonl` before provider
rotation or scheduler promotion. Serialized lane scheduling may compare
executor outcomes, but a clean metric row never authorizes a push. The closeout
mode decides that: it defaults to `push` for `run` and `resume`, and `--no-push`
or `--closeout-mode manual` withholds it.

## Dispatch Hints

`Dispatch Hints` remain valid when no richer execution policy is present. They may select allowed executors and required capabilities, but they do not authorize unmanaged parallel write targets, dangerous fallback credentials, or silent provider fallback.

`Execution Policy` lines accept `executor`, `model`, `effort`, `work-unit`,
`unsupported` (`block`, `fallback` or `inherit_default`), `fallback`,
`inherit-default` and `reason`. Supported
selectors are `work-unit defaults`, `roadmap`, `plan`, `execute`, `repair`,
`review`, `maintain-skills`, and lane selectors such as `SL-2`; reducer and
verification work uses lane selectors with `work-unit=phase_reducer` or
`work-unit=phase_verify`. Selectors such as `reduce` and `verify` remain
invalid, and policy precedence stays CLI/operator override, phase-plan policy,
roadmap policy, the shipped model policy, then registry defaults. A silent downgrade
or silent provider fallback is forbidden without explicit policy support.

Policy examples must preserve standalone dotfiles workflows and keep
governed-pipeline closeout ingest, Portal projection, and Greenfield metadata-only authority refs as mediated boundaries, not direct dotfiles write targets. Executor policy never authorizes inferred writes to `.pipeline/**`,
governed-pipeline specs, Portal contracts, Greenfield authority files, provider
payloads, credentials, raw evidence, or legacy `.codex/phase-loop/` state.

DFTRUTHSOAK reducer and verification work use lane selectors with
`work-unit=phase_verify`; execution policy still carries only the fields
listed under Dispatch Hints above. The final truth soak may report standalone closeout, pipeline-required
closeout, stale-input blockers, source-truth advisory hints, bridge fixtures,
and downstream mirror refs, but governed-pipeline remains the canonical
authority for refresh, replan, preflight block, Portal projection, and
Greenfield metadata-only authority decisions.

DFPROMPTSYNC freezes the prompt-safe field map in
`docs/phase-loop/dfpromptsync-contract-map.md` and the readiness receipt in
`docs/phase-loop/dfpromptsync-readiness.md`. Those two files, and the `dfparsoak-*`
files cited below, are in the dotfiles repository and are not published here.
Execution policy examples should
preserve machine-verified disjoint lanes, scheduler-owned worktree assignments,
Claude Code CLI exception wording, and CLI-based reason-coded Codex/Gemini
fallback without introducing API-key fallback or prompt-only containment
claims.

## V9 boundary

Runner-owned lane scheduling has shipped. `phase-loop run` defaults to `--lane-scheduler concurrent` with at most four lanes; `--lane-scheduler off` or `--max-parallel-lanes 1` runs the phase as one unit. See `docs/phase-loop/lane-scheduler.md`.

## DFPARSOAK Integrated Soak

DFPARSOAK policy examples use `docs/phase-loop/dfparsoak-receipt.md` and
`docs/phase-loop/dfparsoak-runbook.md` for final integrated soak evidence
instead of older downstream plan examples. The receipt preserves Pi default,
Claude Code CLI exception, Codex CLI fallback, and Gemini CLI fallback metadata
without introducing API-key fallback or prompt-only containment claims.
