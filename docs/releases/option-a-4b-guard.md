# Option A Stage 1 (4(b)): Base-Defined Per-Build Vendor Gate Guard

Added the base-defined `pull_request_target` workflow `.github/workflows/per-build-vendor-gate-guard.yml`
(`per-build-vendor-gate-guard (base-defined, 4b)`), the value-based AST scanner and shrink-only
allowlist suite (`phase-loop-runtime/tests/test_no_new_per_build_vendor_gates.py`,
`phase-loop-runtime/tests/data/per_build_vendor_gate_allowlist.json`),
`docs/review-rubric-newest-vendor-harness.md`, and `.github/CODEOWNERS` entries to enforce
Owner Decision 4(b) across pull requests.

## How Base-Defined Enforcement Works

- Runs on `pull_request_target` using the **base branch's** workflow definition and the **base
  branch's** `test_no_new_per_build_vendor_gates.py` + `per_build_vendor_gate_allowlist.json`.
- Fetches the PR head as git objects and extracts every regular blob directly from the Git tree
  (`git ls-tree -r -z` + `git cat-file --batch`, ignoring PR-controlled `.gitattributes`
  `export-ignore` rules and failing closed on any symlink or non-regular entry in scanned or
  protected paths); no PR head code is imported or executed.
- Fails closed whenever a PR modifies any protected 4(b) guard file
  (`test_no_new_per_build_vendor_gates.py`, `docs/review-rubric-newest-vendor-harness.md`,
  `.github/CODEOWNERS`, `.github/workflows/per-build-vendor-gate-guard.yml`) or makes any
  non-shrinking change to `per_build_vendor_gate_allowlist.json`. Pure monotonic shrinkage of
  `per_build_vendor_gate_allowlist.json` without editing the guard itself passes automatically.

## Required Owner Repository Setting (Not Changed Automatically)

`.github/CODEOWNERS` enforces nothing by itself while `main`'s branch protection has
`required_pull_request_reviews: null` — and when the owner and agents act through the same GitHub
account, a PR review gate cannot distinguish owner approval from agent action anyway. To make the
base-defined guard non-bypassable on `main`, the owner needs to make this exact repository setting
change after merging `Consiliency/agent-harness#2415`:

1. **GitHub Settings -> Branches -> Branch protection rule for `main`** (or **Settings -> Rules ->
   Rulesets** targeting `refs/heads/main`):
   - Under **Require status checks to pass before merging** (`required_status_checks.contexts`), add:
     `per-build-vendor-gate-guard (base-defined, 4b)`
   - Where rulesets are used, pin the required check's expected source to **GitHub Actions** (or use
     a Required Workflow ruleset on the organization plan) so a PR's own workflow cannot spoof a
     same-named check.
2. *(Optional / informational)* Enabling `required_pull_request_reviews.require_code_owner_reviews`
   would activate `.github/CODEOWNERS` for distinct contributor accounts, but the base-defined
   required status check above is what actually blocks same-account PRs from weakening the guard.
