# EXT-OPENSH LaneExec control plane

Contract proposal for Consiliency/agent-harness#2148 and ViperJuice/ai-stack.
Uses the [frozen LANEHANDOFF design](laneexec-admission-handoff-v1.md) §§3–5 and §7.
The harness owns admission and verifies the retained JOURNAL. The coordinator
owns generation state, staging and custody of the publisher's private result.
The public launch-v1 wire, stock gRPC messages and Pi link v2 are unchanged.

## Unit 5 wire revision 13

Add these operations to the existing Unit 5 `/v1` mTLS API as **coordinator
wire revision 13**, the successor to the revs 9–12 vendoring baseline.
This is the wire/schema revision. The Stage 2 restriction design has its own
revision numbering. The source is Consiliency/agent-harness:

- Author types in `phase-loop-runtime/src/phase_loop_runtime/baml_src/placement_contract.baml`
  and extend `phase-loop-runtime/scripts/emit_placement_contract.py` for the new closed types.
- Regenerate `phase-loop-runtime/src/phase_loop_runtime/contracts/placement/coordinator-v1.schema.json`
  with `x-contract-revision: 13`. Extend `vectors/wire.json` in that directory
  with request, reply, refusal and revision-negotiation vectors. Keep
  `vectors/policy-digests.json` byte-stable unless the policy contract changes.
- The current ai-stack pin is `d2ba37f2fb9be05e58239212b8bcff47454c316f`.
  ai-stack re-vendors the three files from the reviewed agent-harness
  revision 13 commit and updates the commit, file hashes and vector counts
  in `tests/sandbox_coordinator/fixtures/VENDORED.json`. Existing v1
  lifecycle shapes and meanings remain valid.

All new bodies are closed UTF-8 JSON with unique keys and finite values.
Byte fields use canonical padded RFC 4648 base64 and new SHA-256 fields use
unprefixed lowercase hex. Use the existing verified mTLS owner CN and
placement-client OU. Every call has `X-Deadline-Ms` bounded by 30,000 ms and
the remaining caller allowance. Retries and readback share that allowance.

Before authoritative admission, `POST /v1/laneexec/negotiate` sends and
returns this exact selection. Both peers must implement it. The server
returns it only for an enabled, qualified client.

```json
{"wire_revision":13,"protocol":"openshell_laneexec.v1","capabilities":["bounded_worker_result.v1"]}
```

The reserve CLI and launch service share qualified coordinator and stock
exec-channel construction. An absent or mismatched selection refuses before
an exec claim or stage upload. The stock review backend is a separate route.

## IF-0-SERVE-1 and Release 1

The new routes require an admitting Unit 7 service with current
qualification for the selected client, image, policy, helper and proxy.
While `not_built:host_observation_source` is present, IF-0-SERVE-1 §4.5
keeps the API drain-only with **no listener**. Negotiation, upload, arm,
consume, status and result readback are unserved. The harness stops new
admission. Any held claim or capacity follows the existing expiry,
destruction and release barriers. The paired cleanup-only interceptor
allows only existing intent-bound `DeleteSandbox` (§8.3.1). This contract
adds no drain listener or cleanup authority.

Release 1 uses `required_images == ["pi-runner"]` and the agent-toolkit
identity. The `implementation/patch` outcome is specified for hermetic
integration. Its live admission requires a later separately qualified
image set. Register the reviewed Pi image against the closure repinned for
Consiliency/agent-toolkit#114. Follow ai-stack's **Unit 7 first** ordering. Its owner decides
whether the EXT-OPENSH changes belong in Unit 7.

## Generation and staged upload

Let `G` be `/v1/leases/{lease_id}/laneexec/{generation}`.
`lease_id` is `Reservation.lease_id`, the coordinator UUID, distinct
from the placement reservation ID. A generation is 32 lowercase hex
characters. Bind the authenticated owner/client, lease and sandbox UUIDs,
generation, and placement reservation, request, run and attempt IDs.

| Operation | Body | Reply |
| --- | --- | --- |
| `POST G` | Negotiated selection plus `sandbox_id,reservation_id,request_id,run_id,attempt_id,ttl_s,skew_s,max_lifetime_s` | `{lease_id,generation,sandbox_id,coord_now,coord_not_after,rem_s}` |
| `POST G/stage` | `{byte_length,sha256,record_count,snapshot_sha256,seed_sha256}` | `{outcome:"receiving",next_offset}` or the original committed receipt |
| `PUT G/stage/{offset}` | `{bytes_b64}` | `{next_offset}` |
| `POST G/stage/commit` | `{sha256}` | `{outcome:"uploaded",sha256}` |

Open preserves the underlying lease and lifetime ceilings.
`rem_s = coord_not_after - coord_now` on the coordinator's monotonic clock.
Stage writes are contiguous and bounded to 512 KiB decoded per chunk.
An exact retry returns the original binding, committed receipt or current
offset. A divergent retry yields `duplicate_binding`.

Serialize the held tree, scratch and input captures as records. Each record
is a four-byte big-endian unsigned header length, an RFC 8785 header
`{root,path,kind,mode,byte_length,sha256}`, then the exact payload bytes.
Roots are `tree`, `scratch` and `inputs`. Emit parents before children.
Paths are relative UTF-8, at most 4,096 bytes. A directory carries zero
bytes and null digest. Files carry raw bytes and the low nine POSIX mode
bits. A symlink is a leaf, with raw target bytes and null mode. The stream
retains the isolated Git metadata. Allow only snapshot- or policy-approved
links. Validate the entire stream in private storage and publish it atomically.

Inputs are `config.blob`, `template.blob`, `envelope.blob`,
`controller.blob`, `snapshot.blob`, `landlock-policy.bin`, and
`seed-manifest.json` when a seed exists. Only the restriction manifest is
visible to the workload from this root. `snapshot_sha256` commits to the raw
descriptor. Verify its content digest over the staged tree with the existing
tree-manifest rules. `seed_sha256` commits to the raw seed manifest or is
null. Verify seed contents and separately registered scratch image links.
Use held descriptors, the admitted prepared paths, verified execution UID
and registered restriction policy.

Limits are 1 MiB per JSON body or input blob, 32 KiB per record header,
2 GiB and 500,000 records for the framed stream, and the admitted snapshot,
seed and storage bounds. The existing snapshot and seed ceilings apply
independently of the aggregate stream bound.

## Restricted dispatch through the Unit 6b method proxy

OpenShell v0.1.4 supplies no stock interceptor hook for `ExecSandbox`,
`StartSandbox` or `StopSandbox`. Keep stock `exec_claimed` false.
The **Unit 6b method proxy**, under the reviewed Unit 7 protection topology,
enforces the single dispatch. `StartSandbox` and `StopSandbox` retain
their public-method denial. The gateway stays behind the proxy fence.

`POST G/exec` arms the committed generation with
`{exec_id,workspace,workdir,stage_sha256,raw_envelope_sha256,helper_path,helper_sha256,manifest_sha256,argv_sha256,proposal_cap_bytes,return_budget_ms}`.
Reply `{outcome,exec_id}` with `outcome` in `armed,dispatched,settled`.
Use stock `exec_request_id(lease_id, 1)`. Hash argv as an RFC 8785 array.
An exact arm replay reports the recorded state without creating a dispatch right.

The proxy decodes one bounded stock `ExecSandboxRequest` of at most 4 MiB for a
managed sandbox. Require the named workspace, sandbox UUID, request ID, armed
argv and workdir, empty environment overrides and stdin, no TTY, and
`no_login_shell:true`. Bound the execution timeout to the remaining lease and
admitted deadline. Public interactive exec and shell attach are denied for the
managed sandbox. The qualified reservation-scoped Pi bridge remains available.

Before forwarding, the proxy calls `POST /v1/laneexec/consume` with
`{owner,client,sandbox_id,workspace,workdir,exec_id,argv_sha256}`.
Only the configured proxy CN and verified `OU=proxy` may call this
revision 13 operation. The owner and client fields come from the verified
downstream certificate. The coordinator resolves the armed generation and
atomically spends it against those fields. It returns
`{outcome:"dispatch",lease_id,generation,sandbox_id,exec_id,rem_s}` once.
Any loss or refusal at this step prevents forwarding. A duplicate consume
has no positive response and the proxy never retries dispatch. The
proxy-to-Unit-5 authority path is a Unit 7 qualification dependency.

At dispatch, the trusted image launcher checks the installed helper against
the registered image pin and the staged manifest against the admitted hash.
The admitted chain starts with the pinned helper and
`--policy /work/<run_id>/inputs/landlock-policy.bin --`.
The manifest is read-only. Only then can the restricted workload run.
The stock stream reports process observations.

`POST G/renew` uses the existing generation-bound `RenewRequest` and
`RenewReply` fields verbatim. `GET G` returns
`{lease_id,generation,sandbox_id,state,writers_ended,init_pidfd_exited,coord_now,coord_observed_expiry,cleanup_debt}`.
`POST G/kill` takes an empty object and returns the binding identifiers plus
`KillResult`. Cancellation closes dispatch and uses the same kill path.
Cleanup requires independent positive `writers_ended` and
`init_pidfd_exited` observations. The SL-9 lifecycle and release barriers apply.

## Bounded result readback

`GET G/exec/{exec_id}/result` returns
`{schema,client,lease_id,generation,sandbox_id,reservation_id,request_id,exec_id,coord_now,return_not_after,result,artifacts}`.
Use schema `bounded_worker_result.v1`. The closed `result` is the existing
`WorkerResult` with exact attempt identity, state, termination, refusal,
invocation count, proposal and evidence commitments. It must carry
`journal_complete:true` and the publisher's `JournalAnchor`
`{terminal_seq,chain_head_sha256}`. That anchor comes only from the writer's
positive terminal append acknowledgement. Preserve it in the service-owned,
generation-scoped sink outside the workload view, using held descriptors
and private, exclusive, fsynced single-link files. A readable JOURNAL row
or stock stream cannot supply a missing acknowledgement.

Artifacts have `{kind,index,byte_length,sha256}`. Kind is one of
`journal_index,journal_run,journal_segment,evidence_envelope,proposal`.
Singletons use index zero. Journal segments retain their original indexes.
`GET G/exec/{exec_id}/result/{kind}/{index}/{offset}` returns
`{offset,bytes_b64}` for exactly the lesser of 512 KiB and the remaining
artifact bytes. Keep an immutable copy through verification or timeout and
verify the same peer, generation, exec ID, length and digest at readback.
The harness reconstructs the retained layout and applies its bounded
JOURNAL reader against the acknowledged terminal. Enforce 1 MiB each for
metadata and evidence, and JOURNAL limits of 64 MiB for the index, 4 MiB per
segment, 10,000 lines and 768 MiB aggregate per attempt.

The proposal cap is the minimum of the admitted worker cap, placement cap
and 64 MiB. The same cap includes zero. Anchor `return_not_after` at exec
settlement using the admitted return budget, at most 120 seconds. Cancellation,
fencing and the caller's deadline still apply. Transfer proposal bytes only for
`implementation/patch`. For Pi retain the publisher's digest, byte length
and baseline commitment for ACTIVATE's comparison with the patch received
through link v2. Pi's launch return stays null.

The revision 13 error object is `{code,reason,lease_id}`, closed for the new
routes. Use null `reason` except where the schema defines a typed reason.
Stock `unavailable` retains its reserve-only meaning.

| Condition | Wire disposition |
| --- | --- |
| Missing selection or qualification | 409 `unsupported_capability` |
| Wrong enrolled owner/client or missing binding | 403 `owner_mismatch` or 404 `unknown_lease` |
| Expired, fenced or out of time | 409 `expired` or `fenced`, or 504 `deadline_exceeded` |
| Invalid input, cap or digest | 422 `invalid_request` or 409 `digest_mismatch` |
| Divergent replay or second dispatch | 409 `duplicate_binding` |
| Proved empty after refused staging | 200 `{outcome:"confirmed_empty",code:"sandbox_launch_upload_refused",rollback_cause:"upload_refused_empty"}` |
| Result still pending | 202 `{outcome:"pending",exec_id}` |
| Settled without acknowledgement or retained artifact unavailable | 503 `laneexec_result_unavailable` |

Lost or unverified authority is uncertain with the claim retained.
Missing or corrupt evidence after a verified acknowledgement is
`sandbox_launch_audit_failed`. Authenticated invalid proposal data maps
to `sandbox_launch_result_invalid`. A verified absent or withheld proposal
stays empty. Test both writer positives and the refusal matrix through the
real harness entry points with hermetic effects before live qualification.
