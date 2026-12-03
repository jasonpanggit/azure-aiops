# Deployment Plan: Inventory Dispatcher API

> **Status:** Validated

## 1. Target and scope

Update the existing API Container App `aiops-dev-api` in `aiops-dev-rg`,
Australia East, subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
Deployment ID: `inventory-dispatcher-20261130-01`.

Stage only the serving-based dispatcher image and its two non-secret runtime
bindings as a healthy zero-traffic revision. Preserve the serving revision,
identities, registry, secrets, ingress, workload settings, and all unrelated
environment entries. The user has authorized the forward deployment. The
unrelated root gateway plan and its validation checkpoint remain untouched.
Traffic cutover and legacy-writer deactivation require a separate validated
step after the publisher candidate is live and verified.

## 2. Current state and recovery point

- Serving image: `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`.
- One healthy active revision currently receives 100% traffic.
- Revision mode is `Multiple`; routing is pinned to the current revision.
- The app has its `apps`, Data Agent OBO, and dedicated inventory-trigger
  identities attached. The trigger identity has a Job-scoped role assignment.
- Current live environment names were queried without values. The protected
  gateway assertion name is absent; the four secret-backed entries remain
  references to existing app secrets.
- Current `/health` and `/ready` checks both return HTTP 200.
- Previous immutable image remains the recovery image. Do not remove its
  revision until the dispatcher has passed live verification.

## 3. Candidate and change

Candidate image:
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:5e167c7957c4788d2ab17a7488c71f7bd4d506daca3fb30e6daacbb0117eb83e`.
The registry manifest resolves to the same `linux/amd64` digest. The exact
image passed 97 network-disabled tests, including delayed ARM execution
visibility and terminal-state recovery.

Add these non-secret environment bindings:

- `AIOPS_INVENTORY_PUBLICATION_JOB_ID` =
  `/subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.App/jobs/aiops-dev-inventory-publication`
- `AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID` = the client ID of
  `aiops-dev-inventory-trigger-id`.

Use the installed Container Apps CLI image update against the existing
`api` container. The selected revision mode and pinned traffic rule should
keep the current revision serving until the candidate is verified. Do not
send a partial container array or read, copy, print, or resubmit secret values.

## 4. All validation checks pass

- [x] Confirm the authorized target, current serving revision, pinned traffic,
  active subscription, setup bindings, candidate image, and recovery image.
- [x] Verify the exact candidate digest, platform, source provenance, and
  image-specific regression tests.
- [x] Verify the installed CLI update behavior, selected container, retained
  environment references, and absence of protected values from the request.
- [x] Verify app and trigger identities, registry pull access, target capacity,
  applicable policy, and the Job-scoped trigger authorization.
- [x] Verify dispatcher request/status behavior from exact-image regressions
  and define the live health, traffic, retirement, and recovery checks for
  deployment.

- The exact candidate digest exists in ACR.
- The dedicated trigger identity is attached to the live API, with its
  Job-scoped role assignment present.
- A disposable app test using only a synthetic secret verified that the
  installed CLI image update preserved the secret and its environment
  reference while adding a non-secret environment binding.
- A separate disposable direct-app deployment-stack test failed because the
  partial template omitted the synthetic secret definition
  (`ContainerAppSecretRefNotFound`). Do not use that stack path for this app.
- A disposable concurrent-template probe observed one accepted update and
  three `ContainerAppOperationInProgress` conflicts. This is limited evidence,
  not a guarantee about all concurrent writers.
- A disposable app using the installed `1.3.0b5` CLI confirmed that the image
  update retained a pinned 100% old-revision traffic rule while creating a
  healthy new revision with 0% traffic; the app was deleted.
- The `api-d4` profile is configured for 0-5 D4 instances. Only the API uses
  it; its current minimum is one replica, so a staged second revision is within
  the configured profile ceiling.
- The publisher's scheduled executions have reported `Failed` each day from
  Nov. 17 through Nov. 29. No replicas or Container Apps system-log records
  were available for the latest failures; their cause remains unknown and is
  handled under the separate publisher plan.
- The candidate was staged as a zero-traffic production revision under this
  plan. It failed readiness; the serving revision remains at 100% traffic.

## 5. Deployment and verification

1. Recheck the live API revision, traffic, candidate digest, and target
   bindings immediately before the update.
2. Update only the API container image and the two bindings through the
   approved image-update path.
3. Verify that the new revision is provisioned and healthy, has the candidate
   digest, and retains existing identity and secret-reference configuration.
4. Verify its `/health` and `/ready` endpoints before shifting 100% traffic.
5. Keep the candidate at 0% traffic under this plan. After the publisher
   candidate has been deployed and verified under its separate plan, prepare
   and validate a distinct traffic-cutover plan, then shift traffic and
   deactivate the legacy-writer revision as the forward cutover.
6. Preserve the prior immutable image/revision for recovery. Do not update or
   start the publisher Job under this plan.

## 6. Role assignment verification

The API `apps` identity has registry-scoped `AcrPull`; the dedicated trigger
identity has the `aiops-dev-inventory-job-trigger` role only at the publisher
Job scope. The existing Terraform role definition and assignment match those
least-privilege bindings. No API-scope policy assignments or resource-group
locks were found.

## 7. Validation Proof

Validated 2026-11-30T01:53:52Z for the staged API image update:

| Check | Command or evidence | Result |
|---|---|---|
| Azure/setup target | `az account show --query '{subscription:id,tenant:tenantId}' -o json`; selected `web/.env.local` bindings | Subscription and tenant match the selected setup. |
| Live API baseline | `az containerapp show ...`; `az containerapp revision list --all ...` | One healthy revision, pinned at 100%; current immutable image recorded above; no protected gateway assertion environment name. |
| Candidate | `az acr manifest show-metadata -r aiopsdevacr7h0ih3 -n aiops-api@sha256:5e167c7957c4788d2ab17a7488c71f7bd4d506daca3fb30e6daacbb0117eb83e`; ACR run `cr7j` | Exact `linux/amd64` digest exists; exact-image suite passed 97 tests. |
| Local regressions | `python3 -m pytest -q tests/test_inventory_refresh_endpoint.py tests/test_inventory_publication_job.py tests/test_run_lock.py` | All 93 focused tests passed. |
| CLI request safety | `az extension show -n containerapp`; disposable `az containerapp update` probes using synthetic secret/ref and pinned traffic | Extension `1.3.0b5`; secret and reference remained present, pinned 100% old traffic remained, and the new healthy revision had 0% traffic. Both probes were deleted. |
| Identity/RBAC | Live `az role assignment list` for the API and trigger identities; Terraform role definitions in `infra/terraform/main.tf` | API `apps` identity has registry-scoped `AcrPull`; trigger identity has the Job-scoped trigger role. |
| Capacity/policy | Live workload profile, app list, `az policy state list`, and `az lock list` | API-only `api-d4` profile permits 0-5 instances; current app is 1 replica; no API policy assignments or RG locks. |
| Existing API health | `curl https://aiops-dev-api.lemonsmoke-9a8cb5be.australiaeast.azurecontainerapps.io/health` and `/ready` | Both returned HTTP 200. |
| Stack alternative | Disposable direct-app deployment-stack probe | Rejected: the partial stack template lost a synthetic secret definition and failed with `ContainerAppSecretRefNotFound`; no production stack was created. |

The existing publisher Job's scheduled executions are `Failed` for
2026-11-17 through 2026-11-29. Its latest execution has no retained replica,
and the diagnostics workspace returned no matching Container Apps system-log
records. The failure cause is unknown. This blocks traffic cutover and
dispatcher use, but not creation of a zero-traffic API candidate revision.
The separate publisher plan must verify the candidate Job template and
execution first.

## 8. Post-deployment staging outcome

- The candidate image was staged at 0% traffic; the existing serving revision
  remains healthy and receives 100%. The candidate failed activation, so no
  traffic cutover was performed.
- Initial logs reported Fabric errors while its capacity was paused. The
  capacity is now `Active`, but the candidate still fails readiness.
- The candidate's semantic snapshot validation failed because one row in the
  latest `bronze.resources` inventory had no matching active ontology entity:
  `aiops-dev-inventory-trigger-id`. The raw inventory row remains
  authoritative; the semantic projection fix filters only unrepresented
  inventory facts and logs the skipped-row count.
- That source change has passed focused tests and lint but has not been built,
  validated as a new deployment candidate, or staged. The validation proof
  above applies only to the original candidate digest in this plan.
