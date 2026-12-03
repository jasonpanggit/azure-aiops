# Inventory Dispatcher Candidate

> **Status:** Validated

## 1. Target and scope
- Recipe: Container App
- Deployment ID: `inventory-dispatcher-20261130-fix-01`
- Target: `aiops-dev-api`, container `api`, resource group `aiops-dev-rg`,
  Australia East, subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`,
  tenant `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Scope: stage the corrected immutable API image as a new revision at 0%
  configured traffic, then verify health and readiness. No traffic change,
  revision retirement, identity/configuration change, publisher Job update,
  or Job execution is in scope.
- Authorization: the user's explicit direction to fix and deploy the
  dispatcher/publisher authorizes this zero-traffic candidate staging. The
  separate traffic cutover remains excluded and requires a distinct plan.

## 2. Current state and rollback
- Setup and Azure context agree on the tenant and subscription above.
- Revision mode is `Multiple`. Healthy serving revision
  `aiops-dev-api--gateway-mi-20261113` uses
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`
  and receives 100% of configured traffic.
- Active revision `aiops-dev-api--0000022` uses the prior candidate
  `sha256:36718b0609ea79a4427932eeedf867415fc00a607d9074bf500e16af4680f56a`,
  is healthy, and receives 0%. The current app template also references this
  image. The candidate's revision-specific hostname is directly reachable;
  0% traffic is not an ingress boundary.
- The app uses its existing user-assigned identities and ACR identity. Do not
  change identity, registry, secrets, ingress, or capacity.
- Keep the known-good serving revision at 100% throughout this plan. If the
  candidate fails, leave it at 0% and preserve both existing revisions.

## 3. Candidate and change
- Candidate provenance: ACR build `cr7t`, a reviewed overlay on the exact
  staged dispatcher image. Exact immutable image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`
  (Linux/amd64), tag `dispatcher-fence-20261130-01`.
- Exact-image checks recorded in the publisher rollout evidence: focused
  candidate suite `cr7u` passed 212 tests; preserved regression suite `cr83`
  passed 95 tests; static module-callable and import compatibility checks
  found no removed public call signatures or imported symbols. Shared-filesystem
  exact-candidate checks `cr7y` confirmed synchronous and asynchronous
  onboarding reject the publisher-held source lock. These checks do not prove
  full live API behavior or an end-to-end production publication.
- The exact publisher/dispatcher coexistence evidence and disposable OneLake
  fencing tests are recorded in
  `.azure/deployments/inventory-publisher-20261116-03/deployment-plan.md`.
  The legacy serving API remains an incompatible writer; this plan does not
  route traffic or claim that it has been retired.
- Update tool: installed Azure CLI Container Apps extension `1.3.0b5`.
  `revision copy` copies the selected revision's full template and changes
  only the named container image. Its implementation resubmits the container
  environment entries but does not fetch or include app-level secret values
  on the normal image-only path. The current template has four `secretRef`
  entries and no `AIOPS_GATEWAY_ASSERTION` environment entry. Do not use
  `--yaml`, `secret set`, Terraform import/apply, or any path that retrieves,
  writes, or resubmits secret values.
- Source revision for the copy: `aiops-dev-api--0000022`. The current ingress
  traffic rule explicitly pins 100% to the serving revision and has no
  `latest` weight; a new revision therefore remains at 0% configured traffic.

## 4. Prerequisites and authorization
- Confirm the selected setup, active Azure context, exact source revision,
  target image digest/platform, traffic, health, and registry access before
  staging.
- Preserve the current API template, four secret references, existing
  identities, and serving revision. Never inspect, copy, persist, rotate, or
  resubmit the protected gateway assertion or live secret values.
- No production write or publication is part of candidate verification.
  Exercise only health/readiness and non-mutating checks on the revision
  hostname.

## 5. Validation plan
## All validation checks pass
- [x] 1. Confirm the approved plan, target, and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests, and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity, and policy.
- [x] 5. Verify staging revision routing, workload checks, coexistence evidence,
  and recovery. The legacy writer's incompatibility remains a cutover hold;
  no cutover or write test is in this plan.
- [x] Setup and Azure tenant/subscription agree; live revision mode, current
  serving image, candidate image, health, and traffic were checked.
- [x] Corrected candidate digest exists in the selected ACR and resolves to
  Linux/amd64.
- [x] Installed CLI implementation was reviewed: image update uses the
  existing full template; normal image-only revision copy does not fetch
  app-level secret values. Secret references remain references.
- [x] Exact-image focused tests and bounded compatibility evidence are
  recorded above with their limitations.

## 6. Deployment and verification
- Use only the reviewed `revision copy` image-only operation with the exact
  source revision, container name, immutable digest, and a fresh revision
  suffix. Do not change traffic or deactivate any revision under this plan.
- [ ] Immediately before update, recheck source revision, traffic, image
  digest, health, registry access, and candidate plan hash.
- [ ] After update, verify the new revision's health, `/health`, `/ready`, and
  that traffic remains 100% on the existing serving revision and 0% on the
  candidate.
- [ ] Confirm no source-data mutation occurred during candidate verification.
- Record post-stage results separately. A failed health/readiness check is a
  hold, not authorization to route traffic or retire the existing revision.
- The separate cutover plan remains the authority for any traffic change or
  legacy revision retirement after remaining writer and recovery evidence is
  reviewed.

## 7. Validation Proof

Read-only Azure validation completed 2026-11-30T07:37:12Z. Commands queried
only resource metadata, environment variable names, and secret-reference
names; no live environment values or secret values were read.

- `az account show --query '{subscription:id,tenant:tenantId}' -o json`
  matched `web/.env.local` for tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a` and subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- `az containerapp show -g aiops-dev-rg -n aiops-dev-api --query
  '{mode:properties.configuration.activeRevisionsMode,traffic:properties.configuration.ingress.traffic,template:properties.template.containers[].{name:name,image:image,env:env[].{name:name,secretRef:secretRef}}}' -o json`
  confirmed Multiple mode, template image `36718...`, four secret references,
  and no `AIOPS_GATEWAY_ASSERTION` environment entry.
- `az containerapp show -g aiops-dev-rg -n aiops-dev-api --query
  '{workloadProfile:properties.workloadProfileName,externalIngress:properties.configuration.ingress.external,traffic:properties.configuration.ingress.traffic}' -o json`
  confirmed `api-d4` workload profile and external ingress.
- `az containerapp revision list -g aiops-dev-rg -n aiops-dev-api --query
  '[].{name:name,active:properties.active,health:properties.healthState,provisioning:properties.provisioningState,trafficWeight:properties.trafficWeight,image:properties.template.containers[0].image}' -o json`
  confirmed healthy serving revision `aiops-dev-api--gateway-mi-20261113` at
  100% and healthy `aiops-dev-api--0000022` at 0%. No `latest` traffic rule
  is configured.
- The attached `aiops-dev-apps-id` identity has principal
  `1701d43c-bdc3-4ab7-9964-02cbbbc35a93`; its unconditional `AcrPull` assignment
  is scoped to the target registry. The API's `api-d4` profile permits up to
  five nodes and currently has two healthy active revisions. No policy
  assignment was returned at the API or resource-group scope.
- `az role assignment list --assignee-object-id 1701d43c-bdc3-4ab7-9964-02cbbbc35a93 --scope /subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.ContainerRegistry/registries/aiopsdevacr7h0ih3 --include-inherited --query '[].{role:roleDefinitionName,scope:scope,condition:condition}' -o json`
  returned the unconditional registry-scoped `AcrPull` role.
- `az containerapp env show -g aiops-dev-rg -n aiops-dev-cae --query
  'properties.workloadProfiles[].{name:name,type:workloadProfileType,minimumCount:minimumCount,maximumCount:maximumCount}' -o json`
  confirmed `api-d4` is a D4 profile with maximum count 5.
- `az policy assignment list --scope /subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.App/containerApps/aiops-dev-api`
  and the corresponding resource-group scope query returned `[]`.
- ACR metadata confirmed the candidate digest exists as `linux/amd64` with tag
  `dispatcher-fence-20261130-01`.
- `az acr manifest list-metadata -r aiopsdevacr7h0ih3 -n aiops-api` returned
  the exact `sha256:3b05...` digest with OS `linux` and architecture `amd64`.
- The installed extension is `1.3.0b5`. Source review of its normal
  `revision copy` path confirmed it copies the selected revision's template
  and changes the named image; it does not fetch app secret values. The
  current template has four secret references and no
  `AIOPS_GATEWAY_ASSERTION` environment entry. `--yaml`, Terraform import/apply,
  and secret-management commands are excluded.
- Exact-image ACR test and bounded compatibility evidence is recorded in
  `.azure/deployments/inventory-publisher-20261116-03/deployment-plan.md`.
  The shared-filesystem test verified the corrected dispatcher and publisher
  reject each other's held source lock. OneLake fencing tests used disposable
  paths; they did not mutate production data or prove full live API behavior.
- `az acr task show-run` confirmed build `cr7t`, focused tests `cr7u`,
  coexistence test `cr7y`, and regression suite `cr83` all have status
  `Succeeded`; ACR manifest metadata independently confirmed the exact digest
  and `linux/amd64` platform. The successful test run results are retained in
  the publisher plan rather than copied as unverified claims.
- Recovery for this staging-only action is to leave the existing 100% serving
  revision unchanged and keep the new candidate at 0%. No production write or
  publication was run.

The candidate-specific validation workflow passed for zero-traffic staging.
The unchecked Section 6 items are deployment and post-deployment checks.
This plan does not authorize a traffic change or legacy revision retirement.
