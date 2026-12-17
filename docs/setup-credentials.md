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

## 2. hyp1 gateway service account

Secret: `OCE_GATEWAY_SA_JSON`.

1. Use the file `install-oce.sh` already reads (`~/.config/hypershell/oce-test-sa.json`).
2. Check its scope: role `openshell-admin` on gateway `oce-test` only.
3. Store it: `gh secret set OCE_GATEWAY_SA_JSON --env oce-test --repo rh-amarin/oce-tests < ~/.config/hypershell/oce-test-sa.json`
4. A new service account is a write on hyp1. Only a person does that, with `hsctl create serviceAccount` and a private `HYPERSHELL_CONFIG`. Check the saved URL before the write.
5. Rotate when oce-test is rebuilt, or every 90 days.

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

The fixer runs through hosted fullsend on a throwaway hyp0 gateway (option A).
The steps are in `docs/fullsend-wiring.md`. In short:

1. hyp0 imports the PlatformServiceAccount `oce-fixer` from `.hypershell/`.
2. Secret `OCE_VERTEX_SA_KEY` (Vertex service-account key) and variables
   `OCE_VERTEX_PROJECT_ID`, `OCE_VERTEX_REGION`.
3. Set the variable `OCE_FIXER_ENABLED=true`.

The key goes only to the gateway's provider. The sandbox gets a placeholder
token and the redacted log. It gets no install secret.

`scripts/fixer-claude.sh` (Claude Code on the runner with an API key) stays as a
fallback for local runs: `OCE_FIXER_CMD="bash scripts/fixer-claude.sh"`.

## 7. First runs

1. With `OCE_FIXER_ENABLED=false`, open a test issue and add the label. Expect PASS or FAIL in one round, a report, and the install deleted.
2. Ask a read-only collaborator to add the label. Nothing must run.
3. Turn the fixer on. Break a step on a branch copy to see a fix and a learning PR (test plan T8).
