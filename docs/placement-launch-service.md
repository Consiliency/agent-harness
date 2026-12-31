# Placement launch service (`agent-harness-launch`)

`agent-harness-launch` is the process boundary and in-process launch service through which
`agent-harness` and `agent-toolkit` prepare, launch, inspect and cancel sandboxed workloads
against an already admitted placement reservation (v13 LANEEXEC, `IF-0-LANEEXEC-1`). It
implements placement launch protocol v1, the frozen artifact
`plans/artifacts/v13-LANEEXEC-contract-v1.schema.json` (with `LANEEXEC-v1-errata-1` and
`LANEEXEC-v1-errata-6`), shipped byte for byte as package data at
`phase_loop_runtime/contracts/placement/launch-v1.schema.json`. Its SHA-256 is the wire
identity (`LaunchVersionResponse.protocol_schema_sha256`) that `version` reports alongside
the PLACECLI schema digest (`placement_protocol_schema_sha256`).

Operational bindings that narrow frozen `x-*` prose toward fail-closed behavior without
altering wire bytes live in `plans/artifacts/v13-LANEEXEC-landed-binding.md` (errata 2–5, 7
and 8) and `plans/artifacts/v13-LANEEXEC-errata-5-resolutions.md`. One ruling there is out of
date: E2-3 says enabled placement blocks every concurrent wave. Since agent-harness#2418,
concurrent waves are placed too.

**Live routes are disabled under shipped defaults:**

- `lane_placement` defaults to `"disabled"`;
- `local_pi_runner_launcher` defaults to `"toolkit_interim"`;
- `routes_enabled` defaults to empty (`[]`);
- no production OpenShell backend is registered, `panel_invoker._NONLOCAL_EXECUTION_DRIVER`
  stays false, and `contracts/placement/vectors/policies.json` stays `pending_qualification`;
- no LaneExec qualification record ships with the package;
- E2B stays disabled.

Nothing under shipped configuration connects to a live coordinator or replaces the existing
local execution path.

## Invocation

```sh
agent-harness-launch --client agent-harness|agent-toolkit prepare|launch|status|cancel|version
```

The `--client` flag is required. It alone selects the per-client operator configuration under
`~/.config/agent-harness/placement/<client>.json`, the certificate OU and the client
inventory under `PlacementLifecycle.inventory`. No environment variable selects or overrides
any of them (including `XDG_CONFIG_HOME`, `XDG_STATE_HOME` or any placement-named variable).
`PHASE_LOOP_PLACEMENT_MAX_INPUT_DEPTH` has no effect here: it limits only
`agent-harness-placement` messages (see
[docs/placement-process-cli.md](placement-process-cli.md#input-nesting-limit)).

`--help` prints usage and one line naming the seat resource-caps state (`seat resource caps:
available` or `seat resource caps: unavailable (seat_resource_caps_unavailable)`), leaves
stderr empty and exits 0.

## Messages, `prepare` and exit classes

`prepare`, `launch`, `status` and `cancel` read one UTF-8 JSON object on stdin followed by
EOF (at most 65536 bytes, strict RFC-safe JSON: no duplicate keys, no non-finite or unsafe
numbers, no trailing data; no configured nesting limit). `version` requires empty stdin. Each
schema-valid call writes exactly one compact JSON response line to stdout and leaves stderr
empty.

| Verb | Request / Response `$defs` | Purpose |
| --- | --- | --- |
| `prepare` | `PrepareRequest` / `PrepareResponse` | Allocate the reservation's stable `run_id` (= `attempt_id`) and the prepared `scratch_path` and `tree_path` before `launch`. On `openshell` they are the guest paths `/work/<run_id>/scratch` and `/work/<run_id>/fs<snapshot_root>`. On `local`, `scratch_path` is inside the client's LaneExec state directory and `tree_path` is `snapshot_root` itself. `launch` creates `home` and `out`. |
| `launch` | `LaunchRequest` / `LaunchResponse` | Validate configuration, route, template, lifetime and caps; construct snapshot and optional seed set; admit envelope v2 in the isolated `-I` helper; claim the reservation once (`LeaseFlags.exec_claimed`); run one restricted exec; collect bounded return and write durable terminal state. |
| `status` | `StatusRequest` / `StatusResponse` | Return the durable LaneExec terminal `LaunchResponse` if present, otherwise project live worker JOURNAL state (`queued`, `running`, `cancelling`) or fail closed to `uncertain`. |
| `cancel` | `CancelRequest` / `CancelResponse` | Request cancellation through the verified owner (supervisor socket before start intent, WORKER cancel after start intent). |
| `version` | empty stdin / `LaunchVersionResponse` | Report both protocol schema SHA-256 digests, `config_sha256`, `seat_caps_sha256`, `local_pi_runner_launcher`, `local_link_root`, `seed_root`, common `seed_limits` and registered template summaries. |

| Exit | Meaning |
| --- | --- |
| 0 | Settled: `version`; `prepare` `prepared`; `launch` `finished`; `status` returning a record (active or terminal); `cancel` `cancelled` or `already_terminal`. |
| 10 | Nothing started by this call: `prepare` `refused`; `launch` `refused`; `status` or `cancel` `unknown_attempt`. |
| 20 | An effect may remain: `prepare` `timeout`; `launch` `uncertain`; `cancel` `cancel_pending`. |
| 70 | Internal or protocol failure (`ProtocolError`, invalid configuration, unsafe inventory, corrupt journal or signal interruption). Stdout is absent and stderr carries one closed line such as `agent-harness-launch: protocol_failure schema_invalid` or `agent-harness-launch: placement_config_invalid`. |

Stderr never carries an input value, credential, policy document, path or exception chain.

### `prepare` replay and durability

`prepare` writes its durable prepare record under the reservation's journal lock:

- The same `request_id` with the same canonical body returns the stored `PrepareResponse`
  byte for byte (including after restart), whatever the current caps state is.
- The same `request_id` with a different canonical body refuses with `sandbox_launch_refused`
  and journals nothing.
- An unsettled replay checks the request lock and settle bound first (`timeout` on lock
  timeout, `sandbox_placement_end_reached` at the settle bound) before checking caps.
- When `load_caps()` raises `CapsUnavailable`, a fresh `prepare` refuses
  `sandbox_launch_refused` (exit 10, `paths: null`) without reading reservation state or
  allocating a run (`LANEEXEC-v1-errata-4` E4-1). `status`, `cancel`, `version` and `--help`
  keep working: `version` reports the documented sentinel
  `sha256(b"seat_resource_caps_unavailable")` in `seat_caps_sha256`, and `config_sha256`
  hashes the effective configuration containing that sentinel.
- A launch that rolls back its claim before the first chain process (`x-exec.claim_rollback`)
  may relaunch under a new `request_id` reusing the prepared `run_id` (= `attempt_id`) and
  paths. Any failure at or after the first chain process keeps `LeaseFlags.exec_claimed`;
  later launches refuse `sandbox_launch_exec_claimed`.

## Routes and the L-S7 mapping

Each client may invoke only its own writer routes (`x-client-routes`):

| Client | Workload | Action | `result_kind` |
| --- | --- | --- | --- |
| `agent-toolkit` | `pi-runner` | `execution` | `none` |
| `agent-harness` | `implementation` | `execution` | `patch` |
| `agent-harness` | `leg` | `review` | `result` |
| `agent-harness` | `qualification` | `review` | `result` |

Binding §3 L-S7 defines the closed `(workload, target_kind)` route table. LaneExec ships no
qualification record; local review seats never launch through LaneExec and remain with the
SEATS launcher and its jailed profiles.

| Route (`workload`, `action`, `result_kind`) | Target | Qualification owner | Shipped behavior |
| --- | --- | --- | --- |
| `implementation`, `execution`, `patch` | `local` | ACTIVATE | `lane_placement: "disabled"`; when enabled, a lane launch that reaches admission refuses `sandbox_launch_admission_refused` with diagnostic `launch_input_unbound`, because no lane assignment producer is wired yet. Any other caller is refused at admission until a managed binding and a trusted qualification record exist. A local launch past admission would still refuse `sandbox_placement_capability_unmet`, because production supplies no containment check. |
| `pi-runner`, `execution`, `none` | `local` | ACTIVATE | `local_pi_runner_launcher: "toolkit_interim"` refuses `sandbox_launch_local_route_interim` with zero invocations. |
| `pi-runner`, `execution`, `none` | `openshell` | ACTIVATE | `sandbox_launch_route_disabled` (after image binding; see E7-2). |
| `leg` / `qualification`, `review`, `result` | `openshell` | SEATS (REMOTE) | `sandbox_launch_route_disabled`. |
| `leg` / `qualification`, `review`, `result` | `local` | SEATS launcher (outside LaneExec) | Always `sandbox_launch_route_disabled` from LaneExec. |

In `x-launch-inputs.order`, image allowlist binding precedes activation checks
(`LANEEXEC-v1-errata-7` E7-2): an absent `launch` object leaves the image allowlist empty and
refuses `sandbox_launch_image_refused`. With a matching allowlisted image under shipped
activation defaults, OpenShell refuses `sandbox_launch_route_disabled` and local `pi-runner`
refuses `sandbox_launch_local_route_interim`.

## Providers, egress and credential boundary

Providers name egress policy only; credentials always stay with the requester. Neither the
placement service, the launch service, the templates, the execution environment nor the
sandbox ever holds a model-provider API key, token or refresh token.

- **Zero-egress OpenShell activation (binding §6 E2-2).** For every `openshell` launch,
  `LaunchService` calls `sandbox_placement.openshell_launch_refusal` with the captured
  configuration and the reservation's `config_sha256`, `providers` and `egress_sha256` before
  applying the client `routes_enabled` opt-in. An endpoint-form `pi-runner` provider, a
  non-empty remote baseline, a non-enabled/`unknown` host route state (unless a run-scoped
  `qualification_context` authorizes this exact launch; the shipped entry points pass none),
  or a configuration changed after reserve refuses before snapshot with zero invocations and no claim.
  `launch_input_unbound` maps to `sandbox_launch_admission_refused` with diagnostic
  `launch_input_unbound`.
- **Bridge.** Only remote `openshell` `pi-runner` and `leg` reservations receive a
  `ForwardTcpUnixBridge` socket (unchanged from PLACECLI, `IF-XR-3`). Local reservations
  always have `bridge: null`.
- **Egress grant digest.** Admitted launch envelope v2 binds
  `launch.grants.egress_policy_sha256.sha256` to the bare 64-hex digest stripped of the
  `sha256:` prefix from `Reservation.egress_sha256` (binding §3 L-S8 / PLACECLI P-S2).
- **Offline OpenShell adapter boundary (`LANEEXEC-v1-errata-8` E8-3).** Stock
  `openshell_transport.py` wire types remain unchanged and fail closed for LaneExec OpenShell
  launches. Offline SL-9 tests exercise remote coordinator behavior only through the
  versioned `openshell_laneexec.v1` `remote_effects` seam on `build_launch_service` (default
  `None` in production). `openshell_transport.py` also has a revision 14 LaneExec client
  (`negotiate_laneexec`, `LaneExecGeneration`), but no production code calls it yet.

## Templates and `toolkit_pins`

`launch_routes.register_templates` is the single template registration function:

- Every template record must be canonical UTF-8 RFC 8785 JSON whose SHA-256 is
  `template_sha256`. Naming the wrong target kind or a mismatched `template_sha256` refuses
  with `sandbox_launch_template_refused` and a closed reason.
- Allowed argv slot placeholders are closed per target kind (`tree`, `home`, `out`, `scratch`,
  `run_id`, plus `tree_dest` on `local` and `relay_port`, `relay_endpoint`, `manifest`,
  `manifest_digest` on `openshell`).
- **Frozen local `pi-runner.local.v1` (`LANEEXEC-v1-errata-1`).** Immediately after
  `--ro-bind /usr /usr`, the frozen argv mounts an empty read-only tmpfs at `/var/log`
  (`--tmpfs /var/log --remount-ro /var/log`) and refuses any `ro_trees` bind overlapping
  `/proc`, `/dev`, `/tmp`, `/etc`, `/lib`, `/usr`, `/var/log`, `/bin`, `/sbin`, `/lib32` or
  `/lib64`, for both the given and the resolved path.
- **`agent-toolkit` `toolkit_pins.v1` (`LANEEXEC-v1-errata-6`).** Registration verifies exact
  byte length, SHA-256, canonical JSON, commit, sorted paths, unique roles, required role
  paths and the 16-file `remote_inner_closure` against the pinned manifest. The pin was last
  changed for `Consiliency/agent-toolkit#114`; a manifest from the earlier
  `Consiliency/agent-toolkit#103` pin refuses. Any integrity refusal leaves the entire
  `agent-toolkit` template registry unregistered.
- **OpenShell runtime record (`LANEEXEC-v1-errata-4` E4-2).** Production OpenShell template
  registration stays closed with reason `runtime_unavailable` until reviewed, image-bound
  evidence supplies normalized node, helper and tree values. Templates for other workloads than
  `pi-runner` must first match the validated `review_runner_image` pin, or they refuse with
  `review_runner_pin_missing`, `image_pin_mismatch` or `helper_pin_mismatch`. Image allowlist
  entries accept no `runtime` member.

## The `launch` settings object (binding §7 E3-2)

LaneExec reads operator settings exclusively from the optional top-level `launch` object of
`~/.config/agent-harness/placement/<client>.json` (already hashed into `config_sha256` by
PLACECLI). `launch_settings.decode_launch_settings` is a strict, closed decoder: an absent
`launch` object or absent member uses the shipped default; any unknown member, wrong type,
surrogate/non-UTF-8 text, duplicate image key or out-of-range value raises
`PlacementConfigError`. For such a value `version` exits 70 with `placement_config_invalid`,
`launch` returns `refused` with `sandbox_launch_input_mismatch` (exit 10), and `prepare`,
`status` and `cancel` do not decode these settings. A client file that is invalid as a whole
(bad JSON, unsafe ownership or `"launch": null`) exits 70 for every one of these verbs. Operators may only **lower**
the frozen ceilings and budgets.

| Member | Clients | Type / Domain | Shipped default (ceiling) |
| --- | --- | --- | --- |
| `templates` | both | list of up to 64 non-empty UTF-8 strings (canonical template JSON; the whole client file must fit in 65536 bytes) | `[]` |
| `toolkit_pins` | `agent-toolkit` only | non-empty UTF-8 string (canonical `toolkit_pins.v1` bytes, within the same 65536-byte file) or omitted | `null` |
| `images` | both | list of up to 64 unique `{"image_digest", "workload", "target_kind"}` objects (no `runtime` member) | `[]` |
| `snapshot_limits` | both | `max_bytes`, `max_entries`, `untracked_blob_max_bytes`, optional `by_workload` / `by_target_kind` | `536870912`, `200000`, `67108864` |
| `seed_limits` | both | `max_entries`, `entry_max_bytes`, `max_bytes`, `manifest_max_bytes`, optional `by_workload` / `by_target_kind` | `4096`, `16777216`, `67108864`, `1048576` |
| `seed_root` | `agent-toolkit` only | normalized absolute path (no `.`, `..`, empty segment or NUL) or `null` | `null` |
| `local_link_root` | `agent-toolkit` only | normalized absolute path or `null` | `null` |
| `local_pi_runner_launcher` | `agent-toolkit` only | `"toolkit_interim"` or `"laneexec"` | `"toolkit_interim"` |
| `lane_placement` | both | `"disabled"` or `"enabled"` | `"disabled"` |
| `routes_enabled` | both | subset of `["pi-runner/openshell", "leg/openshell", "qualification/openshell"]` | `[]` |
| `return_max_bytes` | both | integer `0 <= n <= 67108864` | `67108864` |
| `snapshot_budget_s` | both | integer `1 <= n <= 300` | `300` |
| `return_budget_s` | both | integer `1 <= n <= 120` | `120` |
| `review_runner_image` | both | `null` or a strictly validated `review_runner_pin.v1` record (`Consiliency/agent-harness#2108`). The same record, at `plans/evidence/review-runner/pin-record.json`, and its evidence files must exist under `~/.config/agent-harness/placement/review-runner-evidence/` (owned by the user, no symlinks, not writable by group or others) or, when that directory is absent, in the source checkout | `null` |

Using a toolkit-only member (`toolkit_pins`, `seed_root`, `local_link_root`,
`local_pi_runner_launcher`) in `agent-harness.json` fails configuration decoding.

## Snapshots, masks, seeds and `scratch_path`

### Snapshot construction (`launch_snapshot.build_snapshot`)

Snapshots copy a potentially hostile source tree into a private execution tree without
network access and without running git inside the source repository:

- **Modes:** `git` copies the tracked files, which must match HEAD (`dirty_source`
  otherwise), plus untracked files that are not ignored; a `patch` launch with any such file
  refuses `untracked_input`. `git_overlay` (`pi-runner` only) carries the working-tree state:
  modified, deleted and untracked files, each copied file within `untracked_blob_max_bytes`.
  `full` also copies ignored files and is available only to `leg` and `qualification`; no
  operator setting adds it for another workload.
- **Hostile-source hardening:** A private reader repository borrows source objects via an
  alternate and reads a copy of the source index with forced safe git config (`hooksPath=/dev/null`,
  `fsmonitor=false`, `protocol.allow=never`, no filters/submodules/credential helpers). Source
  files are opened component-by-component with `O_NOFOLLOW`.
- **Masks:** Snapshot masks exclude declared relative subtrees from the execution tree; a
  mask escaping the root refuses `mask_outside_root`, and a returned patch touching a masked
  baseline path refuses `sandbox_launch_audit_failed`. A built-in secret matcher always
  applies as well and has no setting: anything under `.ssh`, `.aws`, `.gnupg`, `.config/op`,
  `.docker` or `.kube`; `.npmrc`, `.netrc`, `_netrc`, `.pypirc`, `.git-credentials` and
  `credentials.json`; `.env` and `.env.*` except `.env.example`, `.env.sample` and
  `.env.template`; `*.pem`, `*.key`, `*.p12`, `*.pfx` and `*.kdbx`; and key names such as
  `id_rsa`.
- **Recheck:** After copying, HEAD, index bytes, untracked listings and copied entry stamps
  are rechecked (`source_changed` refuses before claim).

### Seeds and `scratch_path` (`launch_snapshot.build_seed`)

Seed sets are permitted only for `pi-runner` when `seed_root` is configured:

- Every declared seed file is verified under `seed_root` without following symlinks, must be
  a regular file matching its declared SHA-256, must not conflict with template `image_links`,
  and must fit within effective `seed_limits` (`max_entries`, `entry_max_bytes`, `max_bytes`,
  `manifest_max_bytes`).
- Common pre-claim staging captures immutable seed bytes before `LeaseFlags.exec_claimed`.
  Still before the claim, the supervisor publishes the generation-owned `scratch` directory,
  on `local` under the E7-3 device checks. After the claim, remote provisioning uploads staged
  seed bytes to the coordinator and returns `scratch_path` (a confirmed-empty remote provisioning failure refuses
  `scratch_unprovisioned`, rolls back the claim and permits relaunch under a new `request_id`).

## Isolated envelope admission, lifetime and local caps

### Isolated `-I` pre-claim admission (binding §7 E3-1)

Before claiming the reservation, `LaunchService` serializes the attempt's CLOSEOUT §4.2
controller document once (`canonicalize_v2`) and pipes `(envelope_bytes, controller_bytes)` to
a short-lived isolated helper launched via
`seat_uid.trusted_module_argv("phase_loop_runtime.launch_admission")` with `cwd=/` and
`PATH=/usr/bin:/bin` only (bounded by `ADMISSION_BOUND_S = 300 s`):

- The helper runs `load_v2_binding`, `reconcile_v2_binding`, `activate_v2_binding`,
  `decode_v2`, `precheck_v2_admission`, `capture_launch_v2` and `prepare_launch_v2`. In
  `finally` it calls `discard_admission` for a prepared launch and otherwise closes the capture. It writes nothing to disk and starts no target.
- Only exact `{"admitted":true}` with exit 0 admits; any refusal, crash, timeout, non-enum
  diagnostic or stdout overflow (> 4096 bytes) refuses pre-claim with
  `sandbox_launch_admission_refused` and zero invocations.
- After claim, the detached supervisor verifies the piped controller bytes against their
  SHA-256 digest and publishes `<controller_root>/<h>.json` atomically (`O_EXCL | O_NOFOLLOW`,
  mode `0600`). Publication failure keeps the claim, starts no chain root and writes terminal
  `finished` / `failed_to_start` (`worker_invocations: 0`).

### Lifetime and renewal

At the common pre-snapshot gate, `launch_lifetime.budget_permits` enforces `ttl_s >= 45`,
`0 < timeout_s <= template.max_timeout_seconds` and
`snapshot_budget_s + timeout_s + return_budget_s + ANSWER_BOUND_S <= backend.max_lifetime_s`
(this last comparison on `openshell` only).

- **Local (`LANEEXEC-v1-errata-7` E7-1):** Renewal begins at `h + T/3` (`h` = last confirmed
  heartbeat, `T` = `ttl_s`). Without a literal `True` confirmation from `renew_launch` before
  `h + 2T/3`, retries stop and `fence_launch` fires at `h + 2T/3`.
- **OpenShell (`LANEEXEC-v1-errata-8` E8-1):** Unconfirmed renewals never advance `h` or
  `LaunchEvidence.renewals` and always fence at `h + 2T/3` with lock-free teardown dispatch.
  Before transmitting a renewal RPC, the supervisor persists (`fsync`) `pending_renewal_mono_until`,
  same-boot `boot_id`, `renewal_op_id` and `expected_renewal_seq`. Under asynchronous RPC
  where a bounded coordinator grant (`<= T/3`) loses its acknowledgement, execution is bounded
  by coordinator-enforced `coord_not_after`, and reap/release never releases or re-admits the
  lease until teardown is confirmed or `max(confirmed_expiry, pending_renewal_mono_until,
  coord_observed_expiry)` has elapsed.

### Local caps on the block-backed route (binding §3 L-S3, §6 E2-1 / E2-4, §7 E3-4 / E7-3)

Local attempts run on block-backed storage without the deferred caps contract §1a tmpfs
carve-out (`Consiliency/agent-harness#2099`):

- **Location & device rule:** Attempt directories live under `PlacementLifecycle.inventory`
  (never under `staging_root()`). At prepared-path verification, pre-claim scratch creation
  and chain start, each attempt directory must reside on a non-anonymous filesystem (major
  device != 0, excluding tmpfs/ramfs) with `st_dev == staging_root().st_dev`. Any violation
  or `SandboxRamBackedError` refuses `sandbox_placement_capability_unmet` (pre-claim or
  claim-rollback before start intent).
- **Capped parent:** Only the detached supervisor calls `seat_resource_caps.capped_popen` with
  seat key `laneexec:<client>:<reservation_id>`, and it **never** passes `before_spawn` (E2-1).
  Start intent is journaled before `capped_popen`; any `capped_popen` exception keeps the claim
  and writes `finished` / `failed_to_start` with code `sandbox_placement_capability_unmet`.
  After child exit, the supervisor waits within its release deadline for spawned reap threads
  and records `cleanup_pending` unless collection is positively confirmed.
- **Mount regression gate (E3-4):** `.github/workflows/laneexec-mounts.yml` exercises cases
  `M1`–`M5` on `ubuntu-24.04` with a real second ext4 block device and a bind-mounted `0700`
  tmpfs alias under `PHASE_LOOP_TEST_REQUIRE_MOUNTS=1` and uploads `laneexec-mounts-junit`.
- **Activation prerequisites:** SEATS public caps APIs (`Consiliency/agent-harness#2098`) and
  authoritative worker-policy/handoff producers (`Consiliency/agent-harness#2148`) gate local
  route activation in v13 ACTIVATE.

## Status, cancel and return rules

### Status and cancel mapping (binding §3 L-S4, E7-4, E8-2)

`launch_return.map_status` and `launch_return.map_cancel` implement closed, total tables:

- Unknown attempt in `--client`'s inventory → `unknown_attempt` (exit 10).
- Durable LaneExec terminal record → `status` returns a `StatusResponse` containing that
  exact stored `LaunchResponse`.
- No LaneExec terminal and live verified owner with JOURNAL `queued`/`running`/`cancelling` →
  `status` returns that state; any JOURNAL terminal, `unknown`, `stale_unknown`, null identity,
  no JOURNAL attempt on a `local` target, or gone/settled OpenShell supervisor without a
  LaneExec terminal → `status` returns `uncertain` (never fabricates `finished`). An OpenShell
  attempt with a live owner and no JOURNAL attempt returns the coordinator's active state,
  otherwise `running` or `queued`.
- `cancel` targets the verified owner (supervisor socket before start intent; WORKER
  `cancel_attempt` after start intent). `cancelled` / `already_terminal` → exit 0;
  `cancel_pending`, `unknown_attempt` while claimed, `owner_unverified` or `owner_not_live` →
  `cancel_pending` (exit 20, zero-signal outcome journaled; never reported as `cancelled`).

### Bounded return rules (binding §3 L-S5)

`launch_return.collect_return` runs for every terminal state and yields either a
`ReturnDescriptor` (digest, length, descriptor path) or `null`:

| `result_kind` | Rule |
| --- | --- |
| `patch` | Consumes `WorkerResult.proposal` only (`returned` verifies `proposal_bytes_digest`, enforces binary-literal limits, mask-free baselines and effective `return_max_bytes` including cap `0`; `absent` and `withheld_incomplete` yield `null` with no extra code; `withheld_oversized` / `withheld_malformed` → `sandbox_launch_result_invalid`; audit/unexplained/evidence withholdings or masked baseline → `sandbox_launch_audit_failed`). |
| `result` | Reads `{out}/result.json` (outside the execution tree) bounded by `min(return_max_bytes, 1048576)` plus a 1-byte oversize sentinel; strict JSON validation applies; cap `0` rejects any non-empty result as `sandbox_launch_result_invalid`. |
| `none` | Always returns `null`. |

When the `withhold` predicate fires, returned bytes are withheld with
`sandbox_launch_result_withheld` and `return: null`.

## Interim local route, `lane_placement` switch and wave guard

- **Local `pi-runner` switch (`local_pi_runner_launcher`).** Ships as `"toolkit_interim"`.
  While `"toolkit_interim"`, LaneExec refuses local `pi-runner` launches with
  `sandbox_launch_local_route_interim` and zero invocations, keeping agent-toolkit's interim
  local path intact until v13 ACTIVATE satisfies all cutover conditions.
- **Phase-loop lane placement (`lane_placement`, SL-4 / binding §6 E2-3).** Ships as
  `"disabled"`, leaving `launch_harness_lane_work_unit` and `execute_lane_waves` byte-identical
  (wave events record `interim_local`). When `"enabled"`:
  - Only writable `lane_execute` units reach `lane_launch.place_lane`; reducer, review, verify
    and closeout units never enter the placement path.
  - Executor resolution runs before any reserve. Resolved `pi` lanes discover the single
    enabled `agent-harness` endpoint in the Pi subagent `placement.json` and pass
    `PI_SANDBOX_PLACEMENT=<endpoint>` on the child environment only (zero `pi-runner`
    reservations by phase-loop). Resolved `claude`, `codex` and `opencode` lanes reserve
    `agent-harness` / `implementation`, recheck config and executor/provider binding, build
    `LaneContext` and call `LaunchService.launch_lane`.
  - Any typed refusal releases the held reservation and never falls back to an unplaced launch.
  - Passing `jevdrill_adapter` to `launch_harness_lane_work_unit` while
    `lane_placement == "enabled"` refuses typed before reserve. In a scheduled run the adapter
    takes the whole-phase serial path (reason `jevdrill_adapter`) and no lane is placed.
  - Concurrent lane waves are routed too: `execute_lane_waves` creates the lane worktrees and
    sends each writable `lane_execute` unit through `lane_launch.place_lane`. The wave ends
    `blocked` with reason `capacity` when `capacity.effective < 1`, and `blocked` when a lane is
    refused, fails or is uncertain, with no fallback to an unplaced launch of that lane. A plan
    without verified lanes still takes the whole-phase serial path.

## Evidence and pending activation gates

Synthetic offline producer evidence for `IF-0-LANEEXEC-1` is recorded in
`plans/evidence/placement/LANEEXEC.md` and validated by
`phase-loop-runtime/tests/test_laneexec_receipt.py`. Live activation, OpenShell coordinator
alignment, toolkit cutover and authoritative positive execution producers remain pending v13
ACTIVATE (`Consiliency/agent-harness#2103`, `Consiliency/agent-harness#2104`,
`Consiliency/agent-harness#2107`, `Consiliency/agent-harness#2148`).
