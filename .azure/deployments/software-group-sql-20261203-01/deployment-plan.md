# Azure Deployment Plan

> **Status:** Superseded — local container startup failed

## 1. Target and scope
- Recipe: Existing Container App image release.
- Deployment ID: `software-group-sql-20261203-01`.
- Setup: Development API in Australia East.
- Tenant: `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Subscription: `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Resource group: `aiops-dev-rg`; environment: `aiops-dev-cae`.
- App: `aiops-dev-api`; container: `api`.
- Management owner: Terraform infrastructure; use the approved image-only
  Container Apps workflow and document image drift. Do not apply Terraform.
- Approved actions: deactivate only the oldest revision
  `aiops-dev-api--fence-20261130-01`, verify freed capacity, stage the exact
  corrected image, perform authenticated direct-revision verification, and
  change traffic only if live SQL evidence and populated parity pass.
- Excluded: capacity increase, any other revision deactivation, changes to
  traffic before the gates pass, app configuration, identities, role
  assignments, secrets, network, jobs, web app, Fabric, Foundry, or Terraform.

## 2. Current state and rollback
- App revision mode is Multiple. Serving revision:
  `aiops-dev-api--software-sql-20261202-02`, Healthy/Provisioned, 100% traffic,
  image `sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Eight other revisions currently have 0% traffic; all nine are active and
  Healthy/Provisioned.
- Oldest revision to deactivate:
  `aiops-dev-api--fence-20261130-01`, Healthy, 0% traffic, one 4-CPU/16-GiB
  replica. Deactivation stops its replica and direct revision ingress but
  preserves its inactive revision record.
- Failed candidate `aiops-dev-api--0000023` is Healthy/Provisioned, 0% traffic;
  its authenticated software route returned HTTP 500 because its image omitted
  `sql_availability.py`. Do not deactivate it in this rollout.
- `api-d4` is D4, minimum 0, current 9, maximum 9. Each revision has one
  4-CPU/16-GiB replica. Deactivate the named oldest revision, then verify the
  live count has fallen below 9 before staging. Do not increase the maximum.
- App identity type is UserAssigned. The existing ACR binding uses
  `aiops-dev-apps-id`; preserve all three app identities, registry binding,
  Key Vault references, network, probes, environment names, and secret
  references. Do not inspect or resubmit secret values.
- Recovery method: keep the current serving revision explicitly at 100%;
  if a candidate gate fails after staging, restore that same revision to
  100%. The serving revision remains active and is the known-good rollback.

## 3. Candidate and change
- Base image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd`.
- Candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:aed46df2addbc84be902c04880850671d6d8c236979cb98b8cdb2ff3f86441a6`.
- Platform: `linux/amd64`; tag `software-group-sql-20261202-02`; ACR Task
  `cr9p`. The six source hashes and build details are in the approved root
  plan, Section 5.
- The overlay adds `sql_availability.py` and passes compilation plus six
  focused tests, but the image fails local API startup. Diagnostics found
  missing `operations.azure_mcp` and `api.grants`, followed by an outdated
  `api.dependencies.ApiContext` without `azure_mcp_provider`.
- Do not continue this deployment ID's validation workflow. A revised
  candidate and validation will use a fresh deployment ID after rebuilding
  and recording the candidate digest.
- The installed Container Apps extension is `1.3.0b5`. The image update
  replaces only the `api` container image in the latest revision template.
  The latest failed revision and serving revision were compared without
  reading environment values: container, resource requests, environment
  names, secret references, probes, command/args, and scaling match; image is
  the only difference.
- Stage with:
  `az containerapp update --name aiops-dev-api --resource-group aiops-dev-rg
  --container-name api --image
  aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:aed46df2addbc84be902c04880850671d6d8c236979cb98b8cdb2ff3f86441a6
  --output none`.
- The existing serving revision must remain at 100% through staging and
  candidate verification. The new revision remains at 0% until all gates pass.
  Verify actual traffic after each update; if routing changes unexpectedly,
  restore the serving revision and stop.

## 4. Prerequisites and authorization
- Target and Azure CLI tenant/subscription match the approved root plan.
- User approved the complete root plan, including deactivation of the named
  oldest revision, staging the exact digest, verification, and conditional
  cutover. No capacity increase is authorized.
- Registry access is provided by the unchanged user-assigned identity; the
  previous candidate image was pulled and started by this identity.
- No resource-group policy assignments were found; three existing
  subscription-level policy assignments were observed. No policy, role,
  identity, or infrastructure changes are included.
- `az quota list` could not return Microsoft.App quota because the
  `Microsoft.Quota` provider is unregistered. Do not register it: no Azure
  resource or profile capacity is added. The live ACA profile limit and
  post-deactivation slot are the relevant capacity checks.
- Use only the existing authorized API caller. Do not print or persist tokens
  or inventory rows.

## 5. Validation plan

## All validation checks pass
- [ ] Confirm the approved root plan, target, exact actions, and matching
      subscription/tenant.
- [ ] Verify candidate provenance, immutable digest, platform, source hashes,
      local image verification, and focused tests.
- [ ] Verify image-update request semantics, secret handling, app identity,
      ACR access, policy, and capacity plan.
- [ ] Confirm the oldest revision is still the authorized target, active,
      healthy, and at 0% traffic; confirm the serving revision is still healthy
      and at 100%.
- [ ] Verify the update request preserves the live container configuration and
      does not expose or resubmit secret values.
- [ ] Confirm post-stage health/readiness, direct ingress, SQL-source evidence,
      and populated parity are explicit deployment gates before any traffic
      change. Empty/empty is not a pass.

## 6. Deployment and verification
- Deactivate only
  `aiops-dev-api--fence-20261130-01` with
  `az containerapp revision deactivate --name aiops-dev-api
  --resource-group aiops-dev-rg --revision
  aiops-dev-api--fence-20261130-01 --output none`.
- Verify `api-d4` current count is below 9 before staging; stop if capacity
  has not been released. No profile increase or additional revision
  deactivation is allowed by this plan.
- Keep `aiops-dev-api--software-sql-20261202-02` at 100% while the candidate
  is staged and verified.
- Stage the exact candidate image using the command in Section 3 and confirm
  actual revision health, readiness, ingress, and traffic after the update.
- Test `/health`, `/ready`, and the authenticated software GET. Prove the
  actual SQL source and populated parity without logging bearer tokens or
  inventory rows.
- Only after all validation gates pass, route 100% to the candidate. Otherwise
  retain or restore 100% to
  `aiops-dev-api--software-sql-20261202-02`.
- Reconcile or document the image-only Terraform drift without applying
  unrelated resources.

## 7. Validation Proof
- Candidate build and focused tests are recorded in the root plan's Section 7.
- Live target, revisions, traffic, profile capacity, identity, registry binding,
  template parity, and policy assignments were rechecked on 2026-12-03.
- The candidate has not been staged. The oldest revision has not been
  deactivated. Current serving revision remains at 100%.
- Post-stage runtime and populated-parity gates are not pre-deployment
  validation results; they remain mandatory before the traffic cutover.
- Azure Resource Health reports this Container Apps type as unsupported.
- Validation is stopped pending a revised candidate and user approval.
