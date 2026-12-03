# Azure Deployment Plan

> **Status:** Validated

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-group-sql-20261203-05`.
- Target: development API `aiops-dev-api`, container `api`, in
  `aiops-dev-rg`, Australia East.
- Setup tenant/subscription: `262a3a77-7d74-4684-8937-897d98d2a17a` /
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Scope: replace only the inventory rollout module in the failed
  zero-traffic software SQL candidate; preserve the serving revision and all
  app configuration. No traffic change unless all workload gates pass.
- User authorization: "proceed to continue implement. if there is a need to
  commit and deploy, do it." No unrelated resource, identity, role, secret,
  network, Fabric, Foundry, Terraform, or capacity changes.

## 2. Current state and rollback
- Azure context matches the selected tenant and subscription. The app is in
  Multiple revision mode; latest is `aiops-dev-api--0000024`.
- Serving revision `aiops-dev-api--software-sql-20261202-02` is
  Healthy/Provisioned at 100%, using base digest
  `4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Failed candidate `aiops-dev-api--0000024` is Healthy/Provisioned at 0%,
  using digest `e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
  Its revision-specific ingress was exercised and is reachable.
- `api-d4` is D4, current count 3, maximum 9, minimum 0. No revision
  retirement or capacity increase is required to stage the next candidate.
- The target app's existing user-assigned managed identity is attached and
  has unconditional `AcrPull` at the target ACR scope. No role was changed.
- Recovery: retain the known-good serving revision at 100%; if any gate fails,
  keep or restore it at 100%.
- Preserve revision `0000023` and all existing revisions in this rollout.

## 3. Candidate and change
- Base image: current failed candidate
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
- Change: make the software SQL canary guard use the existing
  `mapping_collection` contract when the older base service lacks the newer
  `has_visible_software_mappings` helper. A visible mapping still forces the
  legacy reader; no mapping rows are returned by the guard.
- Source: `src/intelligence/inventory/rollout.py`; focused regression in
  `tests/test_inventory_rollout.py`.
- Source SHA-256:
  `90433b632f5718fbd90cc691ff1815858ad7c832f7eb5eb75db0dbdc624aae18`.
- Immutable image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:cb46fff625bf5ce333c2422d799c5e43e604d076a20fa7a4b259654715970d7b`.
  ACR tag: `software-group-sql-20261203-03`; ACR Task: `cr9r`.
- Platform verified from registry metadata: `linux/amd64`.
- Isolated build context contains only the Dockerfile and `rollout.py`.
  Dockerfile asserts source hash, compiles the module, and imports the
  changed reader plus the base service mapping/software contracts.
- Update: reviewed full-template ARM PATCH; preserve all current template
  settings and complete container array, change only image, omit app-level
  configuration/secrets.

## 4. Prerequisites and authorization
- Candidate provenance, exact base, setup/Azure context, registry access,
  and capacity verified. The named workflow still must validate the exact
  candidate-specific plan and update request.
- The explicit user authorization above covers this narrowly scoped image-only
  repair and conditional candidate staging/cutover.
- Do not inspect, print, persist, or resubmit protected secret values or
  `AIOPS_GATEWAY_ASSERTION`.

## 5. Validation plan
### All validation checks pass
- [x] 1. Confirm the approved plan, target, and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests, and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity, and policy.
- [x] 5. Verify revision routing, workload correctness, coexistence, and
      rollback.

## 6. Deployment and verification
- Stage the validated immutable candidate only after safe slot availability is
  confirmed. Do not retire any revision unless required and explicitly covered
  by the approved release scope.
- Keep the known-good serving revision at 100% until all candidate gates pass.
- Verify direct candidate health/readiness and authenticated software GET.
- The authenticated SQL-source, nonzero-total, and parity checks are explicit
  post-stage release gates; if any fail, retain the serving revision at 100%.
- Switch traffic only after SQL source evidence, nonzero data, and parity pass;
  otherwise retain or restore the serving revision at 100%.
- Record image-only Terraform drift separately; do not apply Terraform.

## 7. Validation Proof
- On 2026-12-03, the original staged candidate returned HTTP 500 on the
  authenticated `GET /api/v1/inventory/software`; bundled diagnostics
  identified `InventoryService` missing `has_visible_software_mappings`.
  The serving revision remained Healthy/Provisioned at 100% and was not
  modified.
- The existing read-only `/api/v1/inventory/software/mappings` endpoint
  returned HTTP 200 for a configured canary subscription; total was zero.
  Mapping rows and credentials were not printed or persisted.
- The fix uses `has_visible_software_mappings` when available and otherwise
  checks the same visible-mapping contract through `mapping_collection`.
  Visible mappings continue to force the legacy reader.
- Targeted test command:
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync python -m pytest -q
  tests/test_inventory_sql_availability.py
  tests/test_inventory_product_query_new.py
  tests/test_inventory_read_port.py tests/test_inventory_rollout.py
  tests/test_inventory_query_adapter.py tests/test_api_inventory_router.py`;
  all selected tests passed.
- Ruff command:
  `uv run --no-sync python -m ruff check
  src/intelligence/inventory/rollout.py tests/test_inventory_rollout.py`;
  passed.
- ACR Task `cr9r` built the 2.8 KiB isolated context. Registry metadata
  confirms digest `sha256:cb46fff625bf5ce333c2422d799c5e43e604d076a20fa7a4b259654715970d7b`,
  OS `linux`, architecture `amd64`, tag
  `software-group-sql-20261203-03`.
- The existing API uses Python 3.12 in the root Dockerfile; the web app is
  excluded from this API-only update. No Node runtime or web image changes.
- Immediately before validation, candidate `0000024` was
  Healthy/Provisioned at 0%, serving `software-sql-20261202-02` was
  Healthy/Provisioned at 100%, and profile `api-d4` was 3/9. The API UAMI
  remained attached with registry-scoped, unconditional `AcrPull`.
- Resource-group policy assignments: none. No identity, role, network,
  configuration, capacity, or Terraform state was changed.
- Read-only evidence commands and outcomes:
  - `az account show --query '{subscription:id,tenant:tenantId}' -o json`:
    selected subscription and tenant matched the plan.
  - `az containerapp show` and `az containerapp revision show` with
    non-secret projections: Multiple mode; serving digest and 100% traffic
    unchanged; candidate `0000024` healthy at 0%.
  - `az containerapp env workload-profile list` with the `api-d4` projection:
    current 3, max 9, min 0.
  - `az acr manifest show-metadata --registry aiopsdevacr7h0ih3 --name
    aiops-api@sha256:cb46fff625bf5ce333c2422d799c5e43e604d076a20fa7a4b259654715970d7b`:
    digest, `linux/amd64`, and fresh tag verified.
  - `az identity show` plus `az role assignment list --assignee-object-id
    <existing-api-uami-principal> --all --include-inherited`: API identity
    attached, unconditional ACR-scoped `AcrPull` present.
  - `az policy assignment list --scope
    /subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg`:
    no assignments.
  - Bundled diagnostics collector for `aiops-dev-api`: captured and
    redacted; candidate trace confirmed the missing helper method.
  - Authenticated candidate mapping GET: HTTP 200, total 0; row payload
    omitted. API token was acquired with the existing CLI identity; no role
    assignment or credential change was required.
- Candidate-specific Azure request serialization, staging and post-stage
  workload evidence remain required. Do not change traffic until the
  authenticated GET proves SQL source, nonzero rows, and parity.
