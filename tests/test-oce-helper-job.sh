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
   *'create secret generic'*'--dry-run=client'*) printf '{"kind":"Secret","metadata":{}}';;
   *'create -f -'*)
     kind=$(jq -r .kind); printf '%s\n' "$kind" >> "$work/create-order"
     [ "${FAKE_POLICY_FAIL:-no}" != yes ] || [ "$kind" != NetworkPolicy ] || return 1;;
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
[ "$(cat "$work/create-order")" = "$(printf 'NetworkPolicy\nSecret')" ] || { echo 'helper input became available before its policy' >&2; exit 1; }
printf 'helper Job manifest and success flow passed\n'
# A failed policy must not release the Pod by creating its Secret.
: > "$work/create-order"
FAKE_POLICY_FAIL=yes
if oce_helper_job source "$work/code" "$work/input" request > "$work/stdout" 2> "$work/stderr"; then
  echo 'failed policy was accepted' >&2; exit 1
fi
[ "$(cat "$work/create-order")" = NetworkPolicy ] || { echo 'secret created despite policy failure' >&2; exit 1; }
unset FAKE_POLICY_FAIL
printf 'helper Job policy ordering and failure passed\n'
# A failed helper must retain only fixed categories, never its raw output.
printf 'turn\n' > "$work/agent-diagnostic-phase"
FAKE_JOB_FAIL=yes
if oce_helper_job source "$work/code" "$work/input" turn > "$work/stdout" 2> "$work/stderr"; then
  echo 'failed helper was accepted' >&2; exit 1
fi
jq -e '.mode == "turn" and .reason == "job_failed" and .turn_status == "error" and .termination == "Error" and .exit_code == 1' "$work/agent-helper-failure.json" >/dev/null
grep -q 'mode=turn reason=job_failed termination=Error exit=1' "$work/stderr"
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

# Only read requests may be replayed after an uncertain Job failure.
printf '{"data":{"key":"test"}}' > "$work/key.json"
export OCC_SERVICE_KEY_FILE="$work/key.json"
sleep() { :; }
oce_helper_job() {
  printf 'attempt\n' >> "$work/attempts"
  [ "$(wc -l < "$work/attempts" | tr -d ' ')" -ge "${SUCCEED_AT:-99}" ] || return 1
  printf '{}\n'
}
: > "$work/attempts"; SUCCEED_AT=3
_request_at_pod source 10.10.0.5 body GET /namespaces > /dev/null 2> "$work/stderr"
[ "$(wc -l < "$work/attempts" | tr -d ' ')" = 3 ] || { echo 'GET did not retry safely' >&2; exit 1; }
: > "$work/attempts"; SUCCEED_AT=99
if _request_at_pod source 10.10.0.5 body POST /namespaces > /dev/null 2> "$work/stderr"; then
  echo 'failed POST was accepted' >&2; exit 1
fi
[ "$(wc -l < "$work/attempts" | tr -d ' ')" = 1 ] || { echo 'uncertain POST was replayed' >&2; exit 1; }
printf 'helper read retry and write safety passed\n'
