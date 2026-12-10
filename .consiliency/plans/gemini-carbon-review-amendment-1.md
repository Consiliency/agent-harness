# Gemini Carbon review plan amendment 1 — Split rollout

**Draft for independent approval.** This replaces the PR-1 shipped-catalog
step in the approved Gemini Carbon plan at `bf4e1ab7`
(Consiliency/agent-harness#2619). The owner decision is to ship **0.7.62
without Carbon**. Carbon follows in a later release. Adopt the companion
[AGYROLL §3.6 draft](../../plans/amendments/agyroll-3.6-first-use-admission.md)
by slice. Implementation is on hold pending the independent scope audit of whether
Carbon requires validator v2 or can use v1 with unchanged QCI and catalog.
The split below applies if the coordinator confirms the v2 path after audit.

## Slice 0 — Dotfiles

The coordinator routes this to Consiliency/dotfiles. Recommend landing it
first. `scripts/lib/agy_update_gate.py:8,57,168` currently waits for a
catalog or local pass before updating. Install the upstream release first
and then qualify at activation or first dependent use. Gate dependent use
on admission. No Dotfiles edits belong in this PR.

## PR-1a — Executor and canary preflight, validator v1

Open a new PR against main. Keep QCI, validator closure, and catalog bytes
unchanged. Preserve the existing admissibility envelope, including upstream
provenance, subject, route, failure and hold policy. A subject eligible for
first-use qualification can now exercise that existing mechanism at its
executor or canary boundary. Defer the optional catalog-QCI filter to
PR-1b's catalog removal to avoid changing membership behavior in PR-1a.

Prefer a shared preflight at the executor and canary **admission boundaries**
over a separate hook at each caller. Reuse `ensure_admitted` over the resolved
subject and retain the exact subject on admission and launch. Invoke it before
executor admission lookup can refuse a first-use miss, including the
`launcher.launch` precheck, and before canary capture opens the owned profile.
Keep the existing board preflight. The canary path must run even when
`agy_canary_capture` causes board preflight to be skipped. Supersede §5's
lookup-only rule at these two admission boundaries as described in §3.6.
Preserve typed refusal, cancellation, and the bounds. Leave an interface
compatible with Consiliency/agent-harness#2626's absolute deadline and
`retry_exhausted`; PR-1a does not depend on Lane 2.

Cover every executor path, including the convergence adapter
(`convergence/adapters/base.py:547`), direct panel dispatch
(`panel_invoker.py:10472`), and `launcher.launch` from
`skill_eval_runner.py:289` and maintenance. Audit all
`EXECUTOR_TRUSTED` launch references. Add an inventory regression that
fails on an uncovered agy-capable caller and route tests for typed refusal
before spawn, first use, reuse and exact-subject binding. Test canary
capture with and without board preflight. Repin
`plans/seats-teamhost-contract.md` §5 with the actual call sites and
`seat_qci()` key (EC-REQUAL-2/4/7, EC-ACTIVATE-4).

## PR-1b — Minimal Carbon release

Rebase Consiliency/agent-harness#2624 onto merged PR-1a. Land Carbon,
validator v2, a structurally valid **empty** wheel catalog, and removal
of bundled admission and candidate-provenance roles together. Keep the
guard and allowlist unchanged. The guard accepts shrinking the member
count to zero (`test_no_new_per_build_vendor_gates.py:496–503`). The
runtime parser accepts an empty route. Replace the verifier's empty-route
refusal at `verify_qualified_agy_image.py:123`, and apply the current-QCI
comparison at lines 178–186 to selected current evidence. Keep 1.5.3 as
historical evidence without requalification or a QCI mapping.

Preserve the bytes of the
[1.5.28 v2 summary](../../plans/evidence/agy-1.5.28-linux-x64-qualification.json)
as PR evidence for attempt 6 on
`c732d9c328e4eff588fe4bd6cb6640e1b4e37c6f`, closure
`8742c639c34d00258210cd0bd99f92976a87f055ad42c7feaa39f77fc90e0400`, and QCI
`d2d923e74e00a37f56f4f7c7c38be92ff24c0c56dbaf355988a85f4e9ceb839d`.
Explicitly verify the original receipts and upstream provenance in review.
Recheck the identity after rebasing. Implement current-evidence selection in
`--contract`, `--release` and `--upstream-only`. Release still runs strict
stand-in conformance. Lag enforcement waits for PR-1c.

Disable watch qualification with a typed non-success status before **any**
live operation, including help/model measurement and either watch dispatch
path. `agy_watch.py:198` otherwise runs out of templates after
`run_series` at lines 876–879 and before it retains a receipt, allowing
every tick to repeat paid work. Test that the disabled watch runs no
provider, persists no new proof and submits nothing.

Test that a historical or injected catalog row cannot grant admission.
Exercise the empty-catalog hold lookup and pruning
(`agy_hold._prune`, lines 862–866), and update the doctor's old
`release_qualified`-only check (`agy_qualification.py:2010–2016`) and
tests to represent actual current-QCI local and hold state. Update
§3.5.1, CHANGELOG, `docs/advisor-board-capabilities-card.md` and
`advisor_board/CONTRACTS.md` to describe the empty bundle, historical
records and first use. Preserve PR-1a's TEAMHOST §5 repin.

## PR-1c — Recurring evidence publication

Implement the evidence-based watch work set, durable deduplication,
candidate staging through the provenance store, base evidence-provenance
check, intake classes, automatic evidence promotion, and §6.3 lag migration
specified in §3.6. Keep promotion dormant until EC-ACTIVATE-1. Main
currently has no qualifying ruleset or required agy catalog provenance
check, and `AGY_LAG_ENFORCE` is unset. Before activation, recurring
promotion provides no new merged evidence. A writer can still publish
verified evidence through ordinary review when needed. No such merge
is required for first-use admission or vendor updates. Retain the
PR-1b watch refusal until its evidence-only path is ready and the
publication prerequisites are verified.

## PR-2 and estimate

PR-2 changes review defaults after the PR-1b release. Estimates are
PR-1a **2–3 days**, PR-1b **3–4 days**, and PR-1c **3–5 days**, plus
review. Allow **9–13 engineering days** in total, excluding Dotfiles
and separately authorized live work.

Use targeted serial tests with `timeout 300 uv run --frozen --python 3.12
pytest`. Check closure and QCI with the repository tooling. Report any
proposed change to either identity or need for live work before proceeding.
No new live evidence is authorized by this draft.
