# Seat isolation first use

Lane 2 jail work for Consiliency/agent-harness#2622.

| Entry point | Disposition |
| --- | --- |
| Local route resolution (`seat_route.resolve`) | Runs preflight after policy, host, credential, egress and executable admission. The admitted projection remains open through first use. The existing route ladder controls degradation and capacity offload. |
| Board and panel dispatch (`panel_invoker._seat_route_for_spawn`) | Uses the local resolver for local route selection. Before the common jailed spawn, the concrete jail re-derives the boundary using its held admission and verifies both boundary and exact projection. |
| Direct and non-board local jail dispatch | The common jailed spawn checks the concrete jail and uses the same preflight. Provider-executor routes outside the seat jail keep their separate admission. |
| Seat-window controls and board measurements | Window qualification runs first use before leasing a seat ID. Controls also reach the common jailed spawn. Board measurements attest the boundary from their jail. R8 checks the boundary on the designated host and keeps the exact projection and runtime digests as provenance. |
| Resumed or refreshed jailed seats, including Claude login proof | The common spawn checks each concrete jail. A refreshed subject is admitted and can reuse an equivalent isolation boundary. |
| `panel_invoker._legacy_seat_route_for_spawn` | Default dispatch uses the production route. The legacy pass seam remains available to explicit injected callers. |
| Codex and Grok key builders in `seat_jail_qualification.qualify` | Explicit historical receipt paths still construct their legacy keys. The boundary driver in `seat_isolation_probe` supplies the held projection to the D8 launcher and records boundary evidence. |
| `seat_admission` doctor and seat-window status | Re-derive the boundary to read the corresponding pass. Inventory does not start first use. Offline doctor reports measurements it cannot establish. |
| `phase-loop seat-sandbox qualify` | Optional warmer for registered jails. Uses the same boundary driver and prints the boundary, projection and evidence digests. |
| Grok tool-surface measurement | Qualifies before leasing a seat ID, then checks the pass for the prepared jail at L8. The final spawn checks the held boundary again. |
| Qualification probe child | Uses the canonical-jail and projection checks directly inside the reducer. It does not call the production pass gate. |
| `agy_integrity.trusted_command` | Executor image verification outside the seat jail. It can qualify the selected agy image on first use. For owned Gemini reviews, see [Owned Gemini images](#owned-gemini-images). |

The store is `$XDG_STATE_HOME/phase-loop/seat-isolation-passes` with the usual
fallback under the user's home directory. Each boundary has its own lock, pass
and failure record. The pass references the complete evidence by its digest.
Lock contention returns a timeout without changing the cached failure.
A transient probe failure or a missing host prerequisite suppresses another attempt for up
to five minutes. From the third consecutive transient failure of the same boundary, the wait
is up to 30 minutes.
A deterministic refusal remains cached for the same boundary.
After fixing the cause, use `phase-loop seat-sandbox qualify --leg LEG --force`
to retry under the boundary lock. Legacy v2 receipts remain available to
historical readers. Without retained proof of the full exercised boundary and
probe contract, first use measures the boundary. That measurement needs 600 seconds: a
caller with less time left is refused with
`seat_jail_qualification_deadline_insufficient`. Use a longer deadline or run
`phase-loop seat-sandbox qualify --leg LEG` first.

## Owned launch profiles

Owned review profiles, including heartbeat, Claude PTY, launcher and local
convergence reviews, verify identity for each launch against the held profile.
Provider administration uses its existing admin profile and identity check.
These routes share typed preflight outcomes. A caller-supplied launch deadline
can shorten the identity probe's 30-second ceiling. Provider admin commands
keep that ceiling independently of their command timeout and use cancellation
only when the caller explicitly supplies it. A reusable boundary pass applies
to a canonical registered jail. The optional warmer is for those jails.

Skill-eval sandbox probes and the owned Grok tool-surface measurement and its
isolation canary use the measurement role and keep their launch identity check.
The Claude bake-off board driver and agy canary capability spawns produce
evidence through their existing measurement drivers.

## Owned Gemini images

An owned Gemini review can automatically qualify its selected agy image on
first use. This includes board and standalone heartbeat reviews, heartbeat
presidents, review profiles and concrete jails used for review and window
controls. The runtime checks release membership and existing local evidence
before starting qualification. Concurrent callers share the qualification
store lock, and a transient qualification outcome suppresses a new owned-seat
attempt for 30 seconds. A locally qualified replacement reuses an equivalent
seat isolation boundary.

The credential refresh uses the admitted image. A later stage with a recorded
image binding verifies that binding through lookup. The executing doctor uses
lookup for its verdict, while inventory, offline doctor and watch remain
observational. Qualification measurements use their candidate image directly.

## Provider compatibility

For EC-JAILCORE-4, owned Claude, Codex and Gemini review seats discover the command
surface of the selected executable before starting the review. Grok seats have no such check. Claude CLI help covers the
TUI, print and SDK CLI transports. The SDK worker readiness handshake runs
independently. Codex exec uses its help, the top-level Codex help and the feature
listing. A jailed Codex seat does not read the top-level help. A Gemini review
with stream input checks its options and stream framing from agy help. A Gemini
review without stream input is not checked.

The Claude and Codex checks cover the options the runtime itself writes. Codex
must also list every feature the command turns on or off. Any other option, and
any Codex command other than `codex exec`, goes to the CLI unchecked. The checks
read what the help states and do not cover every value a CLI may reject.

The probes use local commands without inference.
Qualification windows keep their existing launch limits. Claude, Codex and
Gemini seats add no discovery commands to their approved launches. Separately
budgeted Codex admission and agy first-use checks still run.
Version strings are diagnostic. Existing login and image admission checks
still apply.

A CLI update during startup cannot change what a checked seat runs. When a
Claude or Codex seat uses the CLI from its installed path, the runtime first
makes a private copy, and the check and the review both use it. A jailed Gemini
seat is checked with the admitted image, and its private copy must match that
image. A seat that already runs a verified projection of its CLI needs no copy.
Making a copy counts against the seat's deadline, not the check's own time
limit. The copy is removed when the seat ends.

A check that runs out of time is reported as `provider_compatibility_timed_out`,
even when the seat's own deadline ended it. The seat's deadline message means
that the review itself ran out of time.

Allow disk space for one copy of the CLI, up to about 380 MB for current builds,
for each such seat, a jailed Gemini seat included. It goes in the sandbox staging
folder, or, if programs may not run there, in the system temp folder or
`/dev/shm`. If you set `PHASE_LOOP_SANDBOX_STAGING_DIR`, only that folder is
used, and programs must be allowed to run there.

A compatibility failure affects that seat. Check the selected transport when
the CLI does not declare its framing or returns malformed help. Report missing
capabilities for the current channel build. Retry a timed-out check or retry
with the current executable when its identity changes during startup.
Operator details use fixed reasons and actions. The reusable isolation pass
continues to apply to its verified boundary.
