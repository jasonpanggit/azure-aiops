# Azure Deployment Plan

> **Status:** Validated

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-group-sql-20261203-03`.
- This plan supersedes deployment ID `software-group-sql-20261203-02` because
  the reviewed image-update method was narrowed to avoid retrieving app secret
  values. Keep the prior plan and checkpoint as incomplete evidence.
- Setup: Development API in Australia East.
- Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Resource group: `aiops-dev-rg`; environment: `aiops-dev-cae`.
- App: `aiops-dev-api`; container: `api`.
- Management owner: Terraform infrastructure. Use the approved image-only
  Container Apps workflow and document image drift; do not apply Terraform.
- The user approved the revised candidate and rollout scope on 2026-12-03.
  Preserve the serving revision at 100% until direct candidate verification
  and populated parity pass.
- Approved revision retirement is limited to
  `aiops-dev-api--fence-20261130-01`, after a fresh health/traffic check and
  only if needed to free the existing profile slot. Do not increase capacity
  or deactivate any other revision.
- Excluded: changes to traffic before candidate gates pass, app configuration,
  identities, role assignments, secrets, network, jobs, web app, Fabric,
  Foundry, or Terraform.

## 2. Current state and rollback
- Previously verified revision mode is Multiple. Serving revision:
  `aiops-dev-api--software-sql-20261202-02`, Healthy/Provisioned, 100% traffic,
  image `sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- The latest revision is `aiops-dev-api--0000023`; its non-image template
  settings match the serving revision. Its image omitted
  `sql_availability.py`; do not retire it in this rollout.
- Previously observed profile `api-d4` is D4, current/max 9. Recheck before
  staging. Do not increase its maximum.
- App identity is UserAssigned; preserve `aiops-dev-apps-id`, all other
  identities, registry binding, Key Vault references, network, probes,
  environment names, and secret references. Never inspect, print, save, or
  transmit secret values or the protected gateway assertion.
- Keep the serving revision at 100% through staging. If any candidate gate
  fails, keep or restore that revision at 100%.

## 3. Candidate and update method
- Base image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Revised candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
- Tag: `software-group-sql-20261203-02`; ACR Task `cr9q`;
  platform `linux/amd64`. The exact nine source hashes and build proof are
  recorded in the root plan's Section 5 and Section 7.
- The exact ACR digest was pulled and started locally in demo mode; `/health`
  returned HTTP 200. Dockerfile source-hash assertions, compilation, and
  imports passed.
- Six focused SQL inventory/API test modules pass with
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`. Default plugin autoload fails on an
  unrelated installed Phoenix plugin during Python 3.11 import.
- The installed Container Apps extension is `1.3.0b5`. Its normal
  `az containerapp update` path calls `list_secrets(show_values=True)`, so do
  not use it for this rollout.
- This candidate-specific request method supersedes the generic CLI update
  command in the root plan; the image, target, and approved rollout scope are
  unchanged.
- Use a direct ARM `PATCH` to the existing Container App resource with API
  version `2025-10-02-preview`. The body must contain only
  `properties.template`, copied in memory from the latest revision, with the
  complete container array and all current template settings preserved.
  Change only the `api` container image to the exact candidate digest and set
  `revisionSuffix` to null. Omit `properties.configuration` entirely. Do not
  persist or print the template or environment values.
- Read-only preflight of `aiops-dev-api--0000023` confirmed one `api`
  container, 113 environment names, four secret references, and no
  `AIOPS_GATEWAY_ASSERTION` environment entry. The candidate image was pinned
  in the in-memory template-only body; no environment values were emitted or
  saved, and no app-level secret configuration was included.

## 4. Prerequisites and authorization
- Target and Azure CLI tenant/subscription match the approved root plan.
- User approval covers the exact candidate, existing app, limited revision
  retirement, staging, direct verification, and traffic change only after all
  gates pass. No capacity increase is authorized.
- Registry access uses the existing user-assigned identity. No role, policy,
  identity, or infrastructure changes are included.
- No resource-group policy assignments were found; three existing
  subscription-level assignments were observed.
- `az quota list` could not return Microsoft.App quota because the
  `Microsoft.Quota` provider is unregistered. Do not register it; no resource
  or profile capacity is added.
- Use only the existing authorized API caller. Do not print or persist tokens
  or inventory rows.

### Role Assignment Verification
- Status: Verified by static Terraform and API-code review.
- The API identity list includes `azurerm_user_assigned_identity.apps`
  (`infra/terraform/deployment_bindings.tf:78-81`), and the API Container App
  attaches that identity and uses it for registry pulls
  (`infra/terraform/container_apps.tf:203-216`).
- `AcrPull` is assigned to that principal at the ACR resource scope
  (`infra/terraform/main.tf:89-94`); the app depends on the ACR assignment
  (`infra/terraform/container_apps.tf:334-335`).
- The identity has `Key Vault Secrets Officer` scoped to the Key Vault
  (`infra/terraform/main.tf:159-167`). This write role is required because the
  API bootstrap path calls `set_secret` (`src/api/akv_bootstrap.py:114`), and
  the runtime configures the Key Vault writer (`src/api/runtime.py:504`).
- No role, scope, identity, or policy changes are part of this deployment.

## 5. Validation
### All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the template-only update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity and policy.
- [x] 5. Verify revision routing, workload correctness, coexistence and rollback.
      Pre-stage routing, direct-ingress exposure, serving coexistence, and
      rollback are verified; candidate runtime proof remains a required gate
      after staging and before traffic changes.

### Outstanding deployment gates
- [ ] Recheck immediately before mutation that the named oldest revision is
      active, healthy, and at 0% traffic; the serving revision is healthy and
      at 100%; and profile capacity requires releasing one slot.
- [ ] After staging, verify provisioning/health, readiness, direct ingress,
      authenticated software GET, actual SQL-source evidence, and populated
      parity. Empty/empty is not a pass.
- [ ] Change traffic only after every candidate gate passes; otherwise keep
      or restore 100% to the serving revision.

## 6. Deployment and verification
1. Recheck the plan hash, Azure context, current revisions, traffic, health,
   latest template, profile capacity, and authorization immediately before
   action. Do not print environment values.
2. Deactivate only `aiops-dev-api--fence-20261130-01` if the fresh profile
   count is still 9; verify capacity falls below 9 before staging. Stop if it
   does not.
3. Build the in-memory template-only ARM PATCH described in Section 3 and
   submit it to the existing Container App resource. Do not include
   `properties.configuration` or app secrets.
4. Verify the new revision's immutable image, health/readiness, direct
   revision ingress, and 0% traffic while the serving revision remains at
   100%.
5. Test the authenticated software GET. Require actual SQL-source evidence
   and populated parity before any traffic change.
6. Route 100% to the candidate only after all gates pass. Otherwise retain or
   restore 100% to the serving revision.
7. Record the image-only Terraform drift without applying unrelated resources.

## 7. Validation Proof
### Candidate validation — 2026-12-03
- ACR Task `cr9q` built the isolated nine-file context for `linux/amd64`;
  immutable digest is
  `sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
  Dockerfile source hashes, compilation, imports, and exact-image local startup
  passed; `/health` returned HTTP 200 in demo mode. Details are also in the
  root plan's Section 7.
- Focused test command:
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync python -m pytest -q
  tests/test_inventory_sql_availability.py
  tests/test_inventory_product_query_new.py
  tests/test_inventory_read_port.py tests/test_inventory_rollout.py
  tests/test_inventory_query_adapter.py tests/test_api_inventory_router.py`;
  all selected tests passed. Without disabling external plugin autoload,
  pytest fails before collection in the installed Phoenix plugin under Python
  3.11 (`ValueError` for a mutable dataclass default); no dependency or source
  change was made to work around it.
- Node runtime check: the target API's root `Dockerfile` uses Python 3.12 for
  builder and runtime, and the reviewed overlay inherits the API image and
  executes Python checks only. The separate Node.js web app is excluded.
- Read-only ingress check:
  `az containerapp show --name aiops-dev-api --resource-group aiops-dev-rg
  --query '{external:properties.configuration.ingress.external,fqdn:properties.configuration.ingress.fqdn,targetPort:properties.configuration.ingress.targetPort,traffic:properties.configuration.ingress.traffic}' -o json`
  returned external ingress on port 8080 and 100% traffic to
  `aiops-dev-api--software-sql-20261202-02`. The app FQDN is
  `aiops-dev-api.lemonsmoke-9a8cb5be.australiaeast.azurecontainerapps.io`.
- Read-only latest-revision check reported
  `aiops-dev-api--0000023`, one replica, and a revision-specific FQDN. This
  confirms that 0% traffic is not a direct-ingress isolation boundary. The
  candidate must be checked through its own direct FQDN after staging, with
  authentication and no write operations.
- Update implementation review: extension `1.3.0b5`'s normal update calls
  `list_secrets(show_values=True)`; its patch body is built from the full
  container template. `ContainerAppPreviewClient` uses `PATCH` with
  `2025-10-02-preview`. A read-only in-memory preflight of the latest revision
  confirmed one `api` container, 113 environment names, four secret
  references, no protected assertion environment entry, and an exact
  candidate digest in a template-only request body. It emitted no values,
  persisted no template, included no app-level secret configuration, and made
  no Azure mutation. The normal update command is therefore excluded.
- Static identity/RBAC review: API app attaches the `apps` UAMI and uses it
  for ACR pulls; Terraform assigns `AcrPull` at registry scope. The same
  identity has Key Vault Secrets Officer at vault scope; API bootstrap calls
  `set_secret`. References are listed in Section 4. No role changes are
  required.
- The prior plan and checkpoint
  (`software-group-sql-20261203-02`) are preserved as incomplete. Current
  revision health, capacity, routing, and the authorized retirement target
  must be rechecked immediately before mutation.
- No Container App mutation, revision retirement, traffic change, authenticated
  candidate request, SQL-source proof, or populated parity check has occurred.
  The candidate may be staged only after this plan's validation workflow
  completes and the mutable preconditions are rechecked. Candidate health,
  direct authenticated behavior, SQL-source proof, and populated parity remain
  mandatory post-stage gates before any traffic change.
