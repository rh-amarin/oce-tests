#!/usr/bin/env bash
set -euo pipefail
umask 077
: "${OCE_INSTALL_OUTPUT:?}" "${FULLSEND_VALIDATED_ITERATION_DIR:?}"
src=$FULLSEND_VALIDATED_ITERATION_DIR/agent-result.json
[ -f "$src" ] || src=$FULLSEND_VALIDATED_ITERATION_DIR/output/agent-result.json
[ -s "$src" ] || { echo 'missing validated result' >&2; exit 1; }
install -m 600 "$src" "$OCE_INSTALL_OUTPUT"
