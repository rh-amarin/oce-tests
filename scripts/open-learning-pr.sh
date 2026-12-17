#!/usr/bin/env bash
# Open the learning pull request: script fixes and new findings from one run.
# Usage: open-learning-pr.sh WORK_DIR
# Needs GH_TOKEN (GitHub App installation token), REPOSITORY (owner/name), ISSUE.
# Only allowlisted paths are committed. Never pushes to main, never merges.
# Prints the PR URL, or nothing when there is nothing to propose.
set -euo pipefail
umask 077
ROOT=$(cd "$(dirname "$0")/.." && pwd)
W=${1:?usage: open-learning-pr.sh WORK_DIR}
: "${GH_TOKEN:?}"; : "${REPOSITORY:?}"; : "${ISSUE:?}"
cd "$ROOT"
changed=$(git status --porcelain -- install-oce.sh keycloak.sh knowledge | awk '{print $2}')
[ -n "$changed" ] || exit 0
# Anything outside the allowlist means something went wrong: stop.
other=$(git status --porcelain | awk '{print $2}' | grep -vE '^(install-oce\.sh|keycloak\.sh|knowledge/.*)$' || true)
[ -z "$other" ] || { echo "error: unexpected changes outside the allowlist:" >&2; echo "$other" >&2; exit 1; }
# Final guard over the whole change, the same rules as for each patch.
git diff -- install-oce.sh keycloak.sh > "$W/final.diff"
git ls-files --others --exclude-standard -- knowledge | while read -r f; do git diff --no-index /dev/null "$f" || true; done >> "$W/final.diff"
"$ROOT/scripts/guard-patch.sh" "$W/final.diff" >&2

result=$(jq -r .result "$W/state.json" 2>/dev/null || echo FAIL)
branch=oce-agent/issue-$ISSUE
git checkout -q -B "$branch"
git add -- install-oce.sh keycloak.sh knowledge
git -c user.name="rh-amarin-oce-agent[bot]" -c user.email="rh-amarin-oce-agent[bot]@users.noreply.github.com" \
  commit -q -F - <<EOF
fix(oce-tests): fixes and findings from issue #$ISSUE

Run result: $result. See the issue for the report.

Assisted-by: Claude
EOF
git push -q --force-with-lease "https://x-access-token:${GH_TOKEN}@github.com/${REPOSITORY}.git" "HEAD:refs/heads/$branch" 2>&1 |
  python3 -I "$ROOT/scripts/redact.py" >&2

body=$W/pr-body.md
{
  echo "Fixes and findings from the OCE install test on issue #$ISSUE."
  echo
  echo "- Run result: **$result**"
  echo "- Rounds: $(jq -r '"\(.rounds) of \(.max_rounds)"' "$W/state.json" 2>/dev/null)"
  echo
  echo "## What the agent changed"
  echo
  jq -r 'select(.applied) | "- Round \(.round) (cause: \(.cause)): \(.summary) Fix: \(.fix)"' "$W/fixes.jsonl" 2>/dev/null | cut -c1-600
  echo
  [ "$result" = PASS ] && echo "The run passed after these changes." ||
    echo "**The run did not pass after these changes.** This PR is a draft. Check it before you use it."
  echo
  echo "Review the diff with care: the agent wrote it. CODEOWNERS review is required."
  echo
  echo "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
} | python3 -I "$ROOT/scripts/redact.py" > "$body"

draft=""; [ "$result" = PASS ] || draft=--draft
existing=$(gh pr list --repo "$REPOSITORY" --head "$branch" --json url -q '.[0].url' 2>/dev/null || true)
if [ -n "$existing" ]; then
  gh pr edit "$existing" --repo "$REPOSITORY" --body-file "$body" >/dev/null
  echo "$existing"
else
  gh pr create --repo "$REPOSITORY" --head "$branch" --base main $draft \
    --title "fix(oce-tests): fixes and findings from issue #$ISSUE" \
    --body-file "$body" --label agent/reviewable-code
fi
