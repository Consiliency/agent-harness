---
phase_loop_plan_version: 1
phase: LANEHANDOFF
roadmap: .consiliency/plans/artifacts/laneexec-admission-handoff-v1.md
roadmap_sha256: cddc775a8243792ff0aab1b039f617159dca564db00605a59654d6393e63bdb4
automation:
  suite_command: [timeout, '300', python3.12, -m, pytest, -o, 'addopts=', -p, 'no:cacheprovider', -q, phase-loop-runtime/tests/test_laneexec_admission_handoff.py]
---
# Detailed plan for authoritative LANEEXEC admission and worker-result handoff

## Task

Resolve the producer decision in Consiliency/agent-harness#2148. Recommend a new
v13 phase, **LANEHANDOFF**, with **Jenner Torrence (ViperJuice)** as accountable
runtime owner. The work spans the CLOSEOUT producer, the LaneExec consumer
and the handover to ACTIVATE. One phase can own the integrated proof while
preserving the historical receipts. The [frozen design](artifacts/laneexec-admission-handoff-v1.md)
anchors this proposal and its verification obligations.

## Research summary

`lane_launch.place_lane` pins the executor and routes Pi through the toolkit
shim. The placement and launch CLIs share the lifecycle and one durable exec
claim. The v2 envelope binds configuration, template, executable chain,
transport and egress, and disallows fallback after admission. The isolated
helper and `supervised_worker_cli` enter the existing binding; the JOURNAL
append returns an acknowledged terminal head. SL-9 supplies the OpenShell
lifecycle and return gates. Artifact §2 links each construction point.

The sealed LANEEXEC receipt leaves the authoritative positives of
`EC-LANEEXEC-1` and `EC-LANEEXEC-2` pending. This phase supplies the missing
producer proof. ACTIVATE supplies its own live evidence. Consiliency/agent-harness#2553
continues to refuse governed Pi before reserve and to pin any allowed governed
launch to its selected executor.

## Changes

### Admission and execution

- Extend `launch_exec.py` and the private supervisor handoff to carry the exact
  captured placement config and registered template, including their v2
  bindings and the reviewed worker projection. Reuse registered expansion,
  qualification, snapshot/seed staging and process identity checks.
- Wire `launch_admission.evaluate` and `supervised_worker_cli._launch_v2` to the
  same reviewed adapter through the managed binding. Verify both source
  digests at each admission and at consumption through the existing capture
  and recheck path. Launch the admitted argv and executable only.
- Reuse the authenticated coordinator transport and the SL-9 generation and
  cleanup protocol. Qualify the LaneExec adapter through the normal
  `launch_cli` / `build_launch_service` path under the existing readiness and
  activation gates.

### Result and return

- Make the supervised worker publish a bounded private handoff after the
  real terminal acknowledgement. Reuse the sealed worker evidence and
  JOURNAL `ResultBinding` to bind the payload, then attach the terminal
  sequence and head as specified in artifact §4.
- Verify the handoff through the supervisor and `launch_openshell.run_staged`
  before disposition and return. Reuse the return caps, withholding, status
  mapping and positive teardown barriers. Preserve the original worker
  termination, invocation count and proposal metadata.
- Keep Pi on the toolkit writer link and `result_kind=none`. Test the exact
  toolkit proposal and its JOURNAL binding separately from the
  `implementation/patch` ReturnDescriptor. Keep the release/reap and
  governed-executor boundaries in those tests.

## Documentation impact

Record a new metadata-only producer receipt at
`plans/evidence/placement/LANEHANDOFF.md`, referencing
`EC-LANEEXEC-1` and `EC-LANEEXEC-2`. Update the existing placement launch
service and supervised worker contracts for the private interface and add
the implementation's Unreleased changelog entry. The canonical v13 roadmap
and phase registration follow the ownership decision. Preserve the existing
LANEEXEC receipt and its seal in `historical_receipts.py`.

## Dependencies & order

1. Confirm the proposed owner and register the phase. Use the frozen
   LANEEXEC/CLOSEOUT inputs and land independent plan review before execution.
2. Write the path-entered proofs and refusal cases. Implement admission, then
   acknowledge and carry the real result through both consumers. Resolve
   pinned Pi shim compatibility in the hermetic chain.
3. Produce the offline receipt and independently review the implementation.
   After merge and readiness verification, hand the scoped canary to ACTIVATE.

## Verification

Run the new suite through real entry points with fake external effects and
the path-entered mutations in artifact §5. Run targeted regressions serially,
clearing inherited pytest options and using an absolute runtime source/test
`PYTHONPATH`. Check host headroom first. The implementation commands use an
existing local runtime test environment with dependencies installed.

```sh
export PYTHONPATH="$PWD/phase-loop-runtime/src:$PWD/phase-loop-runtime/tests"
export PYTEST_ADDOPTS=
timeout 300 python3.12 -m pytest -o addopts= -p no:cacheprovider -q phase-loop-runtime/tests/test_laneexec_admission_handoff.py
timeout 300 python3.12 -m pytest -o addopts= -p no:cacheprovider -q phase-loop-runtime/tests/test_launch_admission.py phase-loop-runtime/tests/test_supervised_worker_cli.py phase-loop-runtime/tests/test_launch_openshell.py phase-loop-runtime/tests/test_launch_return.py
timeout 300 python3.12 -m pytest -o addopts= -p no:cacheprovider -q phase-loop-runtime/tests/test_activate_readiness.py phase-loop-runtime/tests/test_activate_generic_probes.py phase-loop-runtime/tests/test_activate_canary.py phase-loop-runtime/tests/test_activate_receipt.py phase-loop-runtime/tests/test_laneexec_receipt.py
```

This planning PR runs only document validation under `timeout 300`.
The planning and hermetic implementation verification use no live host or
provider and dispatch neither CI nor Gate A.

## Acceptance Criteria

- [ ] EC-LANEHANDOFF-1 — `test_laneexec_admission_handoff.py` exercises both
  admissions and consumption with a path-entered successful bound launch.
  Falsifier: a changed config, template, policy projection or executable
  identity reaches worker execution, or a governed Pi request reaches reserve.
- [ ] EC-LANEHANDOFF-2 — `test_laneexec_admission_handoff.py` observes the
  acknowledged JOURNAL terminal through the real worker and return paths,
  with matching bounded bytes in both writer-route positive controls.
  Falsifier: missing acknowledgement, missing/pruned/corrupt result evidence
  or a different attempt yields a patch, or same-request replay launches a
  second worker. `test_activate_canary.py` and `test_activate_receipt.py`
  exercise the offline activation boundary.

## Context

This detailed plan proposes a phase using the frozen design as its validator
anchor. The v13 roadmap defines the upstream goal IDs. The implementation
receipt records the affected positives and ACTIVATE consumes the current
receipt alongside its existing readiness gates.

## Interface Freeze Gates

Consume the frozen v2 envelope, PLACECLI and LANEEXEC wire contracts, the
existing JOURNAL result binding and the qualified toolkit pins. Produce the
reviewed private admission projection and versioned result handoff in
artifact §§3–4, plus the new producer receipt. A toolkit compatibility
change, if required by the hermetic proof, needs reviewed ownership and
manifest/image repinning before the canary.

## Lane Index & Dependencies

SL-1 — Admission and result integration
  Depends on: (none)
  Blocks: SL-2
  Parallel-safe: no

SL-2 — Documentation and producer receipt
  Depends on: SL-1
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-1 — Admission and result integration

- **Scope**: Implement and verify the two private boundaries through the
  normal lane, placement, worker and OpenShell construction paths in artifact
  §§2–5. ACTIVATE owns §6.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/launch_exec.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_admission.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_cli.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_service.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_supervisor.py`, `phase-loop-runtime/src/phase_loop_runtime/supervised_launch_binding.py`, `phase-loop-runtime/src/phase_loop_runtime/supervised_capture_v2.py`, `phase-loop-runtime/src/phase_loop_runtime/supervised_worker_cli.py`, `phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/patch_return.py`, `phase-loop-runtime/src/phase_loop_runtime/openshell_backend.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_return.py`, `phase-loop-runtime/tests/test_laneexec_admission_handoff.py`, `phase-loop-runtime/tests/test_launch_admission.py`, `phase-loop-runtime/tests/test_launch_cli.py`, `phase-loop-runtime/tests/test_launch_service.py`, `phase-loop-runtime/tests/test_supervised_launch_binding.py`, `phase-loop-runtime/tests/test_supervised_capture_v2.py`, `phase-loop-runtime/tests/test_supervised_worker_cli.py`, `phase-loop-runtime/tests/test_openshell_backend.py`, `phase-loop-runtime/tests/test_launch_openshell.py`, `phase-loop-runtime/tests/test_launch_return.py`
- **Interfaces consumed**: `place_lane` (pre-existing), PLACECLI lifecycle (pre-existing), admitted launch envelope v2 (pre-existing), `consume_admission` (pre-existing), JOURNAL `ResultBinding` (pre-existing), `run_staged` (pre-existing), `ReturnPolicy` (pre-existing)
- **Interfaces provided**: reviewed admission adapter, bounded worker-result handoff, hermetic proof results

| Task | Type | Deliverable |
| --- | --- | --- |
| V1 | test | Real-chain positives and staged refusal cases in artifact §5 |
| I1 | impl | Captured commitments, reviewed worker projection and private acknowledged return |
| V2 | verify | Serial results, mutation controls and frozen receipt checks |

### SL-2 — Documentation and producer receipt

- **Scope**: Update the contracts and reconcile the producer receipt with the commit actually tested and the observed hermetic outcomes.
- **Owned files**: `docs/placement-launch-service.md`, `docs/supervised-worker-contracts.md`, `plans/evidence/placement/LANEHANDOFF.md`, `CHANGELOG.md`
- **Interfaces consumed**: hermetic proof results
- **Interfaces provided**: metadata-only LANEHANDOFF producer receipt

| Task | Type | Deliverable |
| --- | --- | --- |
| D1 | docs | Runtime contracts, Unreleased entry and producer receipt |

## Execution Notes

The owner pre-authorized one autonomous Pi lane on `ai` after the producer
work is built, reviewed and merged. Artifact §6 defines what to collect for
`EC-ACTIVATE-3` and `EC-ACTIVATE-6` (Consiliency/agent-harness#2104), including
same-sandbox zero-egress probes and independently confirmed release. This
plan performs no live effects. Shipped routes stay disabled. Cloud
sandboxes, including E2B, are deferred until `ai` offload works.

## Spec Closeout Plan

- decision: canonical_spec_update
- `spec_delta_closeout.v1` target surfaces are the worker and placement
  contracts. The evidence paths are the new producer receipt and serial
  proof results. The `metadata_only` posture applies to the receipt.
  ACTIVATE records live evidence under its own plan.
