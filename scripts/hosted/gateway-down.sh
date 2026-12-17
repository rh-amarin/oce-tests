#!/usr/bin/env bash
# Delete the fixer gateway made by gateway-up.sh, if there is one. Always run it.
# Usage: gateway-down.sh   (env as gateway-up.sh)
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
: "${OCE_GW_DIR:?Set OCE_GW_DIR}"
# Stop a gateway-up.sh that is still running, so it cannot make more after this.
if [ -s "$OCE_GW_DIR/pid" ]; then kill "$(cat "$OCE_GW_DIR/pid")" 2>/dev/null || true; sleep 2; fi
id=$(cat "$OCE_GW_DIR/id" 2>/dev/null || true)
if [ -z "$id" ] && [ -s "$OCE_GW_DIR/name" ]; then
  # Killed between apply and id lookup: find it by name.
  f="$OCE_GW_DIR/kc-access"
  KEYCLOAK_URL=$FLEET_KEYCLOAK_URL REALM=$FLEET_REALM REQUESTER=ci-federation IDP_ALIAS=github-actions \
    bash "$ROOT/scripts/hosted/keyless-exchange.sh" "$f" && hsctl login --token-file "$f" --url "$FLEET_API_URL" >/dev/null
  rm -f "$f"
  id=$(hsctl list gateways -o json | jq -r --arg n "$(cat "$OCE_GW_DIR/name")" '(.items//.)[] | select(.name==$n) | .id' | head -1)
fi
[ -n "$id" ] || { echo "gateway-down: no fixer gateway to delete"; exit 0; }
# A new token: the run may have outlived the last one.
f="$OCE_GW_DIR/kc-access"
if KEYCLOAK_URL=$FLEET_KEYCLOAK_URL REALM=$FLEET_REALM REQUESTER=ci-federation IDP_ALIAS=github-actions \
     bash "$ROOT/scripts/hosted/keyless-exchange.sh" "$f"; then
  hsctl login --token-file "$f" --url "$FLEET_API_URL" >/dev/null
fi
rm -f "$f"
hsctl delete gateway "$id" --yes
echo "gateway-down: deletion requested for gateway $id"
