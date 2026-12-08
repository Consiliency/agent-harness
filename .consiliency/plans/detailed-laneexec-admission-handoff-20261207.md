---
phase_loop_plan_version: 1
phase: LANEHANDOFF
roadmap: .consiliency/plans/artifacts/laneexec-admission-handoff-v1.md
roadmap_sha256: 8dd30675abf517ae70752a629f41faef7f7c5a5d8f79da254d3155d40edc397e
automation:
  suite_command: [timeout, '300', uv, run, --frozen, --group, test, --project, phase-loop-runtime, python, -m, pytest, -o, 'addopts=', -p, 'no:cacheprovider', -q, phase-loop-runtime/tests/test_laneexec_admission_handoff.py]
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
  cleanup protocol. Qualify the reviewed admission adapter through the normal
  `launch_cli` / `build_launch_service` path under the existing readiness and
  activation gates. Jenner Torrence owns the production
  `openshell_laneexec.v1` coordinator adapter and the matching EXT-OPENSH
  alignment in SL-1 (artifact §7).

### Result and return

- Make the supervised worker publish a bounded private handoff after the
  real terminal acknowledgement. Reuse the sealed worker evidence and
  JOURNAL `ResultBinding` to bind the payload, then attach the terminal
  sequence and head as specified in artifact §4.
- Verify the handoff through the supervisor and `launch_openshell.run_staged`
  before disposition and return. Reuse the return caps, withholding, status
  mapping and positive teardown barriers. Preserve the original worker
  termination, invocation count and proposal metadata.
- Keep Pi on the toolkit writer link and `result_kind=none`. The publisher
  computes the commitment from the held proposal. ACTIVATE compares it
  with the exact toolkit proposal after the run through the service-side
  bounded JOURNAL reader. Exercise this and the `implementation/patch`
  ReturnDescriptor, including release/reap and the governed boundary.

## Documentation impact

Record a new metadata-only producer receipt at
`plans/evidence/placement/LANEHANDOFF.md`, referencing
`EC-LANEEXEC-1` and `EC-LANEEXEC-2`. Update the existing placement launch
service and supervised worker contracts for the private interface and add
the implementation's Unreleased changelog entry. The canonical v13 roadmap
and phase registration follow the ownership decision. Preserve all sealed
receipts in `historical_receipts.py` (SCHEMA, ENVELOPE, JOURNAL, WORKER,
LANEEXEC). Existing producer test nodes in the owned test files are
additive-only. Renaming or removing one needs a `RETIRED_NODES` entry and a
plan amendment because no lane owns the retirement list.

## Dependencies & order

1. Confirm the proposed owner and register the phase. Use the frozen
   LANEEXEC/CLOSEOUT inputs and land independent plan review before execution.
2. Write the path-entered proofs and refusal cases. Implement admission, then
   acknowledge and carry the real result through both consumers. Resolve
   pinned Pi shim compatibility in the hermetic chain.
3. Produce the offline receipt and independently review the implementation.
   After merge, readiness verification and ACTIVATE's SL-2 verifier amendment,
   hand the scoped canary to ACTIVATE.

`launch_exec.py`, `launch_service.py`, `openshell_backend.py`,
`launch_openshell.py`, `docs/placement-launch-service.md`, `CHANGELOG.md`
and their owned tests are ACTIVATE single-writer files. LANEHANDOFF holds
them exclusively from dispatch until merge. ACTIVATE SL-1.3, SL-2.3 and
SL-3 live work starts from a base that includes the LANEHANDOFF merge.
The roadmap amendment records this ownership transfer and the live-only
dependency.

## Verification

Run the new suite through real entry points with fake external effects and
the path-entered mutations in artifact §5. Run targeted regressions serially,
clearing inherited pytest options and using an absolute runtime source/test
`PYTHONPATH`. Check host headroom first. Use the locally pre-provisioned
locked runtime environment. The Pi writer positive needs Node and a read-only
archive of the pinned toolkit source (`LANEEXEC_TEST_TOOLKIT_CHECKOUT`).
Require those inputs for the positive. A skip counts as unexecuted, so the
producer receipt must show zero skips for that node.

```sh
export PYTHONPATH="$PWD/phase-loop-runtime/src:$PWD/phase-loop-runtime/tests"
export PYTEST_ADDOPTS=
export UV_OFFLINE=1
timeout 300 uv run --frozen --group test --project phase-loop-runtime python -m pytest -o addopts= -p no:cacheprovider -q phase-loop-runtime/tests/test_laneexec_admission_handoff.py
timeout 300 uv run --frozen --group test --project phase-loop-runtime python -m pytest -o addopts= -p no:cacheprovider -q phase-loop-runtime/tests/test_launch_admission.py phase-loop-runtime/tests/test_supervised_worker_cli.py phase-loop-runtime/tests/test_launch_openshell.py phase-loop-runtime/tests/test_launch_return.py phase-loop-runtime/tests/test_openshell_channel.py phase-loop-runtime/tests/test_openshell_transport.py
timeout 300 uv run --frozen --group test --project phase-loop-runtime python -m pytest -o addopts= -p no:cacheprovider -q phase-loop-runtime/tests/test_activate_readiness.py phase-loop-runtime/tests/test_activate_generic_probes.py phase-loop-runtime/tests/test_activate_canary.py phase-loop-runtime/tests/test_activate_receipt.py phase-loop-runtime/tests/test_laneexec_receipt.py phase-loop-runtime/tests/test_supervised_worker_receipt.py phase-loop-runtime/tests/test_run_status_receipt.py phase-loop-runtime/tests/test_supervised_launch_receipt.py phase-loop-runtime/tests/test_supervised_contracts_receipt.py phase-loop-runtime/tests/test_lanehandoff_receipt.py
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
  or a workload-forged or cross-attempt handoff yields a patch, or
  same-request replay launches a second worker.
  `test_activate_canary.py` and `test_activate_receipt.py`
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
  §§2–5. Jenner Torrence owns the production coordinator adapter, including
  the additive v1 result capability, and the matching EXT-OPENSH alignment
  in ViperJuice/ai-stack (§7). Keep admission and result integration in
  one lane because both change `supervised_worker_cli.py`. ACTIVATE owns §6.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/launch_exec.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_admission.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_cli.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_service.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_supervisor.py`, `phase-loop-runtime/src/phase_loop_runtime/supervised_launch_binding.py`, `phase-loop-runtime/src/phase_loop_runtime/supervised_capture_v2.py`, `phase-loop-runtime/src/phase_loop_runtime/supervised_worker_cli.py`, `phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/patch_return.py`, `phase-loop-runtime/src/phase_loop_runtime/openshell_backend.py`, `phase-loop-runtime/src/phase_loop_runtime/openshell_channel.py`, `phase-loop-runtime/src/phase_loop_runtime/openshell_transport.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_return.py`, `phase-loop-runtime/tests/test_laneexec_admission_handoff.py`, `phase-loop-runtime/tests/test_launch_admission.py`, `phase-loop-runtime/tests/test_launch_cli.py`, `phase-loop-runtime/tests/test_launch_service.py`, `phase-loop-runtime/tests/test_supervised_launch_binding.py`, `phase-loop-runtime/tests/test_supervised_capture_v2.py`, `phase-loop-runtime/tests/test_supervised_worker_cli.py`, `phase-loop-runtime/tests/test_openshell_backend.py`, `phase-loop-runtime/tests/test_openshell_channel.py`, `phase-loop-runtime/tests/test_openshell_transport.py`, `phase-loop-runtime/tests/test_launch_openshell.py`, `phase-loop-runtime/tests/test_launch_return.py`
- **Interfaces consumed**: `place_lane` (pre-existing), PLACECLI lifecycle (pre-existing), admitted launch envelope v2 (pre-existing), `consume_admission` (pre-existing), JOURNAL `ResultBinding` (pre-existing), `run_staged` (pre-existing), `ReturnPolicy` (pre-existing)
- **Interfaces provided**: reviewed admission adapter, bounded worker-result handoff, hermetic proof results

| Task | Type | Deliverable |
| --- | --- | --- |
| V1 | test | Real-chain positives and staged refusal cases in artifact §5 |
| I1 | impl | Captured commitments, reviewed worker projection and private acknowledged return |
| I2 | impl | Production coordinator adapter and aligned EXT-OPENSH bounded-result capability |
| V2 | verify | Serial results, mutation controls and frozen receipt checks |

### SL-2 — Documentation and producer receipt

- **Scope**: Update the contracts and reconcile the producer receipt with the commit actually tested and the observed hermetic outcomes.
- **Owned files**: `docs/placement-launch-service.md`, `docs/supervised-worker-contracts.md`, `plans/evidence/placement/LANEHANDOFF.md`, `phase-loop-runtime/tests/test_lanehandoff_receipt.py`, `CHANGELOG.md`
- **Interfaces consumed**: hermetic proof results
- **Interfaces provided**: metadata-only LANEHANDOFF producer receipt

| Task | Type | Deliverable |
| --- | --- | --- |
| V3 | test | `test_lanehandoff_receipt.py` verifies synthetic-only authority, live activation false, unchanged shipped defaults and ACTIVATE refusal as live evidence |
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
