#!/usr/bin/env bash
# Report the suite gate's result on main as a labelled GitHub issue.
#
# Runs from the `main-red` job in .github/workflows/test.yml after `gate`
# completes on a push to main or the nightly schedule. A PR defers the heavy
# CONFORM chronology node to the landing push (ci/chronology-scope.sh), so a
# regression the PR could not see surfaces HERE, not on the PR -- this script
# is what makes that visible without anyone watching the Actions tab.
#
# Contract (one canonical issue, labelled `ci-main-red`):
#   gate failed  -> create the issue if none exists, comment on it if it is
#                   open, reopen + comment if it was closed.
#   gate passed  -> close every open `ci-main-red` issue with a comment.
#   stale run    -> a run whose head is no longer the tip of main reports
#                   nothing (exit 0); the tip's own run is the authority.
#
# Ordering across heads. Reporters of DIFFERENT heads may run concurrently
# (the job's concurrency group is per head), so two guards order every
# mutation instead of a lock:
#   * the tip is re-read immediately before each mutating `gh` call, not
#     once at the top (a reporter that lost the tip mid-run stops there);
#   * every report stamps its head into the issue (`<!-- main-red head: SHA -->`)
#     and a reporter touches an issue only when the last stamped head is an
#     ancestor of (or equal to) its own -- an older head can never close,
#     reopen, or comment over a newer head's report, whatever the timing.
#
# Inputs (env): GATE_RESULT (needs.gate.result: success|failure|...),
# GITHUB_RUN_ID, GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_SHA, GH_TOKEN.
# Requires `gh`, `git` (full history: checkout fetch-depth 0), `jq` and `timeout`.
#
# Transient API failures. Every read and every idempotent mutation goes
# through `gh_retry`, which retries an HTTP 5xx or a network error a bounded
# number of times (MAIN_RED_GH_ATTEMPTS, 1-4, default 4) with a linear backoff
# (MAIN_RED_GH_BACKOFF_SECONDS, 0-5, default 5). Rate limits stop the script:
# these gh commands do not expose the reset/retry headers on stderr. Issue
# create and comment invoke gh once with a timeout because a lost response can
# follow a successful write.
set -euo pipefail

: "${GATE_RESULT:?GATE_RESULT is required}"
: "${GITHUB_RUN_ID:?GITHUB_RUN_ID is required}"
: "${GITHUB_SERVER_URL:?GITHUB_SERVER_URL is required}"
: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
: "${GITHUB_SHA:?GITHUB_SHA is required}"
: "${GH_TOKEN:?GH_TOKEN is required}"

LABEL="ci-main-red"
TITLE="suite gate is red on main"
RUN_URL="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"

HEAD_STAMP="<!-- main-red head: $GITHUB_SHA -->"

GH_ATTEMPTS="${MAIN_RED_GH_ATTEMPTS-4}"
GH_BACKOFF_SECONDS="${MAIN_RED_GH_BACKOFF_SECONDS-5}"
if [[ ! "$GH_ATTEMPTS" =~ ^[1-4]$ ]]; then
  echo "main-red: MAIN_RED_GH_ATTEMPTS must be an integer from 1 to 4" >&2
  exit 2
fi
if [[ ! "$GH_BACKOFF_SECONDS" =~ ^[0-5]$ ]]; then
  echo "main-red: MAIN_RED_GH_BACKOFF_SECONDS must be an integer from 0 to 5" >&2
  exit 2
fi
TRANSIENT_RE='HTTP 5[0-9][0-9]\b|i/o timeout|timed out|timeout exceeded|connection (reset|refused)|could not resolve host|no such host|temporary failure in name resolution|TLS handshake|unexpected EOF'
RATE_LIMIT_RE='HTTP 429\b|secondary rate limit|API rate limit exceeded'

scratch="$(mktemp -d)"
trap 'rm -rf -- "$scratch"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Run `gh "$@"`, retrying transient failures. Prints gh's stdout only for the
# attempt that succeeded; returns gh's exit status when it gives up.
gh_retry() {
  local attempt=1 rc out err_file
  err_file="$(mktemp "$scratch/gh.XXXXXXXX")" || return 1
  while :; do
    if [ "$attempt" -gt 1 ]; then
      case "$1:${2:-}" in
        issue:close|issue:reopen|label:create) require_tip ;;
      esac
    fi
    rc=0
    out="$(timeout --kill-after=5s 45s gh "$@" 2>"$err_file")" || rc=$?
    cat "$err_file" >&2
    if [ "$rc" -eq 0 ]; then
      [ -z "$out" ] || printf '%s\n' "$out"
      return 0
    fi
    if grep -Eqi "$RATE_LIMIT_RE" "$err_file"; then
      echo "main-red: GitHub rate limited \`gh $1 ${2:-}\`; the gate result was NOT reported" >&2
      return "$rc"
    fi
    if [ "$rc" -ne 124 ] && ! grep -Eqi "$TRANSIENT_RE" "$err_file"; then
      echo "main-red: \`gh $1 ${2:-}\` failed (exit $rc, not a transient error); the gate result was NOT reported" >&2
      return "$rc"
    fi
    if [ "$attempt" -ge "$GH_ATTEMPTS" ]; then
      echo "main-red: \`gh $1 ${2:-}\` still failing after $attempt attempts (transient API error); the gate result was NOT reported" >&2
      return "$rc"
    fi
    echo "main-red: transient failure from \`gh $1 ${2:-}\` (attempt $attempt of $GH_ATTEMPTS); retrying" >&2
    sleep "$((GH_BACKOFF_SECONDS * attempt))"
    attempt=$((attempt + 1))
  done
}

# Exit 0 unless this run's head is STILL the tip of main. Called once up front
# and again right before every mutating call.
require_tip() {
  local tip
  tip="$(gh_retry api "repos/$GITHUB_REPOSITORY/branches/main" --jq .commit.sha)"
  if [ "$tip" != "$GITHUB_SHA" ]; then
    echo "stale run: head $GITHUB_SHA is not the tip of main ($tip); not reporting" >&2
    exit 0
  fi
}

# The head stamped by the most recent report on issue $1 (body, then comments
# in order), or empty when the issue carries no stamp.
last_reported_head() {
  gh_retry issue view "$1" --json body,comments \
    --jq '[.body, .comments[].body] | map(capture("<!-- main-red head: (?<h>[0-9a-f]{40}) -->") | .h) | last // empty'
}

# True when the issue's last report is not newer than this run: no stamp, a
# stamp this checkout cannot resolve, or a stamp that is an ancestor of HEAD.
not_older_than_last_report() {
  local recorded
  # Explicit exit: this runs inside `if !`, where `set -e` is off, and an
  # unreadable issue must not pass for "no stamp, safe to touch".
  recorded="$(last_reported_head "$1")" || exit 1
  [ -n "$recorded" ] || return 0
  git cat-file -e "$recorded^{commit}" 2>/dev/null || return 0
  git merge-base --is-ancestor "$recorded" "$GITHUB_SHA"
}

require_tip

case "$GATE_RESULT" in
  failure|success) ;;
  *)
    echo "GATE_RESULT=$GATE_RESULT is neither failure nor success; nothing to report" >&2
    exit 2 ;;
esac

gh_retry label create "$LABEL" --force --color B60205 --description "suite gate is red on main" >/dev/null

if [ "$GATE_RESULT" = "success" ]; then
  gh_retry issue list --state open --label "$LABEL" --limit 50 --json number --jq '.[].number' \
    | while IFS= read -r number; do
        [ -n "$number" ] || continue
        if ! not_older_than_last_report "$number"; then
          echo "$GITHUB_REPOSITORY#$number was last reported for a newer head than $GITHUB_SHA; leaving it" >&2
          continue
        fi
        require_tip
        timeout --kill-after=5s 45s gh issue comment "$number" --body "suite gate green again on main: run $RUN_URL $HEAD_STAMP"
        require_tip
        gh_retry issue close "$number"
        echo "closed $GITHUB_REPOSITORY#$number" >&2
      done
  exit 0
fi

# ---- gate failed: build the report --------------------------------------------
green="$(gh_retry run list --workflow test.yml --branch main --event push --status success \
  --limit 1 --json headSha --jq '.[0].headSha // empty')"
if [ -n "$green" ] && git cat-file -e "$green^{commit}" 2>/dev/null; then
  # --first-parent: one line per LANDING on main, whether it was a merge commit
  # or a squash; the commits inside a merged branch are not listed.
  range_label="Landings since the last green push run ($green):"
  range="$(git log --first-parent --oneline "$green..HEAD" || true)"
  [ -n "$range" ] || range="(no commits on main since $green)"
else
  range_label="No green push run found on main; last 20 commits:"
  range="$(git log --oneline -20)"
fi
failing="$(gh_retry run view "$GITHUB_RUN_ID" --json jobs \
  --jq '[.jobs[] | select(.conclusion=="failure") | .name] | join(", ")')"
[ -n "$failing" ] || failing="(no failed job reported by the API; see the run)"

body_file="$scratch/report"
{
  echo "suite gate is red on main at \`$GITHUB_SHA\`."
  echo
  echo "- run: $RUN_URL"
  echo "- failing jobs: $failing"
  echo
  echo "$range_label"
  echo
  echo '```'
  echo "$range"
  echo '```'
  echo
  echo "PRs defer the CONFORM chronology node to the landing push (\`ci/chronology-scope.sh\`), so a red here may be a regression no PR run could see. This issue closes itself when the gate is green again on main."
  echo
  echo "$HEAD_STAMP"
} >"$body_file"

existing="$(gh_retry issue list --state all --label "$LABEL" --limit 1 --json number,state \
  --jq '.[0] // empty | "\(.number) \(.state)"')"
if [ -z "$existing" ]; then
  require_tip
  timeout --kill-after=5s 45s gh issue create --label "$LABEL" --title "$TITLE" --body-file "$body_file"
  echo "created issue" >&2
  exit 0
fi
number="${existing%% *}"
state="${existing##* }"
if ! not_older_than_last_report "$number"; then
  echo "$GITHUB_REPOSITORY#$number was last reported for a newer head than $GITHUB_SHA; not reporting" >&2
  exit 0
fi
case "$state" in
  OPEN)
    require_tip
    timeout --kill-after=5s 45s gh issue comment "$number" --body-file "$body_file"
    echo "commented on open $GITHUB_REPOSITORY#$number" >&2 ;;
  CLOSED)
    require_tip
    gh_retry issue reopen "$number"
    require_tip
    timeout --kill-after=5s 45s gh issue comment "$number" --body-file "$body_file"
    echo "reopened + commented on $GITHUB_REPOSITORY#$number" >&2 ;;
  *)
    echo "unexpected issue state '$state' for $GITHUB_REPOSITORY#$number" >&2
    exit 2 ;;
esac
