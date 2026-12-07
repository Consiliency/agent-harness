---
phase_loop_plan_version: 1
phase: EXPHOST
roadmap: .consiliency/plans/artifacts/experiment-host-capability-v1.md
roadmap_sha256: 09c46ac29e2901f14f958e3c23359d85ed626db5b12ed1c62a37304b9cbe37f4
---
# Detailed plan for the experiment host capability

## Task

Let a host run a consumer-declared comparison under host-owned limits and return
a verifiable acceptance record. JEV Drill is the first consumer. The owner
authorized planning and review on 2026-12-07. A separate owner decision is
required before implementation or release.

## Context

The [frozen design](artifacts/experiment-host-capability-v1.md) is the scope,
interface and goal source for this standalone plan. It pins the consumer's
evidence and names the jail, caps, retention, release evidence and signing
mechanisms on the planning base. The eight consumer schema digests were checked
against the pinned bytes. JEV Drill supplies lifecycle commands and replay
vectors. First adoption requires its future comparison command and verification
bridge.

## Interface Freeze Gates

- **IF-0-EXPHOST-1** freezes the enrolled command declaration, strict
  transport, exit map, record schema and signed bytes from artifact §§2 and 5.
  The existing consumer v1 interpretation remains binding.
- **IF-0-EXPHOST-2** freezes offline launch, realized-profile evidence,
  host budget and process-tree cleanup from artifact §3. Require a qualified
  offline Linux host for acceptance.
- **IF-0-EXPHOST-3** freezes the experiment identity, lifecycle, retention
  and replay rules from artifact §4. Resolve the key custody, replay and
  evidence handling decisions before enabling registration.

## Lane Index & Dependencies

SL-1 — Command contract and signed record
  Depends on: (none)
  Blocks: SL-2, SL-3, SL-4
  Parallel-safe: no

SL-2 — Offline launch and resource enforcement
  Depends on: SL-1
  Blocks: SL-3, SL-4
  Parallel-safe: no

SL-3 — Run lifecycle and host CLI
  Depends on: SL-1, SL-2
  Blocks: SL-4
  Parallel-safe: no

SL-4 — Consumer conformance and documentation
  Depends on: SL-1, SL-2, SL-3
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-1 — Command contract and signed record

- **Scope**: Contract intake, schema byte pins, envelope and signed record. Use the signing primitives and custody decision in artifact §5.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/comparison_contract.py`, `phase-loop-runtime/src/phase_loop_runtime/comparison_receipt.py`, `phase-loop-runtime/src/phase_loop_runtime/schemas/comparison_command.v1.json`, `phase-loop-runtime/src/phase_loop_runtime/schemas/comparison_host_result.v1.json`, `phase-loop-runtime/src/phase_loop_runtime/schemas/experiment_host_acceptance.v1.json`, `phase-loop-runtime/tests/test_comparison_contract.py`
- **Interfaces consumed**: `seat_qualification_receipt` (pre-existing).
- **Interfaces provided**: `comparison_command.v1`, `comparison_host_result.v1`, `experiment_host_acceptance.v1`.

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| C1 | test | (none) | Pin drift, invalid exit/body pairs, tampering, wrong trust and valid signature controls |
| C2 | impl | C1 | Intake, strict outcome validation, receipt encoding and signer boundary |

### SL-2 — Offline launch and resource enforcement

- **Scope**: Offline registered profile, deadline propagation, effective caps and tree cleanup. Run the same backend for each enrolled consumer on a qualified host.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/comparison_launch.py`, `phase-loop-runtime/src/phase_loop_runtime/seat_jail.py`, `phase-loop-runtime/src/phase_loop_runtime/seat_profiles.py`, `phase-loop-runtime/src/phase_loop_runtime/seat_resource_caps.py`, `phase-loop-runtime/tests/test_comparison_launch.py`, `phase-loop-runtime/tests/test_seat_jail.py`, `phase-loop-runtime/tests/test_seat_profiles.py`, `phase-loop-runtime/tests/test_seat_resource_caps.py`
- **Interfaces consumed**: `comparison_command.v1`.
- **Interfaces provided**: `comparison_launch`.

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| L1 | test | (none) | Offline comparison, cap/profile proof, delayed launch, timeout and descendant cleanup controls |
| L2 | impl | L1 | Wire verified local launch and carry one host deadline through setup and execution |

### SL-3 — Run lifecycle and host CLI

- **Scope**: Local host entry point, scoped identity, fenced state, receipt publication and retention. Keep operator enrollment explicit.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/cli.py`, `phase-loop-runtime/src/phase_loop_runtime/comparison_host.py`, `phase-loop-runtime/src/phase_loop_runtime/output_retention.py`, `phase-loop-runtime/tests/test_comparison_host.py`, `phase-loop-runtime/tests/test_output_retention.py`
- **Interfaces consumed**: `comparison_command.v1`, `comparison_host_result.v1`, `experiment_host_acceptance.v1`, `comparison_launch`.
- **Interfaces provided**: `phase-loop comparison`.

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| H1 | test | (none) | Duplicate, conflict, lost acknowledgment, restart, cancel/delete race, held and expired cases |
| H2 | impl | H1 | Local command, durable state transitions, original-receipt replay and checked retirement |

### SL-4 — Consumer conformance and documentation

- **Scope**: Prove pinned wire behavior and a second consumer. Document operation, evidence verification and first-consumer prerequisites.
- **Owned files**: `phase-loop-runtime/tests/test_comparison_consumers.py`, `docs/phase-loop/experiment-host-capability.md`
- **Interfaces consumed**: `comparison_command.v1`, `comparison_host_result.v1`, `experiment_host_acceptance.v1`, `comparison_launch`, `phase-loop comparison`.
- **Interfaces provided**: (none).

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| D1 | test | (none) | Pinned consumer replay and vectors plus local compiler comparison fixture |
| D2 | docs | D1 | Operator instructions, conformance matrix and consumer handoff |

## Execution Notes

The future build would freeze interfaces with the owners, prove contract and
receipt behavior, qualify offline execution, then exercise the lifecycle and
consumer wiring. Conformance on the pinned consumer release may proceed once
the generic boundary exists. Adoption waits for the consumer and deployment
prerequisites in the artifact. jevdrill#279 is context for the consumer's
EXPERIMENT verdict. The host capability has an independent acceptance path.

The owner must choose signer custody and trust lifecycle, replay marker
lifetime and compatibility, output and receipt retention including holds and
delete treatment, and consumer evidence copying or later ingestion. Review
the deadline across startup and signing, crash recovery, cancel versus
publication and expiry versus retry. Keep source and operational evidence
suitable for the public repository.

## Acceptance Criteria

- [ ] EC-EXPHOST-1 — `test_comparison_contract.py` uses the pinned raw files and an altered schema byte. Falsifier: hash parsed schema instead of raw bytes, or treat exit 0 as completion, and the corresponding control fails.
- [ ] EC-EXPHOST-2 — `test_comparison_launch.py` checks the wall deadline and actual offline tree proof. Falsifier: reset the deadline during launch or allow an accepted result with descendants still running, and the corresponding control fails.
- [ ] EC-EXPHOST-3 — `test_comparison_contract.py` verifies one valid record and rejects changes to each signed binding and untrusted key. Falsifier: omit any required binding or allow an untrusted key, and the corresponding verification assertion fails.
- [ ] EC-EXPHOST-4 — `test_comparison_host.py` covers equal and changed submits, concurrent cancel/completion, lost replies, process restart, deletion with live writers and retries after expiry. Falsifier: remove the durable reservation or release the replay marker with the output, and the one-dispatch assertion fails.
- [ ] EC-EXPHOST-5 — `test_comparison_consumers.py` runs the replay stand-in against pinned vectors and executes a second offline consumer. Falsifier: promote a replayed proposal to execution acceptance, alter the v1 flag handling or require consumer-specific runtime dispatch, and conformance fails.

## Verification

Planning review runs the repo validator under `timeout 300`, checks the artifact
SHA-256 against frontmatter, and runs `git diff --check`. Future implementation
runs these targeted commands serially with shared-host headroom and explicit
zero pytest workers. Supply checked consumer inputs from a read-only checkout
or fixture archive. Keep network and live providers out of the tests.

```sh
timeout 300 python -m pytest -n 0 -p no:cacheprovider -q phase-loop-runtime/tests/test_comparison_contract.py
timeout 300 python -m pytest -n 0 -p no:cacheprovider -q phase-loop-runtime/tests/test_comparison_launch.py
timeout 300 python -m pytest -n 0 -p no:cacheprovider -q phase-loop-runtime/tests/test_comparison_host.py
timeout 300 python -m pytest -n 0 -p no:cacheprovider -q phase-loop-runtime/tests/test_comparison_consumers.py
```

Use the runtime test environment with an absolute checkout `PYTHONPATH`.
Run the affected existing jail, caps and retention tests as targeted regressions
under the same limits. A synthetic closed-stack test proves actual execution on
a qualified offline host. Fake-clock and signer tests cover deadline and trust
branches. The replay stand-in covers its three stored pairs and refusal cases.
Use synthetic responses or the pinned installed offline CLI to cover exit 3,
exit 4 and post-commit reconciliation. Check the accepted
`comparison-harness-assisted-proposed`, accepted
`comparison-internal-accepted` and refused
`comparison-harness-assisted-accepted` vectors. No CI or Gate A dispatch is
part of this planning delivery.

## Spec Closeout Plan

- decision: canonical_spec_update
- The `spec_delta_closeout.v1` target surfaces are the operator and consumer
  contracts documented in `docs/phase-loop/experiment-host-capability.md`.
  The evidence paths are the comparison contract, launch, lifecycle and
  consumer test files above.
  Redaction posture is `metadata_only`. This planning delivery adds only
  the detailed plan and frozen design.
- The no-doc-change decision for README, CHANGELOG and release notes applies
  to this standalone capability plan. The dedicated guide carries operator
  usage and versioned contract details. A release has separate scope and
  authority.
