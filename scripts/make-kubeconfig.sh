#!/usr/bin/env bash
# Write a private kubeconfig for oce-test from three values in the environment.
#   OCE_TEST_API_URL  https://... API server of oce-test
#   OCE_TEST_CA       optional: PEM (or base64 PEM) of the API server CA. Leave it empty
#                     for the IBM public endpoint: its certificate is publicly trusted
#                     (DigiCert). The ServiceAccount Secret's ca.crt does NOT sign it.
#   OCE_TEST_TOKEN    token of the fs-agent ServiceAccount (docs/setup-credentials.md, C1)
# Usage: make-kubeconfig.sh OUT_FILE
# The context is named oce-test: install-oce.sh refuses any other context.
set -euo pipefail
umask 077
set +x
out=${1:?usage: make-kubeconfig.sh OUT_FILE}
: "${OCE_TEST_API_URL:?}"; : "${OCE_TEST_TOKEN:?}"
case "$OCE_TEST_API_URL" in https://*) ;; *) echo "error: OCE_TEST_API_URL must be https" >&2; exit 1;; esac
dir=$(dirname "$out"); mkdir -p "$dir"
ca_line=""
if [ -n "${OCE_TEST_CA:-}" ]; then
  ca=$dir/oce-test-ca.crt
  case "$OCE_TEST_CA" in
    *BEGIN*) printf '%s\n' "$OCE_TEST_CA" > "$ca" ;;
    *) printf '%s' "$OCE_TEST_CA" | base64 -d > "$ca" ;;
  esac
  ca_line="    certificate-authority: $ca"
fi
tok=$dir/oce-test-token
printf '%s' "$OCE_TEST_TOKEN" > "$tok"
cat > "$out" <<EOF
apiVersion: v1
kind: Config
clusters:
- name: oce-test
  cluster:
    server: $OCE_TEST_API_URL
${ca_line}
users:
- name: fs-agent
  user:
    tokenFile: $tok
contexts:
- name: oce-test
  context:
    cluster: oce-test
    user: fs-agent
current-context: oce-test
EOF
echo "wrote $out (context oce-test)"
