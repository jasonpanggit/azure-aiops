# Azure Deployment Plan

> **Status:** Paused — awaiting repository root plan prerequisite

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-group-sql-20261202-02`.
- Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Resource group: `aiops-dev-rg`; region: Australia East.
- Container App: `aiops-dev-api`; container: `api`.
- Scope: replace the failed grouped-software SQL candidate with a corrected minimal overlay, qualify it through direct ingress, and cut over only after SQL evidence and populated parity pass.
- Authorized actions: continue the previously approved same-scope image build, stage, verification, and traffic cutover. The user additionally authorized deactivation of the oldest revision, `aiops-dev-api--fence-20261130-01`, to free one profile slot instead of increasing capacity. That action has not been performed. No other revision deactivation/retirement, identity, role, network, secret, or unrelated infrastructure change is authorized.
- Excluded: do not modify the existing deployment plan/checkpoint or stage unrelated working-tree changes.

## 2. Current state and rollback
- Serving revision: `aiops-dev-api--software-sql-20261202-02`, 100% traffic, image digest `sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Failed candidate: `aiops-dev-api--0000023`, active and Healthy/Provisioned, zero traffic; authenticated software endpoint returned HTTP 500. Its direct revision ingress remains available.
- All nine revisions are active and Healthy/Provisioned. The app is in Multiple revision mode; only the serving revision receives traffic.
- `api-d4` profile is current/max 9, min 0. The oldest revision, `aiops-dev-api--fence-20261130-01`, is Healthy, active, has 0% traffic, and requests one 4-CPU/16-GiB replica. The user authorized deactivating it to free the slot; it remains active because the rollout is paused.
- Existing app identity, registry binding, Key Vault references, network, configuration, and current serving revision must remain unchanged. The current serving revision is the established recovery target. The user authorized deactivating only the oldest revision to free capacity; other revisions remain unchanged unless separately reviewed and authorized.
- The candidate traceback shows `build_inventory_sql_adapter` calls `availability.software_source_status`, absent from the base image's `FabricSqlInventoryAvailability`; this is an overlay packaging mismatch, not an authentication failure.

## 3. Candidate and change
- Source inputs and SHA-256:
  - `src/api/routers/inventory.py`: `bfc9e87d1a0b93c1fcb026d553a3f283abdeff3f7009951cc5b0c20b951b04e0`.
  - `src/api/runtime.py`: `65970d966d5862886876ee964603aa8b67ea1e11fee134196d46a8b1583c7097`.
  - `src/intelligence/inventory/product_reader.py`: `e684467b09e76952f054f136fc93420e67e6c31698c87a4ca68c2b3e5d546d83`.
  - `src/intelligence/inventory/query_adapter.py`: `5314860449a25146c323859e12d7e0e823f7027dc8cc4e8c772db235a2f4574a`.
  - `src/intelligence/inventory/rollout.py`: `ff6b4758689f369f0400d2731439f2f2a7b471b3b3d124e375b69d8bf9c73ce9`.
  - `src/intelligence/inventory/sql_availability.py`: `01508c2d97edc2852a085620740152bc3153012b3de2ae501dcfd8b5d8156fed`; this supplies the missing status-provider method.
- Base image: the current serving image digest above. Build a fresh `linux/amd64` `aiops-api` image with the same reviewed ACR Tasks overlay method; include only the selected source files and Dockerfile.
- Candidate immutable image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:aed46df2addbc84be902c04880850671d6d8c236979cb98b8cdb2ff3f86441a6`.
- Candidate tag: `software-group-sql-20261202-02`; ACR build run `cr9p`; platform `linux/amd64`.
- Build checks: compile selected modules and assert the built `FabricSqlInventoryAvailability` exposes `software_source_status`; the focused SQL availability, product query, read-port, rollout, query-adapter, and API-router tests passed locally.
- Intended behavior: bounded, generation-pinned SQL grouping for eligible subscription-only canary scopes with exact legacy response parity; unsupported scope dimensions and scopes with visible software mappings remain on the legacy reader.
- Update only container `api` to the immutable candidate digest. Preserve the existing container template, environment references, secrets, identity, resources, probes, ingress, and current serving revision. Deactivation is limited to the specifically authorized oldest revision.

## 4. Prerequisites and authorization
- Reconfirm setup/Azure context, exact image and base digests, app traffic, revision health, registry access, capacity, policy, and rollback immediately before staging.
- No new credentials, consent, or role assignment is required. Use only the already-authorized API access path; do not print or persist tokens or inventory rows.
- The existing user authorization covers this same-scope corrected candidate's image-only release. The user authorized deactivation of the oldest revision in lieu of increasing `api-d4`; neither action has been performed.

## 5. Validation plan
## Validation checklist
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [ ] 4. Verify managed identity, registry access, capacity and policy.
- [ ] 5. Verify revision routing, workload correctness, coexistence and rollback; direct candidate behavior remains a mandatory post-stage gate before traffic changes.

## 6. Deployment and verification
- Do not deactivate a revision, stage the candidate, or change traffic while paused. On resume, use a fresh deployment ID and complete validation before deactivation and staging.
- Cut over only after populated parity and the candidate-specific gates above pass. If no populated eligible scope is available, retain the current serving revision at 100%.
- Verify public `/health` and `/ready`, authenticated route source evidence, final routing, and revision health. Keep the current serving revision available for rollback; leave other revisions unchanged unless separately authorized.

## 7. Validation Proof
- Candidate source hashes are recorded in Section 3 and matched the minimal build context.
- Local focused tests passed: `tests/test_inventory_sql_availability.py`, `tests/test_inventory_product_query_new.py`, `tests/test_inventory_read_port.py`, `tests/test_inventory_rollout.py`, `tests/test_inventory_query_adapter.py`, and `tests/test_api_inventory_router.py`.
- ACR build `cr9p` completed successfully for `linux/amd64`; its Dockerfile checked all six source hashes, compiled the selected modules, and asserted `FabricSqlInventoryAvailability.software_source_status` is callable.
- ACR resolved the immutable image digest to `sha256:aed46df2addbc84be902c04880850671d6d8c236979cb98b8cdb2ff3f86441a6`.
- The prior staged candidate returned HTTP 500 because the overlay omitted `sql_availability.py`; no traffic or identity/configuration changes were made. The corrected image has not yet been staged or exercised through the API.
- Current preflight: all nine revisions are active and Healthy/Provisioned; only `aiops-dev-api--software-sql-20261202-02` receives 100% traffic. `api-d4` is current/max 9, min 0. Each API revision requests 4 CPU and 16 GiB with min/max replicas 1/1; all nine revisions are active, so a tenth API revision needs either a tenth D4 node or deactivation of one active revision.
- `az account show` still matches the plan tenant and subscription. Container Apps extension `1.3.0b5`; live app remains in Multiple mode with the existing serving revision explicitly at 100%. The attached `aiops-dev-apps-id` registry binding is unchanged, and the previous candidate image was pulled and started by that same identity.
- Existing deployment evidence confirms the image-only update preserves the existing container template and does not replace app-level secrets. The request remains a read-only GET; the current serving revision is the verified recovery target. No traffic, role, identity, network, secret, or capacity changes have been made in this correction.
- The corrected image has not been staged. No capacity increase or revision deactivation was performed; deactivation of the oldest revision is authorized, but the user paused this rollout pending resolution of the repository root-plan prerequisite. The serving revision remains at 100%; do not cut over until the authenticated SQL/parity gates pass.
- The user authorized deactivating the oldest revision instead of increasing capacity, then instructed that this SQL rollout be paused. The repository root `.azure/deployment-plan.md` is an unrelated gateway-identity/Azure-MCP plan in `In Preparation`; it was left unchanged. No Azure resource or traffic changes were made.
- Azure Resource Health reports this Container Apps resource type as unsupported, and AppLens does not support Container Apps.
