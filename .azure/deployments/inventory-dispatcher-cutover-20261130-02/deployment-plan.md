# Inventory Dispatcher Cutover

> **Status:** Deployed

## 1. Target and scope
- Recipe: Existing Container App image/traffic release
- Deployment ID: `inventory-dispatcher-cutover-20261130-02`
- Target: `aiops-dev-api`, container `api`, resource group `aiops-dev-rg`,
  Australia East, subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`,
  tenant `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Scope: retire the incompatible active API revisions and route 100% of
  configured API traffic to the staged, corrected revision
  `aiops-dev-api--fence-20261130-01`. Execute only in coordination with the
  publisher Job update plan `inventory-publisher-20261130-01`: deactivate the
  old API revisions, update the Job image, then enable candidate API traffic.
- Excluded: APIM or gateway rollout, identity/secret/ingress configuration
  changes, Terraform apply, and a manual publisher Job execution. The
  separately approved scheduled Job image update may publish on its next
  scheduled run.
- Management/reconciliation: the API is represented by Terraform
  `azurerm_container_app.api`; its existing sensitive environment snapshot and
  secret references must not be read or resubmitted. Use traffic-only CLI
  routing and revision-specific deactivation; reconcile the Terraform
  revision setting before a future apply.
- Authorization basis: the user directed deprecation of the legacy writer
  and migration to the new writer, then said "proceed" after the exact
  coordinated cutover, brief interruption, revision retirements, Job image
  update and next scheduled publication were presented. This does not
  authorize a manual Job execution.

## 2. Current state and recovery
- The live Azure context matches the selected tenant and subscription.
- Revision mode is `Multiple` with external ingress. Current live state
  supersedes older rollout notes: `aiops-dev-api--gateway-mi-20261113`
  (legacy image `sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`)
  is active at 100%; `aiops-dev-api--0000022` (incompatible image
  `sha256:36718b0609ea79a4427932eeedf867415fc00a607d9074bf500e16af4680f56a`)
  is active at 0%; and corrected revision
  `aiops-dev-api--fence-20261130-01` is active at 0%.
- The corrected revision uses immutable image
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`.
  It is `Provisioned` and `Healthy`, has one running and ready replica with
  zero restarts, and returns HTTP 200 from both `/health` and `/ready`.
  Its provider freshness reports `stale`, which the API contract accepts as
  ready and which does not by itself block routing.
- The candidate's revision-specific hostname is directly reachable at 0%
  configured traffic. Traffic weights are not an ingress boundary. The two
  old revision hostnames must be deactivated to retire their direct writer
  paths; the external ingress configuration remains unchanged for existing
  consumers.
- Exact-image tests recorded in the staging plan passed 212 focused tests,
  95 preserved regression tests, static import/signature compatibility
  checks, and shared-filesystem source-lock contention tests. These establish
  bounded candidate evidence, not complete live API compatibility.
- An isolated exact-image test reproduced the serving legacy writer
  overwriting a newer publisher generation. No production occurrence or
  in-flight write has been demonstrated. App request telemetry is absent;
  per user direction, that absence is not treated as evidence of in-flight
  work or as a blocker by itself.
- The publisher Job currently uses legacy image `sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`,
  scheduled at `30 14 * * *` UTC. No active execution was observed; its
  image update is a prerequisite in the separate publisher plan.
- Recovery: do not route back to either incompatible API revision after the
  new writer has published data. If the corrected revision fails, keep the
  old writers inactive and stop/hold write-producing operations while a
  compatible replacement is prepared. No integrity-safe legacy rollback is
  claimed.

## 3. Candidate and change
- Candidate provenance: ACR build `cr7t`, tag
  `dispatcher-fence-20261130-01`, exact `linux/amd64` digest
  `sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`.
  The image and exact test evidence are documented in
  `.azure/deployments/inventory-dispatcher-20261130-fix-01/deployment-plan.md`.
- The candidate is already staged and verified at 0%; no image/template,
  secret, identity, registry, ingress, capacity, or environment update is
  part of this cutover.
- The traffic operation changes only the configured revision weights:
  `az containerapp ingress traffic set -g aiops-dev-rg -n aiops-dev-api --revision-weight aiops-dev-api--fence-20261130-01=100`.
- Retire both old active revisions with revision-specific actions:
  `az containerapp revision deactivate -g aiops-dev-rg -n aiops-dev-api --revision aiops-dev-api--gateway-mi-20261113`
  and
  `az containerapp revision deactivate -g aiops-dev-rg -n aiops-dev-api --revision aiops-dev-api--0000022`.
- The sequence intentionally causes a brief API interruption while the old
  revisions are retired and the Job image is updated. Do not route candidate
  traffic until the separate Job image update succeeds.

## 4. Prerequisites and authorization
- Immediately before execution, recheck plan hashes, Azure context, active
  revisions, traffic, candidate digest/health, Job execution state, registry
  access, and policy. Do not inspect or resubmit protected environment values.
- Keep the attached identities, ACR bindings, API template, ingress, and
  scheduled Job configuration unchanged.
- Approval recorded: user message "proceed" on 2026-11-30, following
  presentation of the exact coordinated rollout and its interruption and
  scheduled-publication effects. Manual publisher execution remains excluded.

## 5. Validation plan

## All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity and policy.
- [x] 5. Verify revision routing, workload correctness, coexistence and rollback.
- [x] Confirm both legacy revisions are the only active incompatible API
  writers; verify the publisher Job update plan is validated and ready.
- [x] Verify traffic-only and revision-deactivation command shapes; confirm
  no configuration or secret values are resubmitted.
- [x] Recheck registry access, capacity, policy, and recovery conditions.
- [x] Confirm approval for the planned brief interruption and exact revision
  retirement.

## 6. Deployment and verification
- [x] Deactivated both old revisions, then updated the publisher Job image
  under its validated plan before routing candidate traffic.
- [x] Verified the candidate digest, `Healthy` state, `/health` and `/ready`
  HTTP 200, and traffic weight 100%. Both old revisions are inactive and
  their revision-specific hosts return 404.
- [x] No production publication or manual Job execution occurred during
  cutover. The next scheduled Job execution is handled by the separate Job
  plan; runtime publication verification remains pending that execution.
- [x] Reconciled the ignored local `infra/terraform/terraform.tfvars` pins to
  the verified API digest and active revision suffix so a future ordinary
  Terraform apply does not target the retired revision. No Terraform plan or
  apply was run.
- Post-deployment evidence: `deployment-result.json`.

## 7. Validation Proof

Read-only candidate and rollout validation completed 2026-11-30 between
08:06Z and 08:09Z. No traffic, revision, Job, or production data was changed.

- `az account show --query '{subscription:id,tenant:tenantId,name:name}' -o
  json` matched `AZURE_SUBSCRIPTION_ID` and `AZURE_TENANT_ID` in
  `web/.env.local`.
- `az containerapp show -g aiops-dev-rg -n aiops-dev-api` and
  `az containerapp revision list -g aiops-dev-rg -n aiops-dev-api` confirmed
  Multiple mode, external ingress, configured traffic 100% to
  `aiops-dev-api--gateway-mi-20261113`, and exactly the two legacy active
  revisions plus the corrected active candidate at 0%. The candidate and
  legacy revision are Provisioned/Healthy; the old `--0000022` revision is
  also active and Healthy at 0%.
- `az containerapp revision show` confirmed the corrected digest on
  `aiops-dev-api--fence-20261130-01`. Direct HTTP GETs to candidate and serving
  revision `/health` and `/ready` returned 200. Candidate readiness reports
  `stale`, which the API readiness contract accepts. No `latest` traffic rule
  is configured.
- `az acr manifest show-metadata` confirmed the candidate
  `sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`
  is `linux/amd64`. ACR runs `cr7u`, `cr83`, `cr84`, `cr88`, and `cr89`
  reported `Succeeded`; exact-image focused, regression, signature/import
  compatibility, and shared-source-lock evidence is recorded in the staging
  and publisher evidence plans.
- `az role assignment list` confirmed the attached `aiops-dev-apps-id` has
  unconditional registry-scoped `AcrPull`. The `api-d4` workload profile is
  configured with a maximum of five nodes; the staged candidate already has
  a healthy running replica. Resource-group and API policy assignment queries
  returned no assignments.
- `az containerapp revision deactivate --help` and
  `az containerapp ingress traffic set --help` confirmed the exact
  revision-specific deactivation and explicit revision-weight operations.
  These operations modify revision activity or traffic only; they do not
  resubmit app template, environment, secret, identity, registry, or ingress
  values.
- The companion Job update plan is now Validated. Its image, schedule,
  registry access and no-active-execution checks are recorded there. The next
  scheduled time at validation was
  14:30 UTC. `aiops-dev-capacity` was Active. The publisher plan must be
  validated before execution; the API deactivation and Job update order is
  preserved below.
- An isolated exact-image Delta test reproduced the old API writer
  overwriting a newer publisher generation. The corrected publisher and
  dispatcher shared-source-lock test succeeded. These are bounded test
  results, not evidence of a production overwrite or a full live publication.
  `AppRequests` telemetry is absent; consistent with user direction, this is
  not treated as proof of in-flight work or as a blocker. No in-flight API
  write is claimed to have been ruled out.
- Recovery does not route traffic back to either incompatible writer after
  the publisher has written. If the corrected candidate fails, keep the old
  revisions inactive and hold write-producing operations while preparing a
  compatible replacement. No manual publisher execution was performed.
