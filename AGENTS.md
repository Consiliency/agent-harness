# AGENTS.md

Agent guidance for contributors working in this repository.

This is the anchor for agent-facing conventions in `agent-harness`. Keep it
tight and self-contained.

## Helping a user install or configure the harness

Start with `docs/TEAM-ONBOARDING.md`. Establish the target machine/harness,
executor authentication, governance requirements and closeout authority; reuse
decisions already supplied by the user. Follow its manual-closeout first-run
path and report installation, provider readiness and review readiness separately.
This repository's contributor rules are not a governance policy to copy into
the user's project.

## Contributing to this repository

Local checks, required CI checks, Gate A dispatch and the skill-regeneration rule are in
`CONTRIBUTING.md`.

## Test load on shared hosts

On team hosts and other shared machines, never run whole-suite, unbounded parallel
or diff-selected tests (`local_check.py --full`, `pytest -n auto`, `make check`). Run
targeted files serially without `-n` and with a timeout, and leave full verification to hosted CI or Gate A.
Details: `phase-loop-runtime/AGENTS.md`.

## Referencing issues & PRs (multi-repo)

`agent-harness` is one node in a multi-repo fleet, so a bare `#123` is
ambiguous — it could mean an issue or PR in any repo. Always qualify the number
with its repository:

- Write `agent-harness#130`, or the fully-qualified `Consiliency/agent-harness#130`.
- Never write a lone `#130`.

This applies **everywhere a number appears**: chat and status updates, commit
messages, PR and issue bodies, handoffs, and closeout reports. When you
reference an issue or PR in another repo, qualify it with that repo
(`portal#42`, `consiliency-contract#7`), never a bare `#42`.

## Vendor harness versions

Vendor harnesses (Claude Code, Codex, Grok, Gemini/agy) run their newest release on the
channel the fleet follows, as soon as it is out, several times a day if needed.

- Never pin, hold, delay or roll back a vendor harness to wait for qualification, and never
  propose it. A build proven faulty may still be withdrawn through the normal release process.
- If a build must be qualified, the first dependent repo to run it qualifies it and passes the
  result upstream wherever the evidence transfers. Otherwise qualification starts
  automatically when the build is released.
- A per-version approval, manual step, attended slot or runtime release per vendor build is a
  design defect. Report it and fix the mechanism; do not ask the owner to approve one version.
- An unqualified build may be refused for the use that needs qualification (for example, a
  review-board seat). This rule never weakens a check, and it grants no spending, sign-in or
  installation authority.
- It covers vendor harness binaries. Lockfiles, dependency hashes and contract digests keep
  their own rules.
- If an existing plan or contract in this repo requires more, that is not a reason to pin:
  raise it as a defect against that contract. "Pin inputs" under "Plan discipline" does not
  cover vendor harness builds.

## Plan discipline (why phases stall)

The failure mode that has cost this repo the most is a plan that pins its own
future history — exact commit SHAs, commit counts, or the topology of work not yet
done. Future SHAs are unknowable when the plan is written, and prescribed counts or
topology are brittle under rebase, squash, and unrelated landings, so the plan
becomes unsatisfiable and every landing forces another amendment.

- **Pin inputs, never your own outputs.** Upstream contract digests, schema
  versions, and frozen-artifact hashes are fine. SHAs, counts, or tree shapes of
  commits this plan will create are not.
- **Where the roadmap declares goal IDs** (`EC-<ALIAS>-<N>`), reference them; never
  restate or paraphrase. A paraphrase drifts and then two documents disagree about
  "done". Legacy phases without IDs remain supported.
- **Keep plans short and let frozen artifacts carry the detail.** The execution
  plan has a word budget of 2000 plus 500 per lane by default, configurable per
  repo and per phase (`docs/phase-loop/plan-budget.md`; `validate_plan_doc.py`
  check (S) warns above it); the frozen artifacts it references have no cap. When a plan runs long, move the
  detail into an artifact rather than cutting it.
- **Watch the ratio.** If plan amendments start outnumbering implementation, stop
  and diagnose rather than pushing through.

Full rationale, measured evidence, and the portable (one-machine) version:
`docs/agent-phase-convergence.md`.

The destination for filed deferred board findings is defined in
`docs/registers/deferred-findings.md`.
