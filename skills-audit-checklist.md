# Skill source audit

Audit baseline: `origin/main` at `23a30561e9b2ef23933fcbb4225a1d86120a5195`. Status: completed audit record, merged 2026-11-09 (agent-harness#1943) and not updated since. Its ticks, line numbers and test counts describe the tree at that time; `skills-src/` has changed since. `skills-src/` is canonical; generated outputs in `phase-loop-skills/` and the packaged bundle are reviewed through regeneration and parity checks. The hand-authored `phase-loop-skills/README.md` is audited separately. No skill source is owned by agent-harness#1934, agent-harness#1937 or agent-harness#1939.

- [x] `skills-src/claude/claude-advisor-board/SKILL.md` — fixed; runtime `seat_profile_codex.py:33`, `panel_invoker.py:13355` (jailed launch, single attempt), `panel_invoker.py:444` (memfd gate); issue qualification retained from prior commit
- [x] `skills-src/claude/claude-execute-detailed/SKILL.md` — fixed; runtime `publishing.py:2085; plan_manifest.py:339; skill_paths.py:24 — reflection root and absent manifest CLI`
- [x] `skills-src/claude/claude-execute-detailed/references/pr-writing.md` — checked-clean; runtime `publishing.py:2085 pr_body and commit_message; publication_mode.py`
- [x] `skills-src/claude/claude-execute-phase/SKILL.md` — fixed; runtime `plan_manifest.py:339`, `runner.py:11669`, `launcher.py`, `capability_registry.py:30-35`, `discovery.py:1432`, `git_ops.py:126`; API, closeout, route and root corrections
- [x] `skills-src/claude/claude-execute-phase/references/closeout-reflection-handoff.md` — fixed; runtime `skill_paths.py:24,35; executor plan-path argument and artifact containment`
- [x] `skills-src/claude/claude-execute-phase/references/interactive-path.md` — checked-clean; runtime `publication_mode.py configuration, refusal and CLI output`
- [x] `skills-src/claude/claude-execute-phase/references/interactive-steps.md` — fixed; runtime `source sweep_stale_worktrees.sh and verify_harness.sh; lock preservation, installed root and serial baseline`
- [x] `skills-src/claude/claude-execute-phase/references/lane-dispatch.md` — fixed; runtime `plan_ir.py; profiles.py; source allocator; machine verification and actual merge target`
- [x] `skills-src/claude/claude-execute-phase/references/merge-and-verify.md` — fixed; runtime `source audit_lane_file_touches.py and pre_merge_destructiveness_check.sh; inline parser, deletion-only check and installed helper paths`
- [x] `skills-src/claude/claude-execute-phase/scripts/allocate_worktree_name.sh` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/audit_lane_file_touches.py` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/cleanup_lane_worktrees.sh` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/parent_tree_leakage_check.sh` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/post_merge_import_smoke.sh` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/pre_merge_destructiveness_check.sh` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/prune_merged_worktrees.sh` — checked-clean; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/resolve_branch_from_sha.sh` — checked-clean; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/state.py` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/sweep_stale_worktrees.sh` — checked-clean; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/team_teardown.sh` — fixed; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-execute-phase/scripts/validate_plan_doc.py` — fixed; runtime `own parser and (F)/(O) behavior; exact-duplicate fallback, case-sensitive task header`
- [x] `skills-src/claude/claude-execute-phase/scripts/verify_harness.sh` — checked-clean; bundled executable data inspected against its command parser and implementation; documentation/comments only, no behavior edits
- [x] `skills-src/claude/claude-phase-loop/SKILL.md` — fixed; runtime `cli.py:324,3340`, `runner.py:710`, `launcher.py:944`, `capability_registry.py:116`; qualified issue and corrected launcher/path claims
- [x] `skills-src/claude/claude-phase-roadmap-builder/SKILL.md` — fixed; runtime `roadmap_lint.py:70,402; cli.py advisor-board; skill_paths.py:24; absent helper and published install pin`
- [x] `skills-src/claude/claude-phase-roadmap-builder/assets/review_prompt.md` — fixed; runtime `roadmap_lint.py dependency graph; corrected concurrency condition`
- [x] `skills-src/claude/claude-phase-roadmap-builder/references/handoff-review-closeout.md` — fixed; runtime `skill_paths.py:24,35; cli.py advisor-board; executable paths and absent helper`
- [x] `skills-src/claude/claude-phase-roadmap-builder/references/parallelization-heuristics.md` — fixed; runtime `roadmap_lint.py:402; runner.py phase selection; lane hint versus minimum count`
- [x] `skills-src/claude/claude-phase-roadmap-builder/references/roadmap-template.md` — fixed; runtime `roadmap_lint.py alias parser; discovery.py plan filenames; executor takes plan path`
- [x] `skills-src/claude/claude-phase-roadmap-builder/references/validator-format-contract.md` — checked-clean; runtime `roadmap_lint.py:70,195,229,402`
- [x] `skills-src/claude/claude-phase-roadmap-builder/scripts/validate_roadmap.py` — checked-clean; runtime `roadmap_lint.py:1186 main(argv) accepts full argv; thin import shim`
- [x] `skills-src/claude/claude-plan-detailed/SKILL.md` — fixed; runtime `cli.py advisor-board parser; plan_manifest.py:95,327; skill_paths.py:24 — absent CLI helper, paired executor and reflection root`
- [x] `skills-src/claude/claude-plan-detailed/assets/review_prompt.md` — checked-clean; runtime `bounded-plan section and publishing.py plan context contract`
- [x] `skills-src/claude/claude-plan-detailed/references/closeout-reflection-handoff.md` — fixed; runtime `skill_paths.py:24,35 — executable shell root resolution and quoted run paths`
- [x] `skills-src/claude/claude-plan-phase/SKILL.md` — fixed; runtime `launcher.py Claude route; roadmap_lint.py alias parser; plan_manifest.py:327 — uppercase aliases, review entrypoint, active run directory, reflection root`
- [x] `skills-src/claude/claude-plan-phase/assets/review_prompt.md` — fixed; runtime `plan_ir.py ownership; planner contract headings and authorized fanout`
- [x] `skills-src/claude/claude-plan-phase/references/closeout-reflection-handoff.md` — fixed; runtime `skill_paths.py:24,35; executable shell paths and executor plan-path argument`
- [x] `skills-src/claude/claude-plan-phase/references/interactive-workflow.md` — fixed; runtime `cli.py advisor-board and skill_paths.py handoff roots; absent two-CLI helper`
- [x] `skills-src/claude/claude-plan-phase/references/lane-templates.md` — fixed; runtime `source validate_plan_doc.py:166,217,246 — numeric IDs, inline disjoint ownership, absent catalog helper`
- [x] `skills-src/claude/claude-plan-phase/references/lane-validation-checklist.md` — checked-clean; runtime `source validate_plan_doc.py checks K,L,P; plan_ir.py ownership and producer dependencies`
- [x] `skills-src/claude/claude-plan-phase/references/model-effort-tiering.md` — fixed; runtime `planner_validation.py:54; profiles.py:164 — selector vocabulary and current model source`
- [x] `skills-src/claude/claude-plan-phase/references/plan-document-template.md` — fixed; runtime `source validate_plan_doc.py:217,334 — numeric headings and required spec-closeout section`
- [x] `skills-src/claude/claude-plan-phase/scripts/validate_plan_doc.py` — fixed; runtime `plan_ir.py, goal_coverage.py, plan_pin_lint.py; full source plus shared-function comparison with execution validator; corrected docs and issue refs`
- [x] `skills-src/claude/claude-run-train/SKILL.md` — checked-clean; runtime `train_runner.py` native request/leg and review-only branches, `cli.py` run-train flags
- [x] `skills-src/claude/claude-skill-editor/SKILL.md` — fixed; runtime `skill_paths.py:24,35; reflection_corpus.py:615; nonexistent helper/table replaced and locked serial parity command`
- [x] `skills-src/claude/claude-skill-editor/assets/editor_prompt.md` — checked-clean; runtime `build_bundle.py DEFAULT_SOURCES; scoped editor response contract`
- [x] `skills-src/claude/claude-skill-improvement-planner/SKILL.md` — fixed; runtime `skill_paths.py:24,35; reflection_corpus.py:650; executable path examples, root inventory and plan numbering`
- [x] `skills-src/claude/claude-skill-improvement-planner/assets/aggregator_prompt.md` — checked-clean; runtime `reflection_corpus.py:69,473; quality filter, redaction and bundle schema`
- [x] `skills-src/claude/claude-task-contextualizer/SKILL.md` — fixed; runtime `skill_paths.py:24-39`; briefing workflow and harness role names
- [x] `skills-src/claude/claude-task-contextualizer/references/task-templates.md` — checked-clean; generic briefing templates consistent with entrypoint
- [x] `skills-src/codex/codex-advisor-board/SKILL.md` — fixed; runtime `seat_profile_codex.py:33`, `panel_invoker.py:13355` (jailed launch, single attempt), `panel_invoker.py:444` (memfd gate); issue qualification retained from prior commit
- [x] `skills-src/codex/codex-execute-detailed/SKILL.md` — fixed; runtime `phase-loop-runtime/src/phase_loop_runtime/publishing.py:2085; plan_manifest.py:339 — removed nonexistent CLI alias`
- [x] `skills-src/codex/codex-execute-phase/SKILL.md` — fixed; runtime `plan_manifest.py:339`, `runner.py:11669`, `launcher.py`, `capability_registry.py:30-35`, `discovery.py:1432`, `git_ops.py:126`; API, closeout, route and root corrections
- [x] `skills-src/codex/codex-execute-phase/references/interactive-path.md` — fixed (including canonical path references); runtime `publication_mode.py`, `skill_paths.py`, `reflection_corpus.py`; command/flag and ownership contracts
- [x] `skills-src/codex/codex-execute-phase/references/worker-fanout.md` — checked-clean; runtime `publication_mode.py`, `skill_paths.py`, `reflection_corpus.py`; command/flag and ownership contracts
- [x] `skills-src/codex/codex-phase-loop/SKILL.md` — fixed; runtime `cli.py:324,3340`, `runner.py:710`, `launcher.py:944`, `capability_registry.py:116`; qualified issue and corrected launcher/path claims
- [x] `skills-src/codex/codex-phase-roadmap-builder/SKILL.md` — fixed (including canonical path references); runtime `roadmap_lint.py phase/goal/IF parsing; skill_paths.py:24 (correct harness root)`
- [x] `skills-src/codex/codex-plan-detailed/SKILL.md` — fixed; runtime `phase-loop-runtime/src/phase_loop_runtime/plan_manifest.py:95,327; skill_paths.py:24-39 — removed nonexistent CLI alias, corrected handoff field and artifact-write contradiction`
- [x] `skills-src/codex/codex-plan-phase/SKILL.md` — fixed; runtime `plan_manifest.py:95,327; planner_validation.py:54; source validate_plan_doc.py:166-320 (lane index/task table and required headings)`
- [x] `skills-src/codex/codex-run-train/SKILL.md` — checked-clean; runtime `phase-loop-runtime/src/phase_loop_runtime/train_runner.py:340-380,3030; cli.py run-train parser`
- [x] `skills-src/codex/codex-skill-editor/SKILL.md` — checked-clean; runtime `phase-loop-runtime/src/phase_loop_runtime/reflection_corpus.py archive; build_bundle.py DEFAULT_SOURCES; skill_paths.py:24-39`
- [x] `skills-src/codex/codex-skill-improvement-planner/SKILL.md` — checked-clean; runtime `publication_mode.py`, `skill_paths.py`, `reflection_corpus.py`; command/flag and ownership contracts
- [x] `skills-src/codex/codex-task-contextualizer/SKILL.md` — fixed (including canonical path references); runtime `models.py HarnessLaneAssignment; skill_paths.py:24-39`
- [x] `skills-src/gemini/gemini-advisor-board/SKILL.md` — fixed; runtime `seat_profile_codex.py:33`, `panel_invoker.py:13355` (jailed launch, single attempt), `panel_invoker.py:444` (memfd gate); issue qualification retained from prior commit
- [x] `skills-src/gemini/gemini-execute-detailed/SKILL.md` — fixed; runtime `publishing.py:2085; plan_manifest.py:339; skill_paths.py:24 (reflection root and absent CLI alias)`
- [x] `skills-src/gemini/gemini-execute-phase/SKILL.md` — fixed; runtime `plan_manifest.py:339`, `runner.py:11669`, `launcher.py`, `capability_registry.py:30-35`, `discovery.py:1432`, `git_ops.py:126`; API, closeout, route and root corrections
- [x] `skills-src/gemini/gemini-execute-phase/references/interactive-path.md` — fixed (including canonical path references); runtime `publication_mode.py`, `skill_paths.py`, `reflection_corpus.py`; command/flag and ownership contracts
- [x] `skills-src/gemini/gemini-execute-phase/references/worker-fanout.md` — fixed; runtime `plan_ir.py` and runner lane assignments; explicit machine verification before fanout
- [x] `skills-src/gemini/gemini-execute-phase/references/worktree-pruning.md` — checked-clean; runtime `publication_mode.py`, `skill_paths.py`, `reflection_corpus.py`; command/flag and ownership contracts
- [x] `skills-src/gemini/gemini-phase-loop/SKILL.md` — fixed; runtime `cli.py:324,3340`, `runner.py:710`, `launcher.py:944`, `capability_registry.py:116`; qualified issue and corrected launcher/path claims
- [x] `skills-src/gemini/gemini-phase-roadmap-builder/SKILL.md` — fixed; runtime `roadmap_lint.py phase/goal/IF parsing; skill_paths.py:24 (correct harness root)`
- [x] `skills-src/gemini/gemini-plan-detailed/SKILL.md` — fixed; runtime `plan_manifest.py:95,327 and skill_paths.py:24 (artifact rule, typed handoff field, reflection root, absent CLI alias)`
- [x] `skills-src/gemini/gemini-plan-phase/SKILL.md` — fixed; runtime `plan_manifest.py:95,327; planner_validation.py:54; source validate_plan_doc.py:166-320 (lane index/task table and required headings)`
- [x] `skills-src/gemini/gemini-run-train/SKILL.md` — checked-clean; runtime `train_runner.py:340-380,3030 and cli.py run-train parser`
- [x] `skills-src/gemini/gemini-skill-editor/SKILL.md` — checked-clean; runtime `build_bundle.py DEFAULT_SOURCES; reflection_corpus.py:615-693`
- [x] `skills-src/gemini/gemini-skill-improvement-planner/SKILL.md` — checked-clean; runtime `reflection_corpus.py:650-675; rule_enforcement registry`
- [x] `skills-src/gemini/gemini-task-contextualizer/SKILL.md` — fixed (including canonical path references); runtime `skill_paths.py:24-39`; briefing workflow and harness role names
- [x] `skills-src/opencode/opencode-advisor-board/SKILL.md` — fixed; runtime `seat_profile_codex.py:33`, `panel_invoker.py:13355` (jailed launch, single attempt), `panel_invoker.py:444` (memfd gate); issue qualification retained from prior commit
- [x] `skills-src/opencode/opencode-execute-detailed/SKILL.md` — fixed; runtime `publishing.py:2085; plan_manifest.py:339; skill_paths.py:24 (reflection root and absent CLI alias)`
- [x] `skills-src/opencode/opencode-execute-phase/SKILL.md` — fixed; runtime `plan_manifest.py:339`, `runner.py:11669`, `launcher.py`, `capability_registry.py:30-35`, `discovery.py:1432`, `git_ops.py:126`; API, closeout, route and root corrections
- [x] `skills-src/opencode/opencode-execute-phase/references/interactive-publication.md` — checked-clean; runtime `publication_mode.py`, `skill_paths.py`, `reflection_corpus.py`; command/flag and ownership contracts
- [x] `skills-src/opencode/opencode-execute-phase/references/worktree-pruning.md` — checked-clean; runtime `publication_mode.py`, `skill_paths.py`, `reflection_corpus.py`; command/flag and ownership contracts
- [x] `skills-src/opencode/opencode-phase-loop/SKILL.md` — fixed; runtime `cli.py:324,3340`, `runner.py:710`, `launcher.py:944`, `capability_registry.py:116`; qualified issue and corrected launcher/path claims
- [x] `skills-src/opencode/opencode-phase-roadmap-builder/SKILL.md` — fixed; runtime `roadmap_lint.py phase/goal/IF parsing; skill_paths.py:24 (correct harness root)`
- [x] `skills-src/opencode/opencode-plan-detailed/SKILL.md` — fixed; runtime `plan_manifest.py:95,327 and skill_paths.py:24 (artifact rule, typed handoff field, reflection root, absent CLI alias)`
- [x] `skills-src/opencode/opencode-plan-phase/SKILL.md` — fixed; runtime `plan_manifest.py:95,327; planner_validation.py:54; source validate_plan_doc.py:166-320 (lane index/task table and required headings)`
- [x] `skills-src/opencode/opencode-run-train/SKILL.md` — checked-clean; runtime `train_runner.py:340-380,3030 and cli.py run-train parser`
- [x] `skills-src/opencode/opencode-skill-editor/SKILL.md` — checked-clean; runtime `build_bundle.py DEFAULT_SOURCES; reflection_corpus.py:615-693`
- [x] `skills-src/opencode/opencode-skill-improvement-planner/SKILL.md` — checked-clean; runtime `reflection_corpus.py:650-675; rule_enforcement registry`
- [x] `skills-src/opencode/opencode-task-contextualizer/SKILL.md` — fixed (including canonical path references); runtime `skill_paths.py:24-39`; briefing workflow and harness role names

- [x] `skills-src/claude/claude-skill-editor/applied-plans.log` — checked-clean; runtime `historical application record; not a command or current runtime claim`
- [x] `phase-loop-skills/README.md` — checked-clean; runtime `skill_install.py install_skills; skill_paths.py HARNESS_DEFAULT_SKILL_ROOTS; cli.py install parser`

Cross-cutting correction: legacy dotfiles-only protocol/runtime-state paths now point to the repo protocol (and installed package copy) and current `models` / `skill_paths` modules.

## Validation

- Locked environment: `uv sync --locked` in `phase-loop-runtime`; `consiliency_contract` imports.
- Both supported regeneration scripts completed; 11 neutral skills / 48 installed bundle directories.
- All 90 source files and the hand-authored bundle README have dispositions. Generated files are covered by regeneration and byte parity.
- Final serial, timeout-bounded parity, bundle drift and launch-spec checks: 17 passed.
- Required launch-spec golden regenerated: only two injected prompt strings changed; golden check: 1 passed.
- Entry-doc check: 8 entry documents clean.
- Docs audit against origin/main: exit 0, no findings; freshness evaluation skipped because the changed files match no freshness surface.
- Python helper executable ASTs (docstrings excluded) and shell command lines unchanged against origin/main. No runtime behavior edits.
- Whole-suite checks remain with hosted CI; no local heavy suite or test interruption.

Runtime-data observation: `build_bundle.PRESERVE_LITERALS` does not recognize the current Claude regular-tier literal, and its preservation test requires an old display name to occur in prose. Source guidance resolves `CLAUDE_REGULAR_MODEL` and labels the old attribution as historical; runtime/test registry changes are outside this docs-only slice.

Ad hoc parser verification passed for all three non-Claude phase templates. The planning examples include both task bullets consumed by `plan_ir._task_set` and the task tables consumed by the shipped document validator.

## Cross-review edits B1–B5

Rebased onto `origin/main` at `4a4bec079f32bbac4e224987583dc4e6586bf5ac` after the APPROVE-WITH-EDITS review of `6913f247`.

- B1: documented Channel as the interactive default (`default_channel`), explicit CI routing and opt-in Agent View, matching `launcher.resolve_claude_route`.
- B2: restored `EXECUTE_MAX_PARALLEL_LANES=4` in both references; no default behavior change.
- B3: reconciled numeric documentation lanes, optional repo catalogs, and warning-only `.gitignore` coverage.
- B4: swept source prose and embedded snippets to the real `phase_loop_runtime.handoff_path.resolve_handoff_path` module.
- B5: removed the release pin and uv-build claim, corrected agy `-p`, removed the dangling rebase instruction, and documented identity inputs. `discovery.repo_identity` supplies repo hash and branch slug; the run ID comes from the active runner or a unique manual-run allocation.
- Regenerated 11 neutral skills and 48 packaged skill directories with both supported tools. Launch-spec golden regeneration produced no further changes.
- Serial targeted checks under `timeout`: 17 passed, including bundle parity, drift and launch-spec checks. No executable behavior changes.

## Automated review P2: optional planning review contract

- Updated all 12 roadmap-builder, plan-phase and plan-detailed entry skills to use `phase-loop advisor-board "$REVIEW_BUNDLE" --advisory --json > "${ARTIFACT_PATH}_reviews.md"` for requested external feedback.
- The shared planning-review procedure stages the exact `assets/review_prompt.md` bytes as `## Panel charter`, followed by the exact roadmap/plan bytes under `## Planning artifact`. `cli._advisor_board_command` stages `ADVISORY_CONTRACT` as the authoritative brief; the rubric stays in the bundle, not in that instruction frame.
- Kept this optional pre-implementation advice separate from the gating plan-landing review; `--advisory` refuses `--landing-tier`. Native-fill emit and invoke retain the advisory flag and the same bundle.
- Updated the roadmap handoff and phase-planning interactive reference commands. Shared procedures are harness-agnostic assets, preserving the existing harness-only reference layout.
- Validation: 80 targeted tests passed serially under timeout (parity, drift, launch-spec golden and advisory CLI contract tests). Executed the exact documented bundle recipe and checked CLI parsing for all 12 packaged planner skills; rubric/document bytes preserved. Entry-doc check: 8 clean. No provider review launched and no runtime code changed.

- [x] `skills-src/claude/claude-phase-roadmap-builder/assets/external-review.md` — fixed; `cli.py:_advisor_board_command`, `advisor_board/advisory_contract.py:ADVISORY_CONTRACT`; shared advisory bundle procedure.
- [x] `skills-src/claude/claude-plan-phase/assets/external-review.md` — fixed; same runtime contract and exact bundle recipe verified.
- [x] `skills-src/claude/claude-plan-detailed/assets/external-review.md` — fixed; same runtime contract and exact bundle recipe verified.

Current source inventory: 93 files, all with dispositions; generated copies remain covered by regeneration and parity.

## Hosted pytest regressions from run 42571685651

- Restored the literal policy contract `` `claude` TUI `` while retaining print support and the accuracy corrections. Changed “jailed Codex path” to the concrete `` jailed `codex` path `` so neutralization cannot turn it into “jailed Harness path.” All 16 source/generated/package sections are now byte-identical.
- Traced the executor golden mismatch to the audit's intentional injected-text corrections: protocol paths and runtime-state/resolver references (commit `35d77224`), plus pytest selector, awaiting-closeout and manifest API guidance (commit `661d89fd`). The trailing “child launch.” phrase itself was unchanged; the test compares the complete string.
- Kept those accuracy fixes. Added `pre_1943_skill_accuracy_audit.json` and the next exact two-string restoration step in the existing historical golden test. The active launch-spec golden already contains the correct current text; older fixtures, all other argv/model/schema fields, and the final historical digest remain frozen.
- Expanded the targeted set with `test_skill_liveness_contract.py` and `test_executor_exited_without_closeout_785.py`. All six targeted files ran serially under `timeout`: **201 passed**. Both supported generators completed; all 16 liveness sections matched byte-for-byte.
