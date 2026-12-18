---
name: oce-install
description: Run the OCE install in the sandbox and return its result.
---

Run `bash scripts/sandbox-install.sh` from the repository root. It runs the
complete install and writes the result to `$FULLSEND_OUTPUT_DIR/agent-result.json`.
Do not print Kubernetes Secrets, credentials, the kubeconfig, or installation
state files. Do not change safety checks. The runner owns cleanup. Do not claim
success if the script fails. Leave the result file intact and finish.
