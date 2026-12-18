#!/usr/bin/env bash
set -euo pipefail
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
export RUN_DIR="$work" PLATFORM_NS=test
printf 'sample code' > "$work/code"; printf '{}' > "$work/input"
k() {
 case "$*" in
   *'get pod '*' -o json')
     [ "${FAKE_SOURCE_FAIL:-no}" != yes ] || return 1
     printf '{"status":{"podIP":"10.10.0.5"},"spec":{"securityContext":{},"volumes":[],"containers":[{"name":"api","image":"fixture"}]}}';;
   *'create -f '*'.json') jq -e '.spec.template.metadata.labels.app=="occ-operator" and .spec.template.spec.automountServiceAccountToken==false and (.spec.template.spec.containers[0].name=="helper")' "$5" >/dev/null;;
   *'get job'*'jsonpath'*) printf 'uid';;
   *'create secret generic'*'--dry-run=client'*) printf '{"metadata":{}}';;
   *'create -f -'*) cat >/dev/null;;
   *'get job'*'-o json'*)
     if [ "${FAKE_JOB_FAIL:-no}" = yes ]; then printf '{"status":{"conditions":[{"type":"Failed","status":"True"}]}}'
     else printf '{"status":{"conditions":[{"type":"Complete","status":"True"}]}}'; fi;;
   *'get pods -l'*'-o json'*) printf '{"items":[{"status":{"containerStatuses":[{"name":"helper","state":{"terminated":{"reason":"Error","exitCode":1}}}]}}]}';;
   *'logs job/'*)
     if [ "${FAKE_JOB_FAIL:-no}" = yes ]; then printf '{"outcome":{"status":"error"},"secret":"CANARY_PRIVATE_VALUE"}\n'
     else printf '{"result":"ok"}\n'; fi;;
   *'delete '*) :;;
   *) printf 'unexpected k call\n' >&2; return 1;;
 esac
}
source scripts/oce-helper-jobs.sh
oce_helper_job source "$work/code" "$work/input" request | jq -e '.result == "ok"' >/dev/null
printf 'helper Job manifest and success flow passed\n'
# A failed helper must retain only fixed categories, never its raw output.
printf 'turn\n' > "$work/agent-diagnostic-phase"
FAKE_JOB_FAIL=yes
if oce_helper_job source "$work/code" "$work/input" turn > "$work/stdout" 2> "$work/stderr"; then
  echo 'failed helper was accepted' >&2; exit 1
fi
jq -e '.mode == "turn" and .reason == "job_failed" and .turn_status == "error" and .termination == "Error" and .exit_code == 1' "$work/agent-helper-failure.json" >/dev/null
if grep -q 'CANARY_PRIVATE_VALUE' "$work/stdout" "$work/stderr" "$work/agent-helper-failure.json"; then
  echo 'helper failure leaked its payload' >&2; exit 1
fi
printf 'helper Job failure diagnostics passed\n'
# A later source-pod failure replaces the prior helper result.
FAKE_SOURCE_FAIL=yes
if oce_helper_job source "$work/code" "$work/input" request > "$work/stdout" 2> "$work/stderr"; then
  echo 'missing source pod was accepted' >&2; exit 1
fi
jq -e '.mode == "request" and .reason == "source_pod" and .termination == "unknown" and .exit_code == -1' "$work/agent-helper-failure.json" >/dev/null
printf 'helper Job source failure diagnostics passed\n'
