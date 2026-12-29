#!/usr/bin/env bash
# prune_merged_worktrees.sh — standing "prune after merge" sweep.
#
# Prunes SIBLING git worktrees (typically under the workspace worktrees base or a
# repo sibling) whose branch has MERGED, whose tree is CLEAN, and which show no
# signs of live or recent activity, then deletes the now-dead branch ONLY after
# confirming the local tip is still incorporated into origin's main or the merged
# PR's headRefOid. Unlike sweep_stale_worktrees.sh (which keys off local
# incorporation into HEAD and keeps human-named branches), this sweep is keyed off
# the PR having merged to origin/main, so the branch ref is dead and is deleted
# regardless of naming — unless the branch name was reused for new commits
# (Consiliency/agent-harness#1354).
#
# SAFE to prune  = MERGED and CLEAN and INACTIVE.
#   MERGED   = the local tip is an ancestor of the commit that `git ls-remote origin`
#              reports for refs/heads/main now. The cached origin/main is never proof:
#              if origin cannot be asked, or the commit is not available locally, this
#              check is skipped (Consiliency/agent-harness#2827).
#              OR `gh pr view <branch> --json state,headRefOid` reports state MERGED
#                 AND local tip equals headRefOid or is an ancestor of headRefOid.
#   CLEAN    = `git -C <path> status --porcelain --untracked-files=normal` is empty.
#              `git worktree remove` checks this again just before it deletes anything.
#   INACTIVE = no git worktree/index/HEAD lock, no `.keep` pin, no live process found
#              with cwd inside the worktree, and activity mtime (HEAD, index, root dir) is
#              at least `--min-age-hours` old (default 24; 0 disables the age check).
# KEEP       = unmerged, reused branch tip, dirty, locked/pinned, live cwd, or recent, or
#              another `.git` entry or a file named HEAD is inside it (a worktree, clone or
#              submodule), or a submodule's files or repository are left in it.
#              Every worktree is kept if the script finds `core.worktree` set for a checkout
#              of this repository, or cannot read it: it can put one checkout's files in
#              another's folder. The repository of a submodule usually sets it.
#
# SAFETY (three independent guards — a linked-worktree invocation must NEVER remove
# the PRIMARY checkout, which would destroy the shared object store):
#   (a) The PRIMARY worktree (first `worktree ` record of `git worktree list
#       --porcelain -z`) and the CURRENT worktree are always skipped, never classified.
#   (b) The `sudo rm -rf` fallback is CONFINED: it runs only for a path strictly
#       under the approved worktrees base ($PHASE_LOOP_WORKTREES_BASE, else the
#       parent of the current worktree). A path outside the base is never sudo-rm'd.
#   (c) The fallback escalates ONLY on a genuine PERMISSION-denied git error
#       (foreign-uid node_modules from CI-offload / rootless-docker). "is a main
#       working tree", "is locked", or any other failure → skip + warn, never sudo.
#
# Usage:
#   prune_merged_worktrees.sh [--dry-run] [--min-age-hours N]
#     --dry-run            Print PRUNE/KEEP decisions without removing anything.
#     --min-age-hours N    Minimum inactivity age in hours (integer >= 0). Default:
#                          $PHASE_LOOP_WORKTREE_MIN_AGE_HOURS or 24. 0 disables age
#                          gating while keeping lock and live-cwd checks active.
#
# Env:
#   PHASE_LOOP_WORKTREES_BASE         Approved base dir for the sudo fallback confinement.
#                                     Defaults to the parent of the current worktree.
#   PHASE_LOOP_WORKTREE_MIN_AGE_HOURS Default for --min-age-hours (24).
#
# Needs Git 2.36 or later, and removes nothing with an older one.
# Idempotent: re-running after a clean sweep is a no-op. Exit 0 on success; 1 if the
# worktrees cannot be listed or the script was not started from a file; 2 on invalid arguments; Git's own status outside a working tree.

# A precaution: start again with `bash -p`, which ignores BASH_ENV, SHELLOPTS, BASHOPTS, GLOBIGNORE
# and exported functions, because these could change what a check below reads. The restart adds
# `--clean-shell`. A shell that has functions here did not start clean, so that argument alone does
# not stop the restart. In POSIX mode `return`, `exec`, `exit` and `shift` are the builtins. A file
# that is sourced stays in the caller's shell, and the environment can still affect other programs.
if ! (POSIXLY_CORRECT=1; return 0 2>/dev/null); then
  if [[ "${1:-}" != --clean-shell || $- != *p* || -n "$(declare -F)" ]]; then
    POSIXLY_CORRECT=1
    [[ -z "${BASH_SOURCE[0]:-}" ]] || exec "$BASH" -p -- "${BASH_SOURCE[0]}" --clean-shell "$@"
    echo "prune_merged_worktrees: nothing was removed. Start it as \`bash <file>\`." >&2
    exit 1
  fi
  shift
fi
set -euo pipefail
# These could send a relative `cd`, or Git itself, to another repository, folder or config.
unset CDPATH GIT_CONFIG GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
# No automatic maintenance. It can start after any fetch, also in a dry run, and deletes old stale
# records of other worktrees, with their submodule commits. A partial clone can fetch in any
# command. This is the variable that `git -c` sets, so it also reaches Git's child processes.
# An old Git that cannot list worktrees here reads this form too, so it gets to its own message.
export GIT_CONFIG_PARAMETERS="${GIT_CONFIG_PARAMETERS:+$GIT_CONFIG_PARAMETERS }'maintenance.auto=false'"
# The same for a caller that sources this file: these change what the patterns below match.
set +f
unset GLOBIGNORE
shopt -u failglob nocasematch

# real_history_git — Git that reads real history only: a local `git replace` or grafts file
# could otherwise make an unmerged commit look like an ancestor of main
# (Consiliency/agent-harness#2827). Use it for merge proofs only. `git status` must see what
# the user sees, because a replaced `.gitignore` changes which files are untracked.
real_history_git() {
  GIT_NO_REPLACE_OBJECTS=1 GIT_GRAFT_FILE=/dev/null git "$@"
}

# --- pure predicates (extracted so the self-test can exercise them directly) ---

# physical_dir <path> — the folder's real path and a final `/`, read as Git reads it. The `/`
# keeps a newline at the end of the name. Not `realpath -m`: some systems do not have that
# option, and BusyBox prints the path but still fails.
physical_dir() {
  [[ -n "$1" && "$1" != - ]] || return 1 # `cd` would not fail: it could go to another folder
  (
    cd -P -- "$1" 2>/dev/null || exit 1
    [[ "$PWD" != //* ]] || PWD="${PWD#/}" # Bash keeps a leading `//`, which the kernel does not
    printf '%s/' "$PWD"
  )
}

# path_under_base <path> <base> — true iff <path> is strictly under <base>, using a
# trailing-slash boundary so `/base-evil` does NOT match base `/base`. Both are
# realpath-normalized; the `x` keeps a newline at the end of a name. An empty path or base is
# always false (never confine nothing).
path_under_base() {
  local path="$1" base="$2"
  [[ -n "$path" && -n "$base" ]] || return 1
  local rp rb
  rp=$(realpath -m -- "$path" 2>/dev/null && printf x) || return 1
  rb=$(realpath -m -- "$base" 2>/dev/null && printf x) || return 1
  rp="${rp%$'\n'x}" rb="${rb%$'\n'x}"
  [[ "$rp" == "$rb" ]] && return 1          # equal to base ≠ strictly under
  [[ "$rp" == "$rb"/* ]]
}

# list_worktrees — every worktree path, each followed by a NUL, because a path can contain a
# newline. `-z` needs Git 2.36 or later. `LC_ALL=C` makes `read` stop at the NUL after a name that
# ends in part of a character.
list_worktrees() {
  local record
  git worktree list --porcelain -z | while IFS= LC_ALL=C read -r -d '' record; do
    [[ "$record" != worktree\ * ]] || printf '%s\0' "${record#worktree }"
  done
}

# primary_worktree — the PRIMARY (main) checkout. Git always lists the main tree first. The
# whole list is read, because Git fails with a broken pipe if the reader stops early.
primary_worktree() {
  list_worktrees | {
    IFS= LC_ALL=C read -r -d '' first || exit 1
    printf '%s' "$first"
    cat >/dev/null
  }
}

# tip_incorporated_in_head <local_tip> <head_ref_oid> — true iff <local_tip> equals
# <head_ref_oid> (case-insensitive 40-hex) or is an ancestor of <head_ref_oid>.
tip_incorporated_in_head() {
  local local_tip="$1" head_ref_oid="$2"
  [[ "$local_tip" =~ ^[0-9a-fA-F]{40}$ ]] || return 1
  [[ "$head_ref_oid" =~ ^[0-9a-fA-F]{40}$ ]] || return 1
  real_history_git merge-base --is-ancestor "$local_tip" "$head_ref_oid" 2>/dev/null
}

# resolve_worktree_git_dir <path> — the worktree's own Git folder and a final `/`, which keeps a
# newline at the end of the name.
resolve_worktree_git_dir() {
  local gd
  gd=$(git -C "$1" rev-parse --path-format=absolute --git-dir 2>/dev/null && printf x) || return 1
  gd="${gd%$'\n'x}"
  [[ "$gd" == /* ]] || return 1
  printf '%s/' "$gd"
}

# branch_not_in_use_anywhere <branch> — returns 0 only after a complete look finds no checkout
# that has <branch> checked out, or needs it in a rebase or bisect (as `git branch -D` checks).
# Git's list answers the first part. The rest is read from the Git folder of every checkout,
# not from the paths in the list: those can be stale after `git worktree move`, and Git does
# not list a checkout whose record is damaged. A leftover record can therefore keep a branch.
# If anything cannot be read, the answer is "in use". The body is a subshell, so its `cd` does
# not move the script.
branch_not_in_use_anywhere() (
  branch="$1" ref="refs/heads/$1"
  listed=$(git worktree list --porcelain 2>/dev/null) && [[ -n "$listed" ]] || return 1
  [[ $'\n'"$listed"$'\n' != *$'\n'"branch $ref"$'\n'* ]] || return 1
  common=$(git rev-parse --git-common-dir 2>/dev/null && printf x) || return 1
  common="${common%x}" # the `x` keeps a newline at the end of the folder's own name
  cd -P -- "${common%$'\n'}" || return 1
  [[ ! -e worktrees || ( -r worktrees && -x worktrees ) ]] || return 1
  for git_dir in . worktrees/* worktrees/.[!.]* worktrees/..?*; do # hidden names too
    [[ -d "$git_dir" ]] || continue
    for folder in "$git_dir" "$git_dir/rebase-merge" "$git_dir/rebase-apply"; do
      [[ ! -e "$folder" || ( -r "$folder" && -x "$folder" ) ]] || return 1
    done
    # A symbolic ref can point to this branch, and a rebase or bisect can need that name. A
    # checkout can have such refs of its own, so ask Git from each record.
    aliases=$(git --git-dir="$git_dir" for-each-ref --format='%(symref)' 2>/dev/null) || return 1
    [[ $'\n'"$aliases"$'\n' != *$'\n'"$ref"$'\n'* ]] || return 1
    # HEAD can name the branch through another symbolic ref, or be stored as a reftable.
    rc=0
    target=$(git --git-dir="$git_dir" symbolic-ref -q HEAD 2>/dev/null) || rc=$?
    [[ "$rc" -le 1 && "$target" != "$ref" ]] || return 1 # 1 means "detached"
    for marker in HEAD BISECT_START rebase-merge/head-name rebase-merge/update-refs \
      rebase-merge/git-rebase-todo rebase-apply/head-name rebase-apply/update-refs; do
      marker="$git_dir/$marker"
      [[ ! -L "$marker" ]] || return 1 # an old form of HEAD, which `cat` would read as a commit
      [[ -e "$marker" ]] || continue
      content=$(cat -- "$marker" 2>/dev/null) || return 1
      while IFS= LC_ALL=C read -r line; do
        line="${line%$'\r'}"
        [[ "$line" != "ref: $ref" && "$line" != "$ref" && "$line" != "$branch" ]] || return 1
        LC_ALL=C read -r command target _ <<<"$line" || return 1
        [[ "$command" != u && "$command" != update-ref || "$target" != "$ref" ]] || return 1
      done <<<"$content" || return 1 # Bash can need a temporary file for this, and fail
    done
  done
)

# nested_checkout <path> — prints any other Git checkout or repository inside <path> (a
# worktree, clone, bare clone or submodule) and returns 0, or returns 1 if there is none.
# Removing <path> would delete it, and `git status` does not show one in an ignored folder.
# This searches the folder instead of comparing the paths that `git worktree list` reports,
# because those can be stale or go through symlinks. A repository without a `.git` entry is
# found by its HEAD, which every repository has; its objects can be stored elsewhere. Any
# file named HEAD counts, so an unrelated one keeps <path> too. If any folder cannot be
# searched, the answer is unknown and <path> is kept.
nested_checkout() {
  local path="$1" found
  if ! found=$(
    cd -P -- "$path" && # as Git reads it, when the path has a symlink and then `..`
      find . \( -name .git -prune ! -path ./.git -print \) -o \( -name HEAD -print \) 2>/dev/null
  ); then
    printf 'unknown (could not search every folder)'
    return 0
  fi
  [[ -n "$found" ]] || return 1
  printf '%s' "${found%%$'\n'*}"
}

# submodule_folders_empty <path> — true iff every submodule folder in <path> is missing or
# empty. `git status` says nothing about files in the folder of a submodule that was never
# initialised, and removing <path> would delete them.
submodule_folders_empty() {
  local path="$1" entry files
  git -C "$path" ls-files --stage -z | while IFS= LC_ALL=C read -r -d '' entry; do
    [[ "$entry" == 160000\ * ]] || continue
    entry="$path/${entry#*$'\t'}"
    [[ -e "$entry" ]] || continue
    files=$(ls -Aq -- "$entry" 2>&1) && [[ -z "$files" ]] || return 1
  done
}

# core_worktree_setting — `core.worktree` can put a checkout's files in any other folder,
# without a `.git` or HEAD there, so one worktree could hold another's files. Prints the Git
# folder of the first checkout of this repository for which Git finds a value, with that
# value, and returns 0. Returns 1 if there is none, and 2 if it cannot look. Any error or
# warning from Git counts as a value, and so does one in the user's own config, which Git
# ignores. This cannot see a checkout of another repository that is redirected into this
# one's. The body is a subshell, so its `cd` does not move the script.
core_worktree_setting() (
  common=$(git rev-parse --git-common-dir 2>/dev/null && printf x) || return 2
  common="${common%x}" # the `x` keeps a newline at the end of the folder's own name
  # Git's answer can be a physical `../`. Relative names below need no path from `pwd`.
  cd -P -- "${common%$'\n'}" || return 2
  [[ ! -e worktrees || ( -r worktrees && -x worktrees ) ]] || return 2
  for git_dir in . worktrees/* worktrees/.[!.]* worktrees/..?*; do # hidden names too
    [[ -d "$git_dir" ]] || continue
    if out=$(git --git-dir="$git_dir" rev-parse --git-dir 2>&1 >/dev/null) && [[ -z "$out" ]]; then
      rc=0
      out=$(git --git-dir="$git_dir" config --get core.worktree 2>&1) || rc=$?
      [[ "$rc" -eq 1 && -z "$out" ]] && continue # "not set", and nothing went wrong
    fi
    printf '%s/%s%s' "$PWD" "$git_dir" "${out:+: ${out%%$'\n'*}}"
    return 0
  done
  return 1
)

# remote_main_oid — prints the commit origin's refs/heads/main points to right now, if
# that commit is available locally. Fails otherwise, so a failed fetch, a fetch that did
# not move the tracking ref, or a local ref named `origin/main` can never prove a merge.
# Without a configured URL, Git would read `origin` as a local directory name.
remote_main_oid() {
  local oid
  oid=$(git config --get remote.origin.url 2>/dev/null) && [[ -n "$oid" ]] || return 1
  oid=$(git ls-remote origin refs/heads/main 2>/dev/null) || return 1
  oid=$(awk '$2 == "refs/heads/main" {print $1; exit}' <<<"$oid") || return 1
  [[ "$oid" =~ ^[0-9a-fA-F]{40}$ ]] || return 1
  real_history_git cat-file -e "$oid^{commit}" 2>/dev/null || return 1
  printf '%s' "$oid"
}

# fetch_main — best-effort fetch of main's objects. Non-fatal: only the commit origin itself
# reports is used as proof. The empty refmap and `--no-tags` keep the fetch from updating any
# branch, tag or tracking ref, whatever the settings of `origin` say.
fetch_main() {
  [[ -n "$(git config --get remote.origin.url 2>/dev/null)" ]] || return 0
  git fetch --quiet --no-recurse-submodules --no-write-fetch-head --no-tags --refmap= \
    origin refs/heads/main 2>/dev/null || true
}

# still_in_main <tip> — asks origin again whether its main contains <tip>. Main can be rewritten
# while the sweep runs, so an answer from the start is not enough. This can take a while, so the
# checks for use, locks and other checkouts come after it. Git itself checks for edits again.
still_in_main() {
  local oid
  if ! oid=$(remote_main_oid); then
    fetch_main # main can have moved on to a commit that is not here yet
    oid=$(remote_main_oid) || return 1
  fi
  real_history_git merge-base --is-ancestor "$1" "$oid" 2>/dev/null
}

# delete_branch_if_safe <branch> <expected_tip> <proof_kind> <proof_oid> — verifies
# the branch is not in use by any worktree (including detached rebase/bisect) and
# <expected_tip> satisfies the merge proof, then atomically deletes
# refs/heads/<branch> conditional on that exact OID via
# `git update-ref -d <ref> <oldvalue>` so a concurrent branch update can never lose
# new commits (Consiliency/agent-harness#1354).
delete_branch_if_safe() {
  local branch="$1" expected_tip="$2" proof_kind="$3" proof_oid="${4:-}"
  [[ "$expected_tip" =~ ^[0-9a-fA-F]{40}$ ]] || return 1
  case "$proof_kind" in
    ancestor_main)
      [[ "$proof_oid" =~ ^[0-9a-fA-F]{40}$ ]] || return 1
      real_history_git merge-base --is-ancestor "$expected_tip" "$proof_oid" 2>/dev/null || return 1
      still_in_main "$expected_tip" || return 1
      ;;
    pr_head)
      tip_incorporated_in_head "$expected_tip" "$proof_oid" || return 1
      ;;
    *)
      return 1
      ;;
  esac
  branch_not_in_use_anywhere "$branch" || return 1
  # A branch can be a symbolic ref to another one. Never delete that other branch.
  local rc=0
  git symbolic-ref -q "refs/heads/$branch" >/dev/null 2>&1 || rc=$?
  [[ "$rc" -eq 1 ]] || return 1 # 1 means "not symbolic"
  git update-ref --no-deref -d "refs/heads/$branch" "$expected_tip" 2>/dev/null
}

# Guard: only source the predicates (for the self-test) without running the sweep.
[[ "${PRUNE_MERGED_WORKTREES_LIB:-0}" == "1" ]] && return 0 2>/dev/null || true

# --- sweep ---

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
        echo "prune_merged_worktrees: --min-age-hours requires a non-negative integer" >&2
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
      echo "prune_merged_worktrees: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [[ ! "$MIN_AGE_HOURS" =~ ^[0-9]+$ ]]; then
  echo "prune_merged_worktrees: invalid --min-age-hours value: $MIN_AGE_HOURS (expected integer 0..87600)" >&2
  exit 2
fi
# Normalize decimal (strip leading zeros so `08` is never parsed as invalid octal)
# and reject huge values before arithmetic multiplication by 3600 can wrap.
MIN_AGE_HOURS="${MIN_AGE_HOURS#"${MIN_AGE_HOURS%%[!0]*}"}"
MIN_AGE_HOURS="${MIN_AGE_HOURS:-0}"
if [[ "${#MIN_AGE_HOURS}" -gt 5 || "$MIN_AGE_HOURS" -gt 87600 ]]; then
  echo "prune_merged_worktrees: --min-age-hours out of range: $MIN_AGE_HOURS (expected 0..87600)" >&2
  exit 2
fi

# The character added after each name keeps a newline at its end.
SELF_WT=$(git rev-parse --show-toplevel && printf x) # the worktree this invocation runs in
SELF_WT="${SELF_WT%$'\n'x}"
SELF_WT_REAL=$(physical_dir "$SELF_WT") || SELF_WT_REAL="$SELF_WT/"
# The last entry shows that the list is complete. No path can be equal to it, because they are absolute.
WORKTREES=()
while IFS= LC_ALL=C read -r -d '' wt; do
  WORKTREES+=("$wt")
done < <(list_worktrees 2>/dev/null && printf 'complete\0')
if ! PRIMARY_WT=$(primary_worktree 2>/dev/null && printf x) || # NEVER remove this
   [[ "${#WORKTREES[@]}" -lt 2 || "${WORKTREES[${#WORKTREES[@]} - 1]}" != complete ]]; then
  echo "prune_merged_worktrees: could not list the worktrees, so nothing was removed. Check that Git is 2.36 or later (\`git worktree list -z\`)." >&2
  exit 1
fi
PRIMARY_WT="${PRIMARY_WT%x}"
PRIMARY_WT_REAL=$(physical_dir "$PRIMARY_WT") || PRIMARY_WT_REAL="$PRIMARY_WT/"
# Approved base for the sudo fallback. Explicit override wins; else the parent of
# the current worktree (the sibling worktrees live alongside it).
WORKTREES_BASE="${PHASE_LOOP_WORKTREES_BASE:-${SELF_WT%/*}}"
NOW_EPOCH=$(date +%s)
PRUNED=0
KEPT=0

# Without main's commit from origin the sweep relies on merged-PR evidence alone.
fetch_main
if ! MAIN_OID=$(remote_main_oid); then
  MAIN_OID=""
  echo "WARN:  could not confirm main on origin; only merged-PR evidence will be used" >&2
fi

file_mtime_epoch() {
  local path="$1"
  stat -c %Y -- "$path" 2>/dev/null || stat -f %m -- "$path" 2>/dev/null
}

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

# has_live_cwd_in_worktree <path> — returns 1 if it finds no process with its working folder in
# <path>. A check that cannot run, is cut short, or sees no process at all returns 0. It does not
# find a process whose working folder cannot be read, such as another user's, or one that has
# <path> under another name, as in a container that mounts it elsewhere.
has_live_cwd_in_worktree() {
  local wt="$1" wt_real rc=0 seen=0 cwd_real
  wt_real=$(physical_dir "$wt") || return 0
  if [[ -d /proc ]]; then
    if command -v python3 >/dev/null 2>&1; then
      local scan
      scan=$(python3 -c '
import os, sys
target = os.path.realpath(sys.argv[1])
prefix = target.rstrip("/") + "/"
seen = False
for name in os.listdir("/proc"):
    if not name.isdigit():
        continue
    try:
        cwd = os.path.realpath(os.readlink(f"/proc/{name}/cwd"))
    except OSError:
        continue
    seen = True
    if cwd == target or cwd.startswith(prefix):
        sys.exit(1)
print("none" if seen else "unknown")
' "$wt_real") || return 0 # a live process, or the check failed
      [[ "$scan" != none ]]
      return $?
    fi
    local pid_dir
    for pid_dir in /proc/[0-9]*; do
      [[ -L "$pid_dir/cwd" ]] || continue
      rc=0
      cwd_real=$(readlink -n -- "$pid_dir/cwd" 2>/dev/null && printf /) || rc=$? # the real path
      [[ "$rc" -le 125 ]] || return 0 # `readlink` did not run or was killed
      [[ "$rc" -eq 0 ]] || continue
      seen=1
      if [[ "$cwd_real" == "$wt_real"* ]]; then
        return 0
      fi
    done
  elif command -v lsof >/dev/null 2>&1; then
    # `lsof` escapes some characters, so ask how it writes this folder and compare that.
    # A complete list has this script's own process in it.
    local listed
    wt_real=$(cd -P -- "$wt" && "$BASH" -p -c 'lsof -a -p $$ -d cwd -Fn && :' 2>/dev/null | sed -n 's/^n//p') || return 0
    [[ "$wt_real" == /* ]] || return 0
    wt_real+=/
    listed=$(lsof -a -d cwd -Fpn 2>/dev/null) || return 0
    while IFS= read -r cwd_real; do
      [[ "$cwd_real" == "p$$" ]] && seen=1
      [[ "$cwd_real" == n* ]] || continue
      cwd_real="${cwd_real#n}/"
      if [[ "$cwd_real" == "$wt_real"* ]]; then
        return 0
      fi
    done <<<"$listed"
  fi
  [[ "$seen" -eq 0 ]]
}

MERGED_PROOF_KIND=""
MERGED_PROOF_OID=""
UNMERGED_REASON=""

# check_merged_proof <branch> <local_tip> — returns 0 iff <local_tip> is proven
# incorporated into origin's main ($MAIN_OID) or the merged PR's headRefOid. Sets
# MERGED_PROOF_KIND, MERGED_PROOF_OID, and (on failure) UNMERGED_REASON.
check_merged_proof() {
  local branch="$1" local_tip="$2"
  MERGED_PROOF_KIND=""
  MERGED_PROOF_OID=""
  UNMERGED_REASON=""

  # (1) branch tip is an ancestor of origin's main → its PR merged (or fast-forwarded).
  if [[ -n "$MAIN_OID" ]] && real_history_git merge-base --is-ancestor "$local_tip" "$MAIN_OID" 2>/dev/null &&
     still_in_main "$local_tip"; then
    MERGED_PROOF_KIND="ancestor_main"
    MERGED_PROOF_OID="$MAIN_OID"
    return 0
  fi

  # (2) gh reports the PR for this branch as MERGED AND the local tip equals or is an
  #     ancestor of the PR's headRefOid (squash/rebase merges are not ancestors of
  #     origin/main, while a reused branch with new commits diverges from headRefOid).
  if command -v gh >/dev/null 2>&1; then
    local pr_json parsed pr_state pr_head
    pr_state=""
    pr_head=""
    if command -v python3 >/dev/null 2>&1; then
      if pr_json=$(gh pr view "$branch" --json state,headRefOid 2>/dev/null); then
        parsed=$(python3 -c '
import json, sys
try:
    data = json.loads(sys.stdin.read())
except Exception:
    sys.exit(0)
if isinstance(data, dict):
    state = data.get("state") or ""
    head = data.get("headRefOid") or ""
    if isinstance(state, str) and isinstance(head, str):
        print(f"{state}\t{head}")
' <<<"$pr_json" 2>/dev/null) || parsed=""
        IFS=$'\t' read -r pr_state pr_head <<<"$parsed"
      fi
    else
      if parsed=$(gh pr view "$branch" --json state,headRefOid -q '"\(.state // "")\t\(.headRefOid // "")"' 2>/dev/null); then
        IFS=$'\t' read -r pr_state pr_head <<<"$parsed"
      fi
    fi

    if [[ "$pr_state" == "MERGED" ]]; then
      if [[ ! "$pr_head" =~ ^[0-9a-fA-F]{40}$ ]]; then
        UNMERGED_REASON="merged PR reported no valid headRefOid; refusing to prune"
        return 1
      fi
      if tip_incorporated_in_head "$local_tip" "$pr_head"; then
        MERGED_PROOF_KIND="pr_head"
        MERGED_PROOF_OID="$pr_head"
        return 0
      fi
      UNMERGED_REASON="branch tip ${local_tip:0:12} does not match merged PR head ${pr_head:0:12} (reused branch?)"
      return 1
    fi
  fi

  UNMERGED_REASON="unmerged (not confirmed on main at origin, no merged PR)"
  return 1
}

# remove_worktree <path> — returns 0 iff <path> is gone afterward. Tries the
# git-native removal first; escalates to a CONFINED, PERMISSION-ONLY sudo fallback.
# Without `--force`, Git checks again that the tree is clean, so an edit made after this
# script's own check is kept. Only a failed delete escalates, never a refusal.
remove_worktree() {
  local path="$1"
  # Empty-var guard: never operate on an unset/empty path.
  [[ -n "$path" ]] || { echo "WARN:  refusing removal of empty path" >&2; return 1; }

  local err rc=0
  err=$(LC_ALL=C git -c status.showUntrackedFiles=normal worktree remove -- "$path" 2>&1) || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    return 0
  fi

  # Escalate ONLY on a genuine permission lock (foreign-uid build output): this must be all that
  # Git printed. A refusal can have the same text in a line, from a name or a lock reason.
  if [[ "$err" != "error: failed to delete '$path': Permission denied" ]]; then
    echo "WARN:  $path — git worktree remove failed (not recognised as a permission lock): ${err%%$'\n'*}; skipping. If the folder is still there, check that \`git worktree list\` shows it" >&2
    return 1
  fi
  # From here on Git no longer lists the folder, so a later sweep will not see it.
  # Confine the sudo path: must be strictly under the approved worktrees base.
  if ! path_under_base "$path" "$WORKTREES_BASE"; then
    echo "WARN:  $path — permission-locked but not confirmed to be inside the approved base ($WORKTREES_BASE); refusing sudo rm. The folder stays, but Git no longer lists it" >&2
    return 1
  fi

  echo "WARN:  $path — permission-locked (foreign uid); using confined 'sudo -n rm -rf'" >&2
  local src=0
  sudo -n rm -rf -- "$path" || src=$?
  if [[ "$src" -ne 0 ]]; then
    echo "WARN:  $path — 'sudo -n rm -rf' failed (rc=$src; no non-interactive sudo?). The folder stays, but Git no longer lists it" >&2
    return 1
  fi
  # Git deletes this worktree's own record even if it cannot delete the folder. `git worktree prune`
  # would also delete the records of other worktrees that were moved, with their submodule commits.
  [[ ! -e "$path" ]]
}

for ((i = 1; i < ${#WORKTREES[@]} - 1; i++)); do # not the primary checkout, which Git lists first, nor `complete`
  wt="${WORKTREES[i]}"
  [[ -n "$wt" ]] || continue
  wt_real=$(physical_dir "$wt") || wt_real="$wt/"
  [[ "$wt_real" == "$PRIMARY_WT_REAL" ]] && continue        # (a) never touch the primary checkout
  [[ "$wt_real" == "$SELF_WT_REAL" ]] && continue           #     never touch the current worktree

  wt_branch=$(git -C "$wt" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "<detached>")
  if [[ "$wt_branch" == "<detached>" || "$wt_branch" == "HEAD" ]]; then
    echo "KEEP:  $wt (detached HEAD) — no branch to evaluate/merge-check" >&2
    KEPT=$((KEPT + 1))
    continue
  fi

  if ! wt_status=$(git --no-optional-locks -C "$wt" status --porcelain --untracked-files=normal 2>/dev/null); then
    echo "KEEP:  $wt (branch $wt_branch) — could not read status, refusing to remove" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  if [[ -n "$wt_status" ]]; then
    echo "KEEP:  $wt (branch $wt_branch) — dirty tree" >&2
    KEPT=$((KEPT + 1))
    continue
  fi

  local_tip=$(git rev-parse --verify "refs/heads/$wt_branch" 2>/dev/null) || local_tip=""
  wt_head=$(git -C "$wt" rev-parse HEAD 2>/dev/null) || wt_head=""
  if [[ -z "$local_tip" || -z "$wt_head" || "$local_tip" != "$wt_head" ]]; then
    echo "KEEP:  $wt (branch $wt_branch) — could not verify local branch tip" >&2
    KEPT=$((KEPT + 1))
    continue
  fi

  if ! check_merged_proof "$wt_branch" "$local_tip"; then
    echo "KEEP:  $wt (branch $wt_branch) — $UNMERGED_REASON" >&2
    KEPT=$((KEPT + 1))
    continue
  fi

  if ! wt_git_dir=$(resolve_worktree_git_dir "$wt"); then
    echo "KEEP:  $wt (branch $wt_branch) — could not resolve git dir, refusing to remove" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  # The slow searches come before the quick checks for use, so that those are fresh at the end.
  nested_rc=0
  wt_nested=$(nested_checkout "$wt") || nested_rc=$?
  if [[ "$nested_rc" -ne 1 ]]; then # only 1 means "none"; a killed search is not proof
    echo "KEEP:  $wt (branch $wt_branch) — contains another Git checkout or a file named HEAD: ${wt_nested:-unknown}" >&2
    KEPT=$((KEPT + 1))
    continue
  fi

  if ! submodule_folders_empty "$wt"; then
    echo "KEEP:  $wt (branch $wt_branch) — a submodule folder holds files" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  if [[ -e "$wt_git_dir/modules" ]]; then # `git worktree remove` would delete these too
    echo "KEEP:  $wt (branch $wt_branch) — holds submodule repositories: ${wt_git_dir}modules" >&2
    KEPT=$((KEPT + 1))
    continue
  fi

  core_rc=0
  core_dir=$(core_worktree_setting) || core_rc=$?
  if [[ "$core_rc" -ne 1 ]]; then
    echo "KEEP:  $wt (branch $wt_branch) — may hold another checkout's files: core.worktree is set or unreadable for ${core_dir:-this repository}" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  # Liveness & recency gate (Consiliency/agent-harness#1354).
  if [[ -e "$wt_git_dir/locked" ]]; then
    echo "KEEP:  $wt (branch $wt_branch) — locked worktree" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  if [[ -e "$wt_git_dir/index.lock" || -e "$wt_git_dir/HEAD.lock" ]]; then
    echo "KEEP:  $wt (branch $wt_branch) — active git lock" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  if [[ -e "$wt/.keep" ]]; then
    echo "KEEP:  $wt (branch $wt_branch) — pinned (.keep)" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  if has_live_cwd_in_worktree "$wt"; then
    echo "KEEP:  $wt (branch $wt_branch) — active process cwd inside worktree, or the check could not run" >&2
    KEPT=$((KEPT + 1))
    continue
  fi
  if [[ "$MIN_AGE_HOURS" -gt 0 ]]; then
    if ! wt_mtime=$(newest_activity_mtime "$wt" "$wt_git_dir") || [[ ! "$wt_mtime" =~ ^[0-9]+$ ]]; then
      echo "KEEP:  $wt (branch $wt_branch) — could not read activity mtime, refusing to remove" >&2
      KEPT=$((KEPT + 1))
      continue
    fi
    age_s=$(( NOW_EPOCH - wt_mtime ))
    if [[ "$age_s" -lt $(( MIN_AGE_HOURS * 3600 )) ]]; then
      echo "KEEP:  $wt (branch $wt_branch) — recent activity (modified within ${MIN_AGE_HOURS}h)" >&2
      KEPT=$((KEPT + 1))
      continue
    fi
  fi
  # Read again, because the checks above take time: Git would remove a clean tree with a new
  # commit on a detached HEAD, and that commit with it.
  if ! wt_ref=$(git -C "$wt" symbolic-ref -q HEAD 2>/dev/null) || [[ "$wt_ref" != "refs/heads/$wt_branch" ]] ||
     ! wt_head=$(git -C "$wt" rev-parse HEAD 2>/dev/null) || [[ "$wt_head" != "$local_tip" ]]; then
    echo "KEEP:  $wt (branch $wt_branch) — its branch or commit changed during the sweep, or could not be read again" >&2
    KEPT=$((KEPT + 1))
    continue
  fi

  echo "PRUNE: $wt (branch $wt_branch) — MERGED and CLEAN"
  if [[ "$DRY_RUN" -eq 0 ]]; then
    if remove_worktree "$wt"; then
      if ! delete_branch_if_safe "$wt_branch" "$local_tip" "$MERGED_PROOF_KIND" "$MERGED_PROOF_OID"; then
        echo "WARN:  $wt — branch $wt_branch could not be safely deleted (tip changed, checked out elsewhere, or merge not confirmed again); leaving branch intact" >&2
      fi
      PRUNED=$((PRUNED + 1))
    else
      echo "WARN:  $wt — removal did not complete; leaving branch $wt_branch intact" >&2
      KEPT=$((KEPT + 1))
    fi
  fi
done

echo "prune-merged-worktrees: pruned=$PRUNED kept=$KEPT dry_run=$DRY_RUN min_age_hours=$MIN_AGE_HOURS base=$WORKTREES_BASE"
