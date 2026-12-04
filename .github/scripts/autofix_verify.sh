#!/usr/bin/env bash
set -uo pipefail
attempt=$1
out="$WORK/verify-$attempt"
mkdir -p "$out"
ok=true
tests=()
if python3 .github/scripts/autofix_check.py --dir "$DIR" --module "$MODULE" --base "$BASE" --stage paths --out "$out/paths.md"; then
  for i in 1 2 3; do
    save=false
    [ "$i" = 1 ] && save=true
    if (cd "$DIR" && SAVE_TEST_RESULTS=$save CAPTURE_PAGES="$out/run-$i" poetry run pytest "test.py::$TEST" -p page_capture -p no:rerunfailures > "$out/run-$i.log" 2>&1); then
      tests+=("- \`$TEST\` run $i: passed")
    else
      tests+=("- \`$TEST\` run $i: **failed** (\`verify-$attempt/run-$i.log\`)")
      ok=false
    fi
  done
  for other in $OTHERS; do
    if (cd "$DIR" && poetry run pytest "test.py::$other" -p no:rerunfailures > "$out/$other.log" 2>&1); then
      tests+=("- \`$other\`: passed")
    else
      tests+=("- \`$other\`: **failed** (\`verify-$attempt/$other.log\`)")
      ok=false
    fi
  done
  baseline=()
  [ -n "$BASELINE" ] && baseline=(--baseline "$BASELINE")
  python3 .github/scripts/autofix_check.py --dir "$DIR" --module "$MODULE" --base "$BASE" --stage output \
    "${baseline[@]}" --new "$out/run-1/$TEST/outputs.json" --out "$out/output.md" || ok=false
else
  ok=false
fi
{
  echo "### Checks"
  echo
  cat "$out/paths.md"
  echo
  printf '%s\n' "${tests[@]}"
  echo
  [ -f "$out/output.md" ] && cat "$out/output.md"
} > "$out/report.md"
echo "ok=$ok" >> "$GITHUB_OUTPUT"
cat "$out/report.md"
