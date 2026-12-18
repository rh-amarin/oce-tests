#!/usr/bin/env bash
# Delete the gateway made by gateway-up.sh (fullsend or external), if there is one.
# Usage: gateway-down.sh   (env as gateway-up.sh; OCE_GW_DIR picks which one)
set -euo pipefail
umask 077
set +x
H=$(cd "$(dirname "$0")" && pwd)
: "${OCE_GW_DIR:?Set OCE_GW_DIR}"
# Stop a gateway-up.sh that is still running, so it cannot make more after this.
if [ -s "$OCE_GW_DIR/pid" ]; then kill "$(cat "$OCE_GW_DIR/pid")" 2>/dev/null || true; sleep 2; fi
[ -s "$OCE_GW_DIR/name" ] || { echo "gateway-down: no gateway was requested"; exit 0; }
# A new management token: the last one lived at most 180 s.
f="$OCE_GW_DIR/hs-access"
BROKER_AUDIENCE=hypershell-api bash "$H/ci-broker-exchange.sh" "$f"
hsctl login --token-file "$f" --url "$HYPERSHELL_API_URL" >/dev/null
rm -f "$f"
id=$(cat "$OCE_GW_DIR/id" 2>/dev/null || true)
if [ -z "$id" ]; then
  # Stopped between apply and the id lookup: find it by name.
  id=$(hsctl list gateways -o json | jq -r --arg n "$(cat "$OCE_GW_DIR/name")" '(.items//.)[] | select(.name==$n) | .id' | head -1)
fi
[ -n "$id" ] || { echo "gateway-down: no gateway to delete"; exit 0; }
hsctl delete gateway "$id" --yes
: > "$OCE_GW_DIR/deleted"
echo "gateway-down: deletion requested for gateway $id"
