# Azure Deployment Plan

> **Status:** Validated

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-sql-20261202-02`.
- Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Resource group: `aiops-dev-rg`; region: Australia East.
- Container App: `aiops-dev-api`; container: `api`.
- Managed environment: `aiops-dev-cae`.
- Scope: stage and qualify the corrected software-detail SQL image by immutable digest; keep all existing revisions and traffic unchanged until qualification passes.
- Explicitly authorized capacity action: increase workload profile `api-d4` maximum from 7 to 8. The user approved this after confirming the profile was full at 7/7.
- Excluded: traffic movement before qualification, deleting or deactivating revisions, identity/network/RBAC changes, modifying secret values, and unrelated infrastructure.

## 2. Current state and rollback
- App provisioning state: `Succeeded`; revision mode: `Multiple`.
- Current serving revision: `aiops-dev-api--invasset-20261202-01`, at 100% traffic.
- Current serving image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:9a3ebd1d2777ec88085fbbed125ef1adcd8793ec7e7e657cdf831fcc68c567cc`.
- Existing active revisions: `fence-20261130-01`, `sqlproj-20261130`, `govagg-20261201-01`, `invsql-20261201-01`, `invsql-20261201-02`, and `invasset-20261202-01`.
- Previous candidate `aiops-dev-api--software-sql-20261202-01` is provisioned and healthy at 0% traffic, but its software-detail endpoint returned HTTP 400 because its SQL query telemetry used unsupported operation labels. It remains active for evidence and will not be used for cutover.
- Current D4 capacity: 7 nodes, maximum 7, minimum 0. The user approved increasing the maximum to 8 so the corrected candidate can run while preserving all revisions.
- Current ingress is external on port 8080. Direct revision-specific ingress must be tested even at 0% traffic.
- App container resources: 4 CPU, 16 GiB; scale bounds: 1–1 replicas; workload profile: `api-d4`.
- Recovery target: restore or retain 100% traffic on `aiops-dev-api--invasset-20261202-01`. The read-only software-detail change does not publish writes, so rollback needs no data reversal.

## 3. Candidate and change
- Candidate: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Tag: `software-sql-20261202-02`; immutable digest is the deployment identity.
- Candidate is an overlay on the exact serving image `sha256:9a3ebd1d2777ec88085fbbed125ef1adcd8793ec7e7e657cdf831fcc68c567cc`.
- Corrected defect: the SQL software-detail adapter now records the supported bounded telemetry operations `count` and `page`, rather than the rejected labels `software_count` and `software_page`.
- ACR build `cr9m` passed 13 focused exact-image tests, including a new instrumented-adapter telemetry regression test, and the final-image source verifier. ACR metadata confirms `linux/amd64`.
- Candidate 01 retained the serving revision's user-assigned identities, registry binding, environment references, and template configuration. No Key Vault access or role change was needed.
- Live software groups were empty during validation. Populated live-row parity therefore cannot be demonstrated; exact-image synthetic parity and fail-closed tests cover populated rows.

## 4. Prerequisites and authorization
- User requested deployment and explicitly approved increasing `api-d4` maximum from 7 to 8.
- Current app has seven active revisions and the serving revision remains pinned at 100% traffic.
- Existing user-assigned identity `aiops-dev-apps-id` is bound to the ACR registry; the Container App uses managed identity for Key Vault references. This release does not change identities, role assignments, or secret references.
- No Container App update for candidate 02 has been sent.

## Role Assignment Verification
- Status: Verified for this image-only release; no identity or RBAC changes are proposed.
- Static Terraform review: `infra/terraform/main.tf` defines registry-scoped `AcrPull` for the shared app identity and Key Vault-scoped `Key Vault Secrets Officer`; `infra/terraform/container_apps.tf` uses that identity for versionless Key Vault references.
- Live verification: `aiops-dev-apps-id` retains unconditional `AcrPull` on `aiopsdevacr7h0ih3` and unconditional `Key Vault Secrets Officer` on `aiops-dev-kv-7h0ih3`. Candidate 01 pulled and ran successfully with the same app-level registry/identity configuration. Candidate 02 pull is to be verified after staging.
- No local user role grant, secret value read, or credential change was required.

## 5. Validation plan
## All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity and policy.
- [x] 5. Verify current revision routing, workload correctness, coexistence and rollback. Candidate 02's direct ingress and endpoint checks remain mandatory after staging and before traffic movement.
- Known limitation: live software groups are empty; no populated live-row parity claim will be made.

## 6. Deployment and verification
- Apply only the approved `api-d4` maximum change from 7 to 8.
- Stage candidate 02 by immutable digest with a unique revision suffix; do not change traffic.
- Verify candidate provisioning, health/readiness, identity, registry pull, direct ingress, authenticated software collection/detail behavior, and configuration parity.
- Keep all existing revisions and the current serving revision for rollback.
- Move traffic only after all applicable candidate checks pass; then verify traffic, health, authenticated endpoints, and retained revisions.

## 7. Validation Proof
- Initial validation evidence collected 2026-12-02T04:20:22Z–2026-12-02T04:33:55Z; validation resumed and static role review completed 2026-12-02T13:53:36Z.
- Exact-image ACR build `cr9m` completed successfully at 2026-12-02T04:22:09Z. It used the serving base digest `sha256:9a3ebd1d2777ec88085fbbed125ef1adcd8793ec7e7e657cdf831fcc68c567cc`, ran 13 focused tests including `test_list_software_records_supported_query_metrics`, passed `verify_software.py`, and pushed `software-sql-20261202-02` as `sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`. `az acr manifest show-metadata` confirmed `linux/amd64`.
- Live repro on candidate 01 confirmed its valid software-detail route returned HTTP 400 `invalid_request` with “Invalid inventory query metric”; the exact cause was unsupported `software_count`/`software_page` labels against `FabricMetrics.record_inventory_query`'s allowed `count`/`page` operations. The corrected image records `count` and `page`. This was not an authentication, Key Vault, identity, or permission failure.
- `az containerapp show`, revision listing, and direct-revision probes confirmed the existing serving revision `aiops-dev-api--invasset-20261202-01` remains the only 100%-traffic revision. All six pre-existing revisions and candidate 01 are provisioned, healthy, and running with one replica; candidate 01 remains at 0% traffic. Candidate 01 direct `/health` and `/ready` returned 200 after startup; authenticated software collection returned 200 with zero groups. No candidate 02 revision has been staged.
- Exact comparison of candidate 01's revision template against the serving revision, after normalizing only the image, matched. App-level identity and registry metadata remained unchanged. The installed Container Apps CLI extension supports explicit `--container-name`, `--image`, and `--revision-suffix`; its image-update serialization and secret-reference behavior were reviewed for candidate 01. Candidate 02 will use the same image-only path.
- `aiops-dev-apps-id` is still bound to the registry and has unconditional `AcrPull` at registry scope and `Key Vault Secrets Officer` at Key Vault scope. The Container App uses managed identity for Key Vault references; no secret values were read and no role changes were made. Resource-group policy assignment query returned no assignments; prior validated app/environment policy-state queries returned no records.
- `api-d4` is at current/max/minimum `7/7/0`. The user approved increasing the maximum to 8; it has not yet been applied. Fabric F8 capacity is `Active` / `Succeeded`. Candidate 02 staging and post-stage ACR pull/health/authenticated endpoint checks remain required before traffic movement.
- Azure Resource Health availability query was unavailable; this is not treated as platform-health proof. ACA reports the current revisions healthy. Live software groups were empty, so populated live-row parity is not demonstrated; exact-image synthetic parity and fail-closed tests passed.
