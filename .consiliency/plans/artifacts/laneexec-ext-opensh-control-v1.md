# EXT-OPENSH LaneExec control plane

Contract proposal for Consiliency/agent-harness#2148 and ViperJuice/ai-stack.
Uses the [frozen LANEHANDOFF design](laneexec-admission-handoff-v1.md) §§3–5 and §7,
SHA-256 `8dd30675abf517ae70752a629f41faef7f7c5a5d8f79da254d3155d40edc397e`.
This revision incorporates the [Q1–Q8 answers](https://github.com/ViperJuice/ai-stack/blob/a8abf382e0f488e9aad8d7aa9ea74c3153b64b1b/plans/artifacts/extopensh-q1-q8-answers.md)
and [Unit 7 phase plan](https://github.com/ViperJuice/ai-stack/blob/a8abf382e0f488e9aad8d7aa9ea74c3153b64b1b/plans/phase-plan-v17-EXTOPENSH.md)
from ViperJuice/ai-stack#657, with the owner decisions relayed on 2026-12-08.
The harness admits runs and verifies the retained attempt journal (JOURNAL).
The coordinator owns generation state, staging and private result custody.
The public launch-v1 wire, stock gRPC messages and Pi link v2 are unchanged.

## Unit 5 wire revision 14

Add the operations to the Unit 5 `/v1` mTLS API as **coordinator wire revision 14**
in the Consiliency/agent-harness#1795 numbering. Revisions 9–11 form the
vendored baseline. Revisions 12–13 changed only `vectors/policies.json`, as
recorded in the [placement contract README](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/README.md).
Recheck revision availability before merge. This proposal specifies the
schema and vector changes for the later freeze.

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

### Closed definitions and vectors

Add these `$defs` to `coordinator-v1.schema.json`, using the existing types
for the nested shapes and adapter fields.
[Worker result types](../../../phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/patch_return.py),
[JOURNAL types](../../../phase-loop-runtime/src/phase_loop_runtime/run_status.py),
[renewal and kill types](../../../phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py).

| Definition | Required fields and constraints |
| --- | --- |
| `WorkerResult` | `{identity,state,termination,refusal,worker_invocations,proposal,evidence_envelope_digest,journal_anchor,journal_complete}`. Use `WorkerAttemptIdentity`, JOURNAL `Termination` and `ProposalReturn` with `BaselineIdentity`. Preserve the nullable producer fields. Successful readback requires an identity, an anchor and `journal_complete:true`. |
| `JournalAnchor` | `{terminal_seq,chain_head_sha256}` with a nonnegative integer sequence and a SHA-256 digest. |
| `KillResult` | `{ok,writers_ended,init_pidfd_exited,coord_now,code}` with booleans for the first three fields, a finite coordinator time and a nullable code. The route adds the binding tuple. |
| `RenewRequest` | `{lease_id,generation,sandbox_id,renewal_op_id,expected_renewal_seq,op_deadline_coord,max_grant_coord_expires_at}`. Bind the route and sandbox identities, the 32-hex operation ID and the nonnegative sequence. |
| `RenewReply` | `{ok,code,lease_id,generation,sandbox_id,renewal_op_id,expected_renewal_seq,granted_coord_expires_at,rem_s,coord_now,lifetime_exceeded}`. Echo the binding, operation and sequence. Times and durations are finite, `ok` and `lifetime_exceeded` are booleans, and `code` is nullable. |

Specify `exec_request_id(lease_id, attempt)` in the schema contract as the
canonical UUID string of UUIDv5 with `NAMESPACE_URL`
(`6ba7b811-9dad-11d1-80b4-00c04fd430c8`) and UTF-8 name
`agent-harness/openshell/exec/<lease_id>/<attempt>`. Use a canonical nonzero
lease UUID and the positive integer attempt in decimal. Rev 14 admits attempt
`1` only. For example, lease `11111111-1111-4111-8111-111111111111` and attempt
`1` give `02b55f27-b2ed-5108-819e-07f7a5552afc`. Pin the derivation and this
example in `vectors/wire.json` alongside mismatched exec IDs, consume name and
workspace bindings, renewal echoes, kill and teardown, and valid and refused
result and anchor cases. Pair a valid stage containing a `tree` symlink and
the Pi image link with a refusal case that adds a second `scratch` symlink.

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

Serve these routes only with LaneExec enforced in an admitting role with
current client, image, policy, interpreter, helper and proxy qualification.
The owner-approved `qualification-api` window under IF-0-SERVE-1 §8 uses
authorization v2 bound to the proxy CN and protection receipt. LaneExec
evidence has its own readiness gate. While
`not_built:host_observation_source` is present, IF-0-SERVE-1 §4.5 keeps the API
in drain with **no listener**, so all new routes are unserved. Held claims
and capacity follow existing expiry, destruction and release barriers. The
paired cleanup-only interceptor permits only intent-bound `DeleteSandbox`
(§8.3.1).

Release 1 uses `required_images == ["pi-runner"]` and the agent-toolkit
identity. The `implementation/patch` outcome is specified for hermetic
integration. Its live admission requires a later separately qualified
image set. Register the Pi image against the closure in
Consiliency/agent-toolkit#114, including the `/usr/bin/python3` path and SHA-256.
The existing Pi image supplies `python3`. The coordinator scripts preserve
the 16-file toolkit `remote-inner.mjs` closure.
EXT-OPENSH follows Unit 7 Track A's source freeze. Track B starts production
with one release, R′, after R′'s independent review, new proxy-protection
receipt and LaneExec qualification window. PREP and LIVE require separate
owner authorization.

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
pairs and symlink ancestors. `run_id` is launch-v1 `PreparedPaths.run_id`, an
`OpaqueId` that starts with an alphanumeric character and cannot collide with
the dot-prefixed `.stage-` or `.laneexec-` siblings.
`kind` is `dir`, `file` or `symlink`. A directory carries zero
bytes and a null digest. Directories and files use the low nine POSIX mode
bits. Files carry raw bytes. Symlinks carry raw target bytes and null mode.
Keep isolated Git metadata. The Pi `image_links` record below is the only
permitted `scratch` symlink. `inputs` carries no symlinks. `tree` symlinks
follow the tree-manifest rules as raw target bytes. Commit, stage-in,
`verify` and `collect` never follow them, and the receiver creates them
without following.
[Snapshot digest](../../../phase-loop-runtime/src/phase_loop_runtime/launch_snapshot.py#L852-L853),
[snapshot materialization](../../../phase-loop-runtime/src/phase_loop_runtime/launch_snapshot.py#L1292-L1297).

The coordinator streams uploads into `stage.part` in its 0700
lease/generation directory.
At commit, validate framing, paths, modes, inputs, bounds, count, length and
stream digest in one pass through the held descriptor. Fsync and atomically
publish `stage.committed` as 0400. A framing or path violation returns
`invalid_request` at commit and publishes nothing.

Inputs are `config.blob`, `template.blob`, `envelope.blob`,
`controller.blob`, `snapshot.blob`, `landlock-policy.bin`, and
`seed-manifest.json` when a seed exists. `inputs/landlock-policy.bin` is the
restriction manifest and `manifest_sha256` is its SHA-256. The trusted launch
chain reads the admitted inputs and restricts workload access from this root
to the read-only manifest. `snapshot_sha256` commits to the raw descriptor.
Verify its content digest over the staged tree with the existing tree-manifest
rules. `seed_sha256` commits to the raw seed manifest or is null. Verify seed
contents and separately registered scratch image links.
Use held descriptors, the admitted prepared paths, verified execution UID
and registered restriction policy.

Limits are 1 MiB per JSON body or input blob, 32 KiB per record header,
2 GiB and 500,000 records for the framed stream, and the admitted snapshot,
seed and storage bounds. The existing snapshot and seed ceilings apply
independently of the aggregate stream bound.

### Coordinator-owned guest channels

The coordinator uses its own stock exec channels to run the ai-stack-owned,
SHA-256-pinned `receiver`, `verify`, `probe` and `collect` scripts through the
registered image interpreter as `/usr/bin/python3 -I -S -c <script>`. Require
empty environment overrides, no TTY and `no_login_shell:true`. Channel IDs use
ai-stack's `REQUEST_ID_NAMESPACE` (`6f1c6d2e-7a43-5b0e-9a1d-504c0de5a17e`)
with the UTF-8 name `<lease_id>/<generation>/<channel>[/<n>]` in UUIDv5. These
are separate from the one client `exec_id`.

Stage-in runs as exec UID 10001. The receiver checks its effective UID
before creating paths. New files and directories get their required ownership
at creation without `chown`. The image creates the sandbox account and
creates `/work` as `10001:10001` with mode 0700, then selects that account
with `USER 10001:10001`.
[Toolkit Dockerfile:61–65](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/image/Dockerfile#L61-L65),
[Dockerfile:79](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/image/Dockerfile#L79).

For OpenShell LaneExec, revision 14 supersedes the launch-v1
`x-seed.provisioning` clause that `/work` and `/work/<run_id>` are root-owned.
`/` is root-owned. `/work`, `/work/<run_id>` and the handoff root are real
0700 directories owned by the exec UID. A launch-v1 text erratum follows
separately.
[Launch-v1 provisioning](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json#L483).

After host commit, persist `stage_in_intent` before sending the staged bytes
over the qualified coordinator channel. Use `ExecSandboxInteractive` for
streaming stdin or an explicitly selected, separately qualified chunked
unary `ExecSandbox` mode. The receiver revalidates the framing, fsyncs the
private 0700 `/work/.stage-<generation>/` tree and atomically renames it to
`/work/<run_id>/`. It creates `/work/.laneexec-<generation>/` as the 0700
publisher handoff root, owned by the exec UID and subject to the same
real-directory and ancestor rules as scratch. It is a sibling of the run
directory. The restriction manifest excludes that root from the writer
domain, including by omitting ancestor grants that would cover it. The
`uploaded` reply requires a stage-in receipt matching the committed count,
length and stream digest and binding the tree digest.

### Pi writer staging and collection

Stage-in provisions these properties. The arm-time `verify` exec checks the
staged inputs before dispatch, and `collect` checks the export outcome and
the paths it reads.

1. `/work/<run_id>/scratch` is a real directory owned by exec UID 10001 with
   mode 0700. Every path component is free of symlinks. Ancestors are owned
   by root or the exec UID and disallow group and other writes. Stage-in
   leaves `<scratch_path>/handoff.patch` absent, and `verify` checks that it
   is still absent before arming.
   [Toolkit writer-transfer.mjs:122–148](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/writer-transfer.mjs#L122-L148).
2. Seed entries, including `writer-input.json`, are regular files without
   symlinks, owned by the exec UID. Executable entries use mode 0700 and
   other entries use 0600. Create missing parent directories as mode 0700
   under the same UID. Provision the registered template's `image_links`
   separately from the seed set. The single permitted `scratch` symlink has
   `root:"scratch"`, `path:"opt/agent-toolkit/pi-agent/npm"` relative to
   `scratch_path`, `kind:"symlink"` and `mode:null`. Its payload is the exact
   UTF-8 target `/opt/agent-toolkit/pi-agent/npm`. Commit and stage-in refuse
   every other `scratch` symlink record and every `inputs` symlink record.
   `verify` checks the link and target against those exact values.
   [Toolkit openshell-image.mjs:104–118](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/engines/openshell-image.mjs#L104-L118).
3. The prepared `git_overlay` `tree_path` has a self-contained `.git`
   directory. `HEAD` equals the admitted writer base commit `B` at arm.
   Commit, stage-in and `verify` refuse `objects/info/alternates`,
   `objects/info/http-alternates`, `shallow` and `objects/info/grafts` under
   `.git`.
   [Toolkit writer-bundle.mjs:247](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/writer-bundle.mjs#L247).
4. On `bundle`, `collect` requires `<scratch_path>/handoff.patch` to be a
   single-link regular file with mode 0600. The exporter fsyncs the file
   and its directory before the publisher seals the result. Collect checks
   the file through held descriptors and verifies its length and digest
   against the publisher's commitment. On `no-change`, `deletions-only` or a
   failed export, collect requires the path to be absent.
   [Toolkit writer-bundle.mjs:646](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/writer-bundle.mjs#L646).

## Restricted dispatch through the Unit 6b method proxy

With OpenShell v0.1.4, the **Unit 6b method proxy** enforces single dispatch
under the topology ai-stack qualifies. Keep the gateway behind that fence,
stock `exec_claimed` false, and public `StartSandbox` and `StopSandbox` denied.

`POST G/exec` arms the committed generation with
`{exec_id,workspace,workdir,stage_sha256,raw_envelope_sha256,helper_path,helper_sha256,manifest_sha256,argv_sha256,start_budget_ms,proposal_cap_bytes,return_budget_ms}`.
Require `exec_id == exec_request_id(lease_id, 1)`, or return `invalid_request`.
`argv_sha256` is SHA-256 of the RFC 8785 array of strings from stock
`ExecSandboxRequest.command`. Guest delivery of that array through stock's
`bash -c` path is pending a LIVE argv-fidelity proof, including a byte-exact
element containing shell metacharacters.

Bind the exact registered image digest and its read-only helper path. At arm,
the coordinator's pinned read-only `verify` exec rehashes the staged tree,
manifest and installed helper. Bind a canonical workdir at or below
`/work/<run_id>` using the staged run ID. The proxy checks the decoded prefix
`[helper_path,"--policy","/work/<run_id>/inputs/landlock-policy.bin","--"]`
using the qualified image's helper path and the run ID from that workdir.
Consume matches the stock sandbox name, workspace, exact workdir and full
argv digest to the arm. The admitted chain rechecks the staged inputs at
consumption. Arm returns
`digest_mismatch` without arming if the stage is uncommitted, the stage-in
receipt is missing, or the tree, stage, envelope, manifest or registered
helper bindings differ. Client fields supply expectations. The registry
and committed stage supply authority.

Reply `{outcome,exec_id}` with `outcome` in `armed,dispatched,settled`.
At arm, fix the start deadline at the earlier of `coord_not_after` and the
admitted start deadline. For the latter, use coordinator receipt time plus
`start_budget_ms`, capped by `X-Deadline-Ms`. Consume returns `expired` at the
cutoff. Renewal or exact arm replay cannot extend the arm or mint a new one.

The proxy decodes exactly one uncompressed stock `ExecSandboxRequest` with
at most 4 MiB of payload plus the five-byte gRPC header. Require identity
encoding and end of stream after the message. Refuse unknown and reserved
fields. Require the stock sandbox name, named workspace, request
ID, armed argv and workdir, empty environment overrides and stdin, no TTY,
zero rows and columns, and `no_login_shell:true`. Require a positive execution
timeout within the consume reply's `rem_s` and admitted deadline. Client
`ExecSandboxInteractive` and `CreateSshSession` are denied on LaneExec leases.
The confirmed reservation-scoped Pi bridge uses only TCP-target `ForwardTcp`.
The LaneExec shim uses placement and launch calls, makes zero client
`ExecSandbox` or `Upload` calls, and attaches to the bridge after
`awaitClaim()`. The direct toolkit route uploads first and then issues one
non-interactive `sandbox exec`.
[Toolkit confirmation, Consiliency/agent-toolkit@275079f9](https://github.com/Consiliency/agent-toolkit/commit/275079f96e87539332c7a4bf94c99ea309cf3462).

Before forwarding, the proxy calls `POST /v1/laneexec/consume` with
`{owner,client,sandbox,workspace,workdir,exec_id,argv_sha256}`. Copy `sandbox`
and `workspace_scope.workspace` from the decoded stock request as `sandbox` and
`workspace`, and take `exec_id` from `request_id`. Only the enrolled
clientAuth proxy leaf with configured CN `openshell-method-proxy` and
verified `OU=proxy` may call consume. The leaf's rev-14 authority is scoped
to that operation. The owner and client come from the verified downstream
certificate. The coordinator resolves the stock name
`sbx-<lease_id>` and workspace within that owner/client binding to its
recorded `sandbox_id`. It atomically spends the matching arm, records
`dispatched` and returns
`{outcome:"dispatch",lease_id,generation,sandbox_id,exec_id,rem_s}` once.
Forward the original stock request bytes only after that reply and the
timeout check. Refuse duplicate consumes. The proxy attempts consume and
forwarding at most once each.
After consume spends the arm, a missing verified result
is uncertain with the claim retained, including when the proxy stops before
forwarding. The spend carries no zero-start or rollback authority.
ai-stack qualifies the proxy-to-Unit-5 authority for production and the
owner-run window.

`POST G/renew` uses the existing generation-bound `RenewRequest` and
`RenewReply` fields verbatim. Apply the coordinator deadline and grant
ceilings, with at most one grant per operation ID and sequence. `GET G` returns
`{lease_id,generation,sandbox_id,state,writers_ended,init_pidfd_exited,coord_now,coord_observed_expiry,cleanup_debt}`.
`POST G/kill` takes an empty object and returns the binding identifiers plus
`KillResult`. Cancellation closes dispatch and uses the same kill path.

### Release 1 teardown evidence

After collecting the result of a settled dispatch, or on kill, the coordinator
uses the existing fence, delete and exact-UUID destruction barrier. Natural
completion reaches this barrier through destruction of the bound sandbox.
The two booleans attest separate, sandbox-scoped predicates of the same
trusted host attribution source for the lease, generation and single exec.

- `writers_ended` is true only when the attributed cgroup subtree is
  affirmatively gone by complete, contained and stable traversal.
- `init_pidfd_exited` is true only when the attributed launcher/VMM and
  supervisor slots are both gone by recorded identity on the same boot.
  The field retains its name for compatibility and denotes sandbox
  destruction. Host pidfds identify host tasks only.

Both stay false while the sandbox lives or when trusted attribution is
unavailable. While `not_built:host_observation_source` is present (Stage 1),
both are unproven, `cleanup_debt` remains true and charges stay held.
`GET G` may include the diagnostic `teardown_basis`.
Its values are `destroyed` when both predicates are proven and `unobservable`
when trusted attribution is unavailable. Omit it while awaiting evidence.
`cleanup_debt` remains true until the existing release barrier passes, with
stock `NOT_FOUND`, complete inventory absence and trusted host evidence of
destruction. The guest probe and stock exec exit inform settlement only.
Harness publication requires both positive teardown predicates independently
of result validation. Coordinator readback can proceed once the verified
copy is available, before teardown evidence arrives.

## Bounded result readback

Settle on a publisher seal with the advisory guest `probe` reporting that
the dispatch has ended, or on the hard bound from consume, execution timeout
and grace allowance. Deadline-only settlement yields `ack_missing`.
After settlement, the pinned `collect` exec transfers the private handoff
root as framed records into the coordinator sink. Create private 0400 files
exclusively through held descriptors, fsync them and check link count, length
and digest against the metadata. Keep the immutable copy under the
generation's hold, readable through sandbox destruction until the return
deadline.

`GET G/exec/{exec_id}/result` returns
`{schema,client,lease_id,generation,sandbox_id,reservation_id,request_id,exec_id,coord_now,return_not_after,result,artifacts}`.
Use the provisional schema identity `bounded_worker_result.v1`. The coordinator
validates `result` against rev 14's closed `$defs/WorkerResult`, checks
`journal_complete:true`, the `JournalAnchor` and bound attempt identity, and
serves the RFC 8785 representation from the host sink. The anchor comes only
from the publisher's positive terminal append acknowledgement. A readable
JOURNAL row or stock stream cannot supply a missing acknowledgement.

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
It requires a locked, positive check that no `stage_in_intent` exists for the
generation. Once that intent exists, unresolved subsequent staging outcomes
map to `unknown` with the claim retained. Divergent replay keeps the
explicit `duplicate_binding` disposition and also retains the claim.

Missing or unverified acknowledgement is uncertain with the claim retained.
`artifact_unavailable`, corrupt evidence or `retention_expired` after a
verified acknowledgement maps to `sandbox_launch_audit_failed`. An expired
readback without verified acknowledgement stays uncertain. Invalid proposal
data maps to `sandbox_launch_result_invalid`. A verified absent or withheld
proposal stays empty. Exercise both writer positives and the refusal matrix
through the harness entry points with hermetic effects before live qualification.

## Pending LIVE qualification and harness follow-up

The owner-authorized R′ window must verify stock argv fidelity for the
publisher chain and coordinator scripts, request-ID at-most-once behavior,
coordinator exec authorization, the receiver's effective UID, the selected
stage-in transport's stdin fidelity, guest Landlock scoping (ABI ≥ 6) and
publisher isolation. Verify that the pre-dispatch listener inventory has no
file-serving listener. Qualify the trusted host attribution before accepting
destruction predicates. These are pending LIVE evidence.

**Forward note for Consiliency/agent-harness#2586.** The
`bounded_worker_result.v1` record shape remains provisional until the SL-2
consumer and rev-14 freeze settle its closed schema. Q7 selects the
rev-14 `$defs/WorkerResult` for coordinator validation of `result`, with
the harness responsible for JOURNAL and evidence verification. The harness
integration must retain the authenticated copy across sandbox destruction
and require teardown evidence before publication.
