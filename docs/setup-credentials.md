# One-time setup

Everything the workflow needs, in order. Secrets go into the GitHub environment
`oce-test` of this repository. Never paste a secret into an issue, a PR, a chat
or a file in this repository.

Set a secret from a file without showing it:

```bash
gh secret set NAME --env oce-test --repo rh-amarin/oce-tests < FILE
```

## 0. Repository settings

1. Settings > Environments > New environment `oce-test`. Deployment branches: `main` only. No required reviewers (runs are automatic).
2. Settings > Branches: protect `main`. Require a pull request, one approval, CODEOWNERS review, and the `Checks` workflow.
3. Create the labels: `agent/oce-test`, `agent/needs-cleanup`, `agent/reviewable-code`, `agent/keep-install` (a run with "Keep the install: yes" also creates it).
4. Variables (Settings > Secrets and variables > Actions > Variables):

| Variable | Value |
|----------|-------|
| `OCE_TEST_ENABLED` | `true`. Set `false` to stop all runs (kill switch). |
| `OCE_FIXER_ENABLED` | `false` at first. `true` turns the fixer on. |
| `OCE_SOURCE_REPO` | `owner/name` of the OCE source repository |
| `OCE_DEADLINE_SECONDS` | `1800` (30 minutes) |
| `KEYCLOAK_URL`, `KEYCLOAK_REALM` | The Keycloak and realm of step 3 |

## 1. oce-test cluster access

Secrets: `OCE_TEST_API_URL`, `OCE_TEST_TOKEN`. `OCE_TEST_CA` is optional: leave it
unset. The IBM public endpoint has a publicly trusted (DigiCert) certificate. The
`ca.crt` in the ServiceAccount Secret is the in-cluster CA and does not sign it
(checked 2026-12-17: using it fails with "certificate signed by unknown authority").

1. Get an admin kubeconfig in a private file:
   ```bash
   export KUBECONFIG=$HOME/.kube/oce-test-admin
   ibmcloud ks cluster config --cluster oce-test --admin
   ```
2. Create the account the workflow uses:
   ```bash
   kubectl create namespace fs-agent
   kubectl -n fs-agent create serviceaccount fs-agent
   kubectl create clusterrolebinding fs-agent --clusterrole=cluster-admin --serviceaccount=fs-agent:fs-agent
   kubectl -n fs-agent apply -f - <<'EOF'
   apiVersion: v1
   kind: Secret
   metadata:
     name: fs-agent-token
     annotations:
       kubernetes.io/service-account.name: fs-agent
   type: kubernetes.io/service-account-token
   EOF
   ```
3. Store the two values without printing them:
   ```bash
   kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}' | gh secret set OCE_TEST_API_URL --env oce-test --repo rh-amarin/oce-tests
   kubectl -n fs-agent get secret fs-agent-token -o jsonpath='{.data.token}' | base64 -d | gh secret set OCE_TEST_TOKEN --env oce-test --repo rh-amarin/oce-tests
   ```
4. Reachability (checked 2026-12-17): the public endpoint is on, `/version` answers, and the IBM account has no context-based restriction rules (`ibmcloud cbr rules`). GitHub-hosted runners can reach it. Re-check if someone adds CBR rules.
5. Scope: cluster-admin on oce-test only. It is needed because the script creates namespaces, RBAC and SCC bindings. oce-test is a throwaway cluster.
6. Rotate every 90 days: delete the Secret `fs-agent-token`, apply it again, repeat step 3.

## 2. OCE's account on hyp0

Secret: `OCE_HYP0_PSA_JSON`.

Each run makes a new gateway on hyp0 (as `oce-fixer`), gives this account `admin` on it, and builds OCE's credential from it. A service account cannot create gateway service accounts, so OCE needs this separate account with a client secret. It is a REST-created PlatformServiceAccount, made once by a person.

1. Use a private hsctl config, so other sessions are not affected:
   `export HYPERSHELL_CONFIG=$HOME/.config/hypershell/hyp0-oce.yaml`
2. Log in to hyp0: `hsctl login --url https://api.hyp0.infra.hypershell.app`. Check that `hsctl config` shows the hyp0 URL.
3. Create the account and write its bundle to a new 0600 file:
   `hsctl create platformServiceAccount --name oce-test-runner --description "OCE install test (rh-amarin/oce-tests)" --cost-center oce-tests --output-file ~/.config/hypershell/oce-test-runner.json`
4. Store it: `gh secret set OCE_HYP0_PSA_JSON --env oce-test --repo rh-amarin/oce-tests < ~/.config/hypershell/oce-test-runner.json`
5. The secret does not expire. Regenerate it if it leaks (`regenerate_secret`); disabling the account stops every run.

## 3. Keycloak service account

Secrets: `KEYCLOAK_ADMIN_CLIENT_ID`, `KEYCLOAK_ADMIN_CLIENT_SECRET`.

1. On your machine, load a Keycloak admin into the shell. Do not log the output:
   ```bash
   eval "$(./keycloak.sh admin-credentials)"
   ```
2. Create the service account `oce-tooling` (`manage-clients` and `view-users` on the realm). It prints export lines for its id and secret. Send them straight to `gh secret set`, not to the screen.
   ```bash
   ./keycloak.sh service-account
   ```
3. Unset the person's admin variables: `unset KEYCLOAK_ADMIN_USER KEYCLOAK_ADMIN_PASSWORD`.
4. Scope: `manage-clients` covers the whole realm. Prefer a realm used only for OCE tests.
5. Rotate every 90 days: regenerate the client secret in Keycloak, set the secret again.

## 4. EnMaaS model key

Secret: `ENMAAS_API_KEY`.

1. Ask the EnMaaS owners for a key just for these tests, with a quota or spend limit, for the model the test Agent uses.
2. `gh secret set ENMAAS_API_KEY --env oce-test --repo rh-amarin/oce-tests < key-file`
3. Rotate every 90 days or when the quota alarm fires.

## 5. GitHub App for the agent

Secrets: `OCE_AGENT_APP_ID`, `OCE_AGENT_APP_KEY`. Optional: `OCE_SOURCE_TOKEN`.

1. Create a GitHub App (here: `rh-amarin-oce-agent`, under your account: Settings > Developer settings > GitHub Apps). No webhook.
2. Repository permissions: Issues read and write, Pull requests read and write, Contents read and write, Metadata read. Nothing else.
3. Install it on `rh-amarin/oce-tests` only.
4. Generate a private key. Store the App id and the PEM as secrets.
5. The workflow mints a one-hour token per run, limited to this repository (`scripts/app-token.sh`).
6. Why not the built-in `GITHUB_TOKEN`: a PR it opens does not start the `Checks` workflow.
7. OCE source: if `OCE_SOURCE_REPO` is private, add a fine-grained token with Contents read on that repository only, as `OCE_SOURCE_TOKEN`. Rotate every 90 days.

## 6. Model access for the fixer

The Fullsend fixer reuses the configured `oce-tests` gateway on hyp0. The
runner obtains its gateway access through the `oce-fixer` PlatformServiceAccount;
`OCE_VERTEX_SA_KEY`, `OCE_VERTEX_PROJECT_ID`, and `OCE_VERTEX_REGION` configure
the gateway's Vertex provider. Installation credentials are not passed to the
fixer sandbox.

Fullsend's managed Triage agent runs separately in GitHub Actions. Its Vertex
access uses a repository-scoped Google workload identity, not the protected
`OCE_VERTEX_SA_KEY`. A Google Cloud project administrator can provision it with
the Fullsend CLI:

```bash
fullsend inference provision OWNER/REPO --project GCP_PROJECT_ID
```

The command creates a provider scoped to that repository and grants its
principal Vertex access. It requires permission to administer workload identity
pools and project IAM. See [Fullsend's inference setup](https://fullsend.sh/docs/guides/getting-started/getting-inference/)
for the current permissions and prerequisites. A repository administrator then
sets the returned provider resource name and project ID as GitHub Actions
secrets; the commands prompt for their values:

```bash
gh secret set FULLSEND_GCP_PROJECT_ID --repo OWNER/REPO
gh secret set FULLSEND_GCP_WIF_PROVIDER --repo OWNER/REPO
```

Open a test issue and check the Fullsend Actions run for Triage. A successful
OCE compatibility test alone does not verify this separate identity.

## 7. Enable the issue workflow and result merging

The issue trigger is enabled by the repository variable `OCE_WORKFLOW_V2=true`.
A human with write access must add `agent/oce-test` to an open issue. Manual
validation can use `workflow_dispatch` with an already authorized issue.

Automatic result merging is separately disabled until `OCE_AUTO_MERGE=true`.
Before enabling it, configure the `main` branch to require up-to-date branches,
enforce protection for administrators, and require the `checks` status from the
GitHub Actions app. The reporting app also needs **Administration: read** so the workflow can mint a
separate, repository-scoped read-only token for protection settings. The normal
reporting token does not request that permission. The merge gate checks these settings and fails closed if they are
missing or cannot be read. It also checks the authorized issue, exact tested
candidate and result head, required checks, and cleanup evidence.

A failed or inconclusive test stays in a draft result pull request. The workflow
retains the shared Fullsend gateway and requests deletion of each disposable
OCE test gateway after cleanup.
