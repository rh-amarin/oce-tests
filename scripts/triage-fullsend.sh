#!/usr/bin/env bash
# Run native Triage on the existing gateway; Google credentials stay there.
set -euo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${OCE_GW_DIR:?}" "${WORK_DIR:?}" "${ISSUE:?}" "${GITHUB_REPOSITORY:?}"
for _ in $(seq 1 180); do
  [ ! -e "$OCE_GW_DIR/failed" ] || { echo '::warning::Triage gateway setup failed'; exit 1; }
  [ ! -e "$OCE_GW_DIR/ready" ] || break
  sleep 5
done
[ -e "$OCE_GW_DIR/ready" ] || { echo '::warning::Triage gateway timed out'; exit 1; }
gw=$(cat "$OCE_GW_DIR/name")
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" >/dev/null
python3 -I "$ROOT/scripts/hosted/gateway_login.py" --gateway "$gw" --gateway-file "$OCE_GW_DIR/gateway.json" --loop 120 >/dev/null &
renew=$!
trap 'kill "$renew" 2>/dev/null || true; wait "$renew" 2>/dev/null || true; rm -f "$placeholder"' EXIT
placeholder="$WORK_DIR/triage-placeholder.json"
printf '{"type":"service_account","note":"credentials remain on the gateway"}\n' > "$placeholder"
export GOOGLE_APPLICATION_CREDENTIALS="$placeholder"
export OCE_TRIAGE_NO_CREDENTIAL_FILE="$WORK_DIR/no-triage-credential"
export OPENSHELL_GATEWAY="$gw" FULLSEND_GATEWAY_NAME="$gw"
export GITHUB_ISSUE_URL="${GITHUB_SERVER_URL:-https://github.com}/$GITHUB_REPOSITORY/issues/$ISSUE"
export FULLSEND_WORK_ITEM_URL="$GITHUB_ISSUE_URL" REPO_FULL_NAME="$GITHUB_REPOSITORY"
fullsend run triage --forge github --fullsend-dir "$ROOT/.fullsend" --target-repo "$ROOT"
