#!/usr/bin/env bash
# Record the OpenShell version of the gateway under test (the hyp1 gateway that
# OCE sends its sandboxes to; SA_FILE holds its service-account bundle).
# Read-only: one `openshell status` call. hyp1 stays read-only.
#
# Usage: openshell-version.sh OUT_JSON
# Writes {"gateway_server": "...", "version": "...", "status": "..."}; on any
# failure it writes the reason instead, so the report can say why it is missing.
set -uo pipefail
umask 077
set +x
ROOT=$(cd "$(dirname "$0")/.." && pwd)
out=${1:?usage: openshell-version.sh OUT_JSON}
name=oce-under-test
fail() { jq -n --arg e "$1" '{error:$e}' > "$out"; echo "openshell-version: $1" >&2; exit 0; }
[ -s "${SA_FILE:-}" ] || fail "SA_FILE is not set"
command -v openshell >/dev/null || fail "openshell CLI not installed"
python3 -I "$ROOT/scripts/sa_login.py" --bundle "$SA_FILE" --gateway "$name" >/dev/null || fail "gateway login failed"
st=$(openshell -g "$name" status 2>&1) || fail "openshell status failed: $(printf '%s' "$st" | tail -n1 | cut -c1-200)"
field() { printf '%s\n' "$st" | sed -n "s/^ *$1: *//p" | head -n1; }
jq -n --arg server "$(field Server)" --arg version "$(field Version)" --arg status "$(field Status)" \
  '{gateway_server:$server, version:$version, status:$status}' > "$out"
echo "openshell-version: gateway under test runs OpenShell $(field Version)"
