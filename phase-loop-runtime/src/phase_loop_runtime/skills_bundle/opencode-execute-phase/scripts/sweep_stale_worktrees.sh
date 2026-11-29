#!/usr/bin/env bash
# sweep_stale_worktrees.sh — prune stale claude-execute-phase worktrees from prior sessions.
#
# For each worktree, checks whether its HEAD commit has been incorporated into the
# current merge target (HEAD), its tree is clean, and it shows no signs of live or
# recent session activity. Worktrees that pass every gate are removed; everything
# else is kept and reported with an explicit KEEP reason.
#
# Decision rules (aligned with prune_merged_worktrees.sh and sweep_fleet_worktrees.sh):
#   MERGED   = `git merge-base --is-ancestor <worktree HEAD> HEAD`
#   CLEAN    = `git -C <path> status --porcelain` is empty (untracked files count as dirty).
#   INACTIVE = no git worktree/index/HEAD lock, no `.keep` pin, no live process with
#              cwd inside the worktree, and activity mtime (HEAD, index, root dir) is
#              at least `--min-age-hours` old (default 24; 0 disables the age check).
#   PRUNE    = MERGED and CLEAN and INACTIVE.
#   KEEP     = anything else: unmerged, dirty, locked/pinned, live cwd, or recent.
# The PRIMARY checkout and the invoking worktree are always skipped, never classified.
#
# A merged-but-dirty worktree is the common post-merge follow-up state: the commits
# are already on the target while uncommitted edits sit on top. Removing it destroys
# that work irrecoverably, so MERGED alone must never authorize removal (agent-harness#1300).
# Likewise, a freshly created clean worktree at HEAD can belong to an active peer
# session on a shared host (Consiliency/agent-harness#1354).
#
# Usage:
#   sweep_stale_worktrees.sh [--dry-run] [--min-age-hours N]
#
#   --dry-run            Print PRUNE/KEEP decisions (with KEEP reasons) without removing anything.
#   --min-age-hours N    Minimum inactivity age in hours (integer >= 0). Default:
#                        $PHASE_LOOP_WORKTREE_MIN_AGE_HOURS or 24. 0 disables age gating
#                        while keeping lock and live-cwd checks active.
#
# Exit code: 0 on success (even if nothing was pruned); 2 on invalid arguments;
#            non-zero on git errors.

set -euo pipefail

DRY_RUN=0
MIN_AGE_HOURS="${PHASE_LOOP_WORKTREE_MIN_AGE_HOURS:-24}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --min-age-hours)
      if [[ $# -lt 2 ]]; then
        echo "sweep_stale_worktrees: --min-age-hours requires a non-negative integer" >&2
        exit 2
      fi
      MIN_AGE_HOURS="$2"
      shift 2
      ;;
    --min-age-hours=*)
      MIN_AGE_HOURS="${1#--min-age-hours=}"
      shift
      ;;
    *)
      echo "sweep_stale_worktrees: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [[ ! "$MIN_AGE_HOURS" =~ ^[0-9]+$ ]]; then
  echo "sweep_stale_worktrees: invalid --min-age-hours value: $MIN_AGE_HOURS (expected integer 0..87600)" >&2
  exit 2
fi
# Normalize decimal (strip leading zeros so `08` is never parsed as invalid octal)
# and reject huge values before arithmetic multiplication by 3600 can wrap.
MIN_AGE_HOURS="${MIN_AGE_HOURS#"${MIN_AGE_HOURS%%[!0]*}"}"
MIN_AGE_HOURS="${MIN_AGE_HOURS:-0}"
if [[ "${#MIN_AGE_HOURS}" -gt 5 || "$MIN_AGE_HOURS" -gt 87600 ]]; then
  echo "sweep_stale_worktrees: --min-age-hours out of range: $MIN_AGE_HOURS (expected 0..87600)" >&2
  exit 2
fi

TOPLEVEL=$(git rev-parse --show-toplevel)
TOPLEVEL_REAL=$(realpath -m -- "$TOPLEVEL" 2>/dev/null || printf '%s' "$TOPLEVEL")

# primary_worktree — the PRIMARY (main) checkout: the FIRST `worktree ` record of
# `git worktree list --porcelain`. Git always lists the main tree first. Invoking
# this script from a linked worktree must not target the primary checkout.
primary_worktree() {
  git worktree list --porcelain | awk '/^worktree /{sub(/^worktree /,""); print; exit}'
}
PRIMARY=$(primary_worktree)
PRIMARY_REAL=$(realpath -m -- "$PRIMARY" 2>/dev/null || printf '%s' "$PRIMARY")

resolve_worktree_git_dir() {
  local wt="$1" gd
  gd=$(git -C "$wt" rev-parse --path-format=absolute --git-dir 2>/dev/null) || {
    gd=$(git -C "$wt" rev-parse --git-dir 2>/dev/null) || return 1
    [[ "$gd" == /* ]] || gd="$wt/$gd"
  }
  printf '%s' "$gd"
}

file_mtime_epoch() {
  local path="$1"
  stat -c %Y -- "$path" 2>/dev/null || stat -f %m -- "$path" 2>/dev/null
}

# newest_activity_mtime <wt> <git_dir> — prints the newest mtime epoch across the
# worktree's HEAD, root directory, and (unless genuinely absent via ENOENT) index.
# Fails closed (returns 1) if any required marker or existing index cannot be stat'd.
newest_activity_mtime() {
  local wt="$1" git_dir="$2"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c '
import os, sys
wt, git_dir = sys.argv[1], sys.argv[2]
mtimes = []
for req in (os.path.join(git_dir, "HEAD"), wt):
    try:
        mtimes.append(int(os.stat(req).st_mtime))
    except OSError:
        sys.exit(1)
idx = os.path.join(git_dir, "index")
try:
    mtimes.append(int(os.stat(idx).st_mtime))
except FileNotFoundError:
    pass
except OSError:
    sys.exit(1)
print(max(mtimes))
' "$wt" "$git_dir"
    return $?
  fi
  local newest="" req mtime
  for req in "$git_dir/HEAD" "$wt"; do
    mtime=$(file_mtime_epoch "$req" 2>/dev/null) || return 1
    [[ "$mtime" =~ ^[0-9]+$ ]] || return 1
    if [[ -z "$newest" || "$mtime" -gt "$newest" ]]; then
      newest="$mtime"
    fi
  done
  if [[ -e "$git_dir/index" || -L "$git_dir/index" ]]; then
    mtime=$(file_mtime_epoch "$git_dir/index" 2>/dev/null) || return 1
    [[ "$mtime" =~ ^[0-9]+$ ]] || return 1
    if [[ "$mtime" -gt "$newest" ]]; then
      newest="$mtime"
    fi
  fi
  printf '%s' "$newest"
}

# has_live_cwd_in_worktree <wt> — returns 0 iff any readable live process has its
# current working directory at or strictly under <wt>.
has_live_cwd_in_worktree() {
  local wt="$1" wt_real
  wt_real=$(realpath -m -- "$wt" 2>/dev/null || printf '%s' "$wt")
  if [[ -d /proc ]]; then
    if command -v python3 >/dev/null 2>&1; then
      python3 -c '
import os, sys
target = os.path.realpath(sys.argv[1])
prefix = target.rstrip("/") + "/"
for name in os.listdir("/proc"):
    if not name.isdigit():
        continue
    try:
        cwd = os.path.realpath(f"/proc/{name}/cwd")
    except OSError:
        continue
    if cwd == target or cwd.startswith(prefix):
        sys.exit(0)
sys.exit(1)
' "$wt_real"
      return $?
    fi
    local pid_dir cwd_real
    for pid_dir in /proc/[0-9]*; do
      [[ -L "$pid_dir/cwd" ]] || continue
      cwd_real=$(readlink -f -- "$pid_dir/cwd" 2>/dev/null) || continue
      if [[ "$cwd_real" == "$wt_real" || "$cwd_real" == "$wt_real"/* ]]; then
        return 0
      fi
    done
    return 1
  fi
  if command -v lsof >/dev/null 2>&1; then
    local cwd_real
    while IFS= read -r cwd_real; do
      [[ -n "$cwd_real" ]] || continue
      cwd_real=$(realpath -m -- "$cwd_real" 2>/dev/null || printf '%s' "$cwd_real")
      if [[ "$cwd_real" == "$wt_real" || "$cwd_real" == "$wt_real"/* ]]; then
        return 0
      fi
    done < <(lsof -a -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')
  fi
  return 1
}

NOW_EPOCH=$(date +%s)
PRUNED=0
KEPT=0
SKIPPED=0

# Collect worktree paths (skip the main checkout and invoking worktree)
while IFS= read -r wt; do
  [[ -n "$wt" ]] || continue
  wt_real=$(realpath -m -- "$wt" 2>/dev/null || printf '%s' "$wt")
  if [[ "$wt_real" == "$TOPLEVEL_REAL" || "$wt_real" == "$PRIMARY_REAL" ]]; then
    SKIPPED=$(( SKIPPED + 1 ))
    continue
  fi

  wt_sha=$(git -C "$wt" rev-parse HEAD 2>/dev/null) || {
    echo "WARN:  $wt — could not read HEAD, skipping" >&2
    continue
  }
  wt_branch=$(git -C "$wt" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "<detached>")

  if ! git merge-base --is-ancestor "$wt_sha" HEAD 2>/dev/null; then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — unmerged work"
    KEPT=$(( KEPT + 1 ))
    continue
  fi

  # MERGED. Refuse to remove a dirty tree: uncommitted work is unrecoverable once
  # the worktree is gone. `status --porcelain` reports untracked files too, which is
  # deliberate — an untracked artifact may be the only copy.
  if ! wt_status=$(git --no-optional-locks -C "$wt" status --porcelain --untracked-files=normal 2>/dev/null); then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — could not read status, refusing to remove" >&2
    KEPT=$(( KEPT + 1 ))
    continue
  fi
  if [[ -n "$wt_status" ]]; then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — dirty tree ($(printf '%s\n' "$wt_status" | grep -c .) uncommitted path(s))"
    KEPT=$(( KEPT + 1 ))
    continue
  fi

  # Liveness & recency gate (Consiliency/agent-harness#1354): a clean worktree at or
  # behind HEAD may belong to an active peer session that has not edited yet.
  if ! wt_git_dir=$(resolve_worktree_git_dir "$wt"); then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — could not resolve git dir, refusing to remove" >&2
    KEPT=$(( KEPT + 1 ))
    continue
  fi
  if [[ -e "$wt_git_dir/locked" ]]; then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — locked worktree"
    KEPT=$(( KEPT + 1 ))
    continue
  fi
  if [[ -e "$wt_git_dir/index.lock" || -e "$wt_git_dir/HEAD.lock" ]]; then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — active git lock"
    KEPT=$(( KEPT + 1 ))
    continue
  fi
  if [[ -e "$wt/.keep" ]]; then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — pinned (.keep)"
    KEPT=$(( KEPT + 1 ))
    continue
  fi
  if has_live_cwd_in_worktree "$wt"; then
    echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — active process cwd inside worktree"
    KEPT=$(( KEPT + 1 ))
    continue
  fi
  if [[ "$MIN_AGE_HOURS" -gt 0 ]]; then
    if ! wt_mtime=$(newest_activity_mtime "$wt" "$wt_git_dir"); then
      echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — could not read activity mtime, refusing to remove" >&2
      KEPT=$(( KEPT + 1 ))
      continue
    fi
    age_s=$(( NOW_EPOCH - wt_mtime ))
    if [[ "$age_s" -lt $(( MIN_AGE_HOURS * 3600 )) ]]; then
      echo "KEEP:  $wt ($wt_sha, branch $wt_branch) — recent activity (modified within ${MIN_AGE_HOURS}h)"
      KEPT=$(( KEPT + 1 ))
      continue
    fi
  fi

  echo "PRUNE: $wt ($wt_sha, branch $wt_branch) — work incorporated into merge target, tree clean"

  if [[ "$DRY_RUN" -eq 0 ]]; then
    # Plain --force only. `unlock` + `-f -f` would override an intentional lock and
    # force-remove a submodule-bearing tree; a locked worktree is an explicit
    # "do not reclaim" marker and must be respected.
    if ! git worktree remove --force "$wt"; then
      echo "WARN:  $wt — removal failed (locked?), left in place" >&2
      KEPT=$(( KEPT + 1 ))
      continue
    fi

    # Delete the branch only when it matches an auto-named pattern; leave
    # human-named branches (feature/*, fix/*, skills/*, etc.) intact.
    if [[ "$wt_branch" =~ ^(worktree-agent-|phase/.*/sl-) ]]; then
      git branch -D "$wt_branch" 2>/dev/null || true
    fi
  fi

  PRUNED=$(( PRUNED + 1 ))
done < <(git worktree list --porcelain | awk '/^worktree /{sub(/^worktree /,""); print}')

echo "Summary: $PRUNED pruned, $KEPT kept, $SKIPPED skipped (dry_run=$DRY_RUN, min_age_hours=$MIN_AGE_HOURS)"
