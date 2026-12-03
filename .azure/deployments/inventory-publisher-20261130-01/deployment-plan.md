# Inventory Publisher Job Update

> **Status:** Deployed

## 1. Target and scope
- Recipe: Existing Container Apps Job image-only release
- Deployment ID: `inventory-publisher-20261130-01`
- Target: scheduled Job `aiops-dev-inventory-publication`, container
  `inventory-publication`, resource group `aiops-dev-rg`, Australia East,
  subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`,
  tenant `262a3a77-7d74-4684-8937-897d98d2a17a`.
- Scope: update only the container image to the exact fenced publisher
  candidate. Preserve its user-assigned identity, ACR identity, schedule,
  retry/timeout, command, arguments, resources, and environment bindings.
- Excluded: schedule changes, identity/RBAC changes, secret changes, Job
  execution unless separately approved, and unrelated ontology-publisher
  resources.
- Management/reconciliation: no Terraform `azurerm_container_app_job`
  resource for this inventory Job was found; Terraform holds only its
  deployment binding/trigger authorization. Use the existing Job's
  image-only CLI update.

## 2. Current state and recovery
- Current image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`.
- Trigger: schedule `30 14 * * *` UTC, parallelism 1, completion count 1,
  retries 0, timeout 3600 seconds. The 2026-11-18 through 2026-11-29
  scheduled executions failed; no active execution was observed at
  preparation time. The next scheduled run remains enabled.
- The Job uses user-assigned identity
  `aiops-dev-ontology-publisher-id`; its registry binding uses that identity
  and the identity has unconditional registry-scoped `AcrPull`. The Fabric
  capacity is currently `Active`. No Job- or resource-group policy
  assignments were returned.
- Existing publisher/API output and connection bindings were previously
  compared without recording their values. Preserve them; do not dump or
  resubmit environment values or secrets.
- Recovery: before any candidate execution, an image-update failure leaves
  the old Job configuration in place. After the API cutover, do not restore
  or execute the incompatible old publisher image. If the candidate fails,
  keep the Job from starting another run and prepare a compatible replacement;
  the old API writers remain retired.

## 3. Candidate and change
- Candidate tag `publisher-source-fence-20261130-01`, immutable image
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:1491812dbcec527d38866414c6b666a2c4deddc7bf526b8902b98fc7c9aabdeb`
  (`linux/amd64`). ACR build `cr7v`, exact-image test run `cr7w`, and exact
  dispatcher/publisher source-lock test `cr7y` all report `Succeeded`.
  Detailed bounded evidence and limitations are in
  `.azure/deployments/inventory-publisher-20261116-03/deployment-plan.md`.
- The candidate includes source-write fencing and the status-aware optional
  Cost Management path. Isolated OneLake/Delta takeover tests rejected stale
  writes, and the shared-filesystem test verified synchronous and
  asynchronous onboarding reject the publisher-held source lock. These
  checks do not prove a full live Job publication, managed-identity
  end-to-end access for every destination, or production data correctness.
- The installed extension automatically selects the only existing container
  when `--image` is supplied without `--container-name`. Use that behavior for
  the confirmed single-container Job; do not rely on an explicit container
  name being passed through the extension's update handler.
- Update only the sole container with:
  `az containerapp job update -g aiops-dev-rg -n aiops-dev-inventory-publication --image aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:1491812dbcec527d38866414c6b666a2c4deddc7bf526b8902b98fc7c9aabdeb`.
- Do not use `--yaml`, `--env-vars`, `--command`, `--args`, or other
  configuration flags. The image-only handler copies the existing container
  array, including its non-secret environment bindings, and changes only the
  sole container image. Its ordinary path does not fetch or include Job-level
  secret values; the YAML path may retrieve protected values. This Job's
  environment bindings are deployment identifiers, storage paths, and
  managed-identity Fabric configuration, not credentials.

## 4. Prerequisites and authorization
- The API cutover plan `inventory-dispatcher-cutover-20261130-02` must have
  retired both incompatible API revisions before the Job image is changed.
  Complete the Job update before routing API traffic to the new dispatcher.
- Recheck the active Azure context, Job digest/trigger/executions, publisher
  identity, ACR role, candidate digest/platform, capacity, and policy
  immediately before update.
- The image update preserves the existing schedule. The next scheduled
  execution at 14:30 UTC will use the new image and write to the
  configured Fabric/OneLake destinations.
- Approval recorded: user message "proceed" on 2026-11-30, following
  presentation of the exact image update and its automatic next scheduled
  publication. A separate manual execution remains excluded and requires
  explicit approval.

## 5. Validation plan

## All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity and policy.
- [x] 5. Verify workload correctness, writer coexistence and rollback.
- [x] Verify the deployment sequence requires API legacy-writer retirement
  before the Job update and API candidate traffic, with a just-in-time live
  check before execution.
- [x] Verify identity, ACR access, active capacity, policy and no active
  executions.
- [x] Confirm authorization for the automatic scheduled publication;
  separate authorization is required before any manual start.

## 6. Deployment and verification
- [x] After confirming API legacy revisions were inactive and dispatcher
  traffic remained held at 0%, updated the Job image and verified its live
  digest and unchanged trigger, identity, registry binding, command, resources
  and environment names before enabling API candidate traffic.
- [x] Did not start a manual Job execution. The next scheduled execution is
  at 2026-11-30 14:30 UTC; verify its output and data freshness after it runs.
  Until then, live publication correctness is not verified.
- Post-deployment evidence: `deployment-result.json`.

## 7. Validation Proof

Read-only candidate and rollout validation completed 2026-11-30 between
08:06Z and 08:09Z. No Job configuration or production data was changed.

- `az account show --query '{subscription:id,tenant:tenantId,name:name}' -o
  json` matched `AZURE_SUBSCRIPTION_ID` and `AZURE_TENANT_ID` in
  `web/.env.local`.
- `az containerapp job show` confirmed the exact Job and sole container,
  current immutable image
  `sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`,
  Schedule trigger `30 14 * * *` UTC, parallelism/completion count 1, timeout
  3600, retries 0, Consumption profile, and the expected publisher identity
  and registry binding. All listed executions were terminal Failed or
  Succeeded; none was active. No manual execution was started.
- `az acr manifest show-metadata` confirmed candidate
  `sha256:1491812dbcec527d38866414c6b666a2c4deddc7bf526b8902b98fc7c9aabdeb`
  is `linux/amd64`. ACR build/test/coexistence runs `cr7v`, `cr7w`, and
  `cr7y` reported `Succeeded`; exact-image and coexistence evidence and its
  limitations are recorded in
  `inventory-publisher-20261116-03/deployment-plan.md`.
- The installed Container Apps extension is `1.3.0b5`. Source review of
  `containerapp_job_decorator.py` confirmed the ordinary `--image` path
  selects the sole existing container, copies the existing container array,
  and updates only its image. It does not call the Job secret-list API or
  populate Job-level secret values. The selected Job has one container and
  no environment `secretRef` entries. Its environment names are deployment
  identifiers, storage paths, and Fabric configuration; the Terraform
  configuration builds that Fabric configuration from workspace/Lakehouse
  identifiers and managed-identity auth. Live environment values were not
  read, displayed, or saved. The YAML and registry-credential paths are
  excluded.
- The update command omits `--container-name` because the extension handler
  auto-selects the sole existing container; it passes only the immutable
  image override. The request keeps the existing schedule, identity,
  registry, command, arguments, resources and environment bindings. Job
  update verification will re-read those fields after the operation.
- `az role assignment list` confirmed unconditional registry-scoped
  `AcrPull` for `aiops-dev-ontology-publisher-id`; `az acr show` confirmed
  `LegacyRegistryPermissions` mode and registry admin disabled. The Fabric
  capacity resource was Active. Resource-group and Job policy assignment
  queries returned no assignments.
- Existing exact-image source fencing/takeover tests, interrupted-publication
  recovery tests, and source-lock coexistence tests are documented in the
  candidate evidence plan. They reject the modeled stale writes and
  incompatible onboarding overlap. They do not prove a full live Job
  publication or production data correctness. No manual Job execution was
  performed.
- The current API still has two incompatible active revisions; the
  deployment sequence requires both to be inactive before updating this Job.
  The companion dispatcher plan records the required retirement and
  candidate routing sequence. Both plans require just-in-time checks before
  any mutation.
- The next scheduled run was 14:30 UTC on 2026-11-30; the schedule is left
  unchanged. User approval covers the exact image update and that scheduled
  publication, but not a manual Job start. If the candidate fails, do not
  restore or execute the incompatible old image; keep publication held and
  prepare a compatible replacement.
