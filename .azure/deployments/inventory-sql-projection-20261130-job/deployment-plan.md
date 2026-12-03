# Inventory SQL Projection Publisher Job Release

> **Status:** Validated

## 1. Target and scope
- Target: Container Apps Job `aiops-dev-inventory-publication`.
- Deployment ID: `inventory-sql-projection-20261130-job`.
- Setup: `web/.env.local`; tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`, subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, resource group `aiops-dev-rg`,
  Australia East, container `inventory-publication`.
- This inventory Job is separately managed and has no corresponding Terraform
  Job resource; use the existing Job image-only update path.
- Authorized: build and deploy the reviewed SQL projection fix to the API and
  publisher Job, route API traffic to the new API revision, run one manual
  publication, and verify product/domain/graph outcomes. User input:
  "authorized granted". Preserve schedule and all Job settings.

## 2. Current state and recovery
- Current Job digest:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:53f7e94f72a31c3f8afb3613f5a34225eda1dc7f13c312ef605be061c76928ef`.
- Schedule `30 14 * * *` UTC, parallelism/completions 1/1, timeout 3600,
  retry 0, trigger Schedule. Sole attached identity and registry identity:
  `aiops-dev-ontology-publisher-id`; registry
  `aiopsdevacr7h0ih3.azurecr.io`.
- Latest executions, including both failed 2026-11-30 manual runs, are
  terminal; no active execution was returned. One manual run is authorized
  after API cutover. Preserve schedule, command, args, identity, resources,
  registry and environment bindings.
- If the candidate fails, do not run the old image after API cutover; stop
  further publication attempts pending a corrected candidate. No manual
  execution is started before the API is healthy and routed.

## 3. Candidate and change
- Source: current reviewed `src/intelligence/inventory/sql_generation.py`,
  SHA-256 `726e683b3658a86a106a07c7f677229f22308ace8112003cccf9883a4a2a9c86`.
  Minimal ACR overlay Dockerfile SHA-256
  `516d29368f9d04b15c3a7e3d6310a76659c51c3b7ab1ece8f8beb4fa47959acb`.
- Build tag `inventory-sql-projection-job-20261130-01`, ACR Task `cr8b`,
  pinned base is the currently configured publisher digest above, platform
  `linux/amd64`. Immutable candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:693dff7ac2a04d2acd274685edb0dcd2a2f644e2191533132adac43f524f50e5`.
- Candidate checks: focused inventory SQL/publication/domain/graph tests
  passed; Ruff passed. Exact image accepts the SQL-visible projection,
  rejects an omitted required SQL column, and imports the publisher CLI and
  verifier.
- Change only the image using the installed Job update mechanism, which
  preserves the single existing container configuration. The configured
  product mode and sequential domain/graph refresh remain in effect.

## 4. Prerequisites and authorization
- Azure context matches setup; candidate digest and `amd64` platform verified.
- User approved building/deploying both candidates, API routing, and one
  manual Job execution. No credential grant, identity/RBAC or schedule change
  is authorized.
- Recheck registry access, no active Job execution, API candidate health and
  traffic before updating. Execute the Job update only after the API candidate
  is routed at 100%.

## 5. Validation plan
- [x] All validation checks pass
- [x] 1. Confirm the approved plan, target and execution scope.
- [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [x] 3. Verify the update request and secret-handling safety.
- [x] 4. Verify managed identity, registry access, capacity and policy.
- [x] 5. Verify workload correctness, writer coexistence and rollback.
- [x] Setup and Azure CLI context agree; exact immutable candidate is
  `linux/amd64`, with focused regression tests, Ruff, publisher CLI import and
  projection checks completed.
- [x] Recheck managed identity/ACR access, product/domain/graph safeguards,
  current execution state and recovery immediately before update.
- [ ] Complete the named `azure-validate` workflow and preserve its plan hash.

## 6. Deployment and verification
- Update only the image to the immutable candidate digest after the API
  cutover. Verify the exact digest and unchanged schedule, command, args,
  identity, registry, resources and product-mode setting.
- Start the one authorized manual execution after the new API is healthy and
  routed. Verify SQL-visible product table parity and counts, source generation,
  domain refresh and completed graph refresh from run receipts/evidence.

## 7. Validation Proof
Read-only target and candidate validation completed 2026-11-30 between
10:15Z and 10:43Z; no Job settings or production data were changed during
validation.

- Commands and sanitized results:
  - `az account show`: setup tenant and subscription match.
  - `az containerapp job show -g aiops-dev-rg
    -n aiops-dev-inventory-publication` (selected fields only): exact
    planned image, single container `inventory-publication`, Schedule trigger,
    `30 14 * * *` UTC, parallelism/completions 1/1, retry 0, timeout 3600,
    and publisher identity. The similarly named manual
    `aiops-dev-ontology-publisher` is a different Job and remains untouched.
  - `az acr task show-run -r aiopsdevacr7h0ih3 --run-id cr8b`: Succeeded,
    Linux/amd64, finished `2026-11-30T10:29:21Z`.
  - `az acr manifest show-metadata -r aiopsdevacr7h0ih3 -n
    aiops-api@sha256:693dff7ac2a04d2acd274685edb0dcd2a2f644e2191533132adac43f524f50e5`:
    exact planned digest, Linux/amd64.
  - `az role assignment list --scope <registry-resource-id>
    --include-inherited` filtered to the attached publisher principal:
    `AcrPull`, `condition: null`, at the registry scope.
  - `azmcp policy assignment list --scope <resource-group-id>` showed
    tenant-root and subscription policies. The assigned deny initiative
    contains no `Microsoft.App` policy; its resource-creation deny applies
    only to Classic resource types. The West Europe restriction does not
    match Australia East, and the modify initiative targets other resource
    types. The Microsoft cloud security benchmark has 216 definitions and
    none with a direct Deny effect. Resource-level policy-state queries
    returned no entries for this Job. No applicable policy blocker was found
    for this existing Job's image-only update.
  - `az containerapp env workload-profile list` and `az monitor metrics list`
    for `NodeCount` over the previous hour: the `api-d4` profile had one of
    five configured nodes and the environment reported one node throughout.
    `EnvCoresQuotaUtilization` had no samples; no saturation evidence was
    observed. The publisher Job uses the Consumption profile.
- `az account show` matched the setup tenant and subscription.
- `az containerapp job show` confirmed the existing single container,
  product mode, image `sha256:53f7e94f72a31c3f8afb3613f5a34225eda1dc7f13c312ef605be061c76928ef`,
  Schedule trigger `30 14 * * *` UTC, parallelism/completions 1/1,
  timeout 3600, retry 0, and publisher managed identity/registry binding.
  Execution-list filtering found no Running, Processing, Starting, or
  Pending execution. The preceding failures are terminal and are not treated
  as current in-flight work.
- The publisher identity `aiops-dev-ontology-publisher-id` has unconditional
  `AcrPull` at the registry scope (`condition: null`); the attached
  principal ID matched the role assignment. The ACR uses
  `LegacyRegistryPermissions`, and public network access is enabled. The
  Job has one container and no secret-reference environment entries. Its
  configuration contains the secret name `acr-password`; no value was
  retrieved or recorded. In installed Container Apps extension `1.3.0b5`,
  the image-only path copies the existing container and changes its image.
  Registry-secret retrieval is only invoked when registry arguments are
  supplied; this update will pass none. Do not pass `--yaml` or registry
  credential arguments.
- `az policy assignment list` returned no assignments at the resource group
  scope.
- The `aiops-dev-cae` environment's `api-d4` profile is configured for 0–5
  nodes, currently at 1. Environment `NodeCount` was 1 throughout the
  last-hour five-minute samples; no active Job execution was observed in the
  prior preflight. The publisher Job uses the Consumption profile.
- ACR Task `cr8b` finished `Succeeded` at `2026-11-30T10:29:21Z`; registry
  metadata reports digest
  `sha256:693dff7ac2a04d2acd274685edb0dcd2a2f644e2191533132adac43f524f50e5`,
  platform `linux/amd64`, with runtime dependency on the current publisher
  digest. Exact image passed the projection test and publisher CLI imports.
  Focused host tests and Ruff passed, including projection edge cases and
  tests that tampered nested Delta fields still fail closed.
- `az acr manifest show-metadata` and `az acr task show-run` independently
  matched the planned immutable digest and successful build. Exact-image
  testing does not establish a successful live publication; this requires
  the authorized execution and receipt verification after deployment.
- The publisher code retains its verified product-mode source lease and
  sequential domain and graph refresh path; test coverage confirms downstream
  refresh is sequenced after product publication and incomplete stages fail.
  The one authorized manual execution will occur only after the API candidate
  is healthy and routed; its data-mutating effect will be verified separately.
- This is bounded pre-deployment evidence; live publication correctness is
  not established until the authorized manual execution and receipt checks.
