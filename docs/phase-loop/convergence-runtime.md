# Convergence runtime

The convergence runtime is a coordinator-owned, metadata-only substrate: a
durable event log, reconciliation against exact live state, bounded provider
adapters, and a ledger-only recovery projection. RUNTIME provides this
substrate; INTEG owns DAG wiring, which is not finished (see the status note
under [INTEG coordinator contract](#integ-coordinator-contract)). By contract the broker
alone owns mutation credentials, but a governed `run-train` still merges pull requests
itself with `gh pr merge`.

## Event log durability

The log lives below a coordinator root, never inside a repository's
`.phase-loop` directory, and holds one canonical JSON line per intent or
outcome, bounded to 64 KiB per record.

One append is durable before the call returns:

- the payload is written with a **fully drained** write loop, so a short write
  can never commit a truncated record;
- the file is `fsync`-ed, and the parent directory is `fsync`-ed as well
  whenever the append is what created the directory entry — a POSIX directory
  entry is not durable until its directory is synced;
- an **exclusive `flock` serializes writers across processes**, not merely
  across threads, and the whole read/decide/write sequence happens under that
  one lock, so two coordinators appending concurrently cannot interleave a
  check with the other's write.

## Corruption and torn records

Only a final fragment **without a terminating LF byte** is treated as a torn
append. A carriage return alone is not a record boundary.

- A reader ignores that unterminated fragment and repairs nothing, so
  `train-status` can never change the log it is inspecting. An absent log reads
  as empty.
- An accepted **append**, including an identical replay, may truncate the torn
  fragment under the exclusive lock. Replay conflicts are checked first; a
  rejected append changes no bytes.
- Every complete malformed record, including the final record, raises
  `ValueError`. Invalid UTF-8, JSON, event kinds and field shapes are corruption
  and are never repaired away. If a crash persists the newline but loses earlier
  bytes, this refusal preserves the damaged record for investigation.

## Log path containment

The default path helper accepts opaque, single-component train IDs, including
interior dots, spaces and Unicode. Empty IDs, dot components, NUL and either
slash are rejected. Root aliases such as `/mnt/workspace` are supported; the
helper rejects symlinks below the selected root, including links that resolve
back inside it, and requires the result to stay beneath its `convergence`
directory.

Each read or append validates its path afresh, including direct callers. Both
lexical and resolved `.phase-loop` components are forbidden. I/O binds the
canonical ancestor's device/inode and walks directories and the log through
relative, no-follow opens, including every component of that canonical ancestor.
Replacing an alias or symlink cannot redirect that operation. Unsafe paths raise
`ValueError`. Direct callers resolve parent aliases, including dangling aliases
to ordinary storage; the helper's descendant-symlink restriction applies when
selecting a default path.

The helper returns a compatible lexical path, not lasting authority for future
I/O. The selected storage owner must keep bound files and directories, including
canonical ancestors, in place during an operation. Descriptor binding preserves
object identity; it does not stop a hostile owner or privileged actor from
relocating an open object. Cooperative appenders remain serialized by `flock`.

## Replay

Replay is exact-key: `(train_id, node_id, attempt_id, epoch)` governs the
intent/outcome fold and the pending-attempt set.

- An outcome requires a prior intent under the same exact key.
- An identical replay is idempotent; a same-key record whose payload differs is
  rejected, because the log will not hold two answers for one key.
- `last_event_offset` is the **zero-based** durable-record index, and `-1` when
  the log is empty.
- Replay order decides the fold: the last durable event of either kind per
  `node_id` is that node's recovered state.
- Mixed schema/model versions, mixed train identities, epoch regression,
  conflicting duplicates, an outcome without an intent, and an ambiguous
  provider outcome are each recorded as a **distinct** ambiguity, so a caller
  can tell which remedy applies rather than reading one merged string.

## Reconciliation, and replay-derived validity versus live authority

This distinction is the one an operator is most likely to get wrong.

`TrainStatusSnapshot.verification_valid` and `approval_valid` are
**replay-derived ledger facts**. They report what the recorded outcomes
claimed. They are not fresh authority, they are not re-checked against the
world, and they must never be read as a live gate. The JSON field names are
unchanged for existing consumers and carry exactly this replay-derived meaning;
the human render labels them as replay-derived in words.

**Live authority lives only in a fresh `ReconciliationVerdict`.** It alone
carries the authority binding, the metadata-only observations, the
non-secret blocker reason, `checked_at`, and the invalidation triggers.

Every reconciliation decision probes the four domains afresh, in the order Git, GitHub,
provider, registry, and stops at the first that is missing, failed, malformed or stale. A cached observation is never authority.
Authority is selected across the frozen split:

| Authority | Selected when |
| --- | --- |
| `EVENT_LOG` | an attempt is still in flight, or the state cannot be decided |
| `REGISTRY_MANIFEST` | a release is observed or ledgered |
| `MERGED_SHA` | a merge is observed or ledgered |
| `GIT_HEAD` | an implementation or PR head is observed or ledgered |
| `ROADMAP` | intent only |

Reconciliation **fails closed**, returning a blocked verdict naming the domain
rather than raising, when a required probe is absent, errors, returns nothing,
returns a non-mapping, or declares itself stale — and likewise for an ambiguous
or unidentifiable ledger. Each changed-code, roadmap, base, dependency, and
verification-plan trigger is emitted at most once per decision. A registry,
merge, or head observation that **disagrees** with the ledgered value fires an
invalidation trigger; a domain that reports nothing about a field has observed
nothing, which is not a divergence. Any non-valid verdict clears the
replay-derived verification and approval evidence for the action.

## Adapter bounds

Codex, Claude, and outside-agent adapters each perform one bounded,
non-coordinating action and return only the frozen `ConvergenceResultEnvelope`.
They do not coordinate trains, publish, merge, release, or package, and they
import no coordinator, publisher, or broker effect path.

The convergence package and its pure environment scrubber can be imported on
Linux and macOS without acquiring live review authority. Import-time board
snapshots explicitly supply pure availability and auth callbacks. Live board
composition, config loading and review dispatch still require Linux admission;
static board data grants no execution authority. Import portability does not
qualify adapter execution on macOS, including process-lifecycle support on older
Python interpreters (agent-harness#862).

- **Identity is exact.** `argv[0]` must name the expected provider executable
  exactly; a prefix match would admit a look-alike such as `codex-rogue`.
- **Version binding.** The seven-field `AdmissionRequest` is preserved and its
  expected-version predicate must be genuinely nonempty — a whitespace-only
  predicate is truthy but binds nothing, and is rejected.
- **Environment.** The child inherits only what survives the two pure scrubbers,
  the subscription scrubber and the mutation-credential stripper, so no
  mutation credential, vendor API key, or endpoint escape reaches it.
- **Time and process group.** `execute` and `repair` actions stop at the request's
  `timeout_seconds` (at most 3600). A `review` action has no wall-clock deadline: its
  value is validated but not enforced. A `review` also runs in a filtered network
  namespace with the review-seat profile. The child runs in its own session. Every exit,
  including an interruption, attempts to kill its owned group before reaping
  the leader. Cleanup closes the selector and pipes without draining and limits the leader wait
  to one second. A completed leader's already readable output is consumed
  within the original deadline; descendant-held pipes cannot extend the wait.
- **Argv, cwd, and output** are bounded. Stdout and stderr each have a 65536-byte
  budget, measured before accumulation, with at most one extra byte read to
  detect overflow. At most that stdout budget is retained; stderr is discarded
  but still charged. Overflow on either stream returns `blocked`, even when
  stdout starts with valid success JSON. Verbose stderr is therefore a contract
  violation, not an unlimited allowance. These bounds are qualified with
  synthetic executables, not live providers.
- **Terminal precedence.** An existing `BaseException` is preserved. Otherwise
  the first cleanup interruption is re-raised after completing cleanup, even if
  an ordinary cleanup error happened first. Ordinary cleanup failure returns
  `degraded`, then overflow selects `blocked`, timeout
  selects `degraded`, and nonzero leader exit selects `failed`. Only bounded
  output from a successful leader is parsed. Malformed UTF-8 blocks with a
  fixed diagnostic. The status vocabulary and attempt identity are unchanged.
- **Unparseable, non-object, unknown-status, truncated, or non-zero-exit
  results are never reported as success.** An outside-agent run is admitted only
  behind a passing conformance verdict — a missing submission blocks rather
  than defaulting permissive, because there is nothing to validate.

## Metadata-only redaction

This substrate is built to carry no provider text, reviewer prose, credentials,
or environment values. Reconciliation enforces this by field name and length, not by
content, so a probe must supply only metadata in the allowed fields.

- Adapter envelopes carry a **fixed** metadata-only diagnostic phrase, so a
  secret the provider printed cannot be laundered into a result.
- Reconciliation observations are reduced to the exact bounded fields a
  decision reads — an allow-list, so a probe that grows a new field cannot
  silently widen what is retained — and a blocker reason never interpolates a
  probe backend's own message.
- Advisor seat outcomes store only identities, status, timestamps, and digests.

## Recovering state after a restart

    phase-loop train-status --event-log PATH [--json]

This mode is read-only, requires no legacy train roadmap, and is mutually
exclusive with `--train` and `--ledger-dir`. It reconstructs from the ledger alone: no runner
cache, working tree, or side artifact is consulted, so identical durable events
render identical bytes before and after a restart. Pending attempts are
qualified by node, so two nodes sharing an attempt id stay distinguishable.
Ambiguity is retained and reported rather than treated as success, and an
**absent log fails closed** — unknown state is not an empty successful train.

For a train file with a valid roadmap, the legacy `phase-loop train-status --train FILE`
human text is unchanged in both bytes and semantics. Its `--json` output keeps every
legacy key, value and order and appends read-only fields after them. The field reference,
and what happens with an invalid roadmap or file name, is in
`docs/phase-loop/cross-repo-train-authoring.md`. Use this ledger view for a train
run by `phase-loop run-train`: that command writes the train ledger and no
convergence event log.

## Ownership

RUNTIME owns the event log, reconciliation, the three adapters, the status
projection, and the `train-status --event-log` mode. It creates no advisor seat
outcomes — REVIEWTRUTH owns seat lifecycle persistence — and performs no
credential-bearing broker effect. INTEG owns DAG coordination and downstream
refresh; FABPUB/FABREADMIT and RELEASE own merge, release, and publication. The
event log is written only by the coordinator, and only below a coordinator
root.

## INTEG coordinator contract

**Status: this section is the contract, and it is not wired up yet** (EC-INTEG-6 and
EC-INTEG-7 in `specs/phase-plans-v10.md`, carried by v11). Do not rely on its gates.
Today `run_train` does not write the convergence event log and does not call
`reconcile_before_action`, `dispatch_ready_nodes` or `refresh_downstream_after_merge`.
Its durable state is the train ledger, and it runs nodes one at a time in topological
order. After an upstream merge, a governed run sets each downstream channel (except
`order-only` edges) to the merged SHA, re-runs that node's verification and merges the
head admitted at publish time. It does not repeat the train review or ask the broker for
a new admission.

`run_train` may receive a credential-free `CoordinatorRuntime` containing the
train identity, coordinator root, canonical roadmap digest, workspace identity,
supported event/transition/invalidation versions, exact authority probes, and a
`BrokerClient` boundary. The coordinator records intent before an admitted
action and outcome afterward; the event log, then exact live authority, takes
precedence over legacy-ledger projections.

Every action is reconciled before dispatch. Missing or conflicting Git,
GitHub, provider, or registry authority; unknown versions; stale fences;
missing digest-bound verification; stale approval; and ambiguous provider
outcomes block without a provider call. Independent repositories can overlap
only after the persisted isolation predicate approves disjoint non-empty owned
paths and frozen shared interfaces. Merges and release publication serialize.

After an upstream merge, downstream channels are refreshed to the exact merged
SHA, prior verification and approval are invalidated, the bound suite produces
digest-addressed evidence, and only then can the broker admit republish or
review. A conflict is typed and resumable; autonomous runs still stop at
`drafts_open`.

## Sandbox placement roots (agent-harness#896)

`PHASE_LOOP_SANDBOX_ROOT` selects where a review sandbox should be placed, and the
selection is recorded in the leg's evidence as `sandbox_root_*`.

- A bare path or `host:path` is record-only: the sandbox is staged locally and
  `sandbox_root_applied` is false unless the path really is the stage's parent. Where the
  local stage goes is set by agent-harness#1147's `PHASE_LOOP_SANDBOX_STAGING_DIR`, not by
  this root.
- A URL (`scheme://host/path`) names a placement backend. A scheme with no registered
  backend is never probed (no ssh, DNS or socket); the leg falls back to local and the
  reason names the scheme. The value is stripped, and anything containing `://` is read as
  a URL: only its scheme, host, port and path are kept. A malformed scheme, a built-in
  scheme written as a URL (`local://`, `hostpath://`), and a non-URL value carrying
  `user:…@` or a query string are refused without a probe. Warnings and evidence render the
  parsed form, never the configured text.
- Instead of the single root, the user config (`advisor-boards.toml`) can name one root per
  remote backend and the order to try them:

  ```toml
  [sandbox]
  order = ["self-hosted", "e2b"]          # the default
  roots.self-hosted = "https://sandbox.example/srv"
  roots.e2b = "e2b://template"
  ```

  `PHASE_LOOP_SANDBOX_ROOT`, when set, is the only candidate. For review seats, this release has no driver
  that executes on a non-local backend, so a registered one is also a recorded local fallback
  (`sandbox_placement_driver_unavailable`), and no stage is sent to it. Autonomous Pi
  execution lanes are separate: with `PHASE_LOOP_THIN_OPENSHELL_CONFIG` set they can run on
  configured `openshell://` roots (see [`docs/thin-pi-oauth.md`](../thin-pi-oauth.md)).
- A jailed Claude, Codex, Gemini or Grok review seat reaches only the requests of its own address
  list. So does a Grok review seat without a jail on a frozen-basis receipt. Every other sandboxed
  review seat reaches the public internet and nothing in private address ranges. If such a seat must
  reach a service there, name it in the same user file by exact address and port:

  ```toml
  [sandbox]
  allow_private_endpoints = ["10.1.2.3:8080"]   # default: empty
  ```

  Only the user file can set this: not a repository, a plan or an environment variable. Host
  names, ranges and wildcards are refused, and a malformed entry refuses the review launch.
  Name only what a reviewer may use, because reviewed content can influence a seat. Seats that
  run behind an address list (the ones named above) do not get these endpoints.
  An address of the machine itself stays denied. Releases before this setting refuse a
  `[sandbox]` table that has it: add it after the update, and remove it before a downgrade.
  `phase-loop doctor` shows how many endpoints are open, not which.
- `PHASE_LOOP_SANDBOX_REMOTE_REQUIRED` covers seat legs only: every review-mode leg the
  panel launches for a board seat. Advisory-mode boards are not governed by it. `1`, `true`, `yes` and `on` turn it on; unset, empty,
  `0`, `false`, `no` and `off` leave it off; any other value is read as on, with a warning.
  In this release it refuses every seat leg with `sandbox_placement_required_unavailable`.

### The placement driver (built, not turned on)

The runtime now contains the driver that walks the configured remote roots and runs a seat
on one of them (`sandbox_placement.place` and `run_placed`), together with its lease journal
(`placement_lease`). **No review seat uses it yet.** The seat launch site is unchanged, the
driver's flag is off and `run_placed` has no caller, so for review seats everything in this
subsection has no effect until a placement backend exists and a later release turns remote
execution on. The placement service (see
[`docs/placement-process-cli.md`](../placement-process-cli.md)) does call `place`, only to
reserve. It keeps its own journal per client and uses the packaged driver settings, not the
lease directory or the variables below. It is documented now because the
directory, the command and the settings ship in this release.

- **The lease directory.** `$XDG_STATE_HOME/phase-loop/placement-leases/` (default
  `~/.local/state/phase-loop/placement-leases/`, mode 0700) holds one small JSON file per
  placement lease, mode 0600. An entry records the lease id, the backend name, the root
  (parsed form only: no userinfo, query or fragment), the sandbox reference once known,
  when it was created, when a kill was acknowledged, and whether it was abandoned. It never
  holds request or result bytes. The file is locked by the process that owns the lease; a
  lease whose lock is free belongs to the reaper. Beside it,
  `$XDG_STATE_HOME/phase-loop/placement-owner-id` (0600) is a random per-user id that a
  backend tags its sandboxes with. It names no user and no host.
- **`phase-loop placement reap`.** Removes what dead or abandoned leases left on the
  configured remote roots. It contacts a backend only when a lease with a free lock names
  it: with no such lease it makes no call and loads no plugin, so it is safe to run at any
  time. An entry is cleared only when the backend acknowledged a kill by that lease id and
  lists nothing for it; anything else is kept for the next run. It prints
  `placement reap: <n> cleared, <m> kept` and exits 1 while something is kept. A
  malformed `[sandbox]` `roots` setting in `advisor-boards.toml` is refused
  (`placement reap: refused: …`, exit 2), and an I/O failure exits 1.
  `--client agent-harness|agent-toolkit` instead reaps that client's placement-service
  inventory, prints `placement reap: <n> destroyed, <m> pending (<k> examined, client
  <client>)` and exits 1 unless the reap is complete.
- **The settings.**

  | Variable | Default | Meaning |
  |---|---|---|
  | `PHASE_LOOP_SANDBOX_LAST_RUNG` | `local` | Where a seat ends up when no remote root takes it: `local` (this machine) or `none` (the seat is not run). Any other value is `sandbox_config_invalid`. `PHASE_LOOP_SANDBOX_REMOTE_REQUIRED` forces `none`. |
  | `PHASE_LOOP_SANDBOX_ADMIT_WAIT_S` | Packaged `sandbox.driver.admit_wait_s` | Seconds a seat may wait in all for a slot on remote machines that answer "full". A seat that was told "full" is never moved to this machine: when the wait runs out it is not run. |
  | `PHASE_LOOP_SANDBOX_TRANSFER_ALLOWANCE_S` | Packaged `sandbox.driver.transfer_allowance_s` | Seconds allowed on top of that for sending the staged tree and sealing the request. The two together are the whole time a seat may spend being placed. |

  Driver defaults live only in packaged `advisor_board/fixtures/placement-driver.defaults.toml`.
  The user `advisor-boards.toml`, then an explicitly supplied repository's
  `.agent-harness/advisor-boards.toml`, may override `[sandbox.driver]` keys
  `admit_wait_s`, `transfer_allowance_s`, `max_live_workers`, `local_min_memory_bytes`,
  `local_max_load_per_cpu_percent`, `local_max_live_sandboxes` and `capacity_max_age_s`.
  All except the two durations must be positive integers. The two duration aliases
  above take final precedence. Blank overrides inherit; malformed values now refuse with
  `sandbox_config_invalid` instead of silently defaulting. Negative durations clamp to zero;
  positive magnitudes saturate at half the platform thread timeout maximum. No worker
  environment alias exists. Repository controls cannot set roots, order, endpoints or
  enablement; review-base loading reads trusted committed controls.

  Callers share one immutable settings snapshot between lifetime preflight and placement.
  The worker cap counts all live workers per walk/wait/renewal group, including abandoned
  jobs until actual exit. It is not a process-wide quota. Readiness failure is a local
  refusal before probe/lease, preserving normal ladder fallback and the capacity bar.
  Seal gets the whole remaining budget and each submission's context; late results cannot
  launch. Result bytes are checked against the request cap before parsing. Unconfirmed
  cleanup retains fenced evidence for the reaper. The nonlocal leg driver remains disabled.

  A login used by a placed seat must outlast the floor its caller sets plus both numbers,
  so raising either raises that requirement.

The contract every backend follows is in
`phase-loop-runtime/src/phase_loop_runtime/advisor_board/CONTRACTS.md`.
