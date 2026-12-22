# OCE installation in Fullsend

The trusted runner creates two disposable hyp0 gateways, provisions the OCE
Keycloak client and seeds the Kubernetes Secrets. It gives the fullsend gateway
a narrow Kubernetes bearer credential as an OpenShell provider (see "The
sandbox's Kubernetes identity"). The Fullsend agent receives a placeholder, a
non-secret external gateway descriptor and public OIDC settings. The agent runs
`install-oce.sh` in the sandbox. Its API helper calls and database
initialization use short-lived Kubernetes Jobs. The sandbox fetches the public
OCE source at the revision in the image label. It installs the chart with
`helm install` (release store: ConfigMaps) instead of `occ installation
install`, because `occ` insists on reading Secrets. The runner deletes the
installation and gateways independently of the agent.

Helper Jobs create their egress policy before their input Secret, so the Pod
cannot start before the policy exists. Read-only API calls retry a failed helper
up to twice; writes are never replayed after an uncertain failure. Helper errors
report fixed failure and termination categories and a bounded exit code, not
private Job output.

## The sandbox's Kubernetes identity

The agent can not read the seeded Secrets (`occ-openshell-oidc`,
`occ-oidc-login`, `occ-private-listener-tls`; the old `oce-enmaas-seed` remains denied but is no longer seeded). Three layers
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
never needs `oce-enmaas-seed`, which is not seeded.

The fullsend gateway is placed on hyp0-spoke2, which has outbound IBM VPC rules
for the oce-test API port. The external gateway uses the regular non-Kata placement.
The external gateway must accept OCE's sandbox pod labels and provide its workspace.
The protected Fullsend workflow created the workspace and completed the agent turn,
agent routes, and OIDC in run 50325808988.

The initial Fullsend path runs one attempt and does not apply model-generated
patches. SSO user pre-authorization is rejected in sandbox mode until the runner
can resolve those identities without passing Keycloak credentials to the agent.
The `agent-routes` step is not supported in sandbox mode.
The pinned public sandbox image must remain available, and changes to the
fixed oce-test API endpoint require a reviewed provider profile update.

## Known limits of the narrow identity

- OCE's own pods can read the seeded Secrets they are given. The installer can
  start OCE's pinned images only; it can not start anything else with them.
- The agent controls OCE's `installation.yaml`. OCE could be told to send the
  OIDC secret to a host the agent chooses (for example a token URL).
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
- The runner phase (`post-sandbox`, `model-source`, `agent`) has unit-test and
  review coverage only. A live run needs a valid OpenShell service account for
  the external gateway.

## Agent failure diagnostics

When the agent stage fails, the sandbox returns a bounded `agent_diagnostics`
object with the installer phase, recognized provisioning and deployment codes,
model-probe category, turn status, and helper Job failure and termination
categories. Unknown or malformed fields become `unknown` (or `-1` for an
unavailable exit code). Provider messages, request bodies, raw pod logs,
credentials and agent replies are never included in the object. Fullsend's
result schema constrains its fields and the runner allowlists them again before
adding the object to the run report. No diagnostics are emitted on a passing
agent stage. These categories narrow a failure; they do not guarantee its cause
can always be determined.
