#!/usr/bin/env bash
# Mint a GitHub App installation token for this repository only.
# Usage: app-token.sh OUT_FILE
# Needs OCE_AGENT_APP_ID, OCE_AGENT_APP_KEY (PEM), REPOSITORY (owner/name).
# The token is limited to this repository and to issues, pull requests and
# contents. The report purpose narrows pull requests to read. It expires after
# one hour. Under GitHub Actions it is masked first.
set -euo pipefail
umask 077
set +x
out=${1:?usage: app-token.sh OUT_FILE}
: "${OCE_AGENT_APP_ID:?}"; : "${OCE_AGENT_APP_KEY:?}"; : "${REPOSITORY:?}"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
printf '%s\n' "$OCE_AGENT_APP_KEY" > "$tmp/key.pem"
b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
now=$(date +%s)
header=$(printf '{"alg":"RS256","typ":"JWT"}' | b64url)
payload=$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' $((now - 60)) $((now + 540)) "$OCE_AGENT_APP_ID" | b64url)
sig=$(printf '%s.%s' "$header" "$payload" | openssl dgst -sha256 -sign "$tmp/key.pem" | b64url)
jwt="$header.$payload.$sig"
printf 'header = "Authorization: Bearer %s"\nheader = "Accept: application/vnd.github+json"\n' "$jwt" > "$tmp/auth"
inst=$(curl -fsS -K "$tmp/auth" "https://api.github.com/repos/$REPOSITORY/installation" | jq -er .id)
name=${REPOSITORY#*/}
case "${OCE_APP_TOKEN_PURPOSE:-workflow}" in
  workflow) pr_access=write ;;
  report) pr_access=read ;;
  *) echo 'unsupported App token purpose' >&2; exit 1 ;;
esac
body=$(jq -nc --arg r "$name" --arg pr "$pr_access" '{repositories:[$r], permissions:{issues:"write", pull_requests:$pr, contents:"write", metadata:"read"}}')
tok=$(curl -fsS -K "$tmp/auth" -X POST -d "$body" "https://api.github.com/app/installations/$inst/access_tokens" | jq -er .token)
[ -z "${GITHUB_ACTIONS:-}" ] || echo "::add-mask::$tok"
printf '%s' "$tok" > "$out"
