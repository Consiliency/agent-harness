---
phase_loop_plan_version: 1
phase: EXPHOST
roadmap: .consiliency/plans/artifacts/experiment-host-capability-v1.md
roadmap_sha256: d7708b00040dc74011d2a86e524228a82475741182b3bc9e84d27b263db65fe5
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
  Blocks: SL-3, SL-4
  Parallel-safe: yes

SL-2 — Offline launch and resource enforcement
  Depends on: (none)
  Blocks: SL-3, SL-4
  Parallel-safe: yes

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
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/comparison_contract.py`, `phase-loop-runtime/src/phase_loop_runtime/comparison_receipt.py`, `phase-loop-runtime/src/phase_loop_runtime/schemas/comparison_command.v1.schema.json`, `phase-loop-runtime/src/phase_loop_runtime/schemas/comparison_host_result.v1.schema.json`, `phase-loop-runtime/src/phase_loop_runtime/schemas/comparison_host_receipt.v1.schema.json`, `phase-loop-runtime/tests/test_comparison_contract.py`
- **Interfaces consumed**: `seat_qualification_receipt` (pre-existing).
- **Interfaces provided**: `comparison_command.v1`, `comparison_host_result.v1`, `comparison_host_receipt.v1`.

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| C1 | test | (none) | Pin drift, invalid exit/body pairs, tampering, wrong trust and valid signature controls |
| C2 | impl | C1 | Intake, strict outcome validation, receipt encoding and signer boundary |

### SL-2 — Offline launch and resource enforcement

- **Scope**: Launch the host-owned offline profile from validated argv and limits using the §3 contract. Run the same backend for each enrolled consumer on a qualified host. Limit edits to `seat_resource_caps.py` to an optional caller deadline. Keep comparison profiles outside the review-seat registry.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/comparison_launch.py`, `phase-loop-runtime/src/phase_loop_runtime/seat_resource_caps.py`, `phase-loop-runtime/tests/test_comparison_launch.py`, `phase-loop-runtime/tests/test_seat_resource_caps.py`
- **Interfaces consumed**: `capped_popen`, `provider_tree_proof` (pre-existing).
- **Interfaces provided**: `comparison_launch`.

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| L1 | test | (none) | Offline comparison, cap/profile proof, delayed launch, timeout and descendant cleanup controls |
| L2 | impl | L1 | Wire verified local launch and carry one host deadline through setup and execution |

### SL-3 — Run lifecycle and host CLI

- **Scope**: Local host entry point, scoped identity, fenced state, receipt publication and retention. Keep operator enrollment explicit. `comparison_host.py` provides `register_parser` and `cli_main` using the `output_retention` pattern. Limit the `cli.py` edit to registration and dispatch.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/cli.py`, `phase-loop-runtime/src/phase_loop_runtime/comparison_host.py`, `phase-loop-runtime/src/phase_loop_runtime/output_retention.py`, `phase-loop-runtime/tests/test_comparison_host.py`, `phase-loop-runtime/tests/test_output_retention.py`
- **Interfaces consumed**: `comparison_command.v1`, `comparison_host_result.v1`, `comparison_host_receipt.v1`, `comparison_launch`.
- **Interfaces provided**: `phase-loop comparison`.

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| H1 | test | (none) | Duplicate, conflict, lost acknowledgment, restart, cancel/delete race, held and expired cases |
| H2 | impl | H1 | Local command, durable state transitions, original-receipt replay and checked retirement |

### SL-4 — Consumer conformance and documentation

- **Scope**: Prove pinned wire behavior and a second consumer. Extend the existing installed-test collection rule to recognize an experiment fixture that uses `jevdrill_install.resolve_install`. Document operation, evidence verification and first-consumer prerequisites.
- **Owned files**: `phase-loop-runtime/tests/test_comparison_consumers.py`, `phase-loop-runtime/tests/conftest.py`, `phase-loop-runtime/tests/test_jevdrill_selection.py`, `phase-loop-runtime/tests/fixtures/jevdrill/experiment/**`, `phase-loop-runtime/tests/fixtures/comparison/**`, `docs/phase-loop/experiment-host-capability.md`, `CHANGELOG.md`
- **Interfaces consumed**: `comparison_command.v1`, `comparison_host_result.v1`, `comparison_host_receipt.v1`, `comparison_launch`, `phase-loop comparison`.
- **Interfaces provided**: (none).

| Task ID | Type | Depends on | Deliverable |
| --- | --- | --- | --- |
| D1 | test | SL-1 | Vendored schema digests and in-process vectors |
| D2 | test | D1, SL-2, SL-3 | Marker-gated replay and installed CLI cases, plus local compiler comparison |
| D3 | docs | D2 | Operator instructions, conformance matrix, consumer handoff and Unreleased entry |

## Execution Notes

After IF-0-EXPHOST-1 and IF-0-EXPHOST-2, SL-1 and SL-2 can run in parallel.
SL-3 wires the two interfaces together. The vector checks rely only on
SL-1's contract. Adoption waits for the consumer and deployment
prerequisites in the artifact. jevdrill#279 is context for the consumer's
EXPERIMENT verdict. The host capability has an independent acceptance path.

The owner has seven decisions to resolve before implementation.

- Signer custody and trust lifecycle.
- Replay marker lifetime for consumers that support admission windows. The
  pinned JEV Drill ids require enduring markers.
- Output and receipt retention, including holds and authorized deletion.
- Consumer evidence copying or later receipt ingestion.
- First-implementation scope of Linux-only, local-only and offline-only, with
  no provider or credential path. Provider-side generation stays with the
  consumer.
- Fresh per-run or stable per-profile `isolation_ref` granularity against
  JEV Drill's preapproved `allowed_isolation_refs`.
- Marker and receipt handling on consumer opt-out or deletion. A reused id
  is refused after deletion or an opt-out sent as deletion.

Review the deadline across startup and signing, crash recovery, cancel versus
publication and expiry versus retry.

## Acceptance Criteria

- [ ] EC-EXPHOST-1 — `test_comparison_contract.py` checks raw schema pins with a synthetic manifest and one altered schema byte. `test_comparison_consumers.py` checks the vendored consumer bytes and write dispositions. Falsified by hashing only the parsed schema, treating exit 0 as completion or omitting reconciliation of exit 4.
- [ ] EC-EXPHOST-2 — `test_comparison_launch.py` checks the wall deadline and provides unskipped `real_seat_caps` evidence on a named qualified host. Falsifier: reset the deadline during launch or report verified completion with descendants still running, and the corresponding control fails.
- [ ] EC-EXPHOST-3 — `test_comparison_contract.py` verifies one valid receipt and rejects changes to each signed binding and untrusted key. Falsified by accepting an otherwise correctly signed receipt with a mismatched `run_id`/`isolation_ref` pair, profile or caps digest outside the enrolled set, or algorithm or namespace chosen by the receipt outside signer enrolment.
- [ ] EC-EXPHOST-4 — `test_comparison_host.py` covers equal and changed submits, concurrent cancel/completion, lost replies, process restart, deletion with live writers and retries after expiry. Falsifier: remove the durable reservation or release the replay marker with the output, and the one-dispatch assertion fails.
- [ ] EC-EXPHOST-5 — `test_comparison_consumers.py` runs the gated replay and installed CLI checks and executes a second offline consumer. It checks that the guarantees returned by `prepare` equal those bound by the verified completion receipt. Falsified by treating proposal replay as execution evidence, reading, setting, rewriting or mapping `host_accepted`, requiring consumer-specific runtime dispatch, or changing the guarantee set.

## Verification

Planning review runs the repo validator under `timeout 300`, checks the artifact
SHA-256 against frontmatter, and runs `git diff --check`. Future implementation
runs these targeted commands serially without `-n` after checking shared-host
headroom. Vendor pinned inputs under
`phase-loop-runtime/tests/fixtures/jevdrill/experiment/`. Tests verify the
artifact §1 SHA-256 pins before use and fail on mismatch. Keep network and live
providers out of the tests.

```sh
timeout 300 python -m pytest -p no:cacheprovider -q phase-loop-runtime/tests/test_comparison_contract.py
timeout 300 python -m pytest -p no:cacheprovider -q -m 'not real_seat_caps' phase-loop-runtime/tests/test_comparison_launch.py
timeout 300 python -m pytest -p no:cacheprovider -q phase-loop-runtime/tests/test_comparison_host.py
timeout 300 python -m pytest -p no:cacheprovider -q -m 'not jevdrill_installed' phase-loop-runtime/tests/test_comparison_consumers.py
```

Use the runtime test environment with an absolute checkout `PYTHONPATH`.
Run targeted jail, caps and retention regressions under the same limits. Include
`test_seat_profiles.py`, `test_grok_seat_profile.py`,
`test_agy_integrity_seat_admission.py`, `test_seats_teamhost_doctor.py` and
`test_seat_jail_qualification_entry.py`. Reproduce the wheel receipt with
`test_release_evidence.py::test_reproduces_all_eight_digests_from_staged_members`.
Check that the seat legs and effective profile digests match their baseline
and that wheel member hashes match actual bytes, including the deadline seam.

Actual-execution cases use the existing `real_seat_caps` marker and require an
explicit qualified-host test configuration. Run them with `-m real_seat_caps`
on a qualified offline host. Closeout cites the host and unskipped cases for
EC-EXPHOST-2. The required suite runs fake-backend cases.

The pinned stand-in and installed CLI need Python ≥ 3.14. Run them only under
the existing `jevdrill_installed` marker, with `JEVDRILL_TEST_PYTHON` or
`JEVDRILL_TEST_CLI` resolving that environment. Launch the stand-in via that
environment's interpreter. The required suite checks schema digests and vectors
in-process. EC-EXPHOST-5 closeout cites an unskipped run with the environment
configured. The stand-in covers its three stored pairs and refusal cases. Use
synthetic responses or the pinned installed offline CLI for exit 3, exit 4
and post-commit reconciliation. Check the accepted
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
- This planning delivery changes no README, CHANGELOG or release notes. The
  implementation adds a CHANGELOG `[Unreleased]` entry for the opt-in
  `phase-loop comparison` command per `CONTRIBUTING.md`. The dedicated guide
  carries operator usage and versioned contract details. A release has
  separate scope and authority.
