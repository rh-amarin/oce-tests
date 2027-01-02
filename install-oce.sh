#!/usr/bin/env bash
# Install the latest OCE release on the oce-test cluster, using OCE's own
# Kubernetes installation (`occ installation install`, chart + jq templates from
# the OCE source at the image revision), with OpenShell on the HyperShell
# gateway on hyp1 instead of a gateway inside oce-test.
#
# Run `install-oce.sh help` for the commands. Written 2026-12-16 from OCE's guides:
#   docs/guides/deploy/kubernetes-setup.md
#   docs/snippets/openshell-quickstart/cluster-installation.md
#   docs/guides/deploy/external-openshell-gateway.md
# Lines marked UNVERIFIED are guesses to check on the first run.
#
# Stages (run one at a time, or `all`, which stops before `install`):
#   images    resolve the OCE image pair for a channel; fetch the matching source; build occ
#   postgres  create Postgres (in-cluster) and the OCE database roles, secrets, namespace
#   oidc      (optional, after install and console) switch on SSO sign-in with the keycloak client
#   keycloak  (optional) create this install's OIDC sign-in client in Keycloak; before install (see the section)
#   render    render installation.json and values.json; no cluster writes
#   install   run `occ installation install` and wait for the API
#   worker    pin the trusted Envoy addresses and start the OCE worker (OCE's own helpers)
#   api       ./install-oce.sh api GET /namespaces  (owner API call via OCE's helper)
#   tenant    RoleBindings in the backing namespaces so the Namespace becomes ready
#   model     EnMaaS as the model provider: Installation modelProvider, secret and Credential Source
#   callback  public callback host for sandboxes on hyp1: IBM router + re-encrypt Route + local policies
#   console   (optional) public HTTPS Route for the console and API
#   agent     provision a Codex Agent on the EnMaaS Source and ask it one question
#   route     optional: public callback host through an OpenShift Route
#   uninstall oce|postgres|all  remove parts (CONFIRM=yes); the script can then be run again
#   status    print the recorded version triple and the release state
#
# Everything is written to $RUN_DIR (default ~/.local/state/oce/oce-test), mode 0700.
# Works on macOS bash 3.2.
set -euo pipefail
umask 077
set +x

usage() {
  cat <<'EOF'
install-oce.sh COMMAND [ARGS]      (OCE test installs on the oce-test cluster; every install has a prefix)

Everyday
  run                      the whole test for one prefix: images, database, install, worker, model, agent, report
                           (with KEYCLOAK_URL set it also adds the Keycloak client, console, SSO and Agent UI routes;
                            OCE_SSO_USERS="a@x b@y" pre-authorizes people)
  list                     list the installs on the cluster (prefix, namespace, console, state, Keycloak client)
  status                   versions and pods of the install selected by OCE_PREFIX
  credentials [--copy|--show]   console URL and the local admin login (--copy: password to the clipboard)
  delete PREFIX            delete one install completely (needs CONFIRM=yes); same as OCE_PREFIX=PREFIX uninstall all
  report                   write the test report of the last run

One stage at a time (run does these in order)
  images, postgres, keycloak, callback-prepare, render, install, worker, tenant, model, callback, console,
  bridge, harness, agent, agent-routes, oidc, oidc-users
  all                      images, postgres, render; stops before install

SSO and people
  oidc-add EMAIL...        pre-authorize people: find their Keycloak id, create the OCE account, attach it
  oidc-attach SUBJECT [USER_ID]   attach a Keycloak id to an OCE account (default: the admin)
  oidc-denied              recent refused SSO sign-ins (shows the Keycloak id to attach)
  agent-routes             create the public Route of every Agent UI;  agent-status: can each Agent UI open?

Other
  api METHOD PATH          call the OCE API as the owner, e.g.  api GET /namespaces
  uninstall oce|postgres|keycloak|bridge|all   remove parts of the selected install (CONFIRM=yes)
  help                     this text

Environment (the main ones)
  KUBECONFIG               private kubeconfig of oce-test (needed by everything except help)
  OCE_PREFIX               which install (default oce); namespaces <prefix>-system, <prefix>-db, state ~/.local/state/oce/oce-test.<prefix>
  ENMAAS_API_KEY_FILE      file with the EnMaaS key (run)
  OCE_COMMIT, OCE_CHANNEL, OCE_CONTROLLER_IMAGE, OCE_RUNTIME_IMAGE, ENVOY_VERSION, ENVOY_IMAGE   what to test
  OCE_EXCLUDED_CIDRS       JSON array covering cluster Pod, Service, and node addresses (required by newer OCE templates)
  KEYCLOAK_URL, KEYCLOAK_REALM, KEYCLOAK_ADMIN_CLIENT_ID, KEYCLOAK_ADMIN_CLIENT_SECRET   SSO (see keycloak.sh help)
  OCE_SSO_USERS            emails to pre-authorize after install
  CONFIRM=yes              needed by uninstall and delete;  FRESH=yes: run starts by uninstalling;  FROM=<step>: resume a run
  AGENT_NAME, AGENT_HARNESS   the test Agent (default: new name each run, openclaw harness)
EOF
}
case "${1:-help}" in help|-h|--help) usage; exit 0;; esac


# ---- inputs ----------------------------------------------------------------
: "${KUBECONFIG:?Set KUBECONFIG to a private file for oce-test (ibmcloud ks cluster config --cluster oce-test --admin)}"
OCE_REPO=${OCE_REPO:-$HOME/work/github/openclaw/oce/main}     # a git checkout; only read
OCE_CHANNEL=${OCE_CHANNEL:-latest}                              # image tag: latest | stable | any tag
OCE_COMMIT=${OCE_COMMIT:-}                                      # test one OCE commit: uses image tag sha-<commit>
OCE_CONTROLLER_IMAGE=${OCE_CONTROLLER_IMAGE:-}                  # or name the images yourself (tag or digest)
OCE_RUNTIME_IMAGE=${OCE_RUNTIME_IMAGE:-}
# Newer Envoy data plane: ENVOY_IMAGE=<ref>, or ENVOY_VERSION=latest|v1.40.2 (resolved to a digest).
ENVOY_VERSION=${ENVOY_VERSION:-}
HYPERSHELL_REPO=${HYPERSHELL_REPO:-$HOME/work/github/hypershell/ushell/main}   # read for the OpenShell pin (report)
GITOPS_REPO=${GITOPS_REPO:-$HOME/work/github/hypershell/hypershell-gitops/ugitops/main}
SA_FILE=${SA_FILE:-$HOME/.config/hypershell/oce-test-sa.json}  # from `hsctl create serviceAccount`
# OCE_PREFIX gives an install its own namespaces, Helm release, run directory and callback host,
# so several installs can live side by side on oce-test. The default "oce" keeps the original names.
OCE_PREFIX=${OCE_PREFIX:-oce}
case "$OCE_PREFIX" in [a-z]*) ;; *) echo "error: OCE_PREFIX must start with a lowercase letter" >&2; exit 1;; esac
[ "${#OCE_PREFIX}" -le 16 ] || { echo "error: OCE_PREFIX is too long (max 16)" >&2; exit 1; }
RELEASE=$OCE_PREFIX
if [ "$OCE_PREFIX" = oce ]; then RUN_DIR=${RUN_DIR:-$HOME/.local/state/oce/oce-test}
else RUN_DIR=${RUN_DIR:-$HOME/.local/state/oce/oce-test.$OCE_PREFIX}; fi
NS=${NS:-$OCE_PREFIX-system}
DB_NS=${DB_NS:-$OCE_PREFIX-db}
CLUSTER_NAME=${CLUSTER_NAME:-oce-test}
STORAGE_CLASS=${STORAGE_CLASS:-ibmc-vpc-block-10iops-tier}
ADMIN_EMAIL=${ADMIN_EMAIL:-hypershell-oce@example.com}   # the OCE admin sign-in name (must look like an email; no mail is sent)
POSTGRES_IMAGE=${POSTGRES_IMAGE:-docker.io/library/postgres:18}  # OCE requires PostgreSQL 18.x
# Public name sandboxes use to call OCE back. Empty = OCE's cluster-internal default
# (sandboxes on hyp1 cannot reach it: enrollment will fail until this is set).
OCE_CALLBACK_HOST=${OCE_CALLBACK_HOST:-}
# Envoy proxy image for the private routing data plane (OCE wants an immutable, patched image).
ENVOY_IMAGE=${ENVOY_IMAGE:-}

mkdir -p "$RUN_DIR"; chmod 700 "$RUN_DIR"
k() { kubectl --kubeconfig "$KUBECONFIG" "$@"; }
say() { printf '==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
sandbox() { [ "${OCE_SANDBOX_MODE:-}" = yes ]; }
# The sandbox identity has no read access to Secrets (policies/oce-installer-rbac.tmpl.yaml), and Helm's
# default release storage is Secrets. Keep releases in ConfigMaps. `occ installation install` refuses
# any other driver, so the sandbox installs with Helm directly (stage_install).
if sandbox; then export HELM_DRIVER=configmap; fi
# Create or update a Secret from a manifest on stdin without reading it first: server-side apply
# needs create and patch only. Client-side `kubectl apply` reads the object, which the sandbox cannot.
apply_secret() { k apply --server-side --force-conflicts -f - >/dev/null; }

need() { local c; for c in "$@"; do command -v "$c" >/dev/null || die "missing tool: $c"; done; }

preflight() {
  need kubectl helm jq yq skopeo git go node python3 openssl
  # Refuse any cluster except oce-test. A wrong kubeconfig must never get a write.
  local ctx; ctx=$(k config current-context)
  case "$ctx" in *oce-test*|*dcghhsiw0ffa6kc095vg*) ;; *) die "context '$ctx' is not oce-test";; esac
  if sandbox; then k get namespace "$NS" -o name >/dev/null   # the runner created it; the installer reads no cluster-wide config
  else k get clusterversion version -o name >/dev/null; fi
  [ -s "$SA_FILE" ] || die "service-account file missing: $SA_FILE"
}

# Run initial SQL in a short-lived in-cluster Job. SQL and the CA are mounted
# from a temporary Secret; the database password remains in postgres-admin.
# Never retry an uncertain initialization: the caller must inspect the DB first.
database_setup_job() {
  local s=$1 name uid state attempts=0 rc=0
  name="oce-db-init-$(openssl rand -hex 6)"
  if ! k -n "$DB_NS" create -f - >/dev/null <<YAML
apiVersion: batch/v1
kind: Job
metadata: {name: $name}
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 300
  ttlSecondsAfterFinished: 600
  template:
    spec:
      restartPolicy: Never
      containers:
      - name: setup
        image: $POSTGRES_IMAGE
        command: [psql, -v, ON_ERROR_STOP=1, -q, -f, /input/setup.sql]
        env:
        - {name: PGHOST, value: postgres.$DB_NS.svc}
        - {name: PGUSER, value: postgres}
        - {name: PGDATABASE, value: postgres}
        - {name: PGSSLMODE, value: verify-full}
        - {name: PGSSLROOTCERT, value: /input/ca.pem}
        - name: PGPASSWORD
          valueFrom: {secretKeyRef: {name: postgres-admin, key: password}}
        securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
        volumeMounts: [{name: input, mountPath: /input, readOnly: true}]
      volumes:
      - name: input
        secret: {secretName: $name}
YAML
  then return 1
  fi
  uid=$(k -n "$DB_NS" get job "$name" -o jsonpath='{.metadata.uid}') || rc=1
  if [ "$rc" = 0 ]; then
    k -n "$DB_NS" create secret generic "$name" \
      --from-file=setup.sql="$s/database-setup.sql" --from-file=ca.pem="$s/database-ca.pem" \
      --dry-run=client -o json | jq --arg name "$name" --arg uid "$uid" \
      '.metadata.ownerReferences=[{apiVersion:"batch/v1",kind:"Job",name:$name,uid:$uid,controller:true,blockOwnerDeletion:false}]' | \
      k -n "$DB_NS" create -f - >/dev/null || rc=1
  fi
  while [ "$rc" = 0 ]; do
    state=$(k -n "$DB_NS" get job "$name" -o json | jq -r '
      if any(.status.conditions[]?; .type == "Complete" and .status == "True") then "complete"
      elif any(.status.conditions[]?; .type == "Failed" and .status == "True") then "failed"
      else "pending" end') || { rc=1; break; }
    case "$state" in complete) break;; failed) rc=1; break;; esac
    attempts=$((attempts + 1))
    if [ "$attempts" -ge 155 ]; then rc=1; break; fi
    sleep 2
  done
  # Logs can contain SQL values on failure. Keep them private and never print them.
  k -n "$DB_NS" logs "job/$name" > "$s/database-setup.log" 2>&1 || rc=1
  k -n "$DB_NS" delete job "$name" --ignore-not-found --wait=false >/dev/null || rc=1
  k -n "$DB_NS" delete secret "$name" --ignore-not-found >/dev/null || rc=1
  [ "$rc" = 0 ] || { printf 'error: database Job failed or cleanup failed; inspect private log and database state before retrying\n' >&2; return 1; }
}

# ---- images ----------------------------------------------------------------
stage_images() {
  preflight
  local c r crev rrev ctag rtag cref rref envoy="" envoy_ref=""
  if [ -n "$OCE_COMMIT" ]; then
    if sandbox || [ "${OCE_SOURCE_FROM_GITHUB:-}" = yes ]; then
      [[ "$OCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "OCE commit must be resolved to a full SHA"
    else
      OCE_COMMIT=$(git -C "$OCE_REPO" rev-parse "$OCE_COMMIT^{commit}" 2>/dev/null) || die "unknown OCE commit $OCE_COMMIT in $OCE_REPO"
    fi
    ctag="sha-$OCE_COMMIT"
  else
    ctag=$OCE_CHANNEL
  fi
  cref=${OCE_CONTROLLER_IMAGE:-docker://ghcr.io/openclaw/openclaw-enterprise-controller:$ctag}
  rref=${OCE_RUNTIME_IMAGE:-docker://ghcr.io/openclaw/openclaw-enterprise-runtime:$ctag}
  case "$cref" in docker://*) ;; *) cref=docker://$cref;; esac
  case "$rref" in docker://*) ;; *) rref=docker://$rref;; esac
  skopeo inspect --override-os linux --override-arch amd64 --no-tags "$cref" > "$RUN_DIR/controller.inspect.json" || die "cannot read $cref"
  skopeo inspect --override-os linux --override-arch amd64 --no-tags "$rref" > "$RUN_DIR/runtime.inspect.json" || die "cannot read $rref"
  c="${cref#docker://}"; c="${c%%[@:]*}@$(jq -r .Digest "$RUN_DIR/controller.inspect.json")"
  r="${rref#docker://}"; r="${r%%[@:]*}@$(jq -r .Digest "$RUN_DIR/runtime.inspect.json")"
  crev=$(jq -r '.Labels["org.opencontainers.image.revision"]' "$RUN_DIR/controller.inspect.json")
  rrev=$(jq -r '.Labels["org.opencontainers.image.revision"]' "$RUN_DIR/runtime.inspect.json")
  [ "$crev" = "$rrev" ] || die "controller and runtime revisions differ ($crev vs $rrev); retry later"
  [ -z "$OCE_COMMIT" ] || [ "$crev" = "$OCE_COMMIT" ] || die "image revision $crev is not the requested commit $OCE_COMMIT"
  say "OCE $ctag = revision $crev"
  # Envoy data plane image (digest-pinned). Default: leave OCE's own pin.
  if [ -n "$ENVOY_IMAGE" ]; then envoy_ref=$ENVOY_IMAGE
  elif [ -n "$ENVOY_VERSION" ]; then
    local tag=$ENVOY_VERSION
    if [ "$tag" = latest ]; then
      tag=$(skopeo list-tags docker://docker.io/envoyproxy/envoy | jq -r '.Tags[]' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -1)
    fi
    envoy_ref=docker.io/envoyproxy/envoy:$tag
  fi
  if [ -n "$envoy_ref" ]; then
    case "$envoy_ref" in *@sha256:*) envoy=$envoy_ref;; *)
      envoy="${envoy_ref%%:*}@$(skopeo inspect --override-os linux --override-arch amd64 --no-tags "docker://$envoy_ref" | jq -r .Digest)"
      envoy="docker.io/envoyproxy/envoy@${envoy#*@}" ;;
    esac
    say "Envoy data plane image: $envoy"
  fi
  # Source at exactly that revision (chart, jq templates, scripts). The checkout is not changed.
  rm -rf "$RUN_DIR/oce-src"; mkdir -p "$RUN_DIR/oce-src" "$RUN_DIR/bin"
  if sandbox || [ "${OCE_SOURCE_FROM_GITHUB:-}" = yes ]; then
    # The public repository supplies the exact source revision named by the
    # controller image. Git verifies the fetched commit and object contents.
    case "$crev" in *[!0-9a-f]*|'') die "invalid image source revision";; esac
    [ "${#crev}" = 40 ] || die "invalid image source revision length"
    rm -rf "$RUN_DIR/oce-fetch"; git init -q "$RUN_DIR/oce-fetch"
    git -C "$RUN_DIR/oce-fetch" -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=30 fetch -q --depth=1 https://github.com/openclaw/openclaw-enterprise.git "$crev"
    [ "$(git -C "$RUN_DIR/oce-fetch" rev-parse 'FETCH_HEAD^{commit}')" = "$crev" ] || die "fetched source revision mismatch"
    git -C "$RUN_DIR/oce-fetch" archive "$crev" | tar -x -C "$RUN_DIR/oce-src"
    rm -rf "$RUN_DIR/oce-fetch"
  else
    git -C "$OCE_REPO" cat-file -e "$crev^{commit}" 2>/dev/null || git -C "$OCE_REPO" fetch -q origin
    git -C "$OCE_REPO" archive "$crev" | tar -x -C "$RUN_DIR/oce-src"
  fi
  grep -q tlsMode "$RUN_DIR/oce-src/deploy/helm/openclaw-enterprise/templates/_gateway-routing.tpl" ||
    die "OCE revision $crev predates gatewayRouting.private.tlsMode: no public callback certificate, so sandboxes on hyp1 cannot enroll. Use a newer commit."
  # occ is only used by the non-sandbox install; the sandbox installs with Helm directly (scripts/oce-sandbox-kube.sh).
  if [ "${OCE_SKIP_OCC_BUILD:-}" != yes ] && ! sandbox; then ( cd "$RUN_DIR/oce-src" && go build -o "$RUN_DIR/bin/occ" ./cmd/occ ); fi
  jq -n --arg channel "$ctag" --arg rev "$crev" --arg c "$c" --arg r "$r" --arg envoy "$envoy" \
    --arg created "$(jq -r .Created "$RUN_DIR/controller.inspect.json")" \
    '{oce:{channel:$channel,revision:$rev,controller:$c,runtime:$r,image_created:$created},envoy:(if $envoy=="" then null else $envoy end)}' \
    > "$RUN_DIR/versions.json"
  say "wrote $RUN_DIR/versions.json"
}

# ---- cluster prerequisites + postgres ---------------------------------------
stage_postgres() {
  preflight
  if ! sandbox; then
    say "labelling the 3 workers oce-role=control (OCE node selectors; agents run on hyp1)"
    for n in $(k get nodes -o name); do k label "$n" oce-role=control --overwrite >/dev/null; done
    k create namespace "$NS" --dry-run=client -o yaml | k apply -f - >/dev/null
    k create namespace "$DB_NS" --dry-run=client -o yaml | k apply -f - >/dev/null
    # UNVERIFIED: the official postgres image runs as uid 999; OpenShift needs the nonroot-v2 SCC for it.
    k -n "$DB_NS" create rolebinding postgres-nonroot-v2 --clusterrole=system:openshift:scc:nonroot-v2 \
      --serviceaccount="$DB_NS:default" --dry-run=client -o yaml | k apply -f - >/dev/null
  fi  # sandbox: the runner made the namespaces, node labels and SCC bindings (scripts/sandbox-identity.sh)

  local s="$RUN_DIR/secrets"; mkdir -p "$s"
  if [ ! -e "$RUN_DIR/database-ready" ]; then
    [ ! -e "$s/application-url" ] || die "database setup was interrupted; inspect $s before retrying (do not regenerate)"
    local appw migw pgw
    appw=$(openssl rand -hex 32); migw=$(openssl rand -hex 32); pgw=$(openssl rand -hex 32)
    # database CA + server certificate for sslmode=verify-full on the service name
    # RSA (macOS openssl EC keys carry explicit params, which Node rejects), SHA-256 and proper CA/server extensions: macOS openssl defaults to SHA-1, which Node rejects.
    cat > "$s/ca.cnf" <<'CNF'
[req]
distinguished_name=dn
x509_extensions=v3_ca
prompt=no
[dn]
CN=oce-db-ca
[v3_ca]
basicConstraints=critical,CA:TRUE
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
CNF
    openssl req -x509 -sha256 -newkey rsa:3072 -nodes -days 3650 \
      -config "$s/ca.cnf" -keyout "$s/db-ca.key" -out "$s/database-ca.pem" 2>/dev/null
    openssl req -newkey rsa:3072 -nodes -sha256 \
      -subj "/CN=postgres.$DB_NS.svc" -keyout "$s/db-server.key" -out "$s/db-server.csr" 2>/dev/null
    printf 'subjectAltName=DNS:postgres,DNS:postgres.%s,DNS:postgres.%s.svc,DNS:postgres.%s.svc.cluster.local\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n' \
      "$DB_NS" "$DB_NS" "$DB_NS" > "$s/san.ext"
    openssl x509 -req -sha256 -in "$s/db-server.csr" -CA "$s/database-ca.pem" -CAkey "$s/db-ca.key" \
      -CAcreateserial -days 825 -extfile "$s/san.ext" -out "$s/db-server.crt" 2>/dev/null
    local url_tail="postgres.$DB_NS.svc.cluster.local:5432/openclaw_oce?sslmode=verify-full&sslrootcert=/etc/openclaw/database-ca/ca.pem"
    printf 'postgresql://occ_app:%s@%s' "$appw" "$url_tail" > "$s/application-url"
    printf 'postgresql://occ_migrator:%s@%s' "$migw" "$url_tail" > "$s/migration-url"
    printf '%s' "$(openssl rand -hex 32)" > "$s/auth-secret"
    printf '%s' "$(openssl rand -hex 32)" > "$s/routing-key"     # exactly 64 hex, no newline
    printf '%s' "$pgw" > "$s/postgres-admin-password"
    printf '%s' "$appw" > "$s/.appw"; printf '%s' "$migw" > "$s/.migw"

    k -n "$DB_NS" create secret generic postgres-admin --from-file=password="$s/postgres-admin-password" \
      --dry-run=client -o yaml | apply_secret
    k -n "$DB_NS" create secret generic postgres-tls --from-file=tls.crt="$s/db-server.crt" \
      --from-file=tls.key="$s/db-server.key" --dry-run=client -o yaml | apply_secret
    k apply -n "$DB_NS" -f - <<YAML >/dev/null
apiVersion: v1
kind: Service
metadata: {name: postgres}
spec:
  selector: {app: postgres}
  ports: [{port: 5432, targetPort: 5432}]
---
apiVersion: apps/v1
kind: StatefulSet
metadata: {name: postgres}
spec:
  serviceName: postgres
  replicas: 1
  selector: {matchLabels: {app: postgres}}
  template:
    metadata: {labels: {app: postgres}}
    spec:
      securityContext: {runAsNonRoot: true, runAsUser: 999, runAsGroup: 999, fsGroup: 999}   # UNVERIFIED on OpenShift SCC
      containers:
      - name: postgres
        image: $POSTGRES_IMAGE
        args: [-c, ssl=on, -c, ssl_cert_file=/tls/tls.crt, -c, ssl_key_file=/tls/tls.key]
        env:
        - {name: POSTGRES_PASSWORD, valueFrom: {secretKeyRef: {name: postgres-admin, key: password}}}
        - {name: PGDATA, value: /var/lib/postgresql/data/pgdata}
        ports: [{containerPort: 5432}]
        securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
        volumeMounts:
        - {name: data, mountPath: /var/lib/postgresql/data}
        - {name: tls, mountPath: /tls, readOnly: true}
        readinessProbe: {exec: {command: [pg_isready, -U, postgres]}, periodSeconds: 5}
      volumes:
      - name: tls
        secret: {secretName: postgres-tls, defaultMode: 0640}
  volumeClaimTemplates:
  - metadata: {name: data}
    spec:
      accessModes: [ReadWriteOnce]
      storageClassName: $STORAGE_CLASS
      resources: {requests: {storage: 10Gi}}
YAML
    k -n "$DB_NS" rollout status statefulset/postgres --timeout=5m
    # Roles per OCE's guide: no superuser, no createdb/createrole, no replication, no RLS bypass.
    cat > "$s/database-setup.sql" <<SQL
CREATE ROLE occ_app LOGIN PASSWORD '$appw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE occ_migrator LOGIN PASSWORD '$migw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE DATABASE openclaw_oce;
REVOKE CONNECT ON DATABASE openclaw_oce FROM PUBLIC;
GRANT CONNECT ON DATABASE openclaw_oce TO occ_app, occ_migrator;
GRANT CREATE ON DATABASE openclaw_oce TO occ_migrator;
\connect openclaw_oce
CREATE SCHEMA occ AUTHORIZATION occ_migrator;
CREATE SCHEMA drizzle AUTHORIZATION occ_migrator;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL
    database_setup_job "$s"
    rm -f "$s/database-setup.sql"
    rm -f "$s/.appw" "$s/.migw"
    touch "$RUN_DIR/database-ready"
  fi

  # OCE system secrets. The gateway client secret comes from the HyperShell service account.
  say "creating OCE secrets in $NS"
  k -n "$NS" create secret generic occ-database --from-file=application-url="$s/application-url" \
    --from-file=migration-url="$s/migration-url" --dry-run=client -o yaml | apply_secret
  k -n "$NS" create secret generic occ-database-ca --from-file=ca.pem="$s/database-ca.pem" \
    --dry-run=client -o yaml | apply_secret
  k -n "$NS" create secret generic occ-auth --from-file=secret="$s/auth-secret" \
    --dry-run=client -o yaml | apply_secret
  k -n "$NS" create secret generic occ-private-gateway-key --from-file=occ="$s/routing-key" \
    --dry-run=client -o yaml | apply_secret
  if ! sandbox; then   # sandbox: the runner seeded occ-openshell-oidc; the installer cannot read it back
    jq -j '.credential.client_secret' "$SA_FILE" > "$s/openshell-client-secret"
    k -n "$NS" create secret generic occ-openshell-oidc --from-file=client-secret="$s/openshell-client-secret" \
      --dry-run=client -o yaml | apply_secret
  fi
  # Trust bundle for the gateway and Keycloak: both use public certificates, so the system
  # trust store applies and no CA Secret is needed (UNVERIFIED: hyp1 gateway cert is Let's Encrypt).
}

# ---- render ------------------------------------------------------------------
stage_render() {
  preflight
  [ -s "$RUN_DIR/versions.json" ] || die "run the images stage first"
  [ -n "$ADMIN_EMAIL" ] || die "set ADMIN_EMAIL to the OCE owner email"
  local src="$RUN_DIR/oce-src" assets="$RUN_DIR/render-assets"
  # OCE's templates and helpers name the example namespace "oce-system" and one example Envoy Service.
  rm -rf "$assets"; cp -R "$src/docs/snippets/openshell-quickstart/kubernetes" "$assets"
  for f in "$assets"/*; do [ -f "$f" ] && perl -pi -e "s/oce-system/$NS/g" "$f"; done
  local controller runtime endpoint token_url client_id audience scope gwhost
  controller=$(jq -er .oce.controller "$RUN_DIR/versions.json")
  runtime=$(jq -er .oce.runtime "$RUN_DIR/versions.json")
  endpoint=$(jq -er .credential.gateway_endpoint "$SA_FILE")
  token_url=$(jq -er .credential.token_endpoint "$SA_FILE")
  client_id=$(jq -er .credential.client_id "$SA_FILE")
  audience=$(jq -er .credential.audience "$SA_FILE")
  scope=$(jq -r '.credential.scope // empty' "$SA_FILE")  # set for a PlatformServiceAccount (hs-gw-<client>)
  gwhost=$(printf '%s' "$endpoint" | sed -e 's#^https://##' -e 's#:[0-9]*$##')

  # Approved egress destinations as /32 lists: database and the Kubernetes API.
  local db_ip dbpod_ip api_ip api_eps api_port
  db_ip=$(k -n "$DB_NS" get svc postgres -o jsonpath='{.spec.clusterIP}')
  dbpod_ip=$(k -n "$DB_NS" get pod postgres-0 -o jsonpath='{.status.podIP}')
  api_ip=$(k -n default get svc kubernetes -o jsonpath='{.spec.clusterIP}')
  api_eps=$(k -n default get endpointslices -l kubernetes.io/service-name=kubernetes -o json |
    jq -c '[.items[].endpoints[].addresses[]]|unique')
  api_port=$(k -n default get endpointslices -l kubernetes.io/service-name=kubernetes -o json |
    jq -r '[.items[].ports[].port]|unique|first')
  local database_cidrs api_cidrs
  database_cidrs=$(jq -nc --arg a "$db_ip" --arg b "$dbpod_ip" '[$a,$b]|map(.+"/32")')
  api_cidrs=$(jq -nc --arg a "$api_ip" --argjson e "$api_eps" '([$a]+$e)|map(.+"/32")')

  local cluster_domain os_ip_placeholder="0.0.0.0"
  cluster_domain=$(k -n openshift-dns get cm dns-default -o jsonpath='{.data.Corefile}' 2>/dev/null |
    sed -n 's/^[[:space:]]*kubernetes[[:space:]]\{1,\}\([^[:space:]{]*\).*/\1/p' | head -1)
  cluster_domain=${cluster_domain:-cluster.local}
  local route_host=${OCE_CALLBACK_HOST:-occ-gateway-362888b35fce.envoy-gateway-system.svc.$cluster_domain}
  [ ! -s "$RUN_DIR/callback.json" ] || route_host=$(jq -er .host "$RUN_DIR/callback.json")

  # Recent OCE templates require the complete cluster exclusion inventory.
  # Older templates ignore the extra jq argument.
  local excluded_cidrs=${OCE_EXCLUDED_CIDRS:-}
  if grep -Fq '$excludedCidrs' "$assets/installation.jq"; then
    [ -n "$excluded_cidrs" ] || die "set OCE_EXCLUDED_CIDRS to the complete pod, service and node CIDR inventory"
    printf '%s' "$excluded_cidrs" | python3 -I -c '
import ipaddress, json, sys
try:
    values = json.load(sys.stdin)
    if not isinstance(values, list) or not values or len(values) > 1024:
        raise ValueError()
    networks = [ipaddress.ip_network(value, strict=True) for value in values]
    if any(network.prefixlen == 0 for network in networks):
        raise ValueError()
except (ValueError, TypeError):
    sys.exit(1)
' || die "invalid OCE_EXCLUDED_CIDRS"
  else excluded_cidrs=${excluded_cidrs:-'[]'}; fi
  jq -n --arg cluster "$CLUSTER_NAME" --arg runtime "$runtime" --arg storageClass "$STORAGE_CLASS" \
    --arg openshellIP "$os_ip_placeholder" --argjson proxyCidrs '["127.0.0.1/32"]' --argjson excludedCidrs "$excluded_cidrs" \
    -f "$assets/installation.jq" > "$RUN_DIR/installation.base.json"
  jq -n --arg cluster "$CLUSTER_NAME" --arg controller "$controller" --arg email "$ADMIN_EMAIL" \
    --arg hostname "$route_host" --argjson databaseCidrs "$database_cidrs" \
    --argjson apiCidrs "$api_cidrs" -f "$assets/values.jq" > "$RUN_DIR/values.base.json"
  if sandbox; then
    # Use Kubernetes' standard node label instead of mutating shared nodes.
    jq '.controlPlane.nodeSelector = {"kubernetes.io/os":"linux"}' "$RUN_DIR/values.base.json" > "$RUN_DIR/values.nodes.json"
    mv "$RUN_DIR/values.nodes.json" "$RUN_DIR/values.base.json"
  fi

  # Patch for an EXTERNAL gateway reached over OIDC (see external-openshell-gateway.md).
  # Every patched field below is UNVERIFIED against a live run.
  # The per-Agent gateway pod dials the sandbox over wss on 443. OCE maps that host to a
  # fixed IP (hostAliases), so give it the IP the hyp1 gateway host resolves to. The peer
  # selector is meaningless for a remote gateway; local egress policies carry the traffic.
  local gw_host gw_ip
  gw_host="$(printf '%s' "$endpoint" | sed -e 's#^https://##' -e 's#[:/].*$##')"
  if [ "${OCE_SANDBOX_MODE:-}" = yes ]; then
    gw_ip=${OCE_GATEWAY_IP:?runner must provide the public gateway address}
  else
    gw_ip="$(dig +short "x--y.$gw_host" | grep -E '^[0-9.]+$' | head -1)"
  fi
  [ -n "$gw_ip" ] || die "cannot resolve x--y.$gw_host"
  local node_key=oce-role node_value=control
  if sandbox; then node_key=kubernetes.io/os; node_value=linux; fi
  jq --arg gwip "$gw_ip" --arg ep "$endpoint" --arg tok "$token_url" --arg cid "$client_id" --arg aud "$audience" --arg scope "$scope" --arg node_key "$node_key" --arg node_value "$node_value" '
      .backend[0].configuration |= (
        .endpoint = $ep
        | del(.rootCertificatePath)
        | .auth = ({mode:"oidcClientCredentials", tokenUrl:$tok, clientId:$cid,
                   clientSecretPath:"/run/openclaw-development/openshell-client-secret", audience:$aud}
                   + (if $scope != "" then {scope:$scope} else {} end)))
      | .drivers.compute.configuration.network.providerHarness =
          {namespace:"oce-system", podLabels:{"app.kubernetes.io/name":"openshell"},
           address:$gwip, port:443}
      | .drivers.compute.configuration.runtime.nodeSelector = {($node_key):$node_value}
      | .drivers.compute.configuration.runtime.gatewayNodeSelector = {($node_key):$node_value}
    ' "$RUN_DIR/installation.base.json" > "$RUN_DIR/installation.json"
  # Older OCE charts do not accept gatewayRouting.envoyImage: say so instead of failing the install.
  local envoy_value; envoy_value=$(jq -r '.envoy // ""' "$RUN_DIR/versions.json")
  if [ -n "$envoy_value" ] && ! grep -q envoyImage "$RUN_DIR/oce-src/deploy/helm/openclaw-enterprise/templates/_gateway-routing.tpl"; then
    say "WARNING: this OCE revision cannot set the Envoy image through the chart; using OCE's pinned image"
    envoy_value=""; echo "envoy image not settable in this OCE revision" >> "$RUN_DIR/findings.txt"
  fi
  jq --argjson port "$api_port" --arg host "$route_host" --arg envoy "$envoy_value" '
      .cluster.port = $port
      | .backend.openshell = {oidcSecretName:"occ-openshell-oidc", oidcSecretKey:"client-secret",
                              oidcFilePath:"/run/openclaw-development/openshell-client-secret"}
      | .gatewayRouting.private.endpointPort = 443
      | (if $envoy != "" then .gatewayRouting.envoyImage = $envoy | .channelEgress.image = $envoy else . end)
      | .gatewayRouting.private.hostname = $host
      | .auth.baseUrl = "https://console.'"$CLUSTER_NAME"'.oce.localhost:18443"
    ' "$RUN_DIR/values.base.json" > "$RUN_DIR/values.json"
  if [ -s "$RUN_DIR/console.json" ]; then
    jq --slurpfile c "$RUN_DIR/console.json" '.auth.baseUrl = "https://" + $c[0].host | .agentNativeAdmin.domain = $c[0].agents
      | .api.trustedProxy = {preset:"generic", cidrs:$c[0].cidrs, clientAddressHeader:"x-forwarded-for"}' \
      "$RUN_DIR/values.json" > "$RUN_DIR/values.con.json" && mv "$RUN_DIR/values.con.json" "$RUN_DIR/values.json"
  fi
  if [ -s "$RUN_DIR/callback.json" ]; then
    jq --slurpfile cb "$RUN_DIR/callback.json" '.gatewayRouting.private += {hostname:$cb[0].host,endpointPort:443,tlsMode:"existingSecret",tlsSecretName:$cb[0].tlsSecret}' \
      "$RUN_DIR/values.json" > "$RUN_DIR/values.cb.json" && mv "$RUN_DIR/values.cb.json" "$RUN_DIR/values.json"
  fi
  say "rendered $RUN_DIR/installation.json and values.json (gateway host $gwhost)"
  say "review both files before running the install stage"
}

# ---- install -----------------------------------------------------------------
stage_install() {
  install_phase() { printf '%s\n' "$1" > "$RUN_DIR/install-detail-phase"; }
  install_phase preflight
  preflight
  [ -s "$RUN_DIR/values.json" ] || die "run the render stage first"
  [ "${CONFIRM:-}" = "yes" ] || die "set CONFIRM=yes after reviewing $RUN_DIR/installation.json and values.json"
  [ ! -e "$RUN_DIR/install-receipt" ] || die "already installed (receipt exists). Upgrades are a separate stage (not written yet)."
  local controller; controller=$(jq -er .oce.controller "$RUN_DIR/versions.json")
  # OpenShift: OCE pods use uid 1000 and fsGroup 1000, which restricted-v2 rejects. nonroot-v2 allows both.
  # (sandbox: the runner made this binding)
  if ! sandbox; then
    k -n "$NS" create rolebinding oce-nonroot-v2 --clusterrole=system:openshift:scc:nonroot-v2 \
      --group="system:serviceaccounts:$NS" --dry-run=client -o yaml | k apply -f - >/dev/null
  fi
  install_phase startup-secret
  k -n "$NS" create secret generic occ-installation-startup \
    --from-file=installation.yaml="$RUN_DIR/installation.json" --dry-run=client -o yaml | apply_secret
  # OpenShift: DNS pods live in openshift-dns (port 5353 on the pod). OCE's own policies name kube-system only.
  # Needed in the OCE namespace and for the Envoy proxy pods OCE creates in envoy-gateway-system.
  local dns_namespaces="$NS envoy-gateway-system"
  ! sandbox || dns_namespaces=$NS   # sandbox: the runner made the shared envoy-gateway-system policy
  install_phase dns-policy
  for dns_ns in $dns_namespaces; do
    k -n "$dns_ns" apply -f - <<YAML >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: oce-dns-openshift}
spec:
  podSelector: {}
  policyTypes: [Egress]
  egress:
  - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: openshift-dns}}}]
    ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}, {protocol: UDP, port: 5353}, {protocol: TCP, port: 5353}]
YAML
  done
  # OCE guide: let the initialization hook reach the DNS Service VIP (OpenShift: openshift-dns/dns-default).
  install_phase dns-service
  local dns_ip
  dns_ip=$(k -n openshift-dns get svc dns-default -o jsonpath='{.spec.clusterIP}' 2>/dev/null || true)
  [ -n "$dns_ip" ] || dns_ip=$(k -n kube-system get svc kube-dns -o jsonpath='{.spec.clusterIP}')
  install_phase dns-vip-policy
  jq -n --arg ns "$NS" --arg ip "$dns_ip" '{
    apiVersion:"networking.k8s.io/v1",kind:"NetworkPolicy",
    metadata:{namespace:$ns,name:"oce-initialization-dns-vip"},
    spec:{podSelector:{matchLabels:{"app.kubernetes.io/name":"openclaw-enterprise","app.kubernetes.io/instance":"'"$RELEASE"'","app.kubernetes.io/component":"initialization"}},
      policyTypes:["Egress"],egress:[{to:[{ipBlock:{cidr:($ip+"/32")}}],
        ports:[{protocol:"UDP",port:53},{protocol:"TCP",port:53}]}]}}' | k apply -f - >/dev/null
  if sandbox; then
    # occ cannot run here: it refuses a Helm release store other than Secrets and reads Secrets.
    source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/oce-sandbox-kube.sh"
    install_phase helm-setup
    sandbox_helm_install
    install_phase api-rollout
    k -n "$NS" rollout status deploy/openclaw-enterprise-api --timeout=5m
  else
    # The occ CLI generates the bootstrap credentials and Secret itself (no PVC helper in this OCE revision).
    "$RUN_DIR/bin/occ" installation install --release "$RELEASE" \
      --chart "$RUN_DIR/oce-src/deploy/helm/openclaw-enterprise" \
      --kubeconfig "$KUBECONFIG" --context "$(k config current-context)" --kube-namespace "$NS" \
      --values "$RUN_DIR/values.json" --receipt "$RUN_DIR/install-receipt" --wait-timeout 10m
    k -n "$NS" rollout status deploy/openclaw-enterprise-api --timeout=5m
    ls -dt "$HOME"/.local/state/occ/installation-credentials/*/ | head -1 > "$RUN_DIR/credentials-dir"
    # OpenShift: the Envoy proxy pods OCE creates use a fixed uid; give them nonroot-v2.
    for sa in $(k -n envoy-gateway-system get sa -o name | sed 's#serviceaccount/##' | grep -v '^\(default\|builder\|deployer\|pipeline\)$'); do
      k -n envoy-gateway-system create rolebinding "nonroot-v2-$sa" \
        --clusterrole=system:openshift:scc:nonroot-v2 --serviceaccount="envoy-gateway-system:$sa" \
        --dry-run=client -o yaml | k apply -f - >/dev/null
    done
  fi
  say "OCE installed. The admin password and service key are in ~/.local/state/occ/installation-credentials/<id>/ (newest directory)."
  say "Not done by this script: tenant RoleBindings, tenant policies on oce-test (OCE renders them), worker start (replicaCount), first Agent."
}

# ---- operator session (OCE's own helpers) ---------------------------------------
# Sets the variables OCE's operator-session.sh and platform-kubernetes.sh expect, stages their files
# into $RUN_DIR and sources them. Called by the worker and agent stages.
# The Envoy proxy pods appear some time after the install; wait until this install's set is Ready.
wait_envoy_ready() {
  local tries=0 sel="gateway.envoyproxy.io/owning-gateway-name=oce-agent-gateways,gateway.envoyproxy.io/owning-gateway-namespace=$NS"
  until [ "$(k -n envoy-gateway-system get pods -l "$sel" -o json | jq '[.items[]|select(.metadata.deletionTimestamp==null)]|length>0 and all(.[]; .status.phase=="Running" and ([.status.containerStatuses[]?.ready]|all))')" = true ]; do
    tries=$((tries+1)); [ $tries -le 60 ] || die "Envoy proxy pods for $NS not Ready after 5 minutes"
    sleep 5
  done
}

operator_session() {
  local src="$RUN_DIR/oce-src" cred
  export PLATFORM=kubernetes RELEASE PLATFORM_NS="$NS" CLUSTER_NAME RUN_DIR KUBECONFIG
  export CONTEXT; CONTEXT=$(k config current-context)
  export OCE_CHART="$src/deploy/helm/openclaw-enterprise"
  export INSTALLATION_FILE="$RUN_DIR/installation.yaml" VALUES_FILE="$RUN_DIR/values.live.json"
  [ -s "$VALUES_FILE" ] || cp "$RUN_DIR/values.json" "$VALUES_FILE"
  [ -s "$INSTALLATION_FILE" ] || cp "$RUN_DIR/installation.json" "$INSTALLATION_FILE"
  export CONSOLE_ORIGIN; CONSOLE_ORIGIN=$(jq -er .auth.baseUrl "$VALUES_FILE")
  export NATIVE_ADMIN_DOMAIN; NATIVE_ADMIN_DOMAIN=$(jq -er .agentNativeAdmin.domain "$VALUES_FILE")
  export ENVOY_IMAGE
  wait_envoy_ready
  ENVOY_IMAGE=$(k -n envoy-gateway-system get pods -l "gateway.envoyproxy.io/owning-gateway-name=oce-agent-gateways,gateway.envoyproxy.io/owning-gateway-namespace=$NS" \
    -o jsonpath='{.items[0].spec.containers[?(@.name=="envoy")].image}')
  # The newest credentials directory belongs to the installed release.
  if [ -s "$RUN_DIR/credentials-dir" ]; then cred=$(cat "$RUN_DIR/credentials-dir")
  else cred=$(ls -dt "$HOME"/.local/state/occ/installation-credentials/*/ | head -1); fi
  export OCC_SERVICE_KEY_FILE="${cred}bootstrap-client-key.json"
  [ -s "$OCC_SERVICE_KEY_FILE" ] || die "no bootstrap client key in $cred"
  if ! sandbox && [ -n "${OCE_TRUSTED_HELPERS_DIR:-}" ]; then
    bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/stage-oce-helpers.sh"
  else
    ( cd "$src" && source docs/snippets/openshell-quickstart/stage-session.sh )
    rm -rf "$RUN_DIR/kubernetes"; cp -R "$src/docs/snippets/openshell-quickstart/kubernetes" "$RUN_DIR/kubernetes"
  fi
  # Same substitutions for the helpers run later (trusted peers, request helpers); the Envoy Service
  # name carries a per-install hash.
  local envoy_svc
  envoy_svc=$(k -n envoy-gateway-system get svc -o json | jq -r --arg ns "$NS" \
    '[.items[]|select(.metadata.labels["gateway.envoyproxy.io/owning-gateway-namespace"]==$ns)|.metadata.name]|first // ""')
  for f in "$RUN_DIR"/kubernetes/*; do
    [ -f "$f" ] || continue
    perl -pi -e "s/oce-system/$NS/g" "$f"
    [ -z "$envoy_svc" ] || perl -pi -e "s/occ-gateway-362888b35fce/$envoy_svc/g" "$f"
  done
  if sandbox || [ -z "${OCE_TRUSTED_HELPERS_DIR:-}" ]; then
    install -m 600 "$src/docs/snippets/openshell-quickstart/platform-kubernetes.sh" "$RUN_DIR/platform.sh"
  fi
  perl -pi -e "s/oce-system/$NS/g" "$RUN_DIR/platform.sh"
  set +u
  # shellcheck disable=SC1091
  source "$RUN_DIR/operator-session.sh"; source "$RUN_DIR/platform.sh"
  # Override OCE's exec-based request and turn helpers with disposable Jobs.
  source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/oce-helper-jobs.sh"
  if sandbox; then source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/oce-sandbox-kube.sh"; fi
  set -u
}

# ---- worker: pin the Envoy peers and start the worker ---------------------------------
stage_worker() {
  preflight
  [ -e "$RUN_DIR/install-receipt" ] || die "install OCE first"
  operator_session
  say "Envoy image: $ENVOY_IMAGE"
  wait_envoy_ready
  tries=0
  until bash "$RUN_DIR/kubernetes/trusted-envoy-peers.sh" "$KUBECONFIG" > "$RUN_DIR/trusted-peers.json" 2>"$RUN_DIR/trusted-peers.err"; do
    tries=$((tries+1)); [ $tries -le 12 ] || { cat "$RUN_DIR/trusted-peers.err" >&2; die "no verified Envoy peer set"; }
    sleep 5
  done
  jq --slurpfile peers "$RUN_DIR/trusted-peers.json" \
    '.drivers.compute.configuration.network.gatewayTrustedProxyCidrs=$peers[0]' \
    "$RUN_DIR/installation.json" > "$RUN_DIR/installation-with-peers.json"
  cp "$RUN_DIR/installation-with-peers.json" "$INSTALLATION_FILE"
  jq '.worker.replicaCount=1' "$RUN_DIR/values.json" > "$VALUES_FILE"
  upgrade_installation
  say "worker started"
}

# ---- api: call the OCE API as the owner, through OCE's own helper -----------------------
#   ./install-oce.sh api GET /namespaces
stage_api() {
  preflight
  operator_session
  request "$@"
}

# ---- tenant: RoleBindings in each backing namespace (OCE guide, "Apply tenant bindings") --
# The default Namespace stays `provisioning` (NAMESPACE_INCOMPLETE) until these exist.
stage_tenant() {
  preflight
  operator_session
  local api_sa="$NS:openclaw-enterprise-api" worker_sa="$NS:openclaw-enterprise-worker" t ids
  # Only this install's tenant namespaces (several installs can share the cluster).
  ids=$(request GET /namespaces | jq -r '.data[].id')
  for t in $(k get ns -l openclaw.dev/namespace -o json | jq -r --arg ids "$ids" '($ids|split("\n")) as $i | .items[]|select(.metadata.labels["openclaw.dev/namespace"] as $l | $i|index($l))|.metadata.name'); do
    say "tenant namespace $t"
    # One apply for all four: the worker retries a few times a second and gives up for good, so
    # bindings that arrive one by one can leave the Namespace "failed".
    {
      k -n "$t" create rolebinding oce-api-secrets --clusterrole="$RELEASE-openclaw-tenant-api" \
        --serviceaccount="$api_sa" --dry-run=client -o yaml; echo ---
      k -n "$t" create rolebinding oce-api-configuration --clusterrole="$RELEASE-openclaw-tenant-configuration" \
        --serviceaccount="$api_sa" --dry-run=client -o yaml; echo ---
      k -n "$t" create rolebinding openclaw-enterprise-worker --clusterrole="$RELEASE-openclaw-tenant-worker" \
        --serviceaccount="$worker_sa" --dry-run=client -o yaml; echo ---
      # OpenShift: agent gateway pods run as uid/fsGroup 1000, so they need nonroot-v2.
      k -n "$t" create rolebinding nonroot-v2-tenant --clusterrole=system:openshift:scc:nonroot-v2 \
        --group="system:serviceaccounts:$t" --dry-run=client -o yaml
    } | k apply -f - >/dev/null
  done
}

model_provider_host() {
  if [ -z "${OCE_INFERENCE_PROXY_HOST:-}" ]; then printf '%s' api.enmaas.devshift.net; return; fi
  local domain helper
  domain=$(k get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
  helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/oce_model_config.py"
  python3 -I "$helper" "$OCE_INFERENCE_PROXY_HOST" "$domain"
}

# ---- model: EnMaaS as the model provider (OpenAI-compatible, Responses API) ----------------
# Adapted from HyperShell deploy/oce-kind/seed-agent.sh. Touches only oce-test.
# ENMAAS_API_KEY_FILE: one EnMaaS key. Never printed.
# In sandbox mode this stage only switches the Installation to the EnMaaS model provider. The
# credential source that holds the EnMaaS key is created by the runner after the sandbox finishes
# (stage model-source): the sandbox cannot read the seeded key and must not run code that mounts it.
stage_model() {
  preflight
  if ! sandbox; then
    : "${ENMAAS_API_KEY_FILE:?Set ENMAAS_API_KEY_FILE}"
    [ -s "$ENMAAS_API_KEY_FILE" ] || die "empty key file"
  fi
  operator_session
  local url namespace modelSource model_host
  model_host=$(model_provider_host) || die "invalid inference endpoint"
  url="https://$model_host/v1"
  namespace=$(request GET /namespaces | jq -er '[.data[]|select(.name=="default")]|first.id')
  base="/namespaces/$namespace"
  request GET "$base" | jq -e '.data.status=="ready"' >/dev/null || die "namespace not ready (run the tenant stage)"
  jq --arg url "$url" '.drivers.compute.configuration.runtime.modelProvider={protocol:"openai-responses",baseUrl:$url}' \
    "$INSTALLATION_FILE" > "$RUN_DIR/installation-enmaas.json"
  if ! cmp -s "$RUN_DIR/installation-enmaas.json" "$INSTALLATION_FILE"; then
    INSTALLATION_FILE="$RUN_DIR/installation-enmaas.json" upgrade_installation
    mv "$RUN_DIR/installation-enmaas.json" "$INSTALLATION_FILE"
  else
    rm "$RUN_DIR/installation-enmaas.json"
  fi
  if sandbox; then say "model provider configured; the runner creates the credential source afterwards"; return; fi
  model_source_body
}

# Runner phase after a sandbox install: the Connection Template and the credential source with the
# EnMaaS key, made with the runner's own token. The key is passed on stdin to OCE's API through a Job
# that mounts nothing of the seeded Secrets.
model_source_phase() { printf '%s\n' "$1" > "$RUN_DIR/model-source-phase"; }
stage_model_source() {
  model_source_phase preflight
  preflight
  : "${ENMAAS_API_KEY_FILE:?Set ENMAAS_API_KEY_FILE}"
  [ -s "$ENMAAS_API_KEY_FILE" ] || die "empty key file"
  model_source_phase operator-session
  operator_session
  model_source_phase namespace
  local namespace
  namespace=$(request GET /namespaces | jq -er '[.data[]|select(.name=="default")]|first.id')
  base="/namespaces/$namespace"
  request GET "$base" | jq -e '.data.status=="ready"' >/dev/null || die "namespace not ready (run the tenant stage)"
  model_source_body
}

# OCE changed static template destinations from `method` to `methods`.
# Inspect the tested release's contract; an unknown shape must fail closed.
model_template_request() {
  local contract=$1 namespace=$2 host=$3 shape
  if grep -Fq 'ExplicitDestinationsSchema' "$contract"; then shape=methods
  elif grep -Fq 'StaticKeyDestinationsSchema' "$contract"; then shape=method
  else echo 'unsupported OCE connection-template contract' >&2; return 1; fi
  jq -n --arg ns "$namespace" --arg host "$host" --arg shape "$shape" '
    {displayName:"oce-test-enmaas",mode:"static",namespaceId:$ns,destinations:
      (["/v1/responses","/v1/chat/completions"] | map(
        {host:$host,port:443,path:.} + (if $shape == "methods" then {methods:["POST"]} else {method:"POST"} end)))}'
}

model_source_body() {
  local namespace modelSource model_host
  model_source_phase endpoint
  model_host=$(model_provider_host) || die "invalid inference endpoint"
  namespace=$(request GET /namespaces | jq -er '[.data[]|select(.name=="default")]|first.id')
  base="/namespaces/$namespace"
  # OCE's request helper only allows /namespaces/... paths; Template creation is POST /connection-templates.
  # Use a copy of the same helper that also accepts that one path (same owner key, same API pod).
  model_source_phase template-helper
  sed 's#const scopedNamespace = namespacePath.test(path) \&\& namespacePath.test(target.pathname);#const scopedNamespace = (namespacePath.test(path) \&\& namespacePath.test(target.pathname)) || path === "/connection-templates";#' \
    "$RUN_DIR/request.mts" > "$RUN_DIR/request-templates.mts"
  grep -q '"/connection-templates"' "$RUN_DIR/request-templates.mts" || die "could not build the template request helper"
  request_template() {
    local pod ip
    read -r pod ip < <(api_pod) || return 1
    OCE_REQUEST_CODE="$RUN_DIR/request-templates.mts" _request_at_pod "$pod" "$ip" body POST /connection-templates --data-binary @-
  }
  # These APIs have no idempotency key: never replay an uncertain write.
  create_once() {
    local record="$RUN_DIR/$1.json" path=$2 id
    if [ -e "$record" ]; then
      cat >/dev/null; id=$(jq -er '.data.id' "$record"); [ "$path" = /connection-templates ] || request GET "$path/$id" >/dev/null; return
    fi
    [ ! -e "$record.pending" ] || { cat >/dev/null; die "unconfirmed creation: $record.pending; read back $path before retrying"; }
    if [ "$path" = /connection-templates ]; then request_template > "$record.pending"
    else request POST "$path" --data-binary @- > "$record.pending"; fi
    jq -e '.data.id | strings | length>0' "$record.pending" >/dev/null
    mv "$record.pending" "$record"
  }
  # This OCE revision has no /secrets endpoint. A custom endpoint needs a Static Connection Template
  # that names the exact requests, then a static Source that points at it and carries the key.
  model_source_phase template-create
  model_template_request "$RUN_DIR/oce-src/packages/contracts/src/api/connection-templates.ts" "$namespace" "$model_host" |
    create_once model-template /connection-templates
  local template; template=$(jq -er '.data.id' "$RUN_DIR/model-template.json")
  model_source_phase source-create
  jq -n --rawfile token "$ENMAAS_API_KEY_FILE" --arg tpl "$template" \
    '{name:"oce-test-enmaas",type:"static",connectionTemplateId:$tpl,secret:($token|gsub("^\\s+|\\s+$";""))}' |
    create_once model-source "$base/credential-sources"
  modelSource=$(jq -er '.data.id' "$RUN_DIR/model-source.json")
  model_source_phase source-verify
  request GET "$base/credential-sources/$modelSource" | jq -e '.data.state=="ready"' >/dev/null
  say "model source ready: $modelSource (EnMaaS, openai-responses)"
}

# ---- callback: public host for sandbox -> OCE calls (OpenShift Route, passthrough) -----------
# Sandboxes on hyp1 call OCE on gatewayRouting.private.hostname. That name must be public and carry a
# certificate the sandbox trusts. The cluster's ingress wildcard certificate (IBM-managed, Let's Encrypt)
# does that. Envoy's private listener presents it, and a passthrough Route forwards the TLS stream
# untouched (a re-encrypt Route sends no SNI, so Envoy finds no filter chain). No DNS request needed.
# NOTE: this copies the cluster's ingress wildcard certificate and KEY into the OCE namespace.
# Also lists the baseline filesystem paths that OpenShell 0.1.11-rhaiv.1 adds to a sandbox policy on
# its first update. Without them OCE's baseline digest no longer matches and deployment fails with
# "Live Sandbox policy differs from its admitted baseline".
# ---- bridge: reach sandbox URLs the hyp1 gateway advertises on :8080 -----------------------
# FINDING: the OpenShell gateway builds sandbox service URLs with its in-cluster port (8080), but
# HyperShell publishes the sandbox wildcard listener only on 443. OCE requires the URL port to equal
# network.providerHarness.port and dials it directly, so it never connects. Workaround local to
# oce-test: a TCP forwarder (node, from the OCE runtime image) listens on 8080 and forwards the raw
# bytes to the gateway's public :443. TLS and SNI are untouched, so the wildcard listener answers.
BRIDGE_NS=${BRIDGE_NS:-${NS%-system}-bridge}
stage_bridge() {
  preflight
  local image host
  image=$(jq -er .oce.runtime "$RUN_DIR/versions.json")
  host=$(jq -er '.backend[0].configuration.endpoint' "$RUN_DIR/installation.json" | sed -e 's#^https://##' -e 's#[:/].*$##')
  if ! sandbox; then   # sandbox: the runner made the namespace and its SCC binding
    k create namespace "$BRIDGE_NS" --dry-run=client -o yaml | k apply -f - >/dev/null
    k -n "$BRIDGE_NS" create rolebinding bridge-nonroot-v2 --clusterrole=system:openshift:scc:nonroot-v2 \
      --group="system:serviceaccounts:$BRIDGE_NS" --dry-run=client -o yaml | k apply -f - >/dev/null
  fi
  k -n "$BRIDGE_NS" create configmap bridge-script --dry-run=client -o yaml \
    --from-literal=bridge.mjs='import net from "node:net";
const [host, port] = [process.env.TARGET_HOST, Number(process.env.TARGET_PORT)];
net.createServer((c) => {
  const u = net.connect({ host, port });
  c.pipe(u).pipe(c);
  const stop = () => { c.destroy(); u.destroy(); };
  c.on("error", stop); u.on("error", stop); c.on("close", stop); u.on("close", stop);
}).listen(8080, "0.0.0.0", () => console.log("bridge ready", host, port));' | k apply -f - >/dev/null
  k -n "$BRIDGE_NS" apply -f - <<YAML >/dev/null
apiVersion: apps/v1
kind: Deployment
metadata: {name: gateway-bridge}
spec:
  replicas: 1
  selector: {matchLabels: {app: gateway-bridge}}
  template:
    metadata: {labels: {app: gateway-bridge}}
    spec:
      securityContext: {runAsNonRoot: true, runAsUser: 1000, seccompProfile: {type: RuntimeDefault}}
      containers:
      - name: bridge
        image: $image
        command: [node, /bridge/bridge.mjs]
        env: [{name: TARGET_HOST, value: $host}, {name: TARGET_PORT, value: "443"}]
        securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
        ports: [{containerPort: 8080}]
        volumeMounts: [{name: script, mountPath: /bridge}]
      volumes: [{name: script, configMap: {name: bridge-script}}]
---
apiVersion: v1
kind: Service
metadata: {name: gateway-bridge}
spec:
  selector: {app: gateway-bridge}
  ports: [{port: 8080, targetPort: 8080}]
YAML
  k -n "$BRIDGE_NS" rollout status deploy/gateway-bridge --timeout=5m
  say "bridge ready: $(k -n "$BRIDGE_NS" get svc gateway-bridge -o jsonpath='{.spec.clusterIP}'):8080 -> $host:443"
}

# OpenShift's re-encrypt router does not send backend SNI. Keep the TLS
# certificate and HTTPRoute hostname restrictions, but allow a no-SNI handshake
# on this installation's private listener. Run after the final Helm upgrade,
# which would otherwise restore the hostname-specific listener.
allow_reencrypt_callback() {
  local host gateway index patch generation current i
  host=$(jq -er '.host | strings | select(length > 0)' "$RUN_DIR/callback.json") || return 1
  gateway=$(k -n "$NS" get gateway oce-agent-gateways -o json) || return 1
  index=$(printf '%s' "$gateway" | jq -er --arg host "$host" '
    [.spec.listeners | to_entries[] | select(.value.name == "https" and .value.protocol == "HTTPS")]
    | select(length == 1) | .[0] | select(.value.hostname == $host or .value.hostname == null) | .key') || return 1
  if printf '%s' "$gateway" | jq -e --argjson i "$index" '.spec.listeners[$i].hostname != null' >/dev/null; then
    patch=$(jq -n -c --argjson i "$index" --arg host "$host" '
      [{op:"test",path:("/spec/listeners/"+($i|tostring)+"/name"),value:"https"},
       {op:"test",path:("/spec/listeners/"+($i|tostring)+"/hostname"),value:$host},
       {op:"remove",path:("/spec/listeners/"+($i|tostring)+"/hostname")}]')
    k -n "$NS" patch gateway oce-agent-gateways --type=json --patch "$patch" >/dev/null || return 1
  fi
  # Wait for the controller to accept the current generation, not stale status.
  for i in $(seq 1 60); do
    current=$(k -n "$NS" get gateway oce-agent-gateways -o json) || return 1
    generation=$(printf '%s' "$current" | jq -er '.metadata.generation') || return 1
    if printf '%s' "$current" | jq -e --argjson gen "$generation" '
      any(.status.conditions[]?; .type == "Programmed" and .status == "True" and .observedGeneration == $gen) and
      any(.status.listeners[]?; .name == "https" and (. as $listener |
        ["Accepted", "Programmed", "ResolvedRefs"] | all(. as $type | any($listener.conditions[]?; .type == $type and .status == "True" and .observedGeneration == $gen))))' >/dev/null; then
      return 0
    fi
    sleep 2
  done
  echo 'private gateway listener did not become ready' >&2
  return 1
}

# ---- harness: tell OCE how its agent gateway pods reach sandboxes on a remote gateway ----
stage_harness() {
  preflight
  operator_session
  local bip
  bip=$(k -n "$BRIDGE_NS" get svc gateway-bridge -o jsonpath='{.spec.clusterIP}' 2>/dev/null) || true
  [ -n "$bip" ] || die "run the bridge stage first"
  jq --arg ns "$BRIDGE_NS" --arg ip "$bip" '.drivers.compute.configuration.network.providerHarness =
      {namespace:$ns, podLabels:{app:"gateway-bridge"}, address:$ip, port:8080}
      | .drivers.sandbox.configuration.policy.filesystem =
          {readOnly:["/bin","/usr","/lib","/proc","/dev/urandom","/etc","/var/log","/app","/opt/devtools"], readWrite:["/sandbox","/dev/null"]}' \
    "$INSTALLATION_FILE" > "$RUN_DIR/installation-harness.json"
  if cmp -s "$RUN_DIR/installation-harness.json" "$INSTALLATION_FILE"; then
    rm "$RUN_DIR/installation-harness.json"
    if sandbox; then allow_reencrypt_callback || die "private callback listener is not ready"; fi
    say "harness route unchanged"; return
  fi
  INSTALLATION_FILE="$RUN_DIR/installation-harness.json" upgrade_installation
  mv "$RUN_DIR/installation-harness.json" "$INSTALLATION_FILE"
  if sandbox; then allow_reencrypt_callback || die "private callback listener is not ready"; fi
  say "harness route set to bridge $bip:8080"
}

# ---- console (optional): public HTTPS host for the OCE console and API ---------------------
# Edge-terminated OpenShift Route on the IBM ingress domain (the wildcard certificate covers it).
# Sets auth.baseUrl to the public host and trusts the two router pods' X-Forwarded-For.
# The Agent UI domain is the ingress domain itself, so an Agent host is agent-<hash>.<ingress domain>: ONE label,
# which the IBM wildcard certificate covers. (agents.<domain> would make two labels and fail TLS.) The
# agent-routes stage adds one Route per Agent. All installs on a cluster share this cookie scope, so use the
# Agent UI from one install at a time in a browser.
# OCE_CONSOLE_HOST overrides the default console.<ingress domain>. Anyone on the internet can
# reach the sign-in page, so keep the admin password private.
stage_console() {
  preflight
  [ -s "$RUN_DIR/versions.json" ] || die "run the images stage first"
  operator_session
  local sub host cidrs
  sub=$(k get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
  host=$(console_host)
  case "$host" in *".$sub") ;; *) die "host must end in .$sub";; esac
  cidrs=$(k -n openshift-ingress get pods -l ingresscontroller.operator.openshift.io/deployment-ingresscontroller=default \
    -o json | jq -c '[.items[].status.podIP | select(.!=null) | .+"/32"]')
  [ "$cidrs" != "[]" ] || die "no router pods found"
  jq -n --arg host "$host" --arg sub "$sub" --argjson cidrs "$cidrs" '{host:$host,agents:$sub,cidrs:$cidrs}' > "$RUN_DIR/console.json"
  k -n "$NS" apply -f - <<YAML >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: oce-console-from-router}
spec:
  podSelector: {matchLabels: {app.kubernetes.io/name: openclaw-enterprise, app.kubernetes.io/component: api}}
  policyTypes: [Ingress]
  ingress:
  - from: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: openshift-ingress}}}]
    ports: [{protocol: TCP, port: 8080}]
YAML
  jq --slurpfile c "$RUN_DIR/console.json" '
      .auth.baseUrl = "https://" + $c[0].host | .agentNativeAdmin.domain = $c[0].agents
      | .api.trustedProxy = {preset:"generic", cidrs:$c[0].cidrs, clientAddressHeader:"x-forwarded-for"}' \
    "$VALUES_FILE" > "$RUN_DIR/values.console.json"
  cp "$RUN_DIR/values.console.json" "$VALUES_FILE"; rm "$RUN_DIR/values.console.json"
  upgrade_installation
  jq -n --arg host "$host" '{
    apiVersion:"route.openshift.io/v1",kind:"Route",
    metadata:{name:"oce-console",namespace:"'"$NS"'"},
    spec:{host:$host,to:{kind:"Service",name:"openclaw-enterprise-api"},port:{targetPort:8080},
          tls:{termination:"edge",insecureEdgeTerminationPolicy:"Redirect"}}}' | k apply -f - >/dev/null
  say "console: https://$host (sign in as the admin email; credentials are under ~/.local/state/occ/installation-credentials)"
}

# The callback host and its certificate. Safe to run before `install` (the run mode does).
callback_prepare() {
  local sub host cert label=occ
  sub=$(k get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
  [ "$OCE_PREFIX" = oce ] || label=$OCE_PREFIX-occ
  host=${OCE_CALLBACK_HOST:-$label.$sub}
  case "$host" in *".$sub") ;; *) die "host must end in .$sub";; esac
  if sandbox; then
    [ -s "${OCE_CALLBACK_CA_FILE:-}" ] || die "runner callback CA is missing"
  else   # host-only legacy path uses the ingress certificate
    cert=$(k -n openshift-ingress-operator get ingresscontroller default -o jsonpath='{.spec.defaultCertificate.name}')
    [ -n "$cert" ] || die "the default ingress controller has no custom (IBM) certificate"
    k -n openshift-ingress get secret "$cert" -o json |
      jq --arg ns "$NS" '{apiVersion:"v1",kind:"Secret",type:"kubernetes.io/tls",metadata:{name:"occ-private-listener-tls",namespace:$ns},data:{"tls.crt":.data["tls.crt"],"tls.key":.data["tls.key"]}}' |
      k apply -f - >/dev/null
  fi
  jq -n --arg host "$host" '{host:$host,tlsSecret:"occ-private-listener-tls"}' > "$RUN_DIR/callback.json"
}

stage_callback() {
  preflight
  [ -s "$RUN_DIR/versions.json" ] || die "run the images stage first"
  callback_prepare
  operator_session
  local host svc
  host=$(jq -er .host "$RUN_DIR/callback.json")
  svc=$(k -n envoy-gateway-system get svc -o json | jq -er --arg ns "$NS" \
    '[.items[]|select(.metadata.labels["gateway.envoyproxy.io/owning-gateway-namespace"]==$ns)]|first.metadata.name') || die "no Envoy service for $NS yet"
  jq --arg host "$host" '.gatewayRouting.private += {hostname:$host,endpointPort:443,tlsMode:"existingSecret",tlsSecretName:"occ-private-listener-tls"}' \
    "$VALUES_FILE" > "$RUN_DIR/values.callback.json"
  cp "$RUN_DIR/values.callback.json" "$VALUES_FILE"; rm "$RUN_DIR/values.callback.json"
  # Local policies on oce-test: router -> Envoy private listener, API and worker -> router (public name).
  k -n envoy-gateway-system apply -f - <<YAML >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: $RELEASE-callback-from-router, labels: {oce-prefix: $RELEASE}}
spec:
  podSelector: {matchLabels: {app.kubernetes.io/component: proxy, gateway.envoyproxy.io/owning-gateway-name: oce-agent-gateways, gateway.envoyproxy.io/owning-gateway-namespace: $NS}}
  policyTypes: [Ingress]
  ingress:
  - from: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: openshift-ingress}}}]
    ports: [{protocol: TCP, port: 10443}]
YAML
  k -n "$NS" apply -f - <<YAML >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: $RELEASE-callback-to-router}
spec:
  podSelector: {}
  policyTypes: [Egress]
  egress:
  - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: openshift-ingress}}}]
    ports: [{protocol: TCP, port: 443}]
YAML
  upgrade_installation
  if sandbox; then
    # Public TLS terminates at the router; it re-encrypts using only the per-run CA.
    jq -n --arg host "$host" --arg svc "$svc" --arg rel "$RELEASE" --rawfile ca "$OCE_CALLBACK_CA_FILE" '{
      apiVersion:"route.openshift.io/v1",kind:"Route",
      metadata:{name:($rel+"-callback"),namespace:"envoy-gateway-system"},
      spec:{host:$host,to:{kind:"Service",name:$svc,weight:100},port:{targetPort:10443},
        tls:{termination:"reencrypt",destinationCACertificate:$ca,insecureEdgeTerminationPolicy:"Redirect"},wildcardPolicy:"None"}}' | k apply -f - >/dev/null
  else
    jq -n --arg host "$host" --arg svc "$svc" --arg rel "$RELEASE" '{
      apiVersion:"route.openshift.io/v1",kind:"Route",
      metadata:{name:($rel+"-callback"),namespace:"envoy-gateway-system"},
      spec:{host:$host,to:{kind:"Service",name:$svc,weight:100},port:{targetPort:10443},
        tls:{termination:"passthrough",insecureEdgeTerminationPolicy:"Redirect"},wildcardPolicy:"None"}}' | k apply -f - >/dev/null
  fi
  say "callback host: https://$host"
}

# ---- keycloak: the OCE sign-in client (runs before install) -------------------------------
# Creates (or updates) one confidential OIDC client in a Keycloak realm for this install, with the
# redirect URI of this install's console, and keeps its secret in $RUN_DIR/keycloak/ and in the Secret
# occ-oidc-login of $NS. `uninstall keycloak` (and `uninstall all`) delete the client again.
# It does NOT switch OCE sign-in on: that needs the recovery administrator's user ID, which exists only
# after install (OCE: docs/guides/deploy/oidc-sign-in.md). Facts for that step are in keycloak/oidc.json.
# UNVERIFIED against a live Keycloak: written from the Keycloak registration and admin REST docs.
#
# Inputs (environment). Secrets are FILES, never values:
#   KEYCLOAK_URL                  https://login.example.com   (needed; `run` includes the step only when set)
#   KEYCLOAK_REALM                realm that holds the client (needed)
#   KEYCLOAK_CLIENT_ID            default <cluster>[-<prefix>], for example oce-test-t3
#   KEYCLOAK_CLIENT_SCOPES        default "basic email profile"
#   OCE_CONSOLE_HOST              default [<prefix>-]console.<ingress domain>
# Credentials, one of two. Neither is a Keycloak administrator:
#   KEYCLOAK_INITIAL_ACCESS_TOKEN or ..._FILE   a realm "initial access token" (Realm settings > Client registration).
#                                        It can only register clients; each client gets its own token.
#   KEYCLOAK_ADMIN_CLIENT_ID + KEYCLOAK_ADMIN_CLIENT_SECRET (the service account from keycloak.sh service-account create),
#   or the older KEYCLOAK_SERVICE_CLIENT_ID + KEYCLOAK_SERVICE_CLIENT_SECRET_FILE
#                                        a confidential client of the SAME realm with service accounts on and
#                                        only the realm-management role manage-clients.
console_host() {
  local sub label=console
  sub=$(k get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
  [ "$OCE_PREFIX" = oce ] || label=$OCE_PREFIX-console
  printf '%s' "${OCE_CONSOLE_HOST:-$label.$sub}"
}
kc_secret_from() { # kc_secret_from FILE: print the first line; refuse characters curl's config syntax would mangle
  local v; [ -s "$1" ] || die "credential file $1 is missing or empty"
  v=$(head -1 "$1" | tr -d '\r\n')
  case "$v" in *'"'*|*'\'*) die "$1 holds a quote or backslash; use a different secret";; esac
  printf '%s' "$v"
}
# kc_call METHOD URL BEARER [BODYFILE]: response body to $RUN_DIR/keycloak/response.json, HTTP status on stdout.
# The bearer token goes through curl's config on stdin, so it never shows up in the process list.
kc_call() {
  local method=$1 url=$2 bearer=$3 body=${4:-} out="$RUN_DIR/keycloak/response.json" code
  if [ -n "$body" ]; then
    code=$(printf 'header = "Authorization: Bearer %s"\n' "$bearer" | curl -sS -m 30 -K - -X "$method" \
      -H 'Content-Type: application/json' --data-binary "@$body" -o "$out" -w '%{http_code}' "$url") || die "cannot reach $url"
  else
    code=$(printf 'header = "Authorization: Bearer %s"\n' "$bearer" | curl -sS -m 30 -K - -X "$method" \
      -o "$out" -w '%{http_code}' "$url") || die "cannot reach $url"
  fi
  printf '%s' "$code"
}
# Service-account token for the admin REST API of the realm.
kc_service_token() { # kc_service_token URL REALM
  local sec tok
  if [ -n "${KEYCLOAK_SERVICE_CLIENT_SECRET_FILE:-}" ]; then sec=$(kc_secret_from "$KEYCLOAK_SERVICE_CLIENT_SECRET_FILE")
  else sec=${KEYCLOAK_ADMIN_CLIENT_SECRET:?Set KEYCLOAK_SERVICE_CLIENT_SECRET_FILE or KEYCLOAK_ADMIN_CLIENT_SECRET}; fi
  tok=$(printf 'data-urlencode = "client_secret=%s"\n' "$sec" | curl -sS -m 30 -K - -d grant_type=client_credentials \
    --data-urlencode "client_id=${KEYCLOAK_SERVICE_CLIENT_ID:-${KEYCLOAK_ADMIN_CLIENT_ID:-}}" \
    "$1/realms/${KEYCLOAK_ADMIN_REALM:-master}/protocol/openid-connect/token" | jq -r '.access_token // empty') || true
  [ -n "$tok" ] || die "no token from $1 realm $2 for service client ${KEYCLOAK_SERVICE_CLIENT_ID:-${KEYCLOAK_ADMIN_CLIENT_ID:-}} (wrong id, secret or realm?)"
  printf '%s' "$tok"
}
kc_fail() { # kc_fail WHAT CODE: print Keycloak's error text only (never a token) and stop
  die "$1 failed: HTTP $2 $(jq -r '.errorMessage // .error_description // .error // empty' "$RUN_DIR/keycloak/response.json" 2>/dev/null | head -c 300)"
}

stage_keycloak() {
  preflight
  if [ "${OCE_SANDBOX_MODE:-}" = yes ]; then
    [ -s "$RUN_DIR/keycloak/oidc.json" ] || die "runner must supply OIDC settings"
    say "using runner-provisioned Keycloak client (occ-oidc-login is seeded by the runner)"
    return
  fi
  : "${KEYCLOAK_URL:?Set KEYCLOAK_URL (https://...)}"; : "${KEYCLOAK_REALM:?Set KEYCLOAK_REALM}"
  case "$KEYCLOAK_URL" in https://*) ;; *) die "KEYCLOAK_URL must start with https://";; esac
  local url=${KEYCLOAK_URL%/} realm=$KEYCLOAK_REALM kd="$RUN_DIR/keycloak" mode cid host redirect scopes
  mkdir -p "$kd"; chmod 700 "$kd"
  # The service account from `keycloak.sh service-account create` (KEYCLOAK_ADMIN_CLIENT_ID/_SECRET) is preferred.
  if [ -n "${KEYCLOAK_ADMIN_CLIENT_ID:-}" ] && [ -z "${KEYCLOAK_SERVICE_CLIENT_ID:-}" ]; then KEYCLOAK_SERVICE_CLIENT_ID=$KEYCLOAK_ADMIN_CLIENT_ID; fi
  if [ -n "${KEYCLOAK_SERVICE_CLIENT_ID:-}" ]; then mode=admin
  elif [ -n "${KEYCLOAK_INITIAL_ACCESS_TOKEN_FILE:-}" ] || [ -n "${KEYCLOAK_INITIAL_ACCESS_TOKEN:-}" ]; then mode=registration
  else die "set KEYCLOAK_ADMIN_CLIENT_ID and KEYCLOAK_ADMIN_CLIENT_SECRET (keycloak.sh service-account create), or KEYCLOAK_INITIAL_ACCESS_TOKEN (keycloak.sh token)"; fi
  cid=${KEYCLOAK_CLIENT_ID:-$CLUSTER_NAME}
  [ "$OCE_PREFIX" = oce ] || cid=${KEYCLOAK_CLIENT_ID:-$CLUSTER_NAME-$OCE_PREFIX}
  host=$(console_host)
  redirect="https://$host/api/auth/providers/oidc/callback"
  scopes=$(jq -nc --arg s "${KEYCLOAK_CLIENT_SCOPES:-basic email profile}" '$s|split(" ")|map(select(.!=""))')
  # One client per install. Settings follow OCE's Keycloak guide: confidential, authorization code only,
  # PKCE S256, no implicit or password grants, no front-channel logout, no web origins.
  # The attributes mark the client as ours, so keycloak.sh list and keycloak.sh delete can find it later.
  jq -n --arg id "$cid" --arg name "OCE $CLUSTER_NAME ($OCE_PREFIX)" --arg uri "$redirect" --argjson scopes "$scopes" \
      --arg cluster "$CLUSTER_NAME" --arg prefix "$OCE_PREFIX" --arg now "$(date +%s)" '{
      clientId:$id, name:$name, description:"Created by install-oce.sh; deleted by its uninstall.",
      enabled:true, protocol:"openid-connect", publicClient:false, clientAuthenticatorType:"client-secret",
      standardFlowEnabled:true, implicitFlowEnabled:false, directAccessGrantsEnabled:false, serviceAccountsEnabled:false,
      frontchannelLogout:false, fullScopeAllowed:false, redirectUris:[$uri], webOrigins:[],
      defaultClientScopes:$scopes,
      attributes:{"pkce.code.challenge.method":"S256","backchannel.logout.session.required":"false",
                  "oauth2.device.authorization.grant.enabled":"false","standard.token.exchange.enabled":"false",
                  "managed-by":"install-oce","oce-cluster":$cluster,"oce-prefix":$prefix,"oce-touched-epoch":$now}}' > "$kd/request.json"

  local code uuid=""
  if [ "$mode" = registration ]; then
    local iat reg="$url/realms/$realm/clients-registrations/default"
    if [ -s "$kd/registration-token" ]; then
      code=$(kc_call PUT "$reg/$cid" "$(cat "$kd/registration-token")" "$kd/request.json")
      [ "$code" = 200 ] || kc_fail "updating client $cid" "$code"
      # Keycloak rotates the registration token on every update: keep the new one, or the client can no longer be changed or deleted.
      # (Without rotation the response has none and the old token stays valid.)
      if jq -e '.registrationAccessToken // empty' "$kd/response.json" >/dev/null 2>&1; then
        jq -er .registrationAccessToken "$kd/response.json" | tr -d '\n' > "$kd/registration-token.new"
        mv "$kd/registration-token.new" "$kd/registration-token"
      fi
      say "updated Keycloak client $cid"
    else
      if [ -n "${KEYCLOAK_INITIAL_ACCESS_TOKEN:-}" ]; then iat=$KEYCLOAK_INITIAL_ACCESS_TOKEN; else iat=$(kc_secret_from "$KEYCLOAK_INITIAL_ACCESS_TOKEN_FILE"); fi
      code=$(kc_call POST "$reg" "$iat" "$kd/request.json")
      case "$code" in
        201) ;;
        409) die "client $cid already exists in realm $realm and this install holds no registration token: delete it in Keycloak or set KEYCLOAK_CLIENT_ID to a new name";;
        *) kc_fail "registering client $cid" "$code";;
      esac
      jq -er .registrationAccessToken "$kd/response.json" | tr -d '\n' > "$kd/registration-token"
      jq -er .secret "$kd/response.json" | tr -d '\n' > "$kd/client-secret"
      say "registered Keycloak client $cid"
    fi
  else
    local tok adm="$url/admin/realms/$realm/clients"
    tok=$(kc_service_token "$url" "$realm")
    code=$(kc_call GET "$adm?clientId=$cid" "$tok"); [ "$code" = 200 ] || kc_fail "looking up client $cid" "$code"
    uuid=$(jq -r --arg c "$cid" '[.[]|select(.clientId==$c)][0].id // empty' "$kd/response.json")
    if [ -n "$uuid" ]; then
      [ "${OCE_NEW_KEYCLOAK_ONLY:-}" != yes ] || die "Keycloak client $cid already exists; refusing to overwrite it"
      jq --arg id "$uuid" '. + {id:$id}' "$kd/request.json" > "$kd/request.upd.json"
      code=$(kc_call PUT "$adm/$uuid" "$tok" "$kd/request.upd.json"); rm -f "$kd/request.upd.json"
      [ "$code" = 204 ] || kc_fail "updating client $cid" "$code"
      say "updated Keycloak client $cid"
    else
      code=$(kc_call POST "$adm" "$tok" "$kd/request.json"); [ "$code" = 201 ] || kc_fail "creating client $cid" "$code"
      code=$(kc_call GET "$adm?clientId=$cid" "$tok"); [ "$code" = 200 ] || kc_fail "looking up client $cid" "$code"
      uuid=$(jq -er --arg c "$cid" '[.[]|select(.clientId==$c)][0].id' "$kd/response.json")
      say "created Keycloak client $cid"
    fi
    code=$(kc_call GET "$adm/$uuid/client-secret" "$tok"); [ "$code" = 200 ] || kc_fail "reading the secret of $cid" "$code"
    jq -er .value "$kd/response.json" | tr -d '\n' > "$kd/client-secret"
  fi
  [ -s "$kd/client-secret" ] || die "Keycloak returned no secret for $cid"
  printf '%s' "$cid" > "$kd/client-id"
  rm -f "$kd/response.json" "$kd/request.json"
  jq -n --arg mode "$mode" --arg url "$url" --arg realm "$realm" --arg cid "$cid" --arg uuid "$uuid" '{mode:$mode,url:$url,realm:$realm,clientId:$cid,uuid:$uuid}' > "$kd/client.json"
  local iss="$url/realms/$realm"
  jq -n --arg iss "$iss" --arg cid "$cid" --arg host "$host" --arg redirect "$redirect" '{
      issuer:$iss, authorizationUrl:($iss+"/protocol/openid-connect/auth"), tokenUrl:($iss+"/protocol/openid-connect/token"),
      jwksUrl:($iss+"/protocol/openid-connect/certs"), clientId:$cid, consoleHost:$host, redirectUri:$redirect,
      secretName:"occ-oidc-login", clientIdKey:"client-id", clientSecretKey:"client-secret"}' > "$kd/oidc.json"
  if k get ns "$NS" >/dev/null 2>&1; then
    k -n "$NS" create secret generic occ-oidc-login --from-file=client-id="$kd/client-id" \
      --from-file=client-secret="$kd/client-secret" --dry-run=client -o yaml | k apply -f - >/dev/null
    say "secret occ-oidc-login written to $NS"
  else
    say "namespace $NS does not exist yet: run the postgres stage, then this one again to create the Secret"
  fi
  say "client $cid: redirect $redirect (settings for OCE in $kd/oidc.json; secret in $kd/client-secret)"
}

uninstall_keycloak() {
  local kd="$RUN_DIR/keycloak" st="$RUN_DIR/keycloak/client.json" mode url realm cid uuid code tok
  [ -s "$st" ] || { say "no Keycloak client recorded for $RELEASE"; return 0; }
  mode=$(jq -r .mode "$st"); url=$(jq -r .url "$st"); realm=$(jq -r .realm "$st"); cid=$(jq -r .clientId "$st"); uuid=$(jq -r .uuid "$st")
  say "deleting Keycloak client $cid (realm $realm)"
  if [ "$mode" = registration ]; then
    code=$(kc_call DELETE "$url/realms/$realm/clients-registrations/default/$cid" "$(cat "$kd/registration-token")")
  else
    tok=$(kc_service_token "$url" "$realm")
    code=$(kc_call DELETE "$url/admin/realms/$realm/clients/$uuid" "$tok")
  fi
  case "$code" in
    204|404) ;;
    *) die "could not delete client $cid (HTTP $code); nothing else was removed. Fix access and retry, or delete it by hand and remove $kd" ;;
  esac
  k -n "$NS" delete secret occ-oidc-login --ignore-not-found >/dev/null 2>&1 || true
  rm -rf "$kd"
}

# ---- agent: provision a Codex Agent (EnMaaS gpt model) and ask it one question ---------------
# OCE's own deployment_network helper renders pod-to-pod policies for a gateway in the SAME cluster.
# Here the gateway is on hyp1, so this stage replaces it with policies on oce-test only (see plan.md).
local_deployment_network() {
  local suffix gw
  suffix=$(printf '%s' "$agent" | openssl dgst -sha256 -r | cut -c1-12) || return 1
  case "$suffix" in *[!0-9a-f]*|'') die "cannot hash agent ID";; esac
  [ "${#suffix}" = 12 ] || die "cannot hash agent ID"
  gw=gateway-$suffix
  say "local network policies for agent $agent (tenant namespace $TENANT_NAMESPACE)"
  # DNS for every pod in the tenant namespace (OpenShift DNS lives in openshift-dns, port 5353).
  k -n "$TENANT_NAMESPACE" apply -f - <<YAML >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: oce-dns-openshift}
spec:
  podSelector: {}
  policyTypes: [Egress]
  egress:
  - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: openshift-dns}}}]
    ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}, {protocol: UDP, port: 5353}, {protocol: TCP, port: 5353}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: oce-gateway-external-443-$suffix}
spec:
  podSelector: {matchLabels: {openclaw.dev/agent: "$agent"}}
  policyTypes: [Egress]
  egress:
  - to: [{ipBlock: {cidr: 0.0.0.0/0, except: [10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16]}}]
    ports: [{protocol: TCP, port: 443}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: oce-gateway-from-proxy-$suffix}
spec:
  podSelector: {matchLabels: {openclaw.dev/agent: "$agent"}}
  policyTypes: [Ingress]
  ingress:
  - from: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: envoy-gateway-system}}, podSelector: {matchLabels: {app.kubernetes.io/component: proxy}}}]
    ports: [{protocol: TCP, port: 8080}]
YAML
  # Envoy proxy -> this Agent's gateway Service (service IP and pods).
  local sip sel
  sip=$(k -n "$TENANT_NAMESPACE" get svc "$gw" -o jsonpath='{.spec.clusterIP}')
  sel=$(k -n "$TENANT_NAMESPACE" get svc "$gw" -o json | jq -c '.spec.selector')
  k -n envoy-gateway-system apply -f - <<YAML >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: oce-proxy-to-$suffix, labels: {oce-test-install: "$OCE_PREFIX"}}
spec:
  podSelector: {matchLabels: {app.kubernetes.io/component: proxy, gateway.envoyproxy.io/owning-gateway-name: oce-agent-gateways, gateway.envoyproxy.io/owning-gateway-namespace: $NS}}
  policyTypes: [Egress]
  egress:
  - to: [{ipBlock: {cidr: $sip/32}}]
    ports: [{protocol: TCP, port: 8080}]
  - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: $TENANT_NAMESPACE}}, podSelector: {matchLabels: $sel}}]
    ports: [{protocol: TCP, port: 8080}]
YAML
}

stage_agent() {
  # Only fixed phase names are persisted; never write request bodies or messages.
  agent_phase() {
    printf '%s\n' "$1" > "$RUN_DIR/agent-diagnostic-phase"
    rm -f "$RUN_DIR/agent-helper-failure.json"
  }
  rm -f "$RUN_DIR/agent-diagnostic-phase" "$RUN_DIR/agent-helper-failure.json" \
    "$RUN_DIR/agent-provision-status.json" "$RUN_DIR/failed-deployment.json" "$RUN_DIR/agent-result.json"
  agent_phase preflight
  preflight
  [ -s "$RUN_DIR/model-source.json" ] || die "run the model stage first"
  : "${AGENT_NAME:=codex-test}"; : "${AGENT_MODEL:=gpt-6-luna}"
  agent_phase operator_session
  operator_session
  agent_phase namespace
  local namespace modelSource request_id work status revision network_revision=""
  namespace=$(request GET /namespaces | jq -er '[.data[]|select(.name=="default")]|first.id')
  printf '%s\n' "$namespace" > "$RUN_DIR/agent-namespace-id"
  export namespace base="/namespaces/$namespace" TENANT_NAMESPACE
  TENANT_NAMESPACE=$(k get ns -l "openclaw.dev/namespace=$namespace" -o json | jq -er '.items|select(length==1)|first.metadata.name')
  modelSource=$(jq -er .data.id "$RUN_DIR/model-source.json")
  # Our own network step instead of OCE's cross-cluster helper (it needs an OpenShell namespace here).
  deployment_network() { local_deployment_network; }
  deployment_preflight() { return 0; }
  # Time each part of this step, for the report (run/agent-parts.tsv: part, seconds).
  local parts="$RUN_DIR/run/agent-parts.tsv" t0 deploy_s=0 t1
  mkdir -p "$RUN_DIR/run"; : > "$parts"; t0=$(date +%s)
  agent_phase provision_request
  if [ ! -e "$RUN_DIR/agent-provision-request.json" ]; then
    request_id=req_$(python3 -c 'import uuid; print(uuid.uuid4())')
    if [ "${AGENT_HARNESS:-openclaw}" = openclaw ]; then
      cat > "$RUN_DIR/openclaw-configuration.jq" <<'JQ'
# Dedicated OpenClaw worker; EnMaaS is a custom OpenAI-compatible provider.
{
  kind: "agent",
  values: {
    gateway: {mode: "local", bind: "lan",
      auth: {password: {source: "env", provider: "default", id: "OPENCLAW_GATEWAY_PASSWORD"}}},
    agents: {defaults: {model: ("openai/" + $model),
      models: {("openai/" + $model): {agentRuntime: {id: "openclaw"}}}}},
    models: {providers: {openai: {baseUrl: $model_base,
      api: "openai-responses", models: [{id: $model, name: $model, contextWindow: 128000, maxTokens: 8192, cost: {input: 0, output: 0, cacheRead: 0, cacheWrite: 0}}]}}},
    browser: {enabled: false},
    tools: {elevated: {enabled: false}}
  }
}
JQ
      cfg="$RUN_DIR/openclaw-configuration.jq"
    else
      cfg="$RUN_DIR/codex-configuration.jq"
    fi
    local model_host model_base
    model_host=$(model_provider_host) || die "invalid inference endpoint"
    model_base="https://$model_host/v1"
    jq -n --arg model "$AGENT_MODEL" --arg model_base "$model_base" -f "$cfg" |
      jq --arg request "$request_id" --arg source "$modelSource" --arg name "$AGENT_NAME" \
        '{requestId:$request,name:$name,configuration:.,executionMode:"dedicated",
          gatewayManagedMode:true,nativeAdmin:true,harnessAuth:{method:"credential_source",sourceId:$source}}' \
        > "$RUN_DIR/agent-provision-request.json"
  fi
  if [ ! -s "$RUN_DIR/agent-provision.json" ]; then
    request POST "$base/agents/provision" --data-binary @- < "$RUN_DIR/agent-provision-request.json" > "$RUN_DIR/agent-provision.tmp"
    jq -e '.data.provisioning.workId | strings | length>0' "$RUN_DIR/agent-provision.tmp" >/dev/null
    mv "$RUN_DIR/agent-provision.tmp" "$RUN_DIR/agent-provision.json"
  fi
  work=$(jq -er '.data.provisioning.workId' "$RUN_DIR/agent-provision.json")
  printf 'provision request\t%s\n' "$(( $(date +%s) - t0 ))" >> "$parts"; t0=$(date +%s)
  local attempt
  agent_phase provision_status
  for attempt in $(seq 1 120); do
    request GET "$base/agents/provision/$work" > "$RUN_DIR/agent-provision-status.json"
    status=$(jq -er '.data.status' "$RUN_DIR/agent-provision-status.json")
    [ "$status" != failed ] || die "provisioning failed; see structured agent diagnostics"
    agent=$(jq -r '.data.agentId // empty' "$RUN_DIR/agent-provision-status.json")
    revision=$(jq -r '.data.revisionId // empty' "$RUN_DIR/agent-provision-status.json")
    if [ -n "$agent" ] && [ -n "$revision" ] && [ "$network_revision" != "$revision" ]; then
      export agent
      t1=$(date +%s)
      agent_phase deployment
      wait_deployment "$revision"
      agent_phase provision_status
      deploy_s=$(( deploy_s + $(date +%s) - t1 ))
      network_revision=$revision
    fi
    [ "$status" = succeeded ] && [ -n "$network_revision" ] && break
    sleep 3
  done
  printf 'provisioning status checks\t%s\n' "$(( $(date +%s) - t0 - deploy_s ))" >> "$parts"
  printf 'deployment ready and network\t%s\n' "$deploy_s" >> "$parts"
  printf '%s\n' "$agent" > "$RUN_DIR/agent-id"
  say "agent $agent deployed; asking it one question"
  printf '%s\n' 'Reply with OCE_READY.' > "$RUN_DIR/agent-prompt"
  export OCC_TEST=1
  t0=$(date +%s)
  agent_phase turn
  turn "$RUN_DIR/agent-prompt" > "$RUN_DIR/agent-result.json"
  agent_phase verify_reply
  printf 'first answer (EnMaaS)\t%s\n' "$(( $(date +%s) - t0 ))" >> "$parts"
  jq -e '.outcome.status=="ok" and (.outcome.terminalReply.text|contains("OCE_READY"))' "$RUN_DIR/agent-result.json" >/dev/null &&
    say "agent answered OCE_READY" || die "agent did not answer OCE_READY; see structured agent diagnostics"
  rm -f "$RUN_DIR/agent-diagnostic-phase" "$RUN_DIR/agent-helper-failure.json"
}

# ---- post-sandbox: the runner's state after a sandbox install ---------------------------------
# The runner finishes what the sandbox must not do (credential source, Agent) with its own token and its
# own $RUN_DIR, which holds the images stage output (same pinned revision). It needs only the API owner
# key the sandbox's installation generated; it reads that from the bootstrap Secret with the runner's
# token. Nothing else from the sandbox is trusted: no values, no installation file, no Helm upgrade.
stage_post_sandbox() {
  preflight
  sandbox && die "post-sandbox runs with the runner's token, not in sandbox mode"
  [ -s "$RUN_DIR/versions.json" ] || die "run the images stage first"
  local d="$RUN_DIR/installation-credentials/post-sandbox" key
  mkdir -p -m 700 "$d"
  key=$(k -n "$NS" get secret occ-bootstrap-credentials -o json | jq -er '.data["admin-service-key"] | @base64d') ||
    die "the sandbox installation left no bootstrap service key"
  jq -nc --arg key "$key" '{data:{key:$key}}' > "$d/bootstrap-client-key.json"
  printf '%s/\n' "$d" > "$RUN_DIR/credentials-dir"
  # operator_session reads these only to export console settings; no stage run here upgrades Helm.
  [ -s "$RUN_DIR/values.json" ] || printf '%s\n' '{"auth":{"baseUrl":"https://post-sandbox.invalid"},"agentNativeAdmin":{"domain":"post-sandbox.invalid"}}' > "$RUN_DIR/values.json"
  [ -s "$RUN_DIR/installation.json" ] || printf '{}\n' > "$RUN_DIR/installation.json"
  say "runner state ready for the credential source and the Agent"
}

# ---- chat: ask the deployed Agent one question ------------------------------------------
stage_chat() {
  preflight
  operator_session
  export namespace agent
  namespace=$(request GET /namespaces | jq -er '[.data[]|select(.name=="default")]|first.id')
  agent=$(cat "$RUN_DIR/agent-id" 2>/dev/null || jq -er '.data.agentId' "$RUN_DIR/agent-provision-status.json")
  local expected=${OCE_VERIFY_TOKEN:-OCE_READY}
  if [ -n "${OCE_VERIFY_TOKEN:-}" ]; then
    [[ "$OCE_VERIFY_TOKEN" =~ ^OCE_READY_[0-9a-f]{48}$ ]] || die "invalid challenge"
    [ "$namespace" = "$(cat "$RUN_DIR/agent-namespace-id")" ] || die "agent namespace changed"
  fi
  printf 'Reply with exactly this token: %s\n' "$expected" > "$RUN_DIR/agent-prompt"
  export OCC_TEST=1
  turn "$RUN_DIR/agent-prompt" > "$RUN_DIR/agent-result.json"
  jq -e --arg expected "$expected" '.outcome.status=="ok" and (.outcome.terminalReply.text|contains($expected))' "$RUN_DIR/agent-result.json" >/dev/null &&
    say "agent answered the challenge" || die "agent did not answer the challenge; see structured agent diagnostics"
}

# ---- route (public callback host via OpenShift Route) --------------------------
stage_route() {
  preflight
  [ -n "$OCE_CALLBACK_HOST" ] || die "set OCE_CALLBACK_HOST (under the cluster ingress subdomain)"
  local sub; sub=$(k get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
  case "$OCE_CALLBACK_HOST" in *".$sub") ;; *) die "host must end in .$sub so the IBM wildcard certificate covers it";; esac
  local svc; svc=$(k -n envoy-gateway-system get svc -l gateway.envoyproxy.io/owning-gateway-name=oce-agent-gateways -o name | head -1)
  [ -n "$svc" ] || die "no Envoy service for oce-agent-gateways yet"
  local ca; ca=$(k -n "$NS" get secret -o json | jq -r '[.items[]|select(.metadata.name|test("gateway.*(ca|tls)"))|.metadata.name]|join(",")')
  say "UNVERIFIED: re-encrypt Route to ${svc#service/}; private-listener CA secrets seen in $NS: ${ca:-none}"
  k -n envoy-gateway-system create route reencrypt oce-callback --service="${svc#service/}" \
    --hostname="$OCE_CALLBACK_HOST" --port=443 --dest-ca-cert="${DEST_CA_FILE:?Set DEST_CA_FILE to the private listener CA PEM}" \
    --dry-run=client -o yaml | k apply -f -
}

# ---- uninstall (parts, so the script can be run again) -------------------------
# uninstall oce       the Helm release, OCE secrets, PVC, namespace content, Route, SCC bindings
# uninstall postgres  the database namespace (data is lost), generated DB secrets, OCE DB secrets
# uninstall all       both, plus namespaces, node labels and the whole $RUN_DIR (keeps nothing)
# Needs CONFIRM=yes. Only touches oce-test. Never touches hyp1 or the gateway.
uninstall_oce() {
  say "removing OCE ($RELEASE) from $NS"
  local t
  # Tenant namespaces (agent gateways) that belong to this install: their RoleBinding names this OCE namespace.
  for t in $(k get ns -l openclaw.dev/namespace -o jsonpath='{.items[*].metadata.name}'); do
    if k -n "$t" get rolebinding oce-api-secrets -o json 2>/dev/null | jq -e --arg ns "$NS" '.subjects[0].namespace==$ns' >/dev/null; then
      say "deleting tenant namespace $t"; k delete namespace "$t" --wait=false >/dev/null || true
    fi
  done
  helm --kubeconfig "$KUBECONFIG" -n "$NS" uninstall "$RELEASE" --wait 2>/dev/null || say "no Helm release $RELEASE"
  k -n envoy-gateway-system delete route "$RELEASE-callback" --ignore-not-found >/dev/null 2>&1 || true
  k -n envoy-gateway-system delete networkpolicy "$RELEASE-callback-from-router" --ignore-not-found >/dev/null 2>&1 || true
  k -n envoy-gateway-system delete networkpolicy -l "oce-test-install=$OCE_PREFIX" --ignore-not-found >/dev/null
  k -n "$NS" delete route oce-console --ignore-not-found >/dev/null 2>&1 || true
  k -n "$NS" delete route -l oce-agent-ui=true --ignore-not-found >/dev/null 2>&1 || true
  for t in rolebinding secret pvc networkpolicy job pod; do
    k -n "$NS" delete $t --all --ignore-not-found >/dev/null 2>&1 || true
  done
  rm -rf "$RUN_DIR/install-receipt" "$RUN_DIR/credentials-dir" "$RUN_DIR/agent-"*.json "$RUN_DIR/agent-id"
}
uninstall_postgres() {
  say "removing Postgres ($DB_NS) and the generated database credentials"
  k delete namespace "$DB_NS" --ignore-not-found --wait=true >/dev/null
  k -n "$NS" delete secret occ-database occ-database-ca --ignore-not-found >/dev/null 2>&1 || true
  rm -rf "$RUN_DIR/secrets/"* "$RUN_DIR/database-ready"
}
stage_uninstall() {
  preflight
  [ "${CONFIRM:-}" = "yes" ] || die "set CONFIRM=yes to uninstall"
  case "${1:-}" in
    oce) uninstall_oce ;;
    keycloak) uninstall_keycloak ;;
    postgres) uninstall_postgres ;;
    bridge) k delete namespace "$BRIDGE_NS" --ignore-not-found --wait=true >/dev/null ;;
    all)
      uninstall_keycloak   # first: if Keycloak cannot be reached, nothing else is removed
      uninstall_oce; uninstall_postgres
      k delete namespace "$BRIDGE_NS" --ignore-not-found --wait=true >/dev/null
      k delete namespace "$NS" --ignore-not-found --wait=true >/dev/null
      for t in $(k get ns -o json | jq -r --arg r "$RELEASE" --arg n "$NS" '.items[]|select((.metadata.name|startswith("oce-installation-secrets-")) and .metadata.annotations["meta.helm.sh/release-name"]==$r and .metadata.annotations["meta.helm.sh/release-namespace"]==$n)|.metadata.name'); do
        k delete namespace "$t" --ignore-not-found --wait=false >/dev/null
      done
      # Shared pieces go only with the last install.
      if [ "${OCE_SAFE_CLEANUP:-}" != yes ] && [ "$(helm --kubeconfig "$KUBECONFIG" list -A -q 2>/dev/null | wc -l | tr -d ' ')" = 0 ]; then
        k -n envoy-gateway-system delete networkpolicy oce-dns-openshift --ignore-not-found >/dev/null 2>&1 || true
        for rb in $(k -n envoy-gateway-system get rolebinding -o name 2>/dev/null | grep 'nonroot-v2-' || true); do
          k -n envoy-gateway-system delete "$rb" --ignore-not-found >/dev/null
        done
        for n in $(k get nodes -o name); do k label "$n" oce-role- >/dev/null 2>&1 || true; done
      fi
      rm -rf "$RUN_DIR" ;;
    *) die "usage: CONFIRM=yes $0 uninstall oce|postgres|keycloak|bridge|all" ;;
  esac
}

# ---- oidc: switch on single sign-on for the console (after install and console) ------------
# Uses the client from the keycloak stage. OCE needs the user ID of its local recovery administrator
# (the install's password administrator), so this can only run after install: it signs in with the
# bootstrap admin password, reads the user ID, then upgrades the release with auth.oidc enabled.
# The API Deployment uses the Recreate strategy, so no old Pod is connected during activation.
# People still need an OCE account tied to their Keycloak subject (attach it, or set auth.oidc.enrollment);
# this stage does not do that. It stops once the console offers SSO and Keycloak accepts the client.
stage_oidc() {
  preflight
  [ -s "$RUN_DIR/keycloak/oidc.json" ] || die "run the keycloak stage first"
  [ -s "$RUN_DIR/console.json" ] || die "run the console stage first (OIDC needs the public HTTPS console origin)"
  [ -e "$RUN_DIR/install-receipt" ] || die "install OCE first"
  operator_session
  local host cred jar uid code oidc="$RUN_DIR/keycloak/oidc.json"
  host=$(jq -er .host "$RUN_DIR/console.json")
  [ "$host" = "$(jq -er .consoleHost "$oidc")" ] || die "the console host differs from the Keycloak client's redirect host; rerun the keycloak stage"
  cred=$(cat "$RUN_DIR/credentials-dir")
  jar=$(mktemp "$RUN_DIR/session.XXXXXX")
  # The password goes through jq's file reader, never onto a command line.
  code=$(jq -n --arg e "$ADMIN_EMAIL" --rawfile p "${cred}initial-admin-password" '{email:$e,password:($p|sub("\n$";""))}' |
    curl -sS -m 30 -c "$jar" -H 'Content-Type: application/json' --data-binary @- -o /dev/null -w '%{http_code}' "https://$host/api/auth/sign-in/email") || true
  [ "$code" = 200 ] || { rm -f "$jar"; die "password sign-in as $ADMIN_EMAIL failed (HTTP $code)"; }
  uid=$(curl -sS -m 30 -b "$jar" "https://$host/api/auth/session" | jq -er '.data.user.id') || { rm -f "$jar"; die "no user ID in the session"; }
  curl -sS -m 30 -b "$jar" -H "Origin: https://$host" -X POST -o /dev/null "https://$host/api/auth/sign-out" || true
  rm -f "$jar"
  say "recovery administrator user ID: $uid"
  jq --arg uid "$uid" --slurpfile o "$oidc" '
      .auth.recoveryUserId = $uid
      | .auth.oidc = ($o[0] | {enabled:true, issuer, authorizationUrl, tokenUrl, jwksUrl, secretName, clientIdKey, clientSecretKey}
                      + {tokenAuth:"client_secret_post", displayName:"Red Hat SSO"})' \
    "$VALUES_FILE" > "$RUN_DIR/values.oidc.json"
  cp "$RUN_DIR/values.oidc.json" "$VALUES_FILE"; rm "$RUN_DIR/values.oidc.json"
  upgrade_installation
  k -n "$NS" rollout status deploy/openclaw-enterprise-api --timeout=5m
  # Checks: the console lists the provider, and Keycloak accepts the client and the redirect URI.
  local providers; providers=$(curl -sS -m 30 "https://$host/api/auth/providers") || die "cannot read https://$host/api/auth/providers"
  printf '%s' "$providers" | jq -e '.oidc==true or .data.oidc==true' >/dev/null || { printf '%s\n' "$providers" | head -c 600 >&2; die "the console does not offer OIDC sign-in"; }
  say "console offers single sign-on: $(printf '%s' "$providers" | jq -c 'del(..|.secret?)' | head -c 300)"
}

# ---- oidc-attach: tie a Keycloak identity to the OCE admin account -----------------------------
#   ./install-oce.sh oidc-attach <subject>
# After `oidc`, a person who signs in through SSO is refused (EXTERNAL_IDENTITY_REJECTED) until their
# Keycloak subject is attached to an OCE account. The subject is in the audit row of the refused
# attempt: ./install-oce.sh oidc-denied. This attaches it to the admin account of this install.
oce_admin_jar() { # oce_admin_jar HOST -> prints "<cookie-jar path> <admin user id>" (the caller removes the jar)
  local host=$1 cred jar code uid
  cred=$(cat "$RUN_DIR/credentials-dir"); jar=$(mktemp "$RUN_DIR/session.XXXXXX")
  code=$(jq -n --arg e "$ADMIN_EMAIL" --rawfile p "${cred}initial-admin-password" '{email:$e,password:($p|sub("\n$";""))}' |
    curl -sS -m 30 -c "$jar" -H 'Content-Type: application/json' --data-binary @- -o /dev/null -w '%{http_code}' "https://$host/api/auth/sign-in/email") || true
  [ "$code" = 200 ] || { rm -f "$jar"; die "password sign-in as $ADMIN_EMAIL failed (HTTP $code)"; }
  uid=$(curl -sS -m 30 -b "$jar" "https://$host/api/auth/session" | jq -er '.data.user.id') || { rm -f "$jar"; die "no user ID in the session"; }
  printf '%s %s\n' "$jar" "$uid"
}
# Tie a Keycloak subject to an OCE account (reads the account version first, as OCE's guide says).
oce_attach_identity() { # oce_attach_identity HOST JAR USER_ID SUBJECT
  local host=$1 jar=$2 uid=$3 subject=$4 acct before body code
  case "$subject" in ''|*[!A-Za-z0-9._@:-]*) die "the subject is empty or has unexpected characters";; esac
  acct="https://$host/api/auth/accounts/$uid"
  before=$(curl -sS -m 30 -b "$jar" -H "Origin: https://$host" "$acct") || die "cannot read the account $uid"
  body=$(jq -e --arg s "$subject" '{subject:$s, expectedVersion:.data.version}' <<<"$before") || die "unexpected account response for $uid"
  code=$(printf '%s' "$body" | curl -sS -m 30 -b "$jar" -H "Origin: https://$host" -H 'Content-Type: application/json' --data-binary @- \
    -o "$RUN_DIR/attach-response.json" -w '%{http_code}' "$acct/providers/oidc") || true
  [ "$code" = 200 ] || [ "$code" = 201 ] || die "attach failed: HTTP $code $(jq -c '.error // .' "$RUN_DIR/attach-response.json" 2>/dev/null | head -c 300)"
  rm -f "$RUN_DIR/attach-response.json"
}
stage_oidc_attach() {
  preflight
  local subject=${1:-} user=${2:-} host jar uid
  [ -n "$subject" ] || die "usage: $0 oidc-attach <keycloak subject> [OCE user id; default: the admin account]"
  [ -s "$RUN_DIR/console.json" ] || die "run the console stage first"
  host=$(jq -er .host "$RUN_DIR/console.json")
  read -r jar uid < <(oce_admin_jar "$host")
  oce_attach_identity "$host" "$jar" "${user:-$uid}" "$subject" || { rm -f "$jar"; exit 1; }
  rm -f "$jar"
  say "identity $subject attached to ${user:-$ADMIN_EMAIL}; sign in again through Red Hat SSO"
}
# oidc-add EMAIL...: pre-authorize people. For each: find the Keycloak subject by email (keycloak.sh user),
# create the OCE account (a random password nobody uses; people sign in through SSO), attach the subject.
# Needs KEYCLOAK_URL, KEYCLOAK_REALM and the service account (view-users). An existing account is reported, not changed.
stage_oidc_add() {
  preflight
  local kc host jar uid email sub pw code created failed="" n=0
  [ "$#" -gt 0 ] || die "usage: $0 oidc-add <email>..."
  kc="$(cd "$(dirname "$0")" && pwd)/keycloak.sh"; [ -x "$kc" ] || die "keycloak.sh must sit next to this script"
  [ -s "$RUN_DIR/console.json" ] || die "run the console stage first"
  host=$(jq -er .host "$RUN_DIR/console.json")
  read -r jar uid < <(oce_admin_jar "$host")
  for email in "$@"; do
    if ! sub=$("$kc" user "$email" --id 2>/dev/null) || [ -z "$sub" ]; then
      say "$email: no such user in Keycloak (they have never signed in there); skipped"; failed="$failed $email"; continue
    fi
    pw=$(openssl rand -base64 24)
    code=$(PW=$pw jq -n --arg e "$email" '{email:$e,password:env.PW}' |
      curl -sS -m 30 -b "$jar" -H "Origin: https://$host" -H 'Content-Type: application/json' --data-binary @- \
        -o "$RUN_DIR/account-response.json" -w '%{http_code}' "https://$host/api/auth/accounts") || true
    if [ "$code" = 201 ] || [ "$code" = 200 ]; then
      created=$(jq -er '.data.id' "$RUN_DIR/account-response.json") || { failed="$failed $email"; continue; }
      if (oce_attach_identity "$host" "$jar" "$created" "$sub") 2>/dev/null; then say "$email: account $created created, identity attached"; n=$((n+1))
      else say "$email: account created but attaching failed"; failed="$failed $email"; fi
    else
      say "$email: could not create the account (HTTP $code; it may exist already: attach with oidc-attach $sub <user id>)"; failed="$failed $email"
    fi
    rm -f "$RUN_DIR/account-response.json"
  done
  rm -f "$jar"
  say "$n person(s) pre-authorized"
  [ -z "$failed" ] || die "not done for:$failed"
}
stage_oidc_users() { # the run step: OCE_SSO_USERS="a@x b@y"
  # shellcheck disable=SC2086
  stage_oidc_add ${OCE_SSO_USERS:?Set OCE_SSO_USERS (space-separated emails)}
}
# The recent refused SSO sign-ins of this install (subject, time, reason), from the database. Read-only.
stage_oidc_denied() {
  preflight
  local s="$RUN_DIR/secrets"
  [ -s "$s/database-ca.pem" ] || die "database CA missing in $s"
  cat > "$s/database-setup.sql" <<'SQL'
\connect openclaw_oce
SELECT occurred_at, outcome, details->'__occAuditMetadata'->>'reasonCode' AS reason, details->>'subject' AS subject FROM occ.audit_events WHERE action='authentication.login' AND details->>'provider'='oidc' AND occurred_at > now() - interval '24 hours' ORDER BY occurred_at DESC LIMIT 10;
SQL
  database_setup_job "$s" || return 1
  rm -f "$s/database-setup.sql"
  cat "$s/database-setup.log"
}

# ---- credentials: how to sign in to this install ---------------------------------------------
#   ./install-oce.sh credentials           console URL, admin email, where the password file is
#   ./install-oce.sh credentials --copy    also put the admin password on the clipboard (macOS), without printing it
#   ./install-oce.sh credentials --show    print the admin password (use only on a private terminal)
# This is the local admin (password sign-in). People pre-authorized with oidc-add sign in through SSO instead.
stage_credentials() {
  local mode=${1:-} host cred pwfile
  [ -s "$RUN_DIR/credentials-dir" ] || die "no credentials recorded for prefix $OCE_PREFIX (not installed yet?)"
  cred=$(cat "$RUN_DIR/credentials-dir"); pwfile="${cred}initial-admin-password"
  [ -s "$pwfile" ] || die "no admin password file in $cred"
  host=$([ -s "$RUN_DIR/console.json" ] && jq -r .host "$RUN_DIR/console.json" || true)
  printf 'install:        %s (namespace %s)\n' "$OCE_PREFIX" "$NS"
  if [ -n "$host" ]; then printf 'console:        https://%s\n' "$host"; else printf 'console:        not published (run the console stage)\n'; fi
  printf 'admin email:    %s\n' "$ADMIN_EMAIL"
  printf 'password file:  %s\n' "$pwfile"
  if [ -s "$RUN_DIR/keycloak/oidc.json" ]; then
    printf 'SSO:            Red Hat SSO (client %s); pre-authorized people sign in with it\n' "$(jq -r .clientId "$RUN_DIR/keycloak/oidc.json")"
  fi
  case "$mode" in
    --show) printf 'admin password: %s\n' "$(head -1 "$pwfile" | tr -d '\r\n')" ;;
    --copy) command -v pbcopy >/dev/null || die "pbcopy not found (macOS only); use --show"
            head -1 "$pwfile" | tr -d '\r\n' | pbcopy; printf 'admin password: copied to the clipboard\n' ;;
    '')     printf 'admin password: not shown (use --copy or --show)\n' ;;
    *)      die "usage: $0 credentials [--copy|--show]" ;;
  esac
}

# ---- agent-routes: one public Route per Agent UI host ------------------------------------------
# OCE derives agent-<hash>.<agentNativeAdmin.domain> for each Agent and expects the operator to route it to the
# API Service. Reads each host from the console API as the admin, then creates the Route. Safe to rerun
# (also after creating more Agents in the console).
stage_agent_routes() {
  preflight
  [ -s "$RUN_DIR/console.json" ] || die "run the console stage first"
  operator_session
  local host jar uid ns agent ah n=0 sub
  host=$(jq -er .host "$RUN_DIR/console.json"); sub=$(k get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')
  read -r jar uid < <(oce_admin_jar "$host")
  for ns in $(request GET /namespaces | jq -r '.data[].id'); do
    for agent in $(request GET "/namespaces/$ns/agents" | jq -r '.data[].id'); do
      ah=$(curl -sS -m 30 -b "$jar" -H "Origin: https://$host" "https://$host/namespaces/$ns/agents/$agent/native-admin" | jq -r '.data.host // empty')
      if [ -z "$ah" ]; then say "agent $agent: no Agent UI host (native access not enabled for it); skipped"; continue; fi
      case "$ah" in *".$sub") ;; *) rm -f "$jar"; die "Agent host $ah is not under $sub: rerun the console stage so the Agent domain is $sub";; esac
      jq -n --arg host "$ah" --arg ns "$NS" --arg agent "$agent" '{
        apiVersion:"route.openshift.io/v1",kind:"Route",
        metadata:{name:("agent-ui-"+($host|split(".")[0]|ltrimstr("agent-")|.[0:16])),namespace:$ns,labels:{"oce-agent-ui":"true"},annotations:{"oce-agent":$agent}},
        spec:{host:$host,to:{kind:"Service",name:"openclaw-enterprise-api"},port:{targetPort:8080},
              tls:{termination:"edge",insecureEdgeTerminationPolicy:"Redirect"}}}' | k apply -f - >/dev/null
      say "Agent UI route: https://$ah/"; n=$((n+1))
    done
  done
  rm -f "$jar"
  say "$n Agent UI route(s)"
}

# ---- agent-status: can each Agent's browser UI be opened? (read-only) ---------------------------
stage_agent_status() {
  preflight
  [ -s "$RUN_DIR/console.json" ] || die "run the console stage first"
  operator_session
  local host jar uid ns agent
  host=$(jq -er .host "$RUN_DIR/console.json")
  read -r jar uid < <(oce_admin_jar "$host")
  for ns in $(request GET /namespaces | jq -r '.data[].id'); do
    for agent in $(request GET "/namespaces/$ns/agents" | jq -r '.data[].id'); do
      printf '%s %s ' "$ns" "$agent"
      curl -sS -m 30 -b "$jar" -H "Origin: https://$host" "https://$host/namespaces/$ns/agents/$agent/native-admin" |
        jq -c '.data|{status,reason,mode}'
    done
  done
  rm -f "$jar"
}

# ---- list / delete: the installs on this cluster --------------------------------------------------
stage_list() {
  preflight
  local root="$HOME/.local/state/oce" rel ns status updated host dir kc n=0 d p
  local work_list; work_list=$(mktemp)
  helm --kubeconfig "$KUBECONFIG" list -A -o json 2>/dev/null | jq -r '.[]|select(.chart|startswith("openclaw-enterprise"))|[.name,.namespace,.status,.updated[0:16]]|@tsv' |
    sort > "$work_list" || true
  printf '%-10s %-16s %-10s %-17s %-8s %s\n' PREFIX NAMESPACE STATUS UPDATED STATE CONSOLE
  while IFS="$(printf '\t')" read -r rel ns status updated; do
    host=$(k -n "$ns" get route oce-console -o jsonpath='{.spec.host}' 2>/dev/null || true)
    dir=$root/oce-test.$rel; [ "$rel" != oce ] || dir=$root/oce-test
    kc=""; [ ! -s "$dir/keycloak/client.json" ] || kc="  keycloak client: $(jq -r .clientId "$dir/keycloak/client.json")"
    printf '%-10s %-16s %-10s %-17s %-8s %s%s\n' "$rel" "$ns" "$status" "$updated" "$([ -d "$dir" ] && echo local || echo none)" "${host:+https://$host}" "$kc"
    n=$((n+1))
  done < "$work_list"
  # Leftovers: a local state directory with no Helm release.
  for d in "$root"/oce-test "$root"/oce-test.*; do
    [ -d "$d" ] || continue
    p=${d##*/oce-test}; p=${p#.}; p=${p:-oce}
    cut -f1 "$work_list" | grep -qx "$p" || printf '%-10s %-16s %-10s %-17s %-8s %s\n' "$p" "-" "no release" "-" local "(leftover state in $d)"
  done
  rm -f "$work_list"
  printf '==> %s install(s) on the cluster\n' "$n" >&2
}
stage_delete() {
  local prefix=${1:-}
  [ -n "$prefix" ] || die "usage: CONFIRM=yes $0 delete <prefix>   (see: $0 list)"
  case "$prefix" in [a-z]*) ;; *) die "bad prefix";; esac
  [ "${CONFIRM:-}" = yes ] || die "set CONFIRM=yes to delete the install '$prefix' (namespaces, database, Keycloak client, state)"
  exec env -u RUN_DIR -u NS -u DB_NS OCE_PREFIX="$prefix" CONFIRM=yes "$0" uninstall all
}

stage_status() {
  cat "$RUN_DIR/versions.json"
  k -n "$NS" get pods 2>/dev/null || true
}

# ---- run: the whole test, then a report -------------------------------------------------
# Steps run as separate processes of this script; each one is timed and logged under $RUN_DIR/run.
# FRESH=yes   uninstall this prefix first (a clean install is the point of a release test)
# KEEP=yes    leave the install and agent in place afterwards (default: leave them; DESTROY=yes removes)
STEPS_FILE=$RUN_DIR/run/steps.tsv
run_step() {
  local name=$1; shift
  local start end rc=0 log="$RUN_DIR/run/$name.log"
  start=$(date +%s)
  say "step: $name"
  CONFIRM=yes "$@" > "$log" 2>&1 || rc=$?
  end=$(date +%s)
  printf '%s\t%s\t%s\t%s\n' "$name" "$([ $rc = 0 ] && echo pass || echo FAIL)" "$((end-start))" "$log" >> "$STEPS_FILE"
  [ $rc = 0 ] || say "step $name FAILED (see $log)"
  return $rc
}

# A step counts as failed only if its latest row is FAIL (a resumed run retries it).
last_failed_steps() {
  awk -F'\t' '{st[$1]=$2; lg[$1]=$4} END{for(k in st) if(st[k]=="FAIL") print lg[k]}' "$STEPS_FILE"
}

stage_run() {
  preflight
  sandbox || : "${ENMAAS_API_KEY_FILE:?Set ENMAAS_API_KEY_FILE}"
  if sandbox && [ -n "${OCE_SSO_USERS:-}" ]; then
    die "sandbox mode does not support pre-authorizing SSO users yet"
  fi
  local self rc=0
  self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
  if [ "${FRESH:-}" = yes ] && [ -z "${FROM:-}" ] && [ -e "$RUN_DIR" ]; then
    CONFIRM=yes "$self" uninstall all >/dev/null 2>&1 || true
    mkdir -p "$RUN_DIR"; chmod 700 "$RUN_DIR"
  fi
  mkdir -p "$RUN_DIR/run" "$RUN_DIR/reports"
  # FROM=<step> resumes a run: earlier steps are skipped and the step table is kept.
  [ -n "${FROM:-}" ] || rm -f "$STEPS_FILE"
  : > "$RUN_DIR/run/started"
  local skipping=${FROM:+yes}
  # Agent names must be new on each run: the sandbox name derives from the agent.
  export AGENT_NAME=${AGENT_NAME:-oc-$(date +%m%d%H%M%S)}
  rm -f "$RUN_DIR"/agent-provision*.json "$RUN_DIR/agent-id" "$RUN_DIR/agent-result.json"
  local steps="images postgres callback-prepare render install worker tenant model callback bridge harness agent"
  [ -z "${KEYCLOAK_URL:-}" ] || steps=${steps/postgres/postgres keycloak}; [ -z "${KEYCLOAK_URL:-}" ] || steps=${steps/ callback bridge/ callback console bridge}; [ -z "${KEYCLOAK_URL:-}" ] || steps=${steps/ harness agent/ harness agent agent-routes}; [ -z "${KEYCLOAK_URL:-}" ] || steps="$steps oidc"; [ -z "${OCE_SSO_USERS:-}" ] || steps="$steps oidc-users"
  if sandbox; then
    # The Agent steps need the EnMaaS credential source, which only the runner may create (model-source).
    steps=" $steps "; steps=${steps/ agent-routes / }; steps=${steps/ agent / }
  fi
  for st in $steps; do
    [ "${skipping:-}" != yes ] || { [ "$st" = "$FROM" ] && skipping=no || continue; }
    run_step "$st" "$self" "$st" || { rc=1; break; }
  done
  sandbox || "$self" report || true
  if [ "${DESTROY:-}" = yes ]; then CONFIRM=yes "$self" uninstall all >/dev/null 2>&1 || true; fi
  return $rc
}

# ---- report: what was tested and what was found ---------------------------------------------
stage_report() {
  preflight
  mkdir -p "$RUN_DIR/reports"
  local out="$RUN_DIR/reports/report-$(date +%Y%m%d-%H%M%S).md" result=PASS
  [ -s "$RUN_DIR/versions.json" ] || die "nothing to report: no versions.json"
  [ ! -s "${STEPS_FILE:-/nonexistent}" ] || [ -z "$(last_failed_steps)" ] || result=FAIL
  local agent_ok=no answer="" harness="" sbx=""
  if [ -s "$RUN_DIR/agent-result.json" ] && jq -e '.outcome.status=="ok"' "$RUN_DIR/agent-result.json" >/dev/null 2>&1; then
    agent_ok=yes; answer=$(jq -r '.outcome.terminalReply.text // ""' "$RUN_DIR/agent-result.json" | head -c 300)
  fi
  [ "$agent_ok" = yes ] || result=FAIL
  local envoy_live ctrl_ready worker_ready
  envoy_live=$(k -n envoy-gateway-system get pods -o json 2>/dev/null | jq -r --arg ns "$NS" '[.items[]|select(.metadata.labels["gateway.envoyproxy.io/owning-gateway-namespace"]==$ns)|.spec.containers[]|select(.name=="envoy")|.image]|unique|join(", ")')
  ctrl_ready=$(k -n "$NS" get deploy openclaw-enterprise-api -o jsonpath='{.status.readyReplicas}' 2>/dev/null || true)
  worker_ready=$(k -n "$NS" get deploy openclaw-enterprise-worker -o jsonpath='{.status.readyReplicas}' 2>/dev/null || true)
  local callback_code="n/a"
  if [ -s "$RUN_DIR/callback.json" ]; then
    callback_code=$(curl -s -m 15 -o /dev/null -w '%{http_code} tls_verify=%{ssl_verify_result}' "https://$(jq -r .host "$RUN_DIR/callback.json")/" || echo unreachable)
  fi
  # Gateway side (read-only): version and the sandbox OCE created.
  local gw_version="unknown" gw_bundle="" hs_lock=""
  if [ "${OCE_SANDBOX_MODE:-}" != yes ] && [ -s "$SA_FILE" ]; then
    local tok ep scope_arg=""
    [ -z "$(jq -r '.credential.scope // empty' "$SA_FILE")" ] || scope_arg="scope=$(jq -r .credential.scope "$SA_FILE")"
    ep=$(jq -er '.backend[0].configuration.endpoint' "$RUN_DIR/installation.json" | sed -e 's#^https://##')
    tok=$(curl -s -m 20 -X POST "$(jq -r .credential.token_endpoint "$SA_FILE")" -d grant_type=client_credentials \
      -d client_id="$(jq -r .credential.client_id "$SA_FILE")" --data-urlencode client_secret="$(jq -r .credential.client_secret "$SA_FILE")" \
      -d audience="$(jq -r .credential.audience "$SA_FILE")" \
      ${scope_arg:+-d "$scope_arg"} | jq -r '.access_token // empty')
    if [ -n "$tok" ] && command -v grpcurl >/dev/null; then
      local ws; ws=$(k get ns -l openclaw.dev/namespace -o jsonpath='{.items[*].metadata.name}')
      for w in $ws; do
        grpcurl -H "authorization: Bearer $tok" -d "{\"workspace_scope\":{\"workspace\":\"$w\"}}" "$ep" openshell.v1.OpenShell/ListSandboxes 2>/dev/null |
          jq -r '.sandboxes[]?|"- `\(.metadata.name)` (workspace `'"$w"'`, agent `\(.metadata.annotations["openclaw.dev/agent-id"] // "?")`): \(.status.phase)"' >> "$RUN_DIR/run/sandboxes.txt" 2>/dev/null || true
      done
      sbx=$(sort -u "$RUN_DIR/run/sandboxes.txt" 2>/dev/null; rm -f "$RUN_DIR/run/sandboxes.txt")
    fi
  fi
  [ -z "${HYPERSHELL_REPO:-}" ] || [ ! -s "$HYPERSHELL_REPO/OPENSHELL_VERSION" ] || gw_version=$(grep -E '^OPENSHELL_TAG' "$HYPERSHELL_REPO/OPENSHELL_VERSION" | head -1)
  [ ! -s "${GITOPS_REPO:-/nonexistent}/versions/hypershell-release-lock.json" ] || hs_lock=$(jq -c . "$GITOPS_REPO/versions/hypershell-release-lock.json" | head -c 400)
  {
    echo "# OCE release test report"; echo
    echo "- Result: **$result**"
    echo "- Date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "- Install: prefix \`$OCE_PREFIX\`, namespace \`$NS\`, cluster \`$CLUSTER_NAME\`"; echo
    echo "## Versions under test"; echo
    echo "| Part | Value |"; echo "|------|-------|"
    jq -r '.oce|"| OCE image tag | `\(.channel)` |\n| OCE revision | `\(.revision)` |\n| OCE controller | `\(.controller)` |\n| OCE runtime | `\(.runtime)` |\n| OCE images built | \(.image_created) |"' "$RUN_DIR/versions.json"
    echo "| Envoy image requested | \`$(jq -r '.envoy // "OCE default"' "$RUN_DIR/versions.json")\` |"
    echo "| Envoy image running | \`${envoy_live:-none found}\` |"
    echo "| OpenShell pin (HyperShell) | \`${gw_version}\` |"
    [ -z "$hs_lock" ] || echo "| HyperShell release lock | \`$hs_lock\` |"
    echo; echo "## Steps"; echo
    echo "| Step | Result | Seconds |"; echo "|------|--------|---------|"
    if [ -s "${STEPS_FILE:-/nonexistent}" ]; then awk -F'\t' '{printf "| %s | %s | %s |\n",$1,$2,$3}' "$STEPS_FILE"; else echo "| (run steps by hand) | | |"; fi
    echo; echo "## Checks after install and the agent call"; echo
    echo "| Check | Result |"; echo "|-------|--------|"
    echo "| OCE API ready replicas | ${ctrl_ready:-0} |"
    echo "| OCE worker ready replicas | ${worker_ready:-0} |"
    echo "| Callback host from the internet | $callback_code |"
    echo "| Agent answered | $agent_ok |"
    [ -z "$answer" ] || echo "| Agent reply | \`$(printf '%s' "$answer" | tr '\n|' '  ')\` |"
    echo; echo "## Sandboxes on the gateway"; echo; echo "${sbx:-none listed}"; echo
    if [ -s "${STEPS_FILE:-/nonexistent}" ] && [ -n "$(last_failed_steps)" ]; then
      echo "## Failure detail"; echo
      last_failed_steps | while read -r lf; do
        echo "Last lines of \`$lf\`:"; echo '```'; tail -15 "$lf" | cut -c1-300; echo '```'
      done
    fi
    echo "## Known workarounds in use"; echo
    echo "- Gateway bridge on oce-test: OpenShell advertises sandbox URLs on :8080, HyperShell publishes only :443."
    echo "- Explicit sandbox filesystem paths: the gateway adds standard paths on the first policy update, which OCE reads as drift."
  } > "$out"
  say "report: $out ($result)"
  printf '%s\n' "$out" > "$RUN_DIR/reports/latest"
}

case "${1:-}" in
  run)      stage_run ;;
  report)   stage_report ;;
  callback-prepare) preflight; callback_prepare ;;
  images)   stage_images ;;
  postgres) stage_postgres ;;
  render)   stage_render ;;
  install)  stage_install ;;
  worker)   stage_worker ;;
  agent)    stage_agent ;;
  callback) stage_callback ;;
  console)  stage_console ;;
  bridge) stage_bridge ;;
  harness) stage_harness ;;
  keycloak) stage_keycloak ;;
  oidc)     stage_oidc ;;
  agent-routes) stage_agent_routes ;;
  agent-status) stage_agent_status ;;
  oidc-attach) shift; stage_oidc_attach "$@" ;;
  oidc-add) shift; stage_oidc_add "$@" ;;
  oidc-users) stage_oidc_users ;;
  oidc-denied) stage_oidc_denied ;;
  credentials) shift; stage_credentials "$@" ;;
  chat) stage_chat ;;
  model)    stage_model ;;
  model-source) stage_model_source ;;
  post-sandbox) stage_post_sandbox ;;
  tenant)   stage_tenant ;;
  api)      shift; stage_api "$@" ;;
  route)    stage_route ;;
  uninstall) shift; stage_uninstall "$@" ;;
  status)   stage_status ;;
  all)      stage_images; stage_postgres; stage_render; say "stopped before install: review, then CONFIRM=yes $0 install" ;;
  list)     stage_list ;;
  delete)   shift; stage_delete "$@" ;;
  *) usage >&2; exit 2 ;;
esac
