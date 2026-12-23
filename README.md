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

## Issue-driven compatibility tests

The revised workflow is disabled until `OCE_WORKFLOW_V2` is set to `true`.
A maintainer opens the OCE test issue form, optionally chooses an image channel
or commit, and adds `agent/oce-test`. GitHub Actions queues runs for the shared
cluster. Each run uses its own `fs<run-id>` resource prefix. The workflow reuses
the `oce-tests` Fullsend gateway, creates a separate OpenShell gateway for the
OCE test, and runs a fixed installer command in its sandbox. A passing test also creates an OCE agent and sends a fresh challenge.

On an installer failure the Fullsend fixer may propose an `install-oce.sh` patch.
The workflow creates a separate candidate commit and retests it, up to three
attempts. It records the latest result per issue in `results/index.json` through
one draft PR. A passing fix is a parent of the result commit; a fix that did not
pass is linked in the issue instead. The workflow reports only sanitized fields.
The cluster and reusable Fullsend gateway are kept. Uncertain cleanup stops a
retry; the shared admission policy must already match the checked-in policy.
Envoy DNS access and SCC permissions are limited to the test's own proxy and
are removed with the test resources.

The queue uses GitHub Actions concurrency (`queue: max`), with up to 100 pending
runs. Jobs that are interrupted or fail cleanup may need manual reconciliation.
Automatic merge remains disabled until a required, app-bound check verifies the
recorded result against the exact PR head and base. Setup credentials are described
in `docs/setup-credentials.md`.

Maintainers can dispatch the workflow from its development branch using
`validation_mode` and an already-authorized issue. In that mode the result PR
targets the development branch, not `main`.
