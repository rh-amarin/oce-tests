#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
D=$(mktemp -d)
trap 'rm -rf "$D"' EXIT
# A real token must never be accepted in the sandbox.
if KUBE_TOKEN=not-a-placeholder OCE_TEST_API_URL=https://c111-e.us-east.containers.cloud.ibm.com:31195 OCE_PREFIX=fs1 OCE_GATEWAY_IP=1.2.3.4 FULLSEND_OUTPUT_DIR="$D" bash "$ROOT/scripts/sandbox-install.sh" > "$D/out" 2>&1; then
  echo 'sandbox accepted a non-placeholder token' >&2; exit 1
fi
grep -q 'refusing non-placeholder' "$D/out"
# A token placeholder must not be sent to a different API host.
if KUBE_TOKEN=openshell:resolve:env:KUBE_TOKEN OCE_TEST_API_URL=https://example.com:31195 OCE_PREFIX=fs1 OCE_GATEWAY_IP=1.2.3.4 FULLSEND_OUTPUT_DIR="$D" bash "$ROOT/scripts/sandbox-install.sh" > "$D/out" 2>&1; then
  echo 'sandbox accepted an unexpected API endpoint' >&2; exit 1
fi
grep -q 'unexpected Kubernetes API endpoint' "$D/out"
# Cleanup must not delete an earlier install when ownership was never established.
mkdir -p "$D/work"
if ISSUE=1 WORK_DIR="$D/work" OCE_SANDBOX_MODE=yes bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1; then
  echo 'cleanup accepted an unowned install' >&2; exit 1
fi
jq -e '.gone == false and .reason == "install ownership was not established"' "$D/work/cleanup.json" >/dev/null
# An override must stay in the fs<digits> namespace.
if ISSUE=1 WORK_DIR="$D/work" OCE_TEST_PREFIX=fs1-other bash "$ROOT/scripts/run-oce-test.sh" cleanup > "$D/out" 2>&1; then
  echo 'cleanup accepted an invalid prefix override' >&2; exit 1
fi
grep -q 'bad prefix' "$D/out"
echo 'sandbox credential, endpoint and cleanup checks passed'
