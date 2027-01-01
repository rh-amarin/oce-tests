#!/usr/bin/env bash
# Publish the latest result as one draft PR for the issue. A tested fix is a
# separate parent commit; an unverified fix is recorded on a separate ref.
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
W=${1:?usage: open-learning-pr.sh WORK_DIR}
: "${GH_TOKEN:?}" "${REPOSITORY:?}" "${ISSUE:?}" "${GITHUB_RUN_ID:?}"
[[ "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$ISSUE" =~ ^[0-9]+$ && "$GITHUB_RUN_ID" =~ ^[0-9]+$ ]] || exit 1
[ -s "$W/state.json" ] || { echo 'no completed result to publish' >&2; exit 1; }
base=$(jq -er '.base_sha | select(test("^[0-9a-f]{40}$"))' "$W/state.json")
candidate=$(jq -er '.candidate_sha | select(test("^[0-9a-f]{40}$"))' "$W/state.json")
tested=$(jq -r '.tested_sha // ""' "$W/state.json")
result=$(jq -er '.result | select(. == "PASS" or . == "FAIL" or . == "INCONCLUSIVE")' "$W/state.json")
[ "$(git -C "$ROOT" rev-parse HEAD)" = "$base" ] || { echo 'protected baseline changed' >&2; exit 1; }
git -C "$ROOT" merge-base --is-ancestor "$base" "$candidate"
if [ "$candidate" != "$base" ]; then
  [ "$(git -C "$ROOT" diff --no-renames --name-only "$base" "$candidate")" = install-oce.sh ] || { echo 'invalid candidate' >&2; exit 1; }
fi
if [ "$result" = PASS ] && { [ "$tested" != "$candidate" ] || ! jq -e '.gone == true' "$W/cleanup.json" >/dev/null 2>&1; }; then
  result=INCONCLUSIVE
  jq '.result = "INCONCLUSIVE" | .reason = "test verification or cleanup was uncertain"' "$W/state.json" > "$W/state.tmp"
  mv "$W/state.tmp" "$W/state.json"
fi
if [ "${OCE_NATIVE:-}" = true ]; then
  [ "${OCE_PLANT_BUG:-}" != yes ] && [ -e "$W/native-clean" ] || exit 1
  if [ "$result" = PASS ]; then
    [ -e "$W/trusted-verified" ] || exit 1
    grep -Eq '^[0-9a-f]{64}$' "$W/challenge.sha256" || exit 1
  else
    [ -e "$W/trusted-result-received" ] || exit 1
  fi
fi
if [ "$result" = PASS ]; then parent=$candidate; else parent=$base; fi
branch="oce-agent/issue-$ISSUE"
base_branch=${OCE_RESULT_BASE:-main}
[[ "$base_branch" =~ ^[A-Za-z0-9._/-]+$ && "$base_branch" != *..* && "$base_branch" != /* && "$base_branch" != */ ]] || exit 1
remote="https://github.com/$REPOSITORY.git"
askpass=$(mktemp "${RUNNER_TEMP:-/tmp}/oce-askpass.XXXXXXXX")
trap 'rm -f "$askpass"' EXIT
cat > "$askpass" <<'EOF'
#!/usr/bin/env bash
case "$1" in *sername*) printf '%s\n' x-access-token;; *) printf '%s\n' "$GH_TOKEN";; esac
EOF
chmod 700 "$askpass"
export GIT_ASKPASS=$askpass GIT_TERMINAL_PROMPT=0
remote_base=$(git -C "$ROOT" ls-remote --heads "$remote" "refs/heads/$base_branch" | awk '{print $1}')
[ "$remote_base" = "$base" ] || { echo 'result base changed since the test; refusing to publish' >&2; exit 1; }
existing=$(git -C "$ROOT" ls-remote --heads "$remote" "refs/heads/$branch" | awk '{print $1}')
pr_url=''
if [ -n "$existing" ]; then
  [[ "$existing" =~ ^[0-9a-f]{40}$ ]] || exit 1
  pr_url=$(gh pr list --repo "$REPOSITORY" --head "$branch" --state open --json url,author,baseRefName \
    --jq '.[] | select(.author.is_bot == true and .author.login == "app/rh-amarin-oce-agent" and .baseRefName == "'"$base_branch"'") | .url')
  [ -n "$pr_url" ] && [ "$(printf '%s\n' "$pr_url" | wc -l | tr -d ' ')" = 1 ] || { echo 'existing branch is not the expected bot PR' >&2; exit 1; }
  git -C "$ROOT" fetch -q --no-tags "$remote" "$existing"
  [ "$(git -C "$ROOT" show -s --format=%ae "$existing")" = '370275005+rh-amarin-oce-agent[bot]@users.noreply.github.com' ] || { echo 'existing PR has human changes; refusing to replace them' >&2; exit 1; }
  [ "$(git -C "$ROOT" show -s --format=%s "$existing")" = "Record OCE test result for issue #$ISSUE" ] || { echo 'existing PR has unexpected changes' >&2; exit 1; }
fi
if [ "$result" != PASS ] && [ "$candidate" != "$base" ]; then
  fix_branch="oce-candidate/issue-$ISSUE-run-$GITHUB_RUN_ID"
  [ -z "$(git -C "$ROOT" ls-remote --heads "$remote" "refs/heads/$fix_branch")" ] || { echo 'candidate branch already exists' >&2; exit 1; }
  git -C "$ROOT" push -q "$remote" "$candidate:refs/heads/$fix_branch"
  printf 'https://github.com/%s/commit/%s\n' "$REPOSITORY" "$candidate" > "$W/proposed-url"
fi
# Run in a temporary worktree so no untrusted installer is executed here.
worktree="$W/result-pr"
git -C "$ROOT" worktree add -q --detach "$worktree" "$parent"
trap 'git -C "$ROOT" worktree remove -f "$worktree" >/dev/null 2>&1 || true; rm -f "$askpass"' EXIT
mkdir -p "$worktree/results"
channel=${OCE_CHANNEL:-latest}
[[ "$channel" =~ ^[a-z0-9][a-z0-9._-]{0,31}$ ]] || exit 1
index="$worktree/results/index.json"
if [ -e "$index" ]; then
  [ -f "$index" ] && [ ! -L "$index" ] && [ "$(wc -c < "$index")" -le 1000000 ] || exit 1
  jq -e 'type == "object" and .schema == 1 and (.tests | type == "object")' "$index" >/dev/null
else
  printf '{"schema":1,"tests":{}}\n' > "$index"
fi
revision=''
versions="$W/versions.json"
[ -s "$versions" ] || versions="$W/run-dir/versions.json"
if [ -s "$versions" ]; then
  revision=$(jq -er '.oce.revision | select(type == "string" and test("^[0-9a-f]{40}$"))' "$versions") || exit 1
fi
openshell_version=''
if [ -s "$W/openshell.json" ] && jq -e '.version | type == "string" and test("^[A-Za-z0-9._+-]{1,80}$")' "$W/openshell.json" >/dev/null; then
  openshell_version=$(jq -r .version "$W/openshell.json")
fi
metadata=$(python3 -I "$ROOT/scripts/result_metadata.py" "$W")
jq --argjson metadata "$metadata" --arg issue "$ISSUE" --arg result "$result" --arg channel "$channel" --arg revision "$revision" --arg base "$base" \
  --arg openshell "$openshell_version" --arg tested "$tested" --arg run "https://github.com/$REPOSITORY/actions/runs/$GITHUB_RUN_ID" \
  '.tests[$issue] = ($metadata + {result:$result,oce_channel:$channel,oce_revision:$revision,openshell_version:$openshell,base_commit:$base,tested_commit:$tested,run:$run})' \
  "$index" > "$W/index.json"
cp "$W/index.json" "$index"
git -C "$worktree" add -- results/index.json
if [ -z "$existing" ]; then
  git -C "$worktree" -c user.name='rh-amarin-oce-agent[bot]' -c user.email='370275005+rh-amarin-oce-agent[bot]@users.noreply.github.com' commit -qm "Record OCE test result for issue #$ISSUE"
  head=$(git -C "$worktree" rev-parse HEAD)
else
  # Preserve the old PR head and the independently tested candidate as
  # parents. A normal fast-forward push refuses concurrent branch changes.
  tree=$(git -C "$worktree" write-tree)
  head=$(printf 'Record OCE test result for issue #%s\n' "$ISSUE" | git -C "$worktree" \
    -c user.name='rh-amarin-oce-agent[bot]' -c user.email='370275005+rh-amarin-oce-agent[bot]@users.noreply.github.com' \
    commit-tree "$tree" -p "$existing" -p "$parent")
fi
git -C "$worktree" push -q "$remote" "$head:refs/heads/$branch"
printf '%s\n' "$head" > "$W/result-head"
body="$W/result-pr.md"
{
  if [ "${OCE_NATIVE:-}" = true ]; then
    bash "$ROOT/scripts/native-report.sh" "$W"
  else
  printf 'OCE compatibility result for #%s: **%s**.\n\n' "$ISSUE" "$result"
  printf 'Tested installer commit: `%s`.\n\n' "${tested:-not verified}"
  printf 'Run: https://github.com/%s/actions/runs/%s\n' "$REPOSITORY" "$GITHUB_RUN_ID"
  if [ -s "$W/proposed-url" ]; then printf '\nUnverified fix: %s\n' "$(cat "$W/proposed-url")"; fi
  fi
} > "$body"
if [ -n "$pr_url" ]; then
  gh pr edit "$pr_url" --repo "$REPOSITORY" --body-file "$body" >/dev/null
  printf '%s\n' "$pr_url"
else
  gh pr create --repo "$REPOSITORY" --head "$branch" --base "$base_branch" --draft \
    --title "OCE compatibility result for issue #$ISSUE" --body-file "$body"
fi
