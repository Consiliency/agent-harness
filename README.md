# agent-harness

The harness-neutral **phase-loop** orchestration runtime + cross-harness workflow
skills, extracted from a private fleet repo into a public, Apache-2.0 package.

- **`phase-loop-runtime/`** — the orchestration engine + CLIs (`phase-loop`,
  `codex-phase-loop`). Deterministic; it dispatches each roadmap phase to a child
  executor (codex / claude / gemini / grok / opencode / pi) — it isn't tied to one
  harness.
- **`phase-loop-skills/`** — the harness-neutral workflow skill bundle covering the
  roadmap → plan → execute loop, cross-vendor review, and skill authoring, each skill
  with optional per-harness overrides. See
  [`phase-loop-skills/README.md`](phase-loop-skills/README.md) for the generated bundle;
  authored sources live in `skills-src/`.

## Start here

Follow [Team onboarding](docs/TEAM-ONBOARDING.md) for the canonical setup path,
whether you use one machine or a fleet, inside or outside a tailnet. Agents should
start there too: establish the user's executor, governance needs and publishing
authority before the first real run.

The runtime requires Python 3.12+ since 0.7.27 (agent-harness#1549); older runtime
interpreters must be upgraded. Host-side jail helpers retain their separate
3.10-compatible contract. Governed falsifier nodes importing this runtime under an
older host interpreter fail closed and remain blocking receipts. See the
[release handoff](docs/releases/outside-agent-release-handoff.md) for qualification
evidence, release-cut gates and historical runtime smoke limitations.

With `uv` already installed (otherwise use the installer below):

```sh
uv tool install phase-loop-runtime
phase-loop --version
phase-loop doctor --json
```

**`run` needs a roadmap.** It executes `specs/phase-plans-v<N>.md`, so a repo without
one exits with `no specs/phase-plans-v*.md roadmap found`. Either author that file
yourself (see `specs/phase-plans-v1.md` in this repo for the shape; drop its
`DELIVERED` status banner when you copy it, because a delivered roadmap cannot be
selected, and check the result with `phase-loop validate-roadmap <path>`), or install the workflow skills and
let the `phase-roadmap-builder` skill write it from a plan or a conversation:

```sh
git clone https://github.com/Consiliency/agent-harness
agent-harness/install-agent-harness.sh --harness claude   # or codex | gemini | opencode | all
```

The optional `specs/roadmap-status.json` registry (`roadmap_status_manifest.v1`)
records `active`, `delivered`, `superseded`, and `advisory` lifecycle statuses.
It must cover every Git-tracked `specs/phase-plans-*.md` file exactly, with each
status matching that roadmap's own banner and exactly one active roadmap named
by `selected_roadmap`. Advisory roadmaps validate but are never selected or
dispatched. Their exact line-3 banner, after an H1 and a blank line, is:

```markdown
> # ADVISORY — not runner-selected (2026-11-04)
```

Use a valid ISO calendar date. Advisory status requires the registry; it is the
authority. A registry/banner mismatch is a typed refusal. Without a registry,
only the exact advisory banner on line 3 is refused for selection and dispatch.
Other advisory wording keeps main's legacy behavior, including near-miss banners.
Existing malformed `STATUS` declaration refusals (such as `> Status: advisory`)
still apply.
`validate-roadmap` emits non-blocking WARNINGs for advisory-looking text outside
the exact banner; these warnings never affect selection.

Upgrade the runtime before registering advisory
entries: with a registry present, older readers reject the unknown status even
if an active roadmap is selected. Without a registry, older runtimes may treat
an advisory banner as a legacy roadmap and run it. Promotion requires a separate
owner decision and coherent changes to
the banner, registry status, selected path, and previous active roadmap's status.

With a roadmap in place, `phase-loop run` drives it unattended. Two defaults worth
knowing before that first run:

- **Closeout pushes by default.** A completed phase commits and pushes; `--no-push`
  falls back to a manual closeout, and `--closeout-mode manual|commit|push` selects
  explicitly.
- **"No subscription auth" means the runtime.** The engine makes no model calls and
  needs no login of its own, but each executor CLI you dispatch to (codex / claude /
  gemini / grok / opencode / pi) authenticates itself.

`consiliency-harness` is a thin **dependency shim** that pulls the `phase-loop-runtime`
engine (it ships no code and no console script of its own; the obvious PyPI name
`agent-harness` is an **unrelated third party**). With zero configuration you get:

- **Autonomous by default.** Opt into cross-vendor review explicitly with
  `--governed` (on `run`, `resume`, `dry-run` and `run-train`) when required; a
  Python caller passes `run_mode="governed"` to `run_loop`. The CLI does not apply
  `PHASE_LOOP_RUN_MODE`; exporting it does not activate governed mode. Only the
  standalone direct-lane, delegated-child and work-unit resume APIs fall back to it, when no
  `run_mode` is passed and no enclosing run sets one. Governed runs refuse the Pi executor
  (`governed_executor_unrecorded_provider`); use codex, claude or gemini. In a
  repository that has switched to the tier policy, planning and production-code reviews
  need codex, claude, gemini and grok as reviewers, so a governed phase authored by any of
  them holds before launch. Docs-only and tests-only changes hold too: their policy asks for
  one reviewer, below the governed floor of three. The selected executor still needs its own authentication; a
  single provider cannot satisfy independent cross-vendor review.
- **Picks an executor; a failed sign-in stops the run.** With no `--executor` and no
  plan or roadmap preference, a run uses the harness it was started from if that is usable,
  else the only installed and authenticated executor, else codex. If the selected executor
  is not authenticated, the phase is **blocked and the run stops**. Fix the sign-in, then clear
  the phase with `phase-loop reopen --phase <ALIAS> --reason "<why>"` before running again. For
  five minutes after such a failure (30 when the check before launch reports a quota problem) dispatch skips that executor and
  may use another one, even if you name it with `--executor`; add `--reset-capability` to try it
  again at once. An executor CLI that is not installed is handled like a failed sign-in, and
  the blocker names the missing program.
- **Skills already inside the wheel.** `phase-loop run` / `dry-run` resolve their
  workflow skill packs from `skills_bundle/**` shipped **in the wheel** — no
  dotfiles checkout. (A custom `PHASE_LOOP_SKILL_SOURCE_PLUGINS` provider, if you
  set one, must return **absolute** roots.)

**Verify an install (agents parse this).** `phase-loop doctor --json` emits the versioned
`phase-loop-doctor.v1` payload — assert its `schema` field **and the exit code**, rather
than grepping installer console output. Stdout stays parseable JSON even when the command
fails, so `schema` alone will green-light a failure. `--fail-on-stale` exits non-zero only
on staleness among gating, repo-owned targets; an unreachable registry degrades to
`unknown` and must **not** be read as failure. `schema` proves the CLI, not the skills —
check `install_surfaces[]` for that, and check **the entry matching how you installed**: a
`wheel-bundled-skills` entry reads `present` after a plain `pip install` even when the
interactive harness skills are missing, so asserting the wrong one is its own false green.
Full contract, including the per-install-mode pass condition: `docs/TEAM-ONBOARDING.md`.

## Install — two surfaces

**Both surfaces are supported; pick by how you drive the runner.**

**(1) Wheel-bundled skills** — the primitive itself. `pip install
consiliency-harness` (or the engine directly, `pip install phase-loop-runtime`)
gives you the `phase-loop` / `codex-phase-loop` CLIs with the workflow skills
bundled in the wheel, so `phase-loop run` works with no dotfiles. Pin a release with
`pip install phase-loop-runtime==X.Y.Z` (replace `X.Y.Z` with a published version).
The shim's version is independent of the runtime's version.

**(2) Interactive-harness skills** — if you drive an interactive harness (Claude
Code, Codex, Gemini, OpenCode) and want the workflow skills **copied into that
harness's skill root** (`~/.claude/skills`, `~/.codex/skills`, `~/.gemini/skills`,
`~/.config/opencode/skills`), run the installer script. Cross-OS (macOS / Linux),
no tailnet / 1Password / Homebrew / dotfiles clone:

```sh
git clone https://github.com/Consiliency/agent-harness
agent-harness/install-agent-harness.sh --harness all   # claude + codex + gemini + opencode (or pick one)

# …or the one-liner:
curl -fsSL https://raw.githubusercontent.com/Consiliency/agent-harness/main/install-agent-harness.sh | bash -s -- --harness claude
```

This installs the `phase-loop`/`codex-phase-loop` CLIs (via `uv tool`) **and** the
harness workflow skills into your skill root. It auto-resolves the current release
(no hardcoded ref); `--ref vX.Y.Z` pins one explicitly. To update a **clone**, `git pull`
first — re-running a stale checkout reinstalls its own `RELEASE_PIN`, not the current release.

> [!IMPORTANT]
> **The install-friendly name is `consiliency-harness`; the engine is
> `phase-loop-runtime`.** Do **not** `pip install agent-harness` — the
> `agent-harness` project on PyPI is an **unrelated third party**, not this CLI. `consiliency-harness` is a pure dependency
> shim (sole dep `phase-loop-runtime>=0.6.1`, zero `[project.scripts]`) that resolves
> to the real engine; `pip install phase-loop-runtime==X.Y.Z` installs that engine
> directly. Both are built by trusted-publishing release workflows under
> `.github/workflows/` (never an agent-typed credential).

## Outside-agent conformance

Outside-agent release preparation is documented in
`docs/releases/outside-agent-release-handoff.md`, with package/check evidence,
contract/vector pin metadata, governed-pipeline validator pin instructions, and
the maintainer-owned publish boundary. The user-facing conformance contract and
advisory-vs-authoritative split remain in `docs/outside-agent-conformance.md`.
The advisory `outside-agent-preflight` command is available for local producer
checks; governed-pipeline must use `outside-agent-validate` for authoritative
validator evidence after maintainers publish or pin the runtime.

## Autonomy & review gates

The runner is built to drive phases **unattended**. Closeout review gates
(doc-delta, verification-evidence, visual-evidence) default to recording a
finding and continuing rather than halting, and never require a human.

These closeout checks, among others, are separate and block by default, whatever
`PHASE_LOOP_REVIEW` says:

- A nonzero verification exit always blocks; a red suite is not a warning.
- A phase reported as passed blocks when its verification evidence is invalid, or is missing
  although the plan declares `automation.suite_command`. `PHASE_LOOP_VERIFY_ENFORCE=warn`
  relaxes some of these findings.
- Stale placeholders in public docs block a phase whose plan declares it a release phase,
  unless `PHASE_LOOP_DOCS_FRESHNESS` is `warn` or `off`.

Dial the strictness of the review gates with `PHASE_LOOP_REVIEW`:

- `warn` (default) — record findings to the closeout, the loop continues.
- `block` — a finding refuses `complete` (with an agent-recoverable, non-human
  blocker; the agent fixes it by updating docs, attaching a verification log or
  screenshot, or recording a justified opt-out).
- `off` — skip these review gates. The separate checks above still apply.

For periodic human review, bound the run (`--max-phases N`) and read the findings
summary between runs rather than blocking mid-loop. See `CHANGELOG.md` (rigor-v1)
for the full list of gates.

Who commits, pushes and opens pull requests in your repo — and which of that you can
turn off — is in
[docs/branch-and-publication-flow.md](docs/branch-and-publication-flow.md).

## Making phases converge

Running the harness is the easy part; keeping a phase from grinding is the part
that bites. `docs/agent-phase-convergence.md` is the field guide — what a
non-converging phase looks like early, the plan-level mistake that causes most of
it (plans that pin their own future commit SHAs, counts, or topology), and the
smallest set of changes that fixed it here.

Worth reading before your first real phase, especially if you are adopting this in
another repository: most of the advice needs only a text editor and one CI job.

## Model routing (two axes)

Model selection has two independent axes:

- **`model_policy`** — *what model*. A `model_class` role layer
  (`planner`/`reviewer`/`implementer`/`worker`) resolves to a concrete model per executor.
  The runtime ships a default and applies it in every repository (planning and review at
  `max` effort, or the provider's ceiling where that is lower; implementation at the
  implementer model). Plan and roadmap execution policies, `--model` and `--effort`
  override it.
- **`run_mode`** — *how governed*. `autonomous` (default) runs unattended with no
  panel; `governed` (opt-in with `--governed`) adds a
  cross-vendor advisor-board review at planning and pre-merge, bounded, with a
  non-human escalation terminal. Candidate seats are codex / gemini / claude / grok;
  a seat joins when its CLI is on `PATH` and authenticated and its vendor is not the
  author's, and a review holds when too few usable, independent reviewers remain. Governed review applies to
  serial dispatch and to concurrent phase and lane waves.

"Autonomous default" means the **run_mode**, not the absence of a policy — the
tiered `model_policy` is on by default; the panel is what's opt-in. See
`CHANGELOG.md` (model-routing-v1).

## Cross-repo release train

The `phase-loop run-train` coordinator orchestrates changes that span multiple
repos in one coordinated train: draft PRs open in topo order, a train-level
governed review gates the entire diff, then nodes merge sequentially with each
downstream re-verified against the upstream **MERGED SHA** before its own merge.

### Quick start

```sh
phase-loop run-train --train train-roadmap.md            # P3: open all draft PRs
# P4: review + sequential merge. Each new governed review needs a review-material
# manifest; see docs/phase-loop/cross-repo-train-authoring.md.
phase-loop run-train --train train-roadmap.md --governed --review-material material.json
```

### Train roadmap format

```markdown
# Release Train: my-feature

## Nodes

### Node: repo-a / specs/plan-a.md
**Depends on:** (none)
**Channel:** (none)

### Node: repo-b / specs/plan-b.md
**Depends on:** repo-a / specs/plan-a.md
**Channel:** submodule path=vendor/repo-a
```

Channel types:

- `submodule path=<path>`: the downstream has a git submodule of the upstream at `<path>`.
- `pin file=<file>`: the upstream SHA is written as the whole content of `<file>`.
- `pin file=<file> key=<dotted.json.key>`: `<file>` is JSON, and the SHA is set at that
  nested key.
- `order-only`: merge after the upstream; no SHA is injected.

### Safety invariants (structural, not advisory)

- **Zero PRs on preflight failure** — preflight runs on all repos before any PR opens.
- **No merge before train approval** — governed review gates the full diff;
  a rejection is a non-human terminal (`human_required=False`).
- **False-green killer** — before each downstream merge, `set_upstream_ref` is
  called with the upstream MERGED SHA (not the draft SHA) and the downstream is
  re-verified. Order is asserted in `phase-loop-runtime/tests/test_train_invariants.py`.
- **Forward-only** — a downstream re-verify failure halts the train; upstream
  merges stay merged.
- **Train state off `.phase-loop/`** — the ledger is never written inside any
  repo's `.phase-loop/` directory.
- **Crash-resumable** — re-run with the same `--train` file; the ledger drives
  which nodes are skipped (already merged) or retried (blocked).
- **Autonomous boundary** — without `--governed`, the coordinator stops at
  `drafts_open`; cross-repo merges are never auto-merged.

### Documented limitation

The merged downstream PR carries the **draft-time upstream pin**, not the
merge-commit SHA. Use expand/contract upstream contracts (additive first,
backward-compatible) so sequential merges are safe. See
`phase-loop-runtime/src/phase_loop_runtime/_contract_docs/phase-loop/protocol.md`
("Cross-Repo Release Train") for the full protocol spec and ledger shape, and
`docs/phase-loop/cross-repo-train-authoring.md` for authoring a train.

## License

Apache-2.0 (see `LICENSE` / `NOTICE`).

For local evidence and review storage, see [scratch cleanup and output retention](docs/phase-loop/output-retention.md).

Lane execution defaults to bounded, isolated ready waves (ceiling four), with
explicit serial switches. See [lane scheduling](docs/phase-loop/lane-scheduler.md)
for fallback, recovery, and the provisional 2 GiB memory policy.
