#!/usr/bin/env bash
# team_teardown.sh — remove a named team directory left by an older Claude Code.
#
# Usage:
#     team_teardown.sh <team-name>
#
# Behavior:
#   - Removes ~/.claude/teams/<team-name>/ and ~/.claude/tasks/<team-name>/.
#   - Idempotent (no-op if dirs don't exist).
#   - Valid invocations exit 0 even if removal fails; usage errors exit 2.
#
# Claude Code 2.1.178 removed TeamCreate and TeamDelete and names team
# directories after the session, so a current run has nothing for this script
# to remove. In Claude Code, stop lane agents with TaskStop instead.

set -uo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: team_teardown.sh <team-name>" >&2
    exit 2
fi

team="$1"
team_dir="$HOME/.claude/teams/$team"
task_dir="$HOME/.claude/tasks/$team"

rm -rf "$team_dir" "$task_dir"

echo "team_teardown: removed (or already absent): $team_dir $task_dir"
exit 0
