# Frozen design for authoritative LANEEXEC admission and worker-result handoff

## 1. Decision and frozen inputs

**Recommendation.** Add a v13 follow-up phase, proposed alias **LANEHANDOFF**.
**Proposed accountable owner.** Jenner Torrence (ViperJuice), for the
phase-loop-runtime implementation and the handover to the ACTIVATE operator.
Consiliency/agent-harness#2148 has no assignee. Record owner acceptance and the
decision on that issue and in the v13 roadmap amendment before dispatch.

CLOSEOUT owns the launch binding and worker-result producer surfaces. This work
also owns both sides of the SL-8 admission boundary and the SL-9 result consumer,
and must deliver a new integrated receipt to ACTIVATE. A phase gives that
cross-plan work one owner and one acceptance gate. A CLOSEOUT erratum would
expand v12 into the v13 supervisor, OpenShell and shim boundaries and leave
ownership of the integrated proof ambiguous. Use the existing CLOSEOUT and
LANEEXEC contracts, add one new receipt, and preserve historical evidence.
LANEEXEC offline implementation and ACTIVATE SL-0 through SL-3 offline checks
remain valid inputs. Schedule LANEHANDOFF after offline LANEEXEC and before
ACTIVATE's live lanes. This document is the validator anchor for a
proposed phase. Canonical roadmap registration follows owner acceptance.

Research baseline was origin/main at
`c7a776c5a2ecf0fc242776e5039b7392af28f4d7`, which includes
Consiliency/agent-harness#2553. The following digests identify inputs.

| Input | SHA-256 |
| --- | --- |
| [v13 roadmap](../../../specs/phase-plans-v13.md) | `9f96343942313a1aa38c561d82755fc97cf112697bf85a25d07211f3dde0bc00` |
| [CLOSEOUT binding](../../../plans/artifacts/v12-CLOSEOUT-landed-binding.md) §§3–4 | `a1512267d669241054c4080aef896046f1c4225848582242301d95b5aab6a2b8` |
| [LANEEXEC binding](../../../plans/artifacts/v13-LANEEXEC-landed-binding.md) L-S4/L-S5, §§6, 9, 13 | `fb45057b6122d596b389fb3bd34a61a82a80965219ff8a80e34c18e5e14e1318` |
| [LANEEXEC errata-5 resolutions](../../../plans/artifacts/v13-LANEEXEC-errata-5-resolutions.md) | `e62870d8c1683773b501bf62f9e91ea6c934b9ec825a8d356636b471c8021778` |
| [PLACECLI process-v1](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/process-v1.schema.json) | `130a894df327ddca2eebf83c8b52e068b25176320af3e0a4e15319a315ba83ea` |
| [LANEEXEC launch-v1](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json) | `57bc376cc629e762130a3f43aa5bef8cfaeebb1042a3963fc54a5708d5adba7d` |
| [Admitted launch envelope v2](../../../phase-loop-runtime/src/phase_loop_runtime/schemas/supervised-worker-v2/admitted-launch-envelope.v2.schema.json) | `6d6b2f89c55d160c2c132c29b3aa330a0a91c40ab017707040478a60b469194f` |
| [LANEEXEC receipt](../../../plans/evidence/placement/LANEEXEC.md) | `c754711c30ffdbf58d3e03d2565abd2a6738908f83e5ce871e75ff9851d23f55` |

The LANEEXEC contract pins toolkit source commit
`1e721c011a65d0b002eeb3479e4a834892bbeff7`, embedded in
`harnesses/pi/contracts/pins.json` (SHA-256
`0642c0847701b384a5c9768f9db580e0057588b63638b6ecce2c28632ff89bec`,
delivered at `0540e09dbc3ad1d4d40e0be6ed9bf3d2ec20d1a9`; binding §10).
Its [shim lifecycle](https://github.com/Consiliency/agent-toolkit/blob/1e721c011a65d0b002eeb3479e4a834892bbeff7/docs/remote-placement.md#the-placement-cli-shim)
and [remote-inner link](https://github.com/Consiliency/agent-toolkit/blob/1e721c011a65d0b002eeb3479e4a834892bbeff7/harnesses/pi/sandbox/link.mjs)
are compatibility inputs. Owner decisions and activation evidence requirements
come from [Consiliency/agent-harness#2148](https://github.com/Consiliency/agent-harness/issues/2148)
and [Consiliency/agent-harness#2104](https://github.com/Consiliency/agent-harness/issues/2104).

### Phase 4 — Authoritative placement handoff (LANEHANDOFF)

**Exit criteria**

- [ ] EC-LANEHANDOFF-1 — The normal placement launch chain carries independently verified placement configuration, registered template, worker policy and executable commitments through both admissions and consumption.
- [ ] EC-LANEHANDOFF-2 — The normal return chain carries a bounded, authenticated worker result tied to the acknowledged JOURNAL terminal. The implementation produces hermetic evidence for both writer routes and supplies the contract ACTIVATE needs to collect live evidence.

## 2. Existing entry points and owed evidence

| Entry point | Contract to reuse |
| --- | --- |
| [`lane_launch.place_lane`](../../../phase-loop-runtime/src/phase_loop_runtime/lane_launch.py) | A writable `lane_execute` uses the scheduler's bound executor. Pi enters the toolkit shim under the agent-toolkit identity. Claude, Codex and OpenCode use the agent-harness implementation client, post-reserve config/executor/provider checks and the executor-specific template. [`lane_wave_executor.py`](../../../phase-loop-runtime/src/phase_loop_runtime/lane_wave_executor.py) is the concurrent route. |
| [`placement_cli.py`](../../../phase-loop-runtime/src/phase_loop_runtime/placement_cli.py), [`launch_cli.py`](../../../phase-loop-runtime/src/phase_loop_runtime/launch_cli.py), [`sandbox_placement.PlacementLifecycle`](../../../phase-loop-runtime/src/phase_loop_runtime/sandbox_placement.py) | The process client reserves/releases/reaps via PLACECLI and prepares/launches/reads status/cancels via LANEEXEC. Reuse per-client inventories, lifecycle, immutable reserve echo, durable claim, replay, fencing and release/reap. |
| [`launch_exec.py`](../../../phase-loop-runtime/src/phase_loop_runtime/launch_exec.py), [`launch_admission.evaluate`](../../../phase-loop-runtime/src/phase_loop_runtime/launch_admission.py), [`launch_supervisor.py`](../../../phase-loop-runtime/src/phase_loop_runtime/launch_supervisor.py) | Build the staged v2 material, enter isolated read-only admission, then let the supervisor claim and start the bound recipe. Reuse registered templates, stage snapshots, captured slots and supervisor ownership. |
| [`supervised_worker_cli._launch_v2`](../../../phase-loop-runtime/src/phase_loop_runtime/supervised_worker_cli.py), [`supervised_launch_binding.py`](../../../phase-loop-runtime/src/phase_loop_runtime/supervised_launch_binding.py), [`supervised_capture_v2.py`](../../../phase-loop-runtime/src/phase_loop_runtime/supervised_capture_v2.py), [`supervised_launch.py`](../../../phase-loop-runtime/src/phase_loop_runtime/supervised_launch.py) | Repeat admission after trusted controller publication. Spend the admission once through `consume_admission` and recheck held executable/launch material at the spawn boundary. Keep the v2 evaluation order, first diagnostic and no-fallback rule. |
| [`convergence/adapters/patch_return.py`](../../../phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/patch_return.py), [`run_status.py`](../../../phase-loop-runtime/src/phase_loop_runtime/run_status.py), [`run_status_projection.py`](../../../phase-loop-runtime/src/phase_loop_runtime/run_status_projection.py) | Reuse `WorkerResult`, `ProposalReturn`, the sealed evidence ledger, `ResultBinding` and `JournalAnchor`. The terminal append returns `ChainHead` only after fsync. `read_attempt` checks content, and the writer's acknowledgement establishes publication authority. Preserve the v2 reader/status surface. |
| [`launch_openshell.run_staged`](../../../phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py), [`openshell_backend.require_laneexec_protocol`](../../../phase-loop-runtime/src/phase_loop_runtime/openshell_backend.py), [`launch_return.py`](../../../phase-loop-runtime/src/phase_loop_runtime/launch_return.py) | SL-9 owns the OpenShell generation, upload, one restricted exec, bridge, heartbeat, positive teardown barrier and guarded publication. Consume the verified worker result before terminal reduction and return publication. Reuse the existing return policy and status table. |

The [historical seal](../../../phase-loop-runtime/tests/historical_receipts.py)
and [receipt regression](../../../phase-loop-runtime/tests/test_laneexec_receipt.py)
preserve both `local_fixture_pass_pending_authoritative_producers_and_activation`
rows. For `EC-LANEEXEC-1`, target the v2 authority positive from the normal
client entry through one bound claim and restricted chain, with the selected
executor and reservation unchanged. For `EC-LANEEXEC-2`, target the real
supervised execution and verified patch/audit return positive, with the
reservation's transport and egress digest bound. Record new evidence against
those rows in a separate receipt. Full roadmap credit still depends on the
applicable live ACTIVATE evidence. Local Pi's admitted-child duplex work and
the SEATS descendant-death/parent-collection evidence retain their own gates.

## 3. Admission contract

1. At `launch_exec`, retain the exact captured effective configuration and
   RFC 8785 registered-template bytes. Compare their SHA-256 values with
   `placement_process_contract.Reservation.config_sha256`,
   `launch_process_contract.Command.template_sha256` and the two v2
   `launch.trusted_policy` commitments. Derive launch material using
   `launch_settings`, `launch_routes.recheck_template` and `expand_argv`,
   matching resolved image, policy vector, workload, declared providers,
   selected executor, action, route, prepared paths and caps.
2. The reviewed adapter derives an independently qualified worker projection
   from those held bytes and operator-owned declarations. Keep the placement
   digest and template digest over their original bytes. If WORKER needs a
   different representation, record its deterministic derivation and digest
   in the private capture, pair it with the source digests and use that exact
   projection for audit, reference roots, environment, deadlines and limits.
   Project the qualified wrapper and executable chain in execution order.
   Verify local paths/held descriptors and remote image/helper/runtime
   identities against the approved route. Bind the expanded argv, including
   stable slot mappings into the guest stage, and a declared qualification
   for the projected chain. Reuse the scheduler's assignment and owned paths,
   template references, baseline and optional seed-manifest capture. Resolve
   caller-context suitability through the existing independent binding
   when the caller context is nonempty.
3. Bind the captured pair and projection to the private stage and controller
   for this client, reservation, request, run/attempt and generation. Run the
   same authoritative comparisons in the isolated helper and in
   `supervised_worker_cli`, through the approved managed binding and the
   existing precheck/capture/prepare paths. Recompute from the exact held bytes
   at consumption and recheck the effective material just before start.
   Request data supplies the expected echoes, while the private reviewed
   registry supplies the authority. A projected guest view uses the same
   commitments with approved host/guest slot mappings. Preserve the v2
   RFC 8785 egress grant equal to the reservation digest.
4. Keep the admission/claim boundary and no-fallback-after-admission rule.
   A pre-claim refusal has no claim, upload or worker start. A chain-side
   commitment refusal has zero worker invocations and follows the existing
   failed-to-start/claim mapping when the chain has started. Any change to
   route, executable, environment, policy, transport or deadline requires a
   new envelope and new admission under ordinary lifecycle rules. The same
   attempt never silently selects another executor or route. Keep rollback
   limited to the landed positively observed zero-start causes.
5. Preserve Consiliency/agent-harness#2553 at the scheduler and launch
   boundaries ([`governed_review.py`](../../../phase-loop-runtime/src/phase_loop_runtime/governed_review.py),
   [`launcher.py`](../../../phase-loop-runtime/src/phase_loop_runtime/launcher.py)
   and `place_lane`). Governed Pi refuses before a reservation; an allowed
   governed launch retains the selected executor through template, executable
   and handoff identity. A receipt cannot stand in for provider attribution.
   Host adapters remain trusted harness code pending Consiliency/agent-harness#2577.
   The executable binding here is the LaneExec envelope's own template and
   executable commitment. Host-adapter attestation, launcher-issued tokens
   and adapter-callback rechecks belong to that follow-up. The commitment-drift
   tests exercise placement inputs.

## 4. Result contract

Publish through a private versioned producer/consumer seam. Keep
`supervised_worker_cli launch --envelope --result` and the public wire/status
schemas. The managed attempt selects the handoff sink. Its metadata is at
most 1 MiB, strictly decoded with closed fields and explicit lengths. On each
writer path, bound the proposal by the remaining return deadline and the
minimum of the admitted worker limit, placement return limit and
`launch_return.PATCH_CAP_MAX`. Stream proposal bytes separately for
`implementation/patch`. The Pi control-plane handoff carries metadata
and acknowledgement. Enforce the existing audit, path and binary limits
and support a placement cap of zero. Use trusted descriptor-relative
opens and private owned regular single-link files outside the writable tree,
with fsync and exclusive publication. Bind reads to the held inode and length.

Before the JOURNAL terminal, seal the logical result payload using the
existing evidence envelope and ledger. The payload commits to the admitted
worker identity (including public/raw envelope and local launch digests),
reservation/request/generation, executor and route, state/refusal, original
termination (reason, signal and origin), exact invocation count and proposal
status, locator, length, digest and baseline identities. The terminal's
`ResultBinding.evidence_envelope_digest` commits to that payload and its
`proposal_bytes_digest` binds returned bytes. The payload hash excludes the
later terminal anchor, so the commitment is acyclic.

After a positive terminal append acknowledgement, the trusted worker-side
publisher attaches the terminal sequence and chain-head digest. Its publication
must come from the private worker/launcher boundary. Keep the handoff sink
and JOURNAL in the publisher's private state root and outside the writer's
mount and access policy. On OpenShell use the existing namespace boundary
and registered `landlock-exec` policy for the workload, with the service
publisher outside the writer's access domain. On local use the existing
isolated launcher with a service-owned state root outside the child's mount
view and a verified service/worker UID boundary for private files. Only the
publisher holds the state descriptors. Require positive evidence of the
applicable isolation before authoritative admission. Test the boundary
through the refusal cases in §5.
For the remote leg use the existing authenticated coordinator transport with
the peer bound to the matched client/lease/generation and the one exec
request. Reuse the explicit [mTLS identity configuration](../../../phase-loop-runtime/src/phase_loop_runtime/openshell_channel.py)
and [coordinator client](../../../phase-loop-runtime/src/phase_loop_runtime/openshell_transport.py).
The qualified coordinator is trusted for result authenticity. It attests
only the handoff from the private producer for that exec. Bind the
control-plane reply to the same authenticated peer and coordinator exec
identifier before interpreting its contents. Stage the worker's
acknowledgement and payload for the SL-9 consumer as a bounded control-plane
result, separate from workload stdout and the Pi credential link. The
service-side consumer runs the existing bounded JOURNAL reader against the
retained copy. It checks peer and attempt identity, matches the JOURNAL
terminal and head to the writer's acknowledgement, and checks the evidence
digest and status fields. On `implementation/patch` it also checks the
proposal bytes before returning them. A post-crash
readable row alone provides no acknowledgement. The coordinator's positive
descendant and namespace-init exit barrier remains an independent requirement
for publication.

Use L-S4 and L-S5 to reduce results. Missing or unverifiable authority yields
uncertain with the claim retained. An authenticated completed terminal with
missing, retired/pruned, unavailable or corrupt proposal/evidence yields
`sandbox_launch_audit_failed` and no patch. A verified absent proposal or
`withheld_incomplete` stays empty; oversized or malformed proposals follow
the existing invalid-result mapping. Acknowledged refusal and non-completed
terminations preserve the JOURNAL facts and publish no patch. Cancellation,
fencing, unconfirmed cleanup and deadline expiry use existing precedence and
withholding. Preserve exact terminal termination even when the outer
lifecycle separately records a fence or bridge loss. Respect masked baseline
paths and caller withholding before publishing. The controller owns apply.

Make verification and publication generation-scoped. Duplicates attach to
the same request or replay its durable terminal without re-executing. Keep a
retention hold or make a verified retained copy before normal cleanup can
retire source evidence. If producer publication is interrupted, verify the
recorded acknowledgement and retained evidence, or settle through the
existing uncertain/debt path. Never regenerate missing source evidence from
a status projection. A published descriptor stays subject to its existing
tombstone/retention lifecycle.

**Pi compatibility.** The Pi route retains `result_kind=none` and a null
LANEEXEC ReturnDescriptor. The bounded proposal reaches the requesting
controller via the pinned toolkit remote-inner link and its writer return
path. After the Pi child exits and before the terminal append, the trusted
worker-side publisher computes the proposal digest, length and baseline
identities from bytes it reads through held descriptors inside the admitted
exec. It takes no digest, length or locator from the requester, toolkit
launcher or in-sandbox workload. The toolkit launcher retains the exact bytes
it received for comparison with the publisher's commitment on the requester
side. If the pinned toolkit cannot make the same bytes available to both
sides, §7 owns the toolkit change. Keep the return within its existing
deadline and cover the actual admitted Pi invocation in one outer restricted
exec.

**Pi verification channel.** After the run, the authorized ACTIVATE verifier
reads the service-side bounded JOURNAL reader's verified commitment for the
same client, reservation, generation and attempt. It carries the writer's
authenticated acknowledgement, terminal sequence, chain head,
`ResultBinding.proposal_bytes_digest` and length from the digest-bound
evidence envelope. ACTIVATE compares the digest and length with the exact
proposal bytes retained by the toolkit launcher. The writer link and workload
output carry no acknowledgement authority. This post-run evidence gate
satisfies the canary proof and preserves the toolkit's controller acceptance
rules, the closed launch-v1 `LaunchResponse` and `LaunchEvidence`, and the Pi
route's null return. Prove byte equivalence and the post-run comparison
hermetically before the live canary.

## 5. Hermetic proof and refusal matrix

Use temporary inventories, disposable git worktrees, pinned fake worker
executables, finite fake clocks and local OpenShell coordinator, credential
proxy and cgroup effects. Exercise the actual CLI readers, service
construction, launch admission, supervisor, worker subprocess, JOURNAL append
and terminal/return validators. The effect doubles model transport, limits
and process observation. Generate success evidence with the real producer.
Use the same constructor and private handoff consumer intended for the
qualified route. Check the same path fails with shipped defaults and no
workers start. For every rejection below, run a nearby positive through the
same entry and assert the boundary was reached.

| Proof | Required observations |
| --- | --- |
| Writer positives | Enter the Pi path through `place_lane` and the pinned shim through reserve, prepare, launch, status and release. Observe one upload and one restricted invocation, a null CLI return, positive teardown and confirmed release. Through the ACTIVATE-side reader, compare the acknowledged proposal digest and length with the exact bytes received by the shim. Exercise the distinct implementation/patch path through `place_lane`/LANEEXEC with one admitted worker subprocess, JOURNAL acknowledgement, byte-identical descriptor return, status and release. Also test finished/absent and cancellation with no proposal. |
| Commitment drift | Change the config or template independently before each admission and immediately before consume/spawn. Vary projection, expanded argv, executable/wrapper, route/provider/egress digest, attempt context and qualification. Prove zero worker invocations, typed diagnostics and the expected pre-/post-claim state and cleanup. Assert governed Pi refuses before reserve and a changed executor cannot substitute for the pinned one. |
| Evidence refusal | At the return consumer exercise missing acknowledgement (including readable terminal after an interrupted append/acknowledgement), wrong peer/generation/attempt/head/sequence, pruned or missing evidence/patch, malformed or changed metadata and mismatched size/digest or baseline. Assert uncertain follows missing authority, audit failure follows lost evidence with known authority, and neither publishes bytes. Cover cap zero, exact cap and one byte over, cancellation/fencing during copy, and same-request replay with one worker invocation. Exercise a well-formed fixture handoff presented by the workload through sink write, replacement or pre-seeding, stdout or the writer link, and a valid handoff replayed from another reservation, request or attempt. Each yields no patch and follows L-S4. |
| Activation boundary | Run SL-1 readiness/pin/probe, SL-2 canary/zero-egress and SL-3 cutover/receipt regressions against offline data. Assert synthetic producer proof cannot enable the live route or satisfy a live receipt. Check all five historical seals and producer-node inventories. The new receipt regression requires `authority: synthetic_fixture_only`, `live_activation: false`, unchanged shipped defaults and ACTIVATE reader refusal of the receipt as live evidence. |

Record the actual path-entered assertions and restored passes after a
single-control mutation of each admission check, receipt authentication and
source-evidence check. Keep the new producer receipt distinct from live
evidence. Include test node/outcome, run and input digests, reason codes and
effect counts. Keep raw patches, process output, provider secrets and
unredacted inventories out of public evidence.

## 6. Handover to ACTIVATE

Planning performs no live effects. The owner authorized **one** live
**autonomous** Pi LANE on `ai` after the producer work is built, independently
reviewed and merged. That authority is limited to a scoped canary and its
same-sandbox egress probes. Live SL-1 readiness evidence (`evidence_mode=live`
for current EXT-* gates, generic provider-set probe receipt and review-runner
pin) requires separate owner authority. Dispatch the canary in autonomous
mode. A governed dispatch refuses before reserve (Consiliency/agent-harness#2553)
and leaves the one-run authorization available. Before consuming it, obtain
satisfied `activate_readiness.evaluate_readiness` inputs, including current SL-1
external gates, independently pinned image/executable/policy/identity, strict
review-runner pin, effective provider-set probe receipt and applicable SEATS
readiness. Verify the qualified `openshell_laneexec.v1` runtime and pinned
toolkit writer integration are actually registered on the ordinary path
under this scope. The production constructor and receipt source must resolve
without a fixture or operator bypass. Missing readiness or registrations
leave the authorization unused and the route disabled. The production
OpenShell review backend is a separate registration surface. Reuse the
qualified coordinator transport and bind the LaneExec protocol explicitly.

Use [ACTIVATE SL-2](../../../plans/phase-plan-v13-ACTIVATE.md) and
[`activate_canary.run_pi_shim_canary`](../../../phase-loop-runtime/src/phase_loop_runtime/activate_canary.py)
with scoped authority and readiness. Start one writable autonomous lane
through the toolkit shim with a small predetermined in-scope write and a
nonempty patch. Capture the direct-connection probes while this same sandbox
is alive, before teardown and release. The zero-egress callback can return
the sealed observation from that execution after the shim callback has
confirmed release. It must not open another sandbox. A failed, uncertain or
unverified run yields evidence of that outcome and cleanup through its
existing lease/reap path. The one-run authorization supplies no repeat run,
default switch or toolkit cutover.

Evidence to collect, additive to the roadmap criteria. The roadmap text
governs on conflict.

- **`EC-ACTIVATE-3`.** Record assessed content and pinned shim version, target
  `ai`, autonomous Pi selection, `OU=agent-toolkit`, request/reservation/run/
  attempt/generation and reserved transport, image/policy/config/template
  digests, declared providers and matching reservation and v2 grant digest.
  Witness the exact shim prepare/launch/status/release protocol, one
  invocation, confirmed ForwardTcp-to-requester-Unix credential proxy,
  JOURNAL terminal acknowledgement, completed status and bounded proposal
  digest/length/cap/base commit/audit binding on the same attempt. Verify
  proposal bytes via the §4 ACTIVATE reader and confirm the same reservation's
  release with a timestamp and independent cleanup witness. Require a
  passing `verify_canary_bundle` with zero-egress verification enabled.
  Before the canary, ACTIVATE SL-2 amends `activate_canary.py` and its
  offline tests so `verify_canary_bundle` refuses missing or mismatched
  terminal acknowledgement, sequence and head, evidence digest unequal to
  `ResultBinding.evidence_envelope_digest`, or
  `audit_binding.proposal_sha256` unequal to
  `ResultBinding.proposal_bytes_digest`. The verifier also requires
  `worker_invocations == 1`, autonomous mode, matching config and template
  digests and generation, and an independent cleanup witness scoped to
  the same reservation and generation. Use the lifecycle's teardown
  barrier and collected-allocation observation as evidence separate from
  the release response. Require the verifier to compare against the
  authenticated service record and the admitted run inputs. The live
  run earns `EC-ACTIVATE-3` or LANEEXEC positive credit only if the
  amended verifier passes.
- **`EC-ACTIVATE-6` and Consiliency/agent-harness#2104.** Record fresh live
  operational evidence from the same remote Pi sandbox and attempt, with
  matching host, envelope, image, policy, declared providers and effective
  egress digest. Show the actual effective grant is bridge-only, every
  declared provider is link-only and no direct provider endpoint is present.
  For each declared provider, capture a bounded connection probe from that
  sandbox against an independently resolved authoritative endpoint with
  `connected=false`, `blocked=true` and a concrete error classification.
  Record positive model traffic exclusively through the matched
  ForwardTcp-to-Unix bridge, and check that no provider credential entered the
  service, sandbox or evidence. Run `verify_zero_egress_proof` with expected
  values from the readiness/reservation inputs and the same admitted
  attempt. Off-path, offline or stale evidence earns no live credit.

ACTIVATE owns the operational record at `plans/evidence/placement/ACTIVATE.md`.
Reuse [SL-1 readiness](../../../phase-loop-runtime/src/phase_loop_runtime/activate_readiness.py),
[SL-2 canary verification](../../../phase-loop-runtime/src/phase_loop_runtime/activate_canary.py)
and the [SL-3 offline reducer](../../../phase-loop-runtime/tests/test_activate_receipt.py).
The SL-3 switch still requires L0–L9 reproduction, unchanged black-box fixtures
and `EC-ACTIVATE-3` on the same assessed content, plus separately authorized
cutover and the existing deactivation/rollback evidence. Keep the shipped
route defaults disabled pending those decisions. Cloud sandboxes, including
E2B, are deferred until the owned-host offload works.

## 7. Open decisions and prerequisites

- Ratify LANEHANDOFF and its owner. The roadmap amendment should declare a
  producer gate consumed by ACTIVATE live dispatch and record the cross-plan
  ownership agreed for §§3–4. Insert `LANEEXEC → LANEHANDOFF → ACTIVATE`
  into the DAG for ACTIVATE's live lanes only, since ACTIVATE's offline
  SL-0 to SL-3 have landed. Add LANEHANDOFF to ACTIVATE's dependencies for
  live dispatch and carry the two EC-LANEHANDOFF lines byte-identically
  into the roadmap. “Phase 4” records registration order.
- During implementation, confirm the pinned toolkit writer can make the
  exact bounded proposal available to the publisher in §4. If the real-chain
  proof requires a toolkit change, record the companion owner and reviewed
  repin before the live run. Scope the admitted image/runtime and its
  registration to the same assessed canary content. The selected Pi
  verification channel is ACTIVATE's post-run comparison through the
  service's bounded JOURNAL reader.
- Jenner Torrence owns the production LaneExec coordinator adapter in
  LANEHANDOFF SL-1 and owns alignment of the matching EXT-OPENSH coordinator
  through ViperJuice/ai-stack. The existing `openshell_laneexec.v1` effects
  are the offline baseline (`FakeOpenShellCoordinator` and
  `OpenShellRemoteClient`). Register the production adapter through
  `openshell_transport` and `openshell_channel` in the ordinary launch
  construction path. `register_production_backend` serves the separate
  review backend. Extend the private `openshell_laneexec.v1` `ExecOutcome`
  with an additive, versioned producer handoff. Require the matching
  bounded-result capability at both ends before authoritative admission.
  The aligned coordinator returns that result over its separate
  authenticated control plane, from the publisher's private sink. The
  live authorization stays unused until this registration and alignment
  are verified.
- ACTIVATE SL-2 owns the `verify_canary_bundle` amendment described in §6.
  Its offline falsifiers must pass before dispatch, and the amended verifier
  must pass on the live record before it earns credit.
- Live prerequisites are the merged, reviewed producer receipt and SL-1
  readiness evidence, including current OpenShell and review-runner image
  pins, provider-set probe receipt and SEATS evidence. This proposal confers
  no live qualification. The cutover and its rollback need the separate
  ACTIVATE evidence and authority described in §6.
