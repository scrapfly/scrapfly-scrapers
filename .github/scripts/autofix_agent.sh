#!/usr/bin/env bash
set -euo pipefail
attempt=$1
out="$WORK/agent-$attempt.json"
policy="$WORK/gemini-policy.toml"
export GEMINI_CLI_HOME="$WORK/gemini-home"
mkdir -p "$GEMINI_CLI_HOME/.gemini"
echo '{"model": {"maxSessionTurns": 30}}' > "$GEMINI_CLI_HOME/.gemini/settings.json"
cat > "$policy" <<EOF
[[rule]]
toolName = ["read_file", "glob", "grep_search", "list_directory"]
decision = "allow"
priority = 100

[[rule]]
toolName = "replace"
argsPattern = '\x00"file_path":"(\Q$PWD/\E)?\Q$DIR/$MODULE\E"'
decision = "allow"
priority = 100

[[rule]]
toolName = ["write_file", "run_shell_command", "web_fetch", "google_web_search", "save_memory"]
decision = "deny"
priority = 200
EOF
status=0
gemini -p "$(cat .github/autofix_prompt.md)" \
  --model gemini-4-neon --approval-mode default --policy "$policy" --skip-trust \
  --output-format json > "$out" || status=$?
if ! jq -e 'type == "object"' "$out" > /dev/null; then
  echo "::error::attempt $attempt wrote no result (exit $status)"
  exit 1
fi
case $status in 0) end=success ;; 53) end=turn_limit ;; *) end="error_$status" ;; esac
jq -r '.response // ""' "$out" > "$WORK/agent-$attempt.md"
{
  echo "tokens=$(jq '[.stats.models[]?.tokens.total // 0] | add // 0' "$out")"
  echo "turns=$(jq '[.stats.models[]?.api.totalRequests // 0] | add // 0' "$out")"
  echo "end=$end"
} >> "$GITHUB_OUTPUT"
jq -r --arg end "$end" '"attempt \($end): \(.stats.tools.totalCalls // 0) tool calls, \(.stats.tools.totalFail // 0) failed or denied"' "$out"
