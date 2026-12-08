# EXT-OPENSH LaneExec control plane

Contract proposal for Consiliency/agent-harness#2148 and ViperJuice/ai-stack.
Uses the [frozen LANEHANDOFF design](laneexec-admission-handoff-v1.md) §§3–5 and §7,
SHA-256 `8dd30675abf517ae70752a629f41faef7f7c5a5d8f79da254d3155d40edc397e`.
The harness admits runs and verifies the retained attempt journal (JOURNAL).
The coordinator owns generation state, staging and private result custody.
The public launch-v1 wire, stock gRPC messages and Pi link v2 are unchanged.

## Unit 5 wire revision 14

Add the operations to the Unit 5 `/v1` mTLS API as **coordinator wire revision 14**
in the Consiliency/agent-harness#1795 numbering. Revisions 9–11 form the
vendored baseline. Revisions 12–13 changed only `vectors/policies.json`.
Recheck revision availability before merge.

- Author types in `phase-loop-runtime/src/phase_loop_runtime/baml_src/placement_contract.baml`
  and extend `phase-loop-runtime/scripts/emit_placement_contract.py` for the new closed types.
- Regenerate `phase-loop-runtime/src/phase_loop_runtime/contracts/placement/coordinator-v1.schema.json`
  and extend `vectors/wire.json` with request, reply, refusal and negotiation
  vectors. The vendoring commit identifies the revision. Keep
  `vectors/policy-digests.json` byte-stable unless policy changes.
- The current ai-stack pin is `d2ba37f2fb9be05e58239212b8bcff47454c316f`.
  ai-stack re-vendors the three files from the reviewed agent-harness
  revision 14 commit and updates the commit, file hashes and vector counts
  in `tests/sandbox_coordinator/fixtures/VENDORED.json`. Existing v1
  lifecycle shapes and meanings remain valid.

All new bodies are closed UTF-8 JSON with unique keys and finite values.
Byte fields use canonical padded RFC 4648 base64 and new SHA-256 fields use
unprefixed lowercase hex. Use the existing verified mTLS owner CN and
placement-client OU. Every call has `X-Deadline-Ms` bounded by 30,000 ms and
the remaining caller allowance. Retries and readback share that allowance.

Before authoritative admission, `POST /v1/laneexec/negotiate` sends and
returns the exact RFC 8785 bytes below for an enabled, qualified client.

```json
{"capabilities":["bounded_worker_result.v1"],"protocol":"openshell_laneexec.v1","wire_revision":14}
```

The harness maps any non-200 response (including an older server's 404 or 405)
or a body differing from those bytes to `unsupported_capability` before any
claim or upload. Every `G` call and proxy consume sends those bytes as the
`X-LaneExec-Selection` header value. Recheck qualification on every call,
including open, arm, consume and readback. The reserve CLI and launch service
share the qualified coordinator and stock exec-channel construction. The stock
review backend is a separate route.

## IF-0-SERVE-1 and Release 1

Serve these routes only in admitting mode with current client, image,
policy, helper and proxy qualification. While
`not_built:host_observation_source` is present, IF-0-SERVE-1 §4.5 keeps the API
in drain with **no listener**, so all new routes are unserved. Held claims
and capacity follow existing expiry, destruction and release barriers. The
paired cleanup-only interceptor permits only intent-bound `DeleteSandbox`
(§8.3.1).

Release 1 uses `required_images == ["pi-runner"]` and the agent-toolkit
identity. The `implementation/patch` outcome is specified for hermetic
integration. Its live admission requires a later separately qualified
image set. Register the Pi image against the closure in
Consiliency/agent-toolkit#114. Follow ai-stack's **Unit 7 first** ordering.
Its owner decides where EXT-OPENSH belongs.

## Generation and staged upload

Let `G` be `/v1/leases/{lease_id}/laneexec/{generation}`.
`lease_id` is `Reservation.lease_id`, the coordinator UUID, distinct
from the placement reservation ID. A generation is 32 lowercase hex
characters. Bind the authenticated owner/client, lease and sandbox UUIDs,
generation, and placement reservation, request, run and attempt IDs.

| Operation | Body | Reply |
| --- | --- | --- |
| `POST G` | `{sandbox_id,reservation_id,request_id,run_id,attempt_id,ttl_s,skew_s,max_lifetime_s}` | `{lease_id,generation,sandbox_id,coord_now,coord_not_after,rem_s}` |
| `POST G/stage` | `{byte_length,sha256,record_count,snapshot_sha256,seed_sha256}` | `{outcome:"receiving",next_offset}` or the original committed receipt |
| `PUT G/stage/{offset}` | `{bytes_b64}` | `{next_offset}` |
| `POST G/stage/commit` | `{sha256}` | `{outcome:"uploaded",sha256}` |

The harness generates the generation and `exec_id`. Each lease has at most
one generation and one dispatch. A second generation yields `duplicate_binding`.
Closed, killed and expired generations cannot reopen. Open preserves the lease
and lifetime ceilings. `rem_s = coord_not_after - coord_now` on the coordinator's
monotonic clock.
Stage writes are contiguous and bounded to 512 KiB decoded per chunk.
An exact retry returns the original binding, committed receipt or current
offset. A divergent retry yields `duplicate_binding`.

Serialize the held tree, scratch and input captures as records. Each record
is a four-byte big-endian unsigned header length, an RFC 8785 header
`{root,path,kind,mode,byte_length,sha256}`, then the exact payload bytes.
Roots are `tree`, `scratch` and `inputs`. Emit parents before children.
Paths are nonempty relative NFC UTF-8, at most 4,096 bytes, with no NUL,
leading or trailing slash, empty component, `.` or `..`. Reject duplicate `(root,path)`
pairs and symlink ancestors. `run_id` must be one safe path component under
the same rules. `kind` is `dir`, `file` or `symlink`. A directory carries zero
bytes and a null digest. Directories and files use the low nine POSIX mode
bits. Files carry raw bytes. Symlinks carry raw target bytes and null mode.
Keep isolated Git metadata and allow only approved links. Validate counts,
length and stream digest privately before atomic publication. A framing or
path violation returns `invalid_request` at commit and publishes nothing.

Inputs are `config.blob`, `template.blob`, `envelope.blob`,
`controller.blob`, `snapshot.blob`, `landlock-policy.bin`, and
`seed-manifest.json` when a seed exists. `inputs/landlock-policy.bin` is the
restriction manifest and `manifest_sha256` is its SHA-256. Before applying
the restriction, the trusted helper and `supervised_worker_cli` can read
the other inputs. Afterward only the manifest is visible to the workload
from this root. `snapshot_sha256` commits to the raw descriptor. Verify its
content digest over the staged tree with the existing tree-manifest rules. `seed_sha256` commits to the raw seed manifest or is
null. Verify seed contents and separately registered scratch image links.
Use held descriptors, the admitted prepared paths, verified execution UID
and registered restriction policy.

Limits are 1 MiB per JSON body or input blob, 32 KiB per record header,
2 GiB and 500,000 records for the framed stream, and the admitted snapshot,
seed and storage bounds. The existing snapshot and seed ceilings apply
independently of the aggregate stream bound.

## Restricted dispatch through the Unit 6b method proxy

With OpenShell v0.1.4, the **Unit 6b method proxy** enforces single dispatch
under the topology ai-stack qualifies. Keep the gateway behind that fence,
stock `exec_claimed` false, and public `StartSandbox` and `StopSandbox` denied.

`POST G/exec` arms the committed generation with
`{exec_id,workspace,workdir,stage_sha256,raw_envelope_sha256,helper_path,helper_sha256,manifest_sha256,argv_sha256,start_budget_ms,proposal_cap_bytes,return_budget_ms}`.
Require `exec_id == exec_request_id(lease_id, 1)`, or return `invalid_request`.
Hash argv as an RFC 8785 array. Arm returns `digest_mismatch` without arming if
the stage is uncommitted, a stage, envelope or manifest digest differs from the stored
bytes, or the helper path or digest differs from the registered image pin.
The client fields supply expectations. The registry and committed stage supply
authority.

Reply `{outcome,exec_id}` with `outcome` in `armed,dispatched,settled`.
At arm, fix the start deadline at the earlier of `coord_not_after` and the
admitted start deadline. For the latter, use coordinator receipt time plus
`start_budget_ms`, capped by `X-Deadline-Ms`. Consume returns `expired` at the
cutoff. Renewal or exact arm replay cannot extend the arm or mint a new one.

The proxy decodes one bounded stock `ExecSandboxRequest` of at most 4 MiB for a
managed sandbox. Require the named workspace, sandbox UUID, request ID, armed
argv and workdir, empty environment overrides and stdin, no TTY, and
`no_login_shell:true`. Bound the execution timeout to the remaining lease and
admitted deadline. Public interactive exec and shell attach are denied for the
managed sandbox. The qualified reservation-scoped Pi bridge remains available.

Before forwarding, the proxy calls `POST /v1/laneexec/consume` with
`{owner,client,sandbox_id,workspace,workdir,exec_id,argv_sha256}`. It takes
`exec_id` from the decoded `ExecSandboxRequest.request_id`. Only the configured
proxy CN and verified `OU=proxy` may call this revision 14 operation. The
owner and client come from the verified downstream certificate. The
coordinator atomically spends the matching arm, records `dispatched` and
returns `{outcome:"dispatch",lease_id,generation,sandbox_id,exec_id,rem_s}` once.
Forward only after that reply. Duplicate consumes refuse and the proxy never
retries dispatch. After consume spends the arm, a missing verified result
is uncertain with the claim retained, including when the proxy stops before
forwarding. The spend carries no zero-start or rollback authority.
ai-stack schedules the proxy-to-Unit-5 authorization dependency.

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
`init_pidfd_exited` observations. The existing generation lifecycle and
release barriers apply.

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
and baseline commitment for the post-run verifier's comparison with the
patch received through link v2. Pi's launch return stays null.

Revision 14 adds a closed `LaneExecError {code: LaneExecErrorCode,
reason: LaneExecReason|null, lease_id: string|null}` for these routes.
`LaneExecErrorCode` is exactly the error codes below. `LaneExecReason` is
`ack_missing`, `artifact_unavailable` or `retention_expired`, required for
`laneexec_result_unavailable` and null otherwise. The v1 `ErrorCode`,
`AdmissionReason` and `ErrorBody` are unchanged.

| Condition | Wire disposition |
| --- | --- |
| Missing selection or qualification | 409 `unsupported_capability` |
| Authenticated peer lacks authority for the operation, before lease lookup | 403 `owner_mismatch` |
| Binding absent or outside the caller's owner/client scope, with identical reply bodies | 404 `unknown_lease` |
| Expired lease or arm | 409 `expired` |
| Fenced generation before expiry | 409 `fenced` |
| Operation deadline elapsed | 504 `deadline_exceeded` |
| Invalid input or cap | 422 `invalid_request` |
| Digest or arm binding check fails | 409 `digest_mismatch` |
| Divergent replay or second dispatch | 409 `duplicate_binding` |
| Proved empty after refused staging | 200 `{outcome:"confirmed_empty",code:"sandbox_launch_upload_refused",rollback_cause:"upload_refused_empty"}` |
| Result still pending | 202 `{outcome:"pending",exec_id}` |
| Settled without acknowledgement | 503 `laneexec_result_unavailable`, `ack_missing` |
| Acknowledged result with a missing, pruned or corrupt artifact | 503 `laneexec_result_unavailable`, `artifact_unavailable` |
| Readback at or after `return_not_after` | 503 `laneexec_result_unavailable`, `retention_expired` |

Only `POST G/stage/commit` or its exact replay can return `confirmed_empty`.
It requires positive observation that no stage was published into the sandbox.
After accepting bytes, other staging failures map to `unknown` with the
claim retained. Divergent replay keeps the explicit `duplicate_binding`
disposition and also retains the claim.

Missing or unverified acknowledgement is uncertain with the claim retained.
`artifact_unavailable`, corrupt evidence or `retention_expired` after a
verified acknowledgement maps to `sandbox_launch_audit_failed`. An expired
readback without verified acknowledgement stays uncertain. Invalid proposal
data maps to `sandbox_launch_result_invalid`. A verified absent or withheld
proposal stays empty. Exercise both writer positives and the refusal matrix
through the harness entry points with hermetic effects before live qualification.

## Open questions for ai-stack

- **Q1.** Can the Unit 6b proxy enforce the bounded stock request checks on
  argv, environment, stdin, TTY, working directory, `no_login_shell`,
  request ID, timeout and the 4 MiB message limit?
- **Q2.** Which pinned clientAuth certificate with `OU=proxy` and enrollment
  would authorize the proxy's Unit 5 consume request?
- **Q3.** Can the new routes be qualified through the owner-run
  `qualification-api` window under IF-0-SERVE-1 §8?
- **Q4 (primary).** What mechanism moves staged bytes into `/work/<run_id>/…`
  and moves the publisher's acknowledgement and artifacts into the
  coordinator's service-owned sink without a stock exec interceptor?
  Can a coordinator-managed volume or a create-time helper provide both
  handoffs with the specified isolation?
- **Q5.** Which trusted launcher checks the helper at dispatch, and does the
  qualified `pi-runner` image include both?
- **Q6.** Can the reservation-scoped Pi bridge reach the staged tree between
  commit and dispatch? If so, how will dispatch reverify the committed contents?
- **Q7.** Can the coordinator carry bounded, digest-checked `WorkerResult`
  bytes opaquely and leave strict validation to the harness? If it also
  validates the payload schema, how will that schema be vendor-pinned?
