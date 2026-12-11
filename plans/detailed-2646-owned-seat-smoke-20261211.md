---
phase_loop_plan_version: 1
phase: JAILCORE
roadmap: specs/phase-plans-seats-v1.md
roadmap_sha256: 24930d405aa079a8ff8e2b0728da60f9dd6bc5a80fd57e575a817de9338ec4c5
---

# JAILCORE: Per-vendor owned-seat smoke command

## Context

[Consiliency/agent-harness#2646](https://github.com/Consiliency/agent-harness/issues/2646)
gives fleet operators a supported acceptance command. Its receipts support AC-1
of [Consiliency/agent-harness#2622](https://github.com/Consiliency/agent-harness/issues/2622).
The related [JAILCORE follow-up plan](detailed-2622-seat-preflight-provider-compatibility-20261211.md)
owns the shared launch policy. Consume its merged SL-1 owned agy first use and
SL-2 shared typed launch preflight (Consiliency/agent-harness#2648, in Gate A
at planning). Preserve SL-3's ownership of provider compatibility. General
board configuration remains tracked in Consiliency/agent-harness#927.

## Interface Freeze Gates

- [ ] Freeze the CLI and receipt contract below against the merged SL-2
  interface. Confirm that one vendor's actual owned local review entry can
  consume its held admission and validated boundary through launch.
- [ ] Review the refusal map and metadata projection with SL-3. Use launch
  results from the selected adapter, including its typed compatibility
  result when present.

### Command

`phase-loop seat-sandbox smoke --leg {claude,codex,gemini,grok} [--repeat] [--json] [--timeout SECONDS]`

`--leg` is required. `--repeat` requests one additional attempt after the
first returns OK and its provider and jail have been cleaned up. A refused
or failed first attempt ends the command. The second uses the same vendor
and local jailed owned route and goes through normal admission again.
`--timeout` is an integer from 1 through 900 seconds, default 900, per attempt.
Use a monotonic overall deadline and separate phase budgets. Reserve up to
120 seconds for inference and 30 seconds for cleanup. Warm attempts can
use a shorter timeout and reduce those phase budgets to fit. For a cold
attempt, check for a validated pass through shared preflight before starting
qualification. At that point require remaining time for the full
`PROBE_DEADLINE_S` (600 seconds on the pinned input), plus 120 seconds for
inference and 30 for cleanup. The default leaves 150 seconds for route and
other admission work, including any wait that precedes the cold probe.
Recheck the reserve after waiting under the existing lock and before starting
the probe. If the remaining bound cannot fit the reservation, refuse before
starting the probe or inference with
`seat_jail_qualification_deadline_insufficient`. For a shorter configured bound, tell the operator to retry with
`--timeout 900` to keep the cold run. At the maximum, advise retrying
when the full cold reservation is available within the deadline. Limit qualification itself to
`PROBE_DEADLINE_S` and never let it borrow from the inference or cleanup
reserve. Repeat has a total ceiling of twice the selected timeout. Reject a positional path and
`--force` for smoke and reject smoke-only flags on sibling actions.

Each attempt makes at most one inference request and starts at most one
review leg. OK requires that leg to complete with a valid review result.
Ordinary local non-inference admission, image measurement and boundary
qualification remain inside the deadline. Route selection must require the
named vendor, owned subscription credentials, local placement and an
admitted registered jail. Check the selected vendor’s active readiness or operator hold before any
process-starting preparation. Preserve image-level holds during admission. Disable remote and native offers for this selection and enforce
the same route at final dispatch. No composition, backfill, alternate
transport, API, unjailed route, inference retry or parallel leg execution.

### Refusal mapping

Use a smoke-local mapping of trusted typed results. Preserve the first terminal
reason from admission or execution. Reuse these existing codes:

| Condition | Detail |
| --- | --- |
| Missing vendor executable | `board_seat_cli_not_on_path` |
| Vendor route or profile unavailable, ambiguous, or policy-ineligible | `seat_profile_unavailable`, or `seat_profile_unregistered` for an absent registered profile |
| Remote placement requested | `seat_route_row_remote` for a routed readiness row, otherwise `sandbox_placement_required_unavailable` |
| Unjailed or disabled route | Existing typed jail refusal, or `sandbox_launch_route_disabled` for a disabled or ineligible launch route |
| Held seat or image | Existing typed hold code from the vendor readiness/admission result, including `agy_image_unqualified` for an agy image hold. Use `sandbox_launch_route_disabled` for a policy hold without a typed reason |
| Signed out or auth admission failed | `board_seat_not_logged_in` or `board_seat_unauthenticated` respectively when no more specific typed auth reason is available |
| Executable, isolation, capacity or compatibility refusal | Existing typed reason from the owning subsystem, including `seat_cli_unqualified`, `seat_local_capacity_exhausted` and `seat_jail_qualification_deadline_insufficient` |
| Deadline or cancellation | Preserve a more specific typed phase reason, otherwise use `timeout` or `review_operation_cancelled` |
| Other execution failure | `leg_execution_failed` |

### Receipt

`--json` writes one JSON object on stdout. The default renders the same
metadata as a short human-readable summary. Exit 0 when every requested
attempt is OK, 1 for any non-OK receipt and 2 for CLI usage errors.
Every field below is required, with `null` for an unobserved nullable field.
No extra properties are emitted in v1.

| Object | Field | Type and meaning |
| --- | --- | --- |
| Root | `schema` | Literal `seat_smoke.v1` |
| Root | `leg` | Requested vendor from the CLI enum |
| Root | `status` | `OK`, `UNAVAILABLE`, or `FAILED`. Reflects the final attempted entry |
| Root | `legs` | One attempt object, or two in execution order after a successful first attempt with `--repeat` |
| Attempt | `leg`, `status` | Same enums as root. Admission refusals are `UNAVAILABLE`. Failed inference or invalid review results are `FAILED` |
| Attempt | `detail` | Null on OK, otherwise a typed code from the refusal mapping |
| Attempt | `fix` | Null or fixed smoke-owned guidance. Populate it for the cold budget refusal in both output modes |
| Attempt | `mode_line` | String or null. Render locally from the existing seat mode and accepted runtime codes with a fixed vendor label. Null when no mode was resolved |
| Attempt | `timing_ms` | Object with `admission`, `qualification`, `inference` and `cleanup` nonnegative integer durations or null for phases never entered. Attribute boundary lookup and lock wait to qualification. Measure phases without double-counting |
| Attempt | `deadline_phase` | `admission`, `qualification`, `inference`, `cleanup`, or null. For a cold budget refusal, report `qualification` |
| Attempt | `exec` | Object or null. Null if execution was never reached and no execution metadata exists |
| Attempt | `isolation` | Object containing `outcome`, `before` and `after` |
| Exec | `exit_code`, `signal`, `stage` | Integer or null for a normal exit, existing signal enum or null, existing closed adapter stage value or null |
| Exec | `duration_ms`, `stdout_bytes`, `stderr_bytes`, `event_count`, `tool_call_count` | Nonnegative integers or null. Zero requires an observed zero |
| Isolation | `outcome` | `freshly_qualified`, `reused`, `unavailable`, or `not_checked` |
| Isolation | `before`, `after` | Snapshot objects for the same verified boundary |
| Snapshot | `pass_key_digest`, `evidence_sha256` | Lowercase SHA-256 hex or null. The key may be known before a pass exists |
| Snapshot | `pass_mtime_ns`, `evidence_mtime_ns` | Integer file mtimes in Unix epoch nanoseconds or null |

Project only existing private execution diagnostics into the receipt, using
the existing record and adapter counters. Capture snapshots around the
shared boundary preflight, from the verified store and its matched evidence.
Use the current call's successful publication to label `freshly_qualified`.
A validated warm hit or a pass published by a concurrent caller is `reused`.
Mtimes are evidence of the observed artifacts, so concurrent publication can
yield a missing before snapshot even for reuse. `unavailable` indicates a
boundary check without a usable pass and `not_checked` covers an earlier
refusal. Admission or execution failures after successful boundary preflight
retain that preflight's evidence. On repeat, compare attempt two's before and
after snapshots with attempt one's after snapshot. A changed pass must be
visible in the receipt and cannot serve as evidence of reuse across attempts.

Emit no provider text in stdout or stderr, including progress, exceptions,
verdicts, raw streams or log replay. Build both renderings from the same
closed record and use private staging for the synthetic bundle.

## Lane Index & Dependencies

SL-1 — Command, owned launch and receipt
  Depends on: (none)
  Blocks: SL-2
  Parallel-safe: no

SL-2 — Documentation and acceptance handoff
  Depends on: SL-1
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-1 — Command, owned launch and receipt

- **External input**: Merged JAILCORE follow-up SL-1 and SL-2. Reconcile with
  its SL-3 before merging any shared launch glue.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/seat_smoke.py`, `phase-loop-runtime/src/phase_loop_runtime/cli.py`, `phase-loop-runtime/src/phase_loop_runtime/seat_isolation_pass.py`, `phase-loop-runtime/tests/test_seat_smoke.py`
- **Shared files edited in this PR**: `phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py`
- **Tasks**
  - test: Drive the real CLI with intercepted final provider starts. Cover
    all four vendors, exact route and call count, refusal matrix, deadline,
    cancellation, cleanup, repeat ordering and stop on failure. With a fake
    clock, check a cold 90-second refusal with zero probe or review starts,
    a warm 90-second run, and a default cold run with a separate inference
    reserve. Assert timing attribution and cold retry guidance. Check cold,
    warm, concurrent publication and changed-boundary receipts with controlled
    mtimes. Inject provider text into result and diagnostic streams and
    assert its absence from both output channels in both modes.
  - impl: Put the fixed tiny synthetic review bundle in `seat_smoke.py` so
    it ships with the module. Wire the CLI action to one owned review dispatch.
    Pass a strict route constraint, deadline and metadata sink through the
    existing single-leg launch path. Limit `panel_invoker.py` to edge
    plumbing for that path. Reuse SL-2's shared preflight and SL-1's agy image
    first use, including the final held-subject checks. In the existing
    boundary store add opt-in, attempt-scoped metadata from verified reads
    and successful publication. Preserve its normal lock, deadline, backoff
    and validation path. Avoid independent qualification and process-global
    receipt state.

### SL-2 — Documentation and acceptance handoff

- **Owned files**: `docs/advisor-board-capabilities-card.md`, `CHANGELOG.md`
- **Tasks**
  - test: Verify capabilities card examples against the CLI receipt fixtures.
  - impl: Document invocation, exit statuses, cold and warm receipts,
    repeat, per-phase timing, the cold budget refusal and its direct retry
    guidance, representative other refusals, and the operator's cross-release
    comparison beside the board composition section. Add an Unreleased entry.
  Reconcile the published release receipts with parent AC-1 in the issue
  once the authorized fleet comparison is available.

## Execution Notes

Keep probe-contract hashed sources `seat_jail_qualification.py`,
`seat_isolation_probe.py`, `sandbox_egress.py`, `seat_egress_proxy.py`,
`seat_profile_grok.py`, `seat_isolation_boundary.py` and `falsifier.py` out
of the diff. Keep the agy validator closure pin d085e615. Do not widen
`_is_harness_code` or `_HARNESS_DETAIL_CODES`.

## Acceptance Criteria

- [ ] EC-JAILCORE-4 — Supply `seat_smoke.v1` receipts for parent AC-1. On equivalent releases
  in the authorized operator window, use the same host, account and boundary.
  Check matching pass key and evidence digests and unchanged pass and
  evidence mtimes, with reuse on the later invocation. Falsifier: the
  equivalent release reports fresh qualification or changes either artifact.
- [ ] EC-JAILCORE-1, EC-JAILCORE-2, EC-JAILCORE-3, EC-JAILCORE-5, EC-JAILCORE-6 — Apply the affected regression checks by reference to the
  `detailed-2622-seat-preflight-provider-compatibility-20261211.md` plan.
  Falsifier: an applicable parent control passes.
- [ ] `test_seat_smoke.py` asserts counts of one on success, zero review
  starts on admission refusal, and two only for successful explicit repeat.
  Falsifier: any alternate route, extra request or provider text appears.

## Verification

After checking host headroom, run the plan validator and affected fixture
files serially, each under `timeout 300`. Implementation checks include
`test_seat_smoke.py`, `test_seat_isolation_boundary.py`, `test_seat_route.py`,
`test_agy_qci.py`, and `test_seat_reference_inventory.py` with pytest
`-n 0 -p no:cacheprovider`. Use hosted CI for broader checks and Gate A for
the installed command and packaged bundle. This plan PR runs no live vendors.
Release acceptance records are collected separately by authorized fleet
operators under parent AC-1.

## Spec Closeout Plan

- decision: no_spec_delta
- spec_delta_closeout.v1 uses metadata_only evidence.
- target surfaces: capabilities card and parent AC-1 evidence.
- evidence paths: CLI fixture results, hosted installed-command check, and
  metadata-only fleet receipts linked from Consiliency/agent-harness#2622.
