---
gsd_state_version: 1.0
milestone: v1.0
milestone_name: milestone
current_plan: "03.7 read-path migration and rollout reconciliation; publisher recovery live-verified"
status: in_progress
stopped_at: "Publisher recovery deployed and manually verified; reconcile checkout with serving readers and finish SQL reader cutover"
last_updated: "2026-12-01T22:07:35+08:00"
last_activity: 2026-12-01
last_activity_desc: "Reconciled roadmap with successful inventory/domain/Gold/graph publication and scoped-governance serving-image evidence"
progress:
  total_phases: 19
  completed_phases: 10
  total_plans: 219
  completed_plans: 160
current_phase_name: Fabric Publication Decoupling and Query Scale
---

# Phase 03.7: Fabric Publication Decoupling and Query Scale

## Current delivery checkpoint (2026-12-01)

This checkpoint supersedes contradictory deployment claims in the historical
2026-11-16 notes below. The recorded phase/plan counters are not a reconciled
measure of current implementation completion.

- **Delivered live:** the corrected inventory publisher was deployed and
  manually executed successfully. Inventory publication completed, all 204
  broad-domain tables finalized, the shared-home Exposure Gold pointer advanced,
  and graph refresh completed. Evidence:
  `.azure/deployments/inventory-gold-memory-recovery-20261201-01/deployment-plan.md`.
- **Implemented locally:** the inventory product publisher, scoped SQL query
  adapter, API read port, and staged reader selection have focused passing
  tests. These do not establish that the production API has completed the SQL
  reader cutover or scale/rollback qualification.
- **Source reconciliation needed:** the serving API contains a bounded
  governance reader that is absent from the local runtime implementation.
  Exact-serving-image synthetic checks returned scoped VM and Advisor rows
  and rejected a foreign connection. The proposed local mapper-based patch
  was not deployed. This discrepancy is not proof of a production outage.
- **Next implementation:** reconcile the affected checkout readers with
  verified deployed behavior, remove unnecessary request-time remapping, and
  complete the scoped SQL reader rollout with direct behavior checks.
- **Remaining Phase 03.7 close-out:** reader cutover, remaining legacy
  alias/writer retirement, and deployed scale/rollback evidence. The retired
  legacy performance benchmark is not an entry or cutover gate.
- **Downstream:** Phase 03.8 covers native Fabric IQ adoption; Phases 4 and 5
  cover integrated domain workflows and controlled pilot readiness. Neither
  is established complete by the publication recovery.

## User-directed legacy retirement (2026-11-16)

- The user directed: "ignore legacy blockers if they are not aligned to the
  design and plan for legacy code removal which removes the legacy blockers".
  The deployed legacy performance baseline and retained-source proof needed
  only for that benchmark are no longer Phase 03.7 entry or cutover gates.
  Their absence remains historical fact, not a passed measurement; no claim
  that the new publisher outperforms the legacy publisher can be made without
  comparable measurements.
- The actionable retirement plan and its authority over older contradictory
  text are in `03.7-04-PLAN.md` under "Legacy retirement amendment". Earlier
  baseline-gate text in this file and the affected phase plans is historical.
  Missing phase summaries alone do not block the new design; a specific
  unresolved dependency or unsafe behavior must be identified instead.
- Production still requires the remote publisher, scoped Fabric SQL reads,
  product integrity, preserved domain outputs, verified rollout and rollback,
  and applicable deployment approval. Removing a benchmark gate does not make
  the local-only implementation deployable.
- The product now records a hash of the exact resource JSON strings and the SQL
  reader checks it before decoding; local tests cover changed valid JSON and a
  large Unicode payload. This detects JSON corruption but does not restore
  truncated payloads or prove other fields or entire generations visible.
  Fabric documents 8 KB string truncation on endpoints without new metadata
  sync. A read-only query on the configured Fabric endpoint reported
  `varchar(8000)` for both existing `provider_payload_json` and `tags_json`;
  the metadata-sync status DMV returned no rows. Aggregate read-only checks of
  the same live table found 129 rows: seven Delta provider payloads exceed
  8,000 UTF-8 bytes (maximum 41,906), and seven SQL payloads are exactly
  8,000 bytes. The new   product relations remain unverified. Inventory submission now stages large
  payloads as immutable content-addressed product documents before promotion;
  SQL reads can recover and verify those documents after a digest mismatch.
  This path is locally tested only: OneLake staging, runtime wiring, access
  control, live Fabric truncation/recovery, and performance remain unverified.
- A local Delta experiment appended the same `app_transactions` identity twice
  and produced two rows. Do not rely on that setting alone for replay safety or
  writer fencing; a remote design must independently establish both.

## User-directed local implementation (2026-11-16)

- After the baseline-first blocker was explained, the user directed: "If you
  were planning, stop planning and start implementing" and "Keep working
  autonomously". Local, un-deployed Plan 03 implementation may proceed. The
  deployed baseline gate was later superseded by the legacy retirement
  amendment above; no missing evidence is treated as passed.

## Read-side continuation (2026-11-16)

- Publisher deployment preparation found that the exact local candidate
  defaults to `legacy_full_sync_rollback`. Unlike the deployed old image,
  this candidate's default republish path also stages and promotes the new
  five-table product. A network-disabled exact-image test passed and verifies
  the product pointer and manifest, correcting the earlier claim that only
  product mode publishes these tables. The live Job has no mode override.
  Product-only mode does not run broad-domain or graph refresh, and live
  inspection found no independent domain-refresh Job. The default mode can
  bootstrap the product without stopping broad refresh, but it does not
  retire the unlocked old API writer. The Job candidate itself also contains
  that direct API writer and is not an API retirement image. Comparing its
  Python manifest with the locally cached live Job image identified 11
  differing shared files outside the candidate overlay. Bounded comparison
  and exact-image local tests cover domain sync, lease failure and expiry,
  and shared-workspace subscription scope; these do not prove live behavior,
  and differences alone are not a regression. The user's subsequent
  instruction authorized proceeding without further approval prompts. ACR
  run `cr7b` built the publisher as
  `sha256:bbac983e0c8dd786edc746b2bde796ae5ec976186f007d24188fdc3fafefe28e`;
  206 network-disabled tests passed against that exact registry image, and
  the current graph intent was valid and completed. No Job or API rollout
  has occurred; see `inventory-publisher-20261116-02` for remaining checks.
- A fresh read-only query of the setup-selected Fabric SQL endpoint found
  none of the five inventory product tables. The independent domain owner
  requires that qualified product, so the inventory writer must publish it
  before a domain run can succeed. The final domain candidate also contains
  the product-only publisher and passed 159 exact-image publisher/lock tests;
  a producer-to-domain provenance handoff passed in that same image. Live
  publication and workload-identity access are still unverified.
- The domain bootstrap's missing-tenant-status blocker was caused by a
  status-only check against an older snapshot, despite that snapshot retaining
  a tenant-bound Subscription observation and complete ResourceContainers
  status from its same source run. The bootstrap now accepts this independently
  checked scope evidence without claiming historical acquisition proof.
  A read-only live-source replay into temporary local storage preserved all
  950 changes with a null watermark; an overlapping complete live change scan
  is still required. The final pinned-base local candidate
  `sha256:c97d3443edc43db244c27ac29d76d0ef2f4fc564e5e66b0dfd8f71701aba6318`
  passed 73 exact-image domain tests and has no registry digest; it is not
  deployed.
- The independent owner now selects a SQL-visible inventory product pinned to
  the verified source generation when `AIOPS_IDENTITY_SOURCE=inventory`.
  A default-off Terraform Job definition supplies the publisher identity and
  setup-selected graph target. Neither change is deployed or live-verified.
- The Plan 09 identity parity harness now passes: inventory mode reads
  resource identities from the pinned product, omits the redundant ARG
  resources query, and retains the actual ARG ResourceContainers query and
  its full metadata. Product-scan provenance remains distinct from ARG proof.
- The Plan 05 compatibility gate remains incomplete: its expected-red test
  fails and the governance provider still depends on snapshot remapping.
  The inventory product does not supply governance role assignments, role
  definitions, managed identities, cost actuals, or advisor data. The ontology
  projection includes these families, but its published-generation scope and
  freshness parity are unverified. Retiring the mapper before migrating
  governance would remove functionality.
- A local reproduction shows inventory-mode domain ingestion changes the
  shared connection's current generation, retains the ARG change watermark,
  and repeats the same change-query window. Ontology coverage rejects that
  inventory proof. Separate domain roots and independently validated change
  continuity are needed before this owner can safely run.
- Live read-only inspection found no ingestion state file or retained verified
  change generation for the active connection. The newest integrity-verified
  combined snapshot matching that connection completed 2026-11-15T14:32:35Z;
  its 950 change rows all matched the connection and subscription and had
  timestamps. Of these, 839 were older than seven days at inspection and cannot
  be recovered by the normal seven-day ARG scan. Its bound per-connection
  source is no longer retained. The combined rows can inform a scoped history
  bootstrap, but do not by themselves prove the original acquisition or a
  fresh complete overlapping scan.
- A read-only live registry check found one active service-principal
  connection using a Key Vault reference. The Job publisher identity has a
  listed vault secret-reader role; effective access remains unverified. No
  secret value was read and this is not evidence that the Job can run.
- A preliminary independent-owner image builds locally and passes offline
  imports. The missing workload discovery contract was reconciled; exact-image
  domain/publication, checkpoint and streaming selections now pass. Two
  workload tests still disagree with retained partial-coverage and optional-image
  behavior. The candidate must reconcile those contracts and be refreshed
  after the history fix before it can be deployed.
- An independently executable local broad-domain refresh now uses a qualified
  inventory product, verifies its integrity-protected connection provenance,
  refreshes all active discovery sources under the shared lease, and preserves
  the existing Exposure pointer and graph-refresh path. The current Job still
  runs the old combined path. Scheduling the independent owner, remote Fabric
  behavior, and graph refresh remain unverified; older product generations
  require a fresh provenance-bearing inventory refresh before this owner runs.
- The local Job now supports an explicit product-only mode: it publishes the
  five-table product without discovery, compatibility writes, broad sync, or
  graph refresh. Its temporary default remains the combined legacy path until
  the independently scheduled domain owner is ready. Neither the Job nor the
  deployed service has been switched. The acquisition
  pipeline already retains previous connection-scoped software when a source
  fails. An end-to-end local test verifies that retained rows and degraded
  status flow into the new product. Initial cutover still needs reconciliation
  for observations retained only in compatibility tables when connection
  staging has no previous rows.
- A read-only Fabric SQL aggregate at 2026-11-16T07:19:04Z found zero rows in
  the selected Lakehouse's `dbo.inventory_software_observations`. No
  compatibility-only software migration is indicated by that observation;
  recheck before cutover because the table may subsequently change.
- A read-only SQL metadata query found no inventory product relations in the
  selected Lakehouse. The five-table product has not yet been established
  there; a local publication test is not evidence of live availability.
- This publisher change postdates the refreshed local Job image and its
  recorded source manifests. Those artifacts do not contain or validate it.
- Local runtime metadata now reuses the loaded semantic provider and reads
  ontology publication status through a single-row SQL aggregate rather than
  rebuilding a model or loading the full Delta table. A failed metadata refresh
  retains last-known-good values and records degradation. SQL visibility may
  lag Delta; missing SQL or a not-yet-visible health table prevents refreshing
  that metadata. This code is not in the serving API candidate and has not
  been verified against live Fabric.
- Local publication instrumentation now measures projection, staging,
  verification, pointer transition and overall publication, with declared and
  verified table counts. Failure-injection tests confirm metrics cannot mask a
  publication error or change a completed pointer transition. The existing
  staged Job candidate predates this instrumentation and is not deployed.
- A new private Job candidate includes the telemetry changes. Its locally
  built amd64 image passed source-manifest checks, compilation, and a
  network-disabled synthetic five-table publication and manifest readback.
  The selected Job deployment plan records its exact hashes and limitations;
  no ACR image has been built and no live publication has been verified.
- The refreshed candidate is not yet a Phase 03.7 inventory-only Job:
  inspection of its exact local image shows
  `_run_inventory_refresh_locked` calls `publish_with_product_evidence` for
  a broad Fabric publication after inventory publication. Its CLI also judges
  success and graph refresh from `fabric_publication`. Splitting that path
  requires an independently owned, verified refresh for the affected
  ontology/Exposure and other domain outputs; removing the broad call alone
  would risk stopping those outputs.
- Earlier local onboarding scan and consumer-guard suites passed, including
  a 25,001-row single-generation ingestion. This is not a deployed Fabric
  scale qualification; the guard detects numeric ceilings of 10,000 or more
  and positive numeric limits in explicitly enumerated complete-scan consumers.
  It does not prove that every possible ceiling is absent.
- The local API refresh trigger now starts the configured publication Job
  rather than writing inventory itself. Terraform binds an existing Job and
  a dedicated, Job-scoped trigger identity when explicitly configured. These
  changes are not deployed; the old serving and directly reachable revisions
  have not been retired. ARM Job start, polling and effective permissions
  remain unverified live.
- The live API is configured for one replica and currently has one replica.
  The local refresh tracker is process-local, so a restart can still make a
  run unobservable; multiple replicas would also make polling unreliable.
  A missing run does not establish that its Job did not start or authorize a
  retry.
- The current serving API image lacks the checkout's asynchronous run tracker.
  An isolated, network-disabled test confirmed that its Python dependencies can
  execute the new Job dispatcher; a minimal route port also passed a mocked
  POST/status test in memory. A separate local image based on the serving
  digest now contains the minimal dispatch port and passed mocked POST,
  single-flight and status checks without networking. The exact local image
  subsequently passed 42 focused dispatch and endpoint tests. The dedicated
  trigger identity and custom role are absent in Azure; the live provider
  advertises the four configured role actions. The installed CLI identity
  command retrieves secrets and sends a full-app PUT, so a narrower
  identity-only ARM PATCH remains to be reviewed and authorized. A registry
  release image, live Job permissions, pipeline reconciliation and rollout
  remain unverified.
  The local Fabric pipeline definition now captures the dispatched run ID,
  polls to a bounded terminal status and fails on an unsuccessful or
  unverifiable result. Focused pipeline, API endpoint and Job dispatcher tests
  passed 49 cases. The deployed pipeline has not been changed or rechecked;
  Fabric acceptance and live execution remain unverified.
  The current API template and serving
  revision no longer list the protected gateway assertion; older active
  zero-traffic revisions still require separate retirement. The installed
  CLI's revision-deactivate request is an empty-body revision-specific POST;
  none has been deactivated. A subscription confirmation prompt returned
  that the user was unavailable; this is not approval for the pending
  candidate-specific registry build.
- The local shadow comparator now requires an integrity-verified, byte-bounded
  source generation containing the five product inputs; it rejects unverified
  payloads and corrupt or incomplete source artifacts. The SQL arm resolves
  source identity from the independently verified product manifest. Ordinary
  store loading captures one generation for every inventory dataset and its
  manifest, preventing a pointer change from mixing generations. Local
  comparisons can also emit closed match/block and drift-reason metrics
  without scope or resource identifiers. Comparison, reader, provider, SQL,
  and API regression tests pass with the
  known legacy-only mapper gate test deselected. Runtime shadow comparison is
  asynchronous and bounded to one in-flight comparison per process; an
  allowlisted canary compares before using the pinned SQL product and fails
  closed on drift or unavailability. Comparison also requires the serving
  local snapshot to match that verified source, so an older product cannot
  pass against a newer local snapshot. SQL response metadata comes from the
  pinned source manifest, not the current page. SQL adapter query telemetry
  records closed operation/outcome dimensions and client-materialized row
  counts; it does not measure database rows examined. Shadow and canary reuse
  their initialized product reader and verifier while still resolving the
  current product pointer; failed initialization is retried. These local checks
  do not authorize or establish deployed cutover.
- The new SQL response retains source-generation query version and timestamp
  across empty and nonempty pages. Default-off keeps its prior API evidence
  labels; SQL evidence identifies the actual product relations. Pointer,
  SQL transport, invalid status, drift and source-corruption failures are
  reported as unavailable rather than silently falling back.
- The reviewed Job candidate Dockerfile built locally for `linux/amd64` with
  both source-manifest checks and compilation. The assembled image imported
  the publisher, passed a mocked CLI/orchestration dry run and published five
  local Delta tables with a synthetic resource, and promoted and rolled back
  two local generations without deleting their rows. It is not an ACR-built
  image or evidence of live publication or rollback.
- The bounded local reader now reports its actual snapshot generation for
  pages, consistent with scans, and rejects list, lookup, and containment reads
  if the snapshot changes while results are projected. An explicit local pin
  now rejects unidentified or replaced snapshots across reads. The SQL reader
  also rejects pages inconsistent with the scoped count, including unexpected
  rows beyond the end. Reader and API runtime tests pass when the documented
  unfinished legacy compatibility-gate test is deselected; that test remains
  red because mapper consumers have not yet been migrated. These tests alone
  do not authorize cutover.
- Added immutable, content-addressed status-row documents staged before product
  promotion. This preserves full requested-scope status evidence when Fabric
  SQL truncates string values.
- Added scoped family availability from the product's verified status rows
  and generation-qualified SQL row counts, plus a manifest/schema/count SQL
  visibility verifier with per-generation positive-result caching.
- The SQL product read port is selected by explicit `canary` or `default-on`
configuration; the default retains the existing reader even after a product
pointer is published. A selected product with a missing pointer or SQL
visibility fails closed rather than silently falling back.
- The `/inventory/resources` route now resolves the registered read port
  rather than constructing one directly over the compatibility service. It
  preserves pagination, query-version, and evidence fields; direct test
  contexts without a registered runtime port retain a local compatibility
  constructor.
- Remote pointer writes that raise storage errors after a possible CAS are
  reported as uncertain. A local fault-injection test proves the same owner,
  fence, and conditions can safely retry and qualify the committed pointer.
  A subsequent refresh now reconciles an unqualified pointer by reconstructing
  the exact persisted product, validating its promotion audit, and verifying
  its payload/status sidecars before completing that transition. The combined
  refresh path now publishes the five-table product after the compatibility
  write while carrying the source lease through sidecars and pointer promotion.
  Local fault-injection covers this restart/recovery path; OneLake
  response-loss behavior remains unverified live.
- Focused local inventory, product publication, SQL availability, refresh,
  route, and ontology/Exposure preservation tests pass. One remote-root test
  expectation was corrected to allow a configured safe schema beneath the same
  lakehouse Tables root. These checks do not establish remote publication, live
  SQL visibility, or deployed rollout. Plan 03 remains incomplete and has no
  summary.
- Readiness now reads cached provider state without triggering loaders, matching
  liveness; the status-only probe test passes. Each actual snapshot remap now
  emits a bounded compatibility metric with closed success/failure outcome.
  One planned compatibility migration test remains red: disabled mode still
  constructs the mapper. This concerns legacy reader retirement, not proof that
  the current compatibility deployment is blocked; migrate remaining governance
  and other consumers before disabling the mapper.
- Remote inventory product promotion now checks all five staged tables for
  Fabric SQL visibility before changing the pointer; unavailable tables leave
  the predecessor active. Local fault-injection tests cover timeout and retry.
  The new check and the publisher identity's SQL access remain unverified live.
- The selected `web/.env.local` tenant and subscription match the active Azure
  account. A read-only check confirmed the inventory Job is scheduled, its
  existing immutable image is unchanged, and its attached identity has a
  registry-scoped `AcrPull` assignment. Effective registry access and the
  publisher identity's Fabric SQL access still require candidate validation.
  No live product publication or deployment was attempted. The
  root `.azure/deployment-plan.md` is an in-preparation Gateway/Azure MCP
  mediation plan, not an inventory release plan. The separate publisher v8
  Job plan explicitly supersedes its candidate because it does not propagate
  the shared source lease; neither plan authorizes this inventory candidate.
  The deployed cutover validator is not present yet; Plan 11 owns it and
  depends on Plans 07 and 09.
- A read-only comparison confirmed that the inventory Job's connector output
  root, its `AIOPS_HOME`, and the API's `AIOPS_HOME` match; the suspected
  pointer-root mismatch is not a current deployment blocker. Terraform state
  records a Contributor grant for the Job's attached identity in the operations
  Fabric workspace; this does not prove effective SQL access. The registry
  binding also names that attached identity.
- The checkout's broad Fabric publisher differs materially from the previously
  validated v11 publisher: its sync service lacks v11's publication checkpoint
  and evidence integration. A checkout overlay on v11 must not discard those
  independent-domain safeguards or replace v11's streaming document APIs.
  Inventory refresh and activation now request publication-mode runtime
  construction, avoiding an Exposure-readiness bootstrap dependency while
  keeping API reads fail-closed. Focused local regression tests pass. No
  candidate has yet reconciled the other v11 and checkout differences.
- The v11 integration probe's dataset provenance import and behavior mismatch,
  narrative aggregates, SQL endpoint fallback, and Fabric client compatibility
  have been reconciled locally. The integrated scratch suite passed 714 tests
  with 14 deliberately deselected because checkout-only baseline/API-reader
  components were absent. This is not exact-image or live validation. An
  offline comparison of the pulled v11 image confirmed its entire 477-file
  Python source tree matches the preserved reference, with no extra Python
  files. Subsequent integration found that v11's document store lacked both
  bounded reads and lease-conditioned pointer replacement. The scratch overlay
  now combines those APIs with v11's streaming support; 199 document, graph,
  remote-publisher, and safety tests pass together. The overlay differs in 24
  Python files and still requires a reviewed, exact-image candidate and live
  verification.
- The currently traffic-bearing API image contains an independent inventory
  refresh/publication route whose orchestration does not hold the Job's
  shared source lock. Revision metadata shows a configured secret reference
  and config variable. An unauthenticated POST returned `401 Invalid trigger
  secret`, establishing the route's trigger secret is active without exposing
  it; actual concurrent invocation is not established. This is a coexistence
  risk requiring an effective writer
  control or compatible API rollout before the scheduled product publisher can
  safely run; Job lock tests alone do not establish protection.

## Historical continuation record (2026-11-15)

The following captures the earlier phase state. Its legacy baseline and
upstream-evidence gates are superseded by the retirement amendment above;
its "no implementation" and expected-red status describe that earlier point.

- The user directed moving to Phase 03.7 while Phase 03.1's missing live
  evidence is deferred. Offline Wave 0 test preparation may proceed without
  treating that evidence as passed. Phase 03.1 closeout and Phase 4 readiness
  remain blocked.
- Phase 7 still lacks passing verification, Phase 9 lacks summaries 09-10 and
  09-11 and has `human_needed` verification, and Phase 13 verification remains
  `gaps_found` with deployed lifecycle and final closeout evidence missing.
  Existing production, baseline, cutover, and release gates are unchanged.
- Plan 02 selected the recommended generation-qualified shadow-table strategy
  with an inventory-specific CAS pointer at `inventory-products/current.json`.
  Temporary duplicate writes are permitted only for named shadow comparison,
  with retained prior generations. Plan 03 is authorized for this architecture.
  The deployed-baseline and upstream evidence gates still block production
  schema changes, deployment, cutover, and release acceptance.
- Plan 01 offline contract preparation is complete. A deterministic 25,001-row corpus,
  exact-failure pytest gate, and thirteen named expected-red nodes cover product
  publication, SQL/scan/query scale, fixed-ceiling consumers, readiness I/O,
  compatibility gating, and registered read-port wiring. All 13 expected-red
  nodes were verified independently; they intentionally fail under an ordinary
  unfiltered pytest run. Post-implementation assertions use proposed interfaces
  and have not executed; bounded-local-adapter, SQL constrained-scope, and
  compatibility-telemetry tests remain expected red. Production behavior,
  publication audit and rollback, and complete Wave 0 acceptance remain
  unverified. The
  scale fixture now models OS and PaaS in their actual source datasets and
  includes containment that appears only after the old ceiling.
  No Phase 03.7 production implementation or deployment has been performed.
- Plan 12 Task 1 provides offline benchmark sampling and an atomic create-only
  report serialization primitive. Its focused contract tests and Ruff checks pass, but its
  deployed capture path is incomplete. The sampler reports
  `deployed_evidence=false`, and the public writer refuses to seal any report
  until the deployed execution and source evidence are independently attested.
  The private serializer is an offline atomic-write primitive, not proof.
  Plan 12 Task 2 has not captured a baseline: it requires the deployed
  pre-change Fabric config, frozen combined source generation, and verified
  sanitized deployment/capacity/config fingerprints plus exact image digest
  and implementation provenance. The original local capture preflight failed
  closed because its required baseline inputs were not populated; this does
  not mean the deployed environment or source generation is unavailable. Read-only
  inspection confirmed the `aiops-dev-inventory-publication` job uses its
  deployed managed-identity/OneLake configuration, a completed source
  generation with 55 datasets is present. The Fabric F8 capacity was Paused
  on 2026-11-15 at 16:40 UTC; the user resumed it and a read-only check then
  verified generation integrity, all five inventory datasets, active
  connection scope, and zero unavailable discovery status rows. The job image is
  `aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`.
  ACR QuickRun `cr4e` on 2026-11-11 produced that digest as
  `publisher-safety-20261111`, but its run record has `source=null`; no
  authoritative implementation commit has been established, and its logs show
  `git: {}`. The benchmark identity contract now accepts this verified ACR run
  bound to the exact image digest instead of requiring a nonexistent commit;
  its source revision remains explicitly null. The report contract requires
  exactly one full commit or matching build-provenance record. The focused
  baseline suite (77 tests), Ruff, and CLI help checks pass. Do not substitute
  the current Git HEAD. A sanitized read-only observation of the matching
  discovery and narrow inventory generation IDs, manifest hashes, root and
  scope fingerprints is saved in session files as
  `phase037-source-observation-219e7714f79f4fd8beff8d51327defb4.json`.
  It is not a locked capture or a deployment/capacity/config identity.
  `fabric.config.yaml` has no current source generation and its
  service-principal credential environment variable is absent;
  `fabric.config.deploy.yaml` cannot load without target bindings; and
  `fabric.local.yaml` selects local OneLake and is ineligible. The CLI
  previously ran checkout code while accepting a caller-supplied image digest,
  so it could not establish that the deployed implementation was measured.
  It also timed only the inventory publication, rather than the subsequent
  broader Fabric sync, and did not acquire the publisher's source-root run
  lock. Inspection of the exact deployed image shows the broad operation uses
  `publish_with_product_evidence`, and its `sync` does not accept a
  source-lease guard. Its wrapper checks that guard before and after sync,
  not during sync writes. The deployed Delta writer has no `before_commit`
  hook, and the sync also writes checkpoint, state, catalog, and pointer
  documents. The checkout differs from the deployed image and
  cannot substitute for it. The source preflight verifies paired generation
  integrity, matching inventory rows, connection IDs, and manifest hashes in
  both the checkout and the exact image. A read-only live observation found
  exactly one matching retained narrow generation and verified its rows. These
  checks do not establish full discovery completeness, runtime identity, or
  write-time lease enforcement, and must be repeated while holding the lease.
  Exact-image offline testing additionally
  verified that replaying a finalized generation returns cached success without
  table events, and the live generation's checkpoint is finalized. The
  sampling helper now rejects cached, resumed, and incomplete table-progress
  results on every sample; capture must still isolate checkpoints without
  resetting live data. A network-disabled experiment in the exact deployed
  image verified that separate local checkpoint roots permit two complete
  synthetic broad syncs while preserving the original checkpoint. This does
  not establish OneLake performance or a safe deployed capture. In the same
  offline setup, an injected source-lease loss resulted in 63 additional
  local Delta write calls by the unmodified broad publisher. A scratch-only
  Delta-writer overlay with pre-commit callbacks passed 16 focused tests but
  is not wired to the full publisher and cannot atomically fence remote
  commits. A further scratch broad-sync overlay passed six synthetic tests,
  but serializes guarded writes, does not cover all side effects, and cannot
  atomically fence commits; it is not capture-ready or a comparable legacy
  performance baseline. The unmodified image completed 25 local synthetic
  narrow-plus-broad samples with 67 unique tables and strict progress checks,
  using a verified pair of matching inventory generations and the deployed
  narrow republish entry point; no report was written.
  The offline report contract requires and passes both source generation IDs
  and hashes to each sample, validates actual narrow publication results,
  rejects table-set drift, and checks the lease around every sample. These do not replace
  source preflight or write-time lease enforcement. The narrow validator now
  rejects results that retain prior software rows, while allowing an unchanged
  write skipped without retention. An offline test in the exact deployed image
  verified the retention signal and its rejection without writing to Fabric.
  A checkout-side preflight
  now checks each retained per-connection source against combined provenance
  and existing typed discovery-coverage rules. A separate comparison verifies
  all dataset hashes against an isolated replay, but does not attest which
  merger produced it. Two exact-image synthetic local merges matched across
  51 datasets when checked using a local compatibility shim; this does not
  qualify live sources or prove safe deployed execution. The deployed image
  lacks the checkout coverage and root-identity modules. Neither helper is
  wired into live capture. A read-only, unlocked observation of the previously
  recorded combined source found one active connection and matched its
  retained source manifest to the combined provenance, but that source lacks
  the typed `ontologyInventory` coverage proof required by the checkout
  validator. It does not establish that discovery was incomplete; it means
  completeness cannot be qualified by that proof. Registry and source
  bindings must be independently reverified for a future capture.
  A discovery-only trial used a disposable local output root and the active
  connection's existing service-principal reference. Its Key Vault secret
  resolution returned HTTP 403 with `ForbiddenByRbac`. A temporary read
  role scoped to that single secret was created for the signed-in user and
  removed after the retry; the retry still returned HTTP 403 without a
  classified inner reason, before discovery started. The vault has public
  access disabled and default-deny network rules; local DNS resolved the vault
  to public addresses rather than a private endpoint. The vault has one approved
  private endpoint, and a TCP probe of its assigned private address from this
  host did not connect. This makes the network route a likely blocker, but the
  second denial's precise cause was not
  established. No secret value was emitted or persisted,
  no discovery generation was produced, and no new source proof resulted.
  A fresh local trial would not qualify the retained live source or baseline.
  A subsequent read-only probe in the existing API replica used its attached
  managed identity to resolve the connection's Key Vault secret. The existing
  service principal then obtained an ARM token. The managed identity also
  queried Resource Graph for one resource in the existing connection's source
  subscription and received a row. No credential or token was displayed, and
  no Fabric data or configuration was written. This confirms the vault route
  and some source-resource access, not complete discovery permissions, source
  coverage, or the missing publication-baseline evidence. The connection
  remains configured to use its service principal. The probed API runtime
  also lacks the checkout's typed coverage and root-identity modules, so it
  cannot run those checkout preflights as deployed.
  An isolated checkout-side discovery trial subsequently used short-lived
  tokens from the API managed identity without changing that connection.
  All 30 Resource Graph query outcomes were complete or healthy-empty, but
  Cost Management returned HTTP 401 and the validator rejected the fresh
  generation as `cost_coverage_incomplete`. Its output was disposable and
  removed; it cannot qualify the retained live source or baseline. Initially,
  both the API replica and the local trial received HTTP 401; the local
  response was `RBACAccessDenied`. The managed identity had no listed
  subscription-level assignment, while the signed-in user completed the same
  cost query. A temporary Cost Management Reader assignment did not resolve
  the 401 within three minutes and was removed. A second temporary assignment
  was allowed ten minutes to propagate; Cost Management then returned HTTP 200
  and the isolated MI-backed discovery passed the checkout's typed coverage
  validator. The exact temporary assignment and disposable output were removed.
  This verifies the MI discovery route with that grant, not the retained source,
  deployed baseline, or permanent MI permissions. No connection was changed.
  Separate API-side cost and exec requests also encountered HTTP 429.
  The CLI still
  refuses deployed capture before loading Fabric or writing anything; its
  sampling and report helpers remain available for offline contract tests.
  Task 1 therefore remains incomplete as a deployed capture path. A replacement
  must independently bind execution to the exact deployed implementation and
  environment, preserve the publisher's lease and frozen-source checks, and
  verify the build record. The baseline would perform 25 legacy publications.
  The user resumed capacity; no job start, Fabric write, or baseline file
  creation occurred.

# Phase 03.1: Exposure Reliability and Scale

## Live prerequisite recovery (2026-11-14)

- The validation AKS cluster is Running/Succeeded, its node reports Ready,
  and both Azure Monitor agent pods have fresh Running observations. Fresh
  cluster-scoped KubePodInventory and ContainerInventory rows are present;
  ContainerImageInventory has no rows in the workspace over the last hour.
- The cluster DCR uses `Microsoft-ContainerInsights-Group-Default` with
  namespace filtering off. Microsoft's
  [documented stream list](https://github.com/MicrosoftDocs/azure-monitor-docs/blob/main/articles/azure-monitor/containers/includes/data-collection-rule-streams.md)
  does not list a ContainerImageInventory stream in that group. The table
  reference still lists ContainerImageInventory, so the exact cause and a
  supported collection path remain unconfirmed; do not invent a stream or
  relax the accepted exact-evidence contract.
- A further read-only check found no workspace image-inventory rows in the
  preceding 30 days. DCR metrics showed pod and container inventory inputs,
  with no image-inventory input series and no dropped rows for those two
  inputs; that does not establish why image data was not sent. Resource Health
  reported Available. AppLens returned 422/BadRequest without a diagnosis.
- Microsoft also describes the image-inventory table as populated by
  [Container Insights](https://learn.microsoft.com/azure/azure-monitor/containers/monitor-kubernetes#log-analytics),
  so the documented stream list and table guidance do not establish a safe
  collection fix. Its
  [Defender guidance](https://learn.microsoft.com/azure/defender-for-cloud/agentless-vulnerability-assessment-azure#scanning-behavior-and-timing)
  describes asynchronous daily registry rescans and approximately daily
  agentless runtime inventory; neither is evidence of a current 15-minute
  provider-time match.
- A subscription-scoped Resource Graph aggregate found 2,703 digest-bearing
  assessment rows using the matcher's recognized digest fields, but none with
  a provider timestamp in the preceding 15 minutes; the newest was
  2026-11-13 17:53Z. No subassessment rows matched those digest fields. This
  broad aggregate is not an exact workload match or a complete proof of every
  possible Defender representation.
- A read-only readiness probe inside the serving API replica passed all
  Fabric SQL prerequisites, including managed-identity token acquisition,
  connectivity, required Gold schema and bounded queries. This is not a
  100,000-row benchmark or generation-bound release evidence.
- Exact Defender-to-workload-to-application traversal, the qualified
  benchmark, canary/rollback and human approval remain blocked. No workload,
  publication, pointer or Terraform configuration was changed. The validation
  cluster remains running and incurs compute cost; stopping it requires a
  separate request.

## Deferred inventory and gateway recheck (2026-11-14)

- The user deferred the image-inventory investigation in favor of other
  blockers. The Phase 03.1 source, benchmark, rollout and human gates remain
  unchanged and do not pass merely because the investigation is deferred.
- A fresh management-plane read shows the Foundry Azure MCP connection now
  requests the previously observed APIM audience. Activity Log records a
  successful connection write at 05:38:41Z; the protected local Terraform
  override matches the current connection. The previously recorded audience
  mismatch is therefore historical, not evidence of the current failure.
- A connection-targeted Terraform plan reported no resource changes but one
  pending import of `azurerm_user_assigned_identity.apim[0]`. The configured
  import ID matches the identity currently attached to APIM, but that identity
  is absent from state. No import or apply was performed; this targeted plan
  is not a full drift assessment.
- On the subsequent requested import recheck, Azure confirmed that the
  configured identity exists and is attached to APIM. An identity-only plan
  reported one import and zero creates, updates or deletes. The explicitly
  requested state-only import was subsequently performed locally; Terraform
  reported success, with no Azure resource changes. State now contains exactly
  one binding for the identity, at `azurerm_user_assigned_identity.apim[0]`;
  a repeat identity-only plan reports no imports or changes. This is not a
  full drift assessment. The user confirmed the former Unified Deployment
  session was removed; do not treat it as an available or required writer.
- A fresh authenticated direct Azure MCP initialization, tool listing and
  subscription-scoped `group_list` call succeeded. This does not establish
  the Foundry-to-tool path. The serving API is configured for inventory agent
  version 2; version 3 contains an Azure MCP tool entry and is a separate
  test version. No version promotion was performed.
- Using the existing setup identity and pinned inventory agent version 3, a
  no-tool invocation successfully discovered both MCP catalogs, including the
  Azure `group_list` tool. A separate project-scoped Responses invocation,
  using the same Azure MCP connection settings as version 3 and only that
  tool, returned an approval request for the exact subscription-scoped
  `group_list` call. After approval, the matching MCP call returned provider
  status 200 without an error.
- A subsequent pinned version-3 agent invocation selected the Azure MCP
  server rather than a specific tool name, requested approval for the exact
  subscription-scoped `group_list`, and completed the matching approved MCP
  call with provider status 200. This is a successful test-version agent
  path, not a production rollout: the serving API remains pinned to version
  2 and version 3 requires explicit tool approval. A readback confirms version
  2 has only its Operations MCP tool; version 3 adds Azure MCP with only
  `group_list` and `require_approval=always`. The Terraform-authored Azure
  MCP tool policy instead sets `require_approval=never`, so version 3 must
  not be treated as an already-reconciled production agent.
- The local REST runtime now reports a pending MCP approval explicitly,
  rather than accepting partial text as an answer. A pinned version-3
  invocation selecting the Azure MCP server returned a `group_list` approval
  request and exercised this error path; no approval or tool execution was
  performed in that invocation. This source change is not deployed.
  Offline specialist parity passes, but live promotion remains blocked.
- An additive inventory-agent version 4 changed the version-3 Azure MCP
  `group_list` approval setting from `always` to `never`, matching the
  Terraform policy. A pinned version-4 REST invocation returned an answer
  reporting 11 resource groups without an approval request. A subsequent
  pinned invocation returned a completed `group_list` MCP call with output,
  no reported error, and no approval request. Neither establishes
  caller-scope authorization.
  Version 4 is a narrow test candidate, not a promotion: the serving API
  remains pinned to version 2, while the agent's mutable latest is now 4.
- The canonical live parity validator ran with the existing protected
  deployment credentials and a temporary mapping that substituted inventory
  version 4 for the serving version 2, leaving all other pins unchanged. It
  failed with 32 mismatches, including missing Azure MCP grants, catalog
  tools absent under the expected names, extra Operations grants, an
  unexpected inventory MCP server label, and a non-tool-free executive.
  This mixed-version diagnostic is not a reviewed release candidate; fixing
  approval did not establish catalog or definition parity. Caller-specific
  identity and scope authorization also remain unverified.
  The checked-in Azure MCP configuration selects namespace mode, whereas
  the manifest expects individual operation names; the configuration notes
  that the previous all-tools mode failed to initialize within four minutes.
  A local test of the pinned Azure MCP version using individual `--tool`
  arguments initialized and listed the exact 17 manifest operations in
  9.79 seconds. A separate local invocation with Azure CLI credentials
  initialized in 0.61 seconds and executed `group_list` in 2.93 seconds
  with provider status 200. The pinned server annotated all 17 tools as
  read-only and non-destructive; annotations alone do not prove enforcement.
  These are not deployed-container tests.
  The local Terraform opt-in
  `azure_mcp_operation_catalog_enabled` now projects that bounded catalog;
  its default preserves namespace mode. It is not deployed or live-qualified
  and does not resolve the caller-identity or remaining parity gates.
  A read-only targeted plan with the opt-in enabled showed one in-place Azure
  MCP Container App update, changing only `AZMCP_ARGS`, with no unknown
  attributes. The temporary plan was discarded; this is neither an apply
  nor a full drift assessment. The replacement of namespace tools affects
  all consumers and requires deployment review. A read-only Foundry agent
  list found one latest definition referencing this endpoint: inventory
  version 4, with `group_list` allowed. This does not inventory older pinned
  definitions or non-Foundry callers.
- After explicit user authorization, a fresh targeted plan for
  `azurerm_container_app.azure_mcp` changed only the `AZMCP_ARGS` environment
  value. That saved plan was applied directly, without invoking the deployment
  wrapper's unrelated post-apply publication steps. Azure reports the latest
  revision provisioned and healthy. The APIM-backed live Azure MCP catalog
  now has 17 tools, and a pinned inventory-agent version-4 call completed
  `group_list` with output and no approval request.
- The opt-in is persisted as
  `azure_mcp_operation_catalog_enabled = true` in the ignored local
  `infra/terraform/terraform.tfvars`, matching this repository's pattern for
  protected deployment inputs. A subsequent full read-only plan shows the
  Azure MCP app as no-op, but reports 30 unrelated creates/updates/deletes.
  None were applied; broad Terraform reconciliation remains held for review.
- Post-deployment live specialist parity still fails with 21 definition/catalog
  mismatches. The Azure catalog size now matches the complete 17-tool
  manifest catalog, but existing pinned agent definitions have stale grants,
  including tools missing from their definitions and extra or unexpected
  grants. The candidate version 4 is not promoted, and caller-bound
  authorization remains unverified. Do not equate the completed shared-MI
  `group_list` call with user-scope enforcement.
- A local Terraform projection review passes the manifest's specialist grants,
  connection references, gateway routes and executive tool boundary for all
  12 specialists. This is not a published candidate or live parity proof.
  The Terraform Operations gateway output now shares the Foundry route
  definition, correcting `/mcp` to `/operations-mcp`. A narrowly guarded,
  targeted refresh-only apply updated that output in local state and recorded
  the already-attached APIM user-assigned identity, after verifying it
  matched the imported identity. No Azure resource changes were planned; a
  repeat targeted refresh reports no changes. The prior state was backed up
  in the protected session directory.
- The checked-in gateway path uses the Foundry project managed identity for
  the MCP connection. The Operations relay forwards the authenticated
  principal to the API's grant resolver; the Azure MCP bridge instead uses
  its own managed identity for outbound Azure calls. These source facts do
  not prove that the live caller's specialist or requesting-user scope is
  enforced, and the successful `group_list` test does not establish it.
- After explicit user approval to publish, the guarded Foundry publisher
  created additive candidate versions for all 12 manifest specialists and
  the coordinator, capturing actual provider version IDs in the protected
  session candidate artifact. The exact-version live parity check reports
  zero catalog, grant, route, connection, or model mismatches; it remains
  `blocked` solely because caller-specific identity authorization is
  unverified. The candidate artifact remains `held`; no serving pin or
  promotion record was changed. The deployed API's exact-version pinning was
  verified before publication. As Foundry versions are additive under the
  existing names, consumers pinned to a version remain unchanged, while any
  consumer using mutable `latest` may now resolve to the new candidate.
  The Phase 03.1 100k release benchmark is also sequenced after the
  generation-bound exact-source gate, which is not yet satisfied.
- The checked-in Azure MCP gateway strips incoming authorization and
  principal/scope headers, and the server uses its own managed identity for
  Azure access. Microsoft documents custom OAuth plus an Azure MCP OBO
  server, and preview AgentOnBehalfOfUser with an AgentBlueprint endpoint,
  as possible delegated paths. Neither is configured or verified here;
  specialist restrictions and positive/negative user-scope tests remain
  required. See `docs/runbooks/copilot-orchestration-rollout.md`.
- A read-only Fabric SQL aggregate at 2026-11-14 07:29 UTC, using the
  existing Azure CLI identity and the deployed endpoint binding, found 25
  generations for the selected tenant/subscription and `demo` connection.
  The largest had 9,410 distinct per-kind Exposure IDs; the largest with
  both server and container-image rows had 4,489, and none had 100,000.
  This is prerequisite diagnostics, not the current readable-generation
  binding, serving managed-identity evidence, or a certified benchmark.
  A separate attempted serving-replica probe connected but returned no
  diagnostic result; no SQL result is attributed to that attempt.
- A version-3 forced named-tool request had returned HTTP 400 referring to
  the Operations MCP server; an allowed-tools attempt returned HTTP 500.
  Their causes remain unconfirmed, although server-scoped selection worked.
  The existing Edge controller was unreachable, and a serving-replica
  diagnostic received HTTP 429 with a 600-second retry interval.

## Shared Azure authorization recheck (2026-11-15)

- The pinned inventory candidate's own `inventory_resources` call completed,
  while its live Operations catalog did not expose the foreign
  `network_topology` tool. A per-request tool override was rejected by Foundry
  because tools cannot be overridden when an agent is specified. This verifies
  the candidate's fixed specialist filter, not caller-requested scope.
- The existing ontology curator version 2 uses its `AgenticIdentityToken`
  connection. Its `get_ontology_vocabulary` call completed; the corresponding
  instance principal has an application grant for `ontology_curator` scoped
  to the subscription, while a direct caller without that grant was denied.
  This is a working Operations MCP identity/grant path, not proof for Azure MCP.
- Read-only probes from the API Container App identity and the Azure MCP
  Container App identity, neither of which appears in the API application's
  grant subjects, each acquired a token for the Azure MCP APIM audience and
  invoked `group_list` successfully. The checked-in APIM policy validates
  tenant and audience but does not check the application's grant mapping.
  These are workload-identity probes, not arbitrary-user or cross-subscription
  tests; they nevertheless show that Azure MCP does not enforce the same
  application-grant boundary as Operations MCP.
- No Azure resource or serving pin was changed. Do not remove the live parity
  hold: uniform Azure roles do not carry the API caller's effective requested
  scope into a Foundry-to-Azure-MCP call. Promotion still requires an
  authorization path that enforces the application grant, specialist tool
  boundary, and effective request scope, with positive and negative tests.
- The local API runtime uses tool-free REST narration when Azure mediation is
  configured; otherwise it preserves legacy hosted-tool
  behavior. This is a local source change only and does not close the live
  gateway bypass. Promotion remains pending.
- A live read-only test of inventory candidate version 5 with `tool_choice:
  none` completed without a tool call, but returned two `mcp_list_tools`
  entries. This demonstrates tool-call suppression for that invocation, not
  suppression of MCP discovery or protection from direct callers. A separate
  subscription-scoped `group_list` returned `results.groups` entries with
  `id`, `location`, and `name`. The live connection audience, not the stale
  Terraform state output, was required to authenticate this probe.
- The API, web app and exposure-enrichment job share the `apps` managed
  identity. An APIM allowlist of that identity would authorize all three
  workloads, not just request-bound API mediation. Qualify an API-only
  identity or equivalent isolation, together with the complete gateway
  boundary, before any deployment or candidate promotion.
- A local, opt-in `azure_mcp.group_list` hint now runs through canonical
  orchestration, rechecks the authenticated principal's grant and specialist,
  requires an explicit subscription, and denies all other scope dimensions.
  The MCP client validates the returned group IDs against that subscription.
  A live read-only probe through this local path succeeded using the existing
  platform credential; a business-service-scoped request did not resolve the
  provider. This does not verify the API-only identity or the still-open direct
  gateway path. The other Azure operations and candidate promotion remain held.
- Revalidating the exact published candidates after the local change found the
  26-tool Operations and 17-tool Azure catalogs and no definition failures.
  Parity remains `blocked` with `specialist_caller_identity_unverified`; the
  local, undeployed `group_list` slice does not satisfy that gate.
- The local opt-in mediator now has contracts for all 17 manifest operations.
  Fifteen were exercised through the local boundary against Azure, including
  populated, truncated workspace logs. The App Service and Function App exact
  lookups match the pinned server's source and live empty-list wrappers, but
  no existing app resources were available to validate successful responses.
  Nothing was deployed or promoted. Direct gateway bypass remains open; an
  API-only identity and coordinated gateway/Foundry cutover require a reviewed
  deployment. `tool_choice: none` also suppresses hosted Operations and search
  tools, so the local mediation path is not yet a behavior-equivalent
  replacement for ordinary conversations.
- With mediation configured and canonical mode selected, ordinary Operations
  questions on `/copilot/investigate` now reuse the existing heuristic planner
  under the selected specialist's tool grant and canonical argument policy.
  Omitted calls are reported; unsupported plans do not dispatch tools. A
  bounded natural-language Azure route now supports only requests with
  operation-required selectors, and both canonical overview and inventory
  drawers route those recognized requests through canonical policy. Unhandled
  knowledge requests still do not get a general hosted-search fallback.
  Specialist narration remains tool-free under mediation. Gateway isolation
  and live deployment remain unverified.
- The Agent Framework guard is also enforced at its shared async entry point:
  the Gold grounding path previously bypassed the public `answer` guard.
  Mediated specialist prompts now match the tool-free runtime. These are local
  protections only; the live direct-gateway bypass remains open.
- On 2026-11-15 the user approved deployment. The setup and Azure CLI
  tenant/subscription match; the API currently has four active healthy
  revisions and `gateway-mi-20261113` receives all traffic. The user then
  requested including mediation in the existing workspace deployment plan,
  which now retains the original gateway work and adds the pending mediation
  scope and gates. Its existing validation checkpoint applies to the earlier
  scope, not the expanded plan. The candidate, retrieval parity, dedicated
  identity, gateway policy, and live authorization checks remain unfinished;
  no mediation cutover or Azure mutation was performed.

## Native ontology adoption diagnostic (2026-10-18 16:20Z)

Roadmap evolution and agent-led maintenance (2026-10-19):
user directed "plan and work towards using ontology agent as the autonomous
ontology-maintenance mechanism". Added Phase14 Agent-led Ontology Maintenance
with AMNT-01..06 requirements, first-party capability research, context,
validation strategy and six executable independently checked plans. Order:
01+03, then02,04,06,05. Phase14 owns new maintenance scope; it does not change
Phase13/03.7/03.8 acceptance requirements or reinterpret historical rollout.

Completed Phase14 Plan01 offline: provider-neutral Curator injection retains
the pinned Foundry default and hard shadow; every provider crosses the strict
whole-document parser, durable bounded provenance records actual selection,
and unsupported native unattended authoring denies before transport.
Real independently authored source fixtures pass parser/policy/steward review
and store reconstruction without changing nonempty authoritative candidate
membership or active-pointer bytes. Late cancellation/generation/deadline/
lease results fail closed. Repaired a directly coupled invalid legacy test
fixture rather than weaken parsing. Expanded local regression:183 passed;
scoped Ruff and whitespace checks pass. No native client, Act operation,
definition mutation, production admission or cloud acceptance is claimed.

Completed Phase14 Plan02 offline: opt-in inventory dependency declarations
and fixed-field AppDependencies observations now resolve through exact
authorized inventory bindings, preserve genuine source identity/freshness,
and feed bounded advisory candidate batches. Candidate citations remain
with their facts across batch limits. Durable versioned graph baselines
support partial scans, predecessor CAS, failure/restart and independent
full/replay parity; dispatch failure cannot advance the baseline. Production
source availability and tenant bindings remain unqualified. Integrated
Plans01/02 plus publisher/lifecycle regression:309 passed; scoped Ruff passes.
Plan01-only delta against merged main c788d50 was separately archived,
applied/reverse-checked and qualified with184 passing tests, then handed to
Unified Deployment as a seven-path patch excluding Plan02 and shared dirt.
The existing merged scheduler/fixture source-registry behavior is preserved
in that handoff; whole-file shared-checkout copies would roll it back.

Completed Phase14 Plan03 offline: separate typed schema proposals, local
steward review, bounded definition decoding and JSON/TMDL classification,
exact/normalized capture comparison, and a fail-closed legacy publisher
format gate. Synthetic TMDL fixtures are not the actual 163-part target.
No migration or schema write is approved by local review.

Plans04/06 are corrected offline and Plan05's local release verifier is
complete; Plan05 live tasks remain BLOCKED. The six reopened contracts now
have targeted regressions: actual publisher provider-receipt verification,
fresh evidence and final-CAS authority after callbacks, exact restore
destination/current per-write authority, local in-flight sink exclusion,
identical promotion-audit replay, and durable nondecreasing run budgets.
Final shared-checkout regression: 1009 passed, 8 warnings, exit 0 in 1301.12s.
This is offline evidence, not deployed acceptance. The source-only integration
package is separately extracted against merged main; it must preserve that
base's scheduler, collector, fixture and renewable-publication behavior.
The 707-product recovery completes in 47.71s with bounded authorization work;
verification reuse rereads actual bytes and membership, including between
writes. Remote OneLake cross-host sink exclusion remains unsupported/closed
with remote_mutation_lock_unqualified; local flock is not distributed proof.

Remaining Phase14 work covers main-based source integration and actual
capability/quality/live rollout qualification. Native unattended support
is not established by current first-party interfaces; browser sessions and
delegated query success cannot authorize it. Foundry remains explicitly
attributed while the native capability gate stays closed.

Corrected-environment prerequisite repair (2026-10-19):
the user explicitly corrected the target tenant to
262a3a77-7d74-4684-8937-897d98d2a17a, then directed "fix the blocker".
An isolated deployer login and independent read-only inventory confirm
subscription 890c9bfc-d09c-4143-9ce5-465e75e3eecc. Its five existing Jobs do
not include the evidence collector, fixture prepare/cleanup, or RBAC checker.
The existing discovery Job uses ephemeral /tmp roots; its image alone cannot
qualify durable scheduler restart/history. PR336 is merged source, but its
a87a8e64/ffc83107 rollout is not deployment evidence for this corrected target.
Historical Terraform plans must not be applied or relabeled.

The removed Unified Deployment session previously owned the corrected-target
prerequisite repair and the existing .azure/deployment-plan.md. Its retained
review plan distinguishes
verified Lakehouse/identity bindings from unresolved canary and effective
managed-identity access. Current API source supports explicit object-ID grants
without token app roles; User-only advertised roles alone do not prove an
app-registration change is required. No access is inferred from that source
contract. Current validator requires one local deployer context; the evidence
identity runs in the fixed Job, not a second local Azure CLI directory.

User-directed repair is in progress, not accepted. Exact deployment/security
approval boundaries remain enforced. No new Jobs, grants, template changes,
Fabric mutations or lifecycle starts are claimed here. Plan20/21 and downstream
Phase03.7/03.8 gates remain unchanged until corrected-target prerequisites and
fresh governed evidence qualify.

Process-identity prerequisite follow-up (2026-10-19):
continuing Phase 13 acceptance work exposed that default coordinator CLI owner
was only socket.gethostname(), which could be reused across separate fixed
Container Apps Job executions and make persisted worker hashes insufficient
for a reliable restart distinction. The CLI now uses hostname plus a fresh
per-invocation UUID when --owner is omitted. Explicit --owner remains
compatible; the deployed fixed template must not set a stable override when
collecting restart evidence. Operations documentation records this constraint.
A targeted regression invokes two default CLI runs, captures the composed
runtime owners, and proves they differ. Ruff and 242 focused ontology
discovery/evidence/publication/topology/redaction tests pass; git diff --check
is clean. This is local evidence only. No deployment, cloud mutation, job
start/stop, definition change, commit or push occurred. Upstream Phase 13
deployed lifecycle remains unaccepted; Phase 03.7 and Phase 03.8 remain gated.

Partial-drain resume follow-up (2026-10-19):
continued Phase 13 prerequisite implementation without entering gated Phase
03.7/03.8. Reproduced two failures when resuming an already-partially-drained
epoch: full durable history started at cursor zero, while the validator
incorrectly seeded replay from the resumed snapshot's advanced cursor.
The validator now replays from the epoch origin and requires the resumed
snapshot to be an exact history prefix, including member attempts/outcomes
and cursor. It rejects truncated, malformed or rewritten prefixes instead of
discarding the earlier evidence or inventing ordering.
The real local scheduler/store/collector integration resumes successfully
after each of the first three passes, including a nonzero cursor and a pending
retry. Scoped Ruff checks and 241 discovery/evidence/publication/topology/
redaction regressions pass. The operations runbook documents prefix binding.
No deployed acceptance is inferred: the immutable rollout and fresh governed
lifecycle remain outstanding, verification stays gaps_found, and downstream
prerequisite gates remain unchanged. No cloud operation, commit or push.
Session files/prerequisite-resume-plan.md records the completed local repair.

Prerequisite implementation continuation (2026-10-19):
user directed implementation of upstream prerequisites. Phase 03.7 Plan 01
itself hard-stops on Phases 03.1, 7, 9 and 13; inspection found 03.1
verification gaps_found, no Phase 7 verification, Phase 9 summaries 10/11
missing with human_needed verification, and Phase 13 lifecycle acceptance
still stopped at coordinator_retry_rotation_unavailable. Phase 13 Plan 21
cannot start before Plan 20 lifecycle finalization passes. No downstream
execution gate was bypassed and no completion summary was manufactured.

Implemented a local Phase 13 Plan 20 retry-history repair: scheduler epoch
outcomes now durably retain ordered cursor transitions, attempts, outcomes,
worker identity and authorization/closed-denial receipts. The read-only
collector exports only hashed lineage and validated numeric/closed fields.
The lifecycle validator can resume from that ordered history, validating
epoch/snapshot identity, cursor/member order, contiguous attempts, terminal
state and worker replacement. Removed the aggregate-attempt/revision/worker
heuristic and durable_rotation_proof boolean bypass: neither establishes
that another member progressed before a deferred retry resumed.

Four targeted regressions failed before implementation. After the repair,
79 focused scheduler/store/collector/validator, publication, command-topology
and redaction tests pass; scoped Ruff checks pass. Coverage includes a real
local scheduler -> durable store -> sanitized collector -> drain validator
flow across four independent scheduler instances, tampered lineage/order
rejection, legacy epochs without invented history and deleted-member denial.
The operations runbook documents the new history and old-epoch limitation.

This is local implementation evidence, not deployed acceptance or proof of
the historical deployed failure's cause. Existing lifecycle and verification
artifacts remain FAIL/gaps_found. Next acceptance requires the governed
immutable coordinator/collector rollout and a fresh fixed-template lifecycle;
the historical epoch cannot be backfilled with inferred selections.
No deployment, Job start/stop, tenant setting, AKS, native ontology mutation,
commit or push occurred. Session files/prerequisite-retry-history-plan.md
tracks this repair; Phase 03.7 and 03.8 remain blocked.

Data-query acceptance continuation (2026-10-19 15:35 +08:00):
independent delegated SQL/TDS now confirms application_instance_count = 1
from dbo.ontology_application_entities in operational_context_graph_v2,
matching the earlier Edge native-agent result. The failed local attempt used
an incorrect database name (aiops_ontology) and omitted the already-recorded
process-scoped Homebrew OpenSSL library paths. Supplying the correct database
and DYLD_LIBRARY_PATH / DYLD_FALLBACK_LIBRARY_PATH restores the query with TLS
certificate validation enabled; no package, global environment, or cloud
configuration change was needed. SQL Endpoint MCP still returns -32601 for
the resolved SQL endpoint ID; this is separate from working direct SQL/TDS.

Native ontology MCP data querying also succeeds in two fresh initialized
sessions at 07:34Z and 07:35Z. Both ask_ontology calls use the live-advertised
request argument, return nonempty JSON-RPC results with isError=false, and
report the executed COUNT(*) SQL and application_instance_count = 1. This
supersedes the earlier unverified count and empty-response acceptance blocker,
but does not establish the cause of that historical empty response or prove a
server-side fix. Protocol 2025-06-18 initialization and initialized notification
were completed before each call.

Exact Phase 03.8 prerequisite recheck remains BLOCKED: 03.7 summaries 01-12
and verification missing; Phase 11 summary 12 and verification missing; Phase
13 summaries 21/22 missing and verification contains gaps_found / FAIL.
No Phase 03.8 runtime implementation, definition/rule change, cutover, tenant
policy change, AKS operation, commit, or push was performed.
Evidence: session files/native-sql-count-verification.json,
native-mcp-query-retry.json, native-mcp-query-confirmation.json and the updated
native-agent-acceptance.json. Read-only diagnostic acceptance is distinct from
production readiness, unattended identity support, and phase completion.

Read-only continuation (2026-10-19): migrated ontology MCP initialize and
tools/list succeed after the policy fix. list_ontology_entities(Application)
and list_ontology_rules return isError=false; the copy has zero rules.
ask_ontology now returns isError=false for a schema-grounded answer, rather
than the previous nested 403. This closes the observed MCP AI-access failure,
not data-query acceptance: an instance-count question was answered as one
Application entity TYPE with an explicit no-source-query qualification.
A disambiguated request for COUNT(*) over the bound Application table returned
HTTP 200 with an empty body. No valid JSON-RPC data result or execution evidence
was obtained through MCP; MCP instance querying remains unverified.
The Edge UI alternative subsequently completed that same aggregate. Its
expanded execution trace shows "Querying Fabric SQL data", the original bound
Lakehouse f995229d-970e-44ec-8af5-df9e25261d19 and SELECT COUNT(*) against
dbo.ontology_application_entities; the agent reports application_instance_count
= 1. This establishes observed UI data-query behavior, not an independently
cross-checked SQL result and not a fix for the empty MCP response.

The native UI completed a read-only five-item relationship-discovery assessment.
Independent getDefinition readback confirms 163 TMDL parts, no ChangeEvent
reference in entityRelationships.tmdl, and no description fields in that file.
Agent suggestions: clarify inverse host/member traversal, add grounded
descriptions, source-backed change-to-asset links, define Environment semantics,
and clarify network relationship intent. These are proposals, not changes.
Important correction to the agent's duplicate-edge hypothesis: the existing
relationship_builder.py intentionally generates both member_of and hosted_on
from resource_tag evidence (lines 326-327). Preserve these consumer contracts;
do not delete inverse edges solely on model advice.
Phase 03.8 exact prerequisite recheck remains BLOCKED: 03.7 summaries 01-12
and verification missing; Phase 11 summary 12 and verification missing; Phase
13 summaries 21/22 missing and verification gaps_found. No runtime or phase
execution files were created, and no cloud/ontology mutations were performed.
Evidence: session files/native-agent-acceptance.json and
native-agent-readonly-assessment.png; native-agent-data-query-diagnostic.png
captures the UI data-query answer.

Access repair verified (2026-10-19 08:04 +08:00 / 2026-10-19 00:04Z):
user explicitly authorized temporary Global Administrator activation and the
regional-processing fix. Playwright against the existing Edge session confirmed
Azure OpenAI cross-region processing was disabled in Fabric tenant settings.
Enabled and applied only "Data sent to Azure OpenAI can be processed outside
your capacity's geographic region, compliance boundary, or national cloud
instance" for the entire organization; reloading confirmed persistence.
Azure OpenAI Copilot was already enabled. OpenAI-subprocessor and cross-region
storage settings were left disabled.

The migrated ontology's native agent now initializes (HTTP 202; messages HTTP
200) and answers a bounded read-only question about Application with its 17
existing relationships. After Global Administrator deactivation, another
read-only question succeeded and identified Application -> Environment through
deployed_in and dbo.ontology_rel_deployed_in_application_environment.
This supersedes the UI 403 blocker and the unverified regional-policy diagnosis
below. Native MCP ask_ontology has not yet been retested after the policy fix.
PIM initially rejected early deactivation because its minimum active duration
is five minutes; retried successfully after that interval. Active assignments
then showed only the pre-existing Global Reader role.
No ontology definitions, rules, publisher, downstream clients, capacity placement
or AKS resources were changed. Phase prerequisite and exposure gates remain
unchanged. Evidence: session files/native-cross-region-policy-applied.png,
native-agent-policy-fix-response.png, native-agent-after-role-deactivation.png,
native-access-role-deactivated.png and native-access-followup.json.

Retest after "fabric started" (2026-10-18 23:28Z): capacity aiopsdevcap7h0ih3
is Active (API). `ask_ontology` on the copy over MCP and the native agent UI
both still return 403 (UI RootActivityId 8be9e651-7bc9-4a1c-86db-206d2e6f7423).
Schema listing works. The Paused/Inactive blocker below is superseded; the 403
is not caused by capacity state. Remaining action: Fabric tenant admin to
inspect Copilot/Azure OpenAI cross-region settings and correlate RootActivityIds
(also fc9f6929-cc9d-41a8-acc9-df6ead9bb393, 512a9d95-6f7d-4cfe-a6e0-e7d682dd7291).
No settings changed.

Access-fix follow-up (2026-10-18 22:42Z): modern OneLake catalog > Govern >
Capacities > aiopsdevcap7h0ih3 > Settings exposes Delegated tenant settings.
This supersedes the earlier assumption that capacity-only admin access offered
no useful policy inspection. The signed-in operator is a capacity admin.
The effective Copilot/AI setting reads "Enabled for all users in capacity";
basic Copilot enablement is not an identified missing grant. Regional OpenAI
processing is not exposed among the delegated settings (search gives no result);
its tenant-level value remains unverified. No setting was changed.

The same follow-up finds the shared capacity Paused in the portal and Inactive
through the Fabric Capacities API. This is a new availability blocker, not
proof of the cause of the earlier 403 while capacity was Active. No resume,
role elevation, tenant-policy update, original ontology change or production
cutover was performed. A tenant administrator policy inspection and coordinated
capacity availability are still needed for live agent acceptance. See session
files/native-access-followup.json and native-access-capacity-policy.png.

User-directed migration at 16:27Z supersedes the earlier no-copy decision:
created Operational_Context_Ontology_v2_NewExperience, item
bb479201-8ab1-4fde-ab6c-9f9a16477115, through Fabric's Create copy UI.
Items API and getDefinition confirm persistence. All 42 entity names,
72 relationship names and 114 source tables match the original; every migrated
table still references the original operational_context_graph_v2 Lakehouse.
The copy uses 163 TMDL parts rather than the original 230 JSON parts.
Do not retarget the legacy publisher without explicit format compatibility work.
The original remains available and no updateDefinition was sent to it.

New-experience native agent also fails conversation initialization with HTTP
403 Forbidden (v4 endpoint, 2026-10-18T16:29:28.69133Z, RootActivityId
512a9d95-6f7d-4cfe-a6e0-e7d682dd7291). Migration did not resolve agent access;
no successful answer or Act operation is claimed. No downstream cutover,
publisher retargeting or tenant setting changes occurred. Native agent root
cause remains unproven. Migration UI states rules/version history stay with
the original and downstream agents/clients need separate reconnection.
See session files/native-ontology-copy-receipt.json and
native-ontology-copy-agent.png.

Follow-up read-only diagnosis: Fabric capacity listing confirms Active F4
in Australia East. Current official Ontology Agent Regions documentation
requires a Fabric admin to enable cross-region Azure OpenAI processing for
capacities outside US/EU. The tenant setting value remains unverified:
GET /v1/admin/tenantsettings returned 403 InsufficientScopes (request
9544c6b1-0b4a-48c9-b29f-c16728b5ecff). This is a concrete prerequisite to
check, not proof that this setting caused the conversation failure.
No regional-processing setting was changed or consent inferred.

Browser alternative also checked with the explicitly authorized tenant
account: Admin portal exposes capacity settings but no Tenant settings.
No alternate signed-in account was used and no permission elevation attempted.
Temporary admin tab closed; the new ontology copy remains open in Edge.

Alternative-path verification on the migrated copy: native MCP initialize
and tools/list succeed. New tools are ask_ontology, list_ontology_rules and
list_ontology_entities (not the legacy search_ontology surface).
list_ontology_entities succeeds with all 42 entities. A bounded Application
aggregate through ask_ontology returns HTTP 200 but isError=true with nested
403 Forbidden. Both native UI and MCP AI paths are access-blocked; successful
schema discovery must not be reported as working AI querying.

Superseding browser result at 16:23Z: user requested Playwright Edge, and an
existing authenticated Edge automation session successfully opened the actual
ontology (no new browser login needed there). Native agent panel initialization
reproducibly returns HTTP 403 on ontology/conversations, displaying "Something
went wrong. Please try again." RootActivityId
fc9f6929-cc9d-41a8-acc9-df6ead9bb393. No agent answer or authoring succeeded.
The UI additionally warns that the current ontology experience retires
January 31, 2027 and offers Create copy in the new experience. Copy was not
clicked; no migration, definition changes or Act-mode operations occurred.
Do not claim a specific tenant-policy/root-cause fix from the generic 403.
Session files/native-ontology-edge-receipt.json and
native-ontology-edge-test.png retain sanitized evidence.

User selected native-first adoption where supported. Delegated native MCP
initialization and tool discovery succeeded against the existing published
ontology; list_ontology_entity_types returned all 42 entity types. Three
search_ontology aggregate attempts across Application and Resource returned
HTTP 200 with isError=true and "Failed to translate NL query to ontology query."
Query success and native-agent adoption are not established.

The browser canvas was closed; an independent browser check also reached
Fabric sign-in, not an authenticated ontology page. Azure CLI delegated login
does not authenticate that browser. No tokens were copied into the browser.
Official preview guidance currently excludes SPN MCP access; do not infer
managed-identity support or fabricate a delegation path.

Phase 03.8 prerequisite checks remain non-passing: 03.7 summaries 01-12 and
verification missing, Phase 11 summary 12 and verification missing, Phase 13
summaries 21/22 missing and verification non-passing. No native runtime files,
feature flags, tenant settings or published definitions were changed.
Sanitized receipt and resume details are in session files
native-ontology-adoption-receipt.json and native-ontology-agent-handoff.md.

## Current Status

**Active Phase:** Phase 03.1 (Exposure Reliability and Scale)
**Wave:** Next eligible plan<br>
**Current Plan:** Proactive CVE/KB hydration release accepted; independent deferred evidence remains
**Status:** Live release complete — CVE/KB details read durable metadata without request-time provider calls, the bounded prefetch Job runs every ten minutes, and the redesigned detail pages are deployed. A paused Fabric F4 capacity caused transient OneLake/SQL unavailability; it is Active again, Lakehouse resolution now uses the supported generic Items API, and both the five-minute Patch publisher and ten-minute prefetch completed successfully after recovery. Exact Defender digest-to-workload traversal, the qualified benchmark, canary/rollback evidence, and unavailable human approval remain neutral downstream evidence gates. There is no active Phase 4.

## Read-only prerequisite recheck (2026-10-18)

### Current execution rules (2026-11-02)

Work one Phase 03.1 task at a time: reproduce, fix if needed, verify, then
advance. Workload-lineage diagnostics have completed for the existing validation
AKS. Serving credential-resolution and ARG checks have also completed; the
earlier credential denial was local diagnostic identity mismatch, not a
reproduced serving failure. Do not expand each check into whole-phase
commissioning.

Use existing tools and deployment identities. Azure authentication and private
Key Vault metadata access are verified; investigate access again only after
an actual denial. Separate Azure SQL bootstrap is superseded by Fabric
SQLDatabase, and native x86-64 engine qualification is complete.

At 22:10+08 on 2026-11-02 the user explicitly requested removal of the custom
signature and trust mechanism, superseding the earlier setup-only simplification.
The source migration is integrated in this checkout: live custom issuer,
three-approver, collector signatures and signed revocation envelopes are replaced
by the separate authenticated SQL publication-authority boundary and exact
server-owned policy. Target isolation, real evidence checks, kill controls,
SQL revocation, CAS/fencing and rollback remain. Caller JSON is not authentication.
Old trust settings give an explicit migration error without Key Vault access.
Workers, file-only and reader-only/default CLI entrypoints cannot authorize live
maintenance; they remain disabled without actual authority composition. Legacy
signature fixtures are offline-only. On 2026-11-02 the reviewed 13-path
candidate, based on the exact active discovery source, was deployed by digest
only to the existing manual `aiops-dev-ontology-discovery` job. The publisher,
API, web app, Terraform, SQL schema, roles, secrets and maintenance activation
were not changed; the job's command, args, identity, trigger, environment,
retry and timeout remain unchanged, and the job was not run. Its rollback
digest and complete validation/deployment receipt are in
`.azure/deployment-plan.md`. The SQL authority composition remains absent, so
live maintenance remains disabled. The candidate regression suite passed 430
tests with no skips and changed-Python Ruff passed. No signer discovery, key
provisioning or broader grants are needed. This work does not block unrelated
implementation.

Continue on execution results, without scheduled prompts, repeated approval
handoffs, or polling-only progress messages. Serialize authorized cloud and
Terraform state changes; the former Unified Deployment session was removed.
No schedule changes, public-network opening, or production promotion are
implied. Earlier dated observations below are historical.

### Current workload verification (2026-11-02)

The existing validation AKS was resumed once and read back Running/Succeeded.
Its system pool remains one Standard_D2s_v5 node with autoscaling disabled;
OMS settings and API access restrictions were preserved. Normal running costs
have resumed. ARM status is not independently verified Kubernetes Ready.

Fresh operator diagnostics recovered exact-target pod and container telemetry.
The existing acquisition/normalization path observed 272 pod samples and 272
container samples, linked by exact ContainerID across 34 distinct runtime
containers, with 21 valid immutable digest candidates. A bounded,
candidate-scoped Defender query returned no matches. Application association
was not supplied by the inventory or existing connection metadata. Thus
Defender-to-deployment and application edges remain unproven; no publication
generation or source-run binding is claimed. No source defect was reproduced.

The current scoped Gold aggregate returned 31 groups across 21 generations.
The largest generation has 5,233 rows; the largest mixed server/container
generation has 4,489. No single mixed generation meets 100,000 rows, so no
qualified scale benchmark was run and generations were not combined.

Receipts are retained in the deployment session as
`phase031-aks-resume-terminal.json`, `phase031-exact-lineage-result.json`,
and `phase031-gold-scale-terminal-20261102.json`. The diagnostics used operator
credentials and do not prove application service-principal access.

Separate authenticated serving checks on the existing `demo` validation
endpoint passed SPN authentication and ARG read (`Resources | project id |
limit 1`). The earlier local Key Vault denial was from the operator CLI
identity, not the serving API managed identity. No additional grant or source
change was needed. Receipts `phase031-credential-parity-result.json` and
`phase031-serving-arg-read-result.json` are retained in the deployment session.
The existing validator has no Log Analytics read check; serving ARG success
does not qualify application Log Analytics access. Explicit selected checks
did not persist connection-health updates.

Native ontology publication is verified separately; it does not close the
Phase 03.1 exact-workload or qualified-scale gates. Fresh bounded checks found
no AKS or Arc-connected Kubernetes cluster in the inspected subscription.
All three supported Container Insights tables exist in the operations
workspace but returned zero rows over both 15-minute and 24-hour windows.
An aggregate ARG check using the workload normalizer's supported digest fields
found 276 assessments, zero supported exact digests, and no subassessments.

Local SQL diagnostics are now unblocked: the actual Lakehouse SQL endpoint,
Entra token, Driver 18, required Gold schema, and bound-query readiness checks
all pass after supplying the installed Homebrew OpenSSL path directly to the
diagnostic interpreter. This is delegated local evidence, not application
managed-identity or qualified benchmark evidence. A tenant/subscription-bound
Gold aggregate returned 185 container-image rows in one generation and no
server rows; no 100k benchmark qualification is claimed.

The existing matcher/validator/benchmark contract suites passed (78 tests).
No source refresh, inventory replay, pointer transition, cloud configuration,
grant, workload deployment, or native publication was performed. The historical
release evidence and failed phase verification remain unchanged. Next requires
an approved supported monitored workload with matching Defender evidence and
a separately governed mixed server/container 100k qualification environment;
autonomous guidance is not a waiver of those prerequisites.

The user explicitly confirmed on 2026-10-18 that AKS is a commonly used service
in the platform. AKS/container acceptance remains required scope, not a
candidate for removal to unblock downstream work. An existing authorized
monitored cluster may supply the evidence; this scope decision does not itself
authorize new cluster provisioning or workload deployment.

The user subsequently explicitly requested a simple one-node AKS. Isolated
deployment `aiops-aks-validation-20261018` Succeeded in
`aiops-dev-aks-validation-rg`; `aiops-dev-validation-aks` has one fixed D2s_v5
node, Kubernetes 1.36.4, Free tier. Azure platform metrics show that single
node Ready at 15:26Z/15:28Z. Container Insights MSI addon, dedicated DCR and
association target existing `aiops-dev-law`; initial scoped queries returned
zero rows during startup. A subsequent read-only check at 15:37Z supersedes
that startup observation: exact cluster-scoped queries returned 108 fresh
KubePodInventory rows and 148 ContainerInventory rows. The platform's unchanged
fixed projections all succeeded; 148 container rows carry supported immutable
ImageID digests, while ContainerImageInventory was healthy-empty. Basic live
inventory acquisition is now established; exact Defender matching and full
application traversal acceptance remain pending. Direct
Kubernetes node listing was Forbidden; no privilege escalation or API/local
account relaxation occurred. No explicit role assignment, existing-app/Fabric change,
inventory replay or publisher execution occurred. The earlier no-cluster
observation is now historical, not a current blocker. Existing source/Defender
and generation-bound SQL gates are not cleared by infrastructure creation.
Source/runbook: `infra/aks-validation/`. Deployment workflow state is isolated
in this session's files, not the shared release lane's `.azure` state.

Fresh read-only gate assessment at 2026-10-18T15:42:39Z supersedes the earlier
zero-Defender-digest observation: the complete bounded ARG population had
286 assessments, including 188 rows accepted by the current supported digest
normalizer. Current fixed Container Insights projections returned 328 container
and 324 pod rows. In-memory exact comparison found zero equal Defender/
monitored-image digest pairs and zero provider-time-qualified pairs.
No generation was minted, no source rows persisted, and no gate passed.
Having digest-bearing findings and digest-bearing workloads independently is
not evidence of their intersection. Sanitized aggregate receipt:
session `files/aks-defender-prerequisite-check.json`.
Read-only ownership follow-up explains the absent intersection: all 188
digest-bearing Defender rows reference the existing AIOps ACR, while all 328
observed container rows reference Microsoft Container Registry system images.
The new cluster has no representative application workload. Do not deploy
the API/publisher images without evaluating their startup side effects, secrets
and least-privilege requirements; provisioning permission is not approval to
run those applications or intentionally vulnerable images.
Further execution check: the current identity's inherited Azure role is
Contributor; direct Kubernetes reads remain Forbidden. No dedicated Exposure
benchmark Job exists among inspected ACA Jobs. The digest-bearing ACR
assessments are Unhealthy recommendations; selecting one only to manufacture
a vulnerability match is not an acceptable validation shortcut.
The retained historical live-evidence validator still exits 2 with 13 missing
evidence codes; that result is not a fresh claim that every live capability
fails. Plan 03.1-27's source precondition still prevents refresh/publication/
rollout. Current assessment receipt: session
`files/exposure-gate-unblocking-status.json`; gate-unblocking task is blocked,
not complete.
User-directed authorization repair attempted after "fix it": Graph confirms
the executing object is a ServicePrincipal, not a User. Namespace-scoped AKS
RBAC Writer creation with the confirmed principal type returned
AuthorizationFailed for Microsoft.Authorization/roleAssignments/write.
No assignment was created. An authorized RBAC administrator can run the bounded
session `files/grant-aks-validation-access.sh`; it grants workload Writer only
in the existing default namespace, not cluster administration or node access.
It does not fix restricted API networking, ACR pull permissions, source
matching, or release qualification. Those must be evaluated separately.
Superseding authorization outcome: after user interactive login to the target
tenant/subscription, the previously requested grant succeeded. Azure readback
confirms Azure Kubernetes Service RBAC Writer for SPN object
0ac8c43c-9b67-485e-b189-f001600bc3bc at the validation cluster's
namespaces/default scope only. No cluster-admin or subscription-level grant
was added. Prior role-assignment-write blocker is resolved; SPN Kubernetes
data-plane propagation has not yet been tested. Current CLI remains the
user-authenticated account; no SPN credential was extracted or reconstructed.
Exact digest/source-generation, scale benchmark and rollout gates remain open.
At 16:02Z, the user-authenticated ARM Run Command reached Kubernetes but
default-namespace deployment reads/creation authorization remained Forbidden:
the successful grant is for the SPN, not the newly signed-in user. No kubelet
pull role exists on the inspected AIOps registry. The current production API
digest has ten Defender rows, all provider-observed at
2026-10-18T12:05:18.8154888Z, outside the unchanged 900-second match window.
Thus deploying that image now would not independently satisfy exact traversal.
A health-only replica and additional tightly scoped grants were proposed in
isolated session `files/aks-workload-workspace/.azure/deployment-plan.md`;
the approval prompt returned user-unavailable guidance, not affirmative
approval. No such grants or workload were executed. No production API startup,
secrets, Fabric publication, matcher relaxation or assessment-time rewrite.
Superseding scoped execution after user clarified no repeated approval was
needed: operator User eb4662f2-c003-42e1-ac80-3cee6e64c198 received AKS
RBAC Writer at namespaces/default; kubelet SPN
f1e6d3f7-23c6-46a0-a3fd-993ea33c7412 received AcrPull on the AIOps ACR.
Both role creation calls succeeded; no broader role was granted.
An isolated digest-pinned, non-root health-only Deployment and deny-all
NetworkPolicy were prepared with no API startup, secrets, public service or
Fabric calls. Before any apply, server-side dry-run failed because the cluster
unexpectedly entered Stopping (power Stopped). This workflow did not stop it.
No workload apply was executed, validation is blocked and no gate passed.
Do not automatically counteract the unattributed concurrent stop; clarification
returned user-unavailable guidance. Session
files/aks-workload-workspace/.azure/deployment-plan.md preserves the resume
point. Approval uncertainty is no longer the blocker; stopped cluster and
provider-time-qualified evidence are.

## Completed Plans (This Session)

Independent offline-health enhancement completed after user redirected away
from blocked AKS work: latest per-scope publication status now evaluates all
tied latest rows deterministically, preserves failure precedence, discards
superseded historical conflicts, canonicalizes scope values and never reports
an arbitrary count from conflicting evidence. Duplicate rows count once per
scope; ambiguous totals are null unless explicitly supplied as observed totals,
which do not clear conflict reasons. Updated operator documentation and added
nine regressions. Eighty focused Python tests and 708 web tests passed; Ruff,
web lint, Python compilation and whitespace checks passed. This enhancement
performs no live writes and does not close the deferred acceptance gates.
Session plan: files/publication-health-enhancement-plan.md.

Ontology/semantic consistency enhancement completed: offline publication health
accepts optional expected_ontology_generation (version:generation-id) through
the Python API and saved CLI snapshot. Exactly one matching
aiops.ontologyGeneration model annotation is required when requested.
Missing, duplicate or mismatched annotations block the report with sanitized
reason codes; generation values are not echoed. Existing snapshots remain
compatible with an explicit not-checked binding status. A matched snapshot
does not certify live/native state, source runs or release acceptance.
Documentation updated; 98 focused Python tests, Ruff, whitespace checks,
web lint and 708 web tests passed. No cloud changes or publication occurred.
Session plan: files/ontology-semantic-generation-plan.md.

- **13-19** COMPLETE — Exact production API/coordinator/publisher roots, fixed coordinator-UAI fixture Jobs, isolated Fabric capabilities, immutable integrated images, zero-destroy apply, and sanitized live template/RBAC proof
- **13-18** COMPLETE — Four-root read-only API, immutable run/rollback/maintenance intake, distinct maintenance RBAC, and reconstructed API/coordinator/publisher topology
- **13-16** COMPLETE — OneLake-backed production coordinator with reauthorized command intake, fair restart-safe eligible epochs, durable reconciliation parity, hard-shadow Foundry curation, and publisher dispatch
- **13-15** COMPLETE — Exact alert coverage and credentialed shadow validation with durable sanitized evidence, zero authoritative model edges, deterministic rollback, and every pair BLOCKED/PENDING
- **13-14** COMPLETE — Proxy-locked Promptfoo/Phoenix evaluation, durable BLOCKED/PENDING snapshots, and loopback-only sanitized lifecycle trace inspection
- **13-13** COMPLETE — Scoped `/connections` ontology automation workspace with independent durable lifecycle sections, server-owned eligibility/concurrency, and fail-closed EvaluationSnapshot freshness
- **13-12** COMPLETE — Scope-first durable lifecycle, proposal, generation/publication, rollback, and EvaluationSnapshot APIs with server-owned eligibility and no API publisher authority
- **13-10** COMPLETE — Manual and scheduled durable runs share one identity-bound publisher path, with restart-safe Sync/health compatibility and no API-owned authoritative writer
- **13-09** COMPLETE — Service-enforced ETag CAS, immutable audited deterministic generations, hard shadow exclusion, five-family consumer cutover, stale-writer fencing, and rollback
- **13-08** COMPLETE — Approved pointer cutover and publisher RBAC from executed evidence; retained the proposal-only prompt-agent runtime
- **13-07** COMPLETE — Scheduled finite ontology Job, proposal-only Foundry curator, isolated Fabric state/canary workspaces, and live publisher separation evidence
- **13-06** COMPLETE — Generation resolver and five-family consumer cutover compatibility with old/new/rollback contract coverage
- **13-05** COMPLETE — Durable proposal lifecycle and hard shadow admission that excludes all model edges from authoritative candidates
- **13-04** COMPLETE — Bounded proposal-only curator and exactly four scoped read-only ontology evidence tools
- **13-02** COMPLETE — Durable run identity, CAS claims, renewable leases/fences, bounded lifecycle controls, enqueue-only Manual Sync, and finite run-once CLI
- **13-03** COMPLETE — Five-way incremental discovery, exact 50/200/40 evidence bounds, and restart-durable pending edges and batches
- **13-11** COMPLETE — Content-addressed immutable EvaluationSnapshots, CAS latest pointer, and fail-closed freshness reconstruction
- **13-01** COMPLETE — Independent Phase 10/12 evidence preflight, non-authoritative shadow/fenced-pointer tracer, and 35-scenario synthetic Wave 0 corpus
- **12-01..12-11** COMPLETE — Scope-safe topology projection, private-link/Fabric/Foundry semantics, bounded summary/detail contracts, policy refresh, truthful provenance, accessible graph/drawer/export UX, downstream compatibility, representative scale gates, and final review remediation
- **03.1-01** COMPLETE — Wave 0 deterministic Exposure fixture, explicit backend/web pending gates, 100k correctness harness, and exhaustive fail-closed Fabric SQL readiness probe
- **03.1-21** COMPLETE — Approved ontology v2 contract and production scope-first tracer through typed ontology, review-only container remediation, and Copilot parity
- **03.1-04** COMPLETE — Pinned pyodbc/ODBC Driver 18 runtime, fail-closed Fabric SQL readiness, and managed dual-key cursor rotation
- **03.1-05** COMPLETE — Frozen paged ARG outcomes, rowless sanitized failures, and shared live/persisted AUM normalization with distinct Defender provenance
- **03.1-06** COMPLETE — Fixed bounded Container Insights acquisition, exact digest/time workload deployment evidence, and versioned connection/workspace/family LKG checkpoints
- **03.1-07** COMPLETE — Atomic source-family LKG activation, isolated multi-connection completeness, and exact typed freshness thresholds
- **03.1-08** COMPLETE — Versioned immutable observations, deterministic family-safe replay, generation-qualified current state, and provider-time-only resumable backfill
- **03.1-09** COMPLETE — Generation-pinned temporal compatibility findings, provider-only nullable SLA semantics, and projection-owned runtime state with legacy rollback
- **03.1-10** COMPLETE — Versioned registry/logical-image/digest/CVE evidence, exact workload impact, honest unknown coverage, and fail-closed container target typing
- **03.1-23** COMPLETE — Durable per-item MSRC/NVD/EPSS/KEV refresh, bounded scheduled/manual trigger, and provider-call-free API reads
- **03.1-12** COMPLETE — Scoped generation-pinned Gold facts/facets/summaries/evidence, exact pre-activation reconciliation, and retained-pointer rollback
- **03.1-13** COMPLETE — Scope-first Fabric SQL queries, managed signed cursors, authenticated Exposure APIs, and the duplicate-free 100k gate
- **03.1-14** COMPLETE — Unified authenticated Exposure consumers, handoff-only container policy, and evidence-bound immutable audit
- **03.1-15** COMPLETE — Scope-safe canonical Exposure query state, typed cursor APIs, same-query LKG retention, abort/race protection, and accessible independent source states
- **03.1-16** COMPLETE — Independently recoverable Defender sections, exact allowlisted portal handoffs, weighted secure score, truthful asset labels, and review-only container governance
- **03.1-22** COMPLETE — Native Exposure navigation, lean Overview composition, six independent source states, conservative completeness, and unknown-safe metrics
- **03.1-18** COMPLETE — Low-cardinality Exposure telemetry, one-cycle Azure Monitor alerts, and generation-bound semantic shadow reconciliation
- **03.1-24** COMPLETE — Conservative shared evidence primitives, opaque cursor pagination, and governed Fluent UI risk-exception feedback
- **03.1-25** COMPLETE — Independent CVE/KB detail states, canonical origin/query/row/scroll continuity, and governed risk-exception feedback
- **03.6-01** COMPLETE — `execution.failure_details` authoritative on every terminal-failure transition (both `verification_timed_out` branches, `submission_unconfirmed`), plus an exhaustive regression test
- **03.6-02** COMPLETE — `plan_workflow` gains `blockers[]`/`degradation[]` arrays and an honest `verify` step status; `live_operations.py`'s two hardcoded `"current"` freshness literals replaced with real `classify_freshness()` computation
- **03.6-03** COMPLETE — Fail-safe `selectedPatchIds: string[] | null` patch-selection model (fixes CR-07 deselect-all-then-widens-to-all bug) and bounded/backoff client polling (`usePollingBackoff`, capped at 40 requests or 600000ms) with independently-testable ceilings
- **03.6-04** COMPLETE — `WorkflowBlockers`/`WorkflowDegradation` components render the full locked blocker vocabulary (with safe fallback + one-time telemetry for unrecognized codes) and degradation panel; Verify-step failure sentences read `execution.failure_details` through the locked pre-/post-submission templates with closed empty-value fallbacks
- **03.6-05** COMPLETE — `RecoveryControls` (Cancel/Retry/Supersede, each independently gated by its own server boolean), `ReconciliationSummary`, and Lineage rendering wired into `ExecutionAudit`; always-visible remaining/submitted attempts, verification deadline, and next-check facts
- **03.6-06** COMPLETE — Playwright 1.58.2 E2E infrastructure (`playwright.config.ts`, `web/e2e/remediation-workflow-safety.spec.ts`, 4 passing real-Chromium tests against a mocked backend) and the three UI-SPEC-required Manual QA backstop items genuinely performed and recorded (`03.6-MANUAL-QA.md` + evidence screenshots/ARIA snapshots)
- **03.5-01** COMPLETE — Shared evidence-sensitive `action_version_for()` helper, `ApprovalEngine.policy_version`, and durable decision-store `approver_roles`/`self_approved`/`self_approval_policy_id` facts with safe legacy defaults
- **03.5-02** COMPLETE — Distinct `approve` RBAC action/role/dependency, deliberately excluded from `operate` and vice versa
- **03.5-03** COMPLETE — Shared `requirement_satisfaction()`/`latest_decision_status()` evaluation engine (single staleness predicate) used by both the execution gate and read routes
- **03.5-04** COMPLETE — Live patch/Defender planners emit `action_version_for()`-derived versions and `ApprovalEngine.requirements()`-shaped `approval_requirements`
- **03.5-05** COMPLETE — `_check_approval_gate` enforces per-role requirement satisfaction and cross-family self-approval SoD for both patch and Defender configuration, with `PatchingService`'s own check preserved as defense in depth
- **03.5-06** COMPLETE — `record_remediation_decision` requires `approve`; `plan_workflow`/`plan_approvals` project the shared satisfaction/staleness functions plus RBAC-derived `can_approve`/`can_operate`
- **03.5-07** COMPLETE — Web Approve/Run/Verify steps render requirement satisfaction, demo self-approval disclosure, approve/operate gating, and stale-approval state
- **03.4-01** COMPLETE — Durable verification scheduling/deadline fields on the execution store, plus deep nested Azure patch-result parsing in the verifier
- **03.4-02** COMPLETE — Deadline-enforced poll_verification, selected-KB evidence reconciliation, and submission-ambiguous reconciliation, safe under concurrent callers
- **03.4-03** COMPLETE — Bounded background verification coordinator wired into API startup/shutdown, backed by the live vulnerability evidence path, with restart-recovery and browser-independence tests
- **03.3-01** COMPLETE — Provider failure classification (provider_submitted/failure_class) at the Azure patch and Defender-configuration adapter boundary
- **03.3-02** COMPLETE — Submitted-attempt counting: only proven provider submissions consume the retry budget, with conservative legacy-compatible defaults
- **03.3-03** COMPLETE — Audited POST supersede endpoint with bidirectional lineage and API/web contract projections
- **03.2-01** COMPLETE — Stable plan identity end-to-end with scope-attribute-authorized execution reads, fail-closed repository guards, and orphaned-execution diagnostics
- **03.2-02** COMPLETE — One planner/repository view per request via TTL-cached hybrid_remediation resolution
- **10-09** COMPLETE — Gold/Silver restoration, staged rollout, and disposition classification
- **10-10** COMPLETE — Direct Lake semantic model manager
- **10-11** COMPLETE — Gold-grounding Data Agent client, contract, and guardrails
- **10-12** COMPLETE — Gold-grounding specialist wiring and evaluation dataset
- **10-13** COMPLETE — Fabric medallion health and capabilities API
- **10-14** COMPLETE — Web "Fabric medallion" tab on `/connections`
- **10-15** COMPLETE — Live rollout validation and evaluation baseline

## Work Completed This Session

- Recovered the live API after the Fabric F4 capacity was found paused. Resumed the existing capacity in place, merged PR #125 (`eb7c5041f`) to resolve configured Lakehouses through Fabric's generic Items API, and deployed exact-main API revision `aiops-dev-api--fabricitemseb7c5041` on digest `sha256:45543953746a4108df61a61a43c0562de87de8546decc9db30341862e407ffd6`. Public `/health` and `/ready` returned 200, all ten Jobs were aligned to the recovered digest, and the first restored Patch and prefetch schedules both completed successfully.

- Completed the proactive CVE/KB hydration and detail-page release. PRs #119, #120, #121, #122, and #123 are merged through `f5ba50724`; API revision `aiops-dev-api--prefetchroot28d18612` and web revision `aiops-dev-web--detailf5ba5072` are Healthy at 100% traffic. All ten API-backed Jobs use digest `sha256:a825b2c055e798c3323e2d73b690e6880926727aa3d0bef679ac1cb933cbd852`; the prefetch Job reads the Gold pointer, cache, and checkpoint documents from distinct paths under authoritative `AIOPS_HOME`, runs every ten minutes, and completed both manual and scheduled 100-item batches with zero failures. Authenticated CVE and KB GETs returned durable NVD/EPSS/KEV/MSRC evidence without request-time provider calls; KB5123099 exposed 126 associated CVEs with truthful partial/degraded per-source state while bounded batches continue.

- Completed the live Phase 03.6 remediation E2E against Hybrid Compute `vm1`:
  equivalent plans approved without false staleness, the disconnected first
  attempt failed truthfully, the connected retry completed in Azure Update
  Manager with one patch installed and zero failed/pending patches, and the
  deployed API now projects successful retry state without leaking the earlier
  failure. Release `remediation-final-20260905-0035` is healthy on all four
  Container Apps; Terraform applied four in-place image updates with no
  additions or destructions.

- Closed Phase 03 deep-review Recommendation 5 (CR-07, WR-01–04, WR-11) — the final Phase 03 remediation-hardening recommendation. All six Phase 03.6 plans executed: (1) `execution.failure_details` made authoritative on every terminal-failure transition in `execution_service.py` (both `verification_timed_out` branches in `poll_verification`, plus `reconcile_ambiguous_submission`'s `submission_unconfirmed` branch), closing the last gap the Verify-step honesty sentences depend on, with a new exhaustive parametrized regression test (`tests/test_remediation_failure_details_authoritative.py`). (2) `plan_workflow` (`src/api/routers/remediation.py`) gained server-computed `blockers[]` (via `_collect_blockers`/`BLOCKER_STEP_BY_CODE`, synthesizing the `workflow.preview_error` row per the locked synthesis rule, excluding `already_succeeded`) and `degradation[]` (via `_collect_degradation`, reading `business_decision.source_family_status` and, defensively, `context.provider_runtime.health(refresh=False)`) arrays, plus an honest `verify` step status computed from `execution.status`/`evidence_reconciliation.status`/`remaining_attempts` (never `"complete"` for a failed/cancelled/unreconciled-succeeded/exhausted execution); `src/semantic/live_operations.py`'s two hardcoded `"freshness": "current"` literals replaced with real `classify_freshness()` computation. (3) The web patch-selection state model was retyped `string[] | null` (fixing CR-07's deselect-all-then-silently-reselects-all bug) with a locked refusal/mode-line/evidence-refresh-reconciliation interaction, and the unbounded 1500ms polling loop replaced with a bounded, deterministic backoff hook (`usePollingBackoff` in a new `web/src/app/remediation/polling.ts`) capped at 40 requests or 600000ms elapsed, both ceilings independently provable via an injectable clock. (4) New `WorkflowBlockers`/`WorkflowDegradation` components (backed by a new `web/src/app/remediation/blockers.ts` holding the locked Blocker Vocabulary table and `blockerCopy()` resolver, extracted there because a Next.js page route file cannot export arbitrary named exports) render every blocker/degradation row with safe fallback copy and one-time telemetry for unrecognized codes; the Verify step's failure sentence now reads `execution.failure_details` through the locked pre-/post-submission templates with closed empty-value fallbacks (never dangling punctuation). (5) `RecoveryControls` (Cancel/Retry/Supersede, each independently rendered from its own server boolean, never shown-disabled), `ReconciliationSummary`, and Lineage rendering wired into `ExecutionAudit`, plus always-visible remaining/submitted-attempts, verification-deadline, and next-check facts; a race-refused Supersede reuses the same shared `blockerCopy` vocabulary lookup. (6) Playwright 1.58.2 (Microsoft's official package, matching the version already trusted-installed in this environment) added as a `web` devDependency with `playwright.config.ts` and `web/e2e/remediation-workflow-safety.spec.ts` (4 tests, real Chromium, fully mocked backend via `page.route()`); the three UI-SPEC-required Manual QA backstop items (KB-list overflow, 375px responsive layout, screen-reader reading order) were genuinely performed via automated browser capture and recorded in a new `03.6-MANUAL-QA.md` with screenshot/ARIA-snapshot evidence — one honest caveat recorded: a pre-existing, out-of-phase-scope Fluent UI dev-mode banner doesn't wrap at 375px, but the Phase 03.6 blocker/degradation/recovery-control elements themselves do stack correctly (isolated element-width measurements confirm this). 6 plans, ~20 files touched across backend/frontend (4 new: `blockers.ts`, `polling.ts`, `playwright.config.ts`, `test_remediation_failure_details_authoritative.py`, plus the new `web/e2e/` directory and `03.6-MANUAL-QA.md`); full Python suite (~2500+ tests) passed cleanly; full web suite (34 files, 235 tests) passed cleanly; 4/4 Playwright E2E tests passed against real Chromium; `ruff check`, `tsc --noEmit`, and `eslint` all clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 4 (CR-04, CR-05): one evidence-sensitive approval policy now governs both patch and Defender configuration action families end-to-end. A single `action_version_for()` helper (`src/intelligence/remediation/action_version.py`) replaces three previously-divergent inline hash formulas (Fabric/catalog generator, live patch planner, live Defender-configuration planner) with one deterministic, wall-clock-blind, evidence-content-sensitive digest. `ApprovalEngine.policy_version` and `RemediationDecisionStore` schema 1.1.0 add durable `approver_roles`/`approval_policy_version` (written by `append()`) and `self_approved`/`self_approval_policy_id` (written only by the new CAS-guarded `record_self_approval()`), with safe legacy defaults for pre-existing decisions. A new `src/api/rbac.py` `approve` action/`ROLE_APPROVER` is deliberately excluded from `operate` and vice versa, closing the "approving and executing are the same permission" gap. `src/intelligence/remediation/approval_gate.py` provides one shared, pure `requirement_satisfaction()`/`latest_decision_status()` pair (single internal staleness predicate) so a two-role plan can never execute on one wrong-role decision, and the execution gate and read-side workflow route can never disagree about staleness. `RemediationExecutionService._check_approval_gate` now evaluates per-role `approval_requirements` satisfaction and enforces requester-vs-approver self-approval for BOTH families identically (previously Defender configuration had zero SoD protection at all) — `PatchingService`'s own pre-existing self-approval check remains as a working defense-in-depth backstop, sharing the same `is_self_approval()` definition. `record_remediation_decision` now requires `approve` (not `operate`) and records server-derived `approver_roles`/`approval_policy_version`; `plan_workflow`/`plan_approvals` project the shared satisfaction/staleness functions plus RBAC-derived `can_approve`/`can_operate` fields, closing a real pre-existing bug where the read-side staleness definition (snapshot-hash-only) never checked `action_version` at all. The web `/remediation` Approve/Run/Verify steps render per-row satisfied/unmet requirement badges, the locked demo self-approval disclosure (policy banner + audit badge), independent approve/operate disabled-reason text, and the five-status stale-approval line — replacing the prior raw JSON-dump paragraph. 7 plans, ~35 files touched (11 new: `action_version.py`, `approval_gate.py`, plus 9 new/extended test files), ~140 new/adjusted tests; full repo suite (2501 tests) passed cleanly; full web suite (34 files, 206 tests) passed cleanly; `ruff check` and `tsc --noEmit` both clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 3 (CR-03, WR-11): remediation verification is now a bounded, autonomous server-side lifecycle that does not depend on an open browser. `RemediationExecutionStore` gained durable `verification_deadline_at`/`next_verification_at`/`verification_attempts`/`verification_evidence`/`evidence_reconciliation` fields (schema 2.2.0, safe legacy defaults) and a `list_due_for_verification` query answering "what needs a pass right now" from disk alone. `ExecutionVerifier` now parses ARM's nested `properties.status`/patch counts/error details, so a `CompletedWithWarnings` or partial-failure result is never misread as a clean envelope-level success. `RemediationExecutionService.poll_verification` checks the deadline before ever touching the verifier — an execution can no longer stay "running" forever — and gained `reconcile_evidence` (compares a verified-succeeded patch execution's immutable selected KBs against freshly refreshed live target evidence, never reporting "clean" while KBs remain, while still preserving Azure's own provider-level success separately) and `reconcile_ambiguous_submission` (the first honest exit from a previously-permanent `submission_ambiguous` dead end: proven success, or a bounded reclassification to an ordinary retryable failure). A new `RemediationVerificationCoordinator` — plain, FastAPI/HTTP-free, dispatching purely by record shape with per-record error isolation — is wired into `src/api/app.py`'s startup/shutdown lifecycle exactly like the existing provider-refresh thread, backed by a live `hybrid_vulnerability`-sourced evidence refresher in `src/api/runtime.py`. 40 new tests added across 4 files (1 new: `tests/test_remediation_verification_scheduling.py`, `tests/test_remediation_evidence_reconciliation.py`, `tests/test_remediation_verification_coordinator.py`, plus additions to 3 existing files); targeted suite across all three plans 134 passed; full repo suite (~2425 tests) completed cleanly with zero failure markers; `ruff check` and `tsc --noEmit` both clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 2 (CR-02, WR-05): `PatchExecutionUnavailable`/`DefenderConfigurationUnavailable` now carry `provider_submitted`/`failure_class` classified at every raise site in both real Azure-calling adapters, using a single shared `classify_azure_response_failure(status_code)` helper; `RemediationExecutionStore`/`RemediationExecutionService` now count only proven-or-ambiguous provider submissions (`submitted_attempt_count`) against `MAX_EXECUTION_ATTEMPTS`, with `claim_retry`'s own CAS gate using the same function as the read-side `execution_view` projection; pre-existing execution records without the new fields read back with a conservative legacy default (provider_job_id present, or an ambiguity marker in failure text, proves submission); a new `POST /api/v1/remediation/executions/{execution_id}/supersede` route lets an operator close out an exhausted-but-non-ambiguous execution with a freshly-approved, freshly-identified replacement execution, atomically recording bidirectional `supersedes`/`superseded_by` lineage without ever mutating the old execution's audit trail; `web/src/lib/services.ts` projects every new field with no UI wiring (deferred to Phase 03.6). The exact live-evidence regression scenario (repeated submitted failures exhaust the budget → retry refused → external blocker fixed → supersede → new execution succeeds → old history provably untouched → bidirectional lineage) passes as a single automated test. 34 new/adjusted tests added across 5 files; targeted suite 180 passed, remediation-wide suite 331 passed, full repo suite completed cleanly (~2383 tests, up from 2351), `ruff check` and `tsc --noEmit` both clean. No commits made (working-tree-only, per this session's explicit no-commit instruction).
- Closed Phase 03 deep-review Recommendation 1 (CR-01, CR-06, WR-07 request-consistency half): live remediation plan identity is now derived from canonical target + subscription + governed action family only, never from mutable `missing_kbs` evidence; execution reads/retries/cancels authorize from the execution record's own immutable scope attributes instead of the originating plan's continued existence; `execute`/`retry`/`plan_eligibility` fail closed with a typed `plan_repository_unavailable` reason instead of raising `AttributeError`; a new `GET /api/v1/remediation/diagnostics/executions` route reports orphaned/legacy execution records; `hybrid_remediation` now resolves one `LiveRemediationPlanner`/`PlanRepository` per `(root, subscription-set)` key within the existing 30s TTL window shared with `hybrid_vulnerability`/`hybrid_network`.
- Fixed all 5 Critical/Warning findings from Phase 03.2's own deep code review (`03.2-REVIEW.md`): the new diagnostics route now narrows to the caller's effective operate scope instead of unconditionally serving system-wide orphaned-execution data (CR-01); `PlanRepository` gained a `threading.RLock()` around `replace_generation()`/`list()`/`get()` so the now-TTL-shared repository instance no longer races across concurrent requests (WR-01); the new runtime test isolates `AIOPS_HOME` to a unique `tmp_path` so it can no longer pollute the shared hybrid_remediation cache across tests (WR-02); the stable-identity hash now casefolds `subscription_id` so differently-cased upstream GUIDs can't mint a new `plan_id` (WR-03); the `controlled-patch-recovery` action-family literal is now a single shared `PATCH_RECOVERY_ACTION_FAMILY` constant in `action_catalog.py` referenced by all four call sites (WR-04). 3 new/adjusted tests added; targeted suite 114 passed, full repo suite 2351 passed, `ruff check` clean on all touched files. No commits made (working-tree-only fix pass).
- Live Fabric lakehouse reconciliation confirmed 444 tables present, 0 present-unknown tables, 13 code-declared missing tables, and 0 undispositioned expected-missing tables.
- Runtime Fabric capacity metadata and Reader access were added so `/api/v1/fabric-medallion/capabilities` reports the real `aiopsdevcapg6ludc` capacity as healthy.
- Medallion API fallback reads now use live Delta metadata tables when connection-generation JSON metadata is empty.
- API-triggered refresh now uses the resolved combined generation and remote filesystem handoff for OneLake-backed snapshots.
- Fabric sync publishes `metadata_source_status` from actual table datasets before slower ontology/catalog steps, making live Bronze/Silver layer status visible even when refresh streams time out.
- API readiness now depends only on core semantic providers; optional provider failures remain visible without preventing Container Apps routing.
- Deployed image `fix-ontology-sync-publish-20260902-024618` is active and healthy for API/web/MCP services.
- `.planning/eval/gold-grounding-baseline.json` now contains a real 23-case live baseline: 0 errors, 0 timeouts, routing rate 0.87, groundedness mean 0.283, tool correctness mean 1.0.
- Deployed `/connections` Fabric medallion web gate was approved by the user.

## Technical Notes

- **Medallion data:** Live layer counts are Bronze 18/18 healthy, Silver 21/21 healthy, Gold 0/0; the absence of Gold rows is explicit and evidence-backed, not a silent metadata failure.
- **Capabilities:** Capacity is healthy/F4; lineage has 358 dataset entries; semantic readiness remains `deployment-blocked`; Data Agent readiness remains `unknown` until `FABRIC_GOLD_GROUNDING_AGENT_ID` and `FABRIC_DELEGATED_TOKEN` are configured.
- **Evaluation baseline:** The baseline intentionally records degraded narration/Data Agent behavior rather than fabricating a pass.
- **Operational recovery:** Long synchronous inventory refresh can still exceed HTTP stream timeouts; the Phase 10 fix ensures medallion source-status rows publish early and API readiness remains routable.
- **Scope preservation:** Existing unrelated Phase 3/remediation working-tree changes were preserved and not reverted.
- **Remediation schema:** `RemediationExecutionStore._SCHEMA_VERSION` is now `2.2.0` (verification scheduling/deadline/evidence-reconciliation fields); `RemediationDecisionStore._SCHEMA_VERSION` is now `1.1.0` (approver_roles/approval_policy_version/self_approved/self_approval_policy_id); legacy pre-bump records are read back with conservative defaults, never migrated in place.
- **Autonomous verification:** A background `RemediationVerificationCoordinator` thread now runs alongside the provider-refresh thread inside the API process, driving every due execution to a terminal outcome independent of any browser session.
- **Approval governance:** `_check_approval_gate`'s per-role/self-approval checks use a documented interim simplification for `current_snapshot_hash`/`policy_version` (empty/decision-sourced respectively, since the gate cannot yet independently reach a fresh preview snapshot or the originating `ApprovalEngine.policy_version` without new plumbing) — a named follow-up for a future phase to thread the real values through.
- **Role vocabulary:** `approval_requirements` rows carry organizational-policy role names (e.g. "Change Manager", "Stage Gate Approver") from `ApprovalEngine` policies, while `approver_roles` recorded via the API route are RBAC capacity names (`approver`/`admin`). A decision only satisfies a requirement row when its `approver_roles` literally contains that row's role (casefolded) — for deployments whose `ApprovalEngine` policies use RBAC-shaped role names this matches directly; for richer organizational role catalogs, satisfying a requirement currently requires a decision explicitly recorded with matching role strings (as the live-planner default single-policy engines do). Documented as a known limitation for a future phase to potentially bridge with a directory-backed role-claim model.

## Next Steps

1. Phase 03.6 is complete — this was the final remediation-hardening phase (per 03.6-CONTEXT.md's "Deferred Ideas: None"). Plan and execute the next roadmap phase (Phase 11: Cross-Page Operations Copilot Orchestration, or Phase 12: Network Topology Integrity and Scale — both already researched/planned this session per commits above).
2. Configure Fabric Gold-grounding Data Agent credentials if full narrated Gold grounding is required.
3. Optional follow-up (noted, not blocking): the pre-existing Fluent UI "Development mode" `MessageBarBody` banner does not wrap at narrow (375px) viewports, causing whole-page horizontal overflow unrelated to any Phase 03.6 component — see `03.6-MANUAL-QA.md` item 2's caveat.

### Quick Tasks Completed

| # | Description | Date | Commit | Status | Directory |
|---|-------------|------|--------|--------|-----------|
| 260903-rkn | Add detailed sync progress reporting for Fabric table writes, including written count out of total and useful in-progress status when a sync remains active | 2026-09-03 | ca708add |  | [260903-rkn-add-detailed-sync-progress-reporting-for](./quick/260903-rkn-add-detailed-sync-progress-reporting-for/) |
| 260909-032 | Add stage-level progress logging and bounded heartbeats to long-running activation and Fabric publication | 2026-09-09 | f34fde19b | Verified | [260909-032-add-stage-level-progress-logging-and-bou](./quick/260909-032-add-stage-level-progress-logging-and-bou/) |
| 260910-f2h | Persist combined activation snapshots in OneLake and replay one exact generation without upstream discovery | 2026-09-10 | 89fcb0102 | Verified | [260910-f2h-persist-combined-activation-snapshots-in](./quick/260910-f2h-persist-combined-activation-snapshots-in/) |
| 260920-cvi | Load the resource-health page before live metrics by fetching each resource card health asynchronously with bounded concurrency and isolated loading/error states | 2026-09-20 | 01860673 | Verified | [260920-cvi-load-the-resource-health-page-before-liv](./quick/260920-cvi-load-the-resource-health-page-before-liv/) |
| 261018-vog | Block invalid semantic candidates before Fabric access and inspect saved publication-health snapshots without live claims or gate waivers | 2026-10-18 | Not requested | Complete (local scope) | [261018-vog-semantic-model-correctness-and-read-only](./quick/261018-vog-semantic-model-correctness-and-read-only/) |

Last activity: 2026-10-18 - Completed independent quick task 261018-vog; active 03.1 and downstream release gates unchanged. User requested separate one-node AKS validation provisioning.

## Performance Metrics

| Plan | Duration | Tasks | Files |
|------|----------|-------|-------|
| Phase 10 P09 | 30min | 3 tasks | 4 files |
| Phase 10 P10 | 4min | 3 tasks | 2 files |
| Phase 10 P11 | 4min | 3 tasks | 5 files |
| Phase 10 P12 | 7min | 4 tasks | 5 files |
| Phase 10 P13 | 9min | 3 tasks | 3 files |
| Phase 10 P14 | 12min | 3 tasks | 6 files |
| Phase 10 P15 | live validation | 3 tasks | 10+ files |
| Phase 03.3 P01 | ~35min | 3 tasks | 5 files |
| Phase 03.3 P02 | ~25min | 3 tasks | 4 files |
| Phase 03.3 P03 | ~40min | 3 tasks | 7 files |
| Phase 03.4 P01 | ~30min | 3 tasks | 4 files |
| Phase 03.4 P02 | ~50min | 3 tasks | 4 files |
| Phase 03.4 P03 | ~35min | 3 tasks | 5 files |
| Phase 03.1 P01 | 9min | 3 tasks | 10 files |
| Phase 03.1 P21 | 19min | 3 tasks | 12 files |
| Phase 03.1 P04 | 3min | 3 tasks | 11 files |
| Phase 03.1 P05 | 16min | 2 tasks | 12 files |
| Phase 03.1 P06 | 15 min | 3 tasks | 8 files |
| Phase 03.1 P07 | 18 min | 3 tasks | 9 files |
| Phase 03.1 P08 | 17min | 3 tasks | 10 files |
| Phase 03.1 P09 | 101m | 2 tasks | 6 files |
| Phase 03.1 P10 | 19min | 3 tasks | 9 files |
| Phase 03.1 P11 | 1h 57m | 2 tasks | 7 files |
| Phase 03.1 P23 | 28min | 2 tasks | 14 files |
| Phase 03.1 P12 | 31min | 2 tasks | 6 files |
| Phase 03.1 P13 | 26 min | 3 tasks | 9 files |
| Phase 13 P01 | 18min | 2 tasks | 6 files |
| Phase 13 P02 | 9min | 2 tasks | 10 files |
| Phase 13 P03 | 7min | 2 tasks | 8 files |
| Phase 13 P11 | 7min | 2 tasks | 3 files |
| Phase 13 P15 | 38min | 2 tasks | 17 files |
| Phase 03.1 P14 | 41 min | 3 tasks | 17 files |
| Phase 03.1 P18 | 22min | 3 tasks | 10 files |
| Phase 03.1 P24 | 10 min | 3 tasks | 9 files |
| Phase 03.1 P15 | 18 min | 2 tasks | 10 files |
| Phase 03.1 P16 | 15min | 2 tasks | 7 files |
| Phase 03.1 P17 | 41 min | 2 tasks | 9 files |
| Phase 03.1 P22 | 10min | 2 tasks | 9 files |
| Phase 03.1 P25 | 25 min | 3 tasks | 13 files |
| Phase 13 P16 | 15min | 3 tasks | 9 files |
| Phase 13 P17 | 16min | 3 tasks | 9 files |
| Phase 13 P18 | 12min | 3 tasks | 12 files |
| Phase 13 P19 | 2h10m | 3 tasks | 14 files |
| Phase 03.1 P26 | 25m | 2 tasks | 4 files |

## Decisions

- [Cross-phase]: Fabric publication owns canonical durable domain products and the smallest atomic generation boundaries required for consistency, replay, rollback, and audit; it does not precompute one snapshot per page. APIs and pages compose scoped queries through domain read ports, and additional materialized projections require measured scale or latency justification. Phase 9 PageSnapshot envelopes remain bounded interaction-time captures of what the user saw for Copilot citation/replay, not Fabric publication artifacts.
- [Quick 260910-f2h]: Preserve semantic contentHash for change detection; require separate canonical full-content artifact and manifest integrityHash values for exact activation replay.
- [Quick 260910-f2h]: Remote DatasetStore generations are retained until a separately governed retention operation exists; only local test/development roots retain automatic three-generation cleanup.
- [Phase 03]: Only approved controlled-patch-recovery decisions carry an execution snapshot; non-approved decisions carry none.
- [Phase 03]: Execution validates snapshot integrity and availability but never widens the approved patch selection.
- [Phase 03]: The public patching router is read-only; mutations route only through approved remediation execution.
- [Phase 03]: The durable pre-submit claim is the idempotency boundary because supported Azure patch operations expose no idempotency token.
- [Phase 03]: Only failed or cancelled records may append a retry attempt; execute returns the permanent matching execution identity.
- [Phase 03]: Provider work is never reported cancelled without a proven provider cancellation API.
- [Phase 03]: The browser treats server-projected execution, retry, and cancellation eligibility as authoritative.
- [Phase 03]: Approval is bound to the current preview hash and stale previews require explicit review.
- [Phase 03]: Patch inventory is read-only and hands context into governed remediation.
- [Phase 03.4]: A verification deadline produces an explicit terminal unknown/verification_timed_out outcome, never indefinite running, before the verifier is ever consulted.
- [Phase 03.4]: Evidence reconciliation never overwrites Azure's own provider-level success; it records a separate reconciled_clean/reconciled_incomplete/unreconciled fact alongside it.
- [Phase 03.4]: A submission-ambiguous failure is retry/supersede-refused only until proven success or its own bounded reconciliation deadline passes, never permanently.
- [Phase 03.4]: The background verification coordinator's own execution service is constructed with no plan repository or patching service, so it can structurally only observe/reconcile durable records, never execute/retry/supersede a plan.
- [Phase 10]: Treat LeaseAlreadyPresent as stale ingestion lock and auto-break/reacquire once in OneLake sync lock to unblock staged MED-02 rollouts safely.
- [Phase 10]: Backfill MED-02 expected-missing table dispositions in publication manifest as dormant so validator distinguishes explicit lifecycle gaps from unknown omissions.
- [Phase 10]: MED-05 semantic model deployment now uses deterministic code-authored definitions and explicit deployment-blocked reason mapping for documented Fabric semantic-model errors.
- [Phase 10]: Gold grounding retrieval now fails closed via GoldGroundingUnavailable and caller degradation instead of fabricated evidence.
- [Phase 10]: Gold-grounding contract enforces citation presence and `/subscriptions/` ARM resource-id shape at model-construction time.
- [Phase 10]: Gold grounding telemetry records only low-cardinality degraded attributes with 40-char reason truncation.
- [Phase 10]: Gold-grounding evidence remains a qualifying layer in the existing narration context; no second prompt/orchestrator path was introduced.
- [Phase 10]: Inventory read-port is authoritative for identity/lifecycle; citation conflicts are surfaced explicitly and counted per citation.
- [Phase 10]: Gold-grounding baseline artifact is committed as an empty scaffold and populated only by live scheduled evaluation runs.
- [Phase 10]: Fabric medallion visibility stays inside the existing Data & Integrations page, with independent section degradation and distinct healthy-empty/unavailable copy.
- [Phase 10]: Fabric medallion router remains GET-only and exposes data-access roles as read-only summaries.
- [Phase 10]: Capabilities response includes both internal lineage summaries and native Fabric lineage deep links.
- [Phase 10]: Semantic readiness defaults to deployment-blocked when no durable deployment result is recorded.
- [Phase 10]: Live medallion API falls back to Delta metadata tables when JSON generation metadata is empty.
- [Phase 10]: Source-status rows publish early from actual table datasets so medallion layer health remains observable during long refreshes.
- [Phase 10]: Container Apps readiness is gated on core semantic providers only; optional provider failures are surfaced in health without blocking routing.
- [Phase 03.3]: Provider work only ever consumes the Azure submission retry budget when it is proven (or ambiguously) submitted; validation/authorization/target-precondition refusals never consume it.
- [Phase 03.3]: Failure classification uses a closed, machine-readable six-value vocabulary (provider_authorization, target_precondition, provider_transient, provider_rejected, submission_ambiguous, internal_validation), keyed identically across the patch and Defender-configuration adapters via one shared classifier.
- [Phase 03.3]: A transport failure during the mutating call always fails closed as submission-ambiguous, since the request may already have crossed the mutation boundary before the transport failed.
- [Phase 03.3]: Pre-existing execution records without the new fields read back with a conservative legacy default (provider_job_id present, or an ambiguity marker in stored failure text, proves submission; otherwise pre-submission).
- [Phase 03.3]: Supersession is explicit, authorized, and audited; it never mutates or deletes the old execution's history, requires a fresh currently-approved plan snapshot and re-run eligibility, and records bidirectional immutable lineage plus an operator-supplied bounded reason.
- [Phase 03.3]: Supersede is refused for active executions or submission-ambiguous attempts that could still be running against the provider.
- [Phase 03.5]: One shared `action_version_for()` helper is used by the Fabric/catalog, live patch, and live Defender-configuration planners; it never reads wall-clock time and is sensitive to evidence citation content and action-family scope only.
- [Phase 03.5]: `approve` and `operate` are distinct RBAC actions; `ROLE_OPERATOR` does not satisfy `approve` and `ROLE_APPROVER` does not satisfy `operate` (only `admin` satisfies both).
- [Phase 03.5]: A plan's `approval_requirements` rows are independently evaluated per role; one decision can never satisfy two distinct required roles.
- [Phase 03.5]: Requester-vs-approver self-approval is refused by the shared execution gate for both patch and Defender-configuration families identically, unless `allow_self_approval()` is explicitly enabled; `PatchingService`'s own pre-existing check remains as a working defense-in-depth backstop sharing the same `is_self_approval()` definition.
- [Phase 03.5]: An allowed self-approval is durably recorded on the decision (`self_approved`/`self_approval_policy_id`) exactly once via a CAS-guarded `record_self_approval()`, never inferred at read time.
- [Phase 03.5]: `requirement_satisfaction()`/`latest_decision_status()` share one internal staleness predicate so the execution gate and the read-side workflow route can never compute a different stale/current answer for the same inputs.
- [Phase 03.5]: `can_approve`/`can_operate` are computed server-side from RBAC and rendered as informational, non-authoritative signals; the real enforcement stays in the route-level RBAC dependency and the execution-service gate.
- [Phase 03.5]: `approval_requirements` role names are organizational-policy strings (e.g. "Change Manager") while API-recorded `approver_roles` are RBAC capacity names (`approver`/`admin`); a decision satisfies a requirement row only on literal (casefolded) match — documented as a known limitation for richer organizational-role catalogs pending a future directory-backed role-claim model.
- [Phase 03.1]: Accepted the version 2 typed-image ontology contract; future identity changes require additive versioning, retained-generation migration/backfill, dual-reader compatibility, relationship regeneration, and active-generation pointer rollback. — The user explicitly selected accept-ontology-contract before the first ontology publication.
- [Phase 03.1]: Keep pyodbc in a dedicated pinned fabric-sql extra while installing Microsoft ODBC Driver 18 only in the production runtime image. — Local and test installs remain optional while the deployed adapter is reproducible.
- [Phase 03.1]: Production Exposure fails closed on any Fabric SQL prerequisite; Delta remains available only when Exposure is disabled or explicit rollback mode is selected. — Production cannot silently switch to an unbounded or uncertified adapter.
- [Phase 03.1]: Cursor key material stays in Key Vault and mode-0600 temporary files; Container Apps receives managed-identity references and non-secret active/previous kids. — Rotation and rollback preserve overlap without placing secret values in source, logs, Terraform, or artifacts.
- [Phase 03.1]: Use separate frozen AcquisitionSuccess and AcquisitionFailure types so failures have no rows and cannot cross normalization.
- [Phase 03.1]: Keep QuerySpec provider-table metadata separate from semantic source-family provenance.
- [Phase 03.1]: Fail legacy ingestion closed on typed acquisition failure until Plan 03.1-07 adds partition LKG carry-forward.
- [Phase 03.1]: Preserve provider KB and status values while carrying canonical values separately.
- [Phase 03.1]: Accepted the additive versioned connection/workspace/family checkpoint key and exact immutable digest deployment identity; later identity changes require migration/backfill, dual-reader compatibility, and generation-pointer rollback. — Prevents retained workload evidence from being reinterpreted by code rollback alone.
- [Phase 03.1]: Persist deployments only for exact Defender-authoritative sha256 and observation-time matches; repository/tag-only, malformed, stale, conflicting, or unavailable evidence remains typed unknown. — Prevents spoofed runtime impact and preserves the independent downstream traversal evidence gate.
- [Phase 03.1]: A failed workload source family may carry only an already-proven deployment LKG with its original effective generation; stale component evidence cannot synthesize a new deployment. — Keeps connection/workspace/family failure isolation from manufacturing domain facts.
- [Phase 03.1]: Key source partitions by normalized connection, semantic family, and authorized scope; activate only after staged row/status validation. — Prevents failed or invalid attempts from false-clearing another partition or changing the active generation.
- [Phase 03.1]: Treat mixed live connections as partial with explicit represented/expected counts, reserving unavailable for zero usable connections. — Preserves authorized healthy results without overstating tenant completeness.
- [Phase 03.1]: Use five canonical freshness families with inclusive exact thresholds and explicit applied-policy metadata. — Makes stale decisions deterministic and auditable per source family.
- [Phase 03.1]: Accepted the v1 immutable Exposure observation/current identity and deterministic provider-time precedence contract; future changes require additive migration/backfill, dual-reader compatibility, and generation-pointer rollback.
- [Phase 03.1]: Keep AUM and Defender active evidence family-specific, preserve first-ever provider-time detection, and leave unknown historical detection null rather than substituting ingestion or publication time.
- [Phase 03.1]: Null or non-provider first detection remains indeterminate; publication and ingestion timestamps never substitute for SLA age.
- [Phase 03.1]: Enabled temporal serving treats generation-pinned gold_exposure_current as the sole active-state authority while retaining explicit legacy rollback.
- [Phase 03.1]: Phase 03.2-03.6 remediation cache, stores, observed-target reconciliation, and no-planner/no-patching coordinator contracts remain unchanged.
- [Phase 03.1]: Accepted the additive versioned container contract: registry, logical image, immutable digest, per-CVE observation, and exact workload deployment identities require backfill, dual readers, ontology regeneration, and generation-pointer rollback for future changes.
- [Phase 03.1]: Treat registry-plus-repository as logical image identity and canonical sha256 as digest identity; tags are mutable aliases only.
- [Phase 03.1]: Use only exact observed digest deployments for container impact; unavailable evidence remains explicit unknown and never fabricates deployment or service context.
- [Phase 03.1]: Container findings retain target_kind=container_image and server_patch_eligible=false.
- [Phase 03.1]: Plan 03.1-11 keeps ontology vocabulary v2 and derives typed identities from scoped durable Fabric keys while retaining exact source rows for reverse mapping.
- [Phase 03.1]: Container CVE traversal requires exact typed observation-digest-deployment evidence plus complete non-carried-forward checkpoints; unknown evidence is excluded with reason counts.
- [Phase 03.1]: Failed ontology definition updates restore and verify the prior active definition unless the requested update is already observably active.
- [Phase 03.1]: Plan 03.1-23: Exposure API joins only worker-owned durable enrichment records; environment CVE routes perform no live enrichment lookup.
- [Phase 03.1]: Plan 03.1-23: Scheduled enrichment reuses the API image and app managed identity as an additive Container Apps Job, preserving Phase 11 activation and rollback resources.
- [Phase 03.1]: Plan 03.1-12: Gold fact identity includes connection/scope, target, weakness, source family, state, and generation while scope identity remains generation-independent.
- [Phase 03.1]: Plan 03.1-12: Secure score is sum(current)/sum(max)*100 over authorized subscription scopes; unknown deployment impact remains excluded from represented counts.
- [Phase 03.1]: Plan 03.1-12: Only validated Plan 23 durable enrichment enters Gold; malformed items are isolated and no provider calls occur in projection or publication.
- [Phase 03.1]: Plan 03.1-12: Exact reconciliation gates a CAS-readable generation pointer; retained generation rows support pointer-only rollback.
- [Phase 03.1]: Exposure authorization is resolved server-side and must exactly match the authenticated principal and effective request scope before SQL compilation.
- [Phase 03.1]: Exposure cursors use canonical HMAC-SHA256 payloads with a 15-minute TTL and managed previous-key verification limited to the 30-minute overlap.
- [Phase 03.1]: The deterministic SQL-contract benchmark remains distinct from live Fabric certification; the live canary requires readiness and explicit benchmark scope.
- [Phase 13]: Dependency authorization requires roadmap, requirements, complete summaries, Nyquist validation, and passed verification; STATE.md alone is never sufficient.
- [Phase 13]: Wave 0 remains test-only and non-authoritative; reviewed model edges are excluded in shadow mode and pointer changes require fresh fences.
- [Phase 13]: Phase 13 state and RBAC targets must be explicit or come from canonical Terraform state; production Fabric connection IDs are never shadow-state defaults.
- [Phase 13]: A passing shadow gate deliberately leaves every predicate/type pair BLOCKED/PENDING until 30 consecutive days and 200 expert-adjudicated eligible proposals are durably proven.
- [Phase 13]: Credentialed evidence reports retain only statuses, bounded counts, timestamps, hashes, and closed reason codes; raw IDs, prompts, scope values, credentials, and errors are excluded.
- [Phase 13]: Initial OneLake documents use guarded DFS create/append/flush; subsequent mutable pointers retain ETag conditional replacement.
- [Phase 03.1]: Use a nested versioned Exposure semantic contract while retaining legacy response aliases during shadow rollout.
- [Phase 03.1]: Derive Fabric SQL tenant and connection authorization only from authenticated principal scope and active connection metadata.
- [Phase 03.1]: Container findings may create only evidence-qualified non-executable review handoffs or no_safe_action outcomes.
- [Phase 03.1]: Sensitive Exposure transitions must append an immutable evidence-bound audit event before acceptance.
- [Phase 03.1]: Plan 03.1-18: Exposure metrics accept only finite low-cardinality dimensions and values; scoped identities, queries, cursors, vulnerability IDs, URLs, and raw errors are rejected rather than hashed.
- [Phase 03.1]: Plan 03.1-18: Shadow comparison is symmetric and generation-bound; default cutover tolerance is zero, with only explicitly documented time-varying enrichment changes treated as expected.
- [Phase 03.1]: Plan 03.1-18: Exposure alerts use exactly one configurable ingestion-cycle window, evaluate no slower than ingestion, and fire after one failing period.
- [Phase 03.1]: Only explicit complete/current PageHeader evidence renders a live signal; omitted evidence makes no live claim.
- [Phase 03.1]: Cursor tokens remain parent-owned; TablePagination receives only exact server facts and validated history availability.
- [Phase 03.1]: Risk exception mutations pass the full existing remediation governance objects through unchanged.
- [Phase 03.1]: Missing per-item revoke outcomes are treated as not attempted and remain selected for retry.
- [Phase 03.1]: URL scope remains observational and may only narrow the current authorized browser scope. — This prevents forged or stale deep links from broadening Exposure API authority.
- [Phase 03.1]: Exposure request identity is separate from its LKG retention boundary. — Cursor moves retain current rows while scope, filter, sort, page-size, or generation changes clear them immediately.
- [Phase 03.1]: Healthy-empty requires explicit successful source evidence. — Unknown zero-row responses must remain unavailable instead of becoming false proof of no exposure.
- [Phase 03.1]: Plan 03.1-16: Never construct Azure portal destinations in the browser; validate complete backend-issued URLs against closed action, route, and authorized ARM identity rules.
- [Phase 03.1]: Plan 03.1-16: Pair each independent Defender row source with the canonical URL-scoped Exposure overview contract for shared generation, freshness, completeness, and evidence.
- [Phase 03.1]: Plan 03.1-16: Reject container eligible outcomes in the browser; only review_handoff and no_safe_action are valid container governance states.
- [Phase 03.1]: Plan 03.1-16: Compute aggregate secure score from summed current and maximum points across authorized subscriptions.
- [Phase 03.1]: Patch priority and inventory views use the common server-backed Exposure query and opaque cursor contract instead of legacy client aggregates.
- [Phase 03.1]: Exposure return URLs are restricted to canonical internal Exposure paths and revalidated against the current authorized scope.
- [Phase 03.1]: Container findings remain non-executable: only explicit review_handoff or no_safe_action server outcomes are rendered, and handoff responses must confirm no execution transition.
- [Phase 03.1]: Existing governed server execution is revalidated immediately before execute while can_operate, approval, snapshot, polling, recovery, reconciliation, and lineage contracts remain authoritative.
- [Phase 03.1]: Plan 03.1-22: Only exact canonical Defender/Patch paths may select a detail parent; invalid or absent origins fall back to Patch priorities.
- [Phase 03.1]: Plan 03.1-22: Each Overview source owns an independent common-contract and source request so failures and retries cannot gate healthy siblings.
- [Phase 03.1]: Plan 03.1-22: Common completeness owns trust and connection coverage while source envelopes own loaded and total item counts.
- [Phase 03.1]: Plan 03.1-22: Whole-page unavailability appears only when all six authorized sections are unavailable.
- [Phase 03.1]: Keep existing CVE and KB [id] routes; exact internal origin allowlisting and authorized query parsing govern every detail return. — Prevents open redirects and URL-based scope widening while preserving collection context.
- [Phase 03.1]: Use canonical Exposure item pages for detail finding totals and durable enrichment source records for local NVD, EPSS, KEV, and MSRC trust states. — Keeps pagination and completeness server-owned while allowing enrichment sections to fail independently.
- [Phase 03.1]: Treat absent durable enrichment status as unavailable rather than rendering compatibility defaults as observed zero. — Avoids false healthy or zero claims when a feed has no proven result.
- [Phase 03.1]: Use authenticated session identity in the shared risk dialog and expose revoke only when the server projects can_revoke. — Keeps attribution and transition authority out of browser-entered fields.
- [Phase 13]: Coordinator authority uses only explicit distinct connection, command, state, and dispatch roots; publication authority is structurally absent.
- [Phase 13]: Eligible-set membership is immutable within an epoch and advances by durable round-robin cursor across retries, duplicates, and exclusions.
- [Phase 13]: Reconciliation watermarks advance only after durable dispatch; full reconstruction is authoritative when parity detects drift.
- [Phase 13]: Plan 13-17: Fabric materialization completes before publisher pointer CAS, with five-family staged and post-CAS checks.
- [Phase 13]: Plan 13-17: rollback intake is reauthorized under publisher identity and post-check failures restore the predecessor under a newer fence.
- [Phase 13]: Plan 13-17: publisher Fabric auth always replaces shared YAML identity with AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID.
- [Phase 13]: API ontology authority is limited to four explicit roots: connection read, state read, publication read, and command create/read/status; dispatch and publisher capabilities remain absent.
- [Phase 13]: Ontology maintenance is a non-inherited grant; only the coordinator may reauthorize the command and CAS the reconciliation cadence.
- [Phase 13]: Validation changes only the coordinator environment and ConnectionRegistry root; fixed fixture Jobs reuse the coordinator UAI without runtime Job-start grants.
- [Phase 03.1]: Plan 03.1-26 keeps exact digest/workload joins provider-time-bound and fail-closed while accepting live ImageTag and Defender assessment resourceAdditionalData.Digest shapes.

## Session

**Last session:** 2026-09-14T10:55:00.000Z
**Stopped at:** Live Exposure release accepted; deferred evidence gates remain independent and no Phase 4 is active
**Resume file:** None

## Accumulated Context

### Roadmap Evolution

- Phase 13 added: Autonomous Ontology Discovery and Fabric Synchronization
- Phase 12 added: Network Topology Integrity and Scale
- Phase 11 added: Cross-Page Operations Copilot Orchestration and Specialist Parity
- Phase 03.1 inserted after Phase 3: Exposure Reliability and Scale (URGENT)
- Phase 03.2 inserted after Phase 3: Durable Remediation Identity and Audit Continuity (URGENT)
- Phase 03.3 inserted after Phase 3: Recoverable Remediation Attempts and Supersession (URGENT)
- Phase 03.4 inserted after Phase 3: Autonomous Remediation Verification and Evidence Reconciliation (URGENT)
- Phase 03.5 inserted after Phase 3: Unified Remediation Approval Governance (URGENT)
- Phase 03.6 inserted after Phase 3: Remediation Workflow Safety and Operator Guidance (URGENT)
- Phase 03.8 inserted after Phase 03.7: Native Fabric IQ Adoption (URGENT)

### Blockers

- Plan 03.1-19: publication-pending hold released after the authoritative 2026-09-14 Fabric publication succeeded, but no sanitized new-generation execution report or exact workload/traversal/benchmark counts are available. The exact supported Defender digest to Container Insights traversal, qualified 100k benchmark, canary, and rollback evidence remain independent deferred/downstream gates for Phase 03.1 closeout; no later numbered phase is implied. Read-only diagnosis on 2026-09-13 found current Defender digest evidence is available, but the canary scope has no AKS/Container Insights workload rows. Repository-side `ImageTag`, digest-bearing assessment input, nested digest, and fail-closed provider-time fixes are implemented locally and tested, but remain uncommitted and pending user manual acceptance.
- Plan 03.1-20: authenticated human verification was unavailable; no generation approval or Phase 4 readiness claim was recorded.
- Plan 03.1-28: authorized operator evidence was unavailable in the workspace and the Plan 03.1-27 generation-bound precondition remained blocked; the checklist was not verified, approval was not granted, and `phase4_ready` remains false.

### Pending Todos

- 1 pending.
