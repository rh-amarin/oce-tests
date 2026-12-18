#!/usr/bin/env bash
# Check a patch from the fixer before it is applied.
# Usage: guard-patch.sh PATCH_FILE
# Exit 0 = allowed. Exit 4 = rejected; the reasons go to stderr.
# Rules (docs/plan-fullsend-agent.md, D6):
#   1. Only install-oce.sh, keycloak.sh and knowledge/** may change.
#   2. At most GUARD_MAX_LINES changed lines (default 150).
#   3. Added lines must not turn on tracing, print secrets, eval, or call new hosts.
#   4. Removed lines must not drop the safety checks (CONFIRM, cluster context, umask).
# Works on macOS bash 3.2.
set -euo pipefail
patch=${1:?usage: guard-patch.sh PATCH_FILE}
max=${GUARD_MAX_LINES:-150}
[ -s "$patch" ] || { echo "reject: empty patch" >&2; exit 4; }
fail=0
reject() { echo "reject: $*" >&2; fail=1; }

# 1. paths
paths=$(grep -E '^(\+\+\+|---) ' "$patch" | sed -E 's#^(\+\+\+|---) ##; s#^[ab]/##; s#\t.*$##' | grep -v '^/dev/null$' | sort -u || true)
[ -n "$paths" ] || reject "no file paths found"
for p in $paths; do
  case "$p" in
    *..*) reject "path with ..: $p" ;;
    install-oce.sh|keycloak.sh) ;;
    knowledge/*) ;;
    *) reject "path not allowed: $p" ;;
  esac
done
grep -qE '^(GIT binary patch|old mode|new mode|deleted file mode|rename from|similarity index)' "$patch" &&
  reject "binary, mode, rename or delete changes are not allowed"

# 2. size
added=$(grep -E '^\+' "$patch" | grep -vcE '^\+\+\+ ' || true)
removed=$(grep -E '^-' "$patch" | grep -vcE '^--- ' || true)
[ $((added + removed)) -le "$max" ] || reject "too large: $((added + removed)) changed lines (max $max)"

# 3. added lines (scripts only; knowledge notes are prose)
script_added() {
  awk '/^\+\+\+ /{f=$2; sub(/^b\//,"",f); next} /^\+/ && f ~ /^(install-oce|keycloak)\.sh$/ {print substr($0,2)}' "$patch"
}
deny() { # deny REGEX WHY
  if script_added | grep -qE -- "$1"; then reject "$2"; fi
}
deny 'set[[:space:]]+-[a-zA-Z]*x|xtrace|BASH_XTRACEFD' "turns on shell tracing"
deny '(^|[^a-zA-Z_])eval[[:space:]]' "adds eval"
deny '(echo|printf|cat|say|tee)[^#]*\$\{?[A-Za-z_]*(SECRET|TOKEN|PASSWORD|PASSWD|API_KEY)' "prints a secret variable"
deny '(cat|head|tail|less|more)[[:space:]][^|;]*(SA_FILE|_KEY_FILE|_SECRET_FILE|client-secret|openshell-client-secret)' "prints a secret file"
deny 'base64[[:space:]]+(-d|--decode)[^|]*\|[[:space:]]*(cat|tee)' "decodes a secret to output"
deny '(curl|wget)[^#]*https?://' "adds a call to a literal URL (hosts come from variables only)"
deny '(nc|ncat|socat|telnet)[[:space:]]' "adds a raw network tool"
deny 'kubectl[^#]*delete[^#]*(--all-namespaces|-A([[:space:]]|$))' "deletes across all namespaces"
deny 'hsctl[[:space:]]+(create|delete|update|apply|patch)' "writes to HyperShell (only the workflow manages gateways)"
deny 'chmod[[:space:]]+[0-7]*[67][0-7][0-7][[:space:]]|umask[[:space:]]+0?0[0-6][0-6]' "weakens file modes"

# 4. removed lines that hold safety checks
script_removed() {
  awk '/^--- /{f=$2; sub(/^a\//,"",f); next} /^-/ && f ~ /^(install-oce|keycloak)\.sh$/ {print substr($0,2)}' "$patch"
}
for guard in 'CONFIRM:-}" = "yes"' 'is not oce-test' 'umask 077' 'set \+x' 'OCE_PREFIX must start' 'OCE_PREFIX is too long'; do
  if script_removed | grep -qF -- "${guard//\\/}"; then
    # allowed only if the same line comes back unchanged
    if ! script_added | grep -qF -- "${guard//\\/}"; then reject "removes a safety check: ${guard//\\/}"; fi
  fi
done

[ $fail = 0 ] || exit 4
echo "patch allowed: $(echo "$paths" | wc -l | tr -d ' ') file(s), $((added + removed)) changed lines"
