# Gemini Carbon review on validator v1

**Draft for independent review** for Consiliency/agent-harness#2619.
This supersedes the Carbon implementation proposed in
Consiliency/agent-harness#2624, which remains open as a reference.
Carbon follows the release without Carbon.

## PR A — Carbon model support

- Add `carbon` to both Gemini 4 ID patterns in
  `advisor_board/harness_mapping.py` and register `gemini-4-carbon` for the
  Gemini seat at high effort in the model registry. Accept only low, medium
  and high for Carbon, including the base-ID path and suffixed IDs. Preserve
  existing model preference, alias and renderer behavior for other models.
- Keep `agy_validator_v1`. Its image qualification identity uses the
  `<model>` placeholder and its observed argv check accepts registered,
  rendered Gemini models. Follow the reviewed Neon precedent in
  Consiliency/agent-harness#2038 (`358ef6472`): widening the rendered model
  set preserves existing qualification verdicts and needs a reviewed closure
  pin update. Generate that pin with the repository tooling, confirm the
  three-node closure delta, and verify the original verdict vector,
  `seat_qci()` and the 1.5.3 catalog contract. Cite the precedent in the PR.
- Pin the qualification worker's Gemini seat to Neon High independently of
  `DEFAULT_BOARD`. Add a Carbon counterpart to
  `test_gemini_neon_record_hardening.py` for v1 receipt validation, effort
  refusal and boundary checks. Cover worker model selection when the review
  default changes.

## PR B — Review default

Keep the default change in a separate, dependent PR so the model and
qualification review stays small. Make Carbon High the unpinned Gemini
review default across `fixtures.py`, `composition.py`, review presets and
`profiles.py`. Split the reviewer default from `GEMINI_HEAVY_MODEL` and
trace other review-default consumers, including the brokered review route.
Keep executor and planning defaults on Neon and preserve explicit selections.
An unavailable Carbon selection returns a visible review refusal without
silently substituting another Gemini model. Add regression coverage for
review/executor selection, explicit overrides and failed Carbon availability.

Update the review docs and CHANGELOG. Edit the canonical skill sources and
regenerate the packaged bundles using the CONTRIBUTING.md procedure. Check
closure and QCI again after default and skill changes.

## Verification and scope

Use targeted serial tests with
`timeout 300 uv run --frozen --python 3.12 pytest <files>`. Run
`test_agy_qci.py`, the Neon and Carbon record-hardening files and affected
renderer, worker, routing and skill-parity tests. Run
`verify_qualified_agy_image.py --contract` and confirm the catalog, QCI
and existing local qualification keys are unchanged. Keep provider model
listing out of the frozen closure. This rollout has no validator-v2,
catalog or local-record migration.

After offline checks on the implementation head, notify the coordinator
before the single authorized brokered Carbon review on locally qualified agy
1.5.28. Verify the admitted image, Carbon High in the brokered execution
evidence, and the review outcome. Attempt 6 in
Consiliency/agent-harness#2624 is prior Carbon evidence. The new smoke
verifies the v1 route. Report its typed outcome and evidence without
credentials.

Executor/canary first-use preflight belongs to a separate implementer.
Consider `484e337f1`, `4bea9d495` and `20dc01e7d` separately as a small
diagnostic and degraded-receipt PR, with security-focused review of
provider-derived failure-record content. This plan-only commit awaits
independent review before implementation.
