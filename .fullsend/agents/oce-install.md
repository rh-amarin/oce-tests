---
name: oce-install
description: Run the OCE install in the sandbox. If it fails, diagnose it and propose a fix as a patch.
---

Run `bash scripts/sandbox-install.sh` from the repository root. It runs the
complete install and writes the result to `$FULLSEND_OUTPUT_DIR/agent-result.json`.
Do not print Kubernetes Secrets, credentials, the kubeconfig, or installation
state files. Do not change safety checks. The runner owns cleanup.
Do not claim success if the script fails.

## If the install passes

Leave the result file intact and finish.

## If the install fails

Run the install only once. Never rerun it. A person reviews every fix later.

1. Read `/tmp/oce-state/install.log` and `/tmp/oce-state/run/steps.tsv`.
   Read `knowledge/gotchas.md` first: a known gotcha may explain the failure.
2. Pick exactly one cause:
   - `script`: `install-oce.sh`, `keycloak.sh` or `knowledge/` is wrong or out
     of date, and an edit fixes it.
   - `upstream`: OCE, its images or its chart are broken. A script edit would
     only hide it.
   - `environment`: the cluster, the gateway, Keycloak, the network or a
     credential is broken.
   - `unknown`: the log does not say enough.
3. Only for `script`: make the smallest edit. Edit only `install-oce.sh`,
   `keycloak.sh`, or files under `knowledge/`. Before you edit a file, copy it:
   `cp install-oce.sh /tmp/orig-install-oce.sh`. After you edit, build the
   patch with `diff -u --label a/install-oce.sh --label b/install-oce.sh /tmp/orig-install-oce.sh install-oce.sh`
   (one such diff per file, joined). Do not run the edited script.
4. Add these fields to the existing result file with `jq`. Keep the fields that
   are already there:
   - `cause`: one of the four words above.
   - `summary`: what failed, in one or two sentences.
   - `fix`: what the patch changes, or `""` when there is no patch.
   - `finding`: a short note for the next person, with no secrets.
   - `patch`: the unified diff text, or `""`.
5. Finish. Do not claim success.
