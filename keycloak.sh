#!/usr/bin/env bash
# Keycloak actions for install-oce.sh, in one script. Run `keycloak.sh help` for the list.
#
# The usual order:
#   1. eval "$(keycloak.sh admin-credentials)"            get the Keycloak admin user and password (once)
#   2. eval "$(keycloak.sh service-account create)"       make a small service account; switch to it
#   3. keycloak.sh user <email>, token, list, delete ...  everyday work, with the service account
#
# Works on macOS bash 3.2.
set -euo pipefail
umask 077
set +x
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
say() { printf '==> %s\n' "$*" >&2; }

usage() {
  cat <<'EOF'
keycloak.sh COMMAND [ARGS]

Commands
  help                         print this text
  admin-credentials            fetch the Keycloak admin user and password from IBM Secrets Manager and
                               print them as export lines. Use: eval "$(./keycloak.sh admin-credentials)"
                               Needs a logged-in ibmcloud CLI. Refuses to print to a terminal (SHOW=yes allows it).
  service-account create       create the small service account "oce-tooling" (in the master realm) with only the roles
                               manage-clients and view-users on KEYCLOAK_REALM, and print its id and secret as export lines.
                               Run it as the admin. Use: eval "$(./keycloak.sh service-account create)"
  service-account delete       delete that service account
  whoami                       show who the current credentials sign in as: issuer, client, expiry, roles in the token, and
                               whether the admin API accepts it (clients, users). Prints no secrets. Use it when a command says 401 or 403.
  user EMAIL [--id]            look up a user by email: prints id (the OCE "subject"), username, email, enabled.
                               With --id it prints only the id. Exit 1 when there is no such user.
  token                        create an initial access token and print it (only the token, on stdout)
  list                         list the clients install-oce.sh created, and whether their install still exists
  delete ID                    delete one of those clients (by client id, or by Keycloak's internal id)

Environment
  KEYCLOAK_URL                 https://login.example.com   (all commands except help and admin-credentials)
  KEYCLOAK_REALM               realm that holds the OCE clients and users
  Credentials for the commands that call Keycloak, one of two:
    KEYCLOAK_ADMIN_USER + KEYCLOAK_ADMIN_PASSWORD             a person; signs in through admin-cli in the master realm
    KEYCLOAK_ADMIN_CLIENT_ID + KEYCLOAK_ADMIN_CLIENT_SECRET   the service account; signs in to the master realm
  KEYCLOAK_ADMIN_REALM         realm the credentials belong to (default master)
  What each command needs:  service-account create/delete = the admin;  user = view-users;
                            token, list, delete = manage-clients (the service account has both).
  admin-credentials:  SM_INSTANCE_ID (default: the one Secrets Manager instance of your IBM account),
                      KEYCLOAK_ADMIN_SECRET_NAME (default hypc-ibm-infra-keycloak-hub-bootstrap-admin),
                      KEYCLOAK_ADMIN_SECRET_GROUP (default hypc-ibm-infra)
  service-account:    KEYCLOAK_SERVICE_ACCOUNT_NAME (default oce-tooling), KEYCLOAK_SERVICE_ACCOUNT_REALM (default master)
  token:              TOKEN_COUNT (default 20), TOKEN_EXPIRATION seconds (default 604800), TOKEN_FILE (also save it)
  list:               KUBECONFIG (private oce-test kubeconfig, for the STATE column), CLUSTER_NAME (default oce-test)
  delete:             FORCE=yes also deletes a client that install-oce.sh did not create
EOF
}

cmd=${1:-help}
case "$cmd" in help|-h|--help) usage; exit 0;; esac
for c in curl jq; do command -v "$c" >/dev/null || die "missing tool: $c"; done
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
sub=${2:-}

# Secrets are printed only to something that captures them, never to a terminal by accident.
guard_tty() { if [ -t 1 ] && [ "${SHOW:-}" != yes ]; then die "refusing to print secrets to a terminal. Use: eval \"\$($0 $cmd${sub:+ $sub})\"  (SHOW=yes overrides)"; fi; }

# ---- admin-credentials: the Keycloak admin from IBM Secrets Manager -----------------------
cmd_admin_credentials() {
  guard_tty
  command -v ibmcloud >/dev/null || die "missing tool: ibmcloud (log in first: ibmcloud login --sso)"
  local name=${KEYCLOAK_ADMIN_SECRET_NAME:-hypc-ibm-infra-keycloak-hub-bootstrap-admin} group=${KEYCLOAK_ADMIN_SECRET_GROUP:-hypc-ibm-infra}
  local guid=${SM_INSTANCE_ID:-} region="" token base gid sid
  if [ -z "$guid" ]; then
    ibmcloud resource service-instances --service-name secrets-manager --output json > "$work/sm.json" 2>/dev/null || die "cannot list Secrets Manager instances (ibmcloud login?)"
    [ "$(jq length "$work/sm.json")" = 1 ] || die "your account has $(jq length "$work/sm.json") Secrets Manager instances: set SM_INSTANCE_ID"
    guid=$(jq -r '.[0].guid' "$work/sm.json"); region=$(jq -r '.[0].region_id' "$work/sm.json")
  fi
  region=${region:-${SM_REGION:-us-east}}
  token=$(ibmcloud iam oauth-tokens --output json 2>/dev/null | jq -r '.iam_token // empty')
  [ -n "$token" ] || die "no IBM Cloud token (ibmcloud login?)"
  base="https://$guid.$region.secrets-manager.appdomain.cloud/api/v2"
  sm() { printf 'header = "Authorization: %s"\n' "$token" | curl -sS -m 30 -K - "$base$1"; }
  gid=$(sm "/secret_groups" | jq -r --arg g "$group" '.secret_groups[]?|select(.name==$g)|.id') || true
  [ -n "$gid" ] || die "secret group $group not found in the Secrets Manager instance"
  sid=$(sm "/secrets?groups=$gid&limit=100&search=$name" | jq -r --arg n "$name" '.secrets[]?|select(.name==$n)|.id') || true
  [ -n "$sid" ] || die "secret $name not found in group $group"
  sm "/secrets/$sid" > "$work/admin.json"
  jq -e '.username and .password' "$work/admin.json" >/dev/null || die "secret $name has no username and password"
  printf 'export KEYCLOAK_ADMIN_USER=%q\n' "$(jq -r .username "$work/admin.json")"
  printf 'export KEYCLOAK_ADMIN_PASSWORD=%q\n' "$(jq -r .password "$work/admin.json")"
  say "admin user $(jq -r .username "$work/admin.json") from secret $name (the password is in the export line only)"
}
if [ "$cmd" = admin-credentials ]; then cmd_admin_credentials; exit 0; fi

case "$cmd" in service-account|user|token|list|delete|whoami) ;; *) usage >&2; exit 2;; esac
if [ "$cmd" = service-account ]; then case "$sub" in create|delete) ;; *) die "usage: keycloak.sh service-account create|delete";; esac; fi
[ "$cmd" != delete ] || [ -n "$sub" ] || die "usage: keycloak.sh delete <client id>"
[ "$cmd" != user ] || [ -n "$sub" ] || die "usage: keycloak.sh user <email> [--id]"
: "${KEYCLOAK_URL:?Set KEYCLOAK_URL (https://...)}"; : "${KEYCLOAK_REALM:?Set KEYCLOAK_REALM}"
case "$KEYCLOAK_URL" in https://*) ;; *) die "KEYCLOAK_URL must start with https://";; esac
url=${KEYCLOAK_URL%/}

# ---- sign in ---------------------------------------------------------------------------
# Secrets reach curl through its config on stdin, so they stay out of the process list.
# curl's config syntax breaks on a quote or backslash, so refuse those.
cfg_value() { case "$2" in *'"'*|*'\'*) die "$1 holds a quote or a backslash";; esac; }
sign_in() {
  local body code auth_realm
  if [ -n "${KEYCLOAK_ADMIN_USER:-}" ]; then
    : "${KEYCLOAK_ADMIN_PASSWORD:?Set KEYCLOAK_ADMIN_PASSWORD}"
    cfg_value KEYCLOAK_ADMIN_USER "$KEYCLOAK_ADMIN_USER"; cfg_value KEYCLOAK_ADMIN_PASSWORD "$KEYCLOAK_ADMIN_PASSWORD"
    auth_realm=${KEYCLOAK_ADMIN_REALM:-master}
    body=$(printf 'data-urlencode = "username=%s"\ndata-urlencode = "password=%s"\ndata-urlencode = "client_id=admin-cli"\ndata-urlencode = "grant_type=password"\n' "$KEYCLOAK_ADMIN_USER" "$KEYCLOAK_ADMIN_PASSWORD")
  elif [ -n "${KEYCLOAK_ADMIN_CLIENT_ID:-}" ]; then
    : "${KEYCLOAK_ADMIN_CLIENT_SECRET:?Set KEYCLOAK_ADMIN_CLIENT_SECRET}"
    cfg_value KEYCLOAK_ADMIN_CLIENT_ID "$KEYCLOAK_ADMIN_CLIENT_ID"; cfg_value KEYCLOAK_ADMIN_CLIENT_SECRET "$KEYCLOAK_ADMIN_CLIENT_SECRET"
    auth_realm=${KEYCLOAK_ADMIN_REALM:-master}
    body=$(printf 'data-urlencode = "client_id=%s"\ndata-urlencode = "client_secret=%s"\ndata-urlencode = "grant_type=client_credentials"\n' "$KEYCLOAK_ADMIN_CLIENT_ID" "$KEYCLOAK_ADMIN_CLIENT_SECRET")
  else die "set KEYCLOAK_ADMIN_USER and KEYCLOAK_ADMIN_PASSWORD, or KEYCLOAK_ADMIN_CLIENT_ID and KEYCLOAK_ADMIN_CLIENT_SECRET (see: keycloak.sh help)"; fi
  code=$(printf '%s\n' "$body" | curl -sS -m 30 -K - -o "$work/login.json" -w '%{http_code}' \
    "$url/realms/$auth_realm/protocol/openid-connect/token") || die "cannot reach $url"
  [ "$code" = 200 ] || die "sign-in failed: HTTP $code $(jq -r '.error_description // .error // empty' "$work/login.json" 2>/dev/null | head -c 200)"
  access=$(jq -er .access_token "$work/login.json") || die "sign-in returned no access token"
}
api_in() { # api_in REALM METHOD PATH OUTFILE [BODYFILE] -> HTTP status
  local r=$1; shift
  if [ -n "${4:-}" ]; then
    printf 'header = "Authorization: Bearer %s"\n' "$access" | curl -sS -m 60 -K - -X "$1" -H 'Content-Type: application/json' \
      --data-binary "@$4" -o "$3" -w '%{http_code}' "$url/admin/realms/$r$2" || die "cannot reach $url"
  else
    printf 'header = "Authorization: Bearer %s"\n' "$access" | curl -sS -m 60 -K - -X "$1" \
      -o "$3" -w '%{http_code}' "$url/admin/realms/$r$2" || die "cannot reach $url"
  fi
}
api() { api_in "$KEYCLOAK_REALM" "$@"; }
http_fail() { die "$1 failed: HTTP $2 $(jq -r '.errorMessage // .error_description // .error // empty' "$work/r.json" 2>/dev/null | head -c 200)"; }
is_ours='((.attributes["managed-by"]=="install-oce") or ((.description//"")|startswith("Created by install-oce.sh")))'

# ---- service-account create | delete --------------------------------------------------------
# The service account lives in the master realm (this Keycloak refuses admin calls made with a token from another realm)
# and gets roles on KEYCLOAK_REALM through that realm's "<realm>-realm" client. KEYCLOAK_SERVICE_ACCOUNT_REALM=<realm>
# puts it in the target realm instead, with the roles of its realm-management client.
sa_name=${KEYCLOAK_SERVICE_ACCOUNT_NAME:-oce-tooling}
sa_realm=${KEYCLOAK_SERVICE_ACCOUNT_REALM:-master}
if [ "$sa_realm" = "$KEYCLOAK_REALM" ]; then sa_roles_client=realm-management; else sa_roles_client="$KEYCLOAK_REALM-realm"; fi
sapi() { api_in "$sa_realm" "$@"; }
sa_uuid() { # the internal id of the service-account client, or empty
  local c; c=$(sapi GET "/clients?clientId=$sa_name" "$work/r.json"); [ "$c" = 200 ] || http_fail "looking up client $sa_name" "$c"
  jq -r --arg c "$sa_name" '[.[]|select(.clientId==$c)][0].id // empty' "$work/r.json"
}
cmd_service_account_create() {
  guard_tty
  local code uuid sa_user rm_uuid scope_id roles="manage-clients view-users" role body='[]'
  uuid=$(sa_uuid)
  if [ -z "$uuid" ]; then
    jq -n --arg id "$sa_name" '{clientId:$id, name:"OCE tooling (keycloak.sh)", description:"Service account for keycloak.sh and install-oce.sh: manage clients and read users.",
      enabled:true, protocol:"openid-connect", publicClient:false, clientAuthenticatorType:"client-secret",
      serviceAccountsEnabled:true, standardFlowEnabled:false, implicitFlowEnabled:false, directAccessGrantsEnabled:false,
      attributes:{"managed-by":"keycloak.sh","client_credentials.use_refresh_token":"true"}}' > "$work/sa.json"
    code=$(sapi POST "/clients" "$work/r.json" "$work/sa.json"); [ "$code" = 201 ] || http_fail "creating client $sa_name" "$code"
    uuid=$(sa_uuid); [ -n "$uuid" ] || die "created $sa_name but cannot find it"
    say "created service account client $sa_name"
  else
    say "service account client $sa_name already exists; checking its settings and roles"
    # Without this setting its tokens have no user session and the admin API answers 401.
    code=$(sapi GET "/clients/$uuid" "$work/r.json"); [ "$code" = 200 ] || http_fail "reading client $sa_name" "$code"
    jq '.attributes["client_credentials.use_refresh_token"]="true"' "$work/r.json" > "$work/sa.upd.json"
    code=$(sapi PUT "/clients/$uuid" "$work/r.json" "$work/sa.upd.json"); [ "$code" = 204 ] || http_fail "updating client $sa_name" "$code"
  fi
  # Recent Keycloak versions (26.6 here) only accept admin API tokens that carry the client scope kc-admin-api
  # (the admin-cli token has it). Older ones need no scope; then an audience mapper is the fallback.
  code=$(sapi GET "/client-scopes" "$work/r.json"); [ "$code" = 200 ] || http_fail "reading the client scopes" "$code"
  scope_id=$(jq -r '[.[]|select(.name=="kc-admin-api")][0].id // empty' "$work/r.json")
  if [ -n "$scope_id" ]; then
    code=$(sapi PUT "/clients/$uuid/default-client-scopes/$scope_id" "$work/r.json"); [ "$code" = 204 ] || http_fail "adding the scope kc-admin-api" "$code"
  else
    code=$(sapi GET "/clients/$uuid/protocol-mappers/models" "$work/r.json"); [ "$code" = 200 ] || http_fail "reading the protocol mappers" "$code"
    if ! jq -e '.[]|select(.name=="admin-api-audience")' "$work/r.json" >/dev/null; then
      jq -n --arg aud "$url/admin/realms/$sa_realm" '{name:"admin-api-audience", protocol:"openid-connect", protocolMapper:"oidc-audience-mapper",
        config:{"included.custom.audience":$aud, "access.token.claim":"true", "id.token.claim":"false", "introspection.token.claim":"true"}}' > "$work/mapper.json"
      code=$(sapi POST "/clients/$uuid/protocol-mappers/models" "$work/r.json" "$work/mapper.json"); [ "$code" = 201 ] || http_fail "adding the audience mapper" "$code"
    fi
  fi
  # Only the two roles, from the client that holds the roles of KEYCLOAK_REALM.
  code=$(sapi GET "/clients/$uuid/service-account-user" "$work/r.json"); [ "$code" = 200 ] || http_fail "reading the service-account user" "$code"
  sa_user=$(jq -er .id "$work/r.json")
  code=$(sapi GET "/clients?clientId=$sa_roles_client" "$work/r.json"); [ "$code" = 200 ] || http_fail "looking up client $sa_roles_client" "$code"
  rm_uuid=$(jq -er --arg c "$sa_roles_client" '[.[]|select(.clientId==$c)][0].id' "$work/r.json") || die "client $sa_roles_client not found in realm $sa_realm"
  for role in $roles; do
    code=$(sapi GET "/clients/$rm_uuid/roles/$role" "$work/r.json"); [ "$code" = 200 ] || http_fail "reading role $role" "$code"
    body=$(printf '%s' "$body" | jq -c --slurpfile r "$work/r.json" '. + [{id:$r[0].id, name:$r[0].name}]')
  done
  printf '%s' "$body" > "$work/roles.json"
  code=$(sapi POST "/users/$sa_user/role-mappings/clients/$rm_uuid" "$work/r.json" "$work/roles.json"); [ "$code" = 204 ] || http_fail "assigning roles" "$code"
  code=$(sapi GET "/clients/$uuid/client-secret" "$work/r.json"); [ "$code" = 200 ] || http_fail "reading the secret" "$code"
  printf 'export KEYCLOAK_ADMIN_CLIENT_ID=%q\n' "$sa_name"
  printf 'export KEYCLOAK_ADMIN_CLIENT_SECRET=%q\n' "$(jq -er .value "$work/r.json")"
  printf 'export KEYCLOAK_ADMIN_REALM=%q\n' "$sa_realm"
  printf 'unset KEYCLOAK_ADMIN_USER KEYCLOAK_ADMIN_PASSWORD\n'
  say "service account $sa_name (realm $sa_realm) has roles on $KEYCLOAK_REALM: $roles. The export lines switch your shell to it and drop the admin password."
}
cmd_service_account_delete() {
  local uuid code; uuid=$(sa_uuid)
  [ -n "$uuid" ] || { say "no client $sa_name in realm $sa_realm"; return 0; }
  code=$(sapi DELETE "/clients/$uuid" "$work/r.json"); case "$code" in 204|404) say "deleted service account client $sa_name";; *) http_fail "deleting $sa_name" "$code";; esac
}

# ---- whoami: what the token is, and what the admin API says to it ------------------------------
cmd_whoami() {
  local part pad claims code
  part=$(printf '%s' "$access" | cut -d. -f2 | tr '_-' '/+'); pad=$(( (4 - ${#part} % 4) % 4 ))
  while [ "$pad" -gt 0 ]; do part="$part="; pad=$((pad-1)); done
  claims=$(printf '%s' "$part" | base64 -d 2>/dev/null) || die "cannot read the token claims"
  printf '%s' "$claims" | jq '{issuer:.iss, client:.azp, username:.preferred_username, expires_in_seconds:(.exp - now | floor),
    realm_roles:(.realm_access.roles // []), client_roles:((.resource_access // {}) | with_entries(.value |= .roles)), scope}'
  for path in "/clients?max=1" "/users?max=1"; do
    code=$(api GET "$path" "$work/r.json"); printf 'GET /admin/realms/%s%s -> HTTP %s %s\n' "$KEYCLOAK_REALM" "$path" "$code" "$(jq -r '.error // empty' "$work/r.json" 2>/dev/null | head -c 100)"
  done
}

# ---- user: look up a user by email -------------------------------------------------------
cmd_user() {
  local email=$2 only_id=${3:-} code q
  q=$(jq -rn --arg e "$email" '$e|@uri')
  code=$(api GET "/users?email=$q&exact=true" "$work/r.json"); [ "$code" = 200 ] || http_fail "looking up $email (needs view-users in $KEYCLOAK_REALM)" "$code"
  if [ "$(jq length "$work/r.json")" = 0 ]; then say "no user with email $email in realm $KEYCLOAK_REALM"; exit 1; fi
  if [ "$only_id" = --id ]; then jq -r '.[0].id' "$work/r.json"; return 0; fi
  printf '%-36s %-24s %-32s %s\n' ID USERNAME EMAIL ENABLED
  jq -r '.[]|[.id,.username,.email,.enabled]|@tsv' "$work/r.json" | while IFS="$(printf '\t')" read -r i u e en; do printf '%-36s %-24s %-32s %s\n' "$i" "$u" "$e" "$en"; done
}

# ---- token -----------------------------------------------------------------------------
cmd_token() {
  local count=${TOKEN_COUNT:-20} expiration=${TOKEN_EXPIRATION:-604800} out=${TOKEN_FILE:-} code token
  case "$count$expiration" in *[!0-9]*|'') die "TOKEN_COUNT and TOKEN_EXPIRATION must be whole numbers";; esac
  jq -n --argjson e "$expiration" --argjson c "$count" '{expiration:$e,count:$c}' > "$work/request.json"
  code=$(api POST "/clients-initial-access" "$work/token.json" "$work/request.json")
  case "$code" in
    200|201) ;;
    403) die "these credentials may not create initial access tokens in realm $KEYCLOAK_REALM (they need manage-clients there)";;
    404) die "realm $KEYCLOAK_REALM not found";;
    *) die "creating the token failed: HTTP $code $(jq -r '.errorMessage // .error // empty' "$work/token.json" 2>/dev/null | head -c 200)";;
  esac
  token=$(jq -er .token "$work/token.json") || die "response had no token"
  if [ -n "$out" ]; then
    mkdir -p "$(dirname "$out")"; printf '%s' "$token" > "$out"; chmod 600 "$out"
    say "also written to $out"
  fi
  say "token for realm $KEYCLOAK_REALM (max $count clients, valid $expiration s) is on standard output"
  printf '%s\n' "$token"
}

# ---- list ------------------------------------------------------------------------------
cmd_list() {
  local cluster=${CLUSTER_NAME:-oce-test} code now total
  code=$(api GET "/clients?first=0&max=1000" "$work/clients.json"); [ "$code" = 200 ] || die "listing clients failed: HTTP $code (need manage-clients in $KEYCLOAK_REALM)"
  now=$(date +%s)
  jq -r --arg cl "$cluster" --argjson now "$now" "
    .[] | select($is_ours)
    | [.clientId, .id,
       (.attributes[\"oce-prefix\"] // (if .clientId==\$cl then \"oce\" elif (.clientId|startswith(\$cl+\"-\")) then (.clientId|ltrimstr(\$cl+\"-\")) else \"?\" end)),
       (((.attributes[\"oce-touched-epoch\"] // \"0\")|tonumber) as \$t | if \$t==0 then \"unknown\" else ((\$now-\$t)/86400|floor|tostring)+\" d\" end)] | @tsv" \
    "$work/clients.json" > "$work/ours.tsv"
  total=$(wc -l < "$work/ours.tsv" | tr -d ' ')
  if [ -n "${KUBECONFIG:-}" ]; then
    kubectl --kubeconfig "$KUBECONFIG" get ns -o name >/dev/null 2>&1 || die "cannot reach the cluster in KUBECONFIG; unset it to list without the STATE column"
  fi
  printf '%-30s %-14s %-9s %-8s %s\n' CLIENT PREFIX AGE STATE "KEYCLOAK ID"
  local cid id prefix age state
  while IFS="$(printf '\t')" read -r cid id prefix age; do
    state='?'
    if [ -n "${KUBECONFIG:-}" ] && [ "$prefix" != "?" ]; then
      if kubectl --kubeconfig "$KUBECONFIG" get ns "$prefix-system" >/dev/null 2>&1; then state=live; else state=gone; fi
    fi
    printf '%-30s %-14s %-9s %-8s %s\n' "$cid" "$prefix" "$age" "$state" "$id"
  done < "$work/ours.tsv"
  say "$total client(s) created by install-oce.sh in realm $KEYCLOAK_REALM"
}

# ---- delete ----------------------------------------------------------------------------
cmd_delete() {
  local want=$2 code id cid ours
  code=$(api GET "/clients?first=0&max=1000" "$work/clients.json"); [ "$code" = 200 ] || die "listing clients failed: HTTP $code"
  jq -c --arg w "$want" '[.[]|select(.clientId==$w or .id==$w)]' "$work/clients.json" > "$work/match.json"
  [ "$(jq length "$work/match.json")" = 1 ] || die "no single client with id '$want' in realm $KEYCLOAK_REALM"
  id=$(jq -r '.[0].id' "$work/match.json"); cid=$(jq -r '.[0].clientId' "$work/match.json")
  ours=$(jq -r ".[0] | if $is_ours then \"yes\" else \"no\" end" "$work/match.json")
  [ "$ours" = yes ] || [ "${FORCE:-}" = yes ] || die "$cid was not created by install-oce.sh; set FORCE=yes to delete it anyway"
  code=$(api DELETE "/clients/$id" "$work/del.json")
  case "$code" in
    204) printf 'deleted %s\n' "$cid";;
    404) printf '%s was already gone\n' "$cid";;
    *) die "deleting $cid failed: HTTP $code";;
  esac
}

[ "$cmd $sub" != "service-account create" ] || guard_tty   # before any request: the output holds a secret
sign_in
case "$cmd" in
  service-account) case "$sub" in create) cmd_service_account_create;; delete) cmd_service_account_delete;; esac;;
  whoami) cmd_whoami;;
  user) cmd_user "$@";;
  token) cmd_token;;
  list) cmd_list;;
  delete) cmd_delete "$@";;
esac
