# Azure Deployment Plan: Inventory Product Writer Cutover

> **Status:** Deployed

## 1. Target and scope
- Recipe: Existing Container Apps Job, candidate-specific update.
- Deployment ID: `inventory-product-mode-20261130-01`.
- Job resource ID:
  `/subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.App/jobs/aiops-dev-inventory-publication`.
- Setup: Azure CLI context is subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`; target resource group
  `aiops-dev-rg`, Job `aiops-dev-inventory-publication`, region
  `australiaeast`, container `inventory-publication`.
- Trigger: scheduled, `30 14 * * *` UTC; preserve the schedule.
- Management owner: separately managed Job; Terraform binds the API trigger
  identity but does not manage this Job's template.
- Authorized scope requested: update the scheduled publisher to use the
  product writer while retaining its downstream broad-domain and graph
  refreshes. Preserve image-pull identity, Job identity, registry binding,
  configuration, schedule, retry/timeout, and other settings.
- Original deployment scope excluded a manual execution, API traffic changes,
  identity or role changes, and other schedule changes. The user subsequently
  authorized the one immediate execution recorded below.

## 2. Current state and rollback
- Deployed image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:53f7e94f72a31c3f8afb3613f5a34225eda1dc7f13c312ef605be061c76928ef`.
- Previous and rollback image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:1491812dbcec527d38866414c6b666a2c4deddc7bf526b8902b98fc7c9aabdeb`.
- Job is provisioned, scheduled with parallelism/completions 1,
  timeout 3600 seconds, retry limit 0, and the publisher user-assigned
  identity with registry identity binding.
- `AIOPS_INVENTORY_PUBLICATION_MODE=product` is set. The previous image
  predates the local product-default and downstream-refresh changes, so it is
  retained only as the rollback image.
- The manual execution `aiops-dev-inventory-publication-rfci9q7` started
  2026-11-30 08:44 UTC and is failed, not active; its recorded failure is
  `inventory product SQL visibility was not established before promotion`.
  The latest live execution list also shows scheduled failures from
  2026-11-17 through 2026-11-29; their individual causes are not established.
- No active execution was present during the 2026-11-30 09:22 UTC live check.
- Rollback: restore the recorded immutable image and remove the explicit
  product-mode environment variable. Do not start a manual execution or alter
  the schedule as part of this rollout.

## 3. Candidate and change
- Source: current worktree on `feat/kb-finding-title`; relevant publisher and
  domain-refresh source files are uncommitted and must be explicitly selected
  in the source manifest.
- Confirmed behavior: `product` currently publishes the five inventory
  product tables but returns before broad-domain publication; the CLI also
  does not invoke graph refresh in product mode. The repository provides
  `run_domain_refresh_locked` to publish the downstream domain generation and
  complete graph refresh under the caller-owned source lease.
- Proposed code change: make the scheduled publisher's product path perform
  product publication, then `run_domain_refresh_locked`, and report both
  generation receipts plus graph status. Keep the legacy path available only
  when explicitly selected for rollback. The SQL visibility guard remains
  fail-closed. On schema or row-count mismatch, the candidate will include
  safe per-table expected/observed diagnostics in the final failure message.
  Focused tests and the Fabric runbook are updated.
- Proposed build: single-image ACR overlay based on the current immutable
  publisher image, pinning that digest as the Dockerfile base and copying only
  the reviewed publisher modules:
  `src/intelligence/inventory/combine.py`,
  `src/intelligence/inventory/publication_cli.py`, and
  `src/intelligence/inventory/sql_generation.py`. Use a fresh tag
  `inventory-product-sql-diagnostics-20261130-01`, verified unused in ACR on
  2026-11-30. Target `linux/amd64`; record and verify the resulting immutable
  digest before rollout. Do not change `terraform.tfvars`.
- ACR build `cr8a` succeeded on 2026-11-30 at 09:14 UTC. Candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:53f7e94f72a31c3f8afb3613f5a34225eda1dc7f13c312ef605be061c76928ef`.
  ACR reports `linux/amd64`; the built image's runtime dependency is the
  planned base digest above.
- The staged overlay hashes are recorded here for build-input binding:
  - Dockerfile:
    `35412d27addf374529f322be1b1607e512b34855fcd3ce37d0be7ab81a0d9df9`
  - `combine.py`:
    `d7682de79f88db0d2725db1d15099b6592a694b9710f8246629b461a0e7b1620`
  - `publication_cli.py`:
    `17510af496ce2fb2dfa0af49493a36d06b7235f344c55eb653908e418f6ad0a7`
  - `sql_generation.py`:
    `6c45544073fb53466a3cdfa8a7c57cc58f41799c176add4124db17debcac9cc7`
- Job update: use the supported Container Apps Job update interface to pin
  that digest and set `AIOPS_INVENTORY_PUBLICATION_MODE=product`. Preserve the
  existing container and all Job settings. The Job's existing managed identity
  will continue to perform product, domain, and graph writes.
- Runtime effects: the next scheduled run performs inventory product writes
  followed sequentially by broad-domain and graph publication under the
  renewable source lease. Do not trigger an additional run for validation.

## 4. Prerequisites and authorization
- Target and Azure subscription confirmed from the current CLI context.
- Current Job baseline, execution history, and no-active-execution state
  checked without displaying environment values.
- Existing publisher identity and registry binding remain unchanged; no RBAC
  changes are proposed.
- The user has directed that the legacy writer be retired for normal
  publication. Approval is required for the proposed candidate build and
  scheduled Job template update; no manual execution is included. The user
  approved the build-and-update scope on 2026-11-30; the immutable digest is
  the output of that approved source/tag build. Schedule/identity changes or
  weakening of the SQL visibility guard were not authorized.

## 5. Validation plan
- [x] All validation checks pass
  - [x] 1. Confirm the approved plan, target, and execution scope. The user
    approved the candidate build and post-validation Job update; no manual
    execution, schedule change, identity change, or guard weakening is in scope.
  - [x] 2. Verify the exact candidate, digest, platform, tests, and provenance.
    ACR reports the bound digest and `linux/amd64`; all three publisher modules
    import in that exact image. Focused pytest and Ruff commands passed as
    recorded above.
  - [x] 3. Verify the update request and secret-handling safety. The installed
    `containerapp` extension is `1.3.0b5`; the named-container update will
    change the image and add only `AIOPS_INVENTORY_PUBLICATION_MODE=product`
    with `--set-env-vars`. The live container has no secret references; its
    Fabric configuration uses managed identity.
  - [x] 4. Verify managed identity, registry access, capacity, and policy.
    `AcrPull` is confirmed at the ACR scope with no role condition. The Job
    uses the existing Consumption profile at 2 CPU/4 GiB; environment usage is
    1.5 of the 500 Consumption-core quota. No policy assignments apply to the
    Job's scope; this template update changes no resource sizing or identities.
    Terraform assigns the same `ontology_publisher` identity Contributor on
    the ops Fabric workspace (`infra/terraform/fabric_rbac.tf`), and the live
    Job is attached to that identity. Its prior execution staged product data
    and reached SQL schema/count verification without an authorization error.
  - [x] 5. Verify workload correctness, writer coexistence, and rollback.
    Focused tests cover the source lease, product/domain/graph ordering, SQL
    visibility guard, and fail-closed behavior. Job parallelism/completions are
    1/1 and no execution was active at the
    2026-11-30 09:22 UTC live check. Rollback is a template update to the
    previous immutable digest with `--remove-env-vars
    AIOPS_INVENTORY_PUBLICATION_MODE`; no execution is started by rollback.
  - [x] Review the 9.851 KiB minimal overlay context. It contains only the
    pinned-base Dockerfile and the three source files listed above; no
    credentials or unrelated worktree files were included.
  - [x] Complete the named `azure-validate` workflow for this deployment ID.
  - [x] Recheck the Job had no active execution immediately before updating;
    preserve the existing schedule and do not start a manual execution.
  - [ ] After the next scheduled execution, verify product receipt/table list,
    source generation, domain generation, completed graph refresh, and
    sanitized Job terminal status. The SQL endpoint MCP call for the setup's
    exact workspace and Lakehouse IDs currently returns `-32601 resource not
    found`; the Job log API reports no replicas and the attempted Log Analytics
    table is absent. These telemetry/tool gaps are not evidence of SQL failure.
    The new per-table diagnostic must establish the actual mismatch before any
    change to the visibility guard is considered.

## 6. Deployment and verification
- Update command:
  `az containerapp job update --resource-group aiops-dev-rg --name
  aiops-dev-inventory-publication --container-name inventory-publication
  --image aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:53f7e94f72a31c3f8afb3613f5a34225eda1dc7f13c312ef605be061c76928ef
  --set-env-vars AIOPS_INVENTORY_PUBLICATION_MODE=product --output none`.
- The update succeeded at 2026-11-30 09:26 UTC. Live state reports
  `provisioningState=Succeeded`, the candidate digest, product mode, and
  unchanged schedule (`30 14 * * *`), parallelism/completions (1/1), timeout
  (3600), retry limit (0), Job identity, and registry identity.
- Live RBAC verification after update confirms the attached publisher
  identity retains unconditional `AcrPull` at the ACR scope.
- No Job execution was started by deployment; the latest execution list
  was unchanged at that point. On 2026-11-30 the user subsequently
  authorized an immediate execution. Execution
  `aiops-dev-inventory-publication-15uvf1r` started at 09:58 UTC with the
  candidate digest and failed before product promotion. The SQL schema check
  expected the nested `evidence` and `lifecycle_evidence` fields on
  `inventory_os_observations_product_v1`; the SQL endpoint did not expose
  those two fields. Domain and graph refresh were not reached. A local fix
  verifies the SQL-visible projection while retaining complete Delta schema,
  content, and generation row-count verification; it has not been deployed.
  The serving API uses the same old verifier and also requires a coordinated
  release before product promotion can be considered safe.

## 7. Validation Proof
- Validation date: 2026-11-30 UTC. Candidate build `cr8a` succeeded and
  produced digest
  `sha256:53f7e94f72a31c3f8afb3613f5a34225eda1dc7f13c312ef605be061c76928ef`
  for `linux/amd64`, based on current digest
  `sha256:1491812dbcec527d38866414c6b666a2c4deddc7bf526b8902b98fc7c9aabdeb`.
- Tests passed:
  `python3 -m pytest -q tests/test_inventory_publication_cli.py
  tests/test_inventory_sql_availability.py tests/test_inventory_combine.py
  tests/test_product_publication.py tests/test_domain_refresh.py
  tests/test_inventory_refresh_multi_connection.py`;
  `python3 -m ruff check` passed for the changed publisher modules and tests.
- Exact candidate image verification passed:
  `az acr manifest show-metadata` confirmed the pinned digest and platform;
  `docker run --rm --platform linux/amd64 --entrypoint python
  <candidate-digest> -c 'import intelligence.inventory.publication_cli;
  import intelligence.inventory.combine;
  import intelligence.inventory.sql_generation'` succeeded.
- Exact candidate runtime smoke passed on `linux/amd64`: the candidate's
  `publication_cli.main()` ran with required runtime settings and isolated
  mocked external I/O, verified product publication precedes domain/graph
  refresh, emitted the expected completed receipt summary, and returned 0.
  The smoke performed no Fabric, OneLake, or Job writes; focused tests cover
  the underlying publication and fail-closed behavior.
- Azure scope and authorization checks passed:
  `az account show` matched the setup tenant and subscription;
  `az containerapp job show` at 2026-11-30 09:22 UTC confirmed the existing
  Job, container, schedule,
  resources, identity, registry binding, command, and environment variable
  names without printing values;
  `az containerapp job execution list` showed the latest manual execution
  failed and no active executions;
  `az role assignment list` confirmed `AcrPull` for the attached publisher
  identity at the ACR scope;
  `az policy assignment list --scope <job-resource-id>
  --disable-scope-strict-match true` returned no assignments;
  `az containerapp env list-usages` reported 1.5 of 500 Consumption cores.
- Workload safety checks passed: the product/domain/graph flow and fail-closed
  SQL guard are covered by the focused tests; the live Job uses parallelism
  and completions 1/1 and has no active execution. No other inventory
  publication Job is scheduled in the resource group. Rollback uses the prior
  immutable image and removes only the product-mode variable.
- The attempted candidate `publication_cli --help` probe exited before
  argument help because the isolated container had no runtime path settings;
  the live Job configuration includes both `AIOPS_CONFIG_PATH` and
  `AIOPS_CONNECTION_HOME`. The exact candidate runtime smoke above succeeded
  with isolated dependencies; no live Job workload was run. The configured
  Fabric SQL endpoint MCP call returned
  `-32601 resource not found`, and the execution has no retained replicas;
  therefore the exact live SQL schema/count mismatch remains unknown. These
  tool/log gaps are not treated as a publication result, and the SQL visibility
  guard remains unchanged.
- Deployment is verified. Marking this plan `Deployed` records the successful
  template update and intentionally invalidates its prior validation hash;
  that hash must not be reused to authorize another release.
