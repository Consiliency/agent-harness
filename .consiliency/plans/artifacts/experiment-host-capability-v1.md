# Frozen design for the experiment host capability

This is the interface and acceptance baseline for a standalone detailed plan. The
owner's 2026-12-07 decision authorizes planning and review. Implementation starts
only after the owner reviews the plan and separately authorizes work. This
artifact registers no runner-selected roadmap phase.

## 1. Pinned inputs and existing mechanisms

The agent-harness source references below were checked at
`da3b8f9488febafa8eaa6805c1c8476f86a72f0e`, the `origin/main` planning base.
The consumer inputs are at Consiliency/jevdrill
`87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe`. Use that immutable revision for review
and replay. Adoption of a changed contract requires a reviewed repin.

| Consumer input | Use |
| --- | --- |
| [docs/experiment-host-interfaces.md](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/docs/experiment-host-interfaces.md) | CLI framing, timing, statuses and side effects. SHA-256 `791b9fac6ba1238a267b294118d68b807030fa9d3ba1a1b3a371291eecefd8cd` |
| [docs/experiment-host-acceptance.md](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/docs/experiment-host-acceptance.md) | Owner decision on v1 `host_accepted`. SHA-256 `1e37cde36ec962fba08b6d6644a77bc3881fe4ab3aca0e7c1a98a103254d08c1` |
| [docs/experiment-host-split.md](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/docs/experiment-host-split.md) | Host lifecycle and consumer semantics. SHA-256 `bbcd63864cd4daa77bf3e403d8c54c4ce8486eca17af734f712461242c70ee20` |
| [tests/cli/test_experiment_host_contract.py](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/cli/test_experiment_host_contract.py) | Installed CLI behavior. SHA-256 `a147eb06e69c3ec6c262aeee0fdd482bde35a6d470c54a524e7a8c9e43f657ae` |
| [tests/contracts/experiment-schema-digests.json](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/contracts/experiment-schema-digests.json) | Eight schema byte pins, verified against `schemas/` at this revision. Manifest SHA-256 `ddc49396081468cf955031b10b8f17ffb1ada2b96f84cd4f6f41f7f1f24bfdd4` |
| [tests/contracts/fixtures/experiment.json](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/contracts/fixtures/experiment.json) | Contract vectors. SHA-256 `9c6b0a86e4f1b434d88f546cdbee4e798d9f2c5a8eafe8add4ccc24a233d8a89` |
| [tests/cli/experiment_stand_in.py](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/cli/experiment_stand_in.py) | Wire replay. SHA-256 `099298e8a14fcb6d43d919efe28fdd3c3f0b56ae397f82f40733ab73bbf653be` |

Vendor byte-for-byte copies of these seven inputs and the eight pinned schemas
under `phase-loop-runtime/tests/fixtures/jevdrill/experiment/`, preserving their
upstream relative paths. Check each raw file against the digest above or in the
checked upstream schema manifest before use.

| agent-harness source on main | Reuse |
| --- | --- |
| [seat_jail.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_jail.py), [seat_profiles.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_profiles.py), [seat_route_contract.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_route_contract.py) | Existing review-seat profiles and normalized launch identities define the regression boundary. Keep the comparison profile separate. |
| [review_stage.py](../../../phase-loop-runtime/src/phase_loop_runtime/review_stage.py), [grok_offline_preflight.py](../../../phase-loop-runtime/src/phase_loop_runtime/grok_offline_preflight.py) | `_run_bounded_falsifier_node` supplies the offline bwrap launch precedent. Offline preflight supplies a separate namespace precedent. |
| [seat_resource_caps.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_resource_caps.py), [seat_resource_caps_enter.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_resource_caps_enter.py), [provider_tree_proof.py](../../../phase-loop-runtime/src/phase_loop_runtime/provider_tree_proof.py) | agent-harness#1895. Verify the effective CPU, memory, process and I/O limits before execution using `capped_popen` and its gated child. Use the existing scope witness and bounded collection for the whole process tree. |
| [output_retention.py](../../../phase-loop-runtime/src/phase_loop_runtime/output_retention.py), [sandbox_retention.py](../../../phase-loop-runtime/src/phase_loop_runtime/sandbox_retention.py), [output retention docs](../../../docs/phase-loop/output-retention.md) | Dedicated run directories, active/held/sealed lifecycle, checked retirement and recovery. Reuse scratch ownership markers for ephemeral staging. |
| [release_bundle.py](../../../phase-loop-runtime/scripts/release_bundle.py), [seat_profile_receipt.py](../../../phase-loop-runtime/scripts/seat_profile_receipt.py), [release publication guide](../../../docs/releases/github-release-publication.md) | agent-harness#2547, agent-harness#2548 and agent-harness#2549. Reuse the pattern of a typed descriptor with pinned bytes, producer identity and a receipt tied to subject and recipe. The wheel receipt supplies release-time profile evidence. Actual launch identity comes from the runtime. |
| [seat_qualification_receipt.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_qualification_receipt.py), [publish-pypi.yml](../../../.github/workflows/publish-pypi.yml) | The qualification receipt has RFC 8785 JCS and caller-namespaced Ed25519 SSH signing and verification primitives. Release attestation establishes the identity of a GitHub Actions release producer. A per-run host comparison receipt needs its own trust policy. |
| [seat_revocation_publisher.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_revocation_publisher.py), [seat_standing_grant.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_standing_grant.py), [agy_watch.py](../../../phase-loop-runtime/src/phase_loop_runtime/agy_watch.py) | Trust-policy precedents include the signed revocation list, `verify_and_record_revocation_list`, `evaluate_revocation_freshness_alarm` and the per-domain signing namespaces. Internal HMAC paths in [live_qualification_fence.py](../../../phase-loop-runtime/src/phase_loop_runtime/live_qualification_fence.py) and `review_stage.py` serve their own workflows. |
| [jevdrill_adapter.py](../../../phase-loop-runtime/src/phase_loop_runtime/jevdrill_adapter.py), [file_lock.py](../../../phase-loop-runtime/src/phase_loop_runtime/file_lock.py) | Follow existing raw-schema digest checking and bounded JSON pipe patterns. Reuse private file locking and the `seat_qualification_receipt._atomic_write_private_json` pattern for the host run index. |

## 2. Command and response boundary

The proposed first entry point is an opt-in local `phase-loop comparison`
command with `prepare`, `submit`, `inspect`, `cancel` and `delete`. A local
operator or an already authorized caller supplies a registered consumer id,
authorized scope and opaque experiment id. A request selects an installed
contract. The host determines the executable, allowed arguments, sandbox,
storage paths and limits from trusted local registration.

`comparison_command.v1` is a manifest with a consumer and command id, contract
revision, approved artifact or projected runtime closure digest, fixed argv
and operation, request and response schema names, version fields and schema
SHA-256 pins, exact exit/body rules, a side-effect class per exit and status
(`none`, `committed` or `possibly_committed`), the declared read-only operation
used for reconciliation, a positive maximum command duration in milliseconds
and byte ceilings. Resolve side-effect rules in the context of the operation
and any declared reason. Declare the schema-valid result variant that
counts as a completed comparison. Manifests are data. Resolve command files from
a reviewed local installation and verify the installed bytes and dependencies
the launch uses. Invoke argv directly with a fixed environment. Inputs are one
bounded UTF-8 JSON object on stdin. Outputs are one bounded UTF-8 JSON object on
stdout. Validate strictly, including duplicate keys, numeric domain, payload
size, framing and version. Keep stderr diagnostic, subject to host policy.

The operator approves published digest pins when enrolling a manifest. Hash raw
schema bytes before parsing, require the complete declared set including local
references, and validate from that checked snapshot with network resolution
disabled. Reject mismatch, missing or unexpected schema, unsupported version or
unresolved references before launch. Hash the checked name-to-digest map and the
manifest in the receipt, using JCS on the metadata. A changed schema, command
artifact or exit map requires explicit enrolment of a new revision. Report the
declared write disposition even when a response is a refusal. Reconcile a
possibly committed result through the declared read-only operation.

The host interface takes the scoped experiment identity and operation.
`submit` includes the command revision and the exact consumer stdin bytes
as bounded base64. Validate those bytes before passing them through.
`comparison_host_result.v1` returns the scoped identity and allocated run
id and isolation reference when available. For `prepare` it also returns
the profile id, effective caps digest and a checked set drawn from the closed
guarantee vocabulary in §3. It carries a closed host status,
a reason code when relevant, the optional signed terminal record, and
optional bounded result bytes in base64 so a consumer can verify the exact
stdout digest. Define a status envelope for failures before run allocation
as well. A valid consumer response may still be a refusal.

For the first consumer, the pinned `experiment` command uses `ExperimentRequest`
and `ExperimentResult` for `propose`, `inspect` and `cancel`.
`experiment-execution` uses `ExperimentExecutionRequest` and
`ExperimentExecutionResult` for `admit`, `inspect`, `advance` and `cancel`.
An exit 0 must carry a valid response and its JSON status supplies the meaning,
including `denied`, `duplicate` and `not_found`. Exit 2 has the separate
`invalid_input` envelope. Exit 3 is the `experiment` conflict envelope with
`durable: false`. Exit 4 denotes infrastructure or storage failure, budget
exhaustion, oversized response or an interruption with its separate canceled
envelope. The JEV Drill declaration specifies the write dispositions below.

| Exit and response | Side-effect class |
| --- | --- |
| 0, either `inspect` | `none` |
| 0, `experiment` writes a proposal or cancellation | `committed` |
| 0, `experiment` status alone leaves the write ambiguous, such as a duplicate from another task or a cancel of an unknown id | `possibly_committed` |
| 0, `experiment-execution advance` or `cancel` returns a denial that writes `cancel_pending` | `committed` |
| 0, `experiment-execution` reports a detected concurrent update or returns a previously stored record unchanged | `none` |
| 2 or 3 | `none` |
| 4 | `possibly_committed` |

Use a separate rule for each declared operation and status. Use
`possibly_committed` when the response alone cannot establish what was
written. Reconcile through the declared read-only `inspect`. The stand-in's
exit 64 means it has no replay answer. Its supported answers are three
`experiment` pairs and invalid-input controls. The installed
commands reach no provider and run no comparison. The proposal command's
`idempotency_key` remains its own. The execution request carries no key.
These operations are compatibility and replay inputs. Actual host execution
requires a separately declared comparison operation with its own reviewed
contract.

## 3. Admission, isolation and budget

`prepare` reserves an opaque host-owned `run_id` and `isolation_ref` for an
authorized consumer, scope, experiment id and command revision. A repeated
prepare returns the same pair. The consumer can carry the reference in a
proposal before submitting comparison inputs. The signed receipt binds the same
pair, including after recovery. The applicable reference granularity is an owner
decision, either a fresh opaque value per run or a stable opaque value per
profile. JEV Drill treats it as an unformatted string and checks it against its
authority's preapproved `allowed_isolation_refs`.

The `prepare` guarantees are `bounded_execution`, `durable_dispatch`,
`cancel_before_start`, `verified_cleanup`, `shadow_side_effects_disabled`,
`restricted_sandbox` and `network_disabled`. Return only guarantees supported
by the prepared configuration. The JEV Drill bridge checks the runner's
capabilities before starting a run and maps the generic guarantees to its
readiness requirements. The consumer decides whether the sandbox meets its
`restricted_container` rule where that rule applies. At launch, revalidate the
prepared profile and caps. Bind the same guarantees in a verified completion
receipt after confirming enforcement and cleanup.

The proposed first implementation is local and offline on qualified Linux
hosts. Keep the host-owned comparison profile outside `seat_profiles`.
Preserve the review-seat inventory returned by `registered_legs()`.
Compose `capped_popen` and its gated child, the scope witness and
tree collection in `provider_tree_proof.py`, and a `bwrap --unshare-all` argv
modeled on `review_stage._run_bounded_falsifier_node`, with no egress namespace.
Provide minimal mounts, size-bounded private scratch and bounded output streams.
Keep provider access and credentials out of the comparison path. Limit changes
to shared seat launch code to an optional caller deadline in
`seat_resource_caps.py`, including its setup and attestation waits. Coordinate
the seam with active SEATS work and reproduce the wheel receipt
(`seat_profile_receipt.FIXED_PROFILE_MEMBERS`, agent-harness#2549).
Bind the realized comparison profile digest and effective caps digest to the
evidence after validating network isolation and limits.
A missing or unsupported profile, launch proof, cap or isolated launch
capability yields a typed refusal.
Select only a host cap profile that satisfies both the host limit and any tighter
declared resource limit. Use host admission for concurrency and disk budgets.

The host sets a monotonic deadline at submission before admission work. Compute
the minimum of host policy, contract maximum and any tighter requested duration.
Charge validation, admission, launch, pipe transport, result validation, cleanup
needed for acceptance and receipt publication against it. Pass only the
remaining time where the contract supports a budget option. For a pinned JEV CLI
exchange this is a single ceiling of 5000 ms, including startup on the host
clock. The installed command's own clock starts at module load. Floor the
remaining milliseconds, reserve startup and response time following the
`jevdrill_adapter.SPAWN_ALLOWANCE_MS` precedent, and refuse a nonpositive
remainder. Sequential stages within a host invocation share the
deadline. A future comparison command supplies its reviewed maximum explicitly.

Bound setup and signer calls by the remaining deadline, including the cap helper
and its pre-exec gate. Reuse the existing deadline and tree collection
machinery, threading the caller's deadline through launch where necessary.
At expiry or cancellation, close admission, stop the entire run scope and
verify it empty. The caller may receive timeout or cleanup pending while a
bounded host recovery operation collects the scope. Recovery cannot resume
comparison work and has its own cleanup budget. If the deployable jail, capped
launch and signer cannot meet the admitted deadline, the host refuses the
command on that configuration. A replay of an admitted submit never starts
another budget or process.

## 4. Idempotency, cancellation, deletion and retention

Use a private host run index keyed by enrolled consumer identity, authorized
scope and consumer experiment id. A key survives a contract or signing-key
rotation. Store the command revision and exact submitted input digest as
immutable facts on first submit. Compare under a private per-key lock with atomic
replacement and a launch generation. The same submit returns current state or
the original terminal record. Different input or declaration under the same
key gives a conflict. The JEV Drill execution command can return the stored
record even when a request differs. The bridge must retry byte-identically
at the host boundary. Persist the launch reservation and scope identity before
any execution becomes possible. After an interrupted launch, recover or
collect that attempt and surface its outcome or a terminal incomplete result.
A lost acknowledgment, ambiguous launch or host restart cannot redispatch.
Fenced state updates serialize completion, cancel and delete. `inspect` is
read-only. Persist receipt and result availability in the run index. Make
retirement recoverable across interruptions and reconcile any outstanding
output transition before reporting deletion or serving a retired payload.

| Operation | Host behavior |
| --- | --- |
| `cancel` before or during launch | Fence new execution. Return `cancel_pending` while any writer remains. Record `canceled` after absence of writers is proved. Repeat is idempotent. |
| `cancel` after completion | Return the existing outcome. The already issued signature and record remain valid historical evidence. |
| `delete` | Require the enrolled caller's authority. Order as cancel, verify cleanup, then retire eligible host data and persist a minimal deletion marker. Report pending or held when cleanup or retirement is still due. Once deletion is requested, suppress later delivery of result payloads for that run. Repeat returns the same disposition. |
| Expiry | Report expired outputs without withholding a still-available receipt. After receipt expiry return `expired` with status metadata only. Keep the replay marker independently of output. Never recreate output or issue a replacement receipt for that id. |

Bind the run index to a host retention policy revision. Keep per-run scratch
ephemeral. Retain bounded result and signed record bytes separately from raw
inputs and logs. Mark dedicated host output active at run reservation, held during
reconciliation or policy holds, and sealed only after writers stop and terminal
publication is durable. Use run-output pruning for expiry. Add a narrow
single-run retirement entry point to the same identity checks for authorized
delete. Use retirement recovery receipts for incomplete deletion. Never report
`deleted` until retirement is verified. Specify distinct operator limits for
raw data and for available signed receipts. The existing 30-day output default
applies only to eligible directories when the operator uses that policy.
Retention holds require explicit resolution under the host policy.

To preserve idempotency after pruning, keep a minimal host replay marker with
the scoped id binding and terminal disposition, without command inputs, results
or logs. The owner chooses enduring minimal markers or a bounded replay
window. In the bounded option, only admit experiment ids bound to a
host-verifiable admission window and reject submissions from closed windows
before looking up data. The consumer must supply ids with an immutable window
binding and issue fresh ids for new comparisons. Prove rejection after marker
purge before enabling that option. A consumer whose ids have no verifiable
window binding needs enduring markers. At the pinned revision only enduring
markers are compatible with JEV Drill. After host deletion or an opt-out
signaled as deletion, refuse a reused id with the `deleted` disposition.
JEV Drill answers a re-sent request after opt-out as new. The bridge must mint
a fresh id for any new comparison. The owner must approve the handling of
host markers and receipts on consumer opt-out and deletion. Registration
requires a compatible replay policy.

JEV Drill keeps its v1 experiment rows without an age-based retention period.
Task deletion and opt-out retain their existing consumer meanings. A future
consumer bridge signals host cancellation and deletion using the scoped id.
Host expiry leaves the consumer's rows intact. Durable references can record
host evidence as expired or deleted. If a later consumer agreement permits a
copy of the signed metadata, that copy is governed by consumer policy and can be
verified as historical evidence without retained host output. Host deletion
covers host-held data and cannot recall delivered copies. Agree which evidence
JEV Drill may copy before adoption.

## 5. Signed record and verification

Publish a single canonical `comparison_host_receipt.v1` record for a fully
verified completion. Prepare the signature in the trusted host and commit the
signed record and terminal outcome together under the launch fence before
delivery. A refusal before admission, cleanup pending or signer unavailability
produces a typed host status without a signed receipt. The host may sign
a terminal failure when the required launch and cleanup evidence exists.
The `verified_completion` verdict
requires a timely, declared completion result, verified enforcement and cleanup,
and successful signing and commit. The record name and verdict are independent
of the consumer's `host_accepted` field. Records carry the following fields.

| Field | Type and binding |
| --- | --- |
| `schema` | Literal `comparison_host_receipt.v1` |
| `consumer_id`, `scope_id`, `experiment_id`, `run_id`, `isolation_ref` | Nonempty opaque strings binding the caller and run |
| `command` | Object with command id, contract revision, manifest SHA-256, approved artifact or closure SHA-256 and schema-set SHA-256. The manifest pins the operation, argv contract and exit map. |
| `input_sha256` | Lowercase hex SHA-256 of the exact validated bytes sent on stdin, including any host inputs before serialization |
| `host` | Enrolled host id, runtime version and optional verified runtime artifact SHA-256. Use an enrolled public alias for the host id. |
| `sandbox` | Profile id, realized profile SHA-256, effective caps SHA-256 and retention policy revision |
| `guarantees` | Set drawn from the closed §3 vocabulary. A verified completion binds the prepared guarantees that were enforced. |
| `timing` | Granted budget and elapsed monotonic milliseconds, issuance time and receipt availability limit in UTC |
| `outcome` | Enum `completed`, `command_refused`, `failed`, `timed_out`, `canceled` or `incomplete`, with exit code or null, bounded reason code, result SHA-256 or null, and cleanup proof status. Result digest covers the validated stdout bytes returned as result. |
| `verdict` | `verified_completion` for verified completion or `not_verified` for other signed terminal observations |
| `signer` and `signature` | Fields for the enrolled key id, algorithm and namespace in the signed body. One bounded detached signature envelope in the encoding corresponding to that algorithm. |

Use a closed strict schema and RFC 8785 JCS of all fields except `signature`,
in a dedicated versioned signing namespace. Store and replay the original signed
record. The consumer verifies the strict schema, host/key trust and validity
policy, signature, consumer/scope/id, input, command, pins and runtime. It checks
that `run_id` and `isolation_ref` match the pair returned by `prepare` and
carried into the consumer proposal. It checks the realized profile and effective
caps digests against the enrolled set and matches the profile id, caps digest and
verified completion guarantees to `prepare`. The verifier takes the allowed
algorithm and namespace from signer enrolment. It compares any supplied result
bytes with the signed digest and checks the verdict, verified cleanup and
applicable freshness before using it. An expired retrieval window may still leave a
verifiable historical receipt. The consumer separately validates whether the
comparison is usable now and whether its evaluator judged any candidate
preferable. No task text, credentials, private paths or raw stderr appear in a
signed record.

### Owner decision on key custody

- A dedicated host file key with a locally pinned public key. The host can reuse
  the existing Ed25519 SSH primitives and verify offline. The operator owns
  file custody, enrolment, rotation and revocation.
- A separate local signer, optionally backed by hardware, or a managed signer
  with per-host authority. Keep signing access in the trusted host path,
  choose a compatible signature encoding or versioned algorithm profile, and
  confirm signing latency and availability fit the host deadline. A managed
  signer uses host control-plane access. The comparison remains offline.
- Revocation and historical verification may use the signed revocation-list
  precedent or a different owner-approved policy. The owner also approves the
  signature namespace and trust domain.

Choose custody, enrolled host identities, allowed verification keys, the
rotation and revocation policy, historical verification rules and signer
availability before enabling acceptance. Use throwaway keys or a fake signer
for hermetic tests. GitHub release attestations and seat qualification keys keep
their existing trust domains.

### JEV Drill v1 acceptance

Under JEV Drill's v1 decision the obligation is the host's. A host never sets
`host_accepted`, sends it false in any proposal it relays or originates, and
reads nothing from it in any answer. This host passes consumer stdin bytes
through unchanged, never rewrites the field, and never maps between the field
and the signed verdict. Neither value communicates a host decision in v1. The
proposal cannot set it true. The existing contract still refuses a `harness_assisted`
experiment in `accepted`, `queued`, `running`, `completed` or `incomplete`
with the field false. Preserve the schema rule. The distinct run record holds
authorization evidence and the runner's existing `ExperimentHostReceipt`.
Neither is a signed host acceptance. Authorization, readiness, execution
status and preference remain separate decisions. A first adoption can verify
the signed companion record externally. Any durable receipt ingestion or changed
meaning for `host_accepted` needs a separately approved consumer contract and
migration. The host record by itself grants no JEV Drill execution authority.

## 6. Portability and first-consumer handoff

JEV Drill owns its comparison command and versioned declaration, the schema and
receipt mapping, proposal and task store, authority and readiness, candidate
selection, evaluator, rubric, spend accounting, result interpretation and
withdrawal notifications. Under the proposed offline scope, provider-side
generation stays with the consumer. Existing CLI controls stay conformant even before
that integration. A second consumer comparing two local compiler configurations
can register its own pinned argv, request/result schemas, exit map and deadline.
It receives the same sandbox, scoped idempotency, lifecycle and record schema
under the same host policy. A synthetic contract and fixture implement that
proof with no consumer names in new runtime code. JEV Drill-specific conformance
inputs belong in tests and the consumer adapter owned by JEV Drill.

Unmet prerequisites for first adoption are a shipped consumer comparison
command with reviewed pins, its companion verification and mapping contract,
a qualified host with an offline profile, enforceable caps, retention and an
enrolled signer, and a Python ≥ 3.14 JEV Drill environment for the
`jevdrill_installed` checks. JEV Drill main supplies the pinned lifecycle and replay
inputs today. JEV Drill's EXPERIMENT verdict remains separate. The slow first
`docker info` against the product's 1 s limit in jevdrill#279 is context and
does not gate the generic capability or its hermetic checks.

Review time feasibility, restart after an ambiguous launch, cancellation during
publish, status interpretation, and the retention/replay interaction before
authorizing implementation. In particular, a passing replay supplies transport
proof. A separate synthetic process must prove actual enclosed execution and
host signing. Document which checks use simulated prerequisites and which
exercise a real offline sandbox and cap scope.

## 7. Standalone phase goal source

### Phase 1 — Experiment host capability (EXPHOST)

**Objective**

Expose a consumer-neutral host boundary that runs an approved comparison under
enforced host policy and returns verifiable execution evidence.

**Exit criteria**

- [ ] EC-EXPHOST-1 — A registered versioned contract enforces schema byte pins, strict framing and command-specific outcome semantics without changing the existing consumer CLI contract.
- [ ] EC-EXPHOST-2 — A qualified offline launch enforces the declared time and host resource ceilings and proves the execution profile and whole-tree cleanup.
- [ ] EC-EXPHOST-3 — The consumer verifies a host-signed record bound to its request and to the actual outcome under owner-approved signer trust.
- [ ] EC-EXPHOST-4 — Concurrent requests and restarts preserve one dispatch per scoped experiment id, and cancel, deletion and expiry obey host retention and replay policy.
- [ ] EC-EXPHOST-5 — JEV Drill's pinned lifecycle fixtures and a second consumer's actual synthetic comparison exercise the same host contract and preserve the consumer's interpretation of acceptance.
