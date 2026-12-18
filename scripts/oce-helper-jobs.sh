#!/usr/bin/env bash
# Sourced by install-oce.sh after OCE's operator-session helpers.
# Run a helper in an ephemeral Job based on the API container's environment.
# The API's ingress policy permits app=occ-operator in the same namespace.
# A unique-label egress policy is limited to this Job and is owned by it.
oce_helper_job() {
  local pod=$1 code=$2 input=$3 mode=$4 arg1=${5:-} arg2=${6:-} d name uid ip rc=0 state attempts=0 failure="" pod_info='{"termination":"unknown","exit_code":-1}' turn_status=unknown
  case "$mode" in request|request-seeded|turn|audit) ;; *) return 2;; esac
  # Only emit fixed categories. Payloads and pod logs remain private.
  helper_mark() {
    [ -f "$RUN_DIR/agent-diagnostic-phase" ] || return 0
    jq -n --arg mode "$mode" --arg reason "$1" --arg turn_status "$turn_status" --argjson pod "$pod_info" \
      '{mode:$mode,reason:$reason,turn_status:$turn_status,termination:$pod.termination,exit_code:$pod.exit_code}' > "$RUN_DIR/agent-helper-failure.json"
  }
  [ ! -f "$RUN_DIR/agent-diagnostic-phase" ] || rm -f "$RUN_DIR/agent-helper-failure.json"
  d=$(mktemp -d "$RUN_DIR/helper-job.XXXXXXXX") || return 1
  name="oce-helper-$(openssl rand -hex 6)"
  k -n "$PLATFORM_NS" get pod "$pod" -o json > "$d/source.json" || { helper_mark source_pod; rm -rf "$d"; return 1; }
  ip=$(jq -er '.status.podIP | strings | select(test("^[0-9.]+$"))' "$d/source.json") || { helper_mark source_metadata; rm -rf "$d"; return 1; }
  # The Job must never carry the API deployment's Service selector labels.
  local seeded_cmd
  seeded_cmd=$(cat <<'CMD'
node -e 'const f=require("node:fs");const x=JSON.parse(f.readFileSync("/oce-job/input","utf8"));if(!x.body||x.body.secret!=="__OCE_SEEDED_ENMAAS__")process.exit(2);x.body.secret=f.readFileSync("/oce-seed/api-key","utf8").trim();process.stdout.write(JSON.stringify(x));' | node --input-type=module-typescript -e "$(cat /oce-job/code)" 2>/dev/null
CMD
)
  jq --arg name "$name" --arg mode "$mode" --arg seeded_cmd "$seeded_cmd" '

    . as $p | ($p.spec.containers | map(select(.name==(if $mode=="audit" then "worker" else "api" end))) | first) as $c |
    {apiVersion:"batch/v1", kind:"Job", metadata:{name:$name}, spec:{backoffLimit:0,activeDeadlineSeconds:900,ttlSecondsAfterFinished:600,
      template:{metadata:{labels:{app:"occ-operator", "oce-test-job":$name}}, spec:{restartPolicy:"Never",
        automountServiceAccountToken:false, securityContext:$p.spec.securityContext,
        imagePullSecrets:($p.spec.imagePullSecrets // []),
        volumes:((if $mode=="turn" then [($p.spec.volumes // [])[] | select(.name=="installation-startup" or .name=="gateway-api-key")] elif $mode=="audit" then [($p.spec.volumes // [])[] | select(.name=="database-ca")] else [] end) + [{name:"oce-job-input",secret:{secretName:$name}}] + (if $mode=="request-seeded" then [{name:"oce-seeded-key",secret:{secretName:"oce-enmaas-seed"}}] else [] end)),
        containers:[($c | del(.ports,.livenessProbe,.readinessProbe,.startupProbe,.lifecycle) |
          .name="helper" | .env=(if $mode=="turn" then [(.env // [])[] | select(.name=="OCC_CONFIG_PATH" or .name=="OCC_CHART_GATEWAY_ROUTING" or .name=="OCC_GATEWAY_API_KEY_PATH")] elif $mode=="audit" then [(.env // [])[] | select(.name=="OCC_DATABASE_URL" or .name=="NODE_EXTRA_CA_CERTS")] else [] end) | del(.envFrom) | .command=["/bin/sh","-c"] |
          .args=[if $mode=="request" then "exec node --input-type=module-typescript -e \"$(cat /oce-job/code)\" < /oce-job/input 2>/dev/null"
                 elif $mode=="request-seeded" then $seeded_cmd
                 elif $mode=="turn" then "export OCE_TEST_NAMESPACE_ID=\"$(cat /oce-job/arg1)\" OCE_TEST_AGENT_ID=\"$(cat /oce-job/arg2)\" OCE_TEST_PROMPT=\"$(cat /oce-job/input)\"; exec node --input-type=module-typescript < /oce-job/code 2>/dev/null"
                 else "exec node --input-type=module-typescript - \"$(cat /oce-job/arg1)\" \"$(cat /oce-job/arg2)\" \"$(cat /oce-job/input)\" < /oce-job/code 2>/dev/null" end] |
          .volumeMounts=((if $mode=="turn" then [(.volumeMounts // [])[] | select(.name=="installation-startup" or .name=="gateway-api-key")] elif $mode=="audit" then [(.volumeMounts // [])[] | select(.name=="database-ca")] else [] end) + [{name:"oce-job-input",mountPath:"/oce-job",readOnly:true}] + (if $mode=="request-seeded" then [{name:"oce-seeded-key",mountPath:"/oce-seed",readOnly:true}] else [] end)))]}}}}' "$d/source.json" > "$d/job.json" || { helper_mark source_metadata; rm -rf "$d"; return 1; }
  printf '%s' "$arg1" > "$d/arg1"; printf '%s' "$arg2" > "$d/arg2"
  k -n "$PLATFORM_NS" create -f "$d/job.json" >/dev/null || { helper_mark job_create; rm -rf "$d"; return 1; }
  uid=$(k -n "$PLATFORM_NS" get job "$name" -o jsonpath='{.metadata.uid}') || { rc=1; failure=job_uid; }
  if [ "$rc" = 0 ]; then
    k -n "$PLATFORM_NS" create secret generic "$name" --from-file=code="$code" --from-file=input="$input" --from-file=arg1="$d/arg1" --from-file=arg2="$d/arg2" --dry-run=client -o json |
      jq --arg name "$name" --arg uid "$uid" '.metadata.ownerReferences=[{apiVersion:"batch/v1",kind:"Job",name:$name,uid:$uid,controller:true,blockOwnerDeletion:false}]' |
      k -n "$PLATFORM_NS" create -f - >/dev/null || { rc=1; failure=input_create; }
  fi
  if [ "$rc" = 0 ]; then
    jq -n --arg name "$name" --arg uid "$uid" --arg ip "$ip/32" '{apiVersion:"networking.k8s.io/v1",kind:"NetworkPolicy",metadata:{name:$name,ownerReferences:[{apiVersion:"batch/v1",kind:"Job",name:$name,uid:$uid,controller:true,blockOwnerDeletion:false}]},spec:{podSelector:{matchLabels:{"oce-test-job":$name}},policyTypes:["Egress"],egress:[{to:[{ipBlock:{cidr:$ip}}],ports:[{protocol:"TCP",port:8080}]},{ports:[{protocol:"TCP",port:443},{protocol:"TCP",port:5432},{protocol:"TCP",port:53},{protocol:"UDP",port:53}]}]}}' |
      k -n "$PLATFORM_NS" create -f - >/dev/null || { rc=1; failure=policy_create; }
  fi
  while [ "$rc" = 0 ]; do
    state=$(k -n "$PLATFORM_NS" get job "$name" -o json | jq -r 'if any(.status.conditions[]?; .type=="Complete" and .status=="True") then "complete" elif any(.status.conditions[]?; .type=="Failed" and .status=="True") then "failed" else "pending" end') || { rc=1; failure=job_poll; break; }
    case "$state" in complete) break;; failed) rc=1; failure=job_failed; break;; esac
    attempts=$((attempts+1)); [ "$attempts" -lt 455 ] || { rc=1; failure=job_timeout; break; }; sleep 2
  done
  # Extract only a bounded termination category and code, before deleting the Job.
  if [ "$rc" != 0 ]; then
    pod_info=$(k -n "$PLATFORM_NS" get pods -l "oce-test-job=$name" -o json 2>/dev/null | jq -c '
      ([.items[].status.containerStatuses[]? | select(.name == "helper") | .state.terminated | select(. != null)] | first // {}) |
      {termination:(.reason | if . == "Completed" or . == "Error" or . == "OOMKilled" or . == "DeadlineExceeded" or . == "ContainerCannotRun" then . else "unknown" end),
       exit_code:(.exitCode | if type == "number" and . >= 0 and . <= 255 and floor == . then . else -1 end)}' 2>/dev/null) || pod_info='{"termination":"unknown","exit_code":-1}'
  fi
  # Failed logs remain private. For a turn, retain only the fixed outcome status.
  k -n "$PLATFORM_NS" logs "job/$name" > "$d/result" 2>&1 || { rc=1; [ -n "$failure" ] || failure=job_logs; }
  if [ "$rc" != 0 ] && [ "$mode" = turn ]; then
    turn_status=$(jq -r 'if .outcome.status == "ok" then "ok" elif .outcome.status == "error" then "error" else "unknown" end' "$d/result" 2>/dev/null) || turn_status=unknown
  fi
  k -n "$PLATFORM_NS" delete job "$name" --ignore-not-found --wait=false >/dev/null || { rc=1; [ -n "$failure" ] || failure=cleanup; }
  k -n "$PLATFORM_NS" delete secret "$name" --ignore-not-found >/dev/null || { rc=1; [ -n "$failure" ] || failure=cleanup; }
  k -n "$PLATFORM_NS" delete networkpolicy "$name" --ignore-not-found >/dev/null || { rc=1; [ -n "$failure" ] || failure=cleanup; }
  if [ "$rc" = 0 ]; then cat "$d/result"; rm -rf "$d"; else helper_mark "${failure:-unknown}"; printf 'helper Job failed; private diagnostics in %s\n' "$d" >&2; return 1; fi
}

_request_at_pod() {
  local pod=$1 ip=$2 response_mode=$3 method=$4 path=$5 body input jobmode=request rc=0
  shift 5
  body=$(mktemp "$RUN_DIR/request.XXXXXXXX") || return 1
  input=$(mktemp "$RUN_DIR/request.XXXXXXXX") || { rm -f "$body"; return 1; }
  if (( $# == 0 )); then printf 'null' > "$body"
  elif (( $# == 2 )) && [[ $1 == --data-binary && $2 == @- ]]; then cat > "$body"
  elif (( $# == 2 )) && [[ $1 == --data ]]; then printf '%s' "$2" > "$body"
  else rm -f "$body" "$input"; return 2; fi
  jq -nc --arg method "$method" --arg path "$path" --arg ip "$ip" --arg mode "$response_mode" \
    --slurpfile key "$OCC_SERVICE_KEY_FILE" --slurpfile body "$body" \
    '{method:$method,path:$path,ip:$ip,key:$key[0].data.key,responseMode:$mode} + (if $body[0]==null then {} else {body:$body[0]} end)' > "$input" || rc=1
  if [ "${OCE_SEEDED_REQUEST:-}" = yes ] && [ "$method" = POST ]; then
    case "$path" in /namespaces/*/credential-sources) jobmode=request-seeded;; *) rc=1;; esac
  fi
  [ "$rc" != 0 ] || oce_helper_job "$pod" "${OCE_REQUEST_CODE:-$RUN_DIR/request.mts}" "$input" "$jobmode" || rc=1
  rm -f "$body" "$input"
  return "$rc"
}
turn() {
  local pod ip
  read -r pod ip < <(api_pod) || return 1
  oce_helper_job "$pod" "$RUN_DIR/chat.mts" "$1" turn "$namespace" "$agent"
}

git_audit() {
  local pod revision_file rc=0
  pod=$(k -n "$PLATFORM_NS" get pods -l "app.kubernetes.io/instance=$RELEASE,app.kubernetes.io/component=worker" -o json |
    jq -er '[.items[] | select(.metadata.deletionTimestamp==null and any(.status.containerStatuses[]?; .name=="worker" and .ready))] | select(length==1) | first.metadata.name') || return 1
  revision_file=$(mktemp "$RUN_DIR/revision.XXXXXXXX") || return 1
  printf '%s' "$1" > "$revision_file"
  oce_helper_job "$pod" "$RUN_DIR/git-revision-audit.mts" "$revision_file" audit "$namespace" "$agent" || rc=1
  rm -f "$revision_file"
  return "$rc"
}
