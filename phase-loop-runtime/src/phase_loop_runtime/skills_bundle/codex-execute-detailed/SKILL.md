---
name: codex-execute-detailed
description: "Harness bounded-plan executor for one detailed implementation plan with verification, acceptance reduction, and mandatory reflection closeout."
---

# Harness Execute Detailed

Executes one detailed plan artifact produced by `<harness>-plan-detailed`. Use
this when one Harness thread should implement a bounded plan end to end without
phase lanes or cross-harness dispatch.

## Core Rules

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots,
handoff roots, helper roots, and reflection roots.

- Read the detailed plan artifact before editing.
- Optionally read `$(phase-loop skill-paths handoff-root --repo .)/<harness>-plan-detailed/latest.md` when no
  explicit plan path is supplied, and only trust it if `from:` is
  `<harness>-plan-detailed`, the repo fields match the current repo, and the
  artifact path resolves under the current repo root.
- Preserve user work. Never revert changes you did not make.
- Use `apply_patch` for manual edits.
- Keep implementation bounded to the intended outcome and acceptance criteria; record permitted deviations under Workflow step 6.
- Treat ignored, private, raw-data, credential, and evidence-source files as
  read-protected unless the detailed plan explicitly allowlists the exact path
  or glob for read access.
- Git safety invariant: never commit to `main` or a protected branch, never commit from
  a dirty primary checkout, and never commit/push onto a branch this run does not own (a
  shared or pre-existing colleague branch). When executing a plan, publishing a PR from a
  dedicated branch is the default outcome (see the Workflow + "## Publication") unless a
  runner owns closeout, or the user asked for local-only, planning-only, or no-publication
  work, or verification failed. Never merge, force-push, reset, delete a publication
  branch/worktree holding unmerged work, or run other destructive git commands without
  explicit instruction.

## Inputs

- Plan path: explicit detailed plan artifact, or the latest valid
  `$(phase-loop skill-paths handoff-root --repo .)/<harness>-plan-detailed/latest.md` artifact.
- Optional handoff: repo-local handoff from `<harness>-plan-detailed`.

## Workflow

1. Resolve the repo root and detailed plan artifact.
2. Run `git status --short --untracked-files=all` and keep the starting dirty
   paths for closeout comparison.
3. Read the plan artifact in full.
4. Validate that it contains non-empty `## Changes`, `## Verification`, and
   `## Acceptance criteria` sections.
5. Best-effort mark the detailed plan manifest entry as `executing` through
   `phase_loop_runtime.plan_manifest.update_lifecycle`
   after plan validation and before source edits. Use `by=<harness>-execute-detailed`
   and metadata that identifies the run and plan artifact. Manifest lifecycle
   failures emit ledger/reflection warnings only and do not abort execution
   during the dual-mode window.
6. **Establish the safe working tree BEFORE editing** (unless a runner owns closeout — see step 2 / the Git safety invariant): resolve a fresh base ref (`origin/<default-branch>` after fetch, or an explicit merge target; never a stale local `main`) and select the working tree — reuse the current branch only if it is clean, non-protected, AND owned by this run; otherwise (`main`/a protected branch, a shared/foreign branch, or a dirty primary checkout) create a worktree+branch off the base: `git worktree add <path> -b <branch> <base>` under `/mnt/workspace/worktrees/<project>-<branch-slug>` if `/mnt/workspace` exists, else a repo sibling `../<project>-<branch-slug>`. Do ALL editing, the `git status` snapshots, the dirty-path classification, and verification in that tree — never on `main`/protected/dirty/shared. Then apply the `## Changes` section in declared order. Use `apply_patch` for manual edits.
   If satisfying acceptance criteria needs an unnamed file or behavior, proceed
   only within existing authority on paths that are not protected, ignored,
   private or owned by another run. Record the path, reason and acceptance
   criterion in the closeout and verification evidence as a bounded deviation;
   include it in caller-owned publication paths before admission. Stop if it
   changes the intended outcome or crosses a write boundary. Runner-owned lane
   scopes remain binding. Never rewrite an admitted publication transaction;
   use the supported scope-correction route when applicable.
7. Run every command in `## Verification` unless unsafe, unavailable, or blocked
   by missing credentials. Report each command with pass/fail status.
8. Compare the final state against each item in `## Acceptance criteria` and
   report satisfied or unmet status.
   If the plan names an outcome served, observe it on the real target within existing authorization and required checks. This grants no new access, deployment, credential or network authority. Report the state reached and what was seen; if observation is unavailable here, say why and who can observe it. Tests alone do not establish the outcome.
9. Run `git status --short --untracked-files=all` and classify every dirty path
   as plan-owned (including recorded permitted deviations), pre-existing unrelated, or non-plan output.
10. If the diff touches a user-visible public surface (CLI flags, exported
    symbols, config/openapi schema, contract docs, `README.md`, `CHANGELOG.md`),
    record a `doc_delta_decision` in the closeout: `docs_updated`,
    `docs_follow_up_filed`, or `no_doc_delta` (state why). This is the input the
    autonomy-first doc-delta review gate checks; it defaults to warn (recorded,
    non-blocking) and is satisfiable by the agent with no human.
11. When reporting `verification_status=passed`, attach the verification
    artifact (`artifact_paths.verification` or `verification_artifact_path`); if
    the change has no executable verification, record a
    `verification_evidence_opt_out` reason (`no_executable_verification`,
    `verification_deferred_to_later_phase`, or `operator_attested_manual`). This
    is the input the verification-evidence review gate checks (warn by default).

## Failure Diagnostics

Report newly discovered prerequisites with their source: an owner instruction, standing rule, reproduced defect, or concrete harm and its cheapest existing control. Otherwise record them as LATER in the closeout and continue authorized work. At the existing one-repair bound, retain the stop and explain whether the failed check protects the outcome or a blocking requirement. Evidence is not waived: rerun the check or follow the required plan-amendment route before changing its verdict.

- `verification failed`: a command from `## Verification` failed after one local
  diagnosis and repair attempt, or the failure is outside the detailed plan's
  scope.
- `acceptance criterion unmet`: a required `## Acceptance criteria` item is not
  satisfied, or the detailed plan lacks `## Changes`, `## Verification`, or
  `## Acceptance criteria`.
- `dirty worktree from non-plan output`: closeout finds a dirty path that was
  not pre-existing and is not produced by the detailed plan's declared changes or recorded permitted deviations.
- `publication blocked`: a publication precheck failed (no remote / no push auth / no `gh` /
  branch-name collision / push rejected / unresolved base ref), or publishing would otherwise
  require committing to `main`/a protected branch or a branch this run does not own. Verified
  work is preserved locally on a safe branch/worktree; report what blocked the PR.


## Runner Verification Evidence

Before reporting a successful closeout, require the runner-owned verification artifact. The closeout must name `verification_artifact_path`, quote the artifact summary line, and must not report `verification_status=passed` unless that artifact exists and supports the executed work. Treat dependency-manifest install refresh and the full suite before closeout as runner-enforced expectations, not optional narrative checks. A blocked gate may be re-verdicted only by rerunning the originally specified runner check; proxy evidence requires a roadmap or plan amendment before the verdict changes.

## Closeout

Report the outcome served, observed state and target (or observation limitation
and responsible observer), recorded deviations and prerequisite dispositions.

### Manifest lifecycle

During closeout, best-effort call `phase_loop_runtime.plan_manifest.update_lifecycle` with `completed` when verification and acceptance passed, or `failed` when verification failed, acceptance was unmet, or closeout found non-plan output. Include verification metadata, reflection metadata, dirty-path classification, and the final diagnostic in the lifecycle event. Manifest lifecycle failures are non-fatal during the dual-mode window: emit a ledger warning, record the failure in the mandatory reflection, and preserve the existing detailed executor closeout.

Before final response, write a reflection for every non-trivial run. Write it to
`$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-execute-detailed)/<repo_hash>/<branch_slug>/<run_id>.md`.
The reflection must include `## Run context` with skill name, ISO timestamp,
repo, branch, commit, artifact path, and `Skills read this run:` (only skills
whose `SKILL.md` was actually opened, not ones merely mentioned), followed by
`## What worked`,
`## What didn't`, and `## Improvements to SKILL.md`. Skip only when no artifact
was executed, no edit was made, and no decision was made.

Final response must include the detailed plan artifact path, changed files,
verification command results, acceptance-criteria status, final dirty-path
classification, and next action or blocker.

In the final response, handoff, and any PR/issue body or commit message this run writes, reference issues and PRs as `repo#N` (or `owner/repo#N`), never a bare `#N`; the fleet is multi-repo, so a lone number is ambiguous.


## Publication

After a verified implementation, publishing a PR from the working tree established in
Workflow step 6 is the default outcome — under the Git safety invariant in Core Rules.
Defer entirely if a runner / pipeline owns closeout (a phase-loop-runner-driven or adapter
run, or an explicit runner-owned-closeout instruction): the runner owns commit and closeout.
Do NOT infer "runner owns closeout" from `verification_artifact_path` — every closeout
records it; it does not signal a runner. The following applies for human-invoked plan
execution.

Before composing the PR, read [PR writing](references/pr-writing.md). Review the
final implementation diff, including owned worktree changes the adapter will commit,
and the verification artifact. Supply a meaningful commit subject (the broker uses
it as the PR title) and the composed body. Resolve the Git common directory with
`git rev-parse --path-format=absolute --git-common-dir`; persist the body as
`<git-common-dir>/phase-loop-pr-text/<run-id>/body.md` in private Git state outside
checked-out source and the linked worktree (directory 0700, file 0600). Record its
path and SHA-256 in the local handoff; do not stage it. Reuse the exact bytes on
retry; do not reformat an admitted transaction.

Call `phase_loop_runtime.publishing.publish_human_invoked_from_worktree(repo,
owned_paths, plan_path=<plan>, verification_artifact_path=<artifact>, draft=<intent>,
pr_body=<body>, commit_message=<subject>)`
(IF-0-P1-1 — the supported human publication adapter), supplying the worktree root, the
plan's owned paths plus recorded permitted deviations, the exact detailed plan and verification artifact, and the draft/ready
intent:
- `draft=True` when dependencies remain or verification was partial/skipped;
- `draft=False` when verification is complete (skipped or partial verification never opens
  a ready PR).

The adapter authenticates the repository receipt and ACTIVE authority, binds the plan and
verification-artifact digests into a durable publication checkpoint outside the worktree,
and then performs the complete agent-harness#28 flow through the broker-only primitive:

1. **Preflight.** Confirms the branch is non-protected, non-main, and not in a
   dirty/unowned state; confirms a remote, push auth, and the `gh` CLI. A preflight
   failure returns `{status: "publication_blocked", reason: ...}` — keep the committed
   work on the safe branch/worktree and STOP at publish with `publication blocked`;
   never on `main`/a protected branch, and never imply a PR exists.
2. **Stage + audit.** Stages only owned paths (`git add -- <paths>`, never `git add -A`),
   audits the staged set (rejects any ignored, private, raw-data, credential, or `.env`
   path; runs `git diff --cached --check`), and fails closed on any violation — path-scoping
   alone does not catch a secret inside an owned file; the read-protection rules and this
   audit are the backstop.
3. **Commit + push.** Commits the audited diff and pushes without force. A rejected push
   (divergent / non-fast-forward / branch protection) returns `publication_blocked` — never
   force-push or merge to resolve it.
4. **Open the PR.** The broker supplies the commit-derived title and composed body
   explicitly, adding `--draft` when requested.

Returns `{status: "published", branch, head_sha, pr_url}` on success (IF-0-P1-1; report
`pr_url` in the final response and include `head_sha` in the handoff for downstream
consumers). Returns `{status: "publication_blocked", reason: <slug>}` on any violation —
report `publication blocked` with the reason and the returned `handoff`, then stop. Never
construct authority preimages, receipts, bootstrap claims, or checkpoint roots by hand.

## Worktree lifecycle — prune after merge (standing rule)

**Prune MERGED worktrees at closeout — a sweep, not "delete the tree you're standing in." The current run's own worktree is KEPT (its PR has not merged yet); never leave merged or abandoned worktrees behind.** The worktree established for the run (under `/mnt/workspace/worktrees/<project>-<branch>`, or the repo-sibling fallback) must NOT be pruned at closeout — the PR was just opened and the branch is still unmerged; pruning here would discard unmerged work, which the Git safety invariant forbids. Keep it until the PR merges. Left unpruned across runs, these sibling worktrees accumulate without bound on the shared workspace volume.

The prune is a later sweep, gated on a SAFE criterion, never a blind delete:

- **SAFE to prune** — the branch is MERGED (`git merge-base --is-ancestor <branch> origin/main` after a fetch, OR `gh pr view <branch> --json state -q .state` reports `MERGED`) **AND** the tree is CLEAN (`git -C <path> status --porcelain` is empty). Then `git worktree remove --force <path>` and `git branch -D <branch>` (the ref is dead once merged to `origin`).
- **KEEP** — unmerged (no merged PR, work not on `origin/main`) or dirty. This is why the current run's own worktree is kept at closeout.

**Permission-locked fallback (gotcha).** A worktree whose `node_modules`/build output was installed under a **different uid** (CI-offload / rootless-docker) is permission-locked: `git worktree remove --force` and plain `rm -rf` FAIL with `Permission denied`. Fall back to `sudo rm -rf <path>` (or re-run as the installing uid), then `git worktree prune`, then `git branch -D <branch>`. A permission-denied removal is still SAFE — do not reclassify it as KEEP.
