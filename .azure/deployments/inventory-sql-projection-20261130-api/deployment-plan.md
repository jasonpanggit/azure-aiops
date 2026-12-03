# Inventory SQL Projection API Release

> **Status:** Validated

## 1. Target and scope
- Target: Azure Container App `aiops-dev-api`, container `api`.
- Deployment ID: `inventory-sql-projection-20261130-api`.
- Setup: `web/.env.local`; tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`, subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, resource group `aiops-dev-rg`,
  Australia East, app `aiops-dev-api`, container `api`.
- The app is Terraform-managed, but Terraform requires a sensitive live
  environment snapshot and may make unrelated changes; use the existing
  Container Apps revision-copy path and reconcile its image pin after rollout.
- Authorized: build and deploy the reviewed SQL projection fix to the API and
  publisher Job, route API traffic to the new API revision, run one manual
  publication, and verify product/domain/graph outcomes. User input:
  "authorized granted". Preserve all API settings, references, identities,
  ingress, and existing one-revision traffic until the candidate is healthy.

## 2. Current state and recovery
- Current image and sole active revision:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`,
  revision `aiops-dev-api--fence-20261130-01`, Healthy/Provisioned, traffic
  100%, mode Multiple. The revision was previously verified ready with
  `/health` and `/ready` HTTP 200.
- Managed identity: existing `aiops-dev-apps-id`, plus attached Data Agent
  OBO and inventory trigger identities; registry binding remains the existing
  apps identity and `aiopsdevacr7h0ih3.azurecr.io`.
- The revision has four secret-backed environment references and no
  `AIOPS_GATEWAY_ASSERTION` environment name. The image-copy request preserves
  the existing references and settings; do not read, record, or resubmit
  secret values.
- Before promotion, rollback traffic to the prior healthy revision if the
  candidate fails. After the new product is published, do not roll back to
  the prior SQL verifier; hold writes and prepare a compatible replacement.

## 3. Candidate and change
- Source: current reviewed `src/intelligence/inventory/sql_generation.py`,
  SHA-256 `726e683b3658a86a106a07c7f677229f22308ace8112003cccf9883a4a2a9c86`.
  Minimal ACR overlay Dockerfile SHA-256
  `01f768ec327cbe9f88ffbaccccd9677913784f110a97af32f14dec4e13c5ec3f`.
- Build tag `inventory-sql-projection-api-20261130-01`, ACR Task `cr8c`,
  pinned base is the currently serving API digest above, platform
  `linux/amd64`. Immutable candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:87a2efc151bb5cc8cfa8c85d35c9064d9e27e774f88ba4f63d04622166aee60f`.
- Candidate checks: focused inventory SQL/publication/domain/graph tests
  passed; Ruff passed. Exact image accepts Fabric's SQL-visible projection,
  rejects an omitted required SQL column, and imports
  `FabricSqlInventoryGenerationVerifier` and the API product reader.
- Use `az containerapp revision copy` from the only active healthy revision,
  with container `api`, the immutable candidate digest, and a fresh suffix.
  Then explicitly route 100% to the candidate after the publisher update;
  preserve the original ingress and all app settings.

## 4. Prerequisites and authorization
- Context matches the setup. ACR verified the digest and `amd64` platform;
  the exact-image API import/projection smoke checks passed.
- User approved building/deploying both candidates, API routing, and one
  manual Job execution. No credential grant, identity/RBAC or schedule change
  is authorized.
- Confirm registry access, capacity, current revision/traffic and candidate
  health immediately before mutation. Keep the candidate at 0% until the Job
  image update succeeds.

## 5. Validation plan
- [x] All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity and policy.
- [x] 5. Verify revision routing, workload correctness, coexistence and rollback.
- [x] Setup and Azure CLI context agree; exact immutable candidate is
  `linux/amd64`, with focused tests, Ruff, API reader import and projection
  checks completed.
- [x] Recheck identity/registry, capacity, current revision, traffic, and
  rollback before staging and cutover.
- [ ] Complete the named `azure-validate` workflow and preserve its plan hash.

## 6. Deployment and verification
- Stage using the named candidate image update; verify the new revision is
  healthy and `/health` and `/ready` return 200 while current traffic remains
  100% on the previous revision.
- After successful Job image update, set the API candidate to 100%; verify
  routing and API inventory reads. The authorized publication test follows
  this cutover.

## 7. Validation Proof
Read-only target and candidate validation completed 2026-11-30 between
10:15Z and 10:43Z; no Azure resources or traffic were changed during
validation.

- Commands and sanitized results:
  - `az account show`: setup tenant and subscription match.
  - `az containerapp show -g aiops-dev-rg -n aiops-dev-api` (selected
    environment, identity, revision mode fields): `aiops-dev-cae`,
    `aiops-dev-apps-id`, Multiple.
  - `az acr task show-run -r aiopsdevacr7h0ih3 --run-id cr8c`: Succeeded,
    Linux/amd64, finished `2026-11-30T10:29:43Z`.
  - `az acr manifest show-metadata -r aiopsdevacr7h0ih3 -n
    aiops-api@sha256:87a2efc151bb5cc8cfa8c85d35c9064d9e27e774f88ba4f63d04622166aee60f`:
    exact planned digest, Linux/amd64.
  - `az role assignment list --scope <registry-resource-id>
    --include-inherited` filtered to both attached principal IDs: each has
    `AcrPull`, `condition: null`, at the registry scope.
  - `azmcp policy assignment list --scope <resource-group-id>` showed the
    tenant-root governance initiatives and subscription Defender initiatives.
    `MCAPSGovDenyPolicies` contains VM, AKS, VMSS, Azure OpenAI, Sentinel,
    SQL/SQL MI and Key Vault policies, but no `Microsoft.App` policy.
    `MCAPSGovDeployPolicies` targets other resource types. The root
    `Block Azure RM Resource Creation` policy denies only listed Classic
    resource types; the West Europe restriction does not match Australia
    East. The assigned Microsoft cloud security benchmark contains 216
    definitions and none has a direct Deny effect. Resource-level policy-state
    queries returned no entries for this app. No applicable policy blocker
    was found for this existing app's image-only revision update.
  - `az containerapp env workload-profile list -g aiops-dev-rg -n aiops-dev-cae`:
    `api-d4` current 1, minimum 0, maximum 5. `az monitor metrics list` for
    `NodeCount` over the previous hour returned 1 for every five-minute
    sample. `EnvCoresQuotaUtilization` had no samples; no saturation evidence
    was observed, and live candidate staging remains the definitive capacity
    check.
- `az account show` matched the setup tenant and subscription.
- `az containerapp show` and `az containerapp revision list` confirmed
  Multiple mode, current API digest `sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`,
  sole active healthy revision `aiops-dev-api--fence-20261130-01`, and
  100% traffic to that revision.
- The app template has four secret-reference entries and no
  `AIOPS_GATEWAY_ASSERTION` environment name. No environment values were
  inspected or recorded. Installed Container Apps extension `1.3.0b5`
  uses `set_up_from_revision` and updates the existing named container.
  The normal revision-copy route preserves the current container template
  and secret references; it does not enter the YAML path that retrieves
  secret values. Do not pass `--yaml`.
- `az containerapp show` confirms the app uses managed environment
  `aiops-dev-cae`, Multiple revision mode, and attached identity
  `aiops-dev-apps-id`. At the registry resource scope,
  `az role assignment list --include-inherited` returns that principal's
  unconditional `AcrPull` (`condition: null`). The ACR uses
  `LegacyRegistryPermissions`, with public network access enabled. The
  `api-d4` profile is configured for 0–5 nodes, currently at 1; environment
  `NodeCount` was 1 throughout the last-hour five-minute samples. No identity
  or policy changes are needed.
- Effective inherited policy assignments were enumerated as recorded above;
  no applicable deny or modify policy was found for this update.
- ACR Task `cr8c` finished `Succeeded` at `2026-11-30T10:29:43Z`; registry
  metadata reports digest
  `sha256:87a2efc151bb5cc8cfa8c85d35c9064d9e27e774f88ba4f63d04622166aee60f`,
  platform `linux/amd64`, with runtime dependency on the current serving API
  digest. The image passed the exact-image projection test and API
  product-reader imports. Focused host tests and Ruff passed, including
  nested-field projection, unexpected omission, schema mismatch and tampered
  Delta integrity checks.
- `az acr manifest show-metadata` and `az acr task show-run` independently
  matched the planned immutable digest and successful build. Exact-image
  testing is not a live readiness check; candidate health will be checked
  after staging.
- Candidate staging will create revision suffix `sqlproj-20261130-01` from
  the sole active healthy revision, keep current traffic pinned at 100%, and
  route to the candidate only after the Job image update succeeds.
- This is bounded pre-deployment evidence; live candidate health and API
  behavior must still be verified after staging and after traffic routing.
