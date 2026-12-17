#!/usr/bin/env bash
# Create a Keycloak "initial access token" for install-oce.sh (KEYCLOAK_INITIAL_ACCESS_TOKEN_FILE).
# The token lets install-oce.sh register OIDC clients in one realm, and nothing else.
# Run it once, with the credentials of someone who may manage clients in that realm.
# The token is the ONLY thing written to standard output, so a shell can capture it:
#   export KEYCLOAK_INITIAL_ACCESS_TOKEN=$(./keycloak-initial-token.sh)
# Messages go to standard error. Set TOKEN_FILE to also keep it in a private file (mode 0600).
#
# Environment:
#   KEYCLOAK_URL              https://login.example.com   (needed)
#   KEYCLOAK_REALM            realm the token registers clients in (needed)
#   Credentials, one of two (the password and the secret are values read from the environment):
#     KEYCLOAK_ADMIN_USER + KEYCLOAK_ADMIN_PASSWORD         a user; signs in through the built-in admin-cli client
#     KEYCLOAK_ADMIN_CLIENT_ID + KEYCLOAK_ADMIN_CLIENT_SECRET   a service-account client
#   KEYCLOAK_ADMIN_REALM      realm those credentials belong to (default master)
#   TOKEN_COUNT               how many clients the token may register (default 20)
#   TOKEN_EXPIRATION          lifetime in seconds (default 604800 = 7 days)
#   TOKEN_FILE                optional: also write the token to this file (mode 0600)
#
# UNVERIFIED against a live Keycloak: written from the Keycloak admin REST docs
# (POST /admin/realms/{realm}/clients-initial-access). Tested only against a local fake.
# Works on macOS bash 3.2.
set -euo pipefail
umask 077
set +x

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
for c in curl jq; do command -v "$c" >/dev/null || die "missing tool: $c"; done

: "${KEYCLOAK_URL:?Set KEYCLOAK_URL (https://...)}"; : "${KEYCLOAK_REALM:?Set KEYCLOAK_REALM}"
case "$KEYCLOAK_URL" in https://*) ;; *) die "KEYCLOAK_URL must start with https://";; esac
url=${KEYCLOAK_URL%/}
auth_realm=${KEYCLOAK_ADMIN_REALM:-master}
count=${TOKEN_COUNT:-20}; expiration=${TOKEN_EXPIRATION:-604800}
out=${TOKEN_FILE:-}
case "$count$expiration" in *[!0-9]*|'') die "TOKEN_COUNT and TOKEN_EXPIRATION must be whole numbers";; esac

# Secrets reach curl through its config on stdin, so they stay out of the process list.
# curl's config syntax breaks on a quote or backslash, so refuse those.
cfg_value() { case "$2" in *'"'*|*'\'*) die "$1 holds a quote or a backslash";; esac; }
if [ -n "${KEYCLOAK_ADMIN_USER:-}" ]; then
  : "${KEYCLOAK_ADMIN_PASSWORD:?Set KEYCLOAK_ADMIN_PASSWORD}"
  cfg_value KEYCLOAK_ADMIN_PASSWORD "$KEYCLOAK_ADMIN_PASSWORD"; cfg_value KEYCLOAK_ADMIN_USER "$KEYCLOAK_ADMIN_USER"
  body=$(printf 'data-urlencode = "username=%s"\ndata-urlencode = "password=%s"\ndata-urlencode = "client_id=admin-cli"\ndata-urlencode = "grant_type=password"\n' \
    "$KEYCLOAK_ADMIN_USER" "$KEYCLOAK_ADMIN_PASSWORD")
elif [ -n "${KEYCLOAK_ADMIN_CLIENT_ID:-}" ]; then
  : "${KEYCLOAK_ADMIN_CLIENT_SECRET:?Set KEYCLOAK_ADMIN_CLIENT_SECRET}"
  cfg_value KEYCLOAK_ADMIN_CLIENT_SECRET "$KEYCLOAK_ADMIN_CLIENT_SECRET"; cfg_value KEYCLOAK_ADMIN_CLIENT_ID "$KEYCLOAK_ADMIN_CLIENT_ID"
  body=$(printf 'data-urlencode = "client_id=%s"\ndata-urlencode = "client_secret=%s"\ndata-urlencode = "grant_type=client_credentials"\n' \
    "$KEYCLOAK_ADMIN_CLIENT_ID" "$KEYCLOAK_ADMIN_CLIENT_SECRET")
else
  die "set KEYCLOAK_ADMIN_USER and KEYCLOAK_ADMIN_PASSWORD, or KEYCLOAK_ADMIN_CLIENT_ID and KEYCLOAK_ADMIN_CLIENT_SECRET"
fi

work=$(mktemp -d); trap 'rm -rf "$work"' EXIT

# 1. Sign in.
code=$(printf '%s\n' "$body" | curl -sS -m 30 -K - -o "$work/login.json" -w '%{http_code}' \
  "$url/realms/$auth_realm/protocol/openid-connect/token") || die "cannot reach $url"
[ "$code" = 200 ] || die "sign-in failed: HTTP $code $(jq -r '.error_description // .error // empty' "$work/login.json" 2>/dev/null | head -c 200)"
access=$(jq -er .access_token "$work/login.json") || die "sign-in returned no access token"
unset body KEYCLOAK_ADMIN_PASSWORD KEYCLOAK_ADMIN_CLIENT_SECRET

# 2. Ask for the initial access token.
jq -n --argjson e "$expiration" --argjson c "$count" '{expiration:$e,count:$c}' > "$work/request.json"
code=$(printf 'header = "Authorization: Bearer %s"\n' "$access" | curl -sS -m 30 -K - -X POST \
  -H 'Content-Type: application/json' --data-binary "@$work/request.json" -o "$work/token.json" -w '%{http_code}' \
  "$url/admin/realms/$KEYCLOAK_REALM/clients-initial-access") || die "cannot reach $url"
case "$code" in
  200|201) ;;
  403) die "these credentials may not create initial access tokens in realm $KEYCLOAK_REALM (they need manage-clients there)";;
  404) die "realm $KEYCLOAK_REALM not found";;
  *) die "creating the token failed: HTTP $code $(jq -r '.errorMessage // .error // empty' "$work/token.json" 2>/dev/null | head -c 200)";;
esac

# 3. Hand it over: standard output for the caller, a private file if asked.
token=$(jq -er .token "$work/token.json") || die "response had no token"
if [ -n "$out" ]; then
  mkdir -p "$(dirname "$out")"; printf '%s' "$token" > "$out"; chmod 600 "$out"
  printf '==> also written to %s\n' "$out" >&2
fi
printf '==> token for realm %s (max %s clients, valid %s s) is on standard output\n' "$KEYCLOAK_REALM" "$count" "$expiration" >&2
printf '%s\n' "$token"
