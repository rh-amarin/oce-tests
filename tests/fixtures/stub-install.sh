#!/usr/bin/env bash
# Stand-in for install-oce.sh in tests. Same commands the controller uses:
# run, delete PREFIX, list. Writes steps.tsv and versions.json like the real one.
# The run passes once install-oce.sh in STUB_REPO holds "STUB_FIXED".
# STUB_SLEEP=N makes the install step sleep N seconds (time-limit tests).
# STUB_CANARY_FILE: its content is printed into the step log (secret leak tests).
set -euo pipefail
: "${RUN_DIR:?}" "${OCE_PREFIX:?}" "${STUB_REPO:?}"
mkdir -p "$RUN_DIR/run"
steps=$RUN_DIR/run/steps.tsv
row() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" 1 "$RUN_DIR/run/$1.log" >> "$steps"; }
case "${1:-}" in
  run)
    [ -n "${FROM:-}" ] || rm -f "$steps"
    echo "$(date +%s) FROM=${FROM:-} FRESH=${FRESH:-}" >> "$RUN_DIR/calls"
    : > "$RUN_DIR/installed"
    printf '{"oce":{"channel":"latest","revision":"abc123","controller":"c@sha256:1","runtime":"r@sha256:2","image_created":"2026-12-17"},"envoy":null}\n' > "$RUN_DIR/versions.json"
    if [ -z "${FROM:-}" ]; then echo ok > "$RUN_DIR/run/images.log"; row images pass; fi
    [ -z "${STUB_SLEEP:-}" ] || sleep "$STUB_SLEEP"
    if grep -q STUB_FIXED "$STUB_REPO/install-oce.sh"; then
      echo ok > "$RUN_DIR/run/install.log"; row install pass; exit 0
    fi
    {
      echo "helm: error: values key missing"
      [ -z "${STUB_CANARY_FILE:-}" ] || echo "client_secret used: $(cat "$STUB_CANARY_FILE")"
    } > "$RUN_DIR/run/install.log"
    row install FAIL
    exit 1 ;;
  delete)
    [ "${CONFIRM:-}" = yes ] || exit 1
    [ "$2" = "$OCE_PREFIX" ] || exit 1
    rm -f "$RUN_DIR/installed" ;;
  list)
    [ ! -e "$RUN_DIR/installed" ] || echo "$OCE_PREFIX $OCE_PREFIX-system ready" ;;
  *) exit 2 ;;
esac
