#!/usr/bin/env bash
# Publish only bounded classifications, never untrusted model text.
set -euo pipefail
: "${FULLSEND_VALIDATED_ITERATION_DIR:?no validated triage result}"
file="$FULLSEND_VALIDATED_ITERATION_DIR/agent-result.json"
[ -f "$file" ] || file="$FULLSEND_VALIDATED_ITERATION_DIR/result.json"
action=$(jq -r '.action // "unknown"' "$file")
category=$(jq -r '.triage_summary.category // "unknown"' "$file")
[[ "$action" =~ ^[a-z_-]{1,40}$ ]] || action=unknown
[[ "$category" =~ ^[a-z_-]{1,40}$ ]] || category=unknown
printf 'Fullsend Triage: **%s** (category: **%s**). The authorized OCE compatibility test proceeds independently.\n' "$action" "$category" |
  gh issue comment "$ISSUE" --repo "$GITHUB_REPOSITORY" --body-file -
