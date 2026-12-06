---
phase_loop_plan_version: 1
phase: OUTCOME2554
roadmap: .consiliency/plans/artifacts/outcome-phase-verification-v1.md
roadmap_sha256: a05eec359522680582c6a39ef068c9e4339c932cc0e94d4c2a9c9c98f71c6da5
automation:
  suite_command: [timeout, '300', uv, run, --frozen, --group, test, --project, phase-loop-runtime, python, -m, pytest, -p, 'no:cacheprovider', -q, phase-loop-runtime/tests/test_phase_test_outcomes_2554.py]
---
# Detailed plan: outcome-based phase verification

## Task
**Outcome served:** standalone: a phase can report verified only when its recorded
run successfully executed attributable proof, with auditable failure evidence.

Redesign Consiliency/agent-harness#2554 (Refs agent-harness#1825,
agent-harness#2293). Deliver a reviewed plan before implementation. The frozen
[design contract](artifacts/outcome-phase-verification-v1.md) settles outcomes,
attribution, refusals, compatibility and every pre-review finding. Its input
digest above pins an existing artifact, never future implementation history.

## Research summary
The complete PR body/diff and pre-review were read. `verification_evidence.py`
records command exits and sealed artifacts, while discovery performs read-only
static selector analysis; `_run_execute_verification_impl()` currently reduces
the artifact without per-test observations. Reuse its process execution, seal,
v3 extension and sanitized runner-summary machinery; add observed pytest
lifecycle evidence instead of predicting execution from selectors. The six
pre-review blockers are unexecuted hypotheses; implementation must establish
their red cases before claiming reproduction.

## Changes

### `phase-loop-runtime/src/phase_loop_runtime/phase_test_outcomes.py` (create)
- Context, ownership, referenced-change attribution and regression-binding reducer
  — add — give one bounded home to frozen contract §§1–5.
- `prepare_phase_context`, observation context manager and sidecar validator —
  add — freeze a runner-derived baseline, bind snapshot/run/stages, and persist
  exact zero/unverifiable/check-error refusals. Never use plan-selected base refs.

### `phase-loop-runtime/src/phase_loop_runtime/phase_test_collector.py` (create)
- Trusted stdlib-only pytest plugin — add — record selected items (definition location,
  resolved fixture definitions) and
  setup/call/teardown/session outcomes in the verification subprocess (§2).
  Require complete evidence; JUnit alone supplies no proof.

### `phase-loop-runtime/src/phase_loop_runtime/verification_evidence.py` (modify)
- `_run_process` and internal observation context — modify — instrument supported
  pytest invocations, retaining original/effective argv and exact stage identity.
- `_validate_verification_commands_impl` and selector advisory helper — modify/add
  — move collisions out of blocking findings without changing the public
  two-argument API; preserve structural/executable/path validation.
- Extension registry, `_bind_sidecar_extension`,
  `validate_verification_artifact_for_plan` — modify — register/replay the new
  sidecar, append without replacing existing v3 namespaces, and preserve seals.
  The public `run_verification` signature stays frozen.
- Static zero-attribution helper proposed by agent-harness#2554 — replace if
  present — static reachability cannot award verification credit.

### `phase-loop-runtime/src/phase_loop_runtime/discovery.py` (modify)
- `validate_plan_verification_commands_for_intake`, owned-pattern extraction and
  new read-only advisory helper — modify/add — union all ownership forms, parse
  optional regression bindings, keep static collision/reachability advisory,
  and distinguish executable verification stages from acceptance examples.
- Proposed `detect_plan_zero_phase_attributable_tests` — replace if present —
  outcome reduction belongs to the actual runner attempt, never a plan reread.

### `phase-loop-runtime/src/phase_loop_runtime/runner.py` (modify)
- `_execute_dispatch_preflight_gates` and execute metadata wiring — modify —
  initialize/reuse context before child launch for direct, wave and work-unit
  routes; include resume/repair parity and recorded intake advisories.
- `_run_execute_verification_impl` and `_runner_verification_fails_closed` — modify —
  enable stage observation, validate required namespaces together, persist attribution
  summary on every verdict, and fail closed on the three attribution codes regardless of
  `PHASE_LOOP_VERIFY_ENFORCE` (§5). Existing failures retain
  primary precedence. No caught exception can convert failure into success.

### `phase-loop-runtime/src/phase_loop_runtime/closeout.py` (modify)
- `_apply_verification_evidence_gate` — modify — validate a new attempt's
  artifact with the plan-aware reader and treat the three attribution codes as
  authoritative under every `PHASE_LOOP_VERIFY_ENFORCE` posture (§5).

### `phase-loop-runtime/tests/test_phase_test_outcomes_2554.py` (create)
- Context, collector/reducer, binding, compatibility, mutations and runner-mode
  cases — add — implement the full §6 matrix with local synthetic repos/streams
  and tiny serial pytest subprocesses. Cover all N findings as well as B1–B6.

### `phase-loop-runtime/tests/test_verification_evidence.py` (modify)
- Outcome/subprocess cases B1–B4 and namespace/seal composition — add/modify —
  show excluded/skip-only runs earn zero, unreadable stages never disable other
  evidence, and failures persist. Add mutation-sensitive positive controls.

### `phase-loop-runtime/tests/test_preflight_verification.py` (modify)
- Mixed ownership and legitimate phase cases B5/B6, advisory aggregation —
  add/modify — accept regression commands beside proof, directories/globs,
  module fixtures/constants and explicit existing-regression bindings.

## Documentation impact
-
  `phase-loop-runtime/src/phase_loop_runtime/_contract_docs/runtime/verification-evidence-contract.md`
  — modify — document the outcome predicate, registered schemas, refusal codes,
  historical receipt treatment and regression-binding syntax. Preserve existing
  frozen paragraphs; append the new extension/composition contract.
- `CHANGELOG.md` — modify — add an Unreleased entry stating pytest-only observed proof
  scope, the `not_applicable` disposition, unsupported-runner behavior and in-flight
  plan migration.
- This plan, its frozen artifact and `plans/manifest.json` are the planning
  artifacts; append one detailed entry through the typed manifest API.
  No other cross-cutting doc or skill changes are required.

## Dependencies & order
1. Reproduce §6 blocker cases against the reviewed design and write red
   assertions/nearby positives; capture protected-input identities.
2. Add collector/context/reducer, then subprocess integration and namespace
   composition. Tests precede implementation in the same bounded workstream.
3. Wire intake advisories and runner enforcement, then documentation and mutation
   receipts. Run one check at a time; independent plan review precedes execution.

No provider, qualification, release or cross-repository dependency blocks this
work. Six runtime source files, one cohesive verification concern; keep any
new runner adapter or unrelated refactor out of scope.

## Verification
Run on dev0, or on ai in a private scratch worktree under its project admission lock and
PSI gates, serially, under `timeout 300`. Before each check inspect
`hostname`, `free -h`, `/proc/loadavg`, `nproc`, `/proc/pressure/memory`, and effective
cgroup memory/CPU limits and usage. Defer if shared-host headroom is insufficient.
No full suite, live provider or test fanout. Do not run these future test commands
as part of the plan-only PR:

```sh
timeout 300 uv run --frozen --group test --project phase-loop-runtime python -m pytest -p no:cacheprovider -q phase-loop-runtime/tests/test_phase_test_outcomes_2554.py
timeout 300 uv run --frozen --group test --project phase-loop-runtime python -m pytest -p no:cacheprovider -q phase-loop-runtime/tests/test_verification_evidence.py
timeout 300 uv run --frozen --group test --project phase-loop-runtime python -m pytest -p no:cacheprovider -q phase-loop-runtime/tests/test_preflight_verification.py
```

Use an absolute checkout `PYTHONPATH` including runtime `src` and `tests` when
running those commands, including their subprocesses. Check pytest configuration
does not override serial execution. Apply §6 mutation targets one at a time in
a disposable copy and record killed assertion plus restored pass. Hosted CI owns
full-suite verification; dispatch Gate A before implementation merge if required
by `CONTRIBUTING.md`. No merge is authorized by this planning task.

Planning validation runs the repository `validate_plan_doc.py`,
`plan_pin_lint.find_plan_pin_violations` API and `python -m
phase_loop_runtime.plan_manifest check --repo .`, each serially under
`timeout 300`; record actual results in the handoff. Inspect `git diff --check`
and the changed-path list to establish documentation-only scope.

## Acceptance Criteria
- [ ] `test_verification_evidence.py` demonstrates B1/B2 zero-witness refusals
  and an actual passing phase call as path-entered control; falsifier: replacing
  observed execution with static reachability makes its exact-node/count
  assertions fail.
- [ ] `test_phase_test_outcomes_2554.py` demonstrates B3/B4 typed persisted
  refusals with a readable passing run as path-entered control; falsifier:
  unknown-command global abstention, exception-to-success or failed-git-as-empty
  mutations make assertions fail.
- [ ] `test_preflight_verification.py` and the §6 subprocess cases accept B5/B6
  referenced-change and explicitly bound regression proof only after actual passing
  execution; falsifier: literal-only ownership, function-only fingerprints, module-wide
credit or reason-only exemptions make assertions fail.
- [ ] `test_phase_test_outcomes_2554.py` proves new-attempt enforcement for
  in-flight plans and historical `legacy_unchecked` replay, with LEGIBLE/PROOFGATE
  coexistence as path-entered control; falsifier: receipt reuse or namespace
  replacement makes assertions fail. No per-version approval gate is introduced.
- [ ] §7 protected file identities and `sdk_proof_bindings` compare equal before
  and after implementation; falsifier: any jail profile, Claude SDK binding or
  agy closure delta fails the scope comparison instead of refreshing a pin.

- [ ] `test_phase_test_outcomes_2554.py` shows a zero-witness attempt blocked by the
  runner reduction (direct, wave and work-unit routes) and by the closeout evidence gate
  with `PHASE_LOOP_VERIFY_ENFORCE` unset and set to `warn`, with a witnessed attempt as
  path-entered control; falsifier: routing attribution codes through the posture check,
  or using the generic closeout reader, makes assertions fail.

## Context
Standalone detailed plan, not a new roadmap phase. The extra phase-validator
sections and frontmatter below/above provide machine-checkable ownership and
input anchoring while retaining the detailed-plan structure and manifest type.
The frozen artifact carries uncapped detail; this execution plan stays below
the 2000-word base budget even before lane allowance.

## Interface Freeze Gates
Consume the existing public verification API, seal and namespace contracts.
§7 quotes the relevant frozen lines. No new frozen protocol vocabulary, phase
status or closeout token; the new registered evidence namespace and reason
codes extend the evidence contract only. Produce the §2–5 sidecar/policy
contract, without pinning future commit identities, counts or topology.

## Lane Index & Dependencies
SL-1 — Outcome evidence and documentation
  Depends on: (none)
  Blocks: (none)
  Parallel-safe: no

## Lanes
### SL-1 — Outcome evidence and documentation
- **Scope**: One serial implementation workstream; changes enumerated above.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/phase_test_outcomes.py`, `phase-loop-runtime/src/phase_loop_runtime/phase_test_collector.py`, `phase-loop-runtime/src/phase_loop_runtime/verification_evidence.py`, `phase-loop-runtime/src/phase_loop_runtime/discovery.py`, `phase-loop-runtime/src/phase_loop_runtime/runner.py`, `phase-loop-runtime/tests/test_phase_test_outcomes_2554.py`, `phase-loop-runtime/tests/test_verification_evidence.py`, `phase-loop-runtime/tests/test_preflight_verification.py`, `phase-loop-runtime/src/phase_loop_runtime/_contract_docs/runtime/verification-evidence-contract.md`, `CHANGELOG.md`, `phase-loop-runtime/src/phase_loop_runtime/closeout.py`
- **Interfaces consumed**: `run_verification` (pre-existing), v3 namespace registry (pre-existing).
- **Interfaces provided**: `phase_test_outcomes.v1`, `phase_regression_bindings.v1`.

| Task | Type | Deliverable |
| --- | --- | --- |
| V1 | test | §6 red/positive cases and protected-input baseline |
| I1 | impl | §1–5 collection, attribution and refusal integration |
| V2 | test | Mutation kills and restored serial passes |
| D1 | docs | Contract/CHANGELOG sweep and scope comparison |

## Execution Notes
Keep intake read-only. Unknown runners contribute no witness and cannot turn
off other stages; missing expected evidence fails closed. Fixture/parameter changes
qualify through referenced-change attribution for the nodes that use them;
rename/deletion-only work can use an
exact reviewed regression binding. Historical receipts are never upgraded into
new proof. All future implementation paths are owned exactly above. No skills
regeneration or protected-input refresh is part of the work.

## Spec Closeout Plan
- decision: canonical_spec_update
- `spec_delta_closeout.v1`: target surfaces are the evidence contract and
  CHANGELOG; evidence paths are the observed run sidecar, raw stage streams and
  serial/mutation receipts. `metadata_only` is false for implementation and true
  for this planning-only delivery. Preserve existing frozen source paragraphs.
