# Reviewer Rubric: Newest-Version Vendor Harness Rule (Owner Decision 4(b))

This rubric applies to every human and AI reviewer (GitHub Codex, delegated review
agents, and advisor-board panelists) reviewing pull requests in
`Consiliency/agent-harness`.

## Hard Rejection Criteria

Request changes immediately if a PR introduces **any new** gate across source code
(`phase-loop-runtime/src/`), packaged data (`phase-loop-runtime/src/phase_loop_runtime/data/`),
helper scripts (`phase-loop-runtime/scripts/`), CI scripts (`ci/`), or workflows
(`.github/workflows/`) that requires any of the following per vendor CLI release
(Grok, Codex, `agy`/Gemini, Claude):

1. **Category (i) — Per-build version or digest approval**:
   - Any hardcoded vendor CLI version string (`"1.0.97"`, `"1.5.4"`, etc.) or native
     binary SHA-256 allowlist/dict that must be edited for each new vendor release.
   - Any transfer of an older binary digest's approval or qualification receipt to a
     newer binary digest.
2. **Category (ii) — Attended human slot or manual per-build grant**:
   - Any TTY (`isatty()`), `--attended`, `attendance_required`, manual slot epoch,
     or manual per-build grant minting step required to qualify a routine vendor CLI
     update.
3. **Category (iii) — New `agent-harness` runtime wheel release per vendor CLI build**:
   - Any new wheel-bundled vendor release/tool-surface catalog or package-data table
     that forces cutting a new `phase-loop-runtime` PyPI release to admit a new vendor
     CLI version.

## Shrink-Only Allowlist Rule

- Existing legacy gates are tracked in
  `phase-loop-runtime/tests/data/per_build_vendor_gate_allowlist.json` and enforced by
  `phase-loop-runtime/tests/test_no_new_per_build_vendor_gates.py`.
- That allowlist may **only shrink**: reject any PR that adds a new entry, increases
  `max_matches` / `max_entries`, adds a new digest or version to `pinned_literals` /
  `pinned_versions`, or relaxes `require_attested_false`.
- Whenever a legacy gate is retired, its allowlist entry MUST be deleted in the same PR.

## Owner Merge Gate

Any PR that modifies this rubric, `per_build_vendor_gate_allowlist.json` (outside
pure deletions of retired gates), or newest-version enforcement rules requires
**explicit owner merge approval**.
