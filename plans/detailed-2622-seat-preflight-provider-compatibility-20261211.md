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
Line numbers refer to the audit input.

| Owned entry point | Work remaining |
| --- | --- |
| Direct and president Gemini heartbeat: `panel_invoker.py:25985`, `panel_invoker.py:25227`, `president_adapter.py:641` | Capability check and profile preparation can use lookup-only admission. Board preflight already supports image first use. Preserve its selected subject and let standalone routes perform the same bounded first use. The bound lookups in agent-harness#2634 carry identity across stages. |
| Concrete jailed Gemini preparation, including window/control and local board dispatch: `panel_invoker.py:19697`, callers at `21260` and `26880` | Image admission is lookup-only when reached without board preparation. The concrete jail already has isolation preflight. |
| Owned Gemini credential refresh and profile construction: `panel_invoker.py:8669`, `panel_invoker.py:8883` | These sites use `agy_integrity.admit_for_seat` (lookup-only at `agy_integrity.py:81`) when no admitted profile or dependency supplies the subject. |
| Owned review profiles, including heartbeat and bounded/direct profile routes: `panel_invoker.py:14666` and `panel_invoker.py:9879` | These use `SeatProfile` and the owned launcher. The boundary preflight at `panel_invoker.py:10401` serves the `SeatJail` branch. Inventory the registered provider/transport combinations that reach the owned launcher and attach boundary qualification to their actual profiles. |
| Owned Claude PTY, launcher review, and convergence local review: `panel_invoker.py:16082`, `launcher.py:3563`, `convergence/adapters/base.py:217` | Enter the owned launcher with a prepared review profile. Test the native entry point for each. |
| Grok owned tool-surface measurement and canary: `grok_tool_surface.py:3059`, `grok_tool_surface.py:3787` | Classify the review-profile measurement and canary explicitly. Keep the driver that establishes evidence independent of the pass it creates. |
| Owned skill-eval review probe and provider-admin commands: `skill_eval_runner.py:187`, `panel_invoker.py:10556` | Classify the role explicitly. Cover production provider starts in the shared gate and retain a separate role for measurement helpers. |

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
- [ ] Freeze each supported transport's minimum protocol and required capabilities
  using checked-in fixtures. Define optional features and an allowlisted
  reason/action vocabulary. Preserve existing launch evidence and agy validator
  identity.

## Lane Index & Dependencies

SL-1 — Complete owned agy first use
  Depends on: (none)
  Blocks: SL-2
  Parallel-safe: no

SL-2 — Qualify remaining owned isolation profiles
  Depends on: SL-1
  Blocks: SL-3
  Parallel-safe: no

SL-3 — Discover provider compatibility
  Depends on: SL-2
  Blocks: SL-4
  Parallel-safe: no

SL-4 — Documentation and installed evidence
  Depends on: SL-1, SL-2, SL-3
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-1 — Complete owned agy first use

- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/agy_integrity.py`, `phase-loop-runtime/src/phase_loop_runtime/gemini_heartbeat.py`, `phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py`, `phase-loop-runtime/src/phase_loop_runtime/president_adapter.py`, `phase-loop-runtime/tests/test_agy_integrity_seat_admission.py`, `phase-loop-runtime/tests/test_gemini_heartbeat_bootstrap.py`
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
    Use fixture tests for opted-out and lookup-only callers as well.

### SL-2 — Qualify remaining owned isolation profiles

- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/seat_isolation_pass.py`, `phase-loop-runtime/src/phase_loop_runtime/seat_isolation_probe.py`, `phase-loop-runtime/tests/test_seat_isolation_boundary.py`, `phase-loop-runtime/tests/test_launchspec_golden.py`
- **Tasks**
  - test: Exercise the real owned launch entries with fixture subjects and the
    final spawn intercepted. Cover empty store, concurrency, warm reuse,
    deadline, backoff and positive and negative exact binding. Change one
    effective profile input and one probe contract input independently. Require
    one new successful probe for each change across concurrent callers.
  - impl: Adapt the remaining concrete owned profiles to the existing boundary
    derivation, probe and pass engine. Inventory caller roles at `launch_owned`
    and cover every production owned review route, including non-Gemini
    bounded/direct callers. Verify the concrete composition and held subject
    before projecting its effective mount, permission, seccomp, egress,
    credential, transport and host inputs. Use a distinct variant where the
    effective profile differs. Measure that actual variant using the existing
    probe contract or explicitly version its applicable probe contract where
    a new measurement is required. Keep registered jail behaviour and reuse
    the common typed timeout, backoff and refusal handling. Document the
    `phase-loop seat-sandbox qualify` command as an optional warmer and demonstrate cold start
    without it. Preserve window grant provenance and review role policy.

### SL-3 — Discover provider compatibility

- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/seat_provider_compatibility.py`, `phase-loop-runtime/tests/test_seat_provider_compatibility.py`, `phase-loop-runtime/tests/test_panel_invoker.py`
- **Tasks**
  - test: Use transcript and fake executable fixtures for success, additive
    fields, incompatible protocol, missing required capability, malformed
    response, deadline, cancellation and subject substitution. Enter a
    multi-seat board with one incompatible seat and one usable seat. With a
    warmed boundary, update the admitted binary and verify exact launch checks,
    fresh compatibility discovery and zero additional isolation probes.
  - impl: Use the adapter pattern in T3 Code's `CodexProvider.ts` (initialize
    and capability queries), `ClaudeCapabilitiesProbe.test.ts` (required
    initialization independent of optional metadata), and
    `AntigravityProvider.ts` (ACP initialize and per-instance status), as design references. Negotiate the transport
    actually selected. Use a structured handshake when exposed and bounded
    command-surface discovery for CLI routes. Start with Claude TUI/CLI and
    SDK, Codex exec, and Gemini agy streams. Apply the same contract to other
    enabled owned adapters using their existing capability interfaces.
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
    unavailable result with an actionable reason, such as selecting a provider
    installation that supports the required stream or retrying a timed-out
    probe. Keep raw provider output out of operator notices. Compatibility
    neither writes isolation evidence nor invalidates it. Automatic discovery
    carries no release, approval, attendance or per-build workflow.

### SL-4 — Documentation and installed evidence

- **Owned files**: `docs/phase-loop/seat-isolation-first-use.md`, `CHANGELOG.md`
- **Tasks**
  - test: Compare the operator guide and deployment entry points with AC-4's
    cold-start results. Check each documented reason and action against the
    typed fixtures.
  - impl: Apply relevant guide and Unreleased changes in each implementation
    PR. Reconcile published release evidence after publication and record
    the observed package identities and results in issue closeout.

## Execution Notes

Use the listed order. SL-1 owns the shared launch file and coordinates its
follow-on edits with SL-2 and SL-3 in their respective PRs. SL-4 is the
documentation and evidence work across those PRs and issue closeout. Use the existing agy image
admission policy in both preflight and discovery. Keep the agy QCI verdict
vectors and validator closure pin fixed. Run `test_agy_qci.py` for each lane
touching shared launch code. If a required change reaches the closure, isolate
the glue first. If that fails, report the exact closure members and seek a
separate reviewed decision before moving the pin.

Open questions for implementation:

- Which owned profile variants can share the existing falsifier driver, and
  which require variant-specific probe coverage?
- Which local discovery commands prove mandatory CLI stream capabilities for
  each deployed transport? Capture the evidence before selecting the adapter
  checks.
- Which authorized host/account has a retained Lane 2 pass for the published
  runtime comparison? A legacy v2 receipt alone is a cold start.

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
- [ ] EC-JAILCORE-6 — Regression check via parent V3 and `test_seat_profiles.py`
  for affected profiles. Falsifier: the parent V3 profile control passes.

- [ ] AC-1 — Runtime-only update reuses the pass. Use
  `test_owned_entry_points_share_boundary_across_release_and_probe_changes`
  for the source-level assertion. **Published release evidence required** for
  the real upgrade: on the same host/account and unchanged effective profile
  and probe contract, compare a recorded Lane 2 pass before and after installing
  0.7.62. Record the same boundary/evidence digest and zero new probe starts.
  If there is no comparable Lane 2 baseline, record cold first use on 0.7.62
  and use its retained pass for the next equivalent published release.
  Falsifier: the unchanged published boundary starts a fresh probe.
- [ ] AC-2 — Vendor update reuses isolation and passes exact launch integrity.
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
  install the release containing SL-1 and SL-2 in clean operator state and
  record automatic first use through every supported route family without
  running the warmer. Check deployment instructions for any mandatory step.
  Falsifier: any eligible cold route needs the deployment command to proceed.

## Verification

Run each lane's named test files one at a time from `phase-loop-runtime`
with `timeout 300 uv run --frozen --python 3.12 python -m pytest -q -p no:cacheprovider`,
after headroom checks. For SL-1 add `test_agy_self_qualification.py`. For SL-2
add `test_seat_route.py`, `test_seat_jail_autoqualify.py`, and affected
entry-point fixtures in `test_convergence_adapters.py`, `test_launch_admission.py`,
and `test_grok_tool_surface_measure.py`. For SL-3 add
`test_launchspec_golden.py`. Include QCI as specified above. Use offline
fixtures and hosted CI for broader checks. Collect published evidence in an
authorized operator window using metadata only: package identity, route,
boundary and evidence digests, probe count and typed outcome.

## Spec Closeout Plan

- decision: no_spec_delta
- spec_delta_closeout.v1 uses metadata_only evidence.
- target surfaces: issue criteria, parent regression references and the seat
  isolation first-use operator guide.
- evidence paths: targeted CI reports and installed-release acceptance records.
