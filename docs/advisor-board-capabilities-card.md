# Advisor Board — Capabilities Card

The **Advisor Board** is a customizable, model-first, multi-harness review board
(`phase_loop_runtime.advisor_board` over the `phase_loop_runtime.panel_invoker`
runtime primitive). It evolved the fixed 3-vendor `advisor-panel` into a named,
purpose-tagged, open-ended board of **seats**, where a seat is a *cognition*
(`{model, effort, harness?, lens?, auth?, backing?}`) — the harness is a
defaulted-but-overridable execution lane, not the primary key.

This card is the release reference for **how the board is invoked**, **which
models run on which harnesses**, **the built-in board presets**, and **how to add
a custom board**. It is maintained by hand and can drift; the registries
(`advisor_board/registries.py`) and the install code are authoritative. The `pytest` smokes
(`phase-loop-runtime/tests/test_advisor_board_alias_install.py`,
`phase-loop-runtime/tests/test_advisor_board_integration.py`) check that code, not this card.

The runtime requires Python 3.12+ (agent-harness#1549).
Context-file adapter launches carry their skills' linked `references/` files
(agent-harness#1738; plan agent-harness#1690), and skills-parity runs the warn-first
size gate (agent-harness#1691). The release-qualified agy catalog holds only 1.5.3.
Historical runtime CLI failures and unverified panel
behavior remain disclosed; this card does not establish runtime PASS. For the checks and
known limits of each release, see the
[release handoff](releases/outside-agent-release-handoff.md).

---

## Skill names — the `<harness>-advisor-board` rule

The board is installed **per harness** under a harness prefix. Invoke it as
`<harness>-advisor-board`:

| Harness    | Canonical skill (invoke this) | Historical alias (still resolves) |
| ---------- | ----------------------------- | --------------------------------- |
| `claude`   | `claude-advisor-board`        | `claude-advisor-panel`            |
| `codex`    | `codex-advisor-board`         | `codex-advisor-panel`             |
| `gemini`   | `gemini-advisor-board`        | `gemini-advisor-panel`            |
| `opencode` | `opencode-advisor-board`      | `opencode-advisor-panel`          |

The supported prefixes are exactly the installed skill roots
(`skill_paths.HARNESS_DEFAULT_SKILL_ROOTS`): **claude, codex, gemini, opencode**.

**The alias exception.** The prior name `advisor-panel` remains a working alias of
`advisor-board`. On every install, `install_skills` installs the canonical
`advisor-board` a second time under the prefixed alias name
`<harness>-advisor-panel`, copied FROM the canonical source — so
`/claude-advisor-panel` (the maintainer's habitual invocation) resolves to
**today's** advisor-board, and a stale pre-rename `<harness>-advisor-panel` dir is
overwritten (content refreshed, orphan files pruned), never left drifting.
`skill_install.canonical_skill_name("<harness>-advisor-panel")` maps back to
`advisor-board` for callers that resolve by string.

> `advisor-board` is the *unprefixed* canonical skill inside the neutral bundle
> (`phase-loop-skills/advisor-board/`); the `<harness>-` prefix is added at install.

---

## Model × harness matrix

A seat is valid only when its `(model, harness)` pairing is registered — a
cross-vendor pairing (e.g. `claude:gpt-6.2-astra`) is **rejected at config time** with an
actionable message, before any subprocess is spawned. Source of truth:
`DefaultHarnessRegistry` / `DefaultModelRegistry` / `DefaultCompatibilityMatrix`.

### Harnesses (execution lanes)

| Harness    | CLI            | Auth lanes              | Backing    |
| ---------- | -------------- | ----------------------- | ---------- |
| `claude`   | `claude`       | subscription, api_key   | homebrew   |
| `codex`    | `codex`        | subscription, api_key   | homebrew   |
| `gemini`   | `agy`          | subscription, api_key   | homebrew   |
| `grok`     | `grok`         | subscription            | homebrew   |
| `opencode` | `opencode`     | subscription, api_key   | omnigent   |
| `pi`       | `pi`           | subscription, api_key   | omnigent   |
| `cursor`   | `cursor-agent` | subscription, api_key   | omnigent   |

- **homebrew** = the built-4 CLI-lane launch (claude, codex, gemini, grok) + the
  in-process host leg. For the `default` board it matches the legacy panel
  byte-for-byte on the three shared legs (codex, gemini, claude).
- **omnigent** = harness breadth (opencode/pi, and cursor/amp when the live
  `GET /v1/harnesses` catalog reports them) routed through omniagent-plus →
  Omnigent v0.4.0, **opt-in and fail-closed** (an unavailable lane skips-with-warning,
  never a silent homebrew fallback).

### Models

Claude uses Opus 5.6 (`claude-opus-5-6`) for roadmap, planning and review.
Routine implementation and repair use Sonnet 5.6 (`claude-sonnet-5-6`) at medium effort.
An existing governed escalation to the planner class uses Opus 5.6.

**Supervising Opus 5.6.** Opus 5.6 can invent details or recommend work beyond the brief. When delegating or supervising, verify critical claims against the source, a reproducible test, or primary evidence. Tie each requested change to an agreed requirement or a demonstrated defect. Keep optional improvements separate from blockers.

| Model            | Vendor family | Default lane | Runnable by       | Effort ceiling |
| ---------------- | ------------- | ------------ | ----------------- | -------------- |
| `gpt-6.3-astra`  | codex         | `codex`      | codex, opencode   | max            |
| `gpt-6.2-astra`  | codex         | `codex`      | codex, opencode   | max            |
| `gpt-6.2-sol`    | codex         | `codex`      | codex, opencode   | max            |
| `gpt-6-astra`    | codex         | `codex`      | codex, opencode   | max            |
| `gpt-5.6-sol`    | codex         | `codex`      | codex, opencode   | max            |
| `gpt-6-sol`      | codex         | `codex`      | codex, opencode   | max            |
| `gpt-6.1-sol`    | codex         | `codex`      | codex, opencode   | max            |
| `claude-sonnet-5`| claude        | `claude`     | claude            | max            |
| `claude-sonnet-5-6`| claude      | `claude`     | claude            | max            |
| `claude-sonnet-5-5`| claude      | `claude`     | claude            | max            |
| `claude-opus-4-8`| claude        | `claude`     | claude            | max            |
| `claude-opus-5`  | claude        | `claude`     | claude            | max            |
| `claude-haiku-5-5` | claude      | `claude`     | claude            | max            |
| `claude-haiku-4-5-20251001`| claude | `claude`     | claude            | max            |
| `claude-opus-5-6`  | claude      | `claude`     | claude            | max            |
| `claude-opus-5-5`  | claude      | `claude`     | claude            | max            |
| `claude-fable-5-1` | claude      | `claude`     | claude            | max            |
| `claude-fable-5` | claude        | `claude`     | claude            | max            |
| `Gemini 3.1 Pro` | gemini        | `gemini`     | gemini            | max            |
| `gemini-4-neon`  | gemini        | `gemini`     | gemini            | high           |
| `gemini-4-carbon` | gemini       | `gemini`     | gemini            | high           |
| `gemini-4-argon` | gemini        | `gemini`     | gemini            | high           |
| `Gemini 4 Argon` (display alias) | gemini | `gemini` | gemini          | high           |
| `gemini-3.8-flash` | gemini      | `gemini`     | gemini            | high           |
| `gemini-3.7-flash` | gemini      | `gemini`     | gemini            | high           |
| `gemini-3.6-flash` | gemini      | `gemini`     | gemini            | high           |
| `grok-4.7`       | grok          | `grok`       | grok              | max            |
| `grok-4.6`       | grok          | `grok`       | grok              | max            |
| `grok-4.5`       | grok          | `grok`       | grok              | max            |

`gpt-6.3-astra` (GPT-6.3 Astra) is the OpenAI default seat on every shipped board and the Codex heavy model. Both prior defaults, `gpt-6.2-astra` and `gpt-6-astra`, stay registered and answer to the `sol` alias. `gpt-6.2-sol` (GPT-6.2 Sol) also answers to `sol` as an explicit seat and is the Codex implementer default for execute and repair at medium effort. The OpenCode pairs are registered by vendor family. Launch availability depends on the installed provider catalog.

`gpt-6-sol` is an explicit seat (launch-tested on `codex` only). It answers to the `sol` alias, so it cannot fill a governed review's `grok` seat.

`gemini-4-neon` (Gemini 4 NEON) is the Gemini default seat and renders to `gemini-4-neon-high`. agy also lists `gemini-4-neon-xhigh`, which is not admitted: Gemini effort stays capped at `high`. `gemini-4-argon` (Gemini 4 Argon), the prior default, and `gemini-3.8-flash`, an earlier default, stay registered and answer to the `gemini` alias, so explicit boards and user configs that name them keep working. A president ladder rung that names the exact id `gemini-3.8-flash` (rather than the `gemini` alias) resolves only on a board that seats that model.

`gpt-6.1-sol` is likewise an explicit seat, not a default: it answers to the `sol` alias, so a governed policy requiring `sol` accepts a board that seats it. It is launch-tested on `codex` only; the `opencode` pair is registered by vendor family and is not launch-verified. No board default or preset names it; it was the codex regular tier (the codex implementer model) from the 0.7.27 implementer roster until `gpt-6.2-sol` replaced it. The production review entry points (`phase-loop advisor-board`, the governed review gate, run-train) compose `code-review` with `compose_review_board()` and do not read the user board file, so today a user `[[boards]]` entry cannot move their codex seat; the shipped default moves through the model roster (agent-harness#1171).

`claude-sonnet-5-6` is the Claude implementer model. The previous `claude-sonnet-5-5` remains available explicitly and still answers to the `fable` review alias. Changing the implementer does not change which models satisfy that review policy.

`claude-haiku-5-5` is the Claude lite-tier (worker) model. Its undated id is a fixed snapshot. The prior pin, `claude-haiku-4-5-20251001`, stays registered as an explicit seat; the floating `claude-haiku-4-5` alias is not registered. No board default names either, and neither has launch qualification evidence here.

**Effort is model-first `{model, effort}`**, split out of the model name and mapped
per harness by `render_seat_invocation`: `claude` → `--effort <level>`, `codex` →
`-c model_reasoning_effort=<xhigh|high|…>`, `gemini` → effort baked into the model
token (`gemini-4-neon-high`; legacy display names such as
`"Gemini 3.1 Pro (High)"` remain accepted). Canonical effort levels: `low, medium, high, max`.

The `grok` lane maps effort to `--reasoning-effort <level>`.

Built-in presets use one lower canonical effort level than their previous defaults:
`max` becomes `high`, `high` becomes `medium`, and `medium` becomes `low`.
The default and availability-composed code-review boards use `high` for every seat.
The Gemini NEON seat runs at `high` on every built-in preset, including the
`medium` brainstorm boards. Explicit per-seat `effort` remains authoritative;
the invocation mappings still support the full effort scale.

Set `PHASE_LOOP_GEMINI_MODEL=gemini-4-argon` in your local shell or service
environment to select Argon (the prior default) for Gemini executor/class defaults and composed
review boards. The value must be a registered canonical base model; do not append
an effort suffix. This preference keeps each action or seat's existing effort,
subscription authentication and sandbox admission. Explicit task `--model`,
plan/roadmap model pins and configured board seats remain authoritative. Other
providers are unaffected. Invalid preferences fail instead of choosing another
model. `gemini-4-carbon` is accepted for review only: with it set, the Gemini planning, execute,
repair and worker defaults fail with `gemini_preference_review_only`. Unset the variable to
restore the shipped role defaults, which all use Gemini 4 NEON. Exact capture boards and
explicitly constructed boards retain their declared seats.

Claude panel launches default to 128,000 output tokens. Set
`CLAUDE_CODE_MAX_OUTPUT_TOKENS` in the panel launch environment (or its explicit
`base_env`) to override this default. Only that value is copied into run-specific
`--settings`, so it reaches ordinary, brokered and jailed TUI launches while
settings sources remain disabled and credentials remain filtered. Claude Code
clamps the requested budget to the selected model's cap. Codex, Antigravity and
Grok retain their CLI-managed output budgets: their current adapter interfaces
do not expose a verified output-token override. These defaults apply to new
launches; running seats are unaffected.

**Auth is subscription-default, never-silent-key.** A subscription seat actively
scrubs *every* vendor API-key var from the subprocess env / gateway payload; an
api-key seat is reachable only behind `Board.allow_api_key_fallback` and injects
ONLY its own vendor's key. Claude Fable/Opus seats are stricter: API-key fallback
is forbidden, custom request headers and alternate endpoint/cloud-provider/helper selectors are scrubbed,
run-isolated settings disable API-key helpers, and the Claude CLI adapter (print or TUI route) launches only after a
metadata-only auth probe proves a first-party `claude.ai` subscription. A board
can't even be constructed holding an api-key seat without opting in.

**Claude execution is subscription-CLI-only (amended 2026-10-08; formerly TUI-only).** Fable and Opus require the homebrew backing and
run through the subscription-proven Claude CLI adapter with the exact requested model:
`PHASE_LOOP_PANEL_CLAUDE_ROUTE` selects `print` (the default: `claude -p --output-format stream-json`,
never `--bare`, with `--no-session-persistence`, launched only after a `claude auth status` preflight, with an env-scrubbed launch and
`system/init.apiKeySource == "none"` asserted in-band) or `tui` (the existing Claude Code self-PTY
adapter, now an opt-in fallback). See the 2026-10-08 `claude -p` ruling (`plans/decision-claude-print-subscription-route-20261008.md`, agent-harness#1391).
An alternate backing reports `tui_backing_required` before gateway access. No API, SDK, Messages, direct
HTTP path may fulfill those seats. Under Claude Code the seat defers as
`under_claude_code` with a native-fill request the driving session fills natively
(EC-REVIEWTRUTH-14); a non-native host that cannot run the adapter reports
`tui_adapter_required`; an unproven subscription reports
`subscription_auth_unproven`. On the print route, a `system/init` whose `apiKeySource` is not
`"none"` (or a `result` with no `system/init`) reports `claude_print_subscription_unproven`, an
`api_retry` with an authentication, billing or org-not-allowed error reports
`claude_print_auth_drift`, and a session that emits no event within the stall bound reports
`claude_print_stalled`; an unrecognised `PHASE_LOOP_PANEL_CLAUDE_ROUTE` value reports
`panel_claude_route_invalid` and never silently falls back. `sdk` is a named member of the
transport seam (`tui | print | sdk`) that EC-REVIEWTRUTH-18 does not admit: selecting it reports
`panel_claude_transport_not_admitted`, also without fallback. Today's adapter has no typed classifier-refusal
capability, so refusal-looking text never triggers fallback. The bounded future
policy permits one Opus TUI retry only for typed classifier refusal plus an
independent defensive-security attestation, then fails closed.

**Seat routing keys on the vendor's harness-nativeness, never on model tier** (maintainer
rule; agent-harness#396 / #525 / #924). A harness fills the seat of its OWN vendor with its
native subagent; every other seat runs through that vendor's CLI lane, and the Anthropic seat
on any host other than Claude Code through the subscription TUI adapter (amended 2026-10-08, agent-harness#1391: read as the subscription-proven Claude CLI adapter, print by default with the TUI as the opt-in fallback; the "TUI adapter" cells below mean the same). No cell admits an API key, SDK,
direct HTTP call, gateway backing or alternate endpoint; a native fill counts only once its
verdict is bound.

| host ↓ / seat vendor → | Anthropic (`claude-opus-5-6` / Fable) | OpenAI (`gpt-6.3-astra`) | Google (`gemini-4-neon`) | xAI (`grok-4.7`) |
|---|---|---|---|---|
| Claude Code | native sub-agent (emit → fill → invoke) | `codex` CLI | `agy` CLI | `grok` CLI |
| `codex` | TUI adapter (self-PTY) | native `codex` subagent | `agy` CLI | `grok` CLI |
| `agy` (Antigravity) | TUI adapter | `codex` CLI | native, where the CLI offers subagents | `grok` CLI |
| `opencode` | TUI adapter | `codex` CLI | `agy` CLI | `grok` CLI |
| standalone runner | TUI adapter | `codex` CLI | `agy` CLI | `grok` CLI |

Implemented today: only the Claude Code → Anthropic cell (agent-harness#921). Under `codex`,
`agy` or `opencode` the host's own vendor seat is still launched as a CLI subprocess; the
remaining cells are tracked on agent-harness#924.

---

## Board presets

Nine built-in presets (`advisor_board.presets`), each a named, purpose-tagged,
open-ended seat list. Load via `load_boards()` (self-validates every preset against
the matrix at load time).

| Preset                  | Purpose               | Seats (model · effort · harness · lens) |
| ----------------------- | --------------------- | ---------------------------------------- |
| `default`               | premerge-review       | gpt-6.3-astra · high · codex · red-team ; gemini-4-neon · high · gemini · alternative-approach ; claude-opus-5-6 · high · claude · correctness ; grok-4.7 · high · grok · adversarial |
| `code-review`           | code-review           | grok-4.7 · high · grok · adversarial ; claude-opus-5-6 · high · claude · correctness ; gpt-6.3-astra · high · codex · red-team ; gemini-4-neon · high · gemini · alternative-approach |
| `brainstorm`            | brainstorm            | claude-sonnet-5 · medium · claude · adversarial ; gpt-6.3-astra · medium · codex · supportive ; gemini-4-neon · high · gemini · lateral |
| `doc-edit`              | doc-edit              | claude-sonnet-5 · low · claude · copyedit ; gpt-6.3-astra · low · codex · structure |
| `legal-review`          | legal-review          | gpt-6.3-astra · high · codex · opposing-counsel ; gemini-4-neon · high · gemini · risk-liability ; claude-opus-5-6 · high · claude · authority-verification |
| `legal-strategy-review` | legal-strategy-review | gpt-6.3-astra · high · codex · red-team ; gemini-4-neon · high · gemini · alternatives ; claude-opus-5-6 · high · claude · downside-ethics |
| `legal-brainstorm`      | legal-brainstorm      | claude-sonnet-5 · medium · claude · aggressive ; gpt-6.3-astra · medium · codex · conservative ; gemini-4-neon · high · gemini · creative |
| `general`               | general               | gpt-6.3-astra · high · codex · adversarial ; gemini-4-neon · high · gemini · alternative ; claude-opus-5-6 · high · claude · completeness |
| `solo`                  | general               | claude-opus-5-6 · high · claude · completeness |

**Catch-alls for unmodeled tasks.** `general` (top-tier cross-vendor panel) and
`solo` (one top-end member) are the domain-agnostic fallbacks — hand either any task
and it convenes frontier review without a pre-defined domain board. Both default to
top-end models: an unanticipated task is not assumed low-stakes, so the safe default
is frontier; dial down explicitly when a task is known-cheap.

**Parallel by default.** `invoke_board` / `invoke_panel` run their legs
CONCURRENTLY out of the box (a bounded thread pool — wall-clock ≈ slowest leg, not
the sum). `max_concurrency` is the knob: `None` (default) = parallel; `1` =
sequential (the opt-in escape hatch for debugging / rate-limits / a constrained
host); `N` = cap at N. Result order is always preserved regardless of finish order.

**Claude review seats default to Opus 5.6.** The `default`, `code-review`,
`legal-review` and `legal-strategy-review` boards use `claude-opus-5-6`.
The governed review and premerge gates use the same model through
`panel_invoker.DEFAULT_LEG_MODELS["claude"]`. Explicit `claude-opus-5-5` and
`claude-fable-5-1` seats remain supported under the `fable` alias.
The divergent-thinking boards (`brainstorm`, `doc-edit`,
`legal-brainstorm`) deliberately keep Sonnet, where a diverse / cheap voice is the
right tool. The legal boards encode the PRIMARY review lens per seat; the richer
4-lens-per-seat + apex-Opus seat + verify-round + retrieval-grounded
citation-verification treatment is a documented deep-seat follow-on
(`advisor_board/CONTRACTS.md`), not yet built.

`default` **is** the shared four-vendor fixture board (`fixtures.DEFAULT_BOARD`).
The explicit `PANEL_LEGS == (codex, gemini, claude)` and `invoke_panel` API stay
separately frozen for legacy callers (proven in `tests/test_advisor_board_golden.py`).

The president availability ladder is Fable (the Anthropic seat — Opus 5.6 by default) → Sol → Grok 4.7 → Gemini 4 NEON
(`Sol` is the GPT seat alias, not the Sol product: `gpt-6.3-astra` by default; `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6.1-sol` and `gpt-5.6-sol` are accepted as explicit ids).
It advances only on typed unavailability, not on disagreement or a blocking ruling.
`requires_president` landing policies execute it (`invoke_board(president_invoke=)`)
and fail the landing closed without a ruling. The ladder runs through the president's
own operation, `public_board_president.v1` (`president_operation.py`), never through a
review leg. Under Claude Code the Fable rung defers to a native fill, which you resume
with `--native-president FILL.json`. Elsewhere it runs as a brokered Claude session
(print by default, TUI when `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui`), and Sol, Grok and
Gemini run brokered (`advisor_board/CONTRACTS.md` → ABDPRESROUTE).

### Invoking a board

```sh
phase-loop advisor-board <artifact>      # runtime-composed four-vendor board
```

Under Claude Code, the claude seat can be filled natively instead of by a spawned
session:

```sh
phase-loop advisor-board <artifact> --emit-native-request [--native-fill-dir DIR]
# prints native-fill/<request_id>/ (request.json, artifact.md, instructions.md), by default under
# $XDG_STATE_HOME/phase-loop/advisor-board/; keep DIR outside the reviewed repository.
# Write review.md into the printed directory, then:
phase-loop advisor-board <artifact> --native-leg claude=<dir>
```

`--emit-native-request` stages the board and writes the request without spending any
seat; `--native-leg` is checked against the staged artifact, brief and composition
before any seat launches.

The public CLI does not accept `--board` or `--seats`, and does not load `[[boards]]` or
`default_board` from the TOML configuration below. It does read that file's `[president]`
ladder for a landing tier that needs a president, and exits 2 if it is invalid. Named presets and custom boards are library interfaces;
they are not operator controls for this command. CLI configuration is follow-up
[agent-harness#927](https://github.com/Consiliency/agent-harness/issues/927).

**A seat that cannot be seated is named, never dropped silently** (agent-harness#1431). The
default (bounded) board is composed from the vendors that are on PATH and pass their probes;
a vendor that does not is left out and its seat is backfilled onto another vendor. Every
excluded seat is reported, at composition and again with the result:

```text
advisor-board: composition: gemini:gemini-4-neon:high:alternative-approach excluded [agy_image_unqualified]: the agy binary is neither a shipped release member nor qualified on this host -- fix: run `phase-loop agy-qualification run` to qualify it on this host, or ...; replaced by grok:grok-4.7:high:correctness
```

Under `--json` a board result, a composition refusal, and `native_fill_requested` emit records
(both `advisor-board --emit-native-request` and `run-train --governed --emit-native-request`)
carry the same `composition: {seats: [...], excluded: [{vendor, seat_key, code, why, fix,
replaced_by}]}` shape. `native_fill_requested` emit records also carry `composition_excluded`
matching `composition.excluded` and the request file, while the on-disk `request.json` file
keeps its `composition` seat list and carries the exclusions as `composition_excluded`. The `code` is the probe's own refusal when it
raised a typed refusal of ours (a `seat_jail.NOTICES` key such as `agy_image_unqualified`, with
that table's text and fix), otherwise `board_seat_cli_not_on_path`, `board_seat_probe_failed`,
`board_seat_probe_timed_out`, `board_seat_scratch_unavailable`, `board_seat_not_logged_in` or
`board_seat_unauthenticated`. `board_seat_cli_needs_companion_files` means the `grok` on `PATH`
is a launcher script, such as npm's: the isolated probe holds only that one file, so put the
directory of the self-contained `grok` binary first on `PATH`. npm usually installs that binary
in `~/.grok/bin`.

With `--landing-tier`, the tier's policy is checked on the composed board at composition. A
`plan` or `production_code` board needs one seat of each of the four vendors, so a board with
an excluded seat stops there, before a native-fill request is emitted or any seat starts:

```text
advisor-board: refused at composition [review_board_policy_mismatch]: the production_code landing tier does not accept this lineup, and no seat was launched: ...; gemini:... was excluded at composition [agy_image_unqualified] -- fix: run `phase-loop agy-qualification run` to qualify it on this host, or ...
```

Exit 2; under `--json` the result is `{usable: false, status: "UNAVAILABLE", refusal: {stage:
"composition", code, detail, landing_tier}, composition: {...}}`. Except with the
`tests_only` and `docs_only` tiers, `--monitoring-policy
heartbeat_only` seats the frozen four-vendor board and composes nothing, so nothing is
excluded there: its whole-board preflight qualifies a new agy build on first use, or refuses
with a typed code.

**Advisory runs over a standalone document** (agent-harness#802):

```sh
phase-loop advisor-board research-bundle.md --advisory --json
```

`--advisory` reviews a research bundle, memo, roadmap or plan under the advisory contract
(`advisory.v1`, `advisor_board/advisory_contract.py`) instead of the code-review brief. The
bundle's own charter scopes the analysis, and the verdict protocol still takes precedence. It
runs through the same HARDEN review operation and sandbox as the default board, against a private
scratch authority with no staged tree, so it needs no git repository. It is **non-gating**:
`--landing-tier`, `--native-president` and capture are refused with it, and `invoke_board`
(`AdvisoryLandingRefused`) and the governed gate (hold `advisory_not_landing_evidence`) refuse any
landing path whose brief is an advisory contract (`advisory_contract_not_landing_evidence`).
Inherited `GIT_*` variables are removed for the run and named in one stderr note; `HOME`,
`XDG_CONFIG_HOME` and `PATH` still select git's global config and binary. Its JSON adds
`board: "advisory"`, `composed_board` (the composition it ran), `mode: "advisory"`,
`gating: false` and `contract: {id, sha256}`. Seats run only on Linux. On any other host, the
refusal is followed by a hint line.

Runtime entry point: `panel_invoker.invoke_board(board, artifact, ...)`. Legacy
callers keep using `panel_invoker.invoke_panel(...)` unchanged.

**Choose inline, read-file-and-stage, or true by-reference material.** Use
`artifact="..."` only for small inline text. Use `artifact_ref="path/to/bundle.md"`
(or an ordered list of paths) and `brief_ref="path/to/brief.md"` when you want the
runtime to read local files and stage their bytes into `review-bundle.md` or
`review-instructions.md`; this keeps the caller context lean but every leg still
receives the file contents. Use `context_refs=["/path/to/material.pdf"]` for the
true by-reference mode: the runtime stages a path and metadata manifest instead of
file bytes, and each leg must intentionally inspect the referenced local file with
its own tools.

`artifact_ref` wins over `artifact` if both are given. Missing `artifact_ref`,
`brief_ref`, and hard `context_refs` paths fail closed. `context_refs_soft_warn=True`
can emit `MISSING` or `UNREADABLE` manifest entries instead. Pathnames and hashes can
still disclose sensitive metadata, and a leg may disclose file contents after it
intentionally inspects a referenced path unless an output policy forbids disclosure.
Remote providers, sandboxed backings, or service-backed harnesses may not share the
caller host's local file access, so `context_refs` is safest only when the selected
provider/backing can see the same filesystem. Entry points: `invoke_panel` /
`invoke_board` / `invoke_panel_request`.

**Legs run in parallel by default.** `invoke_board` / `invoke_panel` fan their
seats/legs out across a bounded thread pool, so wall-clock is ~`max(leg)`, not
`sum(leg)` (the legs are blocking subprocess I/O). Both take a single
`max_concurrency` knob — **parallel by default** (`None` → bounded by
`min(len(seats), 8)`); pass **`max_concurrency=1` for sequential** (debugging, a
throttled provider, a constrained host), or `N` to cap. Seat order and
fail-closed-per-seat semantics are identical regardless; the governed gates thread
the knob through, defaulting to parallel.

**Pointer briefs** (agent-harness#1204):

```sh
phase-loop advisor-board bundle.md --pointer-brief --json
```

`--pointer-brief` declares that the brief tells reviewers to open files in the staged tree instead of carrying their content inline.

Jailed repository reviews start with the bundle's scope and index. List every changed path
and acceptance criterion there, with pointers to relevant diff hunks, source files and
verification evidence. Seats retrieve those details in bounded reads. Standalone documents
and sealed reviews still receive full-material review instructions.

The runtime warns before launch if the resolved UTF-8 bundle exceeds 64 KiB, including
bundles supplied by file. This catches bulk evidence while leaving room for a review index
and supporting context. Set `--max-staged-bundle-bytes BYTES` to refuse an oversized board
with `seat_review_bundle_too_large`. Bundles are never truncated.

**Before launch.** Before any seat launches, the board checks each seat's route. A seat that cannot open files gets `seat_pointer_brief_unreadable`, printed on stderr. For Claude, Codex and Gemini (agy), that is a brokered seat that does not take the jailed route on this host. A Claude, Codex or Gemini seat that is jailed (agent-harness#1132, agent-harness#1170) has file access, and so does a Claude seat filled natively.

**What happens to that seat.** It still runs, but its verdict is **not source-grounded**:
- It does not count toward the floor, the landing count or the pre-merge minimum of reviewers.
- The president sees it as "not counted".
- A `DISAGREE` from it still blocks.

Only when the flag is set, the payload adds `grounded_seats` and `legs[].source_grounded`, and appends these notices to the `notices` and `legs[].notices` lists that every board payload has.

**The fix.** Inline the referenced content, or fill the seat through a route with file access: for Claude, the jailed route or a native fill; for Codex and Gemini, the jailed route (agent-harness#1170).

### Single-seat landing tiers

Run from the repository being reviewed:

```sh
phase-loop advisor-board /absolute/path/to/review-bundle.md --landing-tier tests_only --json
```

With `tests_only` or `docs_only`, composition chooses the first eligible reviewer
in the built-in president ladder order (Claude, Codex, Grok, Gemini). Repository
and user ladder settings apply to president routing. Composition checks CLI
availability and subscription auth, skips Grok while its tool-surface gate is
closed, and skips seats with a current jail qualification failure in the retry
cache. If every candidate is excluded, the refusal includes each seat's reason
and fix. Once composition selects a seat, a refusal at launch ends the run with
exit 1. The ladder is used only during composition.

Exit 0 means one usable source-grounded review exists, including a review whose
verdict is `DISAGREE`. Read the verdict in `legs[].text` in the `--json` output.
For inline bundles, include the source material in the bundle. With
`--pointer-brief`, only a leg whose route can read the staged files counts.

### Opt-in governed web research

`ResearchPolicy(enabled=True)` gives enforceable homebrew Codex and Claude TUI
seats session-local access to PMCP `scoped_advisor_audit.v1`. The integration
pins `pmcp==1.20.0`, requires its exact capability declaration, and exposes only
`gateway.health`, `gateway.catalog_search`, `gateway.describe`, and
`gateway.invoke`. PMCP then permits only Firecrawl
search/scrape/crawl/map/extract and Bright Data search/scrape/crawl/query/fetch/unlocker tools. Resources, prompts, ambient MCP servers, and mutation tools are
absent or denied. The runtime supplies run-local, highest-precedence definitions for
both approved providers plus a final manifest overlay, and strips inherited `PMCP_*`
controls before launch. Codex native web search/apps and Claude's Chrome integration
are disabled. Claude receives the same four PMCP controls in its tool-availability and
pre-approval CLI lists, receives only the staged review directory rather than the live
repository, and remains subscription-TUI only; research does not introduce an API,
SDK, direct-HTTP, gateway, or native Task fallback for Claude seats.

Each seat gets a unique lock directory, audit file, and typed run/seat/evidence
correlations. A seat cannot claim successful research from its prose: the runtime
waits for PMCP's fsynced `audit.completed` record, validates the contiguous audit,
fails the whole research ledger if any invocation has mismatched run/seat/evidence
correlations, and attaches only a privacy-safe ledger plus policy/audit/ledger digests. Source
references are hashed; raw queries, results, credentials, and authorization headers
are not emitted through observability. Gemini's `agy` adapter, Grok (which lacks a
proven session-local user-config isolation switch), Omnigent seats, native host
legs, and custom spawn callbacks currently report
`UNAVAILABLE/research_profile_unenforceable` when research is enabled.

```python
from dataclasses import replace
from phase_loop_runtime.advisor_board import ResearchPolicy
from phase_loop_runtime.advisor_board.composition import compose_review_board
from phase_loop_runtime.panel_invoker import invoke_board

board = replace(
    compose_review_board(),
    research_policy=ResearchPolicy(enabled=True),
)
result = invoke_board(board, "", artifact_ref="path/to/research-brief.md")
for leg in result.legs:
    print(leg.seat_key, leg.status, leg.research_status, leg.research_ledger_digest)
```

---

## Custom boards through the library

This section describes `advisor_board.config.load_boards()`, not CLI setup.
Library callers explicitly load boards layered over presets from
`$XDG_CONFIG_HOME/agent-harness/advisor-boards.toml`
(`advisor_board.board_config_path()`; shape frozen by
`fixtures/advisor-boards.example.toml`). A user board with the same name as a
preset overrides it.

```toml
# ~/.config/agent-harness/advisor-boards.toml
default_board = "my-review"          # library default; does not configure the CLI

[[boards]]
name = "my-review"
purpose = "code-review"
research_enabled = true                 # optional; default false, exact PMCP profile

  [[boards.seats]]
  model = "gpt-6.3-astra"                # must be a registered model…
  effort = "high"                    # …at/under its effort ceiling…
  harness = "codex"                  # …on a compatible lane (else config-time reject)

  [[boards.seats]]
  model = "claude-sonnet-5"
  effort = "max"
  harness = "claude"
  lens = "adversarial"               # optional thinking lens; distinguishes same-model seats
```

Rules enforced at `load_boards()` time (never a silent drop):

- an unknown config key → clear error;
- an unregistered model or a cross-vendor `(model, harness)` pairing → rejected
  with the valid lanes named;
- an effort above the model's ceiling → rejected;
- `allow_api_key_fallback` defaults `false`; an api-key seat without opting in is
  rejected (never-silent-key);
- `backing` defaults `homebrew`; set `omnigent` for a breadth-harness seat (routes
  through the gateway when available, skips-with-warning when not).

Two seats that differ only by `lens` (or model/effort) are fully expressible: results
are keyed by **seat position** with `seat.seat_key` as the human-readable label, so
a two-same-vendor board is not collapsed.

---

## Migration note — for existing `advisor-panel` callers

**Nothing you have breaks.** The rename is additive and back-compat by construction:

1. **The name.** `advisor-panel` → `advisor-board`. The old name remains a working
   alias: `/<harness>-advisor-panel` still resolves (to the current advisor-board),
   agent instructions that say "advisor-panel" keep working, and
   `canonical_skill_name()` maps the alias back. There is **no** action required to
   keep an existing invocation working; prefer `<harness>-advisor-board` for new
   instructions.

2. **The runtime API.** `panel_invoker.invoke_panel(artifact, legs, ...)` keeps the
   same positional contract and disabled behavior. It has one additive keyword-only
   `research_policy=None` parameter. The live governed gates
   (`governed_review`, `governed_premerge`) no longer call it: they run through
   `governed_board_gate` and `invoke_board`. The
   `invoke_board(board, artifact, ...)` seam is *additive*; migrate to it only when
   you want boards/presets/breadth. When you do, the `default` board reproduces the
   legacy 3-leg run byte-for-byte on its three shared legs (codex, gemini, claude):
   launch order, per-leg argv/env/timeout, status, text, and failure semantics. Its
   fourth seat (Grok) is checked separately.

   - **One intentional result-shape enrichment:** `invoke_board` populates
     `PanelLegResult.seat_key` with a richer per-seat label (e.g.
     `codex:gpt-6.3-astra:high:red-team`) instead of the bare leg (`codex`). `.leg` is preserved, so
     any caller keying on `.leg` / `.status` / `.usable` is unaffected; this only
     *adds* the ability to tell two same-vendor seats apart. This is the sole
     contract-sanctioned delta (ABDRESOLVE finding 4), asserted explicitly in the
     golden proof.

3. **The presets.** The public `advisor-board` command composes its board through
   the runtime. Named presets and custom TOML boards are available to library
   callers through `load_boards()`; the CLI does not select them.

4. **Auth / observability posture is unchanged for the default path.** Subscription
   stays the default lane; the default board scrubs vendor keys exactly as before;
   `sink=None` (the default) emits no observability envelope, so the live default
   panel stays byte-neutral.

## Explicit heartbeat-only monitoring (agent-harness#892)

`invoke_board(..., monitoring_policy="heartbeat_only", cancel_event=event)`
requests one attempt per seat without model-thinking or silence deadlines.
Omission means `bounded` and retains the backstop; timeout overrides conflict
with heartbeat-only. Silence and flat CPU indicate `progress_unobserved`, not
provider health. No reviewer is dropped or substituted by policy preflight.

| Route | Bounded | Heartbeat-only |
| --- | --- | --- |
| Brokered homebrew/subscription Claude (print or TUI route) | Jailed TUI allows up to 20 minutes from submit with a repainting spinner and interrupt footer, within the review deadline | Supported on Linux with bwrap |
| Brokered homebrew/subscription Codex | Token launch margin tied to `leg_deadline + 300 s` (2100 s for default 1800 s backstop) | Supported on Linux with bwrap; no wall-clock deadline, enforces the 2100 s launch floor (`CODEX_LOGIN_MIN_S`) and remains bounded by the non-refreshing access token's `exp` (`codex_seat_token_expiring` if outlived; agent-harness#1951) |
| Brokered homebrew/subscription Grok | Refused with `grok_tool_surface_unverified` while the Grok tool-surface gate is closed | Same gate; then supported on Linux with bwrap |
| Brokered subscription Gemini / agy | Existing internal print timer | Qualified image and Linux memfd/pidfd support required |
| Gateway, API-key, capture, research, native host fill | Existing route restrictions | Unsupported |
| Legacy invoke_panel | Existing behavior | Unsupported |
| CLI default four-vendor board | Existing behavior | Preserves four vendors; refuses before auth if Gemini capability is missing or changed |

The Gemini extension (agent-harness#905) admits only a closed set of qualified
`agy` Linux x64 entry images, `gemini_heartbeat.QUALIFIED_IMAGES`, loaded from the shipped
package data `phase_loop_runtime/data/agy_catalog.json`:
1.5.3 (SHA256 `7ca212748ca0dfda718efbc39a776a104472e7e9344d4b6ea147c543684f96a3`).
A host on an older release can self-qualify it from any listed stable upstream release
(forward provenance, AGYROLL PROVFWD); a host far behind may need several calls, each
bounded by a per-call download budget and a daily cap.
It requires sealed memfd/pidfd support in the running Python/kernel. It uses
literal `--print-timeout 0`, stdin input (one event when the sealed prompt fits one
chunk, acknowledged chunks otherwise; agent-harness#1175), deny-all settings and no
staged-tree attachment. The executable/settings are immutable mounts in a private
namespace-owned HOME. Credential targets are referenced, never copied or restored;
legitimate refresh writes survive. Required bwrap flags are checked at admission.
Adding an image to the set needs its own qualification first. The
runtime hashes the single `agy` resolved on `PATH` once and binds that digest into the
profile evidence. A set member is admitted as `release_qualified`. Any other digest is
admitted only if it is a genuine stable upstream release for the host's platform that
this host has self-qualified (agent-harness#1076): on first use, the whole-board preflight
verifies the release asset's published digest and archive member without executing
anything, then runs the same three live operations, and records the result in a per-user,
per-host, HMAC-bound store. Such a seat is `locally_qualified` and counts at every tier.
A user config `[agy] self_qualification = false` restores the hard refusal. See
CONTRACTS.md "First-use self-qualification".
When the `agy` on `PATH` cannot be used for a reason of its own (unreadable, over the size
bound, not qualified, a failed record, first use failing), a seat admits an
already-qualified image found on the host instead (the hold): a release member, or a
locally qualified image, from the harness cache or
`/opt/consiliency/operational-clis/agy`. That seat runs the held image's sealed memfd, and
its evidence says so (`provider_admission_source: "lkg"`, with the reason and the subject's
digest). A held image is never older than the release named by the subject's versioned vendor
directory (`<x.y.z>-<digest>/agy`) or by `PHASE_LOOP_AGY_NEWEST_RELEASE_VERSION`, when either is
present. With nothing to hold, the original refusal stands. **Not covered:** managed-release
seats (on every route), and the jailed standalone Gemini route, which refuses a held
admission. Whether a seat is managed is decided by where its `agy` resolves: the deployed
`current/bin/agy` resolves into the managed releases root and is never held, while a copy
of the guarded frontdoor placed outside that root is a standalone subject and can be.
`[agy] hold = false` turns it off; `[agy] hold_deny` lists image digests never held. A bad
`hold` or `hold_deny` value turns the hold off without touching a valid
`self_qualification`. `phase-loop agy-qualification run` prints `source` and, for a held
image, the reason and the subject's digest. `phase-loop agy-qualification status` reports a `hold` object with the per-route
coverage and the candidate, never an image in use. See CONTRACTS.md "HOLD — availability
floor".
Each member has its own redacted record v2,
`plans/evidence/agy-<release>-linux-x64-qualification.json`, bound to the seat QCI
(`agy_qualification.seat_qci()`) rather than to source hashes; the records are not a
second admission source. The `qualified-agy-image` CI check runs
`verify_qualified_agy_image.py --contract` on every pull request and push, with no path
filter: the catalog parses strictly and is not empty, every member has one agreeing v2
record, and every record's QCI equals the tree's, or it fails with
`requalify: <members>`. Publication is gated by the strict hermetic conformance suite (no
skip can pass) plus `--release` (AGYROLL §3.3, §3.4), so a release needs no live run while
the QCI is unchanged. The per-PR route-core gate (agent-harness#1029) and the full source
pin (agent-harness#1032) are removed. Nightly and manual runs also check the newest
upstream release (advisory) and the newest member's archive and extracted executable.

Rejected, empty and native-failed streams retain fixed diagnostics and remain
non-votes. The qualification driver records distinct completion, cancellation
and owner-loss receipts with namespace/process/fd observations. Helper image
checks are sampled; the entry pin does not freeze every helper. Abrupt owner
loss may briefly release the blocked execution gate before parent-death cleanup.
See the qualified Gemini extension in the advisor-board contracts for the full
scope and the repository's qualification script. These receipts are separate
from the historical bounded-success verifier.

Only admission has a finite 10-second window. Once admitted, the broker waits
for completion, terminal failure, cancellation, or owner loss. Provider PID
namespaces enforce owner-loss cleanup, including descendants that detach their
sessions. Metadata-only `review_monitoring.v1` snapshots live below
`stream_dir/<invocation>/seat-<position>.json` (default:
`<repo>/.phase-loop/review-monitoring/`). Final leg records expose
`review_monitoring` without changing legacy dataclass serialization.
No record proves provider-side billing settlement or remote request health.

With a staged review tree, heartbeat-only retains the required egress namespace.
Its holder and uplink follow an owner pipe rather than a wall-clock lease; context
exit or owner death closes them. The provider ownership namespace is created
after network entry and before capability removal, so cancellation ownership
does not restore the provider's ability to change its firewall. Missing required
egress remains a DEGRADED leg with the exception detail, never an isolation claim.

## Session names for Claude seats

A Claude panel seat appears in the Claude app's session list as `<repo> · <mode> · [<topic> ·]
<seat> · <UTC date time>`, for example
`agent-harness · review · claude-opus-5-6:high:correctness · 10-09 10:42Z`. The seat part is the
board's seat key without its leading harness segment, so two Claude seats that differ only in
their lens get different names. The label is at most 80 characters and always ends with the time;
when it does not fit, the topic gives way first, then the repo, then the seat part. Without a
name, Claude titles a seat by summarising its first message, which is the whole review prompt.
- **Where:** the jailed seat and the non-brokered seat. The sealed seat (and so the president) is
  not renamed: the HARDEN evidence verifier holds its argv token-for-token.
- **Topic:** set `PHASE_LOOP_SEAT_TOPIC` to add a short topic. It is never read from the review
  material, because the label is visible in the process list on a shared host.
- **Off switch:** `PHASE_LOOP_SEAT_SESSION_NAMES=0`.
- **Evidence:** the retained argv shape records `--name <CLAUDE_SESSION_NAME>`, never the label.

## Jailed review seats (agent-harness#1132)

A brokered Claude seat can run with its full tool set inside a per-seat jail, reading the
staged clone and the review bundle through tools instead of receiving the bundle inline.
The jail, not the CLI's permission settings, is the boundary. A brokered review seat that
cannot run jailed is degraded and does not run, with a typed notice and its fix; it is never
run toolless and never counted toward the reviewer floor (agent-harness#1244).

### Jailed Claude transports (SEATS CLAUDE, agent-harness#1820)

**Jailed Claude default:** `print`, an interim choice (OD-3b, the print-route record's §4c); its open egress ended with CLAUDENET, and it awaits its row window.

The jailed Claude seat reads `PHASE_LOOP_PANEL_CLAUDE_ROUTE`. Unset or blank selects `print`.
`tui` selects the TUI, the default before. Each transport needs its own qualification pass on a
host, so the first jailed Claude review after the change qualifies the jail once more. Use your
own Claude login to review your own work; the record does not cover a seat on another person's
login. `print` is the jailed print transport: the jailed TUI command plus `-p`, stream-json
output with the prompt on stdin, and `--no-session-persistence`, never `--bare`, in the same
jail, staged clone, tool set and teardown. **`print` is experimental and unqualified, also as
the default**: it has no row window yet (§4a items 6 and 7). It admits only one successful `result` for its own session
after a `system/init` reporting `apiKeySource: "none"`, and salvages nothing. `sdk` is refused
(`panel_claude_transport_not_admitted`), and any other value is `panel_claude_route_invalid`. A
refused value launches nothing, and no outcome of one transport launches another: choosing
`tui` is the operator's selection, never an automatic fallback.

**What a jailed Claude seat can reach.** Every transport runs behind a proxy of its own that lets
through only the requests of `seat_egress/claude-allowlist.json`, all to `api.anthropic.com`.
The seat has no other network. The proxy is installed once per user with `phase-loop seat-egress
install`; without it the seat does not run and reports `seat_egress_not_installed`. The seat also
sets `DISABLE_UPDATES=1`. The list was measured with `print` only. **`tui` is not measured on this
list**, so a `tui` seat may fail on a request that the list refuses; it then ends degraded with
its usual code. If a seat fails without a clear cause, look at `egress_observation` in the leg's
record: `denied_targets` counts what was refused, and a request outside the list shows as
`GET api.anthropic.com <other>`. So does one for a listed address whose path is not in the
normalised form; `denied_causes` counts those as `path_form`. With an expired login, Claude Code
also asks for `GET /api/oauth/profile` and one more `/api/` path, which the list refuses. So check
your Claude login first. What the containment tests of this seat cover, and what they do not, is in
[review seat readiness](./review-seats-readiness.md).

**When a `print` review fails**, it names the cause that Claude Code states: a used-up limit
(`claude_seat_login_rate_limited`, or `claude_seat_token_rate_limited` with the seat token), with
the reset time when it is given; a rejected credential (`claude_seat_login_rejected`,
`claude_seat_token_rejected`, or `claude_print_auth_drift` when Claude Code reports it as a
retry); a login token that expired during the run (`claude_seat_login_token_expired`); a server
that limits requests for a while, which is not your limit (`claude_seat_provider_api_error`, try
again later); or a hang (`claude_print_stalled`). A review that runs out of time ends as `TIMEOUT`. Any other failed run
ends as `claude_seat_result_unproven`: check your plan's usage and your Claude login, then run the
seat again. To compare, select `tui`.

Before any jailed transport launches, the seat proves its login (agent-harness#1532): no Claude
token or `ANTHROPIC_*` variable in the launching environment, a first-party subscription login
in the same login context, and one `claude auth status` in a single-use jail of the seat's own
shape, handed the exact credential the seat will use. A seat that will not run republishes its
row in `seat-modes.json` (agent-harness#1255).

The jailed transports' codes carry their OD-10 class on the mode line. A `security` outcome is
reported privately to the owner, never in a public issue.

| Code | OD-10 class | Meaning |
|---|---|---|
| `claude_seat_token_in_output` | security | the seat's output carried its credential |
| `claude_seat_token_refreshed_in_jail` | security | a Claude login was in the seat's home after the run, or the check for one could not run |
| `claude_seat_api_key_source` | security | the CLI reported a credential source other than the subscription login |
| `claude_sdk_provenance_refused` | security | the sdk worker install or packaged binding did not verify |
| `claude_sdk_worker_contract_violation` | security | the sdk worker or stream broke the worker contract |
| `claude_seat_login_unproven` | ordinary | the login proof did not hold |
| `claude_seat_result_unproven` | ordinary | the stream did not end in exactly one admitted result, and no exact cause was stated |
| `claude_seat_stream_unsafe` | ordinary | the stream broke a parser bound |
| `claude_sdk_dependency_unavailable` | ordinary | the sdk worker install, or a package it needs, is missing |
| `claude_sdk_worker_unavailable` | ordinary | the sdk host worker could not be started on this host |

A jailed launch needs an EC-EXECFIND-2 falsifier pass recorded **on this host** for
its jail boundary. The pass is stored per user at
`$XDG_STATE_HOME/phase-loop/seat-isolation-passes/<boundary-digest>.json`, with its evidence
beside it as `<sha256>.evidence.json`. The boundary binds the jail profile, projection layout,
packaged allowlist, egress policy, credential channel, transport variant, host identity,
measured host prerequisites and probe contract. A pass does not carry over from another host.
An OS upgrade that changes `/lib*` or the `/etc` subset needs a new pass. With no recorded
pass, a jailed seat of any vendor qualifies the jail on first use (see below). To run the real
falsifiers and record a pass by hand, use `phase-loop seat-sandbox qualify` for Claude,
or add `--leg gemini`, `--leg codex` or `--leg grok`; `--force` retries a cached refusal. Run the command in the same
environment as the board, including the same `PATH`, managed subject or dependency
lease, and Claude transport (`PHASE_LOOP_PANEL_CLAUDE_ROUTE`). The live boundary is re-checked
against its record, and a launch without a pass that holds is refused before any effect with a
`seat_jail_qualification_<reason>` code, such as `seat_jail_qualification_binding_changed`.
A pass record binds this host, the falsifier-run layout and the
run's evidence, which is re-hashed on every check. A copied, stale or hand-written record
does not qualify another host or another run. The operator's own account can still forge
one, and that is accepted, because the operator is trusted.

**The pass store's directories must be private to you.** This applies to
`$XDG_STATE_HOME` (usually `~/.local/state`), its `phase-loop` directory and
`phase-loop/seat-isolation-passes`. Each must be a directory you own, must not be a link, and
must not be writable by others. A group-writable directory is accepted only when its group
is your own user-private group. That is the usual umask-002 layout, where your primary
group is named after you and has no other members, and no other account uses it as its
primary group. Anything else is refused with `seat_jail_qualification_store_unsafe`. To fix it,
run `chmod go-w` on those three directories, or `chmod 0700`. Neither the
qualification nor the gate ever changes these permissions for you. The store defends against the
seat uid, stale records, other hosts and accidental reuse. Gemini seats are jailed with tools
too (agent-harness#1170): the seat's egress goes through an allowlisting proxy, installed
once per user with `phase-loop seat-egress install` (node 22.12+ and npm); without it the
Gemini seat is degraded and does not run, with that fix. The pinned proxy also needs `which`,
`bwrap`, `socat` and `rg` (ripgrep) on the host; without one, the layer reports
`seat_egress_not_installed` and names the missing tool (agent-harness#1912). Grok
has a registered jail profile and never runs unconfined. While its tool-surface gate is closed,
the seat is degraded and does not run, with `grok_tool_surface_unverified` (agent-harness#895);
on a review with no staged tree it is degraded with `seat_sandbox_not_staged`.
An `--advisory` run stages no tree on purpose and keeps every seat on the inline route.

**Where the host supports the jail, Claude seats are jailed by default, and the jail is
qualified on first use.** The seat's credential is your Claude login, which is normally
present (see below). So on a host that has the prerequisite below, every brokered Claude
seat with a staged tree takes the jailed route.
- **No recorded pass:** if no EC-EXECFIND-2 pass is recorded for this host and jail boundary,
  the harness runs that qualification itself, once, before launching. This is the
  same as `phase-loop seat-sandbox qualify` for that leg. Concurrent seats and boards with the
  same boundary wait for that one run, for at most 10 minutes or until the leg's deadline.
- **On a pass:** the pass is recorded, and the seat runs jailed. Its mode line reads
  `jailed (qualified now)`.
- **On a failure, or if the run cannot happen:** the seat is degraded and does not run (it
  never falls back to a toolless seat), and its mode line names
  `seat_jail_qualification_<reason>` (for example
  `seat_jail_qualification_uid_switch_denied`) and the fix.
- **Retrying:** a failed run is not repeated on every seat. The reasons `error`,
  `retry_exhausted` and `prerequisite_missing` are retried after
  `PHASE_LOOP_SEAT_JAIL_QUALIFY_RETRY_S`, limited to at most 5 minutes (30 minutes after three
  `error` or `retry_exhausted` failures in a row). A host or falsifier refusal, such as `uid_switch_denied` or
  `falsifiers_failed`, stays cached until the jail or the host layout changes, or until you run
  `phase-loop seat-sandbox qualify --leg LEG --force`.

**Codex review seats (OD-4 accepted 2026-11-08).** The registered jail profile is
Codex's boundary, with `--sandbox danger-full-access` inside it. Tools can read their
own seat login copy and share its proxy-only measured allowlist; the copied refresh
token is empty. The CLI-shape and credential gates refuse before delivery, and a leg
counts only with parent-held evidence of a completed turn and successful command.
`codex_seat_tools_unavailable`, `codex_seat_unknown_event`, token output and refresh
codes refuse the leg. The staged workspace-write grant and retained `setfcap` are
retired; the non-brokered route retains its sandbox probe. When that probe's `bwrap` launcher
fails, the seat degrades before launch with `seat_tool_sandbox_unavailable`
(agent-harness#1335, agent-harness#1473). On the current non-brokered `read-only` route, the
notice specifically identifies a host refusing the nested user namespace (enable unprivileged
user namespaces for bubblewrap or run on a host that permits them) and falls back to the
generic `seat_tool_sandbox_unavailable` notice for other `bwrap:` failures. The retired
`workspace-write` read-only staged-tree cause is kept in the classifier as a historical case
and fires only when a `workspace-write` probe reports `Read-only file system` under the
staged workspace tree. There is no unconfined review-seat fallback. Decision:
`plans/decision-seats-codex-boundary.md`
(agent-harness#1916). The provider-free receipt is not a `done-local` row window.

**Seat modes.** Before any seat launches, the board prints one line per seat
(`advisor-board: seat mode: ...`), and the `--json` payload carries `seat_modes`. The modes
are:
- `jailed`: tools inside the jail. `credential` names `login` or `seat_token`.
- `unconfined`: tools on the staged tree without a jail. No shipped review vendor uses it now:
  Claude, Codex, Gemini and Grok all have a registered jail profile.
- `remote`: selected by the remote rung. JAILCORE publishes the mode but ships the rung off.
- `sealed`: no tools; the bundle is inlined. A brokered review seat is never `sealed`: a
  route that is not jailed is `degraded` (agent-harness#1244).
- `degraded`: will not run. The line reads `degraded — will not run [<code>]: <reason>;
  fix: <command>`, before the board starts.
- `native`: filled by the driving session.

Every mode other than `jailed` names its notice code, its reason and a one-line fix. The
same modes are written to `seat-modes.json` in the stream directory.

**Review-seat route order.** A brokered review tries four rungs: its registered local jail
profile, remote placement, native fill, then degraded. A failed local rung descends only for
`seat_sandbox_unavailable_host`, `seat_sandbox_unavailable_tiocsti`,
`seat_sandbox_unavailable_seat_uid` or `seat_egress_not_installed`, unless a reviewed
routed-remote row or capacity grant explicitly selects remote. All other route failures are
terminal and retain their typed route code. Every registered profile names an address list,
so no exception for open or unconfined egress is consulted.

The `remote` mode is inactive in the shipped kit: its descend set and packaged capacity
grants are empty. Local capacity exhaustion therefore remains degraded unless a later remote
implementation supplies a valid operator-private grant and receipt. The complete route and
egress code vocabulary is closed in `seat_route_contract.CODES`; unknown codes do not gain
a fallback.

**Managed-release seat subject.** A registered seat resolves the subject selected for this
launch, rather than importing a provider path at module load: an active dependency lease wins,
then a guarded front door into a managed release, then an absolute standalone executable found
on the call-time `PATH`. Relative `PATH` entries are ignored. A refused managed release never
falls back to the standalone executable. Its provider bytes launch only through the profile's
declared projection after the independent authority named by contract §7 is admitted; the
release cannot establish its own authority.

**Doctor vocabulary for seats.** `phase-loop doctor --json` reports the closed
`seat_jail_prerequisites[]` list with `present`, `missing` or `unknown`, plus a checklist id and
one fix sentence where applicable. Its `seat_cli_qualification[]` rows say `admits`, `refuses`
or `unknown`: `unknown` records a provider or launch measurement the provider-free doctor did
not perform, never a pass. `review_seat_private_endpoints` says `none`, `set` or `malformed`
for the operator's `[sandbox] allow_private_endpoints`, with a count and no address. The checks follow launch order—host, credential, egress, subject and
authority, jail pass, then vendor admission. `authority_missing` and `authority_invalid` are
doctor refinements that select LA1-AUTHORITY-PIN; the corresponding seat launch refuses
`seat_dependency_authority_missing` for missing authority and `seat_sandbox_refused:identity`
for invalid authority. The [team-host administrator checklist](team-host-admin.md)
contains every root action, and its renderer is print-only.

The Gemini writable overlay remains `.gemini/config`. Narrowing below that directory is deferred
to the next agy requalification window: it requires pre-seeded files and a fresh measurement on
a qualified agy release, while the retained measurement used agy 1.2.13 outside the qualified
set. The first post-TEAMHOST row window is tracked by agent-harness#1903.

**Host prerequisite (maintainer, root, once per host).** `apt install uidmap`, then
`usermod --add-subuids <start>-<end> --add-subgids <start>-<end> <operator>` (65536 ids is
conventional). The runtime never runs these. Without them the seat is degraded and does not
run, with `seat_sandbox_unavailable_seat_uid`. The host must also have `dev.tty.legacy_tiocsti = 0`.

Each local review seat is additionally bounded by one capped cgroup parent per `seat_key`.
Provider and SDK-worker child scopes share that parent. Missing delegation, an unsafe caps
record, an unsupported I/O device or a differing child-side readback leaves the seat degraded
with `seat_resource_caps_unavailable`; nothing runs uncapped. Host setup, defaults and the
opt-in probe are in [Per-seat resource caps](seat-resource-caps.md).

The runtime's own environment must also contain `pytest`: qualification runs a real falsifier run
whose wrapper imports it (agent-harness#1357). Releases after 0.7.25 depend on it, and on the
backports it needs when `/usr/bin/python3` is older than 3.11 (`exceptiongroup`, `tomli`,
`typing-extensions`), so a normal install has them. These support the separate host
helper contract, which remains 3.10-compatible; they do not make the runtime
importable below 3.12. A governed-review falsifier running this repository's own
runtime-importing test node under an older host interpreter ends in `error`, is
never counted red or green, and remains a blocking receipt (agent-harness#1549).
Without pytest, qualification fails with the typed reason `prerequisite_missing` and
the exact install command, and `phase-loop doctor` shows `seat_jail_prerequisites[]` with
`status: missing` and the same command in `fix`.

**Ubuntu 24.04+ and 26.04: the AppArmor override (agent-harness#1276).** Ubuntu's
`bwrap-userns-restrict` profile runs every child of `/usr/bin/bwrap` as
`bwrap//&unpriv_bwrap`, whose `audit deny capability` rule denies every capability. The
jail's `setpriv` uid switch then fails (`setresuid failed: Operation not permitted`;
`journalctl -k | grep unpriv_bwrap` shows the denial) and the seat is refused with
`seat_jail_qualification_uid_switch_denied`. A host without that
profile (Ubuntu 22.04, and 24.04 as measured) needs nothing. The jail itself is unchanged.
- **The fix is host policy, installed by an administrator.** `python3 -m
  phase_loop_runtime.seat_jail_apparmor` prints a root script. It adds one small named profile
  that is entered only for `/usr/bin/setpriv` (no path attachment, so a plain `setpriv` is
  untouched), grants it `setuid`, `setgid` and `setpcap`, and hands the seat back to
  `bwrap//&unpriv_bwrap` on its next exec. It uses the local include the shipped profile
  provides, appends between markers instead of overwriting, and is idempotent. The runtime
  never runs it.
- **Hosts that installed it before agent-harness#1915:** run the printed script again. The
  earlier profile stacked the hand-back instead of leaving the uid-drop profile, so jailed
  seats could not reach their egress proxy. The script rewrites the profile, keeps the local
  block it already appended, and reloads both.
- **What it changes for the seat:** nothing it could use. Measured on Ubuntu 26.04 (bubblewrap
  0.11.1): after the drop the seat has the seat uid, empty permitted, effective and bounding
  sets and no-new-privs, and cannot switch uid again; other bwrap children keep
  `bwrap//&unpriv_bwrap`; the full qualification records a pass.
- **Revert:** `python3 -m phase_loop_runtime.seat_jail_apparmor --revert` prints the script
  that removes the block and the profile and reloads the shipped profile. `--profile` and
  `--local` print the two policy texts for review.
- **Then:** run `phase-loop seat-sandbox qualify --force` on the host for Claude, and again with
  `--leg gemini`, `--leg codex` or `--leg grok` for each other jailed leg. An earlier refusal is
  cached for that jail, and without `--force` the command returns it again.

**Gemini seat login.** A Gemini seat needs 10 minutes left on the agy login. agy renews a
login that has expired, and before that only when it chooses to (its last 5 minutes on the
builds measured). A seat whose login has under 10 minutes left and has not expired waits
until the login has expired, then renews it and runs with a fresh hour. That is a wait of
up to ten minutes. The log says `gemini_credential_awaiting_refresh` and the time the wait
ends, which is the login's expiry. Nothing to run.
- **Under a bounded policy** the seat waits only if at least 10 minutes of the leg's
  deadline are left after the wait, and the wait counts against the deadline. Otherwise it
  does not wait and is launched or refused at once.
- **If a seat is refused `gemini_credential_near_expiry` or
  `gemini_credential_refresh_timeout`:** run
  `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy models` and re-run. That renews agy's
  login file (the store the seat reads, not a desktop keyring) once the login is close to
  its expiry; if agy asks you to sign in, run it again without `models`.

**Claude seat credential.** By default, the seat uses the subscription you are logged in
with.
- **What is read, and when:** at every jailed launch, the runtime reads only the current
  login's access token from the Claude CLI's own store. That is
  `$CLAUDE_CONFIG_DIR/.credentials.json`, else `~/.claude/.credentials.json`, and the login
  Keychain on macOS. It never reads or uses the refresh token.
- **A short token:** if the token has less lifetime left than the seat's deadline (its
  per-leg timeout, else 1800 s), the seat waits for you to renew the login. The harness never
  runs the Claude CLI for this. Set `PHASE_LOOP_SEAT_LOGIN_TOKEN_MARGIN_S` (seconds) to
  override the deadline as the margin.
  - **Before any seat launches:** the mode line says
    `claude_seat_login_token_awaiting_refresh`, with the minutes left. Use Claude, or run
    `claude auth login`.
  - **The wait:** the seat re-reads the store (read-only) every 30 s
    (`PHASE_LOOP_SEAT_LOGIN_REFRESH_POLL_S`), for up to
    `PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S` (default 900 s; 0 means do not wait). Other seats
    are not held. A renewed login runs the seat jailed, and the log says
    `jailed (login refreshed)`.
  - **Not renewed in time:** the seat is degraded and does not run, with
    `claude_seat_login_token_expiring` (fix: run `claude auth login`, or use Claude to
    refresh it, then re-run). The rest of the board runs.
  - A token that expires during a run ends the leg with `claude_seat_login_token_expired`.
    Re-running it reads a fresh token.
- **Switching subscriptions:** `claude auth login` to another subscription takes effect at the
  next launch.
- **No credential:** with no login and no override, the seat is degraded and does not run,
  with `claude_seat_token_missing` (fix: `claude auth login`, then re-run).

**Optional override: a dedicated seat token.** Seats follow the subscription of the session
that launches them, so an override is used only while you are logged in to the account it
was stored for.
- **Storing it:** store a long-lived `claude setup-token` token with the store command,
  while logged in to the account the token belongs to. The command reads the token with no
  echo, or from stdin, and never prints it. It refuses a terminal that cannot hide the
  input; pipe the token on stdin there. It stores the token and the account together as
  one record. It refuses if no login is found.
- **When it is used:** after `claude login` to another account, seats use the login, and
  their mode line and notices show `claude_seat_override_other_subscription`. An override
  stored by hand, without the command, is never used.
- **What to store:** the override carries no expiry information, so it should be a
  long-lived token, not a copied login token.
- **Checking it:** the store prints the account and organization it bound the token to.
  `phase-loop seat-sandbox token-status` shows them, this session's, and whether the
  override applies now. It exits 0 only when the override applies, and never shows the
  token. Logging in to another organization of the same account also moves seats to the
  login.
- **One per user:** there is one override per Unix user. Storing from another account
  replaces it.
- **Upgrading from an earlier release:** a hand-written override file is ignored until you
  store it again with `store-token`, as is an override stored by an earlier version of this
  release (which recorded the account only). A host that never runs `claude login` cannot
  use an override, because the store needs a login to bind the token to.

```bash
claude setup-token                         # mint a long-lived subscription token
phase-loop seat-sandbox store-token        # paste it (hidden); bound to your current login
```

The stored file must stay 0600 in a 0700 directory owned by you, or the leg is refused with
`seat_sandbox_refused:token_file_unsafe`.

Either credential reaches the seat only through one drained pipe. It never appears in an
argv, an environment value, a log or an evidence record, and the seat's output is scanned
for it.
- **The residual:** a jailed seat can read the credential it was given and use it for that
  credential's remaining lifetime. That is hours for a login access token, or the setup
  token's lifetime for an override. This residual is recorded under agent-harness#361
  (EC-HARDEN-5 is UNMET for tooled seats, maintainer decision D3).
- **If a leg reports `claude_seat_token_in_output`**, or `seat_sandbox_retained_after_teardown`
  on a suspect leg:
  - **With the login:** log out and back in (`claude auth logout`, then `claude auth login`). The
    access token also expires on its own within hours.
  - **With an override:** revoke it from your Claude account settings, and mint a new one.

**Replacing the seat token override.** The runtime reads the override at every jailed
launch, so you can swap it between legs or rounds. Run `phase-loop seat-sandbox store-token`
again. It replaces the record (the token and its account together) with one rename, so no
launch reads half a record or a token bound to another account. A leg that is already
running keeps its own token. Replacing the token does not
change the jail's digest or invalidate its recorded qualification. If a leg reports
`claude_seat_token_rate_limited`, the override's subscription hit a rate or usage limit. With
the login, the same outcome is `claude_seat_login_rate_limited`. The leg's detail names the
reset time when the provider gives one. Rotate or replace the credential, or wait for the
reset. The jail itself is fine.

**Notices.** Each seat's notices are `{code, seat_key, what, why, fix}` in the
`advisor-board --json` payload (`notices`, `legs[].notices`) and in the text summary. The
full vocabulary is in `advisor_board/CONTRACTS.md` ("SEATJAIL").

**Retained directories.** If teardown cannot remove a seat's directories, they are kept
under the leg's private 0700 scratch directory and the leg carries
`seat_sandbox_retained_after_teardown`. Remove them with
`phase-loop seat-sandbox reap PATH`; it accepts only a path recorded by that notice.

**Seat windows.** `phase-loop seat-window matrix` lists vendor, remote and
president rows. The shared `qualify`, `verify` and reviewed `export` commands
use the [window kit](../plans/evidence/seat-qualification/README.md). `qualify`
implements the frozen control, measured, expired-copy and board order and derives
containment only from the frozen reducer. The live gate opens only under an owner grant:
reviewed digests of a private grant line and the approved packet. The grant binds the
designated host, a start window ending no later than 10800 s before 2026-12-04T00:00Z,
Gemini, the standard context, and exactly one attempt recorded in its own hash-chained
journal plus a witness beside it. Otherwise it returns `window_owner_approval_required` before preflight or
any provider call. That cutoff has passed, so no live W1 can start until a reviewed change sets
a new one.
A verified W1 set, one `standard` context, changes only the window vendor's row;
co-seat, president and unobserved rows remain `candidate`. W1 has not run. Owner host preparation, logins
and reviewed evidence remain required. `bounded` president attempts have durable
start/terminal records and a finite no-output bound; `heartbeat_only` keeps its
no-silence-kill policy.
