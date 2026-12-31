#!/usr/bin/env bash
# Controller of the OCE install test. No model runs here; this script owns the
# limits (rounds, wall clock), the cleanup and the files the report is built from.
#
#   run-oce-test.sh run       install with retries; the fixer is called between rounds
#   run-oce-test.sh cleanup   delete the install of this issue and check it is gone
#
# Inputs (environment):
#   ISSUE                  issue number; the install prefix is fs<ISSUE>
#   WORK_DIR               private directory for this run (state, logs, fixer input)
#   KUBECONFIG, SA_FILE, ENMAAS_API_KEY_FILE, KEYCLOAK_*   passed through to install-oce.sh
#   OCE_CHANNEL, OCE_COMMIT, ENVOY_VERSION, OCE_SSO_USERS  validated by parse-issue.py
#   OCE_MAX_ROUNDS         default 3
#   OCE_DEADLINE_SECONDS   default 1800 (30 minutes, counted from the start of `run`)
#   OCE_FIXER_CMD          program called as `CMD FIX_DIR` after a failed round; empty = no fixer
#   OCE_FIXER_TIMEOUT      default 600 seconds per fixer call
#   OCE_CLEANUP_TIMEOUT    default 600 seconds
#   OCE_INSTALL_SCRIPT     default install-oce.sh at the repository root (tests use a stub)
#
# Files written to WORK_DIR: rounds.tsv, fixes.jsonl, fixer-runs.jsonl, state.json, cleanup.json,
# fix/round-N/{input,out}. RUN_DIR (install-oce.sh state) is WORK_DIR/run-dir.
# Works on macOS bash 3.2.
set -euo pipefail
umask 077
set +x

ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${ISSUE:?Set ISSUE}"
: "${WORK_DIR:?Set WORK_DIR}"
case "$ISSUE" in ''|*[!0-9]*) echo "error: ISSUE must be a number" >&2; exit 1;; esac
PREFIX=${OCE_TEST_PREFIX:-fs$ISSUE}
case "$PREFIX" in fs*) digits=${PREFIX#fs} ;; *) echo "error: bad prefix" >&2; exit 1;; esac
case "$digits" in ''|*[!0-9]*) echo "error: bad prefix" >&2; exit 1;; esac
[ "${#PREFIX}" -le 16 ] || { echo "error: prefix too long" >&2; exit 1; }
MAX_ROUNDS=${OCE_MAX_ROUNDS:-3}
DEADLINE_SECONDS=${OCE_DEADLINE_SECONDS:-1800}
FIXER_TIMEOUT=${OCE_FIXER_TIMEOUT:-600}
CLEANUP_TIMEOUT=${OCE_CLEANUP_TIMEOUT:-600}
INSTALL=${OCE_INSTALL_SCRIPT:-$ROOT/install-oce.sh}
mkdir -p "$WORK_DIR"; chmod 700 "$WORK_DIR"
export OCE_PREFIX=$PREFIX RUN_DIR=$WORK_DIR/run-dir
mkdir -p "$RUN_DIR"; chmod 700 "$RUN_DIR"
STEPS_FILE=$RUN_DIR/run/steps.tsv

say() { printf '==> %s\n' "$*"; }
now() { date +%s; }

# with_timeout SECONDS CMD...: run CMD in its own process group; on timeout
# send TERM to the whole group, then KILL. Exit 124 on timeout.
with_timeout() {
  local secs=$1; shift
  if [ "${OCE_TRUSTED_JOB:-}" = yes ]; then
    timeout -k 10 "$secs" "$@"
    return
  fi
  perl -e '
    my $secs = shift @ARGV;
    my $pid = fork();
    die "fork: $!" unless defined $pid;
    if ($pid == 0) { setpgrp(0, 0); exec @ARGV or exit 127; }
    local $SIG{ALRM} = sub {
      kill "TERM", -$pid; for (1..10) { last unless kill 0, -$pid; sleep 1; } kill "KILL", -$pid; waitpid($pid, 0); exit 124;
    };
    alarm $secs;
    waitpid($pid, 0);
    alarm 0;
    my $st = $?;
    exit(($st & 127) ? 128 + ($st & 127) : $st >> 8);
  ' "$secs" "$@"
}

redact() { python3 -I "$ROOT/scripts/redact.py"; }

# The step and log of the latest failed step of install-oce.sh run.
failed_step() {
  [ -s "$STEPS_FILE" ] || return 0
  awk -F'\t' '{st[$1]=$2; lg[$1]=$4; ord[$1]=NR} END{best=0; for(k in st) if(st[k]=="FAIL" && ord[k]>best){best=ord[k]; n=k} if(best) print n}' "$STEPS_FILE"
}
step_log() { awk -F'\t' -v s="$1" '$1==s{l=$4} END{print l}' "$STEPS_FILE"; }

# bash 3.2 rules for the vendored scripts (AGENTS.md: no declare -A, no sed -i).
check_scripts() {
  local f
  for f in "$ROOT/install-oce.sh" "$ROOT/keycloak.sh"; do
    bash -n "$f" || { echo "syntax error in $f" >&2; return 1; }
    if grep -nE 'declare -A|sed -i|mapfile|readarray|\$\{[A-Za-z_]+(,,|\^\^)\}' "$f" >&2; then
      echo "bash 3.2 incompatible construct in $f" >&2; return 1
    fi
  done
  if command -v shellcheck >/dev/null; then shellcheck -S error "$ROOT/install-oce.sh" "$ROOT/keycloak.sh" >&2 || return 1; fi
}

# Build the fixer input. No secret files are copied; the log is redacted.
prepare_fix() { # prepare_fix ROUND STEP REMAINING -> prints FIX_DIR
  local round=$1 step=$2 remaining=$3 dir="$WORK_DIR/fix/round-$1" log
  rm -rf "$dir"; mkdir -p "$dir/input/repo" "$dir/out"
  log=$(step_log "$step")
  { [ -n "$log" ] && [ -f "$log" ] && tail -n 300 "$log"; tail -n 50 "$WORK_DIR/round-$round.log" 2>/dev/null; } | redact > "$dir/input/log.txt" || true
  cp "$ROOT/install-oce.sh" "$ROOT/keycloak.sh" "$dir/input/repo/"
  cp -R "$ROOT/knowledge" "$dir/input/repo/knowledge"
  cp "$ROOT/skills/oce-install-test/SKILL.md" "$dir/input/SKILL.md" 2>/dev/null || true
  jq -n --arg step "$step" --argjson round "$round" --argjson max "$MAX_ROUNDS" \
    --argjson remaining "$remaining" --arg channel "${OCE_CHANNEL:-latest}" --arg commit "${OCE_COMMIT:-}" \
    '{failed_step:$step, round:$round, max_rounds:$max, seconds_left:$remaining, oce_channel:$channel, oce_commit:$commit}' \
    > "$dir/input/meta.json"
  echo "$dir"
}

valid_result() { # the fixer result must match the schema's required shape
  jq -e '(.cause|IN("script","upstream","environment","unknown")) and (.summary|type=="string")
         and (.fix|type=="string") and ((.fresh // false)|type=="boolean")' "$1" >/dev/null 2>&1
}

fixer_failed() { # fixer_failed ROUND RC OUT -> WORK_DIR/fixer-error.json (stage, reason, round, exit)
  local stage reason
  if [ "$2" = 124 ]; then stage=timeout; reason="the fixer did not finish within its time limit"
  elif [ -s "$3/error.json" ]; then
    stage=$(jq -r '.stage // "unknown"' "$3/error.json"); reason=$(jq -r '.reason // ""' "$3/error.json" | head -c 300)
  elif [ "$2" = 0 ]; then stage=result; reason="the fixer gave a result with the wrong shape"
  else stage=unknown; reason="the fixer exited with code $2"
  fi
  jq -n --arg stage "$stage" --arg reason "$reason" --argjson round "$1" --argjson code "$2" \
    '{stage:$stage, reason:$reason, round:$round, exit:$code}' > "$WORK_DIR/fixer-error.json"
}

write_state() { # write_state RESULT REASON ROUNDS STARTED
  jq -n --arg result "$1" --arg reason "$2" --argjson rounds "$3" --argjson max "$MAX_ROUNDS" \
    --argjson seconds "$(( $(now) - $4 ))" --argjson limit "$DEADLINE_SECONDS" --arg prefix "$PREFIX" \
    --arg issue "$ISSUE" --arg step "$(failed_step)" \
    '{result:$result, reason:$reason, rounds:$rounds, max_rounds:$max, seconds:$seconds,
      deadline_seconds:$limit, prefix:$prefix, issue:$issue, failed_step:$step}' > "$WORK_DIR/state.json"
}

cmd_run() {
  local started deadline round=1 rc remaining step result=FAIL reason="" from="" fresh_used=no fresh=""
  started=$(now); deadline=$((started + DEADLINE_SECONDS))
  : > "$WORK_DIR/rounds.tsv"; : > "$WORK_DIR/fixes.jsonl"; : > "$WORK_DIR/fixer-runs.jsonl"; rm -f "$WORK_DIR/fixer-error.json"
  check_scripts || { write_state FAIL "vendored scripts fail the syntax check" 0 "$started"; return 1; }
  # A kept install from an earlier run of this issue: delete it, so the test starts clean.
  if "$INSTALL" list 2>/dev/null | awk '{print $1}' | grep -qx "$PREFIX"; then
    say "an earlier install $PREFIX is still on the cluster; deleting it first"
    CONFIRM=yes with_timeout "$CLEANUP_TIMEOUT" "$INSTALL" delete "$PREFIX" > "$WORK_DIR/pre-delete.log" 2>&1 ||
      { write_state FAIL "could not delete the earlier install $PREFIX" 0 "$started"; return 1; }
  fi
  while :; do
    remaining=$((deadline - $(now)))
    if [ "$remaining" -le 0 ]; then reason="time limit reached before round $round"; round=$((round - 1)); break; fi
    say "round $round of $MAX_ROUNDS (${remaining}s left)${from:+, from step $from}"
    local t0; t0=$(now); rc=0
    FROM=$from FRESH=$fresh with_timeout "$remaining" "$INSTALL" run > "$WORK_DIR/round-$round.log" 2>&1 || rc=$?
    step=$(failed_step)
    printf '%s\t%s\t%s\t%s\n' "$round" "$rc" "${step:--}" "$(( $(now) - t0 ))" >> "$WORK_DIR/rounds.tsv"
    if [ "$rc" = 0 ]; then result=PASS; reason="passed in round $round"; break; fi
    [ "$rc" != 124 ] || say "round $round hit the time limit"
    say "round $round failed (exit $rc, step ${step:-unknown})"
    if [ "$round" -ge "$MAX_ROUNDS" ]; then reason="failed after $round rounds"; break; fi
    remaining=$((deadline - $(now)))
    if [ "$remaining" -le 30 ]; then reason="time limit reached after round $round"; break; fi
    if [ -z "${OCE_FIXER_CMD:-}" ]; then reason="failed in round $round; no fixer configured"; break; fi

    local dir ft out
    dir=$(prepare_fix "$round" "${step:-unknown}" "$remaining")
    ft=$FIXER_TIMEOUT; [ "$ft" -le "$remaining" ] || ft=$remaining
    say "calling the fixer (${ft}s max)"
    rc=0; with_timeout "$ft" $OCE_FIXER_CMD "$dir" > "$dir/fixer.log" 2>&1 || rc=$?
    out=$dir/out
    # What the fixer run did (model, time, cost), for the report.
    [ ! -s "$out/run.json" ] || jq -c --argjson r "$round" '{round:$r} + .' "$out/run.json" >> "$WORK_DIR/fixer-runs.jsonl" 2>/dev/null || true
    if [ "$rc" != 0 ] || ! valid_result "$out/result.json"; then
      fixer_failed "$round" "$rc" "$out"
      # The fixer gets no install secret; the workflow redacts this output anyway.
      say "fixer output (last 40 lines):"
      tail -n 40 "$dir/fixer.log" 2>/dev/null | cut -c1-400 || true
      reason="the fixer could not run in round $round ($(jq -r .stage "$WORK_DIR/fixer-error.json")); the script was not repaired"
      break
    fi
    if [ "$(jq -r .cause "$out/result.json")" != script ]; then
      reason="not a script problem: $(jq -r '.cause + " - " + .summary' "$out/result.json" | head -c 300)"
      jq -c --argjson r "$round" '{round:$r, applied:false} + .' "$out/result.json" >> "$WORK_DIR/fixes.jsonl"
      break
    fi
    if [ ! -s "$out/patch.diff" ] || ! "$ROOT/scripts/guard-patch.sh" "$out/patch.diff" > "$dir/guard.log" 2>&1 ||
       ! git -C "$ROOT" apply --check "$out/patch.diff" 2>> "$dir/guard.log"; then
      say "patch rejected (see guard.log); this round is used"
      jq -c --argjson r "$round" '{round:$r, applied:false, rejected:true} + .' "$out/result.json" >> "$WORK_DIR/fixes.jsonl"
      round=$((round + 1)); from=${step:-}; continue
    fi
    git -C "$ROOT" apply "$out/patch.diff"
    if ! check_scripts 2> "$dir/check.log"; then
      git -C "$ROOT" apply -R "$out/patch.diff"
      say "patched scripts fail the syntax check; patch reverted"
      jq -c --argjson r "$round" '{round:$r, applied:false, rejected:true} + .' "$out/result.json" >> "$WORK_DIR/fixes.jsonl"
      round=$((round + 1)); from=${step:-}; continue
    fi
    jq -c --argjson r "$round" '{round:$r, applied:true} + .' "$out/result.json" >> "$WORK_DIR/fixes.jsonl"
    # Resume at the failed step. A clean restart (FRESH) is allowed once.
    from=${step:-}; fresh=""
    if [ "$(jq -r '.fresh // false' "$out/result.json")" = true ] && [ "$fresh_used" = no ]; then
      from=""; fresh=yes; fresh_used=yes
    fi
    round=$((round + 1))
  done
  write_state "$result" "$reason" "$round" "$started"
  say "result: $result ($reason)"
  [ "$result" = PASS ]
}

cmd_cleanup() {
  local rc=0 gone=no
  if [ "${OCE_KEEP:-no}" = yes ]; then
    say "keeping install $PREFIX (OCE_KEEP=yes)"
    jq -n --arg prefix "$PREFIX" '{prefix:$prefix, kept:true, gone:false}' > "$WORK_DIR/cleanup.json"
    return 0
  fi
  say "deleting install $PREFIX"
  if [ "${OCE_SANDBOX_MODE:-}" = yes ]; then
    if [ ! -e "$WORK_DIR/owned-install" ]; then
      jq -n --arg prefix "$PREFIX" '{prefix:$prefix, gone:false, reason:"install ownership was not established"}' > "$WORK_DIR/cleanup.json"
      return 1
    fi
    # Revoke first, but leave the namespaces present until the trusted
    # uninstall has removed its Helm release, Keycloak client and tenant data.
    IDENTITY=${OCE_IDENTITY_SCRIPT:-$ROOT/scripts/sandbox-identity.sh}
    rm -f "$WORK_DIR/installer-token"
    if ! with_timeout "$CLEANUP_TIMEOUT" bash "$IDENTITY" revoke > "$WORK_DIR/cleanup.log" 2>&1; then
      jq -n --arg prefix "$PREFIX" '{prefix:$prefix,gone:false,reason:"installer identity revocation is uncertain"}' > "$WORK_DIR/cleanup.json"
      return 1
    fi
    CONFIRM=yes with_timeout "$CLEANUP_TIMEOUT" "$INSTALL" uninstall all >> "$WORK_DIR/cleanup.log" 2>&1 || rc=$?
    # Preserve the remaining resources for recovery if the uninstall failed.
    if [ "$rc" = 0 ]; then
      with_timeout "$CLEANUP_TIMEOUT" bash "$IDENTITY" cleanup >> "$WORK_DIR/cleanup.log" 2>&1 || rc=$?
    fi
    if [ "$rc" = 0 ]; then
      local remaining named shared cluster tenants route_label tries=0
      # OCE labels each tenant namespace with a stable identifier derived from
      # this installation's private Gateway. The uninstaller deletes tenants
      # asynchronously, so their absence is part of the clean-result gate.
      route_label=$(printf '%s' "$PREFIX-system/oce-agent-gateways" | openssl dgst -sha256 -r | cut -c1-12) || rc=1
      case "$route_label" in ''|*[!0-9a-f]*) rc=1 ;; esac
      [ "${#route_label}" = 12 ] || rc=1
      # Namespace deletion is asynchronous. Do not retry or publish a clean
      # result until the namespaces and labelled cluster/shared RBAC are gone.
      while [ "$rc" = 0 ] && [ "$tries" -lt 40 ]; do
        remaining=$(kubectl --kubeconfig "$KUBECONFIG" --request-timeout=15s get namespace -l "oce-test-install=$PREFIX" -o name) || break
        named=$(kubectl --kubeconfig "$KUBECONFIG" --request-timeout=15s get namespace "$PREFIX-system" "$PREFIX-db" "$PREFIX-bridge" --ignore-not-found -o name) || break
        tenants=$(kubectl --kubeconfig "$KUBECONFIG" --request-timeout=15s get namespace -l "openclaw-enterprise.io/gateway=$route_label" -o name) || break
        shared=$(kubectl --kubeconfig "$KUBECONFIG" --request-timeout=15s -n envoy-gateway-system get role,rolebinding,networkpolicy -l "oce-test-install=$PREFIX" -o name) || break
        cluster=$(kubectl --kubeconfig "$KUBECONFIG" --request-timeout=15s get clusterrole,clusterrolebinding -l "oce-test-install=$PREFIX" -o name) || break
        if [ -z "$remaining$named$tenants$shared$cluster" ]; then gone=yes; break; fi
        tries=$((tries + 1)); sleep 3
      done
    fi
    jq -n --arg prefix "$PREFIX" --argjson rc "$rc" --arg gone "$gone" '{prefix:$prefix, delete_exit:$rc, gone:($gone=="yes")}' > "$WORK_DIR/cleanup.json"
    [ "$gone" = yes ] && [ "$rc" = 0 ]
    return
  fi
  CONFIRM=yes with_timeout "$CLEANUP_TIMEOUT" "$INSTALL" delete "$PREFIX" > "$WORK_DIR/cleanup.log" 2>&1 || rc=$?
  if "$INSTALL" list 2>/dev/null | awk '{print $1}' | grep -qx "$PREFIX"; then gone=no; else gone=yes; fi
  jq -n --arg prefix "$PREFIX" --argjson rc "$rc" --arg gone "$gone" \
    '{prefix:$prefix, delete_exit:$rc, gone:($gone=="yes")}' > "$WORK_DIR/cleanup.json"
  [ "$gone" = yes ] && [ "$rc" = 0 ]
}

case "${1:-}" in
  run) cmd_run ;;
  cleanup) cmd_cleanup ;;
  *) echo "usage: $0 run|cleanup" >&2; exit 2 ;;
esac
