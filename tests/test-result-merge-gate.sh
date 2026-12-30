#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
D=$(mktemp -d)
trap 'rm -rf "$D"' EXIT
repo=$D/repo
mkdir -p "$repo/scripts" "$repo/results" "$D/work" "$D/bin" "$D/gw" "$D/test-gw"
cp "$ROOT/scripts/merge-passing-result.sh" "$repo/scripts/"
printf 'import os, sys; sys.exit(3 if os.getenv("DENY_GATE") else 0)\n' > "$repo/scripts/gate.py"
printf '#!/bin/sh\necho base\n' > "$repo/install-oce.sh"
chmod +x "$repo/install-oce.sh"
printf '{"schema":1,"tests":{}}\n' > "$repo/results/index.json"
git -C "$repo" init -q
git -C "$repo" add .
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm base
base=$(git -C "$repo" rev-parse HEAD)
printf '#!/bin/sh\necho fixed\n' > "$repo/install-oce.sh"
git -C "$repo" add install-oce.sh
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm candidate
candidate=$(git -C "$repo" rev-parse HEAD)
jq -n --arg base "$base" --arg candidate "$candidate" '{schema:1,tests:{"7":{result:"PASS",base_commit:$base,tested_commit:$candidate,run:"https://github.com/example/test/actions/runs/99"}}}' > "$repo/results/index.json"
cp "$repo/results/index.json" "$D/work/index.json"
git -C "$repo" add results/index.json
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm result
head=$(git -C "$repo" rev-parse HEAD)
git -C "$repo" checkout -q --detach "$base"
jq -n --arg base "$base" --arg candidate "$candidate" '{result:"PASS",base_sha:$base,candidate_sha:$candidate,tested_sha:$candidate}' > "$D/work/state.json"
printf '{"gone":true}\n' > "$D/work/cleanup.json"
printf '%s\n' "$head" > "$D/work/result-head"
touch "$D/gw/shared" "$D/test-gw/deleted"
cat > "$D/bin/gh" <<'EOS'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALLS"
case "$*" in
  *'branches/main/protection'*) [ "$GH_TOKEN" = protection ] && printf '{"enforce_admins":{"enabled":%s},"required_status_checks":{"strict":%s,"checks":[{"context":"checks","app_id":%s}]}}\n' "${PROTECTION_ENABLED:-true}" "${STRICT_ENABLED:-true}" "${CHECK_APP:-15368}" ;;
  *'branches/main --jq'*) printf '%s\n' "${REMOTE_BASE:-$BASE}" ;;
  *'pulls/42'*) if [ -e "$CHANGED_HEAD" ]; then REMOTE_HEAD=0000000000000000000000000000000000000000; fi; jq -n --arg repo "$REPOSITORY" --arg head "${REMOTE_HEAD:-$HEAD_SHA}" --arg base "$BASE" '{state:"open",user:{login:"rh-amarin-oce-agent[bot]"},head:{repo:{full_name:$repo},ref:"oce-agent/issue-7",sha:$head},base:{ref:"main",sha:$base}}' ;;
  *'/check-runs?per_page=100'*)
    [ "$GH_TOKEN" = reader ] || exit 1
    count=0; [ ! -s "$CHECK_COUNT" ] || count=$(cat "$CHECK_COUNT")
    count=$((count+1)); printf '%s' "$count" > "$CHECK_COUNT"
    if [ "$count" -le "${CHECK_DELAY:-0}" ]; then printf '{"check_runs":[]}\n'
    else printf '{"check_runs":[{"name":"checks","app":{"id":15368}}]}\n'; fi ;;
  *'pr checks'*) [ "${CHANGE_AFTER_CHECK:-no}" != yes ] || touch "$CHANGED_HEAD"; [ "${FAIL_CHECK:-no}" != yes ] ;;
  *'pr ready'*|*'pr merge'*) : ;;
  *) exit 1 ;;
esac
EOS
chmod +x "$D/bin/gh"
export PATH="$D/bin:$PATH" CALLS="$D/calls" BASE="$base" HEAD_SHA="$head" CHANGED_HEAD="$D/changed-head" CHECK_COUNT="$D/check-count"
export GH_TOKEN=reporter GH_READ_TOKEN=reader GH_PROTECTION_TOKEN=protection REPOSITORY=example/test ISSUE=7 GITHUB_RUN_ID=99 GITHUB_SHA="$base" GITHUB_REF=refs/heads/main
export GITHUB_WORKFLOW_REF=example/test/.github/workflows/oce-test.yml@refs/heads/main OCE_GW_DIR="$D/gw" OCE_TEST_GW_DIR="$D/test-gw"
PR=https://github.com/example/test/pull/42
bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null
grep -q 'pr merge .*--match-head-commit' "$CALLS"
# Native runs require independent challenge evidence and complete cleanup.
for reason in native-cleanup native-challenge installer-change-needs-human-review; do
  : > "$CALLS"
  if OCE_NATIVE=true bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null 2>&1; then exit 1; fi
  [ "$(cat "$D/work/merge-stop")" = "$reason" ] && [ ! -s "$CALLS" ] || exit 1
  case "$reason" in
    native-cleanup) touch "$D/work/native-clean" ;;
    native-challenge) printf '%064d\n' 0 > "$D/work/challenge.sha256" ;;
  esac
done
# A required check can appear after the result PR is pushed.
printf '#!/usr/bin/env bash\nexit 0\n' > "$D/bin/sleep"; chmod +x "$D/bin/sleep"
rm -f "$CHECK_COUNT"; : > "$CALLS"
CHECK_DELAY=2 bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null
[ "$(cat "$CHECK_COUNT")" = 3 ]
grep -q 'pr merge .*--match-head-commit' "$CALLS"
rm -f "$CHECK_COUNT"; : > "$CALLS"
if CHECK_DELAY=100 bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null 2> "$D/missing-check.err"; then echo 'missing required check accepted' >&2; exit 1; fi
grep -q 'merge gate stopped at required-check-not-started' "$D/missing-check.err"
! grep -q 'pr merge ' "$CALLS"
rm -f "$CHECK_COUNT" "$D/bin/sleep"
for scenario in protection strict app head base checks race authorization; do
  : > "$CALLS"
  case "$scenario" in
    protection) export PROTECTION_ENABLED=false ;;
    strict) export STRICT_ENABLED=false ;;
    app) export CHECK_APP=99999 ;;
    head) export REMOTE_HEAD=0000000000000000000000000000000000000000 ;;
    base) export REMOTE_BASE=0000000000000000000000000000000000000000 ;;
    checks) export FAIL_CHECK=yes ;;
    race) export CHANGE_AFTER_CHECK=yes ;;
    authorization) export DENY_GATE=yes ;;
  esac
  if bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null 2>&1; then echo "unsafe merge allowed: $scenario" >&2; exit 1; fi
  ! grep -q 'pr merge ' "$CALLS"
  unset PROTECTION_ENABLED STRICT_ENABLED CHECK_APP REMOTE_HEAD REMOTE_BASE FAIL_CHECK CHANGE_AFTER_CHECK DENY_GATE
  rm -f "$CHANGED_HEAD"
done
jq --arg base "$base" '.tested_sha=$base' "$D/work/state.json" > "$D/work/state.tmp"; mv "$D/work/state.tmp" "$D/work/state.json"
: > "$CALLS"
if bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null 2>&1; then echo 'untested candidate allowed' >&2; exit 1; fi
[ ! -s "$CALLS" ]
jq --arg candidate "$candidate" '.tested_sha=$candidate' "$D/work/state.json" > "$D/work/state.tmp"; mv "$D/work/state.tmp" "$D/work/state.json"
rm "$D/test-gw/deleted"
: > "$CALLS"
if bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null 2>&1; then echo 'uncertain gateway cleanup allowed' >&2; exit 1; fi
[ ! -s "$CALLS" ]
touch "$D/test-gw/deleted"
printf 'unexpected\n' >> "$D/work/index.json"
if bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null 2>&1; then echo 'altered index allowed' >&2; exit 1; fi
[ ! -s "$CALLS" ]
jq '.result="FAIL"' "$D/work/state.json" > "$D/work/state.tmp"; mv "$D/work/state.tmp" "$D/work/state.json"
: > "$CALLS"
if bash "$repo/scripts/merge-passing-result.sh" "$D/work" "$PR" >/dev/null 2>&1; then echo 'failed test allowed to merge' >&2; exit 1; fi
[ ! -s "$CALLS" ]
# Reporting and protection tokens request disjoint least-privilege scopes.
cat > "$D/bin/curl" <<'EOS'
#!/usr/bin/env bash
body=''
while [ "$#" -gt 0 ]; do
  if [ "$1" = -d ]; then shift; body=$1; fi
  shift
done
if [ -n "$body" ]; then printf '%s\n' "$body" > "$TOKEN_BODY"; printf '{"token":"fake-token"}\n'
else printf '{"id":123}\n'; fi
EOS
chmod +x "$D/bin/curl"
openssl genrsa -out "$D/app-key.pem" 2048 >/dev/null 2>&1
export OCE_AGENT_APP_ID=123 OCE_AGENT_APP_KEY="$(cat "$D/app-key.pem")" TOKEN_BODY="$D/token-body"
bash "$ROOT/scripts/app-token.sh" "$D/token" >/dev/null
jq -e '.permissions == {issues:"write",pull_requests:"write",contents:"write",metadata:"read"}' "$TOKEN_BODY" >/dev/null
OCE_APP_PROTECTION_READ=yes bash "$ROOT/scripts/app-token.sh" "$D/token" >/dev/null
jq -e '.permissions == {administration:"read",metadata:"read"}' "$TOKEN_BODY" >/dev/null
echo 'Protected result merge checks passed.'
