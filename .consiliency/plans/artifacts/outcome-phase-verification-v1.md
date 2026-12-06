# Frozen design: outcome-based phase verification v1

This is the standalone scope and interface anchor for the detailed plan for
Consiliency/agent-harness#2554, referencing agent-harness#1825 and
agent-harness#2293. It adds no phase to an existing roadmap and declares no
roadmap goal IDs. The detailed plan uses this file as its `roadmap` frontmatter
anchor solely to let the existing phase-plan validator check its frozen input.
Implementation requires the independent plan review requested by the task owner.

## Inputs and research boundary

- agent-harness#2554: https://github.com/Consiliency/agent-harness/pull/2554,
  reviewed head be83d628. Its entire body and diff were read. It adds static
  intake reachability and post-run new/changed AST-node reachability, with no
  observed test outcomes; unreadable commands and internal exceptions abstain.
- The complete pre-review at
  `/home/viperjuice/workspace/reviews/agent-harness-exec/reviews/prereview-pr2554.md`
  was read. B1–B6 are code-reading hypotheses, not reproduced failures. Its N1–N8,
  isolation observations and cost observations are also resolved below.
- agent-harness#1825 describes regression selector collisions; merged
  agent-harness#2293 introduced read-only static intake discovery. Preserve the
  read-only property, change the evidentiary authority.
- Research used main at 2ec8c90a. This planning PR contains no implementation,
  tests, provider invocations, proof refresh, release update or environment install.

## 1. Decision and success predicate

For every **new runner-owned phase verification attempt** to which the predicate applies
below, success requires both:

1. Existing artifact/log integrity, environment-refresh, command, suite and
   separately required extension checks succeed.
2. Complete evidence from this attempt contains at least one **attributable,
   successfully executed test**. Commands in acceptance prose, collection lists,
   static AST discovery, terminal counts and old receipts never supply this witness.

**Applicability.** The predicate applies to a new attempt when any of the following holds:

- any declared stage is a supported pytest stage (§2);
- the plan declares `phase_test_attribution`;
- the ownership union matches a Python test module under the effective static pytest
  naming (`python_files`). This matching uses only owned patterns, tracked and current
  files and static config, never collection.

Where it applies, it holds even with no literal owned test paths. Source-only,
glob-owned, helper-only and deletion-only phases do not receive implicit success; an
explicit regression proof binding (§3) lets them use existing tests.

Where it does not apply, the sidecar records disposition `not_applicable` with every
stage key and runner classification. Examples are a repository verified only by `just
agent::`, npm, Go or shell stages, and a docs- or plan-only phase with no pytest stage
and no owned Python test module. The runner summary and closeout carry the disposition,
and the existing exit-code verdict stands. `not_applicable` is never reported as
outcome-proven.

There is no `no_new_tests` key, warning-only mode or environment switch. A phase in
scope with no runnable proof remains unverified; an independently authorized operational
disposition must retain that distinction and cannot fabricate this predicate.

**Executed** means pytest emitted a call-phase report whose outcome is `passed`
or `failed` for a selected item in this invocation. A successful witness further
requires setup, call and teardown reports all `passed`, no `wasxfail`, and no
`xfail` mark on the item. Failed executed tests cannot witness success and normal
command failure remains a failure. Runtime call skips have attempted execution
but are not executed tests for this gate. All static/dynamic skips, import skips,
xfail, xpass (strict or non-strict), even xfail marks under `--runxfail` or with a
false condition, and collection/setup-only items earn zero credit. An inactive
`skipif(False)` can earn credit if all three reports pass. A zero duration passing
call is valid; wall-clock duration is not execution evidence.

Reports must come from the exact command/suite stage actually launched, including
its effective cwd and arguments. Across stages, existential witness aggregation
is allowed. Every declared command must still pass its existing exit checks.
One failed attempt cannot borrow a pass from another run. Repeated executions
are separate observations; unique witness counts deduplicate by normalized
collection path and full nodeid within the attempt. A failed stage or failed
rerun is never erased by a later passing duplicate.

## 2. Runner-owned outcome collection

Choose pytest hook results, **not JUnit alone**: ordinary JUnit cannot reliably
distinguish call/teardown, xpass and exact collection paths. User JUnit remains
useful diagnostic output and is neither overwritten nor accepted as proof.

Create a stdlib-only `phase_test_collector.py`, explicitly loaded into the pytest
subprocess. The runner copies its installed trusted bytes into a private,
unpredictable stage directory, prepends that directory for module lookup, and
inserts `-p <unique_collector_module>` before pytest's `--`. It records the
collector digest and original/effective argv. No pytest/conftest/test imports
occur in the harness process or during intake. Test modules run only in the
ordinary verification subprocess that already runs repository code.

Initially instrument serial `pytest`, `py.test`, `python[3] -m pytest`, and the
existing supported `uv run` forms, including `--directory`/`--project` and leading
environment assignments/timeouts. Determine support without requiring `-k` or
appending a fake selector. Preserve every selector, addopts option and target;
never rewrite them to force a witness. Explicit `-n 0` is supported; distributed
pytest is an unobserved runner for this first adapter. A plan may keep a parallel
regression stage and add a serial proof stage. Plugin loading disabled or
overridden by config is detectable through missing lifecycle evidence.

- **Isolated interpreters.** An interpreter started with `-I` or `-E` ignores the
  collector's module path. Classify that stage `unobserved` and leave its argv
  untouched, rather than turn a green stage red.
- **No interference.** The collector never raises into pytest and never changes an
  outcome or exit status. Its own failure is recorded and maps to
  `phase_attribution_check_error`.
- **Distributed runs.** At configure time the collector detects distributed execution
  from the CLI, addopts or `PYTEST_ADDOPTS` (xdist `numprocesses`/`dist`, or a worker's
  `workerinput`). The controller then writes one `unobserved` session record with reason
  `distributed`, and workers write nothing. The stage credits zero without disabling
  other stages.
- **Subtests.** Subtest reports join their parent call. A failed subtest removes the
  witness; subtest reports are not ambiguous duplicates.

Arbitrary poetry/hatch/tox/nox/make/shell/unittest/Go/JavaScript runners are
`unobserved`, credit zero, and name the exact stage in diagnostics. They never
turn off analysis of other stages. An otherwise green attempt with a complete
observed witness can include such ancillary stages; if the predicate applies (§1) and
the only possible proof is unobserved, refuse `phase_attribution_unverifiable`. A
supported stage with
missing/broken expected evidence always refuses, even if another stage passed.
No wrapper traversal, shell parsing expansion or new runner adapters in scope.

Each stage has a fresh runner-selected output file and random invocation token.
The collector uses collection and runtest/session hooks to write JSONL records:

| Record | Required information |
| --- | --- |
| session_start | schema, invocation token, pid, resolved rootdir/cwd, collector digest |
| item | sequence, exact nodeid including parameter ID, canonical `item.path`, definition file and qualname, resolved fixture names with defining file and qualname, xfail-mark presence |
| deselected | sequence, exact nodeids; diagnostic, never a witness |
| report | sequence, nodeid, when (setup/call/teardown), outcome, wasxfail, duration |
| session_finish | sequence, exitstatus, selected/deselected counts, item/report counts |

Collection errors/internal errors and interruption are recorded as session
errors; no successful terminal record means incomplete evidence. The reducer
checks monotonic sequence, token, unique item registration, all report-to-item
joins, consistent session counts, terminal exitstatus versus process exit, and
complete lifecycle. Unexpected duplicate reports (including unsupported rerun
plugins), unknown outcome/record fields, conflicting identities and truncated
streams are ambiguous evidence. No fallback to JUnit, stdout or AST matches.
Limits: 32 MiB per stream, 1 MiB per record, 100,000 items; a stage that exceeds a limit
is `unobserved` with the bound named, credits zero, and refuses only when the predicate
applies and no other stage witnesses. Parse strict JSON with duplicate-key
and nonfinite rejection; retain raw streams for audit.

`phase-test-outcomes.json` is an atomic, versioned sidecar under the run root.
It contains `schema=phase_test_outcomes.v1`, policy, run/phase identity, plan
digest, baseline context digest, verification snapshot digest, ordered stage
records (stage key, original/effective argv, cwd, process exit, stream relative
path/length/SHA-256, collection and execution counts, unobserved/error reason),
credited nodeids with attribution reasons, final verdict/code/disposition, and diagnostics.
Use `commands:<index>` / `suite` keys, never argv equality to identify a stage.
Persist the sidecar on zero, unverifiable and internal-error outcomes as well
as success. `runner_verification.phase_test_attribution` records its path,
digest, counts, code and sanitized reason; existing launch/ledger propagation
then preserves that diagnostic. Never rely only on stderr.

Register `phase_loop_runtime.phase_test_outcomes` with record schema
`phase_test_outcomes_ref.v1` in the existing v3 registry. Its exact record fields
are `schema`, `path`, `byte_length`, `sha256`, `run_id`, `phase_alias`,
`plan_sha256`, `context_sha256`, `snapshot_sha256`. Sidecar paths must be regular,
non-symlink files contained in the runner root; raw stream references obey the
same rule. Bind on green and `nonzero_exit` artifacts; existing binder already
allows nonzero-exit data. Extend it to append to a validated v3 extension map as
well as upgrade v2, reject replacing an existing namespace, preserve all other
fields/extensions, and reseal exactly once per binding operation.

Plan-aware verification requires this namespace for new attempts and replays
the reducer and bindings on read; a saved `passed` label is not trusted.

Replay uses the retained streams together with the per-module baseline and snapshot
definition and binding digests stored in the sidecar. It never re-reads the working
tree, so later commits, rebases or cleanup cannot turn a recorded verdict into drift.

Generic v1/v2/v3 loading and public `run_verification(...)` stay compatible. A private
context manager enables subprocess observation for the runner without changing
that public signature. Run the new check alongside existing LEGIBLE/PROOFGATE
requirements; never substitute it for them or demand it from historical
LEGIBLE-only artifacts. New sidecars have no digest cycle with verification.json
or its log: the extension binds the sidecar, which binds streams/context/input
snapshot, and never hashes its containing artifact.

This evidence is runner-collected, not hostile-code attestation: a repository
with control of its pytest process can lie through plugins or mutate that
process. This bounded change does not claim isolation from malicious repository
code or prove that assertions cover a feature. It prevents static selection,
simple receipt reuse and identity-only changes from automatically claiming proof.

## 3. Attribution, provenance and path identity

Initialize an immutable baseline context in the common execute dispatch
preflight, before the first child runs (or with the in-flight derivation below), and
reuse it across direct, wave, work-unit,
repair and resumed executions. Store it atomically at
`.phase-loop/phase-test-contexts/<identity-hash>.json` keyed by repository identity,
canonical roadmap path and explicit phase alias, under the existing repo runner
lock. Include the original plan identity, baseline object and derivation,
policy, and context digest in launch metadata/evidence. Plan moves, re-addition,
amendment and retries cannot reset it. Pure plan intake does not write context.

When no context exists, derive P0: the **parent of the earliest introduction of the plan
along its unambiguous rename-following history**.

- Inspect history oldest first, preserve identity across deletion, re-addition and
  moves, and verify that the introducing commit and P0 are ancestors of the execution
  head.
- A verified root introducing commit uses an explicit empty-tree P0.
- The context also records D0: the execution HEAD when the context is first created,
  before any child of the phase runs.

For route A, a credited definition (identified by definition file and qualname) or
used binding is **phase-changed** only when its normalized frozen-snapshot form
differs from that specific definition or binding at both P0 *and* D0, or when the
plan-introducing commit itself added or changed that specific definition or binding
(test-first scaffolding). Apply both comparisons and the plan-introduction exception
per credited definition and per used binding, never per module or path. Scaffolding
one definition cannot confer provenance on another definition or binding in the same
module. Work landed by others between plan introduction and first dispatch therefore
earns no route-A credit, including when another definition in its module is changed
by the phase.

Fallbacks:

- A context first created after an earlier child of the phase ran (an in-flight plan at
  upgrade) records derivation `plan_introduction_only` and compares against P0 alone.
  The sidecar names the derivation.
- An uncommitted or out-of-repo plan uses D0 alone (derivation `dispatch_head`) when no
  earlier child ran, and refuses otherwise.
- Absent HEAD, shallow or missing history, multiple unresolved lineages and git failures
  refuse. There is no merge-base fallback.

Do not accept frontmatter base refs as authority for this check. Existing
collision-warning code can retain its historical baseline convention because it
cannot award proof or block for a collision anymore.

Before verification, freeze HEAD, current plan bytes, ownership, relevant
configuration and all candidate source bytes, including dirty and
untracked-but-not-ignored owned files (git-ignored build, cache and test-output files
are excluded); after verification require those inputs unchanged. The result binds
that content snapshot, not only HEAD. This supports tests written with the plan,
already committed tests, and uncommitted implementation. Drift is unverifiable.
Git calls use bounded timeouts, structured return status, verified object IDs,
NUL-delimited paths and plumbing reads (`cat-file`, `diff-tree`/`diff -M`).
Successful lookup proving absence is different from unreadable/missing object,
timeout or subprocess failure. No history walk or failed read becomes empty
source. Cache bounded baseline indexes per context/snapshot, not per command;
avoid rescanning the whole baseline tree for every owned file.

Attribution has two routes, always joined to actual item/outcome evidence:

**A. Changed definitions and the context they use.** A passing selected node earns
credit only when its collected module is owned and one of these holds. Every
definition or used binding relied on by rules 1–3 must independently satisfy the
per-definition/per-binding phase-changed rule above; eligibility of the containing
module or path never suffices.

1. Its own definition is phase-changed in normalized form, and that normalized form
   occurs nowhere in the cached repository-wide baseline definition set. The definition
   is the function or method at the definition file and qualname the collector records,
   including decorators and parametrization. A moved, copied, re-exported or renamed
   unchanged test therefore earns nothing.
2. The node uses a phase-changed binding that was added, changed or removed in an
   owned module. A used binding is either of these:
   - A fixture pytest actually resolved for the item. The collector records
     `item.fixturenames` with each fixture's defining file and qualname, so a changed
     fixture in an owned `conftest.py` credits exactly the tests that request it.
   - A module- or class-level binding (constant or parameter data, helper, import alias,
     class base or class attribute) that the node's definition, its decorators or its
     used fixtures load by name or by `self`/`cls` attribute. Follow these loads
     transitively within the defining module, and through static `import`/`from`
     resolution into other owned in-repository modules.
3. The `pytest_generate_tests`, the `pytestmark` or an autouse fixture that applies to
   the node is phase-changed.

Statements no node uses (an unused import, an unrelated new constant, reordering,
deleting another test) credit nothing. A collected class whose body adds only `pass` or
a docstring gives inherited tests no credit. Star imports, `globals()`, `exec`, module
`__getattr__` and other dynamic bindings are ambiguous: use route B or refuse
unverifiable. Doctests and items from non-Python collectors qualify only through route
B.

Normalization:

- strips locations, comments, docstrings and names used solely as test labels;
- flattens simple test-grouping classes that have no bases, decorators, fixtures or class state;
- strips only literal pytest parameter display IDs and `ids`;
- never alpha-renames general variables or arbitrary string constants.

For each credited node, the sidecar records which rule (1–3) applied and the binding it used.

**B. Declared regression proof.** Add optional plan frontmatter:

```yaml
phase_test_attribution:
  schema: phase_regression_bindings.v1
  regressions:
    - node: tests/test_consumer.py::test_existing_contract
      change_paths: [src/consumer.py]
      reason: Existing contract remains valid after the phase's refactor.
```

Each entry has exactly `node`, `change_paths`, `reason`. Require a repo-relative
full nodeid (with exact parameter ID when applicable), nonempty reason and
nonempty owned change paths. Every change path must identify an actual phase delta
against the captured baseline(s),
including a rename, deletion, fixture/helper or source/doc
change. The bound node need not live in an owned file: the binding itself is the
reviewed declaration, and ownership remains a statement of what the phase may change.
Validate bindings at intake
structurally; validate their phase delta and exact node join at verification.
No wildcard nodes or reason-only exemption. Record the binding, reason, plan
digest and path delta alongside the credited outcome for ordinary plan review.
Adding an unchanged regression test path to ownership without a binding does
not earn credit. This is an explicit relevance claim reviewed with the plan,
not a new approval mechanism and not automatic novelty from a rename.

Deleting an obsolete test/file imposes no requirement to execute the deleted
node. Surviving tests qualify by A only when they use a changed binding; if an entire
file is gone, a passing surviving regression bound to that deletion qualifies
by B. A pure rename/refactor with unchanged normalized tests uses B. A source
helper named `test_*.py` creates no obligation to run that helper: only actual
collected items can be witnesses, and B can name a real regression instead.

Ownership is one union across all lanes, including mixed literal/glob/directory
entries. Match actual collected canonical module paths to that union; for
baseline comparisons expand against tracked baseline/current files and bounded
current walking, not only literal `.py` entries. Honor the effective pytest
`python_files`, `python_classes`, `python_functions`, `testpaths`,
`norecursedirs` and the actual collector's decisions, rather than deciding a file
is a test solely by its name. Normalize Unicode paths without lossy quoting;
resolve path case using the filesystem's identity rules (do not lowercase on a
case-sensitive filesystem). Legacy package-relative entries may resolve under
repo root or the command's effective cwd: accept a unique in-repo physical
identity, refuse multiple different matches. Reject absolute ownership, `..`
components, escaping symlinks and paths outside the repository. Ambiguous path
or source identity is unverifiable, not zero and not success.

## 4. Intake and compatibility

Retain existing structural/executable/path command validation as blocking.
Downgrade phase selector collision/reachability findings to **advisory only**;
they must be returned separately from blocking `ValidationFinding` results and
persisted in intake/preflight diagnostic metadata. Do not add severity to the
frozen two-argument validator API. Add a dedicated read-only advisory helper
called by discovery and the runner's intake/preflight display path.
This relaxes the intake collision finding that agent-harness#2293 made blocking
(effective only under `PHASE_LOOP_VERIFY_ENFORCE=hard`). The planning PR body states
this so the owner accepts it explicitly at merge.

Aggregate over commands that will execute (`## Verification` and the effective
suite), not acceptance-prose examples. Record collision/reachability advisories
with stage indexes: `selector_collides_existing_tests` (the existing finding code),
`no_phase_attributable_selector`, and `phase_attribution_unverifiable` for
unmodeled static commands. A regression-only command next to a proof command
never blocks; legitimate extensions of an existing file never need a fresh
selector that matches zero baseline tests. Static analysis imports no repo
code, pytest collection hooks or shadowable `_pytest` modules; parse expressions
only in the harness's trusted environment, and turn evaluation errors into
unverifiable warnings rather than matches.

**Compatibility choice:** grandfather historical receipts for historical
replay/display only, with `legacy_unchecked` attribution disposition. Never
relabel one as outcome-proven or use it as this attempt's witness. Every new
verification attempt uses the enforcing policy, including old in-flight plans, subject
to §1 applicability.

An attempt is new exactly when the runner wrote the attribution context reference into
that run's launch metadata before its child started. The plan-aware reader and closeout
require the namespace exactly then, so removing the namespace from a new artifact cannot
downgrade it. A run without that reference is `legacy_unchecked`: a pre-upgrade run that
already finished verification is reduced and displayed under its original policy and
never relabeled, and the phase's next verification attempt enforces.
No plan schema/version approval gate, installed-version allowlist, per-release
sign-off, environment switch, or per-phase silent grandfathering. In-flight
plans can infer route A without syntax changes; route B is an ordinary plan
amendment when unchanged regression proof is needed. If historical baseline
cannot be established, refuse explicitly instead of guessing. v1/v2/v3 generic
receipt readers remain usable; the new namespace is required by new runner
attempt context, not by a plan-controlled feature flag.

## 5. Refusal contract

All refusals have `ok: false`, durable sanitized `blocker_summary`, stage/path
detail, attribution sidecar/reference when writable, and no passing closeout.
If sidecar writing itself fails, persist `phase_attribution_check_error` and the
write error in the existing launch/ledger summary; absence can never imply pass.
Every attribution refusal sets `human_required: false`, and its `blocker_summary` names
the remedy: run a selected phase test, or add a route-B binding.

| Code | Exact use |
| --- | --- |
| `zero_phase_attributable_tests` | Complete required outcome/context evidence is readable and valid, but the attributable successful witness set is empty. Includes only regression tests outside A/B, all new tests excluded/skipped/xfailed, and collection/setup-only green runs. |
| `phase_attribution_unverifiable` | Missing, unreadable, stale, truncated, conflicting or ambiguously bound expected evidence; no witness and some unobserved runner in an applicable attempt; missing/ambiguous baseline; unreadable plan/source/config; invalid path or regression binding; collector unavailable; snapshot drift. Record a bounded reason and exact stage. |
| `phase_attribution_check_error` | Unexpected collector/reducer/context/binder implementation exception, git process failure/timeout (as distinct from proven absent path), or evidence persistence failure. Include exception type, never only stderr. |

Existing artifact integrity, command nonzero/timeout and required LEGIBLE or
PROOFGATE refusal codes keep primary precedence; attribution results remain
attached and cannot change failure to success. Otherwise internal error wins,
then unverifiable, then zero. Missing the newly required extension for a new
attempt maps to `phase_attribution_unverifiable`; do not expose generic
`missing_required_extension_namespace` as the new policy's refusal. Historical
or unrelated namespace validators retain their existing codes and behavior.
No new `blocker_class`, phase status, closeout status or protocol token.

**Enforcement.** For a new attempt (§4), `zero_phase_attributable_tests`,
`phase_attribution_unverifiable` and `phase_attribution_check_error` fail closed exactly
like a nonzero exit, whatever `PHASE_LOOP_VERIFY_ENFORCE` says.
`runner._runner_verification_fails_closed` treats them as authoritative.
`closeout._apply_verification_evidence_gate` validates a new attempt's artifact with the
plan-aware reader, replaying this namespace, instead of the generic reader. An
attribution refusal can therefore never be downgraded to a warning or re-validated as
green at closeout. Train re-verify (`train_runner._live_reverify`) and the LEGIBLE
operational attestation keep their current exit-code semantics and are out of scope.

## 6. Tests and mutations

Implement red regressions before the policy. All use temporary local repos,
synthetic streams and tiny subprocess pytest fixtures, never live providers.
First establish and record the old-design behavior on the reviewed PR fixture;
the pre-review alone is not reproduction evidence. Tests assert exact code,
witness nodeids/counts, stage identity and saved summary/sidecar, plus a nearby
positive control. A mutation is killed only by the named assertion changing;
import/collection failures or infrastructure interruption do not count.

| Review item | Red case, positive control and expected new result | Mutation target |
| --- | --- | --- |
| B1 | In `test_verification_evidence.py`, add a new slow/integration node plus an old fast node. For each `-m`, `--deselect`, `--ignore`, `--ignore-glob`, CLI and config/addopts, keep exit 0 while excluding all phase nodes: zero. Remove exclusion: one passing phase witness. Include targetless `norecursedirs` and custom `python_files`. | Replace observed item/report intersection with static reachability; drop each filter's absence from actual selected items. |
| B2 | Parameterize skip, true skipif, runtime skip, module importorskip, xfail, xpass, `--runxfail`, `--co`, `--collect-only`, `--setup-only`, `--setup-plan`, and `--lf` with a last-failed cache containing only old nodes. Keep a green old test when needed: zero. Real call+teardown pass and inactive skipif are positive controls. Teardown failure retains nonzero_exit and no witness. | Credit collection/setup or `<testcase>` presence; remove call/teardown/xfail checks; treat process exit 0 as a test pass. |
| B3 | Unknown poetry/hatch/tox wrapper followed by an observed old-only command: unverifiable, never a global abstention. Wrapper plus observed phase pass: success with unobserved diagnostic. Direct `pytest -- tests/test_new.py` must be instrumented correctly and pass; old-only form: zero. Out-of-repo target/config: unverifiable. | Return no findings on first unknown argv; append plugin/probe options after `--`; ignore unsupported-only commands. |
| B4 | Inject plan EACCES, absent HEAD/context history, git timeout/nonzero and unexpected reducer exception. Assert unverifiable for missing input, check_error for git/internal failure, and saved failure trace. Prove a path absent in a successfully read baseline tree is normal new-file attribution. | Catch exceptions and return success; map failed git read to empty baseline; suppress summary/sidecar persistence; allow verdict-only replay. |
| B5 | In `test_preflight_verification.py` and subprocess fixture, own an old literal file plus a directory/glob containing new passing tests. Intake accepts; outcomes credit new nodes. Include glob-only ownership, Unicode paths and package cwd. Ambiguous/case-distinct paths refuse. | Retain only literal files; let an unsupported ownership entry disable the entire gate; hardcode `test_*.py`. |
| B6 | A changed module, class or owned-conftest fixture, a referenced import or module constant, a changed `pytest_generate_tests`, and an inherited test whose collected class supplies referenced new context qualify through A for exactly the nodes that use the change. An unused import, a statement reorder, deleting another test, a module that only re-exports or star-imports old tests, and a bare subclass each earn zero. Pure rename/refactor, total test-file deletion, helper-only and unchanged regression cases qualify through valid B, with exactly the declared existing test actually passing. Missing binding: zero; bad binding: unverifiable. No need to execute deleted/helper files. | Require new function AST; ignore module context; require every owned file to execute; allow a reason-only opt-out; ignore the binding/outcome join; credit every node of a changed module; ignore recorded fixture definitions. |

Further contract tests in the new `test_phase_test_outcomes_2554.py`:

- Mixed provenance in one module: the plan-introducing commit scaffolds one test
  definition; another landing adds a different definition to that same module before
  D0. Run each as the sole prospective witness: only the scaffolded definition earns
  credit. Also cover an unrelated pre-D0 change and a phase change to different
  definitions in one module, and repeat with used bindings. Only the specific
  phase-changed definition or binding may credit its dependent node. Mutate to
  module-level provenance or inheritance of another definition's plan-introduction
  exception; the unrelated node must then make the assertion fail.
- N1/N2: ignore plan-selected old baselines; plan and tests introduced together
  count; first-add lineage survives move/re-add; context survives resume and
  amendments; missing history refuses, and uncommitted plans use the `dispatch_head`
fallback only before any phase child ran. An owned test module edited by another landing
between plan introduction and D0 earns nothing; scaffolding in the plan-introducing
commit earns credit; a context created mid-flight records `plan_introduction_only`.
Mutate to a P0-only comparison.
- N3: file/function rename, copied module, grouping-only move, docstring or
  parameter-label-only edit earns zero automatically. A real body/value/fixture
  change and a reviewed rename regression binding are controls. Mutate name
  normalization, repo-wide copy lookup and baseline continuity separately.
- N4/N5/N7/N8: non-default naming and dynamic collection use real outcomes;
  unknown-only runner is unverifiable; targetless exclusions are zero;
  expression errors never match. Mutate ignored-runner default and advisory
  evaluation-error handling. Assert intake never imports repository `_pytest`.
- N6: Unicode, spaces, repo/package cwd, case-sensitive and case-insensitive
  identity fixtures, traversal and symlink escape. Mutate NUL decoding, cwd
  resolution, containment and uniqueness checks.
- Evidence: forged/stale invocation token, wrong run/phase/plan/context/snapshot,
  duplicate keys/node/report, missing teardown/finish, truncated stream,
  unreadable sidecar, symlink, digest drift, over-limit stream, duplicate-stage
  argv, argv `--`, dirty-source mutation during verification, xdist from CLI, addopts
and `PYTEST_ADDOPTS` (unobserved, while another stage's witness still credits), an
`-I`/`-E` interpreter (unobserved, argv unchanged), an unloaded plugin, subtest reports,
an over-limit stage beside a witnessing stage and all-auxiliary commands. Mutate each
validator join/terminal check.
- Compatibility: old receipts remain loadable as legacy; a new attempt cannot
  replay them. New namespace coexists with LEGIBLE and PROOFGATE; binder appends
  without deleting/replacing them or weakening their existing verification.
  Mutate namespace requirement/composition and final seal validation.
- Intake: regression command before and after real proof, old-colliding `-k`
  beside new proof, future not-yet-created file and unexecuted acceptance example.
  They must not block or credit verification; invalid argv/path still blocks.
  Mutate advisory-versus-blocking routing and acceptance-command exclusion.
- Runner parity: direct, wave, work-unit and resumed/repair routes record the
  same context and policy; a report/check failure prevents their executed or
  verified transition. Mutate common dispatch and post-run enforcement wiring.
- Enforcement posture: with `PHASE_LOOP_VERIFY_ENFORCE` unset, `warn` and `hard`, each
  attribution refusal blocks at `_runner_verification_fails_closed` and at the closeout
  evidence gate. Mutate the posture check and the closeout reader choice separately.
  Observe the old-design red at this level, not only in the reducer's return code.
- Applicability: an npm- or `just agent::`-only fixture repo and a docs-only phase with
  no pytest stage record `not_applicable` and keep their exit-code verdict. A phase that
  owns a Python test module but has only unobserved stages refuses unverifiable. Mutate
  `not_applicable` into outcome-proven, and into a refusal, separately.

During implementation run each affected file serially on dev0, or on ai in a private
scratch worktree under its project admission lock and PSI gates, after headroom checks,
under `timeout 300`, without `-n` and with `-p no:cacheprovider`. Mutations are
deliberate
single edits in a disposable copy, one targeted check at a time with the same
caps. Record baseline red/positive, mutated failure and restored pass. A static
monkeypatch which just returns the expected verdict is not a reproduction.
If an old design already handles a subcase, record it as a retained regression;
do not claim an invented red result. Every B row must have a demonstrated
old-design red representative before implementation is accepted.

## 7. Frozen surfaces and implementation boundaries

Existing protocol/public contract lines read in this research:

- `verification_evidence.py` lines 669–684: the public `run_verification`
  signature and its comment, “the public signature is frozen (LEGIBLE).”
- The verification contract's v3 paragraph and closed-field rules (lines
  48–50): “checked against a closed, versioned namespace/schema registry”.
- `claude_seat_transport.py` lines 995–1068: `SDK_PROOF_FILES`,
  `SDK_PROOF_REGIONS`, `SDK_PROOF_ALIASES`, and the start of
  `SDK_PROOF_UNBOUND`; proof binding derivation was also read.

No frozen phase-loop protocol vocabulary or public function signature changes.
The new registry namespace, schemas and validator reason codes are confined to
the extensible evidence surface and documented as such. The v3 binder's narrow
composition change requires compatibility tests; do not rewrite prior frozen
receipt bytes, contracts, baseline objects or output history to satisfy it.

Exact implementation ownership is the detailed plan's enumerated files only.
There is no provider, jail or qualification dependency to refresh. In particular:

- `seat_profiles.py`, `seat_jail.py`, `seat_jail_apparmor.py`, profile inputs and
  `tests/data/seat_profile_digests_jailcore.json` remain byte-identical.
- Claude SDK proof files, bound regions, aliases, unbound inventory, receipts,
  worker bytes, SDK lock/closure and launch fixtures remain byte-identical.
  `runner.py`, `discovery.py`, `verification_evidence.py` and `closeout.py` are not SDK-bound
  regions/files in the inventory inspected; no seat-module import is added.
- `data/agy_catalog.json`, agy qualified/retired catalog entries, closure
  artifacts, `config/agy-rollout-attestation.json` and qualification evidence
  remain byte-identical. No reopening of agy retirement/closure.

Before implementation and again before its review, compute the protected
Git-object identities and `sdk_proof_bindings` mapping using
`claude_seat_transport.sdk_proof_bindings` over Git-object reads (the existing read-only
helper); require equality. Changed binding is scope failure, never a
request to refresh its proof. Do not pin this plan's future commits, their
counts or topology. No release/version bump, schema approval gate, skills
regeneration, provider canary or broad repository refactor is included.
