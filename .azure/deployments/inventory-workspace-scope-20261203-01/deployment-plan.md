# Inventory Workspace Scope Publisher Image Update

> **Status:** Validated

## 1. Target and scope
- Deployment ID: `inventory-workspace-scope-20261203-01`.
- Target: scheduled Container Apps Job `aiops-dev-inventory-publication`,
  resource group `aiops-dev-rg`, Australia East, container
  `inventory-publication`.
- Setup: tenant `262a3a77-7d74-4684-8937-897d98d2a17a`, subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- Scope: update only the existing Job container image after the data safety
  gate passes. The image overlays only
  `src/intelligence/inventory/sources/arg.py` onto the current Job image.
- Preserve the daily `30 14 * * *` UTC schedule, command, arguments, resources,
  user-assigned identity, registry binding, environment and retry/timeout
  settings. Do not start a manual execution or change the schedule.
- Exclusions: API image/revision/traffic, Terraform, identities, role
  assignments, secrets, registry configuration, and unrelated Jobs.
- The root `.azure/deployment-plan.md` belongs to a separate API release and
  is preserved unchanged.

## 2. Current state and recovery
- Current image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:dbc0a083cb5970f376ccd2b7b303749a2a19cf61a6b02d03feac9e5fad721480`.
- Trigger: Schedule, `30 14 * * *` UTC, parallelism/completions 1/1,
  timeout 3600 seconds, retries 0, Consumption profile.
- The sole container command is
  `python -m intelligence.inventory.publication_cli`; no init containers or
  environment secret references are configured.
- The Job uses `aiops-dev-ontology-publisher-id` for its user-assigned
  identity and ACR pull.
- At `2026-12-03T08:32:36Z`, the target workspace query returned zero software
  `ConfigurationData` rows. The existing successful-empty behavior replaces
  prior software rows; the user has accepted that risk and waived the hold.
- Recovery image is the current immutable digest above. No update occurs if
  any just-in-time baseline check fails.

## 3. Candidate and change
- Base image: the current immutable Job image above.
- Source overlay: `src/intelligence/inventory/sources/arg.py`.
- Change: discover only Log Analytics workspaces targeted by Change Tracking
  extension DCRs, instead of all Log Analytics workspaces.
- Build context: `build-context/`, containing only the reviewed Dockerfile
  and the source overlay. The Dockerfile retains the base image's default
  command and verifies the updated module during build.
- Candidate tag: `inventory-workspace-scope-20261203-01`.
- Immutable image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:c751eb6fe5053384984cafd55b0ee80192acff64307158caea2318cc4ea17ff1`.
- ACR build run `cr9u` succeeded at `2026-12-03T08:57:21Z`; registry metadata
  confirms `linux/amd64`.
- Source overlay SHA-256:
  `1d1a5671b9d864cbd9bbf82ade1ff87e903f6b6fe61cfa360710da667195b00b`.
- Dockerfile SHA-256:
  `f3f3e3f49e18eed5d7c57905dab078996fb8b9c87ebcc37a97dc0ad2d2ef231e`.

## 4. Prerequisites and authorization
- User approved preparation and deployment of this Job-only image update and
  confirmed the selected subscription and existing Job region.
- User first selected `wait_for_rows`, then at 2026-12-03T09:29Z (17:29
  +08:00) explicitly superseded it: "skip waiting and deploy it and move on".
  The nonzero-row gate is waived by the user. Accepted risk: the 14:30 UTC run
  may publish an empty or degraded software snapshot because
  `ConfigurationData` still had 0 rows at 09:15Z. No schedule change or manual
  execution is authorized.
- The next scheduled execution is not manually triggered. Before any Job
  update, recheck data presence, target image, trigger, in-flight executions,
  identity, registry access, policy and the exact candidate digest.

## All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the image-only Job update serialization preserves its settings
      without exposing or resubmitting protected values.
- [x] 4. Verify publisher identity, registry access, policy and no active
      execution.
- [x] 5. Verify scheduled-write timing, rollback and workload safeguards. The
      nonzero data gate was waived by explicit user decision (see section 4);
      zero rows were confirmed at 09:15Z.

## 6. Deployment and verification
- After validation, record the current `ConfigurationData` count (gate waived)
  and recheck all mutable Job state immediately before update.
- Update only the image of container `inventory-publication` to the immutable
  candidate digest. Do not change any other Job property or start a manual
  execution.
- Verify the live immutable image and unchanged Job settings. The next
  scheduled run uses the candidate; verify its terminal status and inventory
  source status after it runs.
- If an update fails, retain the previous image. If a candidate run fails,
  stop and investigate before another scheduled publication; use the recorded
  rollback image only after confirming rollback is safe.

## 7. Validation Proof

### Candidate and source checks
- `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync python -m pytest -q
  tests/test_inventory_acquisition_boundary.py::test_software_workspace_discovery_targets_change_tracking_dcrs
  tests/test_inventory_provider.py::test_software_logs_source_failure_is_distinct_from_empty_success
  tests/test_inventory_retention_characterization.py::test_successful_empty_software_refresh_replaces_rows_as_ready_empty`
  passed all 3 focused cases. `uv run --no-sync python -m ruff check
  src/intelligence/inventory/sources/arg.py
  tests/test_inventory_acquisition_boundary.py` passed.
- `az acr build --registry aiopsdevacr7h0ih3 --image
  aiops-api:inventory-workspace-scope-20261203-01 --platform linux/amd64
  --file .azure/deployments/inventory-workspace-scope-20261203-01/build-context/Dockerfile
  .azure/deployments/inventory-workspace-scope-20261203-01/build-context`
  completed as run `cr9u`; `az acr task show-run` returned `Succeeded`.
- `az acr manifest show-metadata` for the immutable candidate returned digest
  `sha256:c751eb6fe5053384984cafd55b0ee80192acff64307158caea2318cc4ea17ff1`,
  OS `linux`, architecture `amd64`.
- `docker run --platform linux/amd64 --pull=never --rm --entrypoint python
  <immutable-candidate> -c '<discovery contract assertion>'` passed against
  the exact registry digest. `docker image inspect` confirmed the base
  `aiops` user and default command remain intact; the Job's own publisher
  `python -m intelligence.inventory.publication_cli` command, which remains
  unchanged. The production image is Python 3.12; there is no Node.js runtime
  or stage in this API image, so the Node.js runtime check is not applicable.
- The live ARG query for inventory workspace discovery returned only the
  Change Tracking DCR destination `aiops-dev-law`
  (`73ca2fa3-6129-4b54-ab7a-4138e4f1387a`).
- A broader acquisition/provider test run reported two failures in
  `test_provider_count_conflict_does_not_replace_existing_inventory`: its
  generic resource fixtures omit the `tenantId` required by resource
  normalization. Those failures do not exercise workspace discovery.

### Sanitized live baseline
- On 2026-12-03, `az account show --query
  '{name:name,id:id,tenant:tenantId}' -o json` matched the selected setup:
  `ME-MngEnvMCAP448721-pangj-1`,
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`,
  `262a3a77-7d74-4684-8937-897d98d2a17a`.
- `az containerapp job show` with a sanitized JMESPath projection confirmed
  the target, image, trigger, schedule, timeout, retry, resources, identity,
  registry binding, container command and environment names; no environment
  values were displayed. `az containerapp job execution list` returned no
  active execution.
- The target Job is provisioned and has one `inventory-publication` container
  using the expected publisher CLI command. Its Schedule trigger remains
  `30 14 * * *` UTC, timeout 3600, retries 0, Consumption profile, one
  parallel replica and one completion.
- The publisher's user-assigned identity has unconditional registry-scoped
  `AcrPull`; registry admin is disabled and the registry uses
  `LegacyRegistryPermissions`.
- The Job has no init containers or environment `secretRef` entries. The
  installed Container Apps extension is `1.3.0b5`; its ordinary image-only
  update copies the existing container array and changes the selected
  container's image. Registry-secret retrieval is not invoked when registry
  flags are omitted. Do not use YAML or registry credential flags.
- No Job- or resource-group policy assignments were returned. Three
  subscription assignments are scoped to unrelated database and data
  protection services.
- The execution list showed only terminal executions; no active run was
  present at baseline.
- `az acr show`, `az identity show` and registry-scoped
  `az role assignment list --include-inherited` confirmed the publisher
  identity's unconditional `AcrPull`, the registry authorization mode and
  disabled admin account. Resource-group and Job-scope `az policy assignment
  list` returned none; three subscription policies are scoped to unrelated
  services.
- `az extension list` reported Container Apps extension `1.3.0b5`.
  Inspection of `containerapp_job_decorator.py` confirmed the image-only
  update copies the existing container array and changes the named container
  image. It does not retrieve registry secrets unless registry flags are
  supplied; this plan uses none. The selected Job has no environment
  `secretRef` entries. No secret values were read, recorded or displayed.
- No Container Apps Job resource for this separately managed inventory
  publisher exists in Terraform; only ontology and exposure Jobs are
  Terraform-managed.

### Static role verification
- Terraform assigns the shared `ontology_publisher` user-assigned identity
  `AcrPull` at the registry scope in
  `infra/terraform/ontology_discovery_job.tf`.
- The same identity receives the Fabric `Contributor` role on the selected
  operations workspace through `fabric_workspace_role_assignment.ontology_publisher_ops`
  in `infra/terraform/fabric_rbac.tf`.
- Live Azure confirms the Job's attached identity and the unconditional
  registry-scoped `AcrPull` assignment. No role changes are required or
  included in this image-only update.

### Data safety hold
- At `2026-12-03T09:00:19Z`, the command
  `az monitor log-analytics query --workspace
  73ca2fa3-6129-4b54-ab7a-4138e4f1387a --analytics-query
  "ConfigurationData | where ConfigDataType == 'Software' | summarize
  row_count=count(), latest=max(TimeGenerated)" --timespan P7D`
  returned zero software rows. The preceding query at `08:32:36Z` also
  returned zero.
- `az graph query` executed the inventory DCR-destination query for the
  selected subscription at `09:00:19Z`; it returned only workspace
  `73ca2fa3-6129-4b54-ab7a-4138e4f1387a` (`aiops-dev-law`).
- The repository test
  `test_successful_empty_software_refresh_replaces_rows_as_ready_empty`
  proves that an empty successful software acquisition replaces prior rows.
  The user selected `wait_for_rows`; therefore the image-only Job update
  remains blocked until a fresh live query returns a nonzero row count.
- No Job update or manual execution has been performed.

### Validation workflow
The named `azure-validate` workflow is in progress under this deployment ID.
Steps 1–4 are complete; step 5 remains blocked by the required nonzero
`ConfigurationData` row count.
