# OCE installation in Fullsend

The trusted runner creates two disposable hyp0 gateways, provisions the OCE
Keycloak client and seeds the Kubernetes Secrets. It gives the installer gateway
the Kubernetes bearer credential as an OpenShell provider. The Fullsend agent
receives a placeholder, a non-secret target gateway descriptor and public OIDC
settings. The agent runs `install-oce.sh` in the sandbox. Its API helper calls
and database initialization use short-lived Kubernetes Jobs. The sandbox fetches
the public OCE source at the revision in the image label and compiles `occ`.
The runner deletes the installation and gateways independently of the agent.

The installer gateway is placed on hyp0-spoke2, which has outbound IBM VPC rules
for the oce-test API port. The target gateway uses the regular non-Kata placement.
The target gateway must accept OCE's sandbox pod labels and provide its workspace.
The protected Fullsend workflow created the workspace and completed the agent turn,
agent routes, and OIDC in run 50325808988.

The initial Fullsend path runs one attempt and does not apply model-generated
patches. SSO user pre-authorization is rejected in sandbox mode until the runner
can resolve those identities without passing Keycloak credentials to the agent.
The sandbox's Kubernetes credential can still read seeded Secrets: the proxy
hides the bearer itself, but is not a substitute for narrower Kubernetes RBAC.
The pinned public sandbox image must remain available, and changes to the
fixed oce-test API endpoint require a reviewed provider profile update.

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
