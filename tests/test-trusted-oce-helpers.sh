#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
D=$(mktemp -d)
trap 'rm -rf "$D"' EXIT
mkdir -p "$D/release"
# If a release-provided staging script were sourced, this marker would appear.
printf 'touch "%s"\n' "$D/untrusted-executed" > "$D/release/stage-session.sh"
OCE_TRUSTED_HELPERS=yes bash "$ROOT/scripts/stage-oce-helpers.sh" "$D/release" "$D/host" host
cmp "$ROOT/scripts/trusted-oce/operator-session.sh" "$D/host/operator-session.sh"
cmp "$ROOT/scripts/trusted-oce/chat.mts" "$D/host/chat.mts"
[ ! -e "$D/untrusted-executed" ]
# Sandboxed installation still stages the selected release's helper files.
cp -R "$ROOT/scripts/trusted-oce/." "$D/release/"
printf '# selected release helper\n' > "$D/release/operator-session.sh"
OCE_TRUSTED_HELPERS=yes bash "$ROOT/scripts/stage-oce-helpers.sh" "$D/release" "$D/sandbox" sandbox
cmp "$D/release/operator-session.sh" "$D/sandbox/operator-session.sh"
[ ! -e "$D/untrusted-executed" ]
echo 'trusted host and isolated release helper staging passed'
