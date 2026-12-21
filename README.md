# oce-tests

Scripts and notes for testing OpenClaw Enterprise (OCE) releases on an
OpenShell gateway run by HyperShell.

## What is here

- `install-oce.sh`: installs OCE (standard Kubernetes install) and a PostgreSQL
  in one cluster, wires it to a remote OpenShell gateway, creates an Agent,
  asks it one question and writes a report.
- `docs/plan.md`: the test plan and a dated progress log.
- `docs/oce-on-ibm-setup.md`: how the test cluster and gateway are set up.
  Cluster, gateway and ingress ids are replaced by placeholders.

## Setup the script expects

- An OpenShift cluster for OCE. The script refuses other kube contexts.
- An OpenShell gateway reachable on port 443, and a service account file for it
  (`~/.config/hypershell/oce-test-sa.json`).
- A model key file for the EnMaaS provider (`ENMAAS_API_KEY_FILE`).
- Tools: `kubectl`, `helm`, `jq`, `openssl`, `node`, `curl`. Bash 3.2 works.

No credentials are stored in this repository. The script reads them from files
on your machine and keeps its state under `~/.local/state/oce/`.

## Usage

```bash
export KUBECONFIG=/path/to/oce-test.kubeconfig
export ADMIN_EMAIL=you@example.com
export ENMAAS_API_KEY_FILE=$HOME/credentials/enmaas-api-key
OCE_PREFIX=t2 FRESH=yes ./install-oce.sh run
```

`run` does a clean install, creates the Agent and writes
`reports/report-<time>.md` with the versions, step timings and checks.

Other stages: `images`, `postgres`, `install`, `worker`, `tenant`, `model`,
`callback`, `bridge`, `harness`, `agent`, `report`, `status`, and
`uninstall oce|postgres|bridge|all`.

Main options:

| Variable | Meaning |
|----------|---------|
| `OCE_PREFIX` | Own namespaces, database and callback host per install |
| `OCE_COMMIT`, `OCE_CONTROLLER_IMAGE`, `OCE_RUNTIME_IMAGE` | Test a given commit or images |
| `ENVOY_VERSION`, `ENVOY_IMAGE` | Use a newer Envoy than OCE pins |
| `AGENT_HARNESS` | `openclaw` (default) or `codex` |
| `AGENT_NAME`, `AGENT_MODEL` | Agent to create and its model |
| `FRESH=yes`, `FROM=<step>` | Start clean, or resume a run |

## Known limits

- The `codex` harness does not work yet: OCE checks its status with the gateway
  host as TLS name, but HyperShell routes by that name. The `openclaw` harness
  avoids the check and passes end to end.
- Older OCE commits (before `e4d5307a`) lack Helm values the script needs.

## Automatic runs (GitHub Actions)

An issue can start a full test run:

1. Open an issue with the "OCE install test" form.
2. The repository owner adds the label `agent/oce-test`.
3. The run installs OCE with the prefix `fs<issue>`, posts the report on the
   issue, and always deletes the install. A status comment on the issue shows
   progress while it runs.
4. When the install and its tests pass and the install is deleted, the issue
   is closed as completed ("Done"). A failed run stays open. To run a closed
   issue again, reopen it and add the label again.

The agent that installs OCE runs in a Fullsend sandbox. It gets a narrow
Kubernetes token that cannot read Secrets (`docs/fullsend-sandbox-install.md`).
Everything cluster-wide, and everything that needs the model key, is done by the
runner (`scripts/install-fullsend.sh`, `scripts/sandbox-identity.sh`).

The controller (`scripts/run-oce-test.sh`) allows 3 rounds and 30 minutes.
A fixer can repair the scripts between rounds; its changes always come as a
pull request. Setup: `docs/setup-credentials.md`. Design:
`docs/plan-fullsend-agent.md`. The run logs of this public repository are
public; secrets are masked.

### Start a run by hand

```bash
gh workflow run oce-test.yml --ref main -f issue_number=N [-f silent_test=true]
```

- The issue must be open and carry `agent/oce-test`, added by a person with
  write access.
- `silent_test=true` writes the report to the Actions summary and does not
  comment on the issue.
- The label only starts a run when it is added. To run again, remove it and
  add it back.
- `agent/oce-test-manual-only` on the issue stops the label from starting a
  run. Only the command above does.
- A run takes about 10 minutes. It creates a hyp0 gateway and an install on
  oce-test, and always deletes them. The nightly sweep removes lost ones.

### Change the code and try it

1. Run the tests that need no cluster: `bash tests/run.sh` and the other
   scripts in `tests/` (the list is in `.github/workflows/checks.yml`). CI
   runs the same, plus `shellcheck`.
2. `main` is protected: open a pull request.
3. A full run works from `main` only. The `run` job checks out `main`, and the
   `oce-test` environment allows only `main`. Merge the change, then start a
   run on an issue as above. A branch needs a temporary environment rule.

Where things are: the runner scripts are in `scripts/` (`install-fullsend.sh`,
`sandbox-identity.sh`, `run-oce-test.sh`), the installer is `install-oce.sh`,
and the admission and access policies are in `policies/`.
