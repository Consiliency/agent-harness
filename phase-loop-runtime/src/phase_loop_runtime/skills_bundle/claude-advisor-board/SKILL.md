---
name: claude-advisor-board
description: Run a customizable cross-vendor advisor board (formerly advisor-panel; that name remains a working alias) through the agent-harness runtime primitive when a high-stakes change needs independent review evidence.
---

# Advisor Board

Use this skill when a plan, implementation diff, release closeout, or other high-stakes artifact needs an independent cross-vendor review board. This skill was formerly named `advisor-panel`; that name still resolves as an alias, so existing instructions that say "advisor-panel" keep working.

## Source Of Truth

The advisor-board (formerly advisor-panel) implementation is owned by `agent-harness`:

- Runtime primitive: `phase_loop_runtime.panel_invoker`
- Board model: `phase_loop_runtime.advisor_board` (seats, boards, resolver, validation)
- Entry points (runnable default): `advisor_board.composition.compose_review_board` + `panel_invoker.invoke_board`, exposed as the `phase-loop advisor-board <artifact>` CLI. The governed plan, pre-merge and train gates dispatch through `invoke_board` too (`governed_review.governed_board_gate`), and use `available_panel_legs` only to see which CLIs are present. The legacy `invoke_panel`/`invoke_panel_request` stay for explicit three-leg callers (unchanged, byte-identical golden).
- Governed workflow integration: phase-loop governed review/pre-merge paths

Do not call dotfiles advisor-panel scripts, copy provider-specific shell scripts, or introduce a separate implementation in the skill body. The skill is a thin operator guide over the runtime primitive.

## Boards & Availability-Aware Composition

Named boards live in `phase_loop_runtime.advisor_board.presets`; the default review board is `code-review`, a 4-vendor cross-vendor panel: Claude Opus 5.6 (`claude-opus-5-6`), Grok 4.7 (`grok-4.7`), GPT-6.3 Astra (`gpt-6.3-astra`; `gpt-6.2-astra` and `gpt-6-astra` stay accepted as explicit ids), and Gemini 4 NEON (`gemini-4-neon`, rendered `gemini-4-neon-high`; Gemini 4 Argon (`gemini-4-argon`) and `gemini-3.8-flash` stay accepted as explicit ids). Each seat uses its declared effort and a distinct review lens (correctness / adversarial / red-team / alternative-approach).

Opus 5.6 can invent details or recommend work beyond the brief. When delegating or supervising, verify critical claims against the source, a reproducible test, or primary evidence. Tie each requested change to an agreed requirement or a demonstrated defect. Keep optional improvements separate from blockers.

`PHASE_LOOP_GEMINI_MODEL=gemini-4-argon` selects a registered canonical base model for unpinned local agy executor/class defaults and the agy seat of composed boards. Do not append an effort suffix: existing action and seat effort remains in force. Explicit task model pins and configured board seats win; other providers, subscription auth and sandbox admission are unchanged. Invalid preferences fail without model fallback; `gemini-4-carbon` is review-only, so executor and class defaults refuse it (`gemini_preference_review_only`). Unset the variable to restore shipped role defaults; exact capture and boards from your own board file retain their declared seats, while built-in presets loaded through `load_boards` take the preference.

Composition is AVAILABILITY-AWARE (`composition.compose_review_board`): it targets 4 independent reviewers (hard floor 3) and NEVER collapses to 1–2 when vendors are down. Each vendor that is both present on PATH AND authenticated gets one lens-distinct seat first; the remaining seats are BACKFILLED onto the available (up + authed) vendors with DIFFERENT lenses. So, without a landing tier, 2 vendors up still yields a full 4-seat board, and 1 vendor up yields 4 distinct-lens seats on that vendor. Landing tiers differ: `plan` and `production_code` refuse a backfilled board before launch (`review_board_policy_mismatch`), and `tests_only` and `docs_only` seat exactly one reviewer, the first eligible of Harness, Codex, Grok and Gemini. The `default`/premerge board uses the same four model defaults; only the explicit legacy `invoke_panel` API retains its three-leg shape.

When a president is required, the availability ladder is Fable (the Anthropic seat alias — `claude-opus-5-6` by default; `claude-opus-5-5` and `claude-fable-5-1` remain available explicitly), then Sol (the GPT seat alias, not the Sol product — `gpt-6.3-astra` by default; `gpt-6.2-astra` and `gpt-6-astra` stay accepted as explicit ids, and `gpt-5.6-sol` as an explicit legacy id), then Grok 4.7, then Gemini 4 NEON. This is the built-in order; `[president] ladder` in the user board file, or in `.agent-harness/advisor-boards.toml` on the repository's main branch, replaces it. Advance only on a typed `president_unavailable` result; disagreement or a blocking ruling never triggers fallback.

## Three Ways To Feed Material

There are THREE DISTINCT ways to give the panel material. The agent-harness#114 fix names them accurately: `artifact_ref` and `brief_ref` are Read-file-and-stage conveniences, while `context_refs` is the true by-reference mode.

- **Inline** (`artifact="..."`) — small material passed as a string, written verbatim into `review-bundle.md`. A large inline artifact logs a steering warning.
- **Read-file-and-stage** (`artifact_ref="path/to/bundle.md"`, or a list) — the runtime READS the local file(s) off disk and stages their bytes into `review-bundle.md` (a single path verbatim; multiple paths under per-file headers). This keeps YOUR context lean, but the file CONTENTS still land in the staged bundle every leg reads. Use it when you WANT the legs to read the material verbatim. `artifact_ref` wins over `artifact` if both are given.
- `brief_ref="path/to/brief.md"` — a Read-file-and-stage path for a large review brief; staged as `review-instructions.md`. Omit it to use the built-in review/advisory brief.
- **TRUE by-reference** (`context_refs=["path/to/large.pdf", ...]`, agent-harness#114) — the runtime stages ONLY a path + metadata manifest (path, size, sha256, MIME/extension, and PDF page count when cheap) plus an instruction telling each leg to OPEN the files with its own local tools. Raw file contents are not read into the bundle or prompt by this runtime path. Use it for LARGE or PRIVATE local material when the selected provider/backing can access the same local file path. A missing/unreadable path fails CLOSED naming the path, unless you pass `context_refs_soft_warn=True` (logs a warning and emits a `MISSING` or `UNREADABLE` manifest entry). Pathnames and hashes can disclose sensitive metadata, and a leg may disclose file contents after it intentionally inspects a referenced file unless an output policy forbids disclosure.

## Review-seat isolation

Every brokered review seat (`claude`, `codex`, `gemini`, `grok`) runs in a registered seat jail, or
does not run. Brokered Codex reviews use the registered jail profile (OD-4,
agent-harness#1916), with `--sandbox danger-full-access` inside that boundary.
The parent validates CLI shape and subscription credentials before delivery,
and requires evidence of a completed turn and a successful command before
counting the leg. There is no unconfined review-seat fallback. The seat mode
line and typed refusal are authoritative; do not bypass a refusal by launching
a CLI yourself. See `seat_profile_codex.py`, `seat_codex_evidence.py`, and
`panel_invoker._exec_jailed_codex_leg` in the runtime.

## Bounding A Slow Leg

**Explicit no-deadline instructions MUST select and preflight
`monitoring_policy="heartbeat_only"` on `invoke_board`, or
`--monitoring-policy heartbeat_only` on the CLI.** Omitting
`timeouts_by_leg` still imposes a hard backstop. Do not substitute giant
timeouts, bypass the broker, or silently replace reviewers.

Heartbeat-only supports brokered subscription `claude` TUI (and print), `codex` and `grok`
on Linux. The gemini/agy route requires the qualified executable digest and sealed
memfd/pidfd support in the running Python/kernel. Check `hasattr(os, 'memfd_create')` in the active interpreter; the capability requires that support even on Linux. It uses the CLI's literal
`--print-timeout 0`, one attempt and a private namespace-owned HOME. See
`docs/advisor-board-capabilities-card.md` for the measured image and limitations.
API/gateway, capture, research, native host fill and legacy `invoke_panel` remain
unsupported. The CLI preserves its requested four-vendor membership and refuses
the whole board before auth when the required capability is missing or changed;
never drop a seat or backfill a reviewer to satisfy heartbeat-only.
No automatic retries or model/silence deadlines apply. Silence or flat CPU is
`progress_unobserved`, never remote-health proof. Explicit cancellation,
native failure/completion, and owner loss still end an operation and require
cleanup. Admission remains finite and single-use.

**The following timeout/retry instructions describe bounded mode only.**
The retry algebra below describes the legacy non-jailed print/TUI paths.
Every current jailed seat launches once (`_exec_jailed_codex_leg`, `_exec_jailed_claude_leg`,
`_exec_jailed_gemini_leg`, `_exec_jailed_grok_leg`); none performs that soft-empty retry, and
the jailed `agy` launch passes `--print-timeout 0`, so the third clock below does not apply to it. Do not use the legacy retry budget
to predict a jailed leg's attempt count. Timeout and liveness results are still
failures, never successful review evidence.

Legs fan out concurrently, so panel wall-clock ≈ max(leg), not sum. Each leg's default
timeout is INPUT-SCALED (~600s floor + ~12s/KB) and then raised to a ~1800s backstop.

**Liveness is heartbeat-based, not clock-based.** A leg is reclaimed when its heartbeat goes
EXTINCT — no new stdout/stderr byte AND no process-group CPU advance for 180s — not when a
timer expires. Print-mode legs (codex/gemini/grok) heartbeat on any new stdout OR stderr byte
(different CLIs stream on different channels — some to stderr, some to stdout — so both
are watched); advancing
process-group CPU is a secondary signal that can only EXTEND a leg's life, never kill it. The
TUI route heartbeats on genuine reviewer progress — novel transcript/output growth — and
reports a TUI stall marker carrying the age of the last progress, so cosmetic animation and
idle CPU do not keep a wedged leg alive. The jailed `claude` seat differs in bounded mode: its
silence limit is 180s plus 1s per 512 bytes of prompt and bundle (at least 15s below the
deadline), and a repainting spinner holds that limit off for up to 20 minutes after submit.

The wall-clock deadline is a rarely-hit BACKSTOP. Reliable stall detection is exactly what
makes that generous backstop safe.

**`timeouts_by_leg` is a HARD DEADLINE, not a stall threshold.** Passing an explicit value
REPLACES the backstop with your number for that leg, and it fires even while the leg is making
healthy progress: `{"gemini": 300}` kills an attempt at 300s whether or not it is still streaming.
On the print routes it is a deadline **per ATTEMPT on the print routes, not a leg-wide ceiling**;
the routes differ, and the numbers below are derived from the runtime's retry guards:

- **`codex` seat (print route):** a soft-empty first attempt that failed fast (elapsed under 0.5 × T) is retried
  once with a fresh deadline and a fresh liveness clock — worst case just under **1.5 × T**.
- **`gemini` and `grok` seats (print route):** the same retry, but "fast" is elapsed under 0.5 × (T + 60 s), so the
  worst case is **1.5 × T + 30 s** (1.6 × at T = 300; approaching 2 × as T falls toward 60).
- **`claude` seat (TUI route):** ONE backstop for the whole leg — a retry gets only the **remainder of T**,
  so there T is the leg-wide ceiling.
- **`gemini` seat, a THIRD clock:** the runtime also passes the leg's `timeout_s` to
  `agy --print-timeout` — agy's own internal wait budget. By default that is the **input-scaled
  default, NOT the raised ~1800 s backstop**, so a healthy attempt on that seat can end at ~600 s (+12 s/KB)
  with a "timeout waiting for response" marker before either heartbeat extinction or the process
  deadline; the runtime reads that marker as a transient stall. An explicit `timeouts_by_leg` value
  sets both agy's budget and the process deadline to T. When diagnosing that seat, this is the
  third cause to rule out.

These figures are retry algebra, not absolute wall-clock ceilings. When a deadline fires the
leg's process group is sent SIGTERM and given 5 s to exit, then SIGKILL after another 5 s — add
~10 s of teardown to every figure above — and a process that ignores signals can hold its slot
past any stated maximum. If policy needs a leg-wide ceiling on a print-route leg, the runtime does
not provide one today — size the value for the worst case above, plus teardown, and record that in
the policy.

- **Default: omit it.** Heartbeat extinction already reclaims dead legs, normally long before
  any deadline is reached.
- **Use it only** when policy requires an absolute ceiling on an actively-progressing leg.
- **Do not reach for it because you saw a leg stall.** Stalls are already handled, and a value
  shorter than the real work converts a recoverable stall into a guaranteed kill: the leg's
  process group is terminated and it is reported as a timeout result, verdict unwritten.

When a leg does end early, distinguish the two causes before diagnosing: heartbeat extinction
(a `[leg-liveness]` stall marker, or a TUI stall marker with `last_progress_age_s`) means the
leg went silent; a hard-deadline expiry means a wall-clock ceiling fired — your override if you
set one, otherwise the ~1800s backstop — so an expiry alone does not prove an override was
passed. They are not the same failure and are not retried on the same basis.

On the legacy non-jailed paths, a transient CLI stall (an empty turn or a "timeout waiting for
response" marker) is retried once, but only when it fails FAST, so a retry can never double a slow
leg's wall-clock. A jailed review seat is never retried automatically.

## Use

### Optional governed research

`ResearchPolicy(enabled=True)` on a board does not run today: `invoke_board` refuses the
whole board before launch (`harden_review_research_route_refused`, or
`harden_advisory_execution_refused` for an advisory-mode board). Put current external
evidence in the review bundle instead. The rest of this section is the contract of that
unavailable route. The runtime requires the exact published `pmcp==1.20.0`
`scoped_advisor_audit.v1` capability, creates unique per-seat locks/audits, and
exposes only PMCP health/catalog/describe/invoke backed by Firecrawl and Bright
Data research tools. It disables Codex native web search/apps, derives success
from the completed correlated audit rather than model prose, and emits only
privacy-safe tool IDs, statuses, source hashes, and digests. Harness still runs
only through the subscription-proven Harness CLI adapter on non-native hosts—never an API, SDK,
direct HTTP call, or gateway backing; under Claude Code the seat defers to the
driving session's native fill instead (see Seat Routing below). Gemini/agy, Grok, Omnigent, native-host,
and custom-spawn research seats fail closed as
`research_profile_unenforceable`.

## Seat Routing: Native Subagent For The Host's Own Vendor

Routing keys on the harness-nativeness of a seat's VENDOR, never on model tier (maintainer
rule, recorded on agent-harness#396 / agent-harness#525 and restated on agent-harness#924). A
harness with a native subagent capability fills the seat of its OWN vendor with that subagent;
every other seat runs through that vendor's non-native CLI, and the Anthropic seat on any host
other than Claude Code runs through the subscription-proven Harness CLI adapter. No cell admits an API key, SDK, direct HTTP call,
gateway backing or alternate endpoint; a native fill is data handed back to the runtime and counts
only once its verdict is bound (EC-REVIEWTRUTH-14).

| host ↓ / seat vendor → | Anthropic (`claude-opus-5-6` / Fable) | OpenAI (`gpt-6.3-astra`) | Google (`gemini-4-neon`) | xAI (`grok-4.7`) |
|---|---|---|---|---|
| Claude Code | native sub-agent (emit → fill → invoke) | `codex` CLI | `agy` CLI | `grok` CLI |
| `codex` | CLI adapter (jailed print by default, experimental and unqualified; TUI opt-in) | native `codex` subagent | `agy` CLI | `grok` CLI |
| `agy` (Antigravity) | CLI adapter | `codex` CLI | native, where the CLI offers subagents | `grok` CLI |
| `opencode` | CLI adapter | `codex` CLI | `agy` CLI | `grok` CLI |
| standalone runner | CLI adapter | `codex` CLI | `agy` CLI | `grok` CLI |

**Implemented today: only the Claude Code → Anthropic cell** (agent-harness#921). The runtime
detects no other host, so under `codex`, `agy` or `opencode` the host's own vendor seat is still
launched as a CLI subprocess; the remaining cells are tracked on agent-harness#924. On this host: fill the Anthropic seat natively with the protocol below; the OpenAI, Google and xAI seats run through their CLIs, launched by the runtime.

**Fable and Opus seats: the adapter drives them on non-native hosts; under Claude Code YOU fill them natively (REVIEWTRUTH early slice, EC-REVIEWTRUTH-14, agent-harness#396).**
On a non-native host the runtime requires the homebrew backing and the subscription-proven Harness CLI adapter
(Amended 2026-10-08 by the agent-harness#1391 `<harness> -p` ruling:
a review seat runs in its jail on the experimental and unqualified jailed print transport by default, and `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui` selects the self-PTY TUI; the non-jailed routes (`--advisory` runs and the president) default to `<harness> -p --output-format stream-json` on in-band-proven subscription OAuth — `system/init.apiKeySource == "none"`, never `--bare` — with `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui` as the fallback; non-jailed print failures are `<harness>_print_subscription_unproven`, `<harness>_print_auth_drift` and `<harness>_print_stalled`.)
and rejects alternate backings before gateway access; it launches the exact requested model only after a metadata-only probe proves a logged-in first-party subscription, scrubs tokens, API helpers, custom request headers, alternate endpoints and cloud-provider selectors, and isolates user/project/local settings.
Never add an API/SDK/direct-HTTP fallback.
Inside Claude Code the runtime defers every <harness> seat that is not backing-refused (`tui_backing_required` stays a refusal) as `UNAVAILABLE/under_claude_code` carrying a `NativeAgentLegRequest`, and the driving session fills it with a native sub-agent under the read-only review posture in force — the fill is DATA handed back, never a launch, and it counts only once its verdict is bound to the exact staged artifact, resolved brief, board composition and seat.

Today's TUI adapter has no typed classifier-refusal capability. Refusal-looking transcript text remains degraded/error evidence and cannot trigger fallback. A future typed adapter may allow one Opus TUI retry only for independently attested defensive-security work, then fails closed on a second refusal.

1. Prefer the repo's governed phase-loop path when reviewing phase execution or pre-merge work.
2. For a standalone smoke or diagnostic, run `phase-loop advisor-board <artifact> --landing-tier <tier>` on a Linux host, from inside the git repository under review (or, in-process, compose with `compose_review_board` and pass the material's path via `artifact_ref` and the tier via `landing_tier` to `phase_loop_runtime.panel_invoker.invoke_board`). Without a tier the board is refused as `review_landing_tier_required` when the repository's main branch records the v10-GOVLEAN authority switch (agent-harness does), or when there is no main branch to read. `plan` and `production_code` need all four default vendors and a president ruling (in-process, pass `president_invoke`); `tests_only` and `docs_only` run one reviewer and no president. For a standalone document, use `--advisory` instead of a tier; it works inside or outside a git repository, and that run is non-gating.
3. Require every leg to end with `AGREE`, `PARTIALLY AGREE`, or `DISAGREE`.
4. Treat `EMPTY`, `TIMEOUT`, `ERROR`, `DEGRADED`, and `UNAVAILABLE` as structured evidence, not successful reviews.
5. Keep provider API keys and custom authorization headers out of the environment; the runtime strips known API-key variables and request-header overrides and uses local subscription CLIs.
6. Bound a review→fix→re-review loop before round one (`docs/agent-phase-convergence.md`, "Bound the review loop"):
   - **Delta review.** After a fix, re-run the seats that dissented (`DISAGREE`, `PARTIALLY AGREE`, or any blocking finding) against the delta since the round they dissented on, and record that delta's base and head. A seat's standing verdict is the usable verdict from its most recent run; a run that ends `EMPTY`, `TIMEOUT`, `ERROR`, `DEGRADED`, or `UNAVAILABLE` leaves no standing verdict, and that seat is re-run until it has one — never carried. A seat is carried forward, marked `(carried)`, only when its standing verdict is `AGREE`; the loop has converged when every seat's standing verdict is `AGREE`, fresh or carried. Where a gate requires an exact-head unanimous board (the runtime's mandatory LEGIBLE implementation board), that board runs once on the final head after the loop converges; delta review governs the fix rounds before it.
   - **No cancel-on-first-blocker.** Let every seat finish the round (a leg that reaches its bound has finished, with that status); collect all findings, then fix once.
   - **Blocking findings cite what they break.** Give every seat the outcome line. A finding blocks only when it names the `EC-<ALIAS>-<N>` it claims is violated; for a change with no roadmap goal, the acceptance criteria or contract the change itself declares; or an existing invariant, published guarantee, or test the change regresses. A finding that names none of these is a suggestion and cannot become the round's new goal — and a defect is never dismissed because the goal it breaks was not written as a roadmap ID.
   - **Round cap → descope.** Write the cap into the PR body before round one (three is usual). When it trips: fix input-binding defects, carry findings that pin the change's own outputs to a follow-up, and descope the class the loop kept re-litigating — remove the scope that carries it from the change, leave its goal unclaimed and carried, and record the removal as an exception. Descope never means merging with a blocking finding waived; a blocker that survives the cap and cannot be removed with its scope halts the change for the operator. When each fix adds a new falsifiable number, cut the number and keep the rule.
## Standalone Smoke Shape

```python
from phase_loop_runtime.advisor_board.composition import compose_review_board
from phase_loop_runtime.panel_invoker import invoke_board

# compose_review_board seats only vendors that are BOTH on PATH and authenticated.
# docs_only/tests_only seat one reviewer and need no president. plan/production_code need
# the full four-vendor board (compose without a tier) and a president_invoke.
board = compose_review_board(landing_tier="docs_only")
result = invoke_board(board, "", artifact_ref="path/to/bundle.md", landing_tier="docs_only")
for leg in result.legs:
    print(leg.seat_key, leg.status)
```

Under Claude Code the default Harness seat reports `UNAVAILABLE` with `detail="under_claude_code"` AND a native-fill request. Fill it with the emit → fill → invoke protocol (no re-spend, no mailbox):

1. `phase-loop advisor-board <artifact> --emit-native-request [--native-fill-dir <dir>] --json` — composes the board, stages `native-fill/<request_id>/{request.json,artifact.md,instructions.md}` and returns without spending a seat. By default this is outside the reviewed repository, under `${XDG_STATE_HOME:-~/.local/state}/phase-loop/advisor-board/`; the parent directory of the JSON's `request_path` is `<fill-dir>` below. Keep `--native-fill-dir` outside the reviewed repository too, so that your review does not end up in the tree that the other reviewers read. If you use `--landing-tier`, pass the same tier here and in step 3.
2. Spawn a native sub-agent (the Agent tool, `model: "opus"` or the seat's model) with `instructions.md` as its brief and `artifact.md` as the material; it must end with `AGREE` / `PARTIALLY AGREE` / `DISAGREE` on the LAST non-empty line. Write its review to `<fill-dir>/review.md` (the file named by `request.json`'s `review_file`).
3. `phase-loop advisor-board <artifact> --native-leg claude=<fill-dir> --json` — preflights the fill (duplicate, ineligible seat, artifact/brief digest, composition drift → typed refusal, zero launches), runs the other seats once, binds the fill before the president rules, and counts it as usable only when its last non-empty line is a conforming verdict. Under `plan` or `production_code` the president's Fable rung is deferred to you as well; resume it with `--native-president <FILL.json>`.

The same protocol drives `phase-loop run-train --governed --review-only --emit-native-request` / `--native-leg claude=<dir>` (the request lands under `<ledger-dir>/native-fill/`; a train that moved between the two commands is refused as `native_fill_stale_request`). This is not authorization to bypass the auth boundary on a non-native host, where the Harness CLI adapter remains the route.
