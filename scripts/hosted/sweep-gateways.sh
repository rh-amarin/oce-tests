#!/usr/bin/env bash
# Nightly: delete hyp0 gateways this workflow made and left behind.
#   oce-test-<issue>-<run>-external   external gateways (kept while the issue has agent/keep-install)
#   oce-test-<issue>-<run>-fullsend   fullsend gateways
# Old names, still swept for a transition:
#   oce-fs<issue>-<run>   old external gateways (same keep rule)
#   oce-fix-<run>-<try>   old fullsend gateways
# A gateway is deleted only when its run has finished. When the run or the issue
# labels cannot be read, the gateway is kept: never delete by mistake.
# Env: HYPERSHELL_API_URL, CI_PROVIDER, FLEET_AUD, BROKER_SERVICE_ACCOUNT,
#      GITHUB_REPOSITORY, GH_TOKEN (actions: read, issues: read)
set -euo pipefail
umask 077
set +x
H=$(cd "$(dirname "$0")" && pwd)
: "${HYPERSHELL_API_URL:?}" "${GITHUB_REPOSITORY:?}"
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
BROKER_AUDIENCE=hypershell-api bash "$H/ci-broker-exchange.sh" "$d/t"
hsctl login --token-file "$d/t" --url "$HYPERSHELL_API_URL" >/dev/null
rm -f "$d/t"
hsctl list gateways -o json | jq -r '(.items // [])[] | "\(.id) \(.name)"' > "$d/gws"
n=0
while read -r id name; do
  case "$name" in
    oce-test-*-*-external) issue=${name#oce-test-}; run=${issue#*-}; run=${run%-external}; issue=${issue%%-*} ;;
    oce-test-*-*-fullsend) issue=""; run=${name#oce-test-}; run=${run#*-}; run=${run%-fullsend} ;;
    oce-fs*-*) issue=${name#oce-fs}; run=${issue#*-}; issue=${issue%%-*} ;;
    oce-fix-*-*) issue=""; run=${name#oce-fix-}; run=${run%%-*} ;;
    *) continue ;;
  esac
  case "$run$issue" in *[!0-9]*|'') continue ;; esac
  if ! status=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$run" --jq .status 2>/dev/null); then
    echo "sweep-gateways: cannot read run $run; keeping $name"; continue
  fi
  [ "$status" = completed ] || { echo "sweep-gateways: run $run is $status; keeping $name"; continue; }
  if [ -n "$issue" ]; then
    if ! labels=$(gh issue view "$issue" --repo "$GITHUB_REPOSITORY" --json labels -q '.labels[].name' 2>/dev/null); then
      echo "sweep-gateways: cannot read issue $issue; keeping $name"; continue
    fi
    if printf '%s\n' "$labels" | grep -qx agent/keep-install; then
      echo "sweep-gateways: issue $issue keeps its install; keeping $name"; continue
    fi
  fi
  echo "sweep-gateways: deleting $name ($id)"
  hsctl delete gateway "$id" --yes >/dev/null || echo "::warning::could not delete gateway $name"
  n=$((n + 1))
done < "$d/gws"
echo "sweep-gateways: $n gateway(s) deleted"
