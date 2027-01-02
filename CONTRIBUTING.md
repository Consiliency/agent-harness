# Contributing to agent-harness

Agent-facing conventions are in [`AGENTS.md`](AGENTS.md). Read it first; the rules
below don't repeat it.

## Layout

- `phase-loop-runtime/`: the `phase-loop-runtime` package (engine, CLI, tests).
- `skills-src/`: the authored workflow skills, one tree per harness. Edit skills here.
- `phase-loop-skills/` and `phase-loop-runtime/src/phase_loop_runtime/skills_bundle/`
  are **generated** from `skills-src/`. Never hand-edit them; regenerate them (see
  [`docs/phase-loop/skills-canonical-source.md`](docs/phase-loop/skills-canonical-source.md)):

  ```sh
  python phase-loop-runtime/scripts/regenerate_skills_bundle.py
  python phase-loop-runtime/scripts/sync_skills_bundle.py
  ```

- `consiliency-harness/`: the `consiliency-harness` dependency shim.
- `docs/`: guides, contracts, release records and registers.

## Local checks

Requirements: Python 3.12 or newer for the runtime (`requires-python = ">=3.12"`), plus
[`uv`](https://docs.astral.sh/uv/).

On shared hosts, use only named test files, serially without `-n`, under `timeout`.
Leave whole-suite checks to hosted CI (see `AGENTS.md`).

- `make check` runs the checks your change can affect against `origin/main`. That covers
  ruff with CI's pinned version and config, plus the tests your diff can reach (doc-only
  diffs outside CI-trigger prefixes such as `ci/` and `.github/workflows/` select no
  tests). They run in a clean environment with a throwaway HOME and only the check's
  own Python and the system directories on PATH, which is how CI-only failures reproduce locally. `make check-full` runs the whole
  standalone suite, but is refused on shared hosts. Both skip the ~50-minute chronology test
  unless you call the script with `--with-chronology`. See
  `phase-loop-runtime/scripts/local_check.py --help` (and `--dry-run` to see what it would
  run).
- To run specific tests the way CI does, from the repository root:

  ```sh
  uv sync --python 3.12 --project phase-loop-runtime --group test --extra visual --extra claude-sdk --locked
  PYTHONPATH="$PWD/phase-loop-runtime/src:$PWD/phase-loop-runtime/tests" \
    timeout 300 phase-loop-runtime/.venv/bin/python -m pytest -q phase-loop-runtime/tests/test_entry_doc_check.py
  ```

  Use an absolute `PYTHONPATH`. A test that starts a child Python from another directory
  would otherwise import an installed copy instead of the tree under test.
- Docs checks, as CI runs them (requires `phase_loop_runtime` to be importable — run the
  `uv sync` step above to populate `phase-loop-runtime/.venv`, or invoke a Python 3.12+
  interpreter that has the runtime dependencies installed with
  `PYTHONPATH="$PWD/phase-loop-runtime/src"`):

  ```sh
  timeout 120 phase-loop-runtime/.venv/bin/python -m phase_loop_runtime.entry_doc_check --repo .
  timeout 120 phase-loop-runtime/.venv/bin/python -m phase_loop_runtime.cli docs-audit --repo . --base origin/main --json
  ```

## Pull requests

- Branch from `main` and open a pull request against `main`. Force-pushes to `main` are
  blocked.
- These checks must pass before a merge (branch protection on `main`):

  | Check | Workflow |
  |---|---|
  | `supervised contract publication` | `supervised-contract-intake.yml` |
  | `suite gate` | `test.yml` (the aggregate of the test suite jobs) |
  | `lint (pyflakes)` | `test.yml` |
  | `chronology retention guard` | `test.yml` |
  | `docs-freshness audit` | `docs-audit.yml` |
  | `gitleaks` | `scrub.yml` |
  | `check` | `release-consistency.yml` (package version and changelog consistency) |

  These also run on pull requests and are worth keeping green, but are not required:
  `entry-point docs verification` (`entry-doc-check.yml`), `skills-parity.yml`,
  `roadmap ownership (advisory)`, the package build workflows, `qualified-agy-image.yml`,
  `agy-catalog-provenance.yml`, `claude-sdk-audit.yml`, `per-build-vendor-gate-guard.yml`,
  `supervised-v2-evidence.yml`, the `supervised v2 source verification` job in `test.yml` and,
  for some paths, `jevdrill-companion.yml`, `laneexec-mounts.yml` and `seat-caps-gate.yml`.
- **The Gate A suite (run against a clean-room install of the wheel) does not run on pull requests.**
  It runs on pushes to `main`, nightly and on dispatch (`test.yml`), and in the release
  build on tags (`publish-pypi.yml`). If your change touches
  packaging, `skills-src/`, `docs/` paths that tests read, or workflows, dispatch it on
  your branch before merging:

  ```sh
  gh workflow run test.yml --ref <your-branch> -f chronology=false
  ```

- `docs-freshness audit` fails when a release surface (`.github/workflows/`, or a root-level
  release file such as `ruff.toml`) changes without its required doc: `CHANGELOG.md`, or for
  workflows either `CHANGELOG.md` or a `docs/release*` file. A decision in
  `.doc-decisions.json` does not satisfy a release surface. Other public surfaces (such as
  `cli.py` and schemas) need any doc change or a recorded decision. Update the docs in the
  same pull request.
- Changing skill text in `skills-src/` can change the recorded launch-spec golden
  (`phase-loop-runtime/tests/data/launchspec_golden/`). Regenerate the bundles and update
  the golden in the same pull request.
- Add a [changelog fragment](changelog.d/README.md) for user-visible behaviour.
  Ordinary pull requests can revise or remove pending fragments. Release
  preparation owns edits to `CHANGELOG.md`. Preserve its header and released
  history byte for byte. Record corrections in a new fragment. Place any
  forward-release explanation under `### Release preparation`.
- Reference issues and pull requests as `agent-harness#123`, never as a bare `#123`
  (see [`AGENTS.md`](AGENTS.md)).
- Larger changes are reviewed by a cross-vendor advisor board
  (`phase-loop advisor-board`, see
  [`docs/advisor-board-capabilities-card.md`](docs/advisor-board-capabilities-card.md)).
  How to keep that review loop bounded is in
  [`docs/agent-phase-convergence.md`](docs/agent-phase-convergence.md#8-bound-the-review-loop-portable).

## Security

This repository is public. Don't describe a security weakness in an issue, pull request,
commit message or test name. Report it privately with the **Report a vulnerability**
button on the repository's **Security** tab (Security → Advisories). See
[`SECURITY.md`](SECURITY.md).

## License

Contributions are made under the [Apache-2.0](LICENSE) license.
