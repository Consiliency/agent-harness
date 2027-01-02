# Phase-Loop Protocol

This document is the canonical shared output contract for harness-neutral
phase-loop artifacts. It freezes the artifact shapes, failure vocabulary, and
promotion semantics that every executor, adapter, and manual/operator flow must
produce or consume during the current phase-loop roadmap family.
Harness-specific launch mechanics, runtime paths, and private skill install
details stay in harness-local runtime docs.
Harness-specific path ownership for the dotfiles-hosted substrate is recorded
in `docs/phase-loop/harness-substrate-manifest.md`; this protocol remains the
schema and artifact contract.

Path note: paths in this document that start with `vendor/`, `shared/`,
`.githooks/`, `docs/adoption/`, `phase-loop-pi/` or a `*-config/` directory, and
the `docs/dotfiles-*.md` files, belong to the original dotfiles checkout and do
not exist in `agent-harness`. In `agent-harness` the runtime is
`phase-loop-runtime/`, the skill bundle is `phase-loop-skills/`, and the
`harness-*.md` files cited under `docs/phase-loop/` are in
`phase-loop-runtime/src/phase_loop_runtime/_contract_docs/phase-loop/`.

IF-0-SUBSTRATE-1 limits downstream substrate citations to runtime code, CLI
wrappers, bridge skills, shared runner skills, protocol docs, fixtures, tests,
scripts, and canonical `.phase-loop/**` state; broader dotfiles checkout
contents are not client dependencies.
Harness workflow skill naming is recorded in
`docs/phase-loop/harness-skill-matrix.md`; that matrix freezes the
`<harness>-<workflow>` contract, Pi Agent role-style exceptions, direct route
compatibility, and the governed-pipeline `.pipeline/skills/**` namespace guard.

## Plan Frontmatter

Execution-ready phase plans remain compatible with the existing
`phase_loop_plan_version: 1` contract:

```yaml
---
phase_loop_plan_version: 1
phase: <PHASE_ALIAS>
roadmap: <repo-relative roadmap path>
roadmap_sha256: <sha256 of roadmap file bytes at planning time>
phase_loop_mutation: <optional release_dispatch>
release_base_ref: <optional base ref for release dispatch, default origin/main>
source_bundle: <optional repo-relative Pipeline source bundle path>
source_bundle_sha256: <optional sha256 of Pipeline source bundle bytes>
pipeline_phase_id: <optional Pipeline phase id>
pipeline_mode: <optional standalone|pipeline_optional|pipeline_required>
---
```

Required fields:

- `phase_loop_plan_version`
- `phase`
- `roadmap`
- `roadmap_sha256`

Optional fields:

- `phase_loop_mutation`
- `release_base_ref`
- `source_bundle`
- `source_bundle_sha256`
- `pipeline_phase_id`
- `pipeline_mode`

`PIPELINE_PLAN_FRONTMATTER_CONTRACT` is additive. Pipeline-aware metadata is additive
metadata, not a replacement for `phase`, `roadmap`, or `roadmap_sha256`.
Existing standalone plans with only `phase_loop_plan_version: 1`,
`phase`, `roadmap`, and `roadmap_sha256` remain valid when no Pipeline mode
requires bundle metadata.

The supported `pipeline_mode` literals are:

- `standalone`
- `pipeline_optional`
- `pipeline_required`

Pipeline metadata is required only when `pipeline_mode` is `pipeline_required`.
A pipeline-required plan missing `source_bundle` or `source_bundle_sha256`, or
whose `source_bundle_sha256` no longer matches the source bundle bytes, is a
typed repairable non-human diagnostic rather than partial execution readiness.
Unknown `pipeline_mode` values fail closed as typed metadata diagnostics.

Plans without this metadata, or with metadata that no longer matches the
selected roadmap, are stale for autonomous execution and must route back
through planning instead of execution.

## Spec Delta Closeout

`spec_delta_closeout.v1` is the metadata-only decision record used when a phase
may change reusable harness specs, runtime contracts, roadmap/plan templates, or
workflow skills. Roadmap builders name the expected policy for each phase,
phase plans copy that policy into a machine-readable `Spec Closeout Plan`,
execute-phase closeouts choose exactly one decision, and phase-loop handoffs
preserve the same decision for downstream routing.

Required fields:

- `schema`: `spec_delta_closeout.v1`
- `decision`: one of `no_spec_delta`, `roadmap_amendment`,
  `canonical_spec_update`, `governed_pipeline_refresh`,
  `mirror_cutover_required`, `dotfiles_skill_source_update`, or
  `human_source_judgment_required`
- `target_surfaces`: repo-relative paths or globs describing the spec surfaces
  affected or intentionally deferred
- `evidence_paths`: repo-relative metadata evidence, such as a phase plan,
  lane closeout, verification log, or runner artifact
- `redaction_posture`: `metadata_only`
- `blocker_class`: optional frozen blocker class when the decision cannot be
  completed automatically

The frozen target-surface vocabulary for dotfiles-hosted harness spec work is
`shared/phase-loop/protocol.md`, `vendor/phase-loop-runtime/protocol/protocol.md`,
`vendor/phase-loop-runtime/src/phase_loop_runtime/baml_src/emit_phase_closeout.baml`,
`codex-config/skills/**`, `claude-config/claude-skills/**`,
`gemini-config/skills/**`, `opencode-config/skills/**`,
`vendor/phase-loop-skills/**`, and `vendor/phase-loop-runtime/tests/**`.

`metadata_only` allows repo-relative paths, hashes, phase aliases, IF gates,
decision literals, artifact names, and redacted diagnostics. It forbids raw
specs, raw patch bodies, credentials, provider-supplied payloads, local environment values, and
inferred reads from ignored/private/raw evidence sources. Standalone dotfiles
phase-loop runs may emit `no_spec_delta` or `dotfiles_skill_source_update`
without Governed Pipeline, `.pipeline/**`, Portal contracts, ReGenesis files,
credentials, PMCP, owner shell setup, or sibling repo writes. Decisions that
require Governed Pipeline ingest, mirror cutover, or human source judgment are
metadata-only downstream routing signals, not dotfiles write authorization.

Missing or malformed spec-delta closeout evidence is a repairable automation
blocker with `blocker_class=contract_bug` unless the phase explicitly chooses
`human_source_judgment_required`, in which case the closeout must name the
non-secret human input required.

## Plan-Doc-Current Heuristic

When a phase has been reopened to `planned`, the runner checks the current plan
document before dispatching another planning turn. The helper
`is_plan_doc_current(repo, phase, plan, roadmap, *, recent_commit_window=50)` is
true only after `find_plan_artifact(repo, phase, roadmap=roadmap)` returns the
same roadmap-matching plan path and at least one of these holds: the frontmatter
has a non-empty `last_generated` field, the frontmatter `phase` equals the
queried phase, or the plan appears in `git log --name-only -n 50 -- <plan>`.
Because `phase` is a required field, a valid plan for the phase normally counts
as current; use `--force-replan` when its content is out of date.

For `phase-loop run`, `phase-loop resume`, and `phase-loop dry-run`, a reopened
`planned` phase with a current plan document dispatches execution directly by
default. Operators can pass `--force-replan` to bypass this heuristic and launch
the planning turn even when the plan document is current.
The same skip applies when the phase is in another state, such as a stale
`executing` or `unplanned`, but a current plan document exists; that event also
records `trigger_status`.

The skip is auditable but non-terminal. Before launching execution, the runner
appends an event with `status: plan_skipped` and
`metadata.plan_doc_skip` containing `reason: plan_doc_current`, the
repo-relative `plan_artifact`, and `forced_replan: false`.
`plan_skipped` is valid only through `EVENT_STATUSES`; it must never be added
to `PHASE_STATUSES`, `automation.status`, closeout `terminal_status`, or
reducer phase-state outputs.

## Run Loop Mode

`phase-loop run` and `phase-loop resume` count `--max-phases N` as dispatched actions by default.
This preserves the legacy behavior: `--max-phases 1`
launches exactly one child action, so an unplanned phase launches planning and
stops before the later execute action.

`--full-phase` changes the counting unit from dispatched actions to complete phase cycles.
In full-phase mode, `--max-phases 1 --full-phase` keeps dispatching
within the selected phase until one plan-plus-execute cycle reaches `complete`,
`blocked`, `awaiting_phase_closeout`, or another no-launch terminal state. A
phase that already has a current plan can skip planning through the
`plan_skipped` path and count the following execute launch as one complete phase
cycle. `--max-phases 2 --full-phase` completes two such phase cycles when the
roadmap has two ready phases.

Existing operators who rely on action-count behavior should keep using
`--max-phases` without `--full-phase`. Operators who intend complete phase
cycles should add `--full-phase`. When `--max-phases` is explicitly supplied
without `--full-phase`, the runner may emit a non-blocking legacy-unit hint once
per run session. `--no-deprecation-hints` suppresses that hint for `run` and
`resume`.

`protected_source_categories()` returns the accepted protected source vocabulary
for Pipeline bridge work. It reads the `consiliency-contract` registry, which
lists the six categories below and `governance_contracts`.
`PIPELINE_PROTECTED_SOURCE_CATEGORIES` holds only these six and is the fallback
when the registry cannot be read:

- `specs` - Pipeline specs.
- `diagrams` - Pipeline diagrams.
- `adapter_config` - Pipeline adapter config.
- `definition_files` - Pipeline definition files, including
  `pipeline.definition.json`.
- `portal_contracts` - Portal contracts.
- `phase_artifacts` - Pipeline phase artifacts.

Protected-source categories remain high-level. Canonical spec adoption semantics
are expressed through optional protected-source role metadata, not by adding
new categories or making dotfiles the adoption authority.
`PIPELINE_PROTECTED_SOURCE_ROLES` freezes the adoption-sensitive role
vocabulary that source bundles may attach to protected-source entries:

- `seed_spec`
- `predecessor_spec`
- `active_canonical_spec`
- `archived_spec`
- `managed_mirror_file`
- `unmanaged_spec_input`
- `legacy_specs_bundle`
- `root_specs_intake`
- `pipeline_specs_canonical`
- `adapter_configured_intake_root`
- `mirror_manifest`
- `archive_manifest`

The upstream canonical adoption config keys are metadata-only bridge terms:
`canonical_sources.adoption_mode`,
`canonical_sources.active_canonical_root`, `canonical_sources.mirror_root`,
`canonical_sources.archive_manifest_path`,
`canonical_sources.spec_intake_roots`, and
`canonical_sources.legacy_seed_roots`. The adoption mode literals are
`track_existing`, `greenfield_single_spec`, `greenfield_spec_bundle`, and
`brownfield_existing_specs`.

Standalone `phase_loop_plan_version: 1` plans remain valid without Pipeline or
canonical adoption metadata. A pipeline-required source bundle that declares
role metadata as required must fail closed with a repairable non-human
`contract_bug` diagnostic when an adoption-sensitive role is missing, stale,
malformed, unknown, or cannot be represented in closeout metadata.

Phase-loop planners and executors may read protected sources when the selected
source bundle authorizes that context, but they must not mutate Pipeline-owned
protected sources by inference. Any Pipeline-owned write must be explicit in the
bundle policy and in the phase-plan owned-file contract.

## Handoff Storage

Workflow skill handoffs are stored in repo-local generated state under
`.dev-skills/handoffs/<skill-name>/`. The canonical latest pointer for a skill
is resolved by `phase_loop_runtime.handoff_path` through
`resolve_handoff_path(repo, skill_name)` and points to
`.dev-skills/handoffs/<skill-name>/latest.md`. The resolver returns a `Path`
only; callers create directories and write content.

`phase-loop migrate-handoffs [--dry-run | --apply] [--json]` is the hard-cut
migration command. It scans legacy Claude, Codex, Gemini, and OpenCode skill
handoff roots, selects only handoffs whose frontmatter matches the current
repo, and emits metadata-only records with `skill_name`, `source`, `target`,
`action`, and `status`. Dry-run mode reports planned moves without mutation.
Apply mode moves matching `latest.md` files and timestamped siblings into the
repo-local directory and is idempotent when the target already has matching
content.

Apply mode is guarded by `_quiesced(repo)`. The guard succeeds only when
`.phase-loop/state.json` lists every phase as `complete`, `unplanned` or `none`
(a `planned` or `blocked` phase also refuses), `.phase-loop/events.jsonl` has no
action from the last 60 seconds except `closeout` or `manual_repair`, and no
`.phase-loop/*.lock` file exists. A failed quiescence check reports the first
blocker condition and performs no moves.

Legacy harness handoff roots are read only for migration after this cutover.
Reflections remain in harness-specific `reflections/` trees and are not moved
by HANDOFFS. `phase-loop init` adds `/.dev-skills/` to a repository's root
`.gitignore` so migrated or newly written handoffs do not become source
artifacts; `agent-harness` itself ignores only `.dev-skills/handoffs/`.

## Ledger Debug

`phase-loop status --ledger-debug` is an operator diagnostic surface for
reducer-rejected ledger events. It never changes the ledger, but like every
`status` call it refreshes `.phase-loop/state.json` and the TUI handoff. The flag belongs only to the `status`
subcommand. Default text status output remains unchanged without the flag:
operators still see only the existing `Ledger warnings: N` summary when warning
records exist.

With `--ledger-debug`, text status appends a `Rejected events` section after
the ledger warning count. Each row reports the rejected event phase, timestamp,
action, status, canonical reason, and a redacted `raw_event_summary`.

The same debug mode then appends `Duplicates skipped`. This section reports
events that matched an earlier event in the same reconcile call and were not
processed again. The zero-duplicate case is explicit as `none`.

`phase-loop status --json --ledger-debug` adds a top-level
`rejected_events` array:

```json
[
  {
    "phase": "RUNNER",
    "timestamp": "2026-05-23T00:00:00Z",
    "action": "execute",
    "status": "complete",
    "reason": "provenance_mismatch",
    "raw_event_summary": {
      "schema_version": 2,
      "source": "fixture",
      "phase": "RUNNER",
      "action": "execute",
      "status": "complete",
      "timestamp": "2026-05-23T00:00:00Z",
      "roadmap_sha256_present": true,
      "phase_sha256_present": true
    }
  }
]
```

The JSON field is present as `[]` in debug mode when there are no rejected
events, and absent from default JSON status output.

Debug JSON also adds `duplicates_skipped` as `[]` or as records with phase,
timestamp, action, status, automation_status, blocker_class, duplicate_key, and
redacted raw_event_summary. The field is absent from default JSON output.

The frozen ledger-debug rejection reasons are:

- `provenance_mismatch`
- `phase_missing`
- `not_in_allowed_status_set`
- `legacy_pre_schema_v2`
- `planned_without_plan_artifact`
- `blocker_supersession`
- `event_only_status`
- `malformed_state_transition`
- `malformed_manual_recovery`
- `legacy_executor_closeout_action_normalized`

Any other internal reason is reported as `provenance_mismatch`.

The `raw_event_summary` is an event identity summary only. It may include
schema version, source, phase, action, status, timestamp, whether roadmap
or phase hashes were present, and the event's `state_transition`. It must not serialize raw event payloads,
provider output, prompts, local environment contents, credentials, or arbitrary
nested metadata.

Ledger Debug is diagnostic-only. It does not repair, rewrite, or reclassify
historical events. After reading the debug output, operators continue to use
the existing reconcile, reopen, manual repair, or roadmap amendment workflows.
Persistent rejection logs and automatic repair are out of scope for this
surface.

## Ledger Dedup

Each `reconcile(repo, roadmap)` call performs an in-memory duplicate pass over
normalized automation events after roadmap filtering and before validation or
phase-state mutation. The reported duplicate key is:

```text
(timestamp, phase, action, status, automation_status, blocker_class)
```

`phase` is uppercased before comparison. `automation_status` and
`blocker_class` are read from top-level event fields when present, otherwise
from nested automation, child_automation, terminal summary, or blocker metadata.

An event is skipped only when it also has the same `roadmap_sha256`,
`phase_sha256`, `schema_version` and terminal-summary content (`dirty_paths`,
`phase_owned_dirty_paths`, `produced_if_gates`, `terminal_status` and
`verification_status`) as an earlier one. Events that share the six fields but
differ in any of these are both processed. A `phase_reopen` event clears the
remembered events of its phase.

Dedup is first-event-wins. The first event of a duplicate set is processed normally.
Subsequent duplicates do not append ledger warnings, do not update
phase state, do not replace closeout summaries, and are recorded on
`StateSnapshot.ledger_duplicates_skipped` in encounter order. The ledger itself
is never rewritten or truncated.

This de-noises repeated identical events only. Rejected non-duplicate events
remain visible under `Rejected events`, and genuine provenance, status, schema,
planned-artifact, or blocker-supersession warnings still contribute to
`Ledger warnings: N`. Ledger Dedup extends the v25 LEDGERDEBUG operator surface;
it does not repair historical event content.

## Skills Bundle

The harness-neutral workflow skill source bundle lives at
`phase-loop-skills/` (`vendor/phase-loop-skills/` in a dotfiles checkout). Base
source directories are unprefixed: `advisor-board`, `execute-detailed`,
`execute-phase`, `plan-phase`, `plan-detailed`, `phase-roadmap-builder`,
`phase-loop`, `run-train`, `skill-editor`, `skill-improvement-planner`, and
`task-contextualizer`. All of them are required in a source bundle. Installed
names retain the harness prefix, for example `codex-execute-phase` and
`claude-plan-phase`; `advisor-board` is also installed under its former name
`<harness>-advisor-panel`.

Harness-specific differences are escape hatches, not a second source tree.
Per-harness overlays live under
`vendor/phase-loop-skills/<skill-name>/_overrides/<harness>/` and are layered
over the unprefixed source during installation. In `agent-harness` the bundle
and its overlays are generated: edit `skills-src/<harness>/` and regenerate, as
described in `docs/phase-loop/skills-canonical-source.md`. Hand edits to the
bundle are overwritten and fail the parity test. The installer only copies
overlays; it does not create them.

`phase_loop_runtime.skill_paths` exposes the resolver API used by workflow
skills and installers:

- `current_harness(harness: str | None = None) -> str`
- `resolve_skill_bundle_root(harness: str | None = None) -> Path`
- `resolve_skill_helper_root(harness: str | None = None) -> Path`
- `resolve_handoff_root(repo: Path) -> Path`
- `resolve_reflection_root(skill_name: str, harness: str | None = None) -> Path`

For the skill root, `PHASE_LOOP_SKILL_BUNDLE` wins when set, even over an
explicit harness argument. Otherwise the harness is the explicit function
argument, then `PHASE_LOOP_HARNESS`, then `codex`, and the root is that
harness's default:
`~/.claude/skills`, `~/.codex/skills`, `~/.gemini/skills`, and
`~/.config/opencode/skills`. Handoffs resolve to repo-local
`.dev-skills/handoffs/`; reflections remain under the selected harness skill
root.

`phase-loop install --harness {claude,codex,gemini,opencode}
[--source <bundle-path>] [--destination <install-root>] [--symlink|--copy]
[--dry-run|--apply]` is the metadata-only install surface. Dry-run mode reports
planned source, destination, harness, skill name, install mode, and action
without mutating destinations; it is the default. Apply mode installs
harness-prefixed workflow skills from `--source`, which defaults to
`vendor/phase-loop-skills/`; in an `agent-harness` checkout pass
`--source phase-loop-skills`. **Apply mode deletes and re-copies every existing
destination skill directory on each run, including local edits and the
`reflections/` tree inside it. Back these up first.** Files are always copied:
`--symlink` (the reported default mode) does not create links.

`phase-loop install --status --json` is a read-only runtime visibility surface.
It never installs, replaces, copies, symlinks, deletes, or rewrites skill files.
The JSON reports per-harness skill parity, console-script availability, BAML
closeout schema availability, and `.dev-skills/` ignore readiness using
symbolic metadata only.

## Operating Modes

The phase-loop runner supports three operating modes:

- `standalone`: local dotfiles execution. A `phase_loop_plan_version: 1` plan
  with only the required `phase`, `roadmap`, and `roadmap_sha256` fields
  remains valid without Pipeline metadata. Standalone runs do not require
  governed-pipeline, `.pipeline/**`, Portal, Greenfield, or a source bundle.
- `pipeline_optional`: dotfiles may consume supplied Pipeline metadata and
  source-bundle context when present, but missing Pipeline metadata does not
  invalidate the standalone plan contract.
- `pipeline_required`: execution must fail closed before child launch when
  validated Pipeline context is missing, stale, malformed, or mismatched.

Pipeline-required execution requires a validated `source_bundle`,
`source_bundle_sha256`, `pipeline_phase_id`, bundle freshness, protected-source
entries, and protected-source hash checks before execution. When
`freshness.source_bundle_hash` is a SHA-256 digest, it must match the source
bundle bytes. Protected-source entries must cite one of
`PIPELINE_PROTECTED_SOURCE_CATEGORIES`, and protected-source files must exist
with matching SHA-256 hashes. A protected file without a SHA-256 hash is a
`malformed_source_bundle`; a protected directory needs none.

A pipeline-required run uses only a bundle made for the selected roadmap:
`roadmap.sha256` in the bundle must be the SHA-256 of that roadmap's bytes. It is
compared by content, so a renamed or moved roadmap still matches, and an amended
roadmap needs a new bundle. Otherwise a planning, execute, review or repair launch and a
work unit stop before they start, with `mismatched_roadmap_sha256`, whatever else is wrong
with the bundle. The rule covers a bundle from the command line, from the environment or
from the phase plan, and the plan's own `pipeline_mode` does not relax it. A plan that says
`pipeline_required` in a run of another mode covers only the bundle that it names, not one
given to the run.
A `repair` launch and a work unit continue a phase whose own work may have changed
protected files, so of the checks on a bundle given to the run only this one stops them.
A bundle without a roadmap hash is a `malformed_source_bundle` and does not stop them.

A phase whose plan says `pipeline_required` does not lose its source bundle unasked. If the
plan's bundle cannot be used, the phase stops, whether it was planned, executed or not started.
It is planned again only if the run brings a bundle that fits the selected roadmap, which is
held to `pipeline_required` in every mode of the run, or if a person asks for a new plan with
`--force-replan`. Without a bundle, that new plan has none and requires none. The run says so,
the planning event keeps the text in `replanned_for_source_bundle`, and `status` shows it until
the phase is complete.

A stop names its ways out: a new plan with or without a bundle, both after `phase-loop reopen`,
or the old plan with a bundle made again. If the bundle file is no longer the one that the plan
was made with, putting that file back is enough. A plan of another roadmap never stops the
selected one.

Governed Pipeline owns adoption, source-bundle emission, canonical refresh,
replan, closeout ingest, Greenfield reduction, and Portal projection.

An execution records the source bundle that it was checked with. So does a repair of a phase that has
no such record, for example because its execution was refused. Later repairs of the phase and the
closeout of the files that it left keep the write limits of that record, in every later run and
whatever that run is given, until the phase is complete or reopened. Only a phase without a record
takes them from the bundle of the run or, if that gives none for it, from the bundle that its plan
names. A start that ends at the check of the executor's sign-in and quota leaves such a record too. If
a record is there but cannot be read, the phase stops until it is reopened.

A bundle that only the phase plan names limits writes like one given to the run, whatever the
`pipeline_mode` of the plan. An execution uses the bundle of the run if it has one. A repair without
a record needs the file that the plan recorded: if it is gone or changed, the phase stops, and the
stop names the file and the ways on.

If the start of a phase was refused for its bundle, and neither the bundle of the run nor one
that the plan names gives limits for it, no repair is launched: give the run the source bundle of
that phase. If neither the run nor the plan names a bundle, a repair has no limits.
Before the runner creates a commit for a phase, it compares the files that it has staged with the plan
and these limits. This holds for a closeout, for one that has waited since an earlier run or release,
for a plan step, and for a run with `--closeout-allow-unowned`. A plan step may always write its own
plan and `plans/manifest.json`. For anything else it has the limits that held when the planning
started, and those of the bundle that the new plan names. If the plan is out of date, that of the last
launch counts, and for a plan step the one in `plans/`; if there are several for the roadmap, all of
them must allow the file. Without any plan, no protected file is allowed. A commit whose push failed is
only pushed again. After the commit it compares again, because a Git commit hook can add files. If the
commit then has a file that is not allowed, or if the limits are unknown, it stays where it is, and the
phase stops for a person. Until `phase-loop reopen`, the runner pushes no branch, for any phase, that has
this commit, a rebased copy of it, or another content of that file than before the commit, so also after
an amended message or a squash. The content on the remote branch is allowed too. It does not find a copy
under another file name. A hook can still push by itself.

For new limits, change the bundle, commit it, run `phase-loop reopen` and run the phase again. If the
plan names the bundle, also record the new SHA-256 in the plan as `source_bundle_sha256`.

Governed-pipeline owns canonical source-truth refresh, source-bundle emission,
protected-source freshness, scheduling, closeout ingest, Greenfield reduction,
and Portal projection. Dotfiles consumes those inputs and emits redacted
metadata; it does not infer authority over governed-pipeline, Portal,
Greenfield, `.pipeline/**`, private evidence, raw data, credentials, or
provider-supplied payloads. Host bootstrap, Shell config, SSH setup, MCP gateway setup,
generic 1Password setup, raw-evidence, credential-bearing payloads, and local
environment values are outside the protocol substrate.
Governed-pipeline also owns canonical spec adoption, archive creation, managed
mirror refresh, source-truth reconciliation, canonical refresh, replan, and
preflight block decisions. Dotfiles may echo validated adoption role metadata
and advisory hints in closeout, but it must not make archive, mirror,
canonical refresh, replan, or block decisions.

## Dotfiles Source And Visibility Contracts

Dotfiles source authority for governed-pipeline adoption is frozen in
`docs/dotfiles-source-authority-contract.md`. That document classifies every
top-level path with `path_glob`, `classification`, `owner`,
`ingestion_policy`, and rationale. Governed-pipeline may pull paths classified
as `authority`; it must reject `derived`, `runtime_state`, `private`, and
`out_of_scope` paths as adoption source material.

Dotfiles cross-repo visibility is frozen in
`docs/dotfiles-visibility-contract.md`. That contract exposes only adoption
inputs, redacted runtime metadata, and the operating-mode declaration. The
surface is pull-only: dotfiles does not push into governed-pipeline or Portal,
governed-pipeline must not write into dotfiles, consumers must not depend on
runtime state paths, and BAML schema contracts must be imported rather than
paraphrased.

## Dotfiles Schema Pack

The dotfiles BAML schema pack lives under
`vendor/phase-loop-runtime/src/phase_loop_runtime/baml_src/` and freezes the direct import contracts
for downstream consumers. The authority class names are
`DotfilesAdoptionManifest`, `DotfilesRuntimeProjection`,
`DotfilesC4Document`, `DotfilesTaskCatalog`, and `DotfilesPlanManifest`.

Consumers import the `.baml` contracts directly or use
`phase_loop_runtime.baml_modular.export_function_schema(<class name>)` for a
dialect-clean JSON Schema projection. Protocol prose may describe the pack and
its consumers, but it must not paraphrase full field definitions as an
alternate schema source. `DotfilesAdoptionManifest` is the governed-pipeline
pull manifest shape, `DotfilesRuntimeProjection` is the redacted runtime
visibility shape, `DotfilesC4Document` carries Markdown/Mermaid source for
deterministic rendering, and `DotfilesTaskCatalog` carries audience-tagged task
entries.

After DOTADOPT, `docs/adoption/dotfiles-adoption-bundle.json` is the canonical
governed-pipeline pull-only ingestion target for dotfiles. The fixture is
generated by `generate_adoption_bundle`, validates as
`DotfilesAdoptionManifest`, and carries `sha256` digests for imported `.baml`
schema sources. This handoff does not produce canonical HTML, rendered Mermaid,
Portal views, governed-pipeline files, archives, mirrors, or any alternate
schema authority; the `.baml` files remain the schema source of truth.

### Adoption Bundle Lifecycle

The runtime exposes `phase-loop adoption-bundle status --repo <path>` to compare
current `vendor/phase-loop-runtime/src/phase_loop_runtime/baml_src/*.baml` digests
(except `phase_loop_bridge.baml` and `placement_contract.baml`) with
`docs/adoption/dotfiles-adoption-bundle.json`. It exits `0` when fresh, `1`
when stale, and `2` when the bundle or schema contract cannot be loaded.
`phase-loop adoption-bundle refresh --repo <path>` regenerates that JSON bundle
through `generate_adoption_bundle`, preserving the committed fixture metadata
for `generated_at` and `operating_mode`; it exits `0` after a successful
refresh or idempotent no-op and `1` when regeneration fails.

`.githooks/pre-commit-adoption-bundle` is the optional local automation path.
When staged BAML files are present it runs the status command, runs refresh only
for stale bundles, and stages `docs/adoption/dotfiles-adoption-bundle.json`
after a successful refresh. The hook is never installed by default; operators
opt in with `phase-loop init --install-hooks`. The command replaces an existing
`.git/hooks/pre-commit` without a backup, so save your own hook first. When the
repository has no `.githooks/pre-commit-adoption-bundle`, which is the case in
`agent-harness`, it installs nothing: it exits `2`, or stops with an uncaught
`FileNotFoundError` if a `.git/hooks/pre-commit` already exists.

In standalone mode, root `specs/**` is the default human-visible future-spec
discovery root when no phase plan, source bundle, or repo-local config
overrides it. Legacy or project-specific seed roots such as `Specs/**` are
explicit input roots only; accepted future specs should normalize toward root
`specs/**` for later governed-pipeline intake.

## Dispatch Hints

Roadmaps and phase plans may include an optional markdown section named
`Dispatch Hints` without changing the required frontmatter contract. The parser
must treat this section as optional and return empty hints when it is absent.

Supported keys:

- `preferred executors`
- `allowed executors`
- `fallback executors`
- `disabled executors`
- `required capabilities`

Supported action selectors:

- `roadmap`
- `plan`
- `execute`
- `repair`
- `review`
- `maintain-skills`

Accepted forms:

```markdown
## Dispatch Hints
- preferred executors: `codex`
- allowed executors: `codex`, `claude`
- fallback executors: `codex`
- disabled executors: `manual`
- required capabilities: `live_launch`, `structured_output`
- execute preferred executors: `codex`
- review allowed executors: `codex`, `claude`
```

or action-grouped subsections such as:

```markdown
## Dispatch Hints
### Default
- preferred executors: `codex`

### Review
- allowed executors: `codex`, `claude`
```

Dispatch hint precedence is:

1. operator / CLI override
2. phase-plan hints
3. roadmap hints
4. registry defaults

Disabled executors and required capabilities remain conservative filters: they
must not be silently ignored when a preferred executor conflicts with them.

## Planner Validation

Planner skills validate emitted plan-document literals before writing a plan
artifact. The shared entrypoint is
`phase_loop_runtime.planner_validation.validate_plan_dispatch_hints(plan_text,
*, dispatch_capabilities=None, executors=None, product_loop_actions=None)`.
It returns metadata-only `ValidationFinding` records with `field_path`,
`literal`, `allowed_values`, and `suggested_fix`; it never writes files, mutates
runner state, prints output, or raises on invalid plan text.

The validator defaults to `DISPATCH_CAPABILITIES`, `EXECUTORS`, and
`PRODUCT_LOOP_ACTIONS` from `phase_loop_runtime.models`. It checks
`Dispatch Hints` executor and required-capability literals, `Execution Policy`
selectors and executor assignments, and closeout example literals for
`terminal_status`, `verification_status`, and `blocker_class`. Markdown body
content outside those planner-emitted protocol surfaces is not validated.

Planner skills must call the validator after the complete draft exists and
before the project-path plan document is written. A finding blocks the write and
surfaces a validation_failed closeout with `terminal_status=blocked`,
`verification_status=blocked`, `blocker_class=contract_bug`,
`human_required=false`, and a non-secret summary of the findings. This is a
source-side guard: v24 CLOSEOUTHARDEN remains the runtime soft-fail layer for
child executor closeout drift, and neither layer coerces unknown literals into
nearby valid statuses.

## Execution Policy

Roadmaps and phase plans may include an optional `## Execution Policy` section
when executor selection also needs model, effort, work-unit defaults, fallback,
or policy source provenance. Existing artifacts do not need this section.
`Dispatch Hints` remain valid and are the executor-only fallback surface when no
execution policy is present.

The accepted syntax is line-oriented markdown:

```markdown
## Execution Policy
- work-unit defaults: work-unit=`lane_execute`, effort=`medium`, unsupported=`inherit_default`, inherit-default=`true`
- execute: executor=`pi`, model=`auto`, effort=`medium`, work-unit=`lane_execute`, reason=`simple bounded lane default`
- repair: executor=`claude`, model=`claude-sonnet-5`, effort=`medium`, work-unit=`repair`
- SL-2: executor=`gemini`, model=`gemini-4-neon`, effort=`medium`, work-unit=`lane_execute`, unsupported=`fallback`, fallback=`high`
```

Supported selectors are `work-unit defaults`, `roadmap`, `plan`, `execute`,
`repair`, `review`, `maintain-skills`, and lane-specific selectors such as
`SL-2`. Lane-specific policy only resolves metadata for that lane; POLICYDSL
does not schedule lane work units.
Reducer and verification lanes use lane selectors with
`work-unit=phase_reducer` or `work-unit=phase_verify`; invented action
selectors such as `reduce` and `verify` are invalid.

Execution policy precedence is frozen as:

1. CLI/operator override
2. phase-plan policy
3. roadmap policy
4. shipped `model_policy` (model class, effort, and the effort fallback for
   `roadmap`, `plan` and `review`)
5. `Dispatch Hints` (executor only)
6. registry defaults

`--executor` outranks an `executor` named in a plan or roadmap policy. The model that
the policy line set goes with its executor, because it was chosen for that executor;
the line's other fields still apply. When the executor that runs does not support the
line's effort and the line names no fallback effort that it supports, the effort from the next layer applies,
which is that executor's default unless another policy sets one. The runner prints what was overridden on stderr
and records `executor_source` as `CLI/operator override`. Rotation is not an operator
override (see executor rotation).

Policy layers merge field by field: a policy that sets only `executor` still
takes its model and effort from the next layer that sets them. `unsupported=block`
in a plan or roadmap does not displace a fallback from a lower layer: a `review`
requesting an unsupported effort, even through `--effort`, still falls back to
`high`.

The resolver must record policy source and override reason for model, effort,
executor, and fallback decisions. Invalid model, effort, work-unit, fallback, or
silent downgrade cases fail closed unless explicit fallback or default
inheritance is recorded.

A plan or roadmap whose `## Execution Policy` block fails to parse is recorded
as a `contract_bug` blocker carrying `path:line_number` and the offending raw
line, surfaced through `phase-loop status` and `phase-loop handoff`. The runner
stays alive and exits with code `5` (blocked), distinct from `1` (child launch
failure) and `0` (success), so operator rotation wrappers can branch on the
exit code instead of grepping stdout for `Terminal status: blocked`.
`run --phase X` and `dry-run --phase X` exit by X's own state, so a `0` from
them does not mean that no other phase is blocked.

`phase-loop status --json` exposes `pipeline_mode` at the top level and the
resolved per-phase execution policy under an `execution_policy` block keyed by
phase alias, with sub-keys for `plan`, `execute`, `repair`, and `review`. Each
sub-key reports the resolved `executor`, `model`, `effort`, and `source`
(`phase-plan policy` or `roadmap policy`). Rotation wrappers read this block to
find executor pins before dispatching. An executor that a wrapper passes with
`--executor` outranks the pin, so a wrapper that wants to keep the pin leaves the
flag out for that phase.

`phase-loop status --runtime-projection --json` emits the
`DotfilesRuntimeProjection` shape. The projection maps the selected
`pipeline_mode` to `operating_mode`, validates the emitted JSON through the BAML
schema parser, and must not include absolute host paths, secret references,
environment values, provider tokens, or local account identifiers. The surface
is standalone-first: it works without governed-pipeline, a source bundle,
Portal, Greenfield, or any acknowledged Pipeline contract.

## Start Gate

Before `run`, `resume`, or `dry-run` dispatches planning, execution, lane
scheduling, work-unit mode, repair, closeout, or `launch_with_spec`, the runner
performs a cross-phase dirty start gate. The gate scans at most the last 50
ledger events, not counting notes that only repeat a status or refusals from
before a launch (it still reads the refusals it meets), ignores malformed
events and same-phase evidence, keeps the latest dirty evidence per prior phase,
and intersects `phase_owned_dirty_paths` plus `previous_phase_owned_paths` with
current git dirty paths. The paths in a `start_gate_refused` event count for the
phase that last recorded them as its own. A prior phase
holds its dirty-path lien only while it remains in the active plan: an
`unplanned` phase (dropped by a roadmap edit) or one absent from the roadmap
entirely is skipped, so its stale ownership cannot perpetually block dispatch.

When an overlap remains dirty, the runner refuses dispatch and appends
`start_gate_refused` with `blocker_class=dirty_worktree_conflict` and
`metadata.start_gate.status=refused`. The metadata names the current phase, the
offending phase, its `offending_status`, `last_event_timestamp`,
`overlapping_dirty_paths`, `scanned_events`, and operator `next_actions`,
ordered most-reliable first: rerun with `phase-loop run
--allow-cross-phase-dirty "<reason>"` to bypass the gate; commit the overlapping
path(s) or set them aside with `git stash -u` (untracked output counts as
dirty); and, only when the offending phase is `blocked`, run `phase-loop
reconcile --phase <ALIAS> --to-status planned --allow-dirty --reason <text>` to
record `manual_recovery` for that dirty-state blocker. The terminal summary is
blocked and the refusal does not launch a child process. A blocked phase that
needs a person keeps its blocker: the run stops and reports it, and no refusal is
appended. Replay also ignores a recorded refusal (start gate, dispatch lock,
maintenance loop, invalid rotation options or lane recovery) over such a blocker.

Operators may pass `--allow-cross-phase-dirty <reason>` to `phase-loop run`,
`phase-loop resume`, or `phase-loop dry-run`. The reason is required and the
runner appends audited `metadata.start_gate.status=bypassed` before continuing.
The bypass is limited to this STARTGATE check: it does not mark verification
passed, perform recovery, auto-commit output, or bypass dirty-worktree,
Pipeline, access, repair, executor-policy, or launch blockers.

## Model Routing & Run Mode

Model selection has two orthogonal axes (model-routing-v1).

`model_policy` (*what model*): a `model_class` role — `planner`, `reviewer`,
`implementer`, or `worker` — resolves to a concrete model per executor. Only the
shipped policy and API callers set `model_class`. A markdown
`## Execution Policy` line cannot: the key is ignored, or a parse error when it is
the only one, so use `model=` there. Resolution composes registry defaults →
shipped `model_policy` → roadmap, then plan `## Execution Policy` → CLI override
(lowest to highest precedence). The run loop always applies the shipped
`model_policy`, so a checkout without any policy text gets that policy, not the
bare registry defaults. Only an API caller that passes `model_policy_rule=None` to
`resolve_execution_policy` gets the registry defaults (the empty-policy back-compat
contract). Requesting an effort a provider does not support raises unless the
rule opts into the provider `effort_map` fallback; the shipped policy does so for
its `max`-effort planning actions. `worker` never authors a final patch
(`execute`/`repair`), and an executor whose ceiling is below `max` (e.g. gemini)
is never selected as the max-effort planner of record.

`run_mode` (*how governed*): `autonomous` (default) or `governed` (opt-in: the
`--governed` flag on `run`, `resume`, `dry-run` and `run-train`, or an explicit
`run_mode="governed"` for `run_loop`; the CLI does not read `PHASE_LOOP_RUN_MODE`, which
only the standalone direct-lane and work-unit resume APIs consult, when no `run_mode` is
passed and they are not called inside a run, and an unknown explicit mode is an error
there). Autonomous invokes no advisor
panel and adds no `human_required` — the panel is never spawned (the run-level
guard short-circuits before any leg). Governed adds a plan-stage and pre-merge
panel gate that reuses the `review_finding` `block`/`nit` severity vocabulary on
a seam separate from the closeout validator registry; the reviewer pool is
vendor-disjoint from the author, the review loop is bounded, and every escalation
terminal is a non-human `review_gate_block` surfaced in the run-end summary —
never a synchronous human wait.

Governed mode is **live on the serial and concurrent-wave dispatch paths** (model-routing-v2). The
plan-stage gate runs before any execution or repair whose exact plan has no recorded
approval for the phase. GOVROUND in `advisor_board/CONTRACTS.md` defines binding,
rounds and holds. The pre-merge gate runs **inside the closeout, after `git add` stages
the owned paths and before the commit is finalized**, and reviews the **exact staged index**
(`git diff --cached`) over the paths being committed — so the artifact the panel
reviews is, by construction, exactly what gets committed (no separately-derived
path set, no untracked-file omission). Reviewer≠author is the **union** of the
phase's dispatch `selected_executor` vendors (rotation/repair may have several);
all are excluded. The gate is **fail-closed** (governed is the opt-in enforcement
mode): a `block`, a non-conforming/unparseable verdict, or no usable reviewer
disjoint from the author HOLDS the merge as a non-human `review_gate_block` — it
never silently advisory-passes. Verdicts use a strict terminal-line contract (the
last line begins with `AGREE` / `PARTIALLY AGREE` / `DISAGREE`). The panel is
the composed review board without the phase's author vendors. The autonomous default is
byte-identical — the gate is a no-op off the governed path. Governed mode is **EXPERIMENTAL and fail-safe** — it
may over-block, but never silently passes unreviewed or self-reviewed code. A phase
with two author vendors usually leaves fewer than the three seats the board needs and
is HELD with `below_reviewer_floor`. Where the repository has switched to the tier
policy, plan and production-code reviews need codex, claude, gemini and grok, so a
phase authored by any of them is HELD before launch. Out of scope / remaining threads:
a held phase is not auto-repaired
(the findings-driven executor re-dispatch is the remaining thread). The
`model_class` escalation is live: when a governed repair keeps failing, the
runner switches from the `implementer` to the `planner` class model. An explicit
`--model` prevents it. The outcome is recorded under
`metadata.repair_loop_guard.model_class_escalation` on the launch event.

## Reconcile Command

`phase-loop reconcile` has two distinct modes.

Completion reconcile:

`phase-loop reconcile --phase <ALIAS> --verification-status passed
[--closeout-commit <SHA>] [--repair-summary <text>]
[--verification-log <path> | --closeout-artifact <path>] [--recovery-mode]`

When the phase's executor reported `visual_render_declared=true` and
`PHASE_LOOP_REVIEW=block` is set, also pass `--visual-evidence-path <image>` or
`--visual-evidence-opt-out <reason>`; reconcile refuses otherwise.

This synthesizes a v28-shape `manual_repair` event for the named phase,
recording the current `HEAD` (or the supplied SHA) as the closeout commit and
marking `clears_blocker=true`. It then re-reconciles so `phase-loop status`
reflects the cleared blocker.

The command refuses if the working tree is dirty (override with
`--allow-dirty`) so the synthesized event always references a clean closeout
commit. This compresses the post-`dirty_worktree_conflict` recovery ritual —
manually authoring the v28 P3/P4 event shape and appending to events.jsonl —
to one CLI call. Use only as a recovery tool when the executor's work is
correct but ownership classification or lane-evidence gaps left the runner
blocked; do not use to bypass legitimate verification failures.

Completion reconcile requires explicit `--verification-status passed`; omitting
it refuses fail-closed rather than recording `status=complete` with
`verification_status=not_run`. For `RG` and phases whose active plan contains
`IF-0-RG-1` or the text `--verification-log`, completion reconcile must also provide
`--verification-log <path>` pointing at the runner-owned `verification.json`
artifact for the run (`--closeout-artifact` is never accepted for those
phases). Other phases may provide runner evidence via `--verification-log
<path>`, adopt a committed closeout via `--closeout-artifact <path>` (mutually
exclusive with `--verification-log`), or rely on explicit operator attestation
(`--verification-status passed`) alone. Whenever `--verification-log <path>` is
provided or required, the runner validates the artifact schema, the sibling
`verification.log` SHA-256 against `log_sha256`, and every command,
env-refresh, and suite exit code before appending a completion repair event.
Remediation output and event metadata include only the artifact path,
validation code, and exit summary; raw verification log output is never copied
into reconcile metadata.

`--closeout-artifact <path>` (ah#90) is an artifact-backed **recovery** path for
rehydrating a phase whose committed closeout evidence survives but whose ephemeral
`.phase-loop/runs/verification.json` does not (e.g. after an interrupted session).
It adopts a **git-tracked, committed** closeout markdown as recovery evidence
labeled `provenance=tracked_closeout_artifact`, and requires `--closeout-commit`
and `--repair-summary`. The artifact is bound before acceptance: the resolved
`--closeout-commit` must name a real commit reachable from `HEAD` (the index `:0`,
tree-ish, and orphan commits are rejected), the path must be a non-empty regular
**blob** at that commit (a directory, symlink, or gitlink is rejected), and it
must be a `.md` file whose name starts with `<PHASE>-closeout`,
`<PHASE>_closeout` or `<PHASE>.closeout` (any letter case); its content is not
checked. A shallow clone or a history with grafts is refused. This is an **audit anchor +
provenance label** for an explicit, operator-reasoned manual recovery — NOT a
runner verification pass and NOT an authorization gate; it never satisfies a phase
that hard-requires runner verification (RG / `IF-0-RG-1`). The recorded
`manual_repair` carries `evidence_provenance=tracked_closeout_artifact`, and
`phase-loop status` surfaces it (`Closeout verification: passed (recovery
evidence: tracked_closeout_artifact)`) so consumers can distinguish a recovery
from a runner pass.

When a phase's own verification command failed on its newest launch, the runner
does not close the phase out, also when the executor reported its checks as
passed. Once the command passes, start `phase-loop run` again: the phase is
repaired, the command runs again, and a completed repair is closed out, also
when it reports that it left the files uncommitted. A Pi phase whose lanes ran in
OpenShell is not repaired by a run: it stops and asks a person.

Such a report closes out only files that the plan owns and that the phase's own
launches left. If an owned file was there before the first launch, or was changed
by somebody after the last one, the phase stops with `dirty_worktree_conflict`
and needs a person. The same holds for files that an earlier release left, and
after a launch that ended with an error the runner does not recognize: the next
run then executes the phase again instead of repairing it. After a launch that
was killed, timed out or went silent, the files still count as the phase's own.

After two repairs that failed in the same way, a run starts no further repair;
a later run can start one again. Then, after a stop for a person, or if the work
needs no other launch, commit it by hand. Either record it with the completion
reconcile above, or `reopen` the phase and run it, which runs the command once
more.

Blocked-state recovery:

`phase-loop reconcile --phase <ALIAS> --to-status planned --reason <text>`

This is an explicit blocked-state recovery transition. Without `--force`, it is
for stale non-human dirty-state blockers only. It records an auditable
`manual_recovery` event with `from=blocked`, `to=planned` or `to=unplanned`,
`trigger=cli`, `clears_blocker=true`, and `verification_status=not_run`.
It does not mark verification passed and is mutually exclusive with
`--verification-status passed`.

Recovery is allowed only when the selected phase currently reconciles as
`blocked` and the blocker is dirty-state-derived, such as
`dirty_worktree_conflict`, phase-owned dirty output, previous-phase-owned dirty
output, or stale dirty terminal metadata that no longer blocks current git
state. If a current plan artifact exists, replay reports the phase as
`planned`; if no current plan artifact exists, replay reports it as
`unplanned` so the operator can run the planning workflow again.

Sticky or human-required blockers are refused, unless the operator passes
`--force` to state that the cause is resolved. `phase-loop reopen` clears them too.
They include `missing_secret`, `account_or_billing_setup`, `admin_approval`,
`product_decision_missing`, and `destructive_operation`. Other classes,
such as contract and repeated-verification blockers, require explicit dirty-state
evidence before recovery can clear stale blocker fields. An `unknown` blocker
does not: the `--reason` text is its audit trail.

### Recovery Mode

`phase-loop reconcile --recovery-mode` is for recovery states where the operator
intentionally needs to reconcile while the worktree is dirty. It implies the
dirty-tree override, records `manual_repair.recovery_mode=true`, and requires
explicit `--closeout-commit`, `--repair-summary`, and `--verification-status`
arguments so the audit trail does not silently inherit defaults.

Use recovery mode for parallel-race recovery when a plan doc or other recovery
artifact is dirty because another runner already produced the phase-owned
output; the repair summary should state which runner or closeout created the
dirty path. Use it for stale-event recovery when a clean closeout event exists
but the active status still reflects an older blocked event. Use it for a
manual-repair flow only after the operator has verified the repair and can name
the commit and verification result. Recovery mode does not replace legitimate
verification repair; failed verification still requires repair or a blocked
closeout, not a reconciled completion.

## Reopen Command

`phase-loop reopen --phase <ALIAS> --reason <text> [--allow-dirty]` is the
symmetric counterpart to `reconcile`: where `reconcile` advances a `blocked`
phase to `complete`, `reopen` reverts a spurious `complete` phase back to
`planned`. Use when an executor reported a phase as complete +
`verification_status=passed` but the underlying IF gates were not actually
satisfied (e.g., a repair iteration that reported done with zero diff and no
real work).

The command appends a typed `phase_reopen` event with `status: planned` and
metadata `{reason, prior_status, prior_closeout_commit, reopen_commit}`. The
reducer recognizes `action: phase_reopen` and flips the phase back to
`planned` regardless of plan-artifact existence. Subsequent
`phase-loop run` invocations re-execute the phase.

`reopen` also clears the blocker of a `blocked` phase once its cause is resolved,
for example after a new sign-in. The phase goes back to `planned`.

`reopen` also ends the wait for a commit with files that the write limits do not
allow. The stop of a push names the phase, the roadmap, the commit and the command.
If the phase cannot be reopened, because its status is another one, the roadmap no
longer lists it, or the roadmap file is gone or no longer active, only this wait
ends and no phase changes. `--roadmap` is then the path that the stop names. The
same is true while the phase is stopped for the push of a newer, verified commit:
the next run with `--closeout-mode push` tries that push again. If the phase has
stopped for another reason since then, it goes back to `planned`. The roadmap that
was recorded with the commit counts, so another one with the same file name ends
nothing.

Otherwise refuses if the phase is neither `complete` nor `blocked`. Refuses if the working tree is dirty (override with `--allow-dirty`)
so `reopen_commit` references a clean state. The `--reason` field is
required and recorded on the event for audit.

This command exists because the runner trusts the executor's reported
terminal status by default. The IF-gate cross-check rejects a completed closeout
whose `produced_if_gates` do not match the plan, but it compares gate names
only; it cannot tell whether the work behind a gate was done. `reopen` is the
recovery path when an executor claims gates it did not satisfy.

## Evidence Audit Command

`phase-loop evidence-audit --repo . [--dirty-only|--full-tree|--full-tree-loose]
[--tier-2]` is an operator-callable spot-check for fake-evidence patterns in
dirty-tree artifacts. Run it before `phase-loop reconcile` on phases producing
comparison/verdict evidence (visual-fidelity diffs, audit reports, schema
validation traces).

Surfaced after the regen 2026-05-22 VISUALMATCH incident, where the
executor committed 21 artifact files that satisfied the v20 closeout
schema (terminal_status: complete, produced_if_gates populated, real
dirty_paths) but contained faked evidence: 19 "distinct" prototype
PNGs all shared one md5 hash; 19/19 similarity scores at exactly
0.999999; boilerplate verdict markdown. v20's IF-gate Tier 1
validator (`closeout_validation.validate_produced_gates`) only checks
that produced gate names match plan `## Produces` names — it cannot
see evidence content. Operators must spot-check; `phase-loop
evidence-audit` codifies the spot-check.

Tier 1 detectors run by default:

- **`duplicate-content`** — N or more files share the same sha256.
  Default threshold N=3 (`--min-duplicates`). Catches the placeholder-
  duplicated pattern (e.g., the 19 identical PNGs).
- **`uniform-numeric`** — numeric arrays >= 4 elements (or object
  arrays where every object has an identical numeric field) where all
  values are within `--uniform-epsilon` (default 1e-6). Catches the
  template-fill pattern (e.g., 19/19 entries at similarity=0.999999).
- **`missing-references`** — JSON artifacts cite path-shaped string
  values that don't exist on disk. Default `--dirty-only` and `--full-tree`
  scans use strict missing-reference mode: the string must have a known
  data/artifact extension and appear under object key/value context that
  names evidence, source, screenshot, fixture, path, reference, or artifact
  material. `--full-tree-loose` is the loose forensic compatibility path; it
  scans the full tree with the older liberal path-shaped string behavior.
  The strict missing-reference default is calibrated to avoid code-string and
  command false positives while still catching cited-but-never-created
  evidence paths.

Tier 2 detectors are operator-invoked with `--tier-2`; default invocation
remains Tier 1 only. Runner closeout integration may also run Tier 2 as the
first fuzzy stage before a default-OFF Tier 3 check when closeout-time Tier 3
is explicitly enabled:

- **`loose-uniform`** — numeric arrays >= 4 elements (or object arrays
  where every object has a common numeric field) whose coefficient of
  variation is below `--loose-uniform-stdev-threshold` (default 1e-3).
  Exact uniformity is left to the Tier 1 `uniform-numeric` detector and
  is not double-reported as loose-uniform.
- **`boilerplate-text`** — text files with high non-path token overlap.
  The detector normalizes whitespace and punctuation, lower-cases tokens,
  strips path-shaped tokens, skips binary files, and reports groups with
  overlap above `--boilerplate-token-overlap-threshold` (default 0.80)
  and size at least `--boilerplate-min-group-size` (default 3). The default
  threshold is calibrated against the packaged
`phase_loop_runtime/_test_fixtures/evidence-audit-calibration/` fixtures:
  known-fake boilerplate and templated prose fixtures must flag, known-real
  fixtures must not flag, and borderline fixtures remain low-confidence Tier 2
  uncertainty rather than Tier 1-style hard failures.
- **`size-distribution`** — sibling-directory file groups whose byte-size
  coefficient of variation is below
  `--size-distribution-variance-threshold` (default 0.05), with at least
  `--size-distribution-min-group-size` files (default 3).

Text output renders Tier 2 findings with `tier2:` prefixes. JSON output
includes the `tier2_findings` object only when `--tier-2` or `--enable-tier-3` is
given.

Tier 3 is default OFF. Operator invocations use `phase-loop evidence-audit
--enable-tier-3`; runner closeout invocations use `phase-loop run
--enable-tier-3` or a per-phase config opt-in. The runner also accepts
`--tier-3-budget` and records `tier3_budget` and `tier3_calls_made` per
closeout invocation. The default budget is 3. When budget is exhausted,
remaining Tier 2 uncertain findings are recorded as
`UNCERTAIN-OPERATOR-REVIEW` without another Tier 3 call.

Tier 3 enables the `EvaluateSuspectedFakeEvidence` BAML call only for Tier 2
uncertain loose-uniform findings, after Tier 1 duplicate-content,
uniform-numeric, and missing-reference detectors do not already produce
suspect findings. Clean audits, Tier 1 suspect audits, and Tier 2
certain-suspect findings bypass Tier 3. For runner closeouts, a `fake`
verdict or a non-uncertain judgment below the effective confidence threshold
produces a non-human `contract_bug` blocker with `metadata.tier3_judgment`.
`real` at or above threshold proceeds. `uncertain`, timeout, parse failure,
or wrapper error after the request was sent emits warning metadata but does
not automatically block.

A judgment that was never requested is not a judgment. When the request
cannot be built, the sample cannot be read, the judge worker fails, or the
configured judge endpoint is invalid or a placeholder, Tier 3 records
`tier3_status: not_evaluated` with `tier3_status_reason`. The runner then
blocks the closeout with a non-human `unretryable_external_outage` blocker.
Only sent requests count toward `tier3_calls_made`. A connection failure
counts as a sent request. If the worker fails
while parsing a received response, the call still has an audit event with
the response digest, status `not_evaluated`, and null judgment, verdict and
confidence. Earlier judgments are kept. Tier 3 stays opt-in. To close out
without it, omit `--enable-tier-3` and leave `tier3_enabled` false. When the flag
is passed, `tier3_enabled: false` does not turn Tier 3 off for a phase; list the
phase in `phase_aliases_exclude_tier3` instead.

The Tier 3 input contract is bounded: the wrapper sends a Tier 2 signal
summary, the sample artifact content truncated to 8192 bytes by default,
and expected artifact characteristics. The structured output is
`EvidenceJudgment` with `verdict`, `confidence`, `reasoning`, and
`specific_concerns`. On timeout or parse failure of a sent request, the wrapper returns an
uncertain judgment with `confidence: 0.0` and redacted `tier3_call_error`
reasoning.

Every runner-triggered Tier 3 call appends an `evidence_audit_tier3` event to
`.phase-loop/events.jsonl`. Event metadata includes `prompt_sha256`,
`response_sha256`, `verdict`, `confidence`, `token_counts`, `latency_ms`, and
`estimated_cost_usd`, plus the active budget counters. Token counts and
estimated cost may be null when the current provider wrapper does not expose
usage details. The ledger shape is prepared for the downstream
`phase-loop status --tier-3-history` query surface.

Per-phase config is optional at `.phase-loop/evidence-audit.yaml`:

```yaml
tier2_enabled: true
tier3_enabled: false
tier3_confidence_threshold: 0.85
phase_aliases_exclude_tier3:
  - T2DETECTORS
  - T3SCHEMA
  - T3RUNNER
  - T3VALIDATE
phases:
  FUTUREPHASE:
    tier2_enabled: true
    tier3_enabled: true
    tier3_confidence_threshold: 0.85
    disable_detectors: []
```

`disable_detectors` is validated but has no effect yet.

No phase is excluded by default. The example above excludes `T2DETECTORS`,
`T3SCHEMA`, `T3RUNNER`, and `T3VALIDATE`; an exclusion applies even when an
operator sets the global flag, but only if it is listed in this file. Malformed config is a repairable non-human
`contract_bug`.

Operator invocation example:

```bash
phase-loop evidence-audit --repo . --enable-tier-3 --json
```

Runner invocation example:

```bash
phase-loop run --repo . --enable-tier-3 --tier-3-budget 3
```

### Enabling Tier 3

**Tier 3 does not work in the shipped package.** Its judge endpoint is a
placeholder (`https://example.invalid/v1`) and no option replaces it, so a runner
closeout that reaches Tier 3 is blocked with `unretryable_external_outage`. Keep
Tier 3 off unless you run a build whose
`baml_src/evaluate_suspected_fake_evidence.baml` names a real endpoint. The
calibration script below, `tests/calibrate_tier3.py`, is not included in
`agent-harness` either.

Operators must treat Tier 3 as an opt-in rollout path, not a default runner
mode. Before enabling it for a phase, run the non-secret calibration corpus:

```bash
python3 tests/calibrate_tier3.py --dry-run
python3 tests/calibrate_tier3.py --confidence-threshold 0.85 --fail-on-accuracy-threshold 0.80
```

The dry run validates fixture shape and expected outcomes without live LLM
calls. A live calibration run reports verdict, confidence, estimated token and
cost metadata, accuracy, borderline confidence distribution, recommended
confidence threshold, and total estimated cost. Use the same provider, model,
and temperature for reproducibility; confidence should normally remain within
+/-0.05 on the same fixtures.

Roll out one phase at a time through `.phase-loop/evidence-audit.yaml`, monitor
recent invocation summaries with `phase-loop status --tier-3-history`, and
rollback by disabling the phase entry if false positives, latency, or cost
exceed operator tolerance. The status-history surface only reports timestamp,
phase, verdict, confidence, cost, and latency; it must not expose raw prompts,
raw responses, artifact contents, or provider-supplied payloads.

Tier 3 exclusions for `T2DETECTORS`, `T3SCHEMA`, `T3RUNNER`, and `T3VALIDATE`
are not shipped. An operator who wants them must list them under
`phase_aliases_exclude_tier3`.

Exit codes: 0 if clean (no findings), 5 if suspect findings are present or Tier 3
reports `not_evaluated`.
Use the exit code as a pre-reconcile gate:

```bash
phase-loop evidence-audit --repo . && \
  phase-loop reconcile --repo . --roadmap specs/phase-plans-vN.md \
                       --phase <ALIAS> ...
```

## Drift Audit Subcommand

`phase-loop closeout-drift-audit --repo . [--repo ../other] [--days 7]
[--scope closeout|all-events] [--json]` is an operator-callable pre-flight
for closeout literal drift. It scans `.phase-loop/runs/**/terminal-summary.json`
and closeout-class entries in `.phase-loop/events.jsonl`, compares
`terminal_status`, `verification_status`, `blocker_class`, executor literals,
and dispatch capabilities against the live allowlists imported from
`phase_loop_runtime.models`, and reports any literal not currently allowed.

Default scope is `closeout`. This is the normal closeout reconciliation gate
and restricts event-ledger scanning to closeout-class surfaces such as
terminal summaries, closeout metadata, automation metadata, manual repairs,
and reopen/reconcile events. `--scope all-events` is an explicit forensic mode
for wider event-ledger scans; it is not a replacement for the closeout-class
pre-flight gate.

Text output is stable for operator review: it includes the scope, days window,
cutoff timestamp, per-repo files/events scanned, malformed event counts, setup
diagnostics, and per-field literal drift sections. JSON output includes
`allowlists`, `repos`, `counts`, `drift`, and `setup_diagnostics`, so
`phase-loop closeout-drift-audit --repo . --json | python3 -m json.tool` is a
valid machine-readable smoke check.

Exit codes are:

- `0` when no drift or setup errors are found.
- `1` when drift is found, for example the recurring reproduction payload
  `terminal_status: "dry_run"` without adding `dry_run` to `PHASE_STATUSES`.
- `2` when setup or input errors prevent a trustworthy scan, such as a missing
  repo path, missing `.phase-loop` directory, invalid `--days`, or invalid
  scope.

Example closeout gate:

```bash
phase-loop closeout-drift-audit --repo . --days 7 --scope closeout && \
  phase-loop reconcile --repo . --roadmap specs/phase-plans-vN.md \
                       --phase <ALIAS> ...
```

Example cross-repo forensic scan:

```bash
phase-loop closeout-drift-audit --repo . --repo ../governed-pipeline \
  --days 14 --scope all-events --json
```

### Verified Dirty Closeout Auto-Recovery

When the runner has already performed a verified dirty closeout recovery, a
later `phase-loop status` reconciliation may supersede the stale non-human
blocker without requiring an operator-authored `manual_repair` event. The
current phase's latest trusted event must carry
`metadata.completion_dirty_worktree.reason:
verified_dirty_closeout_recovery`, a `metadata.closeout.closeout_commit`,
`metadata.terminal_summary.verification_status: passed`, and no
`metadata.completion_dirty_worktree.unowned_dirty_paths`. Unowned paths are
accepted only when a current `--closeout-allow-unowned` authorization is on the
ledger and none of them is a secret path.

The repository worktree must be clean before this reducer fires. A successful
reduction marks the phase complete, clears blocker and dirty-path fields,
preserves closeout summary metadata, and records the ledger warning reason
`clean_verified_dirty_closeout_recovery_superseded_nonhuman_blocker`. Human
blockers and unrelated blocker classes remain authoritative; this reducer only
repairs stale non-human dirty-closeout blockers.

### Executor Degradation Cache

Session-scoped executor degradation is stored at the canonical
`.phase-loop/executor-degradation.json` path. There is no legacy
`.codex/phase-loop/**` fallback for this sidecar. The JSON object is keyed by
executor name, and each record has these fields: `since`, `ttl_seconds`,
`demoted_to`, `reason`, `source_phase`, and `blocker_summary`. `demoted_to`
is limited to `proof_gated` or `manual_only`.

`state_degradation.load_degradation(repo)` returns valid records and tolerates
missing or corrupted files by returning `{}`. `record_degradation(repo,
executor, reason, source_phase, blocker_summary, ttl_seconds,
demoted_to="proof_gated")` validates `demoted_to` and writes with a temporary
file plus `os.replace`. `active_degraded_executors(repo, *, now=None)` returns
the TTL-filtered active executor set, and `clear(repo)` removes the sidecar
idempotently. `phase-loop archive-state` does not move this cache, so session
demotion can survive runtime ledger archival.

The launcher preflight records degradations here, dispatch skips degraded
executors, and `--reset-capability` clears the cache (see Session Capability
Degradation During Dispatch).

### Blocker Classification Heuristics

Metadata-only launcher preflight must report only redacted probe metadata:
command availability, return code, byte counts, and boolean surface presence.
It must not persist stdout or stderr excerpts. Missing login, token, or
subscription signals classify as `account_or_billing_setup` with
`suggested_ttl_seconds: 300` and `demoted_to: proof_gated`.

Capacity-like provider signals classify as `unretryable_external_outage` with
`suggested_ttl_seconds: 1800` and `demoted_to: manual_only`. The frozen
capacity patterns are `capacity`, `exhausted`, `rate.limit`, `503`, and
`temporarily.unavailable`; `claude auth status` quota-like JSON is reduced
through the same capacity path without storing credential or provider-supplied payload
values.

### Session Capability Degradation During Dispatch

`resolve_dispatch_decision(..., repo=...)` consults
`active_degraded_executors(repo)` after live availability has been confirmed
for a candidate and before selecting it. A session-degraded executor is skipped
silently so a live fallback can run. If every otherwise viable live candidate
is session-degraded, dispatch returns `blocked_reason:
all_candidates_session_degraded` with a summary naming the action and no
credential or provider-supplied payload values.

`phase-loop run --reset-capability`, `phase-loop resume --reset-capability`,
and `phase-loop dry-run --reset-capability` clear only
`.phase-loop/executor-degradation.json` before dispatch setup. They do not
archive, rewrite, or reconcile `.phase-loop/state.json`,
`.phase-loop/events.jsonl`, or legacy `.codex/phase-loop/**`.

### Rotation

`phase-loop run`, `phase-loop resume`, and `phase-loop dry-run` accept
`--rotate-executors <csv>`, `--rotation-mode <phase|work_unit>`, and
`--rotation-on-policy-pin <skip|fallback-next>`. The rotation list uses executor
names from the frozen executor vocabulary, trims whitespace, deduplicates in
order, and fails closed with a non-human `contract_bug` blocker when the list is
empty or contains an invalid executor.

Rotation injects the current cursor executor as an operator-layer preferred executor
before `resolve_dispatch_decision(..., repo=...)`. It rotates only
executors; model and effort still come from the profile and Execution Policy
chain. Plan and roadmap Execution Policy pins remain higher precedence than
rotation. A policy pin launches with its pinned executor regardless of cursor
position.

`--rotation-mode phase` consumes rotation at phase launch boundaries.
`--rotation-mode work_unit` consumes rotation at work-unit launch starts. A
running phase or work unit keeps the executor selected at launch; rotation never
switches an in-flight unit. `--rotation-on-policy-pin=skip` is the default and
counts a policy pin as a consumed rotation turn. `fallback-next` preserves the
cursor until the next non-pinned phase or work unit consumes it.

The accepted mode literals are `phase` and `work_unit`. The accepted
policy-pin literals are `skip` and `fallback-next`.

Executor degradation remains the DISPATCH authority: candidates listed in
`.phase-loop/executor-degradation.json` are excluded by the existing
`active_degraded_executors(repo)` filter during final dispatch. Rotation does
not read provider-supplied payloads or reimplement degradation. New launch events with a
resolved dispatch decision stamp top-level `selected_executor`; old events
without that field reduce identically.

Default harness policy is explicit. Simple bounded scheduler-assigned lane
execution defaults to `executor=pi`. A Pi dispatch whose `--model` starts with
(ignoring case) `claude` or `anthropic/claude` makes Claude Code CLI the preferred
executor instead, unless a phase plan or roadmap policy names an executor.
A policy executor that `--executor` overrides does not count.
Dispatch constraints and executor degradation still apply, so another executor
can be selected or the dispatch can be blocked. A Claude model set only in a policy
does not move the dispatch off Pi. Record a reason when a policy keeps a Claude
model on Pi; the runtime does not enforce it. Codex and Gemini fallback routes are
CLI-based, reason-coded, and must not silently switch to API-key command
adapters. The Pi lane default applies to the record-only `serialized` scheduler
and to direct lane launches with lane placement enabled; concurrent lanes in
`phase-loop run` use the executor resolved for the phase.

## Skill Namespace Contract

Harness-local workflow skills follow the `<harness>-<workflow>` pattern frozen
in `docs/phase-loop/harness-skill-matrix.md`. The active harness families are
Codex, Claude Code, Gemini CLI, and OpenCode. Direct Codex, direct Gemini, and
direct OpenCode launcher routes remain compatibility-supported during this
roadmap. Claude Code execution defaults to the Channel route, which needs a session
id in `PHASE_LOOP_CHANNEL_SESSION_ID` or `PHASE_LOOP_CLAUDE_CHANNEL_SESSION_ID`;
without one the launch is blocked. `claude -p` is the opt-in `print` route. In CI there is no default: set
`PHASE_LOOP_CLAUDE_ROUTE`. `CI` counts as off when it is unset, empty, `0`,
`false` or `no`, ignoring case and surrounding spaces.

Pi Agent role-style skills are explicit exceptions: `phase-loop-supervisor`,
`phase-loop-repair`, and `phase-loop-closeout`. They are adapter roles, not a
fifth unnormalized harness workflow family.

Governed-pipeline `.pipeline/skills/**` is a downstream product/runtime
namespace outside dotfiles skill normalization. Dotfiles artifacts may mention
canonical workflow skill names as bridge vocabulary, but dotfiles must not
rewrite, rename, install, or validate governed-pipeline `.pipeline/skills/**`
as `<harness>-<workflow>` skills.

## Work-Unit Policy

WORKPOLICY freezes provider-neutral policy metadata for model and effort
selection. The policy does not schedule work itself; the runner schedules lanes
as described under Lane Scheduler.

The work-unit kind vocabulary is:

- `roadmap_build`
- `phase_plan`
- `lane_execute`
- `lane_review`
- `phase_reducer`
- `phase_verify`
- `repair`
- `closeout`

The normalized effort vocabulary is:

- `minimal`
- `low`
- `medium`
- `high`
- `xhigh`
- `max`

Unsupported provider policy must resolve to exactly one explicit behavior:

- `block`: fail closed when the selected provider cannot honor the requested
  work-unit, model, effort, or thinking policy.
- `fallback`: use a named fallback policy, executor, model alias, or effort
  mapping and record that fallback in launch metadata.
- `inherit_default`: use the provider or profile default only when that default
  inheritance is explicitly recorded.

For the Gemini executor, `fallback` and `inherit_default` replace a model only when it is an
unknown `phase-loop-*` name. Any other model name is kept, and one that `agy` cannot use fails.

Silent downgrade is forbidden. A requested effort such as `xhigh` must not
become `high` unless `fallback` or `inherit_default` was selected and recorded.

Provider capability normalization covers:

- Codex/OpenAI: accepts the normalized work-unit and effort metadata directly
  for `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`; at launch `max`
  becomes `xhigh`, the highest effort its CLI takes.
- Claude Code: maps normalized policy onto Claude effort controls; unsupported
  high-end distinctions such as `xhigh` require explicit fallback to `max`.
- Gemini: runs through the Antigravity CLI (`agy`) and defaults to
  `gemini-4-neon` for planning, review, execution and repair, rendered with the
  effort, for example `gemini-4-neon-high`. Effort is capped at `high`.
  `PHASE_LOOP_GEMINI_MODEL` replaces the default. The old aliases `pro` and `auto`
  are still accepted, but both select Gemini 3.1 Pro (High). Explicit phase-loop proof runs may still use
  run-local user-scope `modelConfigs.customAliases` for
  `phase-loop-plan-high`, `phase-loop-execute-medium`, and
  `phase-loop-review-high`; those aliases carry
  `thinkingConfig.thinkingLevel` and non-secret auth selector metadata. A
  project-local `.gemini/settings.json` beside the prompt workspace is not
  sufficient evidence for custom policy injection.
- Gemini API/OpenAI-compatible: remains metadata-only unless a future adapter
  phase explicitly owns and verifies an API path.
- Grok: accepts all normalized efforts; at launch `minimal` becomes `low` and
  `max` becomes `xhigh`, the highest effort its CLI takes.
- OpenCode: records normalized work-unit and effort metadata for adapter
  selection without changing current dispatch behavior.
- Pi Agent: consumes repo-local `phase-loop-pi/**` prompts, skills,
  extensions, and `pi-config/**` installation metadata through a context-file
  launch. `executor=pi` is bounded to simple scheduler-assigned lane work and
  never owns global scheduling, runtime ledger mutation, worktree allocation,
  or merge reduction.
- Manual handoff: non-default and selected only by operator, roadmap, or
  phase-plan policy.
- Generic command adapters: require explicit adapter inputs and fail closed
  when policy cannot be mapped.

## Automation Handoffs

This protocol is harness-neutral, not a blanket support claim. Operator-facing
docs must pair it with the current maturity matrix in
`docs/phase-loop/harness-capability-matrix.md` so shared artifact shapes are
not mistaken for proof that every executor is live-supported.

## Phase-Loop Closeout Schema (v1)

The canonical closeout schema (`phase_loop_closeout.v1`) is a nested object that describes the terminal state of a phase execution. It is emitted as a JSON object with these top-level fields:

- `schema`: Always `phase_loop_closeout.v1`.
- `phase`: The phase alias (e.g., `RUNNER`).
- `terminal_status`: The high-level phase outcome (`complete`, `blocked`, `failed_verification`, `human_required`, `stale_input`).
- `automation`: An object describing the next machine steps.
- `artifacts`: An object listing produced artifacts and plan metadata.
- `verification`: An object describing verification status and evidence.
- `blocker`: An object describing why a phase is blocked, if applicable.
- `source_bundle`: An object describing the pipeline source context. Standalone
  closeout keeps this object present with `pipeline_mode: standalone` and may
  omit Pipeline-only identity fields.
- `source_truth_impact`: An advisory object describing metadata-only
  source-truth impact hints for changed paths.
- `lane`: Optional scheduler-owned lane closeout metadata for work-unit
  launches, containing lane identity, wave identity, worktree identity,
  verification status, changed paths, and redacted evidence refs.
- `work_unit`: Optional work-unit metadata, present together with `lane`.
- `spec_delta_closeout`: Optional spec-delta decision record.
- `docs_freshness`, `docs_freshness_detail`, `consiliency_gates` and
  `consiliency_gates_detail`: Status and details of the docs-freshness and
  `.consiliency/` gate scans, present when the scan was run.
- `pipeline_execution_preflight`: Present only when the Pipeline preflight
  blocked the phase.

Native v1 JSON closeout must not include deprecated root-level v5 automation aliases
such as `status`, `next_skill`, `next_command`,
`verification_status`, `artifact`, or `artifact_state`. Those values belong
inside the nested `automation` object.
Terminal-summary extraction remains a legacy compatibility path for rendered
`automation:` blocks; it is not the native JSON fixture contract.

## Native Output Schema Enforcement

NATIVE added `CLOSEOUT_SCHEMA` in `phase_loop_runtime.models` as the temporary
structured-output contract before BAML became the single source of truth. The
schema now requires every field of `PhaseLoopCloseoutV1` as a key:
`terminal_status`, `verification_status`, `dirty_paths`, `produced_if_gates`,
`next_action`, `blocker_class`, `blocker_summary`, `human_required`,
`required_human_inputs`, `visual_evidence_path`,
`visual_evidence_non_black_pixels`, `visual_evidence_pixel_min`,
`visual_evidence_pixel_max`, `visual_evidence_opt_out`, and
`visual_render_declared`. Those declared optional in the BAML class may be
`null`. A closeout that claims `terminal_status=complete` must report at least one
`produced_if_gates` entry; the runtime checks this when it parses the closeout,
not the JSON schema.

Codex live launches that require a closeout (`execute`, `repair`, `review`)
write `CLOSEOUT_SCHEMA`, without the `executing` terminal status, to
`codex-output-schema.json` beside the run log (a temporary file when there is no
log), pass it as `--output-schema <path>`, and remove it after subprocess
completion; `LaunchSpec.cleanup_paths` stays empty for Codex. Claude `print`-route
live launches that require a closeout append `--json-schema <compact-json>`
with that schema minus its `$schema` declaration (ah#291: the Claude CLI's Ajv
rejects a draft-2020-12 `$schema` at arg-parse time; the constraint body is
byte-identical otherwise). The Claude Channel and Agent View routes get no schema
flag and no schema text in the prompt. Grok, Gemini, OpenCode, PI, command adapters, and manual paths
do not receive native CLI schema flags during NATIVE.

The NATIVE runner still accepts legacy rendered `automation:` blocks during the
compatibility window. Native JSON closeouts are normalized back into the shared
automation fields before reducer logic runs.

## BAML Closeout Schema

BAMLBASE moves the closeout-emission boundary to the declarative
`EmitPhaseCloseout` function in
`vendor/phase-loop-runtime/src/phase_loop_runtime/baml_src/emit_phase_closeout.baml`. The BAML source
defines `PhaseLoopCloseoutV1` with the same root fields as the NATIVE closeout
schema: `terminal_status`, `verification_status`, `dirty_paths`,
`produced_if_gates`, `next_action`, blocker metadata,
`required_human_inputs`, the `visual_evidence_*` fields, and
`visual_render_declared`.

`phase_loop_runtime.baml_modular.build_baml_request("EmitPhaseCloseout",
payload)` loads the vendored BAML source and returns the model-facing prompt
plus request metadata. Harness prompt injection consumes that rendered prompt
instead of duplicating the closeout field ceremony in each skill.

`phase_loop_runtime.baml_modular.parse_baml_response("EmitPhaseCloseout",
raw_text)` parses child closeout output through the BAML runtime and then
normalizes the typed value back into the runner's shared automation fields.
BAML validation errors are reported as repairable non-human `contract_bug`
blockers with non-secret summaries.

### BAML Prompt Template

`phase_loop_runtime.baml_modular.render_baml_prompt(prompt_template,
context_constants)` performs the repo-local prompt-template pass before BAML
loads source text. It supports `{{ name }}` and `{{ name | join(', ') }}` for
explicitly provided constants, without adding Jinja2 or changing BAML runtime
syntax.

Closeout prompts currently expose `allowed_terminal_statuses`,
`allowed_verification_statuses`, and `allowed_blocker_classes`. These values
render from `phase_loop_runtime.models.PHASE_STATUSES`,
`phase_loop_runtime.models.BLOCKER_CLASSES`, and the verification-status
allowlist so model-facing taxonomy text stays aligned with `models.py`. The
blocker-class rendering includes the compatibility `none` marker; closeout
payloads should still use `null` when no blocker is present.

BAML runtime expressions are written `${phase_alias}` and
`${ctx.output_format()}` and are not touched by this pass. `{{ ... }}` is only
for the constants above: a BAML source that still contains `{{` or `{%` after
rendering is rejected with `BamlValidationError`.
Unknown taxonomy constants are repairable `BamlValidationError` failures, not
silent downgrades to stale hard-coded prompt text.

### Closeout Evidence Audit

Roadmaps may opt in to the post-commit closeout evidence audit with
`closeout_evidence_audit: true` in roadmap frontmatter or in the first H2
metadata block. When enabled, commit closeout runs the audit after the closeout
commit lands and never amends that commit.

The audit compares parseable closeout claims such as `Added`, `Created`,
`Wrote`, and `Updated` backticked symbols to the closeout commit diff. Filename
basename matches, path-suffix matches, or identifier matches in the diff content
count as evidence. If evidence is missing, the closeout event is downgraded to
`blocked` with `blocker_class: closeout_evidence_drift` and the redacted
summary shape `<N> of <M> closeout claims have no matching files in the
closeout diff`.

The frozen blocker literal for this downgrade is `closeout_evidence_drift`.
Audit metadata may record only status and counts. Blocker summaries, metadata,
logs, and terminal summaries must not include raw commit bodies, raw diff bodies,
secret-bearing payloads, or unmatched symbol text.

### Closeout Hardening

`EmitPhaseCloseout` uses field-anchored enum lists for `terminal_status` and
`verification_status`, an explicit `dry_run` negative example, a
terminal-status decision tree, and field-pair invariants for
`terminal_status` plus `verification_status`. `dry_run` remains an event-level
execution mode and must not appear in a phase closeout payload.

Native closeout parsing first runs
`phase_loop_runtime.discovery.parse_closeout_payload_doc(text, *, kind)` over the
extracted JSON payload. Unknown `terminal_status`, `verification_status`, or
`blocker_class` literals soft-fail into `CloseoutParseError` diagnostics before
BAML schema parsing. The runner converts those diagnostics into non-human
`contract_bug` blockers whose summary names the invalid literal and field.

Operator remediation is deliberate: patch the executor prompt when the literal
is prompt drift, or amend the runner allowlist and reinstall the runtime when a
new literal is intentionally added. The runtime must not coerce unknown
closeout literals into nearby statuses.

## Schema-Flow Architecture

`vendor/phase-loop-runtime/src/phase_loop_runtime/baml_src/emit_phase_closeout.baml` is the canonical
closeout contract. `phase_loop_runtime.baml_modular.export_function_schema(
"EmitPhaseCloseout")` reads that BAML function, exports the `PhaseLoopCloseoutV1`
object shape, applies documented Codex/Claude JSON Schema dialect
normalization, and fails with `BamlValidationError` when the BAML function or
return class cannot be exported. Missing BAML schema export is a repairable
non-human `contract_bug`; the runtime must not silently downgrade to a duplicate
hand-written schema.
The canonical helper call is `export_function_schema("EmitPhaseCloseout")`.

`phase_loop_runtime.models.CLOSEOUT_SCHEMA` is a compatibility import path for
existing callers and is computed from
`export_function_schema("EmitPhaseCloseout")` at module import time. Codex
launches that require closeout write that schema to `--output-schema <path>`;
Claude launches pass that same canonical schema, minus its `$schema`
declaration, through `--json-schema <compact-json>` (ah#291 — constraints
unchanged; only the meta-schema declaration is dropped); only the `print` route does this. Gemini, Grok, OpenCode, and PI do not expose matching
native flags, so their closeout prompts embed deterministic schema-description
text from `inject_schema_description(prompt, schema)` with the canonical schema
hash and ordered fields.

All executor closeouts still pass through `parse_closeout_payload_doc(...)`,
`parse_baml_response("EmitPhaseCloseout", raw_text)`, and then through IF-Gate
Tier 1 validation.
The runner compares `produced_if_gates` with the active plan's declared
`Produces` / `Interfaces provided` gates, so native flags, prompt embedding,
BAML parse, and IF-gate cross-check all consume the same BAML-authored schema
flow.

### Strict Mode Transition

BAMLBASE ends the NATIVE compatibility window for native JSON closeouts.
Completed closeouts that omit `produced_if_gates`, report an empty gate list,
or otherwise violate `PhaseLoopCloseoutV1` are rejected before runner state can
advance. Legacy rendered `automation:` blocks remain a compatibility path only
for actions that do not emit native JSON closeouts. IF-Gate Tier 1 validation
continues to compare the typed `produced_if_gates` list with the active phase
plan's declared gates. When the plan declares no IF gate, a completed closeout
still needs a non-empty list: a short text entry is accepted as commentary.

## IF-Gate Tier 1 Validation

NATIVE adds `validate_produced_gates(plan_path, closeout_payload)` in
`phase_loop_runtime.closeout_validation`. It extracts the active phase plan's
declared IF gates from `Produces` and lane `Interfaces provided` declarations,
then compares them with closeout `produced_if_gates`.

During the NATIVE compatibility window, a completed legacy closeout with no
`produced_if_gates` field records a warning and remains compatible. A completed
closeout with `produced_if_gates: []`, missing expected gates, or unexpected
gates is blocked as repairable non-human `contract_bug` when the plan declares at
least one IF gate. A plan that declares none always passes. This is the Tier 1
scope check only; filesystem evidence verification remains out of scope.

#### Automation Object

Phase-loop aware skills and manual TUI runs must emit a machine-readable `automation` object with this exact field set:

```yaml
automation:
  status: <phase status literal>
  next_skill: <skill name or none>
  next_command: <command string or none>
  next_model_hint: <model profile key or none>
  next_effort_hint: <reasoning effort hint or none>
  human_required: <true|false>
  blocker_class: <frozen blocker class or none>
  blocker_summary: <short actionable summary or none>
  required_human_inputs: []
  verification_status: <not_run|passed|failed|blocked>
  artifact: <absolute artifact path or none>
  artifact_state: <staged|tracked|modified|unstaged|untracked|blocked|none>
```

Emit `artifact` as an absolute path. The closeout writer then stores a path inside
the repository as repo-relative and leaves a path outside it unchanged.

#### Artifacts Object

- `plan_path`: Path to the phase plan file.
- `plan_sha256`: SHA-256 of the phase plan file.
- `artifact_paths`: A map of logical names to paths for produced artifacts. A path
  inside the repository is repo-relative; a path outside it is left unchanged.
- `changed_paths`: A list of repository paths modified during the phase.
- `evidence_refs`: Metadata-only evidence references. Entries may include paths,
  labels, and hashes, but not raw transcripts, provider-supplied payloads, local
  environment values, credentials, or private evidence bytes.

#### Source Truth Impact Object

`source_truth_impact` is advisory metadata only. Impact hints are advisory:
governed-pipeline owns canonical refresh, replan, and block decisions.
Dotfiles must not update governed-pipeline canonical docs/specs, `.pipeline/**`,
Portal contracts, Greenfield authority files, raw-evidence, or legacy
`.codex/phase-loop/` state in response to these hints.

- `changed_path_boundaries`: A list of objects containing `path` and `category`.
  Category is one of `code`, `tests`, `docs`, `specs`,
  `active_canonical_spec`, `managed_root_mirror_spec`, `mirror_manifest`,
  `archive_manifest`, `archived_spec`, `unmanaged_spec`,
  `pipeline_sources`, `portal_contract_refs`, `greenfield_authority_refs`,
  or `unknown`. The broad `specs` category remains a compatibility literal,
  but standalone root `specs/**` paths classify as `unmanaged_spec` unless a
  validated source bundle marks them as managed mirror or archived material.
- `canonical_refresh_recommended`: Boolean advisory signal for source-truth
  sensitive changes.
- `canonical_refresh_reason_codes`: A list using `docs_source_truth_touched`,
  `specs_source_truth_touched`, `active_specs_touched`,
  `managed_mirror_specs_touched`, `mirror_manifests_touched`,
  `archive_manifests_touched`, `archived_specs_touched`,
  `unmanaged_specs_touched`, `adoption_contracts_touched`,
  `contract_refs_touched`, `pipeline_sources_touched`,
  `portal_contract_refs_touched`, or `greenfield_authority_refs_touched`.
- `redaction_posture`: One of `metadata_only` or
  `rejected_forbidden_metadata`.

Impact and evidence metadata exclude raw patch bodies, raw transcripts, secret-like values,
absolute private paths, provider-supplied payloads, credential-bearing payloads, local environment contents,
and private evidence bytes. Redaction violations make the closeout
malformed instead of preserving the forbidden content.

#### Verification Object

- `status`: One of the local verification status literals such as `passed`,
  `failed`, `blocked`, `not_run`, or `unknown`.
- `commands`: Optional command strings used as metadata-only proof of what was
  checked.
- `agent_reported_verification_status`: Additive metadata preserving the
  executor's self-reported verification value before runner evidence
  validation.
- `results`: Optional metadata-only validation records. Closeout acceptance of
  `passed` is authoritative only when backed by a valid IF-0-VC-1
  `verification.json` artifact whose sibling `verification.log` hash matches
  `log_sha256` and whose command, env-refresh, and suite exit codes are all
  zero.

By default, `PHASE_LOOP_VERIFY_ENFORCE=hard` behavior is active: missing,
malformed, nonzero, or tampered verification evidence blocks a passed closeout
with blocker class `verification_evidence_missing`. A missing artifact blocks only
when evidence is required: the runner recorded a phase-test context for the phase,
the phase is `RG`, or the plan names `IF-0-RG-1` or `--verification-log` or
declares `automation.suite_command`. Operators may set
`PHASE_LOOP_VERIFY_ENFORCE=warn` to preserve the reported closeout with structured
warning metadata, but only for a missing artifact or an evidence-integrity failure
on an attempt without a recorded phase-test context. A nonzero command,
env-refresh or suite exit always blocks. When the variable is unset, the execute
preflight and train re-verification use `warn` instead. Setting it applies to all
three, and `hard` then also blocks an execute launch when no
`automation.suite_command` can be resolved. Operational
evidence amendments must use
`verification_evidence.append_evidence_entry(doc_path, entry)`, which appends a
fresh entry with a runner timestamp and preserves prior document bytes. A
blocked operational gate may be re-verdicted only from a fresh entry of the
originally specified evidence kind.

#### DFPARSOAK Receipt Boundary

DFPARSOAK is the dotfiles substrate soak for the parallel bridge. A valid
DFPARSOAK receipt cites Greenfield `GFPARSOAK` and governed-pipeline
`GPPARSOAK` as metadata-only upstream receipts with phase alias, repo-relative
path, sha256 digest, produced interfaces, verification status, and redacted
evidence refs.

The local wave proof uses scheduler-owned git-worktree assignment metadata and
records Pi Agent default coverage, Claude Code CLI exception coverage, and
Codex/Gemini fallback coverage. Fallback or default inheritance must be
explicitly recorded; silent downgrade is invalid.

DFPARSOAK closeout evidence must remain redacted evidence handles or hashes. It
must preserve no sibling-repo mutation and must not contain raw logs, raw
transcripts, raw prompts, provider-supplied payloads, credentials, local environment contents, raw
diffs, ignored private paths, or host-only evidence paths.

#### Source Bundle Object

- `pipeline_mode`: One of `standalone`, `pipeline_optional`, or
  `pipeline_required`.
- `path`: Path to the source bundle JSON. Required for `pipeline_required`;
  optional or absent for standalone closeout.
- `sha256`: SHA-256 of the source bundle. Required for `pipeline_required`;
  optional or absent for standalone closeout.
- `phase_id`: The canonical pipeline phase ID. Required for
  `pipeline_required`; optional or absent for standalone closeout.
- `protected_sources`: Optional metadata-only protected-source echo. Entries
  may include `path`, `category`, `sha256`, and adoption-sensitive `role`, but
  must not include raw specification bodies, raw patch bodies, provider-supplied payloads, credentials,
  local environment contents, private evidence, or absolute private paths.

Pipeline-required execution must fail closed before child launch when the plan
or deterministic bridge output cannot supply matching `source_bundle.path`,
`source_bundle.sha256`, `source_bundle.phase_id`, `source_bundle.pipeline_mode`,
`phase`, `phase_alias`, `plan_path`, and `plan_sha256`. The resulting direct
closeout is still a typed `phase_loop_closeout.v1` blocker with metadata-only
diagnostics. Dotfiles reports the consumed identity; governed-pipeline remains
the canonical source authority.
- `pipeline_mode`: One of `standalone`, `pipeline_optional`, `pipeline_required`.

#### Lane Object

The optional `lane` object is present only when a closeout summarizes a
runner-assigned work unit. It records scheduler-owned metadata without making
dotfiles the scheduler, runtime ledger, worktree allocator, merge reducer, or
authority-digest owner:

- `lane_id`: Lane identity selected by the phase plan.
- `wave_id`: Wave identity assigned by the scheduler.
- `worktree_path`: Worktree identity assigned by the scheduler.
- `verification_status`: Work-unit verification result.
- `changed_paths`: Repository paths changed by the work unit.
- `evidence_refs`: Redacted evidence references such as artifact paths and
  digests; raw transcripts, credentials, private file contents, and provider
  tokens are not closeout fields.

When human-readable top-level handoff fields such as `artifact`,
`artifact_state`, `next_skill`, or `next_command` are also present, they must
agree with `automation.*` or the handoff is malformed.

The phase status vocabulary used by `automation.status` and reconciled state is
frozen to `PHASE_STATUSES`:

- `unplanned`
- `planned`
- `executing`
- `executed`
- `awaiting_phase_closeout`
- `complete`
- `blocked`
- `unknown`

`EVENT_STATUSES` is the event-ledger validation vocabulary. It includes all
`PHASE_STATUSES` plus the event-only status:

- `plan_skipped`

## Roadmap Validation

Roadmap-aware command-start paths run warning-only phase heading validation
after roadmap selection and before normal execution. The validator only
examines `### Phase ...` heading lines; it does not validate roadmap body
content, enforce a numbering convention, rewrite roadmap files, or change event
provenance semantics.

Each validation finding carries:

- `line_number`
- `raw_text`
- `reason`
- `suggested_fix`

Warnings are emitted to stderr using this operator-facing shape:

```text
phase-loop roadmap warning: line <line>: <reason>; raw heading: '<heading>'; suggested fix: <fix>
```

The validator reports loose phase-heading candidates that strict
`PHASE_HEADING_RE` would not include in phase hash lookup, duplicate phase
aliases, and aliases outside `[A-Z][A-Z0-9._-]*`. Commands must continue with
their existing return-code policy and stdout payloads. Common fixes are to use
`### Phase <number> - Title (ALIAS)`, keep aliases uppercase, and give each
phase a unique final parenthesized alias.

## Event Ledger Records

Durable loop events are append-only records stored in the active runtime ledger.
Shared event semantics include:

- `schema_version: 2`
- `roadmap_sha256`
- `phase_sha256`
- event status literals from `EVENT_STATUSES`
- blocker metadata when a blocker exists
- optional top-level `selected_executor` when dispatch or work-unit launch
  selected an executor
- on a work-unit launch event: top-level `selected_executor` when the runner selected
  an executor for it (optional: absent when the launch policy names none; older launch
  records carry it only in `work_unit.launch_metadata.policy`)
- governed runs cannot use the routed Pi executor until its routed provider is recorded
  (`Consiliency/agent-harness#2051`); no producer records it yet. Executors are compared
  case- and whitespace-insensitively (`PI` and ` pi ` are Pi). Every refusal happens before
  the refused attempt writes its launch artifacts, scratch, journal or work-unit state (a
  concurrent wave's lane worktrees, created while it prepares, are reclaimed). Refusal
  points:
  - **selection**: an explicit or resumed executor preference (checked before dispatch can
    fall back from it, so a degraded Pi is refused, not replaced), a rotated pick, an AUTOSEL
    default, the first dispatch (before any Claude-model flip), a re-dispatch, the effective
    execution-policy executor, the serialized scheduler's ready-wave lane executors
    (planned before the phase's own launch is built), a direct writer lane's executor or
    placement default, and an attempt's recorded executor on resume are refused with
    `governed_executor_unrecorded_provider` before the planning review, auth preflight,
    host request, launch spec, `launch.json`, work-unit state, journal, launch or TUI
    handoff;
  - **host preparation**: the executor a host integration accepts is checked before the
    request is built. A host that can name its executor without side effects (the shipped
    JEV Drill adapter's `preflight_executor`) has the selected executor, then the named
    one, accepted before the first-execution planning review; a host without a preflight
    is prepared, checked, then reviewed. A routed executor is refused as above; a governed
    host request that would substitute another native executor raises
    `HostOverrideViolation` instead, as a delegated request does for its broker-approved
    executor;
  - **JEV Drill re-check**: for a preflighting host, the executor its timed route
    preparation returns after the review is checked again before the request is built;
  - **builder output**: the spec a registered builder returns is pinned to the selected
    executor right after the builder runs, before launch artifacts or work-unit records.
    Pi is refused as above, and any other executor, or none, with
    `governed_executor_substituted`, so the ledger names the executor that launches. A
    governed build must return the frozen native `LaunchSpec` itself, so the pinned
    executor cannot change before dispatch. After the pin, any other representation
    (an opaque result or a `LaunchSpec` subclass) raises the builder contract error
    `GovernedLaunchSpecContractError`, which reaches the caller; a concurrent wave
    never turns it into a serial or whole-phase fallback.

  A governed concurrent wave prepares every lane spec, then pins the whole prepared set
  (after the last preparation, so no later preparation can change an accepted spec) before
  writing any lane's launch artifacts, scratch or journal entry. A refused lane therefore
  writes nothing for any lane and blocks the phase with no whole-phase fallback in that
  dispatch; the phase's own launch record, written when the phase was prepared, remains as
  diagnostic metadata only (no heartbeat, author evidence or resume target). A **phase**
  refusal records one blocked event naming the executor only in its metadata, and a run
  that only refused writes no handoff; a delegated child refused when its spec is built
  blocks the parent the same way, and one whose builder breaks the spec contract blocks it
  with a non-human `contract_bug`; either way the parent's own closeout blocker fields do
  not replace the child's blocker, and the parent (which ran) is the author; a standalone
  direct lane returns a typed refused placement; work-unit resume raises
  `GovernedExecutorRefused`. Host adapters are trusted harness code: the spec an adapter
  hands back to the launcher is not re-checked, and callback-time substitution detection
  is deferred to the adapter trust model (`Consiliency/agent-harness#2577`). The
  host-request, launch-spec, launch-artifact (for an executor-bearing spec), launcher
  (including the phase worker pool's threads), work-unit-launch (the raw policy value),
  lane-placement and lane-journal boundaries also refuse Pi inside a governed run. A Pi
  default is refused, never swapped for another executor. Use a native executor (codex,
  claude or gemini). Autonomous runs are unchanged
- the run mode a governed check uses: `run_loop`'s `run_mode` (the CLI's `--governed`),
  carried to its worker threads. The standalone direct-lane
  and work-unit resume APIs take an explicit `run_mode`; when it is omitted they use the
  enclosing run's mode, then `PHASE_LOOP_RUN_MODE`, then autonomous; an unknown explicit
  mode is an error
- after a serialized lane refusal, an operator retry of the blocked phase can take the
  existing whole-phase repair path on the phase's selected native executor; that
  repair's authorship goes through the ordinary governed closeout review
- on older Pi records reviewed in governed mode: a top-level `routed_provider` must be a
  valid route, and a `routed_provider_required` marker means a record is required; any
  `metadata.routed_provider` copy must equal the top-level value. A marked record
  without a valid provider, a malformed marker, or an invalid or conflicting record holds
  (`author_provider_unknown`); a later dispatch cannot clear it. An unmarked record with
  no provider is recorded as an author overlap instead of holding. When a producer ships,
  it must take the value from the trusted launcher's route record, never from executor
  output
- on OpenCode records reviewed in governed mode: OpenCode runs models of any vendor, so its
  author vendor is every vendor its recorded model names. A dispatch event records the
  model as the top-level `model` and as `metadata.launch.selected_model`; a work-unit
  launch records it as `launched_model` in its launch policy, taken from the built launch
  spec. A policy's `model` is the phase's selection and is not evidence. A missing model,
  or one that names no recognised vendor, holds (`author_provider_unknown`), and a later
  dispatch cannot clear it: a person reviews the work, commits it, and records the phase
  with `phase-loop reconcile --phase <alias> --verification-status passed`. OpenCode work
  units that the serialized scheduler or work-unit rotation records carry no launched
  model, so they hold
- on Gemini records reviewed in governed mode: the Gemini executor passes a model name that
  is not a Gemini name on unchanged, so the same rule reads its recorded model. No model,
  one of its short names (`auto`, `pro`, `flash`), or a registered policy alias of the
  runtime (`phase-loop-execute-medium`), is Gemini; a name of no recognised vendor holds
- a reviewer seat on OpenCode or Gemini is independent only when its model names a
  recognised vendor other than the authors'
- model provenance and executor metadata when available
- dispatch metadata when selection occurs: `selected_executor`, `source`,
  `selected_via`, `considered_executors`, `fallback_applied`,
  `blocked_reason`, and `blocked_summary`
- optional delegation metadata when a run proposes or launches nested work:
  request contract, approval or denial decision, budget metadata, and
  parent-child lineage pointing to child artifacts without copying prompt bodies
  or collapsing native Claude team activity into runner-visible child work

Manual/operator events must use the same contract surface as autonomous runs.
Legacy hashless records may remain visible for audit but must not drive future
autonomous execution.

## Hotfix Work Unit

`phase-loop hotfix --init-stub <path>` writes a minimal stub with `objective`
and `verification_command` fields and exits without creating a run directory.

`phase-loop hotfix --reason <text> --plan <stub-path>` is the sanctioned
emergency path for a single bounded change with no interface freeze. Anything
that changes interfaces, roadmap scope, or downstream work uses a roadmap
phase instead.

A hotfix execution creates `.phase-loop/runs/<ts>-hotfix-<slug>/`, records
launch metadata, runs dependency-manifest env refresh plus the stub command and
the effective suite command through IF-0-VC-1 verification evidence, validates
the artifact with the same RG gate semantics used for execute closeout, and
appends a closeout event containing `work_unit: hotfix`, the redacted reason,
the plan stub, `verification_artifact_path`, `verification_log_path`, and the
artifact validation summary. A hotfix closeout cannot report
`verification_status: passed` unless the validation accepts the evidence
artifact and sibling log.

## Closeout Event Emission

After a live child executor emits a valid native closeout, the runner appends an
executor-terminal `LoopEvent` before applying later runner-owned dirty-path or
closeout classification. The event is append-only evidence with:

- `action: executor.closeout`
- `status` equal to the executor closeout `terminal_status`
- current `roadmap_sha256` and `phase_sha256` from
  `event_provenance(roadmap, phase)`
- `metadata.executor_closeout_event.source_status`
- `metadata.executor_closeout_event.verification_status`
- `metadata.executor_closeout_event.produced_if_gates`
- `metadata.executor_closeout_event.dirty_paths`
- normalized child automation metadata under `metadata.child_automation`

Writers emit only the `executor.closeout` action for this executor-terminal
record. Legacy ledgers that contain `action: run` with a dict-valued
`metadata.executor_closeout_event` remain valid audit evidence; reducers
normalize that legacy shape to `executor.closeout` at read time for identity and
status processing without rewriting the on-disk event.

The executor-terminal event does not replace the later runner-classified event.
Reducer authority remains ledger-order based: the most recent terminal event
with valid provenance wins. A later runner-classified `blocked` event therefore
supersedes an earlier executor-terminal `complete`, while the earlier executor
event remains preserved for audit and recovery.

## Live Adapter Contract

The live-adapter readiness contract is frozen around these shared code surfaces:

- `LaunchRequest` carries adapter input selection: repo, roadmap, phase, plan,
  model, permission policy, injection metadata, dispatch policy, and optional
  delegation lineage. Mixed-run delegation keeps the resolved
  `DispatchDecision`, typed `DelegationRequest`, and `ParentChildRunMetadata`
  on the shared request object instead of reconstructing them later. TEAMGOV
  extends this request contract with `claude_execution_mode` literals
  `solo`, `subagent`, and `agent_team`, plus optional typed
  `claude_team_policy` and `phase_team_eligibility` metadata for governed
  Claude-native collaboration.
- `LaunchSpec` carries the reduced launch contract written to `launch.json`:
  the redacted command, availability, proof gate, promotion status, auth
  preflight mode, timeout posture, output-capture format, delivery literals
  `prompt_only`, `inline`, `stdin`, `context_file`, and `manual`, plus the
  `terminal-summary.json` artifact path contract. When an adapter needs
  executor-specific launch state such as permission posture, selected agent,
  provider-qualified model, or reasoning variant, that metadata must also stay
  in `LaunchSpec` and `launch.json` instead of being inferred later from raw
  output. The generic `command` adapter is frozen as an explicit
  `command_template` contract: it records `command_adapter_name`,
  `command_template`, `wrapped_cwd`, delivery mode, `context_path`, and
  `context_sha256`; it must fail closed when required placeholders or adapter
  inputs are missing. Governed Claude launch specs must also preserve the
  resolved `claude_execution_mode`, the typed `claude_team_policy`, and the
  evaluated `phase_team_eligibility` so unsafe native-team requests are
  rejected before launch and safe governed launches record their policy even
  when public task-list CLI flags remain unavailable.
- `LaunchResult` carries the observed child result and the same reduced
  availability metadata back into events and monitors.
- `ExecutorCapabilityRecord` is the frozen registry surface for per-executor
  live readiness, proof-gate status, promotion requirements, permission
  posture, auth-preflight probe mode, timeout policy, output capture, and
  terminal-summary reduction expectations. The registry vocabulary is frozen to
  `promotion_status` literals `live`, `proof_gated`, and `manual_only`; shared
  failure literals `adapter_failure` and `phase_failure`; and blocker posture
  literals `human_required` and `repairable_non_human`.

Later adapter phases may fill in executor-specific command vectors and
disposable proof artifacts, but they must not move these shared fields into ad
hoc dicts or harness-specific markdown.

Shared failure reduction rules are also frozen here:

- `adapter_failure` covers launch, output-capture, automation-closeout,
  terminal-summary, stale-handoff, and other executor-path failures where the
  selected harness could not satisfy the shared contract for the requested
  phase.
- `phase_failure` covers requested work that ran inside the shared contract but
  still failed because the product change, test result, or verification outcome
  was genuinely unsuccessful.
- `human_required` blockers require a true operator action such as account,
  billing, secret, admin, destructive-operation, or product-decision input.
- `repairable_non_human` blockers are runner or adapter failures that should
  route back through repair or planning instead of being described as success.

## Launch Artifacts

Observed launches reduce into these shared artifacts:

- `launch.json` records the launch request/spec metadata, redacted command,
  availability, proof gate, promotion requirements, auth-preflight posture,
  output capture, delivery metadata, `context_path`, `context_sha256`,
  `expected_skill_pack`, `skill_bundle_sha256`, `fallback_mode`, and artifact
  paths without persisting raw prompt or skill-body content. Mixed-run launch
  records must also preserve `dispatch_decision`, `delegation_request`,
  `delegation_decision`, and `parent_child` lineage metadata when present.
  Governed Claude launch metadata must additionally preserve
  `claude_execution_mode`, `claude_team_policy`, and
  `phase_team_eligibility`.
- `phase-loop` is the neutral operator alias for the same runner implementation
  as `codex-phase-loop`; documentation and bootstrap may expose both names, but
  they must point to the same runtime contract.
- Live Claude launches must also reduce the non-interactive `claude -p`
  response back into the shared `automation:` contract. Missing or malformed
  closeout is a repairable non-human blocker, not silent success. TEAMGOV keeps
  team creation, task creation, task list, and direct teammate messaging
  denied by default outside governed native-team mode, and native-team policy
  metadata must stay distinct from runner-brokered delegation lineage.
- Live Gemini launches use the Antigravity CLI: `agy --model <model>
  --add-dir <repo> --add-dir <context-dir> -p <prompt>`, with a minimal prompt that
  points at the `context.md` copy in the Gemini workspace mirror, `<context-dir>`. Actions other than `review`
  add `--dangerously-skip-permissions`; `review` runs on a staged copy of the
  repo. The closeout is requested in the prompt and parsed from plain-text output
  into the shared `automation:` contract. Installed-skill conflicts stay
  warning-only when repo-sourced injected context succeeded.
- Live OpenCode launches must use `opencode run` with explicit `--dir`,
  `--agent`, `--model`, `--format json`, and the shared `context.md` artifact.
  If the selected OpenCode agent posture would otherwise remain permissive, the
  runner must record that posture explicitly and refuse the launch unless an
  operator or runner policy intentionally opts in. OpenCode `json` output and
  closeout-bearing default output must both reduce back into the shared
  `automation:` contract, and installed-skill conflicts remain warning-only
  when repo-sourced injected context succeeded.
- `.phase-loop/runs/<run-id>/context.md` is the frozen run-local context
  artifact path when the selected delivery mode requires a file. It must live
  beside `launch.json` and contain the same repo-sourced workflow bundle the
  adapter receives: workflow command, action-specific instructions, injected
  skill bodies, delegation guidance when present, and closeout requirements.
  Context-file adapters carry an injected skill's linked `references/` files
  beside the context delivered to the adapter under `skills/<skill>/references/`;
  Gemini uses its workspace mirror. The files use the bytes captured with the
  bundle digest, and the skill's body says where they are.
- `terminal-summary.json` records the shared child-exit reduction used by
  closeout, repair, and monitor flows.

Adapters may add transport-specific metadata under additional keys, but the
artifact filenames and their shared contract roles stay frozen.

## Operator Maturity Boundaries

The shared protocol freezes artifact shapes, reentry semantics, delegation
metadata, and closeout reduction across supported harnesses. It does not by
itself promote an executor to live-supported status. Live support, experimental
status, or manual-only posture must come from the current roadmap closeout and
capability matrix, while this document stays limited to the common artifact and
monitoring contract.

Operator-facing maturity labels remain distinct from registry promotion
statuses. Launch metadata and handoffs spell them with underscores
(`live_supported`, `proof_blocked`, `manual_only`):

- `live-supported` means the current roadmap closeout and disposable proof
  support autonomous use of that executor.
- `proof-blocked` means the executor can still expose launch metadata or manual
  reentry surfaces, but the latest shared disposable proof did not satisfy the
  autonomous contract.
- `experimental` means the executor contract is intentionally narrower than the
  first-class live adapters.
- `manual-only` means manual import or operator reentry is supported without a
  current autonomous live-support claim.

## Terminal Summary

`build_terminal_summary(...)` must always emit these fields. It may also add
`metric_id`, `produced_if_gates`, `extraction_failure`, `evidence_refs`,
`work_unit`, `verification_commands`, `latest_verification_unit`,
`phase_loop_closeout` and run-scratch cleanup fields when they apply:

- `terminal_status`
- `terminal_blocker`
- `verification_status`
- `next_action`
- `dirty_paths`
- `phase_owned_dirty`
- `phase_owned_dirty_paths`
- `previous_phase_owned_paths`
- `unowned_dirty_paths`
- `pre_existing_dirty_paths`
- `artifact_paths`

These fields are the shared child-exit reduction contract. Adapters may add
transport-specific metadata elsewhere, but they must not rename or omit these
summary fields.

The following visual-avatar-evidence fields (FAV, agent-harness#91) are OPTIONAL — they
are emitted only when the native closeout carried them (an avatar/browser-media
phase that attached runner-owned visual evidence or a typed opt-out). Ordinary
phases omit them entirely, but when present they are part of the reduction
contract the closeout validator inspects, so they must not be silently dropped:

- `visual_evidence_path`
- `visual_evidence_observed`
- `visual_evidence_opt_out`

`visual_render_declared` (FAV, agent-harness#272) is likewise OPTIONAL and emitted
only when carried by the native closeout. It is the DECLARED signal: the
visual-evidence gate's BLOCK decision reads this bool (plus evidence
validity once declared) and NOTHING else -- an owned avatar/browser-media
surface or an explicit visible-render claim in the plan text never blocks on
their own; they only raise a non-blocking `visual_render_undeclared_surface`
advisory when the phase never declared.

## Monitor Payloads

`build_notification_payload(...)` must emit exactly these top-level fields:

- `timestamp`
- `repo`
- `roadmap`
- `event_kind`
- `monitor_status`
- `current_phase`
- `current_status`
- `human_required`
- `blocker_class`
- `blocker_summary`
- `required_human_inputs`
- `latest_heartbeat`
- `terminal_summary`
- `state_path`
- `event_path`
- `tui_handoff_path`
- `run_log_path`
- `recommended_action`
- `not_run_ratio`
- `not_run_count`
- `sample_size`
- `threshold`

This payload is the normalized machine callback surface for monitors,
notification commands, and external supervisors.

## Human-Required Blockers

The blocker taxonomy is frozen to these literals:

- `missing_secret`
- `account_or_billing_setup`
- `admin_approval`
- `destructive_operation`
- `ambiguous_roadmap_selection`
- `product_decision_missing`
- `dirty_worktree_conflict`
- `branch_sync_conflict`
- `sandbox_command_restriction`
- `upstream_phase_unmet`
- `contract_bug`
- `gold_record_amendment`
- `stalled_child_observation`
- `repeated_verification_failure`
- `unretryable_external_outage`
- `stuck_loop`
- `merge_conflict`
- `operator_override_missing_reason`
- `concurrent_dispatch`
- `review_gate_block`
- `docs_freshness_stale`
- `consiliency_gate_blocked`
- `closeout_evidence_drift`
- `closeout_scope_violation`
- `verification_evidence_missing`

`consiliency_gate_blocked` is the non-human blocker raised by the CS-0.6
`.consiliency/` L0 gates (presence, local-integrity, layout-validity,
version-skew, git-discipline, spec-conformance) when the opt-in
`PHASE_LOOP_CONSILIENCY_GATES=hard` control is set and at least one gate has a
blocking finding. Under `hard`, every presence or layout-validity finding blocks;
a local-integrity, git-discipline or spec-conformance finding blocks when its
posture in the contract registry resolves to `enforce`. The default is `warn`
(`PHASE_LOOP_CONSILIENCY_GATES` unset or `warn`): findings are recorded in the
closeout's `consiliency_gates`/`consiliency_gates_detail` fields but never
block. A repo with no `.consiliency/manifest.json` is a pure no-op (`skipped`) --
the gates only ever act on repos that have opted in. The version-skew gate
never escalates past `warn` regardless of this control (the version-skew
protocol pins Phase 0 severity to `warn`). It never sets `human_required` —
the fix is to resolve the named finding (author the missing doc, repair the
manifest, etc.) or drop back to `warn`/`off`.

`docs_freshness_stale` is the non-human blocker raised by the docs-freshness
closeout gate (agent-harness#18) when a **release/package phase** closes `complete`
while a public-doc surface (top-level/package `README.md`, `CHANGELOG`,
release-notes) still carries an unambiguous stale placeholder
(`recovery commit pending`, `TBD`, …). Unlike the `PHASE_LOOP_REVIEW` review
gates, it is a hard gate governed by its own `PHASE_LOOP_DOCS_FRESHNESS` control
(`hard` default | `warn` | `off`) and so blocks independent of
`PHASE_LOOP_REVIEW`; it is **inert for non-release phases** (status `skipped`).
The closeout payload always carries `docs_freshness: passed|skipped|blocked`
plus a `docs_freshness_detail` evidence record, so a clean worktree alone cannot
imply public docs are current. It never sets `human_required` — the fix is to
refresh the named doc surface (or add a `<!-- freshness-ok -->` marker for a
legitimate use of an otherwise-suspicious token).

`review_gate_block` is the non-human blocker raised by a pluggable closeout
review validator (doc-delta, verification-evidence, visual-evidence, …) when
the `PHASE_LOOP_REVIEW` control is dialed to `block`. Review gates default to
`PHASE_LOOP_REVIEW=warn` (record a finding to the closeout and continue — the
autonomous loop is never stalled), so this blocker appears only under explicit
opt-in. It never sets `human_required`; the finding's `code`/`reason` name an
agent-recoverable fix (update docs, attach a verification log or screenshot, or
record a justified opt-out).

`stuck_loop` fires when a phase has been ping-ponging in
`(action=run, status=executing)` past the runner's iteration cap
(default 5) or time ceiling (default 30 minutes) without converging to
`complete` or `blocked`. The blocker's `metadata.stuck_loop` payload
includes the `trigger` (iteration_cap or time_ceiling), iteration
count, elapsed minutes, and first/latest executing-event timestamps.
Resolve by either `phase-loop reopen --phase <ALIAS> --reason "..."`
(if work isn't actually done and a re-plan is needed) or
`phase-loop reconcile --phase <ALIAS> ...` (if the work is complete
but the executor failed to report it).

Before setting `human_required=true`, the runner or skill must record safe,
redacted access or environment probes when access is part of the blocker.

When live launch remains blocked behind metadata-only auth or subscription
checks, the default blocker reduction is `account_or_billing_setup` unless a
different frozen blocker literal is explicitly justified by the observed probe
result.

## Lane IR Plan Parser Contract

Execution-ready phase plans may be reduced into `PhasePlanIR` without launching
lane work. The IR is parser-only and records:

- `PhasePlanIR` metadata, attached `ExecutionPolicyDocument`, dispatch hints,
  lane records, dependency edges, and typed diagnostics
- `PhasePlanLane` identity, display name, owned files, read-only status,
  `depends_on`, `blocks`, provided interfaces, consumed interfaces, task
  buckets, verification commands, `parallel_safe`, reducer kind, and
  lane-specific execution policy
- `LaneDependency` edges from producer or prerequisite lanes to dependent lanes
- `LaneTaskSet` buckets for `test`, `impl`, `verify`, and `other`
- `LaneIRDiagnostic` with `kind`, `message`, optional `lane_id`,
  `human_required=false`, and `blocker_class=contract_bug`

The frozen diagnostic kinds are `cycle`, `overlapping_write_ownership`,
`unsafe_concurrent_lane`, `stale_worktree_assignment`, `active_work_unit`,
`human_required_blocked_work_unit`, `missing_producer_dependency`, `missing_owned_files`,
`malformed_owned_files`, `malformed_dependencies`,
`unsupported_lane_policy`, and `missing_lane_sections`.

The frozen reducer kinds are `none`, `acceptance_reducer`,
`compatibility_reducer`, `verification_reducer`, and `summary_reducer`.

Malformed lane IR is a repairable non-human blocker. The parser fails closed
for dependency cycles, overlapping write ownership, missing producer
dependencies, malformed or missing owned-file lines, malformed dependencies,
and unsupported lane policy literals. Existing `phase_loop_plan_version: 1`
frontmatter remains unchanged. The LANEIR contract does not add scheduler mode,
worktree fanout, runner-owned lane launches, reducer launches, or any change to
coarse phase execution defaults.

## Work-Unit Lifecycle

UNITRUN adds runner-owned work-unit records behind explicit work-unit mode while
leaving coarse phase execution intact. A work-unit identity is frozen as
`<phase>.<kind>.<lane-or-reducer-id>.<attempt>` and is represented by typed
fields on `WorkUnitIdentity`: `phase`, `kind`, `lane_id`, `attempt`, and
`work_unit_id`.

The frozen work-unit statuses are `planned`, `pending`, `running`, `complete`,
`blocked`, `skipped`, `superseded`, and `awaiting-closeout`. They are a separate
vocabulary from the phase statuses, although `planned`, `complete` and `blocked`
appear in both.

The state snapshot may include `work_units` and `latest_work_unit`. Each
`WorkUnitState` records identity, status, parent phase event, policy, artifact
paths, `heartbeat_path`, `terminal_summary_path`, retry lineage, blocker
metadata, and timestamps. Malformed work-unit state records are ignored by the
work-unit loader rather than breaking legacy phase-level state reads.

The event ledger may include `event_kind: work_unit` entries. A
`WorkUnitEventMetadata` record stores launch metadata, heartbeat path, terminal
summary path, closeout summary, retry lineage, blocker metadata, and the current
work-unit status. These records coexist with phase-level `LoopEvent` entries and
must not cause older phase-level reconciliation to treat work-unit statuses as
phase statuses.

The shared `automation:` closeout contract remains valid at phase level.
Work-unit closeout adds optional work-unit fields through `WorkUnitCloseout` and
optional `terminal-summary.work_unit` data without changing the required frozen
terminal summary fields. A lane work-unit closeout may record `lane_id`,
`wave_id`, `worktree_path`, `verification_status`, `changed_paths`, and
redacted `evidence_refs`; it must not store raw transcripts, credential
payloads, private source bytes, or provider tokens. Work-unit metrics may
include `work_unit_metric.v1.work_unit_id`, `work_unit_metric.v1.lane_id`, and
`work_unit_metric.v1.wave_id`.

Resume semantics are work-unit granular: completed units are skipped,
non-human blocked or stale running units may be retried with a new attempt,
stale attempts are marked `superseded`, and human-required blocked units remain
blocked until operator action resolves them. UNITRUN does not schedule
dependency waves or isolated worktrees; WAVESCHED owns that later behavior.

## Lane Scheduler

WAVESCHED adds runner-owned lane scheduling behind an explicit scheduler gate.
Lane scheduler modes are `off`, `serialized`, and `concurrent`. `concurrent` is
the default, with a ceiling of four lanes. It may select multiple ready lanes only
when writer ownership is disjoint and each writer has a `git_worktree`
assignment. `off` (`--lane-scheduler off` or `PHASE_LOOP_LANE_SCHEDULER=off`)
preserves coarse phase execution, and so does `--max-parallel-lanes 1`.
`serialized` selects one ready lane on the main worktree and only records its
work unit; it does not launch a child, so use `off` for serial execution.

`LaneWave` records `wave_id`, ordered `lane_ids`, scheduler `mode`, and
optional `LaneWorktreeAssignment` records. `LaneWaveDecision` records status
`ready`, `blocked`, or `empty`, plus pending, completed, blocked lane IDs, and
typed diagnostics. `LaneWorktreeAssignment` records `lane_id`,
`worktree_path`, `isolation_mode`, optional branch, and optional `base_sha`.
Worktree isolation modes are `main_worktree` and `git_worktree`.

The scheduler-owned assignment field list accepted by dotfiles is: lane id
(`lane_id`), wave id (`wave_id`), worktree path (`worktree_path`), base SHA
(`base_sha`), isolation mode (`isolation_mode`), owned files (`owned_files`),
read-only refs (`read_only_refs`), harness route (`harness_route`), model
(`model`), effort (`effort`), and fallback reason (`fallback_reason`).
Governed Pipeline owns scheduling, runtime ledger, worktree assignment, and
merge reduction. Greenfield owns deterministic authority contracts, authority
refs, and authority digests. Dotfiles consumes governed-pipeline assignments
and Greenfield authority refs as inputs and must not promote those inputs into
dotfiles-owned runtime authority.

Worktree placement uses the first match: `WORKTREE_ROOT` when set;
`~/workspace/worktrees` on a team host (`/etc/consiliency/team-host` exists);
`/mnt/workspace/worktrees` when `/mnt/workspace` exists; otherwise the repo's
parent directory. The directory name is `<project>-<branch>-<lane-id>`. The runner must halt between lane launches when a stop file is
present and must not rewrite in-flight heartbeat, terminal-summary, metric, or
closeout artifacts.

Concurrent scheduling is available only for scheduler-approved
`parallel_safe` non-reducer writer waves with disjoint writable ownership and
isolated `git_worktree` assignments. Serialized scheduling and coarse phase
execution remain compatibility paths and do not require scheduler-owned
worktree assignments. Unsafe concurrent selection must fail closed with typed
diagnostics for overlapping owned files, missing worktree assignment, stale
base SHA, active work unit, human-required blocked work unit,
reducer-in-wave, stop-file interruption, and malformed closeout.

Dirty-path reduction uses `DirtyPathClassification` with classifications
`pre_existing`, `lane_owned`, `peer_owned`, `reducer_owned`, and `unowned`.

Ignored, private, raw-data, credential, and evidence-source files are
read-protected by default. Child executors may read those paths only when the
run-local context, phase plan, or Pipeline source bundle explicitly allowlists
the exact path or glob as a read input. Owned output paths do not imply
permission to read ignored or private source inputs, and old memory or prior
phase behavior is not an allowlist.

Before any phase or work-unit closeout claims success, the child executor must
audit `git status --short` against the active owned-file contract. Dirty paths
must be classified as phase/lane-owned, planning/control, pre-existing
unrelated, or unowned. Ignored phase-owned outputs may be preserved only when
the plan/source bundle includes an explicit allowlist or staging policy;
otherwise the executor must report a repairable `dirty_worktree_conflict`.

File-rename pairs in the dirty tree — both the `R src -> dst` form that git
emits when both sides are staged, and the unpaired `D src` + `?? dst` form
that arises when an executor performs a filesystem-only `mv` — are detected by
exact blob-hash equality between the deleted HEAD blob and the staged or
untracked working-tree file. When the destination is phase-owned, the source path is
added to `phase_owned_dirty_paths` automatically so a "sensible refactor
instinct" move does not fire as `unowned_dirty_paths`. Detection is exact,
not similarity-based: a move that also rewrites content is not paired, and
must be declared in the plan's owned-file contract explicitly. If one side of
such a move is outside the plan, the closeout commits nothing and asks a person.
The runner reads the names from `git status -z`, so spaces, quotes, line breaks
and letters outside ASCII are part of a name. A name that is not valid UTF-8
keeps Git's escaped spelling and cannot be committed by the closeout.

## Parallel Plan Safety

Planning turns that run concurrently for the same roadmap may leave sibling
phase plan documents in the worktree. A dirty path is expected sibling planning
dirt only when it is a repo-relative `plans/phase-plan-<roadmap-version>-<alias>.md`
artifact, `<alias>` exists in the selected roadmap, `<alias>` is not the current
phase, and `<roadmap-version>` matches the selected roadmap filename.

Runner dirty-path classification must report those paths as
`expected_sibling_dirty_paths` with `expected_sibling_dirty: true`, and must not
also include them in `unowned_dirty_paths` or let them cause a
`dirty_worktree_conflict`. Current-phase plan docs, foreign roadmap versions,
alternate directories, absolute paths, path traversal, and non-plan dirt remain
governed by the ordinary owned-file and control-path rules.

## Harness Lane Workflows

HARNESSLANE adds a runner-owned lane assignment payload for harness-specific
work units while preserving the coarse phase execution path. The frozen payload
is `HarnessLaneAssignment` with `schema=harness_lane_assignment.v1` semantics:

- `phase`
- `lane_id`
- `work_unit_kind`
- `prompt_kind`
- `wave_id`
- `owned_files`
- `read_only_refs`
- `consumed_interfaces`
- `depends_on`
- `execution_policy`
- `worktree_assignment`
- `harness_route`
- `model`
- `effort`
- `fallback_reason`
- `closeout_schema_required`
- `reducer_kind`
- `metadata`

The frozen `HarnessWorkUnitPromptKind` literals are `implementation`, `review`,
`reducer`, `verify`, and `closeout`. Implementation prompts can edit only the
assigned `owned_files`. Review prompts must not make production edits. Reducer
prompts may summarize producer results and closeout state, but must not claim
producer write ownership.

`build_lane_prompt_bundle`, `render_harness_lane_context`,
`render_harness_review_context`, and `render_harness_reducer_context` render a
single selected work unit for Codex, Claude, Gemini, OpenCode, or command
adapters. Each bundle carries the selected lane id, owned files, consumed
interfaces, work-unit kind, execution-policy summary, worktree assignment
metadata, and the required shared `automation:` closeout fields. These bundles
do not grant whole-phase implementation authority.

`LaunchSpec.harness_lane_assignment` and `launch.json.harness_lane_assignment`
freeze lane metadata for live launches. `launch.json.lane_id` and
`launch.json.work_unit_kind` are convenience copies for metrics and terminal
summaries. Claude `subagent` and `agent_team` launches remain gated by
team-safe lane policy, runner work-unit state, delegation broker depth/fanout
limits, and owned-file boundaries. Gemini lane launches default to the model id
`gemini-4-neon`, rendered with the effort for `agy` (for example
`gemini-4-neon-high`); explicit run-local aliases such as
`phase-loop-execute-medium` and `phase-loop-review-high` remain opt-in proof
surfaces and fail closed through the unsupported-policy diagnostic path when
misspelled. OpenCode lane launches record explicit `opencode run`,
`--dir`, `--agent`, provider-qualified `--model`, optional `--variant`,
`--format json`, and permission posture metadata. Command adapter lane launches
require an explicit template that includes `{context_file}`.

## Closeout Modes

Closeout policy is frozen to:

- `manual`
- `commit`
- `push`

The CLI default is `push` for `run`, `resume` and `dry-run`, and `manual` for
other commands such as `execute`. `--no-push` selects `manual`, and an explicit
`--closeout-mode` wins over both. `dry-run` only previews the closeout: it never
commits or pushes, whatever the mode. A push goes to `PHASE_LOOP_TARGET_PUSH_REF`
when that is set, otherwise to the branch's upstream. The closeout records
`push_refused` when its own check refuses the push, for example because there is
no target or the local remote-tracking ref shows the branch behind its upstream.
It does not fetch first. If `git push`
itself fails, the commit stays local and the closeout records `push_refused`
with the reason `push_failed`, the commit and Git's exit code. What Git printed
is not recorded, because it can name a URL with a login. The phase is then
`blocked` for a person, not complete. After the person has fetched and
integrated the remote branch, the next run in `push` mode does not commit again:
it pushes the branch and completes the phase (a phase whose plan was closed out
becomes `planned`). When the governed closeout gate pinned the pushed commit, the
runner pushes only that commit, so the person pushes a merge of it by hand and
the next run records it. The runner recognizes the commit itself or a copy with
the same patch, and for a pinned commit only the commit itself. When another
commit replaces it, for example after a rebase, an amended message or a squash,
the phase can stay blocked until a person has verified and pushed the new commit
and recorded it with
`phase-loop reconcile --phase <alias> --closeout-commit <sha> --verification-status passed`.
If the phase has stopped for another reason since the failed push, that stop counts
and the next run does not push. If the phase then runs again in `push` mode and ends
`complete` without a new commit, the runner pushes the earlier commit, or stops as
above. It also stops if that push would send other local commits that came after the
earlier one. It pushes nothing if the branch no longer has the earlier commit, a
branch of the remote already has it, or a newer closeout of the phase has made or
pushed a commit.

`manual` preserves verified phase-owned dirty output without mutating git
state. `commit` may preserve only trusted phase-owned dirty paths in a local
commit. `push` may build on that local commit only when branch/base topology is
safe and explicit.

## Roadmap Amendments

Execution discoveries that change downstream scope must amend the nearest
downstream roadmap phase that is not already executing. After the amendment:

- reconcile against the amended roadmap before selecting the next phase
- treat older downstream phase plans or handoffs as stale when their roadmap
  metadata no longer matches
- regenerate any affected downstream phase plan through the planner before
  execution resumes
- preserve prior ledger records for audit, but let later trusted events on the
  amended roadmap suppress stale mismatch noise

## Delegation Broker

Cross-harness delegation remains runner-owned. Child runs may recommend nested
work only through a typed delegation request contract. The frozen request shape
includes:

- `request_id`
- `product_action`
- `target_executor`
- `reason`
- `owned_files`
- `expected_output`
- `priority`
- optional `review_context`
- optional `repair_context`
- metadata-only `budget`: without at least one of `max_tokens`, `max_seconds`,
  `max_cost_usd` or `notes` the request is denied (`missing_budget_metadata`)

Delegation approval is validated in this order:

1. active-loop mode
2. ownership boundaries
3. depth limit
4. fanout limit
5. budget metadata
6. dispatch policy

Denied requests must produce a typed non-human blocked outcome with a clear
reason code and summary. Approved requests must reuse the normal runner launch
path so launch artifacts record request metadata, resolved executor, observed
launch path, and parent-child linkage without changing the frozen top-level
monitor payload fields.

Claude-native subagents and agent teams do not implicitly create runner child
runs. They become runner-visible child work only after a typed delegation
request is emitted and approved through this broker contract.

Delegated cross-harness child work is frozen to `execute`, `repair`, and
`review`, and approved child executors are limited to `codex` and `claude`.
Native Claude team tasks stay internal unless they externalize through the same
typed `DelegationRequest` broker path.
Top-level executor switching remains an operator or runner decision, not a
native-team side effect: choose the top-level harness through normal dispatch
selection or `--executor`, then require typed broker approval before any child
work crosses harness boundaries.

The shared mixed-run lineage surface includes:

- `DispatchDecision.selected_via`
- `DispatchDecision.considered_executors`
- typed delegation denial `reason_code`
- `ParentChildRunMetadata.parent_executor`
- `ParentChildRunMetadata.child_executor`
- `ParentChildRunMetadata.child_artifact_root`
- `ParentChildRunMetadata.child_worktree_root`
- `ParentChildRunMetadata.child_closeout_result`

## Manual Advancement and Import

Manual TUI runs remain valid when they emit the same shared artifact contract
as automated runs. Shared manual rules:

- append a `manual` source event when phase-loop state already exists
- keep `automation.*` aligned with the human-readable handoff
- use `manual_repair` with `clears_blocker=true` only when a repair actually
  clears the recorded blocker
- autonomous child executors should not edit `.phase-loop/` or claim durable
  ledger mutation unless the injected launch explicitly permits and confirms
  it; the parent runner owns blocker clearing and closeout reconciliation from
  valid shared automation closeouts
- when a manual run amended the roadmap downstream, compute
  `roadmap_sha256` and `phase_sha256` from the amended roadmap for the current
  phase being closed instead of reusing stale plan hashes
- installed bridge skills are recommended for manual takeover and TUI reentry,
  but repo-injected workflow bundles remain the autonomous source of truth for
  child launches

## Runtime Path

For this roadmap family, `.phase-loop/` is the canonical durable runtime path
for state, ledger, handoff, and observed-run artifacts. Existing
`.codex/phase-loop/` artifacts remain a legacy read fallback so active repos are
not stranded during migration. New writes use `.phase-loop/`.
Legacy `.codex/phase-loop/` is never a new write target for closeout,
delegation, source-bundle, or runner evidence artifacts.

`phase-loop init [--repo <path>] [--dry-run]` initializes the repo-local
handoff storage expected by workflow skills. It idempotently adds
`/.dev-skills/` to the target repo `.gitignore` without duplication and creates
`.dev-skills/handoffs/` unless `--dry-run` is set.

## Runtime Boundary

The phase-loop runtime is the `phase-loop-runtime` package in the
`Consiliency/agent-harness` repository. It provides a stable CLI and Python API
boundary for external tools and repositories.
The authoritative boundary document is `runtime-boundary.md` in
`phase-loop-runtime/src/phase_loop_runtime/_contract_docs/phase-loop/`.
The dotfiles-era substrate path inventory is `harness-substrate-manifest.md` in
the same directory; it is intentionally separate from this schema contract.

Key boundary properties:
- The primary CLI entrypoint is `phase-loop` (aliased as `codex-phase-loop`).
- The CLI supports a `version` command and `--version` flag for contract reporting.
- Public Python modules are exposed under the `phase_loop_runtime.*` namespace.
- Internal modules not explicitly listed in `__all__` or the boundary document
  are considered private and subject to change.
- Durable state and events are stored under `.phase-loop/` (legacy fallback
  `.codex/phase-loop/`).
- New writes use `.phase-loop/`.

## Extraction Readiness

Extraction from dotfiles is done; the criteria below are kept as a record.

The protocol and runtime boundary were considered "Extraction Ready" when:
1. All public CLI commands are documented and stable.
2. All machine-readable artifacts follow frozen schemas.
3. Cross-repo compatibility fixtures exist for downstream validation.
4. The migration path does not break existing `dotfiles` installation.

This roadmap family confirms that phase-loop has met these criteria.

## Cross-Repo Compatibility Fixtures

To ensure stable integration with downstream repositories such as `governed-pipeline`, this repository provides a set of canonical fixtures that demonstrate various phase-loop outcomes.

### Fixture Location

Stable fixtures are located under
`phase-loop-runtime/tests/fixtures/phase_loop_pipeline_bridge/`. The dotfiles-era
path is `vendor/phase-loop-runtime/tests/fixtures/phase_loop_pipeline_bridge/`.
This repository has no `vendor/` directory: read every
`vendor/phase-loop-runtime/` path in this document as `phase-loop-runtime/`.

These fixtures are dotfiles-owned substrate. The governed-pipeline mirror
location is `packages/pipeline-runtime/test/fixtures/phase-loop-bridge/`, and
mirror updates, closeout ingest, canonical refresh, replan, and preflight block
decisions are governed-pipeline-owned work. Dotfiles must not edit the
governed-pipeline mirror path from this repository.
Fixture and closeout examples remain metadata-only: they do not authorize raw
evidence reads, credential-bearing payloads, provider-supplied payloads, local environment
values, `.pipeline/**` writes, Portal writes, Greenfield writes, or broad
dotfiles root dependencies.

### Available Scenarios

- `complete.json`: A standard successful phase execution.
- `blocked.json`: A phase blocked by a non-human restriction (e.g., sandbox).
- `stale_input.json`: A phase with mismatched plan or roadmap hashes.
- `failed_verification.json`: A phase where verification failed.
- `human_required.json`: A phase requiring operator intervention (e.g., billing).
- `dfbundlecloseout_standalone.json`: A standalone closeout without
  Pipeline-only source bundle path or hash identity.
- `dfdriftsignal_canonical_refresh_recommended.json`: Advisory changed-path
  metadata recommending governed-pipeline canonical refresh.
- `dfbundlecloseout_malformed_*.json`: Negative fixtures for malformed
  closeout, missing bundle hash, deprecated root aliases, invalid nested
  objects, invalid terminal status, and forbidden metadata.
- `dfadoptbridge_adoption_complete.json`: Adoption bridge fixture with active
  canonical spec, managed root mirror, mirror manifest, archive manifest,
  source-bundle identity, protected-source roles, and SHA-256 evidence refs.
- `dfadoptbridge_stale_mirror_manifest.json`: Adoption bridge fixture for
  stale mirror manifest metadata and governed-pipeline-owned refresh handling.
- `dfadoptbridge_unmanaged_spec_input.json`: Adoption bridge fixture for
  unmanaged root `specs/**` intake as metadata-only evidence.

Downstream consumers should use these fixtures to verify their ingestion logic against the `phase_loop_closeout.v1` schema.

DFADOPTBRIDGE fixtures extend the adoption bridge matrix for governed-pipeline
v11. They cover adoption complete, blocked adoption metadata, stale source
bundle, stale mirror manifest, unmanaged spec input, archive manifest touched,
standalone non-adoption, deprecated root aliases, and redaction rejection.
Pipeline-required fixtures use `source_bundle.path`, `source_bundle.sha256`,
`source_bundle.phase_id`, protected-source `path`, protected-source `sha256`,
protected-source `role`, plan `sha256`, changed-path categories, advisory
reason codes, and evidence-ref `sha256` metadata. They do not grant dotfiles
permission to write governed-pipeline mirror paths, `.pipeline/**`, Portal
contracts, Greenfield authority files, raw-evidence, raw data, credentials, or
legacy `.codex/phase-loop/**` state.

DFADOPTSOAK is the dotfiles adoption integration release gate. It proves root
`specs/**` standalone advisory hints, explicit non-default spec-root intake
metadata, unconfigured non-default root non-advisory behavior,
pipeline-required source-bundle echo, stale-input blockers, v14 bridge fixture
retention, DFADOPTBRIDGE fixture parity, and unittest-first verification. It
consumes governed-pipeline `CADOPTSOAK` only as read-only metadata evidence;
governed-pipeline retains ownership of mirror copies, adoption decisions,
archive creation, managed mirror refresh, source-truth reconciliation,
source-bundle emission, canonical refresh, replan, and preflight block
decisions.

The `docs/phase-loop/` receipts and maps named for DFFAKESMOKE and DFPROMPTSYNC
below are not shipped in this repository; only the fixture matrices are.

DFFAKESMOKE adds a metadata-only local substrate receipt at
`docs/phase-loop/dffakesmoke-substrate-receipt.md` and a fake-smoke matrix at
`vendor/phase-loop-runtime/tests/fixtures/phase_loop_fake_smoke/matrix.json`. The receipt fields are
`phase`, `roadmap_sha256`, `plan_path`, `fake_fixture_matrix`,
`smoke_commands`, `work_unit_evidence_refs`, `verification_status`,
`changed_path_boundaries`, and `redaction_posture`. These fields are
downstream evidence refs only; governed-pipeline remains responsible for
scheduling, runtime ledger policy, worktree assignment, closeout ingest, and
merge reduction.

DFPROMPTSYNC adds a prompt-safe contract map at
`docs/phase-loop/dfpromptsync-contract-map.md`, a readiness receipt at
`docs/phase-loop/dfpromptsync-readiness.md`, and a fixture matrix at
`vendor/phase-loop-runtime/tests/fixtures/phase_loop_prompt_sync/matrix.json`. Prompt bundles and harness
lane workflows may cite schema names, field names, fixture paths, artifact
refs, and digests from those receipts, but must not copy raw secrets, raw
transcripts, raw patch bodies, raw provider-supplied payloads, credential file contents, local
env values, or prompt-only containment claims.

## Direct Invocation Policy

INVOKEOPT adds support for optional direct invocation by external systems (such as Governed Pipeline) while preserving the shared artifact contract as the primary interoperability surface.

### Supported CLI Shape

When direct invocation is enabled, the `phase-loop` CLI exposes a deterministic shape:

```bash
phase-loop execute <phase> --bundle <path> --output <path> --mode <execute|repair|review>
```

- `<phase>`: The phase alias to execute.
- `--bundle <path>`: Path to a `phase-source-bundle.v1` artifact.
- `--output <path>`: Path where exactly one closeout JSON file must be written.
- `--mode`: One of `execute`, `repair`, or `review`.
  Invalid mode literals fail at the direct CLI boundary before child launch.

### Rejection Policy

Unsupported direct invocation must fail closed with a typed diagnostic. The following scenarios result in a `sandbox_command_restriction` or `contract_bug` blocker. Omitting `<phase>` is a usage error instead (exit code 2, no closeout file):

- Invalid `<phase>`.
- Missing `--bundle` when `pipeline_required` mode or the phase plan requires it.
- Missing `--output` when direct invocation is attempted. This one is recorded in
  the runner state only: the command exits 1 and writes no closeout file.
- Invalid or unsupported `--mode`.
- Stale `freshness.source_bundle_hash` when it is a SHA-256 digest.
- Unknown phase IDs or aliases in the source bundle.
- In `pipeline_required` mode, a source bundle made for another roadmap or another
  version of it.
- Missing or stale protected source entries.
- Malformed `phase_loop_closeout.v1` payloads.
- Missing or incompatible runner for the requested phase.

### Output Semantics

Output semantics are deterministic: exactly one closeout JSON file is written
to the path specified by `--output` for supported `execute`, `repair`, and
`review` invocations, including typed bridge blockers detected before child
launch. Standard output may contain human-readable logs, but machine
integration must depend only on the output file.

## DFPARSOAK Integrated Soak

The three DFPARSOAK `docs/phase-loop/` documents below are not shipped in this
repository; only the fixture matrix is.

DFPARSOAK adds the integrated parallel substrate soak source map at
`docs/phase-loop/dfparsoak-source-map.md`, the governed-pipeline-consumable
receipt at `docs/phase-loop/dfparsoak-receipt.md`, the operator runbook at
`docs/phase-loop/dfparsoak-runbook.md`, and the fixture matrix at
`vendor/phase-loop-runtime/tests/fixtures/phase_loop_dfparsoak/matrix.json`.

The soak closeout records `lane_id`, `wave_id`, `worktree_path`,
`worktree_isolation_mode`, `base_sha`, `harness_route`, `work_unit_kind`, `model`,
`effort`, `policy_source`, `fallback_reason`, verification status, changed
paths, and redacted evidence refs. Governed Pipeline still owns scheduling and
closeout ingest; Greenfield still owns authority schemas and contract-pack
expectations.

## Closeout Exceptions (Graduated Ownership Gate)

Roadmap v40 introduces a **graduated** closeout gate for the case where a phase
verifies green (`verification_status == "passed"`) but the executor modified
files outside the plan's declared owned-files globs. Instead of an unconditional
hard block, beyond-ownership paths are classified and either auto-committed as a
recorded soft exception or held for an explicit operator break-glass. This
section freezes the shared vocabulary (PROTO); GATE and BREAKGLASS implement the
behavior. The frozen constants live in
`phase-loop-runtime/src/phase_loop_runtime/models.py` and are the single
source of truth — this prose restates them and must agree.

### Sensitivity taxonomy (`SENSITIVITY_CLASSES`)

Every unowned dirty path is mapped to one sensitivity class:

- **SAFE** (`SAFE_SENSITIVITY_CLASSES`): `docs`, `plans`, `handoffs`,
  `config_nonsource`. Low blast radius; may auto-pass as a soft exception when
  verification passed.
- **UNSAFE** (`UNSAFE_SENSITIVITY_CLASSES`): `source`, `ci`, `secrets`,
  `lockfile`. Always blocks unless the operator supplies an explicit break-glass
  reason.

**Deny-by-default rule:** any path that matches **no** SAFE class is treated as
UNSAFE. An unmatched/unknown path is never auto-passed. This is the safety
substitute for separation of duties in a single-operator fleet: the classifier,
not a human second-signature, decides what may auto-commit.

### Closeout-exception record (`CloseoutException`)

A frozen dataclass with exactly these fields:

| Field | Meaning |
|---|---|
| `paths` | the beyond-ownership paths this exception covers |
| `exception_kind` | a `CLOSEOUT_EXCEPTION_KINDS` member: `soft` or `break_glass` |
| `sensitivity_class` | the `SENSITIVITY_CLASSES` member that classified the paths |
| `reason` | operator-supplied break-glass reason (`None` for `soft`) |
| `verification_status` | always `passed` — unverified work is never excepted |

- `soft` — all unowned paths were SAFE; the gate auto-commits and records the
  exception. No blocker.
- `break_glass` — unowned paths included an UNSAFE class; commit only under an
  explicit operator reason. An empty/missing reason is the
  `operator_override_missing_reason` blocker. A verified-but-unowned UNSAFE path
  with no override is the `closeout_scope_violation` blocker.

### Visibility

Every exception is recorded in closeout metadata under the
`closeout.closeout_exceptions` key (`CLOSEOUT_EXCEPTIONS_METADATA_KEY`) and in
the event ledger, with its own tally — never silently folded into a clean-pass
count. `soft` and `break_glass` exceptions share the tally, distinguished by
`exception_kind`.

### Graduated gate (GATE)

`_perform_phase_closeout` classifies the beyond-ownership dirty remainder via
`closeout_classifier.classify_unowned_path(repo_relpath) -> SensitivityVerdict`
(`{sensitivity_class, safe}`) and splits it:

- **all-SAFE remainder** → the SAFE paths join the commit and are recorded as
  `soft` `CloseoutException`s (one per sensitivity class). No blocker;
  `verification_status` stays `passed`.
- **any-UNSAFE remainder** → the UNSAFE subset blocks with `closeout_scope_violation`
  (human-required); SAFE paths in a mixed remainder still soft-commit.

Classifier precedence is load-bearing: UNSAFE-specific patterns (`secrets`,
`lockfile`, `ci`) are matched before any broad SAFE rule, then `tests` → `source`
(UNSAFE), then the narrow SAFE rules, then deny-by-default → `source`.
`config_nonsource` is a tight filename allowlist, without a suffix rule:
`.gitignore`, `.gitattributes`, `.editorconfig`, `.dockerignore`, `.prettierrc`,
`setup.cfg`, `tox.ini`, `pytest.ini`, `.pytest.ini`, `mypy.ini`, `.mypy.ini`,
`.isort.cfg` and `.bumpversion.cfg`. A bare `.txt` is docs only under `docs/`.

**`tests` are UNSAFE.** The taxonomy has no `tests` class; test paths only earn
owned status via structural sibling matching upstream (`_runtime_relaxation_evidence`,
`expanded_dirty_ownership_matches`). A test path reaching the classifier failed that
matching, so it maps to `source` (UNSAFE) and is never auto-committed — operator
break-glass (BREAKGLASS), not auto-commit, is the escape.

### Operator break-glass (BREAKGLASS)

The escape for the `closeout_scope_violation` block is the
`--closeout-allow-unowned <reason>` CLI flag (valid on `run`/`resume`/`dry-run`
only; requires a non-empty reason, rejected pre-`run_loop`; requires `--phase`,
which bounds the blast radius to a single phase). It threads
`allow_unowned_reason` through `run_loop` into `_perform_phase_closeout`, where
the UNSAFE remainder is folded into the same closeout commit as `break_glass`
`CloseoutException`s carrying the reason — the remainder is emptied, so the
post-commit scope block does not fire. No amend, no second commit.

- **`secrets` are NEVER break-glassable.** A path whose `classify_unowned_path`
  class is `secrets` is held back regardless of the reason and still blocks with
  `closeout_scope_violation` — a one-line reason must not commit a secret into
  history (irreversible). Break-glass folds only `source`/`ci`/`lockfile`. The
  class covers, in any directory and letter case, also with a backup ending
  such as `.bak`: `.env*` and `*.env` except templates, whose name ends in
  `example`, `sample`, `template`, `dist`, `schema` or `defaults`, such as
  `.env.example`, and `example.env` (class `source`); `.npmrc`, `.pypirc`,
  `.netrc`, `_netrc`, `.git-credentials`, `pip.conf`, `pip.ini`; data files named
  `credentials` or `secrets`, and `secrets/**`; SSH private keys (`id_rsa`,
  `id_ed25519`, …); `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.kdbx`, `*.crt`,
  `*.keystore`, `*.jks`.
- **A file with such a name.** Only names are checked, and only for files the
  phase does not own: a file that matches the plan's owned files joins the
  closeout whatever its name. If the file holds a secret, remove it or add it to
  `.gitignore`, and commit that change. If it holds none, such as an `.npmrc`
  without a token, list it in the plan's **Owned files** before the run, or commit
  it by hand after the refusal. After a refusal, record the phase from a clean
  working tree with `phase-loop reconcile --phase <ALIAS> --verification-status
  passed`, with `--verification-log <path>` where the phase requires runner
  verification. Changing the plan alone is not enough then: rerun with the
  changed plan and a `--closeout-allow-unowned` reason.
- **Empty reason.** The CLI rejects a blank reason before `run_loop`. For
  programmatic callers, an explicitly-empty reason reaching closeout emits the
  `operator_override_missing_reason` blocker and does NOT commit the unsafe paths.
- **Audit / bounded blast radius.** Every break-glass commit records a
  `break_glass` `CloseoutException` (exact paths + reason, in the shared tally)
  AND a phase-scoped `closeout_allow_unowned` attestation event in the ledger.
  The audit always names what was punched through and why.

### Reconcile parity (BREAKGLASS SL-2)

`reconcile` reads the `closeout_allow_unowned` attestation event to lift the
`unowned_dirty_paths` bail in `_clean_verified_dirty_closeout_recovery_supersedes_blocker`
(the **non-human** verified-dirty-closeout-recovery path) — so a phase whose
verified dirty closeout already committed but recorded an unowned remainder
recovers under recorded operator attestation. This is *parity*, not the primary
escape: a live human-required `closeout_scope_violation` is broken through by the
`--closeout-allow-unowned` rerun (which commits), not by reconcile. Attestation
matching mirrors `_lane_ir_override`: `roadmap_sha256` + `phase_sha256` (content
freshness) + phase + the same absolute repo root and roadmap path + the same plan
path when both are known + non-empty reason. A **stale** attestation (content drifted
since it was written) no longer matches and does not authorize a later closeout;
a recorded `secrets`-class remainder never recovers (the clean-worktree guard is
the real backstop — SL-1 never commits a secret, so the worktree stays dirty).

## Cross-Repo Release Train (agent-harness#29)

The cross-repo release-train coordinator (`train_runner.run_train`) orchestrates
multi-repo changes in a single atomic train: draft PRs open across all nodes in
topo order, a train-level governed review gates the full diff, then nodes merge
sequentially with downstream re-verification against the upstream MERGED SHA
before each downstream merge.

This section documents the coordinator's ledger shape, the merge-SHA-pinned
cross-repo gate, and the merge/re-verify invariants that are enforced
structurally (not just by convention).

### Train Ledger Shape

The train coordinator writes a side-car JSONL ledger at a caller-supplied path
(never inside any repo's `.phase-loop/`). Each line is a `LedgerRecord`:

```json
{
  "node_id": "<repo>/<roadmap-path>",
  "status": "pending|running|pr_open|approved|merged|blocked",
  "branch": "<feature-branch-name>",
  "pr_url": "<draft-PR-url>",
  "head_sha": "<draft-PR-head-commit-SHA>",
  "upstream_merge_sha": "<merge-commit-SHA-of-this-node's-PR>",
  "merge_order": 0,
  "ts": "<ISO-8601 UTC timestamp>"
}
```

Fields:

- `node_id`: `"<repo>/<roadmap-path>"` — identifies the train node by its
  repository and phase roadmap.
- `status`: one of `pending`, `running`, `pr_open`, `approved`, `merged`,
  `blocked`.
- `branch`: the feature branch opened by P3 for this node.
- `pr_url`: the GitHub PR URL opened by P3.
- `head_sha`: the commit SHA at the HEAD of the draft PR when it was opened
  (the *draft pin*).
- `upstream_merge_sha`: the merge-commit SHA of this node's PR (populated
  after the P4 merge step). Despite its name, it is always the node's own merge
  SHA, for root and downstream nodes alike.
- `merge_order`: zero-based integer indicating the sequential merge position
  in the topo-sorted order.
- `ts`: ISO-8601 UTC time, set when the record is appended.
- `fab_run_id`, `usable_reviewers`, `review_policy_version` and
  `review_packet_sha256`: optional, omitted when unset. The last three belong to
  the train-review approval record.

A synthetic `_train_review_` record (`node_id="_train_review_"`) is appended
when the train-level review panel approves. Its `status` is `"approved"`.

An approval with usable-reviewer evidence may also carry the optional
`review_packet_sha256` field, omitted on historical and non-review records.
Reuse requires its exact immutable packet bytes and the current usable-reviewer
floor; a legacy approval without the digest cannot authorize pending merges.

The version-1 train review packet binds train order/edges, full admitted heads,
PR identities, live base tips, unique merge bases, tree IDs, changed-path/mode/blob
inventory, full substantive patches, acceptance and head-bound evidence.
`--review-material FILE` declares supporting material for every exact node ID;
local command/disposal evidence is labelled operator-supplied attestation.
GitHub check runs are fetched by identity and checked against the admitted head.
Optional explicit whole-subtree disposal certificates bind full inventories and
unabridged diff hashes; they certify deletion mechanics, not generatedness.
Operator-only removal sidecars never enter reviewer scratch.

`run-train --governed --review-only --review-material FILE --preview-review DIR`
prepares identical review material before broker construction, leases, recovery,
admission or models. A ready receipt is not approval. The rendered prompt,
including framing and instructions, must fit 512 KiB; the separate 1 MiB packet
parser limit does not establish readiness. There is no truncation fallback.

`run-train --governed --monitoring-policy heartbeat_only` runs the train-level review
under review monitoring policy v1 heartbeat-only: the frozen four-vendor default board
(any other composition is refused), no model deadline, no native host seat. The policy
is bound into the review authorization and passed to the invoker, which refuses a
mismatch. Native emission/fill, a non-governed run or an unqualified Gemini route is
refused before ledger, broker, publish or packet effects (CLI and direct callers), and
re-checked before any seat launches. The bounded review path is unchanged.

Trusted-opt-in FAB readmission during ordinary governed merging first freezes
the entire prospective packet against proposed-head evidence without granting
authority. Existing broker readmission and fresh complete durable bindings must
then match before those identical bytes enter review/cache/native sinks. Current
readmission eligibility is checked immediately before recovery. While FAB promotion
is active, real repository revocation is replayed before recovery, sinks, approval
and each merge. Review-only/native emission perform no recovery/readmission; preview
does not consult broker evidence. No late head advancement follows train review.
Transport readiness does not attest actual provider consumption of all content.

Production stores read-back packets under `review-packets/<sha256>/` beside the
ledger. Missing/corrupt packet storage holds. Explicit fresh material invalidates
changed approvals; omitted material retains stored snapshots without asserting
checks were refreshed. Native fills retain artifact/brief/composition validation.
Partial resumes keep original merged-node sections only after validating their
complete admission bindings (node, branch, PR, head and FAB run) and live merge
outcomes; unavailable history holds rather than
reconstructing scope from current main. Observed pending base/head drift before
approval and each merge requires a fresh packet. GitHub's existing head pin
remains independent; these reads do not atomically pin the base.

Direct patch text preserves LF/TAB and reversibly escapes backslashes, CR and
disallowed Unicode. JSON sections decode as outer escapes, JSON, then nested
`content.text` escapes, including four-digit `\u` and supplementary eight-digit
`\U` escapes (the latter are not standard JSON escapes).
`raw_sha256` hashes original bytes; `escaped_sha256`
hashes intermediate escaped text; preview `presentation_sha256` hashes the
final rendered section. Readback integrity is not a power-loss durability
guarantee; that recovery work is tracked in agent-harness#977.
Packet identity, material and revocation checkpoints, including finalization,
storage and checks immediately before review and approval, use `review_halted`
before recovery/readmission begins and `merge_halted` afterward. The per-node
recovery/readmission handler alone appends a blocked row, and only after that
node's helper began; later packet holds retain the latest durable binding.
Panel rejections and native-fill refusals remain `review_halted`; merge-loop
refusals remain `merge_halted`. All retain the typed reason and prior merges. Malformed
stored metadata and excessive JSON nesting yield a typed hold and preview receipt.

Idempotent resume: re-running `run_train` reads the ledger to skip nodes that
are already `pr_open` (confirmed via a live `_pr_is_open` check) or already
`merged`. A `blocked` node in the ledger is retried on resume.

### Merge-SHA-Pinned Cross-Repo Gate (False-Green Killer)

Before merging each downstream node, the coordinator:

1. Calls `set_upstream_ref(workspace, channel, upstream_merged_sha)` to
   re-resolve the downstream workspace's channel to the upstream **MERGED SHA**
   (not the draft SHA used during P3).
2. Calls `reverify_fn(workspace, roadmap_path, run_mode)`. The live default,
   `_live_reverify`, runs the verification commands from the downstream's current
   plan in that workspace, and the suite command from that plan or, if the plan
   has none, from the roadmap. When there is neither, it passes by default; set
   `PHASE_LOOP_VERIFY_ENFORCE=hard` to make it fail.
3. **Only** if reverify passes does
   `merge_pr_fn(workspace, branch, base=..., head_sha=...)` execute for the
   downstream. `head_sha` is the admitted head; a node without one is refused
   (`missing_admitted_head_sha`). A node with a FAB run id also passes `run_id` and
   `fab_fetch_origin`.

Step 1 **must precede** step 2. This ordering is structural (not advisory):
the `set_upstream_ref` call is in the call log before the `reverify` call, as
asserted by
`phase-loop-runtime/tests/test_train_invariants.py::TestInvariant2FalseGreenKiller`.

A downstream that was green only against the draft ref (step 1 skipped) would
produce a false-green verdict — the entire reason for the merged-SHA-pinned
gate.

### Merge and Re-Verify Invariants

The following invariants are enforced by the coordinator and asserted in the
test suite (`phase-loop-runtime/tests/test_train_invariants.py`):

**INV-1 — No merge before approval.** `merge_pr_fn` is never called until the
train-level review panel approves. A rejection returns
`status="review_halted"` with `terminal_blocker.human_required=False`; no node
is merged.

**INV-2 — Merged SHA injected before re-verify (false-green killer).** For
every downstream node, `set_upstream_ref` is called with the upstream MERGED
SHA before `reverify_fn`. The ref passed to `set_upstream_ref` must equal the
upstream merge-commit SHA, not the draft SHA. The ordering is asserted via a
shared call log.

**INV-3 — Preflight failure opens zero PRs.** `run_train` runs preflight on
all nodes before entering the per-node loop. Any preflight error causes an
immediate return with `status="preflight_failed"` and zero `publish_from_worktree`
calls.

**INV-4 — Train state off `.phase-loop/`.** The ledger path must not be inside
any repo's `.phase-loop/`. `append_record` raises `ValueError` on violation.

**INV-5 — Autonomous mode stops at `drafts_open`.** Cross-repo merges are
never auto-merged. With `run_mode="autonomous"` and `_merge_phase_enabled=True`
the coordinator returns `status="drafts_open"` without calling `merge_pr_fn` or
the review panel.

**INV-6 — `_live_reverify` runs the downstream plan's verification itself.** The
live-default `_live_reverify` runs the plan's verification commands and the suite
command (the plan's, else the roadmap's) in the downstream workspace and returns True only when the resulting
`verification.json` validates. It returns False when no current phase or plan is
found, when the suite command is malformed, or on any exception. With no
verification commands in the plan and no suite command in the plan or the
roadmap, it passes unless `PHASE_LOOP_VERIFY_ENFORCE=hard`.

**INV-7 — `run_loop` failure-signal contract.** `run_loop` **always** surfaces a
real verification failure through at least one of `blocker_class`,
`human_required=True` or a failing `closeout_terminal_status` — i.e. it must NEVER
return a "silent-failure" snapshot (all three clear) for a genuine failure. Train
re-verification does not depend on this (see INV-6); other consumers of the
snapshot do. The runtime
upholds this today: failure paths set `blocker_class` (defaulting to
`contract_bug`), a non-`complete` `closeout_terminal_status`
(`failed_verification`/`blocked`/`stale_input`), or `human_required=True`. Any
future change to `run_loop` that can return a clean-looking snapshot on a real
failure would mislead every consumer of the snapshot and MUST instead
raise or set a failure signal.

**Forward-only guard.** A downstream re-verify failure halts the merge train
at that node (`status="merge_halted"`); already-merged upstream nodes stay
merged and are never reverted. The failed node is recorded as `blocked`; later
nodes keep their `pr_open` record and are not merged. Resuming with
`--governed` after the integration issue is fixed picks up from the first
unmerged node.

### Documented Limitation: Draft-Time Pin in Downstream PR

The downstream draft PR (opened during P3) retains the P3-time upstream pin,
not the P4 merged-SHA pin. The re-resolution in step 1 of the gate changes
only the **local workspace file** used for the re-verify pass; it does not
amend the draft PR's content or rebase the feature branch.

As a result, the merged downstream PR carries the **draft-time pin** (the
version of the upstream artifact that was current when the draft PR was opened),
not the merge-commit SHA.

This is safe under **expand/contract** upstream contracts: the upstream artifact
must be backward-compatible at the draft-time version, so the downstream
integrates correctly even if the upstream has since moved to the merge SHA.
Teams should author upstream changes as expand/contract (additive first,
backward-compatible) so sequential merges are safe regardless of this pin
limitation.

A future release may address this by amending the downstream draft PR after the
upstream merges (requiring an update-existing-PR primitive); that work is
deferred.

### Cross-Repo Train Roadmap Format

A train roadmap is a Markdown file consumed by `parse_train_roadmap()`:

```markdown
# Release Train: <name>

## Nodes

### Node: <repo> / <roadmap-path>

**Depends on:** (none)
**Channel:** (none)

### Node: <downstream-repo> / <downstream-roadmap-path>

**Depends on:** <repo> / <roadmap-path>
**Channel:** submodule path=<submodule-path>
```

**Channel descriptors:**

- `submodule path=<path>`: the downstream uses a git submodule at `<path>`
  pointing to the upstream repo. The coordinator calls `set_upstream_ref` with
  the upstream merged SHA to update the submodule pointer before re-verify.
- `pin file=<file>`: the coordinator rewrites `<file>` so its only content is the
  upstream SHA.
- `pin file=<file> key=<a.b.c>`: `<file>` is a JSON manifest; the coordinator sets
  the dotted key to the upstream SHA. YAML files are not supported.
- `order-only`: the edge fixes merge order only; no upstream SHA is injected. The
  downstream is still re-verified before its merge.

`workspace path=<path>` is parsed but refused at validation (T-E).

**Authoring recommendations:**

- Declare `**Depends on:** (none)` and `**Channel:** (none)` explicitly for
  root nodes.
- Use expand/contract upstream changes so sequential merges are safe even if
  the downstream PR carries the draft-time pin.
- Keep node `<repo>/<roadmap-path>` identifiers unique within a train.
- Topo order is computed automatically; declare dependencies, not order.

**Optional node fields:**

- `**Mode:** execute` (default) runs the repo's phase loop. `**Mode:** prebuilt`
  publishes an already committed branch without running it. A prebuilt node with
  any upstream edge is refused under `--governed`.
- `**Workspace:** <absolute-path>` sets the node's checkout location. The
  `--workspace <repo>=<path>` flag overrides it.
