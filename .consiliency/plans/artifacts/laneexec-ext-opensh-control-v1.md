# EXT-OPENSH LaneExec control plane

Contract proposal for Consiliency/agent-harness#2148 and ViperJuice/ai-stack.
Uses the [frozen LANEHANDOFF design](laneexec-admission-handoff-v1.md) §§3–5 and §7,
SHA-256 `8dd30675abf517ae70752a629f41faef7f7c5a5d8f79da254d3155d40edc397e`.
This revision incorporates the [Q1–Q8 answers](https://github.com/ViperJuice/ai-stack/blob/a8abf382e0f488e9aad8d7aa9ea74c3153b64b1b/plans/artifacts/extopensh-q1-q8-answers.md)
and [Unit 7 phase plan](https://github.com/ViperJuice/ai-stack/blob/a8abf382e0f488e9aad8d7aa9ea74c3153b64b1b/plans/phase-plan-v17-EXTOPENSH.md)
from ViperJuice/ai-stack#657, with the owner decisions relayed on 2026-12-08.
It resolves the [rev-14 draft findings](https://github.com/ViperJuice/ai-stack/blob/44ce586a161ba791286297dd89fac612e6265794/plans/phase-plan-v17-EXTOPENSH.md#rev-14-draft-findings)
against the same inputs.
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

- Emit the new closed types only into `coordinator-v1.schema.json` using `phase-loop-runtime/scripts/emit_placement_contract.py`. The BAML source and generated TypeScript stay byte-identical.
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
| `KillResult` | `{ok,writers_ended,init_pidfd_exited,coord_now,code}` with booleans for the first three fields and a finite coordinator time. The route uses a flat reply with the binding tuple. ai-stack names the corresponding class `LaneExecKillResult`. |
| `RenewRequest` | `{lease_id,generation,sandbox_id,renewal_op_id,expected_renewal_seq,op_deadline_coord,max_grant_coord_expires_at}`. Bind the route and sandbox identities, the 32-hex operation ID and the nonnegative sequence. |
| `RenewReply` | `{ok,code,lease_id,generation,sandbox_id,renewal_op_id,expected_renewal_seq,granted_coord_expires_at,rem_s,coord_now,lifetime_exceeded}`. Echo the binding, operation and sequence. Times and durations are finite, `ok` and `lifetime_exceeded` are booleans, and `code` is nullable. |

These vocabularies are closed. `null` below is the JSON null value.

| Field | Values |
| --- | --- |
| `RenewReply.code` | `null`, `renewal_seq_mismatch`, `renewal_deadline_exceeded`, `renewal_capped`, `lifetime_exceeded` |
| `KillResult.code` | `null`, `namespace_still_alive` |
| `WorkerResult.state` | `finished`, `refused` |
| `WorkerResult.refusal` | `null`, `audit_error`, `before_spawn_failed`, `cancelled_before_start`, `capture_settings_invalid`, `device_changed`, `executable_changed`, `inode_changed`, `launch_input_unbound`, `launcher_record_unavailable`, `route_not_qualified`, `scratch_unavailable`, `workspace_changed`, `wrapper_changed` |
| `Termination.reason` | `completed`, `cancelled`, `timed_out`, `failed_to_start` |
| `Termination.signal` | `null`, `SIGKILL` |
| `Termination.by` | `worker`, `harness`, `operator` |
| `ProposalReturn.status` | `absent`, `returned`, `withheld_incomplete`, `withheld_oversized`, `withheld_audit_error`, `withheld_unexplained_change`, `withheld_malformed`, `withheld_evidence_error` |
| `GET G` `state` | `opened`, `receiving`, `committed`, `staged`, `armed`, `dispatched`, `settled`, `collected`, `closed`, `killed`, `expired`, `fenced` |

The wire refusal enum covers the producer's acknowledged terminal refusals.
Use `refused` with a non-null refusal, zero invocations and null termination
and proposal. Use `finished` with a termination and null refusal. Failures
before an acknowledged terminal yield `ack_missing`; invalid acknowledged
metadata yields `artifact_unavailable`. The current capture records
`SIGKILL` on cancellation or timeout and null otherwise.
[Worker producer](../../../phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/patch_return.py#L445-L703),
[bounded capture](../../../phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/base.py#L480-L612),
[JOURNAL vocabulary](../../../phase-loop-runtime/src/phase_loop_runtime/run_status.py#L65-L66).

`BoundaryRefused.reason` can be `launch_input_unbound`,
`cancelled_before_start`, `workspace_changed`, `device_changed`,
`inode_changed`, `executable_changed`, `wrapper_changed` or
`journal_unavailable`. The refusal enum covers all seven acknowledged
values. `journal_unavailable` follows a failed writer and yields
`ack_missing` because it has no acknowledged terminal.
[Boundary callback](../../../phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/base.py#L528-L557),
[spawn checks](../../../phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/patch_return.py#L545-L572),
[writer failure](../../../phase-loop-runtime/src/phase_loop_runtime/convergence/adapters/patch_return.py#L598-L601).

Specify `exec_request_id(lease_id, attempt)` in the schema contract as the
canonical UUID string of UUIDv5 with the standard URL namespace, `NAMESPACE_URL`
(`6ba7b811-9dad-11d1-80b4-00c04fd430c8`) and UTF-8 name
`agent-harness/openshell/exec/<lease_id>/<attempt>`. Use a canonical nonzero
lease UUID and the positive integer attempt in decimal. Rev 14 admits attempt
`1` only. For example, lease `11111111-1111-4111-8111-111111111111` and attempt
`1` give `02b55f27-b2ed-5108-819e-07f7a5552afc`. This preserves the harness's
existing request IDs. ai-stack's `REQUEST_ID_NAMESPACE` comes from its own
durable lifecycle core for stock create and delete IDs and is absent from the
vendored coordinator schema and vectors. Reserve it for coordinator-issued
IDs, including the guest channels below. Exec names start with
`agent-harness/`, a prefix no canonical lease UUID or `-` can produce.
Within `REQUEST_ID_NAMESPACE`, guest channel names have a 32-hex generation
as their second component and at least three components. They cannot equal
`<lease>/create`, `<lease>/delete` or `<lease|->/delete/<sandbox_id>`.
[Harness derivation](../../../phase-loop-runtime/src/phase_loop_runtime/openshell_transport.py#L505-L509),
[ai-stack lifecycle namespace](https://github.com/ViperJuice/ai-stack/blob/c4c8c35e08db885d2d0a35d8ee1770e302bfd9a6/ai_stack/sandbox_coordinator/models.py#L134-L167).

At freeze, pin the derivation and example in `vectors/wire.json`. Cover
consume binding and deadline, both 202 replies and their replay cases,
expiry during staging or verify, late receipts, boot change, renewal and
kill reply/error variants, invalid enums, status and teardown, and result
and anchor cases. Include an accepted consume with a 45-second lease TTL,
a 40-second grant remainder, a 90-second lifetime remainder, a 65-second
admitted remainder and a 60,000 ms timeout. A 65,001 ms timeout under the
same bounds refuses before spending. The appendix lists the symlink boundary
vectors.

All new bodies are closed UTF-8 JSON with unique keys and finite values,
bounded to 1 MiB per JSON body.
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
`X-LaneExec-Selection` header value. Recheck qualification on every call
except `POST G/kill` and `GET G`, which require authority and matching
binding even after qualification lapses. The reserve CLI and launch service
share the qualified coordinator and stock exec-channel construction. The stock
review backend is a separate route.

## IF-0-SERVE-1 and Release 1

Serve these routes with LaneExec enforced in an admitting role. Apply
current client, image, policy, interpreter, helper and proxy qualification
as specified above.
The owner-approved `qualification-api` window under IF-0-SERVE-1 §8 uses
authorization v2 bound to the proxy CN and protection receipt. LaneExec
evidence has its own readiness gate. While
`not_built:host_observation_source` is present, IF-0-SERVE-1 §4.5 keeps the API
in drain with **no listener**, so all new routes are unserved. Held claims
and capacity follow existing expiry, destruction and release barriers. The
paired cleanup-only interceptor permits only intent-bound `DeleteSandbox`
(§8.3.1).

With `mode="enforced"`, a Release-1 coordinator treats every lease as
LaneExec, including before `POST G`. All client exec dispatch requires
consume, so the direct toolkit route cannot run there. Release 1 uses
`required_images == ["pi-runner"]` and the agent-toolkit identity. The
`implementation/patch` outcome is specified for hermetic
integration. Its live admission requires a later separately qualified
image set. Register the Pi image against the closure in
Consiliency/agent-toolkit#114. Bind `/usr/bin/python3` to its resolved target
path and the SHA-256 of that regular file. The registered entry may be a
symlink resolving to that exact pinned target. PREP verifies the path and
digest against the image receipt.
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
| `POST G/stage/commit` | `{sha256}` | 202 `{outcome:"staging"}`, 200 `{outcome:"uploaded",sha256}` or the recorded 200 `confirmed_empty` reply |

The harness generates the generation and `exec_id`. Each lease has at most
one generation and one dispatch. A second generation yields `duplicate_binding`.
Closed, killed and expired generations cannot reopen. Open preserves the lease
and lifetime ceilings. Its `rem_s` is `coord_not_after - coord_now`.
Stage writes are contiguous and bounded to 512 KiB decoded per chunk.
An exact retry returns the original binding, committed receipt or current
offset. A divergent retry yields `duplicate_binding`. Once commit accepts
the stream, an exact `POST G/stage` replay returns
`{outcome:"receiving",next_offset:byte_length}` while commit is pending or
after a recorded refusal. Once uploaded, it returns the original `uploaded`
receipt. These replays keep the stream closed to writes. Poll commit for
its disposition.

### Commit and arm continuation

Durably accept at most one commit and one arm operation per generation.
Key each by the authenticated owner/client, lease, generation and route,
with the RFC 8785 request body as the immutable match. The commit matches
the declared stage SHA-256 and complete byte count. The arm matches the
validated stage receipt and all arm fields. Recheck authorization and
qualification on each replay. Different bodies for a recorded operation
yield `duplicate_binding`. Changing a call deadline does not change the
binding or extend either operation.

Commit freezes the received stream and can return a closed 202
`{outcome:"staging"}` during validation or stage-in. Arm can return a closed
202 `{outcome:"verifying"}` until its read-only verify completes. Each 202
contains only `outcome` and must be sent within the call allowance. Exact
replays observe the same job, returning 202 while pending and 200 when the
receipt or verified arm is durable. Replay the recorded terminal disposition,
including `confirmed_empty` for a pre-intent commit refusal, 409
`digest_mismatch` after verify, or `fenced` or `expired` for unresolved effects.
Only an operation accepted for a 202 or 200 reply occupies the slot. A
synchronous refusal before acceptance leaves no operation record. Persist
acceptance before sending the response, so a lost response or concurrent
replay attaches to the same job. Each guest effect has one durable intent
and deterministic channel ID. Keep the matching body and terminal disposition
for the replay window.

The 30-second HTTP deadline bounds the call. Accepted work continues within
the current lease expiry and the generation's maximum lifetime. Stage-in
also obeys the admitted byte and record caps. Verify obeys the fixed arm
cutoff, the admitted deadline set at first arm acceptance. Client replay
uses the original remaining caller allowance.
At lease expiry or a boot change, stop pending work and expire and fence the
generation. An unfinished arm or a commit past `stage_in_intent` then
replays as 409 `expired`. An accepted commit before intent records
`confirmed_empty` under the rule below.
Cancellation or fencing stops work through the same cleanup path. Late
receipts cannot publish an upload or arm. An unresolved effect after
`stage_in_intent` retains the claim until the existing teardown barrier.

A coordinator restart in the same boot fences any generation with an
intent missing its durable receipt or verify result. Subsequent replays
report `fenced`. Recovery leaves recorded guest effects spent and never
resends them.

The held upload format, guest layout and writer invariants are defined in the
[staging and Pi writer appendix](laneexec-ext-opensh-pi-staging-v1.md).

### Coordinator-owned guest channels

The coordinator uses its own stock exec channels to run the ai-stack-owned,
SHA-256-pinned `receiver`, `verify`, `probe` and `collect` scripts through the
registered image interpreter as `/usr/bin/python3 -I -S -c <script>`. Require
empty environment overrides, no TTY and `no_login_shell:true`. Channel IDs use
ai-stack's `REQUEST_ID_NAMESPACE` (`6f1c6d2e-7a43-5b0e-9a1d-504c0de5a17e`)
with the UTF-8 name `<lease_id>/<generation>/<channel>[/<n>]` in UUIDv5. These
are separate from the one client `exec_id`.
Each script must fit within `MAX_ARG_STRLEN` (131,072 bytes) after the
stock `bash -c` join, including the terminating NUL of the resulting
argument. Record the pinned script hashes and size boundary vectors. The
post-join size vectors are indicative until LIVE verifies stock quoting.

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
manifest and installed helper. It resolves `/usr/bin/python3`, checks the
resolved path against the image registration, and hashes the held regular
target's bytes against the interpreter pin. Bind a canonical workdir at or below
`/work/<run_id>` using the staged run ID.
Non-canonical `workdir` (`.`/`..` segments, empty segments) is refused.
The proxy checks the decoded prefix
`[helper_path,"--policy","/work/<run_id>/inputs/landlock-policy.bin","--"]`
using the qualified image's helper path and the run ID from that workdir.
Consume matches the stock sandbox name, workspace, exact workdir and full
argv digest to the arm. The admitted chain rechecks the staged inputs at
consumption. Arm returns
`digest_mismatch` without arming if the stage is uncommitted, the stage-in
receipt is missing, or the tree, stage, envelope, manifest, helper or
interpreter bindings differ. Client fields supply expectations. The
registry and committed stage supply authority.

Return 202 `{outcome:"verifying"}` while verification is pending. Once verified,
return 200 `{outcome,exec_id}`. Use `armed` before consume, `dispatched`
after consume and `settled` after settlement, including on a replay in
`collected` or `closed`.
At first arm acceptance, derive the admitted deadline from that receipt's
`coord_now + start_budget_ms / 1000`, capped at the absolute maximum-lifetime
ceiling. Require a positive `start_budget_ms`. It covers verification,
dispatch and worker execution. The harness sets it to at least the remaining
execution allowance plus verification and dispatch overhead. The renewable
grant and `X-Deadline-Ms` each have their own cutoff. Consume requires a
verified arm before the admitted deadline and returns `expired` at or after
it. Renewal and replay preserve the fixed admitted deadline.

The proxy decodes exactly one uncompressed stock `ExecSandboxRequest` with
at most 4 MiB of payload plus the five-byte gRPC header. Require identity
encoding and end of stream after the message. Refuse unknown and reserved
fields. Require the stock sandbox name, named workspace, request
ID, armed argv and workdir, empty environment overrides and stdin, no TTY,
zero rows and columns, and `no_login_shell:true`. Require a valid positive
stock `execution_timeout` duration. Deny client
`ExecSandboxInteractive` and `CreateSshSession` on every enforced lease.
The confirmed reservation-scoped Pi bridge uses only TCP-target `ForwardTcp`.
The LaneExec shim uses placement and launch calls, makes zero client
`ExecSandbox` or `Upload` calls, and attaches to the bridge after
`awaitClaim()`. The direct toolkit route, available outside enforced
coordinators, uploads first and then issues one non-interactive `sandbox exec`.
[Toolkit confirmation, Consiliency/agent-toolkit@275079f9](https://github.com/Consiliency/agent-toolkit/commit/275079f96e87539332c7a4bf94c99ea309cf3462).

Before forwarding, the proxy calls `POST /v1/laneexec/consume` with
`{owner,client,sandbox,workspace,workdir,exec_id,argv_sha256,execution_timeout_ms}`.
Copy `sandbox` and `workspace_scope.workspace` as `sandbox` and `workspace`,
and take `exec_id` from `request_id`. Convert the stock timeout to
`execution_timeout_ms` by rounding up to whole milliseconds. Use a
positive safe JSON integer. Only the enrolled
clientAuth proxy leaf with configured CN `openshell-method-proxy` and
verified `OU=proxy` may call consume. The leaf's rev-14 authority is scoped
to that operation. The owner and client come from the verified downstream
certificate. The coordinator resolves the stock name
`sbx-<lease_id>` and workspace within that owner/client binding to its
recorded `sandbox_id`.

At the atomic consume decision, compute `rem_s` as the smaller of the time
remaining to the generation's maximum-lifetime ceiling and the time
remaining to the admitted deadline. Require a live renewable grant and a
positive `rem_s`. Return 409 `expired` when either requirement fails.
If `execution_timeout_ms` is nonpositive or exceeds
`rem_s * 1000`, return 422 `invalid_request` and leave the arm
unspent. Otherwise spend the matching arm in the same transaction, record
`dispatched` and return
`{outcome:"dispatch",lease_id,generation,sandbox_id,exec_id,rem_s}` once.
During execution, renew, expiry and fencing enforce the renewable grant.
Forward the original stock request bytes only after the dispatch reply.
Refuse duplicate consumes. The proxy attempts consume and forwarding at
most once each.
After consume spends the arm, a missing verified result
is uncertain with the claim retained, including when the proxy stops before
forwarding. The spend carries no zero-start or rollback authority.
ai-stack qualifies the proxy-to-Unit-5 authority for production and the
owner-run window.

`POST G/renew` uses the existing generation-bound `RenewRequest` and
`RenewReply` fields. For a new grant require `coord_now < op_deadline_coord`
and apply the TTL, previous-grant, caller and lifetime ceilings. Exact
replays observe the original grant without extending it. Report its remaining
time at the reply's `coord_now`. Divergent replays yield 409 `duplicate_binding`.
After authority, request and boot checks, evaluate fence, lifetime ceiling,
ordinary expiry, replay, sequence, operation deadline and grant cap in that
order. Cover this precedence in the freeze vectors.

For a matching renew, return 200 `ok:true,code:null,lifetime_exceeded:false`
on grant. Return 200 `ok:false` for sequence mismatch, the request's elapsed
coordinator deadline, a capped grant or the same-boot maximum lifetime, using the
corresponding `RenewReply.code`. Echo the binding, operation and sequence.
On refusal use `granted_coord_expires_at:0,rem_s:0`. When a grant reaches
the lifetime ceiling, a subsequent renew with a new operation ID that
reaches the grant cap check returns `code:"renewal_capped",lifetime_exceeded:true`
while the grant remains in effect.
Once `coord_now` reaches the lifetime ceiling, record `expired` and use
`code:"lifetime_exceeded",lifetime_exceeded:true` for a bound renew. Other
admission operations map that ceiling to HTTP 409 `expired`.
Use HTTP `LaneExecError` for authority or
qualification refusal, absent or mismatched binding, a boot change,
ordinary expiry or fencing, invalid input, or the elapsed HTTP deadline.
Map the existing adapter's `lease_fenced` to HTTP 409 `fenced`.
[Harness renewal outcomes](../../../phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py#L1331-L1465).

`GET G` returns
`{lease_id,generation,sandbox_id,state,writers_ended,init_pidfd_exited,coord_now,coord_observed_expiry,cleanup_debt}`.
Report the last durable generation state. During `staging` the state is
`receiving` or `committed`; during `verifying` it is `staged`.

`POST G/kill` takes `{}` and returns a flat 200 reply
`{lease_id,generation,sandbox_id,ok,writers_ended,init_pidfd_exited,coord_now,code}`.
After a bound kill is durably accepted, use `ok:true,code:null` when both
witnesses are proven and `ok:false,code:"namespace_still_alive"` while
evidence remains pending. Missing authority, missing or mismatched binding,
invalid input and expired HTTP allowance use the shared `LaneExecError`
table. The adapter's local `kill_failed` fallback is outside the wire enum.
Allow bound cleanup of expired and fenced generations. Repeating kill in
`killed` or `closed` is idempotent and returns 200 with current witnesses.
Cancellation closes dispatch and uses the same kill path.
[Harness kill outcomes](../../../phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py#L1467-L1506).

### Clock domain

`rem_s` is a duration in seconds computed with the coordinator's
`CLOCK_MONOTONIC`. All coordinator instants, including every `*_coord*`
value, `coord_now`, `coord_not_after` and `return_not_after`, use that clock.
Persist those instants with the coordinator `boot_id`. `CLOCK_MONOTONIC`
excludes suspended time. A boot change, detected suspend or unverifiable
clock continuity expires the generation before further work. Return 409
`expired` for stale timed requests and readback, with the recorded
`confirmed_empty` commit replay as the pre-intent exception. Cleanup uses
current observations. No boot identifier is needed on the wire.

`coord_observed_expiry` is the last durably accepted generation expiry
(`coord_not_after`) observed in the current boot, including committed grants.
`G/renew` updates that monotonic expiry and the lease's wall-clock
`expires_at` in the same transaction, under the lease lifetime ceiling.
Derive the wall time from the same sampled remaining duration using the
coordinator's wall clock. A v1 lease-only renewal does not move the
generation expiry. Generation expiry fences the lease even if its wall-clock
`expires_at` is later.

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
root as framed records into the coordinator sink. For Pi, `collect` reads
the publisher's `export_outcome` in the sealed handoff-root metadata. The
publisher preserves the writer manifest's `bundle`, `no-change` or
`deletions-only` value, or records `failed` on an explicit export failure.
This field is private collector metadata.
Collect applies the [patch invariant](laneexec-ext-opensh-pi-staging-v1.md#pi-writer-staging-and-collection)
and reports the verdict and any verified length and digest. With the
terminal acknowledgement established, a failed `handoff.patch` check
yields 503 `laneexec_result_unavailable` with
`artifact_unavailable` and maps to `sandbox_launch_audit_failed`.

Create private 0400 files exclusively through held descriptors, fsync them
and check link count, length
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
`LaneExecErrorCode` is exactly the codes on HTTP error rows below.
`LaneExecReason` is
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
| HTTP operation deadline elapsed | 504 `deadline_exceeded` |
| Synchronous invalid input or cap refusal | 422 `invalid_request` |
| Digest or arm binding check fails | 409 `digest_mismatch` |
| Divergent replay or second dispatch | 409 `duplicate_binding` |
| Accepted commit refused before stage-in intent | 200 `{outcome:"confirmed_empty",code:"sandbox_launch_upload_refused",rollback_cause:"upload_refused_empty"}` with optional `cause` |
| Commit accepted, staging incomplete | 202 `{outcome:"staging"}` |
| Arm accepted, verification incomplete | 202 `{outcome:"verifying"}` |
| Result still pending | 202 `{outcome:"pending",exec_id}` |
| Settled without acknowledgement | 503 `laneexec_result_unavailable`, `ack_missing` |
| Acknowledged result with a missing, pruned or corrupt artifact | 503 `laneexec_result_unavailable`, `artifact_unavailable` |
| Readback at or after `return_not_after` | 503 `laneexec_result_unavailable`, `retention_expired` |

### Commit refusals and rollback

Any commit durably accepted for 202 that ends in refusal before
`stage_in_intent` records the 200 `confirmed_empty` reply. This includes
asynchronous validation failure, kill, expiry and boot change. Under the
same lock used to append `stage_in_intent`, verify its absence in durable
state, close the accepted commit against any later intent and persist its
one terminal reply in that transition. Only `POST G/stage/commit` returns
this reply. An authorized exact replay returns the recorded bytes, including
across a boot change. The optional `cause` is one of `validation_failed`,
`kill`, `expiry` or `boot_change`. Omit it when no listed cause applies.
It is diagnostic only. At freeze, include one vector per cause, each with
202 acceptance, the recorded 200 reply and an exact replay.

For commit, 422 `invalid_request` is reserved for a synchronous refusal.
It records no operation and consumes no commit slot. The harness maps it
to an `unknown` upload outcome with code `sandbox_launch_upload_refused`
and retains the claim. After intent, an unconfirmed terminal effect
fences the generation and records `fenced` or `expired` at expiry.
A commit or arm whose final observation is 202, a lost response, `fenced`
or `expired` is `unknown` and retains the claim. Divergent replay remains
`duplicate_binding` and also retains the claim.

On authenticated `confirmed_empty`, the harness attempts local rollback
with `upload_refused_empty`. If the existing claim guards allow rollback,
the launch returns `sandbox_launch_upload_refused`. If rollback cannot
complete, the launch stays uncertain and retains the claim. Subsequent
lease release follows the ordinary path. The coordinator requires confirmed
destruction before freeing capacity.
[Harness upload disposition](../../../phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py#L1952-L1985),
[release gate](../../../phase-loop-runtime/src/phase_loop_runtime/sandbox_placement.py#L4369-L4383).

Missing or unverified acknowledgement is uncertain with the claim retained.
`artifact_unavailable`, corrupt evidence or `retention_expired` after a
verified acknowledgement maps to `sandbox_launch_audit_failed`. A 409
`expired` readback, including after a boot change, is uncertain and retains
the claim. A retention expiry without verified acknowledgement also stays
uncertain. Invalid proposal data maps to `sandbox_launch_result_invalid`.
A verified absent or withheld proposal stays empty. Exercise both writer
positives and the refusal matrix through the harness entry points with
hermetic effects before live qualification.

## UNVERIFIED stock behaviour (LIVE gates)

The separately authorized R′ window must verify each of the following.

- Argv fidelity through `bash -c` for the publisher chain and the four scripts.
- `request_id` at-most-once behavior and cross-method deduplication semantics.
- Stock exec authorization for the coordinator principal.
- Receiver effective UID 10001.
- Stdin fidelity for the selected stage-in transport.
- Guest Landlock ABI ≥ 6 and isolation of the private publisher root.
- Absence of pre-dispatch guest listeners.
- Trusted host attribution for the destruction predicates.

## Harness follow-up

**Forward note for Consiliency/agent-harness#2586.** The
`bounded_worker_result.v1` record shape remains provisional until the SL-2
consumer and rev-14 freeze settle its closed schema. Q7 selects the
rev-14 `$defs/WorkerResult` for coordinator validation of `result`, with
the harness responsible for JOURNAL and evidence verification. The harness
integration must retain the authenticated copy across sandbox destruction
and require teardown evidence before publication.
