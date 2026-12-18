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
3. The run makes two new gateways on hyp0, installs OCE with the prefix
   `fs<issue>` from a fullsend sandbox on one of them, posts the report on the issue, and deletes the install and the
   gateway (unless the form asks to keep them). A status comment on the issue
   shows progress while it runs.
4. When the install and its tests pass and the install is deleted, the issue
   is closed as completed ("Done"). A failed run stays open. To run a closed
   issue again, reopen it and add the label again.

### How a run works

![How a run works: start, gateways on hyp0, install from a fullsend sandbox, finish, and where things live](docs/pipeline.svg)

A run makes one install attempt. The sandbox gets a narrow, 2-hour token
that cannot read the seeded Secrets. When the install fails, the agent names a
cause and can propose a patch. The runner checks the patch with
`scripts/guard-patch.sh` and, after the install is deleted, opens it as a draft
pull request. The patch never runs on the runner. Setup: `docs/setup-credentials.md`. Design:
`docs/plan-fullsend-agent.md`. Tests without a cluster: `bash tests/run.sh`.
The run logs of this public repository are public; secrets are masked.
