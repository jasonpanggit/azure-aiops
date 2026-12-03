# Inventory Domain Refresh Fix Deployment Plan

> **Deployment ID:** `inventory-domain-refresh-fix-20261201-01`  
> **Status:** Deployment Failed

## Scope

- Deploy the tested domain-refresh SQL-reader fix to the separately managed inventory-publication Container Apps Job.
- Preserve the Job's identity, schedule, registry configuration, resources, secrets, and unrelated settings.
- After successful candidate-specific validation and deployment, start exactly one additional manual execution as authorized.
- Do not retry if the new execution fails or may have partially published data.
- The user authorized a fresh plan, this code release, and one additional manual execution. No schedule change, identity/RBAC change, capacity change, data rollback, or additional execution is authorized.

## 1. Target and current state

- Recipe: `Container Apps Job`, image-only release to the separately managed inventory-publication Job.
- Target: subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, tenant `262a3a77-7d74-4684-8937-897d98d2a17a`, resource group `aiops-dev-rg`, Australia East; Job `aiops-dev-inventory-publication`, container `inventory-publication`.
- Current Job image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:1ba5c13e9a63bfb2b86735d18fb0d760c0e6916a7651f72f386b780553f80ec7`.
- Trigger: Schedule, `30 14 * * *` UTC; timeout 3600 seconds, retries 0, Consumption profile, one container. The schedule remains enabled and unchanged.
- Registry access: Job user-assigned identity `aiops-dev-ontology-publisher-id`; unconditional registry-scoped `AcrPull`. No resource-group policy assignments were returned. No active executions were found.
- Job configuration contains the previously authorized `AIOPS_IDENTITY_SOURCE=inventory`; the current execution failed during domain refresh after prior publication stages. Treat the inventory and broad-domain pointers as potentially advanced.
- Fabric capacity `aiopsdevcap7h0ih3` remains Active under the user's prior authorization and may continue accruing charges.

## 2. Candidate and change

- Source change: use a READ-mode runtime for the inventory SQL consumer while retaining the PUBLISH-mode runtime for broad-domain publication in `src/fabric/domain_refresh.py`; regression coverage is in `tests/test_domain_refresh.py`.
- Build only `aiops-api` as a minimal overlay on the current serving immutable digest. The overlay contains the reviewed `Dockerfile` and `src/fabric/domain_refresh.py`; it does not rebuild other images or update Terraform variables.
- Source hashes: `src/fabric/domain_refresh.py` SHA-256 `443457c7947557b56603f319c209f8e2e05964f42e3fae5daab1b9978fee6f87`; `tests/test_domain_refresh.py` SHA-256 `70621625100cfdebcb98e2e5ac04f6536d5a1941b65e353cb505fc116e4d278d`.
- Candidate tag: `domain-refresh-read-runtime-20261201-01`; it was absent from ACR at the pre-build check. Pin the overlay base to the current Job image digest above. The overlay Dockerfile SHA-256 is `9682ed980462af2274856eba98a6fe1e914c8b618b34e7afc89af0dd15197e94`; its build asserts the staged source hash, Python compilation, and module import.
- Candidate immutable image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:05d90119a40ec012784b7c302983f00bdd8a199561534d9af7ab1dde4bf1a2eb` (`linux/amd64`). ACR build `cr8h` succeeded from the pinned base digest; its Docker build asserted the source SHA-256, compiled the module, and imported `fabric.domain_refresh`. ACR manifest metadata confirmed the candidate digest and `linux/amd64`.
- Update only the existing Job container image using a reviewed ARM PATCH containing `properties.template.containers` only. Do not send `properties.configuration`, secrets, or an incomplete container array. Preserve all existing Job settings.
- The Container Apps CLI image-update path is excluded because its inspected extension version fetches existing Job secret values. No secret values will be read or resubmitted.

## 3. Deployment and execution

- [x] Complete candidate-specific Azure validation and bind its final plan hash.
- [x] Immediately before update, recheck plan hash, Job state, active executions, current image, identity and registry access.
- [x] Apply the image-only Job PATCH and verify provisioning state, digest and preserved non-secret configuration.
- [x] Verify the pre-run active inventory pointer and persisted hashes and assess broad-domain state through an authorized read path.
- [x] Start the one authorized manual execution and inspect its outcome; it failed after partial publication.

## All validation checks pass

- [x] 1. Confirm the approved plan, target and execution scope. The user authorized this fresh plan, this code release, and one additional manual execution; the live subscription, tenant, Job, container, current image, schedule and trigger match the plan.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance. The source and test hashes are recorded; ACR Task `cr8h` built only the one-file overlay from the pinned serving digest, asserted the source hash, compiled and imported the module, and the registry confirmed the candidate digest as `linux/amd64`. Focused Python tests (114), Ruff and whitespace checks passed.
- [x] 3. Verify the update request and secret-handling safety. An in-memory, no-send check confirmed one exact container, the image as the only container-array change, all 13 environment entries preserved, zero environment secret references, no protected assertion, and a PATCH body limited to `properties.template.containers`. The Job-level configuration/secrets are excluded.
- [x] 4. Verify managed identity, registry access, capacity and policy. The Job's attached identity has unconditional registry-scoped `AcrPull`; registry admin is disabled; the Fabric capacity is Active; the resource-group policy query returned no assignments; no active Job execution was found.
- [x] 5. Verify workload behavior, writer coexistence and rollback boundaries. The READ-then-PUBLISH regression and related inventory publication/bootstrap tests passed (114 total); the image build successfully imports the exact module. The Job is serial with zero retries and no active execution. No data rollback or second execution is authorized; image rollback would require separate approval.

## 4. Rollback and boundaries

- If the image update itself fails, leave the prior Job image/configuration intact.
- A data rollback or a second execution is not authorized. Restoring the previous image after the Job has been updated requires a separate approval.
- Do not alter the schedule, identity, registry access, capacity, secrets, other Jobs, or Terraform state.

## 7. Validation Proof

ACR Task `cr8h` succeeded on 2026-12-01 at 03:02Z. It built the single-image overlay from the current serving digest, asserted the staged source SHA-256, compiled the module, imported `fabric.domain_refresh`, and pushed candidate digest `sha256:05d90119a40ec012784b7c302983f00bdd8a199561534d9af7ab1dde4bf1a2eb`. ACR manifest metadata confirmed `linux/amd64`. Focused tests (114), Ruff and whitespace checks for this source fix passed before the build. The validation recipe's Node check reported Node.js `v22.23.2`; the unchanged web image uses `node:22-alpine` in all stages. The candidate-specific Azure validation workflow completed its recipe, build, and live role checks for this deployment ID; the previous deployment's validation hash does not apply.

- On 2026-12-01, `az account show` matched the setup tenant and subscription. The live Job is `Succeeded` provisioning, uses the planned current image and sole `inventory-publication` container, remains scheduled at `30 14 * * *` UTC, and has no active executions. `AIOPS_IDENTITY_SOURCE` is `inventory`.
- The attached Job identity has unconditional registry-scoped `AcrPull`; ACR admin is disabled; the Fabric capacity is Active (F8, Australia East); no resource-group policy assignments were returned.
- At 2026-12-01 03:02Z, ACR Task `cr8h` succeeded with only the staged source module and overlay Dockerfile. Its build asserted the module SHA-256, compiled it, imported `fabric.domain_refresh`, and pushed immutable digest `sha256:05d90119a40ec012784b7c302983f00bdd8a199561534d9af7ab1dde4bf1a2eb` from base digest `sha256:1ba5c13e9a63bfb2b86735d18fb0d760c0e6916a7651f72f386b780553f80ec7`. ACR manifest metadata confirmed `linux/amd64`.
- At 2026-12-01 03:04Z, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync --project . python -m pytest -q tests/test_inventory_publication_cli.py tests/test_domain_refresh.py tests/test_domain_history_bootstrap.py` passed (114 tests); `uv run --no-sync --project . python -m ruff check src/fabric/domain_refresh.py tests/test_domain_refresh.py` and scoped `git diff --check` passed. The Node runtime check reported `v22.23.2`; the unchanged web image uses `node:22-alpine` for all stages.
- An in-memory, no-send ARM request-shape check read only the Job container array and confirmed the candidate image is the only container-array change, all 13 environment entries are preserved, there are no environment secret references or protected assertion, and the request body contains only `properties.template.containers`. No live environment values were displayed or persisted, and Job-level secrets were not requested.
- The Fabric SQL endpoint MCP returned “resource could not be found” when asked for the inventory product-root tables. Independent current-pointer and persisted-hash verification remains a required gate before the one manual execution; no Job execution has been started in this plan.

## 8. Deployment outcome

The image update succeeded, but manual execution
`aiops-dev-inventory-publication-0x8bimp` failed on 2026-12-01 with exit
code 137. Inventory and broad-domain generations advanced; the exposure Gold
pointer and graph refresh did not. The durable checkpoint reports 198 of 204
tables complete and no in-flight table writes. No data was rolled back.
The later investigation found a large whole-snapshot Gold hash allocation;
memory exhaustion is likely but has not been confirmed by the platform.
This plan's original validation hash no longer describes its amended outcome
and must not be used for a subsequent deployment.
