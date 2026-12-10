# Gemini Carbon review on validator v1

**Draft for independent re-review** for Consiliency/agent-harness#2619.
This plan replaces the Carbon proposal in Consiliency/agent-harness#2624,
which remains open as a reference. Release 0.7.62 ships without Carbon.
Before implementing, rebase onto main after the Neon executor default in
Consiliency/agent-harness#2620 merges. The executor flip belongs to that
PR. Keep the launchspec execute golden unchanged unless this plan changes
the execute case.

## PR A — Carbon model support

- Add `carbon` to both Gemini 4 patterns in
  `advisor_board/harness_mapping.py` and register `gemini-4-carbon` for the
  Gemini seat at high effort. Allow low, medium and high in both base and
  suffixed forms. Apply `model-id-source` markers to new ID literals.
- Add Carbon to `DEFAULT_REVIEW_SEAT_ALIASES` in `panel_invoker.py` in
  this PR so an explicit Carbon seat satisfies the Gemini required seat.
  Exercise grounded ladder composition and the president's Gemini rung.
- Keep `agy_validator_v1`. The “can change” rule in
  `agy_qualification.py:1199–1202` applies to the reachable validator behavior.
  This reviewed widening preserves all existing model verdicts. The
  `<model>` placeholder and the image, host and profile key make QCI and
  qualification identity model-independent. Follow the Neon precedent
  in Consiliency/agent-harness#2038 (`358ef6472`) and
  `test_gemini_neon_record_hardening.py:1–12`. Generate the closure pin
  with repository tooling, enumerate every changed closure node and explain
  how each contributes to the widening or preserves the existing verdicts.
  Check the original verdict vector, QCI and 1.5.3 catalog contract.
- Add a Carbon counterpart to the Neon record-hardening tests. Prove
  Carbon low/medium/high render and validate, Carbon thinking, xhigh and
  max refuse, and Neon, Argon and Flash keep their previous verdicts.
- Pin the qualification worker to Neon High. Test that it ignores both
  `DEFAULT_BOARD` and `PHASE_LOOP_GEMINI_MODEL`. Removing the v2 proposal
  removes its Carbon-or-Neon fallback. Qualification has one reviewed
  model choice and no fallback. Replacing it requires review.
- Defer Consiliency/agent-harness#2629. Its precheck belongs in the
  coordinator after help measurement and before the driver. It needs a
  bounded owned listing capture that tolerates non-Gemini rows, separate
  typed and uncounted outcomes for a missing Neon ID and a failed listing,
  and doctor/status coverage. Verify an unchanged validator closure and
  transient classification in that follow-on.

## PR B — Review default

Make Carbon High the unpinned Gemini review default. Use the consumer
checklist from `test_gemini_neon_default.py`.

- Update the board fixtures, composition, built-in review presets,
  `resolver.py`, `capability_registry.py` and the review profile.
  Set a separate reviewer model from `GEMINI_HEAVY_MODEL`. Map only the Gemini reviewer class to Carbon
  High. Keep the existing tier matrix and non-Claude ultra rule, including
  advise/security. Keep planner and implementer classes on the Neon baseline. Cover parity
  between the action and class paths in
  `test_gemini_executor_path_agrees_with_class_path`.
- Update the legacy `DEFAULT_LEG_MODELS["gemini"]` and the hidden board
  base default in `panel_invoker.py`, including HARDEN and brokered agy
  argv. Update new LEGIBLE implementation-panel evidence and validation
  together because `legible_evidence.py:1892–1927` requires exactly
  `DEFAULT_LEG_MODELS`. Preserve historical evidence and identify the
  old selection as historical in places such as
  `docs/releases/outside-agent-release-handoff.md:1102`.
- Resolve explicit task, board and configured model selections first.
  For otherwise unpinned reviews, choose Carbon High ahead of
  `PHASE_LOOP_GEMINI_MODEL` and expose an ignored preference. Keep the
  existing environment precedence for planning and implementation.
  Apply this rule consistently in the renderer, profile and class paths
  and the `load_boards` preset rewrite, so it cannot silently replace a
  review seat. Treat this precedence as a behavior change against
  Consiliency/agent-harness#1604. Update
  `test_gemini_model_preference_1604.py`, runtime README line 235, the
  capabilities card line 142, every skill preference line, and a CHANGELOG
  entry marked as a behavior change. The brainstorm, legal-brainstorm and
  general advisor-board presets use Carbon because their Gemini seats are
  review-style. Report the provenance of each resolved selection for
  Consiliency/agent-harness#2619. Carbon refusal remains visible without a
  second Gemini model or an implicit fallback.
- Separate the Carbon review and Neon planning assertions in
  `test_gemini_neon_default.py` and `test_gemini_neon_planning.py`.
  Cover explicit overrides, the executor split, missing Carbon and
  launched argv. Update `build_bundle.py`'s `PRESERVE_LITERALS` with
  `gemini-4-carbon` and `Gemini 4 Carbon`, the advisor-board TOML comment,
  `CONTRACTS.md`, the runtime README and capabilities card. Edit canonical
  skill sources and regenerate bundles per CONTRIBUTING.md. Record the
  change in CHANGELOG, including the `runtime_digest` and
  `release_identity` movement from edits to `panel_invoker.py`.

## Verification and scope

Run targeted serial checks with `timeout 300 uv run --frozen --python 3.12
pytest <files>`. Include QCI, receipt hardening, renderer, worker, routing,
and skill-parity tests. Run `verify_qualified_agy_image.py --contract`
and verify unchanged QCI, catalog and local qualification keys. Keep the
smoke image version out of production source and capability listing
outside the validator closure. There is no v2 or record migration.

After offline checks and advance notice to the coordinator, run the single
authorized brokered smoke on **PR A's committed head**, using an explicit
Carbon High seat and locally qualified agy 1.5.28. If qualification is
needed before that review, preflight uses Neon High first, and the review
requires a local pass. Record the requested, selected and launched models,
the admitted image and whether agy independently reports the model it
actually ran. Record provider-reported identity as unavailable if agy
does not supply it. A typed refusal is acceptable evidence. Make no
retry or fallback and keep credentials out of the report. Attempt 6 in
Consiliency/agent-harness#2624 is prior Carbon evidence.

Executor/canary first use belongs to a separate implementer. The diagnostic
and degraded-receipt commits `484e337f1`, `4bea9d495` and `20dc01e7d` on
`origin/feat/gemini-carbon-admit-v2-2619` are candidates for a small follow-on
PR with security-focused review of provider-derived failure record content.
Implementation awaits independent re-review.
