# Inventory Publisher Predecessor Recovery

## Status
> **Status:** Deployment failed

## Target
- Resource group: `aiops-dev-rg`
- Container Apps Job: `aiops-dev-inventory-publication`
- Container: `inventory-publication`
- Current image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:693dff7ac2a04d2acd274685edb0dcd2a2f644e2191533132adac43f524f50e5`
- Candidate image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:1ba5c13e9a63bfb2b86735d18fb0d760c0e6916a7651f72f386b780553f80ec7`
- Candidate source: `src/fabric/domain_bootstrap.py`, SHA-256 `0d84c76188e8b6e9dd78f47173ab122cf172b1e01b10856a1bbd2bdfba4f7068`; publisher CLI pass-through, SHA-256 `4d9f236d183bed25eb4afb1acdc94db88a8a513b2386e47675b282e69c068c91`; final overlay Dockerfile SHA-256 `e50d77f2464b8d37e7168bbe451a150aa787edd3ca4ad13201648a150846a4c1`; patcher SHA-256 `48a74890ae84188164f919f94d3dada15ca8675da2ad0025252883e49e046856`
- Combined bootstrap source generation: `activation-0d863850-de4b-410d-864d-6c456dcee5f7`
- Existing shared state is present and fails its predecessor-history proof. The current code only uses the combined-generation bootstrap when shared state is absent, so setting the environment variable alone cannot recover this state.

## Proposed recovery
- Make a narrowly scoped code change so an explicitly configured combined generation may bootstrap an empty domain target when the existing shared predecessor fails specifically on the unproved predecessor-history check.
- Forward `AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION` through the publisher Job's direct `run_domain_refresh_locked` call; the standalone domain-refresh CLI already forwards it, but the publisher entrypoint previously did not.
- Preserve the shared state and existing fail-closed behavior for scope conflicts, integrity failures, target conflicts, and other predecessor errors.
- Preserve the current fail-closed behavior for conflicting hashes. The candidate contains 49 domain datasets; the current shared generation contains 53. All 49 common dataset hashes match, but the candidate omits `situations/audit_events` (2,240 rows), `situations/evidence` (1,166), `situations/links` (1,228), and `situations/situations` (1,024).
- Bootstrap by copying verified current-only domain datasets unchanged from the per-connection shared generation; reject any overlapping dataset whose integrity hash differs. Record the retained shared generation and copied dataset hashes in the target manifest. Do not synthesize row scope or provenance.
- Reuse the combined-generation verifier, tenant/scope checks, seven-day resource-change evidence checks, and retained-domain-data integrity comparison.
- Build and pin a new publisher image; update only the Job image and `AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION`; run exactly one manual publication.
- Preserve the Job schedule, trigger, identity, registry, command, resources, secrets, and unrelated configuration. No credential grants, identity changes, or schedule changes.

## Plan
- [x] Reconfirm setup-selected tenant/subscription and live Job baseline.
- [x] Re-run the retained-generation check against the production per-connection store; preserve verified current-only data and reject conflicting overlap.
- [x] Confirm the environment-only update is insufficient because shared state exists.
- [x] Verify all 53 current domain datasets and candidate artifacts against their manifests; the 49 common hashes match.
- [x] Verify the retained situation relationships: all 1,024 situations link to subscription-bound entities, and all 2,240 audit events reference existing situations and evidence.
- [x] Establish a non-destructive merge: preserve current-only datasets byte-for-byte and continue rejecting conflicting hashes.
- [x] Proceed under the user's explicit “approved to proceed” / “authorized granted” direction; no credential, identity, RBAC, or schedule changes are included.
- [x] Implement the narrowly scoped predecessor-history recovery path and focused tests; preserve current-only domain datasets unchanged and reject conflicting hashes.
- [x] Wire the configured bootstrap source through the publisher entrypoint and add a regression assertion.
- [x] Build the immutable publisher image with both recovery changes.
- [x] Complete named validation checks.
- [ ] Update only the publisher image and bootstrap generation setting.
- [ ] Run exactly one manually triggered publication.
- [ ] Verify execution result, SQL visibility, domain refresh, graph refresh, and persisted product/domain state.

## Validation Plan
- [x] All validation checks pass
  - [x] 1. Confirm the approved plan, target and execution scope.
  - [x] 2. Verify the exact candidate, digest, platform, tests and provenance.
  - [x] 3. Verify the update request and secret-handling safety.
  - [x] 4. Verify managed identity, registry access, capacity and policy.
  - [x] 5. Verify workload correctness, writer coexistence and rollback.

## 7. Validation Proof
Read-only checks on 2026-11-30 confirmed the selected Azure CLI context matches
`web/.env.local`; the Job is separately managed (no matching Terraform state
resource), uses the publisher identity and registry binding, and has no active
execution. Its schedule remains `30 14 * * *` UTC. The protected
`AIOPS_GATEWAY_ASSERTION` environment variable is absent; the Job environment
has no secret references.

The retained generation passed metadata, scope, and 38-row resource-change
checks in an initial isolated simulation, but that simulation used the wrong
shared-store scope. The corrected production-path simulation now passes:
candidate and current generations were verified, all 49 overlapping domain
hashes match, and all four current-only situation datasets were copied
byte-for-byte into an automatically removed temporary target.
The target verifies with 53 domain datasets; all current and candidate domain
hashes match, and its manifest records the retained shared generation and
copied dataset hashes. The simulation writes only to its temporary target.

Focused validation passed: `tests/test_domain_history_bootstrap.py` (42 tests)
with plugin autoload disabled due to the installed Phoenix pytest plugin
failure, plus Ruff for both changed Python files. An initial minimal ACR
overlay built as run `cr8e` for `linux/amd64` with intermediate digest
`sha256:c4b99cd08f68fffd3e543f5577660515de63213c93345aaf1ef8d5ad41fccd12`.
It compiled and imported the modified bootstrap module, but did not yet forward
the configured source through the publisher entrypoint; it was superseded
before deployment. No Job configuration or publication has been changed.

Job-release validation checks were completed on 2026-11-30 14:45Z against the exact
target. The active Azure context is tenant
`262a3a77-7d74-4684-8937-897d98d2a17a`, subscription
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`. The Job is
`/subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.App/jobs/aiops-dev-inventory-publication`,
managed outside Terraform, with container `inventory-publication`, current
image equal to the rollback digest above, schedule `30 14 * * *` UTC, and
provisioning state `Succeeded`. The 14:20Z live execution query returned no
running executions. The 14:30Z scheduled execution
`aiops-dev-inventory-publication-29934150` subsequently reported `Failed`;
the Job still used the original image, and the 14:37Z running-execution query
returned none. The execution-detail projection had no replica name and the
logs command reported no replicas, so its failure reason and application logs
were unavailable; no claim is made that the scheduled attempt made no writes.
The latest shared domain generation was therefore re-read and revalidated
after that attempt before proceeding.

The final candidate digest was confirmed in ACR. ACR run `cr8f` built it for
`linux/amd64` from the intermediate candidate and applied only the checked
publisher-callsite patch; source, Dockerfile, and patcher hashes are listed
above. The focused bootstrap and publisher CLI test suites and Ruff checks
passed. ACR run `cr8g` executed the exact pinned candidate digest with a Python
entrypoint, successfully imported `publication_cli` and asserted the
environment-variable forwarding is present.

The reviewed update is limited to the named container's immutable image and
`AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION`. Container Apps CLI extension
`1.3.0b5` is installed; its update help documents `--set-env-vars` as adding
or updating only named variables. The installed update implementation was
previously verified to retain the existing named container configuration.
The live environment-name projection contains no secret-reference entries.
The protected assertion variable is absent. The reviewed command will use
`--container-name inventory-publication`, `--image <candidate-digest>`, and
`--set-env-vars AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION=<source-generation>`;
it will not use `--yaml`, registry credentials, or inspect/resubmit secret
values.

The Job's user-assigned identity is
`aiops-dev-ontology-publisher-id`, and its ACR registry binding uses that same
identity. The registry is in `LegacyRegistryPermissions` mode, admin access
is disabled, public network access is enabled, and an unconditional
registry-scope `AcrPull` assignment is present for the Job principal. The
current operator has Owner at the applicable management-group scope.
Resource-group policy assignment listing returned none. No identity,
credential, role, network, resource, or capacity changes are included; the
existing Consumption Job remains at 2 CPU / 4Gi with retry limit 0 and
timeout 3600 seconds. The Job has previously pulled and run images from this
same registry/repository under this identity; the candidate uses the same
registry/repository and registry-scope pull grant.

Workload checks include the exact-candidate smoke test, focused regression
tests, and the isolated production-path data-parity simulation recorded
above. Publisher work acquires a renewing OneLake service lease; the domain
dataset pointer and product pointer updates are conditional and use
destination lease IDs, with pre-commit lease checks. The Job is single
parallelism/completion and no concurrent execution was active at validation.
Rollback is the original immutable image digest above; no data rollback or
second publication retry is authorized or planned.

The first candidate (`sha256:c4b99cd08f68fffd3e543f5577660515de63213c93345aaf1ef8d5ad41fccd12`)
was superseded before deployment: the publisher entrypoint did not forward the
bootstrap-source environment variable. The call site now forwards the trimmed
value, with a regression assertion in `tests/test_inventory_publication_cli.py`.
The focused bootstrap and publisher CLI suites pass with pytest plugin
autoload disabled; Ruff passes for the changed source, tests, and build patcher.
The final immutable candidate was built by ACR run `cr8f` for `linux/amd64`,
tagged `inventory-domain-bootstrap-merge-20261130-02`, and has digest
`sha256:1ba5c13e9a63bfb2b86735d18fb0d760c0e6916a7651f72f386b780553f80ec7`.
Its build applies a unique, checked patch to the publisher entrypoint from the
previous candidate and successfully compiles/imports the resulting module.
The earlier candidate is not deployable; the Job still uses the original
serving digest. No recovery-candidate execution has been started.

### Command evidence (2026-11-30 14:16-14:45Z)
- `az account show --query '{tenant:tenantId,subscription:id}'` returned the setup tenant and subscription recorded above.
- `az containerapp job show ... --query '{...containers[].{name,image,command,resources,environmentNames}}'` confirmed the target container, current image, command, identity, registry binding, trigger, and schedule without returning environment values.
- `az containerapp job execution list ... --query "[?properties.status=='Running']..."` returned `[]`.
- `az containerapp job execution show ... --job-execution-name aiops-dev-inventory-publication-29934150` returned `Failed`; `az containerapp job logs show ... --execution aiops-dev-inventory-publication-29934150 ...` returned `No replicas found for execution`.
- The post-schedule read-only parity check loaded the latest verified per-connection manifest (`ee9e9910-29d1-49ca-8fc9-f1281cd04e91`, integrity hash `28c729267d3acb6adce5cd19cf6386b4817f11f6dbc911222c72708311b86e0f`) and reran `_bootstrap_combined` in a temporary local target. It verified 53 current and 53 resulting domain datasets, all 49 candidate and 53 current hashes matched, and the four current-only situation datasets remained preserved. The candidate manifest integrity hash was `a2845e448feec8b83f4c6c2a66d48387ea3edde00473892adba80bc6a701a5ce`.
- `az acr manifest show-metadata --registry aiopsdevacr7h0ih3 --name 'aiops-api@sha256:1ba5c13e9a63bfb2b86735d18fb0d760c0e6916a7651f72f386b780553f80ec7' --query '{digest:digest}'` returned the planned digest.
- `az acr build --registry aiopsdevacr7h0ih3 --image aiops-api:inventory-domain-bootstrap-merge-20261130-02 --platform linux/amd64 --file <final-overlay-Dockerfile> <final-build-context>` succeeded as `cr8f`.
- `az acr run --registry aiopsdevacr7h0ih3 --cmd '<entrypoint python, pinned candidate digest, import and forwarding assertion>' /dev/null` succeeded as `cr8g`.
- `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --no-sync --project . python -m pytest tests/test_domain_history_bootstrap.py tests/test_inventory_publication_cli.py -q` exited 0; `uv run --no-sync --project . python -m ruff check <changed source, tests, and patcher>` passed.
- `az acr show ...` confirmed legacy registry permissions, admin disabled, and public network enabled; `az role assignment list ...` confirmed unconditional registry-scope `AcrPull`; `az policy assignment list ...` returned `[]`; the operator role query confirmed Owner at the management-group scope.

The installed validation workflow was replaced by a version without named
contexts. Its previously customized Bash workflow was recovered from the
session event history, restored to its original location, and checked with
16 isolated regression tests. The replaced version was preserved in the
session files. The named checkpoint resumed at `ResolveErrors`. A fresh isolated
production-path simulation on 2026-11-30 after 15:37Z verified that current
generation `ee9e9910-29d1-49ca-8fc9-f1281cd04e91` remains unchanged and that
the target preserves all 53 current domain datasets and all 49 candidate
dataset hashes, including the four current-only situation datasets.
The source and build-input hashes remain as listed above. The live Job still
uses the recorded rollback image and schedule, has no active execution, and
its identity and unconditional registry-scope `AcrPull` remain unchanged.

## Role Assignment Verification
- Status: Verified for the separately managed existing Job.
- Job identity: `aiops-dev-ontology-publisher-id`, unchanged.
- Registry binding: the Job uses this identity for `aiopsdevacr7h0ih3.azurecr.io`.
- Required pull role: unconditional `AcrPull` at registry scope; no condition.
- Registry mode: `LegacyRegistryPermissions`; admin access disabled.
- Operator access: current operator has Owner at the applicable management-group scope.
- Issues or grants: none; no credentials or role assignments were changed.

## Deployment Result
The validated Job image and bootstrap generation were deployed, preserving the
schedule, registry identity and other reviewed settings. The single authorized
manual execution `aiops-dev-inventory-publication-sbqwird` used the candidate
digest but failed on 2026-11-30 with
`combined history bootstrap requires inventory identity`. The Job did not
explicitly set `AIOPS_IDENTITY_SOURCE`; the domain refresh consequently used
the incompatible identity mode.

The inventory product pointer advanced to
`inventory-activation-ce7024a8-87b6-42cf-b5f6-54190576f7f4`. A direct
read-only SQL query matched the product manifest across all five table counts.
The broad-domain combined generation remains absent, and the graph's last
completed source is an earlier run; this execution did not verify domain or
graph refresh. Do not retry publication under this plan. The scheduled trigger
remains enabled with the incompatible configuration; a new, separately
validated recovery must account for it and the advanced product pointer.
The local publisher CLI now rejects this incompatible combination before
product publication, but that additional preflight is not in the deployed
image. Local regression coverage exercises the actual connector configuration
loader with `AIOPS_IDENTITY_SOURCE=inventory` and confirms that the value
reaches both publisher stages; it also checks that `arg` fails before
publication. The product-mode inventory pipeline does not use this selector;
the domain ingestion stage uses it to select the generation-pinned SQL reader.
Focused publisher, domain refresh and bootstrap suites and Ruff passed.

A subsequent read-only, production-path simulation against the post-failure
shared generation `358511c7-b186-4ca3-8558-3eaa51aff850` (integrity hash
`c68be5be5128dfce78df96453b7bb8591bddb81c0d503119316cc52f09174b5c`)
passed in a temporary local target. All 53 current domain dataset hashes and
49 retained-source domain dataset hashes matched, including the four
current-only situation datasets. The shared pointer was unchanged during the
check. This evidence does not authorize or validate another deployment.
