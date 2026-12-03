# Deployment Plan: Inventory Publisher

> **Status:** Blocked in preparation

## 1. Target and scope

Existing scheduled Job `aiops-dev-inventory-publication`, container
`inventory-publication`, resource group `aiops-dev-rg`, Australia East.
The user requested deployment of the latest publisher. The Job is separately
managed; do not apply an unrelated Terraform plan. Deployment ID:
`inventory-publisher-20261116-02`. The active setup-selected subscription is
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`.

On 2026-11-16 the user directed: "we have all the permissions available.
stop asking me for approval. do whatever required to unblock and deploy."
This supersedes the earlier unavailable response and authorizes the scoped
publisher build and rollout, the necessary API writer retirement, and
associated changes required for that cutover. It does not itself establish
permissions, candidate correctness, or live validation. The selected setup
tenant and subscription were rechecked against the active CLI, and the live
Job is in Australia East.

## 2. Current state and rollback

The live image is
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`.
The trigger is `30 14 * * *` UTC, timeout 3600 seconds, retries 0,
parallelism 1, using the existing ontology publisher identity and managed
identity registry binding. Its last listed execution succeeded on
2026-11-15. Recheck all settings and in-flight work immediately before any
update. The current image is a possible Job image recovery point, not an
authorization to restore the separately retired API writer.

## 3. Candidate and change

The latest locally assembled candidate is image ID
`sha256:c97d3443edc43db244c27ac29d76d0ef2f4fc564e5e66b0dfd8f71701aba6318`.
It is not a registry digest. Its build context is the session artifact
`domain-provenance-build-context`, based on registry digest
`sha256:7a31c1ad675a0bc636fcbee57fd4dea22d26cd61449faa59ea1772a582bd7b1a`.
Its 57-file overlay manifest was rechecked without symlinks. The base is
different from the live Job image above; the twelve overlay files differing
from the checkout require the reconciliation documented in the domain
release plan. The candidate's `sync_service.py` includes publication and
recovery behavior absent from the checkout, so the tested candidate cannot be
replaced with the checkout without further work. The differences alone do
not prove that the candidate is defective. Review the intended Job behavior
and dependencies before release rather than copying the checkout wholesale.
The exact local image passed 159 publisher, orchestration and lock tests,
including the producer-to-domain handoff.

A read-only comparison with the locally cached live Job image found 48
changed shared Python files and 21 candidate-only files; none were live-only.
Eleven changed shared files are outside the 57-file overlay, reflecting the
different base image. A bounded comparison found that the candidate adds
graph-intent validation, lease-expiry detection, and software subscription
filtering. Exact-image tests passed for domain sync ordering and source-lease
loss (2), lock creation and shared-workspace scope (23), and lease renewal
failure handling (6). A simulated `LeaseIdMissing` followed by successful
acquisition also passed. These local checks do not prove live OneLake or
graph behavior; source-difference counts alone are not evidence of regression.

The live Job does not configure `AIOPS_INVENTORY_PUBLICATION_MODE`. In this
candidate the default is `legacy_full_sync_rollback`. That path calls
`republish_combined_snapshot_to_fabric`, which publishes the five-table
product as well as the compatibility tables, before broad-domain and graph
refresh. A network-disabled local test against the exact candidate image,
`test_combined_fabric_publication_promotes_verified_inventory_product`,
passed on 2026-11-16 and verifies the product pointer and five-table manifest.
The exact-image `test_job_uses_one_lease_and_refreshes_only_published_generation`
also passed with a mocked graph refresher, and the image contains ODBC Driver
18 for SQL Server. This corrects the earlier claim that the default path
cannot publish the product; none of these checks proves live publication,
graph refresh, or managed-identity SQL access.

An image-only update in the existing mode could therefore bootstrap the
product without immediately stopping broad-domain and graph refresh.
`product` mode removes those broad operations and remains the intended
end state after the independent domain owner is ready. This transitional
path does not retire the separate API writer or satisfy the other release
validation requirements.

The candidate context can be built as `linux/amd64` in the existing ACR with
the fresh tag `aiops-api:inventory-publisher-20261116-02`, using
`az acr build --registry aiopsdevacr7h0ih3 --image
aiops-api:inventory-publisher-20261116-02 --platform linux/amd64 --file
Dockerfile .` from the reviewed context. The tag was absent before the build.
ACR run `cr7b` succeeded on 2026-11-16 and produced
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:bbac983e0c8dd786edc746b2bde796ae5ec976186f007d24188fdc3fafefe28e`
for `linux/amd64`. The 57 overlay files matched their manifest before
upload; the manifest SHA-256 was
`6ac9d05be5589eba1b9ac2aac49af251ee7e3364ac6b5c5b55bdb4c199e4cdcb`.
The exact registry digest was pulled without persisting registry credentials;
its Python attestation passed. With networking disabled, 206 publisher,
multi-connection, product, lock, domain and bootstrap tests passed against
that digest. The registry build is separate from the Job update; the
remaining workload validation is still required.

The dependent API cutover candidate is based on the serving API digest
`sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`
and overlays only the Job dispatcher, run tracker and inventory router.
The overlay matches the previously tested local image
`sha256:f58ddd08cccdbb49c74639e9e31b1aa8ed155c304218a14c464e5ab1402458f9`,
which passed 42 dispatcher and endpoint tests. Its router retains the
serving revision's unrelated inventory-read implementation, rather than
pulling in a newer checkout-only API change. The fresh ACR tag selected for
this candidate was `api-dispatch-20261116-01`; ACR run `cr7c` succeeded for
`linux/amd64` and produced
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:5f6cada5c310eee3c805154ebac288920bc21e595eebb0d5231df989d1f56659`.
All three overlaid files matched the built digest, and its 42 dispatcher and
endpoint tests passed with networking disabled.

## 4. Prerequisites and authorization

- Live inspection found no independent domain-refresh Job. Switching the
  existing scheduled Job to product-only now would leave its existing domain
  and graph outputs without their scheduled refresh. Establish the intended
  independent owner and its dependency on a published inventory product as
  part of the cutover sequence; do not add a legacy coexistence requirement.
- The serving API's refresh route writes to the same root without the Job's
  source lock. Other active revisions are directly reachable and their writer
  behavior needs to be established. The local Job candidate also contains an
  API route that invokes the direct writer, so it must not be used as an API
  writer-retirement image. Retire the old API writer as the user directed,
  then verify the resulting reachable writer set.
- The checkout's replacement API route dispatches the Job. Its Terraform
  configuration defines a dedicated Job-trigger identity, Job-scoped role,
  API attachment, and setup-derived Job binding. These changes remain local
  and are outside an image-only update to the publisher Job.
- The dedicated trigger identity and custom role were absent on 2026-11-16.
  The live `Microsoft.App/operations` endpoint advertises all four Job read,
  start and execution-read actions configured in the custom role. This does
  not prove an assignment or effective permission.
  The Azure caller's effective-permissions endpoint reports permission to
  create the managed identity and role definition, assign roles at the Job,
  update and start the Job, update the API, and deactivate API revisions.
  This permissions projection does not evaluate deny assignments or policy.
  The API's serving revision and current template have no
  `AIOPS_GATEWAY_ASSERTION` entry; the three other active revisions still
  contain that protected setting and must not be used as update sources.
  The built API dispatch overlay is described in Section 3; its tests do not
  prove a safe API update or live Job authorization. A read of the last successful
  Job execution returned the name, resource ID and terminal status shape
  expected by the dispatcher; no live dispatch was attempted.
- The installed Azure CLI's `containerapp identity assign` retrieves all
  existing app secrets and sends a full-app PUT. Do not use it for the API
  attachment. A possible narrower approach is the documented Container Apps
  JSON Merge PATCH with only the required location and identity properties,
  preserving both currently attached identities and adding the dedicated
  trigger identity. Its request and service behavior still need review and
  authorization; no live PATCH was attempted. A loopback-only test of
  `az rest` with synthetic identity IDs and authentication disabled confirmed
  that its serialized PATCH contained only `location` and `identity`. This
  proves the local request shape, not Azure acceptance or preservation of the
  live app; a live request would require normal Azure authentication.
- The installed CLI's revision-deactivate operation sends an empty-body
  revision-specific POST rather than the old template. After the new API
  revision is healthy and serving, the old active revisions can be retired
  through an authorized, separately reviewed operation and checked for
  loss of reachability.
- The dispatch API is asynchronous. The local Fabric pipeline definition
  polls its terminal status; seven local definition tests passed against
  the API candidate's environment. The previously recorded pipeline no
  longer exists in the configured workspace. Local tests are not Fabric
  acceptance evidence. Microsoft documents
  that reading a Data Pipeline definition requires read and write item
  permission and the delegated `DataPipeline.ReadWrite.All` or
  `Item.ReadWrite.All` scope. A read-only Microsoft Graph query on 2026-11-16
  found neither scope in applicable existing delegated grants for the active
  user's Azure CLI client and the Fabric API resource; the result was not
  paginated. This does not prove whether Microsoft preauthorizes either
  scope. No service-principal or managed-identity environment credential
  was configured in this shell. Do not request new delegated scopes through
  the first-party Azure CLI client without verifying preauthorization. The
  existing update script can also delete a
  stale connection or grant connection roles, so invoking it is not a
  read-only reconciliation step.
- The candidate's baked connector configuration contains tenant and
  subscription identifiers that do not match the selected platform setup.
  Its connector configuration is byte-identical to the live Job image's
  configuration. In the current Job entry point, registered-connection
  inventory and discovery factories replace those scope fields with each
  connection's tenant and subscription before acquisition; publication uses
  the registered connection scopes and setup-derived Fabric configuration.
  This does not establish safety for other entry points. The live Job does
  not provide the newer deployment-scope environment bindings; do not
  silently substitute the checkout's neutral configuration. An offline
  preflight using the exact built image and the live Job bindings in memory
  confirmed that its Fabric runtime resolves to the selected tenant,
  subscription, publisher identity and matching OneLake source root.
- A read-only check on 2026-11-16 found the configured OneLake graph-refresh
  intent in a valid completed state. The Job's publisher identity has a
  live Contributor assignment in the configured graph workspace. Neither
  check proves a subsequent graph refresh succeeds. The latest SQL
  `metadata_ingestion_state` row was completed and its source run matched
  that graph intent, establishing the pre-release domain/graph baseline.
- The configured deployment service principal successfully queried the
  selected lakehouse SQL endpoint on 2026-11-16; none of the five
  generation-qualified product tables was present before deployment.
  The exact publisher image's Fabric SQL reader also connected to that
  endpoint using an in-memory service-principal token, and the image's
  Linux ODBC and OpenSSL libraries loaded successfully. This does not prove
  the Job managed identity can authenticate or publish.
  The local Fabric SQL MCP connection requested OAuth authentication, so
  this baseline used the already configured service principal instead.
- The configured operations workspace has no live Data Pipeline items; the
  previously recorded pipeline ID returns 404. There is no existing
  pipeline definition or schedule to update. The inventory gap-closure plan
  permits an authenticated API trigger instead, and the Job already has its
  own schedule, so no replacement pipeline is required for this cutover.
  An older runbook cites a 30-minute schedule while the live Job runs daily;
  preserve the live schedule in this image-only release. The missing pipeline
  observation does not rule out other API callers.
- The installed Container Apps extension `1.3.0b5` constructs an image
  update as a PATCH containing the complete current container array. A
  synthetic invocation of its actual serializer preserved command, arguments,
  resources and environment and did not call `list_secrets`. A second
  memory-only simulation using the live Job's current container array changed
  only the selected image and serialized successfully without calling
  `list_secrets`. The Job has one target container, ten environment entries,
  no secret references, no entries missing their value field, and no
  protected gateway assertion. Recheck these facts immediately before any
  update; the simulation is not an Azure-side dry run.
- The registry image exists, but candidate-specific update validation and
  live workload verification are incomplete. The user's instruction above
  authorizes proceeding with this scoped release. Building did not update
  the Job, change its schedule, grant roles, or start a run.
- **Candidate defect:** A network-disabled reproduction using the exact
  registry image showed that an older lease-guarded compatibility-table
  overwrite can replace a newer generation when the newer write skips
  unchanged rows, and also when both writers initially see no table. The
  lease is checked before, not atomically with, the Delta commit. The
  current digest must not be deployed until this race is fixed and the
  corrected image is rebuilt and revalidated.

## 5. Validation plan

- [ ] Confirm the publisher/independent-owner cutover preserves domain and
  graph refreshes without retaining the retired API writer.
- [x] Build and verify the exact registry digest, startup and intended mode.
- [ ] Verify request serialization, managed identity, registry pull,
  permissions and safe handling of in-flight work.
- [ ] Confirm the CLI update preserves all Job settings and does not
  resubmit the protected gateway assertion; the current Job template does
  not contain that entry.

## 6. Deployment and verification

After candidate-specific approval and validation, the proposed image-only
update is `az containerapp job update --resource-group aiops-dev-rg --name
aiops-dev-inventory-publication --container-name inventory-publication
--image aiopsdevacr7h0ih3.azurecr.io/aiops-api@<validated-digest> --output
none`. It changes only the Job image, not its mode or schedule. Recheck
executions and writer retirement immediately before the update. Verify the
live template, then verify an authorized execution's image and actual
product, domain, graph and SQL results. The prior Job digest can be restored
through the same reviewed mechanism if separately authorized; this does not
restore the retired API writer.

The ACR build succeeded; no Job update or execution has occurred. The current
Job continues to use its previous image and schedule.

## 7. Validation proof

Not yet validated.
