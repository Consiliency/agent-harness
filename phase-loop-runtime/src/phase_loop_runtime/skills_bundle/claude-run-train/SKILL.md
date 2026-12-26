---
name: claude-run-train
description: "Claude Code entry point for the cross-repo release-train coordinator. Use when the user wants to run, resume, or inspect a multi-repo train roadmap: draft PRs across all nodes in topo order, gather train-level review, then merge sequentially with downstream re-verification."
---

# Harness Run Train

Thin bridge for the `phase-loop run-train` coordinator. All preflight,
draft-PR sequencing, train-level review, sequential merge, and downstream
re-verify logic lives in the runtime; this skill is the human entry point only.
Do NOT re-implement or contradict runtime guarantees here.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.

- Use the repo-local CLI: `phase-loop run-train --train <train-roadmap-file>`.
- Pass `--governed` to enable the merge phase (train-level review + sequential
  merge + downstream re-verify). Omitting `--governed` stops at `drafts_open`.
- Pass `--governed --review-only` to run the train-level review of the ADMITTED heads
  and stop BEFORE any merge (`review_approved`): approval is recorded on the ledger and a
  later `--governed` run reuses approval only for identical packet bytes and current
  identities/reviewer-floor evidence. Review-only publishes nothing: a node
  without an admitted open PR, or a prebuilt workspace whose HEAD moved past its admitted
  head, is refused (`review_only_requires_admitted_prs`) before any board or publication; an admitted
  head that no longer matches the live PR head halts as `review_halted` / `stale_head`.
  `--review-only` without `--governed` is a usage error.
- Under Claude Code the train review's <harness> seat is filled NATIVELY by this session (REVIEWTRUTH
  early slice, EC-REVIEWTRUTH-14): run `--governed --review-only --review-material material.json --emit-native-request` first (it
  stages the bundle and `request.json` under `<ledger-dir>/native-fill/<request_id>/` and spends
  nothing), spawn a native sub-agent with `instructions.md` as its brief over `artifact.md`, write its
  review (verdict on the LAST non-empty line) to `review.md` beside them, then re-run with
  `--governed --review-only --review-material material.json --native-leg claude=<that dir>`. A moved train refuses the fill as
  `native_fill_stale_request` before any seat is spent; re-emit. The fill counts only once bound.
- The train-level review runs through the broker-authorized review board (the same
  authorization sequence as `advisor-board`); a held review names each reviewer leg's
  refusal, never only `no_usable_review`.
- Do NOT invoke `phase-loop run` on the train roadmap file — that is the
  per-repo loop and will not orchestrate a multi-repo train.
- Do NOT merge, force-push, or close PRs outside the coordinator; the runtime
  enforces the partial-merge and false-green guards.
- Prebuilt nodes (`**Mode:** prebuilt`): a prebuilt node with NO upstream edge lands
  under `--governed` like any other node (train review, then merge pinned to its
  admitted head). A prebuilt node with ANY upstream edge, order-only included, is
  refused at preflight under `--governed` (its re-verify needs phase-loop state a
  prebuilt node does not carry); run without `--governed` and it stops at
  `drafts_open`. Do not merge such a PR by hand; that support is a tracked follow-up.
- Refreshing an open prebuilt PR: when the node's workspace HEAD advances past the
  broker-admitted head (a fast-forward), re-running the train republishes the node
  through fresh broker admission and a non-force push to the same branch; the open PR
  is reconciled at the new head and the ledger gains a new `pr_open` record (the old
  one is kept). The coordinator refuses BEFORE any admission when the live PR head
  differs from the admitted head (`remote_drift`) or when HEAD does not descend from
  the admitted head (`candidate_diverged`). A PR closed out of band is lifecycle
  drift: the node republishes as a new PR by the existing resume rule.
- Inspect `phase-loop train-status --train <file>` to check the ledger without
  modifying state.
- Add `--json` for a read-only export. It keeps the legacy keys and adds node
  `kind`, `repo`, `plan_path`, `mode`, direct `depends_on`, `ledger_status`,
  `admitted_head_sha`, `pr_number`, plus `train_id` and a historical train-level
  `review`. A `null` value means the data is unavailable.
- Optional tracker mirroring reads that export. Mirror only rows with `kind=node` as
  system `phase-loop-train` with identifier `<train_id>::<node_id>`, and map each
  direct `Depends on` upstream as a predecessor. Link the PR and full merged SHA.
  Import only through an independently maintained one-to-one binding verified
  against coordinator origin, resolved roadmap, ledger scope, repo and plan. Skip
  conflicting, renamed, ambiguous or incomplete mappings and IDs containing `::`.
  On `created=false`, read back and verify the target before making changes.
  Never overwrite, auto-complete or clear dependencies from partial data.
- For this bridge, limit cross-workstream dependencies to two **normal**
  workstreams in one entity. Keep a restricted predecessor in its own workstream.
  Across entities use only authorized links. Skip any link that would disclose
  restricted work.
- Group top-level T3 threads only when `t3_thread_group` is already advertised
  and all items are **normal**. Use `train_<slug>` with the unchanged `train_id`,
  or an explicitly bound `ws_<workstream_uuid>` or `task_<root_task_uuid>`.
  Use canonical lowercase Tasks UUIDs. Skip ambiguous keys and keys outside
  `^[A-Za-z0-9_-]{1,64}$`. A display key carries no tracker identity or authority.
- Show a normal workstream name only to people allowed to see its entity.
  Keep restricted names, task titles and text out of external labels. Never
  link to restricted work from tasks outside its workstream.
  If a workstream becomes restricted, remove groups named after it or its
  tasks or carrying their display IDs. Renaming keeps the ID. Retitle affected
  threads and retire identifying outside links. Change only your own authorized
  items. Report the rest privately to someone with a grant on that workstream,
  never to a group owner without one. Earlier copies may persist.
- Broker admission, SHA-pinned review, coordinator checks and sequential merge
  with downstream re-verification stay authoritative under `run-train`. See
  `docs/phase-loop/cross-repo-train-authoring.md` for fields and both conventions.

## Inputs

- Train roadmap path: a Markdown file with `## Nodes` listing
  `### Node: <repo> / <plan>` entries with `**Depends on:**` and
  `**Channel:**` fields.
- Optional `--governed` flag: activates train-level review → sequential merge →
  downstream re-verify.
- Optional `--ledger-dir DIR`: coordinator ledger directory for crash-resume.
- `--review-material FILE`: version-1 manifest keyed by exact node IDs, with admitted
  heads, acceptance provenance and head-bound verification evidence.
- `--preview-review DIR`: with `--governed --review-only`, prepare immutable packet
  files and a ready/hold receipt in a fresh empty directory without models or writes
  to broker, admission, lease or ledger state.
- `--monitoring-policy heartbeat_only`: with `--governed`, run the train-level review
  the way `advisor-board --monitoring-policy heartbeat_only` does: the frozen four-vendor
  default board, no model deadline, no native seat (so it cannot combine with
  `--emit-native-request` or `--native-leg`). An unqualified agy route is refused before
  any effect. The preview reports the policy and those seats. Default: `bounded`.

Trusted FAB readmission in ordinary governed execution freezes all proposed-head
material before recovery or delta review, then requires matching durable broker
admission before using those same bytes. Preview, review-only and native request
emission never readmit. Missing Git objects require separate caller preparation;
the packet builder never fetches. Ready proves harness transport fit, not actual
provider consumption or permission for another supplier review round.

## Workflow

1. Resolve the train roadmap path (explicit arg or the user-supplied path).
2. Inspect admission state with `phase-loop train-status --train <file>`.
   The real draft-publication command below runs preflight before any PR opens.
3. Open draft PRs across all nodes in topo order:
   `phase-loop run-train --train <file>`
   The coordinator runs each repo's `run_loop` in series; a preflight failure
   stops before any PR is opened.
4. After all draft PRs are admitted, prepare the zero-model preview:
   `phase-loop run-train --train <file> --governed --review-only --review-material material.json --preview-review /absolute/empty/preview --json`.
   Inspect packet scope, evidence, certificates and `receipt.ready`. Ready means
   material preparation, not source approval. Review without merging using
   `phase-loop run-train --train <file> --governed --review-only --review-material material.json`.
5. On approval, re-run `phase-loop run-train --train <file> --governed`. The
   coordinator merges upstream nodes first, then re-verifies
   each downstream node against the upstream MERGED SHA before merging it.
   A re-verify failure halts the merge at that node; upstream merges are
   forward-only (never reverted).
6. Inspect the outcome: `phase-loop train-status --train <file>`.

## Failure Diagnostics

- `preflight_failed`: one or more nodes failed preflight checks; zero PRs were
  opened. Fix the reported issues and re-run.
- `drafts_open`: draft PRs opened; merge phase not yet run. Pass `--governed`
  to continue to review and merge.
- `review_approved`: train-level review approved under `--review-only`; ZERO merges.
  Re-run with `--governed`; unchanged bound packets may reuse approval.
- `review_only_requires_admitted_prs`: `--review-only` refused before any publication
  (a node lacks an admitted open PR, or a prebuilt workspace HEAD is not its admitted head).
  Bounded-mode note: for a prebuilt node with upstream edges this is the terminal
  status under the coordinator today.
- `review_halted`: a packet checkpoint refused before recovery/readmission
  began, or the panel/native fill refused. This invocation merged no nodes.
- `merge_halted`: a packet checkpoint refused after recovery/readmission
  began, or a recovery, re-verify or merge-stage gate refused. Later packet
  holds retain the latest durable admission without adding a blocked row;
  only the per-node recovery handler adds one after that helper began.
  Inspect `reason` and `detail`; stale evidence needs a fresh bound packet.
  Earlier merges remain recorded; fix the reported issue before resuming.
- `merge_failed`: a merge call returned an error (e.g. conflict, branch
  protection). The ledger records the failed node as `blocked`. Fix and resume.

## Resume

The coordinator is crash-resumable. If a run is interrupted, re-invoke the
same command with `--governed`; the ledger state drives which nodes are skipped
(already merged), re-verified (upstream merged but downstream not yet merged),
or retried (blocked).

Packet inputs are immutable Git-object snapshots of full admitted PR scope, not
node-label-filtered diffs. Local command results and generated-subtree disposal
claims are operator attestations. Certificates prove deletion mechanics, not
generatedness; their full inventories remain operator-only. Changed base/head,
criteria, context or evidence invalidate cached approval. Missing historical
packets on partial resume hold; do not reconstruct them from current main.
The complete rendered prompt must fit 512 KiB; do not truncate or spend extra
rounds to work around the bound. See `docs/phase-loop/cross-repo-train-authoring.md`
for the manifest and attestation schemas.
