#!/usr/bin/env bash
set -euo pipefail
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
export RUN_DIR="$work" PLATFORM_NS=test
printf 'sample code' > "$work/code"; printf '{}' > "$work/input"
k() {
 case "$*" in
   *'get pod '*' -o json') printf '{"status":{"podIP":"10.10.0.5"},"spec":{"securityContext":{},"volumes":[],"containers":[{"name":"api","image":"fixture"}]}}';;
   *'create -f '*'.json') jq -e '.spec.template.metadata.labels.app=="occ-operator" and .spec.template.spec.automountServiceAccountToken==false and (.spec.template.spec.containers[0].name=="helper")' "$5" >/dev/null;;
   *'get job'*'jsonpath'*) printf 'uid';;
   *'create secret generic'*'--dry-run=client'*) printf '{"metadata":{}}';;
   *'create -f -'*) cat >/dev/null;;
   *'get job'*'-o json'*) printf '{"status":{"conditions":[{"type":"Complete","status":"True"}]}}';;
   *'logs job/'*) printf '{"result":"ok"}\n';;
   *'delete '*) :;;
   *) printf 'unexpected k call\n' >&2; return 1;;
 esac
}
source scripts/oce-helper-jobs.sh
oce_helper_job source "$work/code" "$work/input" request | jq -e '.result == "ok"' >/dev/null
printf 'helper Job manifest and success flow passed\n'
