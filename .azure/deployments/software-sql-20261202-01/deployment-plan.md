# Azure Deployment Plan

> **Status:** Validated

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-sql-20261202-01`.
- Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Resource group: `aiops-dev-rg`; region: Australia East.
- Container App: `aiops-dev-api`; container: `api`.
- Managed environment: `aiops-dev-cae`.
- Management owner: Azure Resource Manager / Container Apps control plane.
- Scope: stage and qualify the immutable software SQL reader image, then route traffic only after qualification. Preserve all existing revisions and the current serving revision for rollback.
- Explicitly authorized capacity action: increase workload profile `api-d4` maximum from 6 to 7 while preserving all six active revisions. This action has not been applied.
- Excluded: deleting or retiring revisions, changing identity/network settings, changing secret values, and unrelated infrastructure changes.

## 2. Current state and rollback
- App provisioning state: `Succeeded`; revision mode: `Multiple`.
- Current serving revision: `aiops-dev-api--invasset-20261202-01`, at 100% traffic.
- Current image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:9a3ebd1d2777ec88085fbbed125ef1adcd8793ec7e7e657cdf831fcc68c567cc`.
- Existing active revisions: `fence-20261130-01`, `sqlproj-20261130`, `govagg-20261201-01`, `invsql-20261201-01`, `invsql-20261201-02`, and `invasset-20261202-01`; the prior live inspection found all six healthy.
- Current app ingress is external on port 8080. Direct revision-specific ingress must be considered even for a 0%-traffic candidate.
- Registry binding: `aiopsdevacr7h0ih3.azurecr.io` via user-assigned identity `aiops-dev-apps-id`. App identities also include `aiops-dev-data-agent-obo-id` and `aiops-dev-inventory-trigger-id`.
- App container resources: 4 CPU, 16 GiB; app scale bounds: 1–1 replicas; workload profile: `api-d4`.
- Prior live inspection found profile capacity at 6/6. The approved 6-to-7 maximum increase is still pending.
- Recovery target: restore 100% traffic to `aiops-dev-api--invasset-20261202-01`; retain all existing revisions. This release adds a read path and does not publish writes, so rollback does not require data reversal.
- In-flight requests and candidate direct-ingress exposure must be checked before staging/cutover.

## 3. Candidate and change
- Candidate: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:cd9e0f16a54ca2d7fde3c8512215ceca7cfd4d41628039a885f67cf5e3df60fe`.
- Tag: `software-sql-20261202-01`; immutable digest is the deployment identity.
- Candidate is an overlay on the exact serving image, retaining its runtime and protected modules. Isolated ACR verification task `cr9k` passed 12 focused tests and final-image source checks. Local Ruff and the same 12 focused tests passed.
- Software SQL selection is generation-pinned and parameterized, checks source/row-count parity and mapping revision, and falls back to the legacy path for unsupported scopes or identities. Live software groups were empty during prior validation; positive parity against populated live software rows is not established.
- Installed update tool: Azure CLI Container Apps extension `1.3.0b5`.
- Update safety finding: `ContainerAppPreviewUpdateDecorator.construct_payload` copies the current `properties.template.containers` array into the update request before changing the image. The ARM JSON Merge Patch therefore replaces the container array, but leaves unrelated template/configuration properties untouched.
- Sanitized environment metadata (names and secret references only; no values read) shows no `AIOPS_GATEWAY_ASSERTION` entry. The credential-like entries `NVD_API_KEY`, `AIOPS_REFRESH_TRIGGER_SECRET`, `EXPOSURE_CURSOR_ACTIVE_KEY`, and `EXPOSURE_CURSOR_PREVIOUS_KEY` are `secretRef` references. Their backing Container App secret values are not part of the image update payload. The user confirms the Container App uses managed identity to access Key Vault at runtime.
- The temporary caller-side `Key Vault Reader` assignment made while checking Key Vault metadata was removed after the managed-identity clarification; a follow-up role-assignment query found no direct assignment for the caller. No Key Vault secret values were read.
- The reviewed image update changes the container image and revision suffix while preserving environment references and omitting app-level secret configuration. Keep all protected environment values out of the request and logs.
- No Container App update request has been sent for this candidate. No candidate revision has been staged and traffic is unchanged.

## 4. Prerequisites and authorization
- Candidate build and exact-image behavior checks: passed.
- Current serving digest and traffic: confirmed above.
- User approved the `api-d4` maximum increase from 6 to 7, preserving all six revisions; not yet applied.
- User requested deployment of the candidate. The selected update is image-only, and the protected credential-like environment entries are secret references; app-level secret values are excluded from the update payload.
- The app uses user-assigned managed identities, including `aiops-dev-apps-id` for ACR pulls. The user confirms its managed identity is used for Key Vault access.
- Role verification for this image-only release: `aiops-dev-apps-id` has `AcrPull` at the ACR resource scope and `Key Vault Secrets Officer` at the Key Vault scope, both without assignment conditions. No identity or RBAC changes are included in this release.

## 5. Validation plan
## All validation checks pass
- [x] 1. Confirm the plan, target, scope, candidate, and user-approved capacity change.
- [x] 2. Verify the exact candidate digest, linux/amd64 platform, isolated tests, and build provenance.
- [x] 3. Review update request serialization and confirm protected secret values are not in the update payload.
- [x] 4. Verify the attached user-assigned identity, registry AcrPull assignment, current D4 capacity, and applicable policy assignments.
- [x] 5. Verify current revision routing, read-only writer coexistence, and the retained serving revision as rollback target. Candidate-specific direct ingress and endpoint qualification are deployment-stage gates before traffic movement.
- Known limitation: live software groups are empty; positive populated-row parity cannot be demonstrated. Exact-image tests cover populated synthetic groups; runtime parity checks fail closed.

## 6. Deployment and verification
- Apply only the approved `api-d4` 6-to-7 maximum change; stage the candidate by immutable digest; verify revision health, identity, registry pull, ingress, authenticated software-detail behavior, and retained endpoints; then move traffic only after all applicable checks pass.
- Candidate staging must not change traffic. Check candidate direct ingress and authenticated behavior before the traffic cutover.
- Keep all six existing revisions and the prior serving revision until rollback safety is reassessed.
- Verify final app health, candidate digest, traffic weights, direct revision ingress, and workload behavior.

## 7. Validation Proof
- Validation run: 2026-12-02T04:02:52Z–2026-12-02T04:03:58Z.
- `az acr manifest show-metadata --registry aiopsdevacr7h0ih3 --name aiops-api@sha256:cd9e0f16a54ca2d7fde3c8512215ceca7cfd4d41628039a885f67cf5e3df60fe` returned the pinned digest, tag `software-sql-20261202-01`, OS `linux`, architecture `amd64`. Exact-image isolated ACR task `cr9k` passed 12 focused tests and final-image source checks; the same tests and local Ruff check passed.
- `az containerapp show` confirmed `aiops-dev-api--invasset-20261202-01` is both latest and 100%-traffic revision, external ingress on port 8080, app state `Succeeded`, the ACR registry binding uses `aiops-dev-apps-id`, and the image is the previously recorded serving digest. Six existing healthy revisions remain the rollback set.
- `az containerapp env workload-profile list` reported `api-d4` current/max/minimum `6/6/0`; the user-approved maximum `7` has not been applied. `az role assignment list` confirmed `AcrPull` for the registry-bound managed identity at registry scope and `Key Vault Secrets Officer` at the application vault scope, both without conditions. The user confirms the Container App uses managed identity for Key Vault access. `az policy assignment list` returned no assignments at the target resource group; app and environment policy-state queries returned no records.
- Sanitized environment metadata showed `AIOPS_GATEWAY_ASSERTION` is absent; credential-like env entries use `secretRef`. No secret values were read. The reviewed image update request contains `properties.template.containers`, not `properties.configuration.secrets`; the installed CLI preserves existing secret references. A temporary caller-side `Key Vault Reader` assignment was removed and verified absent.
- Role Assignment Verification: Verified for this image-only release. The app identity and its existing ACR/Key Vault role assignments are unchanged; no RBAC changes are included.
- Known limitation: live software groups were empty; no populated live-row parity claim is made. Candidate direct-ingress and endpoint qualification remain required after staging and before traffic movement.
- No candidate revision has been staged and no app capacity or traffic mutation has been performed.
- Awaiting the ordered `azure-validate` workflow; no validation status has been asserted manually.
