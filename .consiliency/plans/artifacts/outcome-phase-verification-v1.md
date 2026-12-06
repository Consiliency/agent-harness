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

For every **new runner-owned phase verification attempt**, success requires both:

1. Existing artifact/log integrity, environment-refresh, command, suite and
   separately required extension checks succeed.
2. Complete evidence from this attempt contains at least one **attributable,
   successfully executed test**. Commands in acceptance prose, collection lists,
   static AST discovery, terminal counts and old receipts never supply this witness.

The rule applies even when there are no literal owned test paths. Source-only,
glob-owned, helper-only and deletion-only phases do not receive implicit success.
An explicit regression proof binding (§3) lets them use existing tests. There is
no `no_new_tests`, warning-only verification mode, or exception that converts
unverified evidence into an outcome pass. A phase with no runnable proof remains
unverified; an independently authorized operational disposition must retain that
distinction and cannot fabricate this predicate.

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

Arbitrary poetry/hatch/tox/nox/make/shell/unittest/Go/JavaScript runners are
`unobserved`, credit zero, and name the exact stage in diagnostics. They never
turn off analysis of other stages. An otherwise green attempt with a complete
observed witness can include such ancillary stages; if the only possible proof
is unobserved, refuse `phase_attribution_unverifiable`. A supported stage with
missing/broken expected evidence always refuses, even if another stage passed.
No wrapper traversal, shell parsing expansion or new runner adapters in scope.

Each stage has a fresh runner-selected output file and random invocation token.
The collector uses collection and runtest/session hooks to write JSONL records:

| Record | Required information |
| --- | --- |
| session_start | schema, invocation token, pid, resolved rootdir/cwd, collector digest |
| item | sequence, exact nodeid including parameter ID, canonical `item.path`, source location, xfail-mark presence |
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
Limits: 32 MiB per stream, 1 MiB per record, 100,000 items; exceeding a limit
refuses as unverifiable and names the bound. Parse strict JSON with duplicate-key
and nonfinite rejection; retain raw streams for audit.

`phase-test-outcomes.json` is an atomic, versioned sidecar under the run root.
It contains `schema=phase_test_outcomes.v1`, policy, run/phase identity, plan
digest, baseline context digest, verification snapshot digest, ordered stage
records (stage key, original/effective argv, cwd, process exit, stream relative
path/length/SHA-256, collection and execution counts, unobserved/error reason),
credited nodeids with attribution reasons, final verdict/code, and diagnostics.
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
the reducer and bindings on read; a saved `passed` label is not trusted. Generic
v1/v2/v3 loading and public `run_verification(...)` stay compatible. A private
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
preflight, before any child runs, and reuse it across direct, wave, work-unit,
repair and resumed executions. Store it atomically at
`.phase-loop/phase-test-contexts/<identity-hash>.json` keyed by repository identity,
canonical roadmap path and explicit phase alias, under the existing repo runner
lock. Include the original plan identity, baseline object and derivation,
policy, and context digest in launch metadata/evidence. Plan moves, re-addition,
amendment and retries cannot reset it. Pure plan intake does not write context.

When no context exists, derive the baseline from the **parent of the earliest
introduction of the plan along its unambiguous rename-following history**.
Inspect history oldest first, preserve identity across deletion/re-addition and
moves, verify ancestry of the introducing commit and baseline to the execution
head. A verified root introducing commit uses an explicit empty-tree context.
Uncommitted/out-of-repo plans, absent HEAD, shallow/missing history, multiple
unresolved lineages and git failures refuse; there is no merge-base/HEAD fallback.
Do not accept frontmatter base refs as authority for this check. Existing
collision-warning code can retain its historical baseline convention because it
cannot award proof or block for a collision anymore.

Before verification, freeze HEAD, current plan bytes, ownership, relevant
configuration and all candidate source bytes, including dirty/untracked owned
files; after verification require those inputs unchanged. The result binds
that content snapshot, not only HEAD. This supports tests written with the plan,
already committed tests, and uncommitted implementation. Drift is unverifiable.
Git calls use bounded timeouts, structured return status, verified object IDs,
NUL-delimited paths and plumbing reads (`cat-file`, `diff-tree`/`diff -M`).
Successful lookup proving absence is different from unreadable/missing object,
timeout or subprocess failure. No history walk or failed read becomes empty
source. Cache bounded baseline indexes per context/snapshot, not per command;
avoid rescanning the whole baseline tree for every owned file.

Attribution has two routes, always joined to actual item/outcome evidence:

**A. Changed test module context.** A passing node's collected module must be
owned and semantically new/changed against the baseline, including imports,
fixtures, module constants/parameter data, test bodies and generated/inherited
test declarations. Compute a deterministic module context representation from
AST, stripping locations, comments, docstrings and names used solely as test
labels. Flatten simple test grouping classes with no bases, decorators,
fixtures or class state; preserve substantive class context. Strip only literal
pytest parameter display IDs/`ids` strings, retaining all parameter values and
marks. Never alpha-rename general variables or arbitrary string constants.

Compare against rename/copy sources and a cached repository-wide baseline
module-context digest set so moving or copying an unchanged test file cannot
make it new. Renamed functions, grouping-only class moves and docstring-only
changes have the same representation and earn no automatic credit. If
normalization or dynamic identity is ambiguous, do not invent a match or a new
module: use route B or refuse unverifiable. Modules whose fixture, parameter
constant, import or generated/inherited class context changes can credit their
actually passing selected nodes, even without a newly declared function. This
is deliberately module-context attribution, not per-function AST novelty or a
claim about which fixture an individual test requested.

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
nonempty owned change paths. Every change path must actually change in the
frozen phase delta, including a rename, deletion, fixture/helper or source/doc
change; the collected test path must also be owned. Validate bindings at intake
structurally; validate their phase delta and exact node join at verification.
No wildcard nodes or reason-only exemption. Record the binding, reason, plan
digest and path delta alongside the credited outcome for ordinary plan review.
Adding an unchanged regression test path to ownership without a binding does
not earn credit. This is an explicit relevance claim reviewed with the plan,
not a new approval mechanism and not automatic novelty from a rename.

Deleting an obsolete test/file imposes no requirement to execute the deleted
node. Surviving tests in a changed owned module can qualify by A; if an entire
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
verification attempt uses the enforcing policy, including old in-flight plans.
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

| Code | Exact use |
| --- | --- |
| `zero_phase_attributable_tests` | Complete required outcome/context evidence is readable and valid, but the attributable successful witness set is empty. Includes only regression tests outside A/B, all new tests excluded/skipped/xfailed, and collection/setup-only green runs. |
| `phase_attribution_unverifiable` | Missing, unreadable, stale, truncated, over-limit, conflicting or ambiguously bound expected evidence; no witness and some unobserved runner; missing/ambiguous baseline; unreadable plan/source/config; invalid path or regression binding; collector unavailable; snapshot drift. Record a bounded reason and exact stage. |
| `phase_attribution_check_error` | Unexpected collector/reducer/context/binder implementation exception, git process failure/timeout (as distinct from proven absent path), or evidence persistence failure. Include exception type, never only stderr. |

Existing artifact integrity, command nonzero/timeout and required LEGIBLE or
PROOFGATE refusal codes keep primary precedence; attribution results remain
attached and cannot change failure to success. Otherwise internal error wins,
then unverifiable, then zero. Missing the newly required extension for a new
attempt maps to `phase_attribution_unverifiable`; do not expose generic
`missing_required_extension_namespace` as the new policy's refusal. Historical
or unrelated namespace validators retain their existing codes and behavior.
No new `blocker_class`, phase status, closeout status or protocol token.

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
| B6 | Fixtures/import/module-constant-only change, generated tests, inherited tests and surviving nodes after deletion qualify through A. Pure rename/refactor, total test-file deletion, helper-only and unchanged regression cases qualify through valid B, with exactly the declared existing test actually passing. Missing binding: zero; bad binding: unverifiable. No need to execute deleted/helper files. | Require new function AST; ignore module context; require every owned file to execute; allow a reason-only opt-out; ignore the binding/outcome join. |

Further contract tests in the new `test_phase_test_outcomes_2554.py`:

- N1/N2: ignore plan-selected old baselines; plan and tests introduced together
  count; first-add lineage survives move/re-add; context survives resume and
  amendments; no historical context + shallow/uncommitted plan refuses.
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
  argv, argv `--`, dirty-source mutation during verification, xdist/unloaded
  plugin and all-auxiliary commands. Mutate each validator join/terminal check.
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

During implementation run each affected file serially on dev0, after headroom
checks, under `timeout 300`, `-n 0 -p no:cacheprovider`. Mutations are deliberate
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
  `runner.py`, `discovery.py` and `verification_evidence.py` are not SDK-bound
  regions/files in the inventory inspected; no seat-module import is added.
- `data/agy_catalog.json`, agy qualified/retired catalog entries, closure
  artifacts, `config/agy-rollout-attestation.json` and qualification evidence
  remain byte-identical. No reopening of agy retirement/closure.

Before implementation and again before its review, compute the protected
Git-object identities and `sdk_proof_bindings` mapping using the existing
read-only helper; require equality. Changed binding is scope failure, never a
request to refresh its proof. Do not pin this plan's future commits, their
counts or topology. No release/version bump, schema approval gate, skills
regeneration, provider canary or broad repository refactor is included.
