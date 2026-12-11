---
phase_loop_plan_version: 1
phase: JAILCORE
roadmap: specs/phase-plans-seats-v1.md
roadmap_sha256: 9d1d149a4709dbf7c67dbdbb957228ff8a06d36570e1f9cb77bcc039b96a7ac4
---

# JAILCORE: Shared seat preflight and provider compatibility

## Context

Follow-up to [Consiliency/agent-harness#2622](https://github.com/Consiliency/agent-harness/issues/2622).
The audit uses origin/main after Consiliency/agent-harness#2626 landed.
Consiliency/agent-harness#2623 and Consiliency/agent-harness#2626 delivered the
boundary key and first use for registered jails. The local resolver, concrete
`SeatJail` launch, resume, seat windows and qualification CLI already use the
boundary pass. The store checks again under lock, bounds waiting and attempts,
backs off transient failures and returns typed unavailability. Preserve exact
projection and launch integrity checks. Consiliency/agent-harness#2631 supplies
agy executor/canary first use. Take the heartbeat subject binding from
Consiliency/agent-harness#2634 as input.

Paths below are relative to `phase-loop-runtime/src/phase_loop_runtime/`.
Line numbers refer to origin/main at the audit. SL-1 starts after
Consiliency/agent-harness#2634 merges and re-audits the heartbeat references
against the merged tree before editing. On the reviewed PR head, the relevant
locations are `panel_invoker.py:12294` (board preflight), `12339` (bound
admission helper), `19721` (jailed preparation), `25256–25258` (heartbeat
profile), and `president_adapter.py:641–644` (president heartbeat).

| Owned entry point | Work remaining |
| --- | --- |
| Direct and president Gemini heartbeat: `panel_invoker.py:25985`, `panel_invoker.py:25227`, `president_adapter.py:641` | Capability check and profile preparation can use lookup-only admission. Board preflight already supports image first use. Preserve its selected subject and let standalone routes perform the same bounded first use. The bound lookups in agent-harness#2634 carry identity across stages. |
| Concrete jailed Gemini preparation, including window/control and local board dispatch: `panel_invoker.py:19697`, callers at `21260` and `26880` | Image admission is lookup-only when reached without board preparation. The concrete jail already has isolation preflight. |
| Owned Gemini credential refresh and profile construction: `panel_invoker.py:8669`, `panel_invoker.py:8883` | These sites use `agy_integrity.admit_for_seat` (lookup-only at `agy_integrity.py:81`) when no admitted profile or dependency supplies the subject. |
| Owned review profiles, including heartbeat and bounded/direct profile routes: `panel_invoker.py:14666` and `panel_invoker.py:9879` | These use `SeatProfile` and the owned launcher. The boundary preflight at `panel_invoker.py:10401` serves the `SeatJail` branch. Use shared typed preflight and preserve the existing per-launch identity measurement. |
| Owned Claude PTY, launcher review, and convergence local review: `panel_invoker.py:16082`, `launcher.py:3563`, `convergence/adapters/base.py:217` | Enter the owned launcher with a prepared review profile. Test the native entry point for each. |
| Grok owned tool-surface measurement and canary: `grok_tool_surface.py:3059`, `grok_tool_surface.py:3787` | Classify the review-profile measurement and canary explicitly. Keep the driver that establishes evidence independent of the pass it creates. |
| Owned skill-eval review probe and provider-admin commands: `skill_eval_runner.py:187`, `panel_invoker.py:10556` | Classify the role explicitly. Cover production provider starts in shared preflight. |
| Claude bake-off and agy canary evidence: `claude_bakeoff.py:2122`, `agy_canary_evidence.py:5268–5313` | Measurement spawns. Preserve the evidence-producing role and keep it independent of the result it measures. |

Keep inventory, offline doctor, watch and post-preflight verification
lookup-only. The executing doctor verdict at `agy_qualification.py:2000` is a
diagnostic caller of the same image helper, so choose its mode explicitly.
Preserve the candidate measurement role at `agy_qualification.py:2179` and
the Lane 2 probe role so qualification can measure a cold subject/boundary.
Trusted host execution, API providers, native fill, remote delegation and
policy-disabled routes retain their own admission policies.

## Interface Freeze Gates

- [ ] Agree on the owned admission phases and typed result propagation before
  wiring production calls. Carry a held subject and route context, a monotonic
  deadline and cancellation through prerequisite checks. Keep image admission,
  boundary evidence, and compatibility outcomes distinguishable in diagnostics.
- [ ] Define each supported transport's protocol and required capabilities
  from the adapter's actual contract. A vendor version string never determines
  the capability floor. Checked-in fixtures are test inputs and have no role
  in admission. Define optional features and an allowlisted reason/action
  vocabulary. Preserve launch evidence and agy validator identity.

## Lane Index & Dependencies

SL-1 — Complete owned agy first use
  Depends on: (none)
  Blocks: SL-3, SL-4
  Parallel-safe: no

SL-2 — Share typed preflight for owned profiles
  Depends on: (none)
  Blocks: SL-4
  Parallel-safe: no

SL-3 — Discover provider compatibility
  Depends on: SL-1
  Blocks: SL-4
  Parallel-safe: no

SL-4 — Documentation and installed evidence
  Depends on: SL-1, SL-2, SL-3
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-1 — Complete owned agy first use

- **External input**: merged Consiliency/agent-harness#2634, including its bound-subject tests.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/agy_integrity.py`, `phase-loop-runtime/src/phase_loop_runtime/gemini_heartbeat.py`, `phase-loop-runtime/src/phase_loop_runtime/president_adapter.py`, `phase-loop-runtime/tests/test_agy_integrity_seat_admission.py`, `phase-loop-runtime/tests/test_gemini_heartbeat_bootstrap.py`, `phase-loop-runtime/tests/test_agy_self_qualification.py`
- **Shared files edited in this PR**: `phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py`, `phase-loop-runtime/src/phase_loop_runtime/agy_qualification.py`, `docs/phase-loop/seat-isolation-first-use.md`, `CHANGELOG.md`.
- **Tasks**
  - test: Enter the routes above on a cold and warm image using fixtures. Check
    one qualification under contention, deadline and cancellation, transient
    cooldown, and a seat-local typed refusal while another leg still runs.
    Check that refresh and final launch use the admitted subject and that
    replacement after admission refuses through the existing exact check.
  - impl: Route the initial owned admission through the existing agy first-use
    driver and shared deadline/cancellation handling. Recheck under its existing
    store lock, preserve its retry/backoff and review hold rules, and pass the
    admitted image forward. Leave the later verification stage lookup-only.
    Keep release member, receipt, provenance, sealing and candidate semantics.
    Set the executing doctor admission mode explicitly in `agy_qualification.py`.
    Use fixture tests for opted-out and lookup-only callers as well.

### SL-2 — Share typed preflight for owned profiles

- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/seat_preflight.py`, `phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/base.py`, `phase-loop-runtime/src/phase_loop_runtime/grok_tool_surface.py`, `phase-loop-runtime/src/phase_loop_runtime/skill_eval_runner.py`, `phase-loop-runtime/tests/test_seat_isolation_boundary.py`, `phase-loop-runtime/tests/test_seat_route.py`, `phase-loop-runtime/tests/test_seat_jail_autoqualify.py`, `phase-loop-runtime/tests/test_convergence_adapters.py`, `phase-loop-runtime/tests/test_launch_admission.py`, `phase-loop-runtime/tests/test_grok_tool_surface_measure.py`, `phase-loop-runtime/tests/test_grok_tool_surface.py`, `phase-loop-runtime/tests/test_skill_eval_runner.py`
- **Shared files edited in this PR**: `phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py`, `phase-loop-runtime/src/phase_loop_runtime/launcher.py`, `docs/phase-loop/seat-isolation-first-use.md`, `CHANGELOG.md`.
- **Tasks**
  - test: Enter the owned launch routes above with fixture subjects and the
    final provider spawn intercepted. Verify typed timeout, cancellation and
    unavailability, per-launch identity verification, and unchanged host
    prerequisites. Exercise measurement roles and the optional warmer as
    separate controls. Retain existing registered-jail cache miss, contention,
    retry/backoff and warm-hit checks.
  - impl: Share deadline and typed outcome handling across entry points. Reuse
    the registered-jail locking and backoff where the route already qualifies a
    reusable boundary. Owned `SeatProfile` routes already use
    `_require_seat_identity` on every applicable launch. Carry its result
    through shared preflight while retaining its launch-time placement and
    checks. The registered-jail driver needs a canonical `SeatJail`, so
    `SeatProfile` routes continue with per-launch identity measurement. A
    working owned route must gain no new host prerequisite. Wire callers
    through the common entry point, with explicit roles for measurement
    callers and provider administration. Update a caller only where it needs
    role or deadline plumbing.
  - impl: Keep `seat_isolation_boundary.py`, `seat_isolation_probe.py` and the
    probe-contract hashed sources unchanged. There is no new owned-variant
    isolation probe and no fleet pass rotation from SL-2. Document
    `phase-loop seat-sandbox qualify` as an optional warmer for registered jails.

### SL-3 — Discover provider compatibility

- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/seat_provider_compatibility.py`, `phase-loop-runtime/src/phase_loop_runtime/seat_profile_codex.py`, `phase-loop-runtime/tests/test_seat_provider_compatibility.py`, `phase-loop-runtime/tests/test_panel_invoker.py`, `phase-loop-runtime/tests/test_launchspec_golden.py`, `phase-loop-runtime/tests/test_seat_profile_codex.py`
- **Shared files edited in this PR**: `phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py`, `phase-loop-runtime/src/phase_loop_runtime/launcher.py`, `phase-loop-runtime/src/phase_loop_runtime/agy_qualification.py`, `docs/phase-loop/seat-isolation-first-use.md`, `CHANGELOG.md`.
- **Tasks**
  - test: Use transcript and fake executable fixtures for success, additive
    fields, incompatible protocol, missing required capability, malformed
    response, deadline, cancellation and subject substitution. Enter a
    multi-seat board with one incompatible seat and one usable seat. With a
    warmed boundary, update the admitted binary and verify exact launch checks,
    fresh compatibility discovery and zero additional isolation probes. Have
    the replacement report an unseen version string with identical capabilities.
    It must be admitted using the same repository checkout and policy data.
  - impl: Use the adapter pattern in T3 Code's `CodexProvider.ts` (initialize
    and capability queries), `ClaudeCapabilitiesProbe.test.ts` (required
    initialization independent of optional metadata), and
    `AntigravityProvider.ts` (ACP initialize and per-instance status), as design references. Negotiate the transport
    actually selected. Use a structured handshake when exposed and bounded
    command-surface discovery for CLI routes. Reuse
    `seat_codex_cli_shape.codex_cli_shape_problem` and its existing
    `exec --help` and `features list` discovery. Reuse agy's admitted
    `--help` measurement and help digest as the observation identity, and
    evaluate capabilities from the observed surface. No digest membership is
    required for compatibility. Claude's `--bg --help` is a precedent for
    command discovery, and proves only features used on that route. Start with Claude TUI/CLI and
    SDK, Codex exec, and Gemini agy streams. Grok and Pi are outside this
    compatibility rollout.
    Validate required request/response framing and route features such as
    streaming, resume or tool controls where used. Treat versions as diagnostic
    metadata. Explicitly separate lack of protocol support from missing auth
    and optional catalog or usage data. An ACP or app-server success alone
    cannot establish compatibility for a seat that actually uses a CLI stream.
  - impl: Discover against the verified, held launch subject and selected
    adapter, under a total deadline with bounded output and cleanup. Keep
    probes in the authorized launch profile and use local, non-inference
    discovery. Reuse observations only within the invocation for identical
    subject, transport and capability requirements. Map failures to one seat's
    unavailable result with an actionable reason, such as checking the selected
    transport, reporting a missing capability in the current channel build,
    or retrying a timed-out probe. The fleet stays on its current channel's
    newest vendor build. Keep raw provider output out of operator notices. Compatibility
    neither writes isolation evidence nor invalidates it. Automatic discovery
    carries no release, approval, attendance or per-build workflow.

### SL-4 — Documentation and installed evidence

- **Owned files**: `docs/phase-loop/seat-isolation-first-use.md`, `CHANGELOG.md`, `specs/phase-plans-seats-v1.md`
- **Tasks**
  - test: Compare the operator guide and deployment entry points with AC-4's
    cold-start results. Check each documented reason and action against the
    typed fixtures.
  - impl: Apply relevant guide and Unreleased changes in each implementation
    PR. Apply the EC-JAILCORE-4 spec delta below and refresh affected
    roadmap digest references using the repository's repin process.
    Reconcile published release evidence after publication and record
    the observed package identities and results in issue closeout.

## Execution Notes

SL-2 can land independently. SL-3 can follow SL-1 without waiting for SL-2.
Coordinate shared-file edits by sequencing merges and reconciling intervening
changes. The ownership lists assign exclusive lane files. Each lane's shared
edit list records the intentional overlaps across separate PRs. SL-4
coordinates common documentation and evidence across those PRs.

Keep the agy QCI verdict vectors and validator closure pin fixed. Run
`test_agy_qci.py` for each lane touching shared launch code. If a required
change reaches the closure, isolate the glue first. If that fails, report
the exact closure members and seek a separate reviewed decision before
moving the pin.

The remaining operator choice is which authorized host/account to use for
the installed release pair. It must retain the pass from the first member.
A legacy exact receipt cannot seed that pair.

## Acceptance Criteria

The [parent plan](phase-plan-v1-seats-JAILCORE.md) retains its phase closeout.
For this follow-up use its applicable checks by reference with the current
boundary contract from Consiliency/agent-harness#2626.

- [ ] EC-JAILCORE-1 — Regression check via parent V3 and `test_seat_profiles.py`.
  Falsifier: the parent V3 control passes.
- [ ] EC-JAILCORE-2 — Regression check via parent V4 and `test_seat_route.py`.
  Falsifier: the parent V4 route control passes.
- [ ] EC-JAILCORE-3 — Regression check via parent V1 and
  `test_seat_egress_allowlists_jailcore.py`. Falsifier: the parent V1 control passes.
- [ ] EC-JAILCORE-4 — Apply AC-1 through AC-3 under the active boundary contract
  via `test_seat_isolation_boundary.py` and retain historical receipt evidence
  via parent V2. Falsifier: the changed-boundary control accepts the old pass.
- [ ] EC-JAILCORE-5 — Regression check via parent V4 and `test_seat_route.py`.
  Falsifier: the parent V4 missing-profile control passes.
- [ ] EC-JAILCORE-6 — Use parent V3, V4 and VL for affected profiles, including
  `test_seat_profiles.py` for V3. Falsifier: any of those parent controls passes.

- [ ] AC-1 — Runtime-only update reuses the pass. Use
  `test_owned_entry_points_share_boundary_across_release_and_probe_changes`
  for the source-level assertion. **Published release evidence required** for
  the real upgrade: compare the first published release after SL-2 with the
  next published release with no probe-contract source change, on the same
  host/account and unchanged effective boundary. Record identical boundary
  and evidence digests and zero additional probe starts in the second run.
  Record 0.7.62 as cold first use by construction. The preceding published
  release lacks a Lane 2 pass.
  Falsifier: the unchanged published boundary starts a fresh probe.
- [ ] AC-2 — A Claude, Codex or Gemini vendor update reuses isolation and
  passes exact launch integrity. Automatic agy per-digest image first use is
  allowed and leaves the isolation pass reusable. Grok and Pi are outside
  scope (Consiliency/agent-harness#2612 and Consiliency/agent-harness#2615).
  Run `test_runtime_and_vendor_updates_reuse_pass`,
  `test_launch_revalidation_rejects_a_changed_exact_binding` and the SL-3
  update fixture. Compare observed exact subject identities and reused
  isolation evidence. An authorized installed-binary comparison can
  supplement this evidence without a new runtime publication.
  Falsifier: an equivalently composed vendor update reruns isolation or a
  mismatched exact subject reaches spawn.
- [ ] AC-3 — A real boundary or probe-contract change triggers exactly one
  automatic successful rerun. In `test_seat_isolation_boundary.py`, exercise each change independently with
  concurrent real-entry fixture callers and a retained old pass. Check the
  new digest, one successful probe and reuse by all successful waiters.
  Publication is unnecessary.
  Falsifier: the old pass admits the changed boundary or concurrent successful
  first use records multiple probes.
- [ ] AC-4 — Owned routes need no deployment-time qualifier. Use the cold route matrix in
  `test_agy_integrity_seat_admission.py` and `test_seat_isolation_boundary.py` and exercise the optional warmer as a separate positive
  control. **Published release evidence required** for the deployment claim:
  install a published release containing SL-1, SL-2 and SL-3 in clean operator
  state. Verify supported owned review routes with the warmer unrun. Verify
  first use for routes that need evidence and normal per-launch identity checks
  for owned profiles. Leased executor families are excluded: managed runner
  leases, launcher leased executors and convergence leased executors retain
  lookup-only admission. Check deployment instructions for any mandatory
  step on an in-scope route.
  Falsifier: any eligible cold route needs the deployment command to proceed.

## Verification

Run each lane's named test files one at a time from `phase-loop-runtime`
with `timeout 300 uv run --frozen --python 3.12 python -m pytest -q -p no:cacheprovider`,
after headroom checks. Include QCI as specified above. SL-2 also uses
`test_launchspec_golden.py` as a read-only regression check. Use offline
fixtures and hosted CI for broader checks. Collect published evidence in an
authorized operator window using metadata only: package identity, route,
boundary and evidence digests, probe count and typed outcome.

## Spec Closeout Plan

- decision: roadmap_amendment
- spec_delta_closeout.v1 uses metadata_only evidence.
- target surfaces: EC-JAILCORE-4 in `specs/phase-plans-seats-v1.md`, its parent
  regression references, and the seat isolation first-use operator guide.
- evidence paths: targeted CI reports and installed-release acceptance records.

**EC-JAILCORE-4 delta for the active reusable isolation pass.** Replace
`dependency_projection_digest` as a key input with the normalized effective
projection layout. Derive the layout only after verifying that the concrete
projection conforms to it. Record the exact projection digest as launch
binding and provenance. The active pass keys on effective mounts and
permissions, seccomp, egress allowlist, credential delivery, transport,
host enforcement capability and probe-contract identity. Update the
falsifier to reject reuse across any changed effective boundary input or
probe-contract change, and to require reuse across a change confined to
release or executable identity when the verified effective boundary is
unchanged. The dependency projection requirement and historical record
interpretation retain their original wording.
