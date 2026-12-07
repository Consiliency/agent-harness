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
| [docs/experiment-host-interfaces.md](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/docs/experiment-host-interfaces.md) | CLI framing, timing, statuses and side effects |
| [docs/experiment-host-acceptance.md](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/docs/experiment-host-acceptance.md) | Owner decision on v1 `host_accepted` |
| [docs/experiment-host-split.md](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/docs/experiment-host-split.md) | Host lifecycle and consumer semantics |
| [tests/cli/test_experiment_host_contract.py](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/cli/test_experiment_host_contract.py) | Installed CLI behavior |
| [tests/contracts/experiment-schema-digests.json](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/contracts/experiment-schema-digests.json) | Eight schema byte pins, verified against `schemas/` at this revision. Manifest SHA-256 `ddc49396081468cf955031b10b8f17ffb1ada2b96f84cd4f6f41f7f1f24bfdd4` |
| [tests/contracts/fixtures/experiment.json](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/contracts/fixtures/experiment.json) | Contract vectors. SHA-256 `9c6b0a86e4f1b434d88f546cdbee4e798d9f2c5a8eafe8add4ccc24a233d8a89` |
| [tests/cli/experiment_stand_in.py](https://github.com/Consiliency/jevdrill/blob/87b79037eebae0bcd718cdbb96bd37ca3bbfd0fe/tests/cli/experiment_stand_in.py) | Wire replay. SHA-256 `099298e8a14fcb6d43d919efe28fdd3c3f0b56ae397f82f40733ab73bbf653be` |

| agent-harness source on main | Reuse |
| --- | --- |
| [seat_jail.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_jail.py), [seat_profiles.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_profiles.py), [seat_route_contract.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_route_contract.py) | Registered profile, staged filesystem, normalized owner argv and installed-filter digest, capability checks and launch refusal. Use a host-owned offline comparison profile with the same builder. |
| [seat_resource_caps.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_resource_caps.py), [seat_resource_caps_enter.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_resource_caps_enter.py), [provider_tree_proof.py](../../../phase-loop-runtime/src/phase_loop_runtime/provider_tree_proof.py) | agent-harness#1895. Verify the effective CPU, memory, process and I/O limits before execution using `capped_popen` and its gated child. Use the existing scope witness and bounded collection for the whole process tree. |
| [output_retention.py](../../../phase-loop-runtime/src/phase_loop_runtime/output_retention.py), [sandbox_retention.py](../../../phase-loop-runtime/src/phase_loop_runtime/sandbox_retention.py), [output retention docs](../../../docs/phase-loop/output-retention.md) | Dedicated run directories, active/held/sealed lifecycle, checked retirement and recovery. Reuse scratch ownership markers for ephemeral staging. |
| [release_bundle.py](../../../phase-loop-runtime/scripts/release_bundle.py), [seat_profile_receipt.py](../../../phase-loop-runtime/scripts/seat_profile_receipt.py), [release publication guide](../../../docs/releases/github-release-publication.md) | agent-harness#2547, agent-harness#2548 and agent-harness#2549. Reuse the pattern of a typed descriptor with pinned bytes, producer identity and a receipt tied to subject and recipe. The wheel receipt supplies release-time profile evidence. Actual launch identity comes from the runtime. |
| [seat_qualification_receipt.py](../../../phase-loop-runtime/src/phase_loop_runtime/seat_qualification_receipt.py), [publish-pypi.yml](../../../.github/workflows/publish-pypi.yml) | The qualification receipt already has RFC 8785 JCS and caller-namespaced Ed25519 SSH signing and verification primitives. Release attestation establishes the identity of a GitHub Actions release producer. There is no existing signing policy for an enrolled host's per-run comparison records. Reuse encoding and compatible primitives with a dedicated trust policy. |
| [jevdrill_adapter.py](../../../phase-loop-runtime/src/phase_loop_runtime/jevdrill_adapter.py), [file_lock.py](../../../phase-loop-runtime/src/phase_loop_runtime/file_lock.py) | Follow the existing raw-schema digest checking and bounded JSON pipe patterns. Keep the new command table and state consumer-neutral. Reuse private file-lock and atomic replacement patterns for the host run index. |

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
SHA-256 pins, exact exit/body rules, a positive maximum command duration in
milliseconds and byte ceilings. Declare the schema-valid result variant that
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
artifact or exit map requires explicit enrolment of a new revision. Keep
protocol, lifecycle and signing outcomes distinct.

The host interface takes the scoped experiment identity and operation.
`submit` includes the command revision and the exact consumer stdin bytes
as bounded base64. Validate those bytes before passing them through.
`comparison_host_result.v1` returns the scoped identity and allocated run
id and isolation reference when available. It carries a closed host status,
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
envelope. Treat exit 4 as potentially committed and reconcile through read-only
inspection. The stand-in's exit 64 means it has no replay answer. Its supported
answers are three `experiment` pairs and invalid-input controls. The installed
commands reach no provider and run no comparison. The proposal command's
`idempotency_key` remains its own. The execution request carries no key.
These operations are compatibility and replay inputs. Actual host execution
requires a separately declared comparison operation with its own reviewed
contract.

## 3. Admission, isolation and budget

`prepare` reserves an opaque host-owned `run_id` and `isolation_ref` for an
authorized consumer, scope, experiment id and command revision. A repeated
prepare returns the same pair. The consumer can carry the reference in a
proposal before submitting comparison inputs.
It makes no promise to run. The host writes the same reference into the signed
record. JEV Drill handles it as an unformatted string and its own adapter carries
it into the proposal, authorization and readiness mappings where they require a
match. Generate a fresh opaque value per run with no path, host credential or
sandbox implementation detail. Bind the effective profile after launch
validation and before signing. Recovery preserves the association.

Admit only on qualified Linux hosts for the first implementation. Use a new
offline profile in the seat profile registry with its own network namespace,
minimal mounts for the reviewed command and inputs, private writable scratch
with a host size ceiling, and bounded output streams. Keep provider access,
credentials, proxies and credential services outside this profile. The host
retains policy and signing
material outside the comparison process. Privileged setup, command invocation
and whole-tree cleanup use the existing seat launch mechanisms. Gate execution
on the intended profile, network isolation and effective limits. Bind the
normalized actual jail digest and effective caps digest to the evidence.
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
remaining milliseconds, reserve startup and response time, and refuse a
nonpositive remainder. Sequential stages within a host invocation share the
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
key gives a conflict. Persist the launch reservation and scope identity before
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
inputs and logs. Mark dedicated host output active at enrolment, held during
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
window binding needs enduring markers. Without a compatible replay policy,
leave the registration disabled.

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

Publish a single canonical `experiment_host_acceptance.v1` record for a fully
verified completion. Prepare the signature in the trusted host and commit the
signed record and terminal outcome together under the launch fence before
delivery. A refusal before admission, cleanup pending or signer unavailability
produces a typed host status without an acceptance record. The host may sign
a terminal failure when the required launch and cleanup evidence exists.
The `accepted` verdict
requires a timely, declared completion result, verified enforcement and cleanup,
and successful signing and commit. Records carry:

| Field | Type and binding |
| --- | --- |
| `schema` | Literal `experiment_host_acceptance.v1` |
| `consumer_id`, `scope_id`, `experiment_id`, `run_id`, `isolation_ref` | Nonempty opaque strings binding the caller and run |
| `command` | Object with command id, contract revision, manifest SHA-256, approved artifact or closure SHA-256 and schema-set SHA-256. The manifest pins the operation, argv contract and exit map. |
| `input_sha256` | Lowercase hex SHA-256 of the exact validated bytes sent on stdin, including any host inputs before serialization |
| `host` | Enrolled host id, runtime version and optional verified runtime artifact SHA-256. Use an enrolled public alias for the host id. |
| `sandbox` | Profile id, realized profile SHA-256, effective caps SHA-256 and retention policy revision |
| `timing` | Granted budget and elapsed monotonic milliseconds, issuance time and receipt availability limit in UTC |
| `outcome` | Enum `completed`, `command_refused`, `failed`, `timed_out`, `canceled` or `incomplete`, with exit code or null, bounded reason code, result SHA-256 or null, and cleanup proof status. Result digest covers the validated stdout bytes returned as result. |
| `verdict` | `accepted` for verified completion or `not_accepted` for signed terminal observations |
| `signer` and `signature` | Fields for the enrolled key id, algorithm and namespace in the signed body. One bounded detached signature envelope in the encoding corresponding to that algorithm. |

Use a closed strict schema and RFC 8785 JCS of all fields except `signature`,
in a dedicated versioned signing namespace. Store and replay the original signed
record. The consumer verifies the strict schema, namespace, algorithm, host/key
trust and validity policy, signature, and expected consumer/scope/id, input,
command, pins, runtime and profile. It compares any supplied result bytes with
the signed digest and checks the verdict, verified cleanup and applicable
freshness before using it. An expired retrieval window may still leave a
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

Choose custody, enrolled host identities, allowed verification keys, the
rotation and revocation policy, historical verification rules and signer
availability before enabling acceptance. Use throwaway keys or a fake signer
for hermetic tests. GitHub release attestations and seat qualification keys keep
their existing trust domains.

### JEV Drill v1 acceptance

JEV Drill proposals send `host_accepted: false` and consumers ignore that field
in replies. Neither value communicates a host decision in v1. The proposal
cannot set it true. The existing contract still refuses a `harness_assisted`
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
withdrawal notifications. Existing CLI controls stay conformant even before
that integration. A second consumer comparing two local compiler configurations
can register its own pinned argv, request/result schemas, exit map and deadline.
It receives the same sandbox, scoped idempotency, lifecycle and record schema
under the same host policy. A synthetic contract and fixture implement that
proof with no consumer names in new runtime code. JEV Drill-specific conformance
inputs belong in tests and the consumer adapter owned by JEV Drill.

Unmet prerequisites for first adoption are a shipped consumer comparison
command with reviewed pins, its companion verification and mapping contract,
and a qualified host with an offline profile, enforceable caps, retention and
an enrolled signer. JEV Drill main supplies the pinned lifecycle and replay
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
