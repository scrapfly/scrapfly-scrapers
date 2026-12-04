#!/usr/bin/env bash
set -euo pipefail
label=$1
title=$2
body=$3
gh label create "$label" --force > /dev/null
number=$(gh issue list --state open --label "$label" --limit 100 --json number,title \
  | jq -r --arg title "$title" 'map(select(.title == $title))[0].number // empty')
if [ -n "$number" ]; then
  gh issue comment "$number" --body-file "$body"
else
  gh issue create --title "$title" --label "$label" --body-file "$body"
fi
