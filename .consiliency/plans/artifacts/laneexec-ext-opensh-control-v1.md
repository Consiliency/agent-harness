# EXT-OPENSH control-plane contract for LANEHANDOFF

Proposed interface for ViperJuice/ai-stack and Consiliency/agent-harness SL-1 under
Consiliency/agent-harness#2148. Implements §§3–5 and §7 of the
[frozen LANEHANDOFF design](laneexec-admission-handoff-v1.md).
The coordinator owns generation state, staging, restricted dispatch, and the retained
private publisher result. The harness owns admission and verifies the retained JOURNAL
and evidence. The launch-v1 wire, stock gRPC message types, and Pi link v2 are unchanged.

## Transport and negotiated identity

Use the existing coordinator HTTPS origin and explicit mTLS configuration. The
coordinator derives the placement client from the verified certificate OU and the
owner from the enrolled peer identity. The harness authenticates the coordinator
on every connection. Scope readiness and registration to the selected client,
image, policy, helper and runtime manifest. Pi uses the agent-toolkit identity.
Keep the stock review backend separate.

All extension requests and replies are closed UTF-8 JSON objects with unique
keys and canonical padded RFC 4648 base64 for byte fields. Bind digests over
raw bytes, using RFC 8785 where this contract specifies canonical JSON.
Use lowercase SHA-256 hex without a prefix for new digest fields. Existing
image, egress, and policy digest fields retain their current spelling. Integers are nonnegative JSON safe integers unless a field's
existing type says otherwise. JSON depth is at most 32. Apply
`X-Deadline-Ms` to every request, capped at 30,000 ms and the remaining caller
allowance. Polling, reconnect, and readback share that allowance.

Before authoritative admission, `POST /v1/laneexec/negotiate` sends and returns
exactly the following selection. Both peers must implement it, and the server
returns it only if the authenticated client is enabled for it.

```json
{"protocol":"openshell_laneexec.v1","capabilities":["bounded_worker_result.v1"]}
```

A missing or mismatched selection yields a pre-claim capability refusal.
An ordinary reserve CLI and launch service use the same qualified
`CoordinatorClient` and `StockExecChannel` construction. A legacy peer
can continue using the stock lifecycle and review paths.

## Generation and upload

Below, `G` is `/v1/leases/{lease_id}/laneexec/{generation}`. Use the
coordinator lease UUID from `Reservation.lease_id`, the coordinator sandbox
UUID, and the harness's 32-hex generation. The placement reservation ID is
independent of the lease UUID. An open generation binds these three values,
the authenticated owner/client, and the placement reservation, request, run
and attempt IDs until settlement. Mutating calls serialize against the
generation lifecycle and reject a foreign, fenced, expired or superseded binding.

| Operation | Request | Successful reply |
| --- | --- | --- |
| `POST G` | Selection above plus `sandbox_id`, `reservation_id`, `request_id`, `run_id`, `attempt_id`, `ttl_s`, `skew_s`, `max_lifetime_s` | `{lease_id,generation,sandbox_id,coord_now,coord_not_after,rem_s}` |
| `POST G/stage` | `{byte_length,sha256,record_count,snapshot_sha256,seed_sha256}` | `{outcome:"receiving",next_offset}` or an identical committed receipt |
| `PUT G/stage/{offset}` | `{bytes_b64}`, sliced from the declared stage stream | `{next_offset}` |
| `POST G/stage/commit` | `{sha256}` of the declared stream | `{outcome:"uploaded",sha256}` |

`coord_not_after` and `coord_now` use the coordinator's monotonic clock and
`rem_s = coord_not_after - coord_now` at observation. Opening cannot extend
the underlying lease or the configured maximum lifetime. Exact open and
stage retries return the original binding or receipt. Stage writes are
contiguous. An exact retry at an already accepted offset returns the current
offset. A changed retry or divergent descriptor yields `duplicate_binding`.

The stage stream is sequenced records from held capture descriptors. Each
record is a four-byte unsigned big-endian header length, a canonical JSON
header, and exactly `byte_length` payload bytes. The closed header has
`root`, `path`, `kind`, `mode`, `byte_length`, and `sha256`.
`root` is `tree`, `scratch`, or `inputs`. Paths are nonempty relative
UTF-8 paths with individual parents emitted before their children.
A directory has `kind:"directory"`, zero payload and null digest. A file
has `kind:"file"` and raw bytes. A symlink has `kind:"symlink"`, raw target
bytes and null mode. Other entries use the low nine POSIX mode bits and
non-directories carry their payload digest. Preserve the captured Git overlay
including its Git metadata. Symlinks are leaves subject to snapshot and
registered image-link policy. Stage privately relative to held directory
descriptors, enforce admitted snapshot and seed limits, and verify exact
counts, length and digest before atomic publication. `snapshot_sha256`
is the digest of the exact `snapshot.blob` descriptor. Recompute its
`content_sha256` with the existing RFC 8785 tree manifest over the staged
tree, excluding top-level `.git` as in LaneExec. The stage stream digest
still covers Git metadata. `seed_sha256` is the raw seed-manifest digest
or null. Verify seed entries against the manifest and allow only the
separately registered image links in scratch.

`inputs` permits `config.blob`, `template.blob`, `envelope.blob`,
`controller.blob`, `snapshot.blob`, `landlock-policy.bin`, and
`seed-manifest.json` when a seed exists. The first six are required
and each input is at most 1 MiB. Only the registered restriction
manifest is exposed in the workload's view from that root. The tree and
scratch appear at the generation's admitted prepared paths. Scope access
to the verified execution UID and registered restriction policy.

Stage chunks are at most 512 KiB decoded, a record header at most 32 KiB,
and a path at most 4,096 UTF-8 bytes. Bound the entire stream to 2 GiB and
500,000 records, including framing and Git metadata, alongside the lower
operator admission and coordinator storage limits. Preserve the existing
snapshot ceilings of 512 MiB and 200,000 entries and seed ceilings of
64 MiB and 4,096 entries. JSON bodies, including base64 and metadata, are
at most 1 MiB and respect the lower configured transport limit.

## One restricted execution

`POST G/exec` arms one dispatch. Its body is
`{exec_id,workspace,stage_sha256,raw_envelope_sha256,helper_path,helper_sha256,manifest_sha256,argv_sha256,proposal_cap_bytes,return_budget_ms}`.
Its reply is `{outcome,exec_id}` with `outcome` in `armed`,
`dispatched`, or `settled`. Use the stock `exec_request_id`
derivation on the coordinator lease UUID and attempt number 1. An exact arm
replay reports the existing state without opening another dispatch right.

The stock `ExecSandbox` interceptor consumes the arm once against the same
authenticated owner/client, generation, sandbox UUID, workspace, request
ID and exact canonical argv hash. Verify the installed helper descriptor
against the registered image pin and the staged restriction manifest bytes
against the admitted digest. The expanded chain starts with that helper
and `--policy /work/<run_id>/inputs/landlock-policy.bin --`. Bind the
manifest read-only for the restricted child. Claim before starting and
recheck the generation and restriction material at dispatch. The stock
stream carries process observations. It supplies no result authority.
Cancellation, renewal, and namespace teardown keep the SL-9 semantics.
Use `POST G/renew` with the existing `RenewRequest` and `RenewReply`
fields verbatim, including operation ID, predecessor sequence and coordinator
deadlines. `GET G` returns `{lease_id,generation,sandbox_id,state,writers_ended,init_pidfd_exited,coord_now,coord_observed_expiry,cleanup_debt}`.
`POST G/kill` takes an empty object and returns the three binding identifiers
plus the existing `KillResult` fields. A positive cleanup response requires
both `writers_ended` and `init_pidfd_exited` from the coordinator's
independent observation. A missing binding has no positive cleanup authority.
Abort or cancel closes the generation to new dispatch and uses the same kill
operation. A kill reply on its own carries no producer result.

## Retained producer result and refusal

`GET G/exec/{exec_id}/result` returns
`{schema,client,lease_id,generation,sandbox_id,reservation_id,request_id,exec_id,coord_now,return_not_after,result,artifacts}`
with `schema:"bounded_worker_result.v1"`. `result` is the closed serialization
of the harness `WorkerResult` (including its `WorkerAttemptIdentity`,
`ProposalReturn`, original termination, refusal, exact invocation count,
`journal_complete`, and `JournalAnchor`). An actionable result has
`journal_complete:true` and a non-null `{terminal_seq,chain_head_sha256}`.
The immutable logical evidence remains in the sealed evidence envelope.
The coordinator reads the handoff and artifacts exclusively from the
service-owned, generation-scoped publisher sink outside the workload view.
Use owner-only directories and exclusive, fsynced regular files with one
link. The publisher and coordinator hold the relevant descriptors. Match
the placement request, exec ID, admitted run and attempt, and raw envelope
identity before serving the result. The publisher attaches the anchor only
after the JOURNAL writer acknowledges
its terminal append. Retain a private immutable copy through readback or its
bounded timeout. Reply HTTP 202 with `{outcome:"pending",exec_id}` while the
execution is active. After settlement without an acknowledgement, return
`unavailable`. Durable status alone cannot recreate a publisher acknowledgement.

`artifacts` is an array of closed `{kind,index,byte_length,sha256}` descriptors.
`GET G/exec/{exec_id}/result/{kind}/{index}/{offset}` returns
`{offset,bytes_b64}` for the next at most 512 KiB of the retained object. The
kind is `journal_index`, `journal_run`, `journal_segment`,
`evidence_envelope` or `proposal`. Singletons use index zero. Segments
keep their original contiguous indexes starting at zero. The coordinator
copies the original assignment index, run record and attempt segments.
The service maps them to the existing JOURNAL layout from the admitted
identity and verifies them through the bounded JOURNAL reader. Enforce its
64 MiB index, 4 MiB per segment and 10,000 lines per attempt limits, plus
768 MiB aggregate JOURNAL copy. Metadata and evidence envelope are each at
most 1 MiB. An artifact response starts at the requested offset and contains
exactly the lesser of 512 KiB and the remaining bytes. Never redirect to
another origin. Bind each response to the same generation and exec ID,
and verify each artifact's declared length and digest before use.

The proposal cap is the minimum of the admitted worker cap, placement cap,
and 64 MiB, including zero. The result copy uses the remaining return budget
anchored at execution settlement, at most 120 seconds, and honors cancellation
and fencing. `return_not_after` is fixed at settlement in coordinator
monotonic seconds. The client also enforces its local deadline and never
extends it on readback. For `implementation/patch` stream the proposal separately.
For Pi retain only its acknowledged digest, byte length, and baseline
identity in the evidence. The Pi launcher retains the canonical patch
received through link v2. ACTIVATE compares that patch against the verified
service-side JOURNAL commitment after the run. Pi's launch return stays null.

HTTP errors use the existing `{code,reason,lease_id}` shape, closed on this
extension. Use null `reason` and null `lease_id` for negotiation errors.
The extension adds `unsupported_capability` to the stock codes. Return no
raw input or process output. Only the explicit HTTP 200 `confirmed_empty`
disposition carries rollback authority.

| Condition | Result |
| --- | --- |
| Missing protocol, capability, or qualification | 409 `unsupported_capability` before authoritative admission |
| Wrong enrolled owner/client or missing generation | 403 `owner_mismatch` or 404 `unknown_lease` |
| Expiry, fence, or exhausted operation bound | 409 `expired` or `fenced`, or 504 `deadline_exceeded` |
| Invalid shape, limits, or mismatched committed bytes | 422 `invalid_request` or 409 `digest_mismatch` |
| Different binding for the same generation or second dispatch | 409 `duplicate_binding` |
| Positive evidence that a refused upload has left no staged allocation | `{outcome:"confirmed_empty",code:"sandbox_launch_upload_refused",rollback_cause:"upload_refused_empty"}` |
| Lost reply, unverified peer/anchor, or unavailable acknowledgement | 503 `unavailable` or no authenticated answer. The harness returns uncertain with the claim retained. |
| Authenticated terminal with missing, pruned, or corrupt evidence | Artifact read returns `unavailable` or verification refuses the bytes. The harness maps to `sandbox_launch_audit_failed`. |
| Authenticated oversize or malformed proposal | The harness maps to `sandbox_launch_result_invalid`. A verified absent or withheld proposal stays empty. |

The hermetic integration proves both writer positives and the refusal matrix
in artifact §5 through the ordinary reserve CLI and launch service. Register
the reviewed OpenShell image and runtime manifest for the closure changed by
Consiliency/agent-toolkit#114 before live readiness. Record the reviewed repin
and the exact read-only toolkit source input for the zero-skip writer proof
in the SL-2 producer receipt.
