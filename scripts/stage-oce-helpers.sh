#!/usr/bin/env bash
# Stage known OCE helper files without sourcing a release-provided staging script.
# Usage: stage-oce-helpers.sh RELEASE_HELPERS RUN_DIR host|sandbox
set -euo pipefail
umask 077
: "${1:?release helpers required}" "${2:?run directory required}" "${3:?execution scope required}"
source_dir=$1
run_dir=$2
case "$3" in host|sandbox) ;; *) echo 'invalid execution scope' >&2; exit 2;; esac
if [ "$3" = host ] && [ "${OCE_TRUSTED_HELPERS:-}" = yes ]; then
  source_dir="$(cd "$(dirname "$0")" && pwd)/trusted-oce"
fi
mkdir -p "$run_dir"
for helper in operator-session.sh request.mts codex-configuration.jq inspect-linear-transcript.mts chat.mts; do
  install -m 600 "$source_dir/$helper" "$run_dir/$helper"
done
install -m 600 "$source_dir/kubernetes/git-revision-audit.mts" "$run_dir/git-revision-audit.mts"
install -m 600 "$source_dir/platform-kubernetes.sh" "$run_dir/platform.sh"
rm -rf "$run_dir/kubernetes"
cp -R "$source_dir/kubernetes" "$run_dir/kubernetes"
