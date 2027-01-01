# Cross-repo release train: authoring guide

This guide covers how to author a train roadmap for `phase-loop run-train`.
For the technical protocol spec (ledger shape, merge-SHA gate, invariants) see
`phase-loop-runtime/src/phase_loop_runtime/_contract_docs/phase-loop/protocol.md`
("Cross-Repo Release Train").

## What a train roadmap does

A train roadmap declares a set of per-repo phase-loop plans and their
dependency edges. The coordinator (`train_runner.run_train`) reads this file,
derives a topological execution order, and drives:

1. **Preflight** — before any PR opens, the train file is validated and every workspace is
   checked: `gh` login, no uncommitted changes, `origin` reachable, `origin/main` present,
   prebuilt branches ahead of it, and no conflicting or unresolved publish transaction. Plan
   files are not checked here: a missing or invalid one blocks its node, after earlier nodes'
   PRs may already be open.
2. **Drafts-open (P3)** — per-repo `run_loop` calls open draft PRs in topo order.
3. **Governed merge (P4, `--governed` only)** — a train-level review panel
   reviews the entire multi-repo diff, then merges sequentially. Each downstream
   re-verifies against the upstream **MERGED SHA** (not the draft SHA) before
   its own merge.

## File format

```markdown
# Release Train: <name>

## Nodes

### Node: <repo> / <roadmap-path>

**Depends on:** (none)
**Channel:** (none)

### Node: <downstream-repo> / <downstream-roadmap>

**Depends on:** <repo> / <roadmap-path>
**Channel:** submodule path=<path-to-submodule>
```

One `### Node:` block per repo/roadmap pair. Node identifiers
(`<repo> / <roadmap-path>`) must be unique within the train.

A node can declare only one upstream. A comma-separated `**Depends on:**` list is rejected.
To place a node after several others, chain them.

Each field (`Depends on`, `Channel`, `Mode`, `Workspace`) may appear only once
per node, regardless of capitalization. A repeated field makes the roadmap invalid,
even if both values are identical. The block continues until the next node heading
or the end of the file.

A `### Node:` heading without a name on its own line also makes the roadmap invalid.
A field without a value on its own line takes the next nonblank line as its value, even
if that line is another field, which is then not read. Write `(none)` or remove the line.

### Optional node attributes

| Attribute | Values | Default | Meaning |
|-----------|--------|---------|---------|
| `**Mode:**` | `execute` \| `prebuilt` | `execute` | `execute` runs the per-repo `run_loop` to build the node's phase, then publishes what it produced. `<roadmap-path>` is that repo's phase roadmap, and the node gets one `run_loop` action: the roadmap must have only one unfinished phase, and that phase must already have a current plan, or the node is blocked. `prebuilt` lands an **already-committed, independently-verified branch** WITHOUT re-executing the phase (no executor dispatch) — see below. |
| `**Workspace:**` | absolute path | `<workspace-root>/<repo>` | Per-node checkout location, for nodes that live on arbitrary paths/volumes. Overridden by the `--workspace <repo>=<path>` CLI flag. |

An unknown `**Mode:**` value is rejected at parse time with a coded, node-named
error (`(T-G) node '<id>' declares unknown mode ...`) — zero PRs open.

### Prebuilt nodes

A `**Mode:** prebuilt` node publishes a branch that already carries the
committed work. The coordinator:

1. **Preflights** the workspace as CLEAN (no uncommitted changes) AND strictly
   **ahead of `origin/main`** (it carries the committed work). A clean-but-not-ahead
   prebuilt node is a preflight error — nothing to publish (zero PRs open).
2. **Skips `run_loop`** entirely — no executor dispatch, no upstream injection
   (injection would dirty the clean tree and force a re-commit).
3. Derives the PR's owned paths from the **complete committed diff** vs base
   (`git diff --name-only -z --no-renames origin/main...HEAD`, so a rename counts as both paths) — owned scope covers the full
   branch diff against the declared base, not only the newest edit.
4. **Publishes via the credential broker** — the same broker-mediated,
   exact-head-verified path used by execute nodes. Prebuilt preparation accepts
   only untrailered commits and refuses a head carrying `FABPUB-Intent-ID:` with
   the typed local input refusal `prebuilt_trailer_present` before broker
   admission or any provider call. A prebuilt node run under a
   broker-authoritative coordinator pushes the existing branch (by name, no
   `--force`) and opens a **draft PR** with **no new commit**. Without a broker
   the publish fails closed (`broker_required`); a prebuilt node never does a
   direct push.

Prebuilt nodes stop at `drafts_open` like execute nodes. A prebuilt root with no
upstream edge supports governed review and merge, pinned to its admitted head.
A prebuilt node with any upstream edge, including `order-only`, is refused under
`--governed`: downstream re-verification still requires phase-loop state. Keep
that node at `drafts_open`; a prebuilt-aware downstream verifier is separate work.

Example prebuilt train (each node's branch already carries verified commits):

```markdown
# Release Train: land-prebuilt-work

## Nodes

### Node: platform-lib / specs/feature-x.md

**Depends on:** (none)
**Channel:** (none)
**Mode:** prebuilt

### Node: app-service / specs/feature-x-consumer.md

**Depends on:** platform-lib / specs/feature-x.md
**Channel:** submodule path=vendor/platform-lib
**Mode:** prebuilt
**Workspace:** /mnt/workspace/checkouts/app-service
```

## Review material and zero-model preview

For each new governed review, supply `--review-material material.json`. The
coordinator derives the full PR patch from the unique merge base of the live
base tip and the ledger-admitted head. A `CHANGELOG.md` node label does not limit
that scope. Source comes from isolated readers of Git objects, never dirty
working files, external diff drivers, textconv, hooks, or implicit fetches.

Once every node is admitted, prepare and inspect the packet before reviewing:

```sh
phase-loop run-train --train train.md --governed --review-only \
  --review-material material.json --preview-review /absolute/empty/preview --json
phase-loop run-train --train train.md --governed --review-only \
  --review-material material.json
phase-loop run-train --train train.md --governed
```

Add `--monitoring-policy heartbeat_only` to the review commands to run the train-level
review the way `advisor-board --monitoring-policy heartbeat_only` does. It seats the
frozen four-vendor default board with no model deadline, and a vendor that is down
fails its own seat rather than being replaced. There is no native host seat, so it
cannot combine with `--emit-native-request` or `--native-leg`. Unsupported routes and
an unqualified Gemini/agy route are refused before any ledger or broker effect, and
are checked again before any seat launches. With `--preview-review --json`, the printed result reports
`review_monitoring_policy` and the `review_board` seats; `receipt.json` does not contain them. The default, `bounded`,
composes the board at review time. Per-node governed reviews are not affected.

The ledger defaults to `.train-ledger/` beside the train file. Keep the train file and the
ledger directory outside every node checkout, or their untracked files fail the next run's
clean-workspace preflight. Use `--ledger-dir DIR` consistently for a nondefault coordinator
ledger. Preview
reads existing admission state and GitHub metadata before any broker, lease,
recovery, admission, or model call. It writes `packet.md`, `packet.json`, optional
operator-only `removals.json`, and `receipt.json` into a fresh/empty directory
outside node checkouts, the ledger, and `.phase-loop`. Output components may not
be symlinks. `ready=true` means material preparation, not source approval.

The version-1 JSON manifest has exactly `schema_version: 1` and `nodes`, an
object keyed by every exact train node ID: `<repo>/<roadmap-path>` with no spaces around the
first slash, for example `platform-lib/specs/feature-x.md`. Each node requires:

- `head_sha`: full admitted Git OID.
- `acceptance`: nonempty records `{id, text, provenance: {path, sha256}}`.
- `verification`: nonempty records, either `{id, kind: "github_check_run",
  check_run_id, expected_name?, expected_app_slug?}` or
  `{id, kind: "attested_command", head_sha, argv, exit_code, result,
  attested_by, observed_at, evidence: {path, sha256}}`.
- Optional `context`: Git paths at the admitted head; missing context is an
  explicit review dissent. Optional `generated_removals`: declarations below.

Evidence paths are relative to the manifest directory, cannot contain `..`,
and every component is opened without following symlinks. Evidence must be a
regular file with its declared lowercase SHA-256. Bytes are captured once and
included in the packet. IDs are unique within each record list; unknown fields
and stale heads hold. `observed_at` is RFC3339. A passed command requires integer
exit code 0; failed requires a nonzero integer; skipped/unknown require null.
Local records are **operator-supplied attestations**, not authenticated runtime
executions. GitHub check-run identity, repository, head, app and raw status are
bound; optional expected name/app pins are reported when absent. Failed, skipped,
unavailable and unknown outcomes cannot be promoted to passed.

An optional removal declaration is `{path, base_tree_oid, rationale,
attestation: {path, sha256}}`. Its attestation file is JSON containing
`attested_by`, `observed_at`, `base_tip_sha`, `merge_base_sha`, `head_sha`, `path`,
`base_tree_oid`, and nonempty `disposal_scope`. All identities must match.
The subtree must exist unchanged at both merge base and live base tip and be
entirely absent at head. Root groups, top-level `.github`, CODEOWNERS-containing
subtrees, overlaps, and new outside exact-blob copies (including empty blobs)
are refused. This proves mechanical whole-tree deletion, **not generatedness**
or absence of semantic copies. The board sees an explicit disposal assertion,
counts, bounded histograms, full inventory/diff digests and attestation text;
deleted bodies and individual rows are represented by the certificate and are
not claimed model-read. The complete inventory remains operator-only. Moving
the base requires refreshed base-bound attestations and another review, even
if that subtree is unchanged. Other binary/submodule changes hold.

Direct patch text escapes literal backslashes, CR and transport-disallowed
Unicode reversibly, preserving LF/TAB separators. JSON sections require outer
escape decoding, JSON parsing, then decoding nested `content.text` to recover
original evidence/source bytes. Unicode escapes use four hex digits after `\u`
or eight after `\U` for supplementary characters; the latter requires the packet
escape grammar to be decoded before JSON parsing, because standard JSON string
decoders do not accept `\U`. `raw_sha256` hashes those original bytes;
`escaped_sha256` hashes intermediate escaped text before JSON/outer encoding.
Preview `presentation_sha256` hashes the final rendered section. Forbidden broker frame replicas
hold. The 1 MiB parser limit is not transport readiness: the **complete rendered
prompt** must fit 512 KiB with its real brief/framing and a conservative sandbox
path bound. Oversized input requires separately reviewed scope decomposition;
the runtime never truncates or silently spends extra rounds.

Approval records optionally carry `review_packet_sha256`. Cached approval needs
that digest, intact immutable packet storage, current live identities and the
current usable-reviewer floor. Legacy count-only approvals re-review. Explicit
new material is compared; omitting it retains stored evidence snapshots, not
newly refreshed checks. Partial merge resume retains original reviewed sections
for already merged nodes after checking full admission identity (node, branch,
PR, head and FAB run) and live merge outcomes.
Without valid historical material it holds as `historical_packet_unavailable`.
Observed base/head drift before approval or each merge holds remaining work;
this is not an atomic base pin or a promise against concurrent GitHub changes.

Ordinary governed merge execution may use the existing trusted FAB readmission
opt-in. It first classifies every pending node and freezes the full prospective
packet, requiring all evidence to bind the proposed head and all Git objects to
exist locally. Invalid material anywhere holds before recovery or delta review.
Existing broker readmission then establishes durable authority; only matching
fresh ledger bindings can promote those identical frozen bytes for train review.
The coordinator never advances a head after reviewing its packet. Current
readmission eligibility is checked again immediately before recovery. While FAB
promotion is active, recovery and every later approval/merge gate recheck actual repository revocation evidence;
absent or unreadable evidence namespaces hold while FAB promotion is active.
Promotion-off retains the existing flag semantics and still requires admitted,
current heads. Read-only review and native emission never readmit or recover;
native fills requiring a new admission hold, and request emission returns even
when approval is cached. Preview never reads broker evidence.

After native request emission, fill the request and re-run the original command
with the printed continuation flags, replacing the emission flag. Keep the same
train, workspace overrides and ledger directory, and retain the original
`--review-material` file when supplied. Emission does not record approval, so a
fresh fill cannot retrieve its material through the approved-packet cache.

Packet identity, material and revocation checkpoints—including finalization,
storage, and checks immediately before review and approval—report `review_halted`
before this packet's recovery/readmission begins and `merge_halted` after it begins.
The recovery/readmission loop uses the same effect boundary. Only its per-node
failure handler appends a blocked row, and only after that node's helper entry;
later packet holds retain the latest durable binding without appending a row.
Normal panel rejections and native-fill refusals remain `review_halted`.
Merge-loop refusals remain `merge_halted`. Specific reasons (for example
`admission_identity_drift`) survive, and earlier merges remain recorded. Missing
historical node bindings hold explicitly. Packet readback detects missing/corrupt
files; malformed stored shapes and excessive JSON nesting produce a hold receipt.
Power-loss durability and recovery are tracked separately in agent-harness#977.

The configured coordinator supervise tier is advisory provenance only. Preview
readiness proves Git coverage and harness transport fit; it does not prove that
a provider consumed all material. Reported truncation is not a usable approval,
and this workflow grants no extra supplier review round.

## Channel types

A channel tells the coordinator how to update the downstream workspace's
upstream reference before re-verify at merge time.

| Channel | Syntax | Use when |
|---------|--------|----------|
| `submodule` | `submodule path=<path>` | Downstream uses a git submodule at `<path>` pointing to the upstream repo. |
| `pin file` | `pin file=<file>` | Downstream reads the upstream SHA from a plain ref file: the SHA is written as the whole content of `<file>`. |
| `pin file` + `key` | `pin file=<file> key=<dotted.json.key>` | Downstream reads the upstream SHA from a JSON file: `<file>` is loaded as JSON, the nested dotted key is set to the SHA, and the file is written back. The file must be JSON, not YAML. |
| `order-only` | `order-only` | Downstream must merge **after** the upstream (freeze/merge order) but does **not** consume its artifact. No SHA is injected or re-resolved; the edge enforces ordering only. |

Declare `**Channel:** (none)` for root nodes (no upstream dependency).
Declare `**Depends on:** (none)` for root nodes.

For a **dependency** edge you must declare a channel: `pin`/`submodule` if the
downstream consumes the upstream, or `order-only` for a pure merge-order (freeze)
dependency. A bare `**Channel:** (none)` on a dependency edge is rejected (it is
ambiguous — likely a forgotten channel).

## Expand/contract recommendation

The coordinator updates the downstream's upstream pin to the **MERGED SHA**
of the upstream before re-verifying. However, the downstream PR itself was
opened with the **draft-time pin** — the SHA of the upstream PR's head at the
time the draft was created. This means the merged downstream PR carries the
draft-time pin, not the merge-commit SHA.

**To keep sequential merges safe**, use expand/contract upstream contracts:

1. **Expand** — the upstream change is additive and backward-compatible. The
   downstream continues to work with either the old or new interface. Merge
   the upstream first (the coordinator does this automatically in topo order).
2. **Contract** — the downstream adopts the new interface. Because the upstream
   is already merged (and the downstream re-verifies against its merged SHA),
   this merge is safe.

Avoid breaking upstream changes that require the downstream and upstream to
merge atomically — the train cannot guarantee zero-gap ordering.

## Example: submodule train

```markdown
# Release Train: add-feature-x

## Nodes

### Node: platform-lib / specs/feature-x.md

**Depends on:** (none)
**Channel:** (none)

### Node: app-service / specs/feature-x-consumer.md

**Depends on:** platform-lib / specs/feature-x.md
**Channel:** submodule path=vendor/platform-lib
```

The coordinator opens the `platform-lib` PR first, then the `app-service` PR.
At merge time, `app-service` re-verifies after its `vendor/platform-lib`
submodule pointer is updated to the merged `platform-lib` SHA.

## Example: pinfile train

```markdown
# Release Train: bump-runtime

## Nodes

### Node: runtime-core / specs/runtime-v2.md

**Depends on:** (none)
**Channel:** (none)

### Node: worker-fleet / specs/runtime-bump.md

**Depends on:** runtime-core / specs/runtime-v2.md
**Channel:** pin file=.config/pins.json key=runtime_sha
```

## Running the train

```sh
# P3 only: open draft PRs (no merge)
phase-loop run-train --train train.md

# P3+P4 on a new train: open the drafts, write material.json with their admitted heads
# (see "Review material and zero-model preview"), review, then merge:
phase-loop run-train --train train.md
phase-loop run-train --train train.md --governed --review-only --review-material material.json
phase-loop run-train --train train.md --governed

# Resume after a blocked node: re-run the same command. Until an approval is recorded,
# --governed without --review-material stops with review_material_required.
phase-loop run-train --train train.md --governed

# Point a node at an arbitrary checkout path (repeatable; overrides
# **Workspace:** and --workspace-root):
phase-loop run-train --train train.md \
    --workspace app-service=/mnt/workspace/checkouts/app-service
```

The coordinator is crash-resumable: nodes that are merged, or whose PR is still open and
current, are skipped; blocked nodes are retried. Use the same `--train` file on every run.
Preflight runs again on every workspace, so first clear uncommitted changes that an earlier run
left behind. This includes the merged-SHA pin, which stays in a downstream workspace even after
that node merges. For `upstream_changed_downstream_pr_open`, close the stale downstream PR
before re-running.

## Read-only status export

```sh
phase-loop train-status --train ./add-feature-x.md --json
phase-loop train-status --train ./add-feature-x.md --ledger-dir /srv/train-ledger --json
```

`train-status` reads the roadmap and the ledger at
`<ledger-dir>/train-<train_id>.ledger.jsonl`. The default ledger directory is
`.train-ledger/` beside the train file, the same one `run-train` uses. It writes
nothing, opens no PR and contacts no remote. For a valid roadmap the human text is
unchanged.

If the roadmap cannot be parsed, for example because a node repeats a field or its
heading has no name, both outputs show only what the ledger holds. With a readable ledger
the command still exits 0. A train file whose name is blank without its extension is refused with exit 1.

The JSON output keeps `ledger_path` and `nodes` first, and each row keeps the six
legacy keys `node_id`, `status`, `branch`, `pr_url`, `merge_order` and
`merged_sha`. For a valid roadmap their values and order are the old ones. Rows use the roadmap's topo order,
then any ledger entries the roadmap does not declare. The export appends these
top-level fields.

| Field | Meaning |
|-------|---------|
| `train_status_schema` | `"1"`. |
| `train_id` | The train file stem, the same name `run-train` uses for the ledger. |
| `roadmap_path` | The `--train` argument exactly as given, including any `./` prefix. |
| `roadmap_status` | `"parsed"` when the roadmap parses and topo-sorts. Otherwise `"unparseable"`, rows are sorted by `merge_order` and then `node_id`, and no roadmap metadata is exported. |
| `review` | Historical train-level review evidence, or `null` when the ledger has no review record. |

Each row then gains these fields.

| Field | Meaning |
|-------|---------|
| `kind` | `"node"` for a declared node, `"train_review"` for the `_train_review_` ledger record, `"ledger_only"` for any other ledger entry. |
| `repo`, `plan_path`, `mode` | The node's declared repo, roadmap path and mode. `null` on other rows. |
| `depends_on` | Direct upstream node IDs in first-seen order without duplicates. `[]` for a root and `null` on other rows. |
| `ledger_status` | Status of the latest ledger record. `null` when the node has no record. |
| `admitted_head_sha` | Head on the node's latest ledger record, if that record is `pr_open` or `merged` and the head is not blank. `null` otherwise. |
| `pr_number` | Integer from a canonical `https://github.com/<owner>/<repo>/pull/<n>` URL, with or without a final slash and with at most 18 digits. `null` for any other value. |

On the `train_review` row every one of these new fields except `kind` is `null`, whatever its
record contains. The six legacy keys keep the recorded values.

A `null` value means the data is unavailable or does not apply. Consumers treat
it as unknown. The legacy `status` still reports `pending` for a declared node
with no record, and `ledger_status` stays `null` there. Node IDs are opaque.
The export never splits them to derive metadata, and it omits the node
workspace override. Check ledger and roadmap paths for private information
before sharing any output.

`admitted_head_sha` is historical ledger data. It reports the draft head at
admission. Use separate evidence for the merge SHA or current PR head. A
readmission appends a new `pr_open` record, so the latest admission wins. A
later `blocked` record leaves the field `null`. `pr_url` stays untouched.

The `review` object has `ledger_node_id` (`"_train_review_"`), `scope`
(`"train"`), `recorded_status`, `evaluated_against_current_heads` (always
`false`), `review_packet_sha256`, `usable_reviewers`, `review_policy_version` and
`recorded_at`. `recorded_status` is the status as recorded. The digest is `null` unless it is
64 lowercase hexadecimal digits, and the reviewer count unless it is a nonnegative integer.
`review_policy_version` and `recorded_at` are `null` unless they are nonblank text; their
content is not checked. The object records the last train-level review only. A readmission can leave that packet stale, and the
export infers no approval, floor or quorum. Only the coordinator evaluates packet
identity and reviewer evidence when resuming a governed train.

This example uses the two-node train above with synthetic ledger values.
It shows the consumer and the review row, omitting the upstream row.

```json
{
  "ledger_path": ".train-ledger/train-add-feature-x.ledger.jsonl",
  "nodes": [
    {
      "node_id": "app-service/specs/feature-x-consumer.md",
      "status": "merged",
      "branch": "phase-loop/feature-x-consumer",
      "pr_url": "https://github.com/example-org/app-service/pull/12",
      "merge_order": 1,
      "merged_sha": "0263bbdf17cb68bc6ea3fc3ef4db2aa8a53300da",
      "kind": "node",
      "repo": "app-service",
      "plan_path": "specs/feature-x-consumer.md",
      "mode": "execute",
      "depends_on": [
        "platform-lib/specs/feature-x.md"
      ],
      "ledger_status": "merged",
      "admitted_head_sha": "31f30569f91dc550c7f77338662bec91d5a1b1b6",
      "pr_number": 12
    },
    {
      "node_id": "_train_review_",
      "status": "approved",
      "branch": null,
      "pr_url": null,
      "merge_order": null,
      "merged_sha": null,
      "kind": "train_review",
      "repo": null,
      "plan_path": null,
      "mode": null,
      "depends_on": null,
      "ledger_status": null,
      "admitted_head_sha": null,
      "pr_number": null
    }
  ],
  "train_status_schema": "1",
  "train_id": "add-feature-x",
  "roadmap_path": "./add-feature-x.md",
  "roadmap_status": "parsed",
  "review": {
    "ledger_node_id": "_train_review_",
    "scope": "train",
    "recorded_status": "approved",
    "evaluated_against_current_heads": false,
    "review_packet_sha256": "4133ae8a9179fc5c2b6630901a2ef12f316e84de519f3052675a6bb4f0f11bc9",
    "usable_reviewers": 3,
    "review_policy_version": "usable-reviewer-floor@1",
    "recorded_at": "2026-12-18T07:40:12.512903+00:00"
  }
}
```

## Optional tracker mirroring

These conventions are optional external documentation. No train needs them, and
`run-train` never reads tracker state. Broker admission, SHA-pinned review,
coordinator checks and sequential merge with downstream re-verification stay
authoritative under `run-train`. A tracker status or a grouped thread grants no
approval or merge authority.

### Identity

A `train_id` is the unchanged file stem used by `run-train`. Both `run-train`
and `train-status --train` reject an empty or whitespace-only stem. Node IDs come
verbatim from the declared roadmap nodes. Neither proves global uniqueness or
stable identity across renames. Before importing, require an independently
maintained, stable one-to-one binding in the target identity scope. Verify the
exact emitted `train_id` and `node_id` against that binding, including coordinator
origin, resolved roadmap, ledger scope and declared repo and plan. Never infer an
identity from a session, path, branch or slug alone.

Watch for two collision cases. Trains with the same stem in a shared ledger
directory write one ledger file and can mix records, even with distinct broker
roots. A relative `roadmap_path` can match on unrelated coordinators. Skip a
conflicting, renamed, ambiguous, unverified or incomplete mapping, including an ID
component that contains `::`. Do not synthesize a new identity to repair it. A
consumer that requires verified identifiers defers while the binding is absent.

### Nodes and evidence

Mirror only rows whose `kind` is `node`. Use system `phase-loop-train` and
identifier `<train_id>::<node_id>`, for example
`add-feature-x::app-service/specs/feature-x-consumer.md`. The separate
`phase-loop` milestone convention identifies a whole train or plan. Preserve that
identity alongside node records. Avoid turning internal steps into tasks.

On `created=false`, read back and verify the existing target before any mutation.
Reuse verified tasks. Do not overwrite or duplicate them.

Evidence links sit beside node identity and never replace it.

| Evidence | System | Identifier | Role |
|----------|--------|------------|------|
| Pull request | `github` | `owner/repository#12` | `pull_request` or `source` |
| Merged commit | `git` | `owner/repository@<full sha>` | `merged_commit` |

When available, keep `admitted_head_sha` as evidence in a task note only. Take
the full merged commit SHA from `merged_sha` on a `merged` row, with a
verified repository. Never use `admitted_head_sha` in its place. Keep the
`review` object on the train-level record. Reconcile `ledger_only` rows
separately, and never import the `train_review` row as a node.

### Dependencies

Map each direct `Depends on` edge using `depends_on`. The upstream node is the
predecessor. This optional Consilience Tasks bridge limits cross-workstream
dependencies to **normal** workstreams in one entity. A restricted predecessor
stays in its own workstream. Across entities use authorized links only, never
dependency edges. Skip any link that would disclose restricted work. Never
auto-complete a task or remove a dependency from partial observations, such as
an `unparseable` roadmap or `null` fields. The existing optional permissions
and task ownership rules apply.

### Optional T3 thread grouping

Group top-level threads for multi-repo or prebuilt preparation only when
`t3_thread_group` is already advertised and every involved item is **normal**.
Exclude delegates and subagents. Run no probe calls. Choose one key.

- `train_<slug>` where the slug is the unchanged `train_id` of 1 to 58
  safe characters, for example `train_add-feature-x`.
- `ws_<workstream_uuid>` for an explicitly bound **normal** workstream, for
  example `ws_2c0b2517-86d9-5011-893b-c96c0b5228f4`.
- `task_<root_task_uuid>` for an explicitly bound **normal** root task, for
  example `task_4b581f21-a726-5149-a94a-0af52a0fdce8`.

UUIDs are canonical lowercase. The whole key must match `^[A-Za-z0-9_-]{1,64}$`.
Apply no hashing, truncation or character substitution. Skip grouping on
ambiguity, an invalid key, sensitive work or an unavailable capability. A display
key cannot establish tracker identity or authority. The runtime performs no live
grouping.

Group names can reach linked devices whose users have no Tasks grant. Show
a normal workstream name only where everyone can see its entity. Keep
restricted workstream names and task titles or text out of all outside labels.
Never link to a restricted workstream or its tasks from tasks outside it.

If a workstream becomes restricted, remove groups named after it or its
tasks and groups carrying their display IDs. Renaming a group keeps its ID.
Retitle threads that expose restricted names or task text and retire outside
links that identify the workstream or its tasks. Change only your own
authorized items. Report the rest privately only to someone with a grant on
that workstream, never to a group owner without one. Earlier copies may persist.

## Topo order

Dependencies are declared; order is computed. The coordinator calls
`roadmap.topo_order()` — you do not need to list nodes in dependency order.
Cycles are rejected by train validation (`(T-D)`), before any PR opens.

## Safety invariants (structural)

- **Zero PRs on preflight failure** — all repos must pass preflight before any PR opens.
- **No merge before train approval** — `--governed` gates the full diff through a review panel; rejection is non-human terminal.
- **False-green killer** — before each downstream merge, `set_upstream_ref` is called with the MERGED SHA (except on `order-only` edges), and re-verify then runs the downstream plan's verification commands. A plan that declares none passes by default; set `PHASE_LOOP_VERIFY_ENFORCE=hard` to halt the train instead.
- **Train state off `.phase-loop/`** — the ledger is never written inside any repo's `.phase-loop/` directory.
- **Autonomous boundary** — without `--governed`, the coordinator stops at `drafts_open`; cross-repo merges are never auto-merged.

## Converged coordinator behavior

`run_train` uses a supplied `CoordinatorRuntime` for its train identity, roadmap digest,
coordinator root and broker client; a runtime without a broker client is refused. A resumed
run works from the train ledger, live PR reads and any unfinished publish transaction. It
does not yet recover the coordinator event log or reconcile it with Git, GitHub, provider and
registry state before each action: `reconcile_before_action` in `phase_loop_runtime.convergence`
is not called by `run-train`. `train-status --event-log` only reads such a log.

Each broker-admitted publication is bound to an immutable attempt, epoch, fence token,
approval digest, expected-version predicate, authority scope, and idempotency
key. The governed merge does not go through the broker: the coordinator itself runs
`gh pr ready` and `gh pr merge` with the operator's `gh` login, pinned to the admitted head.

`run-train` executes and merges nodes one at a time. After an upstream merges, it writes the
merged SHA into the downstream workspace and re-verifies there. It does not republish the
downstream PR, which keeps its draft-time pin. `dispatch_ready_nodes` (parallel dispatch) and
`refresh_downstream_after_merge` (republish) exist as library functions that `run-train` does
not call.

For the full protocol spec see
`phase-loop-runtime/src/phase_loop_runtime/_contract_docs/phase-loop/protocol.md`.
