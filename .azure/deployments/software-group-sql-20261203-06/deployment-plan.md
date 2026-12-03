# Azure Deployment Plan

> **Status:** Validated

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-group-sql-20261203-06`.
- Target: development API `aiops-dev-api`, container `api`, in
  `aiops-dev-rg`, Australia East.
- Setup tenant/subscription:
  `262a3a77-7d74-4684-8937-897d98d2a17a` /
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Scope: replace only `src/intelligence/inventory/rollout.py` in the
  previously qualified base image. Stage one new candidate at 0% traffic.
  Keep the known-good serving revision at 100%. Change traffic only if the
  authenticated SQL, nonzero-result, and parity gates pass.
- Exclusions: no revision retirement, Terraform, capacity, identity, role,
  secret, network, Fabric, Foundry, or unrelated resource changes.

## 2. Current state and rollback
- Revision mode is Multiple. Serving revision
  `aiops-dev-api--software-sql-20261202-02` remains healthy and receives 100%.
- Candidate `aiops-dev-api--0000025` is Provisioned at 0%; its direct
  `/health` and `/ready` returned 200, but authenticated software GET returned
  500. Its redacted trace showed the pinned base `InventoryReadPort` lacks
  `software_collection`; no traffic was switched.
- D4 profile `api-d4` was 3/9 at the last preflight. Recheck capacity and all
  revision state immediately before staging.
- Recovery: preserve the serving revision at 100%; if a new candidate fails,
  leave traffic unchanged. Preserve all existing revisions.
- The candidate's revision-specific ingress is reachable; zero traffic does
  not isolate it from direct requests.

## 3. Candidate and change
- Base image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
- Source: `src/intelligence/inventory/rollout.py`,
  SHA-256 `498427e728729e4eeec84d8bad867b91fa09857a20edcb4a1f3b72273ea31e6e`.
- The overlay now adapts both legacy `InventoryService` and
  `FabricSqlInventoryQueryAdapter` paths when the pinned base
  `InventoryReadPort` does not expose `software_collection`. Visible mappings
  continue to force the legacy reader; failed or mismatched comparison remains
  fail-closed.
- Immutable candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:d832b1b1776831d070e6a063e1071d59933f1e9c51c383b477d8be001900b32d`.
  Tag: `software-group-sql-20261203-04`; ACR build run `cr9t`;
  registry metadata confirms `linux/amd64`.
- Request: reviewed full-template ARM PATCH using API
  `2025-10-02-preview`; preserve the complete current template/container array
  and change only the image plus `revisionSuffix` to create the revision.
  Do not include app-level configuration or expose, inspect, persist, or
  resubmit protected secret values.
- Stage only. No revision retirement or traffic change is included before
  workload gates pass.

## 4. Prerequisites and authorization
- Target and setup context matched on the previous preflight. Recheck current
  setup, permissions, policy, identity, registry binding, capacity, routing,
  active revisions, and in-flight work before mutation.
- The user confirmed approval for this exact digest and conditional
  image-only staging/cutover. No revision retirement or unrelated changes are
  authorized.

## 5. Validation plan
## All validation checks pass
- [x] Confirm the approved plan, target, and execution scope.
- [x] Verify the exact candidate, digest, platform, tests, and provenance.
- [x] Verify the update request and secret-handling safety.
- [x] Verify managed identity, registry access, capacity, and policy.
- [x] Verify current revision routing, direct-ingress exposure, writer
  compatibility, and rollback. Candidate-specific endpoint gates remain
  mandatory after staging and block any traffic change until they pass.

## 6. Deployment and verification
- Recheck and preserve serving revision
  `aiops-dev-api--software-sql-20261202-02` at 100%; stage the candidate at 0%.
- Direct authenticated GET:
  `/api/v1/inventory/software?subscription=890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Require source evidence
  `intelligence.inventory.FabricSqlInventoryQueryAdapter`, a nonzero
  `pagination.total`, and exact software-group parity with the serving
  revision. If any check fails—including zero rows—do not switch traffic.
- Record image-only Terraform drift separately; do not apply Terraform.

## 7. Validation Proof
- Focused tests passed:
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync python -m pytest -q
  tests/test_inventory_rollout.py tests/test_inventory_read_port.py
  tests/test_api_inventory_router.py`.
- Ruff passed:
  `uv run --no-sync python -m ruff check
  src/intelligence/inventory/rollout.py tests/test_inventory_rollout.py`.
- ACR build `cr9t` succeeded from the isolated reviewed context. Dockerfile
  asserted the source hash, imported the overlay and legacy service methods,
  confirmed the pinned base's read port lacks `software_collection`, and
  confirmed required SQL adapter methods. Registry metadata confirms the exact
  immutable `linux/amd64` image.
- Node.js runtime check: not applicable to this API-only Python 3.12 image;
  root Dockerfile has Python builder/runtime stages and no Node.js stage. The
  separate web image is excluded from this release.
- The named validation workflow has advanced through static role verification;
  this section records the remaining proof before final status binding.
- 2026-12-03T04:04:19Z read-only live preflight: Azure context and target
  matched; latest candidate `aiops-dev-api--0000025` is Provisioned at 0%;
  serving revision `aiops-dev-api--software-sql-20261202-02` remains at 100%.
  The candidate and serving templates match apart from image and revision
  suffix; four revisions are active. D4 profile capacity is 4/9.
- Read-only commands: `az account show`, `az containerapp show`,
  `az containerapp revision show/list`,
  `az containerapp env workload-profile list`, `az acr manifest
  show-metadata`, `az identity show`, `az role assignment list`,
  `az policy assignment list --disable-scope-strict-match true`, and ARM GETs
  for the app template and deny assignments (API versions
  `2025-10-02-preview` and `2022-04-01`). Output was reduced to non-secret
  state and pass/fail checks.
- The approved digest is present in ACR as `linux/amd64`. The app's attached
  user-assigned identity has unconditional ACR-scoped `AcrPull`; the existing
  candidate's successful provisioning confirms the pull path. No applicable
  policy assignments or Container Apps-write deny assignments were found.
  Terraform keeps the API managed identity's Key Vault Secrets Officer role
  scoped to the Key Vault; no identity or role changes are part of this release.
- Installed Azure CLI 2.90.0 / Container Apps extension 1.3.0b5 reconstructs
  the complete container array for image updates. The reviewed ARM PATCH body
  therefore preserves the full current template and changes only the `api`
  image and `revisionSuffix`; it omits identity, traffic, and other app
  configuration. Secret-backed environment settings remain `secretRef`-only.
  `AIOPS_GATEWAY_ASSERTION` and `AIOPS_API_TOKENS` are absent. The
  `AIOPS_AKV_BOOTSTRAP_SECRETS` setting is documented mapping metadata, not
  secret payload; no live environment values were emitted or persisted.
- The ARM GET did not return an ETag. Re-read and compare the current template,
  revision routing, and capacity immediately before the PATCH; abort if any
  state differs from this validated baseline.
- Validation establishes readiness to stage the approved digest at 0% only.
  After staging, require direct health/readiness, authenticated SQL source
  evidence, nonzero rows, and exact parity before any traffic change. If any
  gate fails, retain serving traffic at 100%.
