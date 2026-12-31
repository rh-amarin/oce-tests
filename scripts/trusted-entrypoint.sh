#!/usr/bin/env bash
# OpenShell starts this command when D is created. Wait for the complete
# payload, then keep the sandbox alive briefly for evidence collection.
set -euo pipefail
umask 077
cd /sandbox
for _ in {1..120}; do
  if [ -s trusted/checksums ] &&
      [ "$(sha256sum trusted/checksums | cut -d ' ' -f1)" = "$2" ] &&
      (cd trusted && sha256sum --status -c checksums); then
    rc=0
    timeout -k 15 10800 bash trusted/trusted-job.sh "$1" >trusted/start.log 2>&1 || rc=$?
    mkdir -p trusted/work
    echo "$rc" > trusted/work/trusted-exit
    exec sleep 600
  fi
  sleep 2
done
exit 1
