# Gemini Carbon review plan amendment 1 — First-use qualification

**Draft for independent review.** This replaces the AGYROLL §4 shipped-catalog
step in PR-1 of the approved Gemini Carbon reviewer rollout at `bf4e1ab7`
(`Consiliency/agent-harness#2619`). The companion
[AGYROLL §3.6 draft](../../plans/amendments/agyroll-3.6-first-use-admission.md)
specifies the verification and runtime boundaries. The rest of PR-1 and the
PR-2 scope are unchanged.

After approval, remove 1.5.28 from the pending wheel catalog diff and restore
the existing nonempty 1.5.3 catalog entry as historical evidence. Leave the
base-defined guard and its shrink-only allowlist unchanged. The published
[1.5.28 v2 summary](../../plans/evidence/agy-1.5.28-linux-x64-qualification.json)
is verified PR evidence for attempt 6 on `c732d9c328e4eff588fe4bd6cb6640e1b4e37c6f`,
closure `8742c639c34d00258210cd0bd99f92976a87f055ad42c7feaa39f77fc90e0400`
and QCI `d2d923e74e00a37f56f4f7c7c38be92ff24c0c56dbaf355988a85f4e9ceb839d`.
Preserve its bytes and confirm offline that the three receipts bind the
measured image and help, the exact Carbon High preregistration and observed
model, the retained capability listing, and the candidate QCI. The existing
1.5.3 summary remains byte-for-byte historical evidence.

Carbon on 1.5.28 and subsequent eligible builds qualify through the existing
first-use runtime path. Dotfiles activation or first dependent use triggers
provenance and current-QCI qualification with the existing account locking,
retry budget and model order. Executor and canary consume current exact-subject
evidence under their existing routes. Carbon readiness remains separate from
image qualification. The fleet continues updating automatically. No vendor
build needs per-version approval or a manual qualification, evidence
publication, or activation step to become eligible at runtime.

The current historical-record conflict is in
`phase-loop-runtime/scripts/verify_qualified_agy_image.py:178–186`.
Use the separate historical verification path recommended in the companion
amendment. Keep the nonempty catalog requirement. Release and nightly asset
checks must preserve provenance coverage without making an old archived tag
a release prerequisite. Signed intake evidence takes an evidence-only
destination under the same qualification and source-verification rules.

## Implementation verification after approval

- Update catalog-contract tests for the retained 1.5.3 row and its own QCI,
  with failures for record/member mismatch, invalid evidence and an empty
  catalog. Check current-QCI evidence independently of the bundled catalog,
  including rejection of stale QCI and divergent operation models.
- Update admission, executor, canary and REQUAL tests to prove a historical row
  cannot grant admission and a current exact-subject receipt can. Cover first
  use and reuse with 1.5.28 absent from the bundle.
- Update watch/intake/promotion and release-verifier tests where their outputs
  currently add a bundled member or require a historical tag. Preserve strict
  stand-in obligations and the existing base-defined guard tests.
- Check the generated closure and QCI before any runtime change is adopted.
  If a proposed implementation changes either identity or needs a live run,
  report the impact before proceeding. Reuse attempt 6 only after offline
  validation under its unchanged validator identity. Verify with targeted,
  serial, timeout-bounded tests.
