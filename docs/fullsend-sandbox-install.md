# OCE installation in Fullsend

The trusted runner reuses the configured `oce-tests` Fullsend gateway, creates a
separate OpenShell gateway for the OCE test, provisions the OCE Keycloak client,
and seeds the Kubernetes Secrets. A fixed command runs `install-oce.sh` in a
disposable sandbox on the test gateway. The sandbox receives a token placeholder,
a non-secret gateway descriptor, public OIDC settings, and approved network
exclusions. It does not receive the runner's credentials. The installer uses
short-lived Kubernetes Jobs for API helpers and database initialization, and
Helm's ConfigMap release store instead of reading Secrets. The runner deletes
the test installation and requests deletion of the test gateway; the shared
Fullsend gateway and cluster remain.

Helper Jobs create their egress policy before their input Secret, so the Pod
cannot start before the policy exists. Read-only API calls retry a failed helper
up to twice; writes are never replayed after an uncertain failure. Helper errors
report fixed failure and termination categories and a bounded exit code, not
private Job output.

## The sandbox's Kubernetes identity

The installer cannot read the seeded Secrets (`occ-openshell-oidc`,
`oce-enmaas-seed`, `occ-oidc-login`, `occ-private-listener-tls`). Three layers
enforce that:

1. **RBAC.** The token belongs to the ServiceAccount `fs<n>-installer`. It has a
   Role and RoleBinding in `fs<n>-system`, `fs<n>-db` and `fs<n>-bridge` only.
   Secrets: create, update, patch and delete. No get, list or watch. No
   `pods/exec`, `pods/attach`, `pods/portforward` or `services/proxy`. Pods and
   pod logs are read-only. Outside those namespaces it has a few reads, rights
   in `envoy-gateway-system`, and limited cluster-wide rights for the tenant
   namespaces OCE creates (RoleBindings and NetworkPolicies, `bind` only on the
   chart's three tenant ClusterRoles and the `nonroot-v2` SCC role).
2. **Admission policy.** `policies/oce-installer-guard.yaml` holds two
   ValidatingAdmissionPolicies. They apply only to the installer's username.
   The first rejects a workload (Pod, Deployment, StatefulSet, DaemonSet,
   ReplicaSet, ReplicationController, Job, CronJob) that mounts or references a
   seeded Secret, unless every image is a digest-pinned OCE controller or
   runtime image and there is no command override (only the chart's own `args`
   are allowed). The second keeps RoleBinding and NetworkPolicy writes inside
   the run's own namespaces and labelled OCE tenant namespaces, with fixed
   roles and subjects. Both fail closed.
3. **Runner work.** Everything cluster-wide is done by the runner with its own
   token, before the sandbox starts: the three namespaces, node labels, SCC
   bindings, the shared DNS NetworkPolicy, the admission policies, and the
   chart's cluster-scoped objects (ClusterRoles, ClusterRoleBindings, the
   `oce-installation-secrets-*` namespace and its Roles), which Helm adopts.
   `scripts/sandbox-identity.sh` does this (`prepare`, `chart-scope`, `verify`,
   `cleanup`). The token lasts 2 hours. The runner deletes the ServiceAccount
   and every object labelled `oce-test-install=<prefix>` at cleanup.

`install-oce.sh` never reads a Secret in sandbox mode, and `scripts/guard-patch.sh`
rejects patches that would (get/describe/edit Secret, exec, port-forward,
`--token`, `--as`, changing `HELM_DRIVER`).

After the sandbox finishes, the runner (admin token) runs `post-sandbox`,
`model-source` and `agent`. The EnMaaS key is only used there, so the sandbox
never needs `oce-enmaas-seed`.

The protected runner performs the post-sandbox model-source setup and agent
challenge. Confirmed installer or agent deployment failures can be sent as
sanitized diagnostics to the separate Fullsend fixer. A guarded installer patch
is committed independently and tested in a fresh attempt, up to three attempts.
The protected runner's verification code remains pinned to the base commit.
SSO user pre-authorization and the `agent-routes` step are not supported in
sandbox mode. The pinned sandbox image and fixed test API provider profile must
remain available.

## Known limits of the narrow identity

- OCE's own pods can read the seeded Secrets they are given. The installer can
  start OCE's pinned images only; it can not start anything else with them.
- The sandboxed installer controls OCE's `installation.yaml`. A malicious
  candidate could direct OCE to send an OIDC secret to another host (for example,
  through a token URL).
- Pod logs are readable. Anything OCE writes to its logs is visible.
- The installer can list ClusterRoles, ClusterRoleBindings, Namespaces and
  Services (names and metadata, no Secret data).
- Pods made by controllers are not checked by the policy; only direct creates by
  the installer are. Its right to write Deployments and Jobs is what the
  workload rule covers.
- The admission policies need Kubernetes 1.30 or newer. The runner refuses to
  start without them.
- Helm 4 applies server-side by default; the sandbox install uses
  `--server-side=false` so it only reads the adopted objects.
- The runner phase requires a valid OpenShell service account for the external
  gateway; a passing run must complete the agent challenge and cleanup.

## Agent failure diagnostics

When the agent stage fails, the runner extracts a bounded `agent_diagnostics`
object with the installer phase, recognized provisioning and deployment codes,
model-probe category, turn status, and helper Job failure and termination
categories. Unknown or malformed fields become `unknown` (or `-1` for an
unavailable exit code). Provider messages, request bodies, raw pod logs,
credentials and agent replies are never included in the object. Fullsend's
result schema constrains its fields and the runner allowlists them again before
adding the object to the run report. No diagnostics are emitted on a passing
agent stage. These categories narrow a failure; they do not guarantee its cause
can always be determined.
