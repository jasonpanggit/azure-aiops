# Azure Deployment Plan

> **Status:** Validated

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-group-sql-20261202-01`.
- Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Resource group: `aiops-dev-rg`; region: Australia East.
- Container App: `aiops-dev-api`; container: `api`.
- Scope: stage and qualify grouped-software SQL collection for supported subscription-only canary scopes. Keep the existing serving revision and all rollback revisions.
- Authorized action: User said “proceed” after the specific recommendation to temporarily raise `api-d4` maximum from 8 to 9 and deploy this candidate. No revision retirement, role, identity, network, secret, or unrelated infrastructure changes.
- Excluded: do not push a commit until the exact source changes can be isolated from unrelated existing worktree changes.

## 2. Current state and rollback
- Current serving revision: `aiops-dev-api--software-sql-20261202-02`, 100% traffic, image digest `sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Revision mode is Multiple with external HTTPS ingress. All eight revisions are active and Healthy/Provisioned, with one replica each. The latest ready revision is the current serving revision; preserve all revisions and do not retire any.
- `api-d4` is at current/max 8 and min 0. User authorization covers a temporary maximum of 9 only if required to stage while preserving all revisions.
- The app uses managed identity `aiops-dev-apps-id`, which already has `AcrPull` at the ACR scope and `Key Vault Secrets Officer` at `aiops-dev-kv-7h0ih3`. Per the user, ACA uses this identity to access AKV. ACR admin is disabled. No identity, role, network, secret, or capacity changes have been made.
- The installed Container Apps extension is `1.3.0b5`. The image-only update builds a request from the current container template, including its environment entries, but does not resubmit `configuration.secrets`; existing secret-backed environment entries are references. Environment values were not printed or recorded, and the protected `AIOPS_GATEWAY_ASSERTION` name was not present in the inspected environment-name list.
- Recovery method: retain the known-good current serving revision and restore it to 100% traffic if candidate verification fails. This read-only endpoint change requires no data reversal.

## 3. Candidate and change
- Source: minimal five-file overlay on the exact current serving image; no repository source files were changed for this candidate. The overlay preserves the serving image's unrelated behavior.
- Build provenance: ACR build `cr9n`; the five copied source files matched the build context exactly. Candidate-image `compileall` passed.
- Candidate immutable image: `aiops-api:software-group-sql-20261202-01`, digest `sha256:25afb15e0fb22a115ac16393f47a2a893310911138d2a734649ef678a30dac26`, platform `linux/amd64`; base digest is the current serving digest above.
- Offline focused verification passed: 102 inventory SQL/read-port/rollout/status tests and 14 API router tests. `ruff check --ignore I001` passed for the overlay; unfiltered Ruff reported only two pre-existing import-order issues in the extracted router.
- Intended behavior: bounded, generation-pinned SQL grouping for subscription-only canary scopes with exact legacy response parity; legacy remains authoritative for unsupported scope dimensions and scopes with visible software mappings.
- Staging request: update only container `api` to the immutable candidate digest. The installed CLI implementation copies the existing container template and changes the selected image, preserving environment, resources, command/args, probes, mounts and other container fields; the request does not replace the app's configuration secrets.

## 4. Prerequisites and authorization
- Azure CLI account context must match the selected setup tenant and subscription.
- Candidate-specific source, image, build provenance, identity/registry access, capacity, routing, direct-ingress exposure, rollback and compatibility checks must pass before staging.
- User approval covers the temporary `api-d4` maximum increase from 8 to 9 and this candidate's staging, verification and traffic cutover. It does not cover retirement of any revision or other Azure changes.
- No new credentials, consent, or role assignment is needed for this image-only update; use the existing app managed identity and registry authorization.

## 5. Validation plan
## All validation checks pass
- [x] Confirm the approved plan, target and execution scope; compare the setup and Azure context; inspect current template, revisions, traffic, ingress, health, management owner, rollback and running workload.
- [x] Verify the exact candidate base, digest, platform, ACR build provenance, copied source files and focused test results.
- [x] Review the installed update tool implementation and request shape; verify container name, base revision, traffic configuration, replacement semantics and preserved settings without inspecting or resubmitting protected secret values.
- [x] Verify attached identities, registry authorization and effective pull/network access, role scopes/conditions/denies, capacity and policy. Capacity is full at 8/8; the approved temporary increase to 9 is the planned staging prerequisite if required.
- [x] Verify current direct revision ingress and rollback health, and assess request/data compatibility: this is a read-only GET path with no writer/schema change; focused tests cover parity, scope and mapping fallbacks. Candidate-specific direct endpoint proof remains mandatory before any traffic change.

## 6. Deployment and verification
- Raise `api-d4` maximum from 8 to 9 only if live state confirms the profile is full and this is needed to preserve all current revisions.
- Stage the exact candidate by immutable digest, preserve all existing revisions and traffic, and test the new revision through direct ingress.
- Cut over only after candidate-specific endpoint and parity verification. Keep the prior serving revision available for immediate rollback.
- Verify public health/readiness, authenticated grouped-software collection for an eligible subscription scope, unsupported-scope legacy behavior, final routing and revision health.

## 7. Validation Proof
- Preflight, 2026-12-02 UTC: `az account show` matched tenant `262a3a77-7d74-4684-8937-897d98d2a17a` and subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- `az containerapp show` confirmed `aiops-dev-api` is Succeeded in Multiple revision mode, with external HTTPS ingress, the `api-d4` profile, `aiops-dev-apps-id` attached, and registry `aiopsdevacr7h0ih3.azurecr.io` using that identity. Only `aiops-dev-api--software-sql-20261202-02` receives traffic (100%); it runs the expected base digest and is the rollback target.
- `az containerapp revision list` showed all eight revisions active and Healthy/Provisioned with one replica each. Public `/health` and `/ready` returned 200; direct `/health` and `/ready` on the serving revision and immediate rollback `aiops-dev-api--invasset-20261202-01` also returned 200.
- `az containerapp env workload-profile list` showed `api-d4` current/max 8, min 0. No capacity change has been made; user authorization covers a temporary maximum of 9 for staging.
- ACR admin is disabled and public network access is enabled. `aiops-dev-apps-id` has an unconditional `AcrPull` assignment at the registry scope; the running base image confirms the current identity/network path works. The same identity has the pre-existing `Key Vault Secrets Officer` role at `aiops-dev-kv-7h0ih3`; this release preserves that role and ACA's managed-identity configuration. No applicable policy assignments were returned for the API app; no deny assignments were found at the API resource group or ACR scope (subscription results were limited to ACA-managed environment resources). No role, network, identity or secret changes were made.
- The installed Container Apps CLI update implementation copies the existing container template, updates the selected container image, and does not include app-level `configuration.secrets` for this image-only request. Existing environment values were not printed or recorded; secret-backed environment entries remain references.
- Candidate provenance and offline verification: ACR build `cr9n`; immutable digest `sha256:25afb15e0fb22a115ac16393f47a2a893310911138d2a734649ef678a30dac26`, `linux/amd64`, based on the current serving digest. Five copied source files matched the build context; candidate `compileall` passed. 102 inventory SQL/read-port/rollout/status tests and 14 API router tests passed; `ruff check --ignore I001` passed for overlay files. The API image is Python-only; the Node.js runtime check is not applicable because this release does not deploy the separate Next.js web app.
- The previously authenticated software-list request returned HTTP 200 but no groups. A dual-empty live response is not a parity oracle; after staging, verify SQL source evidence, search for a populated eligible scope, and do not cut over until populated parity or an equivalent production-data oracle is established. Unsupported scopes and visible software mappings must remain on the legacy reader.
- Candidate staging, direct candidate endpoint checks and traffic cutover are not yet performed; these are deployment gates. The candidate's direct endpoint, SQL evidence and live parity must pass before any traffic change. The validated plan hash is recorded only by the ordered validation workflow.
