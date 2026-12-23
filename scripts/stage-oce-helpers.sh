#!/usr/bin/env bash
# Use the runner's pinned helper snapshot for privileged OCE API operations.
set -euo pipefail
: "${OCE_TRUSTED_HELPERS_DIR:?}" "${RUN_DIR:?}"
for f in operator-session.sh request.mts codex-configuration.jq inspect-linear-transcript.mts chat.mts; do
  install -m 600 "$OCE_TRUSTED_HELPERS_DIR/$f" "$RUN_DIR/$f"
done
install -m 600 "$OCE_TRUSTED_HELPERS_DIR/kubernetes/git-revision-audit.mts" "$RUN_DIR/git-revision-audit.mts"
install -m 600 "$OCE_TRUSTED_HELPERS_DIR/platform-kubernetes.sh" "$RUN_DIR/platform.sh"
rm -rf "$RUN_DIR/kubernetes"
cp -R "$OCE_TRUSTED_HELPERS_DIR/kubernetes" "$RUN_DIR/kubernetes"
