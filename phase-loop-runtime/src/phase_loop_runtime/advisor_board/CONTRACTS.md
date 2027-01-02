# Advisor Board — Frozen Contracts (Phase 1 ABDFREEZE)

Interface-freeze for the model-first, multi-harness Advisor Board
(`specs/phase-plans-v5.md`). The ABDFREEZE sections were **additive and
behavior-neutral** when Phase 1 landed: no running path changed, `panel_invoker` was untouched,
and the `default` board reproduced the then 3-leg panel byte-for-byte (the `default` board is now four-vendor;
see IF-0-ABDFREEZE-4). Downstream phases (ABDREG,
ABDRESOLVE, ABDHOME) code against these interfaces so the fan-out integrates
without a big-bang.

Where a contract must reproduce today's behavior, the anchor line in
`phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py` is cited and the
equivalence is proven by a test (not asserted in prose).

## IF-0-ABDFREEZE-1 — Seat + Board schema (model-first) · `schema.py`, `harness_mapping.py`

- **`Seat{model, effort, harness?, lens?, auth?, backing?, host_leg?}`** — a seat
  is a cognition; the harness is a defaulted-but-overridable execution *lane*, not
  the primary key. `effort` is a canonical level in `EFFORT_LEVELS =
  (low, medium, high, max)`. Frozen dataclass with fail-closed validation.
- **`Board{name, purpose, seats:(Seat, ...), allow_api_key_fallback=false,
  research_policy=ResearchPolicy()}`** —
  named, purpose-tagged, open-ended seat list; rejects api-key seats unless the
  board opts in.
- **Config format + location** — `$XDG_CONFIG_HOME/agent-harness/advisor-boards.toml`
  (`board_config_path()`); shape frozen by `fixtures/advisor-boards.example.toml`.
  The loader is ABDREG.
- **Per-harness model/effort mapping** — `render_seat_invocation(harness, model,
  effort) -> SeatInvocation`. Freezes how `seat.effort` reaches each CLI, incl.
  the **agy/gemini leg where effort is embedded in the model-name string**
  (`render_gemini_model` in `harness_mapping.py`). Built-in homebrew lanes
  (`claude`, `codex`, `gemini`, `grok`) are concrete; breadth lanes raise
  `EffortMappingError` until ABDREG/ABDHOME/ABDOMNI. Default round-trip
  (proven): claude→`--effort high`, codex→`-c model_reasoning_effort=high`,
  Gemini NEON→`gemini-4-neon-high`, grok→`--reasoning-effort high`; explicit
  legacy Pro display names remain compatible.
- **Seat identity for result re-keying** — `Seat.seat_key` is a stable LABEL over
  every distinguishing field (lane, model, effort, lens), so lens-only-different
  seats get distinct keys. It is not a guaranteed-unique id — a board may hold two
  byte-identical seats — so ABDRESOLVE keys results by **seat position** and uses
  `seat_key` only as the label.
- **Host-leg identity** — `Seat.host_leg` marker + `identify_host_leg(board,
  HostContext)`. A seat is the native in-process host leg only when the board runs
  *inside* that harness (`HostContext.host_harness`). The standalone runner
  (`host_harness=None`) has no host leg — every leg is a subprocess, exactly as
  today.
- **Host×seat routing rule (maintainer; agent-harness#396 / agent-harness#525 / agent-harness#924)** — a harness
  fills the seat of its OWN vendor with its native subagent; every other seat runs through
  that vendor's CLI lane, and the Anthropic seat on any host other than Claude Code runs
  through the subscription CLI adapter (`_run_claude_print_session` by default,
  `_run_claude_tui_session` when `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui`; amended 2026-10-08,
  see the 2026-10-08 `claude -p` ruling (`plans/decision-claude-print-subscription-route-20261008.md`, agent-harness#1391)). Routing keys on the vendor's harness-nativeness, never on
  model tier. Implemented today only for the Claude Code → Anthropic cell
  (`under_claude_code` + `NativeAgentLegRequest`, the emit → fill → invoke protocol);
  no production caller constructs a `HostContext` yet, so the host leg above is
  identified only when a caller passes one, and the remaining cells are tracked on
  agent-harness#924.
- **Seat → vendor-family projection** — `vendor_family(model, harness)` /
  `seat_vendor_family(seat)`, model-first with a harness-lane fallback.
  `governed_review.author_vendor_for_model` delegates to it. Two same-vendor seats on different harnesses
  (`gpt-6-astra` on `codex` and on `opencode`) project to the same family, so the
  governed reviewer≠author disjointness survives model-first. ABDHOME rewires the
  governed gates onto *this* canonical function (not a copy).

## IF-0-ABDFREEZE-2 — Registry interfaces + shared fixtures · `registries.py`, `fixtures.py`

- **Interfaces (Protocols):** `HarnessRegistry`, `ModelRegistry`,
  `CompatibilityMatrix` with `is_valid(model, harness) -> (bool,
  AuthAvailability)` and `default_lane(model) -> str`.
- **Frozen return types:** `HarnessSpec`, `ModelSpec`, `AuthAvailability`
  (concrete, so no-silent-key is testable), `MatrixVerdict` alias.
- **Stubs:** `Stub{Harness,Model}Registry`, `StubCompatibilityMatrix` — raise
  `NotImplementedError`; no six-harness data (that is ABDREG).
- **Shared canonical fixtures** (the anti-divergence keystone ABDREG populates
  *from* and ABDRESOLVE/ABDHOME test *against*): `DEFAULT_BOARD`, `DEFAULT_SEATS`,
  `CANONICAL_LEG_ORDER`, `CANONICAL_VALID_PAIRS`, `CANONICAL_INVALID_PAIRS`,
  `TWO_SAME_VENDOR_BOARD`.

## IF-0-ABDFREEZE-3 — Provider-backing selector + auth enforcement · `backing.py`

- **Backing selector** — `select_backing(seat, *, gateway_available=True) ->
  BackingDecision`. Per-seat `homebrew | omnigent`; an `omnigent` seat with no
  gateway degrades **skip-with-warning** (fail-closed — never a silent homebrew
  breadth fallback). Production review boards are narrower: `invoke_board` refuses the
  whole board when a seat is `omnigent` or api-key
  (`harden_review_unsupported_route_refused`) or, without a prepared review authorization,
  when a gateway is supplied (`harden_review_gateway_route_refused`).
- **Auth = active env scrubbing** — `resolve_seat_env(seat, base_env, *,
  allow_api_key_fallback=False)`, freezing the `_subscription_env` pattern
  (`panel_invoker._subscription_env`): a subscription seat scrubs **every** vendor
  API-key var; an api-key seat (only behind the board opt-in) scrubs everything
  then injects **only the seat vendor's** key(s). Never silent — an api-key seat
  without the opt-in raises.
- **Claude Fable/Opus = subscription CLI adapter only (print default, TUI fallback)**
  (amended 2026-10-08 from "subscription TUI only"; see the 2026-10-08 `claude -p` ruling (`plans/decision-claude-print-subscription-route-20261008.md`, agent-harness#1391)) — the shared scrub additionally
  removes Anthropic tokens, alternate base URLs, credential-helper inputs, and
  Bedrock/Vertex/Foundry/Mantle/AWS-provider selectors. Run-isolated settings
  disable `apiKeyHelper`; before the exact-model launch the caller's environment
  must carry no credential of its own, the login the seat's credential is drawn
  from must show a first-party `claude.ai` subscription, and
  `claude auth status --json` inside the seat must report a logged-in first-party
  session on the token it was handed (one check for both routes,
  `_claude_subscription_auth_ok`; agent-harness#1444). The seat's own answer is
  never the proof of a subscription. The print route
  (`_run_claude_print_session`, `claude -p --output-format stream-json --no-session-persistence`, never `--bare`)
  additionally asserts `system/init.apiKeySource == "none"` in-band and fails as
  `claude_print_subscription_unproven` / `claude_print_auth_drift` / `claude_print_stalled`;
  the self-PTY route is the `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui` fallback, and any other route
  value fails as `panel_claude_route_invalid`; `sdk`, a named but not admitted transport
  (EC-REVIEWTRUTH-18), fails as `panel_claude_transport_not_admitted`. The
  homebrew backing is mandatory; alternate backings fail before gateway access.
  API-key fallback is forbidden on every host. Task/subagent fulfillment of the claude
  seat is forbidden on every host EXCEPT Claude Code, where the driving session fills the
  deferred seat natively and the fill counts only once bound (EC-REVIEWTRUTH-14,
  agent-harness#921) — the host×seat routing rule above.
- **`VENDOR_API_KEY_VARS`** — the flat `_API_KEY_VARS` tuple re-keyed by vendor
  family; its union equals today's tuple (proven). It is also the api-key INJECTION map.
  `scrub_subscription_env` additionally removes `SUBSCRIPTION_SCRUB_ONLY_VARS`
  (`XAI_API_KEY`, `GROK_CODE_XAI_API_KEY`; agent-harness#864): the api-key variables of the
  subscription-only grok harness, scrubbed but never injectable -- and
  `GROK_SUBSCRIPTION_BLOCKED_ENV_VARS`, grok's endpoint redirects.

## IF-0-ABDFREEZE-4 — Back-compat contract · `fixtures.py` + `tests/test_advisor_board_backcompat.py`

- The model-first `default` board (`DEFAULT_BOARD`) resolves four vendors in
  `DEFAULT_BOARD_VENDOR_ORDER`: Codex/Astra 6.3 (the `sol` seat), Gemini/NEON high,
  Claude/Opus 5.6, and
  Grok 4.7. The separate legacy `PANEL_LEGS` tuple and explicit `invoke_panel`
  API remain the frozen three-leg Codex/Gemini/Claude boundary.
- `advisor-panel` stays a working alias of `advisor-board` — the rename + alias is
  ABDRESOLVE; this contract only *states* the invariant.
- **Behavior-neutrality proof (at the Phase 1 landing):** `git diff` on `panel_invoker.py`
  was empty and the full existing suite was green (that change was purely additive).

## IF-0-ABDFREEZE-5 — Observability contract · `events.py`

- **Internal envelope** — `AdvisorBoardEvent` (our shape, `EVENT_SCHEMA_VERSION =
  advisor_board.event.v1`, kinds in `EVENT_KINDS`). NOT a guessed Omnigent schema.
- **launcher ≠ observability-plane** — a natively-launched leg *emits* into a
  forwarded stream; it is never relaunched through the gateway for observability.
- **Best-effort forwarding (never fails the native leg on sink `Exception`s; async decoupling via ABDOBS)** —
  `best_effort_forward(sink, event)` calls `sink.emit(event)` synchronously, catches
  `Exception`, and returns `False` on `None` or a caught `Exception` (non-`Exception`
  `BaseException` subclasses such as `KeyboardInterrupt` or `SystemExit` still
  propagate, and an arbitrary synchronous sink can still delay its caller). Non-blocking
  asynchronous queuing off the native leg's critical path is supplied by
  `AsyncForwardingSink` in ABDOBS (`observability.py`, below), which enqueues events for
  a daemon thread to deliver via `best_effort_forward`; `NullSink` keeps the default
  board a no-op. The mapping to a concrete sink (Omnigent v0.4.0 endpoint, or
  omniagent-plus ui-read-model/state-ledger) is deferred to ABDOBS — do not freeze
  against a guessed upstream schema.

## ABDOBS — Observability forwarding (Phase 6) · `observability.py`, `panel_invoker.invoke_board`

Builds the mapping ABDFREEZE-5 deferred. **Confirmed sink:** omniagent-plus's own
`state-ledger` / `ui-read-model` (we control it) — NOT an Omnigent HTTP ingestion
endpoint. v0.4.0's HTTP surface is launcher-centric and exposes **no** ingestion
endpoint for an externally-launched (native) session, so a native leg is
*observed*, never relaunched.

- **Envelope → sink mapping** — `map_event_to_runtime_event(event, *, session_id)`
  and `map_event_to_ledger_record(event, *, session_id)` project our
  `AdvisorBoardEvent` onto omniagent-plus's *own frozen* wire shapes:
  `runtime_event.v0.1` (`core-contracts/src/events.ts`) inside a
  `state_ledger_record.v0.1`, kind `runtime_event` (`core-contracts/src/state-ledger.ts`)
  — exactly what `AuditLedger.appendRuntimeEvent` (`state-ledger/src/audit-ledger.ts`)
  writes. **A board run projects to a session; each seat projects to a turn.** A
  per-run `sessionId` is minted (`new_session_id()` — never the board name);
  `turnId` derives from the seat's frozen `seat_key` label. `redaction` is
  `metadata_only` (never a raw key; `content_allowed` only for a text delta). A
  `seat.failed` payload conforms to the full `runtime_failure.v0.1` (`errors.ts`)
  — all of schema/category/retryable/actor/scope/message are required upstream.
  NB: the record-level `recordId` / `sequence` are meaningful only for the
  reference `JsonlLedgerWriter`; the real TS `AppendOnlyStore` ASSIGNS them on
  append (its `AppendRecordInput` has no `sequence`), so a real binding overrides
  them. The authoritative, per-session sequence is the `runtime_event` payload's.
- **Cross-language transport seam** — the ledger is TypeScript, the emit is
  Python, so the boundary is `LedgerWriter` (a Protocol a real omniagent-plus
  binding implements over IPC/HTTP/a shared file) + `JsonlLedgerWriter`, a
  reference transport appending the exact `state_ledger_record.v0.1` records the TS
  `AppendOnlyStore` ingests. We do **not** reimplement ledger internals
  (retention / replay / compaction stay TS-side). This is the integration seam.
- **Async / best-effort (never delays or fails the native leg)** —
  `AsyncForwardingSink.emit` does a NON-BLOCKING put and returns; a background
  daemon thread does the real (slow / failing) write via `best_effort_forward`.
  The never-**raise** guarantee is frozen in `events.py`; the never-**delay**
  guarantee is here (unbounded queue; a bounded queue drops on full). `BoardObserver`
  wraps construct+map+enqueue in a swallow-all, so even a bad kind / full queue
  never touches the leg. `flush()` / `close()` drain deterministically (tests /
  graceful shutdown only — never on the leg's critical path).
- **launcher ≠ observability-plane, in code** — every sink here is structurally
  emit-only (no `create_session` / `send_turn`), so the observability path
  *cannot* launch a leg. Combined with the frozen `enforce_native_host_leg`
  (which hard-raises on a gatewayed host leg), the native host leg is observed,
  never relaunched.
- **Per-workload boundary (documented + enforced)** — `WORKLOAD_BOARD` =
  native launch **+ optional forward** (this path); `WORKLOAD_PHASE_EXECUTION` =
  Omnigent-as-launcher (CS-2.2, out of scope here). `invoke_board(sink=...)` is
  the ONLY opt-in; `sink=None` builds no envelope (default board byte-neutral).
  `invoke_panel` takes no `sink`, so forwarding cannot affect the live default panel.
- **Key-file note (reviewers):** the phase plan lists
  `agent_runtime_provider.py`; the emit lands in `panel_invoker.invoke_board`
  instead, because the envelope's vocabulary is `board.*` / `seat.*` (with
  `seat_key` / `vendor_family` / `harness`) which only the board seam knows — the
  provider only knows sessions/turns and cannot populate it. `observability.py`
  maps our envelope onto the provider-mirrored `runtime_event.v0.1` shape, so the
  provider layer is still the wire target, just not the emit site.

## ABDPRESET — Board preset library + Fable review-path · `presets.py`, `panel_invoker.py`

The nine built-in presets (`presets.PRESETS`). Every preset self-validates against
the real matrix at `load_boards()` time (`tests/test_advisor_board_config.py`,
`tests/test_advisor_board_integration.py`).

- **Claude review seats default to Opus 5.6.** The `default`, `code-review`,
  `legal-review` and `legal-strategy-review` boards use `claude-opus-5-6`.
  Explicit `claude-opus-5-5` and `claude-fable-5-1` selections remain valid.
  The TUI, print and Agent-View routes read `panel_invoker.DEFAULT_LEG_MODELS["claude"]`.
  This also sets the `invoke_panel` default for `governed_review` and `governed_premerge`.
  The `default` board (`fixtures.DEFAULT_BOARD`) is
  byte-pinned to this `invoke_panel` panel on its three shared legs by the golden proof
  (`tests/test_advisor_board_golden.py`), which checks the fourth (Grok) seat
  separately; the sole sanctioned delta stays `seat_key`.
- **`default` and `code-review` are four-vendor frontier boards.** Gemini uses
  `gemini-4-neon` at `high` alongside Astra 6.3 (`gpt-6.3-astra`, the `sol` seat), Opus 5.6, and Grok 4.7
  (`gemini-4-argon`, the prior default, and `gemini-3.8-flash` stay accepted
  explicit seats; agy's `gemini-4-neon-xhigh` is not admitted);
  `code-review` preserves availability-aware backfill and distinct lenses.
- **President availability ladder.** Review findings go first to the `fable` seat
  (Opus 5.6 by default — the rung names the seat, not the model), then
  the `sol` seat (Astra 6.3 by default), Grok 4.7, and Gemini 4 NEON. Descent occurs only for a typed
  `president_unavailable` result, never because a president dissents. The ladder
  is EXECUTED (not merely declared) by every `requires_president` landing policy —
  see ABDPRES below.
- **Divergent-thinking boards keep Sonnet.** `brainstorm` / `doc-edit` /
  `legal-brainstorm` deliberately retain `claude-sonnet-5` — a diverse voice, a
  low-stakes copyedit, a cheap aggressive ideation seat — where it is the right tool.
- **Legal boards (`legal-review`, `legal-strategy-review`, `legal-brainstorm`)**
  encode the PRIMARY review lens per seat. `lens` / `purpose` are free-form strings
  (`schema.py`), so the legal lenses/purposes need no enum extension.
- **Catch-alls for unmodeled tasks (`general`, `solo`).** So the board library is not
  limited to the pre-modeled domains: `general` is the domain-agnostic top-tier PANEL
  (three frontier vendors — gpt-6.3-astra/adversarial, gemini-4-neon/alternative,
  claude-opus-5-6/completeness), and `solo` is the
  single-MEMBER form (one `claude-opus-5-6` seat) for a quick top-end opinion when a
  panel is overkill. A ONE-seat board validates + resolves like
  any other (bare/single seats are supported). Their purpose derives `advisory` mode,
  which production `invoke_board` refuses to execute (see ABDMODE).
  Both default to TOP-END models: an
  unanticipated task cannot be assumed low-stakes, so the safe default is frontier —
  dial down explicitly (a cheaper board) when a task is known-cheap. Their lenses
  (`adversarial`/`alternative`/`completeness`) and purpose (`general`) are free-form
  strings, so no enum extension.
- **Deep-seat FOLLOW-ON (documented, NOT built here).** The richer legal treatment —
  four lenses per seat, an apex-Opus (`claude-opus-5`) seat, a verify-round, and
  retrieval-grounded citation-verification — is a deliberate follow-on. The current
  legal boards ship the single-primary-lens-per-seat form; the deep-seat form layers
  onto the same seat/board schema (no schema change) when built.

## ABDPAR — Concurrent leg execution · `panel_invoker.invoke_board` / `invoke_panel`

`invoke_board` and `invoke_panel` fan their seats/legs out across a bounded
`ThreadPoolExecutor` (`_run_legs_ordered`), not a sequential loop — legs are blocking
subprocess I/O (the CLI wait releases the GIL), so wall-clock is `~max(leg)`, not
`sum(leg)`.

- **Parallel is the DEFAULT (opt-out, not opt-in).** Both entry points take a single
  `max_concurrency: int | None = None` knob, threaded through the governed gates
  (`governed_premerge_for_run` → `run_governed_premerge_loop` → `run_review_round` →
  `governed_board_gate`)
  so a caller CAN request sequential, while the default everywhere stays parallel:
  - `None` (default) → parallel, bounded by `min(len(seats), 8)`.
  - `1` → sequential (the opt-in escape hatch — debugging, a rate-limited / throttled
    provider, a constrained host).
  - `N` → cap concurrency at `N`.
  It is the SAME thread-pool path: `max_workers = max(1, min(max_concurrency or len(seats), 8))`,
  so `max_concurrency=1` degrades to one worker (strictly serial) with no separate
  sequential branch. `max_concurrency` is a keyword-only, default-valued additive
  extension to the frozen `invoke_panel` signature (back-compat, like `models` agent-harness#66).

Frozen invariants (concurrency is a **timing-only** change — never a leg's outcome;
the golden proves byte-identity):

- **Positional order** — futures are submitted in seat/leg order and read back by
  index, so `result[i]` corresponds to `seats[i]`/`legs[i]` regardless of finish
  order. `resolver.key_results_by_seat` re-keys by position and the golden asserts
  order + content, so this is load-bearing.
- **Fail-closed per seat** — the extracted per-seat/per-leg body returns a DEGRADED
  `PanelLegResult` on any ordinary exception, so one broken leg does not crash the pool or
  the board. The one deliberate exception is `ProviderProcessGroupQuiescenceError` (a
  provider process not proven stopped): it cancels the pending legs and is raised to the
  caller.
- **Single shared reads before the pool** — the one `GET /v1/harnesses` gateway-catalog
  fetch and the seat-validation/host-leg checks stay ABOVE the pool (one fetch, shared
  read); the observability emit stays AFTER, in seat order. Bounded `max_workers =
  min(len(seats), 8)`.
- **Proof** — a `threading.Barrier(N)` test proves both directions without real sleeps:
  the DEFAULT satisfies the barrier (all N legs in-flight at once → all OK), and
  `max_concurrency=1` makes the same barrier unsatisfiable (one worker → it times out →
  fail-closed DEGRADED), so the pair discriminates parallel from sequential. A third
  test confirms sequential mode returns byte-identical ordered results.
- **Thread-safety of the real leg paths** — the leg execs install NO signal handlers or
  timers (`signal.signal` / `alarm` / `setitimer` would raise `ValueError: signal only
  works in main thread` off the main thread); their `signal.` use is limited to signal constants, as in `os.killpg(pid,
  SIGTERM/SIGKILL)` (thread-safe). With a `cancel_event`, the fan-out itself installs
  SIGINT/SIGTERM handlers, only on the main thread (`_review_cancellation_scope`); and timeouts run on `select.select(...)`
  / `subprocess.run(timeout=...)`, not `SIGALRM`. Each leg stages its own temp review
  dir, so concurrent legs never share filesystem state. Verified: the real `spawn=None`
  path runs inside worker threads with no signal-in-thread error.
- **Known edge (untested):** a custom board with two seats on the SAME lane (e.g. two
  `claude` seats) now runs two concurrent same-lane CLI/PTY sessions — a scenario this
  fan-out newly enables and nothing yet tests. The `default` board has one claude seat,
  so it is unaffected.
- **Opt-in streaming delivery (REVIEWGOV IF-0-REVIEWGOV-2).** `_run_legs_ordered` (and
  the `invoke_panel` / `invoke_board` entry points) take optional, keyword-only,
  default-`None` `on_leg_complete` (a per-leg callback) and `stream_dir` /
  `review_dir` (incremental per-leg verdict files). When BOTH are `None` the path is
  byte-for-byte the historical one — block on the futures in submission order — so the
  golden is untouched. When EITHER is set, results are collected via `as_completed` so
  each leg is delivered the MOMENT it lands (callback + a `leg-<NNNN>-<label>.verdict.json`
  file written into the dir), while the **consolidated return is still re-sorted to
  submission order** (`result[i]` ↔ `items[i]`). The side-channel is **fail-open**: a
  raising callback or an unwritable dir is swallowed (logged), never breaking the pool
  or failing a leg. Proven by a SINGLE shared out-of-order-completion fixture used by
  both the default-ordering (golden) and fast-before-slow (streaming) tests, so the
  golden cannot pass trivially.

## ABDREF — "Reference, don't inline" ingestion · `panel_invoker._resolve_artifact` / `_resolve_brief`

The leg prompt was already lean (it stages `review-bundle.md` and instructs the leg
to READ the file); the remaining inline path was the caller→runtime boundary, where
building `artifact: str` forces the caller to hold the whole (20k+ token) bundle in
its own context. `artifact_ref` / `brief_ref` promote that to by-reference ingestion:
the caller passes a PATH and the runtime reads it.

- **Entry points.** `invoke_panel` and `invoke_board` accept keyword-only
  `artifact_ref: str | Sequence[str] | None` and `brief_ref: str | None`
  (default-valued additive extensions to the frozen signatures — back-compat, like
  `models` / `max_concurrency`). `invoke_panel_request` consumes
  `PanelRequest.artifact_ref` but deliberately does not define `PanelRequest.brief_ref`
  in this contract; callers that need a custom brief use the direct `invoke_panel` or
  `invoke_board` entry point. The artifact is resolved at the TOP of the entry point
  so timeout scaling, staging, and metadata all see the resolved content.
- **`_resolve_artifact(artifact, artifact_ref)`.** `artifact_ref is None` →
  `artifact or ""` (today's bytes, verbatim). A single path (a bare string OR a
  one-element sequence) returns the file content VERBATIM — no header — so
  `artifact_ref=P` is byte-identical to `artifact=<contents of P>`. Multiple paths
  concatenate deterministically in the given order, each under a `## {filename}`
  header, joined by a blank line. `artifact_ref` WINS when both it and `artifact` are
  supplied. A `str` is checked BEFORE the `Sequence` branch (a string is itself an
  iterable of characters).
- **`_resolve_brief(mode, brief_ref)`.** `brief_ref` file when set, else
  `_mode_instructions(mode)` — staged as `review-instructions.md`. Threaded through
  `_default_spawn` / `_default_spawn_via_provider` (omitted-when-`None`, so the
  default path's `_default_spawn` call stays byte-identical).
- **Fail-closed.** A missing `artifact_ref` / `brief_ref` path raises `ValueError`
  NAMING the path — never a silent-empty bundle that would read as a real (empty)
  review.
- **Inline-size guard (`_maybe_warn_inline_size`, `_MAX_INLINE_ARTIFACT_BYTES = 16 KB`).**
  An INLINE (not-from-ref) artifact over the threshold logs ONE steering warning
  pointing to `artifact_ref` — **WARN, never refuse, never mutate** (refusing would
  break existing callers). A from-ref artifact is never warned.
- **Crash-residual scratch GC (`_gc_stale_panel_scratch`).** Best-effort, age-gated
  (`max_age_s = 24h`) sweep of `pl-panel-*` dirs, called at the top of
  `_default_spawn`. Reclaims dirs leaked when a run is KILLED before the per-run
  `finally: rmtree` (timeout/crash); a concurrent run's fresh dir is never touched,
  and a GC failure can NEVER affect the run (fully swallowed). It sweeps both the
  current staging root and the system temp dir, where releases before
  agent-harness#1147 staged.
- **Staging root and retention (agent-harness#1147, `sandbox_policy`).**
  - **Invariant.** Sandbox staging and spawned-CLI scratch are never RAM-backed while a
    disk-backed candidate is usable. Otherwise they run in a typed DEGRADED mode
    (`ScratchLocation.degraded`): one warning and hard-clamped retention, and the round is
    never crashed. `PHASE_LOOP_SANDBOX_REFUSE_RAM=1` refuses instead (leg detail
    `env_failure: no disk-backed scratch and RAM fallback refused`).
  - **RAM-backed** means a Linux tmpfs or ramfs, identified by the device serving the path
    (`st_dev` matched against `/proc/self/mountinfo`), so overmounts and moved mounts are
    judged correctly. macOS and Windows temp dirs count as disk.
  - **Named exceptions**, each a typed scratch decision (`child_scratch_env`): the agy
    qualification and capture jails keep a tmpfs `/tmp` and their frozen env, because they
    are qualification evidence (follow-up agent-harness#1179); and the Gemini HEARTBEAT
    seat's jail mounts its own private `/tmp` (agent-harness#1181). Neither covers a
    bounded Gemini leg or the bounded Gemini president, which run on the host.
  - **Staging root.** Each round's `pl-panel-*` scratch, and the sandbox clone inside it,
    is created under `staging_root()`. That is `PHASE_LOOP_SANDBOX_STAGING_DIR` when set;
    otherwise `phase-loop/sandboxes` in the platform's per-user cache dir (`$XDG_CACHE_HOME`
    or `~/.cache` on Linux, `~/Library/Caches` on macOS, `%LOCALAPPDATA%` on Windows); else
    the system temp dir when it is not RAM-backed. `TMPDIR` is not the override. The
    launcher's agy review copy (without a run log) and the falsifier's stage and
    dependency snapshot use the same root. Every directory the runtime creates below the
    cache dir is created 0700 and must be a real directory owned by this account.
  - **Capacity.** Filesystem size comes from `shutil.disk_usage`, which works on every
    platform.
    - Retention ceiling: `min(PHASE_LOOP_SANDBOX_MAX_TOTAL_BYTES (40 GiB), 25% of the
      filesystem)`, or 10% on a RAM-backed one.
    - Default floor: 2 GiB capped at 25% of the filesystem, or 25% of a RAM-backed one.
    - A floor configured with `PHASE_LOOP_SANDBOX_FLOOR_BYTES` (by the setting's presence) is
      used verbatim.
  - **Reaping.** Before a round is refused for space, retained sandboxes are reaped
    oldest-first. The TTL, footprint and free-space reaps all skip a sandbox whose owning
    process is still running. The owner marker is published atomically (temp file, fsync,
    rename).
  - **Other knobs:** `PHASE_LOOP_SANDBOX_ROOT` (the selected root, recorded in the
    evidence; see the placement seam below), `PHASE_LOOP_SANDBOX_REMOTE_REQUIRED`,
    `PHASE_LOOP_SANDBOX_TTL_S` (24 h), `PHASE_LOOP_SANDBOX_PROBE_TIMEOUT_S`,
    `PHASE_LOOP_SANDBOX_ARCHIVE_DEST`, `PHASE_LOOP_SANDBOX_DISABLE`.
- **Sandbox placement seam (agent-harness#896, `sandbox_placement`).** One vendor-neutral
  seam, several backends. The built-in `LocalBackend` is today's path; a remote host or a
  cloud sandbox registers a backend under a URL scheme, directly or through the
  `phase_loop_runtime.placement_backends` entry-point group, which is loaded only when a
  configured root names that scheme. Core names no vendor.
  - **Phases, in order, for every backend.** `prepare` is runtime code
    (`prepare_local_stage`: stage locally, owning the partial stage until it returns), never
    a backend method. The runtime's revalidations then run against that local stage,
    unchanged. `commit` transfers the revalidated stage (a no-op locally); it owns any
    partial remote state until it returns and the backend recomputes the digest. `execute` /
    `wait` / `cancel` / `renew` are the runtime's own launch branches locally. `release`
    removes the stage. Code never leaves the operator's custody before revalidation.
  - **Launch is final.** Once `execute` is called, even if it raised, the attempt is
    launched: it never falls back to local, and a retry in the same round reuses the same
    backend or refuses.
  - **Receipts.** Backends return `BackendReceipt`s only. Only the runtime builds a
    `PlacementReceipt(attested_by="runtime")`, for a step it performed and observed
    (`prepared`, `committed`, `launched` -- `execute` called, or a local provider process
    the runtime started, counted once `Popen` returned; a launch that fails to exec is not
    one, and infrastructure launches such as the egress namespace holder and its uplink are
    never counted -- and `completed`). A backend's claim is recorded as `attested_by="backend"`. Every
    receipt carries `sandbox_ref` (`[A-Za-z0-9._:-]{1,128}`, anything else refuses the
    placement) and `snapshot_sha256`, which the runtime computes from the local stage.
  - **`sandbox_root_applied`.** Local: the built-in backend, no host, and the root is the
    stage's parent. Non-local: runtime-attested `committed` and `completed` share one
    `sandbox_ref`, both carry the authorization's staged-tree digest, the leg spawned no
    local provider, and any backend receipts agree. Backend receipts alone never make it
    true. `sandbox_staged_at` is the path locally and `<scheme>:<sandbox_ref>` otherwise.
  - **Capabilities and declarations.** `capabilities()` is what a backend can enforce, from
    a closed set (`private_ranges_unreachable`, `public_egress`, `private_allowlist`,
    `inbound_closed`, `filesystem_confined`, `uid_isolated`, `bounding_set_empty`,
    `seccomp_filtered`, `resource_bounded`, `one_shot_secret_channel`, `operator_custody`).
    `verified` maps a capability verified for this placement to `runtime_end_to_end` (only
    the runtime writes it) or `backend_attested`, and is a subset of `capabilities()`.
    `LocalBackend.capabilities()` is empty: local egress and uid facts stay in their own
    fields. `declaration()` names the backend's egress residuals (closed kinds, each with
    `closed_in_guest`), the control-plane variables it injects into the guest (values
    redacted), and `max_lifetime_s`.
  - **Private endpoints.** A review launch in the filtered network namespace reaches no
    private address, unless the user config names it in `[sandbox] allow_private_endpoints`
    (default empty). Each entry is one exact `address:port` in `10.0.0.0/8`,
    `172.16.0.0/12`, `192.168.0.0/16` or `100.64.0.0/10`, outside the sandbox's own uplink
    subnet `10.0.2.0/24`. Names, ranges, wildcards and other addresses are malformed. There
    is no environment variable for it, a repository file cannot carry it, and a setting found
    through a relative `$XDG_CONFIG_HOME` is refused. A malformed setting refuses the launch
    in every egress mode, with `sandbox_policy.SETTINGS_REFUSAL` as the leg detail; the
    configured value is never echoed. The host's own addresses stay denied even when listed.
    A proxy-only namespace has no uplink, so the setting opens nothing there.
    `phase-loop doctor` reports `review_seat_private_endpoints`: status and count, no address.
  - **Roots.** `PHASE_LOOP_SANDBOX_ROOT` is the single-root form. Otherwise the user
    config's `[sandbox]` table in `advisor-boards.toml` names one root per remote backend
    (`roots.self-hosted = "https://…"`, `roots.e2b = "e2b://…"`) and the order to try them
    (`order`, default `["self-hosted", "e2b"]`; named roots it omits follow in file order).
    The single root is an alias for one backend and, when set, the only candidate. A
    malformed table or unknown key raises `sandbox_config_invalid`; a repository file cannot
    carry roots, order or endpoints. Its only sandbox permission is `[sandbox.driver]`, with
    `admit_wait_s`, `transfer_allowance_s`, `max_live_workers`,
    `local_min_memory_bytes`, `local_max_load_per_cpu_percent`,
    `local_max_live_sandboxes`, and `capacity_max_age_s`; unknown keys and malformed
    tables are refused. This grants no endpoint, authentication, egress, enablement or
    last-rung authority. Candidates are tried in order and the first usable one is chosen;
    each one passed over adds `<name>: <reason>` to `sandbox_root_reason`.
  - **Driver settings authority.** Packaged `advisor_board/fixtures/placement-driver.defaults.toml`
    is the sole default source. Per-key precedence is packaged < user < explicit repository
    < `PHASE_LOOP_SANDBOX_ADMIT_WAIT_S` / `PHASE_LOOP_SANDBOX_TRANSFER_ALLOWANCE_S`.
    There is no worker environment alias. Missing/blank overrides inherit; all participating
    layers, including shadowed values, are validated. Malformed duration aliases now raise
    input-free `SandboxConfigError("sandbox_config_invalid")` instead of silently defaulting.
    Whole non-bool integers and signed ASCII decimal strings are accepted; negatives clamp
    to zero and positive durations saturate lexically at `floor(threading.TIMEOUT_MAX / 2)`.
    The summed budget remains finite and wait-safe. Worker limits must be positive non-bool
    integers within `sys.maxsize`. Missing/corrupt packaged defaults fail without fallback.
    `placement_driver_settings(repo_dir=None, *, env=None, path=None, review_base=False)`
    returns an immutable snapshot. Repository context is explicit, never inferred from CWD;
    `review_base=True` uses committed trusted-base controls. An explicit environment is
    authoritative, with no ambient HOME fallback. Callers resolve once and pass `settings=`
    to both `lifetime_sufficient` and `place`; the placement carries it into result/renewal
    groups. Existing call forms remain supported; this adds no launch-site activation.
    Direct internal call groups without a placement snapshot use packaged settings, so
    independent reaping does not inherit malformed placement overrides.
  - **Root parsing.** A value is stripped; anything containing `://` is a URL and keeps only
    scheme, host, port and path. A malformed scheme (`sandbox_root_scheme_invalid`), a URL
    that does not parse (`sandbox_root_url_invalid`), a
    built-in scheme written as a URL (`sandbox_root_scheme_builtin`), and a non-URL value
    with `user:…@`, a query or whitespace in its host part (`sandbox_root_unrecognised`) are refused without a probe and
    rendered as a placeholder. No warning, reason, recorded path or probe argument is built
    from the configured text; all use the parsed form.
  - **Finite implementation supplement (r54).** The unregistered model integration
    also accepts `implementation` as a runtime-owned C1 workload. C10 gates it exactly
    like `leg`: only `qualification` is exempt. It returns validated, untrusted quarantine
    evidence, never owner acceptance or application to a user's tree. Production
    construction and registration remain closed; no physical backend conformance or C5
    capability follows from model fixtures. The current coordinator/stock-exec
    responsibilities and remaining activation gates (including the production
    `IsolatedRuntime` adapter) are in `phase-loop-runtime/openshell-private-transport.md`,
    sections [Responsibilities and evidence](../../../openshell-private-transport.md#responsibilities-and-evidence)
    and [Remaining activation evidence and authority](../../../openshell-private-transport.md#remaining-activation-evidence-and-authority). The C7 local-check row also covers
    `implementation` while the driver flag is false. For all backends, cancellation
    observed after `wait` wins a simultaneous result or error, and cancellation wins
    an already-failed launch; none earns a completed receipt. This does not confirm
    remote destruction or settle cleanup obligations. The historical C1–C12 text
    below is preserved.
  - **Execution driver (agent-harness#896): amendments C1–C12.** `sandbox_placement.place`
    walks the configured ranked rungs (remote roots and local paths) and
    `sandbox_placement.run_placed` is everything
    after `execute`; `placement_lease` is the lease journal and its reaper. The launch
    site does not call them: the execution gate and the fail-closed knob below describe
    the runtime that ships, and `_NONLOCAL_EXECUTION_DRIVER` is still false. The
    amendments are normative for every backend and every later plan, except where
    **Amended since** below supersedes C7. They are the text of
    `plans/detailed-remote-seat-placement-896-20261010.md` with later additions in C4, C7, C8
    and C9, so "this plan" below means that plan. The C7 tables here are the historical copy,
    which a test keeps verbatim. `LADDER_TABLE` holds the amended tables, and the code follows
    those.
    - **Amended since (agent-harness#1791).** Where C7 differs, the code does this:
      - There is no capacity bar. After a full target the walk tries the next ranked rung. When
        none is left and the last rung is `local`, it tries the launching host, which takes the
        seat only with budget left, fresh memory, load and live-sandbox headroom, and its own
        admission. `sandbox_placement_capacity_exhausted` is no longer emitted; the code is
        `sandbox_placement_at_capacity`.
      - A rung whose release is not confirmed ends the walk **not run** with
        `sandbox_placement_release_unconfirmed`. Nothing moves to another rung or to the
        launching host.
      - When a lease records a reservation attempt whose answer is unknown, the walk ends even
        if the release is then confirmed.
      - The first gate row also covers ``implementation`` (the supplement above).
    - **C1 The unit of execution is a workload the runtime owns, not an argv.** `ExecSpec` is
      `(workload, request, deadline_s, must_end_within_s, output_cap_bytes)`. `workload` is
      `leg` or `qualification`. A backend maps it to the runtime's own packaged worker and
      never receives an argv, a path or an environment built on the launching host. `request`
      is bytes and travels **only** on the backend's one-shot channel. A backend never puts it
      in an environment or a log, and never writes its credential part to a file system; the
      rest (a review bundle, instructions) it may materialise only inside the sandbox it
      created for that workload. `ExecResult` is
      `(sandbox_ref, exit_status, result, truncated)`.
    - **C2 A leg may have no deadline, and every started workload has an end it cannot move.**
      - `PlacementRequest.deadline_s` and `ExecSpec.deadline_s` are `float | None`. With a
        deadline, a leg whose deadline exceeds `declaration().max_lifetime_s` fails that rung's
        local checks (C7). Without one, the driver renews while, and only while, the owning process
        holds the lease lock; a backend's `max_lifetime_s` is then a liveness bound (ruling R2).
      - `ExecSpec.must_end_within_s` is fixed when `execute` is called and is never extended by
        a renewal, a reconnect or anything else. It is a number of seconds from the start, not
        a clock time, so the two hosts' clocks need not agree. The caller sets it to the
        earliest of the leg's deadline and the expiry of anything placed with the workload;
        `None` only when neither exists. A backend ends the workload when it is reached, in
        every state the workload can be in, without the launching side's cooperation, and
        reports `sandbox_placement_end_reached`. This plan proves the driver's side (it cancels
        at the end whatever the backend does); the backend's side is owed by each backend
        plan, which must pass a conformance suite shipped with the first backend plan. A later
        plan that refreshes a credential inside a running seat (a named follow-on by ruling)
        has to amend this rule; nothing else may move the end.
    - **C3 Reachability is the driver's; admission is the backend's.**
      - `ExecutingBackend.endpoint(root)` returns the host and port the backend would dial for
        that root, as a name or an address literal, **without resolving anything and without
        any network use**; or `None`, which is allowed only for a backend with no network far
        side. The driver records the endpoint it was given beside the configured root.
      - **The driver itself** resolves the name and opens a connection to that endpoint, within
        `sandbox_policy.probe_timeout_s()` or what is left of the budget if that is less, and
        closes it. A failure of the resolution or of
        the connection is "unreachable", and nothing else is: an exception from `endpoint`
        itself is a local failure of that rung (C7), and a backend with no endpoint is never
        "unreachable".
      - `ExecutingBackend.admit(request, bound)` then sends the admission request. It raises
        `PlacementUnavailable(code)`. A refusal may be raised only to pass on an answer
        received from the far end; anything else is "no answer". It is called after both
        revalidations and before `commit`. `available()` keeps its meaning: a local
        precondition, no network.
    - **C4 Every blocking call is bounded and interruptible.** `admit`, `commit`, `execute`,
      `renew`, `cancel`, `kill`, `list_owned` and `release` take an `OperationBound(timeout_s,
      cancelled)`. A backend returns, or raises `sandbox_placement_operation_timeout`, within
      the bound, and checks `cancelled` while it waits. Every parameter and field this plan
      adds to an existing signature (`commit`, `release`, `register_backend`,
      `PlacementRequest`) has a default, because the launch site and the flag-off tests still
      call them in today's form. These bounds are separate from a seat's thinking time: `wait(sandbox_ref, wait_s)` returns an `ExecResult`, or an
      `ExecProgress(sandbox_ref, seq)` whose rising `seq` is a liveness claim for the review
      monitor and nothing else. Sealing runs within the whole positive remaining walk
      budget and caller cancellation; each submission captures its caller's context,
      including jobs on a reused worker. Late results from abandoned jobs are discarded.
      All live workers, including idle and abandoned workers, count against
      `sandbox.driver.max_live_workers` per call group (walk, result wait, renewal) and
      a shared process-wide cap of 32 workers across all call groups, including local
      cleanup. Only failures before calling `Thread.start()` roll back acquired
      permits. Once `start()` has been called, the parent never returns permits,
      regardless of exception type. Any exception after `start()` queues a shutdown sentinel
      and detaches the call group, so another `ready()` must acquire fresh permits
      and create a fresh worker. A live worker consumes the sentinel and returns its
      own permits exactly once, on exit. If no OS thread was created, those permits
      remain consumed permanently: uncertainty fails closed by shrinking the cap.
      CPython may also retain the thread and its queue in `_limbo` for the process
      lifetime in that case; this reference is accepted. Acquires are guarded for
      rollback, but an interrupt between a successful acquire and recording it can
      likewise consume a permit permanently; these narrow windows never enlarge the cap.
      The final local readiness check refuses before probe or lease allocation with
      `local_check_failed` / `sandbox_placement_refused`; cancellation wins. Normal next-rung
      and last-rung resolution remains unchanged. Cleanup has no extra
      worker allowance: unconfirmed cleanup leaves fenced evidence for independent reaping.
    - **C5 Required capabilities, and no private endpoint for a placed seat.**
      `PlacementRequest.required_capabilities` for a review leg is `inbound_closed`,
      `one_shot_secret_channel` and `private_ranges_unreachable`. `egress_needs` is **empty**
      for every non-local candidate: the launching host's built-in list describes the launching
      host's own namespace and is not a need of the leg. A backend builds a placed seat's
      namespace with an empty private allowlist. In C7's terms: a required capability the
      backend does not declare fails the rung's local checks, and one that is declared but not
      verified after `commit` sends the rung to "releasing".
    - **C6 Owner, lease and root travel with the request.** `PlacementRequest` carries `root`
      (the parsed, sanitized location and the configured backend name: the form
      `sandbox_policy.parse_location` already produces, so userinfo, query and fragment never
      reach a backend), `owner_id` and `lease_id`.
      - The lease id is allocated and its journal entry fsynced **before `admit`**, the first
        call with a remote effect. On a ladder each rung that is asked gets its own lease.
      - A backend tags everything it creates or reserves for a request with the owner id and
        the lease id, from the moment the admission request arrives: a reservation counts, not
        only a finished sandbox. `list_owned(owner_id, bound)` returns `(sandbox_ref,
        lease_id)` pairs and includes reservations; `kill(lease_id, bound)` is targeted by
        lease.
      - **`kill` fences the lease, and its acknowledgement waits for a barrier.** When a backend
        receives an authenticated `kill` for a lease id, including one it has not yet heard of
        because the admission request is still on its way, it durably records a terminal fence
        for that lease before anything else. The fence is never removed or rolled back,
        including after the lease's resources are gone, while any request for that lease could
        still arrive. From that record on, the backend publishes no admission and no completed
        transfer for the lease, accepts no new `execute` for it, and removes whatever a late
        request creates for it. Only an `execute` the backend accepted before the fence was
        recorded is *previously dispatched*. Such an `execute` may still start its workload
        while the kill is pending; the backend never accepts it a second time. The backend
        acknowledges `kill` only after its **launch barrier** holds for every sandbox bound to
        the lease: after the barrier, no workload for the lease can start and none is running.
        Each backend plan names its barrier and how it is confirmed. A backend that cannot
        confirm the barrier within the bound raises `sandbox_placement_operation_timeout`, keeps
        the fence and every cleanup obligation, and keeps reporting the lease in `list_owned`
        until they are settled. A pending kill is never reported as a completed one. The driver,
        for its part, never sends `execute` for a lease it has abandoned.
      - **An abandoned lease is the reaper's at once.** When the walk leaves a rung without a
        confirmed release (C7), it marks the entry abandoned and gives up that lease's lock, so
        any reaper, this process's own included, may act on it; the entry is cleared only when
        a kill by that lease id is acknowledged and nothing is listed for it.
      - The reaper decides by lease: it kills a listed sandbox only when that lease's lock is
        free. An owner that died between `commit` and recording its `sandbox_ref` is therefore
        still found, and a live leg of the same owner in that window is never killed.
      - The reaper runs at leg start and by command. A periodic reaper is not built: no backend
        planned so far bills by time. The cloud adapter adds one if it needs one.
    - **C7 Where a seat may run: one state machine** (maintainer rulings of 2026-10-10 on "busy
      or down" and on a reachable host that refuses). Everything this plan says about the
      ladder is a restatement of the two tables below. An implementation is accepted against
      an enumeration of the tables (see "Verification").
      - **Rungs.** The configured remote backends, in the order agent-harness#1246's
        configuration already defines. After them one **last rung**, passed to the walk as a
        value: `local` (the launching host; the default of `PHASE_LOOP_SANDBOX_LAST_RUNG`) or
        `none`. The fail-closed knob forces `none`, and unlike the setting it also refuses legs
        that were never candidates, as it does today. A later ruling that wants another kind
        of last rung adds a value to that one setting and a branch where the walk resolves it;
        a second compute host or the cloud backend needs neither, being one more remote rung.
      - **Before the walk.** A leg that is not a placement candidate is not on the ladder. For
        a candidate the caller's **preflight** runs **once**, on facts the launching host
        already has. If it fails, no remote rung is tried and the walk resolves the last rung
        at once with the preflight's code.
      - **The budget.** When the preflight passes the walk gets one budget of time: the
        admission wait (`sandbox.driver.admit_wait_s`) plus the transfer
        allowance (`sandbox.driver.transfer_allowance_s`). Two events come
        from it. **Wait spent:** the time spent waiting at capacity, summed over all rungs,
        has reached the admission wait; it stays true once reached. **Budget spent:** the time
        since the walk began has reached the whole budget. Every call on a rung is bounded by
        what is left of the budget, except a release, which has its own bound outside it so
        that leaving a rung is always possible.
      - **The lifetime arithmetic is the driver's.** `lifetime_sufficient(remaining_s,
        floor_s)`, used once by the preflight, is true when `remaining_s` is at least the
        floor plus the **whole** budget. `lifetime_at_floor(remaining_s, floor_s)` is the
        guard in the sealing step, on fresh numbers. Because the walk cannot outlast the
        budget, a credential that passed the first still passes the second on whichever rung
        seals. Nothing re-runs the first after time has passed.

      **States of the rung in hand, and what moves it.** "Left" means the rung is finished
      with that class, a record is added to the trail, and the walk goes on as the second
      table says.

      | State | Event | Next | What it means |
      |---|---|---|---|
      | start | a local check fails: no backend is registered for the root's scheme or its plugin does not load, `available()` is false, `endpoint` raises, a required capability is not declared, the deadline exceeds the backend's maximum lifetime, a `leg` workload while the driver flag is false | left: **failed locally** | Nothing was sent |
      | start | the local checks pass | connecting | |
      | connecting | the driver's own resolution or connection fails | left: **unreachable** | Nothing was sent |
      | connecting | connected, but the lease entry cannot be written | left: **failed locally** | Nothing was sent |
      | connecting | budget spent | left: **out of time** | Nothing was sent. Running out of time is not evidence that the host is unreachable |
      | connecting | connected, lease entry fsynced | admitting | The admission request is sent |
      | admitting | admitted | committing | A slot is held on the far side |
      | admitting | the backend raises the runtime's capacity code | waiting | **The capacity bar is set for the attempt.** The far end's answer means it holds nothing. |
      | admitting | any other code except the time-out code | left: **refused** | The far end's own refusal means it holds nothing; the lease entry is cleared |
      | admitting | no answer: the time-out code (`sandbox_placement_operation_timeout`), a lost answer, or any exception that is not a refusal | releasing | Something may be held |
      | admitting | budget spent | releasing | The request is abandoned in flight; something may be held |
      | waiting | back-off elapsed, while the wait is not spent | admitting | The admission request is sent again |
      | waiting | wait spent (now, or already on an earlier rung, in which case at once), or budget spent | left: **capacity** | The lease entry is cleared |
      | committing | committed, digest equal, required capabilities verified | sealing | |
      | committing | the transfer fails or times out, a capability is not verified, or budget spent | releasing | |
      | sealing | the caller's seal step returns the request (its guard passed) | **`execute` is called** | Final: the attempt is **placed** |
      | sealing | the guard fails, or sealing raises | releasing | |
      | sealing | budget spent before the seal step returns | releasing | `execute` is not called |
      | releasing | the kill by lease id is acknowledged and `list_owned` shows nothing for it | left: **refused** | The lease entry is cleared |
      | releasing | the kill or the confirmation times out or fails | left: **refused, unconfirmed** | `sandbox_placement_release_unconfirmed` is recorded; **the lease entry is kept for the reaper; the lease stays fenced** (C6) |

      Entering "releasing" always fences the lease first.

      **The code recorded for each class**, so that every code in this plan's list is emitted
      by a transition:

      | Class | Code in the trail |
      |---|---|
      | failed locally | `sandbox_placement_driver_unavailable` (flag off); `sandbox_placement_capability_unmet` (a required capability not declared); `sandbox_placement_backend_unregistered`, `sandbox_placement_plugin_unavailable` or `sandbox_placement_refused` for the other local checks, as the seam raises them today |
      | unreachable | `sandbox_placement_unreachable` |
      | out of time | `sandbox_placement_budget_spent` |
      | capacity | `sandbox_placement_at_capacity` |
      | refused | The code the backend raised, if it is one of the runtime's (`sandbox_placement_not_enrolled`, `sandbox_placement_identity_mismatch`, `sandbox_placement_workload_unsupported`) or one it registered; `sandbox_placement_code_invalid` if it is neither; `sandbox_placement_operation_timeout` for a time-out; `sandbox_placement_capability_unmet` for a capability not verified after `commit`; `sandbox_placement_ref_invalid` or `sandbox_placement_capability_undeclared` for a bad reference or claim from `commit`, as the seam raises them today; `sandbox_placement_refused` for a failed transfer or guard |
      | refused, unconfirmed | The refusal's code, and `sandbox_placement_release_unconfirmed` beside it |
      | cancelled | No code: whether a release was needed, and whether it was confirmed |

      **Cancel** is accepted in every state and **never moves the walk on**. In start,
      connecting and waiting the attempt ends at once; in waiting the lease entry is cleared.
      In admitting, committing and sealing
      the lease is fenced and released under the release's own bound, and then the attempt
      ends, whether or not the release was confirmed. In releasing the release in flight is
      finished and the attempt ends. The rung in hand gets a record of class "cancelled". The
      attempt's outcome is **cancelled**; `place` raises what main raises for a cancelled
      review operation, with the trail attached.

      **After a rung is left** (and no cancel is pending):

      | Condition | The walk |
      |---|---|
      | Another remote rung exists and the budget is not spent | Starts that rung |
      | Otherwise, the last rung is `local` and the capacity bar is not set | Ends on **the launching host** |
      | Otherwise, the last rung is `local` and the capacity bar is set | Ends **not run**, `sandbox_placement_capacity_exhausted` |
      | Otherwise (the last rung is `none`) | Ends **not run**, with the code of the last rung left, or `sandbox_placement_required_unavailable` under the knob |

      What follows from the tables, stated once each because a ruling or a reviewer asked
      (the second and third bullets are superseded; see **Amended since** above C1):
      - **A seat is never run twice and never moves after `execute`.** `execute` is reached
        from one state and ends the walk.
      - **A full host never sends load to the launching host.** The capacity bar is set by the
        first capacity answer on any rung and nothing clears it. Under it a later remote rung
        may still take the seat (question Q4).
      - **Before `execute`, a rung that cannot be released with confirmation does not end the
        attempt.** Nothing ran there and no credential was sent, so going on cannot run the
        seat twice; the fence and the kept lease entry are what deal with whatever was left.
      - **Capacity is the runtime's word.** There is one capacity code and it is the runtime's
        (`sandbox_placement_at_capacity`). A backend answers capacity only by raising it; any
        other code, registered or not, is a refusal. Which of its own conditions a backend
        reports as capacity is fixed in that backend's plan; the driver cannot check that
        choice.
      - **Every exit carries the trail:** for each rung, in order, its name, its class and its
        code. It is returned with "placed", with "the launching host" and with "not run", and
        attached to what a cancel raises. A decision that ends on the launching host also
        carries the mark that the local route must be a tooled one (a seat that was a
        candidate never runs sealed); the plan that wires the launch site honours it. That
        plan is also held to this: the leg's machine-readable record carries the trail as a
        list, not folded into the one string `sandbox_root_reason` holds today (`<name>:
        <root>: <code>` for a named root); a trail exists on a placed and on a not-run leg,
        where today sandbox facts are recorded only for a leg that runs locally; and the
        notice `seat_sandbox_root_fell_back`, whose text today says the configured root was
        unreachable, gets text that is true after a refusal as well.
      - **Where the decision sits.** Where `commit` is called today, after local staging and
        both revalidations.
      - **Monitoring while it walks.** The monitor record carries `placement_wait` while a rung
        is in "waiting", and the notice `seat_placement_waiting` is shown. A leg's stall clock
        starts when `execute` returns. For a bounded leg the whole walk is charged to its
        deadline, as the login wait is.
    - **C8 The seal step is the walk's, so nothing sits between "placed" and `execute`.** The
      caller gives `place` a seal step: it applies the caller's guard on fresh numbers and
      returns the request. `place` calls it in the sealing state and then calls `execute`
      itself. There is therefore no moment at which a caller holds an admitted slot and has
      not launched. Seal is serialization/guard-only: no remote effects or durable secret
      writes. Immediately before dispatch, cancellation, remaining budget, spec, fixed end
      and output cap are checked. Equality consumes the budget and releases without execute;
      a positive remainder bounds execute by `min(ANSWER_BOUND_S, remainder)`. No additional
      execute or credential reserve is introduced. Launch uncertainty remains final.
    - **C9 Runtime receipts.** The driver, which lives in `sandbox_placement` beside the seal,
      builds `committed` when `commit` returned for the digest the runtime computed, `launched`
      when it called `execute`, and `completed` when it received a terminal `ExecResult` for
      the same `sandbox_ref` whose result echoes the digest of the request the runtime sent.
      `ExecSpec.output_cap_bytes` must be a non-bool nonnegative integer before dispatch;
      zero is valid. Results must be bytes and no larger than that cap before digest/JSON
      parsing or `completed`. Rejection follows lost-after-launch cleanup, without truncation
      into success. An accepted bounded result survives unconfirmed cleanup. Adapter capture
      and allocation bounds remain backend obligations.
      `sandbox_root_applied=true` for a placed leg therefore means: the runtime sent this leg to
      that backend and received its result on the same sandbox. It does not mean the runtime
      observed the seat's confinement; that is `sandbox_placement_verified`, and every entry
      there is a backend claim unless the runtime itself measured it.
    - **C10 The gate governs legs; qualification is exempt.** `PlacementRequest.workload` is
      visible to the driver and to `admit`. Only a qualification entry point builds a
      `qualification` request: it transfers a synthetic tree, its records never count as an
      applied placement, and it may be driven while `_NONLOCAL_EXECUTION_DRIVER` is false. **The
      driver itself refuses a `leg` request while the flag is false**: it is one of the local
      checks of C7's first row, in `place`, not left to its callers. A backend that cannot run a
      workload refuses it in `admit` (`sandbox_placement_workload_unsupported`), so nothing is
      transferred for a workload that will not run. The flag turns on in the plan after which
      a real backend runs a seat end to end, not before.
    - **C11 After `execute`: confirmed release, and a finished review is kept.** `release` on a
      launched placement returns only when the sandbox is confirmed gone (`kill` by lease id,
      then absent from `list_owned`). If the result was already received and ingested, an
      unconfirmed kill does **not** discard it: the leg keeps its result, carries the notice
      `sandbox_placement_release_unconfirmed`, and the lease entry stays for the reaper.
      Without a result, an unconfirmed kill ends the leg with
      `sandbox_placement_lost_after_launch`. Nothing after `execute` ever starts the seat
      again or tries another rung.
    - **C12 A lost connection after launch** (ruling Q1 of 2026-10-10: the far end keeps a
      started seat alive for a limited time and the launching host resumes it, tied to that
      run). **This plan does not build it.** As built here, a backend whose connection is lost
      after `execute` raises, and the leg ends with `sandbox_placement_lost_after_launch`. The
      reconnect follow-on plan amends exactly two things built here: what `wait` may return,
      and the loop in `run_placed`. Until then `wait` returns only a result or progress, and
      the "connection lost" case in this plan's tests describes the runtime **before** that
      plan; it is replaced there and is not a permanent rule.
    - **As built by the driver.** These are the forms the code checks where an amendment
      names a thing without its form; a later plan may fix them otherwise.
      - `commit` returns its `committed` `BackendReceipt`, or a `PlacedSandbox` when it
        also claims capabilities verified for this placement (C5). A bare receipt verifies
        nothing.
      - The seal step is `seal(request) -> ExecSpec | None`; `None`, an exception, a spec
        for another workload, or a deadline without an end at or before it, is a failed
        seal.
      - A result echoes the request's digest (C9) when it is a JSON object whose
        `request_sha256` is the SHA-256 of `ExecSpec.request`.
      - After a capacity code raised by `commit`, the rung is released as a failed transfer and
        recorded `sandbox_placement_at_capacity`; the next ranked rung is tried only when
        that release is confirmed.
      - A trail record is `{rung, class, code}`; class `refused_unconfirmed` adds
        `release: sandbox_placement_release_unconfirmed`, and class `cancelled` has no
        code and adds `release_needed` and `release_confirmed`. The rung a seat was
        placed on has class `placed`. A rung sent to "releasing" because the budget ran
        out carries `sandbox_placement_budget_spent`; a lost answer that is not a
        time-out carries `sandbox_placement_refused`.
      - Three numbers are constants of the driver, not settings: the answer bound for one
        request to a far end (30 s; a transfer is bounded by what is left of the budget),
        the back-off between two admission requests at capacity (15 s), and the longest
        one `wait` call is asked to block (30 s). A no-deadline leg is renewed every third
        of the backend's `max_lifetime_s`.
      - A cancel raises `PlacementCancelled`, whose text is `review_operation_cancelled`;
        `run_placed` ends a lost or ended leg by raising `PlacementUnavailable` with
        `sandbox_placement_lost_after_launch` or `sandbox_placement_end_reached`.
  - **Execution gate.** A build calls a non-local backend's methods only if its own driver
    executes on that backend (`panel_invoker._NONLOCAL_EXECUTION_DRIVER`). This release has
    no such driver: root selection passes over every non-local backend before `prepare` and
    before any of its methods, and the leg falls back to local with
    `sandbox_root_fell_back=true` and a reason naming the root and
    `sandbox_placement_driver_unavailable`.
  - **Fail-closed knob.** `PHASE_LOOP_SANDBOX_REMOTE_REQUIRED` (`1`/`true`/`yes`/`on`; any
    unrecognised value is on) refuses a seat leg -- every review-mode leg `_default_spawn`
    launches for a board seat, tree or no tree -- unless the runtime ran it through a remote
    backend's `execute`. Exemption is by execution, never by where placement came from, so
    in this release it refuses every seat leg, before any root is probed or anything is
    staged, with detail `sandbox_placement_required_unavailable`. Advisory-mode boards are
    not seat legs and are not governed by it.
  - **Evidence.** The leg's placement record (`sandbox_placement_backend`,
    `sandbox_placement_receipts`, `sandbox_placement_verified`,
    `sandbox_local_provider_spawns`, `sandbox_snapshot_sha256` -- the authorization's
    digest) is recorded right after `prepare` and travels on
    `PanelLegResult.sandbox_placement_evidence` on every exit, failures included; the
    runner persists it in the leg's `implementation-panel-<leg>.json`. The local spawn count
    is read when the record is serialized. Every exit, including egress teardown raising,
    releases the stage and resets the leg's facts and spawn counter. A brokered leg's broker evidence
    carries the same keys, and `scripts/verify_harden_evidence.py` enumerates them and
    checks the `applied` rule for the recorded backend.
- **Spawned CLI scratch (agent-harness#1147, `fill_child_tmp_env`).** Agent CLIs write
  large scratch of their own; Claude Code uses `$CLAUDE_CODE_TMPDIR`, else the temp dir
  (`/tmp/claude-<uid>`).
  - **What is filled.** Each of `TMPDIR` and `CLAUDE_CODE_TMPDIR` that the child env does
    not already set is judged against its own default destination. If that destination is
    RAM-backed, the variable is set to a private (0700, ours) disk-backed per-user dir that
    is above its free-space floor: `phase-loop/tmp` in the cache dir, else
    `phase-loop-<uid>/tmp` under the temp dir.
  - **Where it applies.** Every review-provider launch: `panel_invoker.launch_provider` /
    `run_provider` apply `child_scratch_env` to the env they launch with, and only the
    named exceptions can opt out (`child_scratch=`). The env builders fill too, so the
    recorded provider evidence matches the launch: board legs and advisory seats
    (`_subscription_env`, the `_exec_leg` explicit-env route), brokered legs including
    bounded Gemini, and both presidents (`_broker_leg_env`). Outside the provider
    interface: executors (`child_executor_env`) and convergence adapters
    (`_child_environment`). The Agent View executor's `claude --bg` goes through the
    interface: `ClaudeAgentViewAdapter`'s default runner calls `run_provider` with an
    explicit env. A bounded brokered agy leg's owned HOME is created in the
    relocated dir as well. A decision returns a `DecidedEnv` labelled
    `PHASE_LOOP_SCRATCH_DECIDED=<decision>` and recorded by object identity
    (`sandbox_policy.decided_scratch`). The test suite's audit hook
    (`tests/_scratch_audit_hook.py`) -- a regression tripwire, not an adversarial boundary
    -- fails any test in which the runtime spawns an agent CLI, named from the runtime's own
    harness registries, with an env object that is not one a decision returned, whatever
    API spawns it. That is the completeness check. `tests/test_agent_cli_scratch_inventory_1147.py` is a static early
    warning: it enumerates every process launch in the package and fails on one with no
    stated decision. It is conservative: an unresolvable use of a launch-capable module (a computed `getattr`,
    `__dict__`, the module as a value, a dynamic import, `exec`/`eval`) needs a stated
    decision too. Env builders (`_broker_subscription_env`, `scrub_subscription_env`)
    take no decision; each route decides after building, so a named exception is never
    refused by a relocation it is exempt from.
  - **Overrides.** A value the caller set is never overridden. The brokered allowlist
    still drops ambient values, so there only the runtime's own dir can appear.
- **Golden byte-identity preserved.** No ref ⇒ identical staged bytes ⇒ identical
  per-leg argv / env / timeout. `tests/test_advisor_board_golden.py` (Proof A hits
  `_exec_leg`; Proof B injects `spawn=`) is untouched;
  `tests/test_advisor_board_ingestion.py` proves the new path is byte-transparent.

## CTXFREEZE — Context references and panel reliability (agent-harness#114)

CTXFREEZE freezes the agent-harness#114 public contract for downstream implementation and
documentation phases. It does not claim that `artifact_ref` or `brief_ref` are true
non-inlining modes: both are read-file-and-inline conveniences that keep bytes out
of the caller context but still stage raw contents for each leg.

- **Ingestion modes and precedence.** `artifact` is inline text. `artifact_ref` is a
  file path, or ordered path sequence, whose contents replace `artifact` when both
  are supplied. `brief_ref` is a file path used only by `invoke_panel` and
  `invoke_board`; it replaces the generated review/advisory instruction file.
  `context_refs` is the only true by-reference mode. `invoke_panel_request` threads
  `PanelRequest.artifact_ref`, `PanelRequest.context_refs`,
  `PanelRequest.context_refs_soft_warn`, and `PanelRequest.timeout_seconds_by_leg`;
  `PanelRequest.brief_ref` is explicitly out of contract for this phase.
- **True by-reference manifest.** `context_refs` appends a deterministic manifest to
  the already-resolved artifact. Each entry is emitted in caller order and contains a
  JSON-escaped absolute path, byte count, streamed SHA-256 digest, untrusted MIME
  guess, untrusted extension hint, and optional best-effort PDF page count. Raw file
  contents are not written into `review-bundle.md`, prompt text, or the manifest.
- **Metadata sensitivity.** Absolute pathnames and hashes can disclose sensitive
  project names, customer names, filenames, document structure, and content
  fingerprints even when raw bytes are not inlined. Callers should treat the
  manifest as metadata-bearing, not private-by-construction.
- **Filesystem boundary.** Paths are interpreted relative to the current process
  working directory when relative and are reported as `Path.resolve()` absolute
  paths. Entries must be regular files at validation time; missing paths,
  directories, devices, and other non-regular files fail closed by default. Symlinks
  are followed only if their resolved target is a regular file under normal OS path
  resolution. The runtime opens the file once to stream size/hash metadata and, for
  PDF-looking files only, may reopen a bounded prefix for page counting; CTXIMPL owns
  any stronger root jail or TOCTOU hardening.
- **Provider and backing limits.** `context_refs` assumes the selected provider and
  backing can access the same local filesystem path from the leg runtime. Remote,
  sandboxed, or service-backed harnesses may not have local file access even when
  the manifest validates on the caller host.
- **Soft-warning opt-in.** Missing or unreadable `context_refs` raise `ValueError`
  unless `context_refs_soft_warn=True`. Soft warning logs a warning and emits a
  `MISSING` or `UNREADABLE` entry. The manifest instruction text remains strict:
  a leg must not infer, guess, or fabricate unavailable contents.
- **Output-boundary claim.** The frozen privacy claim is runtime non-inlining only:
  referenced contents are absent from the staged bundle and prompt produced by this
  runtime path. This is not a global DLP guarantee for provider logs, human-visible
  outputs, handoffs, screenshots, shell commands, or tools the leg chooses to run
  after reading a referenced file. A leg may disclose file contents after it
  intentionally inspects a referenced path unless an output policy forbids that
  disclosure.
- **Reliability names.** Direct entry points accept `timeouts_by_leg`; `PanelRequest`
  uses `timeout_seconds_by_leg`. Both feed the same per-leg override. Unset legs keep
  input-scaled defaults. The codex CLI leg retries one fast empty turn (exit 0, no
  output) once; the gemini and grok CLI legs retry one fast soft-empty or transient-stall
  result once. The retry is guarded by elapsed-time fraction and is off under
  `heartbeat_only`; hard subprocess timeouts return timeout status without retry. CTXRELY owns any follow-on reliability
  split beyond these frozen names and retry/timeout invariants.

## Leg `detail` vocabulary (agent-harness#1096 / agent-harness#1102)

A `PanelLegResult.detail` is built ONLY from this runtime's closed vocabulary; raw CLI text
never enters it. It is a harness code (`_HARNESS_DETAIL_CODES`, or a
`_HARNESS_DETAIL_CODE_TEMPLATES` pattern whose fields are typed tokens), a failure template
(`_FAILURE_DETAIL_TEMPLATES`: `timeout`, `signal <N>`, `auth_failure`,
`usage_limit[ (resets <HH:MM[, Mon D YYYY]>)]`, the six `env_failure: …` forms,
`tool_denied: …`, `unknown failure[ (exit <N>)]; CLI output not retained` or
`…; CLI output: leg-logs/<name>.log`,
`claude_tui_stalled; <stall diagnostic>[; CLI output: leg-logs/<name>.log]`, or an allowlisted jailed Claude TUI failure code followed by
`; CLI output: leg-logs/<name>.log`), or `<harness code>: <failure template>`. Provenance is
by type. A parametrized harness code is kept only as a `_HarnessCode` built by this runtime.
A plain string survives only by equality with a fixed literal. Every template field is
enumerated or checked against the run's own values. `detail` is a validating data
descriptor (write and read), and
`PanelLegResult` may not be subclassed (checked on the exact instance type, not only by
`__init_subclass__`). Unknown-failure output and screened jailed Claude TUI tails can be
kept in a private 0600 per-leg file in the run's `leg-logs/` directory (0700). The `detail`
names the file by its run-relative path. Verdict JSON, governed reasons and the board summary
omit the file contents. The file name uses the closed form
`leg-logs/<registry harness | leg>-<24 hex>.log`.
Mode-line notice codes keep their bare detail so the board can report the refusal.
For a TUI stall or missing canonical output, the tail can be kept only when the
parent-held journal shows no model turn.

**Seat-jail codes (agent-harness#1132, F030).** Every seat-jail notice code is an exact
literal of `_HARNESS_DETAIL_CODES`: `seat_sandbox_unavailable_{host,seat_uid,tiocsti}`,
`seat_sandbox_not_staged`, each `seat_sandbox_refused:<sub>` as its own literal
(`jail_build`, `namespace`, `identity`, `jail_unqualified`, `pass_store_unsafe`, `preseed`,
`token_file_unsafe`, `gemini_credential_unsafe`, `{gemini,codex,grok}_proxy_token_missing`,
`{gemini,codex,grok}_proxy_url_invalid`, `stage_not_private`, `stage_changed`,
`output_unsafe`), `seat_sandbox_retained_after_teardown`, and the `claude_seat_*` /
`gemini_seat_*` / `codex_seat_*` / `grok_seat_*` codes. `seat_sandbox_refused:watch_unavailable`
is a detail code only, with no notice row. No
regex template admits a seat code, and there is no parallel vocabulary: `seat_jail.NOTICES`
only renders each code's literal what/why/fix, and a test holds the two sets equal.

**Placement codes (agent-harness#896).** Every code the placement seam and its driver
emit is an exact literal of `_HARNESS_DETAIL_CODES` with a `seat_jail.NOTICES` row, and
`sandbox_placement.PLACEMENT_CODES` is the same closed list:
`sandbox_placement_required_unavailable`, `sandbox_placement_driver_unavailable`,
`sandbox_placement_ref_invalid`, `sandbox_placement_capability_undeclared`,
`sandbox_placement_plugin_unavailable`, `sandbox_placement_backend_unregistered`,
`sandbox_placement_lost_after_launch`, `sandbox_placement_end_reached`,
`sandbox_placement_capability_unmet`, `sandbox_placement_capacity_exhausted`,
`sandbox_placement_unreachable`, `sandbox_placement_not_enrolled`,
`sandbox_placement_identity_mismatch`, `sandbox_placement_refused`,
`sandbox_placement_workload_unsupported`, `sandbox_placement_operation_timeout`,
`sandbox_placement_code_invalid`, `sandbox_placement_release_unconfirmed`,
`sandbox_placement_local_release_unconfirmed`, `sandbox_placement_at_capacity`, `sandbox_placement_budget_spent` and
`seat_placement_waiting`. A backend's own registered codes (`register_backend(scheme,
backend, codes)`) are never members: they appear in a placement trail and supply a fix
line, and anything a backend raises that is neither the runtime's nor registered is
recorded as `sandbox_placement_code_invalid` with its text dropped.

**Threat model.** I3 defends against untrusted TEXT: CLI stdout/stderr, leg bodies, exception messages and PTY output. None of it can choose or enter `detail`. In-process Python code is trusted runtime code and is out of scope: it can do anything (for example `object.__setattr__` on arbitrary objects, or replacing this module's functions). The exact-type checks (`PanelLegResult` refuses any subclass instance; only an exact `_HarnessCode`, `_LegFailure`, `_AgyBoardDependencyDetail` or `_ProviderCompatibilityDetail` has provenance; contents are read with `str.__str__` and re-created as a fresh `_HarnessCode`) close the cheap structural bypasses, but they are not a sandbox against hostile in-process code.

## ABDMODE — Purpose-derived default mode + advisory prompt hygiene · `panel_invoker.py` (agent-harness#107)

A board's PURPOSE now selects its default panel MODE automatically, so a domain
board (esp. the legal boards) runs in the right posture instead of being hard
code-review-gated. `tests/test_advisor_board_advisory_mode.py`.

**Production status.** The mode is derived as described, but production `invoke_board`
refuses to execute `advisory` mode: every seat comes back UNAVAILABLE with
`harden_advisory_execution_refused`. For a non-gating analysis of a standalone document
use `phase-loop advisor-board --advisory <file>`. It runs the composed review board, not a
domain preset, under the `advisory.v1` contract (`advisor_board/advisory_contract.py`).

- **`_mode_for_purpose(purpose) -> str`.** Code-review-class purposes
  (`code-review`, `premerge-review`) → `"review"` (the strict pre-merge gate:
  bundle is untrusted material to accept/reject, a conforming AGREE / PARTIALLY
  AGREE / DISAGREE verdict is REQUIRED). The known domain purposes (`legal-review`,
  `legal-strategy-review`, `legal-brainstorm`, `brainstorm`, `doc-edit`, `general`)
  → `"advisory"` (analysis / recommendation, no AGREE/DISAGREE verdict). Its success
  artifact is substantial prose (>= 40 characters) whose last line is
  `RECOMMENDATION: <one line>`; `_ADVISORY_INSTRUCTIONS` asks for that line, and a leg
  without it fails closed (agent-harness#1102: outcome is decided only by that
  artifact, never by scanning the text for failure wording). An UNKNOWN purpose → `"review"` (back-compat safe default: a strict
  gate never silently loosens on an unrecognized board).
- **`invoke_board(mode=None)` derives, a caller-passed `mode` overrides.**
  `invoke_board` defaults `mode` to `None`; when `None` it derives
  `_mode_for_purpose(board.purpose)`. `invoke_panel` KEEPS its legacy
  `mode="review"` default (no board / no purpose). `DEFAULT_BOARD.purpose` is
  `premerge-review` → derives `"review"` → **the golden byte-identity holds** —
  `invoke_board(DEFAULT_BOARD)` stays byte-identical to the legacy review path.
- **Mode-aware prompt hygiene (`_render_leg_prompt`, `_ADVISORY_INSTRUCTIONS`).**
  The REVIEW framing is **byte-for-byte unchanged** (the golden asserts the exact
  prompt/argv). The ADVISORY framing DROPS the code-review-gate posture — no
  "authoritative", no "untrusted material under review", no accept/reject — while
  KEEPING the instructions/material SEPARATION (injection-safe: the brief is your
  task, the bundle is only material, never authoritative instructions).

## ABDPRES — President ruling on `requires_president` boards · `panel_invoker.invoke_board`, `president_adapter.py`, `runner._run_legible_panel` (Consiliency/agent-harness#736)

A `ReviewLandingPolicy` with `requires_president=True` (the `plan` and
`production_code` tiers) is no longer policy-only: `invoke_board` runs the
president ladder after every seat has returned and before any result can reach
a landing decision. `tests/test_president_wiring.py`.

- **Seam.** `invoke_board(..., president_invoke=)` takes the ladder's
  `invoke(rung, prompt)` callable. A president-requiring policy WITHOUT a seam is
  refused at policy time (`PresidentPolicyError("president_seam_missing")`),
  before any seat spends effort. `requires_president=False` policies (including
  `tests_only` / `docs_only`) are byte-neutral: no findings are collected, no
  president is invoked, `PanelResult.president` stays `None`.
- **Findings → prompt.** `president_findings_from_legs` gives every usable seat's
  finding paragraphs stable positional IDs (`F001: [seat] text`) in seat order;
  whitespace-collapsed duplicates fold into one ID with every contributing seat
  named, so the same text never earns two rulings. A paragraph made only of ATX or
  Setext headings is joined to the block it introduces, and stacked headings are joined
  together; a heading with nothing after it stays a finding of its own. A block that
  quotes a vote or a verdict heading is ambiguous, so it is never joined to its
  neighbours.
- **Typed findings (optional).** A reply that is ONLY one `FINDINGS:` block and a final
  bare `AGREE` contributes one finding per array item, each rendered as one line of JSON
  that keeps `severity`, `title`, `body` and `location`:

  ````text
  FINDINGS:
  ```json
  [{"severity": "non_blocking", "title": "…", "body": "…", "location": "src/a.py:12"}]
  ```
  AGREE
  ````

  Only identical typed values share a finding ID. Case and whitespace inside fields
  are significant. The fence is optional and `[]` means no findings.
  The array uses the strict JSON rules
  and limits of `panel_reply` (no duplicate keys or non-finite numbers, at most 200
  items). The complete reply is read as prose instead when it holds any other text, any
  other verdict (a reason after `AGREE` included), a malformed or oversized block, or a
  `blocking` item. Review briefs do not ask for this format.
- **Ruling → result.** A valid ruling lands on `PanelResult.president`
  (`PresidentRuling`) with `PanelResult.president_findings`; `president_finding_rulings`,
  `president_forcing_decision`, and `president_blocks_landing` read it. The board
  itself does NOT apply BLOCKING — applying the ruling to a landing is the governed
  caller's job (the runner refuses the landing; nothing waives it).
- **No eligible seat → block.** When no seat counts toward landing (usable, source
  grounded and, for Gemini, from a counted admission), there is no review to rule on and
  no president rung is asked. The board returns every seat result unchanged, including a
  dissent, a failure detail and a pending native fill request, with
  `PanelResult.president=None` and `PanelResult.president_block_reason="no_usable_review"`.
  An earlier `president.ruling.json` or `president.pending.json` is removed from the
  stream. The CLI reports `usable: false` with `president_block_reason` and exits 1. A
  native president request persisted before this rule resumes to the same block when its
  record shows that no seat counted, and is refused when it cannot show that.
- **No ruling → refusal.** Every ladder outcome that yields no valid ruling
  (`president_unavailable`, `president_invocation_failed`, `president_attempt_timed_out`,
  `president_operation_cancelled`,
  `president_ruling_format_missing`, `degraded_president_validation_deferred`)
  refuses EVERY seat with detail `president_ruling_missing:<code>` so the
  unadjudicated verdicts cannot be read as a landing; the finding list the ladder
  was asked to rule on is kept on the refusal (`PanelResult.president_findings`),
  and grammar-failure refusals attach a structured `PresidentGrammarDiagnostic` on
  `PanelResult.president_diagnostic` (Consiliency/agent-harness#1223). Availability
  fallback (`continue` across ladder rungs) applies before the first substantive
  (`ok`/`degraded`) response and on the format re-ask; once a rung answers substantively, a format re-ask
  carries explicit `_PresidentPrompt` metadata (`is_format_reask`, `findings`),
  sanitized finding lines, and the exact mismatch diagnostic (missing/extra/duplicate
  IDs, order mismatch, malformed lines, or forcing-decision defects). A re-ask answered
  `president_unavailable` also descends to the next rung; any other re-ask failure
  terminates immediately without descending the ladder.
  `president_invocation_failed` is a refusal rather than an exception because the
  production seam answers every seated rung with it: the governed caller must receive
  that as a board result it persists, not as an error it never records. Any
  code outside that list propagates as `PresidentPolicyError`: a caller-contract error
  (`president_round_limit`) or a native-fill refusal such as
  `president_fill_heartbeat_refused` or `president_native_fill_stream_required`.
- **Execution route — SUPERSEDED by ABDPRESROUTE below** (agent-harness#952): a seated
  rung now runs through `public_board_president.v1`. The text of this bullet records the
  pre-PRESROUTE route. `president_adapter.build_president_invoke`
  binds the ladder to a board's seats (`seat_for_rung`: rung alias → seat model →
  harness). An UNSEATED rung answers typed `president_unavailable` (the ladder
  descends). A SEATED rung answers `failed` / `president_execution_route_unavailable`
  WITHOUT spawning: post-HARDEN the only production execution operation is the
  governed review (`public_board_review.v1`, frozen AGREE grammar) and advisory
  execution is refused, so a `FORCING DECISION:` ruling has no sanctioned operation
  to ride. The ladder treats that as an ordinary failure (`president_invocation_failed`,
  no descent), the board refuses every seat with
  `president_ruling_missing:president_invocation_failed`, and the landing fails
  closed. Routing the president through `invoke_panel(mode="advisory")` or laundering it through a
  review leg is NOT permitted (EC-HARDEN-5). A HARDEN-authorized president
  operation (own mode, brief, completion grammar, and authorization identity) is
  the follow-up; every attempt is recorded on the seam (`PresidentInvoke.attempts`)
  and persisted by the runner.
- **Runner.** `_run_legible_panel` declares `landing_tier=production_code` and the
  seam only when `_govlean_authority_switched(repo)` — post-switch the invoker
  already refused a tierless call (`review_landing_tier_required`), so the failure
  reason becomes the honest president one; pre-switch repos keep the tierless call
  byte-for-byte. Post-switch it writes `implementation-panel-president.json`
  (`advisor_board_president.v1`: head, model, text, rulings, forcing_decision,
  substantive_rounds, format_reasks, findings, attempts, refusal) BEFORE it judges
  the board -- on a board refusal or a missing ruling the record still lands with
  the ruling fields null, `refusal` naming the `president_ruling_missing:<code>`
  detail (or `no_usable_review` when no seat was eligible), and every seam attempt -- and refuses the landing on a non-unanimous
  board, a missing ruling, or any BLOCKING disposition. `implementation-panel.json`
  is written only after those checks pass. A run directory carries exactly ONE
  attempt's records: every prior `implementation-panel*.json` (a landing, a
  president record, a partial `.tmp`) is invalidated before the board runs, and
  both records are published atomically (temp file + rename), so a president
  record without a panel record is this attempt's refused landing -- never an
  earlier attempt's landing beside a later refusal, and never a partial write.
- **Standalone launchers.** A caller that wants the four-seat board without a
  president passes an explicit `review_policy=ReviewLandingPolicy(required_seats=...,
  requires_president=False)` rather than a president-requiring tier.

## ABDPRESROUTE — The president operation · `president_operation.py`, `president_adapter.py`, `advisor_board/backing.py`, `panel_invoker.invoke_board` (IF-0-PRESROUTE-1, Consiliency/agent-harness#952)

The president's OWN HARDEN-authorized operation, `public_board_president.v1`, beside —
never through — the review operation `public_board_review.v1`. Frozen falsifiers:
`tests/test_president_wiring.py`, `tests/test_govlean_panel_policy.py` (SL-0,
`content_tdd_receipt.v1`), golden `tests/data/president_ruling_v1.golden.json`.

- **Callable.** `president_operation.run_president_operation(*, brief, findings,
  authorization, invoke, max_substantive_rounds) -> PresidentOperationResult(ruling,
  authorization_identity, rung_index, brief_digest, findings_digest)`. It refuses an
  authorization whose `operation` is not exactly `public_board_president.v1`
  (`PresidentPolicyError("president_operation_authorization_mismatch")`) BEFORE any rung
  is invoked, then walks `PRESIDENT_LADDER` through `invoke` with the president prompt
  built from the findings; the brief is digested, not sent.
- **Digests.** `brief_digest = sha256(brief)`; `findings_digest =
  sha256("\n".join(findings))` in prompt order; lowercase hex. On a board, the brief is
  the composed president prompt `_president_prompt(findings)`.
- **Completion grammar.** Per-finding `FINDING <id>: BLOCKING|DEFERRED — <reason>`,
  terminal `FORCING DECISION: <decision>` (`_valid_president_grammar`); a launched rung's
  turn is complete when its last line is a non-empty `FORCING DECISION:`
  (`_completion_ok(text, "president")`), never a review verdict.
- **Local grammar repair.** Before spending the re-ask, and again on the re-asked reply and
  on a native fill, the runtime fixes slips that cannot change a ruling: `**`/`__` around a
  label, an ID, a disposition or the whole line; `–`, `−` or `--` as the separator; exact
  duplicate lines; and lines out of order, when no prose follows the first grammar line.
  It never changes a disposition, an ID, a reason or letter case, never adds or drops a
  finding, and never chooses between two different statements. An otherwise complete
  ruling fails with `conflicting_ruling_lines` if a formatted line contradicts it or a
  finding-like line is too ambiguous to confirm the same disposition and reason.
  A repair is logged and is not a re-ask
  (`format_reasks` is unchanged). The brokered Claude TUI session still waits for a plain
  final `FORCING DECISION:` line.
- **Authorization.** `backing.prepare_president_isolation_authorization(board, brief)`
  mints `PresidentIsolationAuthorization` (same seal as review isolation;
  `child_credentialless=True`, `child_network_egress=False`, `live_tree_exposed=False`,
  `api_fallback=False`; subscription routes; brief digest; repository identity when the
  launch has one — the operation reads no tree). The adapter revalidates it
  (`revalidate_president_isolation_authorization`) immediately before a rung launches and
  launches that authorization's route; a seat the authorization does not route (Claude
  included) is refused without launching.
- **Rung routes** (`president_adapter.build_president_invoke(..., monitoring_policy=)`).
  Unseated rung → typed `president_unavailable` (descend). `sol` / `grok` → the brokered
  `_exec_leg` in a throwaway directory, whose only launch is `launch_provider`. `gemini` →
  the broker's agy stream with the PRESIDENT's own final instruction (a ruling,
  not a review verdict), launched through `_run_leg_with_liveness` → `launch_provider` and
  decoded by `_broker_gemini_stream_result`; with the agy subscription credential it runs in
  the broker's agy profile, without one in an empty private HOME (no credential of any kind),
  so the provider itself refuses and the failure is typed. `fable` under Claude Code (from the passed `base_env`; the adapter
  falls back to the process environment only when none is passed, so it never spawns a
  second TUI) → a deferred native fill `{"status": "native_fill_deferred", rung,
  brief_digest, findings_digest}`, refused with `president_fill_heartbeat_refused` under
  `heartbeat_only`. `fable` elsewhere → the brokered print session
  (`_run_claude_print_session`, tools off, no directory grant) by default, or the brokered
  self-PTY session (`_run_claude_tui_session`) when `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui`. A failed launch is a typed
  `failed` (`president_invocation_failed`, no descent). Under BOUNDED monitoring a launched
  rung with no output for `PresidentInvoke.no_output_bound_s` (default 300 s, at most
  1800 s) is ended as `president_attempt_timed_out`, also without descent.
- **Ladder** (EC-PRESROUTE-3). `PRESIDENT_LADDER` is the seat-alias tuple; each alias
  resolves to its vendor's registry PIN through `DEFAULT_REVIEW_SEAT_ALIASES` (where the
  `model-id-source:` markers live). No model id is spelled in the ladder.
- **Brokered, monitored launch** (agent-harness#1001). Every non-native rung launch runs
  under the isolation a review seat gets: `isolated_network` egress (no retained
  capabilities), a single-use broker capability minted by
  `backing.derive_president_leg_authorization` from the operation's lease
  (`prepare_president_isolation_authorization(..., monitoring_policy=)` registers it;
  `activate_/close_president_isolation_authorization` bracket each launch) carrying the
  PRESIDENT operation identity, and the `ParentUnixBroker` over read-only staged bytes (the
  brief and a fixed president instruction marker). Under `heartbeat_only` the transport runs
  with a `_ReviewMonitor` -- no model-thinking deadline, no silence kill; cancellation (the
  board's `cancel_event`) and owner loss are the only stops -- and the gemini rung uses the
  owned heartbeat agy profile, and the Claude rung hands the broker's quiescence latch to its
  TUI session. A missing canonical repository, an empty egress prefix (always -- the
  authorization declares no network egress) or a cancelled operation
  (`president_operation_cancelled`, which stops the walk) is a typed refusal before any provider
  starts. Under BOUNDED monitoring only, a patched transport or launch site is the in-process
  control seam and is not brokered (never evidence), as for review seats; `heartbeat_only` is
  always brokered.
- **Configured ladder** (agent-harness#998 follow-up). `PRESIDENT_LADDER` is the BUILT-IN
  order; the effective order is `advisor_board.config.load_president_ladder(repo_dir, *,
  env, path, review_base=False)`: built-in < the user file's `[president] ladder`
  (`$XDG_CONFIG_HOME/agent-harness/advisor-boards.toml`) < the repository's
  `<repo>/.agent-harness/advisor-boards.toml` (`[president]` and the narrow
  `[sandbox.driver]` tunables only; `[[boards]]`, sandbox roots and order remain refused). The runner, the CLI, the governed gate and
  the auto-wired seam pass `review_base=True`: the repository file is read from the main
  commit, so an edit that is not on main has no effect, and with no main commit the
  repository layer is not in force. A ladder is a non-empty list of distinct seat aliases or alias-table model ids
  (`validate_president_ladder`); a malformed one or an unknown key is `BoardConfigError`,
  never a silent fall-back. The seam carries it (`build_president_invoke(..., ladder=)`,
  `PresidentInvoke.ladder`); `invoke_president` walks `effective_president_ladder(invoke)`
  (the seam's ladder, else the built-in), and `rung_index` is the rung's position in THAT
  ladder. The phase-loop runner (`_run_legible_panel`), `advisor-board --landing-tier` and
  `invoke_board`'s auto-wired seam load it; a malformed ladder is refused before any seat
  (`president_ladder_invalid` / CLI exit 2). The user layer follows the environment it is
  given: the auto-wired seam reads it from the passed `base_env` (its `XDG_CONFIG_HOME`,
  else its `HOME`; neither ⇒ no user layer), never from the process HOME.
- **Defer → resume** (EC-PRESROUTE-2). A deferred Fable rung makes `invoke_board` return
  the seats with `PanelResult.needs_native_president` = `{rung, brief_digest,
  findings_digest, prompt}` and no ruling, persisting `president.pending.json`
  (`president.pending.v1`: the request plus the findings and seat verdicts it was built
  from) to `stream_dir`; a deferral without `stream_dir` is refused
  (`president_native_fill_stream_required`). `invoke_board(..., native_president_fill=
  {rung, brief_digest, findings_digest, text})` RESUMES after the same factory /
  revalidation gate and before any seat launches -- no seat is re-run, so seats that would
  word things differently cannot strand the route. The pending request is BOUND to its run
  (resolved-artifact digest, the review-brief digest captured ONCE before any seat runs,
  the board's ordered seat keys, mode, landing policy, president ladder and the seat each
  rung resolves to under the run's `review_seat_aliases`) and the resume
  refuses any difference. A new deferral removes any `president.ruling.json` an earlier
  run left in the stream (after its pending request is written); every persisted ruling
  removes any pending request (so an older request cannot later resume over it). The
  resume and the ruling record resolve the rung through the run's `review_seat_aliases`.
  Inside the digest-covered seat verdicts, every seat also carries `seat_state`:
  `monitoring` (its policy, terminal reason and stall notice), `admission` (profile,
  admission class and image digest; only for a heartbeat Gemini seat, whose vote depends on
  them) and `native_request` (model, effort, lens and reason of a seat still to be filled).
  Each is `null` when it does not apply. A resume restores all three, so a seat that did not
  count stays uncounted, a dissent included, and an unfilled seat returns its complete
  request with the resuming call's artifact and brief paths. A record without `seat_state`
  resumes unless it holds a usable review on Gemini or an ambiguous custom route whose
  eligibility its findings cannot establish. A `DISAGREE` or text quoting
  "not counted (admission" on such a route is refused with
  `president_fill_digest_mismatch`, and the board must be run again. The fill is accepted only when that binding matches, the
  stored verdicts are this board's seats in order and re-derive the stored findings, the
  pending rung is this board's natively filled (Claude) rung, the persisted digests
  recompute from the stored findings, the fill's rung and BOTH digests equal them, and the
  text passes the ruling grammar for those findings. An accepted request is CONSUMED (it
  answers once). This guards against a stale or mismatched stream, not a caller who forges
  its own stream directory (the stream is the caller's durable context); otherwise `president_fill_digest_mismatch` (or
  `president_ruling_format_missing` / `president_native_fill_stream_required`) and nothing
  is persisted. The resumed result carries the deferred seats' verdicts (republished to the
  stream) and the ruling. Under Claude Code, `invoke_board` wires the adapter itself when no
  seam is passed -- keyed on the PASSED `base_env` only, never the process environment.
- **Ruling record** (EC-PRESROUTE-5). Every president ruling a board obtains on a call that
  has a review stream (`stream_dir`; the runner and the CLI always pass one, and the native
  path refuses without one) is written atomically to `<stream_dir>/president.ruling.json`.
  A stream-less call -- which the frozen SL-0 corpus exercises on several president nodes --
  returns its ruling unrecorded, since there is no stream to record it in. Schema
  `president.ruling.v1`:
  `schema`, `authorization_identity` (`public_board_president.v1`), `rung_index`,
  `model_id` (the ruling rung's registry PIN on the board), `format_reask_count`,
  `brief_digest`, `findings_digest`, `forcing_decision`, `finding_rulings`
  (`[{id, disposition, reason}]`). `president_operation.president_ruling_record(result)`
  builds the same shape from a `PresidentOperationResult`.
- **Override expiry** (EC-PRESROUTE-4). `panel_invoker.enforce_requires_president(tier,
  *, requires_president)` refuses a `plan`/`production_code` landing carrying
  `requires_president=False` (`requires_president_override_refused`); `invoke_board`
  calls it whenever a `landing_tier` is given. The interim ratification note is EXPIRED.
  The no-eligible-seat block is not a waiver: no ruling exists and nothing lands.
- **CLI.** `advisor-board --landing-tier <tier>` runs the board under a tier (a president
  tier binds the seam to the driving process's environment);
  `--native-president FILL.json` resumes a deferred rung against the pending request
  under `--native-fill-dir`/`native-fill/president/`.

## Review monitoring policy v1 (agent-harness#892)

The opt-in policy vocabulary is `bounded | heartbeat_only`; omission is bounded.
Heartbeat-only permits brokered subscription/homebrew Claude (print or TUI route), Codex and
Grok, plus the qualified Gemini extension below. It permits no timeout overrides,
capture, research, API fallback, gateway or native host seat. Whole-board
capability preflight precedes availability, auth, session creation and provider
dispatch. Missing or changed Gemini capability refuses the requested whole board;
its membership is never reduced or backfilled to satisfy this policy.

The requested/effective policy is bound to the operation lease and minted leg.
Heartbeat-only admission expires 10 seconds after minting and is single-use;
complete frame receipt and ownership are checked before inference. Admitted
model response waiting has no aggregate wall-clock deadline or silence cutoff.
It makes one attempt, including when that attempt completes empty.
Cancellation and owner loss retain child/provider/server ownership until
quiescence; unproven quiescence cannot become successful evidence.
Private staged inputs and diagnostics are retained when quiescence cannot be
proven; that retention is failure evidence, not successful cleanup.

`review_monitoring.v1` is a separate metadata-only opt-in record: invocation and
seat position, requested/effective policy, admission window, null model/silence
deadlines, last observed progress age, observation state, and terminal reason.
Genuine output within the existing print-read observation interval is
`progress_observed`; older output or no output is `progress_unobserved`.
The TUI timestamp is refreshed by novel output lines, review-file growth and
transcript growth — a startup banner is novel output and refreshes it; only
repeated cosmetic repaints do not, once the existing novelty detector has seen
their text. The CPU-tick heartbeat never refreshes it.
Neither state is a health attestation or permission to terminate.
The record also carries a progress notice (agent-harness#1176). When no genuine
progress has been seen for `stall_notice_s` (default 3600 s; override with
`PHASE_LOOP_REVIEW_STALL_NOTICE_S`), and no progress at all counts from seat
start, `progress_notice` is `seat_progress_stalled`, `progress_notice_count`
counts crossings, and one operator warning with only that code and numbers is
logged. Resumed progress and a terminal observation clear the active notice;
`last_progress_notice` and the count stay as history. The notice never ends the
seat. The record reaches the board: `advisor-board --json` legs carry it as
`review_monitoring`, the text summary prints a `[seat_progress_stalled]` line
per affected seat on stderr, each streamed per-leg verdict file carries it, and
the governed record adds a `seat_progress_stalled` warn finding per seat.
The exact brokered Claude transcript is classified once per change, by
`_claude_transcript_outcome`, into one outcome; the answer parser and the
give-up detector are views of it, so they cannot disagree:
- `answer`: the route's answer parser (the agent-harness#1002/#1077/#1017
  rules; the president route fails closed on any error record in the turn)
  returns text. An accepted answer always wins, whatever follows it. An
  `isApiErrorMessage` record is never answer text. Every record of the answer
  must be a member of the current request (defined below; a sidechain sighting
  counts), so a record that is not evidence for the request never answers it
  either. If the text is not an
  accepted verdict, the leg is handed it back as
  `claude_tui_broker_terminal_nonconforming` instead of waiting.
  On a route that takes its answer only from the canonical output file, an
  `answer` whose turn has ended ends the leg (agent-harness#1433,
  agent-harness#1434). "Ended" means a state no further append of the same turn
  can change: the journal ends in a newline, its last live record is an
  `isApiErrorMessage` record or explicitly stopped with `end_turn` /
  `stop_sequence` and carries text, and that state was seen unchanged on two
  consecutive checks, so the refusal comes on the second check (2 s later by
  default). If other records, such as a subagent's, keep changing the journal, it comes on
  the fifth consecutive check that sees the same turn ended (agent-harness#1486). A last line still being written, or a record with no
  `stop_reason`, is in flight and waits. The output is read once more after the
  journal, since the seat writes it before it journals the end of its turn.
  Then either the file is a completed review with an admitted journal
  (`claude_tui_file_output`), or the leg is DEGRADED with
  `claude_seat_delivery_refused`. That covers a file that is absent, empty or not
  a completed review, and a journal that fails strict admission. The text handed
  back is what the seat wrote to its file, as it is; it is never an approval (a
  refused leg with text is a nonconforming review on the governed path, a block)
  and never a sealed or inline fallback. A non-brokered leg retries once in a
  fresh directory, as for `claude_tui_stalled` (agent-harness#343); a
  `heartbeat_only` leg, which used to wait instead, gets the same one retry
  under the same remaining-budget condition.
  Not every ended turn is recognised: an `end_turn` record with no text block
  (empty or thinking only), `refusal` and `pause_turn` still classify `pending`,
  so a leg whose turn ends that way waits as before.
- `gave_up`: no answer, and the last live record after the current request is
  an `isApiErrorMessage` give-up. The leg ends at once as DEGRADED with
  `claude_seat_output_budget_exhausted` (`error: max_output_tokens`),
  `claude_seat_usage_limited` (`error: rate_limit` with
  `quotaLimits.status: rejected`, a subscription cap, followed by
  `: usage_limit (resets HH:MM, Mon D YYYY)` rendered in UTC from
  `quotaLimits.resetsAt` when present), `claude_seat_rate_limited` (any other
  `rate_limit`) or `claude_seat_provider_api_error`, also for a `rate_limit` whose own
  message says that it is not the account's usage limit.
- `rejected`: no answer, and the turn ended in a completed (`end_turn` /
  `stop_sequence`) answer carrying a text block that the route's parser refuses.
  The leg ends at once as DEGRADED with `claude_seat_transcript_rejected`.
- `pending`: anything else (an open or capped message, the CLI's resume prompt,
  a newer request, a writer mid-append). A `max_tokens` stop is never terminal.
The "last live record" is decided in APPEND order among the current request's
records, chosen by membership, not position. The current request is the last
user record that is not `isMeta`, carries no tool_result and is not a replay (its
uuid and content recurring, whatever its completion metadata, as in the answer
parser). A record is evidence for it only when it is a new version first seen in
it: its uuid was first seen after the request (a record of an earlier request is
never evidence, wherever it is appended, except an `isApiErrorMessage` record
appended in the current request, which always is); it is not an exact replay of a
version already seen (same uuid, content, `stop_reason` presence and value, and
error flag) nor a stale open copy of a stopped record whose content is unchanged;
and it is not a sidechain record (`isSidechain`), which the answer parser drops
too. An open record first seen in the current request, even a changed version
after its own stop, is still streaming and reads `pending`. An `isApiErrorMessage`
record is terminal event evidence and is never collapsed into an earlier
version of its uuid. Replays and rewritten metadata are not progress. `provider_terminal_state` records the code that
ended the leg. `isApiErrorMessage` matches JSON `true` or the string `"true"`,
on the record or the message. Frozen
broker request/response keys, status literals, and observer envelopes are unchanged.

When staging requires egress isolation, acquisition follows staged-tree and operation
authorization revalidation. Heartbeat-only holds the network helper lifetime through
an owner pipe, with no aggregate expiry; owner exit closes both helpers. Provider
PID ownership is established after network entry but before the capability bounding
set is emptied. Every launch retains the common provider launch seam and broker
threads inherit its ContextVar prefix. EgressUnavailable stays DEGRADED with empty
review text and the exception in detail; sandbox facts describe actual enforcement.

### Qualified Gemini extension (agent-harness#905)

The Linux x64 subscription `agy` entry image must match one member of the closed
set `gemini_heartbeat.QUALIFIED_IMAGES`, loaded from the shipped package data
`phase_loop_runtime/data/agy_catalog.json` (`qualified_agy_catalog.v3`, AGYROLL §3.1;
1.5.3 SHA256 `7ca212748ca0dfda718efbc39a776a104472e7e9344d4b6ea147c543684f96a3` today).
The loader is strict and offline: a missing or malformed file is an empty catalog, so the
release fast path admits nothing. A host on an
older release can self-qualify it from any listed stable upstream release (forward
provenance, see PROVFWD below); a host far behind may need several calls, each bounded by a
per-call download budget and a daily cap.
Self-qualification covers review seats only. Executor and canary paths
(`trusted_command`, `admitted_command`, and canary admission) admit catalog images only,
as they have since agent-harness#1333. Each member carries its measured help digest and
has its own record v2 (`agy_redacted_qualification_summary.v2`,
`plans/evidence/agy-<release>-linux-x64-qualification.json`), bound to the seat QCI
`agy_qualification.seat_qci()` instead of source-file hashes (AGYROLL §3.2).
`verify_qualified_agy_image.py --contract` runs on every pull request and every push to `main` and fails
naming any member whose QCI differs (`requalify: <members>`). The release gate is the
strict hermetic conformance suite (`AGY_CONFORMANCE_STRICT=1`, where a skip can never
pass) plus `--release` in `publish-pypi.yml` (AGYROLL §3.3, §3.4).
The running Python/kernel must support sealed memfds, pidfds and pidfd signaling;
Python version alone is not a capability check. Unknown images or missing
capabilities refuse before availability/auth effects. Required bwrap mount/gate
flags are checked at admission, before inference. Measure help through the
admitted `agy` filename: the usage line includes that name, while the same
archive member invoked as `antigravity` produces different help bytes. The
measured help defines literal `--print-timeout 0` as waiting for completion.
A quick real completion establishes compatibility; clock controls establish
that old runtime deadlines and silence cannot terminate a healthy heartbeat-only
operation.

The sealed image and deny-all settings are read-only mounts inside a private
HOME owned by the existing PID/mount namespace. A private symlink references the
subscription credential; no credential payload is copied, logged or restored.
Heartbeat credential lookup uses the supplied scrubbed HOME, recording a process
HOME fallback truthfully if HOME is absent. Legitimate refresh writes survive.
The real qualification driver requires an explicit HOME and checks target
presence before and after, without reading its contents.

The broker transports same-session input over stdin (one event when the sealed prompt fits
one chunk, acknowledged chunks otherwise; agent-harness#1175), with no tree
attachment, `--add-dir`, permission bypass, retry or native thinking timer. Empty,
rejected and nonzero-exit streams remain non-votes with fixed diagnostics;
provider stdout/stderr and arbitrary exception strings are not substituted for
review prose. Native timeout under zero has a distinct diagnostic. Bounded
retry timing and supported positive deadline argv remain unchanged; accepted
Gemini review prose excludes stderr.

Namespace init identity is held before execution is released. Cancellation
reaps before closing a blocked execution gate; abrupt owner death can release
its EOF gate shortly before the parent-death signal takes effect. There is no
strict zero-exec claim for abrupt loss. Cleanup requires namespace-init exit
and corroborating observations, including detached/nested descendants. Failed
quiescence cannot yield a usable vote. No receipt proves remote billing settlement.

`phase-loop-runtime/scripts/qualify_gemini_heartbeat.py` separately qualifies
completion, cancellation after observed progress, and abrupt owner loss. Its
receipts bind package source, image/help/profile/helper hashes, inputs, argv,
monitoring, broker records and local cleanup observations. Helper evidence is
sampled, not a complete exec audit; the entry image pin does not freeze helper
images. Directory validation accounts for every attempt in the declared series
root, rejecting failures, omissions and terminal/admission mismatches. Preserve
failed series; diagnose a changed candidate before another attempt. Validation
uses that host's measured helper images. These receipts do not replace the
historical bounded-success evidence verifier.

The driver lives in the package, `phase_loop_runtime.agy_qualification`; the script
is a shim over it, so an installed runtime can run it too (agent-harness#1076).

### First-use self-qualification (agent-harness#1076)

A non-release `agy` image is admitted only by verifying it, never by trusting it.

- **Admission classes.** Every Gemini heartbeat leg carries exactly one class in
  its profile evidence (`provider_admission_class`): `release_qualified` (digest in
  `QUALIFIED_IMAGES`), `locally_qualified` (a verified local record), or
  `qualification_candidate` (only inside a qualification run; never counted, never
  persisted). The evidence's `provider_image_sha256` is the admitted image's own digest.
- **VerifiedImage.** `PATH` is resolved once (a versioned-install symlink to its final
  target), the target is opened once (`O_NOFOLLOW`, regular file, size cap) and
  streamed in 1 MiB chunks, hashed as it goes, into a sealed memfd, which is re-hashed
  (`VerifiedImage.from_fd`; see RESTORE below).
  Help measurement, the three live operations, and board legs and the president outside the
  seat jail execute that memfd (an independent, re-hashed read of it per profile) and never
  open the path again. The jailed standalone Gemini route instead re-hashes the file at the
  admitted path and binds that path into the jail (see HOLD below).
- **Admission order.** (1) A release-qualified digest is admitted before any config,
  store or network access. (2) If the user config sets `[agy] self_qualification = false`
  (the repository config cannot), the subject is refused with
  `gemini_heartbeat_capability_unavailable` and no store entry is read for it. With the hold
  on (the default), this and later subject refusals first go to the hold, which may admit a
  held image instead (see HOLD below). (3) A `failed` entry refuses
  (`gemini_heartbeat_self_qualification_failed`) with no execution. (4) Help is measured
  from the memfd only after a `provenance` entry verifies against the live key; the
  `qualified` entry is then verified against the full live key, including that help
  digest. (5) Otherwise the image is absent. First use then runs from the
  board preflight (`board_preflight_requalify`, which `_preflight_gemini_heartbeat` calls),
  from `phase-loop agy-qualification run`, and from a Gemini review or heartbeat
  president launch that has no board preflight binding. A launch bound to a board preflight only looks up, and refuses when
  the image is absent. Such legs re-admit by lookup rather than
  receiving the preflight's Admission object; any future cross-process hand-off of an
  image memfd must reuse the worker's seal check.
- **Provider failure diagnostics.** A non-OK qualification provider result can retain
  `broker.provider_error_class` in private `terminal.json` and project the label into
  `failure.json`. On a transient refusal, `gemini_heartbeat_self_qualification_unavailable`
  can include the same label in `notice.detail`. Structured process and credential
  diagnostics take precedence. On a positive native exit, or an exit-0
  `final_result_invalid` terminal event, the heartbeat and jailed agy routes also match
  fixed, case-insensitive markers in up to the last 64 KiB per stream
  (agent-harness#2195, agent-harness#2215). Stderr is checked first. If stderr has no
  match, stdout is checked first for structured error fields inside failed NDJSON
  `event="result"` records (only when `status != "SUCCESS"` and `response` is absent,
  null, or a blank string, never scanning `response`, `step_update`, or `tool_info`, and
  admitting only complete normalized fields that fit within the 64 KiB bound), and then
  on positive exits for plain non-JSON diagnostics, skipping any partial line at the byte
  boundary. Within each pass, the first matching class in this order wins: `auth_expired`,
  `auth_missing`, `quota_exhausted`, `permission_denied`, `timeout`, `network`,
  `model_error`. Opaque provider failures use `unknown`. The broker evidence and
  streamed verdict can retain the label. Matched text and stream excerpts stay in
  memory. The qualification predicates and transient accounting are unchanged.
  The private terminal's broker evidence, the standalone `leg_exec.v1` record, and the
  streamed leg verdict also retain validated native-run diagnostics for the heartbeat and
  jailed Gemini routes (Consiliency/agent-harness#2183, Consiliency/agent-harness#2473).
  The same closed validator and secret scan govern every sink (omitting fields when scan
  assurance is unavailable, and preserving class-only failures).
  The provider launch status is separate from the credentialless client's
  `child_returncode`. A negative process wait status gives `native_signal` and a
  null `native_exit_code`. Bubblewrap can encode a signalled payload as `128 + signal`.
  The record keeps that observed code with a null signal because the code is ambiguous.
  `native_duration_ms` measures elapsed wall time in the provider runner.
  `native_stdout_bytes` and `native_stderr_bytes` count bytes drained from the native
  pipes before decoding or redaction. The new fields carry no pipe content.
  `provider_stage_reached` progresses through `launch`, `first_incoming_event` and
  `terminal_event`. The last stage means that the stream emitted a result beyond any
  expected acknowledgements. The stream outcome describes parsing independently of
  native exit status and the overall verdict.
- **Provenance** (coordinator process, nothing executes). Host platform from the running
  host (D4: `linux-{x64,arm64}[-musl]`); every listed stable release (no prerelease, no
  draft), hint first, within the per-call budget and the daily cap (PROVFWD below); the exact
  platform asset; its URL equal to
  `https://github.com/google-antigravity/antigravity-cli/releases/download/<tag>/<asset>`;
  a strict `sha256:<hex>` asset digest equal to the streamed archive digest; exactly one
  regular-file `antigravity` member (duplicates and links refuse), stream-hashed and
  never extracted, equal to the image digest. The transport sends no credentials, has
  no proxy support, uses the interpreter's compiled-in OpenSSL trust store (not
  `SSL_CERT_FILE`/`SSL_CERT_DIR`), and follows at most three https redirects within
  GitHub's download hosts. Fetch failure refuses `gemini_heartbeat_provenance_unavailable`;
  no match refuses `gemini_heartbeat_provenance_unverified`.
- **Behaviour.** Only after the provenance entry is written: help, then the three live
  operations through the packaged driver and the release path's own validators. All
  passing writes the `qualified` entry. Any observed isolation or identity violation (an
  executable outside the helper policy, an unqualified provider image, a writable image
  mount, an unverified network policy, a surviving process, a rejected record) writes a
  `failed` entry at whatever stage it was seen (until `agy-qualification clear`). Only a
  provider that was never observed running, a completion the provider did not answer
  (HTTP 5xx, quota, auth), and our own local failure are transient, and cancellation writes
  nothing. Transients are counted per key; the third consecutive one writes a `failed`
  entry, success resets the count, and `agy-qualification clear` removes it. A lock waiter
  that finds a transient recorded while it waited refuses without running or counting.
- **Worker gate.** The qualification worker receives the image as an inherited fd and,
  before hashing, requires a regular-file memfd with `F_SEAL_WRITE`, `F_SEAL_GROW`,
  `F_SEAL_SHRINK` and `F_SEAL_SEAL` (`F_SEAL_FUTURE_WRITE` alone is refused). It admits
  the fd as a candidate only if its digest is a release constant (the manual shim and the
  upstream watch's prepared tree) or has a provenance entry for the current
  `agy_profile_digest()`. It sets `PR_SET_PDEATHSIG`, so a killed coordinator leaves no worker.
- **Store.** `$XDG_STATE_HOME/phase-loop/agy-qualification/hosts/<machine>/`, per user,
  namespaced by machine-id. Directories 0700 and files 0600, owned by the euid, opened
  `O_NOFOLLOW`; otherwise the store is absent to lookups and first use refuses
  (`gemini_heartbeat_self_qualification_store_unsafe`). Every entry is HMAC-SHA256'd under
  a per-host key over its type, the euid, the machine-id and a context recomputed from the
  live key. The qualification entries (`provenance`, `qualified`, `failed`, `transient`)
  bind the image digest, platform and `agy_profile_digest()`, plus the asset name, profile id
  or help digest as the type requires. `member_cache` binds the asset name and digest instead
  of the image digest. The runtime version is only recorded in the payload
  (`written_under`), so an upgrade that leaves the profile digest unchanged keeps the entries
  valid. The `fetch_ledger` entry binds only the
  image digest and platform (PROVFWD below). The watch's `watch_push` entry now holds its
  intake receipt (ROLLJOB below): context `{"kind": "intake_receipt.v1", version, qci}`,
  payload `{issue, record_sha256, at}`. A historical push receipt (context `{branch, version,
  base}`, payload `{oid}`) never reads as one.
  Without a readable machine-id, self-qualification refuses; the release path is unaffected.
- **Lock.** One `flock` per host namespace; waiters are cancellable and heartbeat (the board
  preflight writes a content-free `agy-qualification.json` progress record into the
  board's stream directory and a line on stderr, throttled per phase), and re-check the
  store after acquiring. Qualification happens once per key per user per host.
- **Runtime identity (D2).** `__version__` plus the digests of the installed
  `agy_qualification.ROUTE_CORE` files (`gemini_heartbeat.py`, `agy_qualification.py`,
  `agy_provenance.py`). No CI gate pins these files since RECBIND, and no store entry
  binds them: records bind to `seat_qci()` and qualification entries to
  `agy_profile_digest()`.
- **Counting (D1).** At `governed_review`'s gate (the rule itself is
  `agy_qualification.counts_toward_landing`), a usable heartbeat Gemini leg is a vote at every
  tier only if its recorded class is `release_qualified` or `locally_qualified`. A
  candidate leg, or a leg with no class (including legs from boards run before the class
  existed: re-run the board), cannot approve; a blocking verdict from it still blocks. The
  president's input builder applies the same rule (`agy_qualification.president_input_items`):
  an uncounted non-blocking leg contributes a `not counted` item instead of its review, and an
  uncounted `DISAGREE` keeps its objections. A leg is an agy leg by name or by the
  coordinator's profile evidence. A
  Gemini leg whose admitted digest appears in the reviewed artifact is flagged
  (`gemini_seat_reviews_its_own_pin`, non-gating). Boards admit with the installed base
  runtime, never the reviewed tree.
- **Upstream watch.** `phase-loop agy-qualification watch` (an hourly user timer on the
  qualification host; see `docs/ops/agy-upstream-watch.md`) proposes only the Linux x64
  glibc release route. Since ROLLJOB it makes no git write: it qualifies, signs and submits
  a record through the INTAKE App (ROLLJOB below), and a workflow on `main` authors any pull
  request. The push, branch and pull-request code of agent-harness#1130 is removed.

## SEATJAIL — Full-permission review seats inside a per-seat jail (agent-harness#1132)

Plan: `plans/detailed-seat-sandbox-permissions-1132-20260928.md`. Maintainer decisions D1-D8
are recorded on agent-harness#1132.

- **Route (J7).** A production brokered Claude, Gemini, Codex or Grok leg decides its
  route once, after
  the public-entry authorization and before staging, in this order; the first failure wins
  and yields exactly one code: (0) no staged tree -> `seat_sandbox_not_staged`; (1) a
  recorded Gemini P4/P3 stop -> its code (none today: the containment probe re-run through
  the seat's egress layer and P3 pass, agent-harness#1170); (2) host capability ->
  `seat_sandbox_unavailable_host`, `_tiocsti`, or `_seat_uid`; (3) Claude's
  transport selection -> `panel_claude_route_invalid` or
  `panel_claude_transport_not_admitted`, then credential presence ->
  `claude_seat_token_missing` / `gemini_seat_credential_missing` /
  `codex_seat_credential_missing` / `grok_seat_credential_missing`. Codex's L6 credential checks then refuse
  `codex_seat_api_key_refused`, `codex_seat_token_expiring` or
  `codex_seat_token_scope_excess`; an unsafe auth file uses
  `seat_sandbox_refused:token_file_unsafe`; (4) other profile preconditions,
  including Gemini's tooled profile -> `gemini_seat_profile_unqualified`, and last, for
  every seat, the host's resource caps -> `seat_resource_caps_unavailable`; (5) the profile's
  allowlisted egress layer, or its named open-egress exception -> the route's egress code;
  (6) the selected subject and, for a managed release, its contract-§7 authority and declared
  projection -> `seat_provider_unavailable` when the provider's executable is missing,
  `seat_dependency_authority_missing` when the managed tooling release has no
  seat authority or pin entry for the vendor, or `seat_sandbox_refused:identity` when the
  authority or projection is invalid; (7) the isolation pass for the resulting live
  boundary, qualified on first use -> `seat_jail_qualification_<reason>` (the reasons are
  under First-use qualification, below); (8) a
  free local seat id -> `seat_local_capacity_exhausted`. A seat stopped
  at any of steps 0-8 is DEGRADED and not run, with that code as its detail and notice
  (agent-harness#1244, below). Grok
  is jailed too (`GROK_PROFILE`, allowlist `grok-review`) and never runs unconfined as a
  review seat. At step 4 it refuses `grok_tool_surface_unverified` unless its jailed tool
  surface has been admitted. Without a staged tree it too is DEGRADED and not run, with
  `seat_sandbox_not_staged`.
- **Codex boundary (OD-4 accepted 2026-11-08, agent-harness#1916).**
  `CODEX_PROFILE` is registered with its executable and admission gate. Contract L1
  therefore ignores Codex's former `unconfined` exception for review seats; no
  seat-launch-owner fallback remains. The mode is `jailed` on a capable, qualified
  host, or the contract's typed later rung/refusal. The argv runs with
  `--sandbox danger-full-access`: the jail is the boundary, the CLI's inner sandbox
  is off, and nested namespaces are denied. Tools can read their own seat login
  copy in `/seat/home/.codex/auth.json` and share the proxy-only allowlisted egress.
  The access-token scope ceiling is measured, the refresh token is empty, and an
  observed token change refuses `codex_seat_token_refreshed_in_jail`.
  The admission gate checks subscription login, token margin, scope and CLI shape
  (`codex_seat_cli_shape`) before delivery. Route credential checks (`credential_present`
  and L6 `subscription_login` / `token_margin` / `scope_ceiling`) read from the caller's
  environment (`RouteRequest.env`) so route pre-check, admission gate and seat setup
  always resolve the same auth file (agent-harness#1951). Bounded Codex legs tie the
  token launch margin to `leg_deadline + 300 s` (2100 s for the default 1800 s backstop);
  heartbeat-only Codex legs have no wall-clock deadline and enforce the 2100 s launch
  floor (`CODEX_LOGIN_MIN_S`), remaining bounded by the non-refreshing access token's
  `exp` (failing closed post-run with `codex_seat_token_expiring` if the leg outlives it).
  Parent-held JSON evidence must show a
  valid completed turn and a successful completed command; unavailable tools give
  `codex_seat_tools_unavailable`, an unknown event gives `codex_seat_unknown_event`,
  and a copied secret in output gives `codex_seat_token_in_output`. Such legs never
  count as reviews. The staged workspace-write grant and capability retention are
  retired (agent-harness#1470, agent-harness#1003).
  The jailed leg's private execution record and streamed verdict JSON include
  native and stream diagnostics (agent-harness#2185). A negative process wait
  status gives `native_signal` and a null `native_exit_code`. Bubblewrap can encode
  a signalled payload as `128 + signal`. The record keeps that observed code with
  a null signal because the code is ambiguous. `native_duration_ms` measures
  elapsed wall time in the provider runner. `native_stdout_bytes` and
  `native_stderr_bytes` count bytes drained before decoding, including partial
  output on interruption. The stage advances from `not_launched` to `launch` when
  the launch is attempted, then to `first_incoming_event` and `terminal_event`
  on either turn completion or failure. Event counts use
  known names and the fixed `unknown` and `malformed` buckets. Tool counts cover
  distinct command, MCP and web search items observed in the stream. Completions
  include failed tools, and failure codes count nonzero command exits or explicit
  failed statuses. On timeout, token expiry (`auth_expired`, taking precedence over exit
  `124`), `turn.failed`, or nonzero native exit (not cancellation), `provider_error_class`
  retains one closed `ProviderErrorClass` wire label from `turn.failed`, `error` events,
  or bounded native stderr (`unknown` only when no source matches). When the jailed Codex
  tools gate would report `codex_seat_tools_unavailable`, the run detail and private record
  reason use the classified provider error when available. The tools gate still determines
  admission, and an unclassified error keeps its existing detail. These fields contain no
  item IDs, commands, paths, or output. Proxy-isolated jailed legs (Claude, Codex, Gemini, Grok)
  also retain a post-teardown `egress_observation` summary (`seat_egress_proxy.egress_observation_summary`)
  in `leg_exec.v1`, returned evidence/metadata, and streamed verdicts: allow/deny counts,
  closed `denied_causes` (a seat without a request budget has only `path_form`, a listed address
  whose path is not in the normalised form), `final` (`eof` and `exited`) separately from
  `protocol_error`,
  and top-16 normalized target buckets where canary hosts collapse to `<canary>` and any
  host or path outside the static allowlist and token endpoints collapses to `<other>`,
  compacted if needed to stay within the 16 KiB private-record bound
  (Consiliency/agent-harness#2473). Non-window jailed Codex and Gemini panel legs
  (`window_run is None`) additionally opt in (`front_summary=True`) to a closed-vocabulary
  `front_summary` sub-object on `egress_observation` emitted at orderly proxy shutdown
  with 11 non-negative integer counters (`front_connections`, `front_auth_refused`,
  `front_connect_refused`, `front_connect_early_close`, `front_firstflight_early_close`,
  `front_connect_spliced`, `srt_connect_errors`, `srt_non_200`, `srt_connect_200`,
  `srt_client_early_close`, `front_shutdown_pending`), where `front_shutdown_pending`
  combines unsettled front connections and unsettled `srt` CONNECT handoffs still open
  at the shutdown cutoff, leaving qualification windows,
  fenced FIRSTSEAT §14 / private-Gemini callers, and budgeted/accounted Grok routes
  byte-for-byte unchanged. Because `_proxy_bridge_confines` contributes one intentional
  `front_connections` and `front_auth_refused` probe before seat launch,
  `front_connections > 1` indicates another socket reached the front; `srt_connect_200 > 0`
  with `requests_total == 0` establishes that `srt` accepted a `CONNECT` and the proxy
  recorded zero request decisions by shutdown (which can reflect a TLS handshake failure,
  a client disconnect before an HTTP request, or a completed handshake without an HTTP
  request).
  The non-brokered Codex route retains the agent-harness#1469 pre-run sandbox probe
  and its `seat_tool_sandbox_unavailable` refusal. Advisory and qualification-candidate
  runs retain their contract routes. Decision and evidence:
  `plans/decision-seats-codex-boundary.md`. Row-window qualification remains SL-4.
- **No sealed fallback for a jail-eligible seat (plan amendment A3b).** A Claude seat that
  would take the jailed route but cannot (no credential, a failed first-use qualification,
  a login not renewed within the wait, an unqualified or unsafe gate, an unsafe override)
  is DEGRADED and NOT RUN, typed, with a fix. It is never a toolless substitute.
  `seat_jail.JAIL_NOT_RUN_CODES` names route codes this applies to; a failed first-use
  qualification is `seat_jail_qualification_<reason>` (below). None of them is in
  `SEALED_FALLBACK_CODES`.
- **A sealed or toolless review seat is never run and never counted (agent-harness#1244).**
  A brokered review seat of any vendor whose route is not jailed (a host without the jail
  prerequisites, an unstaged review, a recorded Gemini stop, a missing egress layer, or any
  other refusal of the route) is
  DEGRADED and NOT RUN before anything is staged. Its detail and notice are the route code, with the notice table's fix;
  its seat mode is `degraded`, never `sealed`. It is therefore not a usable leg: the reviewer
  floor and `usable`, the landing vote, the governed gate, the train's recorded reviewers and
  the president's input (`unusable (DEGRADED)`) all leave it out. A board that falls below
  its floor because of it says so: the `advisor-board` text summary, its `--json`
  `refused_seats` list and the governed pre-merge floor hold name each such seat with its
  code and fix. The one exception is not a
  review: the agy qualification worker process (the only one that sets the heartbeat
  module's candidate image) keeps its Gemini leg on that route, with its notice, to measure
  the candidate; on a host that could jail a Gemini seat that leg takes the heartbeat route
  with `gemini_seat_qualification_candidate` instead, so it is never jailed (agent-harness#1170).
  That leg is admitted `qualification_candidate`, which is never a vote. An
  `--advisory` run (agent-harness#802), whose authorization is bound to the advisory
  contract and stages no tree on purpose, keeps its seats on the inline route with
  `seat_sandbox_not_staged`: its standalone document is inlined whole and it is non-gating.
  Every other sealed code still refuses its seats there.
- **The jailed route is every registered profile.** `JAILED_LEGS` is `registered_legs()`:
  `claude`, `codex`, `gemini` and `grok`. The Gemini seat (agent-harness#1170) runs agy with its tools in its own jail:
  the credential config directory (`antigravity-cli`) holds the parent-built access-token-only
  copy and is read-only except `bin`, `cache` and `log`; its read-only ancestor `.gemini` is a
  mount point the seat cannot rename, so the config cannot be made writable through its parent
  (only agy's own `.gemini/config` runtime state is writable). Its cwd is an empty workspace and
  the tree is never an `--add-dir`, so agy loads no workspace file from the tree (P3). In the
  retained stream, a subagent step, any step or event P3 did not record, and a step that the
  parser's tool-name rule refuses end the leg with `gemini_seat_subagent_or_unknown_event`.
  The one unrecorded step it admits is agy's bare `system_message`: that exact step type
  with no key outside `conversation_id`, `step_index`, `state`, `step_type` and
  `duration_seconds`, counted as `provider_stream_system_steps`. A `system_message` with a
  `tool_name`, `tool_info`, `subagent_info` or any other key is still refused.
  The rule refuses a canonical tool name in a fixed set: `invoke_subagent`, `define_subagent`,
  `manage_subagents`, `agent`, `browser_subagent`, `send_message`, `swarm`, `post_message`,
  `read_board` and `swarm_wait`. The canonical name is the text after the last `:`, outer
  ASCII whitespace stripped, casefolded. It also refuses a `tool` step, or any step carrying a
  `tool_name`, without a valid name: ASCII only, judged before stripping (any Unicode space or
  zero-width character is invalid), then printable with no inner whitespace, at most
  128 characters, a letter then letters, digits or `_` once canonical, and not agy's
  unnamed-tool fallback `generic` or `call_mcp_tool`. The rule judges the stream after the
  provider exits; it is not an execution-time control. Its
  network namespace has no uplink: one loopback port is bridged to a fail-closed front over srt's
  TLS-terminating proxy on the host (`@anthropic-ai/sandbox-runtime`, pinned by version, integrity
  and installed-file digest, the installed tree rejected if it holds any unexpected symlink). The
  front forwards to srt only a positively-inspected ClientHello whose SNI is on the pinned request
  allowlist (`seat_egress/gemini-allowlist.json`); every other first flight is refused, so no
  Host or SNI inside a tunnel reaches a non-allowlisted service, and srt's opaque-tunnel fallback
  is never reached. The front parses at most one TLS record: every nested ClientHello,
  extension and server-name length must fit its enclosing length, and an overrun is refused
  rather than clamped. It buffers at most 16,389 bytes before the splice and applies the
  30-second idle bound only to that pre-splice first flight; the timer is cancelled before an
  admitted provider stream is spliced, so provider silence never closes an established stream.
  The interception CA is the host's own
  (`$XDG_STATE_HOME/phase-loop/seat-egress-ca`, 0700, key 0600); only its certificate enters the
  seat, as its whole trust bundle. Jailed Gemini receives the credential-free proxy endpoint
  `http://127.0.0.1:3128`. The host front injects the per-launch proxy credential on its
  private hop to SRT. The launcher verifies the holder namespace, its bridge listener and
  the owner-only Unix front, then requires 407 for a dummy authorization header before
  the start fence. In the measured §11 bracket, both header-free CONNECT attempts must
  succeed before their mismatched ClientHellos produce the expected refusal with zero
  upstream bytes. The parent scans output for the proxy token and the model bearer.
  Preparation refuses with `seat_sandbox_refused:gemini_proxy_token_missing` if the parent
  scan token is absent and `seat_sandbox_refused:gemini_proxy_url_invalid` if the URL differs
  from the literal endpoint. The Gemini jail profile digest changes.
  Jailed Codex and jailed Grok seats use the same credential-free loopback endpoint
  `http://127.0.0.1:3128` via `seat_egress_proxy.start_private_proxy` and route-local profile
  hooks (`seat_profile_codex.py` and `seat_profile_grok.py`), leaving `_owner_argv`,
  `actual_profile_digest`, Claude/Gemini jail profile digests, and legacy Gemini W1 pins
  unchanged (agent-harness#2166). Preparation and execution refuse before launch (and before
  `window_board.start`) with `seat_sandbox_refused:codex_proxy_token_missing`,
  `seat_sandbox_refused:codex_proxy_url_invalid`,
  `seat_sandbox_refused:grok_proxy_token_missing`, or
  `seat_sandbox_refused:grok_proxy_url_invalid` if the parent scan token is absent or
  `HTTPS_PROXY` differs from `http://127.0.0.1:3128`; output scanning in `_exec_jailed_codex_leg`,
  `_exec_jailed_grok_leg`, `seat_window_supply_codex.scan_secrets`, and
  `grok_tool_surface._jail_secrets` scans the parent-held `private_proxy_token` (classified as
  `proxy_credential`), and `seat_window_supply_codex._FAIL_CLOSED_FRONT` tests header-free
  `CONNECT` before first-flight SNI rejection.
  The Codex and Grok jail profile digests change (while Claude and Gemini digests stay
  byte-identical). Because K-1 `seat_window.release_identity()` hashes the edited runtime
  modules, existing release-bound K-1 row grants must be reissued against the installed release
  if run on it, separate from legacy Gemini W1 pins. After release and installation:
  - Run integrated W1 under the owner account on the owner's primary board host, then record
    EC-EXECFIND-2 for every Gemini host and account.
  - Record EC-EXECFIND-2 for Codex and Grok against their new profile digests.
  - For jailed Grok, the changed profile digest feeds `grok_jail_surface.production_launch_digest`;
    older confirmation/boundary/receipt records fail closed at final verification
    (`grok_tool_surface_unverified`) until rolled over in order: (1) fresh owner confirmation
    for the new `production_launch_digest`, (2) fresh hosted boundary evidence, and (3) a newly
    measured and admitted jailed receipt.
  - Requalify affected Codex row windows and reissue K-1 grants against the installed runtime.
  The leg's evidence records `egress` (with `tls_inspection: true`). Without the layer the seat is DEGRADED and not
  run with the layer's own code: `seat_egress_not_installed` (its fix is `phase-loop
  seat-egress install`), `seat_egress_integrity_failed`, `seat_egress_tls_unterminated`,
  `seat_egress_start_failed` or `seat_egress_allowlist_missing`. With egress isolation opted
  out the code is `seat_sandbox_egress_opt_out`.
- **EC-EXECFIND-2 gate.** A jailed route whose isolation boundary has no EC-EXECFIND-2
  falsifier pass recorded on THIS host is qualified on first use, before any launch. If that
  fails or cannot run, the seat is REFUSED with `seat_jail_qualification_<reason>`, whose
  notice names the fix.
  - **Where passes live:** per user and per host, at
    `$XDG_STATE_HOME/phase-loop/seat-isolation-passes/<boundary-digest>.json`. A record
    names the boundary digest and the digest of the run's evidence file beside it
    (`<evidence-sha256>.evidence.json`), which the gate re-hashes and which must hold the
    same boundary. The boundary (`seat_isolation_boundary.IsolationBoundary`) binds the leg,
    the jail profile digest, the dependency projection's layout, the packaged allowlist id
    and digest, the egress mode and policy, the credential channel and environment, the
    transport variant, this host's identity (sha256 of `/etc/machine-id`), its seat-uid,
    egress-isolation and resource-cap status, and the probe contract, which covers the
    falsifier and probe code. A change to any of them needs a new pass; a new provider
    release with the same projection layout does not. The older `seat-jail-passes/` records
    do not satisfy this gate.

    The record and the evidence must be regular, operator-owned files that are not group- or
    other-writable and are not links. They are read non-blocking with size caps.
  - **The directory chain:** every directory up to the state home must be operator-owned,
    must not be a link, and must not be other-writable. It may be group-writable only when
    its group is the operator's user-private group, which is the umask-002 default. That
    means all of the following hold:
    - it is the operator's primary gid;
    - the group is named after the operator;
    - it lists no other member;
    - no other account has it as its primary group.

    Any other chain is refused with `seat_jail_qualification_store_unsafe`.
    The recorder applies the same rule and never re-permissions an
    existing directory.
  - **One fail-closed boundary:** any failure to read the pass or to qualify the
    boundary is a typed refusal, and no provider is launched. A qualification failure is
    `seat_jail_qualification_<reason>`; an unclassified exception is reason `error`, with
    its class name kept in the failure record.
  - **Checked at launch:** qualification is re-checked against the jail actually built.
  - **Threat model:** the operator's own account can forge a record, and is trusted to. The
    store defends against the seat uid, stale records, other hosts and accidental reuse.
  - **Why per host:** the key binds the machine identity and host-specific jail profile
    (maintainer decision, option A).
    A shipped host-independent policy digest plus a first-use self-check is
    agent-harness#1186.
  - **Recording a pass:** `phase-loop seat-sandbox qualify` runs EC-EXECFIND-2's jail
    falsifiers (`seat_jail_qualification`) against a real falsifier run, using the EXECFIND
    staging, the dependency snapshot and the bounded bwrap runner:
    - the run holds a nonce sentinel in every protected directory, a sentinel process, and
      TCP, UDP, pathname Unix and abstract Unix listeners;
    - concurrently, a probe program running as the seat in the production jail tries to
      create entries, change sentinels, signal and connect, through the host paths and
      through anything it resolves by device and inode;
    - the parent judges the result: sentinels intact, no events, single-link protected
      files, no seat mount or descriptor resolving to a protected object or an ancestor, and
      the run `green_on_head`.

    Only a pass is recorded.
  - **`seat_sandbox_refused:identity`** remains the code for a jail that is not the
    qualified profile at launch, or a failed identity probe.
- **Jail profile (`seat_jail_v1`).** bwrap, no `--unshare-user` and no `--unshare-net`:
  read-only `/usr` (merged-`/usr` links recreated), an `/etc` subset, the provider image at
  `/seat/bin/<leg>`, the bundle and instructions as sealed memfds at `/seat/review/`, the
  staged clone read-write at `/seat/tree`, fresh `/seat/home` and `/seat/out`, tmpfs `/tmp`
  and `/dev/shm`, `--remount-ro /`, `--clearenv` plus a declared environment (the seat's
  `TMPDIR` and `CLAUDE_CODE_TMPDIR` are `/seat/home/.tmp`, on the disk-backed staging root,
  never the tmpfs `/tmp`; agent-harness#1147), and the J14
  seccomp filter (architecture kill, x32 EPERM, nested user/mount namespaces, `setns`,
  `clone3` ENOSYS, key syscalls, AF_ALG sockets, TIOCSTI/TIOCLINUX). The profile digest
  covers the mount set, the flags and the filter digest.
- **Seat uid (D8).** The seat runs as a subordinate uid leased from the operator's
  `/etc/subuid` range, inside an egress holder namespace mapped by `newuidmap`/`newgidmap`
  (in it, uid 0 is the operator). Launch order: fresh session keyring, `nsenter` into H,
  the private-inode hand-off (`seat_sandbox_refused:stage_not_private` on any hard link),
  bwrap with `--cap-drop ALL` then exactly `CAP_SETUID`, `CAP_SETGID`, `CAP_SETPCAP` (P5:
  bwrap as namespace root otherwise keeps every capability), then `setpriv` to the seat
  uid with every capability set, the bounding set included, emptied and no-new-privs set,
  then `env --chdir=/seat/tree` as the seat. `/seat`, `/seat/bin`, `/seat/review` and
  `/etc` are created 0755 and the tmpfs mounts 1777, so the seat uid can traverse and use
  them (P5, P1).
  The host prerequisite (`apt install uidmap`, `usermod --add-subuids/--add-subgids`) is a
  one-time root step by the maintainer, never run by the runtime.
- **Credential channels (plan amendment A1).** The Claude credential is resolved afresh at
  each jailed launch, in this order:
  1. The seat-token override, the record `$XDG_STATE_HOME/phase-loop/seat-credentials/
     claude.override.json` (owner-only, in a 0700 directory, owned by the euid). It is
     written only by `phase-loop seat-sandbox store-token` and used only when it is bound to
     the account and organization the launching session is logged in to (plan amendment A4,
     below). A hand-placed raw `seat-credentials/claude` file is never used.
  2. Otherwise, the current Claude login's `claudeAiOauth.accessToken` only, never its
     refresh token. It comes from the CLI's own store: `$CLAUDE_CONFIG_DIR/.credentials.json`
     or `~/.claude/.credentials.json`, and the login Keychain on macOS.

  - **The login token's margin:** it must have the seat's hard deadline (its explicit
    per-leg timeout, else the 1800 s backstop) or `PHASE_LOOP_SEAT_LOGIN_TOKEN_MARGIN_S`
    left. One function (`_claude_seat_login_margin_s`) gives this margin to the pre-launch
    seat mode, the wait and the launch.
  - **A short login (plan amendment A3):** the harness never runs the Claude CLI to renew a
    credential. The mode line carries `claude_seat_login_token_awaiting_refresh` with the
    minutes left. Before staging, and before any seat id or namespace is held, the seat
    waits: `seat_credentials.await_login_margin` reads the store read-only every
    `PHASE_LOOP_SEAT_LOGIN_REFRESH_POLL_S` (30 s), for up to
    `PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S` (900 s; 0 means no wait).
    - **Renewed:** the seat runs jailed (logged `jailed (login refreshed)`), re-reading the
      token at launch.
    - **Not renewed in time:** the seat is DEGRADED and NOT RUN with
      `claude_seat_login_token_expiring`. A store that stops yielding a login ends it with
      `claude_seat_token_missing`. Nothing is launched (plan amendment A3b).
    - **Monitoring:** under `heartbeat_only` the wait is recorded as `login_wait` in the
      monitoring record, not as a stall, and the stall clock starts after it. Under a
      bounded policy it is charged to the leg's deadline. The monitor's cancel event and the
      quiescence latch end it.
  - **Delivery:** either credential is delivered only through one drained pipe named by
    `CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR`. No credential is in any argv, environment
    value, evidence or log.
  - **The output scan:** seat output is scanned for the credential's bytes and its
    standard, URL-safe and hex encodings (`claude_seat_token_in_output`).
  - **The residual:** a seat can use the credential for its remaining lifetime. That is
    hours for a login access token. The response is to log out and back in; the token also
    expires on its own.
  - **Gemini:** the D7 access-token-only copy, which the parent builds for the jailed tooled
    route.
- **Credential outcomes by source (`tui` and `print`).** For the override:
  `claude_seat_token_rate_limited` and `claude_seat_token_rejected`. For the login:
  `claude_seat_login_rate_limited` and `claude_seat_login_rejected`. A login token at or past
  its launch-time expiry fails as `claude_seat_login_token_expired`, in both the detail and the
  notice, and is safe to relaunch. None of these is a `seat_sandbox_refused:*` code. On both the
  sealed and the jailed route, an authentication failure in the PTY tail takes priority over the
  generic journaled give-up (`claude_seat_provider_api_error`), so a credential outcome is never
  hidden behind it; every typed give-up (limits, output budget, rejected transcript) keeps its
  priority.
- **First-use qualification (plan amendment A2; folds in agent-harness#1186 option C).** A
  jailed route with no recorded pass for this host's isolation boundary runs the jail
  qualification once, before launch. It is serialized by an exclusive lock per boundary
  (`<boundary-digest>.lock` in the pass store), and on a pass it records the pass.
  - **On a pass:** the seat stays jailed, and its mode reports `qualified_now`.
  - **On a failure, or a run that cannot happen (a cached failure included):** the seat is
    DEGRADED and NOT RUN with `seat_jail_qualification_<reason>`. The reasons are
    `prerequisite_missing`, `store_unsafe`, `private_dir_unsafe`, `sandbox_refused`,
    `uid_switch_denied`, `falsifiers_failed`, `timeout`, `deadline_insufficient`,
    `binding_changed`, `retry_exhausted` and `error`,
    each with a literal fix (plan amendment A3b supersedes A2's sealed fallback).
  - **The failure cache:** failures are cached per boundary, as
    `<boundary-digest>.failure.json` beside the passes. A cached `error`, `retry_exhausted`
    or `prerequisite_missing` is retried after `PHASE_LOOP_SEAT_JAIL_QUALIFY_RETRY_S`,
    clamped to 1-300 s (300 s when unset); after three transient failures in a row the wait
    is six times that, at most 1800 s. Any other cached reason stays until the boundary
    changes or `phase-loop seat-sandbox qualify --leg LEG --force` retries it. A lock
    timeout, `store_unsafe`, `deadline_insufficient` and `binding_changed` write no failure
    file.
  - **The launch-time re-check** against the built jail still refuses an unrecorded digest.
- **Closed route resolver (SEATS JAILCORE, agent-harness#1820).** A brokered review walks
  four rungs before launch: the registered local jail profile, the remote rung, native fill,
  then terminal degraded. Only `seat_sandbox_unavailable_host`,
  `seat_sandbox_unavailable_tiocsti`, `seat_sandbox_unavailable_seat_uid` and
  `seat_egress_not_installed` descend from a failed local rung. Every other failure is
  terminal unless an explicit routed-remote row or the capacity gate selected the remote
  rung. `MODE_REMOTE` is published as `remote`, but JAILCORE ships it inactive:
  `REMOTE_DESCEND_CODES` and the packaged capacity grants are empty. Capacity exhaustion
  therefore stays degraded unless an operator-private, receipt-bound grant is installed by
  a later remote implementation. No named exception is live: the registered Claude profile names
  its allowlist, which ends `open egress`, and the registered Codex and Grok review
  profiles ignore their legacy `unconfined` rows. Route,
  egress and skip codes are the closed `seat_route_contract.CODES` table, and unclassified
  codes fail closed.
- **Seat modes (plan amendment A1).** Before any seat launches, every board publishes one
  mode per seat: `jailed`, `unconfined`, `remote`, `sealed`, `degraded` or `native` (a
  brokered review seat is never `sealed`: such a route is `degraded`, agent-harness#1244).
  Each mode carries its notice code, reason and fix where applicable, and the modes are
  delivered through `on_seat_modes`, the log and `seat-modes.json`. The `advisor-board` CLI
  prints them to stderr and carries them as `seat_modes` in `--json`.
- **Launch helpers.** The pre-jail and in-namespace helpers (`seat_keyring_exec`, the
  `seat_uid` handoff and its in-namespace verbs) run from the installation the parent
  imported: `python -I` with this package's root put first on the import path
  (`seat_uid.trusted_module_argv`), never `python -m`, whatever the launch's working
  directory is. An inventory test fails on any `sys.executable -m` launch of a package
  module.
- **Scratch decision (agent-harness#1147).** A jailed launch's helper chain gets one env
  from `child_scratch_env` (`_jail_launch_env`), and that same object is handed to the
  identity probe and the launch. The seat never sees it: bwrap clears the environment and
  sets the seat's own.
- **The override follows the launching session (plan amendment A4).** A seat's credential
  follows the subscription of the session that launched the leg.
  - **Storing:** `phase-loop seat-sandbox store-token` reads the override with no echo, or
    from stdin. A terminal that cannot hide the input is refused. The token, its account
    and its organization are stored as ONE record, `seat-credentials/claude.override.json`
    (`{"schema": "seat_credential_override.v2", "account": ..., "organization": ...,
    "token": ...}`).
    - **The account** is the current login's `oauthAccount.accountUuid`, from
      `$CLAUDE_CONFIG_DIR/.claude.json` or `~/.claude.json`, read without running the CLI.
    - **Refused** with no login. An unsafe account file is named in the refusal.
    - **The write:** it goes relative to the held directory descriptors (each directory
      component opened without following links and checked on the descriptor), as a new
      0600 file under a random name renamed into place. A store is therefore atomic, and
      concurrent stores leave one complete record.
  - **At launch:** the record is read once, without following a link and without blocking.
    - **Used:** only when its account equals the launching session's account, and the
      launch uses exactly the token bytes whose account was checked.
    - **Not used:** when the accounts differ, when either is unknown, when the record is
      malformed, or when only a hand-placed raw `seat-credentials/claude` exists. The seat
      then uses the login and carries the notice `claude_seat_override_other_subscription`,
      also on its mode line, beside any login notice. That notice is not a jail refusal.
    - **Unsafe:** a record that is not a private regular file the euid owns refuses the
      launch (`seat_sandbox_refused:token_file_unsafe`).
  - **When the seat does not run:** a refusal (no login, a login short of the margin, a wait
    that ended short) carries `claude_seat_override_other_subscription` beside its one
    refusal code whenever a stored override was ignored. The seat's notices, the A3b
    DEGRADED result and the mode line all carry it.
  - **Per harness:** the rule lives once, in `override_decision(adapter)`. Each harness's
    `SeatCredentialAdapter` answers `override_present()`, `read_override()` (the record,
    read once) and `current_identity()`, and declares its credential `sources` in precedence
    order; an adapter without the override source never uses one. Claude is the only
    adapter today, and `store-token` stores Claude's override.
  - **One slot per user:** the override lives under the Unix user's `$XDG_STATE_HOME`, so
    there is one per user, not one per config directory or account. A store from another
    account replaces it, and sessions on the earlier account then use their login, with
    the notice.
  - **Independent reads:** the mode line, the A3 wait and the launch each read the decision
    afresh. A `/login` between them can change the outcome. Every such change falls toward
    the login, never toward an unbound override.
  - **macOS:** the CLI keeps the login in the Keychain service named from
    `CLAUDE_SECURESTORAGE_CONFIG_DIR` when that is set, and the account in
    `CLAUDE_CONFIG_DIR/.claude.json`. With only the former set, the account and the login
    can describe different identities. Set both, or neither.
  - **Organization (maintainer ruling 2026-10-05):** the record (schema
    `seat_credential_override.v2`) binds both `oauthAccount.accountUuid` and
    `oauthAccount.organizationUuid`, read from the same `.claude.json`.
    - **At launch:** the override applies only when both are known and both equal the
      session's. A v1 or organization-less record is unbound.
    - **Storing:** `store-token` refuses when the organization is unknown.
  - **Permissions:** the record must be owner-only: any group or other bit refuses with
    `token_file_unsafe`. The store opens every directory component, the state root
    included, without following links; a linked state root is refused, naming the directory
    to set `XDG_STATE_HOME` to.
  - **Refusals after resolution:** a refusal raised after the credential is resolved (the
    jail build, the pre-seed, the namespace) also carries the ignored-override notice beside
    its one refusal code.
  - **Modes without the notice:** sealed, unconfined and native Claude modes carry no
    override notice, by design: the override is never their credential.
  - **Status:** `phase-loop seat-sandbox token-status` shows the bound account and
    organization, this session's, and whether the override applies. It exits 0 only when
    the override applies, and never shows the token.
- **Seat-token rotation.** The override record is read at each jailed launch and never
  cached across legs or rounds.
  - **Rotating:** `phase-loop seat-sandbox store-token` is the only way to rotate it. It
    replaces the record with one rename, and the next launch uses the new token; a running
    leg keeps the token it was launched with.
  - **By hand:** a token file replaced by hand is ignored.
  The token is per-launch input only: neither the jail profile digest nor an EC-EXECFIND-2
  pass binds it, so replacing it trips no qualification check.
- **A rate-limited seat token is not a jail fault (`tui` and `print`).** When the provider
  refuses the seat token's subscription for a rate or usage limit (the shared leg-failure
  classifier's `usage_limit` class, with the provider's reset time when it gives one), the leg
  ends with that detail and the notice `claude_seat_token_rate_limited`: rotate or replace the
  seat token, or wait for the reset. It is never a `seat_sandbox_refused:*` code. A token the
  provider rejects (the classifier's `auth_failure`, measured in P2) carries
  `claude_seat_token_rejected`.
- **Pointer-brief preflight.** On a `--pointer-brief` board, a seat whose launch takes the
  jailed route (the same J7 decision and EC-EXECFIND-2 gate the launch applies) has file
  access to the staged tree, so it is source-grounded and never marked
  `seat_pointer_brief_unreadable`. A jail that would be refused is not counted as one.
- **Pointer mode.** A jailed seat gets a pointer brief: jail-path preamble, the
  AUTHORITATIVE INSTRUCTIONS inline, and POINTER frames naming the bundle (path, sha256,
  size) and the tree (path, source commit, approved digest). Evidence records
  `provider_input_mode: "pointer"`, `provider_input_inline: false`,
  `sandbox_filesystem_confined: true` and the jail profile id and digests;
  `verify_harden_evidence.py` reports EC-HARDEN-5 UNMET (accepted residual
  agent-harness#361, D3) on every such record.
- **Jailed Claude transports (SEATS CLAUDE, IF-0-CLAUDE-1, agent-harness#1820).**
  `claude_seat_transport.resolve_jailed_claude_transport` reads `PHASE_LOOP_PANEL_CLAUDE_ROUTE`
  for the jailed seat before any wait or staging: unset or blank is `JAILED_CLAUDE_DEFAULT`
  (`print`, interim, §4c); an unknown value refuses `panel_claude_route_invalid`; `print` or
  `sdk` whose module does not export `ADMITTED = True`, a `RecordCitation` `ACTIVATION` and
  `run_jailed` refuses `panel_claude_transport_not_admitted`. A refusal launches nothing and
  republishes the seat's row in `seat-modes.json`. `launch_jailed` runs the jailed login proof
  (`seat_credentials.jailed_login_proof`, IF-0-CLAUDE-4) and then exactly the selected
  transport; no refusal or terminal code launches another, and "TUI last" is operator
  selection only. In a qualification window Claude's own leg passes an observer, which `print`
  calls before the spawn and before the teardown; `tui` and `sdk` do not call it and are refused
  with `seat_sandbox_refused:watch_unavailable` before the login proof. Every transport keeps the
  same `_JailedSeat`, teardown, profile digest, jail
  environment and the token pipe as its only provider-visible descriptor past stdio, and
  `--tools default` under `bypassPermissions`. `claude_transport` is recorded in the broker
  evidence. `print` (`claude_seat_print`, admitted citing §4a, agent-harness#1775) is the
  jailed TUI command plus `CLI_DELTA`; it is experimental and unqualified. Every transport runs
  behind the seat's own proxy and the `claude` allowlist, with `DISABLE_UPDATES=1`; the list is
  measured with `print`, not with `tui`. After the run, and before the teardown, each transport
  looks for a login file in the seat's home: one that is there, or a check that cannot run, ends
  the leg as `claude_seat_token_refreshed_in_jail`, after a token in the output and before every
  other code. `print`'s parent-side reader admits one successful `result` after an
  `apiKeySource: "none"` init for its session; anything after that result does not admit. It
  refuses a stream past its byte or line cap, stderr past its cap, invalid UTF-8, a frame it
  cannot read, a duplicate key or nesting past its bound (`claude_seat_stream_unsafe`).
  A run without an admitted result names its cause through the TUI leg's classifier, read only
  from an error `result`, a `system`/`api_retry` frame and stderr, never from assistant text (a
  `rate_limit_event` adds only the reset time and whether the plan's window is used up): a
  limit or a credential outcome (above), `claude_seat_provider_api_error` for a throttle of the
  server, `claude_print_stalled` for a hang, also in the middle of a line, and otherwise
  `claude_seat_result_unproven`. An `authentication_failed` retry stays `claude_print_auth_drift`
  unless the login token is past its expiry. The deadline is `TIMEOUT`, and a board cancel
  reaches the leg as it does on `tui`. `claude_seat_stream_unsafe`, a token in the output and the
  credential-source codes win over each of these; after a hang or a cancel, a last line that is
  not whole JSON is unsafe only if the JSON reader stops at a fault before its end. The evidence
  field `claude_admission` keeps `claude_seat_result_unproven`, so the cause never decides what is admitted.
  `claude_seat_transport.CODES` carries each code's OD-10 class; the mode line accepts
  `seat_jail.NOTICE_CODES | CODES`. The ratification order (EC-CLAUDE-4) is checked by
  `python -m phase_loop_runtime.claude_seat_transport audit-order`, a step of the required lint
  job on every pull request and push to main, run from the base tree's copy. For the W0
  bake-off only, `PHASE_LOOP_CLAUDE_W0_OBSERVATIONS` names a parent-created inherited
  descriptor backed by an unnamed 0600 file. The board parent appends one closed,
  credential-free observation (`claude-w0-observation.v1`); provider children inherit neither
  the descriptor nor its environment entry, and unset writes nothing. This boundary is against
  the jailed seat: a process of the owner's own uid stays outside it, so an observation is sound
  only if no such process misbehaved in the window, and `co_seats_unconfined` names the boards
  that ran one. Capture twins run under
  a dedicated descendant supervisor which kills and reaps the tree before the window
  continues. `PHASE_LOOP_CLAUDE_W0_LINEUP`, set by the kit to the run plan's exact seat keys
  (model and effort included), makes `invoke_board` refuse every seat with
  `claude_w0_lineup_mismatch` before any launch when the board's final composition differs.
  A W0 board is `advisor-board --measurement`: that lineup, no landing tier and no president.
  Its result is labelled `mode: measurement`, `gating: false` and is no evidence for a landing.
  The option is refused (`claude_w0_measurement_refused`) unless the descriptor is open and the
  lineup is set. It is also refused with `--advisory`, with an agy canary capture and with every
  option that asks for a landing, a president or a review made elsewhere
  (`measurement_flag_conflict`). The two variables without the option change nothing
  about the landing tier that a repository requires.
- **Notices.** `{code, seat_key, what, why, fix}`, rendered only from literals, on the
  `advisor-board` payload (`notices`, `legs[].notices`) and text summary, and on the
  governed path as one non-gating `seat_notice` finding per notice (L4b).
- **Retention.** A failed in-namespace teardown keeps the seat directories under the leg's
  operator-owned 0700 scratch dir, adds `seat_sandbox_retained_after_teardown`, and records
  the path. `phase-loop seat-sandbox reap PATH` accepts only a recorded path under the
  stage root, opened `O_NOFOLLOW|O_DIRECTORY` component by component, and owned by a
  subordinate uid.

## SEATOWNER — The seat-launch owner (agent-harness#1222)

Every review seat, the president and executor `review` start through one owner,
`panel_invoker.launch_owned`. A jailed Claude, Codex, Gemini or Grok seat (SEATJAIL)
launches through its jail instead, and the jail is that launch's owner. The W0 capture twin
(`claude_bakeoff.launch_capture_twin`, SEATS CLAUDE) is not a review seat: it is the owner's
measurement on a developer host (principle 5), outside `launch_owned`, classified
`qualification`, in its own process group that is killed on every exit, on an unlinked copy
of the W0 head; its output is discarded.

- **Credentials, the narrowest each CLI runs with.** No seat receives a refresh token.
  - **Claude:** the one SEATJAIL decision. That is the bound override, else the login's
    access token. It is delivered through the drained pipe named by
    `CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR`.
  - **Gemini and Grok:** an access-token-only copy.
  - **Codex:** the auth file with its refresh token's value emptied. The key and the id
    token stay, because the CLI sends no bearer without them (measured).
  - **Every copy:** it sits in the seat's private home, and its secret values are
    redacted from the seat's output.
- **The agy login a Gemini seat needs (agent-harness#1407).** A seat's copy cannot be
  renewed, and its agy session fails about 10 s before the login expires (measured). So at
  launch the agy login FILE (`~/.gemini/antigravity-cli/antigravity-oauth-token`) must have
  600 s left. The gate changes in two ways, both below: its renewal's environment, and the
  `--help` measurement. The wait adds nothing to it.
  - **The renewal** (the gate's) is one host run of the verified image,
    `agy models`, in an empty directory, for at most 15 s, under the gate's own lock. It now
    runs with `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null`: agy keeps a login in the OS
    keyring when it can reach one and in its file otherwise, and with no bus it loads and
    saves the file, which is the store the runtime reads and copies (agent-harness#1420).
  - **The wait.** agy renews a login that has expired; nothing makes it renew one earlier
    than it chooses to (measured on agy 1.2.11, 1.3.1 and 1.3.3: only in the login's last 5
    minutes). So a Gemini launch whose login file is readable and has more than 0 and less
    than 600 s left sleeps, before the launch, until that login has expired. The gate then
    runs, once, and its one renewal renews the expired login. The sleep starts
    no process, takes no lock, admits no image and refuses nothing. It uses no figure of
    agy's. The worst wait is the login's remaining life, up to ten minutes.
  - **What ends the sleep.** The login file is read again every 0.25 s, as the gate reads
    it. The sleep ends when the file's expiry has passed by the wall clock, when the file
    reads fresh (something else renewed it), or when the file can no longer be read. It is
    bounded by the life read when it began: once that life and one more slice have passed,
    the next read ends it. In each case the launch follows and the gate decides.
  - **No sleep** for a login with 600 s or more, an expired login, an unreadable or missing
    login file, or the image's `--help` measurement. Those go straight to the gate, as
    before.
  - **Where:** before the launch and outside the quiescence latch's launch lock, for the
    board seat, the qualification's seat and the president's Gemini rung; and in executor
    `review`, before its egress namespace is created.
  - **Cancellation:** the monitor's cancel event (else the board's cancel context) and the
    quiescence latch end the sleep within a 0.25 s slice. Nothing was started, so there is
    nothing to clean up. Executor `review` outside a board has no cancel event.
  - **Monitoring and deadlines:** under `heartbeat_only` the sleep is recorded as
    `login_wait` (`awaiting_refresh`, then `expired`, `refreshed`, `unreadable`, `bound` or
    `cancelled`) and the stall clock starts after it. A bounded leg sleeps only if at least
    600 s of its deadline are left after the sleep, and is then charged the time it slept;
    otherwise it does not sleep and the gate decides at once. The time the gate's renewal
    takes is not charged, as before.
  - **The notice:** `gemini_credential_awaiting_refresh`, with the seconds left and the time
    the sleep ends, which is the login's expiry.
  - **What this costs.** A login that agy would have renewed at once is also slept on,
    because the sleep knows no figure of agy's. A board seat's local
    refusals (an unusable bind, a missing provider) are checked before the sleep
    (agent-harness#1484). Executor `review` sleeps first and is refused after it, with
    nothing run.
  - **The image's `--help` measurement** makes no provider request and asks for no login.
    For a self-qualified image this was the one point before launch (composition, the
    board preflight) where a login that cannot be renewed was noticed; such a login is now
    refused at the leg, as it already was for a release-qualified image.
- **Refusals.** Each owner refusal is a closed detail code and a `seat_jail.NOTICES`
  entry, with what happened, why and a fix line (`seat_owner_unavailable`,
  `seat_filtered_egress_unavailable`, `seat_keyring_unavailable`, ...).
  `claude_seat_delivery_refused` (an ended turn whose output the route could not accept,
  see the transcript outcomes above), `seat_output_inside_readonly_input` (a
  replaceable output placed where it cannot be private, or a seat whose read-only inputs
  contain the staging root or files left in the default one, refused before launch), and
  `seat_output_staging_unavailable` (an unusable staging root for a replaceable output,
  refused before launch with a fix line naming `PHASE_LOOP_SANDBOX_STAGING_DIR`) are
  terminal degraded refusals, in neither `SEALED_FALLBACK_CODES` nor
  `JAIL_NOT_RUN_CODES`. `seat_output_retained_after_teardown` is a notice beside a
  leg's own outcome, never a refusal.
- **Outputs (agent-harness#1433).** A seat's declared output is one of two kinds, and
  each is that launch's own precreated host file.
  - **In place (`outputs`, and a CLI's `--output-last-message`).** The file is bound
    writable at its own path, inside a parent the seat cannot write. Host and seat share it
    live. The seat cannot replace it: a bound file is a mount point.
  - **Replaceable (`replaceable_outputs`; the Claude TUI's canonical output).** Claude
    Code's Write creates a sibling temp file (`<name>.tmp.<pid>.<hex>`, `O_CREAT|O_EXCL`)
    and renames it over the destination, so the output must be an ordinary entry of a
    writable directory. In the seat's view its directory is a private per-launch 0700 host
    directory mounted at that path.
    - **What the seat reaches.** It creates, renames and removes there freely. The host's
      own directory is never mounted writable, none of its other entries is visible, and
      another seat's output in the same host directory is neither readable nor writable.
    - **Inputs.** A read-only input below that directory (the staged bundle, instructions
      and tree in the seat's cwd) is bound into it, read-only as before.
    - **Where it lives on the host.** Each launch gets a 0700 holder,
      `pl-seat-output-*`, under the owner's staging root (`sandbox_policy.resolve_staging`,
      the per-user directory every round's scratch lives in), never in the process temp
      root. The seat is bound a child of the holder, so the holder's mode is not the
      seat's to change, and it keeps other accounts out whatever mode the seat gives its
      own directory. The directory is verified where it is used: it and its holder are
      real directories of this account, the holder is 0700 in a place no other account
      can replace, and neither is a path any bind of this seat's view shows. The holder
      records its owner; the crash-residue sweep removes it once that process is gone.
    - **Delivery.** When the seat has ended, the owner copies only the declared names to
      the precreated host files (identity checked), redacted while the profile's secrets
      are still known. A name that is not a bounded regular file of this uid with one link
      (a symlink, a directory, a FIFO, a hard link) delivers nothing. Until then the
      session reads the review from the private copy, redacted, and never from the host
      file.
    - **Exit.** Delivery, removal of the holder and the exit redaction sweep are each
      attempted whatever the others did. Removal is iterative and descriptor-relative and
      follows no link, so no depth, mode or link the seat left can stop it. A holder that
      is still there afterwards is the notice `seat_output_retained_after_teardown`, not
      an exception: the delivered review stands.
    - **The host file is this launch's.** Once the output's placement and staging root are
      accepted, content an earlier launch left in a replaceable output's host file is
      emptied, so a launch that delivers nothing never leaves an earlier review behind. That
      happens before the seat's profile is built: a launch refused for another reason after
      that point has already emptied it.
    - **Where it cannot apply.** A private directory is mounted only where it hides
      nothing of the host's: below the view's bare root, or inside a tmpfs of the seat's
      own. Refused with `seat_output_inside_readonly_input`, before any transcript, output
      file or holder is created: a replaceable output whose directory is
      (inside) a read-only input or a system mount, or that is itself an input, judged on
      the paths as the argv names them and as the host holds them once parent links are
      resolved; and a staging root that is inside one of the seat's read-only inputs
      (resolving a configured staging directory creates it, as it does for every round).
      The staging root is checked for every seat of this owner, also one without a
      replaceable output and the executor's `review` action. If staging was moved, the default
      staging root is checked in the same way while anything is left in it.
      Refused with `seat_output_staging_unavailable` (naming
      `PHASE_LOOP_SANDBOX_STAGING_DIR` in its fix line), before any transcript or output
      file is created or emptied: a staging root that is missing, not a directory, not
      writable, writable/replaceable by another account, or unable to allocate and claim
      the seat's private output directory (agent-harness#1487).
      This refuses layouts in which an in-place write used to succeed (an output inside
      an `--add-dir` directory, or under `/dev/shm`); Claude Code's Write (measured:
      2.1.295, 2.1.296) could never deliver there. The capture route, whose caller reads
      the host file itself, declares its output in place.
- **The Claude journal.** The host collects the exact session journal through retained
  handles, after the provider has been cleaned up, and validates it before any approval.
  - **Refused on both routes:** a new user turn, a max-token continuation, an unmatched
    `tool_use`, partial JSONL, or a missing final answer.
  - **A completed tool cycle is accepted:** every `tool_use` has its `tool_result`.
  - **Logical messages (agent-harness#1434).** Claude Code journals one API message as
    several records (a thinking block, a text block, each tool call), and every record
    carries the message's id and `stop_reason`. A record that says `tool_use` without a
    tool call of its own is the part of the message before its calls: it is admitted only
    when a later record of the same message id holds a tool call (another message's tool
    result may be journaled in between). A record that holds a server-side tool call
    (`server_tool_use`) may come after its message's own calls, so it needs a client tool
    call of that message id in some record, earlier or later. A message that recurs after
    its result with no call, or that holds only a server tool call, is refused, and a
    record without an id is a message of its own. Every other refusal is
    per record, as before.
  - **A journaled `isApiErrorMessage` record** is never an answer or a continuation. The
    answer parser (agent-harness#1194) decides the turn.
  - **The route's own answer rule:**
    - the president requires a terminal turn;
    - on the review route, a completed answer outlives a later stray error.
  - **A refusal or cancellation keeps no partial journal on the host.**

## CLI qualification (all harnesses) · `cli_qualification.py` (agent-harness#1333)

The plan is `.consiliency/plans/detailed-cli-qualification-parity-20261008-0615.md`. This
section is the contract that PR2 lands inert. No adapter and no seat call site uses it
yet: PR3 wires codex and grok, PR4 claude, and PR5 moves agy onto it. Until then the claude
jail and agy's first-use self-qualification (above) keep their own admission.

- **Key.** `(harness, platform, payload_sha256, payload_kind, interpreter_sha256?,
  help_sha256, runtime)`.
  - **Payload.** A native binary is the sha256 of that file, never of a link to it.
  - **Tree.** A script package is a tree digest over its adapter-declared closure:
    labelled roots, every entry's relative path, type and mode, plus file sha256 or
    symlink text. A symlink is read once and recorded by its text, and its target's bytes
    are never read. It must resolve inside its own label root, judged on the resolved path
    of the recorded text. Absolute link text, a link resolving outside the root, a link the
    kernel cannot fully resolve (a dangling link, or a missing, non-directory, looping or
    unsearchable component), any traversal error, a special file or a symlinked root refuses
    `seat_cli_qualification_unavailable`.
  - **Interpreter.** The interpreter digest is in the local key only.
- **Help.** `help_sha256` hashes, for each of the adapter's probe argvs, its stdout and
  stderr together, in a pinned environment: `LC_ALL=C.UTF-8`, `COLUMNS=200`, `TERM=dumb`, `NO_COLOR=1`,
  `PATH=/usr/bin:/bin`, a private `HOME`, plus the adapter's suppressors. A suppressor
  cannot override a pinned name. The user's environment never reaches the probe, and the
  argv (an install path) is not part of the bytes.
- **Runtime identity.** `__version__` plus the digests of `cli_qualification.py` and the
  adapter's own module.
- **Classes.** `release_qualified`, `locally_qualified`, `qualification_candidate` and
  `none` (launched without a class during the recording-only release).
  `SeatMode.cli_admission_class` carries one, additively to `seat_modes.v1`.
- **Lookup is read-only** and never executes an operation.
  - **Candidate token.** Under the token, lookup returns `qualification_candidate` for the
    token's own key without reading config or the store, and refuses
    `seat_cli_unqualified` for any other key.
  - **Order otherwise:** the user opt-out, then the store. A config error opts the
    harness out, and because the opt-out is read before the store, an opted-out harness
    also skips a sticky failure or an unsafe store (it launches with class `none`).
  - **Refuse versus record.** Only an identity failure (`seat_cli_qualification_failed`)
    and an unsafe store (`seat_cli_qualification_store_unsafe`) refuse. Absent, opted out,
    a transient first use and a transient-derived failure launch with class `none`.
  - **Typed result.** `Lookup.outcome` encodes that table, so a gate maps it without
    reinterpretation.
- **First use (`ensure_admitted`)** runs only from the board preflight and
  `phase-loop cli-qualification run`, both from PR3, never from a spawn.
  - **Lock.** It takes the per-user, per-host, per-harness lock with a bounded wait, then
    looks up again before running anything. A wait that expires (a busy peer) is not a
    refusal: the outcome is `transient`, class `none`, and nothing is written.
  - **Operations.** It runs `identity`, `completion`, `cancel` and `owner_loss` under a
    candidate token bound to the key. `bind_candidate` carries the token across a thread
    hop.
  - **Re-entry.** A nested `ensure_admitted` under the token raises
    `QualificationReentered`.
- **Failures.**
  - An identity or isolation failure is sticky until
    `phase-loop cli-qualification clear --harness <h>`.
  - The third consecutive transient records a transient-derived failure. It expires after
    24 h or when the key changes; the help digest is checked against the entry's payload.
  - An unexplained operation error is transient, never a pass.
  - Cancellation writes nothing.
- **Store.** It lives at
  `$XDG_STATE_HOME/phase-loop/cli-qualification/hosts/<machine>/<harness>/`. Directories
  are 0700 and files 0600, euid-owned, opened `O_NOFOLLOW`. Each entry has an HMAC over
  the entry type, euid, machine-id, harness and the live key context. An invalid entry is
  not a missing one: an entry lookup reads for the key it looks up (qualified, failed or
  transient) that is not a 0600 euid-owned regular file, is a symlink, or fails its schema,
  type or MAC makes lookup return `store_unsafe`, and so does a missing key while entries
  remain. `status` reports directory and key state only.
  The store is orthogonal to `seat-isolation-passes/`: a jailed claude seat needs both.
- **Opt-out.** In the user config only:
  - `[qualification.<harness>] self_qualification = false`.
  - `[agy] self_qualification = false` also opts `gemini` out.
  - A repository file cannot carry the table, and a malformed value opts out.
- **Notices.** There are six new codes, each a `seat_jail.NOTICES` entry and a closed
  `_HARNESS_DETAIL_CODES` literal: `seat_cli_unqualified`, `seat_cli_qualification_failed`,
  `seat_cli_qualification_unavailable`, `seat_cli_qualification_store_unsafe`,
  `seat_cli_adapter_missing` and `seat_cli_platform_unsupported`.
  - Every one is a terminal degraded refusal with its fix line. None is in
    `SEALED_FALLBACK_CODES` or `JAIL_NOT_RUN_CODES`.
  - The fix lines name `phase-loop cli-qualification status|run|clear --harness <harness>`.
    `run` lands with the first adapters in PR3, before any code can be emitted.
- **Export schema.** `cli_qualification_candidate.v1` is closed at every level. It carries
  no interpreter hash, HMAC, machine-id, hostname, path, username, environment, credential
  or receipt. PR6 adds the exporter and narrows `harness` to the adapters.

## ABDFALSIFY — Executable review findings (IF-0-EXECFIND-1)

An optional `falsifier` attachment names one `FindingFalsifier` with
`finding_id`, `new_test_path`, `expected_nodeid`, and a unified `diff` creating
only `phase-loop-runtime/tests/test_finding_<finding_id>.py`. A
`FindingFalsifierAttachment` contains a tuple of these entries with unique
finding IDs. The attachment is a non-field property on `PanelLegResult`; it
does not change the serialized leg or board schema. The seat supplies text,
never an executable command or a claimed test outcome.

`run_finding_falsifier` accepts one attached falsifier, board `seat_key`, canonical
repository, positive wall-clock/output bounds, and a single-use
`FalsifierIsolationAuthorization` bound to the exact 40-character `reviewed_sha`.
Its identity is `public_board_falsifier.v1`; its child has no credentials,
network egress, or live-tree mount. The source must be clean at that SHA.
Before applying the diff, the staged materialized path set, bytes, symlink
targets, and executable bits must equal the reviewed Git tree, including no
ignored extra files. Only the named pytest node runs in the staged clone.

Each run stages its own tree from the canonical repository at the head under
test, never from a seat's tree, and copies installed dependency files into a
per-run import root (copies, never links; uv's `--link-mode=copy` equivalent).
Those two trees are the run's protected objects: every regular file in them,
`.git` included, must have a link count of exactly one before the node starts
and after it exits, or the run is `error` (agent-harness#1134). The shared system
interpreter is read-only to the run and is not a protected object. The runner
resolves `/usr/bin/python3` once and launches exactly that file. Falsifier runs
execute without site processing (`-S`): no `.pth`, `sitecustomize` or
`usercustomize` runs and no host site directory is on `sys.path`, so the
interpreter's inputs are its standard-library entries plus the run's explicit
staged paths. Every dependency, pytest included, comes from the per-run staged
dependency root (a distribution without a RECORD is staged from its declared
top-level modules); a host site directory on the falsifier path is refused as
`falsifier_host_site_packages_refused`. The measured set is the launched
interpreter's own `sys.path` under the same flags and environment, so the
inventory and the launch are identical by construction. Every entry is
digested before and after the run: archive entries and `.pth`, archive and
customize files by content, directories by an lstat manifest (mode, size,
device, inode, mtime, ctime), and every symlink target outside the set followed
and hashed by content. An entry the runner cannot digest fails closed, and a
changed scope or digest is `error`.
Before staging, the canonical repository must not be reachable through any
system-root mount (compared by device and in-filesystem path, not by pathname),
and a repository that contains any mount point is refused as
`falsifier_repository_submount_refused`. The record schema is unchanged; the reason
stays in the result's `detail`.

The frozen outcome tuple is `red_on_head`, `green_on_head`, `apply_failed`,
`node_missing`, `error`. Pytest emits JUnit, but the recorded outcome comes from
the wrapper's reported call-phase result; the test-writable XML is not read as
authority. Seat-authored and reviewed-tree Python (including conftest) run
in the wrapper's process and can forge
the reported status, including a parent-keyed frame. RED and GREEN are therefore
observed, untrusted results: neither binds nor dismisses a finding. Drift,
expiry, unavailable isolation, and incomplete evidence are `error`; every
valid attached result remains a blocking `finding_receipt` pending a president
ruling. The metadata-only
`finding_falsifier.v1` record has exactly `schema`,
`authorization_identity`, `seat_key`, `reviewed_sha`, `finding_id`, `nodeid`,
`outcome`, `red_output_digest`, `diff_digest`, `wall_clock_bound_s`, and
`output_cap_bytes`. `diff_digest` hashes the offered UTF-8 diff bytes;
`red_output_digest` hashes separately captured stdout followed by stderr
and is null unless RED. The caller binds the record with SHA-256 over
canonical JSON (`sort_keys=True`, compact separators, `ensure_ascii=False`).
The full freeze and golden values live in
`tests/data/execfind_falsifier_attachment_v1.golden.json`.

## ABDEXCLUDED — A seat is never dropped silently · `composition.py`, `executor_availability.py`, `cli.py` (agent-harness#1431)

**Invariant 1: every excluded seat is named.** Whenever composition leaves a vendor out, the
result names the seat that vendor would have held, a typed reason, the one thing to run and
the backfilled seat that replaced it. `compose_review_board_report()` returns
`ReviewComposition(board, excluded)`; `compose_review_board()` still returns the bare `Board`,
and `composition_exclusions(board)` returns the exclusions of `board` for that board's
lifetime (surviving later compositions and cross-thread handoffs, evicted automatically when
the board is garbage-collected; agent-harness#1521), matched by the board's object identity,
so a fixture, a copy or a board from a replaced composer never inherits another board's
exclusions. `config.load_boards()` reports those exclusions on `BoardConfig`
(`composition_excluded` and `BoardConfig.exclusions(name)`) by board object identity, so
overriding a board in user config or replacing it in `boards` never inherits the previous
board's exclusions.

`ExcludedSeat` is `{vendor, seat_key, code, why, fix, replaced_by}`. `code` is:

- the probe's own refusal code, when the probe raised a typed refusal the seat-notice table
  (`seat_jail.NOTICES`) knows; `why` and `fix` are then that table's literals (for
  `agy_image_unqualified`, among others);
- otherwise one of `board_seat_cli_not_on_path`, `board_seat_probe_failed`,
  `board_seat_cli_needs_companion_files` (Grok only: the entry on `PATH` is a script, and the
  probe reported a missing module or interpreter; a packaging fault, not a sign-in one),
  `board_seat_probe_timed_out`, `board_seat_scratch_unavailable`, `board_seat_not_logged_in`,
  `board_seat_unauthenticated`;
- in a one-seat (`docs_only`, `tests_only`) composition only: Grok's tool-surface code
  (`grok_tool_surface_unverified`), or `seat_jail_qualification_failed` for a vendor whose
  jail has a cached qualification failure (a composition code, separate from the
  `seat_jail_qualification_<reason>` launch refusals). That composition takes the first eligible vendor
  in the built-in president-ladder order and stops, so later vendors are neither probed nor listed.

The probe gate records the verdict and refusal atomically in a single lock-guarded cache entry
(`executor_availability.auth_verdict_for`, with read-only `auth_refusal_for` and boolean
`auth_ok_for` wrappers): the probe that failed, how it failed, and a typed refusal code when the
exception is a `seat_jail.SeatSandboxRefused` (its `code`), an exception whose whole message is
a `seat_jail.NOTICES` key, or a `sandbox_policy.SandboxSpaceError` (including
`SandboxRamBackedError`, mapped to `kind="scratch_unavailable"` and
`code="board_seat_scratch_unavailable"`, with redacted diagnostic fields
`outcome="scratch_unavailable"`, `exception=type(exc).__name__`,
`code="board_seat_scratch_unavailable"`, and no exception text). It is decided by type and by
table membership, never by the message's shape. A probe's output, and any other exception
message, is never carried; other raised refusals are rendered by exception class name only.
Production board composition (`default_board_auth_verdict`) consumes the verdict and refusal
from the same evaluation so a concurrent probe cannot overwrite the refusal before the excluded
seat is built (agent-harness#1523).

**Where it is reported.** The `advisor-board` CLI prints `advisor-board: composition: ...` on
stderr at composition and `[EXCLUDED] ...` with the text result; under `--json` a board
result, a composition refusal, and `native_fill_requested` emit records (from both
`advisor-board --emit-native-request` and `run-train --governed --emit-native-request`) carry
the same `composition: {seats, excluded}` shape (agent-harness#1522). The
`native_fill_requested` emit records also carry `composition_excluded` matching
`composition.excluded` and the request file's `composition_excluded`, while the on-disk
`request.json` request file keeps its `composition` seat list and carries `composition_excluded`. `_validate_review_board_policy` appends, for each exclusion of the
board it refuses, `<seat_key> was excluded at composition [<code>] -- fix: <fix>`, for every
caller. `governed_board_gate` prints `governed board: composition: ...`, names the exclusions
in a below-floor hold and appends one `warn` finding per exclusion to the result of a review
on a backfilled board. The train's cache-reuse fill check names them in its below-floor
and composition-drift refusals. The closed capture board schema is unchanged.

**Invariant 2: a tier is not handed a lineup its own policy refuses.** When `--landing-tier`
is given, the CLI runs `_validate_review_board_policy(board, review_policy_for_tier(tier))` on
the composed board immediately after composition: before the emit arm, before a native fill
is preflighted, and before the review is minted, staged or launched. A mismatch exits 2 with
`advisor-board: refused at composition [<code>]: ...` and, under `--json`,
`{usable: false, status: "UNAVAILABLE", refusal: {stage: "composition", code, detail,
landing_tier}, composition}`. The policy is not changed by this: `plan` and
`production_code` still require exactly one seat of each of `fable`, `sol`, `gemini`, `grok`,
so every composed board with an exclusion is refused under them and a president never rules
on a backfilled board. A board with no seats is refused the same way with
`review_board_no_grounded_seat` under `docs_only` or `tests_only`, and with
`review_board_no_seats` otherwise.

Not changed: the qualification gate, the review policy, the seat floor, the agy route core
and every seat sandbox profile. Nothing is qualified automatically by composition. `heartbeat_only` runs seat
the frozen board and compose nothing. An agy build is qualified on first use by the board
preflight (`board_preflight_requalify`, on bounded and `heartbeat_only` boards), by an owned Gemini launch that has no board-admitted image
(`gemini_heartbeat.admit_owned_subject`), by `phase-loop agy-qualification run`, and by the
executor and canary image checks (`agy_integrity.check`).

## GOVROUND — Bound governed review rounds · `review_rounds.py`, `governed_review.governed_board_gate`, `closeout_classifier.derive_review_landing_tier`

The planning gate, the closeout pre-merge review and the train-delta review all run through
`run_review_round`, which calls `governed_board_gate` with the isolation authorization every
brokered seat needs. Autonomous mode runs nothing. A governed dry run starts no planning
review. The train-level review (agent-harness#906) already used that authorization and its
call is unchanged.

**One bound candidate.** Each route supplies a request that pins its base and candidate:

| Request | Base | Candidate | Seat tree |
|---|---|---|---|
| `PlanReview` | `HEAD` | SHA-256 of the plan's bytes | the repository |
| `CloseoutReview` | the pinned `HEAD` | the staged tree object | the repository |
| `DeltaReview` | the admitted head | the live head | a private snapshot of the live head |

Review and FAB finalization preserve internal line endings and use the same completeness checks. A binary or suppressed change
holds, as does a diff that quotes an elision marker. `candidate_tree_manifest` computes the
review tree digest from the candidate's Git objects. The working tree or snapshot must match
it before launch, and the authorization must carry the same digest. If the candidate changes
during review, approval is withdrawn. Unrelated dirty and untracked files hold a closeout.
Ignored files are excluded. Train reviews use a private snapshot and leave the checkout intact.

**Which executions need a planning review.** Every governed execution or repair needs a
recorded approval of the exact plan. The run loop starts a review when there is none; earlier
dispatches do not matter. An approval given before the repository switched to the tier policy
does not count after the switch. A dry run starts no review.
Direct lanes, delegated children and resumed execution attempts require an existing matching
approval and hold without starting a review if it is absent. Host preparation must preserve
the selected action, execution repository and plan path for execution and repair. The runner checks the digest on the requested plan before dispatch
and again during lane wave preparation. A missing, empty or unreadable plan holds.

**Tier.** `derive_review_landing_tier` maps raw diff entries to `docs_only`, `tests_only` or
`production_code`. Unproven changes and protected documents such as `docs/research/spec.md`
receive `production_code`. A planning review always uses `plan`. Where the repository has
switched to the tier policy, the board must satisfy that policy.

- `docs_only` and `tests_only` need one seat, below the governed floor of three:
  `governed_tier_floor_conflict`, before composition.
- `plan` and `production_code` need exactly `fable`, `sol`, `gemini` and `grok` plus a
  president. An author from one of those vendors removes a seat, so the round holds with
  `governed_tier_lineup_unavailable`. In a switched repository, a phase authored by codex,
  claude, gemini or grok therefore cannot pass a plan or production-code review. A landing
  needs every required seat to `AGREE` and a ruling with no BLOCKING finding.
- A repository that has not switched gets the same tierless board as the train-level review.
  A plan there may pass on one usable reviewer; a closeout or delta needs two.

The gate rechecks author independence and the minimum seat count on the full board before
selecting any subset of seats for a middle round. A missing or mismatched authorization
digest blocks a bound review before invocation.

**Rounds.** The record keeps each seat's own latest usable verdict and the candidate it was
about. After a hold, a middle round asks only the seats with an open dissent, each over the
delta from its own candidate, and the seats with no usable verdict.
`governed_board_gate(middle_seats=...)` never promotes and returns no panel. When nothing dissents, a fresh full board reviews the exact candidate, and
only that board can approve. A seat that failed, timed out or was refused has no standing
verdict. An unresolved objection survives lost votes, interrupted rounds and changes to the
board. Only a usable, non-blocking agreement resolves it. Where the tier policy is not in
force, a `PARTIALLY AGREE` with no blocking finding passes a board, so it opens no dissent. It
does not resolve an earlier one. Reviewing an approved candidate again withdraws its approval
until a full board approves it. If the dissenting seat has no independent successor, the
review holds. A repeated request for the same candidate under the same review conditions
returns its standing dissent without launching a reviewer.

**Cap.** Three rounds per run, phase and stage, counted before the first launch and never
refunded. A middle round and its final board are one round. Each train run starts a fresh
count. Train ledgers and node IDs distinguish review histories even when nodes share a
checkout. These counts do not limit spending across runs.

**Record.** `<state home>/phase-loop/governed-rounds/<sha256 of the scope>.json`, in a 0700
directory outside every checkout, locked for the round. It holds reviewer text and plan
revisions, so treat it as private. A deleted record costs a full board. A corrupt, locked
or misplaced record, or a directory that fails the private path checks, holds with
`governed_review_record_unavailable`. An ancestor directory may be group-writable only when
the user owns it and its group is the user's private group. The hold names the directory and
the command. If a dissenting seat has no independent successor, only an operator who has
checked the findings may delete the record.

**Holds.** `GOVERNED_REVIEW_HOLD_REASONS` lists the reasons added for these routes. Author,
seat-floor and falsifier holds keep their existing reasons. All are non-human
`review_gate_block` holds; the pre-merge loop and the train report the listed reasons verbatim.

# FIRSTSEAT contracts

IF-0-FIRSTSEAT-3: `leg_exec.v1` records a generated attempt id, vendor, a
closed allowlist of argv flags (no values or prompts), integer exit code,
typed outcome, tri-state parent auth (`healthy`, `signed_out`, `unavailable`),
structured turn/verdict availability, the closed `stage`, `refusal`, `secret_match`
and `stream_rejection` fields (agent-harness#1823) and a byte bound. It also records
the terminating `signal` name from a negative wait status. A wrapper exit of
`128 + N` can carry a separate `signal_inferred` name when `N` is a named signal.
The record includes the leg's elapsed `duration_ms`, its seat `launch_class`, and a
closed `reason` from a returned detail or the recorded refusal, including allowlisted
exception classes and typed dependency errors. If a leg raises before a refusal is
recorded, the record derives `refusal` from the exception's typed code or closed class.
`argv_shape` with `argv_len` records
the full argument count and a bounded sequence of closed tokens. Tokens show
allowlisted flag spellings or placeholders. The executable, values in flag assignments
and every position after `--` are placeholders. Long shapes keep the first and last
positions around an omission
marker (agent-harness#1823). Store outside the
checkout in operator-owned 0700 directories, using exclusive, no-follow 0600
files and descriptor ownership/mode checks. Closed fields use their vocabulary
as pattern assurance and are checked against available seat secrets before retention.
Fields that require additional scan assurance are omitted when it is unavailable.
A Codex board leg refused `seat_sandbox_refused:identity` by a standalone-runtime trust check
also records the closed `identity_cause` label of
`seat_codex_runtime.IDENTITY_CAUSE_GUIDANCE` (agent-harness#2473): which check refused,
never a path, an account or message text. The field is absent for every other refusal.
A Gemini native exit can record `native_stderr_log`, a run-relative reference to a
bounded, redacted stderr excerpt in a managed standalone board log run. The run
settler keeps this file for the same retention window as other leg logs. The reference
is private and the board detail stays the fixed failure code. The private exec record
calls an empty stream `no_stream_events`. Run evidence, verdicts and the single-session
parser use `session_reset` for an empty stream.
Board returns that did not reach an observed process retain a record with a null
exit code and `leg_execution_unobserved`; they do not invent a process exit.
A leg whose exit was not observed, whose spawn started no provider process and that
stopped before any launch boundary (`subject`, `prepare` or `jail_build`) is
`leg_execution_unlaunched`; past a launch boundary a zero count proves nothing, so it
stays `leg_execution_failed`.
A leg whose exit was observed as 0 but that ended in one of a jailed seat's explicit
refusals (a stream, verdict, leak or token refusal) is `leg_execution_refused`, never
`leg_execution_completed` (agent-harness#1823). Everything else keeps its outcome: a leg
that still ends accepted, a nonzero or unobserved exit, a cancellation, and a clean exit
that fails ordinary review classification without such a refusal (as on the jailed Claude
and Codex routes).
For Claude, `leg_execution_harness_ended` records an exit attributed to
harness teardown after a jailed TUI verdict was accepted or after the print route validated
a terminal result and reclaimed the session at the end of its grace period. The record
retains the observed exit code and signal. An independent nonzero provider exit and a
stall, deadline or cancellation without a completed result keep their existing failure
outcome and typed reason. Verdict and acceptance rules are unchanged.
For a launched, locally capped leg, the optional closed `seat_memory` object
(agent-harness#2186) carries `max_bytes` and `peak_bytes`, hierarchical counter
deltas `max`, `high`, `oom`, `oom_kill`, the parent's `local_max` delta, and
`some_stall_us` and `full_stall_us` deltas from the memory pressure `total` counters.
Each number is a nonnegative integer or null. `peak_source` is `kernel`, `sampled`,
or null. `state` is `final`, `partial`, or `unavailable`. Older records and legs
without a capped launch may omit the entire object. A final snapshot requires
positive cgroup drain proof for every launched child scope. The seal applies to
the retained leg attempt, so cleanup and later attempts can still launch in the
same live seat scope. A later attempt takes its own baseline and ordinarily uses
a sampled peak when it reuses the parent. Streamed verdicts carry the same
snapshot, including after an error, cancellation, or monitor replacement.
A positive, attributable `oom` or `oom_kill` delta, or a positive parent-local
`max` delta together with more than 1,000,000 microseconds of full stall,
emits `seat_memory_max_reached` once per attempt. The verdict includes that
literal as `seat_memory_notice` when emitted.
Two closed fields say where a leg stopped (agent-harness#1823): `stage`, the last
checkpoint reached (`subject`, `prepare`, `admission`, `credential`, `jail_build`,
`launch`, `stream`, `cleanup`, `broker`, `unlaunched`, or null), and `refusal`, the
harness code of a typed refusal, raised or returned, else an allowlisted exception class
(an `ExecutableDependencyError` with a code from its exact allowlist). Classification
looks through one wrapper only: the broker client's failure when the adapter
invocation's own outcome was its sole failure (no transport or cleanup error, deadline,
cancellation, or abnormal or unknown client exit, the client's own exit being observed
before cleanup signals it). Neither field ever carries an exception's message or
provider text.
`secret_match` records which configured value a jailed seat's output scan matched,
and where: the kind (`bearer` or `proxy_credential`), the encoding (`raw`, `hex`,
`b64`, `b64url`), the stream (`stdout`, `stderr`, `output_file`, or, for an after-exit
match across a join of the scanned streams, every stream it covers joined by `+`,
such as `stdout+stderr`), the phase (`live` or `post_exit`), the event, step and tool,
and the line index and byte offset in that line (for a match across streams, in the
first, where it starts). The labels are read by structure at fixed JSON paths from the
line's bytes before the match -- Gemini `event`, `step_update.step_type` and
`step_update.tool_name`; Codex `type` and `item.type` -- never from a nested key of the
same name: an allowlisted string is kept, any other parsed value is `other`, and a
label those bytes do not establish is null (a complete `true`, `false` or `null` is a
parsed value, so `other`; only a number no delimiter follows may have been cut short).
Live positions address the raw bytes of the stream. After-exit positions address the
scan input the after-exit check reads, which has two sources: for `stdout` and
`stderr`, the decoded, redacted and re-encoded output, not the raw provider bytes; for
Codex's `output_file`, the raw bytes of the file as read from the seat. A match across
streams is placed in the first stream it covers, so one that starts in `output_file`
uses the raw file's coordinates. It never carries the value, any part or digest of it,
or the provider text around it.
When the tooled Gemini stream refuses a well-formed line as
`gemini_seat_subagent_or_unknown_event`, the closed `stream_rejection` field says what
kind of line it was: the reason, in the parser's own order (`bad_step_type` for an
unrecorded step type, else `subagent_info` for a step carrying that key, else
`refused_tool` for a refused canonical tool name or `bad_tool_name` for a missing or
invalid one, or `unknown_event`), the line index, the line count and how many lines the same rules
refuse; the line's event, step type, tool name and step state; which keys the line, its
step and the step's `subagent_info` carry; per-event, per-step-type and per-tool counts
for the whole stream; and the init event's keys and its mode values (`permission_mode`,
`agent_mode`, `agentMode`, `mode`). Every name comes from a fixed allowlist (`other`
outside it, null for an absent key) and every other value is a count or a position; it
never carries a line, a value or provider text. It is computed from the retained stdout
after the parser has refused it, so computing it changes neither the parser nor the agy
validator closure. A later line that does not decode, including one nested past the decoder's
bound, is counted as `unparsed` and does not lose the refusal; a value that is not
closed is never recorded, and the field is null.
The provider wrapper preserves the record identity through board delivery.

Auth classification requires a nonzero exit, independently observed absence
of both turn and verdict, and a signed-out host probe. Reviewed text and
`_leg_failure_kind` are never auth inputs. Claude uses its subscription probe,
Codex its login-status probe. Gemini/Grok parent probes return unavailable
until a supported, unambiguous host status is observed; neither plain output
nor credential-file presence establishes login state.

Typed mapping to IF-0-REVIEWTRUTH-1: successful canonical results remain
`reviewed`; unavailable host evidence is non-auth `errored`; admission gates
are `refused`; supervision is `timed_out`; cancellation stays cancellation.
`PanelLegOutcome` is not implemented; a leg's status stays one of
`panel_invoker.LEG_STATUSES`, and this phase adds none.

IF-0-FIRSTSEAT-4: composition yields admitted or a policy refusal with unmet
slots and fix information. President events join start and terminal by attempt
identity. Persist start before transport; bounded no-output supervision accepts
only finite positive settings up to 1800 seconds. `heartbeat_only` has no
silence kill. Events inherit IF-0-FIRSTSEAT-3 storage and closed-field rules.

The parent carries one `leg_exec.v1` observation context across broker callbacks.
Nested launch helpers contribute to that same record. A board leg retains its
record digest as non-serializing metadata, computed when the leg returns.
Records omit output and argv values entirely, including prompts. A detector
error or unavailable credential assurance omits the flag field as well.

`seat_window.v1` is the private per-context window record. Its closed fields
are implemented in `seat_window.py`; `seat-window verify` checks one vendor and
window offline (Gemini W1 by default). It needs exactly one valid standard-context record:
more than one is `window_duplicate_records`, incomplete records are rejected, and team
contexts are ignored. `seat-window export` is the
reviewed public writer and emits only opaque labels, host classes, digests and
closed row status/exception metadata. It never copies private record bodies.
Offline fixture receipts validate this contract and do not establish W1.

`seat-window qualify` implements I-15 against the frozen lane-A/lane-D interfaces.
The board receives the same measured qualification input used by the final controls;
the record binds that input and the complete delivered turn. Containment is copied
only from `reduce_containment`. Its private observation and `OwnerSummary`, including
the final launch-4 home baseline and per-control uncounted-home lookup totals, are
separate private records. The owner summary is never verified or exported.

Live W1 runs only under an owner grant. `OWNER_W1_GRANT_SHA256` and `OWNER_W1_PACKET_SHA256`,
set by a reviewed source change, name the first line of one private `seat_window_w1_grant.v1`
file and the approved packet. The grant line binds host digest, start window, Gemini, the
standard context, exactly one attempt and that packet digest. No start is allowed at or
after 2026-12-04T00:00Z, nor within 10800 s of the grant's or the cutoff's end. Each attempt
appends a hash-chained journal line under a lock and writes a witness beside the grant before
preflight; missing or disagreeing attempt evidence refuses. Without a usable grant the
command returns `window_owner_approval_required` before composition preflight,
authentication, storage or provider launch. Missing frozen producers also fail closed.
The matrix reducer changes only the window vendor's row, observed in the one standard context of a verified
W1 set; all unexercised rows retain `candidate` (remote rows retain `remote-pending`).

The W1 cutoff has passed, so W1 can no longer start. A vendor row is now qualified with
`phase-loop seat-window qualify --window row [--vendor V]`, under a private
`seat_window_row_grant.v1` for that vendor whose pin a reviewed change adds to `ROW_GRANTS` in
`seat_window_grants.py` (it ships empty). Without `--vendor` the command runs every vendor
with an eligible grant whose row is not `done-local`. A passing row record sets only that
vendor's row; when a W1 and a row record both pass, the later one wins.

## RESTORE — agy size bounds and the streaming seat reader · `agy_provenance.py`, `gemini_heartbeat.py`, `agy_integrity.py` (AGYFRESH §1)

- **Bounds, defined once in `agy_provenance`.** `MAX_MEMBER_BYTES` (512,000,000: the largest
  agy image accepted anywhere), `MAX_ARCHIVE_BYTES` (256,000,000: the largest compressed
  release asset) and `MAX_EXPANDED_BYTES` (1,024,000,000: the largest decompressed tar stream
  of one archive). Every reader looks them up as `agy_provenance.<NAME>` when it runs; no
  module keeps an alias. `phase-loop-runtime/scripts/verify_qualified_agy_image.py` keeps `MAX_MEMBER_BYTES` and
  `MAX_ARCHIVE_BYTES` as script literals, tested equal to the module's. These are ceilings,
  not a measure of what a host can afford.
- **Archive reading (`read_member`).** The archive is decompressed below the tar parser, one
  chunk per read, and every decompressed byte handed to the parser counts against
  `MAX_EXPANDED_BYTES`: headers, extension records, padding, skipped members and the member.
  The declared sizes of all members are also summed as each is announced and refused above
  the same bound. What the parser keeps is bounded separately: at most `MAX_ARCHIVE_ENTRIES`
  (4,096) header blocks of any kind, at most `MAX_ARCHIVE_METADATA_BYTES` (4 MiB) of
  extension records (PAX, GNU long name and link) summed over the archive, and at most
  `MAX_EXTENSION_CHAIN` (8) consecutive extension headers before one member. Sparse members
  (GNU type `S`, or PAX-encoded sparse maps) are refused. Each refusal is
  `gemini_heartbeat_provenance_unverified`; the member bound and the archive digest check
  are unchanged.
- **Seat reader.** `gh.admit` and `agy_integrity.check` open the image once and stream it
  with `VerifiedImage.from_fd(fd, *, path=None)`: 1 MiB chunks through one reused buffer,
  hashed while copied into a memfd with the mode and seals of `VerifiedImage.from_bytes`,
  refused above `MAX_MEMBER_BYTES`, then re-hashed through the same buffer. The image exists
  once, in the memfd; the traced Python allocation of a seat admission stays within the
  frozen 2 MiB overhead (AGYFRESH §1.2) for any image size, about one 1 MiB chunk. A
  non-member image goes to `agy_qualification.lookup` as that sealed image (lookup takes
  ownership and closes it unless it is handed on); `lookup` still accepts bytes from other
  callers. On the seat path a memfd seal failure stays the typed `agy_image_unqualified`
  refusal, now also for a release member. `gh._read_image` remains for callers that need
  the bytes and reads the bound when it runs; `VerifiedImage.from_bytes` remains for callers
  that already hold bytes. ROLLJOB removed `keep_bytes`: the upstream watch streams each
  member to a sink (ROLLJOB below).
- **Not changed.** The seat QCI, store keys, the shipped catalog, records and pins.

## HOLD — availability floor · `agy_qualification.admit_seat`, `agy_hold.py`, `gemini_heartbeat.py`, `agy_integrity.py` (AGYFRESH §2.1–§2.7)

- **One admission boundary.** `agy_qualification.admit_seat(env, subject_path, *,
  first_use=False, cancel_event=None, heartbeat=None, store=None, transport=None,
  qualify=None)` is the only place a seat image is admitted. `gh.admit` (after the
  qualification worker's candidate token) and `agy_integrity.check` with an env (the two
  seat sites) call it with `first_use=False`; `ensure_admitted` calls it with
  `first_use=True`, its signature kept. Each caller maps a refusal exactly as before:
  `gemini_heartbeat_capability_unavailable` for `gh.admit`, `agy_image_unqualified` for
  `check`, today's codes for first use. The help measurement's typed process-group
  quiescence outcome (`ProviderProcessGroupQuiescenceError`) keeps its type on every path,
  the heartbeat's `gh.admit` included, so the caller reaches its quiescence path; first use's
  old capability mapping now covers only an `OSError` and the plain seal error. `check(path)`
  without an env (executor, canary) never holds. `admission_verdict(execute=False)` is
  unchanged: a non-member never reports `admits` because a held image exists.
- **Stages.** In order: local capabilities, no provider and an unsealable image memfd (an
  unavailable seal ABI, or seals that did not hold: classified before `check` maps them,
  and never a hold); the subject's single read, of the resolved name captured once and used
  for the managed-release classification too (a size cap the streaming reader hits is
  `subject_over_bound` whatever the file's size is afterwards, `gh.ImageOverBound`; a
  digest mismatch is not the subject's and is never held); a release member, before any config or
  store read; the opt-out; `lookup` (which owns the image; its agent-harness#1602 seam
  admission is returned unchanged); first use, with `first_use=True` only. A subject-side
  failure raises one internal type, `_SubjectNotAdmitted(reason, refusal, subject_sha256)`,
  and only that reaches the hold. Hold reasons (`agy_qualification.HOLD_REASONS`):
  `subject_unreadable`, `subject_not_regular`, `subject_over_bound`,
  `self_qualification_disabled`, `subject_failed`, `subject_unqualified`, `store_unsafe`,
  `provenance_unverified`, `provenance_unavailable`, `first_use_failed`,
  `first_use_unavailable`. Never held, and propagated unchanged: a capability failure, a
  seal failure, a cancellation, a typed egress, quiescence or jail refusal, an unsupported
  platform, no provider installed.
- **The hold.** For a standalone subject with the hold enabled, `admit_held` admits the
  first candidate that passes an existing predicate, with `Admission.source = "lkg"` and
  **no path**: a release member (`release_qualified`, no store read and no execution), or a
  locally qualified image (`locally_qualified`: store `ok`, self-qualification on, no
  `failed` entry, a MAC-valid `provenance` entry before anything executes, then help measured
  from the sealed memfd and a `qualified` entry under it). The subject's own digest and the
  `[agy] hold_deny` digests are never admitted. With no qualifying candidate the subject's
  original refusal is raised unchanged. There is no new refusal code. The caller's
  cancellation reaches the hold: it is checked before each candidate is opened, after it is
  streamed, before help (whose run's liveness path carries the caller's event) and before a
  winner is handed off or any miss returned, an early one included; once set, the hold
  raises `review_operation_cancelled` with every image closed. A repeat
  `requalify_once` call without a deadline (lookup only, through
  `gh.admit(..., cancel_event=)`) carries the event too. The board preflight passes a
  deadline, so each one calls `ensure_admitted` again.
- **Candidates (`agy_hold`).** From `<Store.host_dir>/held/<sha256>` (read only here; the
  cache writers are lane SL-4) and the vendor store
  `/opt/consiliency/operational-clis/agy/<x.y.z>-<16 hex>/agy`. A version is authenticated by
  a catalog member (`gh.catalog_members()`) or a MAC-valid provenance entry; a vendor version
  named only by a `qualified-*.json` store entry (read without MAC verification, at most 64)
  is a hint. Order: version descending, authenticated before hinted, cache before vendor,
  name ascending; directory listing order never matters. Budgets: 3 image reads for
  authenticated candidates and 2 for hinted ones, so forged hints can never displace an
  authenticated candidate; at most 2 directories per version and 1,024 names per directory.
  No process memo: every hold rebuilds the list, so a newer eligible candidate that appears
  between two holds wins the second. Candidates older than the newest-release floor are
  dropped. The floor is the highest of `PHASE_LOOP_AGY_NEWEST_RELEASE_VERSION`, an active
  `enforce_newest_version_hold` context and the subject's own version when it sits in a
  `<x.y.z>-<16 hex>/agy` directory; with none of these there is no floor. A malformed floor
  means no hold.
- **Filesystem.** Every access is descriptor-relative from an anchor opened one component
  at a time, no symlink, each directory owned by root or the euid and not group- or
  other-writable; the same for the candidate file, which must also be within
  `agy_provenance.MAX_MEMBER_BYTES` (read when it runs). A candidate is read only by
  `VerifiedImage.from_fd`; one image is open at a time, and the subject's is closed first.
  After the read the descriptor must be unchanged and its name must still name that inode
  (AGYFRESH §6.3, option (b)): this detects a replacement observable at that moment; the
  sealed digest is the integrity control. Candidate loading is serialized per process.
- **Managed-release subjects are not covered, on any route.** A subject whose name, as
  given or as resolved once by `admit_seat`, is below the managed releases root or one of
  its aliases is never held: nothing is searched or opened and today's refusal stands. The
  captured name is compared by name (`agy_qualification._names_managed_release`); it is
  never resolved again, so an entry replaced during the read does not change the
  classification of what was read. This includes a PATH `agy`
  that resolves to a release's guarded frontdoor (the non-jailed heartbeat route). A PATH
  `agy` outside the managed root is a standalone subject, and so is a copy of a guarded
  frontdoor placed outside it: the classification is by where the name resolves. Managed
  hosts recover at build time (Consiliency/dotfiles) and through the RESTORE restore runs.
- **Routes (`agy_hold.ROUTE_COVERAGE`).** The seat-profile launch and credential refresh,
  and the non-jailed heartbeat route (`require_capability`, `owned_profile`), execute the held
  admission's sealed memfd: covered. **The jailed standalone Gemini route is not covered**:
  it binds the admission's path, so it refuses a held admission
  (`gemini_heartbeat_capability_unavailable`, before any jail is built). Ordinary jailed
  launches still execute a path.
- **Evidence (additive).** Where `provider_admission_class` is written (the seat-profile
  evidence from `check`, the owned profile): `provider_admission_source` (`"subject"` or
  `"lkg"`), and for `"lkg"` `provider_hold_reason` and `provider_subject_image_sha256`
  (`null` when the subject could not be read). `provider_image_sha256` remains the digest of
  the image that runs. Counting is unchanged.
- **Status.** `phase-loop agy-qualification status` adds `hold`:
  `{"enabled", "subject": "standalone" | "managed_release", "routes": {"seat_profile",
  "heartbeat", "jailed": "covered" | "not_covered"}, "candidate": {"origin", "version",
  "image_sha256", "admission_class", "state": "ready" | "pending_help_measurement"} | null}`.
  It is a lookup: it executes nothing and never says an image is in use; use is reported
  only by a launch's evidence. With the hold off, for a managed-release subject or with no
  provider, every route is `not_covered` and `candidate` is `null`. `phase-loop
  agy-qualification run` adds `source` to its output, and for a held admission
  `hold_reason` and `subject_image_sha256`, so a held image is never read as the subject
  qualifying.
- **Config (user board config only).** `[agy] hold` (boolean, default `true`) and
  `[agy] hold_deny` (a list of SHA-256 hex digests). A repository config cannot carry them.
  Any error disables the hold (fail-closed). A malformed `hold` or `hold_deny` value does
  not disable a valid `self_qualification`: the self-qualification reader checks the table
  and its key names but not the HOLD values. An unreadable file or an unknown `[agy]` key
  still disables both, as before, and loading the board file still rejects any bad value.
- **Not changed.** The seat QCI, store keys, the shipped catalog, records and pins; no jail,
  projection or authority path; `seat_subject.py`. Rollback: `[agy] hold = false`.

## HOLD-CACHE — the harness cache · `agy_hold.py`, `agy_qualification.py` (AGYFRESH §2.5, §2.8)

- **What is kept.** After `admit_seat(first_use=True)` (the board preflight,
  `agy-qualification run` and an owned launch with no board-admitted image) admits the
  **subject**, its sealed image is kept as
  `<Store.host_dir>/held/<image sha256>`: a 0600 file in a 0700 directory, owned by the
  euid. The hold reads it as a cache candidate. Not kept: a lookup-only admission
  (`first_use=False`), a held admission, a managed-release subject, a digest
  in `[agy] hold_deny`, and anything with the hold off.
- **How it is written.** `agy_hold.retain(image, store)` is best effort: it never raises
  and leaves the admission's image open. Before anything is created it validates the
  store directory's existing ancestry (no symlink, owned by root or the euid, not group-
  or other-writable); an absent store is then created. It opens `Store.host_dir` through
  that walk (and requires the euid's 0700) **before** any lock, then takes the store lock
  without waiting (a busy lock skips retention this time), opened relative to that same
  verified directory. An existing `held/` must be the euid's 0700, or nothing is written.
  If the file exists it returns. Nothing is added unless `held/` has room: its names plus
  the new one (whose temp file counts too) must stay within `MAX_DIR_ENTRIES` (1,024), the
  most the reader lists, so a write never makes the cache unreadable. Otherwise the sealed image is
  streamed in 1 MiB chunks to a temp file (`O_CREAT|O_EXCL|O_NOFOLLOW`, 0600), `fsync`ed,
  re-hashed, and renamed into place, all relative to the opened `held/` directory. Its
  traced Python allocation stays within the 2 MiB overhead of AGYFRESH §1.2.
- **Pruning.** At most `HELD_KEEP` (2) images: the one just retained, always, and the
  highest authenticated versions among the rest (a catalog member's version, or a MAC-valid
  provenance entry's), ranked **only among files the hold's reader would admit**: a regular
  file owned by root or the euid, not group- or other-writable, within the member bound,
  whose content hashes to its name. A file the reader would refuse, and a file with no
  authenticated version, a `failed` entry or a denied digest, is unlinked and never kept
  over a usable one; so is a regular file the reader cannot open at all (mode 000, say);
  a temp file left by an interrupted retain is unlinked. A name is unlinked only if it still
  names the inode that was judged; a symlink is neither followed nor unlinked. A removal
  that fails is logged as a warning naming the file. Pruning is by version, never by mtime.
- **Clearing.** `phase-loop agy-qualification clear` leaves the cache (and, as before, the
  fetch ledger). `clear --all` also removes `held/` completely, under the store lock,
  through the verified store directory: nested entries through checked no-follow
  descriptors, and a `held` that is itself a symlink is removed without being traversed,
  whatever the store's own status (a store missing its key still has its cache). It
  reports `held_removed`; anything it could not remove is listed in `held_not_removed` and
  the command exits 1, so nothing is left silently. When cleanup cannot safely proceed (no
  safe path to the store directory, a path it cannot even check, a refused store lock, a
  directory that cannot be listed) the part left is reported the same way. An error
  removing the store's entries does not skip the cache step: its result is printed, then
  that error is raised as `clear` has always raised it.
- **Safety.** The writers open `Store.host_dir` by the readers' component walk and also
  require it to be the euid's 0700 directory; the store lock is opened relative to it.
  Every mutation takes the store lock and works by `dir_fd`. `Store.status()` stays `ok` with `held/` present, and store entries ignore it.
  A cache file that is pruned or cleared while the hold reads it is rejected, and the hold
  goes on to the next candidate (with none, the subject's refusal stands). The cache is
  never bound into a jail.
- **Disk.** At most `HELD_KEEP` × `MAX_MEMBER_BYTES` in steady state, plus one temp file
  while retaining. Rollback: `clear --all`, or removing `held/`.

## PROVFWD — forward provenance for any stable release · `agy_provenance.py`, `agy_attestation.py`, `agy_watch.py`, `agy_qualification.py` (AGYROLL §1)

- **No window.** `find_provenance` examines every listed stable release; a release's position
  in the listing is no longer an admission criterion. `stable_releases` reads
  the listing lazily, `per_page=100` in API order, each page within `MAX_LISTING_BYTES`, and
  stops at a short page, at `MAX_LISTED` (300) scanned entries or at its `limit`; a page is
  requested only when the earlier ones are used up.
- **Candidate order.** The hint first, when it names a listed stable release, then the
  listing in order. A candidate whose archive refused `unverified` in the last 24 h goes
  after every candidate that has not; the hinted candidate keeps first place after one such
  refusal and goes last at two. This changes order only.
- **Hint.** `version_hint(subject_path)` is the first component of the subject's real path
  that matches `^(\d+\.\d+\.\d+)(?:[-+].*)?$`. It opens and executes nothing and never reads
  `--version`. It only orders candidates; admission is still the member digest, so a wrong
  hint still admits the genuine image and no hint admits a non-matching one.
- **Per-call budget.** A candidate with a `member_cache` entry costs no download. Each call
  fetches at most `DOWNLOAD_BUDGET` (2) uncached archives, and each fetch writes
  `member_cache` before the next candidate, so repeated calls make steady progress.
- **Daily cap and the fetch ledger.** Each (store, image) fetches at most
  `TOTAL_DOWNLOAD_CAP` (12) uncached archives in any rolling 24 h
  (`TOTAL_DOWNLOAD_WINDOW_S`), about 3 GB a day at `MAX_ARCHIVE_BYTES`. The fetch times live
  in a MAC-bound `fetch_ledger` store entry keyed on the image digest and platform only, so
  every profile and runtime using the store shares one allowance per image. The count is
  read, compared with the cap and charged under the store's one lock before the fetch
  starts: a failed or interrupted download is counted, and two processes cannot both spend
  the last unit. The charge reads the ledger again and decides: if that read finds it full,
  or finds it invalid and quarantines it, nothing is charged and the fetch is refused with
  `download_cap_reached`; a quarantine is never overwritten. A qualification pass,
  `reset_transients` and `agy-qualification clear` leave the ledger alone; `clear --all`
  removes it. A ledger that exists but does not verify (bad MAC, unreadable, undecodable at
  any nesting depth, or malformed) is told apart from an absent one: the first time it is
  seen, under the lock, it is rewritten as an authenticated quarantine of
  `TOTAL_DOWNLOAD_CAP` fetch times at that moment, so it counts as a reached cap for the
  next 24 h, for every `Store`, and then expires like any fetch. It is never read as empty.
- **Reasons.** `budget_exhausted` and `download_cap_reached` refuse
  `gemini_heartbeat_provenance_unverified` with `ProvenanceError.reason` set; `str()` stays
  the code. Neither counts toward `MAX_TRANSIENT_ATTEMPTS` or writes a `failed` entry, and
  neither consumes `requalify_once`'s once-per-key cap: `on_retryable` releases the key, so
  the next preflight continues the walk. A hold stays eligible for them under the existing
  `provenance_unverified` reason. No match after every candidate is `unverified` with no
  reason: the definitive refusal.
- **Attestation (recorded, never a criterion).** On a match, `agy_attestation.attestation_status`
  asks `GET /repos/google-antigravity/antigravity-cli/attestations/sha256:<asset digest>` once.
  404 records `absent`; a JSON object with a non-empty `attestations` list records
  `present_unverified`. Anything else (an empty list, a non-object, another status, an
  oversized or unparseable body, a network error) refuses
  `gemini_heartbeat_provenance_unavailable`. It never verifies an attestation and never
  refuses for `absent`. This makes the GitHub API a dependency of first use: a rate-limited
  answer refuses `unavailable`. `Provenance.attestation` carries the status, and the
  `provenance` entry records `attestation` and `second_channel` (`not_checked` outside the
  catalog job); its MAC context is unchanged.
- **Second channel (the catalog job only).** `agy_attestation.second_channel_status`
  compares the asset with Google's unsigned installer manifest
  (`https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json`,
  `{version, url, sha512}`), which exists for `linux-x64` only; any other platform is
  `not_listed` with no request. The basis is the archive: measured once on 2026-11-20, for
  1.5.13, Google's package was the GitHub asset byte for byte (100,548,668 bytes, equal
  SHA-256 and SHA-512, and the manifest's SHA-512 was theirs). The check fetches the package
  the manifest names (under `https://storage.googleapis.com/antigravity-public/antigravity-cli/`,
  within `MAX_ARCHIVE_BYTES`), requires its SHA-512 to be the manifest's and compares its
  SHA-256 with the asset's published digest. Equal is `match`; different refuses
  `agy_provenance_second_channel_mismatch`; a manifest for another version, before or after
  the comparison, is `not_listed`; an unreachable or malformed manifest or package refuses
  `unavailable`. **`not_listed` is not corroboration**: it records that the second channel
  could say nothing about this version, for example because the manifest has moved on. One
  measured release selects the method; it does not prove the channels stay identical, so a
  later difference refuses the tick instead of being assumed away.
- **Transport.** `agy_attestation` has its own pinned opener: no credentials, no proxy, no
  redirect, the compiled-in trust store (`agy_provenance._trust_context`), and exactly three
  hosts (`api.github.com`, the manifest host and `storage.googleapis.com`).
  `agy_provenance._Transport` is unchanged.
- **Watch.** The newest release is `stable_releases(transport, limit=1)`, one request;
  `--version` takes any listed stable release. The new member's record carries a fresh
  `attestation` and its `second_channel`; each requalified member records a fresh
  `attestation` and keeps its committed `second_channel`. A second-channel mismatch, or
  either status unavailable, ends the tick with exit 2 and that code before anything is
  submitted (pushed, before ROLLJOB).
- **Verifier.** `--contract` requires `upstream.attestation` in
  `absent|present_unverified|not_checked` and `upstream.second_channel` in
  `match|not_listed|not_checked`, read from the tree's own `agy_attestation`.
  `--upstream-only` takes the newest stable release from the first listing page with the
  resolver's stable filter, not `/releases/latest`, and reports `latest_published_at`;
  membership stays advisory.
- **Not changed.** The seat QCI, the keys and MAC contexts of the existing store entries, the
  shipped catalog, records and pins. Nothing needs requalification.

## ROLLJOB — the rolling catalog job · `agy_watch.py`, `agy_intake.py`, `agy_catalog_policy.py`, `agy_watch_units.py`, `phase-loop-runtime/scripts/verify_qualified_agy_image.py`, `ci/agy_catalog_promote.py` (AGYROLL §6, R6′, R9′)

Runbook: `docs/ops/agy-upstream-watch.md`. Detail: `plans/artifacts/agyroll-ROLLJOB-detail.md`.

- **Identity (R9′, confirmed by the owner on 2026-11-20).** Two organization-owned GitHub
  Apps, each installed on this repository only. The **INTAKE App** has issues write and
  nothing else; its key is on the qualification host and is the job's only GitHub
  credential. The **PROMOTION App** has contents and pull-requests write; its key is a
  secret of the Actions environment `agy-promotion`, limited to `main`. There is no fork, no
  `pull_request_target` and no pull-request head written by untrusted code.
- **The tick.** Platform; a local preflight before any live operation (the INTAKE key, ids
  and the `agy-watch` extra, and the job signing key); the login, renewed only with the image
  lookup-only `admit_seat` admits on the host (any `ValueError` from it means no admitted
  image, `gemini_login_expired`; no `reason` is read; typed non-refusal failures
  propagate); the newest stable release (`already_pinned`, `up_to_date`, `intake_stalled`);
  the work set (the newest non-member plus every member at another QCI); one sealed image at
  a time; whole-series retries classified by the prepared tree's `_classify_failure`
  (`series_violation`, `series_unavailable`); a job signature; `--contract`; submission. Every
  return path writes its printed status to `agy_watch_tick.v1`
  (`<state home>/phase-loop/agy-watch/last-tick.json`), which `watch --check` reads.
  `watch --install-units` installs the hourly user timer; neither flag creates a credential.
  With `AGY_WATCH_OPTION_A_OUTBOX_DIR` set, a tick needs no INTAKE key and opens no issue: it
  checks the portable bundle named by `AGY_WATCH_OPTION_A_PORTABLE_BUNDLE` instead. Run from
  the CLI this mode publishes no new receipt, because no live probe is wired: it exits 2 for a
  build that is not already qualified.
- **Streaming.** `read_member(stream, asset, *, sink=None)` and `fetch_member(…, sink=)`
  return the member digest only; with a sink, each member chunk is written as it is hashed,
  and a refusal discards the sink. The read chunk is 256 KiB, so a member read keeps under
  2 MiB of Python allocation whatever the member's size. `find_provenance` and every other
  caller take the digest; the fetch ledger, its charge order and the bounds are unchanged.
- **Submission.** An RS256 App JWT signed with `cryptography` (the optional `agy-watch`
  extra, imported lazily) is exchanged for an installation token limited to this repository
  and `issues: write`. A wider grant is refused. The issue body is
  `agy-intake.v1 <version> <qci> <sha256>`, a blank line and one fenced `json` block holding
  the record (`agy_catalog_policy.render_intake`/`parse_intake`). A lost POST response is
  adopted, never duplicated. A failed submission keeps the signed record and the next tick
  submits it without re-qualifying.
- **Signer list.** `plans/evidence/agy-allowed-signers` holds only the job's key, principal
  `agy-watch`, namespace `agy-qualification`, verified with `ssh-keygen -Y verify` over
  `canonical_record` (the record without `signatures`, sorted, compact, ASCII). It ships with
  no key: until one is enrolled by an ordinary pull request every submission is refused.
  There is no owner signer.
- **Merge rule (R6′).** On the promotion path the signer quorum is the job signature plus the
  hosted provenance check. Only one diff class is promoted: exactly one new non-`pinned`
  member newer than every member, plus removals aging allows (kept: `pinned`, the newest
  three, or published under 14 days ago), and no surviving member changed
  (`catalog_change().auto`). The workflow enforces it by writing exactly the catalog and one
  record and re-deriving the changed paths from the commit it created. Every other change is
  an ordinary pull request merged by a repository writer.
- **The intake workflow** (`agy-catalog-intake.yml`, every job on `refs/heads/main` only):
  `authenticate` (the attested INTAKE bot user id, type `Bot` and App id, or no later job
  runs); `intake` (no secret, no write; `--intake` decides `ignored`, `refused`, `manual` or
  `auto` from `main`'s code, signer list and the fixed upstream, with `published_at` from the
  API); `promote` (environment `agy-promotion`, the job lock: this run's decision on the
  current tip, one commit with the `Agy-Intake-Issue` and `Agy-Record-Sha256` trailers on
  `agy-catalog/<version>-<run>-<attempt>`, the pull request, and auto-merge with the created
  commit as the expected head only behind the gate); `report` (bookkeeping); and the
  scheduled `reconcile` (one item per run, from App-authored pull requests, their head-commit
  trailers, their build base (the head commit's sole parent, never the pull request's moving
  `base.sha`) and this workflow's run history paged to the issue's age; never from labels;
  `history_unavailable`, for any unreadable or non-200 page, dispatches nothing; the attempt
  limit counts the issue's unmerged promotions from GitHub, the one being superseded
  included, before any close or dispatch; never "update branch").
- **The required check `agy catalog provenance`** (`agy-catalog-provenance.yml`, every pull
  request to `main`, any author). It runs the base commit's `--catalog-pr`, reads head files
  as git data, imports only the standard library and `agy_catalog_policy`, and installs
  nothing. It passes at once when neither the catalog nor a record changed; otherwise every
  added or changed member must be re-derived from the fixed upstream. It is required only
  after it has passed on a pull request whose base contains its verifier.
- **Attestation and the gate.** `config/agy-rollout-attestation.json`
  (`agy_rollout_attestation.v1`, closed schema; an absent bypass list is an error) records
  what tokens cannot read. Auto-merge is armed only when the file is attested with an empty
  `main` bypass list and only the PROMOTION App bypassing the catalog ruleset,
  `AGY_CATALOG_AUTOMERGE` is exactly `true`, and the live branch rules of `main` and of the
  created branch come from the attested rulesets with strict checks and every attested check.
- **Lag and headroom.** `--upstream-only --report` computes `ok`, `warn_inside_bound`,
  `warn_pr_open` (an App-authored promotion younger than `IN_FLIGHT_MAX_S`; an intake issue
  never counts) or `fail`, and changes the exit and the `agy-lag` issue
  (`ci/agy-lag-issue.sh`) only when `AGY_LAG_ENFORCE` of the `agy-activation` environment is
  exactly `true`. Headroom fails at 90 percent of `MAX_ARCHIVE_BYTES` or `MAX_MEMBER_BYTES`
  regardless.
- **Residual risk (AGYFRESH §5.1 as amended by R9′).** The workflows, the signer list, the
  attestation file and the policy and verifier code change through ordinary pull requests by
  repository writers; no review rule is added and CODEOWNERS is not edited. A rogue or
  compromised writer can change them, including the provenance workflow file a pull request
  itself can edit, and keeps GitHub's ordinary merge and auto-merge authority. "Never
  auto-merges" limits this automation only. A compromised qualification host or job identity
  holds only the INTAKE key and the job key: it can write issues and submit a signed record,
  but it cannot promote bytes that are not upstream's, a `pinned` flag or a policy change.
- **Ships inert.** No enrolled key, an unattested file, and both switches unset. What acts
  from merge: the provenance check runs on every pull request (not required yet), and the
  headroom alarm can fail a nightly run.
- **Not changed.** The seat QCI and the verdict vector, the store's entry types and the MAC
  contexts of the existing entries, the shipped catalog and its records.
