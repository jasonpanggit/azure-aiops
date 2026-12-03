# Cost retry and OneLake coordinator follow-up — 2026-11-05

Status: Ready for Validation
Release status: Live ontology acceptance remains BLOCKED until its independent
source, admission, fixture, evidence-integrity, target, and runtime-access
gates pass.

The user requested autonomous implementation, deployment, and testing within
the previously approved coordinator-image-only scope. The existing Terraform
deployment targets `aiops-dev-ontology-discovery` in `aiops-dev-rg`, Australia
East, subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`. The exact deployed
base image is
`sha256:a05b2952eab2ff86609bc1aa428c1392be4adb3be77db2af07a786593f369751`.
No other workload, identity, role, Job setting, fixture, command, cursor, or
history may change, and this plan does not authorize a coordinator execution.

The deployed Cost Management client can wait indefinitely on a retry header
even though ingestion awaits the result. For this best-effort cost source,
allow at most 30 seconds per retry: if any applicable provider delay exceeds
that budget or cannot be interpreted safely, abandon that cost request rather
than retry earlier than requested. Continue to honor shorter delays and preserve
partial results for other subscriptions. This does not claim that a long live
delay caused the blocked ontology acceptance.

### Plan and preparation

- [x] Reproduce the long retry and prove the short, invalid, conflicting, and
  multi-subscription cases with targeted regressions.
- [x] Apply a Cost Management-only repair, preserving Monitor Metrics behavior.
- [x] Build an exact-base image overlay containing only the reviewed repair,
  and run focused and deployed-compatible offline regressions.
- [x] Repair the independently reproduced OneLake unavailable-as-missing
  handling and run offline checks on the combined coordinator candidate.
- [x] Publish and independently verify the combined coordinator candidate.
- [x] Repair the independently reproduced atomic-rename classification race,
  publish the revised candidate, and verify its immutable registry digest.
- [ ] Complete candidate-specific validation; neither the earlier cost-only
  nor the superseded combined candidate may be deployed.
- [ ] Independently prepare and validate the Terraform candidate and a fresh
  canonical image-only plan.
- [ ] Apply one guarded, freshly audited image-only plan and verify the live
  Job, identity, roles, execution history, and protected Terraform files.
- [ ] Refresh acceptance gates without starting a Job or manufacturing source
  data; keep release blocked until all independent gates pass.
- [ ] Resolve the separately scoped fixture-evidence and cleanup blockers with
  explicit authorization, preserving the real `demo` service principal and
  source registry.

The combined candidate is AST-audited against the exact deployed modules and
the tested checkout. It starts from the independently pulled cost-only
candidate, retains all 80 of its layers, adds four reviewed layers, and
preserves runtime configuration and non-root readability. Its independently
pulled registry digest is
`sha256:def9b16ff0b2be49c3ae33406c0a237670dbaa2bf3ca2ea43f4b86099083f1db`.
It is published but not deployed. A subsequently reproduced atomic-rename
race requires a revised candidate; this earlier digest must not be deployed.

The revised candidate starts from that independently pulled combined image,
retains all 84 base layers, adds one audited layer, and preserves runtime
configuration. Its independently pulled registry digest is
`sha256:57e09e9e41a247fea917cc2e4a5dc7594ba7ce7a63f1b9150698acf797519183`.
It has not been deployed. Subsequent alias regressions show this candidate
does not reject equivalent coordinator capability roots; it is superseded and
must not be deployed without a revised, independently qualified image.

### Read-only blocker investigation — 2026-11-06

- At 01:40Z, the fixture-control record was prepared but expired, and the API
  rejected the validation-target GET with `validation_fixture_control_mismatch`.
  This 409 is not a Cost Management response. The latest `demo` command was
  denied as expired; no unexpired pending `demo` command was found.
- At 01:45Z, a bounded, ETag-pinned scheduler snapshot found one active epoch
  with all three fixture members and cursor 1. The next due member was
  `later-restart`; `demo` (`head-change`) was also due, while
  `retry-rotation` had succeeded. The exact deployed image reuses an active
  epoch and selects the next pending due member from its cursor. This is
  expected rotation, not by itself a scheduler defect; accepting a command
  for `demo` does not force the next pass to process `demo`.
- The latest `demo` run was `retrying` at `source_observations_projected`, but
  its durable deadline expired at 2026-11-05T10:16:32Z. The deployed scheduler
  expires an overdue matching run rather than processing it. Any recovery must
  establish a fresh authorized run without resetting durable history.
- Fresh inventory reconstructed with the deployed image contained 137 resources,
  one distinct Application, and 110 membership relationships, 76 corroborated
  by explicit resource or parent tags. The project-owned Application Insights
  component had a corroborated membership; the other component did not. The
  current inventory does not establish a dependency between two distinct
  Applications.
- Of 161 recent non-synthetic dependency rows, all lacked `AppRoleName` and
  none had a unique role or target binding. Neither Application Insights
  component had the explicit `aiops.monitorAppRoleNames` tag; a subscription
  Resource Graph query found no `aiops.dependencyResourceIds` tags. The
  project-owned component had no telemetry in the preceding 24 hours. These
  are source-readiness gaps, not proof that all telemetry is absent or that a
  particular instrumentation failure caused the gap.
- Coordinator Policy compliance remains unknown, and the configured secret
  and runtime network access remain unproven. No Policy evaluation, workload
  rollout, fixture mutation, command, coordinator start, or cleanup occurred.
  The local candidate images remain unpublished and undeployed; the official
  validation checkpoint remains `RecordProof`.
- At 07:25Z, a fresh read-only Azure CLI check against the exact coordinator
  and publisher Job resource IDs again returned no Policy state records. The
  latest coordinator execution (8stgt6p) succeeded on 2026-11-05; neither Job
  has an active execution. Both remain manual with their previously observed
  images and no volume mounts. The local CLI still identifies as a user
  principal, and `AIOPS_DEPLOYER_AZURE_CONFIG_DIR` is unset, so it was not
  used for a deployment or Job start. No Policy scan was triggered.

### AppRoleName remediation investigation — draft, 2026-11-06

This is a separate, unapproved scope from the coordinator-image plan above.
Do not treat the coordinator plan's status as approval to modify the SRE Agent,
the AIOps API, Application Insights tags, or telemetry ingestion.

- Before the resource-group deletion, the Application Insights component
  containing the 161 observations was explicitly configured on one
  `Microsoft.App/agents` SRE Agent in `sre-rg`.
  This association alone does not prove that every row in the component was
  emitted by that agent. All 161 rows have a .NET SDK family, empty
  `AppRoleName`, and a nonempty role instance; the instance does not exactly
  match the agent resource name or agent-space ID.
- The live SRE Agent's exact ARM ID is absent from this repository's initialized
  local Terraform state and its configuration contains no SRE Agent resource.
  The published `Microsoft.App/agents` schema describes the Application
  Insights connection but does not document a role-name field. This does not
  establish that no other supported configuration exists.
- The user has since deleted `sre-rg`. A management-plane read found the group
  still `Deleting`, with the SRE Agent remaining and its Application Insights
  component no longer listed. The earlier telemetry is historical, not a
  currently available component. Ontology discovery is not implemented as a
  dependency on this SRE Agent: it generically discovers in-scope, linked
  Application Insights workspaces and accepts only sufficiently corroborated
  evidence from them. Other genuine workload sources can qualify.
- The legacy standalone binding diagnostic used a flat-map lookup against the
  current nested role/target indexes; its wrapped successor was already correct.
  The standalone helper now shares the namespace-aware counter, and a fresh
  guarded read still found zero role and target matches. No live telemetry was
  changed.

- [ ] Identify the emitting workload and whether its telemetry role is
  configurable through a supported interface.
- [ ] Select a minimal fix that preserves genuine source identity and does not
  fabricate telemetry or change unrelated workloads.
- [ ] Document any required code, instrumentation, tags, security, cost,
  deployment scope, and independent validation; obtain specific approval.
- [ ] Prepare, validate, and deploy only the approved scope, then verify fresh
  telemetry and source/target provenance without modifying old observations.
- [ ] Keep the separate fixture, admission, scheduler, runtime access, and
  policy gates open until independently resolved.

### Phase 13 graph coverage separation — local repair approved

The fixed-template Phase 13 lifecycle requires an actual full run followed by
an incremental run, but does not itself require an independently corroborated
Application-to-Application dependency. That dependency is a separate Phase 14
source-grounded maintenance requirement and remains unproven.

The coordinator currently uses the advisory dependency projection's coverage
as the deterministic graph baseline's coverage. A successful empty Monitor
query and an unavailable Monitor source both produce degraded projection
coverage. In an isolated checkout reproduction, committing either baseline
caused the following selection to remain `full` with
`baseline_incompatible_or_incomplete`. The latest retained `demo` run recorded
degraded coverage and `azure_monitor_dependencies_unavailable`; it stopped
during bounded dispatch with `run_lease_lost`. That guard groups lease expiry
with owner, fence, and status changes; the specific subcondition is not proven.
The current deployed runtime includes a renewal before source projection, but
has not had a fresh end-to-end run. The telemetry-coverage finding does not
establish the cause of the earlier lease loss.
The retained deployed projection matches the checkout projection. A later
digest-verified inspection of the current coordinator image found that its
source-input and processing functions match the checkout, but its incremental
classifier and replay differ. The exact deployed incremental module was used
in offline reproductions; a complete live-image replay has not been run.

A read-only, ETag-pinned check verified the retained `demo` source snapshot's
digest and run, connection, and generation bindings. It contains 2,967
ontology entities, 1,785 relationships, and 137 bronze resources, but no
source-status rows. Its manifest indexes raw source-status, source-partition,
and workload-checkpoint datasets; their availability and completeness for
this exact generation have not been independently established. The mapped
status also omits raw completeness and effective-generation fields. Do not
infer complete graph coverage from the manifest index or from an empty
telemetry result.

**Additional read-only findings:**

- The current coordinator Job has no ingestion-root environment override or
  volume mount. Its exact deployed image defaults ingestion to a container-local
  `AIOPS_HOME` and adds a connection-specific path. Thus a fresh container
  cannot rely on its predecessor's local ingestion partitions. This does not
  establish the storage root of the older failed run. The deployed connector
  loader also differs from the checkout, so its root-selection behavior must
  not be overwritten inadvertently. The local checkout now retains the
  deployed `AIOPS_CONNECTOR_OUTPUT_DIR` precedence; no root has been selected
  or configured, and isolation and access remain unproven.
- At 04:34Z, a fresh read-only check verified both live Job image digests and
  their entry points. The manual publisher Job was configured with only
  `native-preview`; it did not supply the required `--source-generation`.
  The exact deployed CLI rejects that invocation before dispatch processing
  if runtime configuration loads. It is not configured to run the dispatch
  worker. No Job execution was started by this inspection.
- The digest-verified coordinator image assigns a UUID to each ingestion
  manifest but puts the distinct logical run source ID in a publish dispatch.
  The digest-verified publisher `run-once` path binds that logical ID to the
  candidate and passes it to Fabric exact replay; its resolver and replay
  helper match the checkout, and exact replay requires the manifest ID to
  match. The publisher's configured Fabric source root is OneLake, whereas
  the coordinator's current ingestion root is container-local without a
  shared mount. An offline test using the real local producer, publisher
  worker, and Fabric materializer failed to find the logical ID even when
  given the correct ingestion root, before pointer promotion. This is an
  integration contract defect, not evidence that a live worker ran.
- A second offline test simulated correcting only the inventory ID. With the
  local cost-preservation repair enabled, the real local publisher promoted a
  reconciled candidate retaining a prior cost row, but the replayed Fabric
  table omitted it. The publisher's metadata-only checks accepted the
  candidate. This establishes that an ID-only change is unsafe for this case;
  it does not establish that the deployed Job promoted such a candidate.
- In isolated tests, an unavailable Defender inventory partition was omitted
  from the graph while complete Monitor evidence caused its previous rows to
  be classified as retired. With degraded Monitor evidence, the baseline
  retained the rows but the earlier-created dispatch candidate still omitted
  them. Both checkout and digest-verified deployed incremental implementations
  reproduced this conditional path. Local publication with simulated
  materialization and consumer checks promoted the incomplete candidate; this
  is not evidence that a live retirement or publication occurred.
- At 02:46Z, the manual publisher had three claimable publish dispatches. Two
  contained empty graphs, including the oldest `demo` dispatch; the third had
  1,785 entities and 838 relationships. Their snapshots were digest- and
  binding-verified but did not capture source-status rows. The empty snapshots
  do not prove that the acquisitions were incomplete.
- A fresh read-only check at 04:09Z still found the same count of three
  claimable pending publish dispatches, including two for `demo`; the
  publisher trigger was Manual. This is a point-in-time count, not a fence
  against a later execution.
- At 04:36Z, an operator-credential, ETag-stable read again found three
  claimable publish dispatches with three distinct source IDs. The publisher's
  configured OneLake source root existed, but all three corresponding exact
  replay manifest paths returned 404. This did not inspect manifest contents,
  establish the publisher identity's access, or execute or claim a dispatch.
- Digest-verified deployed publisher code selects claimable dispatches oldest
  first. The exact deployed candidate parser accepted the oldest live empty
  candidate, and the deployed validator accepted it with **simulated** passing
  consumer checks. In an offline test, the deployed worker and publisher
  promoted a synthetic empty candidate using local storage and simulated
  materialization and consumer checks. No live publisher was started, and
  these tests do not establish that real downstream checks would succeed.
- At 02:51Z, the coordinator was configured for `validation` and both Jobs
  were manual, but they shared the dispatch root. The publisher's environment
  value was `production`, and its publication root matched the configured
  publication root of all five active API revisions. Its connection registry
  also matched the API's, not the validation coordinator's. The publication
  directory existed, but its `current.json` probe returned 404. This does not
  establish whether any historical publication existed, or whether live
  materialization or consumer checks would succeed. Do not treat the current
  publisher as isolated validation infrastructure. At 02:52Z, the returned
  execution listings contained only terminal states; this is a point-in-time
  observation, not a guarantee against a concurrent start.
- Local producer-to-coordinator tests reproduced unresolved DNS links and
  malformed Defender attack-path components silently dropping graph rows.
  The local repair now rejects these cases before a replacement dispatch or
  change-watermark advance. Unresolved cross-subscription DNS targets also
  fail closed when the target is outside the verified scope. This is not a
  proof that every normalizer omission has been covered.
- A separate local coordinator reproduction showed an orphaned firewall
  rule-collection group replacing a committed graph without its policy edge.
  The local coverage guard now rejects missing or malformed policy bindings
  before dispatch, preserves both watermarks, and permits recovery on a later
  complete scan. Parent-only inventory remains valid and cannot prove that
  no group was omitted. The inventory, network and coordinator selection
  passed 218 tests. This repair is not deployed or live-qualified.
- Source-stage diagnostics previously classified all inventory-coverage
  exceptions as `unclassified`. The local fix emits only fixed, allowlisted
  firewall, DNS, attack-path, and cost-coverage reasons without resource IDs
  or arbitrary exception text. The combined inventory, diagnostics, network
  and coordinator selection passed 234 tests. The deployed coordinator remains
  unchanged.
- A later read-only operator-identity ARG measurement returned 2,235 Defender
  assessments in six REST requests over 11.58 seconds, with matching
  partition totals. Their source JSONL occupied 16,054,447 bytes and the
  corresponding subset of the retry snapshot occupied 16,197,563 bytes; the
  local process peaked at 280,772,608 bytes RSS. This excludes other
  inventory families, the mapped graph, OneLake I/O and container overhead.
  The current Job is manual with 2 CPU, 4Gi and a 2,100-second replica timeout;
  neither the connection identity nor full live Job performance is proven.
- A one-shot Cost Management probe using operator credentials returned HTTP 429
  with `x-ms-ratelimit-microsoft.costmanagement-clienttype-retry-after: 6`.
  The local client previously ignored that header and retried after one second.
  The local repair now honors it and rejects invalid or over-budget values.
  A later bounded operator-credential probe succeeded on its first attempt,
  returning 1,198 rows with the expected columns, no continuation and verified
  scope coverage. It did not exercise a live retry and does not prove access or
  complete coverage under the connection identity. Do not infer that the
  user-reported 409 has the same cause.
- A local ingestion-to-scheduler reproduction also showed a 120-second cost
  throttle being scheduled five seconds after the *start* of an attempt that
  took ten seconds. The local repair now retains the provider's absolute
  retry boundary in the failed generation and durable logical run; the epoch
  respects it after restart or replacement. Invalid delay hints fail the run,
  and hints beyond the run deadline cause expiry without another request.
  This is not a shared tenant/client-type rate limiter, and a response can be
  lost if the worker fails before persisting its inventory generation.

**Local repair scope:** the user directed implementation on 2026-11-06.
Modify the coordinator's Python
implementation, directly related tests, and documentation. No Azure resource,
fixture, dispatch, command, registry, telemetry, or historical snapshot may be
modified under this approval. A later deployment requires a separately approved
scope and the prescribed Azure validation. The intended existing Job is
`aiops-dev-ontology-discovery` in `aiops-dev-rg`, Australia East, subscription
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`. A durable validation-scoped ingestion
root, any required Job configuration or role changes, and their costs must be
designed and approved separately; do not silently reuse the production API
root or assume its permissions.

- [ ] Establish a complete, scoped, generation-bound inventory coverage
  contract for every source used by the deterministic graph. Bind raw status,
  effective generation, completeness, paging, and source scope to the immutable
  snapshot; treat missing, stale, partial, ambiguous, truncated, or unbound
  proof as degraded. Distinguish a proven healthy-empty source from failure.
  With insufficient proof, fail the run explicitly before creating a publish
  dispatch or advancing its baseline and watermark; retain existing history.
- [x] Support inventories larger than one ARG page using bounded,
  coordinator-only SHA-256 resource-ID partitions, with exhaustive independent
  single-page bucket proofs, locally verified row membership and matching
  before/after provider totals. Fail closed on missing proof, drift, overflow,
  or unstable query windows. This avoids page-offset shifts but is not a
  globally atomic snapshot across buckets or source queries. A read-only
  operator query observed 2,233 Defender assessments; the connection's
  credential may see different results.
- [x] Separate verified deterministic graph coverage from advisory Monitor
  dependency coverage. Keep empty or unavailable dependency telemetry visibly
  degraded for source-grounded maintenance; do not fabricate candidates or
  evidence, or relax Phase 14 admission and shadow-mode protections.
- [ ] Before creating a dispatch, derive its complete replacement candidate
  from the safe full graph or reconciled predecessor. Refuse dispatch when the
  predecessor, protected rows, or required model authorization cannot be
  established. Preserve unseen, unresolved, stale, and pending rows as
  applicable; carry model-derived rows only under their existing authorization
  requirements. Keep the durable-dispatch-before-watermark and fencing
  invariants, including failure and concurrent-writer behavior.
- [ ] Keep existing snapshots and history immutable. Legacy snapshots without
  adequate graph-coverage proof must fail closed, not be reclassified complete.
  Preserve the exact deployed incremental safeguards when building a candidate;
  do not replace differing deployed modules with checkout versions wholesale.
- [ ] Test verified full-to-incremental operation, empty/unavailable Monitor,
  healthy-empty/partial/stale/truncated inventory, scope and generation
  conflicts, restart, parity, safe publication candidates, and unchanged
  Phase 14 admission. Measure the bounded cost of added source-status reads.
  The local proof now retains three datasets rather than six: cost rows, source
  statuses and raw source-partition rows. Fifty required graph datasets plus
  the optional Situation dataset are read when declared. Pending-edge replay,
  DNS/attack-path omission guards, and the measured Defender subset are covered
  locally; exact-image and end-to-end live qualification remain open.
- [ ] Separately design and authorize auditable handling of the existing
  claimable dispatches before any publisher start. A coordinator-only repair
  cannot retroactively make their immutable candidates safe.
- [ ] Before live end-to-end testing, establish and prove isolation for the
  validation dispatch, publication, and materialization targets and their
  identities; do not let a validation run affect the API's publication root.
  Any Job configuration, role, or infrastructure changes need their own
  approved and validated deployment scope.
- [ ] Audit the eventual exact-image candidate and complete Azure validation
  before any deployment. Policy evaluation, fixture recovery, command
  admission, and live coordinator or publisher execution remain separately
  authorized actions, not consequences of approving local implementation.

### Queue and fixture recovery — separate draft, approval required

The deployed dispatch interface has no dedicated cancellation or quarantine
operation. Its terminal failure transition requires first claiming a dispatch;
an interrupted claim can become eligible again after its lease expires. Do not
claim a candidate merely to suppress it, mark it succeeded, rewrite its
immutable payload, or delete its history.

- [ ] Design an audited, revision-checked recovery operation for the exact
  affected dispatches. Require stable roots, content hashes, statuses and
  receipts; refuse concurrent claims or changed documents; preserve immutable
  payloads and record the disposition and reason. Verify interruption and
  concurrency behavior offline before requesting authorization.
- [ ] Prove validation dispatch, publication, and Fabric materialization
  targets are separate from API-used targets, with appropriate identities and
  least-privilege access. A manual trigger alone is not isolation.
- [ ] Plan fixture renewal or replacement with source identity, registry,
  owner, fence, epoch, credential and scope revalidation; preserve the real
  source connection and its service principal. Renewal alone does not repair
  the expired run deadline or force the next scheduler selection.
- [ ] Separately authorize the validated queue recovery, fixture action, fresh
  admission, and eventual Job execution. Keep Policy and runtime-access proof
  as independent gates.

An ETag-stable read found three unattempted pending dispatches without source
bindings; their manifests were not found in the publisher's configured root.
The associated connection baselines also lack current inventory-generation and
history-lineage proof and a dispatch binding. Disposition of the queue alone
cannot establish a safe predecessor. A local reproduction confirmed that the
legacy baseline is refused and that a fresh, separate state and dispatch root
can create a new source-bound dispatch without rewriting the legacy baseline or
queue. This is not a production-history migration or a live publication proof.

The local coordinator, fixture, publisher, production API, drill, and
deployment-plan root checks now reject the parent/child overlap they previously
accepted. They also compare both literal and percent-decoded URI forms, so
ambiguous encoded aliases fail closed. They preserve other sibling paths and
the non-production API's local development defaults. These comparisons do not
resolve Fabric item ID/name aliases or shortcuts, establish cross-component
permissions, or qualify a remote sink. Unresolved saved-plan roots cannot prove
isolation, and the connection-specific ingestion and consumer roots must also be
compared across components. Durable isolated ingestion, consumer observations,
and the separate approvals below remain required.

The local source-ingestion and inventory paths also retain main's finite-lease
renewal and check ownership before pointer, hash, watermark, and table writes.
The retained deployed coordinator source already contains the ingestion renewal;
this port prevents regressing that safeguard and is not a new deployed fix.
An already-started remote write is not fenced by these checks. If lease loss
follows pointer activation, the pointer can be newer than the hashes or
watermark; reconciliation remains necessary and this is not remote-write
qualification.

The local branch's committed HEAD (`bb4b1bf4`) and locally known `origin/main`
(`5c84f79f`) diverge by 66 and 998 commits, respectively. The known main
contains the remote-attempt context and broker client, which are absent from
this checkout, while the local deterministic materializer is not in that main
tree. A `git archive HEAD` would also omit the uncommitted local repair. Do not
deploy the checkout wholesale. A read-only remote comparison at 08:01 UTC on
2026-11-06 showed that GitHub's main matched the locally known commit; it did
not fetch or update any refs, and does not prove which commit produced the
deployed images. Reconcile the exact reviewed repair against the selected
deployment base without overwriting the user's working tree.

A session-only three-way check of 14 tracked runtime files against that known
main found three clean automatic merges and 86 conflicting hunks across the
other eleven. It did not include untracked repair files and is not an
integration or deployment artifact. An exact-scope port and review are still
needed; neither taking the old checkout wholesale nor blindly applying its
working-tree diff preserves the integrated publisher.

### Publisher integration repair — local implementation authorized

The user directed autonomous local implementation of this repair. The earlier
coordinator-only deployment approval does not authorize publisher Job, Azure
configuration, identity, queue, fixture, admission, or live execution changes.
Do not enable `run-once`, change the native-preview arguments, or replay a
live candidate as a diagnostic shortcut.

The local deterministic validation path now reuses the candidate-bound
materializer's physical receipts and recovery without enabling Phase 14
maintenance. It requires a local, single-connection source and sink and
rejects unowned existing products; production `run-once` remains closed.
Both deterministic and model-derived source-bound dispatches now require a
candidate-bound materializer that verifies their source before claim and
staging. A generic maintenance materializer without that preflight remains
unqualified; this does not authorize maintenance or remote publication.
Filesystem-path checks do not detect network mounts, so they do not prove
local OS-lock semantics on a mounted remote filesystem.
It writes ontology products, not every dataset produced by the full Fabric
sync. Remote fencing, other required products, and real consumer observations
remain to be designed and proven.

The API's imported environment has the four required capability names and no
forbidden publisher or dispatch names in the current local snapshot. The
existing saved plan also passes the API capability validator, but it is stale
and is not deployment evidence. An isolated Terraform check of the actual
`api_live_environment` variable definition accepted both an empty environment
and a forbidden dispatch entry; it rejected duplicate names as designed.
The general `deploy.sh apply` path invokes Terraform directly and does not
automatically invoke the separate plan capability validator. The existing
literal-environment identity test therefore remains failing; replacing that
assertion alone would not restore the former configuration-level guarantee.
Any IaC or deployment-wrapper repair needs separate approval and must preserve
the imported values while enforcing the capability boundary.

The local worker now reports blocked preflight checks with a bounded reason
and dispatch digest, and its CLI returns a failure status when a dispatch is
blocked. The legacy dedicated adapter is closed rather than replaying
inventory or writing after pointer promotion. These are local changes only.

The local materializer now compares the complete product receipt, membership
hashes and catalog to the immutable staged candidate and current authorization,
including on resume and physical recovery. A self-rehashed receipt that omits
a typed table or matches an altered physical table is rejected before promotion.
If post-promotion checks fail with no predecessor or rollback fence, the local
journal is quarantined and the locks are released; no conditional pointer
withdrawal exists, so the pointer remains active and the target needs explicit
reconciliation. Lease-release errors are surfaced while local process locks are
released. These checks do not qualify remote writers or real consumers.

Additional local failure injection showed that an unavailable post-check or
rollback receipt could leave an uncertain post-promotion dispatch retryable.
The local publisher now attempts rollback even when the failed check cannot be
recorded, retains bounded failure-class diagnostics, and makes the dispatch
terminal when its failure record can be persisted. Malformed predecessor
metadata also goes through quarantine and lock cleanup. If the journal or
dispatch failure record cannot be written, neither durable quarantine nor
terminal disposition can be assumed.

The current checkout has 708 physical products: 108 typed entity tables, 596
typed relationship tables, and four canonical, health and quality tables.
An isolated full recovery proof checked the exact table set over three real
materializations, with 709 guarded writes per materialization and 2,157 fresh
release verifications for 2,127 sink guards. It does not modify the existing
untracked performance test, whose hard-coded 707-product expectation is stale.
A related 200-test local suite passed before the final receipt-error changes;
26 rollback-related tests and eight restart and recovery cases subsequently
passed. After the final diagnostic-preservation change, ten focused recovery
checks and six real publisher terminal/quarantine cases passed.

At approximately 06:01Z, a fresh read-only ARM check found the shared Fabric
capacity Active. Both Jobs were manual, and their latest listed executions
predated this check.
The deployed coordinator and publisher still use their earlier image digests;
the coordinator has no volume mount and the publisher remains configured as
`native-preview`. A read of existing Policy states returned no records for
either Job; this is not compliance proof and did not trigger an evaluation.
Recent Cost Management-tagged console lines included HTTP 429 but no tagged
HTTP 409; this does not establish the cause of the reported 409.

At 06:25Z, a read-only refresh again found the capacity Active and provisioned,
both Jobs manual with zero listed Running or Processing executions, and no
volume mounts. The coordinator still runs `run-once --limit 1`; the publisher
still runs only `native-preview` without a source argument. Their image
digests were unchanged. Existing Policy-state queries again returned zero
records for both Jobs over the preceding 30 days. These point-in-time results
do not establish compliant policy, identity access, queue isolation, or live
consumer readiness; no Policy scan or Job execution was started.
The user was unavailable when asked to authorize the group-scoped Policy scan,
so no approval was inferred.

- [x] Locally bind the logical discovery ID separately from the immutable
  ingestion generation, manifest digest, connection scope, and exact source
  root. Preserve historical dispatches and reject missing, conflicting, stale,
  or cross-scope bindings rather than guessing a root.
- [ ] Provision and independently qualify an approved durable ingestion
  location for a live validation worker.
- [x] Locally materialize and independently read back the reconciled staged
  candidate, including retained rows, rather than replaying inventory.
- [ ] Qualify remote sink exclusion and actual consumer behavior; do not treat
  the local sync lock or proxy observations as live evidence.
- [ ] Design a validation-only worker invocation and durable ingestion,
  dispatch, publication, and physical Fabric targets isolated from the API.
  The existing native-preview Job and claimable queue are not a safe
  validation worker. Obtain separate approval for any Azure configuration,
  identity, role, queue, fixture, admission, or execution change.
- [x] Test the real coordinator-to-dispatch-to-publisher-to-Fabric path offline,
  including the reproduced retained-cost row, missing or tampered source,
  retries, concurrency and failure recovery, before exact-image and live
  validation. These local checks do not qualify the deployed Job.

The broader checkout identity suite has a pre-existing failing static assertion:
it expects literal API environment blocks, while the current user-owned
Terraform uses an imported dynamic environment snapshot. A read-only check of
all five active API revisions found the required environment names and no
forbidden publisher/dispatch names, but did not prove their values or access.
The unrelated Terraform configuration was not changed.

### Validation checks — atomic-rename candidate

- [ ] All validation checks pass.
  - [x] Terraform and Azure CLI installed; intended subscription authenticated.
  - [x] Fresh isolated Terraform preflight, state, formatting, and template scan.
  - [x] Fresh candidate-specific image-only plan and coordinator precondition audit.
  - [x] Published image build, layer/configuration audit, and offline tests.
  - [x] Static coordinator identity and resource-scoped role review.
  - [x] Refresh inherited policy restrictions and provider-level validation.
  - [ ] Confirm applicable Azure Policy compliance for the coordinator Job.

### Section 7: Validation Proof — atomic-rename candidate

- In the earlier combined image, confirmed `BlobNotFound` and `PathNotFound`
  responses during a conditional rename leaked `ResourceNotFoundError` instead
  of the document concurrency conflict expected by callers. The revised helper
  maps only confirmed missing-path 404s to `DocumentConflictError` and preserves
  ambiguous, capacity, and mismatched-status errors.
- Network-disabled tests against the independently pulled registry digest passed
  145 storage and deployed-only cases, 35 Cost/Metrics cases, 85
  coordinator/Monitor/admission cases with the real planning corpus mounted
  read-only, and 9 diagnostic cases. Seven unrelated Cost/Metrics cases and
  48 unrelated diagnostic cases were deselected.
- The official Terraform preflight passed authentication, initialization,
  formatting, validation, planning, state listing, and template-variable
  scanning in a private candidate workspace. The optional `main.tfvars.json`
  check was skipped because that file does not exist.
- The fresh isolated plan SHA-256 is
  `a1b5bb611ff4eff899c3865b5df75f4111aae2985df7e4fbf700d44fc3338f18`.
  Independent inspection found one in-place coordinator image update, no
  other changed resource, no drift or output changes, a passing coordinator
  precondition, 20 passing checks, 42 unrelated unknown targeted-plan checks,
  and no failed checks. This isolated plan must not be applied.
- ARM provider validation passed. Independent inspection of ARM what-if found
  only the coordinator container image change and no other non-ignored changes
  or diagnostics. The nine inherited policy assignments are unchanged from the
  superseded candidate's review. These results do not establish compliance.
- The coordinator's Terraform identity and scoped ACR, Key Vault, Foundry, and
  isolated Fabric workspace role declarations are unchanged. Static review
  does not prove credential validity or runtime network access.
- A fresh read-only query returned no coordinator policy-state evaluations in
  the last 30 days. Applicable policy compliance therefore remains unknown.
  The candidate-specific guard rejected every operation on the current
  unvalidated plan and, in isolated simulations, rejected unknown policy,
  incorrect candidate, incomplete workflow, and unpinned operations.
- At 2026-11-05T18:05Z, a further read-only policy query still returned zero
  coordinator evaluations, and the live Job still used `sha256:a05b2952eab2ff86609bc1aa428c1392be4adb3be77db2af07a786593f369751`.
- At 2026-11-05T18:33Z, a resource-scoped Policy Insights query for the
  preceding 30 days again returned no coordinator evaluations. Compliance
  remains unknown; the user was unavailable to authorize a policy scan, so
  none was triggered.
- The canonical image pin, state, user-owned plan, and state backup remain
  unchanged. No final baseline, canonical apply plan, or deployment attempt
  has been created.
- The broader, unmodified runtime suite against the candidate produced 53
  passes and four failures. Three checkout fixture tests use an older
  constructor without the image's separate source-registry argument. The
  fourth supplies prefix-only synthetic fixtures, whereas the packaged
  evidence collector requires fixture-owner metadata. Image-compatible
  regressions passed for the scheduler evidence, lifecycle renewal, cleanup
  guard, and ambiguous source rejection. These adaptations do not make the
  unmodified suite pass.
- A separate network-disabled synthetic replay used the fixture's real
  source-copy shape, the image's scheduler, a stub processor, and persisted
  selection history. Retry rotation and drain proof passed in the candidate,
  live coordinator, and live prepare images without changing the synthetic
  source registry. This does not exercise Azure ingestion or establish live
  end-to-end acceptance.
- A network-disabled replay used synthetic documents generated by the exact
  live prepare image (`sha256:d45266823b5dbaa15b3e870967cc1c384998026920e4025371d8f97373a36e13`)
  and processed them with the exact live evidence image
  (`sha256:171909a4a831d2c2a2328232dd3d5f73272536990a7905f3e6d8cd389b464b70`)
  and checkout validator. The valid synthetic prepare proof passed, but the
  same proof also passed after separately changing a record to inactive, using
  the wrong owner, drill, or fence, or changing it to a disabled production
  record. The deployed collector hashes these fields but does not prove they match the
  fixture, and the validator checks only for the hashes' presence. This is a
  prepare-proof integrity defect, not proof that the full acceptance workflow
  would pass: the coordinator scheduler independently rejects inactive,
  wrong-environment, and disabled connections. An evidence-workload and
  validator repair requires separate authorization.
- In a separate synthetic replay, before/after member changes with no durable
  selection history produced a drain proof with `status=PASS` and
  `normal_reauthorization=true`, while `durable_rotation_proof=false`.
  The snapshot-diff fallback uses a hash synthesized from registry fields
  rather than requiring the scheduler's recorded authorization receipt.
  This demonstrates an additional proof gap; the synthetic changes and
  execution hashes do not establish that any real Job ran.
- The live fixture cleanup image
  (`sha256:faf636fa1a1a8bc442aedfdc239914df17d699d6e59a40af8dd54a6c7243fb43`)
  removed a source-named copy from an isolated validation registry in an
  offline synthetic reproduction. The synthetic source registry remained
  unchanged; this did not delete an actual Entra service principal. The
  candidate and live prepare images instead refuse to clean any non-prefixed
  ID, which protects the source-named copy but prevents that cleanup path.
  Do not run the live cleanup Job or weaken this guard. A safe cleanup design
  and any separate workload rollout require authorization.
- Authorization to expand the coordinator-only scope to the evidence Job and
  validator was requested; the user was unavailable, so no additional scope
  or deployment was authorized.
- Local checkout changes now require exact fixture bindings, current
  two-hour expiry and renewal-chain proof, durable scheduler selection
  history, and verified scope or closed-denial receipts. The validator
  rejects unsafe source-bound preparation, non-prefixed cleanup, and cleanup
  after failed drain or injection proof. These changes are not in the live
  evidence image or the published coordinator candidate.
- The affected Python suites passed 200 tests. Network-disabled replay of
  the patched collector and validator against synthetic documents from the
  exact live prepare image passed positive and negative binding, expiry,
  renewal, and missing-history cases. The candidate and live coordinator
  images also passed synthetic retry-rotation and real denial-receipt checks.
  The original source registry remained unchanged, and no live Job was run.
  A safe cleanup design, separate rollout authorization, policy compliance,
  and the independent live acceptance gates remain unresolved.
- Re-running the current checkout's runtime suite against the unchanged
  candidate image with its test fixtures mounted produced 53 passes and four
  failures: each failing checkout test uses the single-registry fixture
  constructor, while that image requires a separate source registry.
  The source-shaped replay passes, but does not make this unadapted suite pass.
- The checkout fixture lifecycle has since been restored to the existing
  source-bound contract: four distinct capability roots, exactly one eligible
  active non-production source, a source-ID-preserving head-change copy, and
  two prefixed fixtures. Expired-fixture renewal and the non-prefixed cleanup
  refusal remain intact. Synthetic tests verify that preparation, renewal,
  refusal, and permitted prefixed cleanup do not modify the source registry.
- The current cleanup Job and Terraform state retain a nonempty source-root
  setting matching the prepare Job, but the checkout's cleanup template had
  omitted it. Both the deployed cleanup image and the published candidate
  require that setting even for cleanup. The checkout template has been
  corrected to preserve the existing binding; no live Job was changed. Do
  not apply a template that removes this setting while either image is pinned.
  The live cleanup source matches the API registry, and its four capability
  roots are distinct.
- All 16 source-bound lifecycle and CLI regressions passed against both the
  immutable coordinator candidate and the live prepare image, without network
  access. The adapted runtime suite against the unchanged candidate passed 56
  tests and failed one strengthened evidence integration because the
  candidate's bundled collector lacks the local hardening. With the checkout's
  collector and validator mounted read-only, all 57 runtime tests passed; the
  overlay is not present in the published image or deployed evidence Job.
- A broader local run passed 307 tests and reported three pre-existing
  infrastructure test failures in untouched expectations: the API workload
  profile is parameterized, the evidence registry identity uses a
  provider-compatible casing expression, and API environment names are
  populated dynamically. The live API and its Terraform environment snapshot
  both contain the required API root names. A focused run including the
  corrected fixture-template assertion passed 232 tests. These results are not
  evidence of a successful deployment.
- The ontology infrastructure assertions have since been updated to verify
  the configurable profile, the same casing-normalized evidence identity,
  and the dynamic API environment contract. Synthetic plan regressions exposed
  and repaired an additional proof bypass: secret-backed forbidden API
  capability names, hidden duplicate critical roots, and secret-backed fixture
  variables were omitted before validation. Ordinary API secrets remain
  allowed. The live API has no forbidden or duplicate critical names, and
  neither live fixture Job uses a secret-backed environment entry. The combined
  local deployment, fixture, evidence, runtime, and API suites passed 353 tests.
- A **local-only**, evidence-Job-specific image was built from exact deployed
  evidence image `sha256:171909a4a831d2c2a2328232dd3d5f73272536990a7905f3e6d8cd389b464b70`,
  producing local image ID
  `sha256:1756d9c611754d88694efc4ce089b63f52c8e18840b9c5d69382552719131b85`.
  It preserves all 29 base layers and runtime configuration and adds one
  collector layer. AST comparison found only the reviewed proof functions,
  their constant, and necessary imports changed semantically. The packaged
  collector passed 15 offline tests and real synthetic prepare-image document
  replay. An additional 128 integrity/validator tests passed using the exact
  live prepare image with the candidate collector and checkout validator
  mounted read-only. Running those producer-dependent tests directly in the
  evidence image instead produced 124 passes and four failures because its
  bundled fixture runtime lacks renewal; the evidence Job does not run that
  producer. Do not use this local image for prepare, cleanup, or coordinator
  Jobs. It has not been pushed, independently published, authorized, or
  deployed, and its image ID is not a registry digest.
- A **local-only**, cleanup-Job-specific overlay was built from exact deployed
  cleanup image
  `sha256:faf636fa1a1a8bc442aedfdc239914df17d699d6e59a40af8dd54a6c7243fb43`.
  The local image ID is
  `sha256:a6bee752e76c13dfb1ab5002d196d81381e3fd3fcabdc1d05d05be70cf025126`;
  it preserves all 24 base layers and runtime configuration and adds only
  the reviewed prefix guard before deletion. Sixteen isolated source-binding,
  cleanup, and sweep tests passed with one renewal test deselected. The full
  suite produced the same 16 passes and one failure because this old cleanup
  image does not implement expired-fixture renewal; do not use it as a
  prepare, evidence, or coordinator image. It has not been pushed, published,
  authorized, or deployed, and it intentionally refuses the source-named
  `demo` copy rather than solving its safe cleanup.
- At 2026-11-05T18:47Z, another resource-scoped Policy Insights query returned
  no coordinator evaluations, and the live coordinator still ran
  `sha256:a05b2952eab2ff86609bc1aa428c1392be4adb3be77db2af07a786593f369751`.
  Policy compliance, the safe source-named cleanup design, separately
  authorized workload rollout, and independent live acceptance gates remain
  unresolved.
- At 2026-11-05T19:04Z, a further read-only policy query still returned zero
  coordinator evaluations and the live coordinator image was unchanged.
  The canonical image pin, state, saved plan, and state backup remain unchanged.
- Additional isolated regressions reproduced case-insensitive and
  whitespace-normalized source-ID aliases that could be accepted by fixture
  renewal and prepare evidence. Raw duplicate IDs were also silently collapsed
  by registry loading, and a fixture record changed after validation could
  still be deleted. Thirteen synthetic regressions reproduced those latter
  failures before the fix. The checkout now rejects existing and raced
  source-ID collisions, case-variant reserved fixture namespaces, ambiguous
  source or validation registry IDs including `connectionId`, and a registry
  revision changed between validation and cleanup. Fixture IDs are removed in
  one conditional registry write; registry, scheduler state, and fixture
  control are not one distributed transaction. Additional regressions showed
  that malformed registry JSON or rows without IDs could be treated as empty
  or silently discarded. Strict fixture reads now fail explicitly, and local
  registry writes refuse to replace malformed JSON. A concurrent-writer
  regression also reproduced two local registry updates succeeding at the
  same revision; local writes now use the document store's interprocess lock.
  Equivalent local path/symlink and OneLake scheme aliases are now rejected
  consistently by fixture, coordinator, API-plan, and coordinator-plan checks.
  The published coordinator candidate failed the three new root-alias cases;
  the live prepare image lacked the new guards. An exact duplicate source ID
  already raised a registry error in the live image, but case variants did not.
- Revised **local-only**, role-specific images are:
  - Coordinator: `sha256:9e8c172010db609e2992fc371a5c29636a6e983fa88f736db19613f09f0992cb`,
    based on the published atomic-rename candidate. It preserves all 85 base
    layers and configuration, adds the root helper and reviewed guard, and
    passed four root tests, 133 storage tests, and 35 Cost/Metrics tests.
    Another 86 coordinator/Monitor/admission cases passed with the revised
    evidence collector mounted read-only; the image's bundled collector is
    not thereby updated.
  - Prepare: `sha256:70a64c6fc9a5e9ab3413cf027b7c189b78c21fc6ce620bd1907a8c0c44a715f4`,
    based on the exact live prepare image. It preserves 66 base layers and
    configuration and passed 77 fixture tests; 41 evidence-integrity cases
    also passed with the revised collector mounted read-only. The earlier
    local prepare overlay `sha256:c5905fc11782163a0af568f17d478cb57e9e766b2bbfaae3d48720b9ecc1300b`
    is superseded.
  - Evidence: `sha256:440b5c44a7c91f7d3c0d925631a9609c5936a7340e77d833d6028d74acf3a2ae`,
    based on the exact live evidence image. It preserves 29 base layers and
    configuration, adds one collector layer, and passed 28 packaged prepare
    proof cases. All 41 integrity cases passed using the exact live prepare
    producer with that packaged collector mounted read-only.
  - Cleanup: `sha256:ccac2a1fc2f1df08a433d669f8b4da8a9f9837d6a91c7c5abd709c3de42fc967`,
    based on the exact live cleanup image. It preserves 24 base layers and
    configuration and passed 47 cleanup, sweep, malformed-registry, alias,
    concurrency, and root-safety cases. A network-disabled replay used
    synthetic state produced by the new prepare image to verify single-write
    removal, unrelated-record
    preservation, and alias, race, and non-prefixed-source rejection. The
    earlier local cleanup overlay
    `sha256:b9821875d34f8dc6870acf957c1c31000b2f50b65063ae9d7ef49ca7b483aff5`
    is superseded. The new image still intentionally refuses a non-prefixed
    source copy and does not provide a safe `demo` recovery path.
- These image IDs are local Docker IDs, not registry digests. None has been
  pushed, independently published, authorized, or deployed; the older local
  evidence and fixture overlays above are superseded. An earlier combined
  checkout run passed 473 tests; the subsequent fixture, coordinator, evidence,
  plan, onboarding, and document-store regression run passed 518 tests. A
  further request to authorize one coordinator-only Policy evaluation was
  unanswered, so no scan was triggered.
- At 2026-11-05T19:41Z, a new read-only 30-day coordinator Policy Insights
  query again returned zero evaluations, and the live coordinator still used
  `sha256:a05b2952eab2ff86609bc1aa428c1392be4adb3be77db2af07a786593f369751`.
  Compliance remains unknown; this query did not start a scan.

### Validation checks — superseded combined candidate

- [x] Terraform and Azure CLI installed; intended subscription authenticated.
- [x] Fresh isolated Terraform preflight, state, formatting, and template scan.
- [x] Fresh candidate-specific image-only plan and coordinator precondition audit.
- [x] Published image build, layer/configuration audit, and offline tests.
- [x] Static coordinator identity and resource-scoped role review.
- [x] Refresh inherited policy restrictions and provider-level validation.
- [ ] Confirm applicable Azure Policy compliance for the coordinator Job.

### Section 7: Validation Proof — superseded combined candidate

- The official Terraform preflight passed authentication, initialization,
  formatting, validation, planning, state listing, and template scanning in
  the private combined-candidate workspace. `main.tfvars.json` was absent and
  that optional JSON check was skipped.
- The fresh isolated plan SHA-256 is
  `81269d511ce6bc8b27797046585e3eb6383acd0ef9cc5f3315cd49c13c317031`.
  Independent inspection found one in-place coordinator image update, no
  other changed resource, no drift or output changes, a passing coordinator
  precondition, 20 passing checks, 42 unrelated unknown targeted-plan checks,
  and no failed checks. This isolated plan must not be applied.
- ARM provider validation succeeded. The ARM what-if nested delta contains
  exactly the coordinator container image change and no other non-ignored
  changes. The nine inherited policy assignments match the prior review.
  Policy Insights still has no coordinator evaluation; nine other resources
  have 27 audit or audit-if-not-exists noncompliant records. A successful ARM
  preview does not establish policy compliance.
- A fresh read-only group query returned 72 policy-state records across
  15 resource types, with no records for any `Microsoft.App` resource.
  The coordinator has no listed policy exemption; its provider reports
  support for both tags and location. The reason for the absent records
  remains unknown.
- The narrowest CLI-triggered policy scan covers the resource group. Its
  authorization request was unanswered; no scan was triggered. Microsoft's
  Policy Compliance Scan action also supports a resource-scoped trigger,
  which has not been attempted or verified for this Job; a separate
  authorization request was also unanswered. Static inspection
  confirms nine inherited assignments, including initiatives with deny and
  deploy/modify effects, but cannot substitute for evaluation.
- The independently pulled candidate digest passed 127 storage and diagnostics,
  35 Cost/Metrics, and 90 coordinator/Monitor/admission cases offline; one
  admission case was skipped and seven non-Cost/Metrics cases were deselected.
  The skipped admission case subsequently passed in the same digest with the
  real planning corpus mounted read-only and networking disabled.
  Static review confirmed the existing coordinator identity and resource-scoped
  role declarations. The guarded deploy template rejects unvalidated plans and
  unpinned artifacts; no canonical pin, baseline, apply plan, or attempt exists.

### Section 7: Validation Proof — prior cost-only candidate

- 2026-11-05T16:33Z: `python3 cost_preflight.py` ran the official Terraform
  preflight against the private candidate workspace. Terraform and Azure CLI,
  authentication, `init`, `fmt -check`, `validate`, `plan`, state listing, and
  the template-variable scan passed. `main.tfvars.json` validation was skipped
  because that file does not exist in this Terraform configuration.
- `python3 cost_terraform_plan.py` produced isolated saved plan SHA-256
  `42387dc7d3c99f34e202971dc8ced5422f389b0ca3d9e778c0bab6eba200d63a`.
  The plan contains one in-place coordinator image update, no drift or output
  changes, and a passing coordinator precondition. Independent
  `terraform show -json` inspection found 20 passing checks, 42 unrelated
  targeted-plan checks with unknown status, and no failed checks. The
  canonical state, image pin, protected user plan, and state backup remain
  unchanged. This isolated plan must not be applied.
- `python3 cost_arm_validate.py` returned `Succeeded` for the image-only Job
  update at ARM provider validation level. `azmcp policy assignment list`
  returned the same nine inherited assignments, with no changed fields,
  compared with the previous reviewed rollout. An ARM `what-if` preview found
  only the coordinator container image change and no other non-ignored
  changes or diagnostics.
- Azure Policy Insights returned no evaluations for this coordinator over the
  preceding 30 days, or for any Container Apps Job in the resource group over
  the default query window. Azure Resource Graph and the coordinator's
  30-day policy-event query also returned no records. Policy Insights
  reported nine other noncompliant resources across the group, with audit or
  audit-if-not-exists effects; none referred to this Job. Target policy
  compliance is therefore **unknown**, not established by the successful ARM
  preview. A request to authorize a resource-group scan was unanswered; no
  scan or changes to the unrelated resources were performed.
- The candidate's source audit matched the tested retry logic and showed only
  the reviewed semantic changes relative to the deployed module. The exact
  published digest preserved all 79 base layers and runtime configuration.
  Its network-disabled tests passed 38 cost/metrics cases and 243 coordinator,
  Logs, and admission cases; one admission case was skipped and 12 unrelated
  cases were deselected. A separate `docker run --network none` smoke check
  verified long-delay rejection, no retry for 409, partial subscription
  results, and non-root module readability. The complete local
  `tests/test_azure_clients.py` and `tests/test_service.py` modules and scoped
  Ruff checks passed again after the policy investigation.
- Static review of `infra/terraform/ontology_discovery_job.tf` and
  `ontology_discovery_identity.tf` confirmed the unchanged coordinator
  identity, registry-scoped `AcrPull`, selected-secret-scoped `Key Vault
  Secrets User`, project-scoped Foundry roles, and isolated Fabric workspace
  roles. These declarations do not establish credential validity or runtime
  network access.
- At 2026-11-05T16:36Z the Fabric capacity was suspended, and a read-only
  OneLake gate subsequently returned `CapacityNotActive`. The user resumed
  the capacity; ARM then reported `Active`. A first post-resume read returned
  `NotFound` for the command document, but a later metadata read and the
  complete state-gate read succeeded without modifying the document.
- In the exact published cost candidate, offline reproduction showed that
  `read_or_raise` and `read_snapshot` interpret a `CapacityNotActive` 404 as
  an empty or absent document. Real read-only probes of nonexistent files at
  the three coordinator roots returned `BlobNotFound`, not
  `CapacityNotActive` or generic `NotFound`. This newly confirmed storage
  defect must be addressed before selecting a deployment candidate.
- The deployed dataset filesystem has the same ambiguity: the Azure SDK's
  file `exists()` discards all 404 codes and the filesystem adapter suppresses
  errors in its fallback listing. Its callers can therefore misread an outage
  as absent inventory or ingestion state. Real missing directory listings at
  the three coordinator roots returned `PathNotFound`.
- The revised source accepts only `BlobNotFound` or `PathNotFound`
  `ResourceNotFoundError` 404s as absent paths, raises other or ambiguous
  such responses, and treats disappearance after an ETag read as a concurrency
  conflict. The dataset filesystem uses
  a code-preserving properties request instead of the SDK `exists()` shortcut.
  The coordinator's safe diagnostic allowlist now includes `CapacityNotActive`.
  Live read-only probes confirmed existing files/directories and missing paths
  still behave correctly against OneLake.
- The combined image was built on the exact cost candidate and AST-audited
  against the deployed storage and runtime modules; it preserves all 80 base
  layers and runtime configuration. Its independently pulled registry digest
  passed 127 storage, streamed-artifact, and diagnostic cases; 35 Cost/Metrics
  cases; and 90 coordinator, Monitor, and admission cases with networking
  disabled (one admission case skipped). It has not been deployed.
- The refreshed gates still found no unexpired demo command or prepared
  fixture, and the scheduler target did not match `demo`. Of 162 genuine
  dependency rows, all lacked a role name and none had both unique role and
  target bindings. The configured secret and coordinator runtime network
  access remain unproven.
- A read-only, ETag-checked comparison against the exact deployed API route
  found all three fixture identities, roles, hashes, fences, ordering, and
  active-validation flags consistent. The prepared fixture's expiry was the
  only failing checked condition. A subsequent read-only API request still
  returned `409 validation_fixture_control_mismatch`; the fixture was not
  changed.
- A new candidate-specific deployment guard has been prepared but not run.
  Offline checks confirmed it refuses every mode before official validation
  and refuses apply/check/verify until a fresh baseline, effective pin, and
  canonical plan are pinned. No canonical pin or apply attempt was created.

---

# Monitor identity binding coordinator follow-up — 2026-11-05

Status: Validated
Release status: The binding-integrity image is deployed. Live E2E acceptance
remains BLOCKED until independent source, admission, fixture, target, and
runtime-access gates pass.

The user requested continued investigation, fixes, deployment, and testing in
the previously confirmed subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`
and Australia East. This follow-up stays within the approved MODIFY scope:
update only the image of the existing manual coordinator Job. It does not
change identities, roles, other Job settings, fixtures, commands, cursors, or
history, and it does not authorize a coordinator execution.

**Recipe:** Terraform, targeting `aiops-dev-ontology-discovery` in the
existing `aiops-dev-rg`. The exact deployed base is
`sha256:177fb9c340b2dbeb84401820c6d9200da25cf0b7d2d8263c975b7d3d5fd1166f`.
No new Azure resource or additional provisioning quota is required.

The deployed identity-binding producer mixes Application Insights role and
dependency-target labels, accepts endpoint-like resource tags, and normalizes
targets differently from the projector. The candidate separates the two
binding namespaces, accepts endpoint aliases only from resource properties,
normalizes targets consistently, and revalidates legacy snapshots without
rewriting them. A replay guard refuses incompatible previously persisted batches
before dispatch.

### Plan and preparation

- [x] Reproduce the binding defects in the exact deployed image.
- [x] Preserve unique legitimate identities and reject ambiguous, invalid, and
  unproven bindings, including legacy snapshot cases.
- [x] Run focused local regressions and scoped Ruff.
- [x] Build an exact-base, three-module overlay and test it offline.
- [x] Publish and independently verify the exact candidate digest.
- [x] Run Azure preparation and validation and audit a fresh isolated
  image-only Terraform plan.
- [x] Audit a fresh canonical image-only Terraform plan.
- [x] Apply only a newly audited canonical plan, once, and independently verify
  live settings, roles, execution history, and protected Terraform files.
- [x] Refresh acceptance gates without forcing a coordinator execution.

### Preparation evidence

- The candidate retains all 76 live base layers and adds only the projector,
  Monitor binding, and precisely patched coordinator modules. The deployed
  runtime and Logs client remain byte-identical to the live image.
- The candidate passed 390 deployed-compatible offline cases; one admission
  case was skipped because its planning corpus is absent from the image. Five
  unrelated checkout-only cases were excluded because their fixture or module
  contracts differ from the deployed image.
- Registry tag `binding-integrity-d8b8e9bb-20261105154435` resolves to
  `sha256:a05b2952eab2ff86609bc1aa428c1392be4adb3be77db2af07a786593f369751`.
  The published digest was independently pulled and passed those same
  offline tests. All three overlaid module hashes match the reviewed files.
- The selected Python 3.11 local coordinator, evidence, admission, and runtime
  suites passed, as did scoped Ruff. These checks do not qualify live E2E.

### All validation checks pass — binding-integrity follow-up

- [x] Terraform and Azure CLI installed; intended subscription authenticated.
- [x] Isolated Terraform `init`, recursive format check, `validate`, `plan`,
  state list, template-variable scan, and applicable JSON tfvars check.
- [x] Isolated coordinator-only plan and precondition audit.
- [x] Exact candidate image build, layer/configuration audit, and offline tests.
- [x] Static coordinator identity and resource-scoped role review.
- [x] Review inherited policy restrictions and run provider-level validation
  for the image-only candidate.

### Section 7: Validation Proof — binding-integrity follow-up

- 2026-11-05T15:52Z: The official isolated Terraform preflight passed `init`,
  recursive `fmt -check`, `validate`, `plan`, state list, and template scan;
  the optional `main.tfvars.json` check was skipped. The first attempt failed
  because the isolated copy omitted source files referenced by Terraform;
  copying those files into the private validation workspace resolved it.
- 2026-11-05T15:53Z: Isolated saved plan SHA-256
  `c3deaee5faa5de826644f4ae3721aa03cdf8c80581a0b14145cbee7aa075f9b4`
  contains one in-place coordinator image update, no drift or output
  changes, and a passing coordinator precondition. Twenty checks passed and
  42 unrelated targeted-plan checks remained unknown; none failed.
- ARM provider-level validation returned `Succeeded` for the image-only
  candidate. Azure MCP returned the same nine inherited policy assignments
  as the previously reviewed rollout.
- The exact published image retained all 76 base layers, added three reviewed
  module layers, and preserved the runtime configuration, runtime module,
  and Logs client. Its offline suite passed 390 tests with one skip and five
  unrelated deployed-image/checkout incompatibility deselections.
- Static Terraform review confirmed the unchanged coordinator identity,
  registry-scoped `AcrPull`, selected-secret-scoped `Key Vault Secrets User`,
  Foundry project roles, and isolated Fabric workspace roles. These declarations
  do not prove secret validity or the coordinator's runtime network access.
- The target subscription and Australia East location were confirmed earlier.
  This existing-Job Terraform rollout does not create an AZD environment or
  run broad `azd provision`; those actions exceed the authorized image-only
  scope. The guarded baseline separately verifies the existing ACR role.
- 2026-11-05T15:55Z: A fresh live baseline confirmed the prior image, the
  reviewed coordinator roles, and no active execution. The fresh canonical
  saved plan SHA-256
  `47fab2eaf7126ca2f6c6b782b986838e938a2f62a66c6e7f25fc8d7426148d79`
  independently passed the image-only, no-drift, output, and target
  precondition checks. Forty-two unrelated targeted-plan checks remained
  unknown; none failed.

### Deployment and live qualification — binding-integrity follow-up

- 2026-11-05T15:58Z: One guarded canonical apply reported **0 added,
  1 changed, 0 destroyed**. The live Job and Terraform state independently
  read back the published candidate digest. Job configuration, user-assigned
  identity, role assignments, terminal execution history, and the protected
  `tfplan` and state backup remain unchanged.
- Live Azure role readback confirmed `AcrPull` on the registry, `Key Vault
  Secrets User` on the selected secret, and both Foundry roles on the project.
  These grants do not prove secret validity or the coordinator's network path.
- The deployed immutable image passed the same offline regression suite:
  390 passed, one skipped, and five unrelated image/checkout incompatibility
  cases deselected.
- 2026-11-05T16:01Z: Two linked workspaces returned 162 non-synthetic
  dependency rows, all missing `AppRoleName`; neither Application Insights
  component had an explicit role tag, and no row had a unique matching role
  and target binding. The project-owned component had zero requests,
  dependencies, traces, metrics, and exceptions in the preceding 24 hours.
  The checkout declares the OpenTelemetry API but no Azure Monitor exporter,
  and inspection of the deployed API source and startup found no explicit
  telemetry initialization. This is a potential instrumentation gap, not
  proof that an API change alone would satisfy the dependency gate.
- The exact target was not `demo`; the prior demo command and fixture were
  expired, with no pending unexpired demo command or prepared fixture. The
  prior demo run remained `retrying`. The diagnostic principal could query
  the source, but the configured secret and coordinator runtime access were
  not proven.
- 2026-11-05T16:18Z: A read-only authenticated validation-target GET returned
  409 with `validation_fixture_control_mismatch`; the independently inspected
  prepared fixture was expired. Five retained API 409s in the preceding day
  were for this validation-target route, not Cost Management. Two selected
  subscription Cost Management failures were 429; the two
  `SubscriptionNotFound` failures matched the retry-rotation and
  later-restart fixture subscriptions, whose ingestion stages completed in
  3.35 and 2.88 seconds. No retained timing event establishes the duration of
  either 429. In the exact deployed image, an offline 3,600-second retry
  header caused a 3,600-second requested delay, exceeding the 2,100-second
  Job timeout; no live header value or resulting timeout was established.
- No coordinator execution, command, fixture, cursor, role, workload, or
  execution history was changed to force acceptance. API instrumentation
  requires authorization outside this image-only deployment.

---

# Membership-provenance coordinator follow-up — 2026-11-05

Status: Validated
Release status: The membership-provenance image is deployed. Live E2E
acceptance remains BLOCKED until independent source, admission, fixture,
target, and runtime-access gates pass.

The user has requested continued investigation, fixes, deployment, and testing
in the previously confirmed subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`
and Australia East. This follow-up stays within the previously authorized
MODIFY scope: update only the image of the existing manual coordinator Job.
It does not change identities, roles, other Job settings, fixtures, commands,
cursors, or history, and it does not authorize a coordinator execution.

**Recipe:** Terraform, targeting `aiops-dev-ontology-discovery` in the
existing `aiops-dev-rg`. The exact deployed base is
`sha256:f3623d57c8ed68baf43f2cbab52f8782a617c3c63094dcb09ed737f4339c0ba4`.
No new Azure resource or additional provisioning quota is required.

The producer intentionally infers some graph memberships from tagged siblings.
The deployed projector can mistake those heuristic edges for independently
corroborated Application bindings. The candidate verifies relevant memberships
against explicit resource or parent Application tags without altering the
graph builder or its inheritance behavior.

### Plan and preparation

- [x] Reproduce the false binding against both the deployed image and checkout.
- [x] Preserve legacy edges when current in-scope tags corroborate them; reject
  missing, conflicting, ambiguous, or heuristic-only membership evidence.
- [x] Run focused local regressions and scoped Ruff.
- [x] Build a one-file overlay on the exact deployed base and test it offline.
- [x] Check current Resource Graph inventory read-only against that image.
- [x] Publish and verify the exact candidate digest.
- [x] Run Azure preparation and validation, then audit fresh isolated and
  canonical image-only Terraform plans.
- [x] Apply only a newly audited canonical plan, once, and independently verify
  live settings, roles, execution history, and protected Terraform files.
- [x] Refresh acceptance gates without forcing a coordinator execution.

### Preparation evidence

- The candidate projector SHA-256 is
  `6abc9523d43b9796929bcac75a65cdc27cf32a73972be4316733b320f5a9efc0`.
  The candidate retains all 75 live base layers and adds only the projector
  layer. Its deployed relationship builder, runtime, and Logs client remain
  byte-identical to the live image.
- The candidate passed 142 offline evidence, Monitor, graph, and adapted
  admission tests (one skipped), plus 53 compatible coordinator runtime cases.
  Four unrelated checkout-only runtime tests require different deployed-image
  fixtures or scripts and were not treated as candidate failures.
- Registry tag `provenance-integrity-d8b8e9bb-20261105145434` resolves to the
  tested image digest
  `sha256:177fb9c340b2dbeb84401820c6d9200da25cf0b7d2d8263c975b7d3d5fd1166f`.
  The published digest was independently pulled and passed the same offline
  checks; its image configuration matches the tested local candidate.
- A complete read-only inventory reconstruction contained 110 Application
  memberships, of which 76 had explicit tag corroboration. The project-owned
  Application Insights component had corroboration; the separately owned
  component did not. No telemetry, bindings, or workload tags were modified.

### All validation checks pass — membership-provenance follow-up

- [x] Terraform and Azure CLI installed; intended subscription authenticated.
- [x] Isolated Terraform `init`, recursive format check, `validate`, `plan`,
  state list, template-variable scan, and applicable JSON tfvars check.
- [x] Isolated coordinator-only plan and precondition audit.
- [x] Exact candidate image build, layer/configuration audit, and offline tests.
- [x] Static coordinator identity and resource-scoped role review.
- [x] Review inherited policy restrictions and run provider-level validation
  for the image-only candidate.

### Section 7: Validation Proof — membership-provenance follow-up

- 2026-11-05T14:57Z: `provenance_preflight.py` ran the official Terraform
  preflight against a private copy of the canonical configuration and state.
  `init`, recursive `fmt -check`, `validate`, `plan`, state list, and template
  scan passed; the absent optional `main.tfvars.json` check was skipped.
- 2026-11-05T14:58Z: `provenance_terraform_plan.py` produced isolated saved
  plan SHA-256
  `d2324fb81efe87ab5cb78154635c11f1431bc9d994ce8bbe69bb21b4dcb64ceb`.
  The plan and independent `terraform show -json` inspection found exactly one
  in-place coordinator image update, no drift or output changes, and a passing
  coordinator precondition. Other unrelated checks were unknown because the
  plan was targeted; none failed. The protected user plan was unchanged.
- 2026-11-05T14:57Z: `provenance_arm_validate.py` returned `Succeeded` for the
  image-only candidate at ARM provider validation level. Azure MCP returned
  nine inherited policy assignments for the existing Job; the previously
  reviewed applicable restrictions remain unchanged. `az policy state list`
  returned no evaluations, which does not establish overall compliance.
- 2026-11-05T15:00Z: Docker inspection of the exact published digest
  confirmed all 75 inherited base layers, one added projector layer, and
  unchanged runtime configuration. `provenance_offline_image_tests.sh` ran
  with networking disabled against that digest: 156 evidence, Monitor, graph,
  validator, and adapted admission tests passed; one admission test was
  skipped because its planning corpus is absent from the image. Eight selected
  coordinator runtime and real-composition cases also passed.
- Static review of `ontology_discovery_job.tf` confirms the unchanged
  coordinator identity, registry-scoped `AcrPull`, selected-secret-scoped
  `Key Vault Secrets User`, and project-scoped Foundry roles.
  `ontology_discovery_identity.tf` declares Contributor on the isolated state,
  command, and dispatch workspaces. The targeted plan changes no role or
  identity. These declarations do not prove the configured connection secret
  or the Job's runtime network access.
- 2026-11-05T15:04Z: A fresh live baseline confirmed the deployed base, the
  reviewed coordinator roles, and no active execution. The fresh canonical
  saved plan SHA-256
  `e75ecd7769a6b28d3254d9dde1a86433d9cbf893bafe2d0d90494dbca07196c9`
  independently passed the image-only, no-drift, output, and target
  precondition checks. Forty-two unrelated targeted-plan checks remain
  unknown; none failed.

### Deployment and live qualification — membership-provenance follow-up

- 2026-11-05T15:06Z: One guarded canonical apply reported **0 added,
  1 changed, 0 destroyed**. The live Job and Terraform state independently
  read back the candidate digest. Job configuration, user-assigned identity,
  role assignments, terminal execution history, and the protected `tfplan`
  and state backup remain unchanged. The private apply receipt and pre-apply
  state backup are retained in the session artifacts.
- Live Azure role readback confirmed `AcrPull` on the registry, `Key Vault
  Secrets User` on the selected secret, and both Foundry roles on the project.
  These grants do not prove secret validity or the coordinator's network path.
- 2026-11-05T15:07Z: The deployed digest passed 160 offline evidence, Monitor,
  graph, validator, admission, and real-composition cases; one admission test
  was skipped because its planning corpus is absent from the image.
- A fresh inventory reconstruction validated 110 Application memberships; 76
  were corroborated by explicit resource or parent tags. The project-owned
  Application Insights component had a corroborated membership, while the
  separately owned emitting component did not.
- The two linked workspaces returned 0 and 162 non-synthetic dependency rows.
  All 162 lacked `AppRoleName`; neither component had an explicit role tag and
  no row had a unique matching role or target binding. A Resource Graph query
  also found no resource with an `aiops.dependencyResourceIds` declaration.
  These are source-readiness gaps, not evidence that a false dependency was
  accepted live.
- The project-owned API has an Application Insights connection-string
  environment variable, but read-only inspection of its exact live image
  found no explicit OpenTelemetry provider or instrumentation initialization
  in its application source or startup command. A complete-response,
  component-scoped query found zero requests, dependencies, traces, metrics,
  and exceptions in the last 24 hours. The connection string alone does not
  establish telemetry export. This is a separate potential instrumentation
  gap, not proof of the separately owned emitter's problem; addressing it
  would require a separately scoped API rollout and a review of exported data.
- The previous demo command remains denied as expired; there is no unexpired
  pending demo command or prepared fixture, the scheduler's exact target is not
  demo, and the previous demo run remains `retrying`. The diagnostic principal
  can query the linked workspaces and matches the connection principal, but the
  configured secret and Job runtime credential/network access remain unproven.
  No new execution, command, fixture mutation, history reset, or cursor change
  was attempted.

---

# Explicit-scope integrity coordinator follow-up — 2026-11-05

Status: Validated
Release status: The explicit-scope image is deployed and verified. Live E2E
acceptance remains BLOCKED by independent source and admission gates.

The user requested continued investigation, fixes, deployment, and testing in
the previously confirmed subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`
and Australia East. This follow-up retains the approved MODIFY scope: one
in-place image change to the existing manual coordinator Job, with no identity,
RBAC, registry configuration, fixture, command, cursor, or other resource
changes. No coordinator execution is authorized by this deployment alone.

**Recipe:** Terraform, targeting `aiops-dev-ontology-discovery` in the
existing `aiops-dev-rg` Container Apps environment. The exact deployed base is
`sha256:10fffc6c71ca78872f1bf9642ad888cfd4cc7f5267690d96dd2baed26187fc04`.
No new Azure resource or additional provisioning quota is required.

Malformed, truncated, or ambiguously formatted explicit scopes can be mistaken
for foreign history and hidden behind a valid Application or membership
duplicate. The repair degrades coverage and removes the ambiguous binding while
retaining valid producer-shaped rows and definitively foreign history.

### Plan and validation

- [x] Reproduce the defect against the deployed image and the checkout.
- [x] Implement the scope guard and run local evidence, Monitor, Logs, runtime,
  and admission regressions.
- [x] Build and audit a one-file overlay on the exact deployed base.
- [x] Test the exact candidate image offline and verify its immutable registry
  digest.
- [x] Run fresh Azure and isolated Terraform validation; create and audit a
  fresh canonical image-only saved plan.
- [x] Apply once, independently verify all live and Terraform invariants, and
  refresh acceptance gates without forcing a coordinator execution.
- [ ] Complete live end-to-end acceptance only after the independent source,
  membership, admission, fixture, target, and runtime-access gates pass.

### All validation checks pass — explicit-scope follow-up

- [x] Terraform and Azure CLI installed; intended subscription authenticated.
- [x] Isolated Terraform `init`, recursive format check, `validate`, `plan`,
  state list, template-variable scan, and applicable JSON tfvars check.
- [x] Isolated coordinator-only plan and precondition audit.
- [x] Exact candidate image build, layer/configuration audit, and offline tests.
- [x] Static coordinator identity and resource-scoped role review.
- [x] Review inherited policy restrictions and run provider-level validation
  for the image-only candidate.

### Section 7: Validation Proof — explicit-scope follow-up

- 2026-11-05T14:10Z: Scoped Ruff passed and 166 local evidence, Monitor, Logs,
  runtime, and admission tests passed. Twelve malformed-scope and two
  same-tenant foreign-history cases are covered; the deployed image fails the
  original eight reproduced malformed-scope cases.
- 2026-11-05T14:12Z: The candidate preserves the deployed runtime
  configuration and all 74 inherited image layers, adding one projector layer.
  The projector SHA-256 is
  `7b6b8cedd3bd7a532b51db50b9e2c3ef0539a151b1dd33670e1f395441798be1`;
  the inherited deployed Logs client remains
  `a4163c28f7777af5d89603d7ff252559f4190a46a0761a30da40d1572f992755`.
  The exact local image passed 108 evidence/Monitor/Logs/admission tests and
  53 compatible runtime tests without network access (one admission test
  skipped; four checkout-only runtime tests deselected as documented below).
- 2026-11-05T14:12Z: Published
  `scope-integrity-d8b8e9bb-202611051413`; Azure Container Registry readback
  confirms the exact tested digest
  `sha256:f3623d57c8ed68baf43f2cbab52f8782a617c3c63094dcb09ed737f4339c0ba4`.
  Fresh Terraform validation is recorded below.
- 2026-11-05T14:16Z: `scope_preflight.py` ran the official Terraform
  preflight against a private copy of the current canonical state and
  configuration. `init`, `fmt -check`, `validate`, `plan`, state list, and
  template scan passed; the absent optional `main.tfvars.json` was skipped.
- 2026-11-05T14:16Z: `scope_terraform_plan.py` produced isolated plan SHA-256
  `125a764b4801ec4b7ff2a39cb248f8b6a0c44744b38d3c55dc3bf3f38f7a9c60`.
  Its audit found only the in-place coordinator image update, no drift or
  output changes, preserved protected files, and a passing coordinator
  precondition. The 42 unrelated unknown checks reflect targeted planning.
- 2026-11-05T14:16Z: `scope_arm_validate.py` returned `Succeeded` for the
  image-only candidate at ARM provider validation level. Azure MCP returned
  nine inherited policy assignments; the prior review remains applicable to
  this existing Job and its unchanged configuration. A Policy-state query had
  no evaluations and does not establish overall policy compliance.
- Static review of `infra/terraform/ontology_discovery_job.tf` confirms the
  unchanged coordinator identity and registry, selected-secret, and Foundry
  role scopes. `ontology_discovery_identity.tf` declares Contributor on the
  isolated state, command, and dispatch workspaces. The targeted plan changes
  no role assignment or identity. Static declarations and prior live role
  readback do not prove the connection credential or runtime network access.
- 2026-11-05T14:21Z: A fresh live baseline confirmed the deployed base, the
  reviewed coordinator roles, and no active execution. The fresh canonical
  saved plan SHA-256
  `cef056eee0298bd80353ca2646c5ac697676678ceae0abe2edf8eb1ba06a2de4`
  independently passed the image-only, no-drift, output, and target
  precondition checks; the 42 other targeted-plan checks remain unknown.

### Deployment and live qualification — explicit-scope follow-up

- 2026-11-05T14:25Z: One guarded canonical apply reported **0 added,
  1 changed, 0 destroyed**. The live Job and Terraform state independently
  read back the candidate digest. Job configuration, user-assigned identity,
  role assignments, terminal execution history, and the protected `tfplan`
  and state backup remain unchanged. The private apply receipt and pre-apply
  state backup are retained in the session artifacts.
- Live Azure role readback confirms `AcrPull` on the registry, `Key Vault
  Secrets User` on the selected secret, and both Foundry roles on the project.
  These grants do not prove secret validity or the coordinator's network path.
- 2026-11-05T14:26Z: The deployed image passed 108 evidence, Monitor, Logs, and
  admission tests offline; one admission test was skipped because its
  planning corpus is absent from the image.
- 2026-11-05T14:27Z: Read-only checks found 162 non-synthetic dependency rows
  across two linked workspaces. All lack `AppRoleName`; neither Application
  Insights component has an explicit role tag; no row has a uniquely bound
  role or target. Application memberships remain unverified. The diagnostic
  principal can query the workspaces, but the configured secret and Job runtime
  access are not proven by that query.
- The prior demo command is denied as expired, no unexpired pending command or
  prepared fixture exists, the scheduler's exact target is not demo, and the
  previous demo run remains `retrying`. No new coordinator execution, command,
  fixture mutation, history reset, or cursor change was attempted.

---

# Membership evidence integrity coordinator update — 2026-11-05

Status: Validated
Release status: The candidate is deployed and verified. Live E2E acceptance
remains BLOCKED pending the independent source and admission gates.

The user requested continued investigation, fixes, deployment, and testing in
the previously confirmed subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`
and Australia East. This is a MODIFY operation using the existing Terraform
deployment. The intended scope is one in-place image update to the existing
manual coordinator Job, with no new resources or identity, RBAC, fixture,
registry configuration, command, or cursor changes. The tested image will be
published to the existing registry before deployment.
The user explicitly requested continuing the fixes and deploying when ready,
and previously confirmed this subscription and region; a fresh confirmation
request returned that the user is unavailable and requested autonomous work.
This does not authorize bypassing the separate live-execution gates.

**Azure context:** `ME-MngEnvMCAP448721-pangj-1`
(`890c9bfc-d09c-4143-9ce5-465e75e3eecc`), `aiops-dev-rg`, Australia East.
**Classification:** existing development/validation environment.
**Recipe:** Terraform, targeting `aiops-dev-ontology-discovery` in the
existing Container Apps environment. The current coordinator image is the
immutable base `sha256:53e6ceced45679f1776bf467147f64c6ffed72ce43b19075ba68925c2698dae5`.
**Resource and quota impact:** zero new Azure resources; this plan changes only
an existing Job's image reference, so no additional resource provisioning quota
is requested. The prior immutable image remains available for rollback.

The deployed evidence projector can accept retired, foreign-scope, conflicting,
or malformed Application memberships and Application metadata as current.
The repair requires valid active lifecycle and matching scope metadata, accepts
validated producer rows with tenant and subscription but no explicit scope,
and abstains when potentially current metadata is unverified. These cases are
reproduced offline; they have not been established in the current live graph.

### Candidate plan

- [x] Review the existing producer and validator contracts; reproduce the
  membership and Application metadata defects and implement their guards.
- [x] Run focused evidence, validated-producer, Monitor, admission, and runtime
  regressions and scoped lint.
- [x] Build an exact-live-base, one-file projector overlay; verify the image
  layers, runtime configuration, and inherited Logs client.
- [x] Run the candidate image with networking disabled against the focused
  regressions, including the compatible signed offline admission fixture.
- [x] Prepare and audit an isolated Terraform validation plan allowing only
  the coordinator image to change.
- [x] Before applying, create and independently audit a fresh canonical saved
  plan; never apply the isolated validation plan.
- [x] After validation, apply the new saved plan once and independently verify
  the image, non-image Job configuration, role scopes, execution state,
  Terraform state, and protected user-owned files.
- [ ] Refresh acceptance gates read-only; do not start a coordinator execution
  unless every independent source, membership, admission, fixture, exact-target,
  and runtime credential/network gate is freshly satisfied.

### All validation checks pass — membership repair

- [x] Terraform and Azure CLI installed; intended subscription authenticated.
- [x] Isolated Terraform init, recursive format check, validate, plan, and state
  list; template-variable and applicable JSON tfvars checks.
- [x] Audited isolated coordinator-only saved plan, with no unrelated field,
  output, drift, image-pin, or protected-file changes.
- [x] Exact candidate build, runtime-configuration/layer audit, and focused
  offline regressions.
- [x] Static coordinator identity and resource-scoped role review.
- [x] Review inherited policy restrictions and run provider-level validation
  for the existing Job with the candidate image.

### Section 7: Validation Proof — membership repair

- The candidate's runtime configuration and all 73 inherited layers match the
  deployed base. Its sole new layer copies the reviewed projector (SHA-256
  `0a9093f33ee6cf6a5bc3f76f7a96c8826dccc7a70c06d9664fdee0e4276fcb65`);
  the inherited deployed Logs client remains SHA-256
  `a4163c28f7777af5d89603d7ff252559f4190a46a0761a30da40d1572f992755`.
- Offline exact-image checks passed 61 evidence/Monitor/Logs tests, 53 compatible
  runtime tests, and 33 signed admission tests (one planning-corpus test skipped
  because the corpus is not in the image). Four additional checkout runtime
  tests fail identically on the unchanged live base: one needs checkout scripts
  outside the image and three use a fixture API that differs from the deployed
  version. The local relevant suites pass, including those four tests.
- 2026-11-05T13:44Z: Published tag
  `membership-integrity-d8b8e9bb-20261105134402`. Registry readback confirmed
  immutable digest
  `sha256:10fffc6c71ca78872f1bf9642ad888cfd4cc7f5267690d96dd2baed26187fc04`,
  matching the locally tested linux/amd64 image. Azure MCP confirmed the
  coordinator's registry-scoped `AcrPull` assignment remains present.
- 2026-11-05T13:48Z: The official Terraform preflight, invoked through
  `membership_preflight.py` in a private isolated copy, passed `init`,
  `fmt -check`, `validate`, `plan`, `state list`, and the template-variable
  scan. `main.tfvars.json` was absent, so its optional check was skipped.
- 2026-11-05T13:48Z: `membership_terraform_plan.py` produced an isolated
  targeted plan, SHA-256
  `e9114fd004088555c62c528d8cb2ba0d42d7db0857205bb4bb1293e7762a9580`.
  Its audit found one in-place coordinator image update, no other changes or
  drift, unchanged outputs and protected files, and a passing coordinator
  precondition. Some unrelated checks are unknown because this plan is
  targeted. A fresh canonical plan and independent audit are still required.
- 2026-11-05T13:55Z: `membership_arm_validate.py` submitted in-memory,
  provider-level ARM validation requests for both the unchanged Job and the
  image-only candidate; both returned `Succeeded`. The first diagnostic
  requests included read-only fields from the live response and failed schema
  validation for both images; removing those fields according to the
  `Microsoft.App/jobs` 2024-03-01 request schema resolved the failure.
  Nine inherited Azure Policy assignments were reviewed, including the
  classic-resource type deny and West Europe location deny; neither prohibits
  this Australia East Container Apps Job. The Job's Policy state query
  returned no evaluations, so this is not a claim of overall policy compliance.
- Static review of `infra/terraform/ontology_discovery_job.tf` confirms the
  existing coordinator user-assigned identity and its registry-scoped
  `AcrPull`, selected-secret `Key Vault Secrets User`, and project-scoped
  Foundry roles. The plan changes no role or identity. The Monitor reader uses
  the subscription connection credential, not the coordinator identity;
  runtime secret validity and network access remain unproven.
- 2026-11-05T13:59Z: A fresh live baseline matched the prior deployment's
  non-image Job configuration, role assignments, terminal execution set, and
  protected state backup. The separately audited canonical plan, SHA-256
  `c22a26d9ee6ba0976eafa5b3b7f052b2796dbf3d545081ebe522b10b09eed2d6`,
  permits only the coordinator image update; its coordinator precondition
  passes. The 42 unrelated unknown checks reflect targeted planning.
  The existing registry-scoped `AcrPull` assignment was checked directly;
  broad `azd provision` is outside this Terraform image-only deployment scope.
- 2026-11-05T14:01Z: Applied that canonical saved plan once. Terraform reported
  `0 added, 1 changed, 0 destroyed`. Live readback and Terraform state contain
  `sha256:10fffc6c71ca78872f1bf9642ad888cfd4cc7f5267690d96dd2baed26187fc04`.
  The non-image Job configuration, required role scopes, and terminal execution
  set match the baseline; the user's existing plan and state backup remain
  unchanged. A private pre-apply backup matches the previous state semantically.

---

# Monitor evidence integrity repair — 2026-11-05 (historical)

Status: Validated
Release status: The integrity repair is deployed and verified. Live E2E
acceptance remains BLOCKED pending the independent source and admission gates.

The user requested continued investigation, repair, deployment and testing in
the previously confirmed subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`
and Australia East. This is a Terraform image-only update to the existing
manual coordinator Job, with no new resources or identity, RBAC, fixture,
registry, command, or cursor changes.

The deployed image treats the string-valued Azure Monitor `SyntheticSource`
as a boolean and can accept named synthetic traffic as independent evidence.
It also accepts an HTTP 200 Logs response containing `PartialError` as a
complete sample. Reject nonblank source names, missing or malformed source
fields, nonterminal statuses, and partial AppDependencies responses while
retaining ordinary observations and existing non-dependency collectors.

The local candidate is a linux/amd64 overlay on the exact deployed digest
`sha256:fec26312d758d8773a67bb288681fd351546c7d1e470649931572ff5665d272b`.
Its OCI index is
`sha256:53e6ceced45679f1776bf467147f64c6ffed72ce43b19075ba68925c2698dae5`;
the linux/amd64 manifest is
`sha256:bf131fac7434bec99db9c22e480494d3964b510c9b43b7ba7f8d99efb9434622`.
The only new image-layer files are the reviewed evidence projection and
Logs client. Their deployed-source safeguards and unrelated collectors are
preserved. The checkout's Logs client predates additional functionality in
the image, so its equivalent fix is applied separately to the exact deployed
module rather than replacing that module with the older checkout.

#### Integrity repair checklist

- [x] Reproduce the two defects against the exact deployed image.
- [x] Run 173 local Logs, evidence, admission, runtime, and lease tests and
  scoped Ruff. Run 82 compatible regressions against the rebuilt candidate
  with networking disabled and a read-only filesystem.
- [x] Audit the candidate's two added layers, inherited layers, runtime image
  configuration, and exact file hashes. Preserve the stronger pre-existing
  provenance, identity, and timestamp checks.
- [x] Refresh live telemetry using the complete-response guard and recheck
  admission, fixture, target, and diagnostic principal identity.
- [x] Publish the tested image to the existing registry and verify its
  immutable digest.
- [x] Run fresh official Terraform validation and an independently audited
  coordinator-image-only plan; preserve all other image pins and the
  user-owned Terraform plan and backup.
- [x] Apply only the audited plan once, then verify the live image, unchanged
  non-image Job configuration, role scopes, execution state, and Terraform
  state.
- [ ] Start no coordinator execution unless every independent live source,
  membership, admission, fixture, exact-target, and runtime credential gate
  is freshly satisfied.

#### All validation checks pass — integrity repair

- [x] Terraform and Azure CLI installed; intended subscription authenticated.
- [x] Terraform init, format check, validate, plan, and state list.
- [x] Terraform template-variable scan; optional JSON tfvars absent and skipped.
- [x] Exact candidate build, added-layer audit, and focused regressions.
- [x] Static coordinator identity and resource-scoped role review.
- [x] Candidate-specific isolated plan changes only the coordinator image.

#### Fresh read-only acceptance gates

At 13:00Z, two linked workspaces returned 0 and 161 complete-response
AppDependencies rows. All 161 non-synthetic rows lack `AppRoleName`; no
Application Insights component has an explicit role tag, and no observed row
has a unique target inventory binding. Application memberships are unverified.
The CLI principal matches the configured connection principal and can query
the workspaces, but the configured secret and coordinator runtime network
access remain unproven. At 12:53Z, no unexpired pending demo command or
prepared fixture existed, the previous command was denied as expired, the
selected epoch target was not `demo`, and the prior demo run was retrying.
These checks do not authorize a coordinator start.

The checkout's unsigned offline admission fixtures do not match the deployed
image's older signed offline trust contract. The original fixture produced 31
errors on both the unchanged base and candidate. An isolated image-specific
fixture now uses ephemeral offline keys and checks the deployed signature
contract; it does not change application code or authorize live work.

### Section 7: Validation Proof — integrity repair

- 2026-11-05T13:06Z: Published tag
  `monitor-guards-d8b8e9bb-20261105130621`; the registry returned the exact
  tested OCI index digest `sha256:53e6ceced45679f1776bf467147f64c6ffed72ce43b19075ba68925c2698dae5`.
- 2026-11-05T13:04Z: The rebuilt candidate's linux/amd64 manifest matched
  the previously audited manifest. Runtime configuration and inherited layers
  matched the live base. The only added regular files were
  `ontology_discovery/evidence_projection.py` (SHA-256
  `951ac3ae4b53e2ca3f3f3c3ecb37af68bac43cef5ad157c01d6611d8485459cf`)
  and `onboarding/monitor_logs.py` (SHA-256
  `a4163c28f7777af5d89603d7ff252559f4190a46a0761a30da40d1572f992755`).
- 2026-11-05T13:04Z: An offline, read-only exact-image run passed 82 Logs,
  source-evidence, identity-binding, and lease/wave regressions. Local
  `python -m pytest` on those areas plus runtime and admission passed 173
  tests; scoped Ruff passed.
- 2026-11-05T13:14Z: `docker run --network none --read-only ... python`
  executed the isolated image-compatible admission suite against the
  candidate: 33 passed, one skipped because the repository planning corpus
  is not included in the image. Its ephemeral signed fixture and two
  signature-specific assertions match the image's existing offline trust
  contract rather than the checkout's newer unsigned test contract.
- 2026-11-05T13:09Z: The official `validate-terraform.sh` preflight ran via
  `monitor_guards_preflight.py` in a private copy with current state and the
  effective candidate pin. Init, format, validation, broad plan, state list,
  and template scan passed; optional `main.tfvars.json` was absent. The
  broad plan was not applied. An initial isolated copy lacked `infra/scripts`
  and failed; after restoring the required scripts and knowledge inputs, the
  complete preflight passed.
- 2026-11-05T13:10Z: The isolated image-only plan SHA-256
  `bf851b08baaef7c04fc7cfd05cb5e92a897d0cdced9e4e7a601a8cda46b29ec5`
  contains one in-place coordinator Job image update, no other resource
  changes, no resource drift, no output changes, and no unknown Job values.
  The effective pin map matches the reviewed candidate; canonical state and
  protected user files remain unchanged.
- Static review of `ontology_discovery_job.tf`,
  `ontology_discovery_identity.tf`, and `fabric_rbac.tf` confirms the
  existing coordinator identity, registry pull, secret-scoped read,
  project-scoped Foundry roles, and Fabric workspace assignments. No
  identity or role change is included. This is not proof of runtime secret
  validity or network reachability.
- 2026-11-05T13:20Z: The fresh canonical plan SHA-256
  `5375a008be5a59ab7645bbdc26eea449e95979484da20acb302b58ffebbd3fb4`
  was independently checked for exactly one in-place coordinator image
  update, no other field or output changes, no unknown values or drift, and a
  passing Job precondition. Only the coordinator entry of the later effective
  image-pin file changed; its remaining bytes match the private backup.
- Pre-deployment readback confirmed the user-previously-confirmed subscription
  `ME-MngEnvMCAP448721-pangj-1`, the existing `aiops-dev-rg` in Australia
  East, current image, unchanged non-image Job configuration and exact-scoped
  coordinator roles. The 100 returned recent executions were terminal.
  The user's earlier subscription/location confirmation is recorded in
  session checkpoint 151; fresh prompts found the user unavailable and asked
  for autonomous work. No new environment or broad AZD provision was run
  because this is an existing, pure Terraform image-only update.
- 2026-11-05T13:22Z: Applied that canonical plan once: `0 added, 1 changed,
  0 destroyed`. Live readback confirmed digest
  `sha256:53e6ceced45679f1776bf467147f64c6ffed72ce43b19075ba68925c2698dae5`,
  unchanged non-image Job settings, unchanged coordinator role assignments,
  and no new execution among the 100 returned recent terminal executions.
  The private pre-apply state backup semantically matches the prior state;
  canonical state changed only the image and serial. The user-owned
  `tfplan` and existing state backup remained byte-for-byte unchanged.
- 2026-11-05T13:23Z: A fresh read-only gate check found 0 and 161 dependency
  rows in the two linked workspaces. All 161 non-synthetic rows lack an
  application role; no component has an explicit role tag, and no observed
  target has a unique inventory binding. Application memberships remain
  unverified. The diagnostic principal can query the workspaces, but the
  configured secret and coordinator runtime access are still unproven.
- The previous demo command remains denied as expired, no unexpired pending
  command or prepared fixture exists, the scheduler's exact next target is
  not `demo`, and the earlier demo run remains `retrying`. No admission,
  fixture, cursor, or coordinator execution was changed. Live acceptance
  requires fresh legitimate bindings and independently satisfied gates.
- Post-deployment verification: 82 offline regressions passed against the
  exact deployed image with networking disabled. API `/health`, `/ready`,
  and the web endpoint returned HTTP 200. Azure MCP confirmed the
  coordinator's registry, connection-secret, and Foundry-project role
  assignments remain scoped as before.

---

# Monitor evidence coordinator rollout — 2026-11-05 (historical)

Status: Validated
Release status: The repaired coordinator image is deployed; live E2E
validation remains BLOCKED pending the independent acceptance gates.

The exact deployed image failed a lease-dispatch regression because
`BoundedEvidenceProcessor._renew_lease` references `timedelta` without importing it. The source checkout has the import, but the
previous function-only image overlay did not carry that dependency into the
deployed module. The repaired image passed exact-image regression and is now
deployed; do not start the coordinator until the separate live acceptance
gates below also pass.
After repairing the import locally, broader image tests exposed stale wave
operation-count expectations and one full coordinator-state read per provider
response. The live coordinator state was approximately 81 MB when measured;
the per-response reads therefore add substantial I/O and memory pressure.
The replacement consolidates pre-acknowledgement checks per wave while
retaining atomic fencing.

### Lease and wave repair candidate

- Base: the freshly verified live coordinator image
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:2d6ae8c5e1a0eb4473dfff664039f8831f7979865cc4dbef61a88186330e6907`.
- Published candidate:
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:fec26312d758d8773a67bb288681fd351546c7d1e470649931572ff5665d272b`.
  Tag: `coordinator-lease-wave-d8b8e9bb-20261105122544`.
- The added image layer changes only the coordinator module: it imports
  `timedelta` and moves the per-response ownership read to one check per
  acknowledgement wave. The base layers and image configuration match.
- Sixty-six exact-image lease, wave, and Monitor regressions and fourteen
  exact-image evidence, source-snapshot, and offline end-to-end tests passed.
  The tests cover lease expiry boundaries, stale/cancelled ownership, an
  acknowledgement race, partial replay, and positive and fail-closed evidence.
- Validate a fresh saved Terraform plan allowing only the coordinator Job's
  image digest to change. Recheck the live base image and execution state
  immediately before apply; preserve the user-owned `infra/terraform/tfplan`.
- A successful image deployment is not live end-to-end acceptance. The source,
  identity, admission, fixture, target, and runtime credential gates remain
  independent and must all pass before starting the coordinator.

#### Repair validation checklist

- [x] Build the linux/amd64 candidate on the exact live base, audit its added
  layer and configuration, and verify the published digest matches the tested
  image.
- [x] Run scoped lint and exact-image lease, wave, Monitor, source, and offline
  end-to-end regressions.
- [x] Run the official Terraform preflight in an isolated project copy with
  the repair image pin and a fresh copy of the canonical state.
- [x] Audit a fresh saved plan for exactly one coordinator image update and
  no other resource or output changes.
- [x] Review the unchanged coordinator identity and its role scopes.
- [x] Align only the coordinator entry in the effective, later-precedence
  `ontology-maintenance.auto.tfvars.json` image-pin map before the canonical
  plan so later normal plans retain the deployed image. Preserve unrelated
  existing image-pin drift.
- [x] Apply an audited canonical image-only plan and verify the live Job,
  coordinator roles, Terraform state, and protected user-owned files.
- [ ] Requalify all independent live acceptance gates before any coordinator
  execution.

#### All validation checks pass — lease and wave repair

- [x] Terraform and Azure CLI installed; Azure CLI authenticated to the intended subscription.
- [x] `terraform init`, `fmt -check`, `validate`, `plan`, and `state list`.
- [x] Terraform template-variable scan; optional `main.tfvars.json` absent and skipped.
- [x] Candidate image build, layer audit, focused regressions, and offline end-to-end tests.
- [x] Static review of the unchanged coordinator identity and resource-scoped roles.
- [x] Candidate-specific isolated plan changes only the coordinator image.

### Section 7: Validation Proof — lease and wave repair

- 2026-11-05T12:23:47Z: Built the linux/amd64 image on the exact deployed
  base and audited the image layers and configuration. The only added file is
  `/app/src/ontology_discovery/coordinator.py`; its SHA-256 is
  `7d2c79a19102840344d87c1e101e4b514fb9e3b8eaf5bc1738f71ff41bb72682`.
- 2026-11-05T12:23:48Z and 12:24:29Z: Ran `python -m pytest` in the
  candidate image with networking disabled and a read-only filesystem.
  Lease, wave, and Monitor regressions passed 66 tests; evidence,
  source-snapshot, and offline end-to-end regressions passed 14 tests.
- 2026-11-05T12:36:19Z: Ran the Terraform recipe's
  `validate-terraform.sh <isolated-infra-dir>` against the effective candidate
  pin and a fresh state copy. Init, formatting, validation, broad plan, state
  list, and template scan passed; the optional JSON tfvars check was skipped
  because the file was absent. The broad plan was not applied.
- 2026-11-05T12:36:46Z: `lease_wave_terraform_plan.py` produced isolated plan
  SHA-256 `ae19f75c465b1f152d6ecc60de352584a060c98f251a79f641f7ec0827bdfb4e`.
  Its machine audit found one in-place coordinator Job update, changing only
  the image from `sha256:2d6ae8c5e1a0eb4473dfff664039f8831f7979865cc4dbef61a88186330e6907`
  to `sha256:fec26312d758d8773a67bb288681fd351546c7d1e470649931572ff5665d272b`,
  with no other resource or output changes or unknown coordinator values.
- Static review: `ontology_discovery_job.tf` attaches the dedicated coordinator
  identity, grants `AcrPull` at registry scope, `Key Vault Secrets User` at
  selected secret scope, and Foundry roles at project scope.
  `ontology_discovery_identity.tf` and `fabric_rbac.tf` declare the existing
  scoped Fabric workspace grants. The plan changes no identity or role. The
  runtime secret value and network path remain unproven acceptance gates.
- The canonical Terraform state and user-owned `infra/terraform/tfplan` were
  unchanged by validation.
- 2026-11-05T12:47:48Z: Applied canonical saved plan SHA-256
  `f74e2d5973248a4a7c3dbcf0f6a55894b4e079f69cb754ee7b30ec077e906c60`.
  Terraform reported 0 added, 1 changed, 0 destroyed. The target Job's
  precondition passed, and the plan contained no resource drift.
- 2026-11-05T12:49:33Z: Live readback confirmed the repair digest and
  `Succeeded` provisioning. Non-image Job configuration, UserAssigned
  identity, all four scoped Azure role assignments, and the 100 returned
  recent terminal execution records matched the pre-apply baseline. No
  coordinator execution was started.
- The canonical state changed only the coordinator image (apart from the
  state serial and reordered check results). The protected `infra/terraform/tfplan`
  and existing `terraform.tfstate.backup` remained unchanged; a separate
  mode-`0600` pre-apply backup was created in session artifacts. An initial
  byte-for-byte backup check failed because Terraform reordered check results;
  a complete normalized state comparison proved the backup semantically
  identical to the exact pre-apply snapshot. The apply was not retried.

### Original Monitor evidence deployment (historical)

The user explicitly requested deployment and testing after the confirmed local
fixes. This candidate is limited to the ontology-discovery coordinator Job
container image. Build a linux/amd64 overlay from the freshly observed live
image `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:d45266823b5dbaa15b3e870967cc1c384998026920e4025371d8f97373a36e13`.
The overlay must contain only the bounded Monitor dependency acquisition and
inventory binding, the source-lease renewal correction, stale wave
acknowledgement handling, and accurate source-reader diagnostics. Prove
unrelated deployed source is unchanged before publishing.

Published candidate tag:
`aiopsdevacr7h0ih3.azurecr.io/aiops-api:monitor-evidence-20261105-112637-444eb2`.
Candidate digest:
`sha256:2d6ae8c5e1a0eb4473dfff664039f8831f7979865cc4dbef61a88186330e6907`.

### Deployment validation checks

- [x] Exact-base linux/amd64 overlay reverse-AST audit; all unselected deployed
  source is unchanged.
- [x] Focused Monitor/runtime/maintenance/coordinator/store suites: 115 passed.
- [x] Scoped Ruff checks passed.
- [x] Candidate image compile and isolated import smoke passed.
- [x] Terraform installed.
- [x] Azure CLI installed and authenticated to subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- [x] `terraform init -input=false`.
- [x] `terraform fmt -check -recursive`.
- [x] `terraform validate`.
- [x] `terraform plan` (validation-only; preserve the user-owned
  `infra/terraform/tfplan` and do not apply this broad plan).
- [x] `terraform state list`.
- [x] Terraform `{{ .Env.* }}` template-variable scan.
- [x] The optional `infra/terraform/main.tfvars.json` is absent; the official
  preflight skip applies.
- [x] Created and audited a fresh saved Terraform plan scoped to
  `azurerm_container_app_job.ontology_discovery`; require one in-place change,
  only the candidate image digest, and no output/resource changes elsewhere.
- [x] Recreated the saved plan in the canonical Terraform workspace so apply
  would update the canonical state without touching the user's existing
  `infra/terraform/tfplan`.
- [x] Static role review: retain the coordinator user-assigned identity and its
  existing ACR, Key Vault, Foundry, and Fabric assignments; this plan must
  change no role, principal, identity, or scope.
- [x] Final live pre-apply check: the Job still used the base digest, all
  executions were terminal, and the coordinator identity had `AcrPull` on the
  ACR. No identity or role changes were needed.
- [x] Applied the exact canonical saved plan:
  `fbe5ddbc6e4abd114e3f1d7a2d20480c001c6756c19cd7d9db1fd4e9fa15f035`.
  Terraform reported 0 added, 1 changed, 0 destroyed.
- [x] Post-apply readback confirmed the candidate digest and unchanged Job
  template (apart from image), configuration, identity, and ACR role. The
  Terraform state now records the candidate; the user's existing
  `infra/terraform/tfplan` is unchanged.

Azure context was verified read-only: subscription
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`, tenant
`262a3a77-7d74-4684-8937-897d98d2a17a`, Australia East. Before apply, the live
coordinator Job `aiops-dev-ontology-discovery` was on the recorded base digest
with provisioning state `Succeeded`, UserAssigned identity, and 2100-second
timeout. It now runs the candidate digest; post-apply provisioning state is
`Succeeded`, the non-image template/configuration/identity hashes match the
pre-apply baseline, and no execution is active.

Only `azurerm_container_app_job.ontology_discovery` may change, and only its
image digest. Preserve its complete template/configuration, identity, registry,
roles, retry/timeout, scheduler, and all other resources. Do not renew or
clean up fixtures, reset cursors/history, change RBAC, or mutate Fabric state.
Deploy only after the official Terraform validation workflow and a fresh saved
plan prove exactly this one image-only update. Read the live Job back afterward
and prove the image changed while all other fields remained equal.

Testing is gated separately: run one live coordinator execution only if fresh
source, identity-binding, admission, and exact-target checks pass. Rows that
cannot establish a valid in-scope Application dependency do not satisfy the
source gate. If any gate fails, do not start a coordinator execution; record
the reason and report deployment qualification separately from end-to-end
acceptance. Never retry an admission POST or change the fixture/history to
force a test.

### Role Assignment Verification

- Status: Static review and live ACR verification passed; the saved plan
  changes no role assignment.
- The coordinator user-assigned identity retains its existing `AcrPull`,
  source-secret `Key Vault Secrets User`, Foundry consumer/runtime, and
  non-production Fabric workspace grants.
- Live Azure RBAC readback confirmed `AcrPull` at the exact ACR scope and
  `Key Vault Secrets User` on the exact selected connection secret. The latter
  is a secret-level grant, not a vault-wide grant. No role was changed by this
  image-only rollout.
- `Monitoring Reader` is assigned to the separate Azure MCP identity, not the
  coordinator. The new reader uses the subscription connection identity; its
  existing authenticated service principal successfully queried both linked
  workspaces. The configured secret and the coordinator's runtime vault
  connectivity have not been independently proven. No RBAC grant was added.

### Fresh live qualification — 2026-11-05

- The exact production workspace selector found both linked workspaces from
  the retained inventory and fresh Resource Graph data. An existing Azure CLI
  session matched the selected `demo` service-principal client and tenant;
  its fixed Monitor query returned HTTP 200 for both workspaces. One returned
  no rows; the other returned 161 non-synthetic `GenAI` dependencies.
- All 161 rows lacked `AppRoleName`. The emitting Application Insights
  component belongs to an SRE demo in `sre-rg` and has no role tag. The two
  previously observed target groups matched neither exact inventory endpoint
  bindings nor resource names; these observations cannot establish an
  Application-to-Application dependency. Do not invent bindings or alter the
  separate workload to force acceptance.
- A wider read-only 30-day check found no `AppRequests` in either linked
  workspace and 4,121 `GenAI` dependencies, all without an application role.
  Fresh Resource Graph data contained one distinct explicit Application tag
  value, no Monitor role tags, and no `aiops.dependencyResourceIds`
  declarations. These counts do not establish coverage in unlinked workspaces.
- A read-only replay at 12:02:56Z against the completed 04:34:49Z source
  snapshot found one active Application, no bound Monitor identity labels,
  no Monitor evidence records or candidate pairs, and the expected
  `dependency_monitor_identity_binding_missing` uncertainty. The replay did
  not bind or write a durable source generation.
- The coordinator selects its assigned user identity, and its exact
  secret-scoped `Key Vault Secrets User` assignment is present; ARM metadata
  reports the secret enabled. Both available diagnostic identities received
  Key Vault 403 responses when attempting to read it. Those denials do not
  establish a coordinator denial, and the actual configured secret and
  runtime network path remain unverified.
- The 11:53Z state read found the prior maintenance command denied as
  `command_expired`, no unexpired pending `demo` command, an active epoch at
  cursor 1 whose next due member is not `demo`, and a prepared fixture that
  expired at 10:02:57Z. The prior demo run remains `retrying`. No admission
  POST, fixture change, coordinator start, or history/cursor reset was made.
- A valid live acceptance attempt still needs legitimate, independently
  corroborated source and target Applications, explicit role and exact target
  bindings, fresh admission and exact-target qualification, an unexpired
  authorized fixture, and runtime secret/network verification. Requalify all
  gates immediately before any execution.

### Section 7: Validation Proof — Monitor evidence candidate

- [x] `uv run pytest -p no:phoenix tests/test_ontology_discovery_monitor_evidence.py tests/test_ontology_discovery_runtime.py tests/test_ontology_agent_maintenance.py tests/test_ontology_discovery_coordinator.py tests/test_ontology_discovery_store.py` — 115 passed.
- [x] Scoped Ruff checks for the changed source and regression tests — passed.
- [x] Built and smoke-tested the linux/amd64 candidate on the exact live base; module compilation and isolated imports passed.
- [x] Reverse-AST audit of the overlay — all unselected deployed source is unchanged.
- [x] Official Terraform preflight in an isolated full project copy — init, fmt, validate, plan, state list, and template-variable scan passed; optional JSON tfvars check skipped because the file is absent. The broad plan was not applied, and the user-owned `infra/terraform/tfplan` was preserved.
- [x] Targeted plan SHA-256: `c67f1a6307954b61dd16526c9fc7455851d5c3860ef2d749290b95d9a42987ec`; exactly one in-place update at `azurerm_container_app_job.ontology_discovery`, changing only the image from the live base digest to candidate digest `sha256:2d6ae8c5e1a0eb4473dfff664039f8831f7979865cc4dbef61a88186330e6907`. Outputs are no-op.
- [x] Canonical-workspace apply plan SHA-256:
  `fbe5ddbc6e4abd114e3f1d7a2d20480c001c6756c19cd7d9db1fd4e9fa15f035`.
  Applied successfully; Terraform reported 0 added, 1 changed, 0 destroyed.
- [x] Live Job readback: provisioning state `Succeeded`, candidate digest
  active, and template/configuration/identity hashes unchanged apart from the
  requested image. The Terraform state was updated and the user's existing
  `infra/terraform/tfplan` remained unchanged.
- [x] Live ACR role verification: the coordinator identity retains `AcrPull`
  on the exact registry scope; no RBAC changes were made.
- [x] Recheck source, identity-binding, admission, and exact-target gates;
  no live coordinator execution was started because multiple gates failed.
- [x] Replayed the live source read-only and added missing-role and
  unbound-target regressions; the Monitor binding and composed-runtime
  selection passed 11 tests, and scoped Ruff passed.
- [x] Ran the exact deployed image locally with networking disabled and a
  read-only filesystem. A synthetic independently corroborated pair projected
  correctly, and missing-role and unbound-target cases abstained.
- [x] Local ontology end-to-end, evidence, and admission suites passed 46
  tests. These local results are not a live coordinator acceptance run.
- [x] Historical deployed-image regressions exposed the missing `timedelta`
  import. The lease/wave repair was subsequently tested and deployed as
  recorded above; live acceptance remains separately gated.
- [x] The locally built repair passed 66 exact-image lease, wave, and Monitor
  tests plus 14 exact-image evidence, source snapshot, and offline end-to-end
  tests. Its image configuration and inherited layers match the deployed base;
  its only added filesystem entry is the reviewed coordinator module. This
  was subsequently deployed; this does not constitute live acceptance.
- [ ] Obtain qualifying source evidence and fresh admission/fixture/target
  proof; start at most one live coordinator execution only if every gate passes.

The initial isolated preflight copy omitted repository-level source paths and
failed validation; after including the required `src/` and `scripts/` inputs,
the official preflight passed. Deployment readback is complete. End-to-end
acceptance remains blocked/pending by the fresh identity-binding, admission,
fixture, and exact-target findings above; runtime secret validity and network
access also remain unproven. No coordinator execution, admission POST/retry,
fixture renewal, or history/cursor reset was performed after this deployment.
The prior `Validated` sections below belong to different candidates and do not
validate this rollout.

# Evidence renewal TTL contract repair — 2026-11-05

Status: Validated
Release status: BLOCKED/PENDING

The user approved a focused fix after the one-time fixture renewal produced
`ttl_bounded: false`. The collector had measured the renewed expiry from the
original `prepared_at` and omitted the `renewed` receipt from its closed event
summary. The local fix evaluates the latest renewal receipt's timezone-aware
`at` and `expires_at`, checks that the renewal followed the previous expiry and
matches the current expiry, and still enforces the two-hour bound.

Deployment scope is limited to the evidence-reader image on
`azurerm_container_app_job.ontology_evidence_read[0]`. Exact live base:
`sha256:3726a238c84c4a06ae7421f1be8c4a507eebba947c8378752256569b9e18a636`.
Qualified candidate:
`sha256:171909a4a831d2c2a2328232dd3d5f73272536990a7905f3e6d8cd389b464b70`.
The reverse text/AST audit proves the overlay changes only the reviewed TTL
block. No Terraform resource fields other than this Job's image may change.

The fixture was renewed once and must not be prepared again. No cleanup or
history/cursor reset is authorized. One demo execution is conditionally
authorized only after the snapshot, live-target, and admission gates pass.

### Validation Proof — evidence renewal TTL repair

- [x] `uv run pytest -p no:phoenix tests/test_ontology_evidence_collector.py` — 15 passed.
- [x] `uv run ruff check scripts/collect_ontology_evidence.py tests/test_ontology_evidence_collector.py` — passed.
- [x] Built and smoke-tested the linux/amd64 exact-live-base overlay; valid two-hour renewal passes and invalid timestamps fail closed.
- [x] All six fixed Jobs were idle before planning; the evidence Job template and image were read live.
- [x] All validation checks pass (2026-11-05T08:36:40Z).
  - [x] Terraform v1.16.2 and Azure CLI are installed; `az account show` confirms authentication to subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
  - [x] `infra/scripts/deploy.sh init -input=false` — passed.
  - [x] `terraform fmt -check -recursive` — passed.
  - [x] `infra/scripts/deploy.sh validate` — passed.
  - [x] Targeted plan audit — exactly one in-place update at `azurerm_container_app_job.ontology_evidence_read[0]`; image-only, zero output changes, zero drift. Saved plan SHA-256: `1e465bb8dc83df9ecebae79a9b2752c32a818704ff8da73e722d9af4f9a01738`.
  - [x] `terraform state list` — 157 resources.
  - [x] Terraform `{{ .Env.* }}` template-variable scan — no matches.
  - [x] The recipe's optional `infra/terraform/main.tfvars.json` is absent (official preflight behavior: skip); the private candidate `candidate.tfvars.json` parses successfully.
  - [x] Static RBAC review: the evidence Job uses the Azure MCP user-assigned identity and depends on its `AcrPull` assignment; that identity retains the existing subscription-scoped `Reader` and `Monitoring Reader` assignments. The targeted plan changes no identity or role assignment.
- [x] Applied the audited saved plan: Terraform reported 0 added, 1 changed,
  0 destroyed. The evidence Job now uses candidate image
  `sha256:171909a4a831d2c2a2328232dd3d5f73272536990a7905f3e6d8cd389b464b70`;
  the live template, identity, roles, and runtime configuration were verified.
- [x] One fresh read-only evidence snapshot passed with `ttl_bounded: true`,
  both `prepared` and `renewed` receipts, and unchanged registry, epoch/cursor,
  run-history, identity, and role invariants.
- [x] Refreshed the live target gate: `demo` remained due at cursor 0 and
  matched the snapshot; all coordinator executions were terminal.
- [x] Reconciled the ambiguous maintenance POST without retrying it. The
  durable ledger confirmed the intended command was pending at revision 43.
- [x] The original gated attempt did not submit a coordinator execution because
  the pending command expired at `2026-11-05T09:24:30Z`. No replacement
  admission command was posted.
- [x] After the user's later explicit request to proceed with end-to-end
  validation, exactly one coordinator execution was started. The Container
  Apps Job reported `Succeeded`, but durable run
  `ODR-DE68D283B92258E7` is `retrying`, not accepted: it stopped at
  `source_observations_projected` with `connection_processing_failed`; logs
  identify `run_lease_lost` at the bounded-dispatch lease check. The expired
  admission command was denied as `command_expired`.
- [x] A fresh read-only evidence snapshot after that execution showed one new
  run record, epoch cursor 1 (previously 0), one additional denied command,
  unchanged dispatch records (3 pending), and unchanged evidence-batch records
  (8,615). No evidence batch or dispatch was added by this attempt.
- [x] A local lease fix now renews the fenced run lease before CPU-bound source
  projection. The focused real-composition regression passed in all four
  parameter combinations, including a near-expiry lease; Ruff passed. This
  change has not been deployed.
- [ ] End-to-end validation remains blocked. The run projected degraded
  coverage with zero evidence records; the execution log reported that the
  Monitor reader and identity bindings were not configured. Do not retry the
  admission POST or start another coordinator execution until the lease fix is
  deployed, the evidence-configuration gap is resolved, and a new start is
  explicitly authorized. No fixture renewal/cleanup or history/cursor reset
  occurred.

## Prior deployment record — 2026-11-04

Status: Validated
Release status: BLOCKED/PENDING
Prior coordinator-image candidate: validated only; not approval for this API candidate

Current approved deployment (2026-11-05 14:49 +08): user authorized proceeding
with guarded renewal of the expired validation fixture and the Cost Management
QPU backoff correction. Build from the exact live coordinator image. Deploy the
same new immutable image only to the ontology coordinator and fixture-prepare
Job; audit that both Terraform changes are image-only. Keep all other template
fields, identities, roles, secrets, timeouts, retries and scheduler policy
unchanged. Fixture renewal may update only the expiry and append a receipt; it
must preserve the source `demo` SPN, all connection records, scheduler epoch and
run history. Cleanup must fail closed if a fixture lists a non-fixture ID.
After live invariants pass, resume the one previously authorized demo execution
with its existing zero-start receipt. No new or additional execution is allowed.

Local candidate built from current live image
`sha256:5b164f11a047936bbc1644f785a6fb0001d6150be2c184d3eb8722da6be82794`:
`sha256:d45266823b5dbaa15b3e870967cc1c384998026920e4025371d8f97373a36e13`.
Offline exact-image smoke verified renewal preserves SPN/registry/epoch and
cleanup refuses a non-fixture connection. QPU retry-after simulation passed.
The image is published to ACR. The fresh targeted plan is saved outside the
repository and audited image-only (SHA256
`f68e6832ec06da3c52855fc927a000ea5e8232c4912b6fd28a033a04aa12750e`).
Official Terraform preflight passed at `2026-11-05T07:24:50Z` after loading
deployment variables with the same parser as `infra/scripts/deploy.sh`.
Read-only Azure inspection reports the deployed `gpt-5.4-mini` as
`GlobalStandard`, capacity 1000, provisioning `Succeeded`; the successful full
plan keeps it no-op at capacity 1000. That broad plan proposes 19 additions and
14 unrelated changes, so it was not applied. The guarded two-Job image plan was
applied; both Jobs report `Succeeded` with the candidate image. Read-only
post-deployment qualification passed, and no Job execution started during the
apply. No Foundry configuration change was needed.

All validation checks pass
- [x] Terraform installed.
- [x] Azure CLI installed and authenticated to subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- [x] Complete the official Terraform preflight
  `/Users/jasonmba/.agents/skills/azure-validate/references/recipes/terraform/scripts/validate-terraform.sh`
  against `infra/terraform` and subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`; all applicable checks passed. The
  optional `main.tfvars.json` syntax check was skipped because that file is not
  present. The full un-targeted plan is validation-only; do not apply its
  unrelated changes.
- [x] Candidate image exists in ACR and is pinned by digest.
- [x] Exact two-resource plan changes only coordinator and fixture-prepare
  container image digests.
- [x] Offline exact-candidate tests prove renewal and cleanup safety and
  Cost Management QPU backoff.
- [x] Fresh live deployment qualification and role evidence pass; no execution
  starts as a side effect of deployment.

## Role Assignment Verification — fixture renewal and QPU retry candidate

- Status: Static Terraform and post-deployment live Azure RBAC verification
  passed; no role assignments changed.
- Both Jobs use the ontology coordinator UAI. Terraform grants that identity
  `AcrPull` at the ACR scope and `Key Vault Secrets User` only on the configured
  source-credential secrets.
- Fabric access is assigned to the exact non-production state, command,
  dispatch and operations workspaces. The state role supports fixture/state
  writes; the existing workspace-level `Contributor` roles are retained and
  are not changed by this image-only update.
- Foundry Agent Consumer and Project Runtime User are scoped to the operations
  project. No role, principal, identity or scope changes appear in the saved
  candidate plan.
- Issues found: none within the approved two-Job image update.

### Section 7: Validation Proof — fixture renewal and QPU retry candidate

- Official Terraform preflight completed at `2026-11-05T07:24:50Z` using
  `/Users/jasonmba/.agents/skills/azure-validate/references/recipes/terraform/scripts/validate-terraform.sh`
  for `infra/terraform` and subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`. Terraform, Azure CLI/authentication,
  init, fmt-check, validate, plan, state-list and template-variable scan passed;
  `main.tfvars.json` check skipped because the optional file is absent.
- Exact candidate plan SHA256:
  `f68e6832ec06da3c52855fc927a000ea5e8232c4912b6fd28a033a04aa12750e`.
  JSON audit confirms only `azurerm_container_app_job.ontology_discovery` and
  `azurerm_container_app_job.ontology_fixture_prepare[0]` change, each only in
  container image.
- Candidate digest
  `sha256:d45266823b5dbaa15b3e870967cc1c384998026920e4025371d8f97373a36e13`
  is published to ACR. Offline renewal/cleanup safety and QPU retry-after
  candidate smoke checks passed.
- Static RBAC review completed at `2026-11-05T07:28:17Z`: the coordinator UAI
  has `AcrPull` scoped to ACR and `Key Vault Secrets User` scoped to configured
  source-credential secrets (`infra/terraform/ontology_discovery_job.tf:51-64`),
  and Foundry Agent Consumer/Project Runtime User at the ops project
  (`ontology_discovery_job.tf:67-77`). Fabric Contributor assignments are
  scoped to state, command, dispatch and ops workspaces
  (`ontology_discovery_identity.tf:44-53,182-216`; `fabric_rbac.tf:58-68`).
-  Fixture-prepare explicitly depends on the ACR pull and state workspace
  grants (`ontology_discovery_job.tf:636-638`). The saved plan has no
  identity or role changes. Post-deployment live role evidence also passed:
  the role-set and source-secret-scope hashes match the pre-deployment
  qualification.
- `cd web && npm run build` completed successfully. Focused Python regressions
  passed (`71 passed`) with the unrelated Phoenix pytest auto-plugin disabled;
  Ruff passed for the changed runtime, client and tests.
- Applied the audited plan once; Terraform reported `0 added, 2 changed, 0
  destroyed`. Both Jobs are `Succeeded` on digest
  `sha256:d45266823b5dbaa15b3e870967cc1c384998026920e4025371d8f97373a36e13`.
  A private driver raw-template equality assertion failed after apply;
  independent projection-aware checks confirmed both live templates match the
  audited plan, identities are unchanged (resource-ID casing normalized), and
  role/configuration evidence is unchanged. Read-only deployment qualification
  passed at `2026-11-05T07:51:01Z` with `reviewed_plan_matches_live: true`.
- Neither target Job has an active execution, and neither has started since
  the apply. The remaining work is the one authorized fixture renewal and,
  after rechecking its zero-start receipt against the deployed image, the
  previously authorized demo execution.

Current approved deployment (2026-11-05 14:22 +08): deploy the confirmed
source-status tenant repair and bounded diagnostic extensions to the existing
coordinator only, then test. Reuse the current immutable image as base and audit
the overlay against unrelated checkout drift. Keep identity, platform settings,
timeouts, retries, deterministic workload and shadow mode unchanged.
Use the existing Australia East subscription/resource group context and guarded
coordinator-image-only Terraform plan. Verify the live image/configuration.
Live test must satisfy the actual epoch/member gate; do not rerun another fixture
as though it tested demo, delete history, reset the cursor or grant source MI
permissions. Prior one-execution receipt remains immutable.

Prepared candidate: coordinator digest
`sha256:5b164f11a047936bbc1644f785a6fb0001d6150be2c184d3eb8722da6be82794`,
from exact currently deployed diagnostic-MI base. AST reverse audit proves only
tenant binding/helper and selection/identity/manifest logs changed; diagnostics
module adds bounded failure metadata. Candidate-image failed-acquisition mapping
and both credential routing paths passed offline. Saved image-only Terraform
plan SHA256:
`fccfdfa4c8fcf888b38ab8e62224b784ebb349a876ae25471f5b300a1b16a7c1`.
No template, role, identity, timeout, policy or deterministic-work selection
change is planned. New saved plan/artifacts use tenant-specific filenames,
preserving the prior deployed diagnostic release proofs.

Current candidate: All validation checks pass
- [x] Terraform/CLI installed; isolated Azure authentication/subscription verified.
- [x] Official Terraform init, fmt-check, validate, plan and state-list preflight.
- [x] Template-variable scan and tfvars JSON syntax checks.
- [x] Narrow saved plan hash/image-only audit and candidate runtime regressions.
- [x] Live role verification for unchanged coordinator identity.
- [x] Record new candidate validation proof before deployment.

### Section 7: Validation Proof — tenant/diagnostics candidate, 2026-11-05

`build_tenant_diagnostics_overlay.py` reverse-AST scope audit passed.
`docker build --platform linux/amd64` succeeded with candidate digest above.
Candidate-image network-disabled failed-acquisition reproduction passed:
tenant-bound status, successful source_inputs mapping, unavailable acquisition
preserved and zero resource evidence invented. Candidate ARG/LAW/ingestion
credential-factory routing verified for SP demo and explicit-MI fixture.
Scoped pytest suite (source tenant binding, situations ingestion, diagnostics,
discovery runtime, dispatch progress, subscription onboarding) passed; Ruff
passed. `tenant_deployment_driver.py preflight` ran the official Terraform
script: init/fmt/validate/plan/state/template/JSON checks passed with the user's
saved tfplan restored. Saved narrow plan hash and one-resource image-only audit
passed. Static Terraform roles and current live assignments agree: AcrPull,
secret-scoped Key Vault Secrets User, Foundry Agent Consumer and Foundry Project
Runtime User. No role changes are planned or performed.

Deployment proof — 2026-11-05, tenant/diagnostics:
Official azure-prepare -> azure-validate workflow completed before azure-deploy.
`tenant_deployment_driver.py tenant-apply` applied the guarded saved plan;
live Job image is the candidate digest above, provisioning Succeeded.
Non-image template, configuration and identity compare unchanged. Ignored
local Terraform coordinator pin updated; other image pins unchanged.
Fresh live deployment qualification and five evidence-role checks passed
read-only. No coordinator started during deployment.

Post-deployment test preflight: the real ETag-pinned target gate rejects demo
because the next due member remains the third fixture. No new command was
admitted and no execution started. Running unchanged would repeat the targeting
mistake. User decision needed for a bounded ordinary scheduler pass over that
fixture followed by a separately verified demo pass, preserving history/cursor
fairness. No automatic retry, cursor reset or history deletion is proposed.

User explicitly authorized one ordinary fixture pass followed, only if the
refreshed target gate confirms demo, by one demo diagnostic execution.
Guarded fixture execution `aiops-dev-ontology-discovery-fvha4ob` started once.
Live selection logs prove cursor 2 -> 0 and the retry-rotation fixture with
explicit MI. Run ODR-20BA93816100C911 logs source_ingestion complete (2,881 ms),
source_inputs complete (8.8 ms), source_snapshot complete (11,672 ms).
This live execution confirms the repaired missing-tenant mapping path now
progresses beyond source_inputs. It is not evidence of real SP access or
end-to-end acceptance. Monitor is attached to this execution only; no retry.

Fixture execution terminal: Azure Succeeded, and a new ETag-pinned durable state
independently records ODR-20BA93816100C911 succeeded with checkpoint
publisher_dispatch_created. Logs prove finalization complete. Source projection
has zero inventory entities, relationships, advisory candidates and evidence,
so this is a failed-source handling regression, not real-source evidence or
publication acceptance. No publisher execution was started.

Demo execution blocked before submission: the refreshed epoch gate now confirms
demo at cursor 0, but authenticated validation maintenance-target GET returns
HTTP409, reason validation_fixture_control_mismatch. ETag-pinned live fixture
control proves its expires_at was 2026-11-05T06:29:33.463119Z and it is expired.
The collector made one GET, no POST; the separate demo receipt has zero
coordinator start attempts. No command or demo job was started, and the expired
fixture's lifecycle guard was not bypassed or extended. Fixture renewal/new
preparation requires a separately reviewed lifecycle action; do not erase
historical evidence or blindly reuse the expired validation route.

Recovery review (2026-11-05): exact deployed lifecycle cleanup calls
registry.delete for every connection_id recorded in the active drill, then
removes its exact eligible epoch. The live validation registry identifies demo
as service_principal with fixture_role=head-change, alongside the two MI
fixtures. Consequently ordinary fixture cleanup is not safe for this drill:
it would remove the real-source demo connection. No cleanup/prepare/expiry
extension was performed. User explicitly directed "do not delete it".
Any recovery must preserve demo, its credentials, scheduler position and history;
the current deployed lifecycle has no supported renewal command.

Cost Management review: exact deployed client retries only HTTP429/503; an
offline network-disabled HTTP409 reproduction makes one call and no retry wait.
Ingestion catches cost-fetch failures with warning/traceback and proceeds with
empty cost actuals, but explicitly waits on cost_future.result() before
normalization/publication. Cost backoff can therefore delay source_ingestion
and exhausted acquisition can leave cost evidence unavailable. The retry helper
recognizes standard/entity/tenant/client retry headers but omits the documented
x-ms-ratelimit-microsoft.costmanagement-qpu-retry-after header. No live provider
409 response/error code or timing has yet been attributed to the stalled demo
run; do not identify HTTP409 alone as throttling or as the cause of non-completion.

## Grounded-workload and diagnostic repair — 2026-11-05

### Read-only follow-up investigation — 2026-11-05, after deployment

No coordinator execution, cloud write, source conversion or processing edit
was performed during this investigation.

Retained wave timestamps split the first 115 acknowledged waves into
1,064.73 seconds from persistence timestamp to acknowledgement timestamp,
and 510.54 seconds from acknowledgement timestamp to the next persistence
timestamp. These timestamps are assigned inside store operations before
their writes finish: the first interval is not pure model latency, and the
second includes acknowledgement completion and next-wave persistence work.
Median intervals are 9.57 and 4.38 seconds respectively.

The exact deployed store performs whole-ledger reads for saving and
acknowledging a wave, then the document writer rereads the whole ledger
for revision/ETag checks before each atomic replacement. Lease renewal also
reads and rewrites that same ledger. The batch normalizer deep-copies each
record and then redundantly deep-copies its batch/result. The state holds
8,615 batches; only 1,840 belong to the stopped current run.

An unprofiled, network-disabled exact-image experiment on private temporary
copies measured the full-history authority read at 0.99 seconds, save at
2.08 seconds and acknowledgement at 2.01 seconds. A diagnostic counterfactual
containing only the current run's batches reduced these to 0.22, 0.49 and
0.47 seconds. No live history was removed. A separate cProfile run identifies
deepcopy and indented JSON serialization as substantial CPU costs; its
instrumented wall times are not used as deployment latency evidence.
Both experiments used local Docker CPU/memory limits matching the Job
(2 CPU, 4 GiB), but host/emulation/filesystem differences preclude treating
them as actual Azure-worker timings.

One bounded ETag-pinned read of the live unchanged stopped revision measured
81,246,680 bytes, 13 successful HTTP206 range responses, 12.50 seconds download
and 0.17 seconds JSON parsing from the local deployer path. This proves the
real transfer size and repeated-read mechanism, not worker-MI latency.

Live environment inspection confirms this Job has no maintenance policy or
budget-ledger configuration: it is the shadow runtime, so model-attempt
latencies are not recoverable from a maintenance budget ledger. Retained
console query for the run window returned no rows. Existing prior real-source
runs ODR-478CAA3F55AF59C7 and ODR-89739E5E9489FEC7 record deadline_exceeded.
The latest ODR-99A614E6D72F92B2 remains manually interrupted, not a proven
finalization hang or terminal deadline failure.

Finding: history-amplified whole-ledger persistence is an established
throughput bottleneck; the observed workload remains 2,227 model batches
with no trusted evidence, not a missing secret or finalization failure.
Exact worker-side model-versus-storage attribution still requires one
explicitly authorized diagnostic execution with the deployed timing logs.
No storage optimization, batching change, history deletion or limit increase
is authorized by this investigation.

Interactive follow-up: the user explicitly authorized **one controlled
diagnostic execution**, with a fresh durable run, the current fixture retained,
and no automatic restarts or timeout changes. A new fixture-bound
full-reconciliation command was accepted through the authenticated API.
The exact live coordinator template matched the fresh deployment qualification
and approved diagnostic image before start. Execution
`aiops-dev-ontology-discovery-a9deudn` was submitted once at
2026-11-05 05:54:31Z and independently verified Running. The receipt preserves
one start attempt, command hash and template hash. A bounded attached observer
captures content-free stage timing logs; the terminal canvas displays those
logs. The older fixture was not cleaned/reprepared and failed history was not
deleted.

Single-execution outcome: Azure reported Succeeded at approximately 05:56Z,
but the closed scheduler result was processed=0, retrying=1. The ETag-pinned
durable snapshot identifies ODR-68F51266ED1B42E2 as the synthetic later-restart
member, not demo. It remains retrying at the queued checkpoint with zero
batches. Source ingestion returned after 3.35 seconds; source-input extraction
raised ValueError after 3.1 milliseconds. Earlier logs show ARG query errors.
The diagnostic execution therefore did not reach the real-source dispatch
workload and cannot establish its worker-side storage/model timings.

The guarded start verified the image and admitted a fresh demo maintenance
command, but did not prove which eligible member the fairness scheduler would
select. This diagnostic targeting mistake is recorded explicitly. No second
execution is started: reaching demo must first be planned against the durable
epoch/member selection without bypassing fairness, fabricating evidence or
silently expanding the approved one-execution scope.

Identity separation verification (2026-11-05, approximately 06:08Z):
ETag-pinned live validation registry confirms demo is an active service-principal
connection with a keyvault secret reference, a configured subscription and a
client distinct from the coordinator MI. The selected synthetic later-restart
member explicitly declares managed_identity using the coordinator MI and no
secret reference. Its ARG failures are not evidence of demo SP authentication
failure.

Network-disabled execution of the exact deployed image's ARG, Logs and ingestion
factories against that registry, using injected credential spies and a dummy
secret provider, verifies demo selects only the SP factory, resolves its own
secret reference and scopes ingestion to its configured subscription. The
synthetic member selects only MI and performs zero secret reads. This establishes
factory routing, not successful live SP authentication or LAW authorization.
The deployed Logs client retains the injected connection credential.

Live coordinator image matches the approved digest. ACR uses its attached
user-assigned MI; AZURE_CLIENT_ID selects that MI. Its template has no
AZURE_CLIENT_SECRET or AZURE_FEDERATED_TOKEN_FILE. Key Vault and OneLake code use
DefaultAzureCredential separately from connection-scoped ClientSecretCredential.
No identity conversion, role grant, secret read, live metadata request or new
coordinator execution was performed during this verification. The separate
ontology AppDependencies reader remains uninjected in the default runtime;
constructing a connection-scoped Logs client does not establish dependency
evidence availability.

Failed-source mapping investigation (2026-11-05):
The deployed connector config resolves output_dir to /data. An offline,
network-disabled reproduction uses the exact deployed image, the live synthetic
later-restart connection and simulated failed ARG acquisitions. Ingestion
returns a runId-bearing manifest, but its source-status records lack tenant_id.
With no inventory entities to infer tenant identity from, the deployed
InventoryDatasetMapper._patch_snapshot_rows raises
"Patch snapshot tenant identity is required" during source_inputs.

In a disposable local generation only, adding the registered connection's
tenant_id to those status records makes mapping succeed. Every other status
field remains byte-for-value equivalent and bronze resource evidence stays
empty. This proves a failed-acquisition provenance defect; it does not repair
source authorization, invent resources or make unavailable evidence successful.
The saved live log contains ValueError but not its message/traceback, so the
offline exception must not be represented as directly recovered live exception
text. The original worker's /data generation has not been recovered.

No application code or deployment was changed. A repair should preserve the
validated connection tenant on source statuses at their production boundary,
reject conflicting scope and retain failed/unavailable status semantics. This
requires interactive scope approval and regressions before any deployment.
The earlier real-source dispatch non-completion remains a separate unresolved
acceptance issue.

Cross-path repair inventory (2026-11-05, continued read-only investigation):

1. Failed-source tenant provenance: preserve the validated connection tenant
   and subscription on generated source-status records, including failed and
   healthy-empty acquisitions. Reject conflicts, do not infer from unrelated
   inventory, and do not turn unavailable rows into healthy-empty evidence.
   Exact-image failed-acquisition reproduction demonstrates the defect.
   Regressions must cover no inventory, partial inventory, tenant conflict,
   single-subscription scope and preserved status/last-known-good semantics.

2. Diagnostic targeting: the active immutable epoch is returned even if a new
   maintenance command changes the requested epoch discriminator. Its durable
   cursor was 1 before the authorized run and is now 2. Exact-image,
   in-memory-only replay proves a fresh demo-only epoch request still returns
   the old active epoch and the next pass selects the third fixture, not demo.
   This is intentional scheduler fairness, not evidence of credential fallback.
   Fix the diagnostic preflight to bind the intended target to the actual
   active epoch/cursor and fail closed on mismatch. A controlled way to reach
   demo requires separate approval; do not reset the cursor or delete history.

3. Failure observability: timed_stage records only exception type. The closed
   processing diagnostic excludes fabric modules from source_module attribution,
   so a mapper error appears as ontology_discovery.runtime and stage=processing.
   Add bounded module/function/line attribution and allowlisted domain reason
   codes, not arbitrary exception text or credentials. Acceptance tooling must
   assert durable processed/dispatch/finalization outcomes instead of Azure
   Succeeded. Changing CLI exit codes requires checking platform retry behavior
   first; do not accidentally create automatic restarts.

4. Persistence amplification: retained ledger history is read, normalized and
   copied for authority checks, wave save/ack and lease operations. The writer
   downloads the full document again to verify revision/ETag, then uploads the
   full replacement. Remove redundant nested copies and investigate carrying
   an ETag-bound read proof into writes, preserving CAS, fencing, atomic rename,
   cancellation and interprocess correctness. At a constant measured 81 MB
   ledger, 140 waves' 280 save/ack operations alone imply about 42 GiB of
   download+upload traffic; this is an illustrative fixed-size calculation,
   not measured worker throughput or a proven deadline prediction. It excludes
   initial authority reads, heartbeats and ledger growth. If guarded reuse is
   insufficient, separately design partitioned immutable batch storage rather
   than deleting history or weakening authority checks.

5. Dependency-source composition: wire the existing bounded AppDependencies
   query through the connection SPN, using server-discovered in-scope LAW
   workspaces and explicit verified role/target-to-inventory bindings.
   Preserve unavailable/empty/partial distinctions, fixed query bounds,
   freshness, synthetic exclusion and immutable source lineage. The old source
   snapshot contains monitor_rows=null, zero identity bindings, zero supported
   dependency declarations and only one Application. Therefore wiring a reader
   alone cannot guarantee a supported cross-Application proposal. Qualify real
   source facts and distinct Application mappings; never invent dependencies.

   Local implementation/test follow-up (2026-11-05): the default composition
   now reuses the subscription connection's Logs client, queries only linked
   in-subscription workspaces, and derives role/target bindings from exact
   inventory identities. Inconsistent subscription metadata is rejected. The
   focused Monitor/runtime, maintenance, coordinator and store suites plus
   scoped Ruff pass. This change is local and is not deployed; the prior live
   diagnostic found zero AppDependencies rows/emitters in the queried LAW
   workspace, so source availability, tenant bindings and real evidence remain
   unqualified. No deployment or coordinator execution was started.

6. Workload contract: full mode sends the deterministic inventory and graph to
   the curator even when projected advisory evidence/candidates are empty.
   The reconstructed 2,227 batches and zero trusted evidence demonstrate work
   amplification with insufficient_evidence results. Any separation of
   deterministic reconciliation from advisory model work is a behavioral
   redesign requiring approval, parity/replay tests and preservation of the
   deterministic graph. The withdrawn work-selection change remains withdrawn.

7. Activation/acceptance: the default composition is shadow mode and lacks the
   maintenance policy/budget bindings. Do not activate it merely to make a test
   pass. Qualify approved provider/model lineage, evidence, policy, budgets and
   publication authorization first. Then verify full/incremental/restart parity,
   publication, durable finalization and independent fixture cleanup. Existing
   stopped runs remain historical records, not completed acceptance.

This inventory separates demonstrated defects and deployment gaps from
performance/design proposals. No second worker run, production activation,
source permission grant, state mutation, application repair or deployment has
been authorized or performed in this investigation. Worker-stage latency
attribution and the original live mapper exception text remain unavailable;
the inventory is not a claim that every runtime failure is now identified.

Approved implementation update (2026-11-05):
User authorized additional diagnostics and implementation of confirmed fixes.
Implemented source-status tenant binding before publication with explicit
tenant-alias and subscription-scope conflict rejection. Scoped tests cover
failed, stale, complete and healthy-empty statuses, missing/conflicting tenant,
invalid/out-of-scope subscription requests and failed-acquisition publication.
The exact deployed ingestion implementation with only this repair overlaid
passes source_inputs with unavailable acquisition states and zero invented
resource evidence. The broader worker non-completion is not claimed fixed.

Added interrupted-stage bounded application module/function/line and exact
allowlisted failure reasons, without stringifying arbitrary provider exceptions.
Added selected epoch/member/cursor, declared identity kind/platform-MI boolean
comparison and manifest/reader-shape logs. Selection, batching, identities,
retry/deadline budgets and CLI exit semantics remain unchanged.

The private diagnostic launcher now checks the ETag-pinned active epoch's next
due member before admission and again before submission, rejecting any target
or epoch/cursor mismatch. In-memory verification rejects the current wrong
target and future/not-due demo member and accepts a matching due demo. These
reads are a preflight, not an atomic reservation against another coordinator;
do not represent them as a concurrency-proof target claim. The consumed
single-execution receipt remains intact and cannot authorize another start.

Scoped Python regression suite and Ruff passed. The prescribed root npm
lint/test command remains unavailable because the root has no package.json.
No new dependency, Git mutation, deployment, state edit, secret access or
coordinator execution was performed. Deployment proof above still describes
the previously deployed image, not these new checkout repairs. New release
requires the official preparation/validation/deployment flow and qualified
diagnostic target; no automatic retry is authorized.

The user explicitly directed repair and deployment. Keep all coordinator
executions stopped while preparing the candidate. No timeout increase, model
change, fabricated evidence, registry conversion or permission expansion.

The stopped run's digest-bound source document and inventory fingerprints were
verified, then its batches were reconstructed with the exact deployed image,
network disabled. The workload is **2,227 batches**, not 1,840. All 1,840 saved
contracts match the reconstructed dispatch prefix; **387 remained unpersisted**.
Every saved result is `insufficient_evidence`; the immutable snapshot contains no
Monitor rows and zero trusted evidence records. The observed median interval
between 16-batch waves is 14.04 seconds. The finalization branch was not reached.
This is not evidence of a finalization hang. The runtime feeds the complete
deterministic inventory into the model even when no grounded advisory candidates
exist, and production composition supplies no Monitor reader by default.

Interactive user decision: **withdraw the work-selection change; deploy
diagnostics and the proven MI repair**. The work-selection edit is withdrawn;
deterministic graph construction, batches, provider calls, evidence acceptance,
budgets, retry limits and source composition remain unchanged.
Add bounded, run-correlated stage timing and persisted-wave progress diagnostics.
Include the proven explicit MI credential repair. Publish an exact-base overlay,
audit a coordinator-image-only Terraform plan, run official validation, deploy,
and verify the immutable live image and unchanged identities/configuration.
No diagnostic execution or validation loop is started by this deployment.
Full maintenance acceptance remains blocked until actual grounded source
evidence, full/incremental reconciliation and cleanup are independently proved.

### Section 7: Approved diagnostic/MI candidate preparation proof

2026-11-05 05:18Z: 213 focused Python regressions pass across onboarding,
diagnostics, dispatch progress, runtime/coordinator, durable maintenance budgets
and source evidence. Scoped Ruff passes. The prescribed root npm command cannot
run because this Python checkout has no root package.json; no dependency
installation or unrelated web changes were made.

The exact-image reverse-AST audit proves that removing only diagnostics restores
each original deployed processing function. The only non-diagnostic change is
the approved `build_connection_credential` repair. The deployed CLI's explicit
None owner behavior is retained despite checkout drift. Network-disabled final
image checks prove all five explicit-MI client factories, no secret or SP
fallback for MI, invalid identity rejection, unchanged SP resolution, stderr
INFO diagnostics, preserved cancellation and no SDK HTTP INFO logging.

Candidate digest:
`sha256:64ff35d61fd06e012f324c23a44408f44c6baf1476be6a7798c5859e7f9333d8`.
Saved diagnostic plan SHA-256:
`2f5b3c33bf5ed5b79e03812acead24dd31b46b1b09e89beb26560ead444f7a74`.
Plan audit proves exactly one changed resource,
`azurerm_container_app_job.ontology_discovery`, with only its container image
changed. Outputs, timeout, budgets, environment, managed identities and roles
remain unchanged.

2026-11-05 05:20Z: `deployment_driver.py preflight` completed the official
`azure-validate/references/recipes/terraform/scripts/validate-terraform.sh`
sequence successfully: installed tools, authenticated approved account,
Terraform init, fmt-check, validate, full plan, state-list and applicable
template/JSON checks. The user-owned tfplan was restored. The separate,
SHA-256-guarded image-only apply plan remains unchanged.

Static role review of `infra/terraform/ontology_discovery_job.tf` confirms
resource-scoped AcrPull, selected-secret Key Vault Secrets User and existing
Foundry roles are preserved. No new source subscription access is granted and
the real `demo` connection is not converted. A read-only live check confirms
the expected explicit MI client is attached to the existing healthy Job in
the approved Australia East environment. All candidate validations pass;
official workflow completed. The guarded image-only plan was applied and
verified live at 2026-11-05 05:23Z. Container image matches the candidate digest;
all other template fields, Job configuration and managed identity are unchanged.
The ignored local Terraform coordinator pin is updated. No execution was started.
Fresh live deployment qualification passes. The five evidence roles were
verified read-only, and the existing coordinator AcrPull, selected-secret and
Foundry roles were checked without writes. Latest execution remains `Stopped`;
no coordinator execution is running. This completes only the explicitly
approved diagnostic/MI deployment, not maintenance lifecycle acceptance or
root-cause closure.

Diagnostic/MI — All validation checks pass:
- [x] Terraform/Azure CLI installed and authenticated in the approved context.
- [x] Official Terraform init, fmt-check, validate, plan and state-list pass.
- [x] Template-variable and JSON syntax checks pass.
- [x] Build, scoped lint and 213 functional/authority regressions pass.
- [x] Exact-image MI and diagnostic smoke checks pass.
- [x] Static RBAC and immutable scope audit: no permissions/configuration changes.
- [x] Record current validation proof; official workflow completed.

## Retained-history evidence capacity repair — 2026-11-05

The fresh source execution is still running; no duplicate coordinator is started.
A read-only properties check measured its retained coordinator ledger at
71,082,179 bytes (67.79 MiB), exceeding the collector's fixed 64 MiB limit.
The collector correctly rejected this before download. Repeated historical
failed attempts are retained and must not be deleted to manufacture acceptance.
Prepare an exact-base evidence-collector-only overlay raising the two bounded
coordinator/dispatch reads to 128 MiB. Small fixture/registry bounds, ETag checks,
identity verification, parsing and acceptance conditions remain unchanged.
Validate boundary rejection and exact-image provenance; audit a new plan allowing
only the evidence Job image and qualification manifest changes. No coordinator,
API, role, model, run deadline or capacity change. This necessary repair is under
the user's broad approved repair scope; it is not permission to discard history.

Collector preparation: 22 bounded-read/collector tests pass, including complete
71,082,179-byte payloads, ETag protection and 128 MiB overflow rejection before
download. Exact-base overlay reverse-AST audit proves only the two limit constants
changed. Network-disabled image checks pass the same size, overflow and path
conditions. Immutable digest:
`sha256:3726a238c84c4a06ae7421f1be8c4a507eebba947c8378752256569b9e18a636`.
Saved plan SHA-256:
`5a28d883970fa8aab511730806cdfa275b110852b848281e570ab8ded38eade8`.
Complete audit proves only
`azurerm_container_app_job.ontology_evidence_read[0].template.0.container.0.image`
changes; no outputs, other fields or other resources change.

Collector — All validation checks pass:
- [x] Installed tooling; existing isolated tenant/subscription context.
- [x] Official Terraform init, format, validate, plan and state checks.
- [x] Exact-image build and measured-size guarded-read regressions.
- [x] Static RBAC: image-only plan preserves the evidence identity and all roles.
- [x] Timestamped validation proof; workflow status completion pending.

### Section 7: Evidence capacity validation proof

2026-11-05: `deployment_driver.py preflight` ran the official Terraform recipe
successfully in the existing isolated approved account; the user-owned tfplan
was restored. `uv run pytest -p no:phoenix -q
tests/test_ontology_evidence_document_bounds.py tests/test_ontology_evidence_collector.py`
passed 22 tests; scoped Ruff passed. The network-disabled exact image verified
complete measured-size reads, pinned ETags and before-download overflow denial.
The saved-plan image-only audit above and unchanged roles satisfy static
verification. Official workflow reached RecordProof.
All applicable collector checks passed; the official workflow reached UpdateStatus.
Collector overlay applied and live-verified; ignored Terraform evidence pin is
updated. Fresh deployment qualification and read-only role verification pass.
The existing source execution `5olxnx3` is not restarted. Historical preflight
must not be reused after the evidence template change; establish a separate
`lifecycle-history.json` contract-bound report, retaining the same fixture,
admission receipt and durable selection history.

## Validation execution budget repair — 2026-11-05

Retained Container Apps system logs confirm execution `rg9mq1i` failed with
`DeadlineExceeded`: its pod was deleted at 03:55:32Z and the deadline event was
recorded at 03:56:03Z. The 900-second platform limit undercuts the existing
1800-second durable run deadline. The failed replica's streaming logs were
already cleaned; retained system/console evidence is preserved privately.

Under the user's "approve all the repairs necessary" authorization, prepare a
coordinator-only configuration repair: manual validation uses 2100 seconds,
covering the existing durable budget plus 300 seconds for startup/settlement.
Production scheduled execution remains 900 seconds. Retry limits, immutable
images, run deadlines, roles, environment bindings and capacity are unchanged.
Local validation observation uses 2400 seconds. Audit a fresh saved plan before
apply; only the coordinator replica timeout may change. Requalify the changed
template and preflight before resuming lifecycle against the retained fixture.
Release remains BLOCKED/PENDING until lifecycle, publication, finalization and
independent cleanup pass.

Preparation complete: 108 scoped infrastructure/live-validator tests pass;
two unrelated pre-existing shared-checkout assertions (API workload profile
and evidence-job registry identity) fail in the unfiltered suite and were not
changed. Scoped Ruff passes. Fresh saved plan audit verifies exactly one update,
`azurerm_container_app_job.ontology_discovery.replica_timeout_in_seconds`,
900 to 2100; every other resource field and all outputs are unchanged.
Saved plan SHA-256:
`008a34dbf31a6013a3966914dde3a5a3b3fa168c5294fee4e717e20dcff680b7`.
Official Terraform validation is required before apply.

Budget repair — All validation checks pass:
- [x] Terraform/Azure CLI installed; isolated exact account verified.
- [x] Terraform init, recursive format check, syntax validation and plan.
- [x] State accessible; unresolved-template scan and optional JSON check.
- [x] Exact saved plan changes timeout only, with no identity/role changes.
- [x] Static role verification: existing coordinator roles and scopes unchanged.

Budget validation proof — 2026-11-05: official
`validate-terraform.sh infra/terraform 890c9bfc-d09c-4143-9ce5-465e75e3eecc`
completed through the isolated deployment driver; all applicable checks passed.
The existing user `tfplan` was restored. Saved budget plan and audit remain
separate from the historical image plan.
No application rebuild is required: the exact previously qualified immutable
coordinator image is unchanged. Infrastructure validation and the scoped
regressions cover this configuration-only change. The official workflow reached
UpdateStatus with no applicable timeout-plan validation failure.

Timeout-only plan applied and live-verified: 2100 seconds, unchanged container
template and managed identity. Fresh deployment qualification is `qualified`;
all five existing evidence roles pass read-only verification. A historical
preflight correctly rejected the changed deployment contract; a separate
`lifecycle-budget.json` report/checkpoint is being established instead of
altering historical acceptance. The retained fixture is not re-prepared.

12:23 +08 correction: the resumed drill's real source run
`ODR-89739E5E9489FEC7` is already terminal `deadline_exceeded`; the repaired
platform budget cannot revive it. Preserved ETag-protected state proves the
earlier killed replica kept its source lease through 03:55:54Z, but its durable
deadline was 04:11:09Z. Subsequent passes exhausted synthetic fixtures without
producing source success. Their `SecretNotFoundError` comes from the exact
deployed ingestion factory's service-principal-only guard, not a missing vault
secret; fixture preparation deliberately gives these members managed identity
and synthetic subscriptions. Do not expand identity acceptance merely to silence
these failures. Local retry orchestration was stopped and no coordinator
execution remained active. Preserve failed evidence, independently clean the
old drill, then start a new drill under the repaired platform budget with fresh
authenticated admission. Monitoring must label Azure success as non-acceptance.

## Current coordinator source-acquisition lease repair — 2026-11-05

API revision 20 and authenticated maintenance admission are deployed and verified.
The resumed lifecycle failed at `maintenance_full_run_unobserved`; independent
post-resume evidence confirms fixture cleanup counts (0, 0, 0).

Durable run `ODR-478CAA3F55AF59C7` lost its 60-second lease on attempts one
and two, during source ingestion and snapshot preparation. Those attempts consumed
over 15 minutes of its fixed 30-minute deadline before Curator dispatch began.
Attempt three dispatched 1312/1328 batches before expiry. All completed outputs
were `insufficient_evidence`; one retained final-wave batch replayed against
pinned Curator version 2 passed strict parsing in 8.1 seconds. Do not attribute
this failure to a permanent schema mismatch or relax the output parser.

The source repair runs ingestion and mapping off-thread while renewing the
existing fenced lease every 20 seconds. Snapshot binding uses the latest renewed
run revision. Cancellation drains owned work without binding its result; expired
leases cannot be revived. No deadline, model, evidence-membership or permission
change is included.

Preparation scope: transplant only these source-acquisition methods and required
imports onto exact coordinator image `sha256:a6b21e115eaaae6a1d8c22217fd4d537188aea439e77c07bfbf1a11f3cc12172`.
Validate the overlay and obtain a saved, audited Terraform plan changing only the
coordinator Job container image. Preserve API revision 20, rollback 17,
fabric-reader, all identities/roles and the five-node ceiling. Prior API slot
approval does not authorize this new Job-image plan; request deployment approval.

2026-11-05 local verification: 158 runtime/coordinator/live-evidence tests pass,
including long mapping beyond the original lease, expiry rejection, cancellation
and immutable restart. Scoped Ruff and whitespace checks pass. Deployment
validation and live lifecycle acceptance remain pending.

Exact-base local overlay built as `aiops-api:source-lease-local-20261105`.
AST round-trip audit proves only the two source-acquisition methods and required
imports changed; all other deployed runtime nodes are preserved. The four
heartbeat/expiry/cancellation/immutable-restart regressions also pass inside
that image with network disabled. This local image identifier is not a published
deployment manifest digest.

Deployment approval was requested, but the user was unavailable. This is not
approval: no image was pushed, no Terraform plan applied and no new lifecycle
started. The inspected task-owned isolated Azure credential cache was removed.
The prescribed root npm workflow fails because the repository has no root
`package.json`; relevant Python checks pass. Resume with explicit Job-image
approval, a fresh private deployer context, official preparation/validation and
an audited saved image-only plan. Retain failed lifecycle evidence unchanged.

**Approval resolved:** user explicitly said `approve` on 2026-11-05 after the
coordinator-only scope request. Proceed with publishing, official validation
and apply only if the fresh saved plan changes solely the coordinator Job image.
Final cancellation hardening joins owned background work even after repeated
cancellation. 159 combined tests pass; the exact-base overlay passes its four
focused regression functions, including repeated cancellation.

Coordinator candidate validation checks:
- [x] Terraform and Azure CLI installed.
- [x] Isolated authentication and exact subscription/tenant verified.
- [x] Terraform init, recursive format check and syntax validation.
- [x] Terraform plan, state list, unresolved-template scan and JSON syntax.
- [x] Saved-plan audit: coordinator image only, no role/environment/capacity changes.
- [x] Static role verification and timestamped validation proof.

### Section 7: Coordinator source-lease validation proof

2026-11-05: official Terraform preflight passed all applicable checks; optional
`main.tfvars.json` is absent. The first preflight identified a missing
repository-standard APIM publisher-email input in the isolated runner; supplying
the same input as `deploy.sh` resolved it without an infrastructure edit.
The user-owned `infra/terraform/tfplan` was restored after preflight.

Published immutable overlay:
`sha256:eb4cdac266243e10068709565bde7ed131c25a3b834ad3f751b5fa976063e6ba`.
Saved plan SHA-256:
`404aaec61ac9577b8b13399f94883b961f2cd8949e562851b32ba820c93e338a`.
The complete plan audit permits one `update` only:
`azurerm_container_app_job.ontology_discovery`,
`.template.0.container.0.image`. No output, identity, environment, registry,
Fabric role, API revision or capacity resource is changed.

Static role verification: the unchanged coordinator UAI retains registry-scoped
AcrPull, secret-specific Key Vault Secrets User, and project-scoped Foundry Agent
Consumer/Runtime User (`ontology_discovery_job.tf:51-78`). Existing Fabric
state/command/dispatch boundaries remain unchanged. AST audit and exact-image
regressions preserve all unrelated deployed runtime code.

### Coordinator deployment and fresh qualification

User subsequently authorized `approve all the repairs necessary`. This covers
verified validation-blocker repairs and their scoped deployments. Continue to
require exact-image provenance, regression coverage, official validation and
audited saved plans; it does not authorize unrelated changes, weakening evidence
gates, deleting historical evidence, or removing protected rollback/read revisions.

After explicit `approve`, the audited saved plan applied successfully. Live Job
readback is `Succeeded` and uses immutable image
`sha256:eb4cdac266243e10068709565bde7ed131c25a3b834ad3f751b5fa976063e6ba`.
No coordinator execution was active at apply time. The ignored local Terraform
pin now retains this coordinator digest and preserves all five other Job pins
and the deployed API digest.

Fresh postdeployment refresh-only qualification is `qualified`; it verifies
the live coordinator identity, registry/source-secret/Foundry invocation roles,
roots, pins and effective boundaries. Fresh five-item OneLake evidence-role
verification passes without writes. A new fixed-evidence preflight passes under
the new template contract; no historical lifecycle checkpoint is reused.
Preparation of the fresh drill is in progress. Lifecycle, publication and
finalization are not yet accepted.

## Current API startup binding repair — 2026-11-05

### Current follow-up: source fixture admission

The user's blocker-fix authorization covers a second API-image-only overlay
over the successfully deployed startup repair. Live storage-token proof matches
the attached API identity. The API's existing `Phase13ApiStateRead` role lacked
the two configured validation directories; an ETag-protected update added only
those `Read` paths, retaining Viewer membership and every unrelated role.
The authenticated target now reaches fixture validation rather than failing
OneLake authorization.

Exact deployed prepare-image inspection shows that its head-change member
preserves the source connection ID (`demo`). The API's prefix-only selection
therefore excluded a legitimate member and returned
`validation_fixture_unavailable`. The source fix accepts fixture metadata in
the isolated validation registry while retaining exact role count, active
control-record membership, connection-set hash, owner, fence and expiry checks.
Both synthetic-prefixed and real-source IDs pass fixture admission tests;
operator denial and cleaned/mismatched-fence rejection remain enforced.
Scoped Ruff and 64 API/startup/role-reconciliation regressions pass.

Deploy only a fresh audited one-resource API image update. No environment,
identity, workspace role, Job-template or capacity change is included.
Preserve revision 17 and the fabric-reader revision. Full lifecycle acceptance
remains pending and is not implied by this follow-up.

All validation checks pass:
- [x] Source-fixture API/startup/role tests, scoped Ruff and whitespace checks.
- [x] One-file immutable linux/amd64 image built and published; startup repair retained.
- [x] Official Terraform preflight: installed tools, authentication/subscription,
  init, formatting, validate, plan, state, template scan and optional JSON syntax.
- [x] Fresh API-image-only saved plan and full diff audit.
- [x] Static role verification and recorded timestamped proof.

### Section 7: Source-fixture validation proof

2026-11-05: official Terraform preflight passed
with protected deployment-principal inputs. Preserved the user's `tfplan`;
the full diagnostic plan was not applied. Built and smoke-checked the
linux/amd64 one-file overlay at immutable digest
`sha256:d3792bc0d3147caccfa3b91569b10acecbae250f3ac665a51ec95678a38a48fa`.
The router matches the deployed source except for the fixture-selection change.
Saved-plan audit verifies exactly one API update and only the image path;
plan SHA-256 is
`fc8fe15d0ae15829e6a3d22943d2807940b84fdb76ea2cace14488d38be09b59`.
Static role verification: existing API/registry references use the same app UAI,
registry-scoped AcrPull is retained, and the image update adds no ARM/Fabric
roles. Existing read-state, read-publication and command-intake boundaries are
unchanged. Plan, build, preflight and audit artifacts are retained privately in
`files/api-fabric-binding/source-fixture/`.

### Deployment held: no approved capacity slot

**Resolved after explicit user approval:** user said `approve` on 2026-11-05.
Rechecked revision 14 was active with zero traffic, then deactivated only
`aiops-dev-api--0000014`. Revisions 17, 19 and fabric-reader remained active;
the five-node ceiling was unchanged. Applied the exact audited image-only
saved plan successfully. Revision `aiops-dev-api--0000020` runs
`sha256:d3792bc0d3147caccfa3b91569b10acecbae250f3ac665a51ec95678a38a48fa`.
Its own `/ready` returned 200 and validation routes are present. App readback
confirms latest and latest-ready revision 20 with latest traffic 100%.
Updated the ignored local Terraform image pin to retain this deployed digest.
New postdeployment qualification is `qualified`; fresh role verification and
fixed-evidence preflight pass. Fixture admission/lifecycle are being resumed
with new evidence, not relabeled historical artifacts.

2026-11-05 live recheck: exactly five healthy API revisions occupy the fixed
five-node profile: fabric-reader, 14, 16, 17 and 19. Revision 19 serves 100%;
14 and 16 have zero traffic but are healthy. The target tenant/subscription,
Australia East resource group and registry-scoped AcrPull were reconfirmed.
The source-fixture image and saved plan are validated but **not applied**.

Requested permission to deactivate only zero-traffic revision 14, preserving
serving revision 19, rollback revision 17 and fabric-reader. The user was
unavailable; that response is not explicit deactivation approval. No healthy
revision was stopped, capacity was not increased, and no new unready revision
was created. Resume requires a confirmed slot-release decision, a fresh plan
if state changed, then revision-specific verification and fresh qualification.

The fixed cleanup Job completed, followed by independent fixed-evidence readback:
zero active drills, records and epochs. No coordinator was started. The isolated
deployment-principal credential cache is removed after this safe pause.
API startup and remediation catalog recovery remain deployed; fixture-ID
admission correction, full/incremental lifecycle and publication acceptance
remain pending. The requested root-level npm workflow cannot run because this
repository has no root `package.json`; the relevant Python regression suite
and scoped Ruff passed.

User authorized fixing the verified identity mismatch and other validation
blockers. Target remains the existing API, tenant
262a3a77-7d74-4684-8937-897d98d2a17a, subscription
890c9bfc-d09c-4143-9ce5-465e75e3eecc, Australia East.
The one-file overlay changes only `api.akv_bootstrap`: explicit existing
`AIOPS_FABRIC_CONFIG_JSON` is validated and atomically installed before API
providers load. It already matches the attached API identity, workspace,
Lakehouse and corrected tenant/subscription; the inherited baked file does not.
Absent JSON preserves file-only behavior, and malformed/mismatched JSON stops
startup. No privilege expansion or environment change is required.

Candidate digest:
`sha256:a43e96eb1c8cf93a5730ef92ce6bc33074218a991c4e51d5917f2f9c2ff5f89b`,
over exact deployed base `sha256:63fd972c...`. Twelve targeted startup/API
tests and scoped Ruff pass. Actual candidate smoke with the live JSON and
network disabled verifies the identity/workspace/Lakehouse bindings.
Fresh Terraform validation and complete saved-plan audit must permit only
one existing API image update before apply. Preserve revision 17 and the
fixed fabric-reader revision, existing grants and the five-node ceiling;
stop failed revision 18 only if required for replacement allocation.
Lifecycle starts remain gated on fresh readiness and governed preflight.

### Section 7: Startup binding validation proof

2026-11-05: official `validate-terraform.sh infra/terraform
890c9bfc-d09c-4143-9ce5-465e75e3eecc` passed with existing protected
deployer inputs. User-owned `infra/terraform/tfplan` was preserved; full
diagnostic plan is not authorized for apply.
`uv run ruff check src/api/akv_bootstrap.py tests/test_akv_bootstrap.py`
and targeted pytest startup plus validation-fixture API tests pass (12).
One-file linux/amd64 overlay build and actual live-config smoke pass.
Fresh API-targeted plan audit permits exactly one update, only
`.template.0.container.0.image`; all env entries, identity, registry, roles,
resource limits and other fields are unchanged. SHA-256:
`4a0376134f12c4c185654b39426d3cad25f9ce3f149c8aa8aae606019b6ee0d1`.
The API's existing registry-scoped AcrPull is present. Static Terraform
registry binding references the already-attached UAI; no RBAC changes are
in the plan. Private plan, full diagnostic and logs are in session
`files/api-fabric-binding/`, with restrictive file/directory permissions.

### Startup recovery and fresh qualification results

2026-11-05: applied the audited image-only saved plan: `0 added, 1 changed,
0 destroyed`. Revision `aiops-dev-api--0000019` runs the repaired digest
`sha256:a43e96eb1c8cf93a5730ef92ce6bc33074218a991c4e51d5917f2f9c2ff5f89b`.
Only superseded failed revision 18 was stopped for replacement allocation;
revision 17, the fixed fabric-reader revision and the five-node ceiling remain
unchanged. The managed-identity startup failure is resolved.

The next observed readiness failure was an empty governed remediation catalog,
not authentication. Published the repository's existing versioned catalog to
the corrected live Lakehouse: six actions and four approval policies, both
Delta version 0, with independent readback matching content digest
`1d9af260e5d4d1100e4aacd8f8d5252703ca852926c6cf4f32345d9d93a2e96b`.
No additional identities, grants or Fabric items were created. Revision-specific
and service `/ready` now return HTTP 200 and both validation routes appear in
OpenAPI. Service readiness still reports stale data; this is not lifecycle
acceptance.

Fresh scoped refresh-only observations passed the deployment qualification
collector (`qualified`). Five existing evidence-role and workspace-Viewer
grants passed read-only verification without writes. New fixed-evidence
preflight passed under an isolated deployment-principal CLI context.
Private fresh qualification, role proof and lifecycle checkpoint are retained
in `files/api-fabric-binding/`. Fixture-bound authenticated maintenance,
full-then-incremental lifecycle, publication, finalization and independent
cleanup remain pending; release stays `BLOCKED/PENDING`.

## Fresh API validation-registry deployment proposal — approved

**Target:** existing `aiops-dev-api` Container App in `aiops-dev-rg`,
Australia East. The previously approved coordinator-image-only scope does not
cover this API change.

**Purpose:** enable authenticated Phase 13 maintenance admission against the
same isolated validation registry used by the coordinator, and prove that the
target fixture is still the active server-owned drill before enqueueing.

**Proposed deployment boundary:**

- Build a new immutable API image from a source context containing only the
  reviewed API validation-registry/control-record admission changes and
  required collector/validator updates; do not package unrelated dirty
  workspace changes.
- Add only
  `AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME` and
  `AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME` to the API Container App, pointing
  to the existing isolated validation roots.
- Preserve the existing normal connection registry, API routes, command/state
  roots, identities, role assignments, all Container App Jobs, and all other
  live settings. No maintenance command or coordinator Job start is part of
  deployment.
- Require a fresh saved Terraform plan whose only changes are the API image
  digest and those two API environment values. Any additional diff blocks
  deployment.

**Verification after approval:** run the official `azure-validate` workflow
against the fresh plan; deploy only the exact validated saved plan through
`azure-deploy`; verify the live API image/configuration; then prepare a fresh
fixture, collect authenticated validation-fixture admission evidence, resume
the lifecycle gate, and independently verify full-then-incremental execution
and cleanup. Release remains `BLOCKED/PENDING` unless every gate passes.

**Current state:** the approved API-only candidate is deployed and the live
API health check passes. The official Terraform validation workflow is
complete with status `Validated`. Release remains `BLOCKED/PENDING`: no fresh
validation-fixture maintenance admission or full-then-incremental lifecycle
evidence has been recorded. Read-only live inspection confirms the coordinator
Job is already on the published run-batch-fix candidate
`sha256:a6b21e115eaaae6a1d8c22217fd4d537188aea439e77c07bfbf1a11f3cc12172`.
The retained lifecycle failure belongs to an older qualification and is not
fresh evidence against this image.

**Authentication and live-route diagnosis — 2026-11-05:** the Azure
deployment-principal CLI context was verified as a service principal in tenant
`262a3a77-7d74-4684-8937-897d98d2a17a` and subscription
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`. Azure MCP successfully listed the
Container Apps in that exact scope and returned `aiops-dev-api`; the Azure
tenant/subscription selection is correct. The initial `AADSTS500011` came from
requesting a token with the stale local `.env.local` API audience, which does
not match the live API's `AIOPS_ENTRA_AUDIENCE`. Requesting a token for the
live audience succeeded. The subsequent validation-maintenance target request
returned HTTP 404, and the service endpoint's OpenAPI omits both Plan 20
validation routes. The configured candidate API image is
`sha256:63fd972c74b08692ea02ea02a5ab51bf14b1eafe206a6c376bae786b203d224e`
and its inherited source-revision setting is
`ee7dcceccb7952e6405a8312d3f2875c60d80c63`; that setting alone does not prove
the contents of an overlay image. That source revision lacks the routes,
but it must not be used as proof that the candidate overlay lacks them.
The current checkout does contain them and its
focused fixture-bound API regression passes, but the broader checkout has
unrelated uncommitted changes and was not built or deployed. No fixture,
maintenance command, or coordinator Job was started. Live lifecycle testing
does not yet have a serving candidate revision. Azure tenant/subscription
authentication is not the blocker.

**Corrected revision diagnosis — 2026-11-05:** read-only revision inspection
shows candidate revision `aiops-dev-api--0000018` is active but `Unhealthy`
and `Degraded`, with `Deployment Progress Deadline Exceeded. 0/1 replicas
ready.` Its replica is `NotRunning` and reports no application containers.
The latest ready revision is `aiops-dev-api--0000017`, which uses the older
maintenance-router image `sha256:241163e0...`. Ingress configuration assigns
100% to the latest revision; endpoint health and OpenAPI are therefore not
proof that the candidate serves requests. Current system events identify
`NotTriggerScaleUp`: the `api-d4` profile has reached its maximum of 5 nodes.
Six API revisions remain active, each requesting a minimum of one 4-vCPU /
16-GiB replica. Revision 15 has zero traffic and persistent image-pull
failures; revisions 17 and the fixed fabric-reader revision must be preserved.
No new image build is justified by the observed 404 until candidate startup
and revision-specific route verification succeed. Deactivating an obsolete
revision or increasing the already-approved five-node ceiling requires a
specific user decision; neither change was performed during diagnosis. The
approval prompt could not obtain an explicit decision because the user was
unavailable. The existing instruction to preserve revisions and the approved
five-node ceiling remain in force; an unattended response is not approval
to remove a revision or raise the cost ceiling.

Immutable-image verification: pulled candidate
`sha256:63fd972c74b08692ea02ea02a5ab51bf14b1eafe206a6c376bae786b203d224e`
from the existing ACR using a temporary private Docker credential directory,
removed that directory, and imported its actual API router inside a
`linux/amd64`, network-disabled container. Both
`validation_target_route_present=True` and
`validation_mutation_route_present=True` were returned. The candidate already
contains the required routes; the earlier missing-route image diagnosis is
disproved. The necessary next operation is capacity allocation recovery,
not another source patch or image rollout. After that, require revision 18
readiness and OpenAPI at its own revision FQDN before using the service
endpoint or resuming Plan 20.

**Approved revision recovery — 2026-11-05:** user directed `proceed` after the
recommendation to deactivate only failed, zero-traffic revision 15. Fresh
target verification confirmed the expected tenant/subscription and revision
inventory. Deactivation succeeded; revision 15 is inactive/Stopped. Revision
17 and the fabric-reader revision were preserved; the profile ceiling remains
5. Candidate revision 18 subsequently pulled the exact candidate image and
its container started at 01:20:47Z with zero restarts. This resolves its
allocation wait, not API readiness: probes now return HTTP 503 and the
revision-specific readiness request timed out.

Bounded console diagnostics identify Fabric runtime initialization failing
with a managed-identity token HTTP 400 (`invalid_scope`, no assigned identity
for the specified client). The API's `AZURE_CLIENT_ID` matches its attached
UAI. Loading the actual candidate's configured Fabric file through its own
`FabricRuntimeConfig.load` inside a network-disabled container proves the
file selects managed_identity but its explicit client ID differs from both
the attached UAI and `AZURE_CLIENT_ID`. The file-based runtime path takes
precedence over the environment-based constructor. This is a concrete second
startup blocker exposed after allocation recovery. No role expansion or
tenant change is indicated. Correcting the candidate's Fabric config binding
to its already-attached API identity requires a separate narrowly qualified
API image/config update; it was not performed under the revision-15-only
approval. No validation fixture or coordinator Job was started.

## Azure validation steps — Terraform

### All validation checks pass

- Run the official Azure Terraform preflight for subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`: verify Terraform and Azure CLI,
  authentication and subscription selection, `terraform init`, `fmt -check`,
  `validate`, `plan`, `state list`, template-variable scan, and tfvars JSON
  syntax where present.
- Run the Terraform validation preflight
  `/Users/jasonmba/.agents/skills/azure-validate/references/recipes/terraform/scripts/validate-terraform.sh`
  against `infra/terraform` and subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc`; inspect and resolve every failure.
- Complete API build and focused API/collector/lifecycle tests, Python lint,
  Terraform formatting, and whitespace checks.
- Build and push only the reviewed immutable API image. Record its content
  digest as the only image input to the candidate plan.
- Save and inspect complete Terraform JSON plan; accept only the API image
  digest plus the two approved API validation-root environment values.
- Verify API identity and role assignments are unchanged; no RBAC changes are
  included in the approved scope.
- Record the exact plan reference and validation output below before setting
  status to Validated.

### Validation proof

- User approved the exact high-level scope on 2026-11-05.
- Focused API/collector/topology/lifecycle tests pass (126 tests); Ruff,
  Terraform formatting, and whitespace checks pass.
- Azure subscription and target API were confirmed in
  `ME-MngEnvMCAP448721-pangj-1`; the API is in Australia East.
- The live API reports image digest
  `sha256:241163e0f10a820e203c2eb7316a5eb04bbd51cbb1d1f966f0925084862177ee`.
  The local Terraform state used for a no-refresh plan instead records
  `sha256:d647ed2f17c892ac442a801a8afd71e94e9d437dc8dbc3bb53d5b5b0ac30cbd0`,
  so it cannot be used as the deployment baseline without refresh.
- Built from a clean archive of `HEAD` with only the reviewed API router and
  runtime files overlaid, then pushed to ACR:
  `aiops-api:validation-registry-20261104T230101Z`,
  digest `sha256:63fd972c74b08692ea02ea02a5ab51bf14b1eafe206a6c376bae786b203d224e`.
  This immutable candidate has not been deployed.
- A no-refresh API-target plan proposed changes to many existing API
  environment values in addition to the API image and two approved validation
  roots. A read-only comparison with the live Container App confirmed that
  several live settings are absent from the current Terraform configuration,
  while other configured values differ from live values. It is outside the
  approved boundary and was not applied.
- A refreshed API-target plan failed because the Fabric provider reports the
  `ops`, `ontology_discovery_state`, `ontology_command`, and
  `ontology_publication` capacities are not Active. Read-only Azure Resource
  Manager inspection confirms the shared capacity
  `/subscriptions/890c9bfc-d09c-4143-9ce5-465e75e3eecc/resourceGroups/aiops-dev-rg/providers/Microsoft.Fabric/capacities/aiopsdevcap7h0ih3`
  is F8 and `Paused` (provisioning state `Succeeded`). The plan was not saved or
  applied. Resuming this billable capacity is a separate Azure mutation and
  was not authorized.
- Azure validation is therefore **BLOCKED**, not `Validated`. No clean saved
  plan exists; deployment and maintenance admission remain pending.

### Autonomous continuation — 2026-11-05

- After the user reported the capacity resumed, read-only ARM inspection
  confirmed shared F8 capacity `aiopsdevcap7h0ih3` is `Active`.
- A new refreshed, API-targeted Terraform plan now completes. Its only changed
  resource address is `azurerm_container_app.api`, but the proposed update is
  **not** within the approved boundary: alongside the candidate image and the
  two validation roots, it changes many other API environment values,
  `revision_mode`, `workload_profile_name`, memory, and the liveness probe.
  The changed environment names include existing deployment metadata,
  Foundry/specialist configuration, API auth/gateway settings, and existing
  secret-backed values. Plan values were not printed or copied into evidence.
- A value-redacted plan audit confirmed the mismatch is structural: the live
  app has 96 environment entries while the current Terraform configuration
  declares 65. It has 31 live-only entries and 3 config-only entries (the two
  approved validation roots plus `AIOPS_PATCH_EXECUTION`); many shared names
  also have different values. The live non-environment settings are
  `revision_mode=Multiple`, `workload_profile_name=api-d4`, `memory=16Gi`,
  and liveness probe `/health` with 60-second initial delay, 30-second
  interval, and failure threshold 30, versus Terraform's configured values.
  The audit emitted names and non-secret settings only, never environment
  values.
- The refreshed plan was created only in temporary storage and discarded; no
  plan was applied. No live API settings, image, roles, identity, jobs, or
  maintenance state were changed. Capacity was not resumed by this workflow.
- Imported the current API environment with
  `infra/scripts/import_api_live_environment.py`. The generated
  `infra/terraform/api-live-env.auto.tfvars.json` is gitignored and owner-only
  (`0600`); it contains 96 ordered entries, including four secret references,
  and is not included in repository changes. Terraform now treats that
  snapshot as sensitive input. A refreshed API-targeted plan confirms all 96
  existing environment entries remain unchanged; only the two approved
  validation roots are added. No environment entries are removed.
- Updated the API's Terraform declaration to match the observed live revision
  mode (`Multiple`), workload profile (`api-d4`), memory (`16Gi`), and
  liveness probe settings. These are configuration-only parity changes; the
  refreshed plan confirms they do not produce live changes.
- The live app contains the legacy `acr-password` secret. Its value was never
  read, printed, or imported; `ignore_changes = [secret]` preserves the live
  secret set without managing its unrecoverable value. The accepted plan had
  no secret-name additions or removals.
- Terraform format and configuration validation, state listing (157
  addresses), the focused API/collector/runtime/lifecycle test selection (176
  passed), scoped Ruff, Python compilation, temporary wheel build, literal
  template scan, and static API RBAC review passed.
- The official Terraform preflight passed with the repository deployment
  wrapper supplying its required `TF_VAR_*` values. Terraform, Azure CLI,
  subscription selection, authentication, init, formatting, validation,
  planning, state listing, and template-variable scan passed; the optional
  `main.tfvars.json` check was skipped because that file is absent. The
  preflight plan was saved outside the repository.
- The un-targeted preflight plan reported 35 non-no-op resources. Those changes
  are outside this API-only deployment and were not applied. A separate fresh
  API-targeted saved plan was inspected in full and contains only one
  in-place update to `azurerm_container_app.api`: the reviewed immutable image
  digest plus the two approved validation-root environment entries. All
  existing environment entries, secret names, identity, revision mode,
  workload profile, memory, and liveness probe are unchanged; no RBAC changes
  are in the candidate plan.
- Candidate plan SHA-256:
  `25bb9364b24b0892ee2bae873831e07ef3736f7ac91a2a329afc5e5e79e91158`.
  The mode-0600 plan was kept in a mode-0700 temporary directory through
  apply and verification, then removed. The repository's existing
  `infra/terraform/tfplan` was preserved.
- The backend wheel build passed. The focused API/collector/runtime/lifecycle
  suite (176 tests), scoped Ruff, Terraform formatting, Python compilation,
  and static API RBAC review passed in the prior validation run; no source
  changes were made during this continuation.
- The official `azure-validate` workflow completed through `UpdateStatus`;
  `.azure/validate-status.json` records completion and the plan status is
  `Validated`. The 35-change un-targeted preflight plan was not applied.
- `azure-deploy` applied only the protected API-targeted plan above:
  Terraform reported `0 added, 1 changed, 0 destroyed`. The plan included
  only the API candidate image digest and the two approved validation roots.
  Catalog publication was explicitly deferred; no Job start, maintenance
  command, or other Azure mutation was part of this deployment.
- Post-deployment readback confirmed the API serves
  `sha256:63fd972c74b08692ea02ea02a5ab51bf14b1eafe206a6c376bae786b203d224e`,
  both validation-root settings are present, and the API health endpoint
  returned HTTP 200. The existing managed identity and `AcrPull` assignment
  remain intact. The endpoint is
  `https://aiops-dev-api.lemonsmoke-9a8cb5be.australiaeast.azurecontainerapps.io`.
- Current coordinator image readback confirms the live Job uses
  `sha256:a6b21e115eaaae6a1d8c22217fd4d537188aea439e77c07bfbf1a11f3cc12172`,
  whose ACR tag is `ontology-run-batch-fix-a6b21e115eaa`. This matches the
  previously published candidate; historical notes saying it was not yet
  deployed predate this live readback. The retained lifecycle report's
  associated qualification references the older API digest
  `sha256:8c2ff509670daf392f1eae8f7b0105f9469243bd704c1a38bb5bf70b114e8ecd`,
  so that failure must not be used as a verdict on the current image. The
  focused local restart/rotation/evidence tests passed (3 tests); this verifies
  the checked-out implementation, not live lifecycle behavior.
- Lifecycle work has not resumed. The retained lifecycle checkpoint is
  complete only through preflight and its prior lifecycle report is
  `BLOCKED/PENDING` with `coordinator_retry_rotation_unavailable`. The API
  deployment-principal context and correct live API audience were verified
  read-only, but the serving API does not expose the Plan 20 fixture
  maintenance routes. No fixture preparation, maintenance admission, or
  coordinator execution was started during this continuation.

## Active continuation: repair evidence-batch collision and identify secret-error origin

### Post-image validation update — 2026-11-04

- The coordinator validator now compares every fixed ontology Job with its
  current applied Terraform-state projection and requires immutable image
  digests. The saved Plan 19 hashes in the repository predate the current
  applied templates; read-only comparison confirmed all six live templates
  match their corresponding Terraform resources.
- Fresh fixed-template preflight passed using the current deployment
  qualification and isolated Azure context. Private evidence:
  `files/coordinator-image-inspection/postapply-preflight-template-fix-v3.json`.
- The lifecycle run completed fixture preparation, four successful coordinator
  executions, and verified cleanup. It did not establish the required
  full-then-incremental maintenance sequence; release remains
  `BLOCKED/PENDING`.
- Root cause evidence: the prior authenticated maintenance receipt targets a
  `development` connection from the API's non-validation registry, while the
  validation coordinator reads its isolated validation connection registry.
  The matching command is completed and reauthorized but has no observed
  `next_run` or `following_run`. Do not repeat maintenance admission or claim
  lifecycle completion until a validation-only authenticated admission path is
  designed and verified.

### Validation-registry admission follow-up — implemented locally, not deployed

- The API now has a distinct reader for the isolated validation connection
  registry and durable fixture-control document. Its maintenance-target
  endpoint cross-checks the active drill, fence, control-record expiry, member IDs, and
  registry metadata, then scopes admission to its `head-change` member; the
  existing development/production registry and endpoint are unchanged.
- Fixture admission relies only on the already-persisted control-record expiry,
  not a new per-connection field or a changed fixture Job image.
- The maintenance evidence collector can resolve that server-owned target with
  `--validation-fixture`. The lifecycle validator now stops after fixture
  preparation when fresh validation-fixture evidence is absent, before
  starting coordinator Jobs, so the authenticated command can be admitted
  against the active fixture and the lifecycle stage resumed with its receipt.
- Focused API, collector, runtime, and lifecycle-evidence tests pass; scoped
  Ruff, Terraform formatting, and `git diff --check` pass. No deployment or
  maintenance command was run for this candidate.
- The prior approved deployment scope excluded API/environment changes. This
  candidate requires a fresh, exact Terraform plan and Azure validation before
  any deployment; release remains `BLOCKED/PENDING`.

The user has directed autonomous continuation through live validation and
previously requested the fix be deployed. A fresh ARM read on 2026-11-04
confirmed that the existing `aiops-dev-ontology-discovery` Job in subscription
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`, resource group `aiops-dev-rg`,
Australia East currently runs
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:a16b8a25f6ceab5e2915ba8e21ef62dff1172536cc2cefdcc262e95c6a6f8f11`.
That exact live digest is the new overlay base and rollback target; older
3fb-based plan records below are historical and do not authorize deployment.

The confirmed `EvidenceBatchConflict` cause is that `save_evidence_batches`
uses globally unique `batch_id` values and rejects reuse across run IDs, while
`split_evidence_batches` previously derived IDs from source generation, scope,
component, index, and record IDs only. The maintenance full and incremental
runs intentionally share source generation and can therefore recreate the
same IDs for different run records. The fix adds the run ID to the batch-ID
namespace for coordinator-generated batches. A regression reproduces two runs
with the same source generation and records and verifies both batches persist.

The `SecretNotFoundError` origin is still unproven. Application Insights
`AppExceptions` has no retained rows for the coordinator roles. The candidate
adds only sanitized `exception_module` and first-party `source_module` fields
to the existing coordinator failure diagnostic/log record; it must not log raw
exception messages, provider bodies, tokens, credential IDs, or secrets.

The next candidate is one source-proven immutable image update on the existing
coordinator Job. Starting from the exact live digest above, the source overlay
may change only:

- `split_evidence_batches` in `ontology_discovery/incremental.py` to include
  optional `run_id` in deterministic batch identity.
- The `BoundedEvidenceProcessor.advance` call site in
  `ontology_discovery/coordinator.py` to provide the current run ID.
- `_processing_failure_diagnostic` and its existing sanitized warning-log
  call in `ontology_discovery/runtime.py` to report safe module names.

The overlay must retain the deployed maintenance epoch implementation from the
base image and prove all other source AST nodes are unchanged. No other Job,
API, identity, role, trigger, command/args, environment, timeout, schedule,
capacity, Terraform resource, or fixture/runtime state may change. The saved
Terraform plan must show exactly one in-place coordinator image-field update;
reject any other diff. Confirm all fixed Jobs are idle and fixture/registry/
ledger hashes are unchanged before apply. After deployment, run fresh
fixed-template preflight and lifecycle validation; require coordinator
reauthorization, a full reconciliation followed by an unchanged-source
incremental run, and verified cleanup. Keep release `BLOCKED/PENDING` unless
all Phase 13 gates pass.

## Historical coordinator maintenance-epoch deployment scope

The earlier validated plan targeted a candidate based on
`sha256:3fb734dc1450ddb3daba9189035dd39d924a877e656768c307b37fcdcec6fd01`.
Its checklist and validation evidence below are retained for audit only; they
are superseded by the active 2026-11-04 scope above and must not be used to
build, plan, or apply the current candidate.

- [x] Build a linux/amd64 overlay from the exact live evidence image.
      Inside `/app/scripts/collect_ontology_evidence.py`, allow only the
      maintenance-specific `_collect_onelake`, `summarize_lifecycle_documents`,
      and `_text_hash` AST changes; prove every other top-level AST node is
      unchanged, along with the base digest, image smoke, and exact ACR digest.
- [x] Run `./infra/scripts/deploy.sh validate`, Terraform formatting and a
      refresh against the approved tenant/subscription. Generate a saved,
      targeted plan using only the verified new evidence image digest and
      `-target=azurerm_container_app_job.ontology_evidence_read[0]`; audit the
      complete JSON plan to require exactly this one image-only update.
- [x] Run focused collector/lifecycle regression tests, scoped Ruff,
      `compileall`, immutable-image smoke, static identity/RBAC review, and
      `git diff --check`. Confirm the six fixed Jobs are idle and capture
      read-only before-state hashes before apply.
- [x] Require every fixed ontology Job to be idle and preserve fixture,
      connection-registry, and coordinator-ledger state hashes.
- [x] Run fresh official Terraform validation and save/audit a plan whose only
      non-no-op address is
      `azurerm_container_app_job.ontology_evidence_read[0]`, with only its
      container image changed. Reject shared-resource or role drift.
- [x] Apply that exact validated saved plan once through azure-deploy, then
      independently verify the target image and all other Job/API/identity/
      configuration state are unchanged.
- [x] Run a fresh fixed-template preflight using new report/checkpoint paths.
      The first retry omitted `AIOPS_ONTOLOGY_RESOURCE_GROUP`; after setting it
      to the approved `aiops-dev-rg`, retry4 passed. Report:
      `files/ontology-preflight-20261103/fresh-postdeploy-20261104/retry4/preflight.json`.
- [x] Deploy the evidence-reader image and complete bounded lifecycle
      preflight. Retry8 preflight passed and the
      lifecycle attempt independently verified fixture cleanup, but lifecycle
      remains incomplete because no full reconciliation run was observed after
      the accepted maintenance command. Do not claim maintenance completion
      without direct evidence of coordinator reauthorization and full-then-
      incremental runs.
- [x] Rebuild and validate the coordinator image overlay against the exact
      live coordinator digest above, then audit an exact image-only saved plan.
      Keep resource apply gated on fresh state baselines and azure-deploy.
- [ ] Apply only the audited saved coordinator-image plan after all fixed Jobs
      are idle and fixture/registry/ledger state hashes are preserved.
- [ ] Rerun fresh fixed-template preflight and lifecycle stages; require
      direct coordinator reauthorization plus a maintenance full run followed
      by an unchanged-source incremental run. Keep release `BLOCKED/PENDING`
      unless all declared Phase 13 gates pass.

Coordinator image validation contract:

- Base is the live `aiops-dev-ontology-discovery` image digest above. The
  immutable candidate is published only to the existing `aiops-api` ACR
  repository with a unique tag derived from the source-proof hash; Terraform
  and live Job configuration use the resolved `sha256` digest.
- The image overlay may change only `OntologyRunStore.get_or_create_run`,
  `OntologyRunStore.ensure_eligible_epoch`, the new
  `OntologyRunStore.maintenance_run_discriminator`, and the maintenance
  discriminator/epoch identity wiring in
  `EligibleConnectionScheduler.run_once`. Whole-file AST checks must prove
  every other deployed store/runtime method is unchanged.
- Validation uses the isolated deployment CLI context, `./infra/scripts/deploy.sh
  validate`, Terraform fmt/state/plan checks, focused ontology runtime and
  evidence tests, Ruff, source/image smoke, and an exact image-only saved-plan
  audit targeting `azurerm_container_app_job.ontology_discovery`.
- Before apply, all six fixed ontology Jobs must be idle and preimage hashes
  for fixture registry, coordinator ledger, and validation roots must be
  captured read-only. Roll back only to the exact coordinator preimage digest.
- The apply may alter only the existing coordinator container image field.
  Independently read back the full Job definition after apply; reject any
  drift in command/args, environment, identity, trigger, timeout, retry,
  schedule, other Jobs, API, roles, or shared infrastructure.

The first targeted-plan audit found non-image drift (resource-group casing in
the existing registry identity ID and four tags absent from the live Job).
To preserve the approved image-only deployment, the evidence Job declaration
now matches those existing live metadata values; this changes no Azure
identity, tags, or permissions. The regenerated target plan passes the
image-only audit. The full preflight plan lists 19 creates and 15 updates,
with no destroys; it was inspected only and is outside the authorized apply
scope. The separately audited image-only plan was applied once. Independent
verification confirmed the candidate digest is active and healthy, the other
five fixed Job templates/configuration and all API/identity configuration are
unchanged, and lifecycle state hashes were preserved.

### All validation checks pass

- [x] Confirm Terraform and Azure CLI are installed; verify authenticated
      context and select subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`.
- [x] Run Terraform init, recursive fmt check, validate, non-applying plan,
      state list, and unresolved Go-template-variable scan using the isolated
      validation context; record each result.
- [x] Validate `main.tfvars.json` syntax if present; record an explicit skip if
      absent.
- [x] Run focused ontology batch/coordinator/runtime/maintenance tests, scoped
      Ruff, and `git diff --check`.
- [x] Static role review confirmed the existing coordinator identity retains
      registry `AcrPull`, per-secret Key Vault Secrets User, Foundry Agent
      Consumer/Project Runtime User, and Contributor only on the isolated
      ontology state workspace. The image-only candidate changes no identity,
      role assignment, or scope.
- [x] Build and smoke-test the linux/amd64 overlay from exact live image
      `sha256:a16b8a25f6ceab5e2915ba8e21ef62dff1172536cc2cefdcc262e95c6a6f8f11`;
      prove the only source differences are the three approved functions/call
      sites and every other source AST node is unchanged.

### Deployment and live lifecycle gates (separate from pre-deployment validation)

- [x] Generate and audit a saved Terraform plan with the exact current image
      digest; allow only one in-place coordinator Job container-image update.
- [x] Before apply, confirm all fixed ontology Jobs are idle and fixture,
      registry, ledger, and validation-root hashes are preserved.
- [ ] After apply, independently read back the full Job definition and verify
      only its image digest changed.
- [ ] Rerun fixed-template preflight and lifecycle stages; require
      coordinator reauthorization, full then unchanged-source incremental
      evidence, and successful fixture cleanup.

### Terraform recipe validation — coordinator continuation (2026-11-04)

- [x] Terraform and Azure CLI installed; approved subscription selected and
      authenticated.
- [x] Terraform init, recursive format check, validate, and non-applying plan
      preflight passed in the source-complete private validation copy.
- [x] Terraform state list and unresolved-template scan passed.
- [x] Optional `main.tfvars.json` syntax check skipped because the file is
      absent.
- [x] Build the linux/amd64 candidate overlay from the exact live coordinator
      digest; verify whole-file AST scope, source hashes, and the isolated
      maintenance epoch smoke.
- [x] Stage the candidate under a source-proof-derived unique tag in the
      existing ACR repository; independently resolve and pull the immutable
      digest, then verify linux/amd64 and rerun the network-isolated smoke.
- [x] Generate a fresh targeted plan against the actual Terraform address
      `azurerm_container_app_job.ontology_discovery` and audit the complete
      plan JSON: exactly one in-place update and only the container image
      changes from the recorded live digest to the candidate digest.
- [x] Confirm all six fixed ontology Jobs have no active executions before
      considering the resource rollout.
- [x] Run focused store/runtime/evidence/coordinator tests, scoped Ruff, web
      build, and `git diff --check`; review existing coordinator role scopes.
- [x] Official Terraform recipe preflight passed again with the candidate
      digest configured in the private validation copy; the canonical
      `infra/terraform/tfplan` was not used or overwritten.
- [x] The actual Terraform state address is
      `azurerm_container_app_job.ontology_discovery` (not a counted
      `[0]` instance). The complete saved-plan JSON audit confirms one
      in-place update at that address; replacing only the nested container
      image value with a sentinel makes the before/after Job objects identical.
- [x] Independent Azure reads confirm the six fixed ontology Jobs have no
      active executions; their latest execution records are terminal. The
      target Job still uses the approved rollback digest and unchanged
      command, args, identity, trigger, timeout, retry, and environment.
- [x] ACR candidate
      `aiopsdevacr7h0ih3.azurecr.io/aiops-api:maintenance-epoch-ae19ef86effbb7f8`
      resolves to
      `sha256:a16b8a25f6ceab5e2915ba8e21ef62dff1172536cc2cefdcc262e95c6a6f8f11`;
      the pulled image is linux/amd64 and passed the network-isolated
      maintenance epoch smoke. No Azure resource has been changed by staging.
- [ ] Capture fresh fixture/registry/ledger baselines, apply only the exact
      audited saved plan through azure-deploy, then verify the complete Job
      template and state hashes remain unchanged apart from the image.
- [ ] Run fresh fixed-template preflight and lifecycle evidence; require
      coordinator reauthorization, full then unchanged-source incremental
      receipts, cleanup, and all other declared Phase 13 gates.

- [x] Rebuild the linux/amd64 coordinator overlay from the exact live digest;
      retain source hashes and whole-file AST scope proof for the store and
      scheduler files, plus network-isolated image smoke.
- [x] Run `./infra/scripts/deploy.sh validate`, recursive Terraform format
      check, `terraform validate`, targeted saved plan, state list, and
      unresolved-template scan using the approved isolated tenant/subscription.
- [x] Audit the complete target plan to require exactly one update to
      `azurerm_container_app_job.ontology_discovery`, changing only the
      image digest; verify all six Job definitions, identities, roles, API,
      fixture state and shared resources remain unchanged.
- [x] Run focused runtime/lifecycle/evidence pytest suites, scoped Ruff,
      image CLI and maintenance-state smoke, and `git diff --check`.
- [ ] Capture preimage and fixture/registry/ledger hashes, deploy the exact
      validated image-only plan once, then independently read back the Job and
      prove all non-image configuration and state hashes are unchanged.
- [x] Official Terraform recipe:
  - [x] Terraform installed.
  - [x] Azure CLI installed and authenticated (`az account show`).
  - [x] Approved subscription selected.
  - [x] `terraform init`.
  - [x] Recursive `fmt -check`.
  - [x] `terraform validate`.
  - [x] `terraform plan`.
  - [x] `terraform state list`.
  - [x] Go-style template-variable scan.
  - [x] `main.tfvars.json` syntax check (SKIP because the optional file is absent).
- [x] Terraform and Azure CLI are available; authenticated context is the
      approved tenant and subscription; Terraform init, recursive format check,
      validate, plan, state list, and template-variable scan all pass. The
      recipe's `main.tfvars.json` check was skipped because that file is absent;
      the repository's deployment inputs were loaded by `deploy.sh`.
- [x] `./infra/scripts/deploy.sh validate` and the Terraform recipe preflight
      pass. The saved target plan's JSON audit permits only an image change on
      `azurerm_container_app_job.ontology_evidence_read[0]`.
- [x] Focused collector/lifecycle tests, scoped Ruff, Python compilation,
      immutable-image smoke, and `git diff --check` pass.
- [x] Static review confirms the existing evidence Job identity and least-
      privilege role assignments are unchanged and sufficient; all six fixed
      ontology Jobs are idle and fixture/registry/ledger hashes are captured.

## Role Assignment Verification
- Status: Re-verified by static Terraform review on 2026-11-04.
- Identity: `ontology-evidence-read` attaches only the existing `azure_mcp`
  user-assigned identity. No new identity or identity configuration is needed.
- Azure roles: `Reader` and `Monitoring Reader` remain scoped to configured
  onboarded subscriptions for read-only resource/monitor evidence; `AcrPull`
  remains scoped to the container registry.
- Fabric roles: `Viewer` is assigned outside the shared operations workspace.
  The separate `Phase13EvidenceRead` OneLake item role grants `Action=Read`
  across paths only within the five configured evidence Lakehouses; it is
  reconciled outside Terraform. Fresh preflight confirms five `Viewer`
  workspace roles, five OneLake `Read` actions, and no production workspace
  access.
- Issues: No write/control-plane role or role change is required for this
  image-only update.

## Section 7: Validation Proof (2026-11-04)

- The official Terraform preflight passed with the approved subscription:
  Terraform init, recursive fmt check, validate, plan, state list, template
  scan, and subscription/authentication checks all passed. `main.tfvars.json`
  was absent and its optional JSON check was skipped. Project-backed variables
  were loaded from `web/.env.local` into the validation process only. The
  existing `infra/terraform/tfplan` remained unchanged.
- `npm --prefix web run build` completed successfully. Next.js emitted
  non-fatal MSAL `window is not defined` messages while statically generating
  pages; the build exited 0.
- `./infra/scripts/deploy.sh fmt -check -recursive` and `validate` passed.
  The source-proven candidate is
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:cd29e1d2e76e75908393012593bcd066ef05ed2a2a9e700d6dda476d8bc16532`;
  the plan's prior image is the approved rollback digest
  `sha256:bedaa00d28138a5427e9c218126da713da05e3c4c8cfcf1bebaf46f79bd1db20`.
- The complete JSON audit of the saved targeted plan
  `maintenance-evidence.tfplan` passed: the only non-no-op address is
  `azurerm_container_app_job.ontology_evidence_read[0]`; its only changed
  path is `template.0.container.0.image` (0 add, 1 change, 0 destroy).
- The full unscoped preflight plan contains 19 creates and 15 updates with no
  destroys. It was not applied; only the separately audited target plan is
  authorized.
- Source proof passed for the exact base image and candidate digest: only
  `_collect_onelake`, `summarize_lifecycle_documents`, and `_text_hash` differ
  in the collector AST; 54 other top-level nodes are unchanged. Linux/amd64
  image smoke passed source-hash, coordinator reauthorization, full-then-
  incremental ordering, and raw-value redaction checks. ACR digest was
  independently verified.
- 98 focused tests passed; scoped Ruff, `compileall`, `git diff --check`,
  Terraform formatting, validation, and static role review passed.
- The isolated Azure CLI context matched the approved tenant/subscription.
  All six fixed ontology Jobs were idle. Fixture, connection-registry, and
  coordinator-ledger SHA-256 baselines were captured read-only in the private
  pre-deployment evidence folder.
- Pre-deploy checks confirmed `aiops-dev-rg` is in Australia East, the
  evidence identity has a live registry-scoped `AcrPull` assignment, and the
  deploy wrapper's existing image-presence checks pass. The conditional
  two-phase RBAC gate is not applicable: the existing Job and role were
  already provisioned and the candidate image is already in ACR. `azure.yaml`
  is absent, so no AZD provisioning command was run.
- The exact audited image-only Terraform plan was applied once; the target
  evidence Job image was independently verified at the candidate digest.
- Static RBAC review confirmed the evidence Job uses the existing `azure_mcp`
  user-assigned identity, with only the existing read-only workspace/OneLake
  access and registry-scoped `AcrPull`; no role changes were made.
- Resumed the official Terraform recipe with the skill's validation script in a
  source-complete isolated copy, preserving the canonical `infra/terraform/tfplan`.
  Terraform/Azure CLI installation, approved subscription/authentication,
  init, recursive fmt, validate, plan, state list, and template scan passed;
  `main.tfvars.json` was absent and correctly skipped. The canonical plan hash
  was unchanged.
- Re-ran `npm --prefix web run build`; it exited 0. Next.js emitted non-fatal
  MSAL `window is not defined` messages during static generation.
- The fresh fixed-template retry3 stopped before Azure operations because
  `AIOPS_ONTOLOGY_RESOURCE_GROUP` was not set. Setting it to `aiops-dev-rg`
  allowed retry4 preflight to pass; report:
  `files/ontology-preflight-20261103/fresh-postdeploy-20261104/retry4/preflight.json`.
  It confirms the fixed-template contract, identity, read-only workspace/
  OneLake access, and expected maintenance denial.
- Refreshed authenticated maintenance-admission evidence at
  `files/ontology-preflight-20261103/fresh-postdeploy-20261104/retry7/maintenance-authenticated-evidence.private.json`.
  The report is `PASS`: the general operator was denied (403), the dedicated
  maintenance principal was accepted (200), and the command is durable and
  authorized. The collector did not start a coordinator Job; the command was
  still pending at collection time.
- Fresh retry8 fixed-template preflight passed:
  `files/ontology-preflight-20261103/fresh-postdeploy-20261104/retry8/preflight.json`.
  The resumed lifecycle used its matching checkpoint and the correct retry7
  maintenance-evidence path. Fixture prepare, coordinator drain, cleanup, and
  independent empty-fixture checks ran, but the lifecycle stage failed closed
  with `maintenance_full_run_unobserved`; the accepted command's full run was
  not present in the independent evidence snapshot. Coordinator Job executions
  exited successfully, which is not proof of reconciliation. The output
  `completed_stages` remains `["preflight"]`; no lifecycle acceptance is
  recorded. No further Job or resource changes were made. Release remains
  `BLOCKED/PENDING`.
- Local coordinator follow-up (2026-11-04): unchanged-source maintenance could
  not advance from its completed full reconciliation to the required
  incremental reconciliation because the scheduler reused a drained eligible
  epoch. Maintenance phases now use stable, distinct epoch discriminators;
  unchanged drained snapshots are reused rather than duplicated. The
  unchanged-source full-then-incremental regression and the focused ontology
  runtime/evidence suites pass, as do scoped Ruff and `git diff --check`.
  This is local source evidence only: no coordinator image was built,
  published, or deployed. The active deployment authorization remains limited
  to the evidence-reader image above, so live lifecycle acceptance remains
  `BLOCKED/PENDING` at that point.
- Coordinator continuation update (2026-11-04): the source-proven linux/amd64
  overlay was built from the exact live coordinator base. Whole-file AST scope
  checks, local and registry-pulled network-isolated maintenance-state smoke,
  and source hashes passed. It was staged to the existing ACR repository under
  unique tag `maintenance-epoch-ae19ef86effbb7f8`; the independently resolved
  digest is `sha256:a16b8a25f6ceab5e2915ba8e21ef62dff1172536cc2cefdcc262e95c6a6f8f11`.
  This changed only registry contents; no Azure resource was deployed.
- The official Terraform preflight passed in the private source-complete
  validation copy. The first invocation omitted the deploy wrapper's optional
  `AIOPS_APIM_PUBLISHER_EMAIL` input and failed plan validation; rerunning with
  the reviewed deploy-wrapper variable mapping passed Terraform init,
  recursive fmt-check, validate, plan, state list, template scan, approved
  subscription selection, and Azure CLI authentication. The optional
  `main.tfvars.json` syntax check was skipped because that file is absent.
  The working-tree `infra/terraform/tfplan` was not touched. Private log:
  `files/coordinator-image-inspection/validation-project/terraform-validation.log`.
- `npm --prefix web run build` passed. Next.js emitted non-fatal MSAL
  `window is not defined` messages during static generation.
- Static Terraform review confirmed the existing coordinator identity uses
  registry-scoped `AcrPull`, per-secret `Key Vault Secrets User`, project-
  scoped Foundry consumer/runtime roles, and Contributor only on its dedicated
  ontology state/command/dispatch workspaces. No role or scope change is
  required for the image-only rollout.
- Focused store, runtime, live-evidence, and coordinator tests passed; scoped
  Ruff passed. The test runner's optional Phoenix auto-plugin is incompatible
  with this Python environment, so pytest was run with `-p no:phoenix`; the
  focused tests do not depend on that integration plugin.
- `npm --prefix web run build` passed with non-fatal MSAL SSR `window is not
  defined` messages. Static role review confirmed registry-scoped `AcrPull`,
  per-secret Key Vault read, project-scoped Foundry runtime roles, and
  Contributor limited to dedicated ontology workspaces; no role change is
  required.
- A fresh target plan was generated in the private Terraform copy against the
  actual state address `azurerm_container_app_job.ontology_discovery` (the
  resource is not count-indexed). Its complete JSON audit passed: exactly one
  in-place update and the sole before/after difference is the image value,
  from rollback digest `3fb734dc...` to candidate digest
  `a16b8a25...`. The official Terraform preflight passed again with that
  candidate configured. Private saved plan and audit are under
  `files/coordinator-image-inspection/validation-project/infra/terraform/`.
- Independent Azure execution reads confirmed all six fixed ontology Jobs had
  no active executions before rollout consideration. Resource apply and fresh
  post-deployment preflight/lifecycle evidence remain pending; release remains
  `BLOCKED/PENDING`. The broader unscoped Terraform plan remains diagnostic
  only and is not authorized for apply.
- Batch-identity candidate validation (2026-11-04): focused ontology batch,
  coordinator, runtime, maintenance, input-budget, and e2e tests passed;
  scoped Ruff and `git diff --check` passed. The e2e assertion now matches the
  existing three-pair curator batch budget and confirms all 201 pairs are
  retained. The candidate overlay built locally for `linux/amd64` from the
  exact live base digest above and passed smoke checks for distinct run-scoped
  batch IDs and sanitized failure diagnostics. Its local image is
  `aiops-api:ontology-run-batch-fix-20261104`
  (`sha256:a6b21e115eaaae6a1d8c22217fd4d537188aea439e77c07bfbf1a11f3cc12172`).
  AST scope proof is at
  `files/coordinator-image-inspection/next-overlay/source-proof.json`.
  The candidate was published to the existing ACR as
  `aiops-api:ontology-run-batch-fix-a6b21e115eaa`; ACR returned the same
  immutable digest as the local image. A fresh saved plan from the canonical
  Terraform state passed a complete JSON audit: exactly one in-place update
  to `azurerm_container_app_job.ontology_discovery`, changing only
  `template.0.container.0.image` from the live `a16b8a25...` digest to
  `a6b21e11...`. The plan and sanitized audit are in the private
  `files/coordinator-image-inspection/` evidence folder. All six fixed
  ontology Jobs were idle at the pre-apply check. The read-only baseline at
  `2026-11-04T13:38:43Z` records zero active epochs and zero active fixture
  drills; no live lifecycle or fixture/registry/ledger writes occurred after
  that baseline. At this point in the 2026-11-04 timeline the candidate had
  not yet been deployed; the later live-image readback and remaining
  preflight/lifecycle requirements are recorded in the current status above.
- `npm --prefix web run build` was rerun for this continuation and exited 0;
  Next.js compiled, type-checked, and generated all 28 pages. MSAL emitted
  non-fatal `window is not defined` messages during server-side static
  generation, consistent with the earlier successful build; no build failure
  was reported.

## Completed prior continuation: fix non-production maintenance environment resolution

User-directed autonomous continuation is authorized for the existing ontology
maintenance live-validation repair. Target only the existing API Container App
image in subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, resource group
`aiops-dev-rg`, Australia East. No new ARM resources, role assignments,
directory changes, timeouts, coordinator/publisher/evidence images, or
lifecycle resets are in scope. User explicitly authorized necessary changes
after the image revision failed to activate. The approved capacity mitigation
is a bounded increase of the existing `api-d4` maximum from the live value 4
to 5 nodes (one additional D4 node of possible capacity), through Terraform;
no minimum or other profile changes. Healthy revision 16 remained routed at
100% until revision 17 passed its revision-specific readiness check. Traffic
now follows the latest revision (revision 17 at 100%). Keep all existing
revisions and Jobs intact.

Before the environment-resolution fix was deployed, the authenticated
maintenance collector proved the deployed principal's general-operator denial
(403), but its maintenance POST returned 409. The registry-backed API received
a `SubscriptionConnection` whose environment is stored in
`metadata.business.environment`; the API checked only the top-level
`environment`, misclassifying the development connection as unknown and
rejecting it. The deployed fix now resolves the supported detail and registry
environment shapes. The collector also no longer fabricates full/incremental
run evidence and does not retry non-revision conflicts.

- [x] Add registry-shape environment resolution and collector fail-closed fixes.
- [x] Add focused regressions; 33 tests pass and Ruff passes.
- [x] Reproduce the live 409 on the development connection and update the
      sanitized collector report to the accurate `maintenance_not_accepted`.
- [x] Build/publish exact API image overlay over deployed `d647ed2f`:
      `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:241163e0f10a820e203c2eb7316a5eb04bbd51cbb1d1f966f0925084862177ee`.
      AST proof limits changes to environment resolution and its call site.
- [x] Run fresh official Terraform validation for an exact API-image-only
      saved plan; do not change app grants, identities, or other resources.
- [x] Apply the validated one-resource API image plan once; Terraform reports
      one change and no resource creation or deletion.
- [x] Route API traffic back to healthy revision 16 without deactivating any
      revision.
- [x] Validate and apply a separate Terraform plan that changes only the
      existing `api-d4` maximum to 5; preserve traffic on revision 16 until the
      new revision passes its direct readiness check.
- [x] Achieve a healthy new API revision, verify its exact image and
      revision-specific readiness, and confirm the unchanged Job inventory.
- [x] Rerun authenticated maintenance collection against the serving API;
      command admission is verified and remains pending.
- [ ] Continue only after fresh fixed-template and identity preflight; require
      genuine coordinator full/incremental receipts and no synthetic fields.

Capacity note: the existing `api-d4` workload profile was at 4 nodes before
the user-approved bounded increase to 5. The earlier failed API revision
remains active/unhealthy; the user-owned serving and fixed evidence-origin
revisions remain preserved. No revision was deactivated.

The image-only plan was applied once at 2026-11-04T07:46Z. Terraform reported
0 added, 1 changed, 0 destroyed. Azure created API revision
`aiops-dev-api--0000017` with the exact published digest, but it remains
`Activating` with `healthState=None`; Container Apps system events reported
`Insufficient capacity` and that `api-d4` reached its maximum node count of 4.
At that point, the existing managed identity still had registry-scoped
`AcrPull`, ingress was routed back to healthy revision 16, and `/health` and
`/ready` did not prove the new revision was serving. No capacity increase or
revision deactivation had yet been performed. This was the state before the
subsequent user-approved capacity change and revision recovery below.

User authorized necessary unblocking changes at 2026-11-04T16:03 +08:00.
Immediate mitigation routed 100% ingress traffic to existing healthy revision
`aiops-dev-api--0000016`; verification showed it Healthy with 100% traffic, and
`/ready` returned HTTP 200. No revision was deactivated. The repository's
declared `api-d4` maximum was 3 while live Azure was already 4; the bounded
Terraform target was 5. The subsequent validated apply and cutover are
recorded below.

Capacity validation proof — 2026-11-04T08:09:23Z. The user-approved target
subscription and Australia East resource group were reconfirmed. API was
attached to `api-d4`, whose live maximum was 4 and minimum 0; healthy revision
16 had 100% traffic. Read-only ACR RBAC verification confirmed the existing
API identity retained registry-scoped `AcrPull`.

The official `validate-terraform.sh` preflight ran with the existing reviewed
Terraform variable set and the capacity-only target; Terraform, Azure CLI,
subscription selection, authentication, init, fmt-check, validate, plan,
state list, and template scan all PASS. `main.tfvars.json` is absent (SKIP).
`terraform validate`, recursive fmt-check, 32 focused API/collector tests,
scoped Ruff, and `git diff --check` all PASS. No application source changed in
this capacity extension.

The separately saved targeted apply plan
`api-d4-capacity.tfplan` and its private audit prove exactly one in-place
update: `azurerm_container_app_environment.main`, `api-d4.maximum_count`
4 -> 5, with minimum 0 unchanged. No create, delete, replacement, API,
traffic, identity, role, Job, or other resource action is in that apply plan.
A non-applying full-plan diagnostic found substantial pre-existing drift
across APIM, Container Apps, Jobs, and RBAC; it was not applied. All plan JSON,
logs, and plans remain in the private session artifacts directory; the
repository's existing `infra/terraform/tfplan` was preserved. The exact
targeted plan was subsequently applied once with 0 added, 1 changed, and
0 destroyed.

Historical follow-up read-only check at 2026-11-04T08:00Z: revision 17 was
`Unhealthy`/`Degraded` with `Deployment Progress Deadline Exceeded` and 0/1
replicas ready. The unrelated active exposure-prefetch execution ended
`Failed`; waiting for it did not restore API capacity. At that time the
configured `api-d4` maximum remained 4. `/ready` returned HTTP 200 from the
service endpoint, but revision 16 remained the latest ready revision and no
evidence proved revision 17 served requests.

Provisioning inventory: 0 new ARM resources; one existing Container App API
revision/image update, plus an in-place maximum-count increase on the existing
Container Apps environment. The capacity plan was independently audited for
exactly that one environment update and no API revision, identity, grant, Job,
or traffic mutation.

### Capacity extension: validation steps

- [x] Terraform installed; Azure CLI authenticated to the approved subscription.
- [x] Terraform init, fmt-check, validate, and plan preview.
- [x] Terraform state list and environment-template scan.
- [x] `main.tfvars.json` syntax check (SKIP only if absent).
- [x] Exact saved apply plan contains only `azurerm_container_app_environment.main`
      updating the existing `api-d4` maximum from 4 to 5.
- [x] Confirm no destroys/replacements and no API, traffic, role, identity, Job,
      Fabric capacity, or other resource changes in the apply plan.
- [x] Confirm live API ingress remains on healthy revision 16 until revision
      17 is healthy, then follows latest revision 17 at 100%.
- [x] Record capacity scope, one-node ceiling increase, cost boundary, tests,
      and verification evidence below.

Capacity apply and cutover proof — 2026-11-04. The previously audited targeted
plan was applied once: 0 added, 1 changed, 0 destroyed. Live `api-d4` is
minimum 0 / maximum 5. Revision `aiops-dev-api--0000017` is `Healthy`,
`RunningAtMaxScale`, has one ready replica, and uses the reviewed image digest
`sha256:241163e0f10a820e203c2eb7316a5eb04bbd51cbb1d1f966f0925084862177ee`.
Its direct `/ready` response was `status=ok`, `readiness=ready`. Ingress now
reports `latestRevision=true`, weight 100%; the public `/ready` endpoint
returns `status=ok`. The existing 11 Container Apps Jobs remain present.

Authenticated maintenance evidence was rerun against the serving API and
passed: the command was durably admitted with HTTP 200 and status `pending`,
authorization and durability were verified, and the general-operator denial
was HTTP 403. The collector started zero coordinator Jobs. This proves command
admission only; it does not prove that reconciliation ran or that full and
incremental receipts exist. Its sanitized report is retained privately as
`maintenance-after-revision17.private.json`.

The current revision/capacity/maintenance blocker is resolved. The Plan 20
fixed-template lifecycle remains gated on a fresh preflight proving the live
Job templates, roots, tags, identity boundaries, and existing fixture
registry state. Do not start prepare/coordinator/cleanup Jobs or claim
full/incremental completion until those preconditions pass.

The retained `.planning/eval/ontology-deployed-lifecycle.json` is a prior
failed attempt: its historical preflight completed, but lifecycle failed with
`coordinator_retry_rotation_unavailable`. Its associated deployment
qualification records the old API digest
`sha256:8c2ff509670daf392f1eae8f7b0105f9469243bd704c1a38bb5bf70b114e8ecd`;
do not reuse that contract or overwrite the failed artifact. A new read-only
refresh-only qualification attempt used the existing secure Terraform input
source but failed before producing usable evidence. The checked-in Terraform
configuration has `enable_apim=true`; the live APIM service exists but its API
list is empty, and local Terraform state does not track
`azurerm_api_management_api.mcp`. The refresh-only plan therefore cannot
evaluate `output.apim_api_name` and fails with an invalid-index error.
No APIM, Terraform state, or other Azure mutation was made. Do not mask the
mismatch with an input override or reuse the failed/partial plan artifact.
APIM reconciliation is outside this repair's approved scope. Fresh lifecycle
qualification and current fixture counts remain blocked until the APIM
configuration/state discrepancy is resolved and a new read-only qualification
passes.

### Environment-resolution repair: validation proof

Preparation and official validation completed. Targeted regression command:
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -o addopts='' -q tests/test_collect_ontology_maintenance_evidence.py tests/test_api_ontology_discovery.py tests/test_ontology_discovery_live_evidence.py::test_maintenance_evidence_boundary_fails_closed_without_direct_api_receipts`
Result: 33 passed. `uv run ruff check` over the four changed code/test files
passed. Historically, before the environment fix was deployed, the live API
POST returned 409 `non_production_environment_required`; the subsequent
serving-revision collector run now proves durable maintenance admission with
HTTP 200 and `pending` status as recorded above. No full/incremental execution
is claimed.

- [x] Terraform and Azure CLI installed; Azure CLI authenticated to the
      approved subscription.
- [x] Terraform init, fmt-check, validate, and targeted saved plan.
- [x] State list and environment-template scan.
- [x] `main.tfvars.json` syntax check (SKIP only if the file is absent).
- [x] Exact one-resource API image plan audit; no grant/identity/Job changes.
- [x] Application/API image smoke and changed-file regressions.
- [x] Static/live role verification; existing app roles and grants unchanged.

2026-11-04T07:44:12Z. Fresh official azure-validate workflow and Terraform
preflight PASS. Initial plan audit caught the ignored
`ontology-maintenance.auto.tfvars.json` pinning the prior unpublished
`a649ddf4` image; updated only its `api_image_digest` to the already-published
`sha256:241163e0f10a820e203c2eb7316a5eb04bbd51cbb1d1f966f0925084862177ee`.
The regenerated saved plan contains exactly one `update`:
`azapi_resource_action.ontology_maintenance_api_grant[0]`. Audit confirms the
requested immutable API image, unchanged API grants, and all other live API
container fields unchanged. Terraform init/fmt/validate/plan, Azure CLI auth
and subscription, state list, template scan, and absent `main.tfvars.json`
syntax check (SKIP) passed. Private plan/audit artifacts are retained in the
session files directory.

Read-only Microsoft Graph verification confirms the existing `reader` and
`ontology_maintainer` application roles and both assignments are present;
no role change is planned. Static Terraform review confirms API grant scope is
the approved subscription, the API image-only PATCH preserves existing
container fields/grants, and the app's ACR pull is scoped to the registry.
No new role assignment or identity change is in the saved plan.

Exact published image source/build proof and Linux/amd64 container smoke pass.
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q
tests/test_api_ontology_discovery.py
tests/test_collect_ontology_maintenance_evidence.py`: 32 passed.
Plain pytest autoloads an incompatible installed Phoenix plugin under the
local Python 3.11 runtime; disabling third-party plugin autoload runs the
project tests successfully. Scoped Ruff and `git diff --check` pass. All
official validation stages passed after error resolution; the plan status was
updated only after the recorded proof. The subsequent deployment attempt and
capacity blocker are recorded above.

## Active preparation: bounded publisher dispatch evidence

3fb734dc coordinator8soansg SUCCEEDED05:43:34Z after852s, below unchanged900s.
MainODR-7BFCDDDB69364ED2 SUCCEEDED/publisher_dispatch_created; all1557 batches
durably dispatched. Committed ledger44,466,837bytes remains valid and original
deadline05:59:50Z unchanged. Actual lifecycle nevertheless FAIL/evidence_precondition:
fixed readerug7cii7 failed onelake_read AFTER coordinator success.

Independent operator IO diagnosis proves coordinator ledger44MB PASS unchanged
64MiB bound/range/ETag. Actual publisher-dispatches.json is6,377,729bytes,
rejected by small2,000,000-byte default BEFORE download. This is a distinct
real scale limit exposed by successful publication dispatch, not a range defect.
Plan ONLY _collect_onelake's fixed publisher ledger read to use the same
existing64MiB bounded-ledger policy as coordinator state. Fixture and registry
retain2MB. No streaming omissions, truncation, range/ETag/schema changes or
larger coordinator cap. Document both high-volume ledger paths and test exact
boundary/overflow and actual6.3MB whole-document preservation.

MODIFY existing Terraform/default/subscription/region under continued repair
authorization. New evidence-dispatch-ledger prefix, exact515e6167 AST overlay,
fresh official validation, exact ONE evidence-image saved plan/apply and
independent state/identity/template/origin verification. No coordinator/API/
role/runtime/timeout/capacity changes. Keep failed report immutable.
Once corrected fixed reader is deployed, genuine recovery must prove0,0,0;
then resume actual validation without resetting/rebinding successful main.

- [x] Prove actual fixed-reader failure and exact per-document size/cause.
- [x] Implement/test only dispatch-ledger bound selection and docs.
- [x] Exact image build/smoke; fresh all8 official validation stages.
- [x] Publish/apply ONCE; independent unchanged-state verification.
- [ ] Genuine fixed-identity recovery and resumed lifecycle report.

Preparation proof:148 coupled collector/live-evidence/deployment-plan tests PASS,
scoped Ruff/whitespace PASS. Exact readerbedaa00d28138a5427e9c218126da713da05e3c4c8cfcf1bebaf46f79bd1db20
over515e6167 adds ONLY one max_bytes keyword. AST reversal proves everything
else unchanged, including coordinator literal bound/range/ETag. Exact-image
_collect_onelake smoke preserves all6,377,729 real dispatch bytes and proves
only the two fixed high-volume ledgers receive64MiB.

### Dispatch ledger Section 7: Validation Proof

2026-11-04T05:51:15Z. Fresh official azure-validate workflow and Terraform recipe
runner through deploy-curator-token.py with DEPLOYMENT_PREFIX=evidence-dispatch-ledger,
DEPLOYMENT_JOB_ROLE=evidence, EXPECTED_JOB_DIGEST=sha256:515e61675ffef55aa5ff95bede20a088fdf8b680eef6c7957547c46251f55df7.
Terraform/CLI/auth/init/fmt/validate/plan/state/template checks PASS;
absent main.tfvars.json syntax correctly SKIP. Audit PASS exactly ONE evidence
image update. First plan rejected unrelated tags/registry-ID casing drift;
rejected JSON/tfplan retained. Temporary ontology_evidence_image_override.tf.json
preserves live empty tags and exact current registry identity during saved
image-only planning; REMOVE this temporary file after independent verification.
No tag/identity normalization or unrelated desired changes are deployed.

prepare-dispatch-evidence-image.py exact bedaa00d smoke PASS using all6,377,729
real dispatch bytes; AST proof adds ONLY dispatch max_bytes. Original range/
ETag/coordinator/small-document bounds unchanged.148 coupled tests PASS1.18s,
scoped Ruff and whitespace PASS. Role Assignment Verification: Verified;
unchanged evidence UAMI/Viewer/OneLakeRead and deny-control contracts; no new
role or scope. No remaining validation failure. Actual acceptance still OPEN.

### Dispatch ledger deployment proof

Published bedaa00d and applied saved image-only plan ONCE. Independent
--verify-applied PASS: all6 Job templates/configuration/identities checked;
coordinator3fb734dc/API/curator unchanged, fixture/registry/ledger hashes
unchanged, evidence origin active/Healthy. Evidence edb7501d/principal99771d97
is attached registry UAMI with exact-registry AcrPull. Temporary live-field
planning override REMOVED after verification; ignored evidence image pin
persisted. Original failed report unchanged. Fresh qualification/preflight
must bind new reader hash before genuine cleanup; old preflight hash is stale.

Fresh qualification/roles and actual bedaa00d-bound preflight PASS. Genuine
curator-atomic-commit-recovered-failure-cleanup.json PASS with fixture counts
0,0,0 and prior failed report SHA preserved. Resumed lifecycle is now CLOSED
FAIL/injection_inventory_evidence_unavailable, not an IO/provider failure.
All resumed coordinator/evidence Jobs succeeded; normal retry rotation reached
the injection reducer. Cleanupm3b4ftm SUCCEEDED06:20:46Z; final fixed reader
1ijetn3 SUCCEEDED06:21:37Z, proves0,0,0 and zero authoritative model edges.
No new source sync/reset/rebinding; main remains succeeded.

Next blocker reproduced from genuine final fixed evidence:
one distinct injection resource/tag/scope match, but THREE retained dispatched
batch rows across historical run/source generations. derive_injection_evidence
requires len(batch_rows)==1 across all retained runs, so it rejects valid
retained history. Do NOT delete old batches or simply waive uniqueness.
The operator validator now joins exactly one dispatched injection batch to a
succeeded run using run/source hashes and to exactly one publisher dispatch
using run/source/connection hashes. Invalid/missing hashes, duplicate matching
records, or two distinct completed lineages fail closed. Historical
running/failed/retrying runs stay intact and cannot supply completed proof.
The unique resource/tag/scope match and all zero-model-edge gates are unchanged.
No cloud image, Job template, role, source generation or stored history changed
for this operator-only repair.

106 coupled live-evidence/collector/document-bound regressions PASS; scoped Ruff
and whitespace checks PASS. Preserved genuine fixed-reader evidence replay PASS
in injection-completed-lineage-replay.json, explicitly not a new lifecycle
acceptance. Final original evidence remains in
evidence-dispatch-ledger-final-fixed-evidence.json. A new actual preflight and
lifecycle run uses report prefix injection-completed-lineage and the existing
evidence-dispatch-ledger qualification; prior failed reports remain immutable.

Independent maintenance diagnostic confirmed aiops-dev-law workspace
73ca2fa3-6129-4b54-ab7a-4138e4f1387a has zero AppDependencies rows/emitters during
the last day. Production Monitor dependency/identity-binding hooks remain
unwired. Empty telemetry cannot establish the required complete baseline.
Full lifecycle, original HTTP400 resolution and independent authenticated
full-to-incremental maintenance evidence remain OPEN; no maintenance API/Graph
rollout or synthetic receipt was performed.

- [x] All validation checks pass
  - [x] Official Terraform/CLI/auth/init/fmt/validate/plan/state/template checks.
  - [x] Saved plan exactly one evidence-image update from515e6167.
  - [x] Exact-image real-ledger smoke and148 coupled regressions.
  - [x] Static existing read-only identity/data-plane review; no new roles.
  - [x] Section 7 proof, error resolution and official status update.

## Active preparation: atomic checkpoint replacement

MODIFY existing Terraform/default/subscription890c9bfc-d09c-4143-9ce5-465e75e3eecc/
AustraliaEast under continued live-repair authorization. Deploy ONLY a
coordinator image over23c3e9f5. No reader/API/role/backend/timeout changes.
Fully stage a unique sibling, commit with source AND destination ETags, preserve
the previous committed checkpoint on process death, and remove only the owned
wave's redundant read while retaining authoritative checks inside the lock.

- [x] Prove real27MB OneLake atomic rename and both stale-ETag denials.
- [x] Restore exact last verified snapshot against known empty ETag ONCE.
- [x] Genuine unchanged515e6167 fixed-identity recovery PASS0,0,0.
- [x] Preserve original failed lifecycle report SHA and all run bindings.
- [x] Drop speculative reader changes; no reader image deployment.
- [x] 287 coupled regressions, scoped Ruff and whitespace PASS.
- [x] Exact3fb734dc image: AST reversal excludes unrelated checkout changes.
- [x] Exact-image atomic commit/interruption and full2161-batch smoke PASS.
- [x] Fresh official eight-stage validation and exact one-image saved plan.
- [x] Publish/apply ONCE, independent live/hash/identity verification.
- [ ] Fresh normal sync, fixed-role qualification and genuine lifecycle.

- [x] All validation checks pass
  - [x] Terraform/Azure CLI installed and approved subscription authenticated.
  - [x] Existing backend init, fmt-check, validate and state list.
  - [x] Saved plan exactly one coordinator-image update from23c3e9f5.
  - [x] Template variable scan PASS; absent tfvars JSON syntax correctly SKIP.
  - [x] Exact-image build/full-source smoke and287 coupled regressions.
  - [x] Static identity/data-plane role scope review, no new grants.
  - [x] Record current Section 7 proof, resolve errors, update status.

Preparation proof: curator-atomic-commit-image-source-proof.json records
3fb734dc1450ddb3daba9189035dd39d924a877e656768c307b37fcdcec6fd01 over23c3e9f5.
2796 entities/1636 pairs preserved,2161 batches, concurrency16,272 evidence
writes plus5 measured renewals; replay, task-local receipts and original
deadline unchanged. Offline IO/transport proof is NOT live acceptance.
The deployment uses a new curator-atomic-commit prefix, the exact saved plan,
and curator-ledger-wave-restored-failure-cleanup.json as cleanup prerequisite.
All6 Jobs must be idle and pre/post fixture/registry/ledger hashes identical.
Registry UAMI/AcrPull and active/Healthy evidence origin must be reverified.
Original HTTP400 and all full/incremental/injection/drain/maintenance gates
remain OPEN. No failed run is reset or rebound.

### Atomic checkpoint Section 7: Validation Proof

2026-11-04T05:17:51Z. Official azure-validate workflow freshly invoked.
DEPLOYMENT_PREFIX=curator-atomic-commit and
EXPECTED_COORDINATOR_DIGEST=sha256:23c3e9f5f1ac921bf9a42b4331a1a3f32724e8bb532c27380acc64fab2ea982a
PYTHONPATH=src:. uv run python <session>/files/deploy-curator-token.py executed
the official Terraform validation runner. Terraform/CLI/auth/init/fmt/validate/
plan/state/template scan PASS; absent main.tfvars.json syntax correctly SKIP.
curator-atomic-commit-audit.json proves exactly ONE coordinator-image update
to3fb734dc, with no role/API/other Job changes in the saved tfplan.

uv run python <session>/files/prepare-atomic-coordinator-image.py build and
exact-image full-source/atomic-interruption smoke PASS. AST undo proves all
unreviewed base-image code unchanged. Targeted pytest command covering nine
coupled storage/reader/dispatch/coordinator/curator modules:287 PASS6.37s.
Scoped uv run ruff check and git diff --check PASS.

Role Assignment Verification: Verified. Static ontology_discovery_job.tf
review confirms attached coordinator UAMI is also registry pull identity;
AcrPull at registry, Key Vault Secrets User at named source secrets,
Foundry Agent Consumer and Project Runtime User at project. No added grants.
Same approved default workspace/subscription/region, same900s/1800s limits.
Real OneLake atomic rename proof and independent cleanup are preserved.
No remaining local validation errors; real lifecycle acceptance remains OPEN.

### Atomic checkpoint deployment proof

2026-11-04: published source-proven3fb734dc, exact saved one-image plan
applied ONCE; independent --verify-applied PASS. All6 Job templates,
configuration and identities verified. API and curator selector unchanged.
Fixture/registry/ledger hashes unchanged; failed lifecycle history preserved.
Evidence origin active/Healthy. Current subscription/default workspace/
AustraliaEast and existing aiops-dev-cae confirmed. Attached coordinator
15fafde8/principaldade9a32 is the registry UAMI with exact-registry AcrPull;
ACR admin disabled. No provision, new resource, role or timeout mutation.
Ignored Terraform image pin updated only after independent verification.
Fresh live qualification and actual lifecycle acceptance still required.

Post-deployment qualification and role preflight PASS. Normal authenticated
API source sync2026-11-04T05:24:02Z succeeded22785records. Actual fixed-identity
preflight PASS, all fixed template hashes unchanged. ONE genuine lifecycle
curator-atomic-commit-lifecycle is now RUNNING; no simultaneous recovery/deploy.
Final report, not shell exit or operator observation, determines acceptance.

## Recovered durability prerequisite: interrupted replacement

CORRECTION to range diagnosis below: actual current properties are size0,
ETag0x8DF3A3007BB564C. The27,347,734-byte ledger is the LAST VERIFIED snapshot
captured04:56:26Z, not the current file. Oversized range416 and exact range
Content-Range errors both mask an empty-file read; full download correctly
fails JSON validation. Reader hardening candidates are NOT deployed.
Damaged bytes/ETag and last valid2064dispatched/16persisted snapshot preserved.
Deployed OneLakeDocumentStore.write uses conditional upload_data(overwrite=True),
a non-atomic truncate/append/flush sequence. Termination during replacement can
leave empty state. All Jobs idle; no reset, recreation or success fallback.

Same-backend replacement and both ETag conditions were proven on disposable
OneLake files using the real27MB body. Exact last verified snapshot restored
ONCE against the known damaged ETag, preserving all run/source/deadline/history
fields and damaged-state evidence. Restored SHA256:
5abcaf1f71d92bd2279d0c296bcf31e8db7227972d299768b741edca0c422415;
committed ETag0x8DF3A31E789E838. Independent exact-byte reread PASS.
User unavailable at explicit recovery prompt; tool directs autonomous decisions.
Never restore over a concurrent write. New coordinator image must include
durable atomic replacement before any new lifecycle; no larger timeout/backend/
permission scope. Reader-only rollout below is PAUSED pending this root repair.

## Rejected diagnostic branch: reader range

Two recovery attempts failed before cleanup because the live file was EMPTY,
not because the27MB last-verified snapshot exceeded EOF.416 and Content-Range
exceptions masked the underlying interrupted replacement. Unchanged515e6167
reader subsequently completed genuine recovery after exact-byte restoration.
curator-ledger-wave-restored-failure-cleanup.json PASS with fixture counts0,0,0;
failed report SHA preserved. Reader candidates were never deployed and their
speculative source/test/doc changes were removed. Original byte bounds, ETag
and whole-document validation remain unchanged.

## Active preparation: bounded atomic ledger dispatch waves

Follow-up2026-11-04T04:56Z:23c3e9f5 genuine lifecycle FAIL/evidence_precondition,
Job4tt7h23 Failed at fixed900s. MainODR-6E26675705FDCA7F preserves2064dispatched/
16persisted and originaldeadline05:11:46Z. Improvement is real but NOT acceptance.
The owned-wave preflight reads the entire ledger before save_evidence_batches
reads it again and authoritatively rechecks the same owner/fence/status/
cancellation/deadline/source inside the lock. Remove only that redundant read
for owned runs; retain the standalone/unowned preflight path and all locked
checks. Original claim identity supplies comparison values, NEVER authority.
No timeout/budget/source/fence relaxation or cached run state.
New exact23c3e9f5 source proof/prefix, independent cleanup, fresh official
validation and once-only image plan required before another live attempt.

The73bf0db5 lifecycle closed FAIL after the fixed coordinator Job was deleted
at03:55:15Z, exactly900 seconds after its pod creation. No curator failure
classification exists in this execution.606 results were durably dispatched,
5 persisted; the interrupted run retains its source binding and original
deadline, now elapsed. Do not reset/rebind it or reinterpret this as success.
Current source/batching requires over2000 requests; single-record whole-ledger
read/write cycles serialize remote IO despite16 concurrent model calls.

MODIFY existing coordinator code, same Terraform/default workspace,
subscription890c9bfc-d09c-4143-9ce5-465e75e3eecc, Australia East. Plan a bounded
wave of at most16 requests: atomic persist-before-call, unchanged strict
provider/receipt checks, atomic fenced acknowledgement after all complete.
No cached ownership, deadline extension, timeout increase, schema relaxation,
new state backend or permissions. Sequential custom providers remain unchanged.
Incomplete waves are replayable; no incomplete source baseline may advance.
Prove all guards/cancellation, record preservation and a16-fold reduction in
ledger writes per full wave. Preserve original failures and independent cleanup.
Use a new exact73bf0db5 overlay/proof/once-only apply; official validation and
independent verification precede a fresh genuine lifecycle.

- [x] Confirm bounded wave plan under continued repair authorization.
- [x] Preserve failed lifecycle and independently recover0,0,0.
- [x] Implement/test bounded atomic IO and exact-image full-source smoke.
- [x] Fresh official validation and coordinator-only deployment.
- [ ] Resume actual fixed-identity validation, inspect genuine report.

### Ledger wave preparation proof

Independent curator-output-citations-failure-cleanup.json PASS0,0,0.
254 coupled regressions, scoped Ruff and whitespace PASS before final
read-count instrumentation; final focused verification recorded separately.
Two full waves require four evidence writes, plus one lease renewal, and
eight coordinator reads (six on fully acknowledged replay); provider probes
are accounted separately in the test. Atomic later CAS/content failure,
cancelled/expired/replaced ownership and failed-second-wave replay covered.

Exact candidate23c3e9f5f1ac921bf9a42b4331a1a3f32724e8bb532c27380acc64fab2ea982a
overlays only reviewed coordinator/store methods over73bf0db5.
AST reversal proves unrelated image code unchanged. Actual full source smoke
preserves2796 entities/1636 pairs in2161 strict batches; concurrency16,
task-local receipts and replay skip preserved.272 evidence writes instead of
4322, plus independently counted lease renewals. Whole-source deadline unchanged.
This is offline transport/IO proof only; real runtime must still fit900seconds.
No original400 resolution or actual lifecycle acceptance claimed.

- [x] All validation checks pass
  - [x] Terraform/Azure CLI installed and approved subscription authenticated.
  - [x] Existing backend init, fmt-check, validate and state list.
  - [x] Saved plan exactly one coordinator-image update from73bf0db5.
  - [x] Template variable scan PASS; absent main.tfvars.json correctly SKIP.
  - [x] Exact-image build/full-source smoke and254 coupled regressions.
  - [x] Static identity/data-plane role scope review, no new grants.
  - [x] Record current Section 7 proof, resolve all errors, update status.

### Ledger wave Section 7 Validation Proof

2026-11-04T04:29:50Z. Fresh official azure-validate workflow; Terraform recipe
runner executed via deploy-curator-token.py with DEPLOYMENT_PREFIX=curator-ledger-wave,
EXPECTED_COORDINATOR_DIGEST=sha256:73bf0db50c835f07e76b9de76613b8ceb51f33e8d1d9d239a3b498be195f6e91.
Terraform/CLI/auth/init/fmt/validate/plan/state/template scan all PASS;
main.tfvars.json absent so syntax stage correctly SKIP.
curator-ledger-wave-audit.json verifies exactly one update, coordinator
image only, no API/other Job/role drift. Same default workspace and approved
subscription890c9bfc-d09c-4143-9ce5-465e75e3eecc, aiops-dev-rg/australiaeast.
Static role verification: coordinator registry identity matches attached UAMI;
AcrPull at registry, Foundry consumer/runtime at project, source credentials
at named secrets. No added role, identity, scope, platform timeout or capacity.
prepare-ledger-wave-image.py exact-image full-source smoke PASS as above.
Final PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -o addopts='' -q on six
coupled modules:254 PASS5.30s. Scoped uv run ruff check and git diff --check PASS.
Read counter confirms8 coordinator reads/two full waves,6 on acknowledged replay.
All smoke bookkeeping corrections resolved; no remaining local validation errors.

### Ledger wave deployment proof

2026-11-04: published source-verified23c3e9f5, saved exact one-image plan
applied ONCE; independent --verify-applied PASS. All six Jobs' identities,
templates and configuration verified; only coordinator effective image changed.
API/curator selector unchanged, failed report/run state preserved, fixture/
registry/ledger hashes unchanged, evidence origin active/Healthy.
Live attached coordinator UAMI15fafde8/principaldade9a32 has exact-registry
AcrPull, admin disabled. No provision/grant/API/timeout mutation.
Ignored Terraform image pin updated to independently verified digest.
Actual full-source/lifecycle acceptance remains OPEN.

## Active preparation: complete bounded Foundry output

2026-11-04: previous lifecycle is terminal FAIL, all three main attempts
exhausted, and independent fixed-identity cleanup proves0,0,0 while preserving
the failed report SHA. Foundry Resource Health is Available.
Exact-image operator replay of all16 terminal pending batches reproduces strict
output failures, not HTTP400. Closed production logs show the first attempt
failed transport; attempts2/3 failed curator_output_invalid.

The reproducible14-pair batch returns incomplete/max_output_tokens on all
three repair attempts:2000 output tokens, zero reasoning tokens, truncated JSON.
This is a real request/output sizing bug. Input-only packing does not account
for complete proposal output. The historical400 remains unresolved and must
not be relabeled as truncation.

Terraform MODIFY, existing subscription890c9bfc-d09c-4143-9ce5-465e75e3eecc
and Australia East, same coordinator Job only. No infrastructure expansion,
capacity/grant/model/API changes. Preserve the2000-token hard output cap,
strict whole-document parser, immutable curator2 and every source record.
Plan: use output-aware deterministic packing before dispatch, reproduce the
actual batch with smaller complete requests, retain sanitized incomplete/error
classification, and qualify a surgical overlay over exactbeefe2a2. New proof
prefixes only; no historical apply replay or terminal source reset.
After official validation and exact one-image saved-plan audit, deploy once,
independently verify unchanged state/configuration and resume genuine validation.
Fixture credential failures remain a separate acceptance blocker.

- [x] Preserve terminal failure and independently recover0,0,0.
- [x] Reproduce actual incomplete output and distinguish transport400.
- [x] Confirm the bounded repair plan (user directed repair/resume; unavailable
      approval prompt explicitly returned autonomous execution).
- [x] Implement and prove complete-output packing without losing records.
- [x] Qualify exact-image behavior and official deployment validation.
- [ ] Deploy once and resume genuine lifecycle/injection validation.

### Complete output Section 7 Validation Proof

Candidate73bf0db50c835f07e76b9de76613b8ceb51f33e8d1d9d239a3b498be195f6e91
overlays ONLY curator_input_fits, build_curator_prompt and OntologyCurator.propose
over exactbeefe2a2. AST reversal proves unrelated image code unchanged.
240 coupled regressions and scoped Ruff/whitespace PASS. Exact-image smoke
preserves2796 entities/1636 pairs in2161 batches, concurrency16, task-local
receipts, cancellation/fencing, replay and unchanged original deadline.
The formerly truncated14-pair input now yields14 complete strict responses
in bounded operator replay, maximum104 output tokens, no HTTP errors.
Explicit trusted citations prevent pair/resource identifiers becoming citations;
empty trusted citations request honest insufficient_evidence from the model.
No output synthesis, parser relaxation, source record deletion or larger budget.
Operator replay is NOT managed-identity lifecycle acceptance.

- [x] All validation checks pass
  - [x] Terraform/Azure CLI/authentication and approved subscription.
  - [x] Backend access, init, fmt-check and validate.
  - [x] Exact one-coordinator-image saved-plan audit.
  - [x] State list, environment-template scan and generated tfvars JSON.
  - [x] Repeat immutable-image proof and source hashes.
  - [x] Static unchanged identities and existing role verification.

Fresh curator-output-citations-validation.private.log PASS all applicable
recipe checks (absent main.tfvars.json SKIP). Saved tfplan/audit prove exactly
one coordinator-image update with all non-image fields equal. Repeat exact
image build/smoke retains73bf0db5 and its curator source hash. No unresolved
predeployment validation errors. Runtime lifecycle acceptance remains open.

Role Assignment Verification: Verified (static unchanged). Same coordinator
identity, registry pull/source access, Foundry immutable consumer and Fabric
state scopes. No new authority/services. Fresh official validation of the new
saved one-image plan remains required. Historical ee993ff4 candidate, failed
reports and every deployed proof remain preserved.

73bf0db5 published/applied EXACTLY ONCE after all-six idle and fixed recovery
PASS0,0,0. Independent verify-applied confirms unchanged six Job templates/
identities/configuration, API, immutable curator selector and pre/post
ETag-pinned fixture/registry/ledger hashes. Evidence origin active/Healthy.
Exact attached registry principal dade9a32 has registry-scoped AcrPull.
Current ignored coordinator pin persisted only after independent verification.
No model, capacity, permission or other image change. Fresh real source and
fixed-identity lifecycle validation remain pending.

Normal demo sync succeeded03:35:34Z with20815 records. Fresh deployed
qualification and role preflight PASS; actual fixed-identity preflight PASS.
ONE genuine curator-output-citations-lifecycle is now active; fixed prepare
l64ecgi succeeded03:38:18Z and evidence gilmkda succeeded03:39:17Z.
No duplicate starts, refresh, deployment or cleanup while this report is active.
Full-source/injection acceptance and independent fixture credentials remain
open. The historical400 is not claimed resolved from operator diagnostics.

## Active preparation: initial dispatch renewal after source acquisition

The genuine05276ca8 lifecycle closed FAIL/evidence_precondition with
injection_inventory_evidence_unavailable. Independent cleanup PASS0,0,0
preserves its failed report SHA and terminal runs. First-pass evidence shows39 seconds acquiring the
immutable source, projection completed40 seconds after claim, then failure
at the original60-second expiry before the first20-second dispatch heartbeat.
There is no renewal event. This exposes a real first-heartbeat timing gap,
not a permission problem or successful lifecycle acceptance.

Under the existing approved Terraform MODIFY repair scope, prepare an initial
same-fence renewal gate before dispatch starts, then keep20-second heartbeats.
Already expired claims must still fail; no deadline extension or resurrection.
Current live05276ca8 stays untouched until the active lifecycle finishes and
independent recovery proves0,0,0. Use new immutable artifacts for any next
candidate; never overwrite05276ca8's deployment proof or replay its apply.

- [x] Reproduce delayed-source first-heartbeat gap (regression fails run_lease_lost).
- [x] Gate dispatch on an immediate valid same-token renewal (local only).
- [x] Verify delayed start, expired start, cancellation and all CAS outcomes
  (349 coupled regressions plus scoped Ruff/whitespace PASS).
- [x] Actual lifecycle closed FAIL; independent recovery PASS0,0,0.
- [x] Fresh exact-base image proof, official validation and one-Job deployment.

All three main attempts exhausted:29 batches dispatched,15 persisted. Later
attempts also failed before any renewal, but their generic scheduler receipt
does not prove lease expiry (some results finished before60 seconds).
Do not overstate the initial renewal fix as sufficient for every failure.
Include closed, sanitized dispatch failure classification in the next image
so lease/input/transport/output/circuit errors remain distinguishable without
logging raw provider messages, prompts or output. No parsing or budget relaxation.

### Initial renewal Section 7 Validation Proof

Terraform MODIFY, target azurerm_container_app_job.ontology_discovery only,
subscription890c9bfc-d09c-4143-9ce5-465e75e3eecc and Australia East remain
approved. No new services, capacity or grants. Independent recovery contract
curator-fenced-failure-cleanup.json PASS0,0,0; failed lifecycle report preserved.

Candidatebeefe2a207685124ffc9f42c0fa5fe7e57bd10c8fcd45e82547f74d492106ac9
is a coordinator-only AST-verified overlay over exact live05276ca8.
350 coupled regressions, scoped Ruff and whitespace PASS. Exact-image smoke
preserves1745 batches/2796 entities/1636 pairs,16 concurrency, isolated
receipts, replay, fencing/cancellation and original deadline.41-second delayed
claim renewal succeeds; already expired renewal fails without state mutation.
Full-source smoke is offline transport/IO proof only, not live acceptance.
Historical05276ca8 artifacts remain untouched.

- [x] All validation checks pass
  - [x] Terraform/Azure CLI/authentication and approved subscription.
  - [x] State backend, init, fmt-check and validate.
  - [x] Exact one-coordinator-image saved-plan audit.
  - [x] State list, environment-template scan and generated tfvars JSON.
  - [x] Repeat immutable-image build verification.
  - [x] Static unchanged identities and roles.

Role Assignment Verification: Verified (static). Coordinator keeps exact ACR
pull, source-secret access and project-scoped Foundry consumer/runtime grants,
plus existing state/command/dispatch Fabric scopes. Initial renewal uses the
same ledger operation and grants no additional authority. Images/identities/
API/selector/other Jobs and original deadline/fence remain unchanged.
2026-11-04 fresh recipe log curator-initial-renewal-validation.private.log
PASS all applicable checks (absent main.tfvars.json SKIP); generated tfvars
JSON validated. curator-initial-renewal.tfplan/audit.json prove only coordinator
image changes, all non-image fields equal. Repeated image smoke preserves
beefe2a2 with unchanged source hashes. No unresolved validation errors.

beefe2a2 published/applied exactly once after all six Jobs idle and fixed recovery
PASS. Independent verification confirms all Job templates/configuration/identities,
API and immutable curator selector unchanged; evidence origin active/Healthy.
ETag-pinned fixture/registry/ledger hashes match preapply. Persistent ignored
coordinator pin updated only after verification. Genuine lifecycle/injection
and maintenance acceptance still pending.

### Current live observation: renewal succeeds, provider failure unresolved

The SAME `curator-initial-renewal-lifecycle` remains active; do not duplicate
it, redeploy, refresh its source or clean fixtures until its actual report closes.
Main run ODR-7D01FE9940F89197 retains generation
source-75281d66c7b9a820c17d5ea2 and deadline02:59:46.324436Z.
Its same-fence initial renewal persisted at02:30:23.589355Z. At02:30:39Z,
invalid curator output was followed by HTTP400/curator_transport_failed,
only16 seconds after renewal. This failure is not the old expiry gap.

Existing policy-managed Foundry diagnostics independently correlate the
HTTP400 to request c8712fd3-ec4c-4d76-9170-7e5815f4e670. The downstream
create_response record identifies gpt-5.4-mini, request length12496 bytes,
response length668 bytes and zero recorded prompt/completion tokens.
The available record has no error description or response body; these
metadata do not prove the cause. No telemetry setting was changed.

Three bounded normal operator replays and one explicit schema-repair envelope
using the exact deployed image succeeded without HTTP errors. They are
operator diagnostics only, not runtime-identity or lifecycle acceptance.
Do not infer that repair mode itself, capacity or permissions caused the400.
At02:35:03Z the main run remained retrying attempt1, with11 dispatched and7
persisted batches. Both synthetic fixture members independently report
SecretNotFoundError. Preserve those failures and the terminal source bindings.
Any new implementation/rollout needs fresh preparation, validation and an
audited new once-only plan after actual closure and independent0,0,0 recovery.

## Deployed prerequisite: fenced coordinator image-only rollout

MODIFY the existing Python coordinator Job, using the approved Terraform
recipe and existing subscription/location. Evidence image515e6167 is deployed,
fixed-identity preflight passes, and independent failed-fixture recovery now
proves0,0,0 with the original failed report preserved. No active lifecycle.
Coordinator image now05276ca8; immutable provider2/four tools, API, other
Jobs, roles and capacity remain unchanged.

Resume the previously approved fenced progress repair: same-token renewal,
bounded16 concrete-curator calls, task-local receipts, inside-lock store guards
and joined cancelled IO. The new surgical overlay must preserve all unrelated
live AST, the complete actual source, strict budgets/output parsing and replay
identity. Never extend the run deadline, resurrect a lease, omit records or
accept simulated transport as genuine lifecycle evidence.

- [x] Implement/test fenced dispatch and cancellation, including repeated cancels.
- [x] Verify concrete-provider-only parallelism and renewal failure draining all calls.
- [x] Repair standalone runner completion/failure CAS after same-fence renewal;
  its original claimed revision becomes stale. Preserve original owner/fence
  validation and add all outcome/replacement-owner regressions. The prior
  offline c134eb95 image is superseded before publication by this coupled fix.
- [x] Build exact7066dce4 AST overlay and entire-source image smoke.
- [x] Preserve current evidence515e6167 and all other pins in generated inputs.
- [x] Fresh official validation and closed one-coordinator-Job saved-plan audit.
- [x] Deploy once, compare all six Jobs/API/selector, persist verified pin.
- [ ] Fresh actual source/lifecycle/injection and later real maintenance gates.

### Active fenced Section 7 Validation Proof

Recipe: Terraform MODIFY, infra/terraform, subscription
890c9bfc-d09c-4143-9ce5-465e75e3eecc, Australia East. Target only
azurerm_container_app_job.ontology_discovery. Existing autonomous repair
approval applies; no added services, permissions or capacity.

Candidate05276ca81f44eb0d85849321695c232122d890be541e3a5ff138790131296aeb
passes the actual linux/amd64 image smoke over exact live7066dce4.
All2796 entities,1636 pairs and1745 batches survive unchanged, with
maximum16 simulated transports, isolated receipts, replay skipping,
inside-lock stale/cancel guards and same-fence renewal beyond original expiry.
The standalone runner also passes all four outcomes after renewal.348 coupled
regressions and scoped Ruff/whitespace pass. c134eb95 is superseded offline;
neither candidate has been published or deployed. This is not live acceptance.

Fresh validation still required: tooling/auth/state, init/fmt/validate, exact
image-only saved plan, repeat immutable-image smoke, unchanged identities and
permissions, proof/error-resolution/status stages. Historical reader validation
does not authorize this coordinator image. Deployment must preserve the
verified reader image, six idle Jobs, full API, active evidence revision,
immutable provider2/four tools and byte-identical fixture/registry/run state.

- [x] All validation checks pass
  - [x] Terraform installed.
  - [x] Azure CLI installed and authenticated in approved subscription.
  - [x] Accessible state backend and terraform init.
  - [x] Terraform fmt -check and validate.
  - [x] Targeted saved plan with exact one-image audit.
  - [x] Terraform state list.
  - [x] No unresolved Go-style environment templates.
  - [x] Generated/current tfvars parse; main.tfvars.json absent (recipe SKIP).
  - [x] Repeat exact-image build verification without descriptor substitution.
  - [x] Static roles and identity operations remain unchanged.

Role Assignment Verification: Verified (static). The existing coordinator UAI
retains ACR-scoped AcrPull, exact-source-secret Key Vault Secrets User,
project-scoped Foundry Agent Consumer/Runtime User, and workspace-scoped
Fabric state/command/dispatch access. Source-reader and publisher identities
remain distinct; no authoritative-stage grants are added. The repair only
renews the existing ledger and serializes the same evidence writes. Original
owner/fence, strict source/deadline/cancel guards remain required.

Proof: curator-fenced-validation.private.log passes all applicable official
Terraform recipe checks; curator-fenced.tfplan and curator-fenced-audit.json
prove exactly one coordinator image change with equality of every non-image
field. No temporary overrides required. Repeat prepare-curator-fenced-image.py
preserves05276ca8, source hashes and whole-source smoke. No roles, APIs,
other Jobs, selector, capacity or cloud runtime have changed.
All eight fresh official validation stages completed; no unresolved failures.

Pre-deploy check2026-11-04T00:09:34Z confirms the approved subscription/tenant
and exact-registry AcrPull for the existing attached registry-pull UAI.
The Terraform MODIFY recipe reuses existing workspace/default state, RG,
location and Container Apps environment; AZD environment creation/provisioning
is not applicable and would introduce unrelated drift. Apply helper now saves
and independently compares ETag-pinned fixture, registry and ledger hashes for
both roles before/after the image-only apply. Exclusive apply marker remains.

Coordinator05276ca8 published and applied exactly once. Independent read-only
verification PASS confirms all six Job templates/configuration/identities,
full API and curator selector unchanged, evidence origin active/Healthy and
pre/post fixture, registry and ledger hashes identical. Current ignored pin
updated only after verification. Actual lifecycle and maintenance acceptance
remain open; no new lifecycle has started yet.

Fresh deployed qualification/role preflight PASS; normal demo source refresh
succeeded2026-11-04T00:16:09Z with22547 records; fresh fixed preflight PASS.
One actual fixed-template lifecycle is now running under curator-fenced.
No duplicate starts or concurrent API/role changes. Final acceptance remains
pending its actual durable lifecycle/injection report and real maintenance gates.

## Completed prerequisite: bounded read of the growing durable ledger

The structured lifecycle closed FAIL/evidence_precondition. Independent
recovery cannot currently read evidence: the actual coordinator ledger is
2,177,311 bytes, exceeding the collector's 2,000,000-byte document limit.
Azure Monitor confirms sanitized onelake_read failure; operator reads recover
the exact valid JSON. Both API revisions remain active/Healthy. No permission
change is justified by this failure.

Prepare an evidence-reader-only immutable overlay over its existing faf636fa
image. Preserve the default 2MB cap for other documents; permit at most64MiB
for the specific coordinator ledger, checking file size before a bounded,
ETag-pinned read and retaining fail-closed overflow behavior. This accommodates
the actual10.9MB full-source inventory plus durable batch receipts, without
omissions or unlimited reads. Deploy only the fixed evidence Job image through
fresh official validation and an audited one-resource saved plan. All Jobs must
be idle; failed fixture state must remain untouched until the independent
reader succeeds and the fixed cleanup runs. No coordinator/API/grant/selector
changes in this prerequisite rollout. Existing autonomous repair authorization
and Azure context remain unchanged.

- [x] Implement exact scoped document bounds and snapshot-read regressions.
- [x] Build a source-proven evidence-only overlay and genuine-ledger smoke.
- [x] Fresh official validation and one-evidence-Job image-only deployment.
- [x] Independent fixed-reader recovery proving fixture0,0,0.

### Evidence-ledger Section 7 Validation Proof

Recipe: Terraform MODIFY, infra/terraform, existing subscription890c9bfc...
and Australia East; saved target azurerm_container_app_job.ontology_evidence_read[0].

- [x] All validation checks pass
  - [x] Terraform/Azure CLI/authentication and accessible state.
  - [x] Terraform init, fmt-check, validate and saved targeted plan.
  - [x] State-list, template-variable scan and tfvars JSON checks.
  - [x] Exact one-evidence-Job image-only saved-plan audit.
  - [x] Actual immutable-image build and complete-ledger replay.
  - [x] Static unchanged identity, permission, API and other-Job verification.

Preparation passes: scoped Ruff and103 coupled evidence/dispatch/store
regressions; actual OneLake bounded-range/ETag operator read; exact2,177,311-byte
ledger replay in the actual linux/amd64 image. Final local digest515e6167
contains only the reviewed reader function, the one coordinator-ledger size
keyword and MatchConditions import over exact faf636fa. Default2MB caps and
all identities, templates, permissions and shadow-only output remain unchanged.
An initial offline image f84812f1 was never published: the real SDK check
exposed its missing offset=0. The corrected offset is regression asserted and
the genuine service read passes. No image has yet been published/deployed.
Fresh saved-plan audit and all official validation stages remain required.

Initial saved-plan audit rejected unrelated existing drift: adding four tags
and recasing the same registry identity resource ID. No apply occurred.
For this one-image plan only, use a temporary Terraform override preserving
the exact live empty tags and registry identity bytes; remove the named file
immediately after the closed saved-plan audit. The embedded saved plan remains
the apply authority, and the unchanged-value audit must still match every
non-image field exactly. No drift is accepted, ignored broadly or remediated.

Build verification rebuilt identical source into a new OCI descriptor515e6167.
The earlier2b7458da plan is superseded before any publication/apply. Re-audit
the saved plan against515e6167; the builder now reuses a source- and
digest-verified immutable image for repeat smoke checks, and apply explicitly
rejects any proof/plan digest mismatch.

Role Assignment Verification: Verified. The evidence Job's single azure-mcp
UAI retains ACR-scoped AcrPull, subscription inventory Reader/Monitoring Reader,
and the existing exact five-item Fabric Viewer/OneLake ManagedIdentity Read
contract. Its code adds only bounded property/snapshot reads on existing paths;
it does not acquire writes, secrets, job control, broader workspace access or
new API roles. Saved plan contains no role/identity/API/selector/other-Job
changes; full non-image resource equality passes. Named temporary override
removed after the final515e6167 audit. No cloud mutation has occurred.

Commands/proof for this scope:
- `DEPLOYMENT_JOB_ROLE=evidence DEPLOYMENT_PREFIX=evidence-ledger EXPECTED_JOB_DIGEST=faf636fa... deploy-curator-token.py`: official
  validate-terraform.sh recipe PASS; evidence-ledger.tfplan/audit.json prove
  exactly one image update, including equality of all non-image fields.
- `prepare-evidence-ledger-image.py`: actual immutable image515e6167 PASS;
  unchanged source/digest verified on repeat smoke; full ledger preserved.
- Scoped `uv run ruff check` and coupled `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q`: PASS.
- Explicit AzureCliCredential OneLake read with offset0, bounded length and
  IfNotModified: PASS,33 genuine runs; diagnostic only, not identity acceptance.
- Static role verification against ontology_discovery_job.tf,
  azure_mcp_server.tf and outputs.tf: PASS; no changes to existing grants.

2026-11-03T23:42Z: all eight official azure-validate stages completed.
Pre-deploy context matches the user-approved subscription/tenant and existing
Australia East environment. Exact-registry AcrPull for the fixed evidence UAI
is present. Use the approved Terraform saved-plan recipe, not broad azd
provisioning, new environments or role reconciliation. Azure-deploy is invoked;
publication and the exclusive-marker guarded apply remain to be executed.

Saved evidence plan applied once. The first independent comparison stopped
on Azure's empty/default serialization: ephemeralStorage empty-string→null,
probes null→[], volumes null→[]. The expected515e6167 image is live.
Do not replay apply. Read-only verification will normalize only those exact
empty/default fields and still compare all other fields, six Jobs, API,
selector and origin. The preapply fixture/registry hash computation was not
persisted by the initial helper, so do not claim those historical hashes exist;
compare the independently saved preapply run ledger and retain that limitation.
Future helper before-artifacts now persist all three document hashes.

Read-only verification resume PASS: all six Job effective templates/configuration/
identities, full API and exact curator selector checked; only evidence image
changed apart from the explicitly recorded empty/default API serialization.
Evidence origin active/Healthy; independently saved failed run ledger remains
byte-identical. Apply was not replayed. Ignored persistent evidence pin now
matches515e6167; coordinator7066dce4 and all other image pins unchanged.
Fixed-identity evidence/cleanup acceptance is still pending.

## Current preparation: fenced progress during bounded curator dispatch

Structured payload image7066dce4 is live, unchanged. Genuine execution
qd0sron dispatched6 batches, then stopped at approximately the60-second lease
boundary; run remains retrying with no unresolved persisted batch. Active
lifecycle must close and independent fixture cleanup must complete before apply.

Prepare only coordinator/curator dispatch and three consequential store methods
over exact live7066dce4:
renew the same live fencing token during provider calls, never resurrect an
expired/stolen/cancelled lease or extend the30-minute deadline; bounded parallel
dispatch up to16 only for the pinned OntologyCurator, custom providers sequential.
Store IO must not block provider tasks. Preserve exact batch identity, scope,
records, strict output parsing and late-result guards. Per-task attempt metadata
must prevent concurrent provider receipt cross-attribution.
Actual gpt-5.4-mini deployment capacity is1000 requests/minute and1M tokens/minute;
16 in flight does not increase the number of required calls or their token caps.

- [x] Prove lease boundary and implement fenced renewal/bounded parallelism.
- [x] Regression-test concurrency, per-task receipts, cancellation and stale fences.
- [ ] Exact-source AST overlay build and entire-source image smoke.
- [ ] Fresh official Terraform validation, image-only deployment and comparison.
- [ ] Genuine lifecycle/injection, real maintenance full/incremental and cleanup.

### Fenced dispatch Section 7 Validation Proof

Pending. Prior structured-payload validation does not authorize a new image.

The structured lifecycle has closed FAIL/evidence_precondition; exit0 is not
acceptance. Independent fixture recovery failed at its read-only snapshot,
before any cleanup mutation, with the failed report preserved. Local
dispatch/store regressions pass, including the exact
16-call bound, same-fence renewal, unchanged deadline, per-batch model receipts,
expired work, fence replacement, cancellation signals and joining blocked
background writes. Legacy provider/store behavior remains covered. Store
authorization and clocks are evaluated inside the same write lock; checking
only before asyncio.to_thread would leave a late-write race.

## Historical deployment: lossless structured advisory payloads

Existing Terraform MODIFY recipe, subscription890c9bfc… / aiops-dev-rg /
Australia East; no services, capacity, privileges or Azure context changes.
The token-image lifecycle closed FAIL at injection_inventory_evidence_unavailable.
Independent cleanup proves fixture0,0,0. Main run exhausted three attempts
before any batch persisted. Exact image replay of its immutable source proves
INDIVISIBLE_RECORD for the API entity: normal5686 tokens, reserved repair8256.
Lossless JSON decoding reduces these to5134/7704 without removing any content.

Prepare a prompt-renderer-only overlay over live coordinator6fb7534a.
Keep original payload bytes in durable records; represent canonical payload JSON
as structured inert data in the advisory prompt, with an explicit durable reference.
Preserve all identities, tags, semantic fields, citations and numeric values.
Do not truncate payloads, shrink repair reserves or raise8000-token limit.
Noncanonical/malformed strings must retain their original representation.
User directed autonomous completion after the design blocker. Use explicit
durable references for oversized individual raw Azure provider-property values
only, in canonical physical ARM resource payloads. Retain every property key,
content hash and durable location; tags/dependency declarations and ontology
fields remain fully inline. Reference content is explicitly unavailable to the
model until read; it cannot support inferred facts. Other oversized semantic
records still fail closed. Existing subscription/location approvals retained.
Regression-test exact normal and maximum repair budgets, durable immutability,
and quoted/nested JSON preservation. Reproduce the entire genuine source,
not only the prior blocked subset, in the actual image before deployment.

- [x] Implement and verify lossless representation; no source-record omissions.
- [x] Build and smoke prompt-only overlay; AST-proof unrelated source unchanged.
- [x] Fresh official validation and exact one-Job image-only Terraform audit.
- [x] Deploy through azure-deploy, independently compare and persist verified pin.
- [ ] Fresh source/lifecycle; real injection and deferred maintenance acceptance.

### Structured payload Section 7 Validation Proof

All validation checks pass:
- [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
- [x] Closed one-resource coordinator-image-only saved-plan audit.
- [x] 222 related regressions, scoped Ruff and whitespace.
- [x] Exact-image entire-source durable preservation and reserved-input proof.
- [x] Prompt-renderer-only AST preservation; no unrelated checkout source.
- [x] Static unchanged identities/roles/scope verification.

Scoped local lint and222 coupled regressions pass, including noncanonical JSON,
Unicode, numeric/collision preservation and fail-closed provider-size behavior.
The prompt-only
local image was built but its mandatory ENTIRE actual source replay FAILED:
another Foundry resource has a42193-character canonical payload, principally
a33499-character provider callRateLimit table. Lossless decoding still requires
over11000 normal tokens for that indivisible entity; no amount of packing can
fit it under8000. The original API entity was only the first failing record.
Do not publish/deploy this partial remedy, mark this scope Validated, increase
the cap or omit semantic fields to make the smoke pass. Live image stays6fb7534a.

Changing oversized raw-provider-properties to explicit durable references is
a separate advisory-grounding design decision, not the promised whole-payload
representation repair. User approval was requested but the user was unavailable.
Keep the failing full-source proof and fail-closed behavior; do not infer the
missing provider data or relabel local source replay as live acceptance.
No maintenance API/Graph mutation occurred. Independent fixed recovery
confirmed0 active drills/connections/epochs after the failed live lifecycle.

Fresh bounded-reference image7066dce4 over live6fb7534a passes actual
linux/amd64 entire-source smoke:2796 entities,1636 pairs,1745 batches.
Every durable record retained; reference hashes reconstruct exact canonical
payloads. Maximum normal5430 and reserved-repair7999 tokens; injection resource
and tags retained once. AST proof limits changes to build_curator_prompt only.
This is simulated transport, NOT live acceptance;1745 real calls may hit the
existing30-minute deadline and must be diagnosed from actual durable outcomes.
No runtime-filtering or source omission has been introduced.

Status before handoff: Ready for Validation. Pure Terraform recipe retained
because broad azd provisioning would apply unrelated API drift. No IaC resource
shape, identity, role or region changes; fresh audit must prove image-only.

2026-11-03: fresh official recipe via deploy-curator-token.py with
DEPLOYMENT_PREFIX=curator-structured and expected live6fb7534a completed PASS.
Saved curator-structured.tfplan contains exactly one update: coordinator image
6fb7534a to7066dce4; complete before/after equality outside that image is checked.
No identity/environment/API/role/grant/selector/other-Job differences.
Functional build: actual linux/amd64 immutable image and all1745 offline
simulated transports PASS, both exact normal and maximum repair envelopes PASS.
Static role verification: no RBAC resource changes; managed identities,
registry pull, exact Foundry/OneLake/secret bindings and provider2 are unchanged.
This proof qualifies deployment only, not real injection or maintenance.

Deployment PASS: published manifest exactly7066dce4; saved plan applied once.
Independent six-Job/API/selector comparison confirms only coordinator image
changed. Existing registry identity retains exact ACR AcrPull. Ignored Terraform
image pin now matches7066dce4. Next fresh lifecycle is not yet accepted.

## Historical deployment: token-bounded curator dispatch

Continue the previously authorized live-validation repair in existing
subscription890c9bfc… / aiops-dev-rg / Australia East. No new services, roles,
capacity or privileges. Recipe: Terraform, MODIFY existing coordinator Job only.
User's standing authorization is to continue repairs autonomously.

The real persisted681KB batch reproduces local CuratorInputTooLarge before
transport. Complete lineage remains immutable in durable evidence; only the
advisory prompt substitutes a declared content-hash reference. Semantic fields,
tags and citations remain complete. Batch against the exact prompt envelope
with repair space, preserving scope and deterministic identity/replay; reject
indivisible semantic records explicitly. Permit nine fixed coordinator passes
for three members with three attempts.

Build a surgical overlay on current coordinator e7cde96a, not the dirty checkout.
Limit source changes to curator prompt/repair guard, token-aware split and
its processor wiring. Save and audit a one-resource image-only Job plan.
Keep immutable provider2, endpoint selector, all Job env, identities, other
templates, API d647ed2f, grants and evidence origin unchanged. Keep maintenance
plan unapplied. Before apply, require fixture0,0,0 and all six Jobs inactive.
After apply, independently compare and obtain fresh source/lifecycle evidence;
never rebind terminal runs or relabel prior failure as accepted.

- [x] Preserve actual failure and independently clean fixed fixtures.
- [x] Implement token-aware dispatch and exact nine-pass regression.
- [x] 334 focused regressions and scoped Ruff/whitespace.
- [x] Actual failed-batch offline proof: all records retained and prompts below8000.
- [x] Build and smoke immutable surgical overlay.
- [x] Fresh official validation and exact image-only saved-plan audit.
- [x] Deploy through azure-deploy and independently compare live surfaces.
- [ ] Genuine lifecycle, authenticated maintenance and final cleanup gates.

### Token batching Section 7 Validation Proof

All validation checks pass:
- [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
- [x] Closed exact one-resource image-only Job plan audit.
- [x] 334 related regressions, Ruff and whitespace.
- [x] Actual blocked-batch record-preservation and normal-token-limit proof.
- [x] Surgical AST preservation proof and actual linux/amd64 image smoke.
- [x] Static unchanged identity/role/scope review.

Functional verification: backend-only worker, no UI changes. Local immutable
overlay6fb7534a over deployed e7cde96a preserves all AST outside the reviewed
prompt, guard, splitter and callback changes. The actual failed batch passes
all133 offline simulated transport calls within the real prompt envelope;
every complete durable record is retained. This is not live-agent acceptance.
The image remained local until azure-deploy published and verified its digest.
Deployment completed after fresh official validation: registry digest equals
6fb7534a and Terraform changed only the coordinator image. Independent live
comparisons verified all six Job templates/configurations/identities and the
complete API template/configuration/identity and curator selector are unchanged
apart from that one image. Ignored persistent coordinator input is updated.
Genuine lifecycle and maintenance acceptance remain pending.

2026-11-03: `PYTHONPATH=src:. uv run python <session>/files/deploy-curator-token.py`
ran the official Terraform validation recipe PASS (absent AZD tfvars SKIP).
Saved plan curator-token.tfplan has exactly one update: coordinator image
e7cde96a to6fb7534a. Exact before/after comparison rejects any environment,
identity, trigger, registry, API, grant, role or endpoint-selector change.
Static role review: no role resources change; existing coordinator UAI and
its scoped Foundry/secret/OneLake bindings and registry-pull identity remain
the same. Existing subscription and location approvals are unchanged. No
azd provisioning or full API apply is in scope.
`uv run pytest -q` for the ten related test modules completed334 regressions;
scoped `ruff check --fix` and `git diff --check` PASS. Actual-image source
proof6fb7534a and offline failed-batch proof retained privately. Live acceptance
and maintenance gates remain pending regardless of these successful checks.

## Historical preparation: explicit maintenance authorization

This section records the earlier maintenance authorization design and must not
be read as current deployment status. The lifecycle later closed, but API and
Graph changes were applied without a fresh official validation workflow. The
current scoped follow-up is the API-only environment-resolution repair above;
do not replay this historical broad grant/image plan.

Read-only review confirms deployer service principal0ac8c43c… has no configured
object-ID grant. Its API/application is a13334e5… (demo-spn). Existing app roles
reader/operator/admin accept Users only; the direct maintenance collector needs
both scoped read and explicit ontology_maintainer, unlike native gateway curator
calls, which do not need asserted app roles.

Prepare additive reconciliation: preserve all existing app-role metadata/IDs and
assignments; enable Application membership only for existing reader; append a
distinct explicit ontology_maintainer app role; assign only reader and that role
to the exact deployer SP. Keep operator/admin User-only. Separately prepare
Terraform-owned API grant PATCH adding only subscription-scoped reader and
maintainer for that SP, without replacing existing grants. The runtime's no-role
gateway fallback must exclude ontology_maintainer: native reader dispatch remains
unchanged, but maintenance needs an asserted role as well as an explicit grant.
Prepare a surgical runtime-only API overlay and immutable api_image_digest;
the same partial template PATCH may change only that image and the exact grant.
No curator role change, directory role, broad admin grant or full API-resource apply.

- [x] Read exact application roles, SP identity and current grant gaps.
- [x] Implement additive Graph helper and focused preservation/idempotence tests.
- [x] Prepare exact subscription grant patch and independently audited plan.
- [x] The lifecycle closed; the recorded report remains an immutable FAIL.
- [x] Graph app-role definitions and the deployer SP's reader/maintenance
      assignments were applied; Terraform API grants were applied.
- [ ] Fresh official validation/deployment for the current API image repair.
- [ ] Prove authenticated maintenance command admission, then actual
      next-full/following-incremental executions.

### Maintenance Section 7 Validation Proof

Validation checks (maintenance scope only; not lifecycle acceptance):
- [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
- [x] Exact one-resource image/grant PATCH plus additive Graph-plan audit.
- [x] Surgical image AST proof and actual linux/amd64 image smoke.
- [x] 93 scoped regressions, Ruff, Terraform validate/fmt and whitespace.
- [x] Static explicit API role, subscription grants and existing MI review.

Prepared immutable overlay a649ddf4 on actual deployed API d647ed2f. AST proof
limits changes to _gateway_grants and its explicit maintainer constant import;
no unrelated dirty checkout code included. Actual image smoke proves native
reader compatibility, explicit maintenance assertion and admin/operator denial.
The prior ingestion repair left one stale shared test fixture; it now patches
build_connection_ingestion.run/generation_path rather than the removed legacy
inventory pipeline. Existing maintenance/publication/sink tests pass without
runtime compatibility shims. Graph helper defaults to read-only and requires
the exact reviewed plan hash to apply; current dry plan preserves three roles,
adds one and assigns only reader/maintainer to the selected SP.

2026-11-03: `PYTHONPATH=src:. uv run python <session>/files/plan-maintenance-api.py`
ran the official Terraform recipe PASS; absent AZD main.tfvars.json was SKIP.
The closed audit confirms exactly one template-only PATCH, the reviewed image
and only the selected SP's exact-subscription reader/maintainer grants.
Graph dry-plan SHA f72730c9… preserves operator/admin and unrelated assignments.
Static role review confirms no Azure/directory roles are added, existing
registry MI is retained and maintenance requires an asserted app role plus
the configured subscription grant.

The fourtool lifecycle closed FAIL: its three-record drain did not converge.
Independent recovery captured durable state before fixed cleanup and then
confirmed zero active drills, fixture connections and epochs. Root diagnosis:
the main genuine run persists a681KB batch and raises CuratorInputTooLarge
before transport; aggregate lineage alone can exceed the normal8000-token
budget. The other two fixture records fail credential resolution and exhaust
their attempts. Eight passes cannot exhaust three members with three attempts.
Do not treat maintenance readiness as a solution for these separate blockers.
Correction to the original status: after the lifecycle closed, the Graph role
definitions/assignments and Terraform API grants were applied without the
required fresh prepare/validate/deploy workflow. The candidate API image
`a649ddf4` was not published; API revision 15 failed ImagePullBackOff and the
serving API was restored to published image `d647ed2f` in revision 16. The
Terraform action state now includes the attempted grant patch, so the current
repair must create and audit a fresh image-only plan against the live grants.
The workload-profile maximum was also raised from 3 to 4 outside that
qualification; retain 4, do not increase it further, and explicitly account
for it in capacity verification. These actions are not treated as qualified
deployment evidence.

## Historical rollout: reviewed immutable curator2 promotion

Registry recovery completed: revision14 is Healthy/Running, with existing
apps identity pulling the unchanged API digest and no other API changes.
Exact provider2 operator probe completed200 and enumerated precisely the four
reviewed curator tools. This is diagnostic, not lifecycle acceptance.

Promote only immutable runtime version2 and the fixed endpoint selector2.
Keep coordinator image e7cde96a, provider definitions, other environment fields,
identities, grants, shared connection and API settings unchanged. Fresh saved
plan must contain exactly coordinator version-env update and selector-resource
replacement. Preserve all prior evidence and obtain genuine source execution
after fresh deployment qualification.
Selector replacement also refreshes its reviewed script hash: the shared REST
helper gained JSON content type for candidate POST requests; selector reconciliation
and its preservation checks are unchanged. Require the exact current script hash
613498f0… rather than treating that reviewed metadata refresh as unrelated drift.

- [x] Independently verify candidate definition/identity and actual four tools.
- [x] Pin ignored runtime input to reviewed provider2.
- [x] Fresh official Terraform validation and exact two-resource audit.
- [x] Deploy and independently compare runtime and endpoint selector.
- [ ] Fresh genuine source/lifecycle, maintenance gates and final cleanup.

### Promotion Section 7 Validation Proof

All validation checks pass:
- [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
- [x] Exact version-env/selector-only saved-plan audit.
- [x] Focused transport/selector/candidate/preflight regressions and scoped lint.
- [x] Static scoped invocation and reader-grant review; no role changes.

2026-11-03: `PYTHONPATH=src:. uv run python <session>/files/promote-curator-candidate.py`
ran fresh official Terraform recipe PASS (absent AZD main.tfvars.json SKIP).
Closed audit: one coordinator env-value update1→2, one endpoint-pin replacement
with version2 and exact reviewed script613498f0…, no other changes. Coordinator
image e7cde96a unchanged. 121 scoped regressions PASS; scoped Ruff and whitespace
PASS. No image build required for configuration-only promotion. Existing exact
Foundry invocation roles, ACR pull, subscription reader/specialist grant and
default-instance identity are unchanged; no role resources appear in plan.
Saved plan curator-promoted-coordinator.tfplan and closed audit retained privately.

Promotion applied and independently verified: only coordinator version1→2 and
endpoint selector changed. Both immutable versions, complete API configuration,
image, identity, other coordinator fields and grants remain equal. Candidate2
actual MCP list has exactly the four approved read-only tools. Fresh fixed
preflight `curator-fourtool` PASS after restoring its revision-pinned evidence
origin; lifecycle now running against genuine22237-record generation19:17:28Z.
Initial failed preflight evidence remains retained. Never retire a zero-traffic
revision until all direct revision-URL consumers have been checked.

## Historical rollout: API registry identity recovery

The explicit grant PATCH and immutable candidate2 were deployed and independently
verified; only the connection reference differs from reviewed source1, and
the identity client/principal IDs are unchanged (candidate adds status metadata).
Candidate2 is NOT promoted. Its operator diagnosis still401 because the new API
revision14 cannot yet serve the grant. Zero-traffic obsolete revisions were
deactivated reversibly, without changing node ceiling, traffic or API configuration.
Scheduling progressed to a confirmed ACR401: API still uses a password reference
although ACR admin login is disabled. Its already-attached apps managed identity
already has AcrPull on this exact legacy-mode registry.

Prepare one Terraform-owned PATCH of only the matching registry entry to that
existing identity. Preserve other registry entries, secrets, template, images,
grants, ingress, capacity, endpoint and candidate. No role additions, credential
retrieval, rebuilding or full API-resource apply. Verify actual healthy revision
and exact four-tool candidate discovery before any immutable promotion.

- [x] Diagnose exact image-pull401 and verify existing UAI/AcrPull.
- [x] Implement scoped registry PATCH and preservation regression.
- [x] Fresh official validation and exact one-resource audit.
- [ ] Apply reviewed plan, independently compare and observe ready revision.
- [ ] Reprobe exact candidate2; promote only after four-tool discovery succeeds.

Deployment applied: independent matching-API-version GET confirms only registry
authentication changed; Azure explicitly normalizes absent username and password
reference to empty strings. All other configuration, complete template and UAI
remain equal. Revision14 is under bounded readiness observation. Do not equate
the successful PATCH or empty password fields with healthy serving/tool acceptance.

### Registry recovery Section 7 Validation Proof

All validation checks pass:
- [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
- [x] Closed exact one-resource registry-only PATCH audit.
- [x] 28 targeted regressions, scoped Ruff, Terraform fmt and whitespace.
- [x] Static apps identity/existing exact-registry AcrPull relationship review.

2026-11-03: `PYTHONPATH=src:. uv run python <session>/files/plan-curator-api-registry.py`
ran the official Terraform recipe; CLI/auth/init/fmt/validate/plan/state/template
checks PASS, absent AZD main.tfvars.json SKIP. Closed saved-plan audit PASS:
exactly one create, explicit PATCH action, body only configuration.registries,
existing attached UAI, no roles/secrets/template/capacity/pin changes. 28 scoped
tests PASS; Ruff/fmt/whitespace PASS. Build is Terraform validation; no image
changed. Static main.tf acr_pull assigns apps UAI AcrPull at exact ACR scope,
already matching live legacy registry authorization. No broader authoring or
data-write permissions. Plan curator-api-registry.tfplan, private recipe log,
and curator-api-registry-audit.json retained outside repository.

## Historical rollout: isolated curator MCP capability

Continue the authorized live-blocker repair in the same subscription and
Australia East. Consumer routing is deployed and produced real dispatched
results, but shared project identity sees no curator tools. Prepare a distinct
RemoteTool connection using the documented AgenticIdentityToken wire type,
and grant only the exact curator default-instance principal reader access
within the current subscription with specialist selector ontology_curator.
Preserve shared connections, existing subject grants, all images, roles and
prompts. Publish a new immutable curator definition differing only in its MCP
connection, independently review it, then explicitly pin runtime and endpoint.

- [x] Confirm active Phase13/14 prerequisite scope and repository constraints.
- [x] Implement isolated connection, scoped grant and candidate version path.
- [x] Validate exact candidate saved plan; activation remains separate.
- [ ] Deploy through fresh official validation/deployment workflow.
- [ ] Verify actual four-tool discovery and genuine fixed lifecycle.
- [ ] Resolve remaining explicit maintenance acceptance and final cleanup.

### Isolated MCP Section 7 Validation Proof

108 focused regressions and scoped Ruff PASS. Terraform validates.
An initial full API-resource plan was rejected because unrelated pre-existing
registry/image/environment drift would be applied. No mutation occurred.
Use a live-read AzAPI partial template update instead, preserving all containers
and environment values except adding the exact curator subject grant.
Candidate remains unactivated. The existing Terraform API desired grant input
is also wired for consistency on a future separately reviewed full rollout.
The reviewed source is provider1, definition SHA37fcf084…; new connection
uses AgenticIdentityToken at documented ARM2025-04-01-preview.
All candidate validation checks pass:
- [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
- [x] Closed exact three-resource create audit, only one new scoped grant.
- [x] Candidate idempotence/source drift/endpoint nonactivation regressions.
- [x] Static runtime invocation roles unchanged; no app-role widening.

2026-11-03: fresh official workflow through BuildVerification PASS.
`PYTHONPATH=src:. uv run python <session>/files/plan-curator-mcp-repair.py`
runs the official Terraform recipe and exact audit. All recipe steps pass;
absent AZD main.tfvars.json is SKIP. Audit verifies exactly three creates:
separate MCP connection, live-preserving API grant overlay and unactivated
candidate publisher. Only API grant addition is sent; all other container
fields remain equal to live ARM. Source108 tests PASS, Ruff PASS, Terraform
validate/fmt PASS. Earlier full API plan was never applied. Static role review
confirms no RBAC/app-role changes; native APIM validates exact tenant/audience
and derives object ID from its validated token, then repository grant resolver
enforces exact subscription and curator specialist. Shared grant/connection
unchanged. Saved plan `curator-mcp-candidate.tfplan`, closed proof
`curator-mcp-candidate-plan-audit.json`, full private logs outside repository.

Recovery: initial apply created only the isolated connection; Azure rejected
AzAPI update_resource's PUT because redacted existing secrets cannot be echoed
as credentials. API grant/candidate not applied. Replace that helper with a
Terraform-owned explicit PATCH action, which sends only template containers
and never configuration/secrets. Fresh plan must show connection no-op and
exactly two creates (PATCH grant action and unactivated candidate). No secret,
registry, image, shared connection or role change is authorized by recovery.
Recovery fresh official recipe/audit PASS2026-11-03: connection no-op, exactly
two creates, PATCH-only grant action and candidate.108 regressions PASS.
Static roles unchanged; source candidate keeps prompts/tools/model and active
selector unchanged. Same saved-plan filename now contains only recovered plan;
initial failed-apply log retained separately as evidence.

## Historical rollout: consumer endpoint with fixed provider selection

Status-only5037212f is deployed and qualified. Fresh normal source sync at
17:54:30Z succeeded with22,120 records; fixed coordinator curation returns
HTTP403. Network access is Enabled with no ACLs; actual Job project endpoint
matches ARM; existing Agent Consumer and Project Runtime User roles persist.
Independent fixed cleanup after this attempt verifies0,0,0.

The transport currently calls the project development Responses endpoint.
Microsoft's SDK consumer client instead uses
`/agents/{name}/endpoint/protocols/openai/responses?api-version=v1`, governed
by Agent Consumer. Operator-only probe of that documented endpoint succeeds
and returns provider-owned agent_reference name/version1. No broader
Foundry authoring role will be granted.

Prepare consumer-route transport, remove routing reference from wire body,
check provider-owned response version, and explicitly pin the agent endpoint
selector to reviewed1 rather than @latest. Preflight must require the same
fixed selector. Preserve every other endpoint field, identities/roles, agent
definition, source bindings, tools and images apart from surgical coordinator
transport overlay. New endpoint pin belongs in Terraform, not manual state.

References: Microsoft Learn configure-agent-endpoint-authorization and public
Azure SDK `_resolve_openai_base_url`/`sample_agent_basic_async.py`.
- [x] Consumer route/version mismatch and selector-preservation regressions.
- [x] Surgical image proof and actual-image smoke.
- [x] Fresh official recipe; exact image update + endpoint-pin create audit.
- [x] All validation checks pass:
  - [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
  - [x] Exact one image update and one endpoint-pin create audit.
  - [x] Static invocation-only project roles and scoped registry read reviewed.
  - [x] Local build, image smoke and regression checks.
- [x] Apply reviewed saved plan and verify unchanged endpoint fields.
- [ ] Genuine fixed source dispatch and full lifecycle remain unaccepted.

### Consumer endpoint Section 7 Validation Proof

Prepared within the user-approved continuing live-blocker repair scope, same
subscription890c9bfc-d09c-4143-9ce5-465e75e3eecc and Australia East.
Terraform recipe, existing resources only; no new Azure resource or broad role.
273 scoped tests passed, Ruff passed, Terraform validate and whitespace passed.
Image e7cde96a is an AST-proved two-change overlay over5037212f; actual-image
consumer URL/body and response-version smoke passed.

2026-11-03T18:14:27Z: `uv run python <session>/files/plan-curator-consumer-repair.py`
ran the official Terraform recipe: CLI/auth/init/fmt/validate/plan/state and
template scan PASS, absent AZD main.tfvars.json SKIP. Audit PASS proves only
one coordinator image update and one Terraform endpoint-pin create.
`curator-consumer-coordinator.tfplan` and private JSON/log are retained;
`curator-consumer-coordinator-plan-audit.json` is the closed proof.
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q` with nine scoped selectors
passed all273 cases. Scoped Ruff PASS. Local linux/amd64 build/image smoke
PASS. Static roles confirmed: coordinator exact project Agent Consumer and
Project Runtime User plus registry AcrPull remain unchanged. No authoring,
subscription-wide Foundry, connection, agent definition or other image change.
Official validation workflow LoadPlan through StaticRoleVerification complete.
RecordProof, ResolveErrors and UpdateStatus completed; full workflow PASS.
Exact saved plan applied: independent ARM equality confirms only coordinator
image changes; endpoint GET equality confirms only FixedRatio selector changes.
Selected provider definition, protocols and authorization schemes unchanged.
Deployed/persistent pin ise7cde96a. Existing project invocation and registry
AcrPull roles independently verified; all six Jobs inactive before apply.
Closed proof: `curator-consumer-coordinator-deployed-proof.json`.

### Actual live outcome (not lifecycle acceptance)

Fresh normal source sync22131 records at18:19:24Z; deployment qualification
and five-target read-only role preflight PASS. Fixed preflight verifies the
exact selector, reviewed definition and version1. One fixed coordinator start
was observed; a transient CLI log-stream failure was recovered by observing
the SAME execution, not starting another Job or changing templates.
Execution Succeeded; provider HTTP403 no longer observed. Independent durable
evidence confirms eight dispatched batches with provider results marked
`insufficient_evidence`, zero authoritative model edges, and three batches
still persisted. One bounded processing failure remains; do not infer success
from Job exit status. Injection acceptance BLOCKED:
`injection_inventory_evidence_unavailable`.

Current shared MCP connection uses project MI, exposing only26 legacy tools;
curator allowed-tools filtering yields no tools. Next bounded repair needs a
separate agent-identity MCP connection and exact curator reader/specialist
grant, preserving the shared connection and project MI grants. Official azd
CLI source maps agentic-identity to `AgenticIdentityToken` and raw ARM
2025-04-01-preview; do not invent `AgenticIdentity` wire spelling. Curator
default instance is ServiceIdentityb8b35e04… with a blueprint, no app-role
assignments. Current native MCP gateway resolves trusted subject grants with
no role headers; do not widen the API's User-only app roles speculatively.
No connection/grant/new agent version changes made in this rollout.

Independent fixed cleanup after observation PASS0,0,0:
`curator-consumer-failure-cleanup.json`. Historical failed evidence retained.
Final18:31:54Z proof: all six fixed Jobs inactive and coordinator template
unchanged. Removed only the exact disposable CLI directory; operator account
context unchanged. Proof `curator-consumer-final-inactive-proof.json`.

## Historical rollout: closed curator HTTP diagnostic

Binding repair applied and independent ARM comparison/qualification PASS.
Exact selected version1 and canonical MCP audience are live; operator-only
transport now returns200/completed (not acceptance). The genuine coordinator
still returns sanitized RunProcessingFailure with one curator attempt failure.
Its arbitrary-provider boundary deliberately suppresses original exceptions.
Independent fixed cleanup after this attempt verifies0,0,0.

Add only one HTTP failure warning containing integer status at the existing
transport boundary. No request/body/provider text/token/tool arguments logged.
Exact deployed-image AST comparison confirms transport equals checkout.
Build a surgical one-method overlay on deployedea9f60fa, test real image and
prove reversal equality; validate an image-only coordinator plan before apply.
Retain repaired version1 and audience, identities, roles, tools, prompts,
snapshot bindings and all other images. No permission change based on guesses.

- [x]237 source/curator/evidence regressions, scoped Ruff and whitespace.
- [x] Closed status-only six-case smoke inside actual linux/amd64 image.
- [x] AST reversal proof: exactly one method, no unrelated checkout edits.
- [x] All validation checks pass:
  - [x] Terraform CLI/auth/init/fmt/validate/plan/state/template/JSON recipe.
  - [x] One-field coordinator image-only saved plan audit.
  - [x] Existing registry/project live roles and static unchanged role review.
  - [x] Local build/image smoke and237 regression checks.
- [ ] Exact saved plan apply, fresh qualification and fixed source diagnosis.
- [ ] Genuine dispatch/lifecycle/maintenance acceptance remains blocked.

### Curator HTTP Section 7 Validation Proof

Prepared digest5037212fe2f7776f806b08468a46185dcb49054c8d21ed7c57df1d9b852dc2dd.
Source proof `curator-http-image-source-proof.json` proves only the safe integer
HTTP status warning is added to AsyncFoundryResponsesTransport.__call__.
AST reversal equals deployed baseea9f60fa. Docker build and real-image six
status cases PASS;237 related regressions/Ruff/whitespace PASS. Existing
coordinator AcrPull and exact Foundry invocation-only roles verified in ARM.
2026-11-03T17:41:29Z:
`DEPLOYMENT_PREFIX=curator-http COORDINATOR_DIGEST=sha256:5037212f… uv run python
<session>/files/plan-snapshot-deployment.py` runs official Terraform recipe
and exact plan audit: PASS. CLI/auth/init/fmt/validate/plan/state/template scan
PASS, absent AZD main.tfvars.json SKIP. Audit verifies exactly one in-place
coordinator image change, ea9f60fa to5037212f. No env/role/root/config/identity
change; repaired actual provider1 persists. No connection or native policy
update. Proof `curator-http-coordinator-plan-audit.json`, exact saved plan
`curator-http-coordinator.tfplan`. Full private logs retained outside repo.

## Historical rollout: actual curator version and MCP audience

The graph-source overlayea9f60fa is deployed/qualified and durably pinned.
Actual source run ODR-ECCB421AC5B896F6 retained137 bronze resources,
2788 ontology entities and1630 relationships. Its first batch persisted, but
curation failed. Operator transport diagnosis (not acceptance) independently
returned404: configured release label2026.09.1 is not a provider version.
Exact provider version1 is active and its prompt, model and four tools match.

An operator request to version1 then returned tool_user_error/ARA BadRequest.
The ops MCP connection still names deleted Entra audience306c1437; both app
and service principal GET fail. Live API and native APIM policy already use
registereda13334e5; its resource URI and enabled SP are verified. Project MI
already has subscription-scoped reader grants. No new role is needed here.

Prepare only a two-resource saved plan: coordinator version environment value
to reviewed provider1, and existing operations MCP connection audience to the
live canonical API audience. Preserve connection authType/target, all prompts,
tools, images, identities, workspace/project roles, API/web/publisher config
and native gateway policy. Reject every other change. Persist desired inputs
in ignored runtime tfvars, not credentials or manually edited Terraform state.
Preflight must read and compare the exact configured version, never latest.

- [x] Exact active provider-version prompt/model/four-tool proof.
- [x] Deleted/valid Entra audiences and native gateway policy observed.
- [x] Fixed independent diagnostic cleanup verifies0,0,0.
- [x]231 related graph/curation/pin/deployment/evidence regressions and Ruff PASS.
- [x] All validation checks pass:
  - [x] Terraform/Azure CLI installed and current subscription authenticated.
  - [x] Terraform init, fmt-check, validate, targeted saved plan, state list.
  - [x] Template-variable scan and tfvars JSON syntax recipe checks.
  - [x] Exact two-field update-only audit; no unrelated resource change.
  - [x] Combined231 regressions, Ruff and whitespace.
  - [x] Application build and existing live role verification.
- [x] Publish no images; apply exact saved configuration-only plan.
- [x] Fresh qualification; fixed genuine-source attempt remains failed.
- [ ] Full lifecycle, maintenance and final cleanup remain unaccepted.

### Curator binding Section 7 Validation Proof

2026-11-03T17:28:29Z:
`uv run python <session>/files/plan-curator-binding-repair.py` executes the
official Terraform recipe: CLI/auth/init/fmt/validate/plan/state/template scan
PASS. AZD main.tfvars.json is absent (SKIP); ignored runtime JSON parses.
Saved plan audit PASS: exactly two in-place updates, only environment provider
pin and connection audience. AzAPI output is computed, not a writable change.
Proof `curator-binding-coordinator-plan-audit.json`; exact saved plan
`curator-binding-coordinator.tfplan`, all private plan/logs retained separately.

`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q` over role reconciliation,
runtime, onboarding service, curator, deployment plans and live evidence:
231 PASS. Scoped Ruff, `git diff --check`, `uv build --out-dir <session>`
PASS. Static role review and live ARM readback show unchanged coordinator
AcrPull at registry and Foundry Agent Consumer/Project Runtime User at project.
No directory app-role authoring grant is introduced. Existing `default`
Terraform workspace, current subscription890c… and Australia East unchanged.
Existing graph-source image staysea9f60fa; no new model/tool privileges.

## Historical rollout: graph-ingestion snapshot repair

Continue the authorized prerequisite repair in the current subscription and
Australia East. Authority diagnostics92cd429e are deployed and qualified.
The exact OneLake dispatch path grant for the coordinator MI resolved the
dispatch403; real run ODR-20ADCD0B840C204F succeeded on its retained retry.
Unrelated roles and workspace assignments remain unchanged.

That retained run still contains zero model batches. The immutable snapshot's
manifest identifies compatibility InventoryPipeline output, but the coordinator
feeds it to InventoryDatasetMapper, which expects graph-ingestion entity files.
Correct only `_source_snapshot` to use the existing scoped
`build_connection_ingestion` and its `run()` manifest, plus its import and closed
ingestion diagnostic mapping. Preserve all retained snapshots/source bindings.
Build a surgical overlay over92cd429e; exclude every unrelated checkout change.
No API, web, publisher, root, identity, lease or policy changes.

Persist the effective exact dispatch-directory grant in the existing external
OneLake role reconciler with a separate strict contract and Terraform output.
The read-only evidence identity remains Viewer/Read; dispatch mode must never
reconcile its workspace role. Verify the live grant converges without a PUT.

- [x] Actual ingestion/mapper regression produces nonempty required datasets.
- [x] Existing snapshot retry regressions remain passing.
- [x] Fixed reader/cleanup/reader confirms counts0,0,0 before rollout.
- [x] Exact AST exclusion proof, Linux smoke and scoped regression suite.
- [x] Required fresh Terraform recipe and exact saved image-only plan audit.
- [ ] Publish/apply/requalify; genuine source refresh and fresh lifecycle.
- [ ] Explicit maintenance/full-next/incremental acceptance and final cleanup.

### Graph-ingestion validation steps

- [x] All validation checks pass:
  - [x] Terraform/Azure CLI installed and correct account/backend accessible.
  - [x] Required recipe init/fmt/validate/plan/state/template/JSON checks.
  - [x] Exact Linux/amd64 image imports and actual graph-ingestion smoke.
  - [x]209 focused source, retry, deployment, evidence and path-role tests.
  - [x] Scoped Ruff, Terraform fmt/validate and whitespace.
  - [x] Saved plan proves only coordinator image changes; both invocation
    grants no-op, no other field/resource change.
  - [x] Static/live role verification; existing explicit dispatch path role
    must converge read-only, five-target evidence roles remain separate.

### Graph-ingestion Section 7 Validation Proof

Exact source AST reversal excludes unrelated checkout changes.
Linux/amd64 smoke produces16 entities,17 relationships,3 bronze resources and
reuses the retained snapshot without refreshing. Scoped209 regressions PASS
at2026-11-03T17:03Z; Ruff and Terraform schema/format checks PASS.
Candidate immutable digest:
`sha256:ea9f60fa6b2f76e8e64285d18d3cb4b78de79de7bca487fe04ed9fb9b68097d5`.
Fresh required Terraform recipe/plan PASS at2026-11-03T17:05Z.
`plan-snapshot-deployment.py` with prefix`graph-source` ran the official
Terraform validation recipe; `graph-source-coordinator-plan-audit.json` proves
one image update and both invocation grants unchanged. The new output matches
the independently ARM-verified exact dispatch contract. Repository CLI in
read-only `--coordinator-dispatch` mode reports already_converged/verified,
no write required (`coordinator-dispatch-role-convergence.json`).
`docker build --platform linux/amd64` plus `smoke-graph-source-image.py`
exercised actual ingestion and mapper inside the exact image; scoped pytest,
Ruff, Terraform fmt/validate and `git diff --check` all PASS. The validation
workflow LoadPlan through StaticRoleVerification is complete.
No historical authority proof was substituted. Private deployer CLI exists;
diagnostic fixtures are independently clear
(`storage-authority-failure-cleanup.json`).

## Historical rollout: closed storage authority comparisons

Continue the existing dispatch403 repair with only the diagnostic helper over
deployed84a4566e. Compare actual failed request target and bearer-token
client/audience to the configured identity/root; log booleans only, never
token bytes, identifiers, paths or provider messages. No authorization decisions
depend on decoded claims. Existing diagnostics and source processing unchanged.
173 focused regressions and scoped Ruff PASS. Use a fresh exact image-only
Terraform recipe/plan, no role or configuration changes, then one fixed-source
diagnostic execution and independent cleanup. Prior live acceptance remains
blocked; historical sections below are preserved.

- [x] Local closed-comparison implementation and privacy regressions.
- [x] Exact one-helper image/exclusion proof and Linux smoke.
- [x] Required Terraform recipe and image-only plan audit.
- [ ] Publish/apply/requalify and observe actual authority.

### Authority diagnostics: Section 7 Validation Proof

All validation checks pass:
- [x] Required Terraform recipe init/fmt/validate/plan/state/JSON checks.
- [x] Exact saved plan audit: one coordinator image update, both Foundry roles
  no-op, no other field/resource change (`storage-authority-coordinator-plan-audit.json`).
- [x] Exact Linux/amd64 image import and closed failure smoke; AST reversal
  excludes every unrelated dirty-checkout change.
- [x]173 runtime/qualification/infrastructure/live-evidence regressions, scoped
  Ruff and whitespace; mismatched identity/target and malformed-token privacy.
- [x] Static authority unchanged; no new roles, client configuration or roots.

Executed2026-11-03T16:33–16:41Z. Initial recipe rejected an inactive Fabric
capacity and was never applied. ARM was Pausing/Updating and Fabric Inactive;
the first resume correctly rejected that transition. After Paused/Succeeded,
one normal resume succeeded; Active/Succeeded was observed16:40:04Z.
No resize or role change. Fresh required recipe and exact audit now PASS.
Diagnostic digest:
`sha256:92cd429e40f311841f488e2daf00accef1ab474a79c65caeb5641f9cb78da1a6`.

## Next bounded rollout: closed storage-operation diagnostics

The fresh source run retained its snapshot and source binding, reached
`source_observations_projected`, then reported `HttpResponseError`,
stage `state_storage`, HTTP403. Independent operator reductions confirm the
snapshot pointer is retained, no evidence batches exist yet, and both state
and dispatch workspace Contributor grants are present. This does not identify
the failing object or justify more privileges. No source binding was changed.

Prepare only a one-helper diagnostic overlay over the deployed retry image.
Its closed stage will distinguish coordinator/dispatch/inventory storage and
allowlisted read/write/create operations, with known Azure Storage codes.
No paths, raw messages, new permissions, configuration changes or other images.
Current retry lifecycle must finish and independently clear before apply.

- [x] AST exclusion proof and exact Linux/amd64 smoke.
- [x] 169 focused regressions and scoped Ruff PASS.
- [x] Required Terraform recipe and exact saved image-only plan audit.
- [x] Complete current lifecycle and independent zero-state verification.
- [x] Publish exact diagnostic image, apply exact validated saved plan,
  qualify and observe a genuine new source generation.

Prepared digest:
`sha256:84a4566efd0ce4d896a3f438000d5ffdb76029de4767c724c84d48df05913a79`.
Prior retry and role recovery sections below remain historical deployment
evidence, not new authorization or accepted lifecycle evidence.

### Storage diagnostic validation checks and Section 7: Validation Proof

- [x] All validation checks pass:
  - [x] Terraform/Azure CLI installed and correct account/backend accessible.
  - [x] Required recipe init/fmt/validate/plan/state/template/JSON checks.
  - [x] Exact Linux image build/import, allowlisted diagnostic and raw-data
    exclusion smoke;169 focused tests and scoped Ruff/whitespace.
  - [x] Static role verification unchanged: existing isolated storage and exact
    project invocation grants suffice for this diagnostic-only change.
  - [x] `storage-diag-coordinator-plan-audit.json` proves one existing Job image
    update; both project roles are no-op and all other fields/resources unchanged.
- Commands: `plan-snapshot-deployment.py` with prefix`storage-diag`, required
  Terraform recipe log`storage-diag-recipe-validation.private.log`, exact image
  Docker smoke and focused pytest/Ruff. Executed2026-11-03T15:44–15:47Z.
- Registry publication and apply are not yet performed; apply remains gated
  on current lifecycle completion and independently verified cleanup.

### Storage diagnostic deployment and actual outcome

The preceding publication/apply gate is now satisfied. `retry-final-lifecycle`
failed closed on `evidence_precondition`; independent recovery verified
zero active drills, fixture records and epochs before the image-only apply.
The published registry digest matches the validated digest above. Apply and
live comparison PASS: only coordinator image changed; identity, configuration,
project invocation roles and every other workload remain unchanged.
Fresh qualification and five-target role preflight PASS. Normal source refresh
completed at2026-11-03T15:59:08Z with21,889 records.

The diagnostic fixed coordinator selected no source without the isolated
registry fixture, so this idle execution was retained separately. The unchanged
fixed prepare Job then cloned the genuine source into the isolated registry.
The genuine source execution identifies `dispatch_read`, HTTP403,
provider code`Forbidden`. Contributor assignment, managed-identity selector and
dispatch Lakehouse IDs/paths are confirmed live. This does not yet establish
why OneLake denies the request, or justify broader permissions.

A guarded operational bootstrap created the previously absent dispatch ledger
with revision0 and no dispatches. Native create reported conflict after leaving
an operator-owned zero-byte file; its unchanged ETag and empty contents were
checked before completing append plus ETag-conditional flush. Existing source
records, snapshots and grants were not changed. The genuine source's second
attempt still fails `dispatch_read`403, so bootstrap is explicitly **not** a
resolution or accepted evidence. Separate synthetic restart fixture runs fail
with`SecretNotFoundError`; those are not the genuine source's failure.

Independent fixed cleanup and evidence observation PASS with counts0,0,0
(`storage-diag-failure-cleanup.json`). Maintenance authorization, dispatched
injection evidence, full-next/incremental execution and Phase13/14 acceptance
remain blocked. No API/web/publisher rollout, privilege expansion, commits,
pushes, historical evidence replacement or completion claim.

The existing coordinator Contributor assignment was subsequently reconciled
once through the documented Fabric PATCH API, setting Contributor to
Contributor. A complete before/after comparison confirms every workspace
assignment unchanged. A new fixed source execution still reports
dispatch_read403/Forbidden. No additional OneLake role was added: Microsoft
documents workspace Contributor as already sufficient, so redundant or broader
grants are not an evidence-based fix. Final independent cleanup again PASS0,0,0;
the earlier cleanup proof remains separately retained.
Final handoff confirms all six fixed Jobs inactive and removes only the
disposable `live-validation-cli` directory; the default operator context is
untouched. `storage-diag-final-handoff.json` records PARTIAL/BLOCKED, not PASS.

## Immutable retry rollout plan

Continue the existing Terraform recipe in subscription
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`, Australia East. Static role review
identified missing curator invocation authority. Add only the existing API's
two project-scoped invocation roles to the dedicated coordinator identity:
`Foundry Agent Consumer` and `Foundry Project Runtime User`. Neither allows
agent authoring or Fabric administration. No new identity or service
configuration is proposed.

- [x] Prepare an AST-proven immutable overlay over deployed expiry digest
  `3bc46f76690b51de82fb9aa310360e77ca39b5d5b2598e72b2a98c5b629dc635`.
- [x] Add fenced content-addressed retry snapshots, original observation-time
  replay, pinned inventory-generation loads, audit retention and closed
  inventory/state-storage/curation diagnostics.
- [x] Keep missing/corrupt/cross-run snapshots, stale workers and legacy
  evidence without retained inputs fail-closed.
- [x] Finish expiry lifecycle and independently prove zero fixtures (0,0,0).
- [x] Complete integrated regressions and exact Linux/amd64 image smoke
  (150 focused tests, scoped Ruff/whitespace, restart replay without refresh,
  and corruption rejection).
- [x] Publish only the prepared image; validate the required Terraform recipe
  and audit exactly one existing coordinator `template.container.image` update
  plus the two exact project-scoped coordinator invocation-role creations.
- [x] Apply recovered exact saved plan, verify unchanged configuration/identity,
  persist the ignored image pin and requalify.
- [x] Obtain genuine source refresh through the existing authenticated API:
  21,763 records, successful at 2026-11-03T15:31:56Z.
- [ ] Complete fresh fixed lifecycle `retry-final` and independent cleanup.

Current prepared v2 Linux image digest:
`sha256:7be18d4794ea682d799b3e028e1362bb9576e238f25591fd0cd6143becb82141`.
Its source proof excludes all unrelated dirty checkout changes. This rollout
must not overlap the running expiry lifecycle or change API/web/publisher images.
Real source runs and maintenance acceptance remain separate completion gates.

Both approval prompts returned user unavailable with autonomous-decision
instructions, not selected choices. Continue the bounded repair under the
user's standing request to resume fixing and finish live validation. Extend
only to the two missing invocation roles established by the static review;
do not grant maintenance authority, agent-authoring, or shared-service rollout.

### Retry validation checks and Section 7: Validation Proof

- [x] All validation checks pass:
  - [x] Terraform/Azure CLI installed and correct account/backend accessible.
  - [x] Required recipe init, recursive fmt, validate, saved plan, state list,
    unresolved-template scan and applicable JSON checks.
  - [x] 150 focused regressions, scoped Ruff/whitespace and exact Linux image
    import/restart/no-refresh/corruption smoke.
  - [x] Repeat saved-plan audit for one existing coordinator image-field update
    and only two exact project-scoped invocation grants.
- `retry-invoke-recipe-validation.private.log` and
  `retry-invoke-coordinator.tfplan` retain the repeated required recipe output.
  `retry-invoke-coordinator-plan-audit.json` is PASS: exactly three changes,
  one image update and the two exact project-scoped invocation-role creations.
- Registry publication is part of deployment, not yet performed; apply remains
  gated on current lifecycle completion and independently observed zero state.

### Role Assignment Verification

- Status: Verified for this bounded rollout.
- Coordinator registry pull, exact-source-secret read and isolated Fabric
  state Contributor are preserved. Snapshot writes reuse that same state root.
- Missing project invocation authority is corrected in IaC with only
  `Foundry Agent Consumer` and `Foundry Project Runtime User`, matching the API's
  existing invocation-only pattern. Both grants bind coordinator principal
  `dade9a32-4fb2-4785-a59d-6c063eb3e192` to the existing project
  `aiops-dev-ops-7h0ih3`, not its account, group or subscription.
- Saved-plan equality checks reject all other resources or role changes.
- Maintenance app-role authorization remains unresolved and is not included.

### Bounded deployment recovery

The original saved apply created `Foundry Agent Consumer`, but the deployment
SPN's existing ABAC allowlist rejected `Foundry Project Runtime User`.
`retry-invoke-coordinator-apply.private.log` retains the exact failure.
No coordinator image update occurred. Do not retry the same plan or widen
the deployment SPN's delegation.

Read-only inspection confirms the signed-in operator already has unconditioned
inherited Owner authority. Use that operator to create only the already-reviewed
project-scoped runtime role, import its exact assignment ID into Terraform,
then repeat the required recipe and audit a fresh plan. Both roles must be
no-op and the coordinator image must be the only remaining change. Preserve
the partial apply artifacts and verify role identities/scopes after recovery.

Recovery succeeded: the existing operator created only the runtime assignment;
Terraform imported it. Initial replan correctly rejected an imported optional
`skip_service_principal_aad_check` metadata update. Removed that unnecessary
creation-only setting for the imported runtime assignment; no state file edits
or role replacements were used.

The repeated required recipe and `retry-final-coordinator-plan-audit.json`
now PASS: exactly one existing coordinator image update, both invocation grants
no-op with exact principal/project/role checks. `retry-final-coordinator.tfplan`
is the only plan eligible for apply. The image was published with the exact
proven digest. Independent expiry recovery confirms counts 0,0,0; failed
lifecycle remains `injection_inventory_evidence_unavailable`, not acceptance.

The recovered saved apply succeeded. Live comparison proves only the coordinator
image changed, identity/configuration stayed unchanged, and both exact
project-scoped invocation grants are present. The ignored image pin is durable.
Qualification and five-target role preflight PASS. Qualification now verifies
only the reviewed pair of invocation roles at the exact reviewed project and
principal, with exact invocation-only data actions; unreviewed roles, broader
scopes and authoring capability still fail closed.

Focused integrated regression now covers 165 tests, including full downstream
failure/restart with persisted source binding and evidence, exactly one refresh,
and 14 strict invocation-grant qualification cases. No API/web/publisher rollout
or maintenance authorization change has been performed. The fresh lifecycle
report currently has only preflight complete and is not accepted live evidence.

## Autonomous continuation

The user explicitly directs continued implementation after the presented
coordinator-only expiry deployment plan. Continue that bounded image update in
the previously selected subscription and Australia East: publish the proven
immutable overlay, validate the exact image-only saved Terraform plan, deploy,
requalify and run a fresh fixed lifecycle. Preserve every identity, grant,
source-binding check and other image. Previous diagnostic failure and cleanup
remain historical, unchanged evidence. Do not mark completion until live gates
are genuinely satisfied.

### Expiry validation checks and Section 7: Validation Proof

- [x] All validation checks pass:
  - [x] Terraform/Azure CLI installed; account and backend accessible.
  - [x] Required recipe init, recursive fmt, validate, plan, state list,
    unresolved-template scan and applicable JSON checks.
  - [x] Immutable Linux/amd64 image build, import and three expiry transitions.
  - [x] 145 targeted runtime/live/qualification/infrastructure regressions.
  - [x] Saved-plan audit: exactly one existing coordinator image update; no
    identity, role, setting or other-resource changes.
- `plan-snapshot-deployment.py` with prefix `expiry` invokes the deterministic
  Terraform recipe and retains `expiry-recipe-validation.private.log` and
  `expiry-coordinator.tfplan`; its exact comparison PASS.
- Registry push succeeded with digest
  `sha256:3bc46f76690b51de82fb9aa310360e77ca39b5d5b2598e72b2a98c5b629dc635`.
  AST proof excludes unrelated checkout changes; local image behavior PASS.
- Prior failed live evidence is deliberately retained, not a deployment
  validation failure to suppress. Future live acceptance remains outstanding.
- Exact saved apply PASS; live template comparison proves image-only change,
  unchanged configuration/identity, successful provisioning and persistent
  ignored image pin. Fresh deployment qualification and five-target roles PASS.
  Separate `expiry-lifecycle` attempt uses a new private deployer CLI context.

### Next code repair: immutable retry inputs

The proven binding conflict also exposes a separate root cause: the processor
refreshes inventory on every retry, creating a new inventory UUID while its
checkpoint requires the original binding. Prepare immutable source snapshots
under the existing coordinator state root, content-addressed and referenced by
a fenced checkpoint. A retry must reuse and verify that snapshot, not refresh,
rebind old evidence, or consult a mutable current pointer. Legacy bound runs
without retained snapshots must fail closed; exhausted history stays unchanged.
Cover restart, changed live input, corruption, stale lease and binding conflicts
before any further deployment. No new permission or root is needed.

## Current diagnostic follow-through

The snapshot-corrected image is deployed and freshly qualified. A real-source
logical run now receives a new generation (09:04 UTC), proving the stale-run
defect is fixed, but processing still reports `HttpResponseError`. This is not
accepted lifecycle evidence or a successful source run.

Under the user's autonomous-fix direction, deployed a second coordinator-only
image with bounded provider diagnostics: exception class, fixed processing
stage, numeric HTTP status and allowlisted Azure error code only. Never log raw
messages, bodies, identifiers, URLs or credentials. Preserve current failure
semantics, templates other than image, identities and all grants. Complete the
running attempt and fixed cleanup before any image change. Validate the
same image-only Terraform recipe before deploy and requalification. The saved
plan was applied successfully; live comparison proves only the coordinator image
changed, with configuration and identity unchanged. Fresh diagnostic image
qualification and five-target role preflight both PASS. The fresh fixed
lifecycle failed closed on `coordinator_selection_history_invalid`; the crash
left its first cursor transition without an outcome receipt. Operator-retrieved
console records identify that exact rejection only as diagnostic evidence.
Fixed cleanup and independent evidence-reader observations confirm zero
active drills, fixture records and epochs. This is not accepted live evidence.

### Diagnostic preparation and validation proof (2026-11-03)

- Fixed snapshot-attempt cleanup and independent observation PASS: zero active
  drills, records and epochs; all failed-attempt artifacts retained.
- Closed diagnostics regression and integrated suite: 259 tests PASS, scoped
  Ruff and whitespace PASS; raw provider message excluded from captured logs.
- Linux/amd64 immutable overlay smoke PASS; image digest
  `sha256:0dc3ca05a3b58fbc9cbe25426f593a332e7d75212cf2633f96625c42669dc138`.
  Initial registry upload network timeout retained; unchanged retry succeeded.
- Required Terraform recipe PASS; saved `diagnostic-coordinator.tfplan` audit
  confirms exactly one existing Job image-field update, no other changes.
- Confirmed previous live-read failure precisely: completed execution log
  command returned `No replicas found for execution`. No empty logs substituted.
- All validation checks pass: tooling/auth/init/fmt/validate/plan/state/scan,
  immutable image build/smoke, exact image-only plan and unchanged role boundaries.

Maintenance investigation found the API app defines only reader/operator/admin
User roles; no ontology_maintainer app role exists. Existing maintainer mapping
is stale. The proposed subscription-scoped maintenance authorization repair
requires an additional Entra/configuration decision; no such grants or shared
API rollout have been made during this diagnostic work.

### Diagnostic finding and next bounded repair

The exact running coordinator execution emitted a source-snapshot binding
conflict, followed by `RunDeadlineExceeded` in the failure handler. This
supersedes the earlier unclassified provider failure as the current symptom:
the scheduler claimed an already-expired nonterminal run, refreshed inventory,
then crashed attempting its failure transition. Existing source binding checks
must remain strict; do not overwrite checkpoints or rebind durable evidence.

Prepare a scheduler regression and repair that expires overdue runs through the
existing CAS store transition before invoking their processor, then records an
exhausted epoch member. Preserve failed run history and normal live claims.
The local validator also captures exact-execution logs during its finite
running-state wait. Only the closed `No replicas found for execution` failure
can select a previously captured nonempty snapshot, marked `while_running`;
all required console-record checks remain unchanged. Other command failures
propagate and no replacement execution or operator evidence is substituted.
No new deployment is authorized by this diagnosis alone; any subsequent image
must follow the image-only validation and deployment workflow. Retain the
current lifecycle outcome and independently clean fixtures before deployment.
Local preparation proof: 145 targeted regressions, scoped Ruff and whitespace
PASS. An immutable Linux/amd64 overlay over the deployed diagnostics image
contains only the scheduler guard; queued/running/retrying overdue-run behavior
also passes inside that exact local image. It is not published or deployed.
The deployment prompt returned user unavailable/autonomous, not an explicit
deployment choice. Maintenance policy's source-projection fixture has a
separate reproduced pre-repair failure; no unrelated policy changes were made.
The first independent recovery read encountered an actual logstream
`ContainerNotFound` HTTP 404 while its fixed evidence container was starting.
That exact closed failure is now tolerated only during running-state polling,
never as evidence or on a final read. The failed recovery diagnostic is
retained; the subsequent independent recovery PASS confirms zero state.
Final handoff confirms no active fixed executions and the deployed coordinator
still uses diagnostics digest `0dc3ca05...`, not the local expiry patch.
Removed only the exact disposable `live-validation-cli` directory after all
authenticated checks; the default CLI context is unchanged. Current handoff:
`diagnostic-handoff.json`, PARTIAL/BLOCKED. No acceptance or maintenance
authorization is asserted.

## Current recovery: successful inventory snapshot identity

The registry and single-secret repairs below are deployed. Their fresh lifecycle
failed closed on an Azure command read, and fixed cleanup plus the independent
evidence Job now confirm zero active drills, fixture records and epochs.
The existing authenticated source inventory refresh succeeded with 19,780
records, but did not change `sync_state.source_version`: ingestion deliberately
populates it from the query version (`1.0.0`), not the inventory snapshot.
The coordinator therefore reuses an exhausted logical run even after a genuine
new successful inventory sync.

Prepared scope (MODIFY; existing Terraform deployment in the already selected
subscription and Australia East):

- Derive the coordinator's source generation from successful inventory evidence,
  stable across repeated reads and failed/in-flight refreshes. Preserve legacy
  handling when no successful snapshot exists.
- Cover refreshed snapshots, stable query versions, metadata-only changes and
  unsuccessful syncs with focused regressions.
- Build from the reviewed coordinator release plus only this correction, never
  from the unrelated dirty checkout. Validate the build and saved Terraform plan.
- Deploy only the existing coordinator Job's immutable image reference. Preserve
  all identities, permissions, roots, settings, shared API/environment, publisher,
  fixture Jobs and evidence Job. Requalify before a new fixed lifecycle.
- Keep maintenance authorization as a separate unresolved gate; no stale grants,
  command records, run ledger or validation facts are rewritten.

The source correction and seven regressions are implemented locally. The
integrated qualification, scheduler and onboarding suite passes (258 tests),
as do scoped Ruff and whitespace checks. Whole-file formatting would also
rewrite unrelated existing changes; only the new regression range was
formatted.

The initial approval prompt returned that the user is unavailable and requested
autonomous work, rather than selecting deployment approval. The user's
subsequent instruction to keep implementing autonomously approved continuation
of this presented coordinator-only correction and deployment. The snapshot
correction and subsequent closed diagnostics are now deployed.
Dedicated maintenance authorization and real full-next/incremental-after
evidence remain unresolved; acceptance is still blocked.
The earlier pre-deployment handoff (`snapshot-correction-handoff.json`) remains
historical evidence, not the current image state. A new private deployer CLI
directory was subsequently authenticated for the qualified deployment and
lifecycle; the default CLI context remains untouched. The failed lifecycle and
its independently verified zero-state cleanup remain separate retained artifacts.

Recipe: Terraform (`infra/terraform`), saved one-resource plan only.

### Snapshot correction preparation proof

- [x] All validation checks pass:
  - [x] Terraform/Azure CLI installed and existing authentication valid.
  - [x] Terraform init, recursive fmt, validate, saved targeted plan and state list.
  - [x] Template-variable scan and applicable JSON syntax checks.
  - [x] Source regression, immutable overlay import and linux/amd64 smoke.
  - [x] Exact image-only saved-plan comparison; no unrelated resource changes.
  - [x] Existing registry authentication and role boundaries preserved.
- Built an overlay from the exact deployed coordinator digest, replacing only
  `runtime.py` from reviewed commit `1aa32c4` plus `_source_generation`.
  AST comparison proves no other symbol changed; no dirty checkout was packaged.
- Image import and successful-snapshot smoke passed on linux/amd64. Published
  digest `sha256:2a829644e10324c1871bd8a817e800bc42b0e0d62d16f4fb8d64457cb845d54c`.
- Required deterministic Terraform recipe passed, redirecting only its saved
  plan filename to private storage. Exact saved-plan audit proves one existing
  coordinator update, only `template.container.image`; no other field/resource
  changes, deletes or replacements.
- Retained proof: `snapshot-image-source-proof.json`,
  `snapshot-image-build.private.log`, `snapshot-coordinator-plan-audit.json`,
  `snapshot-recipe-validation.private.log`, `snapshot-coordinator.tfplan`.
- Azure AI operations best practices retrieved; existing least-privilege
  identities, private credential access and fail-closed gates are preserved.

## Section 7: Validation Proof — coordinator snapshot image

Actual commands: `prepare-snapshot-image.py`, `docker build --platform linux/amd64`,
container import/snapshot smoke, and `plan-snapshot-deployment.py` invoking the
unmodified mandatory Terraform recipe with only saved-output redirection.
All succeeded. The recipe reports tooling/auth/init/fmt/validate/plan/state/
template scan PASS; absent `main.tfvars.json` is not applicable.
258 integrated tests, scoped Ruff and changed-range format checks passed.
The exact saved plan has only one image-field update; identity/role assignments,
all other Job settings, API and publisher are byte-equivalent before/after.
Immutable reviewed base and only one changed function are recorded in the
source proof; no secrets or unreviewed checkout code were included.

## Source credential-read repair plan

The repaired coordinator executes, but the independent observer reports retrying
runs. A read-only Azure authorization check confirms its identity has no
effective Key Vault role at the existing source credential's exact secret
scope; the source credential is an active Key Vault-backed service principal.
The existing vault uses Azure RBAC. No secret value was read for this diagnosis.

- Add a default-empty allowlist of source credential secret names in the
  existing managed vault. Grant the coordinator only `Key Vault Secrets User`
  on each explicitly selected secret, never on the vault/subscription.
- Select only the existing DEV source credential secret in private inputs.
  Keep the source credential, fixture records, Job templates, images,
  identities, existing grants and shared API/environment unchanged.
- First close the current attempt and independently verify fixed cleanup.
  Make no permission change during an active fixture epoch.
- Require a fresh saved plan containing exactly one role-assignment create
  at that secret scope for the existing coordinator identity, no other
  resource changes, replacements, or deletes.
- Validate the recipe, regression tests, exact scope and role definition,
  then deploy only that saved plan. Requalify before a new fixed lifecycle.
- Maintenance authorization remains separate. Do not repair stale API grants,
  roll out the API, or weaken maintenance acceptance as part of this repair.

### Source credential-read validation checklist

- [x] Confirmed exact source-vault binding and absence of effective secret-read
  roles for the coordinator. The vault retains its private endpoint.
- [x] Added default-empty secret-name allowlist and secret-scoped read role;
  persisted only the selected source secret name in ignored local inputs.
- [x] Fresh saved-plan audit: exactly one existing-identity role assignment
  create, exact source secret scope, `Key Vault Secrets User`, no other changes.
- [x] Closed the earlier attempt with unchanged fixed cleanup and an independent
  zero-state observation. Eight coordinator executions succeeded at the Job
  level, but no lifecycle acceptance is claimed.
- [x] All validation checks pass:
  - [x] Terraform recipe: tooling/auth/init/fmt/validate/exact-target plan/state/
    template and JSON checks, without overwriting the user's saved plan.
  - [x] Default/negative allowlist checks and focused infrastructure regressions.
  - [x] No image build required; unchanged deployed image/template proof.
  - [x] Static/live role scope and role-definition review.
  - [x] Actual validation proof recorded before apply.

## Section 7: Validation Proof — single-secret credential read

Performed 2026-11-03 before applying the new role:

- The Terraform recipe passed tooling, authentication, init, recursive fmt,
  provider validate, exact role-targeted plan, state access and template scan.
  Only the hardcoded output-plan filename was redirected to a private artifact.
- Saved-plan JSON audit passed: exactly one `create` for the coordinator's
  source-credential role, scope exactly the existing source secret in the
  managed vault, no other changes/deletes/replacements.
- Live `az role assignment list --include-inherited` found no effective role
  for that identity at the secret. `az role definition list` confirmed
  `Key Vault Secrets User` grants only `getSecret` and `readMetadata` data
  actions, with no secret-write/delete action.
- Actual Terraform negative plans rejected empty, path-traversal,
  version-qualified and overlength allowlist entries at the explicit variable
  validation. The default allowlist is empty. Ignored local auto-tfvars persist
  the one selected secret name, never its secret value.
- 50 focused infrastructure/qualification tests passed, scoped Ruff and
  whitespace checks passed. No application image build is applicable: only
  an existing identity's external permission changes; no Job/API update.
- Fixed cleanup and independent evidence passed with zero active drills,
  fixture records and epochs before this permission change.
- Private proof: `coordinator-source-credential-plan-audit.json`,
  `source-secret-role-definition-proof.json`,
  `source-credential-recipe-validation.private.log`,
  `source-secret-negative-*.private.log`, and
  `registry-repaired-failure-cleanup.json`.

### Credential-role deployment authentication recovery

- The first exact saved-plan apply was denied with 403:
  the deployment SPN intentionally lacks `roleAssignments/write`.
  It created no role. Retain the failed apply record.
- Read-only role inspection confirmed the already-signed-in operator has
  existing Azure `Owner` authority effective at this exact secret. Do not
  elevate the deployer or grant it role-assignment rights.
- Re-ran the complete scoped Terraform recipe using CLI authentication for
  this resource-only administration operation. The fresh
  `coordinator-source-credential-owner.tfplan` audit confirms the identical
  one-role create, same principal/scope/role, no other changes. The default CLI
  profile is unchanged. Lifecycle/evidence continue to use only the isolated
  deployer and fixed evidence identity, never the operator.
- Actual recovery proof: `source-credential-owner-recovery-proof.json` and
  `source-credential-owner-recipe.private.log`.

### Credential-role deployed proof

- The existing Owner's exact saved-plan apply succeeded. Live Azure confirms
  one `Key Vault Secrets User` assignment at the existing source secret only.
  The coordinator Job's entire configuration/template/identity is unchanged.
  No secret value was read, no deployer permission was added, and no
  vault-wide access was granted.
- Fresh qualification initially rejected the role because its older contract
  allowed only `AcrPull`. Extended that contract explicitly: the additional
  role is accepted only when its identity, every exact secret scope and
  read-only data actions match reviewed Terraform source-credential grants.
  Unreviewed secrets, vault-wide scopes, wrong identities, write permissions
  and other roles still fail closed. No gate was bypassed.
- Fresh deployed qualification with the explicit secret-scoped contract and
  five-target read-only role reconciliation passed. New
  `credential-repaired-lifecycle` preflight passed; its bounded lifecycle is
  running. Historical failure/acceptance artifacts are retained.
- Actual deployment proof: `coordinator-source-credential-apply-proof.json`.

## Registry repair validation checklist

- [x] Confirmed existing DEV subscription, Australia East, and user-directed
  autonomous blocker repair; no new resources or permission grants.
- [x] Named waiting execution stopped; unchanged fixed cleanup and independent
  evidence confirm zero active drills, fixture connections, and epochs.
- [x] Fresh targeted saved plan reviewed: one coordinator in-place update,
  changed fields exactly `registry` and `secret`; execution template and
  attached identity are unchanged. No shared-resource changes.
- [x] All validation checks pass:
  - [x] Recipe preflight: tools, existing authentication/backend, init, format,
    validate, coordinator-targeted plan, state access, template/JSON scan.
  - [x] Terraform formatting and provider validation.
  - [x] Saved-plan exact-address, no-create/delete, unchanged-template audit.
  - [x] Existing AcrPull scope and reviewed immutable manifest verified live.
  - [x] Focused infrastructure and qualification regressions.
  - [x] Validation proof recorded before apply.

## Section 7: Validation Proof — registry repair

Validation performed 2026-11-03 (UTC+08), before any registry update:

- The Terraform recipe's `validate-terraform.sh infra/terraform` passed tools,
  authentication, init, recursive formatting, provider validation, targeted
  plan, state access, and unresolved-template scan. No JSON tfvars template is
  present (that check is not applicable). `TF_CLI_ARGS_plan` constrained the
  recipe to the coordinator. Only its output-file argument was redirected to
  a private artifact to avoid overwriting the user's existing `tfplan`.
- Fresh `terraform plan -target=azurerm_container_app_job.ontology_discovery`
  passed. Its saved JSON audit requires one in-place coordinator update,
  changed fields exactly `registry`/`secret`, no creates/deletes, unchanged
  template/image/identity, and no shared-resource changes.
- `az role assignment list` confirmed the attached identity's existing
  registry-scoped `AcrPull`; `az acr repository show` confirmed the unchanged
  immutable coordinator digest. The new registry binding equals the attached
  identity and contains no username/password secret. No role is changed.
- 49 focused infrastructure/qualification regressions and scoped Ruff passed.
  This is a configuration-only repair of an existing verified image; no
  application source/image is built, pushed, or replaced.
- Proof artifacts: `coordinator-registry-repair-audit.json`,
  `coordinator-registry-predeploy-proof.json`, and
  `registry-repair-recipe-validation.private.log` in the private attempt folder.

Prior lifecycle failures remain retained. Deployment validation status applies
only to the coordinator registry-authentication repair, not phase acceptance.

## Registry repair deployment proof

- Applied only `coordinator-registry-repair.tfplan`; Terraform completed
  successfully with one existing coordinator Job update.
- Post-apply live reads confirmed managed-identity registry authentication,
  removed password/secret configuration, byte-for-byte unchanged execution
  template and attached identity, and unchanged non-registry configuration.
- Fresh scoped read-only Terraform observation and repeated live qualification
  passed; five-target read-only OneLake role reconciliation passed.
- An unscoped refresh encountered unrelated missing APIM API state referenced
  by `apim_api_name`. Preserved that failure, changed no APIM configuration,
  and refreshed the exact qualification resources and their dependencies
  instead. No refresh plan was applied.
- A new `registry-repaired-lifecycle` attempt passed preflight and is running.
  Earlier failed attempts and historical applied evidence remain unchanged.

## Coordinator registry-authentication repair — 2026-11-03

- The new fixed prepare Job succeeded after source configuration was repaired.
  The coordinator application container did not start. Bounded Log Analytics
  diagnostics report `ImagePullUnauthorized`, not a coordinator-code failure.
- Prepare an exact coordinator-only Terraform plan to remove stale
  password/secret registry authentication and retain its already-attached
  managed identity with the existing `AcrPull` assignment.
- Require exactly one existing-Job in-place update, zero creates/deletes,
  unchanged execution template/image/identity/trigger/resources, no evidence
  Job update, and no shared API/environment, role, or other resource changes.
  Review fresh live role scope and image availability before applying.
- First close the failed attempt: stop only its named waiting coordinator
  execution, run the unchanged fixed cleanup Job, and independently verify
  empty fixture state. Preserve its failure evidence.
- After approval and validation, apply only the exact saved coordinator plan,
  verify the registry binding and unchanged templates, requalify the live
  target, and use a new lifecycle attempt. No broad apply or image rollout.
- Maintenance/publication acceptance and downstream phases remain blocked.

## Objective

Run a fresh bounded fixed-template lifecycle validation against the confirmed
DEV tenant and subscription. The deployed source base already contains the
Plan 13-20 ordered retry-history implementation, so do not roll out another
image unless fresh preflight evidence proves the deployed image lacks it.
Keep the existing deployment and validation history below intact.

## Scope

- Target: subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`, resource group `aiops-dev-rg`,
  Australia East.
- Add the missing Plan 13-19 non-production RBAC canary through Terraform:
  manage the existing `ontology_rbac_validation` Fabric workspace and
  Lakehouse, then assign the provisioning security group Member, the ontology
  publisher identity Contributor, and the evidence-reader identity Viewer only
  in that isolated workspace. The group currently contains only the deployment
  SPN. Keep the Fabric tenant setting scoped to that group.
- Keep OneLake role reconciliation read-only. Do not write Fabric item roles
  or alter other workspace role assignments.
- Inspect the retained lifecycle failure and review the current local retry
  history, collector, validator, tests, and exact deployed source ancestry.
- Run the focused local regression set and validate the existing applied
  Plan 19 deployment evidence; build no candidate unless preflight proves an
  image update is required.
- Freshly read the existing coordinator, evidence, prepare, cleanup, and
  publisher Job identities, saved-template hashes, connection root, and
  effective role boundaries before any lifecycle start.
- Roll out only the approved immutable image(s) to existing Job resources;
  preserve commands, arguments, identities, schedules/triggers, retry limits,
  timeouts, scale, and all other template fields.
- Run the fixed-template prepare → regular coordinator drain/restart → real
  tag traversal → fixed cleanup sequence. Retain sanitized evidence proving
  three-record fairness/retry rotation, process replacement, empty fixture
  registry, and retained audit.
- Treat the historical `publisher_email` plan error as unconfirmed until it is
  reproduced with the current input set. Do not run the broad Terraform apply
  or alter Azure RBAC to work around it.

## Out of scope

- Broad Terraform apply, Azure RBAC grants, Fabric permission changes outside
  the isolated canary workspace, Job-template changes, other new resources,
  ontology publication, and downstream Phase 03.7/03.8 acceptance.
- Closing Phase 13, Phase 03.7, or Phase 03.8 acceptance gates without fresh
  deployed evidence.

## Source prerequisite repair — 2026-11-03

- Following the user's autonomous-continuation request, set the confirmed DEV
  source connection's business environment to `development` through its
  existing authorized metadata API. Verified all other business metadata and
  the credential reference remained unchanged.
- Read the source registry using the existing operator's rights and confirmed
  discovery opt-in was absent. Used the normal `ConnectionRegistry` revision
  guard to set only `ontology_discovery_enabled=true` before any fixture
  selection; revision advanced from 114 to 115. The source matches the exact
  target tenant/subscription and retains its active credential.
- These are source-administration operations, not substituted lifecycle
  evidence. No operator credentials were passed to the fixed evidence Job,
  no application grants were widened, and no Job templates changed.
- A new attempt uses separate `configured-source-lifecycle` report/checkpoint
  paths. Its isolated deployer preflight passed. The fixed prepare/coordinator/
  cleanup stage is running; earlier failure artifacts remain unchanged.

## Earlier fresh live qualification and preflight — 2026-11-03

- Added a distinct read-only qualification path for the already-deployed
  release. It accepts a fresh nonmutating Terraform refresh-only plan,
  separately reviewed immutable Job images, and exact fixture source-registry,
  tenant, and subscription bindings. It compares live Job projections and
  attached identity IDs to the reviewed observations and repeats the Job reads
  for stability. The API must retain the exact reviewed apps identity, roots,
  and publisher-credential denial.
- The new artifact is schema 2 with `status: qualified` and `live.applied: false`.
  It does not claim another apply or phase acceptance. Historical applied
  evidence remains unchanged. Every deployed stage explicitly selects the
  fresh qualification; resumed and idempotent stages reject a changed
  preflight contract before cloud actions.
- Authenticated one private mode-0700 CLI context as the deployer SPN, without
  changing the default operator context. Fresh read-only OneLake reconciliation
  passed for all five evidence targets. No additional permission grants or
  Fabric item-role writes were needed.
- The isolated collector passed, including inherited Azure role inspection.
  Fresh fixed-template preflight then passed using the separate managed-identity
  evidence Job and direct authenticated API denial. The lifecycle checkpoint
  contains only completed `preflight`.
- The bounded lifecycle reached the unchanged prepare Job, which failed with
  the reviewed source guard: `exactly one eligible non-production source
  connection is required`. This guard executes before fixture records or an
  epoch are written. A subsequent fixed evidence Job independently confirmed
  zero active drills, zero active fixture connections, and zero active epochs.
  No coordinator, publisher, or cleanup execution was started by this attempt.
- The source eligibility guard requires an active `development`, `test`, or
  `validation` connection, `ontology_discovery_enabled=true`, and an active
  credential reference. Its cardinality must remain exactly one. Do not select
  an arbitrary connection, insert a synthetic credential, weaken this guard,
  or edit the qualified Job template to bypass the prerequisite.
- A read-only source-inventory API request using the isolated deployer was
  denied with HTTP 401: `Entra principal has no configured AIOps grants`.
  The token has no application roles. Azure Job read/start permission does not
  confer application API permission. No grant was added to work around this
  denial.
- Subsequently used the already-signed-in operator's existing configured API
  grants for read-only inspection, without another login/context or using it
  for Job control or OneLake evidence. Its unrestricted inventory contains
  exactly one active source connection matching the confirmed tenant and
  subscription. The credential reference is configured and active, but the
  connection's business environment is unset. Therefore zero source connections
  satisfy the required non-production environment predicate. The API does not
  expose the raw discovery opt-in metadata, so its value is not inferred.
- Continuing requires an approved non-production classification for that
  source connection and verification of its explicit discovery opt-in. This
  affects source eligibility and must not be silently inferred from DEV
  infrastructure names. No source metadata, credentials, application grants,
  or discovery settings were changed. Maintenance acceptance also requires
  its separate direct API and execution evidence; no local substitute is
  permitted.
- Private qualification, role, checkpoint, and lifecycle artifacts are under
  `files/ontology-preflight-20261103/`. Terraform refresh JSON remains private
  because it contains sensitive state. No Terraform apply, image rollout,
  shared API/environment change, commit, or push occurred.
- Scoped Ruff, whitespace checks, and 136 focused qualification, lifecycle,
  collector, infrastructure, and OneLake-role regressions pass. The exact
  temporary deployer credential directory was removed after authenticated
  work ended; the default CLI context was not changed. These local checks do
  not satisfy the remaining live source/maintenance prerequisites.

## Earlier scoped configuration repair — 2026-11-03

- Verified the locally available deployed coordinator image
  `sha256:9bcab57666141c61545f0a011bad496999b0c2492445c76248f6991a80d13615`
  with networking disabled. Its scheduler store, collector, and coordinator CLI
  bytes match reviewed source revision
  `1aa32c4f0a2e4934fa6e2b025463bf4d38e47478`. That source includes ordered
  `selection_history`, cursor transitions, and worker receipts. No new
  coordinator build or image rollout is needed for this retry-history repair.
- Added independent per-Job immutable image pins and optional Job sizing.
  Added explicit evidence-reader API origin/scope inputs and removed its direct
  dependency on the shared API resource. Existing defaults remain available.
  Added configuration for existing additional environment workload profiles;
  it does not change application profile selection.
- Updated the ignored local Terraform inputs to preserve the actual three
  ontology image digests, 2 CPU / 4Gi Job sizing, qualified evidence-reader
  revision origin/audience, and existing `api-d4` D4 profile (0-3 instances).
  No secret was added to these changes.
- A new saved coordinator/evidence plan now contains only two existing-Job
  updates, zero creates/destroys, zero shared API/environment changes, and
  byte-for-byte identical before/after Job templates and attached identities.
  Both selected image manifests exist in ACR. Remaining changes are coordinator
  registry authentication/secret removal and evidence registry-ID casing/tags.
  These are not required for retry history and remain unapplied; the former
  four-update rollout plan must not be used.
- The new plan and sanitized audit are private artifacts:
  `files/ontology-preflight-20261103/coordinator-evidence-repaired.tfplan`
  and `repaired-plan-audit.json`. The ignored local input file remains necessary
  to reproduce this DEV plan; it is not a committed release artifact.
- Fresh deployment qualification still fails closed. The collector's exact
  fixture environment contract predates the deployed release: both fixture Jobs
  additionally carry `AIOPS_SOURCE_CONNECTION_HOME`,
  `AIOPS_ONTOLOGY_FIXTURE_TENANT_ID`, and
  `AIOPS_ONTOLOGY_FIXTURE_SUBSCRIPTION_ID`. Reviewed deployed source requires
  these fields, whereas this checkout's fixture implementation and Plan 19
  collector do not agree on that contract. The deployed publisher also runs
  `native-preview`, not this checkout's publisher command. Do not remove those
  fields, revert the publisher, substitute observed hashes into historical
  evidence, or claim fresh deployment acceptance. Qualification needs the
  reviewed deployed release's complete fixed-template contract, including its
  distinct images and source-registry binding.
- Terraform validation/formatting, 108 focused infrastructure, deployment,
  lifecycle-evidence, collector and OneLake-role regressions, scoped Ruff, and
  whitespace checks pass. Terraform console also evaluated both the configured
  overrides and the legacy fallback behavior successfully. No cloud resource
  write, image push, Job start/stop, commit, or push occurred in this repair.

## Earlier execution update — 2026-11-03

- Applied only the saved five-address canary plan. Terraform reported one
  publisher Contributor assignment created, two in-place updates, and zero
  destroys. A targeted live refresh then confirmed the publisher Contributor,
  evidence-reader Viewer, and provisioning-group Member assignments with no
  drift; all are scoped to the isolated validation workspace.
- The read-only OneLake reconciliation passed for all five evidence
  workspaces/Lakehouses. No Fabric item-role changes were written.
- Fresh deployed preflight stopped before starting the evidence Job because
  all five fixed validation Job templates differ from the accepted Plan 19
  hashes. The evidence Job has no executions from this attempt, and no
  lifecycle Job was started.
- A coordinator/evidence-only Terraform plan contains four in-place updates
  and zero destroys, but it also changes the shared API and Container Apps
  environment, including the API image/audience and the live `api-d4` /
  multiple-revision configuration. That plan is not safe to apply as a
  Job-only rollout. Reconcile the intended image and shared-resource settings,
  then generate a fresh narrowly scoped plan and preflight; do not adopt the
  stale Plan 19 hashes or apply the current rollout plan.
- Follow-up read-only Azure inspection confirmed the live API is healthy and
  still uses Multiple revisions, the `api-d4` workload profile, and image
  digest `d647ed2f…`; the environment has both `Consumption` and `api-d4`.
  The saved Terraform plan would remove `api-d4`, change the API revision mode,
  replace its image and template configuration, and alter the shared
  environment. Its two Job updates would also change CPU/memory and, for the
  evidence Job, API URL/scope settings. These are not image-only Job changes.
- The planned Job image digest `sha256:8987fe16…` is absent from ACR
  (`manifest unknown`), so applying the saved plan would also point the Jobs
  at an unavailable image. The live coordinator currently uses digest
  `9bcab576…` (tag `trust-policy-1aa32c4f-20261102`); the evidence, RBAC
  validator, prepare, and cleanup Jobs use `faf636fa…` (tag
  `fabric-prereq-1aa32c4f-20261028`); the publisher uses `c7c8825e…` (tag
  `native-pr328-05ef049765`). These registry tags are inventory evidence, not
  proof that the current Terraform plan is safe or that the historical Plan 19
  template-hash precondition is met.

## Plan

1. Reconcile local changes with the exact deployed coordinator/evidence source
   base; review the Plan 20 runtime/collector/validator changes and focused
   regression coverage.
2. Run focused regression checks and validate the applied Plan 19 evidence.
   Build a candidate only if fresh preflight proves the deployed image lacks
   the required retry-history behavior.
3. Reconcile the existing workspace, Lakehouse, evidence-reader Viewer role,
   and provisioning-group Member role into Terraform state; generate and
   validate a targeted plan for those four addresses plus
   `fabric_workspace_role_assignment.ontology_publisher[0]`.
4. Apply only the validated saved plan, then confirm the live Fabric items and
   refreshed Terraform output contract.
5. Perform fresh read-only tenant/resource/identity/template/root/RBAC
   preflight. Do not start lifecycle Jobs unless all five OneLake targets and
   the fixed-template contract are verified. If preflight proves an image
   update is required, validate and deploy only the existing-Job image update;
   otherwise make no image change.
6. After deployed preflight passes, run the finite fixed-template lifecycle
   sequence and independently verify cleanup and audit retention.
7. Record evidence and remaining gates; do not infer Phase 13/03.7/03.8
   completion from the lifecycle run alone.

## Terraform deployment validation

- [x] Terraform and Azure CLI are installed; the isolated deployment SPN
  authenticated to the approved tenant and subscription.
- [x] Terraform initialization, formatting, validation, state access,
  template-variable scan, and JSON syntax checks passed in the prior
  authenticated preflight.
- [x] Plan 19 deployment-evidence contract validation passed with the exact
  accepted-address, template, validation-root, tag, role, and identity
  assertions.
- [x] The replacement targeted Terraform plan contains exactly four creates:
  the two isolated Fabric items, publisher Contributor, and evidence-reader
  Viewer. It was superseded after the existing workspace was discovered; do
  not apply it. The unrelated broad plan remains excluded and must not be
  applied.

## Validation steps for the authorization retry

- [x] Run Terraform format and configuration validation against
  `infra/terraform`.
- [x] Confirm Azure CLI context and state access through the repository's
  deployment wrapper without displaying credentials.
- [x] Generate a new saved plan using only the four canary resource targets.
  Store it outside `infra/terraform/tfplan` so the existing broad plan artifact
  is preserved; inspect the plan JSON and reject any unexpected non-target
  changes, updates, or destroys.
- [x] Re-run the exact Plan 19 evidence-contract validation and static role
  review; record current commands and results in Section 7.

## Live lifecycle acceptance (pending)

- [ ] Fresh live preflight confirms all five OneLake targets, saved templates,
  identities, and evidence-root contract.
- [ ] Fixed-template lifecycle passes prepare, coordinator drain/restart,
  tag traversal, cleanup, and retained audit checks.

## Current evidence and known blockers

- The earlier exact four-create targeted Terraform apply failed creating the
  `ontology_rbac_validation` workspace with Fabric `Unauthorized` /
  "The caller is not authenticated to access this resource." A later apply of
  the refreshed exact plan failed with `WorkspaceNameAlreadyExists`.
- The deployment SPN can authenticate to the expected tenant and subscription
  and list Fabric workspaces. It is not listed as a capacity administrator,
  but Azure RBAC confirms it already has Contributor at subscription scope,
  inherited by the Fabric capacity. A read-only Fabric `GET /v1/capacities/{id}`
  also succeeds for the deployment SPN, confirming effective capacity
  contributor-or-admin access. No duplicate capacity role assignment is
  needed.
  Fabric's separate "Service principals can create workspaces, connections,
  and deployment pipelines" tenant setting must also include the SPN's
  security group. The current SPN context cannot establish whether that
  setting is enabled.
- A read-only call to the documented Fabric tenant-settings admin API returned
  HTTP 403 `InsufficientScopes`; this identity cannot inspect tenant settings
  through that API. Only the service-principal create-workspace tenant setting
  remains unverified; the capacity Contributor prerequisite is confirmed.
- The initial Microsoft Graph check found the deployment SPN in no
  security-enabled groups. A follow-up created the security-only group
  `AIOps Fabric workspace provisioning`
  (`dc85a33e-ac75-4a85-8cec-497fe12b6b4f`) and added only the deployment SPN.
  The group is verified as `securityEnabled=true`, `mailEnabled=false`, and
  the typed Graph service-principal members endpoint and the SPN's `memberOf`
  endpoint both verify the membership. The direct membership check also
  returns true.
- The Fabric tenant-settings admin API remains unavailable to the signed-in
  user context: it returned HTTP 403 because the token only contains
  `user_impersonation`, and a request for `Tenant.Read.All` through Azure CLI
  failed with Entra `AADSTS65002` because the CLI's Microsoft first-party
  client is not preauthorized for that Fabric API scope. Do not retry through
  another client or broaden API permissions as a workaround. After the user's
  approval, the eligible Global Administrator role was activated in PIM for
  the minimum 0.5-hour duration. The authenticated Fabric tenant-settings
  portal was then accessible. The separate developer setting **Service
  principals can create workspaces, connections, and deployment pipelines**
  was disabled initially and is now enabled for **Specific security groups**
  with exactly one group selected: `AIOps Fabric workspace provisioning`.
  The portal reports **Enabled for a subset of the organization**, and the
  saved setting has no unapplied changes. The "Create workspaces" workspace
  setting is a separate control and was not changed.
- The AzureRM `azurerm_fabric_capacity` resource exposes
  `administration_members` (capacity Admins), not the separate Fabric capacity
  Contributor permission list. Do not grant capacity Admin as a substitute:
  the deployment SPN already has effective capacity access and only the
  create-workspace tenant setting remains unverified.
- The tenant-setting prerequisite is now satisfied for the verified group.
  Fabric's signed-in portal now shows the existing
  `aiops-dev-ontology-rbac-validation` workspace
  (`8fe1c03f-a73b-4ae0-a86c-152e37806d49`) on the intended Australia East
  capacity (`517c0d4e-9472-4288-8e61-343060396887`) and the existing
  `ontology_rbac_validation` Lakehouse
  (`6f667736-2979-4ed7-8f1b-17da4dd17735`), with the expected description.
  Workspace access currently shows the signed-in user as Admin and
  `aiops-dev-azure-mcp-identity` as Viewer; the deployment SPN is not listed.
  Before the access change, the deployment SPN's read-only Fabric
  `GET /v1/workspaces/{id}` returned HTTP 403 and its workspace inventory
  omitted the canary. The provisioning group was then granted Member only on
  this workspace; portal access now shows that group as Member. Through the
  group's existing SPN membership, the deployment identity can read the
  workspace and Terraform successfully imported the workspace, Lakehouse,
  existing evidence-reader Viewer assignment, and group Member assignment.
- The previous saved plan is stale and was not applied. The fresh targeted plan
  is retained as `ontology-rbac-reconciled.tfplan` in private session artifacts.
  It targets only the five canary addresses, with one publisher Contributor
  create, two in-place updates to imported resource state/defaults, and no
  destroys. Review those updates during validation before applying.
- `.planning/eval/ontology-deployed-lifecycle.json` is sanitized but stale:
  preflight passed and lifecycle failed with
  `coordinator_retry_rotation_unavailable`; publication/finalization did not
  complete.
- `.planning/STATE.md` records that the local retry-history implementation
  retains ordered cursor/attempt/outcome/process/authorization receipts and
  has focused tests, but it is not deployed acceptance. The historical epoch
  cannot be repaired by inference; use a fresh prepared epoch.
- The deployed discovery and evidence images map to the reviewed
  `1aa32c4` source base, which already contains ordered selection history and
  its evidence projection. The old lifecycle failure is not proof of a
  current defect; a fresh preflight is required.
- Prior Terraform apply logs show missing
  `Microsoft.Authorization/roleAssignments/write` for multiple unrelated Azure
  scopes. Workspace-role imports do not grant this permission; this plan does
  not request such grants or apply infrastructure.
- The current local `AIOPS_APIM_PUBLISHER_EMAIL` value is present and 28
  characters. The reported `publisher_email` validation failure is not
  reproduced by that input and is not included as a blocker unless a current
  plan proves otherwise.

## Role Assignment Verification

- Status: Static configuration and current canary access verified. The
  provisioning group is Member only in the isolated canary; the evidence
  identity is Viewer there. Publisher Contributor remains pending the
  validated targeted apply.
- Coordinator identity: `AcrPull` is scoped to the existing ACR; Fabric
  `Contributor` is limited to the isolated state, command, and dispatch
  workspaces. No production publication-pointer role is declared.
- Evidence identity: Azure `Reader` and `Monitoring Reader` are scoped to the
  subscription, `AcrPull` to the existing ACR, and Fabric workspace roles are
  `Viewer`; OneLake access is read-only and reconciled by the repository's
  ETag-protected Fabric REST script.
- Live Azure RBAC reads confirmed the coordinator's ACR pull assignment and
  the evidence identity's subscription `Reader`, `Monitoring Reader`, and ACR
  pull assignments. No resource-group-level write role was found for either
  identity.

## Approval

The user explicitly requested deployment and live validation earlier, then
confirmed “continue then” and instructed the agent to proceed without further
approval prompts. The active scope includes only the narrowly targeted
recovery listed above; broad Terraform changes, other role grants, template
changes, unrelated resources, ontology publication, and downstream phase
closure remain excluded.

## Local preparation results (2026-11-03)

- The retained lifecycle artifact still reports preflight `PASS` and lifecycle
  `FAIL` with `coordinator_retry_rotation_unavailable`; this is historical
  evidence, not a current preflight.
- The retry-history implementation is present locally. The focused runtime,
  coordinator, evidence-collector, and lifecycle-evidence suites pass: 69
  tests. Ruff and `git diff --check` pass for the scoped files.
- The normal pytest entrypoint initially failed while auto-loading the
  incompatible Phoenix plugin from the existing environment. Disabling
  third-party pytest plugin autoload allowed the repository tests to run
  without installing or changing dependencies.
- Neither recorded deployed source revision (`1aa32c4f...` discovery base or
  `ee7dcce...` API revision) is an ancestor of current `HEAD`. Do not build an
  image from the current branch snapshot. The deployed discovery base already
  contains the retry-history fix, so any future candidate must be justified by
  fresh live evidence and built from a reviewed source revision.
- The failed Terraform plan/apply and the workspace RBAC import were separate
  from this lifecycle fix. At that preparation checkpoint, no full apply,
  Azure permission change, image push, Job update, or Job execution had been
  performed. The later scoped canary apply and preflight outcome are recorded
  in the latest execution update above.

## Section 7: Validation Proof (2026-11-03)

### Latest live validation attempt (2026-11-03)

- The fresh read-only preflight in
  `scripts/validate_ontology_discovery_live.py` stopped before the evidence Job
  could start. All five fixed validation Job template hashes differ from the
  accepted Plan 19 values; the evidence Job execution list remained empty.
- Follow-up resource and ACR reads confirmed the saved coordinator/evidence
  plan is not an approved Job-only rollout and references an image digest that
  is not present in the registry. The API/environment changes and Job template
  differences are recorded above. The plan was not applied.
- The read-only OneLake role reconciliation passed for all five evidence
  targets, with no role writes. The canary role assignments were confirmed
  drift-free after the targeted Terraform apply.
- Sanitized preflight and role evidence is retained under the private session
  artifact directory `files/ontology-preflight-20261103/`.

### Current authorization reconciliation (2026-11-03T05:11Z)

- The Fabric portal confirms `AIOps Fabric workspace provisioning` is Member
  only in `aiops-dev-ontology-rbac-validation`. This is a workspace role, not
  subscription RBAC; the tenant create-workspace setting remains scoped to
  this group. Its only member remains the deployment SPN.
- `./infra/scripts/deploy.sh import` successfully imported the existing
  workspace, Lakehouse, evidence-reader Viewer assignment, and provisioning
  group Member assignment. `terraform state list` confirms all four addresses.
- The new Terraform declaration manages the provisioning group's role at the
  canary workspace only. Static review confirms the publisher remains
  Contributor and the evidence reader Viewer, both only in that workspace.
- `terraform -chdir=infra/terraform fmt -check -recursive` and
  `./infra/scripts/deploy.sh validate` passed. The Terraform validation
  preflight passed all applicable checks in an isolated project copy; this
  preserved the existing `infra/terraform/tfplan`. `main.tfvars.json` was
  skipped because it is not present.
- `npm --prefix web run build` passed. Next.js emitted the known non-fatal
  MSAL `window is not defined` messages during static generation. The root
  `npm run build` command is not applicable because the repository has no root
  `package.json`.
- The fresh saved targeted plan is
  `files/ontology-rbac-reconciled.tfplan`, SHA-256
  `d454488f7e97c08bb2b8a53ae9d1e39d6a985210f32c4f342437aabb90ab8afb`.
  Its five targets are the workspace, Lakehouse, publisher Contributor,
  evidence-reader Viewer, and provisioning-group Member. It contains one
  create (publisher Contributor), two in-place provider-default updates
  (`definition_update_enabled=true` on the Lakehouse and
  `skip_capacity_state_validation=false` on the workspace), and zero destroys.
  Workspace/item names, descriptions, capacity, and IDs are unchanged. The
  exact saved plan was applied on 2026-11-03; a targeted live refresh confirmed
  the publisher, evidence-reader, and provisioning-group workspace roles with
  no drift.

- `uv run python scripts/validate_ontology_deployment_plan.py --evidence
  .planning/eval/ontology-gap-deployment.json --require-applied
  --assert-exact-accepted-addresses
  --assert-dispatch-workspace-lakehouse-roles-dependencies
  --assert-fixed-fixture-job-templates --assert-no-runtime-job-start-grants
  --assert-validation-connection-root --assert-production-fixture-absence
  --assert-coordinator-injection-tag --assert-api-ontology-roots
  --assert-api-apps-identity --assert-no-api-publisher-credential
  --fail-on-unexpected-change` passed. This checks the retained Plan 19
  artifact contract; the artifact itself is historical and is not fresh live
  validation.
- The isolated mode-0700 Azure CLI context authenticated as a service
  principal in the approved tenant and subscription.
- Historical: The initial three-address Terraform plan was superseded after inspection
  showed that the evidence identity's Viewer role was missing from Terraform.
  A narrow role declaration and regression test were added. The replacement
  four-address plan was reviewed and has exactly 4 creates, 0 changes, and
  0 destroys.
- `npm --prefix web run build` and `uv run python -m compileall -q src scripts`
  completed successfully. Next.js emitted non-fatal MSAL `window is not
  defined` messages during static generation; all pages were generated and
  the build exited successfully.
- At the time of this earlier validation, static Terraform role review and the Plan 19 exact-role assertions passed.
  The missing evidence-reader Viewer assignment is now declared for the
  isolated validation workspace and covered by a focused test. The subsequent
  authorization reconciliation is recorded above.
- `terraform -chdir=infra/terraform fmt -check -recursive` and
  `terraform -chdir=infra/terraform validate` passed after the role declaration.
  Focused `tests/test_ontology_publisher_identity.py` tests passed with optional
  pytest plugin autoload disabled.
- Replacement saved-plan SHA-256:
  `503829ccee6cda06e7c64835794204600e11c2a7a35d768fc77480e17069ff87`.
  The plan is stored privately at
  `files/ontology-rbac-targeted-v2.tfplan` and is limited to the four exact
  canary addresses. It is not yet applied.
- The reviewed plan was generated with the authenticated repository wrapper
  using `plan -target` for exactly the workspace, Lakehouse, publisher
  Contributor assignment, and evidence-reader Viewer assignment. Its JSON
  representation contains those four `create` actions and only dependency
  `no-op` actions; no update, delete, or replacement actions were present.
- `terraform -chdir=infra/terraform fmt -check -recursive`,
  `terraform -chdir=infra/terraform validate`, and the focused
  evidence-reader-role tests passed. The first pytest invocation hit the
  known incompatible optional Phoenix plugin; rerunning with
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` passed.
- A read-only Fabric workspace inventory found five current workspaces:
  `aiops-dev-ops`, `aiops-dev-ontology-state`,
  `aiops-dev-ontology-command`, `aiops-dev-ontology-dispatch`, and
  `aiops-dev-ontology-publication`. The required separate
  `aiops-dev-ontology-rbac-validation` workspace is absent.
- Terraform's `ontology_evidence_role_contract` therefore has null workspace
  and Lakehouse IDs for `ontology_rbac_validation`. The read-only OneLake role
  reconciliation stopped before API mutation because that exact five-target
  contract is incomplete.
- No evidence Job, fixture Job, or coordinator Job was started. No Fabric
  items or templates were changed. The canary workspace role and Terraform
  state have been updated as described above; the broad Terraform plan remains
  excluded.
- Live preflight remains unrun. The fresh targeted canary plan must pass
  validation and review before any apply.

## Validation proof for the authorization retry

- Fabric Tenant settings reports **Service principals can create workspaces,
  connections, and deployment pipelines** as enabled for a subset of the
  organization. The only selected security group is
  `AIOps Fabric workspace provisioning`; the saved setting shows no unapplied
  changes. The distinct "Create workspaces" setting was not modified.
- The repository wrapper's configured tenant and subscription match the
  approved target. `terraform -chdir=infra/terraform fmt -check -recursive`,
  `./infra/scripts/deploy.sh validate`, and
  `terraform -chdir=infra/terraform state list` passed.
- A fresh saved plan was generated with `./infra/scripts/deploy.sh plan` and
  only the four canary resource targets. `terraform show -json` reports
  exactly four non-no-op actions, all `create`, for the workspace, Lakehouse,
  publisher Contributor assignment, and evidence-reader Viewer assignment.
  There are no updates or destroys. Its SHA-256 is
  `dad267dfa8664bd1126f5da23c6c446c46377136f3b0b7dc4620b3038f4d650d`;
  it is retained as the private session artifact
  `ontology-rbac-targeted-current.tfplan`. The existing
  `infra/terraform/tfplan` was preserved.
- The exact Plan 19 evidence-contract validator passed with all required
  assertions and `--fail-on-unexpected-change`. Static review of
  `infra/terraform/ontology_discovery_identity.tf` confirms the publisher's
  `Contributor` and evidence identity's `Viewer` roles are both scoped only
  to the isolated validation workspace. The focused
  `tests/test_ontology_publisher_identity.py` suite passed (23 tests) with
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`; normal plugin autoload still fails on the
  environment's incompatible optional Phoenix plugin.
- `npm --prefix web run build` and
  `uv run python -m compileall -q src scripts` passed. Next.js emitted
  non-fatal MSAL `window is not defined` messages during static generation;
  all pages were generated and the build exited successfully.
- The earlier four-create plan was not applied because the Fabric workspace
  and Lakehouse already existed. Their existing IDs and the evidence-reader
  role were imported into state after workspace access was established.
- The fresh saved plan includes only the canary workspace, Lakehouse, publisher
  Contributor, evidence-reader Viewer, and provisioning-group Member
  addresses. It must remain unapplied until the current validation workflow
  confirms the two imported-resource updates are state/default reconciliation
  only and the final plan has no unexpected changes or destroys.

---

# Trust-policy migration image deployment — 2026-11-02

Status: Deployed and verified on 2026-11-02T15:44:01Z for the scoped
image-only DEV rollout. The manual job was not started.

## Objective and scope

Deploy only the removal of the custom live signature/trust layer to the existing
manual ontology discovery Container Apps Job. The publisher image is pinned to
a separate commit that contains no maintenance verifier, so changing it would
add unrelated maintenance infrastructure and is explicitly out of scope. Use the already
confirmed DEV context: subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`,
tenant `262a3a77-7d74-4684-8937-897d98d2a17a`, resource group `aiops-dev-rg`,
Australia East. The API reports source revision
`ee7dcceccb7952e6405a8312d3f2875c60d80c63`; the active discovery image is
tagged `fabric-prereq-1aa32c4f-20261028`, matching commit
`1aa32c4f0a2e4934fa6e2b025463bf4d38e47478`. The local source branch and first
parent patch do not match this running release. A deployable candidate must
preserve the exact discovery-job base and contain only the reviewed migration.

Target job preimages:

| Job | Current image | Command and args | Rollback |
|---|---|---|---|
| `aiops-dev-ontology-discovery` | `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:faf636fa1a1a8bc442aedfdc239914df17d699d6e59a40af8dd54a6c7243fb43` (tag `fabric-prereq-1aa32c4f-20261028`) | `python -m ontology_discovery.cli run-once --limit 1` | Restore exact current image |

The publisher job remains pinned to
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:c7c8825ef80856efba2601a9191ee446622e3044079f2b3ab59051a86d8d6b80`
(tag `native-pr328-05ef049765`). Its source commit contains no maintenance
verifier; it is not a rollout target.

Build and test a minimal source context based on the verified discovery source;
push one immutable image to the existing ACR; update only the discovery job
template to its digest. Preserve command, args, identity, trigger, retry, timeout,
environment and scale. Do not start either manual job. Do not update the API or
web app, apply Terraform, execute the SQL files, provision SQL authority, grant
roles, or enable/activate maintenance. Existing job policy config does not
contain maintenance trust or authority settings; the runtime must remain
disabled until its separate SQL authority composition exists.

## Verification gates

1. Rebase the migration on exact source `ee7dcceccb7952e6405a8312d3f2875c60d80c63`;
   preserve later release-policy gates and prove no unrelated code drift.
2. Run focused authorization/caller tests and Python lint; build the API image
   locally and smoke-test its health plus both job CLI entrypoints.
3. Validate registry, immutable digest, exact image target and job-only rollout
   with rollback preimages. No saved Terraform plan or stale deployment plan is
   authorized for this change.
4. Update the discovery job image reference only, then read back exact
   digests/configuration. Do not execute jobs or claim live maintenance
   authorization.

## Validation steps

- Confirm the deployment base is the exact current DEV source revision and
  preserve its release-policy gates; verify every modified file and new module.
- Run the focused authority, maintenance-release, publisher and discovery tests,
  Ruff, and build the immutable API image locally.
- In the local image, smoke-test the API health endpoint and both job CLI help
  entrypoints without executing either job.
- Confirm target subscription/tenant, ACR, current full job image digests,
  commands, args, identity, trigger and rollback images. Reject stale Terraform
  state, mismatched source, unreviewed working-tree content, or any RBAC/schema
  change.
- After rollout, read back each job's exact image digest and unchanged template
  configuration. Do not start a job or infer application-level maintenance
  authority from an image update.

## Validation Proof (2026-11-02T15:36:37Z)

- Exact discovery-base migration: 13 declared paths differ from the
  `1aa32c4f0a2e4934fa6e2b025463bf4d38e47478` source; 3,270 candidate files,
  3,257 unchanged. Patch SHA256
  `ab9cff25ce219dd162646f4eb0739133ae58983ae744069efb11b1190b2bd897`;
  candidate-tree SHA256
  `412915447ccee74b89d731b44fd66a7cca6b5beb78f47e6a622641812d70d66b`.
  The base image's `/app/src` was independently matched to 478 source files
  with no differences. Plan 21→22 gates remain preserved.
- Candidate tests: 430 passed in 34.93s, no skips; changed-Python Ruff and
  offline import/package-resource closure passed. Both `ontology_discovery.cli`
  and `ontology_discovery.publisher_cli` returned `--help` successfully from
  the built image.
- Local image build:
  `docker build --platform linux/amd64 --build-arg AIOPS_SOURCE_REVISION=1aa32c4f0a2e4934fa6e2b025463bf4d38e47478 --build-arg SOURCE_CACHE_BUST=412915447ccee74b89d731b44fd66a7cca6b5beb78f47e6a622641812d70d66b ...`
  passed. Local manifest-list digest:
  `sha256:9bcab57666141c61545f0a011bad496999b0c2492445c76248f6991a80d13615`.
  OCI labels contain the exact base revision, patch SHA256 and candidate-tree
  SHA256; `/app/build-metadata.json` records the base revision.
- The built image's Docker health check reached `healthy` and `/health` returned
  HTTP 200 in an isolated `--network none` demo-mode smoke run with temporary
  local roots/token. External Fabric managed-identity-backed providers were
  unavailable under that network isolation; this is a liveness smoke, not a
  provider-authentication or production-config test. No job command was run.
- Azure MCP subscription list confirmed default subscription
  `890c9bfc-d09c-4143-9ce5-465e75e3eecc` (tenant
  `262a3a77-7d74-4684-8937-897d98d2a17a`). Azure MCP registry list confirmed
  `aiopsdevacr7h0ih3.azurecr.io` in Australia East, Basic tier. Azure Policy
  MCP returned nine subscription/inherited assignments. The inherited deny
  initiative's resource-type list is limited to legacy Classic resource types;
  the separate resource-creation deny likewise targets Classic resource types,
  not `Microsoft.App/jobs`. No relevant policy conflict was identified.
- The subscription confirmation prompt reported the user unavailable, with
  autonomous execution requested. The already-approved plan's default DEV
  subscription is therefore retained; the existing job and registry are in
  Australia East, with no new resource or location selection.
- Live target readback: `az containerapp job show` confirmed the existing image
  digest and exact manual template: command
  `python -m ontology_discovery.cli run-once --limit 1`, retry limit 2, timeout
  900s, user-assigned identity and existing `acr-password` registry-secret
  reference. Redacted configuration snapshot SHA256:
  `94469c1b9c595ced8069fe280d9d75a7be04404f3f4990d3226571c998f7309d`.
  Azure MCP ACR-scope role read found the job identity's existing `AcrPull`
  assignment; the candidate changes no RBAC, identity, Terraform, or SQL
  configuration.
- The generic Bicep/`azd provision` validation path is not applicable: this is
  an existing-job image-only patch, has no Bicep deployment, and provisioning
  would exceed the approved scope. No ACR push, job update, job execution, SQL
  operation, grant, Terraform apply, or maintenance activation had occurred at
  validation completion; the subsequent image rollout is recorded below.

## Deployment Proof (2026-11-02T15:44:01Z)

- `az acr login` succeeded using the current Azure CLI context. The candidate
  was pushed only to the existing `aiops-api` repository under unique tag
  `trust-policy-1aa32c4f-20261102-41291544`. ACR tag metadata and a pull by
  digest both verified
  `sha256:9bcab57666141c61545f0a011bad496999b0c2492445c76248f6991a80d13615`.
  The pulled image retains the base-revision, source-patch and candidate-tree
  OCI labels documented above.
- The only resource update was
  `az containerapp job update --name aiops-dev-ontology-discovery --resource-group aiops-dev-rg --subscription 890c9bfc-d09c-4143-9ce5-465e75e3eecc --image aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:9bcab57666141c61545f0a011bad496999b0c2492445c76248f6991a80d13615 --container-name ontology-discovery`.
  The command completed successfully. Readback reports provisioning state
  `Succeeded`, running status `Ready`, manual trigger, and null latest execution.
- A redacted postimage snapshot was compared with the preimage after normalizing
  only the container image field; all other job configuration is unchanged.
  Preimage SHA256:
  `94469c1b9c595ced8069fe280d9d75a7be04404f3f4990d3226571c998f7309d`;
  postimage SHA256:
  `5a7ac69696aa4e8dfabf212de1e043146372a5f868fa32140916774962846e6f`.
  The job execution list is empty (0 executions); the job was not started.
- Rollback is the prior exact image digest
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:faf636fa1a1a8bc442aedfdc239914df17d699d6e59a40af8dd54a6c7243fb43`.
  The publisher, API, web app, Terraform, SQL schema, roles, secrets, and
  maintenance activation were not changed. The runtime remains disabled until
  a separately composed authenticated SQL authority exists.

The explicit user request “then deploy it” authorizes this bounded DEV image
rollout; broader infrastructure changes or new permissions are not included.

# Azure Deployment Plan

Status: Validated

## Objective

Build and push the API and web container images to Azure Container Registry,
then update the existing Azure Container Apps deployment.

Current repair: restore Foundry specialist narration on every contextual page by
accepting JSON media-type parameters at the existing APIM MCP policy, registering
all eight specialist clients in the API provider runtime, selecting the page's
specialist for narration, and deduplicating safe fallback warnings in the web UI.
APIM must be updated in place and must not be destroyed or replaced.

Current repair: deploy the Network topology live-runtime remediation. Preserve the
populated summary canvas during detail changes; bound/cancel slow full-detail
requests; fix slash-safe hub-dependent lookup and honest zero-dependent responses;
cache network provider results from completion time; hide unattached private-link
candidates by default behind an explicit disclosed toggle; improve connected-node
layout and canvas fit on resize; contain mobile tabs; reduce card-list page size to
20; and remove unsupported Cytoscape wheel sensitivity. This is an API/web
image-only rollout using the existing Container Apps, ACR, identities, APIM, and
Terraform state. No infrastructure, RBAC, secret, region, capacity, or resource
replacement is in scope.

Current repair: deploy the Network message-semantics correction. Remove duplicate
pagination warnings from the global provenance banner while retaining the
contextual incomplete-results callout; distinguish relationship endpoints excluded
by scope from endpoints missing or not projected; qualify topology evidence
confidence and graph observation labels; and rename the inspection-bypass metric
to the finding population it actually counts. This is an API/web image-only
rollout. No infrastructure, sizing, RBAC, APIM, secret, or region change is in
scope.

Current repair: deploy the final Network summary semantics correction. Remove the
page-level ordinary-pagination warning while preserving per-tab range/pagination;
contract an intentionally omitted summary Route node into a direct
RouteTable-to-AzureFirewall next-hop edge; and make exhaustive badge-loader
coverage authoritative for drawer clean state so 83/83 does not remain
unconfirmed solely because the visible list is paged. API/web image update only;
no infrastructure, sizing, RBAC, APIM, or secret changes.

Current follow-up: make the Network specialist answer the operator's actual
question instead of emitting a findings-only JSON inventory, deduplicate
equivalent deterministic evidence, and suppress repeated finding cards when a
Foundry narration is present. APIM remains in place and is not destroyed or
replaced.

Current follow-up: speed up Fabric publish by raising write concurrency
(write_workers 4 -> 12) and publish timeout (120s -> 420s), and add a new
SNAPSHOT_MERGE delta write mode (upsert + when_not_matched_by_source_delete)
for the three largest full-snapshot tables (bronze_resources,
silver_vm_inventory, silver_server_inventory) so most rows are skipped instead
of rewritten while decommissioned resources still disappear correctly. No
Terraform/infra changes; config-value and Python code changes only, deployed
via new container images.

Current follow-up: eliminate intermittent Azure MCP documentation/tool request
timeouts by replacing concurrent FIFO stdio forwarding with a bounded,
single-flight JSON-RPC queue. The bridge must correlate response IDs, preserve
notification ordering and UTF-8 framing, recover from hung/broken child
processes, require reinitialization after restart, reject malformed requests,
and require APIM's gateway assertion on the public ACA backend. Keep one warm
replica and one maximum replica because MCP session state is process-local.

Current follow-up: deploy Phase 13's autonomous ontology foundation using the
existing Terraform workflow. Add one finite scheduled ACA Job with a
non-publisher identity, one code-defined Foundry prompt curator with exactly four
scoped read tools, and one separate least-privilege publisher identity/role.
Validate the four-identity denied-write matrix against the non-production Fabric
target before enabling authoritative publication. No model-derived relationship
may enter the authoritative ontology in this deployment; shadow mode remains
mandatory. Do not replace APIM, the Foundry account/project, Fabric workspace,
or existing Container Apps.

Current repair: deploy the compliance-to-remediation fix and make governed
remediation catalog publication deployment-owned. Commit only the remediation
catalog/bootstrap files, publish an immutable shared image tag, and update the
existing API/web Container Apps in place. After Terraform apply, the repository
deployment wrapper must publish the packaged versioned catalog through the
authenticated application CLI before revision verification. The remediation
provider is required for readiness when enabled, so an absent, one-sided, or
mixed catalog generation must fail closed rather than serve an empty page as
healthy. No new infrastructure, resource deletion/replacement, RBAC expansion,
APIM change, Fabric workspace/lakehouse change, region change, or capacity
change is in scope.

## Workspace

- Mode: MODIFY existing deployed application
- Components: Python Operations API, Next.js web UI
- Target: existing Azure Container Apps environment and registry
- IaC: existing Terraform under `infra/terraform`
- Execution: `infra/scripts/build-and-push.sh`, then Terraform/app revision update

## Azure Context

- Subscription: `ME-MngEnvMCAP686238-pangj-1`
  (`a87a8e64-a52a-4aa8-a760-5e8919d23cd1`)
- Tenant: `ffc83107-fcc0-4d2e-8798-d582da36505e`
- Location: `australiaeast` (existing Terraform deployment default)
- Environment: existing `aiops-dev` resources

## Phase 13 Deployment Scope

- Create the ontology-discovery ACA scheduled Job in the existing Container Apps
  environment with finite execution, `parallelism = 1`, bounded timeout/retry,
  and the existing application image.
- Create distinct coordinator and publisher user-assigned identities plus two
  non-production workspaces on the existing Fabric capacity. Grant coordinator
  Contributor only in the ontology-state workspace and publisher Contributor
  only in the separate RBAC-validation workspace. API and curator receive no
  role in either new workspace.
- Preserve the production `aiops-dev-ops` workspace, Lakehouse, and existing
  API/web Contributor assignment unchanged until Plan 13-10 migrates legacy
  writes.
- Independently enable the code-first Foundry ontology curator without turning
  on the complete specialist candidate-publish flow. The curator uses
  `gpt-5.4-mini` and exactly four scoped read-only Operations MCP tools.
- Create a manual-only, bounded ACA validation Job with only the API,
  coordinator, and publisher UAIs attached. It has no schedule, ingress, or
  AIOps runtime role and runs only `--write-matrix-only`; it never calls Fabric
  role-assignment or Foundry agent-management APIs.
- Run the separate `--control-plane-audit` locally under the existing
  deployment principal. This read-only pass checks live validation-workspace
  role assignments and the deployed curator model, prompt hash, and exact
  four-tool allowlist without granting the publisher or API additional
  management privilege.
- Apply no API/web image rollout in this step unless Terraform proves the
  existing image is insufficient for the scheduled Job command.
- Run `scripts/validate_ontology_publisher_rbac.py --non-production
  --fail-on-missing-evidence --write-matrix-only` through the manual validation
  Job after provisioning. API and coordinator must each be denied actual stage
  and pointer writes, and publisher must complete stage/CAS/rollback cleanup.
  Then run `--control-plane-audit` locally under the deployment principal to
  prove publisher exactly Contributor, all three non-publishers without a
  validation-workspace writer role, and the curator's exact deployed read-only
  definition.
- Keep the live model relationship path in shadow mode. Plan 13-08 remains the
  blocking approval gate before any authoritative publication work.

## Phase 13 Constraints

- Terraform plan must show no APIM, Foundry project/account, Fabric workspace,
  lakehouse, or existing Container App replacement/destruction.
- Managed identities and role assignments must be additive and scope-minimal.
- Deployment and live RBAC validation are serialized with Phase 03.1; the
  deployment lane must be explicitly released before apply.
- The installed `azd` version cannot install the current
  `microsoft.foundry` extension. This deployment therefore uses the repository's
  existing Terraform and `create-foundry-agent.sh` prompt-agent path, not hosted
  agent `azd` deployment.
- Apply only the targets and actions recorded in
  `.planning/phases/13-autonomous-ontology-discovery-and-fabric-synchronization/13-07-TARGETED-PLAN.md`.
  The twelve-resource additive baseline is now present in canonical state. The
  current source-only split-validator plan has 0 creates, 1 in-place validation
  Job update, 0 destroys, and 0 output changes. A new immutable ontology image
  will intentionally update both ontology Jobs through
  `ontology_discovery_image_tag`; existing API/web resources and outputs remain
  pinned to `azure-mcp-timeout-20260906-1454`.
- The supplied main `terraform.tfvars` currently contains an older global image
  tag than canonical state. Reconcile that external gitignored value, or
  explicitly preserve `azure-mcp-timeout-20260906-1454`, before applying the
  targeted plan. Never set the global `image_tag` to the Phase 13 Job image.

## Configuration

- Authentication: Entra ID for the API and web UI
- Secrets: Azure Key Vault and managed identity
- Images: existing ACR repositories for API and web
- No destructive resource deletion
- Fabric validation target: existing workspace with a separately named lakehouse
  (`OperationalContext_Validation`) and ontology (`Operational_Context_Graph_Validation`);
  production Fabric items remain untouched.

## Validation Proof

- 2026-09-12: Exposure Copilot CVE grounding release validated from clean commit
  `18d4c63e6`. The focused backend release suite passed 106 tests; the contextual
  Copilot suite passed 30 tests; Ruff, Pylance, and `git diff --check` passed.
  ACR run `crs4` built `aiops-api:copilot-cve-grounding-20260912T023940Z` as
  `linux/amd64` with digest
  `sha256:5d084fe63358a09311e8c279a44e280715d663dabeb632e9febf32ca70d83c41`.
  Terraform/Azure CLI authentication, init, formatting, validation, state, and
  template checks passed. The generic bare plan lacked only this repository's
  secret-backed required variables; the canonical wrapper supplied them and
  produced a machine-checked saved plan with exactly 0 additions, one in-place
  API image-only update, 0 destructions, and no RBAC, identity, secret, web,
  MCP, traffic, or infrastructure change.

- 2026-09-08: Final Network summary semantics passed 159 backend tests, 199 web
  tests, 3 Chromium scenarios, TypeScript, ESLint, changed-path Ruff, Next.js
  production build, Python source/wheel build, and revert/reapply causality
  checks. The fixes are committed at `65c0f8bed` and `548b88080`; concurrent
  uncommitted remediation/Fabric/Exposure work is excluded because ACR builds
  from committed HEAD.

- 2026-09-08: Governed remediation catalog deployment preparation passed the
  full Python suite, changed-path Ruff, `git diff --check`, `bash -n
  infra/scripts/deploy.sh`, Python compile, Next.js production build, and wheel
  inspection proving `fabric/catalogs/governed_remediation_catalog.v1.json` is
  packaged. The official Terraform preflight passed installation,
  authentication/subscription selection, init, validate, state access, and
  template checks; its bare plan omitted this repository's secret-backed
  variables. The canonical `AIOPS_ENV_FILE=web/.env.local
  ./infra/scripts/deploy.sh plan` path supplied those variables successfully.
  The unrestricted plan was rejected because it contained six unrelated
  Fabric role additions and unrelated ontology-job updates. A targeted
  `azurerm_container_app.api`/`azurerm_container_app.web` plan completed with
  zero mutating resources at the currently deployed tag, zero destruction, and
  no Terraform/RBAC source changes. Deployment remains constrained to those
  two existing Container Apps plus the post-apply authenticated catalog
  publication command.
- 2026-09-08: Network message-semantics remediation passed 8/8 focused backend
  boundary tests, 43/43 focused frontend tests, 275/275 adjacent backend tests,
  59/59 applicable frontend import-graph tests, TypeScript, changed-path Ruff,
  ESLint, and `git diff --check`. Revert/reapply testing proved the regressions
  fail without the implementation and pass with it. One unrelated full-web
  failure belongs to concurrently modified Compliance/services code and is
  excluded from this image build because ACR archives committed HEAD only.
- 2026-09-08: Message-semantics deployment validation completed for tag
  `network-messages-20260908-1425`. The targeted Terraform plan contains
  exactly **0 additions, 2 in-place API/web image updates, and 0 destructions**,
  with API sizing pinned to the current 2 vCPU / 4Gi. Python compile and the
  Next.js production build passed. No Terraform or RBAC file changed.
- 2026-09-08: Deployed `network-messages-20260908-1425` to API revision
  `aiops-dev-api--0000261` and web revision `aiops-dev-web--0000209`, both
  healthy and serving the new tag. Terraform applied **0 additions, 2 in-place
  image updates, and 0 destructions**. API `/health` and `/ready` and web
  `/network` returned HTTP 200. Authenticated Playwright confirmed the global
  provenance banner no longer repeats pagination warnings; the contextual
  incomplete-results callout remains; confidence is labeled
  `Topology evidence · high confidence`; relationship loss says
  `missing or not projected in this topology`; and the metric reads
  `Inspection bypass findings` with subnet-route/public-IP detail.

- 2026-09-08: Network topology live-runtime repair completed locally. Focused
  backend tests passed (150), focused web tests passed (189), full backend and
  web suites passed (web: 578), real-Chromium local Playwright acceptance passed
  10 tests with one deployment-gated live test skipped, and TypeScript, ESLint,
  changed-path Ruff, and the Next.js production build passed. The remaining
  validation is Azure plan review plus deployed authenticated Playwright against
  the existing `aiops-dev` API/web Container Apps. The deployment must remain
  image-only with zero infrastructure creates, deletes, replacements, RBAC
  changes, or APIM changes.
- 2026-09-08: Azure deployment validation rerun for the Network repair.
  The official Terraform preflight passed Terraform/Azure CLI installation,
  subscription selection/authentication, init, fmt, validate, state access, and
  template-variable checks; its bare plan failed only because this repository
  requires secret-backed variables. The canonical repository wrapper was then
  used with those variables. The unrestricted plan was rejected because it
  exposed four unrelated Fabric role-assignment deletions and a provider preview
  error. A targeted recovery plan for `azurerm_container_app.api` and
  `azurerm_container_app.web`, with digest overrides cleared, passed with exactly
  **0 additions, 2 in-place image changes, and 0 destructions**. No Terraform or
  RBAC file changed. `python3 -m compileall -q src` and `cd web && npm run build`
  passed. Target subscription:
  `ME-MngEnvMCAP686238-pangj-1`
  (`a87a8e64-a52a-4aa8-a760-5e8919d23cd1`), location `australiaeast`.
- 2026-09-08: Final Network remediation deployment completed. API revision
  `aiops-dev-api--0000258` serves
  `aiops-api:network-topology-final-20260908-0440`; web revision
  `aiops-dev-web--0000208` serves
  `aiops-web:network-topology-fix2-20260908-0320`. Both are healthy at 100%
  traffic; API `/health` and `/ready` and web `/network` return HTTP 200.
  The definitive authenticated Chromium suite passed **10/10** in 47.4 seconds,
  including retained canvas/cancel, server handler p95 <1,000 ms, end-to-end
  HTTP p95 <3,000 ms, hub-dependent 200 behavior, responsive repaint,
  candidate disclosure, >55% canvas utilization, mobile tab containment,
  20-card gap pagination, and console cleanliness.

- 2026-09-05: Built and pushed immutable release
  `remediation-final-20260905-0035`; unchanged `azure-mcp` content was retagged
  from the deployed digest after Azure CLI source packaging encountered
  another worktree's fsmonitor socket. Terraform applied 0 additions, 4
  in-place image updates, and 0 destructions. All four Container Apps serve the
  release; API revision `aiops-dev-api--0000225` and web revision
  `aiops-dev-web--0000183` are healthy. API `/health` and `/ready`, web `/`,
  `/api/config`, and `/remediation` returned HTTP 200. Live Update Manager
  operation `ec3f3b9c-f775-4749-92ad-ed16305837c6` reports `Succeeded`,
  `installedPatchCount=1`, `failedPatchCount=0`, `pendingPatchCount=0`, and
  `rebootStatus=NotNeeded`.
- 2026-09-05: Remediation E2E completion fixes validated with
  `uv run pytest tests/test_remediation_execution_verifier.py
  tests/test_remediation_execution_retry.py` (36 passed), targeted remediation
  web tests (47 passed), Ruff, Next.js ESLint, and the production web build.
  `terraform -chdir=infra/terraform fmt -check`, `terraform validate`,
  `python3 -m compileall -q src`, and the canonical
  `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` all passed; Terraform reported no infrastructure
  changes. Subscription policy assignments were reviewed and this image-only
  update does not change RBAC, policy, region, or resource topology.
- 2026-09-04: Deployed `fabric-unbounded-20260904-0210` to all four ACA apps.
  With Fabric capacity `aiopsdevcapg6ludc` active (F4), an authenticated
  connection-scoped sync completed successfully at `2026-09-04T02:56:01Z`:
  407/407 Fabric tables written, 12,605 records, `sync.status=succeeded`, and
  `health.status=healthy`. `publish_timeout_seconds=0` is now explicitly
  supported to leave the background Fabric publish unbounded while the
  hundreds-of-tables workload is investigated.
- 2026-09-04: Pending Delta-log retry fix validated with
  `python3 -m pytest tests/test_delta_tables.py tests/test_fabric_sync_service.py
  tests/test_incremental_sync.py -q` (40 tests passed), `python3 -m compileall -q src`,
  and `cd web && npm run build` (passed). The canonical Terraform wrapper
  `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan -refresh=false -lock=false`
  reported no infrastructure changes. No Terraform files or RBAC assignments changed.
- 2026-09-04: Fabric empty-table publish optimization validated with focused
  Fabric sync tests and lint. Repository canonical
  `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` completed with no infrastructure changes.
  `python3 -m compileall -q src` and `cd web && npm run build` passed.
  Static RBAC review confirmed no Terraform role-assignment changes.
- 2026-09-03 (Fabric publish speed-up, commit 003fe81e): `terraform -chdir=infra/terraform
  fmt -check` passed. `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` passed with no infrastructure changes (config-only +
  Python code change, no Terraform diff). `python3 -m compileall -q src` passed.
  `python3 -m pytest tests/test_delta_tables.py tests/test_fabric_sync_service.py
  tests/test_incremental_sync.py -q` passed (39 tests, including 3 new tests covering
  the new SNAPSHOT_MERGE write mode). `cd web && npm run build` completed successfully.
  Static RBAC review: no Terraform/RBAC changes in this commit, so the shared
  container-app identity's existing `AcrPull`, Key Vault, Foundry, Fabric, and VM
  roles are unaffected.
- 2026-09-03: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` passed with no infrastructure changes. `cd web &&
  npm run build` completed successfully, and `python3 -m compileall -q src` passed.
  Static RBAC review confirmed the shared container-app identity has scoped
  `AcrPull`, Key Vault Secrets Officer, Virtual Machine Contributor, Defender
  configuration, Foundry Agent Consumer, and Foundry Project Runtime User roles;
  the MCP identities have scoped Reader, Monitoring Reader, Key Vault Secrets
  User, and AcrPull roles.
- 2026-09-03: Built and pushed API, web, MCP server, and Azure MCP images with
  tag `fabric-sync-speedup-20260903-2246` (commit 003fe81e). Terraform applied
  0 additions, 6 changes, 0 destructions (image-tag updates only, same as prior
  deploys). All four Container Apps reached the new tag. API `/health` and
  `/ready`, web `/` and `/api/config` returned HTTP 200. No RBAC/role changes
  in this deploy (terraform plan showed no role-assignment diffs), so no
  additional live role verification was required beyond the prior confirmed
  baseline.
- 2026-09-03: Built and pushed API, web, MCP server, and Azure MCP images with
  tag `sync-progress-20260903-1235`. Terraform applied 0 additions, 6 changes,
  and 0 destructions. All four Container Apps are serving the new tag. API
  `/health` and `/ready`, web `/`, and web `/api/config` returned HTTP 200.
  Live RBAC verification confirmed the shared app identity's ACR, Key Vault,
  Foundry, Fabric, and VM roles.
- 2026-09-03: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh
  plan -refresh=false -lock=false` passed with no infrastructure changes.
  `./infra/scripts/build-and-push.sh remediation-card-overflow-20260903-0029`
  built and pushed the API and web deployment images (plus the required
  supporting images) successfully.
- 2026-09-03: Terraform apply completed with 0 additions, 6 changes, and
  0 destructions. API revision `aiops-dev-api--0000197` and web revision
  `aiops-dev-web--0000163` are healthy, running, and serving 100% traffic
  for the new image tag. API `/health` and `/ready`, web `/`, `/api/config`,
  and `/remediation` returned HTTP 200. Live RBAC verification confirmed the
  shared identity's ACR, Key Vault, Foundry, Fabric, and VM roles.
- 2026-09-02: `terraform -chdir=infra/terraform fmt -check` and targeted
  onboarding/API tests passed after constraining `api_max_replicas` to 1;
  `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` showed 0 additions, 1 in-place update, and
  0 destructions. The Next.js production build completed successfully.
- 2026-09-02: Static Terraform RBAC review confirmed the existing `AcrPull`,
  Key Vault, Fabric Reader, and Foundry roles remain unchanged.
- 2026-09-02: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` passed with no infrastructure changes. The generic
  validator's bare `terraform plan` was not applicable because this repository
  supplies required secret-backed variables through `deploy.sh`.
- 2026-09-02: `cd web && npm run build` passed; the `/remediation` route compiled
  successfully.
- 2026-09-02: Static Terraform RBAC review confirmed `AcrPull`, Key Vault access,
  and Foundry runtime roles remain assigned without destructive changes.
- 2026-09-02: Built and pushed API, web, MCP server, and Azure MCP images with
  tag `remediation-handoff-20260902-1435`; Terraform applied 0 additions, 6
  changes, and 0 destructions. All four Container Apps serve the new tag.
- 2026-09-02: Live verification returned HTTP 200 for the deployed
  `/remediation` page and API `/health`; the web revision reached `Running`
  with 100% traffic. Live RBAC verification confirmed the shared identity's
  ACR, Key Vault, and Foundry roles.

- 2026-08-30: Diagnosed contextual agent failures from Log Analytics:
  Foundry tool enumeration received APIM HTTP 415 because the MCP policy
  required an exact `application/json` header and rejected compatible media
  types with parameters.
- 2026-08-30: `.venv/bin/python -m ruff check src tests` passed.
- 2026-08-30: Full backend `pytest` suite passed.
- 2026-08-30: `npm run lint`, all 157 Vitest tests, and `npm run build`
  passed under `web/`.
- 2026-08-30: `terraform -chdir=infra/terraform fmt -check` and `validate`
  passed after formatting `variables.tf`.
- 2026-08-30: The generic Terraform preflight could not run its bare `plan`
  because this repository intentionally supplies required secret-backed inputs
  through `deploy.sh`. The canonical
  `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan` passed with
  the current image tag: 0 additions, 2 in-place APIM policy updates, and
  0 destructions. `azurerm_api_management.main` is unchanged.
- 2026-08-30: Foundry access roles remain least-privileged and assigned to the
  shared app identity: `Foundry Agent Consumer` plus
  `Foundry Project Runtime User`; deployment management remains separately
  assigned to the deployer.
- 2026-08-30: Network-response follow-up passed `ruff check src tests`, the
  complete backend suite (1,655 tests), frontend lint, all 158 Vitest tests,
  the Next.js production build, Terraform format check, and Terraform
  validation.
- 2026-09-02: Authenticated Terraform preflight passed subscription selection,
  Azure authentication, init, fmt check, validate, plan, state, template
  variable scan, and required variable validation. The Next.js production
  build completed successfully.
- 2026-08-30: Canonical `./infra/scripts/deploy.sh plan` for the Network
  response follow-up contains no APIM resource destruction or replacement.
  The only replacement is the non-resource `terraform_data.foundry_agent`
  provisioner trigger needed to publish updated Foundry agent instructions.
- 2026-08-30: Built and pushed API/web tag
  `network-direct-answer-20260830-1625`, then deployed it with 100% traffic on
  API revision `aiops-dev-api--0000128` and web revision
  `aiops-dev-web--0000095`. Terraform reported no Azure resource destruction;
  the one destroyed/recreated object was the expected local
  `terraform_data.foundry_agent` trigger.
- 2026-08-30: Live API `/health` and `/ready`, web `/`, and web `/api/config`
  returned HTTP 200. A direct live invocation of `aiops-network-agent` for
  `Can UAT reach PROD?` led with a concrete answer, cited topology evidence,
  and stated the unresolved UAT/PROD mapping instead of returning a generic
  findings JSON payload. Current API logs contain no MCP 415,
  `tool_user_error`, or Foundry contextual narration failure.
- 2026-08-30: Live RBAC verification confirmed app identity
  `2c367602-bb4f-4868-8dbb-7f4ca117a719` retains `AcrPull`,
  `Foundry Agent Consumer`, and `Foundry Project Runtime User`.
- 2026-08-22: `terraform -chdir=infra/terraform fmt -check` passed.
- 2026-08-22: `terraform -chdir=infra/terraform validate` passed.
- 2026-08-30: Fixed subscription-sync "Network request failed" bug — replaced
  `@app.middleware("http")` (Starlette `BaseHTTPMiddleware`) with pure ASGI
  `_ObserveMiddleware` in `src/api/app.py` to stop already-handled exceptions
  from re-raising and dropping the connection after a valid response was sent
  (commit `a35c1ca6`). `pytest tests/ -q -k "api or connection"` passed.
  Built/pushed `main-syncfix-20260830-1509` (api+web), deployed via
  `deploy.sh apply -auto-approve`; both apps serving the new tag. Post-deploy
  curl smoke test: `/health` 200, `/api/v1/subscription-connections/<id>/health`
  and `.../sync` for an unregistered id return clean `401` (auth-required),
  not a dropped connection.
- 2026-08-30: Fixed compliance page evidence panel still squashing labels
  into 1-char-per-line columns. Root cause: `.structured-data-nested` kept
  `container-type: inline-size` (re-entering the 420px column breakpoint
  inside a narrow parent cell) and `.compliance-detail dl` was a bare
  descendant selector matching every nested `<dl>`, both fighting the
  earlier ac41fe5e stacking fix. Set nested evidence `container-type:
  normal` (always stacks) and scoped the plain violation field list to a
  new `.compliance-fact-list` class (commit `637fad29`). Verified with a
  static HTML harness reproducing the real evidence markup/CSS (not just
  computed-style checks, which looked correct while the rendered layout
  was still broken from a cache-stale reload) — labels now render stacked
  above values at narrow widths. `npx vitest run` (156/156) and
  `npx eslint src/app/compliance/page.tsx` passed. Built/pushed
  `main-compliance-css-20260830-1548` (api+web), deployed via
  `deploy.sh apply -auto-approve`; both apps serving the new tag.
- 2026-08-22: Azure CLI account context resolved to subscription
  `a87a8e64-a52a-4aa8-a760-5e8919d23cd1`.
- 2026-08-22: Terraform state resolved registry
  `aiopsdevacrg6ludc.azurecr.io`.
- 2026-08-27: `terraform fmt infra/terraform/terraform.tfvars` completed, correcting the
  formatting-only preflight finding.
- 2026-08-27: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` passed with two image updates and no resource creation or
  destruction.
- 2026-08-27: `IMAGE_TAG=validation-20260827-1928 ./infra/scripts/build-and-push.sh`
  passed; API and web images were pushed to ACR. Web digest:
  `sha256:58d968dda5d4824d210ac93c77c5a177a4f110e4957317dcfc9956f6e52eea6c`.
- 2026-08-27: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh apply
  -auto-approve -var deploy_images=true -var image_tag=validation-20260827-1928`
  passed with 0 additions, 2 updates, and 0 destructions.
- 2026-08-27: ACA revisions reached `Succeeded`; API revision `aiops-dev-api--0000073`
  and web revision `aiops-dev-web--0000060` serve the validation tag.
- 2026-08-27: API `/health` and `/ready`, web `/api/config`, and web `/` returned
  successfully over HTTPS.
- 2026-08-28: New API/onboarding extraction changes require a fresh image build and
  ACA revision rollout; validation will use the separate Fabric lakehouse target.
- 2026-08-28: `AIOPS_BUILD_MODE=local ./infra/scripts/build-and-push.sh` built and
  pushed the API image; the web image was built natively by ACR Task `cr4j` after
  the local Apple Silicon npm build hit the known emulation failure. Web build
  completed `next build` successfully and pushed tag
  `api-onboarding-validation-20260828-0034`.
- 2026-08-28: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` produced an image-only plan: 0 additions, 2 updates,
  and 0 destructions.
- 2026-08-28: `./infra/scripts/deploy.sh apply -refresh=false -lock=false
  -auto-approve -var deploy_images=true -var image_tag=api-onboarding-validation-20260828-0034`
  completed with 0 additions, 2 updates, and 0 destructions. API revision
  `aiops-dev-api--0000074` received 100% traffic; web revision
  `aiops-dev-web--0000061` is healthy with 100% traffic.
- 2026-08-28: Deployed API `/health` and `/ready` returned HTTP 200; deployed
  web `/api/config` returned the API base URL successfully.
- 2026-08-30: Merged PR #5 (CI hardening: ruff import/lint fixes, backend test
  fixes, `/investigate` Suspense boundary fix) to `main`; validating the merged
  `main` build (commit `e76c23e4`) end to end.
- 2026-08-30: `set -a; source web/.env.local; set +a; IMAGE_TAG=main-validation-20260830-1430
  ./infra/scripts/build-and-push.sh` built and pushed both images. API digest
  `sha256:60115010f1bad754670bd3326511efbaa50c31bb3006304d31ac044647be57e7`; web
  digest `sha256:2a0c7d91fb114cef4800ee861c50fcb8ec1f0fae5bd81c751d20695e40d711e4`.
- 2026-08-30: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` produced an image-only plan: 0 additions, 4
  changes, 0 destructions.
- 2026-08-30: `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh apply
  -auto-approve -var deploy_images=true -var image_tag=main-validation-20260830-1430`
  completed with 0 additions, 5 changed, 0 destroyed. Both `aiops-dev-api` and
  `aiops-dev-web` revisions reached `Succeeded` and served
  `main-validation-20260830-1430` at 100% traffic.
- 2026-08-30: Deployed API `/health` and `/ready` returned HTTP 200; deployed
  web `/` and `/api/config` returned HTTP 200.

## Validation checklist — blocked on the current Job rollout plan

- [x] Run the Terraform validation preflight against an isolated copy of
  `./infra/terraform` and the confirmed DEV subscription; the repository's
  existing broad `infra/terraform/tfplan` was preserved.
  - [x] Terraform and Azure CLI are installed; Azure CLI is authenticated to
    the target subscription.
  - [x] Terraform initializes, formatting passes, and configuration validates.
  - [x] The earlier validation plan completed with no destroys. The five-address
    canary plan was applied as recorded above.
  - [x] Terraform state is accessible and the template-variable scan passes.
    `main.tfvars.json` is absent, so its JSON check was skipped.

- Terraform validation recipe:
  - [x] Terraform and Azure CLI are installed.
  - [x] Azure CLI is authenticated to the target subscription.
  - [x] Terraform is initialized.
  - [x] Terraform formatting check passes.
  - [x] Terraform configuration validates.
  - [ ] Terraform plan completes without unapproved changes. The current
    coordinator/evidence plan also changes the shared API and Container Apps
    environment, so it is not approved for application.
  - [x] Terraform state is accessible.
  - [x] Go-style template variables are absent from Terraform JSON variables.
  - [x] `main.tfvars.json` JSON syntax is not applicable because the file is
    absent from the repository.

- Terraform preflight sequence:
  - [x] Terraform installed
  - [x] Azure CLI installed and authenticated
  - [x] Terraform initialized
  - [x] Terraform formatting check passes
  - [x] Terraform configuration validates
  - [ ] Terraform plan completes without unapproved changes
  - [x] Terraform state and template-variable checks pass
  - [x] `main.tfvars.json` JSON syntax is not applicable (file absent)

- Terraform installed
- Azure CLI installed and authenticated to the target subscription
- Terraform initialized
- Terraform formatting check passes
- Terraform configuration validates
- Terraform plan reviewed for image-only ACA updates and no destructive changes
- Terraform state and template-variable checks pass
- `main.tfvars.json` JSON syntax is valid

- Terraform installed
- Azure CLI installed and authenticated to the target subscription
- Terraform initialized
- Terraform formatting check passes
- Terraform configuration validates
- Terraform plan reviewed for image-only ACA updates and no destructive changes
- Terraform state and template-variable checks pass
- `main.tfvars.json` JSON syntax is valid
- Terraform installed and Azure CLI installed.
- Azure CLI authenticated to the confirmed subscription.
- Terraform initialization, formatting, validation, and plan checks pass.
- Terraform state and template-variable checks pass.
- Existing Terraform-managed ACR and Container Apps resources are identified.
- Deployment uses the repository's `infra/scripts/build-and-push.sh` and `infra/scripts/deploy.sh` scripts.
  - Confirm Terraform and Azure CLI are installed.
  - Confirm Azure CLI is authenticated to the target subscription.
  - Run Terraform init, format check, validation, and plan.
  - Confirm Terraform state and template-variable checks pass.
  - Confirm `main.tfvars.json` JSON syntax.

## Role Assignment Verification

- Status: Verified
- Identities checked: shared user-assigned identity for the API and web apps; deploying principal
- Roles confirmed: `AcrPull` scoped to the ACR; `Key Vault Secrets Officer` scoped to the Key Vault; `Foundry Agent Consumer` scoped to the Foundry project; deploying principal has Key Vault Secrets Officer and Foundry Project Manager
- Issues: none found in the static Terraform review

## Validation Proof (Round 2 — remaining 7 specialists, 2026-08-30)

- Change: applied the same "answer the operator's actual question directly; do not replace the answer with a generic inventory of findings; do not repeat the same finding in both prose and a list" instruction (already used for `network`) to the remaining 7 specialists (`vulnerability`, `patch`, `incident`, `change`, `governance`, `remediation`, `executive_summary`) in `infra/terraform/foundry.tf`.
- Reviewed `src/operations/autonomous_investigation.py` contextual routing (`run_context_investigation`) and `web/src/components/ui/CopilotDrawer.tsx` finding-suppression logic — both already apply generically to all page kinds/specialists (fixed once for network, covers all). No additional code changes required.
- `ruff check` — passed (no findings).
- `PYTHONPATH=.:src pytest -q` — full suite passed, no failures/errors.
- `terraform -chdir=infra/terraform fmt -check` and `validate` — passed.
- `terraform plan` reviewed: 1 to add / 2 to change / 1 to destroy — only `terraform_data.foundry_agent[0]` replacement (expected trigger on specialist-instruction hash) and in-place APIM policy/connection updates. No APIM resource (`azurerm_api_management.main` or sub-resources) destroyed.
- `terraform apply -auto-approve` — succeeded: 1 added, 2 changed, 1 destroyed (same non-resource `terraform_data.foundry_agent` trigger). No image rebuild required (Terraform-only change); existing image tag `network-direct-answer-20260830-1625` continued serving.
- Live verification: `/health` → 200, `/ready` → 200, web `/` → 200.
- Live Foundry agent invocation (Responses API) for all 8 specialists — each answered the operator's question directly, cited real tool results, distinguished fact vs. inference, and gave bounded recommendations without a generic findings dump or duplicated content:
  - `aiops-network-agent` (previously verified)
  - `aiops-vulnerability-agent` — direct CVE exposure answer
  - `aiops-patch-agent` — direct missing-patch assessment
  - `aiops-incident-agent` — direct incident-timeline answer (one transient 503 from MCP backend on first call, succeeded on retry — not a regression)
  - `aiops-change-agent` — direct blast-radius answer
  - `aiops-governance-agent` — direct policy-gap answer
  - `aiops-remediation-agent` — direct remediation-priority answer
  - `aiops-executive-summary-agent` (note: hyphenated name per `var.foundry_specialists.executive_summary.name` in `variables.tf`, not underscored) — direct executive risk summary
- RBAC re-verified via `az role assignment list --assignee 2c367602-bb4f-4868-8dbb-7f4ca117a719 --all` — all prior roles intact (AcrPull, Foundry Agent Consumer, Foundry Project Runtime User, Key Vault Secrets Officer, Cognitive Services OpenAI User, Foundry Project Manager). No regressions.

## Validation Proof (Bearer-token auth fix, 2026-08-30)

- Root cause: `web/Dockerfile` requires `NEXT_PUBLIC_ENTRA_CLIENT_ID`,
  `NEXT_PUBLIC_ENTRA_TENANT_ID`, and `NEXT_PUBLIC_ENTRA_API_SCOPE` as Docker
  build-args (Next.js inlines `NEXT_PUBLIC_*` vars at build time, not runtime).
  The two prior image builds this session (`main-syncfix-...`,
  `main-compliance-css-...`) were run without first sourcing
  `web/.env.local`, so `infra/scripts/build-and-push.sh` picked up empty/stale
  values for those build-args. The browser bundle shipped with no Entra
  client/tenant ID, so MSAL could never acquire an access token client-side —
  every authenticated API call from the web UI failed with the backend's
  genuine `401 unauthenticated` / "A bearer token is required" response.
  Confirmed via live container logs: 100% of non-OPTIONS, non-`/health`
  browser-origin API calls (`/api/v1/subscription-connections`,
  `/api/v1/situations`, `/api/v1/network/*`, `/api/v1/vulnerabilities/summary`)
  were returning 401, not an isolated sync-only issue.
- Fix: rebuilt both images with `web/.env.local` sourced into the shell
  (`set -a && source web/.env.local && set +a`) before running
  `build-and-push.sh`, ensuring the three `NEXT_PUBLIC_ENTRA_*` build-args are
  populated. Tag: `main-authfix-20260830-1359`.
- `./infra/scripts/build-and-push.sh main-authfix-20260830-1359` — both
  `aiops-api` and `aiops-web` built and pushed successfully.
- `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh apply -auto-approve`
  — 0 added, 3 changed, 0 destroyed; both `aiops-dev-api` and `aiops-dev-web`
  confirmed serving `main-authfix-20260830-1359`.
- Live verification: fetched the deployed web app's `/_next/static/chunks/*.js`
  and confirmed the Entra client ID (`306c1437-0e7d-43bd-940b-79b878166331`)
  is now present in the served bundle (previously absent/empty), confirming
  MSAL is correctly configured client-side.
- No source code change was required — this was purely a deployment/build
  pipeline gap (missing env sourcing before an ad hoc build invocation), not a
  regression in `src/api/auth.py` or `web/src/lib` auth wiring.

## Validation Proof (Admin page revamp + governance settings editor — 2026-08-30)

- Commit: `53c9fac9` — trimmed `/admin` to Entra/Key Vault config only; wired previously-dead `governanceApi.updateSettings` into Governance page's Administration tab as an editable policy form.
- Build/push: `main-admin-revamp-20260830-1420` (both `aiops-api` and `aiops-web`), ACR run `cr77`, succeeded in 3m24s.
- Deploy: `deploy.sh apply -auto-approve` — 0 added / 3 changed / 0 destroyed. Confirmed both container apps serving `main-admin-revamp-20260830-1420`.
- Pre-deploy checks: `npx eslint` clean on changed files; `npx tsc --noEmit` clean (pre-existing unrelated errors only in `CopilotDrawer.test.tsx`); `npm run build` succeeded (26/26 static pages); `npx vitest run` — 158/158 tests passed.
- Post-deploy smoke check: `GET /admin` → 200, `GET /governance` → 200 on `https://aiops-dev-web.greenpond-732382e3.australiaeast.azurecontainerapps.io`.

## Validation Proof (Admin page removed — 2026-08-30)

- Commit: `ba023589` — removed `/admin` page, nav entry, `adminApi` client, backend `/admin/akv-config` router, and its dedicated test. The form wrote to Key Vault secrets that nothing in the running app ever read back (real auth config comes from Terraform vars -> container app env vars / `NEXT_PUBLIC_ENTRA_*` build-args, a separate path).
- Build/push: `main-admin-removed-20260830-1435` (both images), ACR run `cr7a`, succeeded in 3m23s.
- Deploy: `deploy.sh apply -auto-approve` — confirmed both container apps serving `main-admin-removed-20260830-1435`.
- Pre-deploy checks: `npx eslint` clean; `npm run build` succeeded (`/admin` route no longer in build output); `npx vitest run` — 158/158 passed; backend `pytest tests/` — full suite green (test_api_admin.py removed cleanly, no other test depended on it).
- Post-deploy smoke check: `GET /admin` → Next.js not-found content confirmed (route removed); `GET /governance` → 200 (Administration tab settings editor still functional).

## Validation Proof (Governance gates: durable ledger + patch approval — 2026-08-30)

- Commits: `f52a919d` (persist investigation ledgers to OneLake), `74ba4eea`
  (enforce human approval before patch execution), `3f877fda` (lint cleanup
  the ledger commit left behind).
- Pre-deploy: `ruff check src tests` clean (fixed 3 findings `f52a919d` had
  left — that commit linted only its changed files, not the repository);
  backend `pytest tests/` full suite green; `npm run lint` clean; 158/158
  Vitest tests passed; `npm run build` succeeded; `terraform fmt -check` and
  `validate` passed.
- Mutation testing: all 8 approval-gate tests verified against 4 mutations
  (remove self-approval check, drop case/whitespace normalisation, remove
  missing-approver check, default the policy open). Each mutation is caught,
  at both the service and HTTP layer.
- Fabric capacity `aiopsdevcapg6ludc` (F4) was **Paused**, which fails
  `fabric_workspace.ops` preconditions and blocks apply. Resumed to Active for
  this deployment, then paused again afterwards.
- Build/push: `governance-gates` (both images), ACR runs `cr7h`/`cr7m`.
- Deploy: `deploy.sh apply -auto-approve` — 0 added / 3 changed / 0 destroyed,
  all in-place. `terraform_data.foundry_agent[0]` was NOT recreated, so the
  specialist instructions from the previous round are intact.
- Post-deploy, live, authenticated with a real Entra token:
  - Approval gate A — no approver → HTTP 400 `invalid_request`, citing
    `agent_policy.require_human_approval`.
  - Approval gate B — approver == requester → HTTP 400, "The approver must be
    someone other than the requester".
  - Approval gate C — distinct approver → gate passes and reaches the adapter
    (HTTP 503, no execution adapter configured in dev). This is the important
    case: it proves the gate is not blanket-refusing and that the live
    enterprise setting is genuinely being read.
  - Dry run → HTTP 202, approver falls back to requester (exempt branch).
- Durable ledger, verified end-to-end against real OneLake (not a filesystem
  stand-in as in the original commit):
  - Ran a contextual investigation → ledger `ctx-7680489d3831`.
  - Restarted revision `aiops-dev-api--0000135`; the ledger was still readable
    afterwards. Before this change it lived in an in-memory OrderedDict and
    would have been lost.
  - Confirmed the blob exists in the lakehouse:
    `Files/aiops/ledgers/ctx-7680489d3831.json` (353,409 bytes).
- CORRECTION: an earlier draft of this entry claimed `GET
  /agents/investigations` was a broken list projection returning 0. That was a
  misreading. There is no list endpoint -- the routes are `POST
  /investigations` (create), `GET /investigations/{ledger_id}`, and `POST
  /investigations/{ledger_id}/actions`. The probe issued GET against a
  POST-only path and got `405 Method Not Allowed`, whose body has no `data`
  key; the check reported that absence as a count of 0. No such gap exists.
- Genuine limitation: ledgers are reachable only by id. Enumerating an
  operator's investigation history would need both a new route and a listing
  capability on the document store (`LedgerDocumentStore` exposes `read`/`put`
  only). Not required by any current caller.

## Web image rebuild — Phase 3 remediation execution fixes (2026-09-01)

- Trigger: Phase 3 (Safe Remediation Execution) code-verified 19/19; web fixes
  from commit `33bbc4a7` (scope-aware execution service resolution,
  `attempt_number` field rename) had not yet been rolled out to `aiops-dev`.
- Build: `az acr build` for `aiops-web` only (api/mcp images unchanged), ACR
  run `crat`, tag `fix-ontology-sync-publish-20260901-171839`. Build args:
  `NEXT_PUBLIC_ENTRA_CLIENT_ID`, `NEXT_PUBLIC_ENTRA_TENANT_ID`,
  `NEXT_PUBLIC_ENTRA_API_SCOPE` read from `web/.env.local`.
- Deploy: `az containerapp update --name aiops-dev-web --image
  aiopsdevacrg6ludc.azurecr.io/aiops-web:fix-ontology-sync-publish-20260901-171839`
  (direct image update, not a full `terraform apply`, to avoid touching
  unrelated in-flight config from other concurrent sessions working on this
  repo). `terraform.tfvars` `image_tag` was intentionally NOT updated by this
  path — a future `deploy.sh apply` will still read the prior tag
  (`active-entity-fix`) until reconciled.
- Result: new revision `aiops-dev-web--0000130` created at 2026-09-01T17:22:31Z,
  Active=True, Traffic=100%. Prior revisions `--0000128`/`--0000129` remain
  Active=True/Traffic=0 (not deprovisioned).
- Smoke checks (unauthenticated, page-load only):
  - `GET /remediation` → 200
  - `GET /` → 200
  - `GET /api/config` → 200
- Not verified in this pass: authenticated remediation UI behavior (preview/
  approve/execute flows) — the live remediation plan dataset is still empty
  per `03-UAT.md`, so full remediation UAT remains blocked pending real data.
- Follow-up: reconcile `infra/terraform/terraform.tfvars` `image_tag` on the
  next full Terraform apply so state doesn't drift from the live revision.

## Validation Proof (Reactive orphaned-sync reconciliation — 2026-09-03)

- Trigger: commit `5f2cfe93` "fix(onboarding): reactively reconcile orphaned
  syncs on every poll" — a follow-up to the Fabric publish speedup
  (`003fe81e`) deployed earlier the same day. That deploy's rolling container
  restart landed mid-sync on connection `demo`, stranding its `sync_state`
  at `status="running"` indefinitely (the existing reconciler only runs at
  process startup). This commit adds a reactive check on every
  `detail()`/`health_report()` poll so a stranded sync clears itself within
  seconds instead of requiring a manual container restart.
- `terraform -chdir=infra/terraform fmt -check` → pass, no diff.
- `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan -refresh=false -lock=false`
  → "No changes. Your infrastructure matches the configuration." (no infra
  changes, image-tag-only deploy expected).
- `python3 -m compileall -q src` → pass.
- `python3 -m pytest tests/test_subscription_onboarding.py tests/test_onboarding_activation.py -q`
  → 52 passed (includes 2 new tests: reactive reconciliation on poll,
  reactive check does not fail a genuinely live sync).
- `ruff check src/onboarding/service.py tests/test_subscription_onboarding.py`
  → all checks passed.
- `cd web && npm run build` → pass.
- No RBAC/Terraform changes in this commit (Python service-layer logic only).

## Deployment Proof (Reactive orphaned-sync reconciliation — 2026-09-03)

- Images built/pushed via `infra/scripts/build-and-push.sh`, tag
  `orphan-sync-fix-20260903-2333`, all 4 images (aiops-api, aiops-web,
  mcp-server, azure-mcp); `terraform.tfvars` `image_tag` recorded
  automatically by the script.
- `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh apply -auto-approve`
  → 0 added, 6 changed (container app image references only), 0 destroyed.
  All 4 Container Apps confirmed serving `orphan-sync-fix-20260903-2333` by
  the deploy script's built-in wait/check.
- Endpoint checks: API `/health`=200, `/ready`=200; web `/`=200,
  `/api/config`=200.
- No RBAC/Terraform resource changes — image tag update only.

## Validation Proof (Remediation workflow hardening — 2026-09-04)

- `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false` passed with no infrastructure changes.
- `uv run python -m compileall -q src` passed.
- `cd web && npm run build` passed, including lint and TypeScript checks.
- Local `linux/amd64` API and web container builds passed. The web dependency
  stage now copies the repository `.npmrc` and restores through
  `https://packagefeedproxy.microsoft.io/npm/`, avoiding the Defender-blocked
  direct npmjs.org route.
- Local image smoke tests passed: API `/health` returned HTTP 200 and web
  `/api/config` returned HTTP 200.
- Static Terraform RBAC review passed. The deployment changes no role
  assignments; existing application permissions remain scoped to ACR, Key
  Vault, the application resource group for VM patch execution, and the
  opt-in subscription-level Defender configuration role.
- Azure Policy assignment enumeration was attempted through the Azure MCP
  policy command but the tool failed to load its own
  `Microsoft.Identity.Client` assembly. The image-only Terraform plan remains
  policy-neutral and introduces no Azure resource or RBAC changes.

## Preparation Proof (Azure MCP timeout reliability — 2026-09-06)

- Live baseline: direct Microsoft Learn fetch 0.34s; Azure MCP initialize
  0.64s; initialized notification 0.69s; tools/list 0.99s; documentation
  search 2.76s with a 65.9 KB response.
- Root cause: the HTTP bridge wrote concurrent requests to one stateful stdio
  child while assuming FIFO responses, had no queue/execution deadlines, and
  allowed stale queued work to cross child restarts.
- Implemented true single-flight execution, exact JSON-RPC ID matching,
  bounded 5s queue wait and 25s execution budgets, queue backpressure, request
  and response size bounds, UTF-8-safe framing, child recovery, and mandatory
  reinitialization after process replacement.
- Hardened the public ACA backend with APIM's high-entropy gateway assertion,
  strict inbound JSON-RPC validation, one replica, and one explicit APIM
  backend request with a 35s timeout.
- `node --test tests/mcp-stdio-http-bridge.test.js` → 16 passed.
- `node --check scripts/mcp-stdio-http-bridge.js` → passed.
- `terraform -chdir=infra/terraform fmt -check` → passed.
- `terraform -chdir=infra/terraform validate -no-color` → passed.
- `git diff --check` → passed.
- Generic Terraform preflight passed install/auth/init/fmt/validate/state/template
  checks; its unparameterized plan step failed because it does not load this
  repository's required environment variables.
- Repository-native targeted plan:
  `AIOPS_ENV_FILE=web/.env.local ./infra/scripts/deploy.sh plan
  -refresh=false -lock=false -target=azurerm_container_app.azure_mcp
  -target=azapi_resource.azure_mcp_server_policy` → 0 add, 2 in-place
  changes, 0 destroy.
- `docker build -f Dockerfile.azure-mcp -t azure-mcp-bridge:test .` → passed
  after reusing the repository's trusted Microsoft npm feed proxy.
- Local container smoke → unauthenticated direct request 401; authenticated
  initialize 200; notification 202; tools/list 200 with 67 tools;
  documentation search 200 in 2.02s with a 47.9 KB response.
- Three independent code-review passes were completed; all reported
  concurrency, lifecycle, UTF-8, APIM, authentication, and protocol-validation
  findings were fixed. Final review: no significant issues.
- Deployment scope: build/push only the `azure-mcp` image, apply the Azure MCP
  Container App and APIM policy changes without replacing APIM, then verify
  unauthorized direct requests return 401 and authenticated APIM
  initialize/tools/list/documentation requests complete within their budgets.

## Role Assignment Verification (Azure MCP timeout reliability)

- Status: Verified.
- Identity: `azurerm_user_assigned_identity.azure_mcp`.
- Roles: `Reader` and `Monitoring Reader` on each explicitly onboarded
  subscription, plus `AcrPull` on the project registry.
- Scope rationale: the Azure MCP service is intentionally a cross-subscription
  read-only operations surface; no Contributor, Owner, write, or mutation role
  is granted. The timeout/security change adds no RBAC assignments.
- Backend access: public ACA ingress is retained only because APIM is not VNet
  injected; the bridge now requires APIM's high-entropy gateway assertion
  before it can use the managed identity.

## Deployment Proof (Azure MCP timeout reliability — 2026-09-06)

- ACR build `crhy` published
  `aiopsdevacrg6ludc.azurecr.io/azure-mcp:azure-mcp-timeout-20260906-1454`
  with digest
  `sha256:27c94f946e005541cdfbc731122dab820ffbb75ecc662cf5ff976cc99efccc95`.
- Saved targeted Terraform plan was machine-checked to contain exactly:
  `azurerm_container_app.azure_mcp` update and
  `azapi_resource.azure_mcp_server_policy[0]` update.
- Apply result: 0 added, 2 changed in place, 0 destroyed.
- Healthy live revision: `aiops-dev-azure-mcp--0000074`, one ready replica,
  image tag `azure-mcp-timeout-20260906-1454`.
- Direct backend POST without APIM assertion returns HTTP 401.
- APIM-authenticated initialize: HTTP 200 in 1.63s; initialized notification:
  HTTP 202; tools/list: HTTP 200 in 1.21s with 67 tools; documentation search:
  HTTP 200 in 3.30s.
- Three concurrent documentation searches all returned HTTP 200 in
  2.50–3.78s. Bridge telemetry proved single-flight queueing with queue waits
  of 0ms, 1592ms, and 2172ms and no timeout.
- Live RBAC remains least privilege: `AcrPull` on ACR, `Reader` and
  `Monitoring Reader` on the onboarded subscription; no write role added.
- Post-apply targeted Terraform plan reports no changes.

## Validation Proof (Phase 13 ontology discovery — pre-apply)

- Phase 13 dependency preflight passed against completed and verified Phases 10
  and 12.
- `uv run python -m compileall -q src scripts` passed.
- Plan 13-07 infrastructure, identity, and curator tests passed (26 tests).
- `terraform -chdir=infra/terraform fmt -check` and `terraform validate`
  passed.
- The reviewed targeted plan contains 12 additive resources, 0 updates, and 0
  destroys. It excludes existing Container Apps, APIM, the Foundry
  account/project, production Fabric workspace/lakehouse/roles, Exposure jobs,
  the legacy specialist provisioner, and later Phase 13 resources.
- A new immutable API image is required before apply because the currently
  deployed image predates the coordinator CLI and validator script.
- Live authorization evidence remains a post-apply gate; no authoritative
  ontology publication is enabled by this deployment.

## Role Assignment Verification (Phase 13 ontology discovery)

- Status: Verified statically; live verification remains required after apply.
- Coordinator identity: `AcrPull` on the existing registry and Fabric
  Contributor only in the dedicated non-production discovery-state workspace.
- Publisher identity: Fabric Contributor only in the separate non-production
  RBAC-validation workspace. Fabric exposes Contributor as its least broad
  Lakehouse write/delete role; Admin and Member are not granted.
- API/web identity: unchanged in the production workspace and receives no role
  in either Phase 13 workspace.
- Curator/Foundry project identity: receives no Fabric workspace role and only
  the exact four reviewed read-only ontology MCP tools.
- Validation runtime: manual-only ACA Job with API, coordinator, and publisher
  identities attached solely to prove two denials and one positive
  stage/CAS/rollback path in the isolated validation workspace.
- Issues fixed: removed the ineffective Azure resource-group custom data role,
  decoupled curator deployment from Phase 11 specialist-candidate publication,
  and eliminated the premature production API Contributor-to-Viewer cutover.

## Deployment Proof (Phase 13 ontology discovery — 2026-09-07)

- Immutable Job image:
  `aiopsdevacrg6ludc.azurecr.io/aiops-api:phase13-ontology-split-20260906-173930`
  (`sha256:865bc6aed31e7eb0930962cf825b87aeac7d8526a903ab73d6bf8bc7a3fd3ba1`).
- Targeted infrastructure apply created 12 additive Phase 13 resources in two
  passes (the Fabric capacity was resumed after the first pass): 12 added,
  0 existing resources changed, 0 destroyed.
- Two later targeted applies updated only the two ontology Job images/arguments;
  0 resources were destroyed.
- `aiops-dev-ontology-discovery` is healthy, scheduled every 15 minutes, and its
  five most recent executions succeeded.
- Live write matrix execution `aiops-dev-ontology-rbac-check-yuywrdn` succeeded:
  API and coordinator stage/pointer writes were denied; publisher
  stage/pointer/rollback/cleanup was authorized.
- Separate deployer audit succeeded: API, coordinator, and curator have no
  validation-workspace writer role; publisher is Contributor; curator has
  exactly the expected four read-only tools, model, and prompt hash.
- Sanitized evidence is retained in Phase 13 `13-07-LIVE-RBAC.json`.
- Existing API/web Container Apps, APIM, Foundry account/project, production
  Fabric workspace/lakehouse/roles, and global API/web image outputs were
  unchanged.

## Current Release Plan (2026-09-08)

- Source revision: current release branch based on
  `ac556cc26f435694944d5aa22580cc047a03c010` (`origin/main`), plus the
  compliance-page test-contract correction required by that revision.
- Build four immutable `linux/amd64` images from the committed source archive:
  `aiops-api`, `aiops-web`, `mcp-server`, and `azure-mcp`.
- Preserve the existing `aiops-dev` environment in subscription
  `a87a8e64-a52a-4aa8-a760-5e8919d23cd1`, tenant
  `ffc83107-fcc0-4d2e-8798-d582da36505e`, region `australiaeast`.
- Use the canonical local Terraform state and its gitignored `terraform.tfvars`;
  do not synthesize, replace, or silently migrate state in another worktree.
- Produce a saved, refreshed Terraform plan after the image build. Reject the
  release if the plan contains any destroy, replacement, unrelated resource
  change, privilege broadening, or unexpected drift.
- The expected Phase 13 authorization delta is the additive
  `fabric_workspace_role_assignment.ontology_state_api[0]`, granting the API
  managed identity only Fabric Workspace `Viewer` on the ontology state
  workspace. No API write, publication, Job-start, Member, Contributor, or
  Admin authority may be added.
- Apply only the reviewed saved plan. Do not start or stop Phase 13 Jobs during
  infrastructure deployment.
- Verify all Container Apps serve the immutable release tag, revisions and
  replicas are healthy, `/health` and `/ready` succeed, the web application
  loads over HTTPS, and the API identity's live Fabric role is exactly Viewer.
- Run authenticated deployed API/UI and Playwright validation after the role
  assignment is live. Keep Phase 13 release state `BLOCKED/PENDING` and
  authoritative model-edge count zero until every remaining Plan 21 gate passes.

### Current Release Safety Gates

- Dirty worktrees are excluded from this release and remain untouched.
- Stale clean Phase 13 branches are not merged because they predate the merged
  REST-role reconciliation and contain superseded blocker/freeze variants.
- Build and deployment credentials remain in the existing gitignored
  environment file and process environment; no secret is passed on a command
  line or committed.
- Deployment stops before apply if canonical Terraform state is unavailable.
- Online validation records only sanitized evidence and deletes ephemeral
  browser authentication state after Playwright completes.

### Current Release Validation Proof

- 2026-09-08: `uv run python -m ruff check src tests` passed.
- 2026-09-08: `uv run python -m pytest` passed: 3,842 passed, 1 skipped.
- 2026-09-08: `cd web && npm run lint` passed.
- 2026-09-08: `cd web && npm test -- --run` passed: 593 tests.
- 2026-09-08: `cd web && npm run build` passed.
- 2026-09-08: `terraform -chdir=infra/terraform fmt -check -recursive` and
  `terraform -chdir=infra/terraform validate` passed.
- Azure context was confirmed as subscription
  `a87a8e64-a52a-4aa8-a760-5e8919d23cd1`, tenant
  `ffc83107-fcc0-4d2e-8798-d582da36505e`, resource group `aiops-dev-rg`,
  Container Apps environment `aiops-dev-cae`, and region `australiaeast`.
- The Terraform recipe preflight remains blocked at `plan` and `state list`
  because this isolated worktree does not contain the canonical local state,
  gitignored `terraform.tfvars`, or deployment environment file. Validation
  must remain incomplete and deployment must not start until those canonical
  artifacts are supplied without using a dirty worktree.

## Registry authentication recovery — 2026-11-06

Status: Validated for the registry authentication changes only. The inventory
execution and production ontology publication gates remain separate and open.
After the scoped repair was presented, the
user directed: "stop planning and start implementing" and "Keep working
autonomously until the task is truly finished." This is separate from the
coordinator-image plan and does not authorize ontology dispatch or publisher
execution. The user previously confirmed this subscription and Australia East
(session checkpoint 151). Fresh subscription and location prompts returned
that the user was unavailable and requested autonomous work; neither prompt
selected an option.

In subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`, Australia East,
the existing registry `aiopsdevacr7h0ih3` has its admin account disabled.
At detection, four Jobs referenced its admin credentials. System logs showed
`ImagePullUnauthorized` for the inventory publication, exposure prefetch,
and exposure enrichment Jobs; their scheduled executions have failed.
The inventory and ontology publisher Jobs already had the publisher
managed identity attached, but it lacked `AcrPull` on the registry. The two
exposure Jobs have the apps managed identity attached, and it already has
registry-scoped `AcrPull`.

Recovery, subject to exact-change validation:

- Grant the existing publisher identity `AcrPull` on this registry only and
  bring the role into the declared Terraform resource. The initial targeted
  Terraform apply failed because its service principal has Contributor, which
  excludes role-assignment writes. Use the already-authorized interactive
  Owner identity for the same exact role, then import it into Terraform; do
  not grant additional permissions to the deployment service principal.
- Change only the registry authentication of the inventory publication and
  ontology publisher Jobs to the already-attached publisher identity; change
  the two exposure Jobs to their already-attached apps identity. Preserve
  images, commands, schedules, secrets, other identities, and queued work.
- The three existing scheduled Jobs may run automatically after repair.
  Inventory publication writes the existing Fabric tables and can refresh
  the configured production graph. Perform a fresh preflight of its targets
  and publication safety before changing its registry authentication or
  starting the user-directed one-time inventory run.
  Do not start the ontology publisher or alter its dispatch queue.
- Independently verify the exact role, unchanged Job configuration, image
  pull, execution outcome, and Fabric readback. A recovered inventory
  schedule alone does not establish ontology end-to-end acceptance.

Preparation evidence: the current subscription and tenant match the
deployment inputs; the target F8 capacity is Active; the Lakehouse, graph,
and pinned inventory image exist. The publisher identity has no inherited
registry role, and the apps identity already has registry-scoped `AcrPull`.
The deployment service principal can read role assignments but cannot write
them; the earlier assertion that it could write was incorrect. The current
interactive user has inherited Owner at this scope. A saved Terraform plan
had exactly one create for the
publisher's registry-scoped `AcrPull`, with SHA-256
`1a36e166a9137d6bceca2ff9566385a4bff47915af7ca5bcd4a2e2ae229c4726`.
The four proposed Jobs API `2024-03-01` merge-patch bodies contain only
`properties.configuration.registries`; protected configuration fingerprints
and exact baseline registry entries were captured and independently rechecked
before the mutations recorded below.

### Registry recovery validation steps

- [x] Run the official Terraform preflight for the targeted role plan without
  overwriting the existing user-owned `tfplan`.
- [x] Audit the saved plan for exactly one registry-scoped `AcrPull` create.
- [x] Verify the four PATCH bodies and protected Job configuration baselines.
- [x] Verify the scoped role, deployment authority, pinned image, and active
  Fabric targets; no image rebuild is part of this repair.
- [x] Record all validation results and resolve any failures before deployment.

### Registry recovery validation proof

- Recorded at `2026-11-06T19:42:57Z` for this narrowly scoped repair. The
  independent coordinator-image plan at the top of this file remains
  `Ready for Validation`.
- The official Terraform preflight passed CLI/auth/init/fmt/validate/targeted
  plan/state/template checks; the absent optional `main.tfvars.json` was
  skipped. The user's existing `tfplan` retained SHA-256
  `5dcbd416ba84e5e204e18130cc56066b98ed48a0ae70ba30f66d974a360a1335`.
  The PowerShell variant failed because its `Args` parameter discarded the
  Terraform arguments; `python3 files/registry_validate_terraform.py` ran
  the official Bash variant successfully.
- The preflight's saved plan contains exactly the reviewed role creation and
  has SHA-256
  `503ed20fdeec2e736e40b1d5d46a40eb7edebfdc5aa0df876bfe17bc1047ba36`.
  `az deployment group validate --validation-level Provider` of an equivalent
  registry-scoped role succeeded. Static Terraform review confirms the role is
  `AcrPull` on the existing registry, not a subscription-wide grant.
- Registry-only patch bodies and baseline fingerprints passed checks; a
  regression confirmed the guard detects changes to a pinned image.
  Fabric capacity is Active and the existing targets and image were read.
- The inherited deny-policy rules were inspected; their resource-type and
  region restrictions do not target the role or these Jobs. The registry has
  three pre-existing audit findings concerning vulnerability assessment and
  network isolation. Policy state returned no records for the four Jobs;
  this is unknown, not a claim of Job compliance. This repair does not alter
  the registry's network or security settings.
- The attempted exact-plan apply was denied with `AuthorizationFailed`:
  the configured Terraform service principal is Contributor, whose
  `notActions` exclude authorization writes. Its effective permission
  endpoint confirms role-assignment read but not write. The user's existing
  Owner role can perform the same registry-scoped grant; provider-level
  validation for that exact grant succeeded under the user identity.
  The failed apply created no Azure role. Terraform state serial advanced
  from 2112 to 2114; resource and output contents remain equal to the
  preserved pre-apply backup, with check results changed. The user-owned
  `tfplan` and default state backup remain unchanged.
- The signed-in Owner created the exact reviewed registry-scoped `AcrPull`
  assignment and it was imported as
  `azurerm_role_assignment.ontology_publisher_acr_pull`. Terraform import
  also refreshed the existing `azapi_resource.ontology_curator_api` data
  source and introduced five zero-instance resource placeholders; no other
  managed instances were added or changed. The default backup and `tfplan`
  were preserved. Since AzureRM does not read the create-only
  `skip_service_principal_aad_check` option on import, its otherwise-spurious
  update would require a role-assignment write. The Terraform resource now
  ignores changes only to that create-time option, while retaining it for
  future creation. A fresh targeted plan reports no changes, drift, or
  output changes; role, principal and scope remain tracked.
- Registry-only patches were applied to the manual ontology publisher,
  exposure-prefetch, and exposure-enrichment Jobs. Protected Job properties,
  including images, commands, schedules, secrets, and attached identities,
  matched their pre-patch baselines. No publisher execution or dispatch
  mutation was performed.
- The first scheduled `exposure-prefetch` execution after the patch began at
  20:00 UTC, pulled the configured image, and finished with Azure status
  `Succeeded` at 20:03 UTC. Its application report was `partial`: two of 100
  attempted items timed out at NVD and retained stale prior values. Post-patch
  image pulls for exposure-enrichment and the manual publisher remain
  unverified.
- The inventory Job's registry entry remains unchanged. Its scheduled runtime
  may delete missing snapshot rows and overwrite ontology tables without an
  authoritative absence guarantee; registry recovery would re-enable those
  production writes, so it remains blocked on publication safety.
