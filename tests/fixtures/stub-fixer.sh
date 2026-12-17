#!/usr/bin/env bash
# Stand-in for the fixer in tests. STUB_FIXER selects the behaviour:
#   fix       cause script; patch adds "# STUB_FIXED" and a finding
#   bad       cause script; patch adds "set -x" (the guard must reject it)
#   upstream  cause upstream; no patch
#   crash     exit 1
#   nogateway exit 1 with out/error.json (stage gateway)
# It also copies the input log to STUB_SEEN_LOG so tests can check it.
set -euo pipefail
D=${1:?}
[ -z "${STUB_SEEN_LOG:-}" ] || cat "$D/input/log.txt" >> "$STUB_SEEN_LOG"
mkpatch() { # mkpatch LINE -> unified diff that appends LINE to install-oce.sh
  local f=install-oce.sh n
  n=$(wc -l < "$D/input/repo/$f" | tr -d ' ')
  printf -- '--- a/%s\n+++ b/%s\n@@ -%s,1 +%s,2 @@\n %s\n+%s\n' "$f" "$f" "$n" "$n" "$(tail -n 1 "$D/input/repo/$f")" "$1"
}
case "${STUB_FIXER:-fix}" in
  fix)
    mkpatch '# STUB_FIXED' > "$D/out/patch.diff"
    printf -- '--- /dev/null\n+++ b/knowledge/findings/2026-12-17-stub.md\n@@ -0,0 +1,1 @@\n+# Stub finding\n' >> "$D/out/patch.diff"
    echo '{"cause":"script","summary":"values key missing","fix":"added the key","fresh":false}' > "$D/out/result.json" ;;
  bad)
    mkpatch 'set -x' > "$D/out/patch.diff"
    echo '{"cause":"script","summary":"s","fix":"f"}' > "$D/out/result.json" ;;
  upstream)
    echo '{"cause":"upstream","summary":"OCE chart broken","fix":"none"}' > "$D/out/result.json" ;;
  crash) exit 1 ;;
  nogateway) echo "{\"stage\":\"gateway\",\"reason\":\"broker refused (403)\"}" > "$D/out/error.json"; exit 1 ;;
esac
