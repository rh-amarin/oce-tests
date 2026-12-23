#!/usr/bin/env bash
# Merge only the exact result produced by this protected main-branch run.
set -euo pipefail
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
W=${1:?usage: merge-passing-result.sh WORK_DIR PR_URL}
PR=${2:?usage: merge-passing-result.sh WORK_DIR PR_URL}
: "${GH_TOKEN:?}" "${GH_READ_TOKEN:?}" "${REPOSITORY:?}" "${ISSUE:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_SHA:?}" "${GITHUB_REF:?}" "${GITHUB_WORKFLOW_REF:?}" "${OCE_TEST_GW_DIR:?}" "${OCE_GW_DIR:?}"
[[ "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$ISSUE" =~ ^[0-9]+$ && "$GITHUB_RUN_ID" =~ ^[0-9]+$ ]] || exit 1
case "$PR" in "https://github.com/$REPOSITORY/pull/"*) number=${PR##*/} ;; *) exit 1 ;; esac
[[ "$number" =~ ^[0-9]+$ ]] || exit 1
[ "$GITHUB_REF" = refs/heads/main ] && [ "$GITHUB_WORKFLOW_REF" = "$REPOSITORY/.github/workflows/oce-test.yml@refs/heads/main" ] || exit 1
base=$(jq -er '.base_sha | select(test("^[0-9a-f]{40}$"))' "$W/state.json")
candidate=$(jq -er '.candidate_sha | select(test("^[0-9a-f]{40}$"))' "$W/state.json")
head=$(cat "$W/result-head")
[[ "$head" =~ ^[0-9a-f]{40}$ ]] && [ "$GITHUB_SHA" = "$base" ] && [ "$(git -C "$ROOT" rev-parse HEAD)" = "$base" ] || exit 1
jq -e --arg candidate "$candidate" '.result == "PASS" and .tested_sha == $candidate' "$W/state.json" >/dev/null
jq -e '.gone == true and (.kept // false) == false' "$W/cleanup.json" >/dev/null
[ -e "$OCE_TEST_GW_DIR/deleted" ] && [ -e "$OCE_GW_DIR/shared" ] || exit 1
git -C "$ROOT" merge-base --is-ancestor "$base" "$candidate"
git -C "$ROOT" merge-base --is-ancestor "$candidate" "$head"
changed=$(git -C "$ROOT" diff --no-renames --name-only "$base" "$candidate")
[ -z "$changed" ] || [ "$changed" = install-oce.sh ] || exit 1
[ "$(git -C "$ROOT" ls-tree "$base" -- install-oce.sh | cut -d ' ' -f 1)" = 100755 ]
[ "$(git -C "$ROOT" ls-tree "$candidate" -- install-oce.sh | cut -d ' ' -f 1)" = 100755 ]
[ "$(git -C "$ROOT" diff --no-renames --name-only "$candidate" "$head")" = results/index.json ] || exit 1
[ "$(git -C "$ROOT" rev-parse "$candidate:install-oce.sh")" = "$(git -C "$ROOT" rev-parse "$head:install-oce.sh")" ] || exit 1
# The publisher's protected local index must be exactly the PR's index.
git -C "$ROOT" show "$head:results/index.json" | cmp -s - "$W/index.json"
jq -e --arg issue "$ISSUE" --arg base "$base" --arg candidate "$candidate" \
  --arg run "https://github.com/$REPOSITORY/actions/runs/$GITHUB_RUN_ID" \
  '.tests[$issue] | .result == "PASS" and .base_commit == $base and .tested_commit == $candidate and .run == $run' "$W/index.json" >/dev/null

check_remote() {
  # The user-approved label must still be present, and GitHub must enforce
  # current-base checks from the GitHub Actions app even for administrators.
  GH_TOKEN=$GH_READ_TOKEN python3 -I "$ROOT/scripts/gate.py" --repo "$REPOSITORY" --issue "$ISSUE" >/dev/null
  GH_TOKEN=$GH_READ_TOKEN gh api graphql \
    -f query='query($owner:String!,$name:String!){repository(owner:$owner,name:$name){ref(qualifiedName:"refs/heads/main"){branchProtectionRule{isAdminEnforced requiresStrictStatusChecks requiredStatusChecks{context app{databaseId}}}}}}' \
    -f owner="${REPOSITORY%/*}" -f name="${REPOSITORY#*/}" | jq -e '
    .data.repository.ref.branchProtectionRule |
    .isAdminEnforced == true and .requiresStrictStatusChecks == true and
    any(.requiredStatusChecks[]?; .context == "checks" and .app.databaseId == 15368)' >/dev/null
  [ "$(GH_TOKEN=$GH_READ_TOKEN gh api "repos/$REPOSITORY/branches/main" --jq .commit.sha)" = "$base" ]
  GH_TOKEN=$GH_READ_TOKEN gh api "repos/$REPOSITORY/pulls/$number" | jq -e \
    --arg repo "$REPOSITORY" --arg branch "oce-agent/issue-$ISSUE" --arg head "$head" --arg base "$base" '
    .state == "open" and .user.login == "rh-amarin-oce-agent[bot]" and
    .head.repo.full_name == $repo and .head.ref == $branch and .head.sha == $head and
    .base.ref == "main" and .base.sha == $base' >/dev/null
}
check_remote
# Required checks are tied to the exact head; recheck every mutable input after waiting.
GH_TOKEN=$GH_READ_TOKEN timeout 900 gh pr checks "$PR" --repo "$REPOSITORY" --required --watch --interval 10 >/dev/null
check_remote
gh pr ready "$PR" --repo "$REPOSITORY" >/dev/null
check_remote
gh pr merge "$PR" --repo "$REPOSITORY" --merge --match-head-commit "$head" >/dev/null
printf 'Merged the verified result pull request.\n'
