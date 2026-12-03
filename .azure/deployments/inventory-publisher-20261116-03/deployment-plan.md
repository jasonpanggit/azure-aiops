# Deployment Plan: Fenced Inventory Publisher

> **Status:** Ready for Validation

## Live runtime follow-up — 2026-11-30

- The scheduled Job still uses
  `aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`
  with schedule `30 14 * * *` UTC. Executions from 2026-11-17 through
  2026-11-29 are Failed. The latest one pulled the image and started the
  container, then exited with code 1; ACA system logs show no image-pull
  failure.
- The 2026-11-17 console logs show Cost Management HTTP 429 after five retries,
  followed by `RuntimeError: Cost Management query failed for every
  subscription in scope`. The current checkout has a status-aware optional
  cost-fetch path; `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest -q
  tests/test_azure_clients.py` passes. The deployed `ec92...` image predates
  that path. The exact local `-13` image
  (`sha256:2aa768a72767a9ab02e994599d936c81062765f35d223beef8c194168528db94`)
  contains the status-aware ingestion implementation; its
  `src/onboarding/ingestion_service.py` SHA-256 matches the current checkout
  (`1d9a9305...`). This resolves the Cost Management source-parity question,
  but does not clear API cutover or publisher release gates.
- For each failed run from 2026-11-18 through 2026-11-29, console logs report
  `ResourceNotFoundError` because Fabric capacity
  `517c0d4e-9472-4288-8e61-343060396887` is unavailable. The capacity resource
  `aiopsdevcap7h0ih3` is currently `Active` in ARM. Activity logs show it was
  suspended on 2026-11-17 16:36 UTC and not resumed until 2026-11-30 02:04 UTC;
  that suspension explains the later failures, but not the first failure on
  2026-11-17. No execution after the resume was observed in this check.
- The dispatcher candidate is now staged as API revision
  `aiops-dev-api--0000022` at 0% configured traffic; the healthy legacy
  revision still carries 100%. The candidate revision hostname is directly
  reachable, so the traffic weight is not an isolation boundary. The legacy
  direct writer remains reachable. The candidate is Healthy and its
  `AIOPS_INVENTORY_PUBLICATION_JOB_ID` and
  `AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID` bindings match the live Job and
  trigger identity.
- The `aiops-dev-appi` `AppRequests` table returned no API request telemetry
  for the last seven days. This is a telemetry gap, not evidence that a
  request or write is in flight, and is not by itself a release blocker.
  The app ingress remains external with no IP restrictions; a traffic-weight
  change alone does not retire the old revision's direct endpoint.
- Current source confirms that the dispatcher route starts/adopts the
  configured publication Job; the Job entrypoint runs the shared inventory
  orchestration under a renewable source lease. The separate
  `aiops-inventory inventory-refresh` CLI still invokes a direct writer, but no
  current HTTP route calls that CLI path. The serving revision is an older
  image that predates Job dispatch and still performs synchronous acquisition
  and Fabric publication, as confirmed by its live runtime evidence.
- The source lease is 60 seconds and renewed every 20 seconds; guarded writes
  recheck it before committing. This coordinates cooperating writers but does
  not prove an already-dispatched remote Delta commit has drained after lease
  loss. The platform's 30-second revision shutdown grace is likewise not proof
  that a remote commit has completed. An in-flight production write has not
  been demonstrated; distinguish this uncertainty from the separately
  reproduced stale-write races and confirmed reachable legacy writer.
- No publisher Job update or manual execution was performed. The active
  legacy writer and candidate-specific validation remain outstanding; the
  capacity resume does not establish a successful publication.

User direction on 2026-11-30: do not classify missing telemetry alone as a
blocker. Assess reproduced defects and concrete cutover behavior separately;
do not present an unobserved in-flight request as a proven incident.

### Exact-image coexistence findings — 2026-11-30

- An isolated, network-disabled Delta test used the exact publisher candidate
  `sha256:2aa768a72767a9ab02e994599d936c81062765f35d223beef8c194168528db94`
  and the exact serving API image
  `sha256:f8c95adb4f67587b2b2bf4bea324cfb039116b6dbc1212ac9048e73a630ce989`.
  The candidate wrote generation `new` at Delta version 0, after which the
  legacy image wrote generation `old` at version 1. This demonstrates that
  the old writer can overwrite newer publication; it is not evidence that
  this happened in production.
- Network-isolated ACR Task `cr7r` inspected the exact staged dispatcher
  image `sha256:36718b0609ea79a4427932eeedf867415fc00a607d9074bf500e16af4680f56a`.
  Its onboarding service and asynchronous worker do not use the shared
  source lease. Thus retiring the old revision alone does not establish
  coordination between interactive onboarding sync and the publisher.
  Correct the candidate and verify both synchronous and asynchronous paths.
- `cr7q` failed because the task file was given as an absolute local path;
  `cr7r` used the context-relative path and succeeded. Neither task modified
  production data.
- Offline probes of a reconstructed serving-derived dispatcher showed that
  adding lease checks around the old `DatasetStore` activation is not enough:
  a modeled delayed pointer write can overwrite a successor after lease loss,
  and staging can continue after ownership is lost. These probes are not
  exact-candidate or OneLake integration tests and do not establish that the
  race occurred in production. The experimental overlay is not deployable;
  verify the storage-level fencing of both writers before using a fix.
- Follow-up probes ran against the exact publisher image. With modeled
  storage and lease loss, they reproduced delayed overwrites of the source
  pointer and ingestion state, a registry CAS completing after source
  takeover, and an asynchronous failure update after lease loss. A simulated
  per-file lease rejected a stale destination write, but the root lease
  alone did not fence writes to another file. These tests demonstrate
  control-flow and storage-condition gaps, not a live OneLake incident or
  a verified end-to-end fix. Details and reproduction commands are in the
  session artifact `dispatcher-lease-port-20261130/CONTINUATION.txt`.
- Checkout work in progress adds destination-leased, ETag-conditioned
  guarded writes for source generation pointers, dataset hashes and ingestion
  state, fences registry snapshots on takeover, and prevents an async worker
  from recording failure after a known lease loss. These changes have not
  been integrated into either release image or proven end-to-end.
- A simulated interrupted publication showed that the active pointer could
  advance while the hash cache remained stale, causing a later partial
  publication to discard a dataset. The checkout now derives the publication
  baseline from the active generation's manifest; local and simulated
  OneLake regressions exercise recovery and reject an inconsistent manifest.
  The updated offline publisher image
  `sha256:feb1392c260f89e728da5be7a82564ccb7abd6de1468ae886c853bda48023223`
  passed 74 focused fencing and recovery tests and eight ingestion tests.
  The preserved publisher suite passed 744 cases; its remaining configuration
  test passed separately with synthetic runtime bindings, and the deployment
  template's worker setting was checked independently. The older ontology
  inventory coverage fixture was excluded because it cannot collect against
  this image. This is offline evidence, not release or OneLake validation.
- An experimental dispatcher overlay built on a locally reconstructed
  serving-derived image passed 161 targeted storage, source-lease,
  onboarding, API refresh, and ingestion tests, including synchronous and
  asynchronous source-lock contention. The prototype required additional
  onboarding, inventory, and storage interfaces and is not an attested copy
  of the staged registry image or a release candidate. Broader API
  compatibility, OneLake takeover behavior, and exact-image coexistence
  remain to be established before a dispatcher cutover.
- The checkout ingestion suite's two exhausted clock fixtures were corrected
  to hold a stable time per run; all eight tests now pass. The configured
  root npm workflow cannot run because this Python repository has no root
  `package.json`.
- ACR run `cr7t` built an experimental corrected dispatcher on the exact
  staged digest, producing
  `sha256:3b05c570e1d4325a0dfcadb89c5939de73d52b24522d43aecb4415aadadfd9ef`.
  This still has a broad onboarding/storage/inventory overlay and requires
  compatibility review before release. Its exact-image run `cr7u` passed
  212 focused tests. Its added product telemetry interface corrected a
  missing-method failure in the first reconstructed overlay.
- ACR run `cr7v` built the seven-file publisher recovery overlay on the
  exact previous registry candidate, producing
  `sha256:1491812dbcec527d38866414c6b666a2c4deddc7bf526b8902b98fc7c9aabdeb`.
  Exact-image run `cr7w` passed 50 focused storage, lease and ingestion tests.
  Run `cr7y` exercised both immutable candidates in separate containers on
  a shared Linux filesystem: synchronous and asynchronous onboarding rejected
  the publisher-held source lock. This does not substitute for OneLake tests.
- Disposable OneLake tests exercised source pointer, hash and ingestion-state
  destination leases and rejected a previous owner's delayed writes after
  takeover. They also verified interrupted hash-update recovery. A separate
  live Delta test used the publisher's source-attested Delta writer and
  mutation ledger, with the same Delta and Arrow versions as the image: both
  absent-table and existing-table takeover rejected delayed stale commits.
  These tests used the developer's existing authorization and isolated
  directories, which were removed; they do not prove the full live Job or API
  behavior or managed-identity permissions.
- Partial-software retention tests now expect the intentional no-data Delta
  version advance used to fence stale writes, while continuing to assert
  unchanged retained rows and correct manifest/version reporting.
- A disposable OneLake registry takeover test also rejected the prior owner's
  delayed compare-and-swap after a successor advanced the registry revision.
  It used developer authorization, not the Job identity.
- The exact publisher candidate's preserved suite in ACR run `cr81` passed
  742 cases and failed three because its synthetic fixture and runtime
  bindings were absent. Those same three passed in `cr82` with the missing
  fixtures and synthetic bindings supplied. The incompatible ontology
  inventory fixture was excluded; a deployment-template worker setting was
  checked separately.
- The exact dispatcher candidate passed 95 preserved regression cases in
  ACR run `cr83`, in addition to the 212 focused cases in `cr7u`.
- Network-isolated ACR run `cr84` compared module-defined callable
  signatures across the 69 pre-existing Python files replaced by the exact
  dispatcher overlay. It found no removed or newly required public callable
  parameters; its four reports concern methods on a private
  `_RenewableSyncLease` class removed from the storage implementation. This
  static check does not prove complete behavioral compatibility.
- The default `.azure/deployment-plan.md` remains occupied by a separate
  gateway rollout. The normal API deployment workflow selects that path,
  while the named-plan recipe is specifically for existing Jobs. Do not
  replace the gateway plan or treat the publisher Job plan or the older
  dispatcher staging plan as validation of this different API candidate.
- A fresh live read on 2026-11-30 still showed the legacy API at 100%, the
  older dispatcher at 0% but active, and the Job on `ec92...`; the latest
  listed Job execution remained the failed 2026-11-29 execution. No cutover
  or updated publisher execution was performed.
- On the 2026-11-30 recheck, the API's and Job's explicit
  `AIOPS_CONNECTOR_OUTPUT_DIR` and `AIOPS_CONNECTION_HOME` bindings matched;
  both config-path binding names were present. Values were compared in memory
  and not recorded.
  The Job registry identity is attached, the registry uses legacy registry
  permissions, and the identity has an unconditional registry-scoped
  `AcrPull` assignment. Both candidate digests resolve to linux/amd64.
- Network-isolated ACR run `cr86` exercised both exact candidates. The API
  application factory and `/health` passed with synthetic demo settings; its
  `/ready` returned 503 with unavailable Fabric providers, so this is not
  production readiness evidence. The publisher entrypoint imported and
  explicitly rejected missing synthetic configuration; it did not run a
  publication or prove live Job identity access. An earlier task `cr85`
  failed before launching a container because of task environment quoting;
  `cr86` used corrected quoting.
- Network-isolated ACR run `cr88` compared imports from untouched source
  files into the 69 replaced modules in the exact staged and corrected
  dispatcher images. It checked 181 such imports and found no statically
  removed imported symbols. This is not a dynamic or complete compatibility
  proof. An earlier attempt (`cr87`) failed because the shared scratch
  directory was not writable by the image user.
- Network-isolated ACR run `cr89` exercised both exact candidates with a
  synthetic OneLake connector configuration. It confirmed the dispatcher's
  actual onboarding runtime retains the shared source root when overriding
  the registry root, and the publisher resolves that same `state/run.lock`.
  This complements the live non-secret binding comparison; it is not a live
  managed-identity or end-to-end publication test.
- The user explicitly directed deprecation of the legacy writer and migration
  to the new writer. On 2026-11-30, the incompatible zero-traffic dispatcher
  revisions `--0000022` and `--0000021` were deactivated using the CLI's
  revision-specific POST action; it does not resubmit app environment
  configuration. Revision `--0000022`'s direct health endpoint returned 404
  afterward. Configured traffic remained 100% on the legacy serving revision;
  its `/health` and `/ready` returned 200. The serving legacy writer remains
  active until the corrected dispatcher is staged and cut over. Neither
  corrected candidate is deployed yet. The latest app template remains
  `--0000022`; recheck it and all active revisions before staging.

## 1. Target and scope

Existing scheduled Job `aiops-dev-inventory-publication`, container
`inventory-publication`, resource group `aiops-dev-rg`, Australia East.
Deployment ID: `inventory-publisher-20261116-03`. Subscription:
`890c9bfc-d09c-4143-9ce5-465e75e3eecc`.

The user authorized the necessary build and deployment changes: "stop asking
me for approval. do whatever required to unblock and deploy." The prior
candidate-specific plan remains at `inventory-publisher-20261116-02` for
its evidence and is not a validated deployment plan.

## 2. Current state and rollback

The current image is
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:ec92abb061c0074c6f7bbe3787c6e99561cdcc75417ef39bb3a2e90888cb376f`.
The live schedule is `30 14 * * *` UTC. Preserve the schedule, configuration,
and identities. Recheck the live Job, possible writers and execution state
immediately before an update. The previous image is the Job recovery point;
restoring it does not restore a retired API writer.

## 3. Candidate and change

The candidate selected for this Job update is
`aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:1491812dbcec527d38866414c6b666a2c4deddc7bf526b8902b98fc7c9aabdeb`
(linux/amd64), built by ACR run `cr7v` from the exact previous `-13`
registry image plus the reviewed seven-file recovery overlay. The newer
candidate evidence is recorded in the live runtime follow-up above. The
serving legacy API is still an incompatible writer; this plan is ready to
begin validation, not approved for deployment while that writer is active.

Latest continuation: the `-13` overlay has now been attested and built locally
as image `sha256:4a98ce6b52acd119580d051cc53be6cf7538b078267610eac74f136071a28533`.
The exact-image suite now passes 808 tests with 12 skips after correcting an
old fixture's missing tenant and aligning its optional-image expectations with
the current incomplete-source contract in Phase 03.1. The ontology inventory
coverage fixture does not collect against this image's older runtime. The
selected Job's ontology publication is disabled.
The Dockerfile SHA-256 is
`e8478407e14fb044ac2c0d446163a1827505da3bf2eb5f66e61e331b5ce46ab0`;
the complete source manifest SHA-256 is
`9a36da2e7e66ee2a11b941bac8722582868034f53b9a972daa19e49e02538ddd`.
The authorized ACR build used the fresh tag
`aiops-api:inventory-publisher-20261116-13` on `linux/amd64`. ACR build
`cr7d` succeeded and the tag resolves to immutable digest
`sha256:2aa768a72767a9ab02e994599d936c81062765f35d223beef8c194168528db94`.
The registry publisher identity has a registry-scoped `AcrPull` assignment
under legacy registry permissions. The exact registry image passed its embedded
source attestation and 808 network-disabled tests, with 12 skips; the
image-incompatible ontology inventory fixture was excluded. The current graph
refresh intent is terminal and valid.
On 2026-11-17, an isolated manual Job configured with the candidate image and
publisher identity connected to the setup-selected Fabric SQL endpoint and
read the table catalog; the temporary Job was deleted. The execution image
was not independently inspected. This confirms effective SQL login and catalog
access, not five-table publication or data provenance.
The serving-based API dispatcher candidate was built as ACR digest
`sha256:446acf110e5fcb95ef80464e6c23ae8595266be42e5bea2fa616af30c4b5fd1f`
(run `cr7e`). Network-isolated tests against that digest passed 94 cases (run
`cr7f`). A temporary Job running that digest with the API's apps identity
confirmed isolated lock contention and guarded state replacement on OneLake.
A separate temporary Job-scoped grant let the dedicated trigger identity
start and read a disposable Job using the candidate client; ARM returned
HTTP 200, so asynchronous operation polling remains unverified. The temporary
Jobs, probe files, and role assignment were removed. The candidate is not
deployed or validated for release.
An additional isolated end-to-end probe sent two concurrent requests through
the exact candidate's API router. One returned 202 and the other 409; a later
request adopted the same execution and status polling succeeded. ARM showed
one execution. The probe Job, isolated OneLake directory, and temporary
Job-scoped role assignment were removed.
An isolated live OneLake probe using the exact-image atomic-write helper
confirmed duplicate-create rejection, ten single-winner CAS races, and
lease-conditioned pointer replacement; the probe document was removed. This
evidence does not validate the remaining publication and cutover checks.

The API's dedicated inventory-trigger identity, Job-scoped custom role, and
role assignment have been created. An identity-only patch attached the identity
without changing API traffic. The dispatcher image and bindings were later
staged in revision `--0000022` at 0% as noted above; they have not been cut
over to serve configured traffic. These out-of-band resources require
credential-safe Terraform reconciliation before a future apply. The three
older zero-traffic API revisions were deactivated through revision-specific
requests; the healthy serving revision remains active and still contains the
legacy writer.

An isolated no-ingress Container App probe demonstrated that an identity-based
Azure Policy denied a nonallowed caller's template PATCH and allowed the
exempted caller's template PATCH. A tags-only PATCH was not denied. A PATCH
with a deliberately false `If-Match` was accepted and created a revision, so
that header is not a concurrency guard for the tested API. The temporary app,
policy assignment, and definition were removed. The probe does not establish
exclusive production access, policy integrity, or a drain of admitted writes.
Another isolated probe showed that a name-based policy denied a template PATCH
when a synthetic environment marker already existed, allowed it when the
marker was absent, and denied a container-array PATCH introducing the marker.
No protected values were involved, and all probe resources were removed.
An independent two-principal test denied the ordinary user and allowed a
temporary service principal with an app-scoped role to provision a synthetic
revision. Its credential stayed in memory; the principal, role, app, and
policy were removed. One fresh principal initially received a token 401; a
second succeeded. In-flight operation handling remains unproven.
An isolated pre-barrier template update was still provisioning when the
policy was enforced; it completed before the exclusive principal updated the
app, and the old caller was denied afterward. The probe was cleaned up. This
does not bound unobserved requests admitted before enforcement or qualify all
production update paths.

Further testing isolated the remaining concurrency failure. The nonallowed
Owner could successfully call the Container Apps revision `activate/action`
while the app-level identity policy denied its template PATCH. The operation
is a separate `Microsoft.App/containerApps/revisions/activate/action`
management action. A read-only lock on a revision blocks that action with
`ScopeLocked`, but in a single-revision probe the same lock also kept the old
revision active after the replacement revision became healthy. Therefore this
lock cannot safely retire the old writer during rollout. The live API is
external with no ingress IP restrictions, so an active revision can also be
addressed through its revision endpoint; restricting ingress to APIM alone
would break direct API consumers. Policy plus a temporary deployment
principal is not a complete exclusive-writer barrier for this app.

An additional isolated single-revision test deactivated the old revision
first, applied its read-only lock while inactive, rejected reactivation with
`ScopeLocked`, and then brought up a healthy replacement while the old
revision remained inactive. The synthetic resources were removed. This
alternative requires an API interruption and does not by itself drain prior
work or serialize template updates; it is not a validated production cutover.

One disposable concurrent-update probe received one accepted template PATCH
and three `ContainerAppOperationInProgress` responses. The accepted operation
succeeded and the probe app was deleted. This is not a documented guarantee
that every earlier or competing production update is drained.

The exact serving image runs acquisition and remote Fabric publication
synchronously inside the API process, with parallel acquisition threads.
Microsoft documents that revision deactivation shuts down the containers with
a 30-second SIGTERM grace period, but that is not proof that previously
dispatched remote commits have drained. Azure Policy `denyAction` supports
only DELETE and does not provide a revision activation barrier.

The dispatcher image above predates a fix for a recovered ARM operation whose
execution is not yet visible: it reported a fabricated running status instead
of a conflict. The corrected dispatcher image was built by ACR run `cr7h` as
`sha256:5e167c7957c4788d2ab17a7488c71f7bd4d506daca3fb30e6daacbb0117eb83e`.
Run `cr7j` passed 97 network-disabled tests against that exact digest, including
recovery when an execution becomes terminal before its first visible status.
This corrected image is not deployed or live-validated.
At that point the API still served its old image and lacked the
dispatcher-specific Job ID and trigger-identity client ID bindings. The
bindings were subsequently staged at 0% as recorded above; the old revision
still serves configured traffic. The Job still has its prior image and
14:30 UTC schedule.

The prior reviewed publisher digest
`sha256:bbac983e0c8dd786edc746b2bde796ae5ec976186f007d24188fdc3fafefe28e`
contains a reproduced delayed compatibility-table overwrite defect and must
not be deployed. The corrected image will layer only the reviewed Delta
snapshot fence and inventory publication binding on that immutable base.
It uses a version-pinned Delta transaction with no automatic rebasing and a
metadata-only version advance when an unchanged or preserved table would
otherwise be skipped. Initial creation uses error-if-present semantics.
The inventory publisher enables this only with its shared source lease; all
reachable writers must use the same lease and fenced mode.

The two-file context is the session artifact
`publisher-fenced-20261116-03`. Its Dockerfile SHA-256 is
`b18da50fe6e5dbb5eb725c6f74314b40b2f2e30f8c04fddb14587060468089d1`,
its overlay manifest SHA-256 is
`6e2c1c2010be2ee0f9f640513f0856e8895a063db0de795cf1a7e373bf358e3b`,
and its network-disabled local `linux/amd64` image ID is
`sha256:3cf14227c02f31c82d58ff735916732e351b5f1a2f870b241ae764b20b4c549a`.
The image passed its embedded source-hash attestation. The proposed fresh
ACR tag `aiops-api:inventory-publisher-20261116-03` was absent when checked.
The final registry digest and exact-image results must be recorded before
validation.

The local candidate passed the reproduced compatibility races, but an
additional exact-image check found that an unchanged domain metadata merge
can also permit a delayed older merge. The domain path includes mutable JSON
publication in addition to Delta tables. The current local image is therefore
not yet a fully validated solution; do not build or deploy it as a release
until all relevant domain publication paths are addressed.

An earlier exploratory follow-on local image,
`sha256:3c14a0feb5019f5d98a567d19e0e8657662d2daa2376b1e14a9fafabdf33dbc3`,
adds fenced MERGE and SNAPSHOT_MERGE writes for guarded domain publications.
Its context is the session artifact `publisher-fenced-20261116-04`;
its overlay manifest SHA-256 is
`438c3b86757ab925aafe0311ec4e795a6a054ec10d2798556f078ab79550b966`.
Exact-image tests covered delayed merges, no-op intent recovery, domain
synchronization and publisher behavior. This is not a registry build or a
validated release: absent or resumed tables, append, restore, mutable JSON,
graph side effects and old writers still need a complete solution.

A second exploratory local image,
`sha256:69aaea87c0a4f94d07f3a0300f3aa5f42b27cb926a7259591575a50b789d5543`,
also makes guarded domain catalog writes conditional on an incrementing
document revision and the observed ETag, using the existing OneLake filesystem identity. Its
context is `publisher-fenced-20261116-05` and its overlay manifest SHA-256 is
`158bd7ba5c99c2678db2510aaae9f51e1c84b916f52e0430ee226407ba63790a`.
This does not fence writers that bypass that guarded path, nor does it address
the other outstanding domain and API-cutover issues; it is not a release.

A third exploratory local image,
`sha256:c5b110bcb1308852f83f813dc3bc42f76c77c70e8441d6699fd328697a72325f`,
also fences guarded append writes and unchanged append replays. Its context is
`publisher-fenced-20261116-06` and its overlay manifest SHA-256 is
`f38bf1ea05ce8c6efda8eb4c3bf277bcbc0bb7c6644d5bc6414d0a099d4a50ce`.
Exact-image tests exercised existing and first-created append tables, no-op
intent recovery, and a delayed restore after changed and unchanged successors.
The image is still local and is not a validated release: absent or resumed
tables, deletion-based rollback, external graph side effects and old writers
remain unresolved.

A fourth local image,
`sha256:5f12801cfe4dc93e7ffac89dfc172d6196f6ed9986fef0b1b570bd1c132a4846`,
also fences the clear used by patch-reset recovery. A delayed clear previously
overwrote a newer unchanged publication in an exact-image regression; the new
candidate rejects stale clears after both changed and unchanged successors.
Its context is `publisher-fenced-20261116-07`, and its overlay manifest
SHA-256 is `e3b43ee3f11d8dceb09d57e9efc922d370623823a0439139090b957da18832d1`.
It remains a local, unvalidated candidate, with the remaining issues above
still blocking release.

An exact `-07` image reproduction confirms that an empty successor skips an
absent table and therefore leaves no Delta version to fence an older delayed
first creation. The reproduction is
`files/reproduce_publisher_absent_skip.py` in the session artifacts. Resolving
that case also requires addressing skipped patch tables and resumed tables;
the existing per-table fencing does not establish those guarantees.

An exploratory all-empty-table approach selected 752 tables for a local
fixture, including roughly 700 previously absent tables, and broke the
existing expectation that empty ontology projections remain absent. It is not
the release candidate. The `-11` local candidate instead retains the prior
selection behavior while fencing patch-only writes, their unchanged replays,
and rollback of newly created tables. Rollback now commits an empty Delta
snapshot rather than deleting the table directory. Its image ID is
`sha256:2003e15b3a1fd3438ea5b952b74855f1ed127521ef7f3a8a863e9d3eea62f5f6`,
its context is `publisher-fenced-20261116-11`, and its overlay manifest
SHA-256 is `bf9bf101ee5ea0b845082c89d128b5d655b2bbeae8d38da4ae194170b67cfecd`.
Exact-image publisher/domain regression and targeted concurrency tests pass.
Absent and resumed tables in full sync, bypassing writers, external side
effects and credential-safe API cutover remain unresolved.

A subsequent local candidate, `publisher-fenced-20261116-12`, fixes a
reproduced crash between a rollback commit and its checkpoint update. It uses
durable restore intents and transaction metadata for checkpointed rollbacks,
including partition-preserving clears. Its image ID is
`sha256:c14a011ad32d6b733e352ced2fe37c105e9a2fdff59d4f22849306117f5486ce`;
its overlay manifest SHA-256 is
`f1a9bd6041e217a31c9b190c49257e28e3bb441c9de6ba3f5a122873789e3b2e`.
It is not a registry release. Three `test_v11` container-exposure cases fail
on the preceding `-11` candidate as well: two expect workload output when
optional image inventory fails, while the third fixture omits a digest tenant.
Corresponding current fixtures pass on `-12`, but do not cover the optional
failure case; that behavioral mismatch remains unresolved.

The session-only mutation ledger prototype selectively fences registered
in-flight tables rather than creating all absent tables. It is not integrated:
an exact-image test demonstrates that fencing an already committed write before
its checkpoint is recorded makes the existing reconciliation reject the new
Delta head as drift. Takeover, checkpoint reconciliation, other writers and
external side effects need a coordinated solution before release.

The then-unbuilt `-13` overlay proved contiguous checkpoint write and fence
chains, rejects an old write committed after a fence, and reconciles committed
restore/clear intents through proven fences. A separate session-only
prototype registers writes, fences pending receipts, and invokes checkpoint
reconciliation before clearing them. A candidate helper also advances a
completed checkpoint after a proven fence, including a retry after interruption;
targeted tests pass with the `-13`
overlay mounted on the local `-12` runtime. Neither component is integrated
into the earlier local publisher. The subsequently built overlay integrates
selective receipts into domain, patch-only and compatibility publication and
transfers uncommitted restore receipts before retry. Local crash-recovery tests
pass. The latest candidate evidence and remaining release work are recorded
at the start of this section.

## 4. Prerequisites and authorization

- Retire all reachable direct API writers using a credential-safe update.
- The user's deployment authorization is recorded. No Azure permission
  denial has been observed; the remaining cutover problem is technical.
  Resource Graph's projected current template does not establish an
  authoritative, concurrency-safe API image update path.
- Preserve domain and graph refresh through the existing Job mode.
- Verify the specific Job update serialization, identity, ACR access,
  permissions, applicable policy and safe execution sequencing.
- The publisher identity has an unconditional `AcrPull` assignment at the
  registry scope; effective access also depends on policy and deny assignments.
- Validate the candidate's actual workload, incomplete-input handling and
  concurrency behavior. Do not equate a lease check with a storage fence.

## 5. Validation plan

- [ ] Confirm scope, current state, authorization and exact candidate.
- [ ] Verify image provenance and exact-image workload regressions.
- [ ] Verify Job update serialization and secret handling.
- [ ] Verify live identity, registry access, capacity and policy.
- [ ] Establish safe writer retirement and all relevant data-write paths.

## All validation checks pass

- [x] 1. Confirm the approved plan, target and execution scope.
- [ ] 2. Verify the exact candidate, digest, platform, tests and provenance.
- [ ] 3. Verify the update request and secret-handling safety.
- [ ] 4. Verify managed identity, registry access, capacity and policy.
- [ ] 5. Verify workload correctness, writer coexistence and rollback.

## 6. Deployment and verification

After required validation, update only the named container to the validated
digest. Verify the live template and an authorized execution, including the
five SQL-visible product tables, source generation, domain refresh and
completed graph refresh. Do not treat Job status alone as proof.

## 7. Validation Proof

Validation started on 2026-11-30; **not yet validated**.

- The selected subscription and tenant match the active Azure CLI context.
  The selected Job has one `inventory-publication` container, a scheduled
  `30 14 * * *` UTC trigger, parallelism and completion count 1, zero retries,
  and a 3600-second timeout. Its current image is the `ec92...` rollback
  digest. The user authorized deployment and retirement of the legacy writer.
- The candidate `149181...` and dispatcher `3b05...` are present as immutable
  linux/amd64 images. Exact-image test evidence and the limits of the isolated
  startup checks are recorded in the live runtime follow-up. Neither synthetic
  readiness nor registry role assignment proves live candidate execution.
- CLI containerapp extension `1.3.0b5` copies the existing Job container array
  for an image update; its YAML update path retrieves secret values and must
  not be used. The exact target container name has been verified. Recheck
  current configuration and request safety immediately before any update.
- The publisher's attached identity has unconditional registry-scoped
  `AcrPull` under the registry's legacy permission mode. Prior Job runs pulled
  the old image, and a prior isolated Job using the publisher identity accessed
  the Fabric SQL catalog; neither proves a complete run of this candidate.
- Writer coexistence is **not yet established**: the two obsolete
  zero-traffic revisions are inactive, but the serving legacy revision
  remains active until the replacement is safely staged. Do not update or
  execute the publisher under this plan while it remains reachable.
