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
- Do not add unrelated refactors, speculative validation, or broad cleanup.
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
   paths for closeout comparison. If step 6 creates a
   new worktree, run this again there and use that list instead.
3. Read the plan artifact in full.
4. Validate that it contains non-empty `## Changes`, `## Verification`, and
   `## Acceptance criteria` sections.
5. Best-effort mark the detailed plan manifest entry as `executing` through
   `phase_loop_runtime.plan_manifest.update_lifecycle`
   after plan validation and before source edits, in the working tree that step 6 selects:
   create that tree first and pass it as `repo`. Closeout must use the same tree, because an
   entry still `committed` there cannot move to `completed` or `failed`. Use `by=<harness>-execute-detailed`
   and metadata that identifies the run and plan artifact. Manifest lifecycle
   failures emit ledger/reflection warnings only and do not abort execution
   during the dual-mode window.
6. **Establish the safe working tree BEFORE editing** (unless a runner owns closeout — see the Git safety invariant / "## Publication"): resolve a fresh base ref (`origin/<default-branch>` after fetch, or an explicit merge target; never a stale local `main`) and select the working tree — reuse the current branch only if it is clean, non-protected, AND owned by this run; otherwise (`main`/a protected branch, a shared/foreign branch, or a dirty primary checkout) create a worktree+branch off the base: `git worktree add <path> -b <branch> <base>` at `<root>/<project>-<branch-slug>`.
   `<root>` is `$WORKTREE_ROOT` if set, else `$HOME/workspace/worktrees` if `/etc/consiliency/team-host` exists, else `/mnt/workspace/worktrees` if `/mnt/workspace` exists, else the repo's parent directory. Do ALL editing, the `git status` snapshots, the dirty-path classification, and verification in that tree — never on `main`/protected/dirty/shared. Then apply the `## Changes` section in declared order. Use `apply_patch` for manual edits.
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
    symbols, config/openapi/protobuf schema, contract docs, `README.md`, `CHANGELOG.md`, release notes),
    record a `doc_delta_decision` in the closeout: `docs_updated`,
    `docs_follow_up_filed`, or `no_doc_delta` (state why). This is the input the
    autonomy-first doc-delta review gate checks; it defaults to warn (recorded,
    non-blocking) and is satisfiable by the agent with no human.
11. When reporting `verification_status=passed`, attach the verification
    artifact (`artifact_paths.verification` or `verification_artifact_path`).
    Without that artifact, do not report `passed`; see
    `## Runner Verification Evidence`.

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

Before reporting a successful closeout, require the runner-owned verification artifact. In a human-invoked run no runner creates it: call `phase_loop_runtime.verification_evidence.run_verification(repo, run_dir, commands, suite_command, env_refresh, timeout_s)` with the plan's commands as argument lists and a Git-ignored `run_dir` inside the worktree, such as `.phase-loop/runs/<run-id>` (confirm with `git check-ignore`). It writes `verification.json` there; pass that path as `verification_artifact_path`.

The closeout must name `verification_artifact_path`, quote the artifact summary line, and must not report `verification_status=passed` unless that artifact exists and supports the executed work. Treat dependency-manifest install refresh and the full suite before closeout as runner-enforced expectations, not optional narrative checks. A blocked gate may be re-verdicted only by rerunning the originally specified runner check; proxy evidence requires a roadmap or plan amendment before the verdict changes.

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
First run `phase-loop publication-mode --repo .` in that worktree and read the
`publication_mode=` value. Ignore its `PUBLICATION_ACTION:` line here: it describes the
interactive execute-phase route, and on this route only the adapter pushes and opens the PR.
Never run `git push`, `gh pr create` or `gh pr ready` by hand. The adapter
does not change an existing PR's draft status; a person marks it ready. If the mode is `none`, or the
command fails or is missing, do not call the adapter; report the work as unpublished. If the
mode is `draft-only`, always pass `draft=True`.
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
pr_body=<body>, commit_message=<subject>, base=<base-branch>)`, where `<base-branch>` is the
base chosen in Workflow step 6 without `origin/` (the default is `main`)
(IF-0-P1-1 — the supported human publication adapter), supplying the worktree root, the
complete list of this run's changed files, the exact detailed plan and verification artifact, and the
draft/ready intent. `owned_paths` must name every file the branch changes relative to
`origin/<base-branch>`, already committed or not: the plan's changes, recorded permitted
deviations, a committed plan file, and `plans/manifest.json` if a lifecycle update changed it.
If the branch or the working tree changes any other file, or a listed file also holds changes that
do not belong to this plan, STOP with `publication blocked`; do not list or publish them.
Give exact repo-relative file paths, including the old path of a deleted or renamed file.
Do not stage a removal yourself with `git rm` or `git mv`. Delete or rename the file in the
working tree only, after you check that this loses no edits and overwrites no file, on disk or in
Git's index, and let the adapter stage it. Its `git add` fails, or tracks the file again, on a path that has already left
Git's index:
- if the removal is staged but not committed, STOP with `publication blocked`. Do not unstage it:
  that could lose other staged work, or publish a file that is still on disk. An earlier blocked
  call of the adapter can also leave a removal staged; the user decides how to clear it;
- if the removal is already committed, list the nearest parent directory that still has a tracked
  file, in place of the old path, and still list every other changed file. Do this only if the
  plan owns every change in that directory, committed or not. If it does not, or only the
  repository root is left, STOP with `publication blocked`.

If none of the listed files has an uncommitted change, a new publication returns
`nothing_staged`; STOP with `publication blocked`. Finish all edits before the call; the adapter
refuses if Git reports any other unstaged or untracked file.
Set the intent:
- `draft=True` when dependencies remain or verification was partial/skipped;
- `draft=False` only when verification is complete and passed. The adapter does not enforce
  this: it hashes the verification artifact but does not read its result.

The adapter authenticates the repository receipt and ACTIVE authority, binds the plan and
verification-artifact digests into a durable publication checkpoint outside the worktree,
and then performs the complete agent-harness#28 flow through the broker-only primitive:

1. **Preflight.** Refuses a detached HEAD, a branch named `main`, `master`, `develop` or
   `release`, a missing or unsupported GitHub `origin`, a `gh` CLI that is not logged in, and
   committed branch changes missing from `owned_paths`. It does not check branch ownership, other
   protected branches or push permission; settle those in step 6. A preflight
   failure returns `{status: "publication_blocked", reason: ...}` before the call commits
   anything — keep the uncommitted work in the safe worktree and STOP at publish with `publication blocked`;
   never on `main`/a protected branch, and never imply a PR exists.
2. **Stage + audit.** Stages only owned paths (`git add -- <paths>`, never `git add -A`),
   audits the staged set (rejects a path outside `owned_paths`, and a file whose
   name contains `private`, `secret`, `credential` or `.key`, or starts with `.env`, except
   some Python and TypeScript source that passes a secret scan; runs `git diff --cached --check`; an untracked ignored path already fails at
   `git add`), and fails closed on any violation. It checks file names only, not directory
   names, and does not recognise raw-data or evidence files, so leave such files out of
   `owned_paths` yourself — path-scoping
   and file-name checks do not catch a secret inside an owned file. Read the complete diff of
   `owned_paths`, including untracked files, for secrets yourself before calling the adapter.
3. **Commit + push.** Commits the audited diff and pushes without force. Before the call, run
   `git ls-remote --heads origin`, which must succeed; the adapter does not check the name.
   The branch name must be free or already belong to this run. No other branch may be one of its
   parent paths or lie below it: with `docs` on the remote, Git refuses `docs/x`, and the reverse.
   If any of this does not hold, STOP before the call and report it.
   A rejected push (divergent / non-fast-forward /
   branch protection) returns `publication_blocked` with
   `terminal_state: "outcome_ambiguous_blocked"`. That blocks publishing for this repository
   until an operator resolves it as the returned `handoff` directs, and a retry cannot succeed
   before then — never force-push or merge to resolve it.
4. **Open the PR.** The broker supplies the commit-derived title and composed body
   explicitly, adding `--draft` when requested.

Returns `{status: "published", branch, head_sha, pr_url}` on success (IF-0-P1-1; report
`pr_url` in the final response and include `head_sha` in the handoff for downstream
consumers). Returns `{status: "publication_blocked", reason: <slug>}` on any violation —
report `publication blocked` with the reason and the returned `handoff`, then stop. Never
construct authority preimages, receipts, bootstrap claims, or checkpoint roots by hand.

## Worktree lifecycle — prune after merge (standing rule)

**Prune MERGED worktrees at closeout — a sweep, not "delete the tree you're standing in." The current run's own worktree is KEPT (its PR has not merged yet); never leave merged or abandoned worktrees behind.** The worktree established for the run (at the `<root>/<project>-<branch-slug>` path from Workflow step 6) must NOT be pruned at closeout — the PR was just opened and the branch is still unmerged; pruning here would discard unmerged work, which the Git safety invariant forbids. Keep it until the PR merges. Left unpruned across runs, these sibling worktrees accumulate without bound on the shared workspace volume.

The prune is a later sweep, gated on a SAFE criterion, never a blind delete:

- **SAFE to prune** — never the primary checkout or the current run's own worktree; the branch is MERGED, the tree is CLEAN **AND** the worktree is INACTIVE:
  - MERGED: the local tip is in the commit that `git ls-remote origin refs/heads/main` reports now (the local `origin/main` can be wrong and is not proof), OR `gh pr view <branch> --json state,headRefOid` reports `MERGED` and the local tip equals `headRefOid` or is an ancestor of it. Any other tip means the branch name was reused for new commits: KEEP.
  - CLEAN: `git -C <path> status --porcelain --untracked-files=normal` is empty. Without that option, a Git config that hides untracked files makes a dirty tree look clean.
  - INACTIVE: no worktree, index or HEAD lock, no `.keep` file, no process found with its working folder inside it, and no change to its HEAD, index or top folder in the last 24 hours. A new branch with no commits yet also passes the MERGED test, so never skip this check.
  Prune with the installed helper, not by hand. It makes these checks itself and deletes a branch only while its tip is still the proven one; `git branch -D` does not check the tip. Run `bash "$(phase-loop skill-paths bundle-root --harness=<harness>)/<harness>-execute-phase/scripts/prune_merged_worktrees.sh" --min-age-hours 24` (`--dry-run` previews; use a larger number if `PHASE_LOOP_WORKTREE_MIN_AGE_HOURS` sets one). It checks origin's `main` only: if the repository's default branch has another name, or the helper is missing, prune nothing and report the worktrees.
- **KEEP** — unmerged (no merged PR for this tip, work not on origin's `main`), dirty, locked, in use, recently active, or containing another `.git` entry or a file named `HEAD` (another worktree, clone or submodule), holding a submodule's files or repository, and when a check could not run. While `core.worktree` is set for any checkout of the repository, the helper keeps every worktree. The helper prints the reason. This is why the current run's own worktree is kept at closeout.

**Permission-locked fallback (gotcha).** A worktree whose `node_modules`/build output was installed under a **different uid** (CI-offload / rootless-docker) is permission-locked: `git worktree remove` and plain `rm -rf` FAIL with `Permission denied`. On that error only, the helper uses `sudo -n rm -rf` for a path strictly under its approved worktree base (`PHASE_LOOP_WORKTREES_BASE`, by default the parent of the current worktree). Git has already removed the worktree's administrative entry by then. Do not run `sudo rm -rf` or `git branch -D` by hand. If the helper refuses, keep the worktree and the branch and report it.
