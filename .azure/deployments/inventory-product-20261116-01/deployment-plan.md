# Azure Deployment Plan

> **Status:** Planning

## 1. Target and scope
- Recipe: existing Container Apps Job; deployment ID: `inventory-product-20261116-01`.
- Setup: `${AIOPS_ENV_FILE:-web/.env.local}`; selected tenant and subscription
  have been checked against the active Azure account.
- Target: separately managed `aiops-dev-inventory-publication` Job in
  `aiops-dev-rg`, container `inventory-publication`.
- Proposed scope: one reviewed API-based publisher image, followed by an
  image-only Job update and an authorized verification execution. No API or
  web rollout, schedule change, credential change, or unrelated infrastructure
  mutation is included.
- The user directed retirement of the old API writer, not long-term writer
  coexistence or preservation of that writer as a rollback option. API writer
  retirement is a separate forward change outside this Job-only plan.

## 2. Current state and rollback
- Observed current Job image:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`.
  Reconfirm this immutable rollback image and Job settings before update.
- Recorded schedule is `30 14 * * *` UTC. Recheck active executions, other
  writers, trigger, workload profile, registry identity and access.
- Rollback requires the same credential-safe update path with the recorded
  image; behavior of in-flight executions must be reviewed.
- The Job's single container has no `AIOPS_GATEWAY_ASSERTION` environment
  entry. The installed CLI update resubmits its container environment, so
  the exact live template and permitted handling must be rechecked immediately
  before either update or rollback; no environment values are recorded here.
- The traffic-bearing API revision `aiops-dev-api--gateway-mi-20261113`
  uses image `sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`.
  Its inspected source exposes the authenticated `/inventory/refresh`
  writer without acquiring the Job's shared source lock around merge and
  publication. Non-secret revision metadata shows the refresh secret is
  referenced and the config variable is present. An unauthenticated POST
  returned `401 Invalid trigger secret`, establishing the trigger is enabled
  without exposing credentials. Actual concurrent invocation is not
  established. Three other API revisions are also active and each revision's
  direct `/health` endpoint returned 200 despite zero traffic weight. A
  read-only GET to each direct revision's `/api/v1/inventory/refresh`
  returned 405 with `Allow: POST`. Those three have an inline protected
  gateway setting; its value was not read. These checks do not prove an
  authenticated POST succeeds or identify the old revisions' lock behavior.
  The new Job cannot be treated as the sole writer until those revisions are
  retired or otherwise no longer expose the old writer.

## 3. Candidate and change
- Proposed base:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:7a31c1ad675a0bc636fcbee57fd4dea22d26cd61449faa59ea1772a582bd7b1a`.
  The preserved reference's 477 Python files exactly match the locally pulled
  image, with no additional Python files. The private reviewed-source context
  is `files/inventory-product-candidate-context-20261116-01/` in this
  session's artifact directory. It contains 24 changed Python files and
  manifests covering all 477 base and 488 candidate Python files.
  SHA-256: Dockerfile
  `98843f14f204241c5f7d6a7d29de90d31f0081c90a266e7e6ea6da672ba3039a`;
  base manifest
  `b91194199e58e376c1a3cf2564eaeaa7b87c0ee6af3fbfcff9a4f1b5e47229ea`;
  candidate manifest
  `3fb780abe863bfbefab5b34fe437a51b56bada92161b34c454c43f0e41252d2d`;
  overlay manifest
  `3597c3be105da69fece335084c5c67f253b70e2d60a1ec525677df4acdc157b0`.
  Build with ACR Tasks for `linux/amd64` and proposed fresh tag
  `aiops-api:inventory-product-20261116-01`; the tag was absent at inspection
  and must be rechecked immediately before an authorized build. The resulting
  immutable digest is not yet available or validated.
- Include the five-table inventory publication, SQL visibility and shared
  source-lease fixes without unrelated application changes. Preserve the
  Job's command, identity, registry binding, trigger and other settings.
- The previous v8 candidate is superseded and must not be deployed.
- The previously tested v11 candidate contains broad-publication checkpoint
  and evidence safeguards, and streaming document APIs, which differ from
  the checkout. The product source must be reconciled with those safeguards;
  copying the checkout's broad sync and document stores over v11 is not a
  qualified candidate.
- The local integration reconciles dataset provenance and verified-generation
  behavior, narrative aggregates, SQL endpoint fallback and Fabric client
  compatibility. Its suite passed 714 tests with 14 deliberately deselected
  because checkout-only baseline/API-reader components were absent. The
  Subsequent integration added bounded document reads and lease-conditioned
  pointer replacement while preserving streaming APIs; 199 document, graph,
  remote-publisher and safety tests passed together, including actual
  pointer-to-document lease propagation. A further publisher/SQL/client run
  passed 143 tests with 77 baseline or checkout-only-reader tests deselected.
  The base image's own Python dependencies also imported the reconciled
  publisher and exercised bounded and streaming local document operations with
  networking disabled and the tested source mounted read-only. This is not
  exact-image or live validation.
- The staged Dockerfile also built successfully as a local-only `linux/amd64`
  image, `aiops-inventory-product-local:20261116-01`, with local image ID
  `sha256:be0d2f1f1c98c601e6dafbc47ebff6b6b4973dfce5e8e62afaae9b0c9361e5b9`.
  Its built-in source hash checks and compilation passed. With networking
  disabled, the assembled image imported the publisher and completed a mocked
  CLI/orchestration dry run, and its document store passed local bounded-read
  and conditional-replacement checks. It also published five local Delta
  tables, read back a synthetic resource, and promoted then rolled back two
  local generations without deleting their resource rows. A simulated SQL
  visibility failure retained the previous pointer and a retry succeeded.
  This is not an ACR image, a live publication or rollback, proof of live SQL
  visibility, or proof of the subsequently changed checkout reader code.
- The retained candidate context predates the latest reader, telemetry and API
  Job-dispatch changes. Its recorded hashes do not attest those changes.
  The serving API image has a synchronous refresh route and does not contain
  `inventory_refresh_runs.py`; it requires a minimal, separately reviewed port
  rather than wholesale replacement with the checkout's router.
- An in-memory port of only the refresh routes and required imports, plus the
  two local Job-dispatch modules, passed a mocked POST and status-poll test
  under the serving image's Python dependencies with networking disabled.
  No API image was built or deployed by that check.
- A separate local API release candidate now ports only the trigger and status
  routes and their three imports/modules onto the serving image. Its context
  is `files/api-dispatch-candidate-20261116-01/`; the `linux/amd64` local image
  ID is `sha256:f58ddd08cccdbb49c74639e9e31b1aa8ed155c304218a14c464e5ab1402458f9`.
  The Dockerfile, router, dispatcher and run-tracker SHA-256 values are
  `d645830c064edfbf0a4f129941d86013625a30c74b099fc86624a8ff01844694`,
  `712132d580497bfaa13169c0ab8c00a4f7de6465bf9daa6279fc73baab5f52bd`,
  `ce8be73301821c947a23910e7d7d116f260b7f2ac152ab77212086ea286166bf`,
  and `1c105e44760ab86b9804cfce7715c4e3820e87e2ec6dfc812bff4b75070ab51a`.
  The original router's other paths are unchanged. In a network-disabled
  test of this image, a mocked dispatcher passed authentication, POST,
  single-flight adoption and polling; the API app and dispatcher imported.
  This is not a registry image, live ARM execution or approved API rollout.
  Its async trigger contract also requires the deployed pipeline to be
  reconciled before relying on its completion semantics. The local pipeline
  definition now polls the dispatched run and fails on an unsuccessful or
  unverifiable status. The deployed definition has not been rechecked, and
  the generated definition has not been validated by Fabric.
- Proposed refresh: create a new private candidate context from the retained
  reviewed Job context and incorporate only the current telemetry changes to
  `src/fabric/telemetry.py`, `src/fabric/product_publisher.py` and
  `src/intelligence/inventory/combine.py`. Their current SHA-256 hashes are
  `3f8bf0612c7cbe8e9d3b7dc4f4fbf05ec84f379c8b409f1937fbb145b02d96a7`,
  `ac88e75d7a0c97686dcfb94f0110e2ba995dcd7b09da97509f2435e3533aa078`
  and `93742c1e48b0f4d71399c6f8811cc6dbd05160b10262a13d185175d95159d0ae`,
  respectively. Recompute the complete context manifests and validate the
  exact image before considering a Job update. Do not overwrite the retained
  reviewed context.
- With the checkout's three telemetry-related publisher files mounted read-only
  into the existing local Job candidate and networking disabled, a synthetic
  five-table product was published to temporary local storage and its pointer
  and manifest were read back. This does not attest a rebuilt image or live
  Fabric publication.
- A separate refreshed context is now staged at
  `files/inventory-product-refreshed-lywj36n4/`. It retains the reviewed
  context and incorporates the three telemetry files above. Its candidate
  and overlay manifest SHA-256 values are
  `acda6eebe46a98a97976f0a1c8863feac6059e596ecfe560fed1c947196d8d08`
  and `b0cd3ff657f83963ae10f941338258eca7f661ee9b8960184b560c2119c72b31`;
  the Dockerfile and base manifest hashes remain unchanged. The retained
  context was not overwritten.
- That context built locally for `linux/amd64` as
  `aiops-inventory-product-local:refreshed-lywj36n4`, image ID
  `sha256:f3d3433dac4518a3bc5f3fc811dae4cff82ca53e1c4ee6033e0700b4000579f2`.
  The Dockerfile verified both source manifests and compiled the source.
  With networking disabled, that image imported the publisher and published
  five local tables containing one synthetic resource, then verified the
  product pointer and manifest. This is not an ACR image or live Fabric proof.
- The exact local image's `_run_inventory_refresh_locked` also invokes
  `publish_with_product_evidence` for broad Fabric publication after the
  inventory product. Its Job CLI bases success and graph refresh on that
  broad `fabric_publication`. The synthetic five-table smoke exercises the
  product publisher directly and does not prove inventory-only orchestration.
  Do not characterize this candidate as completing Phase 03.7 decoupling;
  preserve independent ontology, Exposure and other domain refreshes before
  replacing or removing that broad path.
- The checkout now has a locally tested product-only Job mode; the recorded
  candidate predates it and does not attest it. The mode excludes discovery,
  compatibility writes, broad sync, and graph refresh. The current Job still
  calls the combined compatibility/product path. Local testing verifies
  source-failure retention when a connection has previous staged software;
  a read-only SQL aggregate at 2026-11-16T07:19:04Z found zero rows in the
  selected Lakehouse's compatibility software table. Recheck before cutover;
  if it gains compatibility-only rows, reconcile them before replacing it.
- An independent broad-domain refresh entry point and integrity-protected
  acquisition provenance are implemented and locally tested, but not included
  in this candidate or scheduled. A fresh product carrying provenance,
  independent scheduling, remote Fabric and graph verification are needed
  before the inventory-only Job can replace the existing path.
- A read-only live check confirms that the latest API revision and its template
  are the serving revision, and neither lists `AIOPS_GATEWAY_ASSERTION`.
  The four checked API secret-backed settings have secret references and no
  nonempty inline values. Older active zero-traffic revisions remain reachable
  and contain the protected setting; this does not establish a safe update or
  authorization to deactivate them.

## 4. Prerequisites and authorization
- Complete source review and candidate-specific build and validation.
- Establish update and rollback paths that do not inspect or resubmit protected
  values, and resolve the unlocked API writer and scheduled executions.
- The live Job writer root matches the API home. Terraform state records an
  operations-workspace Contributor grant for the attached Job identity, which
  is also the registry identity; effective Fabric SQL access is not yet
  demonstrated.
- A value-redacted comparison of the live API and Job Fabric bindings confirms
  their workspace and lakehouse IDs match. Table-schema equivalence was not
  established. This strengthens the shared-output coexistence risk; it does
  not establish that concurrent writes occurred.
- The proposed build creates only the tagged ACR image; it does not change or
  run the Job. Build approval is pending. A separate approval must cover the
  final immutable digest, execution and applicable Job image recovery. The old
  API writer is not a rollback target.
- The refreshed candidate build was presented for approval on 2026-11-16; the
  user was unavailable. No build approval was recorded and no image was built.

## 5. Validation plan
- [ ] Candidate provenance, exact image, platform, tests and runtime checks.
- [ ] Effective registry pull and Fabric SQL access under the Job identity.
- [ ] Source completeness, writer coexistence, live OneLake and rollback.
- [ ] Job template safety and target revalidation.

## 6. Deployment and verification
- Proposed build, after approval and a fresh tag check:
  `az acr build --registry aiopsdevacr7h0ih3 --image aiops-api:inventory-product-20261116-01 --platform linux/amd64 --file Dockerfile .`
  executed from the refreshed private candidate context above. Verify its registry
  digest and exact image; the source manifests alone are not image proof.
- Exact update and rollback commands and coexistence controls are pending
  review. The build does not authorize either action.
- Verify the resulting Job template, execution identity and actual product
  outputs; successful Job status alone is not proof of correct publication.

## 7. Validation Proof
- Not yet validated.
