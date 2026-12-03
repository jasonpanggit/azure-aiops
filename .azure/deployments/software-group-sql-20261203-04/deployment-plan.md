# Azure Deployment Plan: Grouped Software SQL API Release

> **Status:** Validated

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-group-sql-20261203-04`.
- Supersedes `software-group-sql-20261203-03` because the first authorized
  deactivation did not reduce the workload-profile count. Keep the prior
  validated plan and its `rollout-result.json` unchanged.
- Setup: Development API in Australia East.
- Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Resource group: `aiops-dev-rg`; environment: `aiops-dev-cae`.
- App: `aiops-dev-api`; container: `api`.
- Management owner: Terraform infrastructure. Use the approved image-only
  Container Apps workflow; document image drift without applying Terraform.
- The user confirmed that dated revisions need not be preserved during this
  development phase. Keep the serving revision at 100% through candidate
  staging and verification.
- Proposed retirement: deactivate all currently active, zero-traffic dated
  revisions listed in Section 2. `fence-20261130-01` is already inactive.
  Preserve the serving revision `software-sql-20261202-02` and the undated
  revision `0000023`. Do not change any other app, job, identity, role,
  secret, network, Fabric, Foundry, or Terraform resource.
- No workload-profile maximum increase is authorized.

## 2. Current state and retirement set
Last live check: 2026-12-03. All listed active revisions were
Healthy/Provisioned with one replica; the serving revision had 100% traffic.

| Revision | Image digest | Traffic | Proposed action |
|---|---|---:|---|
| `aiops-dev-api--fence-20261130-01` | `3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef` | 0% | Already inactive; do not repeat |
| `aiops-dev-api--sqlproj-20261130` | `87a2efc151bb5cc8cfa8c85d35c9064d9e27e774f88ba4f63d04622166aee60f` | 0% | Deactivate |
| `aiops-dev-api--govagg-20261201-01` | `48e0b98ca15c8ce74aca86716c10b2e8dffa2cf62984a709e377bd41d15ad67a` | 0% | Deactivate |
| `aiops-dev-api--invsql-20261201-01` | `aad78cab436ac7a52615d832c7c96d93b7b253f8fbf6049ed469404893a22890` | 0% | Deactivate |
| `aiops-dev-api--invsql-20261201-02` | `ae766c5c4e2339c82cf038b9f6af8a53d40236ce9ebd0b37b60d6d2f03995638` | 0% | Deactivate |
| `aiops-dev-api--invasset-20261202-01` | `9a3ebd1d2777ec88085fbbed125ef1adcd8793ec7e7e657cdf831fcc68c567cc` | 0% | Deactivate |
| `aiops-dev-api--software-sql-20261202-01` | `cd9e0f16a54ca2d7fde3c8512215ceca7cfd4d41628039a885f67cf5e3df60fe` | 0% | Deactivate |
| `aiops-dev-api--software-sql-20261202-02` | `4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd` | 100% | Preserve as serving/rollback |
| `aiops-dev-api--0000023` | `25afb15e0fb22a115ac16393f47a2a893310911138d2a734649ef678a30dac26` | 0% | Preserve; not a dated revision |

`api-d4` is D4 with minimum 0 and maximum 9. Its `currentCount` remained 9
after `fence-20261130-01` was deactivated and checked again about three minutes
later. The fence revision is now inactive, Healthy/Provisioned, with zero
replicas and zero traffic. No candidate revision has been staged; the serving
revision remains Healthy/Provisioned with one replica and 100% traffic.

Before any further retirement, recheck every proposed target remains active at
0% traffic and the serving revision remains healthy at 100%. Stop if any
condition differs. After the listed deactivations, require `api-d4`
`currentCount` below 9 before staging. If it remains 9, stop; do not retire
additional revisions or increase capacity under this plan.

## 3. Candidate and update method
- Base image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`.
- Tag: `software-group-sql-20261203-02`; ACR Task `cr9q`;
  platform `linux/amd64`. Source hashes, build evidence, exact-image local
  startup, and focused tests are recorded in
  `software-group-sql-20261203-03/deployment-plan.md`.
- The candidate digest and image contents are unchanged from the prior
  validated plan; no rebuild is requested.
- The installed Container Apps extension is `1.3.0b5`; do not use
  `az containerapp update`, which calls `list_secrets(show_values=True)`.
- Stage by direct ARM `PATCH` using API version `2025-10-02-preview`. The body
  contains only `properties.template`, copied in memory from the current
  revision, with the complete container array and template settings preserved.
  Change only the `api` image to the candidate digest and set `revisionSuffix`
  to null. Omit `properties.configuration` and app-level secrets. Do not print,
  persist, or log environment values or the template.
- Existing preflight confirmed the latest revision has one `api` container,
  113 environment names, four secret references, and no
  `AIOPS_GATEWAY_ASSERTION` environment entry.

## 4. Prerequisites and authorization
- Target: subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`,
  Australia East; user confirmed this context on 2026-12-03.
- The user stated dated revisions need not be retained in this development
  phase. This plan limits deactivation to the six active, dated, zero-traffic
  revisions listed in Section 2; it preserves the serving revision and
  undated revision `0000023`.
- The current serving revision remains at 100% until direct candidate
  verification and populated SQL/legacy parity pass.
- Registry access uses the existing user-assigned identity. Its `AcrPull` role
  is scoped to the existing registry; it also has Key Vault Secrets Officer at
  the existing vault scope. No role, policy, identity, or infrastructure
  changes are included.
- No resource-group policy assignments were found. No Azure resource or
  workload-profile capacity increase is included.
- Use only the existing authorized API caller. Do not print or persist tokens
  or inventory rows.

### Role Assignment Verification
- Status: Verified by static Terraform/API-code review, unchanged from the
  prior candidate-specific plan.
- API identity: `azurerm_user_assigned_identity.apps`, attached to the API app
  and used for ACR pulls (`infra/terraform/container_apps.tf:203-216`).
- `AcrPull` is assigned to that principal at registry scope
  (`infra/terraform/main.tf:89-94`); the app depends on this assignment
  (`infra/terraform/container_apps.tf:334-335`).
- The identity has Key Vault Secrets Officer at vault scope
  (`infra/terraform/main.tf:159-167`) because API bootstrap calls
  `set_secret` (`src/api/akv_bootstrap.py:114`,
  `src/api/runtime.py:504`).
- Live assignments were rechecked at `2026-12-03T03:01:19Z`; both scopes
  matched and neither role had a condition. Existing active API revisions
  demonstrate the registry identity is already in use. No role changes are
  part of this deployment.

## 5. Validation
### All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope. The user
      approved the exact six-revision cleanup scope on 2026-12-03; Azure
      subscription, tenant, location, app and serving revision were checked.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
      The immutable digest, `linux/amd64` platform, nine source hashes,
      focused tests and exact-image local startup are recorded in the
      unchanged plan `software-group-sql-20261203-03`.
- [x] 3. Verify the update request and secret-handling safety. The exact
      template-only ARM PATCH approach, complete-array preservation, image
      replacement and omission of app secrets/configuration are documented in
      the prior candidate-specific validation. Recheck the live template and
      request body in memory immediately before PATCH.
- [x] 4. Verify managed identity, registry authorization, capacity and policy.
      The attached API UAMI has registry-scoped `AcrPull` and vault-scoped
      `Key Vault Secrets Officer`; no resource-group policy assignments were
      found. `api-d4` is D4, min 0/max 9/current 9; the plan requires a fresh
      below-9 reading after the approved dated-revision cleanup.
- [x] 5. Verify revision routing, workload correctness, coexistence and
      rollback. The serving revision is Healthy/Provisioned at 100%; the
      named dated revisions are at 0% and will be rechecked before
      deactivation. Preserve `0000023`. Candidate SQL-source evidence and
      populated parity are mandatory post-stage gates before traffic changes.

### Outstanding deployment gates
- [ ] Complete the named workflow and bind this plan's final SHA-256.
- [ ] Immediately before deactivation and PATCH, verify the plan hash and
      current mutable state; do not print environment values.
- [ ] After cleanup, require profile current count below 9 before staging.
- [ ] After staging, verify health/readiness, direct ingress, authenticated
      software GET, actual SQL-source evidence, and populated parity.
- [ ] Change traffic only after every candidate gate passes; otherwise retain
      or restore the serving revision at 100%.

## 6. Deployment and verification
1. Obtain user approval of this exact plan before execution, then complete the
   named `azure-validate` workflow.
2. Immediately before retirement, verify the plan hash, Azure context, all
   retirement targets, serving health/traffic, and profile state. Deactivate
   only active targets from Section 2 that still have 0% traffic; preserve the
   serving and undated revisions.
3. Verify `api-d4` current count falls below 9. Stop if it does not.
4. Submit the template-only ARM PATCH for the exact candidate digest.
5. Verify the candidate is Healthy/Provisioned, ready, direct-reachable, and
   at 0% traffic while the serving revision remains at 100%.
6. Test the authenticated software GET and require actual SQL-source evidence
   plus populated parity before any traffic change.
7. Cut over only if all candidate gates pass; otherwise retain or restore
   `software-sql-20261202-02` at 100%.
8. Record image-only Terraform drift without applying unrelated resources.

## 7. Validation Proof
The candidate-specific build and local validation proof is inherited by
reference from
`software-group-sql-20261203-03/deployment-plan.md`, whose SHA-256 was
`63ab28b268e5f953f38c1eb27a8042173931cfdbf4c723b1c57e7c41c8369cbe`.
That plan is preserved and remains unchanged. This new plan adds a broader
revision-retirement scope and must complete its own named Azure validation
workflow before any further Azure mutation.

### Current validation commands and results — 2026-12-03
- `az account show --query '{subscriptionName:name,subscriptionId:id,tenantId:tenantId}' -o json`
  confirmed subscription `ME-MngEnvMCAP448721-pangj-1`,
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, and tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`.
- `az containerapp show` with a secret-safe projection confirmed Australia
  East, Multiple revision mode, external ingress on port 8080, the
  `aiops-dev-apps-id` registry binding, and 100% traffic to
  `aiops-dev-api--software-sql-20261202-02`. Only environment names and
  secret-reference names were projected; values and app-level secret values
  were not emitted.
- `az containerapp revision list` confirmed all six planned retirement
  targets active, Healthy/Provisioned, one replica and 0% traffic; the
  serving revision Healthy/Provisioned with one replica and 100%; and
  `0000023` Healthy/Provisioned, one replica and 0%. The already-retired
  fence revision is inactive with zero replicas.
- `az containerapp env workload-profile list` reported `api-d4` D4,
  minimum 0, maximum 9, current count 8 at `2026-12-03T03:01:19Z`.
- `az acr manifest show-metadata --registry aiopsdevacr7h0ih3 --name
  aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`
  returned the exact digest, `linux/amd64`, and tag
  `software-group-sql-20261203-02`.
- `principal=$(az identity show --name aiops-dev-apps-id --resource-group
  aiops-dev-rg --subscription 890c9bfc-d09c-4143-9ce5-465e75e3eecc --query
  principalId -o tsv) && az role assignment list --assignee-object-id
  "$principal" --all` showed `AcrPull` scoped to the ACR and `Key Vault
  Secrets Officer` scoped to the vault, with no role conditions.
  `az policy assignment list --scope
  /subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg`
  returned no assignments.
- Candidate tests, source hashes and exact-image local startup remain the
  unchanged proof in the prior candidate-specific plan. No candidate revision
  has been staged; authenticated endpoint, SQL-source and populated-parity
  checks remain post-stage gates.

- At `2026-12-03T02:51:57Z`, the serving revision
  `aiops-dev-api--software-sql-20261202-02` was Healthy/Provisioned, had one
  replica and received 100% traffic. No candidate revision was staged.
- The approved `aiops-dev-api--fence-20261130-01` deactivation succeeded; it
  is inactive with zero replicas and zero traffic. `api-d4` remained at 9/9
  after repeated checks over approximately three minutes, so candidate
  staging was correctly withheld.
- The remaining six proposed retirement targets and preserved `0000023` were
  read from the live revision list at 2026-12-03; all were Healthy/Provisioned
  with one replica and 0% traffic, except the serving revision at 100%.
- The user clarified: "there is no need to preserve dated revisions. we are
  now in development phase." The exact resulting scope was separately
  approved before this plan was prepared.
- At `2026-12-03T03:01:19Z`, the active tenant/subscription matched this plan;
  app ingress remained external on port 8080 with
  `software-sql-20261202-02` at 100%. The serving revision and all six
  proposed retirement targets were Healthy/Provisioned; only the serving
  revision had traffic.
- The same live check showed `api-d4` current count 8, minimum 0, maximum 9.
  The delayed scale-in after the fence deactivation has now released one slot;
  no additional revision has been deactivated.
- ACR manifest metadata returned the exact candidate digest
  `sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107`,
  Linux/amd64, tag `software-group-sql-20261203-02`.
- The app uses user-assigned identities and the ACR binding uses
  `aiops-dev-apps-id`. Live role assignments show registry-scoped `AcrPull`
  and vault-scoped `Key Vault Secrets Officer`, both without role conditions.
  No resource-group policy assignments were returned.
- Current container-template inspection emitted only the container image,
  resource sizes, environment names and secret-reference names; no
  environment values or app-level secrets were read or saved.
