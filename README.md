# oce-tests

Scripts and notes for testing OpenClaw Enterprise (OCE) releases on an
OpenShell gateway run by HyperShell.

## Compatibility results

Open the [live results dashboard](https://rh-amarin.github.io/oce-tests/).
It updates when results are merged into main. To run it locally, use
`python3 -m http.server 8000 --bind 127.0.0.1 --directory results` and visit
[localhost](http://127.0.0.1:8000/). You can also download the HTML, open it
directly and select [index.json](results/index.json) when prompted.

The chart and filters show the latest published result per issue. Select a bar
or issue number to inspect the tested commit, workflow run, retries and repair
highlights. Validation fixtures and unpublished runs are excluded.
The Images column identifies custom builds and prebuilt images when recorded;
older results without that information are marked “Not recorded.”

The UTC start and elapsed seconds cover the test and repair step, including
verification and retries. They exclude queueing, final cleanup and publication.
For issues 44 through 110, these times come from Actions step metadata and
retry counts come from issue reports. Retry counts exclude the initial attempt.
Findings use fixed stage and verification labels. No model replies are published.

Input and output tokens and USD costs are summed only when reported by the
OCE turns, native repair response or Fullsend repair summary. Partial usage
covers only available counters. Missing amounts are null, never estimated
from a rate card. These figures are diagnostic, not a billing statement.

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

Set `OCE_WORKFLOW_V2=true` to enable the issue-triggered workflow.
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
Set `OCE_AUTO_MERGE=true` to enable the protected merge gate. It verifies the
recorded result, exact PR head and base, required checks, issue authorization,
and cleanup before merging. See [the workflow diagram](docs/fullsend-wiring.md)
and [credential setup](docs/setup-credentials.md). A merged result PR is final
for its issue; open a new issue for another test.

### Opt-in custom image builds

For the native workflow, set **Build custom OCE images** to `yes` and supply
an OCE commit. The trusted coordinator starts a temporary privileged build Job
on `oce-test` and pushes both images to Quay. A separate unprivileged cluster
Job inspects their digests and revision before the installer tests them.
The issue and result PR identify the images and source revision. The Job uses
HTTPS Debian mirrors, a pinned CA bundle and an explicit Node heap limit. It
removes its namespace and registry credential after the build; uncertain
cleanup blocks publication. `no` (the default) uses upstream images and never
falls back to a build. The Job requires the `QUAY_USERNAME` and `QUAY_PASSWORD`
secrets in the protected `oce-test` environment.

### Native OpenShell agent

Open the same issue form and have a human writer add **`oce/native`** alone.
Use **OCE image channel** for a tag (default `latest`) or **OCE commit**
for a revision. The run reads the actual server version from HyperShell.
The two trigger labels are mutually exclusive. Removing authorization
blocks subsequent attempts and merge. `OCE_TEST_ENABLED=false` stops both
paths. Dispatch with `native_gate_only=true` tests authorization only.

The native path uses the same protected `oce-test.yml` workflow on main,
queue and CI Trust account. It creates separate trusted and test gateways. It skips Fullsend installation,
shared gateway setup, triage, Vertex and the Fullsend fixer. The historical
`install-fullsend.sh` filename and the OpenShell policy/profile files under
`.fullsend` are shared with the existing controller. They invoke OpenShell
directly. The cluster and reusable gateway remain in place.

The GitHub-hosted runner launches a trusted OpenShell sandbox. Its scripts recheck GitHub approval directly, request isolated installation and repair, coordinate retries and verify the OCE agent. The trusted sandbox creates a temporary OpenShift Job for each OpenShell CLI launch. Actions provisions the gateways, supplies credentials, verifies cleanup and publishes the result. Only an
eligible installation or verification failure triggers the repair agent. A successful install
must still pass two real OCE agent turns, including a fresh challenge.
The trusted sandbox configures the real EnMaaS key in OCE on every native run,
including validation and repair candidates. Only the repair agent uses
a temporary inference proxy.

[Read the native workflow guide and swimlane diagram](docs/native-automation.md)
for execution locations, identities, permissions, retry limits and merge rules.

The native run always requests deletion. A verified result uses the
existing one-PR branch and protected merge gate when `OCE_AUTO_MERGE=true`.
Reports include the challenge hash and tested SHA. The later results
commit changes only `results/index.json`.
Installer changes additionally need human review because future trusted
jobs execute the merged installer with privileged credentials. Use a new
issue after closing a result PR. For isolated validation set the form field
**Planted test bug** to `yes` for render or `verification` for step 04. The fixture lives only in a local candidate
history and publication and merge are disabled.
