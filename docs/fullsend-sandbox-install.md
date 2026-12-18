# OCE installation in Fullsend

The trusted runner creates two disposable hyp0 gateways, provisions the OCE
Keycloak client and seeds the Kubernetes Secrets. It gives the fullsend gateway
the Kubernetes bearer credential as an OpenShell provider. The Fullsend agent
receives a placeholder, a non-secret external gateway descriptor and public OIDC
settings. The agent runs `install-oce.sh` in the sandbox. Its API helper calls
and database initialization use short-lived Kubernetes Jobs. The sandbox fetches
the public OCE source at the revision in the image label and compiles `occ`.
The runner deletes the installation and gateways independently of the agent.

The fullsend gateway is placed on hyp0-spoke2, which has outbound IBM VPC rules
for the oce-test API port. The external gateway uses the regular non-Kata placement.
The external gateway must accept OCE's sandbox pod labels and provide its workspace.
A manual sandbox test completed the agent turn after configuring a throwaway
workspace; the automated Fullsend workflow has not yet verified this condition.

The initial Fullsend path runs one attempt and does not apply model-generated
patches. SSO user pre-authorization is rejected in sandbox mode until the runner
can resolve those identities without passing Keycloak credentials to the agent.
The sandbox's Kubernetes credential can still read seeded Secrets: the proxy
hides the bearer itself, but is not a substitute for narrower Kubernetes RBAC.
The pinned public sandbox image must remain available, and changes to the
fixed oce-test API endpoint require a reviewed provider profile update.
