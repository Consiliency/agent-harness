# Decision note — subscription-proven `claude -p` route for Claude panel seats

**Date:** 2026-10-08
**Tracking:** Consiliency/agent-harness#1391
**Decided by:** the maintainer (graduated route: TUI → `claude -p` → transport seam → Agent SDK;
this note is Stage 1)
**Decision:** **A non-native Claude panel seat, and the president's Fable rung off Claude Code,
may run as headless `claude -p` — but only on in-band-proven subscription OAuth.** The PTY TUI
adapter stays as an opt-in fallback. API keys, the Agent SDK, direct HTTP and gateways stay
excluded.
**Status:** OPEN — in force once this record is merged to `main`.

## 1. Premise correction

The "never `claude -p`" statements rest on the premise that Anthropic was deprecating
subscription use of `claude -p` (`docs/research/model-routing-v2-integration.md`). That premise
no longer holds:

- Anthropic paused the deprecation on 2026-06-15.
- On 2026-10-07 its help-center article 15036540 ("Use the Claude Agent SDK with your Claude
  plan") reaffirmed that the Agent SDK and `claude -p` still draw on subscription limits.
- Local probe, Claude Code 2.1.293: `claude -p --output-format stream-json` emitted `system/init`
  with `apiKeySource: "none"` (subscription OAuth).
- Live smoke through the runtime on dev0: seat `OK`, `claude_route=print`,
  `claude_api_key_source=none`.

## 2. The ruling

For non-native Claude seats and the president Fable rung, the sentence "No direct `claude -p`" in
EC-REVIEWTRUTH-16 (V10 @ `9eb77a3d`) is superseded by:

- The seat may run as `claude -p --output-format stream-json` **only on proven subscription
  OAuth**: a `claude auth status` preflight, `system/init.apiKeySource == "none"` asserted
  in-band, never `--bare`, an env-scrubbed launch, and `--no-session-persistence`.
- The TUI stays as the opt-in fallback. `PHASE_LOOP_PANEL_CLAUDE_ROUTE` selects the route:
  `print` (default) or `tui`. Any other value fails as `panel_claude_route_invalid`; there is no
  silent fallback.
- Print-route failures are typed: `claude_print_subscription_unproven`,
  `claude_print_auth_drift`, `claude_print_stalled`.

## 3. What this amends, by ID

The goals are not restated here; their text stays where it is.

| ID | Effect of this ruling |
|---|---|
| EC-REVIEWTRUTH-16 | The `claude -p` sentence only. Everything else in the goal is unchanged. |
| EC-REVIEWTRUTH-18 | "TUI adapter" is read as "the subscription-proven Claude CLI adapter" (print by default, TUI fallback). Its no-API-key / SDK / direct-HTTP / gateway / alternate-endpoint clause **stays in force**. The Agent SDK is **not** admitted. |
| EC-PRESROUTE-2 | The Fable rung's default route off Claude Code is the brokered print session; `tui` selects the self-PTY session. |
| EC-PANEL-6 | Its route list includes the print route. |
| IF-0-PNLCLAUDE-1 | "Never API-key auth" stays. "Never `claude -p`" becomes the rule in section 2. `panel-claude.txt` is the TUI route's output channel; the print route returns the review in the stream-json `result` event. |
| EC-REVIEWTRUTH-14 | Unchanged. Native fill under Claude Code is not affected. |

## 4. EC-REVIEWTRUTH-15 ratification statement

No seat's tool posture widens, and no execution capability is added:

- Brokered seats: zero tools, as before.
- Direct seats: `Read,Write` narrows to `Read` only.
- Jailed, capture and research seats: unchanged, on the TUI.

The ratification is the maintainer merging this record to `main`. It must be an ancestor of the
first parent of the Stage 1b landing merge.

## 4a. Amendment to §4, proposed 2026-10-20: the jailed Claude seat

**Status:** CANDIDATE — effective only upon maintainer-authorized merge of this section to
`main` after review. Section 4 above is the Stage 1b record and stays as written. This section
amends only its jailed-seat bullet, prospectively. Implementation candidate:
Consiliency/agent-harness#1740.

1. **Scope.** Only the existing tooled/pointer Claude seat inside its per-seat jail
   (agent-harness#1132). Capture and research seats stay on the TUI as §4 says: a selected
   `print` still resolves to the TUI for them. Brokered and direct seats and the president's
   Fable rung keep §2 unchanged.
2. **Default.** An unset or blank `PHASE_LOOP_PANEL_CLAUDE_ROUTE` keeps the jailed seat on the
   TUI. The §2 `print` default does not extend to it.
3. **Explicit selection.** `print` selects the print transport for the jailed seat; `tui`
   selects the TUI. The jailed seat now reads the selector, which it previously ignored: `sdk`
   fails as `panel_claude_transport_not_admitted` (§6) and any other value as
   `panel_claude_route_invalid` (§2). A refused value launches nothing and never falls back.
4. **Posture and credential delivery.** This amendment adds selectable print transport
   availability for the jailed seat; it does not authorize additional seat privileges or a
   wider tool surface. Jailed print must reuse the jailed TUI command's tools, settings,
   jail, staged clone and teardown, with headless `-p`, stream-json output, the prompt on
   stdin and `--no-session-persistence`. This proposal explicitly retains the existing
   seat-token pipe for the bounded experimental route. It does not adopt the pipe replacement
   proposed under the Stage 1b plan's out-of-scope Follow-ons (:170–172). Ratifying this
   section would approve that retained mechanism for this scope; no maintainer approval is
   claimed here. The historical terms citation is not a determination of current external
   terms or legal compliance.
5. **Admission and refusal remain required.** In a normal explicitly selected experimental
   print review, only one successful `result` event with a conforming verdict may supply the
   review, and only when all existing session, subscription, result, exit and verdict
   predicates hold. Jailed print launches only after the login-store subscription check and
   the separate single-use auth jail on the exact selected credential. It asserts
   `system/init.apiKeySource == "none"` in-band and never uses `--bare`. No transcript,
   output file or assistant turn is salvaged. Failures stay typed. EC-HARDEN-6 applies
   unchanged; this record does not establish implementation compliance on either jailed route.
6. **Experimental and unqualified.** The reviewed evidence contains no admitted live result
   on the jailed print route. The bounded live diagnostics recorded so far ended fail-closed (`DEGRADED`,
   `claude_print_result_unproven`); their cause is not established. Documentation and release
   notes call the selection experimental and unqualified, never a supported or qualified review
   route. Diagnostic observations alone never admit a result, and diagnostic-only runs do
   not supply an admitted review. The explicitly selected normal experimental review route
   is distinct from diagnostic-only operation and remains subject to item 5. Opt-in neither
   establishes qualification nor waives the live evidence required by item 7.
7. **A later qualified claim** needs, under separate authorization, an admitted result on the
   exact head being qualified that meets the qualification checks in
   `docs/advisor-board-capabilities-card.md` (valid untruncated diagnostics, exact model match,
   the expected staged-path digest with a completed Read, and the session, subscription,
   result, exit and verdict requirements). Making print the jailed default needs a further
   ratified amendment.
8. **Ownership.** PANELSPLIT/PANEL keep the jailed-seat move
   ([Stage 3 record](decision-claude-sdk-subscription-route-20261015.md) §4): its
   qualification, default promotion and the transport module extraction. This section admits
   only the explicit experimental selection, as a bounded interim exception that PANEL may
   absorb, supersede or withdraw. It sets no landing order relative to PANELSPLIT.
9. **Ratification order.** Per EC-REVIEWTRUTH-15, this section must be an ancestor of the
   first parent of the two-parent non-fast-forward landing merge that activates jailed
   print, and that landing commit's message cites the record commit by full SHA. Carrying this section only on the implementation branch does
   not satisfy that.

## 5. Relation to v10 and v11

v10 is not edited by this ruling. v11 (Consiliency/agent-harness#1394) is asked to cite this
record on the carried IDs: "as defined in V10 as amended by the 2026-10-08 `claude -p` ruling".

## 6. Note, 2026-10-13: Stage 2 names `sdk`

Consiliency/agent-harness#1575 adds the transport seam (`tui | print | sdk`). `sdk` is now a named
transport that is not admitted, so selecting it fails as `panel_claude_transport_not_admitted`
instead of the `panel_claude_route_invalid` that §2 names for "any other value". The rule §2 sets
is unchanged: a refused value fails closed and never falls back. The Agent SDK stays out until
EC-REVIEWTRUTH-18 is amended to admit it (Stage 3).

## 7. Open questions

Tracked on Consiliency/agent-harness#1391.

## 8. Stage 3 companion ruling, 2026-10-16

[The Stage 3 record](decision-claude-sdk-subscription-route-20261015.md) becomes
effective upon its maintainer-authorized merge after review. It adds only the
bounded official-SDK exception and explicit solo-runner rollout defined there.
Its conditions supersede this record's SDK exclusion for that scope only;
the panel `sdk` selector remains refused. Until that ratification, section 6
continues to apply without an SDK exception.
## 4c. OD-3b, 2027-01-01: `print` is the jailed Claude default (interim)

**Status:** CANDIDATE — effective only upon maintainer-authorized merge of this section to
`main` after review.

**Jailed Claude default:** `print`
**W0 sessions:** 1
**W0 evidence digest:** `587ff353ad7f3b2a814a036c39056bb5687c18e62392c93d502ad102870b6516`

1. **The owner's decision.** On 2027-01-01 the owner was asked whether the jailed Claude seat
   should use `print` by default, and answered: "Print mode if it's allowed with regular
   subscription use". The question said that the choice is provisional, that four diagnostic
   values had failed in every `print` record, and that the open-egress exception ends on
   2027-02-02. After the check in item 2, the owner was told of its one doubtful sentence, was
   asked whether `print` may become the default before OD-3a is ratified, and said yes.
2. **The condition.** The coordinating agent checked it the same day on Anthropic's public
   pages, and three independent reviewers read them too.
   - Help-center article 15036540 ("Use the Claude Agent SDK with your Claude plan", dated
     2026-10-30): "when you're signed in with your Claude plan, the Claude Agent SDK and
     `claude -p` still draw from your subscription limits." Its update of 2026-06-15 says "For
     now", because an earlier announced change is paused, not withdrawn.
   - Claude Code, "Authentication": a token made with `claude setup-token` is meant "For CI
     pipelines, scripts, or other environments where interactive browser login isn't
     available", and it "authenticates with your Claude subscription".
   - Claude Code, "Legal and compliance": the plan login is for ordinary use by those who
     bought the plan, and developers who build products "should use API key authentication". The
     page also says that "developers may not collect, store, or intermediate Claude.ai
     credentials or session tokens — sign-in to a Claude account must complete through
     Anthropic's own flow". The seat takes the operator's own login, made through that flow,
     and hands its token through a pipe to the unmodified `claude` program in the operator's own
     jail. `tui` does the same (§4a item 4), so `print` adds no new handling. We read the
     sentence as being about other people's logins. The page does not say so in those words. It
     does say that its rules do not "prevent an end user from signing in to the unmodified
     Claude Code binary with their own Claude subscription".
   - In this reading the condition holds for an operator who reviews their own work with their
     own login. Running a seat on another person's login is outside this decision. This is a
     reading of public pages on one day, not a legal opinion.
   - Nothing in the runtime notices if Anthropic changes how `claude -p` is charged:
     `apiKeySource` may still be `"none"`. The maintainers read these pages again before W0
     session 2 and at each renewal of the open-egress exception. If the rule has ended, the
     default goes back to the owner.
3. **The evidence.** In W0 session 1 three jailed `print` reviews ran on real boards at W0 head
   `3816873f6`. All three were admitted, each with `apiKeySource: "none"`. A separate capture
   run outside the jail was complete. §4a item 6 says that the evidence contains no admitted
   live result; that is now history.
4. **What the evidence does not show.**
   - `print` is not qualified (§4a item 7). In all three records `seat_diagnostics`,
     `exact_model_match`, `read_completed` and `staged_path_digest` say `fail`. The likely cause
     is the diagnostic reader, which refuses a field that Claude Code 2.1.358 adds. The raw
     streams are deleted by design, so this is not proven for these runs.
   - `billing` is `unknown`: no values were available for extra usage and API spend.
   - `tui` was not measured, and `sdk` is not admitted.
5. **What this changes in §4a.** This is the further amendment that §4a item 7 asks for before
   `print` may be the jailed default. It is not the qualified claim of that item.
   - It replaces §4a item 2: an unset or blank `PHASE_LOOP_PANEL_CLAUDE_ROUTE` selects `print`
     for the jailed seat once a separate switch PR ships it. Until then the default is `tui`.
   - §4a items 3 to 6 apply to `print` also when it is the default and nobody selected it.
   - For this interim default only, it stands in place of §4a item 8's limit to the explicit
     selection and of its rule that PANELSPLIT/PANEL own the default promotion.
6. **Order.** By the owner's decision in item 1, the switch does not wait for OD-3a. OD-3a is
   still required before any `sdk` run or activation. The switch ships before the row window,
   and the capabilities card says so. The roadmap's sentences that ask for OD-3a before a change
   of the default name this exception as of the PR that lands this section.
7. **Interim.** This section rests on session 1 alone. Session 2, or another finding after a
   repair of the diagnostic reader, may replace it with a later section. It closes neither
   EC-CLAUDE-5 nor EC-CLAUDE-6.
8. **Scope.** Only the jailed review seat. `tui` stays selectable. Capture and research seats
   stay on the TUI. Tools, settings, jail and credential delivery do not change. Open egress
   stays a named exception that ends on 2027-02-02 or when CLAUDENET exits, whichever is first;
   this section does not extend it. Documentation keeps calling the route experimental and
   unqualified.
