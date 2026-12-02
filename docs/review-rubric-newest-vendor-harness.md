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
     binary SHA-256 allowlist/dict/tuple/set/list/call-argument that must be edited
     for each new vendor release.
   - Any transfer of an older binary digest's approval or qualification receipt to a
     newer binary digest.
2. **Category (ii) — Attended human slot or manual per-build grant**:
   - Any TTY (`isatty()`), `input()`, `--attended`, `attendance_required`, manual
     slot epoch, or manual per-build grant minting step required to qualify a routine
     vendor CLI update (even under a renamed flag, env var, or helper function).
3. **Category (iii) — New `agent-harness` runtime wheel release per vendor CLI build**:
   - Any new wheel-bundled vendor release/tool-surface catalog or package-data table
     that forces cutting a new `phase-loop-runtime` PyPI release to admit a new vendor
     CLI version.

## Shrink-Only Allowlist & Value-Based Static Guard

- Existing legacy gates and frozen non-vendor integrity digests are tracked in
  `phase-loop-runtime/tests/data/per_build_vendor_gate_allowlist.json` and enforced by
  `phase-loop-runtime/tests/test_no_new_per_build_vendor_gates.py` across **all** Python
  files under `phase-loop-runtime/src/`, `phase-loop-runtime/scripts/`, and `ci/` by
  **literal value** (not variable name, container shape, or filename).
- That allowlist may **only shrink**: reject any PR that adds a new entry, increases
  `max_matches` / `max_entries` / `max_calls`, adds a new digest or version to
  `pinned_literals` / `pinned_versions`, or relaxes `require_attested_false`.
- Whenever a legacy gate is retired, its allowlist entry MUST be deleted in the same PR.

## Limits of Static Detection (Mandatory Reviewer Focus)

Static AST and pattern scanning cannot detect every possible per-build gate. Reviewers
MUST explicitly inspect PRs for these bypass shapes that static scanning cannot prove:

1. **Externalized config / environment version or digest pins**: Loading an approved
   vendor CLI version or binary SHA-256 from a config file, TOML/YAML/JSON setting,
   environment variable, or fetched static allowlist rather than verifying provenance
   and policy-based qualification receipts.
2. **Computed or obfuscated literals**: Constructing version strings or SHA-256 digests
   dynamically (e.g., string concatenation, `join`, base64/hex decoding, or integer
   version tuples like `(1, 0, 97)` compared with `==` instead of capability probes).
3. **Renamed non-TTY attended / manual gates**: Introducing a new manual approval slot,
   human confirmation file, time-window env var, or interactive prompt mechanism that
   does not reuse `isatty()`, `input()`, `--attended`, or legacy symbol names.
4. **Semantic transfer of prior approval**: Reusing an older build's qualification
   receipt or pinning hosts to an older vendor build when a newer tracked release exists.

Where static detection cannot prove compliance, reviewers must verify the absence of
per-build gating directly from the PR diff and require runtime tests proving that an
unseen newer vendor version can be qualified without editing harness source or cutting
a wheel.

## Mechanical Protection & Owner Merge Gate

- `.github/CODEOWNERS` lists `test_no_new_per_build_vendor_gates.py`,
  `per_build_vendor_gate_allowlist.json`, `docs/review-rubric-newest-vendor-harness.md`,
  and `.github/CODEOWNERS` itself under `@ViperJuice`, and
  `.github/workflows/per-build-vendor-gate-guard.yml` checks for explicit owner
  approval whenever a PR modifies those guard files.
- Any PR that modifies this rubric, `test_no_new_per_build_vendor_gates.py`,
  `per_build_vendor_gate_allowlist.json` (outside pure deletions of retired gates), or
  newest-version enforcement rules requires **explicit owner merge approval**.
- Note: `.github/CODEOWNERS` and workflow checks become non-bypassable once the owner
  enables code-owner review and marks `per-build-vendor-gate-guard` required in the
  repository ruleset.
