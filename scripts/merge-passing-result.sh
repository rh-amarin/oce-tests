#!/usr/bin/env bash
# Merge only the exact result produced by this protected main-branch run.
set -euo pipefail
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
fail() {
  if [ "${OCE_NATIVE:-}" = true ]; then echo "$1" > "$W/merge-stop"; fi
  printf "::warning::merge gate stopped at %s\n" "$1" >&2; exit 1; }
W=${1:?usage: merge-passing-result.sh WORK_DIR PR_URL}
PR=${2:?usage: merge-passing-result.sh WORK_DIR PR_URL}
: "${GH_TOKEN:?}" "${GH_READ_TOKEN:?}" "${GH_PROTECTION_TOKEN:?}" "${REPOSITORY:?}" "${ISSUE:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_SHA:?}" "${GITHUB_REF:?}" "${GITHUB_WORKFLOW_REF:?}" "${OCE_TEST_GW_DIR:?}" "${OCE_GW_DIR:?}"
[[ "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$ISSUE" =~ ^[0-9]+$ && "$GITHUB_RUN_ID" =~ ^[0-9]+$ ]] || fail input
case "$PR" in "https://github.com/$REPOSITORY/pull/"*) number=${PR##*/} ;; *) fail pull-request-url ;; esac
[[ "$number" =~ ^[0-9]+$ ]] || fail pull-request-url
[ "$GITHUB_REF" = refs/heads/main ] && [ "$GITHUB_WORKFLOW_REF" = "$REPOSITORY/.github/workflows/oce-test.yml@refs/heads/main" ] || fail workflow-context
base=$(jq -er '.base_sha | select(test("^[0-9a-f]{40}$"))' "$W/state.json") || fail state
candidate=$(jq -er '.candidate_sha | select(test("^[0-9a-f]{40}$"))' "$W/state.json") || fail state
head=$(cat "$W/result-head") || fail result-head
[[ "$head" =~ ^[0-9a-f]{40}$ ]] && [ "$GITHUB_SHA" = "$base" ] && [ "$(git -C "$ROOT" rev-parse HEAD)" = "$base" ] || fail tested-base
jq -e --arg candidate "$candidate" '.result == "PASS" and .tested_sha == $candidate' "$W/state.json" >/dev/null || fail test-result
jq -e '.gone == true and (.kept // false) == false' "$W/cleanup.json" >/dev/null || fail install-cleanup
[ -e "$OCE_TEST_GW_DIR/deleted" ] || fail gateway-cleanup
if [ "${OCE_NATIVE:-}" = true ]; then
  [ "${OCE_PLANT_BUG:-}" != yes ] && [ -e "$W/native-clean" ] || fail native-cleanup
  grep -Eq '^[0-9a-f]{64}$' "$W/challenge.sha256" || fail native-challenge
  # The installer also runs with runner credentials in future jobs.
  [ "$candidate" = "$base" ] || fail installer-change-needs-human-review
else
  [ -e "$OCE_GW_DIR/shared" ] || fail gateway-cleanup
fi
git -C "$ROOT" merge-base --is-ancestor "$base" "$candidate" || fail candidate-ancestry
git -C "$ROOT" merge-base --is-ancestor "$candidate" "$head" || fail result-ancestry
changed=$(git -C "$ROOT" diff --no-renames --name-only "$base" "$candidate")
[ -z "$changed" ] || [ "$changed" = install-oce.sh ] || fail candidate-files
[ "$(git -C "$ROOT" ls-tree "$base" -- install-oce.sh | cut -d ' ' -f 1)" = 100755 ] || fail installer-mode
[ "$(git -C "$ROOT" ls-tree "$candidate" -- install-oce.sh | cut -d ' ' -f 1)" = 100755 ] || fail installer-mode
[ "$(git -C "$ROOT" diff --no-renames --name-only "$candidate" "$head")" = results/index.json ] || fail result-files
[ "$(git -C "$ROOT" rev-parse "$candidate:install-oce.sh")" = "$(git -C "$ROOT" rev-parse "$head:install-oce.sh")" ] || fail installer-content
# The publisher's protected local index must be exactly the PR's index.
git -C "$ROOT" show "$head:results/index.json" | cmp -s - "$W/index.json" || fail result-index
jq -e --arg issue "$ISSUE" --arg base "$base" --arg candidate "$candidate" \
  --arg run "https://github.com/$REPOSITORY/actions/runs/$GITHUB_RUN_ID" \
  '.tests[$issue] | .result == "PASS" and .base_commit == $base and .tested_commit == $candidate and .run == $run' "$W/index.json" >/dev/null || fail result-index

check_remote() {
  # The user-approved label must still be present, and GitHub must enforce
  # current-base checks from the GitHub Actions app even for administrators.
  GH_TOKEN=$GH_READ_TOKEN python3 -I "$ROOT/scripts/gate.py" --repo "$REPOSITORY" --issue "$ISSUE" >/dev/null || fail issue-authorization
  GH_TOKEN=$GH_PROTECTION_TOKEN gh api "repos/$REPOSITORY/branches/main/protection" | jq -e '
    .enforce_admins.enabled == true and .required_status_checks.strict == true and
    any(.required_status_checks.checks[]?; .context == "checks" and .app_id == 15368)' >/dev/null || fail branch-protection
  [ "$(GH_TOKEN=$GH_READ_TOKEN gh api "repos/$REPOSITORY/branches/main" --jq .commit.sha)" = "$base" ] || fail remote-base
  GH_TOKEN=$GH_READ_TOKEN gh api "repos/$REPOSITORY/pulls/$number" | jq -e \
    --arg repo "$REPOSITORY" --arg branch "oce-agent/issue-$ISSUE" --arg head "$head" --arg base "$base" '
    .state == "open" and .user.login == "rh-amarin-oce-agent[bot]" and
    .head.repo.full_name == $repo and .head.ref == $branch and .head.sha == $head and
    .base.ref == "main" and .base.sha == $base' >/dev/null || fail remote-pull-request
}
check_remote
# GitHub may not create the required check immediately after the PR push. Wait
# for the exact head's Actions check to exist before asking gh to watch it.
check_started=no
for _ in $(seq 1 30); do
  if GH_TOKEN=$GH_READ_TOKEN gh api "repos/$REPOSITORY/commits/$head/check-runs?per_page=100" 2>/dev/null |
      jq -e 'any(.check_runs[]?; .name == "checks" and .app.id == 15368)' >/dev/null; then
    check_started=yes; break
  fi
  sleep 2
done
[ "$check_started" = yes ] || fail required-check-not-started
# Required checks are tied to the exact head; recheck every mutable input after waiting.
GH_TOKEN=$GH_READ_TOKEN timeout 840 gh pr checks "$PR" --repo "$REPOSITORY" --required --watch --interval 10 >/dev/null || fail required-checks
check_remote
gh pr ready "$PR" --repo "$REPOSITORY" >/dev/null || fail mark-ready
check_remote
gh pr merge "$PR" --repo "$REPOSITORY" --merge --match-head-commit "$head" >/dev/null || fail merge
touch "$W/merged"
printf 'Merged the verified result pull request.\n'
