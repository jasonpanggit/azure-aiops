# Inventory Gold Memory Recovery Deployment Plan

> **Deployment ID:** `inventory-gold-memory-recovery-20261201-01`  
> **Status:** Deployed

## Scope

- Replace the existing inventory-publication Job image with a narrowly scoped,
  immutable overlay that streams the existing Gold-generation hash, reports
  bounded Fabric stage progress, and publishes the Gold pointer where its
  consumers read it.
- Preserve the current Job schedule, resource allocation, identity, registry,
  secrets, environment and all other configuration.
- After candidate-specific validation and a fresh safety check, run the Job
  manually as requested; verify the inventory, broad-domain, Gold and graph
  outcomes without assuming an execution status proves publication integrity.
- The user has repeatedly authorized fixing the blocker, deploying the fix and
  manually running the Job. No role, schedule, capacity or data rollback
  change is planned.

## 1. Target and current state

- Recipe: `Container Apps Job`, image-only update to the separately managed
  inventory-publication Job.
- Target: subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`, resource group `aiops-dev-rg`,
  Australia East, Job `aiops-dev-inventory-publication`, container
  `inventory-publication`.
- Current and rollback image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:05d90119a40ec012784b7c302983f00bdd8a199561534d9af7ab1dde4bf1a2eb`.
- Schedule `30 14 * * *` UTC, timeout 3600 seconds, retries 0; preserve them.
- Failed execution `aiops-dev-inventory-publication-0x8bimp` exited 137 after
  partial publication. Current inventory and broad-domain generations were
  verified; the graph is stale. The failed generation's checkpoint has no
  in-flight table writes and 198 of 204 tables complete.
- The Job's ontology publication is disabled; the unrelated live ontology
  definition is not a publication mismatch.
- The publisher's connection-registry root is a child of its shared
  `AIOPS_HOME` and differs from the prefetch/API state root. The current domain
  code writes the Gold pointer under the registry root, where it is absent;
  consumers read the existing, stale pointer under `AIOPS_HOME`.

## 2. Candidate and change

- Build only an API-image overlay on the current Job digest. Base-image source
  fingerprints must be checked before copying exact minimally patched source.
- Preserve canonical generation IDs while eliminating whole-snapshot JSON
  serialization. Emit safe, bounded stage/status information for this Job.
  Resolve the Exposure pointer from `AIOPS_HOME`, matching the API and prefetch
  consumer, without changing the connection-registry or graph-state roots.
- The deployed `sync_service.py` SHA-256 is
  `760fe52748e3914720e71a44fad28b86526638fe45e4d1ceaf2fbb02f3afe113`;
  the overlay's exact deployed-source patch has SHA-256
  `5d798fc6c70a071555e6bc73603c2b5a14f663fabc83f78db8238c7293866e38`.
  Its three Gold-hashing functions match the locally tested functions.
- The deployed `domain_refresh.py` SHA-256 is
  `443457c7947557b56603f319c209f8e2e05964f42e3fae5daab1b9978fee6f87`.
  The revised candidate source SHA-256 is
  `d4ae59b7c6425c7027a6d5d507af6cc3d15fb88466b73e58ebdacaa787ffb91a`.
  The Dockerfile and candidate regression harness SHA-256 values are
  `4b13a1c1ef0bea665f27b647a6a82751075e041cf450558b530526967bded75e`
  and `681b9ae9476c21a044ace59418a7ef1fb92c49c775ac387626505ce8a6c12b7d`.
- Candidate tag `inventory-gold-home-fix-20261201-01` was absent from ACR.
  ACR build `cr8r` produced
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:dbc0a083cb5970f376ccd2b7b303749a2a19cf61a6b02d03feac9e5fad721480`
  for `linux/amd64`. Network-isolated task `cr8s` independently verified the
  source hashes, entry-point import, pointer-root behavior and test-file removal.
- Earlier candidate digest `sha256:a94f2136f95512e119193af08bc8a956665f2eabec63219daa68cc7f0e383cc6`
  passed its image checks but is not deployed: it does not correct the
  consumer-visible pointer root.

## 3. Deployment and verification

- [x] Correct and test the consumer-visible Gold pointer root.
- [x] Verify and build the revised candidate from the immutable live base.
- [x] Complete the named Azure validation workflow and bind its final plan hash.
- [x] Recheck live Job, overlap, registry access, data state and request shape.
- [x] Apply only the reviewed Job container-image update and verify preservation.
- [x] Start a manual run and verify its image, terminal status, source
  generations, Gold pointer and graph freshness.

## All validation checks pass

- [x] Confirm the authorized target, current Job configuration and execution scope.
- [x] Verify the exact candidate digest, platform, source, entry point and tests.
- [x] Verify the image-only request shape and secret-handling safety.
- [x] Verify the attached identity, registry pull access, capacity and policy.
- [x] Verify publication safeguards, writer coexistence and rollback boundaries.
- [x] Apply the Node.js runtime check to the targeted Job image.

## 4. Rollback and boundaries

- Preserve existing data; do not roll back pointers or alter other Jobs.
- If rollout or execution fails, preserve evidence and reassess the precise
  state before any further mutation.

## 7. Validation Proof

- The focused Fabric sync, domain refresh, inventory publication and bootstrap
  suites passed, along with scoped Ruff and whitespace checks.
- On the 153,439-observation live-sized input, streaming took 6.6 seconds and
  did not raise the 2.89 GB baseline peak RSS. The legacy hash matched the new
  identity on 50,000 observations but raised peak RSS to 3.81 GB. The 4 GiB
  Job limit makes this a material memory risk; exit 137 alone does not prove
  that an OOM kill occurred.
- ACR Task `cr8k` verified the exact deployed publisher source fingerprints.
  The Job's ontology publication is disabled; its prior ontology comparison
  does not indicate a missed update.
- ACR Task `cr8n` passed the candidate regressions but failed to remove its
  root-owned temporary test file as the non-root image user. The Dockerfile
  now assigns the file to `aiops`; no image was pushed by the failed task.
- ACR build `cr8p` and independent image inspection `cr8q` passed for the
  earlier candidate, which is superseded by the newly identified pointer fix.
- A regression reproduced the incorrect pointer root before the fix. The
  producer-to-API test and focused Fabric sync, domain refresh, inventory
  publication and bootstrap suites pass after the correction; scoped Ruff and
  whitespace checks pass. The tested and staged domain modules have the same
  SHA-256, and the changed functions were compared structurally.
- ACR build `cr8r` passed the in-image canonical identity, bounded-memory,
  progress and pointer-root checks. Independent task `cr8s` verified the exact
  candidate digest's module hashes, Job entry point and absence of the test
  harness. ACR metadata confirmed `linux/amd64`.
- A no-send in-memory request check verified one target container, all 13
  environment entries preserved, no environment secret references or protected
  assertion, and a PATCH limited to `properties.template.containers` with only
  the image changed. Job-level configuration and secrets are excluded.
- The attached Job identity has unconditional registry-scoped `AcrPull`;
  the registry uses legacy registry permissions with admin disabled. Fabric
  capacity is Active, the resource-group policy query returned no assignments,
  and no publisher execution was active. The scheduled prefetch/enrichment
  writers use a compare-and-swap-protected cache and do not publish this pointer.
- The prior inventory manifest hash and promotion receipt and the broad-domain
  manifest hash were verified. The shared-home Gold pointer is still
  `exposure-gold-93bf80470a921c81b5bd93ab`, revision 28, and the graph is
  completed for the prior source generation; both must advance in the run.
  The failed broad-domain checkpoint has 198/204 tables and no in-flight writes.
- The target image runs a Python Job, not a Node.js app. The local Node runtime
  is `v22.23.2`; the unchanged web Dockerfile uses `node:22-alpine` in all
  stages and is outside this image-only update.

## 8. Deployment outcome

- The validated plan hash immediately before deployment was
  `9776108878b43b955bd9d93d58b991972305d30c9a303012029775c5d575ab33`.
  This outcome update changes the plan file after that validation.
- Azure initially rejected the PATCH because its 2024-03-01 Job API does not
  accept the read-only `imageType` returned by the Job GET. The corrected
  request omitted that field, retained the full writable container array,
  and changed only the image. The Job configuration was verified unchanged.
- Manual execution `aiops-dev-inventory-publication-3etbjjy` used the reviewed
  candidate digest and succeeded from 05:32:06 to 06:03:14 UTC on 2026-12-01.
- The new inventory generation is
  `inventory-activation-d94ece32-8b2f-4472-8ecf-3865a9b2447f`; its manifest
  hash and promotion receipt are valid. The new broad-domain generation is
  `activation-4b063ae2-7b97-4269-878f-6187a7141a76`; its manifest hash is
  valid and its publication checkpoint finalized all 204 tables with no
  in-flight writes.
- The shared-home Gold pointer advanced to
  `exposure-gold-604d114340b9dec12bcde0c8`, revision 29, and matches the
  finalized activation record. Graph refresh completed for the new
  broad-domain generation. The application summary reports completed
  inventory, domain publication, and graph refresh.
