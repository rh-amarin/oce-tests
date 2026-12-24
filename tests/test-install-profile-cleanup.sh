#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"
sed -n '/^cleanup_provider() {/,/^}/p' "$ROOT/scripts/install-fullsend.sh" > "$tmp/cleanup.sh"
cat > "$tmp/bin/openshell" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALL_LOG"
case "$*" in *"$FAIL_COMMAND"*) [ -z "$FAIL_COMMAND" ] || exit 1 ;; esac
EOF
chmod +x "$tmp/bin/openshell"
export PATH="$tmp/bin:$PATH" CALL_LOG="$tmp/calls" FAIL_COMMAND=''
run_cleanup() (
  gw=test renew=99999999 watch_pid='' provider_created=yes profile_created=yes
  WORK_DIR="$tmp"
  INSTALLER_TOKEN_FILE="$tmp/token"
  : > "$INSTALLER_TOKEN_FILE"
  # The extracted function exits with the cleanup result.
  source "$tmp/cleanup.sh"
  cleanup_provider
)
run_cleanup
printf '%s\n' '-g test provider delete oce-test-kube' '-g test provider profile delete oce-test-kube' > "$tmp/expected"
cmp "$tmp/expected" "$CALL_LOG"
[ ! -e "$tmp/token" ]
export FAIL_COMMAND='provider profile delete'
if run_cleanup; then echo 'failed profile deletion accepted' >&2; exit 1; fi
[ ! -e "$tmp/token" ]
[ -e "$tmp/gateway-provider-cleanup-failed" ]
rm -f "$tmp/gateway-provider-cleanup-failed"
export FAIL_COMMAND='provider delete'
if run_cleanup; then echo 'failed provider deletion accepted' >&2; exit 1; fi
[ -e "$tmp/gateway-provider-cleanup-failed" ]
echo 'Test gateway provider and profile cleanup checks passed.'
