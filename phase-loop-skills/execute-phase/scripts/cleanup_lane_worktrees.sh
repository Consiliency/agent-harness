#!/usr/bin/env bash
# cleanup_lane_worktrees.sh — Remove lane worktrees matching a branch glob pattern.
#
# Usage:
#   cleanup_lane_worktrees.sh [--dry-run] [branch_pattern]
#   cleanup_lane_worktrees.sh [branch_pattern] [--dry-run]
#
# Defaults:
#   branch_pattern = 'worktree-*'
#
# Options:
#   --dry-run   Print PRUNE/KEEP decisions without removing worktrees or deleting
#               branches (Consiliency/agent-harness#1354).
#
# Behavior:
#   - Lists all git worktrees via `git worktree list --porcelain`.
#   - Never removes the primary checkout or the orchestrator's current worktree
#     (anchor).
#   - For each other worktree whose branch matches `branch_pattern` (bash glob):
#       * REFUSE to remove if `git -C <path> status --porcelain` is non-empty
#         (untracked files included). A lane worktree with uncommitted
#         work has not been fully merged; removing it destroys that work
#         irrecoverably (agent-harness#1300).
#       * In `--dry-run` mode: log PRUNE without modifying the worktree or branch.
#       * Otherwise `git worktree remove --force <path>`
#       * If the branch also matches 'worktree-*' or 'phase/*/sl-*',
#         `git branch -D <branch>` (salvage footgun: -D, not -d).
#   - Never blocks the phase: exit 0 even on individual cleanup failures;
#     each failure is logged to stderr. Exits 2 on invalid CLI arguments.
#
# Rationale: Step 7 post-merge cleanup. Keeps human-named branches intact
# (skills/*, feature/*, fix/*) even when accidentally matched by glob, and keeps
# any worktree holding uncommitted work regardless of branch name. Matching the
# pattern authorizes removal of a *finished* lane, never of unsaved work.

set -uo pipefail

DRY_RUN=0
pattern=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --)
            shift
            if [[ $# -gt 0 ]]; then
                if [[ -n "$pattern" ]]; then
                    echo "cleanup_lane_worktrees: unexpected extra argument: $1" >&2
                    exit 2
                fi
                pattern="$1"
                shift
            fi
            if [[ $# -gt 0 ]]; then
                echo "cleanup_lane_worktrees: unexpected extra argument: $1" >&2
                exit 2
            fi
            ;;
        -*)
            echo "cleanup_lane_worktrees: unknown option: $1" >&2
            exit 2
            ;;
        *)
            if [[ -n "$pattern" ]]; then
                echo "cleanup_lane_worktrees: unexpected extra argument: $1" >&2
                exit 2
            fi
            pattern="$1"
            shift
            ;;
    esac
done

pattern="${pattern:-worktree-*}"

# Resolve orchestrator's anchored worktree and primary checkout so we never delete either.
orch_root=""
orch_real=""
if orch_root="$(git rev-parse --show-toplevel 2>/dev/null)"; then
    orch_real="$(realpath -m -- "$orch_root" 2>/dev/null || printf '%s' "$orch_root")"
fi
primary_root="$(git worktree list --porcelain 2>/dev/null | awk '/^worktree /{sub(/^worktree /,""); print; exit}')"
primary_real=""
if [[ -n "$primary_root" ]]; then
    primary_real="$(realpath -m -- "$primary_root" 2>/dev/null || printf '%s' "$primary_root")"
fi

removed=0
would_remove=0
skipped=0

while IFS= read -r path; do
    [[ -z "$path" ]] && continue
    path_real="$(realpath -m -- "$path" 2>/dev/null || printf '%s' "$path")"
    # Skip orchestrator's anchor and primary checkout.
    if [[ ( -n "$orch_real" && "$path_real" == "$orch_real" ) || ( -n "$primary_real" && "$path_real" == "$primary_real" ) ]]; then
        skipped=$((skipped + 1))
        continue
    fi
    # Resolve this worktree's branch.
    branch="$(git -C "$path" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '')"
    if [[ -z "$branch" || "$branch" == "HEAD" ]]; then
        # Detached HEAD worktree — skip.
        skipped=$((skipped + 1))
        continue
    fi
    # Apply the branch pattern.
    # shellcheck disable=SC2053
    if [[ "$branch" != $pattern ]]; then
        skipped=$((skipped + 1))
        continue
    fi
    # Refuse to remove a worktree with uncommitted work. `--untracked-files=normal`
    # overrides `status.showUntrackedFiles=no` so untracked artifacts are always seen:
    # an untracked file may be the only copy, and `--force` would discard it.
    if ! wt_status="$(git --no-optional-locks -C "$path" status --porcelain --untracked-files=normal 2>/dev/null)"; then
        echo "cleanup_lane_worktrees: could not read status for $path (branch=$branch), skipping" >&2
        skipped=$((skipped + 1))
        continue
    fi
    if [[ -n "$wt_status" ]]; then
        echo "cleanup_lane_worktrees: KEEP $path (branch=$branch) — dirty tree, $(printf '%s\n' "$wt_status" | grep -c .) uncommitted path(s)" >&2
        skipped=$((skipped + 1))
        continue
    fi
    # Respect git worktree locks before reporting --dry-run PRUNE or calling remove.
    wt_git_dir="$(git -C "$path" rev-parse --path-format=absolute --git-dir 2>/dev/null || true)"
    if [[ -z "$wt_git_dir" ]]; then
        wt_git_dir="$(git -C "$path" rev-parse --git-dir 2>/dev/null || true)"
        [[ -z "$wt_git_dir" || "$wt_git_dir" == /* ]] || wt_git_dir="$path/$wt_git_dir"
    fi
    if [[ -z "$wt_git_dir" ]]; then
        echo "cleanup_lane_worktrees: KEEP $path (branch=$branch) — could not resolve git dir" >&2
        skipped=$((skipped + 1))
        continue
    fi
    if [[ -e "$wt_git_dir/locked" ]]; then
        echo "cleanup_lane_worktrees: KEEP $path (branch=$branch) — locked worktree" >&2
        skipped=$((skipped + 1))
        continue
    fi
    if [[ "$DRY_RUN" -eq 1 ]]; then
        echo "cleanup_lane_worktrees: PRUNE $path (branch=$branch) — clean tree (dry-run)"
        would_remove=$((would_remove + 1))
        continue
    fi
    # Remove the worktree.
    if git worktree remove --force "$path" 2>/dev/null; then
        removed=$((removed + 1))
    else
        echo "cleanup_lane_worktrees: failed to remove worktree $path (branch=$branch)" >&2
        continue
    fi
    # Delete the branch only if it's an auto-named pattern.
    if [[ "$branch" == worktree-* || "$branch" == phase/*/sl-* ]]; then
        if ! git branch -D "$branch" 2>/dev/null; then
            echo "cleanup_lane_worktrees: failed to delete branch $branch" >&2
        fi
    fi
done < <(git worktree list --porcelain | awk '/^worktree /{sub(/^worktree /,""); print}')

if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "cleanup_lane_worktrees: dry-run would_remove $would_remove, skipped $skipped"
else
    echo "cleanup_lane_worktrees: removed $removed, skipped $skipped"
fi
exit 0
