# Azure Deployment Plan: Grouped Software SQL API Release

> **Status:** Ready for Validation

Generated: 2026-12-03T00:33:51+08:00

---

## 1. Project Overview

**Goal:** Replace the failed grouped-software SQL candidate with a corrected
immutable API image that includes its runtime dependency closure, verify its
direct-revision behavior and populated parity, and cut over only if all
release gates pass. A revised candidate digest requires renewed approval
before validation or any Container App mutation.

**Path:** Modernize Existing — scoped image-only release to the existing API
Container App.

## 2. Requirements

| Attribute | Value |
|-----------|-------|
| Classification | Development |
| Scale | Small — one existing API container and one revision |
| Budget | Cost-Optimized — no capacity increase; deactivate one older revision |
| **Subscription** | ME-MngEnvMCAP448721-pangj-1 (`890c9bfc-d09c-4143-9ce5-465e75e3eecc`), confirmed by the existing rollout authorization |
| **Location** | Australia East (`australiaeast`), confirmed by the existing rollout authorization |

## 3. Components Detected

| Component | Type | Technology | Path |
|-----------|------|------------|------|
| AIOps API | API | Python 3.11+, FastAPI, Container image | `src/api/`, root API image |
| AIOps Workbench | Frontend (unchanged) | Next.js 14, React 18 | `web/` |
| Existing deployment | Container Apps | API app `aiops-dev-api`, environment `aiops-dev-cae` | `infra/terraform/container_apps.tf` |

Only the existing API image is in scope. The web app, Fabric, Foundry, jobs,
identities, secrets, networking, and Terraform infrastructure are unchanged.

## 4. Recipe Selection

**Selected:** Existing Container App image-release recipe (Azure CLI image-only
update after candidate-specific validation).

**Rationale:** This is a scoped update to an existing app, not a new
provisioning project. The app is Terraform-managed, but its API plan requires
a current sensitive `api_live_environment` snapshot and can include unrelated
side effects. The reviewed image-only path preserves the live container
configuration and avoids a broad Terraform apply. Record the image-only
Terraform drift for later reconciliation; do not modify Terraform inputs or
apply infrastructure in this release.

## 5. Architecture

**Stack:** Existing containerized FastAPI service; no new Azure resources.

### Service Mapping

| Component | Azure Service | SKU |
|-----------|---------------|-----|
| API | Existing Azure Container App `aiops-dev-api` in `aiops-dev-cae` | Existing `api-d4` D4 workload profile |
| API image | Existing Azure Container Registry `aiopsdevacr7h0ih3.azurecr.io` | Existing `aiops-api` repository |

### Supporting Services

| Service | Purpose |
|---------|---------|
| User-assigned managed identity `aiops-dev-apps-id` | Existing ACR pull identity; no identity or role changes |
| Key Vault references | Existing API configuration; preserve unchanged |
| Azure Monitor / Log Analytics | Existing diagnostics; no configuration changes |

### Candidate Image and Source

- Base serving image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Rejected candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:aed46df2addbc84be902c04880850671d6d8c236979cb98b8cdb2ff3f86441a6`.
- Rejected candidate tag `software-group-sql-20261202-02`; ACR Task `cr9p`;
  platform `linux/amd64`. It passed compilation and six focused tests but
  failed local API startup because the overlay omitted runtime dependencies.
- Revised candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
  Tag `software-group-sql-20261203-02`; ACR Task `cr9q`; platform
  `linux/amd64`.
- Revised overlay also includes:
  - `src/api/dependencies.py`:
    `23ae1898a3ccf5fc105524ecfaca5ffd4fe7a5f40f42b0e2ba4717fee25ef857`
  - `src/api/grants.py`:
    `200c1d5d2202119c539254d51c20186540740fbb8129e02e161a6b56902b13aa`
  - `src/operations/azure_mcp.py`:
    `c36b83c7bfd24c4eeca7a636878a027da6c0bb78b5f4c852de8356dd996a27ff`
- Reviewed source file hashes:
  - `src/api/routers/inventory.py`:
    `bfc9e87d1a0b93c1fcb026d553a3f283abdeff3f7009951cc5b0c20b951b04e0`
  - `src/api/runtime.py`:
    `65970d966d5862886876ee964603aa8b67ea1e11fee134196d46a8b1583c7097`
  - `src/intelligence/inventory/product_reader.py`:
    `e684467b09e76952f054f136fc93420e67e6c31698c87a4ca68c2b3e5d546d83`
  - `src/intelligence/inventory/query_adapter.py`:
    `5314860449a25146c323859e12d7e0e823f7027dc8cc4e8c772db235a2f4574a`
  - `src/intelligence/inventory/rollout.py`:
    `ff6b4758689f369f0400d2731439f2f2a7b471b3b3d124e375b69d8bf9c73ce9`
  - `src/intelligence/inventory/sql_availability.py`:
    `01508c2d97edc2852a085620740152bc3153012b3de2ae501dcfd8b5d8156fed`

### Provisioning Limit Checklist

No Azure resource, environment, workload profile, or quota increase is
requested. The planned revision slot would be recovered by deactivating the
named oldest revision; repeat approval is required for the revised candidate.

| Resource Type / Capacity | Number to Deploy or Change | Total After Deployment | Limit / Quota | Notes |
|---------------------------|---------------------------|------------------------|---------------|-------|
| `Microsoft.App/managedEnvironments` | 0 | 1 existing | No new environment | Live target is `aiops-dev-cae`; no environment provisioning |
| `api-d4` active API replica slots | Deactivate 1 oldest revision, then stage 1 candidate | 9 active revisions after staging | Current/max 9; min 0 | Live workload profile reports current 9, maximum 9. Each revision has one 4-CPU/16-GiB replica. Recheck that deactivation frees a slot before staging; never raise the maximum |
| Managed identities, role assignments, secrets, network resources | 0 | Existing configuration | No change requested | Preserve existing bindings and configuration |

`az quota list` for `Microsoft.App` returned
`MissingRegistrationForResourceProvider` because `Microsoft.Quota` is not
registered. Do not register it or request quota: this plan adds no resource or
profile capacity. The effective ACA limit is read directly from the live
workload-profile state above.

## 6. Execution Checklist

### Phase 1: Planning
- [x] Analyze the existing API Container App and deployment state.
- [x] Gather the scoped image-release requirements and exclusions.
- [x] Confirm the previously authorized subscription and location.
- [x] Inventory resource changes and current workload-profile limit; no quota
      increase or new Azure resources are requested.
- [x] Scan the API image, app configuration, and relevant deployment path.
- [x] Select the existing-Container-App image-release recipe.
- [x] Record architecture, image candidate, capacity strategy, rollback, and
      validation gates.
- [x] User approved the revised candidate and rollout plan by replying
      “continue” to the explicit revised-plan approval request on 2026-12-03.

### Phase 2: Preparation (No Container App or Infrastructure Mutations)
- [x] Build and test the prior immutable candidate using the reviewed overlay;
      reject it because the API process did not start.
- [x] Build and verify the revised nine-file candidate, including local API
      startup; record its immutable digest below.
- [x] Prepare the image-only update; verified serving and latest revision
      templates match apart from image, with environment values omitted.
- [ ] Before release, recheck target, permissions, policy, identity, registry,
      profile state, traffic, and rollback.
- [ ] Verify the proposed oldest revision is still active, healthy, and at
      0% traffic; do not deactivate it during validation.

### Phase 3: Validation
- [x] Obtain user approval for the revised digest and rollout plan.
- [x] Set status to `Ready for Validation` after revised approval.
- [ ] Invoke `azure-validate` with deployment ID
      `software-group-sql-20261203-02` after approval;
      complete all ordered pre-deployment checks and record proof before
      deployment.
- [ ] Do not deploy if a validation check fails or remains unknown.
- [ ] Treat direct candidate health, SQL-source evidence, and populated parity
      as post-stage gates before traffic changes; they cannot be claimed from
      image-build evidence alone.

### Phase 4: Deployment
- [ ] Invoke `azure-deploy` only after validation status is `Validated`.
- [ ] Deactivate only `aiops-dev-api--fence-20261130-01` using
      `az containerapp revision deactivate --name aiops-dev-api
      --resource-group aiops-dev-rg --revision
      aiops-dev-api--fence-20261130-01 --output none`.
- [ ] Verify `api-d4` current count is below 9 after deactivation. Stop if no
      slot is released; do not raise capacity or deactivate another revision.
- [ ] Stage only the approved revised digest using
      `az containerapp update --name aiops-dev-api --resource-group aiops-dev-rg
      --container-name api --image
      aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107
      --output none`, preserving the serving revision at 100%.
- [ ] Verify candidate health/readiness and direct authenticated route. Require
      SQL-source evidence and populated legacy parity before cutover.
- [ ] Cut over only if all candidate gates pass; otherwise keep or restore
      `aiops-dev-api--software-sql-20261202-02` at 100% using
      `az containerapp ingress traffic set --name aiops-dev-api
      --resource-group aiops-dev-rg
      --revision-weight aiops-dev-api--software-sql-20261202-02=100`.
- [ ] Verify deployment and record the actual image, health, traffic, and
      workload outcome.
- [ ] Reconcile or document the image-only Terraform drift without applying
      unrelated infrastructure changes.

## 7. Validation Proof

### Rejected candidate evidence
- The prior candidate was built by ACR Task `cr9p` for `linux/amd64` from the
  reviewed overlay, based on the serving image.
- Rejected immutable candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:aed46df2addbc84be902c04880850671d6d8c236979cb98b8cdb2ff3f86441a6`.
- The Dockerfile verified all six source hashes, compiled the selected
  modules, and asserted that
  `FabricSqlInventoryAvailability.software_source_status` is callable.
- Focused tests passed:
  `tests/test_inventory_sql_availability.py`,
  `tests/test_inventory_product_query_new.py`,
  `tests/test_inventory_read_port.py`,
  `tests/test_inventory_rollout.py`,
  `tests/test_inventory_query_adapter.py`, and
  `tests/test_api_inventory_router.py`.
- Local startup with the rejected image failed first with
  `ModuleNotFoundError` for `operations.azure_mcp`, then for `api.grants`.
  Mounting those modules exposed that the base image's older
  `api.dependencies.ApiContext` did not accept `azure_mcp_provider`.
- With current `api/dependencies.py`, `api/grants.py`, and
  `operations/azure_mcp.py` mounted, plus demo mode and a temporary
  non-privileged token, `/health` returned HTTP 200. This is diagnostic
  evidence only; the revised image was subsequently built and tested below.
- The rejected candidate has not been staged. The oldest revision has not
  been deactivated; the serving revision remains at 100%.

### Revised candidate evidence
- ACR Task `cr9q` built tag `software-group-sql-20261203-02` from the isolated
  nine-file build context. The manifest is `linux/amd64` with immutable digest
  `sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
- Dockerfile hash assertions, compilation, and imports of `api.runtime`,
  `api.grants`, and `operations.azure_mcp` passed.
- The exact ACR digest was pulled and started locally in demo mode with a
  temporary non-privileged token; `/health` returned HTTP 200. This validates
  local startup, not production configuration.
- The candidate remains unstaged. The serving revision remains at 100%.

### Live Azure baseline (2026-12-03)
- Azure CLI context matches tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a` and the confirmed subscription above.
- App is in Multiple revision mode. The serving revision
  `aiops-dev-api--software-sql-20261202-02` is Healthy/Provisioned and has 100%
  traffic; the other eight revisions have 0%.
- All nine revisions are active and Healthy/Provisioned. The oldest,
  `aiops-dev-api--fence-20261130-01`, is active, Healthy, 0% traffic, and
  requests one 4-CPU/16-GiB replica. The user authorized deactivating this
  revision to free capacity; it has not been deactivated.
- `api-d4` is D4, min 0, current 9, max 9. Do not stage until deactivation
  releases a slot. No workload-profile increase is authorized or planned.
- The latest failed revision `aiops-dev-api--0000023` and serving revision
  have matching container names, resource requests, environment-variable
  names, secret references, probes, and scaling; only the image differs.
  Secret values were not read or recorded.
- Existing registry binding uses `aiops-dev-apps-id`; the previous candidate
  image was pulled and started by this identity. The app's identities and
  registry binding remain unchanged.
- No policy assignments are attached at the resource-group scope. Three
  existing subscription-scope policy assignments were observed; this release
  changes no policy or infrastructure. Candidate validation must still
  verify the actual update is allowed.
- The prior candidate returned HTTP 500 because its overlay omitted
  `sql_availability.py`. No revised candidate traffic or current serving
  changes have occurred.
- `Microsoft.Quota` is unregistered, so quota CLI data was unavailable. No
  provider registration or Azure capacity mutation was attempted.
- Resource Health reports this Container Apps resource type as unsupported;
  Azure platform Resource Health is not established by this check.

### Required release gates
- Authenticated direct-revision request returns successfully and proves the
  intended SQL source; do not log or persist bearer tokens or inventory rows.
- Compare against the legacy reader on a populated eligible scope and require
  exact response parity. Empty/empty results do not pass.
- Unsupported scopes and scopes with visible software mappings remain on the
  legacy reader.
- If live SQL evidence or populated parity cannot be established, leave the
  current serving revision at 100% traffic.

**Validated by:** Not started; revised plan approval is pending
**Validation timestamp:** Pending

## 8. Files to Generate

| File | Purpose | Status |
|------|---------|--------|
| `.azure/deployment-plan.md` | Revised rollout plan and validation record | Ready for Validation |
| `.azure/deployments/software-group-sql-20261203-01/deployment-plan.md` | Superseded candidate-validation attempt | Preserved |
| `.azure/deployments/software-group-sql-20261203-02/deployment-plan.md` | Revised candidate-validation plan | Ready for Validation |
| `.azure/deployments/software-group-sql-20261202-02/` | Rejected candidate build context and evidence | Preserved |
| `.azure/deployment-plan.gateway-identity-azure-mcp-20261203.md` | Byte-for-byte preservation of the prior unrelated root plan | Preserved |
| Application source or Terraform files | No application/IaC source changes in this image-only release | Not in scope |

## 9. Next Steps

> Current: Obtain approval for the revised immutable candidate

1. Review and approve the revised candidate digest and unchanged, narrowly
   scoped rollout actions.
2. Complete candidate-specific validation using
   `software-group-sql-20261203-02`.
3. After validation, follow the approved deployment plan and conditional
   cutover gates.
