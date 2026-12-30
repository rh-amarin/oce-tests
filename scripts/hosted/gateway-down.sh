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
[ ! -e "$OCE_GW_DIR/shared" ] || { echo "gateway-down: keeping shared gateway"; exit 0; }
[ -s "$OCE_GW_DIR/name" ] || { echo "gateway-down: no gateway was requested"; exit 0; }
id=$(cat "$OCE_GW_DIR/id" 2>/dev/null || true)
[ -n "$id" ] || { echo "gateway-down: gateway creation outcome is uncertain; reconcile by ID" >&2; exit 1; }
# A new management token: the last one lived at most 180 s.
f="$OCE_GW_DIR/hs-access"
BROKER_AUDIENCE=hypershell-api bash "$H/ci-broker-exchange.sh" "$f"
hsctl login --token-file "$f" --url "$HYPERSHELL_API_URL" >/dev/null
rm -f "$f"
hsctl delete gateway "$id" --yes
if [ "${OCE_NATIVE:-}" = true ]; then
  for _ in {1..30}; do
    if hsctl list gateways -o json | jq -e --arg id "$id" '(.items | type == "array") and
        ((.metadata.continue // "") == "") and all(.items[]; .id != $id)' >/dev/null; then
      : > "$OCE_GW_DIR/deleted"
      exit 0
    fi
    sleep 4
  done
  exit 1
fi
: > "$OCE_GW_DIR/deleted"
echo "gateway-down: deletion requested for gateway $id"
