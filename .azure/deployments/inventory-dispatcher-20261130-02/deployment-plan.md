# Deployment Plan: Inventory Dispatcher API (semantic projection fix)

> **Status:** Validated

## 1. Target and scope

- Deployment ID: `inventory-dispatcher-20261130-02`.
- Target: the existing `aiops-dev-api` Container App in the setup-selected
  resource group, subscription, and region.
- Scope: build and validate an immutable API candidate containing the
  semantic inventory projection fix, then stage it at 0% traffic only if all
  candidate-specific checks pass.
- Do not change traffic, identities, registry configuration, secrets, or
  unrelated resources. Preserve the current serving revision and the failed
  prior candidate for recovery and evidence.

## 2. Current state and recovery point

- The selected `web/.env.local` setup and active Azure context agree on tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a` and subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- API revision mode is `Multiple`. Healthy serving revision
  `aiops-dev-api--gateway-mi-20261113` uses immutable image
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`
  and receives 100% of traffic.
- Failed candidate revision `aiops-dev-api--0000021` uses
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:5e167c7957c4788d2ab17a7488c71f7bd4d506daca3fb30e6daacbb0117eb83e`
  and receives 0% of traffic. Its manifest remains in ACR under tag
  `inventory-dispatcher-20261117-03`.
- The app template retains the existing `apps`, Data Agent OBO, and dedicated
  inventory-trigger user-assigned identities. Do not expose or resubmit
  secret values.

## 3. Candidate and change

- Candidate image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:36718b0609ea79a4427932eeedf867415fc00a607d9074bf500e16af4680f56a`
  (Linux/amd64), tagged
  `dispatcher-semantic-fix-20261130-01`.
- ACR build `cr7n` succeeded. The candidate is a minimal overlay on the
  failed dispatcher image, pinned to its full base digest; the patch changes
  only semantic inventory projection behavior.
- The source change in `src/fabric/sync_service.py` omits inventory rows that
  do not resolve to an active ontology entity from the semantic projection,
  while preserving the authoritative Bronze inventory row. The regression
  test is in `tests/test_fabric_sync_service.py`.
- Exact-image ACR test run `cr7p` passed all 95 tests, including execution of
  the candidate's semantic projection code. The run used the immutable digest
  above; one unrelated Starlette deprecation warning was emitted.

## 4. Validation checks

- [x] Confirm the selected setup, Azure tenant/subscription, live API revision
  mode, traffic, candidate base, registry access, and recovery revision.
- [x] Verify the reviewed source manifest includes only the intended candidate
  inputs and preserves existing user changes.
- [x] Build and verify the exact immutable image digest.
- [x] Run exact-image regression and source-patch integrity checks.
- [x] Confirm the candidate-specific staging procedure preserves the serving
  revision at 100% and the candidate at 0% traffic.

## All validation checks pass

This is an explicitly scoped image-only update to an existing Container Apps
API. No Bicep or Terraform infrastructure deployment is in scope; running an
infrastructure what-if or applying unrelated Terraform drift would not validate
this candidate.

- [x] 1. Confirm the active Azure context, selected setup, target app, revision
  mode, traffic weights, recovery revision, and current health.
- [x] 2. Verify the exact immutable candidate digest and Linux/amd64 platform;
  build the projection-only overlay on the pinned base image.
- [x] 3. Run regression checks locally and against the exact candidate image.
- [x] 4. Verify the attached API managed identity has registry-scoped `AcrPull`.
- [x] 5. Verify the installed Container Apps extension and candidate-specific
  image-update procedure preserve existing secret references and keep the
  known-good serving revision at 100% with the candidate at 0%.

## 5. Deployment and verification

No update is authorized by this plan until the candidate-specific validation
workflow completes and the exact image digest is recorded. If staged, verify
candidate readiness and health while retaining 0% traffic. Do not cut traffic
over under this plan.

## 6. Recovery

Keep the currently serving revision and immutable image available. If the
candidate fails readiness, leave it at 0% traffic and make no cutover.

## 7. Validation Proof

Validation evidence recorded 2026-11-30:

- `az account show --subscription 890c9bfc-d09c-4143-9ce5-465e75e3eecc
  --query '{tenant:tenantId,subscription:id}' --output json` confirmed tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a` and the selected subscription.
- `az containerapp show --name aiops-dev-api --resource-group aiops-dev-rg
  --subscription 890c9bfc-d09c-4143-9ce5-465e75e3eecc ...` confirmed Multiple
  revision mode, `aiops-dev-api--gateway-mi-20261113` at 100%, and the prior
  failed candidate at 0%. The existing identities and secret references are
  retained; secret values were neither read nor recorded.
- `az role assignment list --assignee-object-id
  1701d43c-bdc3-4ab7-9964-02cbbbc35a93 --scope
  /subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.ContainerRegistry/registries/aiopsdevacr7h0ih3
  --include-inherited --query '[].{role:roleDefinitionName,scope:scope}'
  --output table` confirmed registry-scoped `AcrPull` for the attached `apps`
  identity. Terraform source review confirmed the same least-privilege
  assignment and API dependency on it.
- ACR build `cr7n` succeeded; the published candidate digest is
  `sha256:36718b0609ea79a4427932eeedf867415fc00a607d9074bf500e16af4680f56a`
  (Linux/amd64). Exact-image ACR run `cr7p` passed 95 tests, including the
  semantic projection regression.
- `az extension show --name containerapp --query version --output tsv`
  returned `1.3.0b5`. Serving `/health` and `/ready` each returned HTTP 200.
- The focused local test suite passed 80 tests; Ruff and `git diff --check`
  passed. The disposable update test confirmed the image-only procedure
  preserves existing secret references and leaves the serving revision at
  100% while the new revision receives 0%.

The candidate-specific Azure validation workflow passed. The final workflow
step records the validated plan hash in the colocated checkpoint. Staging is
limited to the exact candidate digest at 0% traffic.
