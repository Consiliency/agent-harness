# Gemini Carbon review plan amendment 1 — First-use qualification

**Draft for independent re-review.** Replace the AGYROLL §4 shipped-catalog
step in PR-1 of the approved Gemini Carbon plan at `bf4e1ab7`
(Consiliency/agent-harness#2619). Adopt the companion
[AGYROLL §3.6 draft](../../plans/amendments/agyroll-3.6-first-use-admission.md).
PR-2 remains outside this amendment.

## Decision and evidence

Ship a structurally valid **empty** `agy_catalog.json` in PR-1. The base guard
caps member count and checks version membership
(`test_no_new_per_build_vendor_gates.py:496–503`). The runtime parser accepts an
empty route and AGYROLL §3.1 already defines its fallback as local qualification
or refusal. The verifier currently rejects empty at
`verify_qualified_agy_image.py:123`; with the old 1.5.3 row restored, the
current-QCI comparison at lines 178–186 would also reject the historical record.
Replace those requirements together with the old runtime and promotion paths.
Preserve the original 1.5.3 record and its history. No historical-QCI mapping,
catalog exception or 1.5.3 live requalification is needed. Leave the guard and
allowlist untouched.

Emptying has concrete call-site dependencies. The watch currently edits a
candidate tree's catalog to authorize its image (`agy_watch.py:130`), and
`summarize` selects a template from bundled members (lines 194–202). The
qualification CLI also draws expected image and help identity from that map
(`agy_qualification.py:3538–3594`), and nightly selects `max(records)` from
the catalog (`verify_qualified_agy_image.py:613`). These are migration work,
with replacements in §3.6. They do not require retaining a member.

Preserve the bytes of the
[1.5.28 v2 summary](../../plans/evidence/agy-1.5.28-linux-x64-qualification.json).
It is verified PR evidence for attempt 6 on
`c732d9c328e4eff588fe4bd6cb6640e1b4e37c6f`, closure
`8742c639c34d00258210cd0bd99f92976a87f055ad42c7feaa39f77fc90e0400`,
QCI `d2d923e74e00a37f56f4f7c7c38be92ff24c0c56dbaf355988a85f4e9ceb839d`.
Confirm offline that the three receipts bind the measured image and help,
Carbon High preregistration and observed argv, retained capability listing,
and QCI. The evidence record conveys no runtime authority.

## Implementation after approval

1. **Runtime cutover.** Land the empty catalog, exclusion of bundled
   membership from admission and candidate provenance, and executor/canary
   first-use wiring together. Use one shared preflight helper over
   `ensure_admitted` for the resolved subject. Keep the existing board
   preflight and add the runner and canary call sites in §3.6. Consume a
   `locally_qualified` entry at the current QCI for the exact subject.
   Preserve existing explicit receipt semantics and typed refusal behavior.
   Carry cancellation and the caller's deadline through the shared boundary
   so Consiliency/agent-harness#2626 (Lane 2) can unify it later. Neither
   implementation nor activation waits for Lane 2.
2. **Evidence publication cutover.** Land the evidence-only watch work set,
   provenance check, intake classification, automatic promotion, and release
   and nightly readers with the catalog cutover. Reuse the existing Apps,
   signer policy, verified upstream download, and outbox. This stays in PR-1
   as a separately reviewable implementation lane so the catalog cutover
   never leaves a manual per-version evidence step. The ordinary review of
   this migration and the existing App/ruleset enrollment are one-time
   configuration. Cite EC-REQUAL-2/4, EC-ROLLJOB-5/6 and EC-ACTIVATE-1/2/3/4
   through §3.6.
3. **Docs and Dotfiles.** In §3.5.1, CHANGELOG,
   `docs/advisor-board-capabilities-card.md` and
   `phase-loop-runtime/src/phase_loop_runtime/advisor_board/CONTRACTS.md`,
   say that neither 1.5.3 nor 1.5.28 is bundled, that both records remain
   evidence, and that current builds qualify on first use. Replace §3.5.1's
   shipped-member direction with its §3.6 successor. Route the follow-on to
   Consiliency/dotfiles: `scripts/lib/agy_update_gate.py:8,57,168` currently
   waits for a bundled or local pass before updating. Release activation
   must install the upstream release first, then trigger qualification and
   gate dependent use. Affected installations need that follow-on for the
   complete rollout. This PR makes no Dotfiles edits.

## Verification and estimate

- Test the empty catalog, retained historical bytes, and separation of
  runtime admission from bundled rows. Exercise executor and canary on a
  QCI miss and on reuse, including timeout, cancellation, typed refusal,
  exact-subject binding, and prevention of provider launch before admission.
- Test verified evidence selection, stale QCI and malformed-record refusal,
  candidate operation without a catalog edit, persistent deduplication
  through restart and resubmission, signature and provenance failure,
  data-only automatic promotion, release conformance, and lag enforcement
  with an empty catalog. Run the base guard unedited.
- Before adopting a runtime delta, measure closure and QCI with the repository
  tools. Bring any identity change or need for live revalidation back to the
  coordinator before proceeding. Keep attempt 6 as evidence of its original
  identity. Use targeted serial tests with the 300-second timeout.
- Estimate **6–9 engineering days** across the two implementation lanes and
  verification. Dotfiles follow-on and any separately authorized live
  verification are outside the estimate.
