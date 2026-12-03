# Deployment Plan: Independent Domain Refresh

> **Status:** In Preparation — no Azure mutations performed

## 1. Scope

Create and validate the Terraform-managed independent domain-refresh
Container Apps Job using the existing `ontology_publisher` managed identity.
The prerequisite inventory product must be published before this Job runs.
Retire the old API writer as separately directed; do not retain it as a
coexisting writer or rollback target.

## 2. Target

- Setup-selected Azure context matches the active CLI and Terraform bindings.
- Resource group: `aiops-dev-rg`; region: Australia East; Container Apps
  environment: `aiops-dev-cae`.
- New resource: `aiops-dev-domain-refresh`, in the Consumption profile, with
  2 CPU / 4 GiB, a 3600-second timeout, no retries, and schedule `0 16 * * *`
  UTC. Terraform keeps this resource disabled by default.
- The new Job uses the existing `ontology_publisher` identity. ACR pull and
  Fabric Ops workspace role assignments are declared in Terraform; their
  effective live access must be verified before execution.
- The same identity is assigned to the existing inventory-publication Job;
  its recent successful run demonstrates current Fabric table access, and
  live Azure RBAC confirms `AcrPull` on the target registry. The read-only
  bootstrap-generation probe used the local developer credential chain, not
  this workload identity, so it is not MI access evidence.
- Live inventory: 11 existing Container Apps Jobs. The inventory publisher
  runs daily at 14:30 UTC; its latest observed successful run ended at
  14:47 UTC. The proposed 16:00 UTC run is 73 minutes later. Both use the
  shared output-root `RunLock`, so an overrun is serialized rather than
  allowed to overlap as a writer.
- Capacity evidence: current Consumption usage is 1.5 / 500 cores; the Job
  adds 2 cores while running (projected 3.5 / 500). `az quota list` was
  unavailable because `Microsoft.Quota` is unregistered; the environment
  usage API supplied the limit. No provider registration was attempted.

## 3. Candidate

Local candidate ID:
`sha256:c97d3443edc43db244c27ac29d76d0ef2f4fc564e5e66b0dfd8f71701aba6318`
(local image ID only; not a registry digest or deployment attestation).
It was rebuilt from the prior candidate's pinned registry base and reviewed
source overlay with the tenant-scope fix and existing-path compatibility. The
reproducible build context is the session artifact
`domain-provenance-build-context`; its overlay, observed checkout, and candidate
Python hash manifests were verified. The image's bootstrap file matches the
checkout SHA-256 `855672c81e16b14695a58c095f54cf685d50d93f93c0917191ea8d8ef44a11e0`.
Twelve other overlay files differ from the checkout; the separate manifests
record both versions. The candidate is the staged overlay, not a build of the
entire checkout.
The same image also contains the checkout's inventory product-only CLI and
orchestrator. It passed 159 exact-image inventory CLI, orchestration, product
publication, and lock tests, plus a producer-to-domain provenance handoff
regression using the same image. This is local evidence, not live publication.

The target repository is `aiops-api` in `aiopsdevacr7h0ih3.azurecr.io`.
Proposed fresh tag: `domain-refresh-20261116-01`; the tag was confirmed absent.
The exact ACR digest is pending because no registry build or push has occurred.
The preceding candidate passed 404 overlapping selected tests; the rebuilt
final candidate passed 73 exact-image domain, history, and identity tests. The full
checkout `test_ontology_inventory_coverage.py` also passed. That module did not collect
against the candidate's pinned base image because the base lacks the legacy
`ontology_discovery.runtime._INVENTORY_GRAPH_DATASETS` import. The Job entry
point uses the new `fabric.domain_refresh` path. The non-collecting suite exercises
the retained `ontology_discovery.runtime` coordinator, not this Job entry
point; given the planned legacy removal, this is not a blocker for the new
Job. Do not copy the legacy coordinator into the release image merely to make
that unrelated suite collect.

## 4. Preparation and validation

- [x] Confirm the setup-selected Azure context and target resources.
- [x] Verify the existing `ontology_publisher` managed identity is assigned
  to the inventory-publication Job and has `AcrPull` on the target registry.
  Its recent successful publication is evidence of existing Fabric table
  access; this does not prove graph-refresh authorization for the new Job.
- [x] Trace the 10-minute exposure-prefetch Job for shared writes. It reads
  the published Exposure tables and writes only its enrichment/cache cursor
  document. Product publication appends generation-tagged table rows; the
  prefetch does not write those tables or the domain source root. Its pointer
  is rooted at `AIOPS_HOME`, while the domain publisher uses
  `AIOPS_CONNECTION_HOME`; they do not contend on the same pointer document.
  This root difference is a verification caveat: prefetch must not be used as
  proof that it observed the domain Job's newly published generation.
- [x] Validate the active combined generation:
  `activation-8111e704-bc27-4e19-8e36-079fa9cc4381` has a verified completed
  manifest (55 datasets, 950 change rows), a recent source window, and
  connection/subscription-bound provenance. Its status rows have no tenant,
  but the integrity-verified snapshot contains a tenant-bound ARG Subscription
  observation and a complete ResourceContainers status for the same source
  run. Full bootstrap into local temporary storage preserved all 950 rows and
  left the watermark empty. The snapshot is retained history, not proof of
  original historical acquisition. The live Job must still validate a complete
  overlapping change scan; recheck source freshness and scope before execution.
- [x] Check the selected Fabric SQL endpoint: none of the five
  `inventory_*_product_v1` tables exist. The domain owner requires a qualified
  inventory product and SQL-visible tables, so deploying it first cannot produce
  a successful run. Publish a fresh provenance-bearing product first.
- [ ] Select the reviewed bootstrap generation for the Job when preparing the
  actual candidate-specific plan. The selector defaults to empty.
- [ ] Approve and build the exact candidate in the target registry; then pin
  the returned immutable digest.
- [ ] Publish and verify the qualified five-table inventory product, including
  SQL visibility and source provenance. The candidate's current default
  writer also publishes this product while retaining broad-domain refresh;
  a switch to product-only mode is not needed for the initial publication.
  Complete the separately directed API-writer retirement, establish the
  independent domain owner, and then switch the Job to product-only without
  retaining the old API writer as the rollback target.
- [ ] Review the complete Terraform plan and exact Job configuration,
  including only the new Job and its required dependencies.
- [ ] Create and run the domain Job, then verify its live publication, Fabric
  SQL, graph-refresh, and source-history behavior. The current Terraform
  resource creates a scheduled Job immediately; it does not create a disabled
  or manual Job. Account for the next scheduled execution when choosing the
  rollout time.

## 5. Boundaries and rollback

No ACR build, Terraform apply, Job execution, identity assignment, schedule
change, or other Azure mutation has occurred. Do not inspect or resubmit
protected credentials. The inventory writer switch and API-writer retirement
require their own reviewed changes; they are not covered by this Job's
Terraform plan.

## 6. Approval

The inventory product is absent, the new image has no registry digest, and
the complete Terraform plan has not been reviewed. Live publication, the
overlapping change scan, and graph refresh remain unverified. No Azure
mutation should occur until the exact operation is approved.
