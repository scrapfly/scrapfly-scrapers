#!/usr/bin/env bash
set -euo pipefail
attempt=$1
out="$WORK/agent-$attempt.json"
status=0
claude -p "$(cat .github/autofix_prompt.md)" \
  --model claude-sonnet-5-5 --max-turns 30 --max-budget-usd 2.25 \
  --permission-mode dontAsk --allowedTools "Edit($DIR/$MODULE)" \
  --disallowedTools Bash Write NotebookEdit WebFetch WebSearch Agent Task \
  --output-format json --no-session-persistence > "$out" || status=$?
if ! jq -e 'type == "object"' "$out" > /dev/null; then
  echo "::error::attempt $attempt wrote no result (exit $status)"
  exit 1
fi
jq -r '.result // ""' "$out" > "$WORK/agent-$attempt.md"
{
  echo "cost=$(jq -r '.total_cost_usd // 0' "$out")"
  echo "turns=$(jq -r '.num_turns // 0' "$out")"
  echo "end=$(jq -r '.subtype // ""' "$out")"
} >> "$GITHUB_OUTPUT"
jq -r '"attempt \(.subtype): \(.num_turns) turns, $\(.total_cost_usd), \(.permission_denials | length) denied tool calls"' "$out"
