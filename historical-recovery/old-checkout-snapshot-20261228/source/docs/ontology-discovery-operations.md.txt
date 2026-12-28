# Ontology discovery shadow operations

Phase 13 operates only in **shadow mode**. Model-derived relationships may be
reviewed and measured, but they must remain absent from authoritative
candidates, immutable stages, the active generation, exports, and all
consumers. There is no release, canary, allowlist, or activation option in the
live validator.

Curator input is bounded by the complete serialized prompt, not record counts
alone. Whole semantic records and tags are never truncated to make a batch fit.
Full inventory ancestry (`lineage_json`) stays in durable evidence; the advisory
prompt carries an explicit content-hash reference instead of expanding that
ancestry. Canonical `payload_json` is rendered as structured inert `payload`
with a durable content-hash reference, avoiding double escaping while retaining
every semantic field, tag and number. Noncanonical JSON retains its exact
original string, including duplicate keys or numbers that would not round-trip.
Individual raw provider-property values exceeding 1,024 estimated tokens in
canonical physical ARM resource payloads become explicit durable references.
Each retains its property key, content hash and durable location. All ontology
fields, tags and dependency declarations remain inline, and the full original
payload remains durable. Referenced content is explicitly not visible in the
prompt and cannot support inferred facts or hash-only citations.
Token-aware packing reserves space for bounded schema-repair feedback,
keeps each pair's cited evidence together, and fails explicitly when an
indivisible record cannot fit. It limits candidate pairs to three per request
to leave complete-output room
within the unchanged 2,000-token response cap. The prompt explicitly lists
trusted citation identifiers; pair/resource IDs and durable-reference hashes
are not citations. A batch without trusted citations requests an
`insufficient_evidence` result, not invented evidence. Incomplete Responses
envelopes fail strict validation even when their text happens to parse.
A fixed three-member lifecycle allows nine
coordinator passes so each member can exhaust its three-attempt limit.
Manual validation replicas have a 2,100-second platform limit to cover the
existing 1,800-second durable run deadline plus startup and settlement.
Scheduled production replicas retain their 900-second limit. Platform success
alone is not lifecycle acceptance; the validator must still observe the durable
full/incremental results and independent cleanup.

The pinned Foundry curator dispatches at most 16 batches concurrently; borrowed
providers and subclasses remain sequential. Attempt receipts are task-local.
With the durable run store, dispatch uses waves of up to 16 batches. A wave
persists all evidence in one atomic write before calling providers and
acknowledges validated results in one atomic, fenced write after every request
succeeds. Conflict or provider failure leaves the unfinished wave replayable;
previously acknowledged waves remain durable. Replay skips dispatched batches.
Ownership, source identity and each batch revision are checked under the store
lock before installing any acknowledgement. This reduces whole-ledger writes
without caching authority or changing the state schema.
Source ingestion, immutable-generation mapping and dependency reads run off-thread
with lease renewal every 20 seconds, so acquisition longer than the initial
60-second claim does not consume retries by losing ownership. Snapshot binding
uses the latest renewed revision and retains the original owner/fencing token.
Acquisition cancellation drains the owned ingestion thread without binding its
result; an expired lease is never revived. Dispatch then renews the still-valid
claim before starting workers.
While dispatch is active, the same fencing token renews every 20 seconds without
extending the run deadline. Renewal failure stops and drains outstanding work.
Evidence writes recheck ownership, cancellation and time inside the durable
store lock; cancelled background writes are joined before processing exits.
Standalone coordinator completion and failure use the refreshed durable run
revision after renewal, while retaining the original owner and fencing token.

Coordinator diagnostics correlate `ontology_stage` events by `run_id` and
record monotonic elapsed milliseconds for source acquisition, batch planning,
wave persistence, provider execution, acknowledgement, candidate validation,
publication dispatch and reconciliation commit. Interrupted stages log only
the exception type, bounded application module/function/line and an allowlisted
failure reason. Arbitrary exception text, filesystem paths, local variables,
credentials, prompts and raw evidence are never emitted by these stage logs.
`ontology_selection` records the actual epoch, cursor and selected connection;
a fresh maintenance command does not override an existing active epoch.
`ontology_connection_identity` records the declared credential kind and boolean
comparison with the platform MI, not client IDs or secret references.
The bounded provider-code allowlist includes `CapacityNotActive` so an
unavailable Fabric capacity is distinguishable without logging provider bodies.
`ontology_source_manifest` reports manifest shape and whether Monitor readers
and identity bindings are configured; it does not log manifest contents.
`ontology_batch_plan` reports the total workload;
`ontology_dispatch_progress` advances only after a complete wave has durable
acknowledgements. `ontology_source_projected` distinguishes inventory size,
advisory candidate count, evidence count and coverage.
These diagnostics do not change batching, retries, budgets or acceptance.
An `insufficient_evidence` response is an acknowledged advisory result, not
proof that maintenance admission or publication succeeded.

Connection-scoped ingestion binds source-status records to the configured
tenant even when acquisition fails or returns no inventory. Conflicting tenant
or requested subscription scope rejects publication. This binding preserves
unavailable/stale status and last-known-good evidence; it grants no source access
and does not manufacture resources or dependency observations.

Remote document replacement stages a complete sibling before atomically
renaming it over the live document. Both source and destination ETags guard
the commit. Interrupted uploads leave the previous committed document intact;
stale destinations cannot be overwritten, and changed staging files are not
deleted. This avoids the truncate/append/flush window of in-place uploads.
An interrupted staging file is never accepted as a checkpoint.

New remote documents are also staged first, then published with a
source-ETag check and a create-only destination condition. Local create-only
writes and initial revision-checked writes use an atomic link to a fully
written sibling. If staging fails or its
acknowledgment is ambiguous, a temporary sibling may remain; do not delete it
without independently establishing ownership and quiescence. If a final rename
acknowledgment is lost, inspect the destination before retrying rather than
assuming either success or absence. These local-code safeguards have not
qualified the deployed OneLake behavior or older writers; the live fixture gate
remains closed. Product-receipt scans exclude only the known local and remote
staging-name shapes from receipt numbering; staging files are never accepted as
receipts or deleted by the scan.

For OneLake control documents, only a 404 with `BlobNotFound` or `PathNotFound`
establishes that a file is absent. Capacity outages, generic `NotFound` and
other unrecognized 404s surface as storage errors rather than empty state.
If a document disappears after its properties were read, snapshot, write and
delete operations report a concurrency conflict rather than treating it as a
new document. Ordinary `read()` retains its existing fail-open behavior for
other generic HTTP or malformed-document errors; strict reads do not.
The dataset filesystem uses a properties request instead of the SDK's
`exists()` shortcut, which discards the reason for a 404, and surfaces
unavailable or ambiguous responses from file and directory operations.

The fixed read-only collector checks document size before download and reads an
ETag-pinned snapshot. The coordinator and publisher-dispatch ledgers each have
a 128 MiB bound because complete inventory batches, retained failed-attempt
history and receipts remain durable
there; fixture and connection-registry documents retain their 2,000,000-byte
bound. Overflow fails explicitly rather than truncating
records or treating missing evidence as acceptance.

Injection validation joins the tagged dispatched batch to exactly one succeeded
run and its publisher dispatch using run, source-generation, and connection
hashes. The run must belong to the prepared fixture and its unique final
success actor must match an authorized successful selection in the validated
drain. Interrupted or unrelated historical runs remain auditable but cannot
satisfy that join. Missing or malformed completion history, conflicting
dispatches, or multiple completed injection lineages fail closed; retained
history is never deleted to make a check pass. Inventory provenance requires a
separate ETag-pinned read of the selected run's immutable source snapshot.
The collector verifies the content digest, run, connection, source generation,
and tagged inventory record before reporting that stage. Conflicting resource,
payload, or subscription identities are rejected; an absent snapshot is
reported as unavailable, not inferred from the batch. At most 16 matching
snapshots are read, each with a 128 MiB limit. The compatible evidence image
must emit both the completion-process hash and source-snapshot projection;
older images cannot establish the complete join.

The collector does not currently capture a complete, independently verifiable
curator runtime trace. Configured tools and a dispatched batch do not establish
which tools ran, whether their scope changed, or whether mutation was attempted.
Nor does a pending dispatch prove that staged, active, or consumer model edges
are absent. The collector reports those locations as unknown, while still
surfacing model-marked candidate edges it actually sees. The validator reports
`curator_runtime_trace_unavailable` and `authoritative_model_edges_unavailable`,
refuses lifecycle Job starts and revalidates previously saved lifecycle
evidence before publication Job starts and finalization. Publication evidence
also requires an integer zero for authoritative edges and an explicitly empty
runtime Job-start grant list; missing or boolean values are not proof. Do not
waive these gates: acceptance requires trustworthy runtime evidence correlated
to the selected run and batch, including denied attempts, and direct observation
of every authoritative edge location, followed by qualification of the
collector and deployed images. Sanitized publication and finalization failure
reports list these missing qualifications and flag other invalid evidence.

Preflight also stops before starting the evidence Job with
`runtime_role_evidence_unavailable`. The existing five-item reconciliation
receipt reports that intended assignments were found, but does not bind its
results to the Job's principal and exact targets or prove the absence of
additional effective Fabric, OneLake, and Azure Job-control permissions.
It must not be expanded into synthetic read-only role rows or empty grant
lists. Before reopening this gate, independently establish the live identity,
complete target-scoped access and effective inherited or group-derived
permissions for every relevant runtime identity, including deny assignments
and temporal validity. Previously saved preflight or lifecycle evidence
cannot substitute for this qualification, including on an idempotent resume.

Microsoft Foundry offers [server-side agent tracing](https://learn.microsoft.com/azure/foundry/observability/how-to/trace-agent-setup)
when a project is connected to Application Insights. Enabling it affects all
agents in the project and may retain prompts, responses, and tool arguments;
review access, retention, privacy, cost, and the exact change before enabling
it. A connected resource or sampled trace alone does not establish complete
coverage of denied calls or scope integrity, and must not waive these gates.

## Agent-led maintenance preparation

Phase 14 builds on this shadow runtime; it does not enable model admission.
`build_production_runtime` accepts a borrowed `Curator` implementation for
controlled integration. The default remains the version-pinned Foundry curator.
The runtime closes its own default client, but callers must close injected
clients. Injection does not relax required environment values, distinct storage
roots, or the hard-shadow policy.

Every provider response is checked against the complete proposal schema and
trusted batch references before it becomes a dispatched result. Results retain
a bounded `provider_receipt` with requested/selected provider, execution
classification and hashes. Missing provider metadata is explicitly unavailable;
simulated/imported output is not live native-agent evidence. Cancellation,
generation changes, expired deadlines and lost leases reject late responses.

Native Fabric Ontology Agent unattended proposal authoring remains unestablished
on current supported-interface and identity evidence. Selecting native raises
`UnsupportedPlannerCapability` before transport; an explicit Foundry fallback is
attributed as Foundry with the native denial reason. No browser cookies, private
conversation endpoints, Act operations or definition credentials are introduced.
Native UI/MCP query success is not unattended authoring acceptance.

The executable path is recorded in
`.planning/phases/14-agent-led-ontology-maintenance/`: source corroboration and
incremental baselines, separate schema/format review, prerequisite-bound
admission, candidate-bound materialization/recovery, and governed rollout.
Legacy JSON publication must not be retargeted at the TMDL copy without the
separate compatibility/migration gates. Offline review/replay passing does not
qualify deployment or enable automatic ontology changes.

The source projection supports opt-in `aiops.dependencyResourceIds`
declarations containing exact target ARM IDs and fixed-field
`AppDependencies` observations. The production reader uses the subscription
connection's selected credential to query workspace-based Application Insights
components linked in the in-scope inventory. Its query covers the last day,
takes at most 5,000 rows per workspace, and is bounded to 20 workspaces and
25,000 rows in total. When no linked workspace is found, the source is reported
as unavailable. An unresolved in-scope linked workspace, query or authorization
failure, or partial Logs response is surfaced as unavailable rather than treated
as complete or empty evidence. Unlinked workspace records and linked workspaces
outside the connection's subscription are not queried.

Monitor observations become Application dependency candidates only when:

- The emitting Application Insights component has an
  `aiops.monitorAppRoleNames` tag containing the observed `AppRoleName`, and
  the role binding matches the row's `_ResourceId`.
- The target resolves uniquely to an in-scope ARM resource ID or a normalized
  hostname from a supported inventory endpoint property. Resource tags are not
  endpoint properties, and a role binding cannot authorize a target (or vice
  versa), even when their labels are identical.
- Both physical resources resolve through existing `member_of` relationships
  to distinct, active, in-scope Application entities. The relationships must
  themselves be active and have an empty `retired_at`. In-scope legacy graph
  rows without an explicit connection scope are accepted only when their tenant
  and subscription metadata match. Conflicting, missing, or invalid lifecycle
  and scope metadata degrades coverage and cannot establish a unique binding.
  Truncated, malformed, or ambiguously formatted explicit scopes are not
  treated as foreign history; correctly scoped retired or definitively foreign
  historical relationships do not invalidate a current binding.
- Each membership is independently corroborated by the resource's explicit
  `AppName`/`Application` tag, or by an explicit tag on its current resource
  group or subscription. Subscription inheritance requires an observed,
  unambiguous resource group first. The tag must match the unique active
  Application name. Missing, malformed, conflicting, or out-of-scope
  inventory and parent records fail closed. Legacy edges remain usable when
  these current records establish the binding.

The graph can still display memberships inferred from a sole tagged sibling in
the resource group or subscription, but those heuristic edges alone cannot
support either Monitor or inventory dependency evidence. Do not assign an
Application tag to a resource or parent scope merely to force a validation
pass; it must reflect the owning workload's verified configuration.

Missing, mismatched, ambiguous, synthetic, or out-of-scope observations are
excluded, and stale observations do not support a proposal. Azure Monitor's
`SyntheticSource` is a source-name string: any nonblank value is synthetic,
and observations with a missing or non-string field are excluded rather than
assumed to be real. Resource names and telemetry labels do not establish
identity by themselves. For independent
corroboration, a resource belonging to the source Application may declare a
JSON list of actual target ARM IDs in `aiops.dependencyResourceIds`. Do not add
a role or dependency tag merely to force a validation pass: it must reflect the
owning workload's verified configuration. Repeated events from one source cannot
count as independent corroboration. Stored graph baselines advance only with
successful dispatch and predecessor CAS; partial scans do not retire unseen rows
or establish a complete baseline. Incremental classification also treats
stale, aging, unknown, and unrecognized freshness as non-authoritative even
when coverage is labeled complete. A fresh label and complete paging are
necessary for retirement classification, but do not by themselves prove
authoritative source absence or qualify a live publication.

## Credentialed validation

### Fixed-template lifecycle stages (Plan 13-20)

The deployed lifecycle validator uses one isolated local Azure CLI context
for the approved deployer principal. Set
`AIOPS_DEPLOYER_AZURE_CONFIG_DIR` to that context's directory and ensure the
directory mode is exactly `0700`. Do not set
`AIOPS_EVIDENCE_AZURE_CONFIG_DIR` or pass ambient Azure credential variables:
the separate read-only ARG, Fabric, and OneLake observations run only inside
the fixed evidence Job under its attached managed identity. The deployer
context may read and start only the named saved Jobs; it must not alter their
templates or supply runtime overrides.

Before any lifecycle Job starts, requalify the current validation target and
require its saved Job templates, roots, and tags to match fresh Plan 19
deployment evidence. Historical template hashes or stale Terraform state and
plans are not substitutes. If the isolated deployer context, fresh target
qualification, or fixed evidence Job identity is unavailable, stop before
starting Jobs; do not fall back to an interactive operator profile.

For Key Vault-backed source credentials, explicitly allowlist the existing
credential secret names with Terraform's
`ontology_source_credential_secret_names`. The coordinator receives
`Key Vault Secrets User` only on those secrets in the managed vault. The
default is empty; it does not inherit the API's broader secret-write role,
and no publisher or evidence identity receives credential access. Review the
exact secret-scoped role changes before applying and before fixture selection.
Existing vault network/private-endpoint restrictions still apply.
Fresh qualification compares the coordinator's live secret-read assignment
scopes and principal to the reviewed Terraform secret grants and checks the
role's exact read-only data actions. Vault-wide, unreviewed-secret, wrong-
identity, write-capable and other additional Azure roles remain rejected.

For an already-deployed release, collect a separate read-only qualification:
save a fresh Terraform refresh-only plan and its JSON privately, then run
`scripts/collect_ontology_deployment_evidence.py` with
`--live-validation-plan-json`, `--job-image-digests-json`, the reviewed
`--api-digest` and `--web-digest`, `--deployer-client-id`, and a fresh `--output`.
The image map uses Terraform Job names (`ontology_discovery`,
`ontology_publisher`, `ontology_rbac_validation`, `ontology_fixture_prepare`,
`ontology_fixture_cleanup`). This mode rejects resource changes and mixed
deployment inputs, compares the reviewed configuration to two live Job reads,
and verifies identities, roots, image pins, and effective role boundaries.
Fixture bindings must be complete: tenant/subscription bindings are paired;
a source-registry binding must match the API registry and remain distinct from
all validation roots. Root comparisons resolve local path and symlink aliases
and treat equivalent `abfs` and `abfss` OneLake paths as the same capability.
They conservatively compare both literal and percent-decoded URI forms.
Plan qualification requires non-overlapping API and coordinator roots, rejects
duplicate critical environment
names even when a value is secret-backed or unknown. It also rejects forbidden
API capability names regardless of how they are bound and any secret-backed
fixture Job environment entry; unrelated API secrets remain supported.

The resulting schema-2 artifact has `status: qualified` and `live.applied: false`.
It proves current fixed-template qualification, not a deployment apply, completed
lifecycle, or phase acceptance. Preserve historical applied evidence. Pass the
fresh artifact explicitly with `--deployment-evidence <path>` on every deployed
stage, using fresh output/checkpoint paths for a new attempt. For a portable
target, also pass `--reviewed-plan-json <path>` on **every** stage. This must be
the same nonmutating private plan JSON used to collect that qualification, with
mode `0600`; Terraform JSON can contain secrets. The collector resolves app and
Job names from the reviewed resources, while the validator derives the exact
six Job targets from that plan and checks their current Terraform state, Azure
scope, identities, secret-reference names and templates. The evidence and
fixture Jobs retain their separately validated fixed-template contracts.

Without `--reviewed-plan-json`, the Job validator retains its historical
fixed-name allowlist; it does not infer a new deployment target. Omitting
`--deployment-evidence` likewise retains the historical evidence default, not
the newest private qualification. Resumed and idempotent stages require the
same reviewed Job registry and template/root/tag contract as preflight. A
changed qualification or registry requires a new attempt, not reuse of an
earlier checkpoint. The portable path rejects init containers, volumes and
volume mounts rather than treating those unverified execution surfaces as safe.

Qualification checks role boundaries when evidence is collected, not on
every subsequent stage; recollect after access changes. Live templates are
checked before and after execution, but those reads do not atomically fence a
concurrent control-plane template change. Independently exclude template
writers throughout execution. Neither a qualification artifact nor these
checks authorize a Job start or establish publication readiness.

Source-bound fixture releases also require exactly one eligible source
connection in the API registry: active, in `development`, `test`, or
`validation`, explicitly opted in with `ontology_discovery_enabled=true`, and
carrying an active credential reference. The prepare Job rejects both zero and
multiple matches before creating fixture records. For a new drill, prepare
creates a validation mirror with a generated
`ontology-fixture-<drill>-head-change` ID for the first source-bound member;
the original source ID is never inserted into the validation registry. The
mirror retains the source tenant, subscription, and credential reference, and
stores only a hash of the source ID for lineage. Because dataset paths are
derived from connection IDs, the mirror resolves to a separate per-connection
path. Prepare reads but never writes the source registry. Every cleanup target
therefore retains the strict fixture prefix, including when the source ID is
`demo`. This local contract does not qualify the currently deployed image.
Prepare still rejects an existing reserved fixture namespace regardless of
case, including a case-insensitive ID collision during insertion. The three
fixture connections are validated against one strict registry snapshot and
inserted in one snapshot-checked write, so a failed batch cannot leave a
partially inserted fixture set or replace a same-revision registry change
after preflight. Before either registry or scheduler write, prepare records a
conditional `preparing` intent binding the generated IDs, secret-safe
connection content, owner, fence, and exact initial epoch. Prepare requires an
empty scheduler epoch namespace and records `prepared` only after rechecking
the fixture content, registry revision, and pristine epoch. A concurrent change
fails without a prepared receipt. Preparation evidence independently compares
the intent against the observed connection content and initial epoch and
rejects an already-selected epoch or any fixture run. Its run projection
separates fixture runs from unrelated direct-maintenance history and fails
closed when a run cannot be associated with a connection. A resumed drain
needs its original pre-selection evidence; a progressed snapshot alone is
insufficient. Before each subsequent coordinator pass, the validator compares
the current control, registry and epoch identity with that initial proof and
validates the ordered cursor/attempt history. It also checks the total epoch
namespace, including unrelated drained epochs, before preparation or cleanup.
These checks do not prove downstream worker quiescence or qualify live images.
Before cleanup, the collector also projects all fixture publish and rollback
dispatches by case-normalized connection ID, independently of run checkpoints.
The validator rejects a missing ledger observation, unidentifiable or ambiguous
dispatch records, and staged, pending, retrying, or claimed fixture work. This
observation includes only hashes and closed-vocabulary statuses; a missing
dispatch ledger is not treated as an empty one. The observation fails rather
than truncating if more than 256 fixture dispatches are present.
The live validator independently refuses to start the cleanup Job until
coordinator workers and downstream publication are proven quiescent; a
terminal run or a snapshot of dispatch status alone is not that proof.

For an interrupted `preparing` intent, cleanup or an expired-fixture sweep
first conditionally changes the control to `aborting`, then fences the IDs in
coordinator state. Recovery refuses any fixture run, including a terminal run,
or an epoch that differs from the exact initial snapshot. It deletes only the
complete, content-matched fixture set; if the set is absent, it instead
conditionally advances the registry revision to invalidate the preparer's
original snapshot. It removes the matching epoch, verifies both namespaces,
and records `recovered`, never `cleaned`. Missing or changed content, a partial
set, an unrelated epoch, or an active competing writer requires review rather
than widening deletion. Lost acknowledgments can be retried from `aborting`.

Source and validation registries must have unique normalized IDs, including raw
duplicate and legacy `connectionId` rows; renewal and cleanup fail closed on
ambiguity. Before recording `cleaning` or deleting anything, local cleanup
appends a coordinator-state retirement fence bound to the exact owner, fence,
fixture IDs, connection content, and scheduler epoch; it refuses a nonterminal
fixture run. It then persists a matching `cleaning` intent and deletes only the
canonical drill-derived fixture IDs in one snapshot-checked registry write.
Epoch removal requires the matching retirement and unchanged epoch, and both
deletions are read back. A detected registry, epoch, or control change prevents
a success receipt. If the retirement is committed before the control write,
the independent collector reports `retirement_pending` instead of treating the
still-`prepared` record as valid preparation evidence. Cleanup acceptance also
requires the collector to observe a retirement record bound to the final
control intent and to compare its connection and epoch digests with the
independently observed pre-cleanup state; a missing or mismatched record
cannot be inferred from empty registry state. This is a snapshot observation,
not proof against later or legacy writes. A subsequent cleanup, or an
expired-fixture sweep, can finish only when the prefixed IDs and retained
bindings still match; a partial set or changed binding fails closed. Resumed
cleanup records `recovered`, not `cleaned`, so it cannot satisfy normal
lifecycle acceptance and requires a fresh drill.

Local cleanup can also recover a prepared version-1 fixture from the original
all-generated-ID template. It requires the exact drill-derived IDs, original
fixture tenant, subscriptions and managed-identity credentials, as well as the
same owner, fence, membership and epoch checks. A partial set, a noncanonical
ID or a changed binding still fails closed. Version-1 fixtures cannot be renewed;
cleanup and expiry sweeps record `recovered`, never current lifecycle
acceptance. This compatibility is not evidence that the deployed image contains
the updated implementation.

Registry, scheduler state, and fixture control are still separate updates, not a
distributed transaction; readbacks do not exclude concurrent writers. The
new preparation recovery covers only records created after its durable intent;
older interrupted preparations without such a record still require review.
The local retirement fence remains in coordinator state after cleanup; current run creation, retry,
claim, evidence-batch writes, scheduler selection, and reconciliation paths
reject its fixture IDs. This does not drain downstream dispatch or publisher
work and does not prevent an unqualified registry or state writer from
bypassing the fence.
The local run-store reader rejects unrecognized top-level state fields and
explicit unsupported schema versions instead of silently discarding them;
versionless legacy documents and known versions 1.0.0 through 1.4.0 remain
readable. A state containing retirement records uses schema version 2.0.0,
requires a nonempty validated retirement list, and current writers preserve
that list append-only. Its writer also rejects unrecognized in-memory state, invalid
top-level revision/fencing counters, revision jumps, and decreasing fencing
counters. Document-backed writes use the ETag of the state they originally
read; local-file writers compare the original content under their shared lock.
This rejects intervening changes even if the revision is unchanged. This protects
only writers containing those guards: the repository baseline writer does not
reject unknown schema versions and omits retirement records when writing.
Deployed versions are not qualified, and a schema version alone cannot exclude
such a writer. Mixed-version and deployed-image qualification of preparation
recovery and in-flight-work protection remain required before a live drill.
Local fixture-control readers reject malformed counters, unsupported fields and
unknown receipt shapes rather than discarding them. The lifecycle refuses
unrecognized drill statuses; the evidence collector counts them as active
without emitting the raw status. The maintenance target requires exactly one
nonterminal drill and that drill must be `prepared`. Fixture-control writes
are conditional on the ETag of the validated read, including when a competing
write preserves the revision. These checks do not protect against older writers
or establish a cross-store retirement protocol.
Strict fixture reads and the independent evidence collector share registry
validation: malformed headers and revisions, invalid active states or metadata,
missing IDs, and case-insensitive ID collisions fail closed. Legacy
`connectionId` records and the default-active behavior remain supported.
Coordinator reads require exact correspondence between each epoch's member map
and member order, unambiguous IDs, and valid counters and cursor. The runtime
rejects unknown epoch states or outcomes; the collector counts them as active
and emits `unknown`, rather than treating them as terminal. The collector also
rejects malformed coordinator, command, and dispatch collections rather than
reporting the invalid records as absent. These checks do not prove that
in-flight or downstream work has stopped, or that deployed writers preserve a
retirement fence.
Registry mutations use the ETag of their original read or a local content hash
under the shared writer lock; create-only writes protect a previously missing
registry. Fixture preparation carries its preflight snapshot into insertion,
and cleanup carries the validated content snapshot into deletion. Onboarding
read-modify-write paths also bind their original snapshot, with bounded retries
for operation-state updates. Legacy direct store writes remain revision-only,
and older deployed writers may ignore these guards. A local content hash detects
changed bytes, not a transient change that is later restored to identical bytes.
None of these guards makes registry, coordinator, and control updates atomic.
Registry writes refuse to replace corrupt local JSON. The checkout requires
`AIOPS_SOURCE_CONNECTION_HOME` for preparation, cleanup, and expired-fixture
sweep so all four capability roots can be checked for separation. Cleanup and
sweep do not modify the source registry and reject non-prefixed connection
IDs. The Terraform template retains the source binding already present on the
deployed cleanup Job; this does not update or qualify its pinned image.
Read-only inspection on 2026-11-08 of prepare image
`sha256:d45266823b5dbaa15b3e870967cc1c384998026920e4025371d8f97373a36e13`
found that its runtime copies the original source ID into the validation
registry. The independently pinned cleanup image
`sha256:faf636fa1a1a8bc442aedfdc239914df17d699d6e59a40af8dd54a6c7243fb43`
has no fixture-prefix check and deletes the listed validation-registry IDs
after owner and fence checks. An offline probe of the extracted methods
confirmed this behavior without changing the separate source registry. Do not
start these images for a fixture drill; the local cleanup guard is not present
in the deployed cleanup image, and fixture retirement is not fenced there.
Job read/start authority
does not grant AIOps API access; use an existing appropriately scoped API
principal to review source eligibility. Do not broaden grants, manufacture
credentials, weaken cardinality, or alter the saved template as a workaround.
After a failed prepare, independently check fixture counts through the fixed
evidence Job before deciding whether cleanup is necessary. The current live
lifecycle validator refuses every new fixture prepare, including when a template
has no source binding or has the exact `generated-prefix-source-mirror-v2`
marker. A matching template and immutable image digest do not establish which
implementation the image contains. Independent code-to-image qualification,
retirement fencing, and a recovery plan for interrupted preparation are needed
before reconsidering that gate. It also refuses all coordinator and cleanup
starts for an existing fixture, including one with prefixed IDs: the current
prepare template cannot establish the existing fixture's provenance, and
retirement fencing has not been qualified.
Evidence for a version-2 fixture also requires canonical drill-derived IDs,
not merely the fixture prefix.
This keeps a source such as `demo` outside the cleanup set and gives its
validation mirror a distinct ingestion path; it does not authorize a live Job,
deployment, or source-registry change.

### Independently pinned Job deployments

The six ontology Jobs support per-Job immutable digests through
`ontology_job_image_digests` (`coordinator`, `publisher`, `rbac_validator`,
`evidence`, `prepare`, `cleanup`). Unspecified entries retain the existing
`ontology_discovery_image_digest`/tag fallback. Use `ontology_job_resources`
to keep their CPU/memory independent of shared API sizing; omitting it preserves
the previous sizing fallback.

The evidence reader can pin its already-qualified revision origin and application
scope with `ontology_evidence_api_url` and `ontology_evidence_api_scope`.
Otherwise it uses the canonical API origin and shared audience. Its Terraform
configuration does not depend on the API app resource, so targeting the evidence
Job cannot pull a shared API rollout into the dependency graph.
`container_app_additional_workload_profiles` retains existing dedicated
environment profiles alongside Consumption; it does not select them for apps.

Confirm all selected digests exist in ACR and review a fresh saved plan. A
targeted plan can still include dependency changes: reject any unapproved
environment, API, identity, registry, sizing, routing or trigger change. These
inputs are not permission to rebaseline the historical Plan 19 hashes; fresh
deployment qualification remains required before a fixed-template lifecycle.

An accepted grant PATCH is not proof that the API revision is serving it. Check
the latest revision's replicas and health before probing the isolated curator
connection. Zero-traffic active revisions can exhaust a dedicated profile, but
zero traffic does not establish that a revision is unused: inspect revision-pinned
URLs in every app and Job first, especially `AIOPS_EVIDENCE_API_URL`. Keep those
origins active and retain rollback history when retiring unreferenced replicas.
If startup reports
an ACR401 while admin login is disabled, verify the already-attached apps identity
has registry pull access. The separately targeted
`azapi_resource_action.ontology_curator_api_registry` reconciles only the matching
registry entry to that identity and preserves other entries. It never echoes
redacted secrets, changes the template, adds roles or increases node capacity.
Review its exact saved plan independently; do not apply the full API resource to
repair unrelated drift. A healthy revision and actual four-tool discovery remain
required before promoting the immutable curator candidate.

Container Apps Jobs should pull from ACR using their attached managed identity,
not the registry admin credentials. The publisher identity needs `AcrPull` scoped
to the registry; creating that assignment requires role-assignment write
permission, which Contributor does not provide. After importing an existing
publisher assignment, Terraform ignores only the create-time
`skip_service_principal_aad_check` option, which Azure does not return on
readback. The role, principal and scope remain managed. Restoring a scheduled
inventory Job's registry access also resumes its production writes, so qualify
its source completeness and publication safety before changing that Job.

Maintenance authorization is separate from curator tool access. Configure only
the selected maintenance service-principal object ID through
`ontology_maintenance_principal_id`; its reader and `ontology_maintainer` grants
are scoped to the deployment subscription. The latter requires an asserted app
role even when the trusted-subject reader fallback is available. Admin/operator
do not imply maintenance. The maintenance collector also reads status, so its
principal needs reader in addition to the explicit maintainer role.

Use `python -m scripts.configure_ontology_maintenance_roles --application-id <id>
--principal-id <object-id>` for a read-only additive plan. Review the returned
`plan_sha256`, then pass `--apply-plan-sha256 <hash>` only through the validated
deployment workflow. This preserves existing roles/IDs/assignments, permits
Application membership only on reader, adds the explicit maintainer role, and
assigns just those two roles to that SP. Operator/admin stay User-only. Do not
run the legacy app-role replacement script for this repair. Review a separate
saved plan for `azapi_resource_action.ontology_maintenance_api_grant`: it may
change only the reviewed immutable API image and that subject's exact grants,
preserving all other live container fields. If the curator identity is also
enabled, review its separate grant as well: the curator patch runs first and
the maintenance patch retains both grants and the reviewed API image. Apply
these targeted reconciliations separately from other API template changes, and
refresh the live snapshot before further API planning. Do not mutate a running
lifecycle; first independently prove fixture cleanup and inactive Jobs.
Reacquire a token after assignment and verify the actual next-full/following-
incremental runs, not merely maintenance command acceptance.

The maintenance API collector proves only the authenticated admission and
returns hashes for the command and connection; it must not claim either run.
The fixed evidence Job independently matches those hashes to the completed
coordinator authorization audit and the reconciliation ledger. The live
validator accepts the sequence only when post-audit results show a full run
followed by an incremental run, starting the unchanged coordinator template
only while that evidence is still pending.

Once fixture images and lifecycle safety are independently qualified, live
validation requires a prefix-only fixture and the lifecycle stage after
preflight. The current validator does not resume an active fixture, so the
following collection and resumption workflow is not yet available. Run
`scripts/collect_ontology_maintenance_evidence.py` with `--validation-fixture`,
the API URL/audience and isolated deployer Azure CLI directory, and an empty
JSON contract (`{}`) on stdin, for example:

```bash
printf '{}' | uv run python scripts/collect_ontology_maintenance_evidence.py \
  --api-url "$AIOPS_EVIDENCE_API_URL" \
  --api-audience "$AIOPS_EVIDENCE_API_AUDIENCE" \
  --azure-config-dir "$AIOPS_EVIDENCE_AZURE_CONFIG_DIR" \
  --output "$AIOPS_ONTOLOGY_MAINTENANCE_EVIDENCE" \
  --validation-fixture
```

The API resolves the active `head-change` fixture from both its isolated
connection registry and the durable fixture-control record; it rejects
missing, expired, incomplete, inactive, or mismatched fixture sets. Pass the
resulting evidence file with `--maintenance-evidence` when rerunning the same
deployed lifecycle stage with its existing `--output` and `--resume-file` after
the resume guard has been lifted. The local prepare implementation can renew
one expired, owner- and fence-matched fixture for two hours by changing only
the control expiry and appending a receipt; it does not rewrite connections,
credentials, scheduler position, or run history. Do not start a deployed
prepare Job to renew a fixture until its exact image has been qualified.
The evidence collector validates every renewal link and the current expiry;
the validator rechecks freshness before each coordinator start. It requires
exact active fixture ownership, membership, fence, role and credential
bindings, and checks all registry rows for case- or whitespace-equivalent
fixture IDs, including legacy `connectionId` fields. It also requires durable
scheduler history and verified authorization
receipts; a registry-derived hash or snapshot difference alone is not proof.
Deploy compatible collector and validator revisions together, since older
evidence images do not emit these fields. The validator checks the evidence
schema before starting fixture preparation. A failed drain or injection proof
stops before cleanup. The checked-in cleanup implementation rejects
non-prefixed connection IDs, but an older deployed cleanup image lacks that
guard. Independently qualify the exact image before authorizing cleanup; never
assume it protects a connection such as the real `demo` SPN. Never use
cleanup/re-preparation as an expiry workaround or reuse an earlier maintenance
evidence receipt.

Cost Management actuals are a best-effort side channel for ordinary ingestion:
ingestion logs failures and continues without cost rows, but waits for the
query before publishing its source snapshot. Ontology replacement is stricter:
when cost collection is enabled, failed, throttled, partial, schema-incomplete,
or continued responses cannot prove an empty cost partition. The coordinator
refuses the replacement and retains the prior change watermark. It requires the
daily cost, date, currency, resource, group, and service columns and currently
does not follow Cost Management continuation links. A successful empty window
can retire cost rows only within that window; older rows are retained. When
cost collection is explicitly disabled, prior cost rows are retained instead
of being treated as absent.

The client retries HTTP 429/503 and honors the standard,
Cost Management entity/tenant/client/client-type, and QPU retry-after headers. If the
longest requested delay exceeds 30 seconds or a header cannot be interpreted
safely, the cost request fails without retrying early; ingestion continues
without cost rows for that subscription. The limit applies per retry, not to
the total acquisition time. For a failed cost acquisition whose inventory
generation is persisted, the coordinator carries the latest provider retry
boundary into the durable run and scheduler epoch. It does not claim that
logical run before the boundary, including after a scheduler restart or epoch
replacement. If the boundary cannot be interpreted, the run fails rather than
retrying automatically. If it falls beyond the run deadline, the run expires
without another request. Ordinary ingestion remains best-effort.

This is not a shared rate limiter: other logical runs, connections, clients, or
an interrupted worker that cannot persist its response may still issue requests.
Do not assume it enforces a tenant-wide or client-type-wide throttle budget.
A read-only operator-credential probe on 2026-11-06
returned HTTP 429 with a six-second client-type retry-after header. The previous
client did not recognize that header and could retry after one second; the
local repair honors it. A later bounded probe under the same operator credential
succeeded on its first attempt with 1,198 rows, the expected columns, no
continuation and verified coverage. This does not prove that the configured
connection credential can access Cost Management, or that a live Job will
obtain complete coverage. Repeated HTTP 409 responses
are conflicts, not throttling by status alone; inspect the provider error code
before attributing them to rate limits. The validation maintenance-target API
can also return 409 for an unavailable, expired, or mismatched fixture; that is
a separate condition from a Cost Management response.

### Prerequisites

- Azure CLI is authenticated to the deployment subscription.
- The selected runtime is `prompt-agent`. Stop and replan if the approved
  selection is `hosted-agent-exception`.
- `AIOPS_FABRIC_CONFIG` identifies connection metadata, but its ordinary
  `fabric.workspace_id` and `fabric.lakehouse_id` are production resources and
  are never used as Phase 13 state defaults.
- Phase 13 state and RBAC-validation workspace/lakehouse IDs are supplied
  explicitly or resolved from canonical Terraform outputs.
- `FOUNDRY_PROJECT_ENDPOINT` and `FOUNDRY_ONTOLOGY_AGENT_NAME` identify the
  deployed proposal-only curator.

Set the non-secret target values in the operator environment:

```bash
export AIOPS_FABRIC_CONFIG=/secure/path/fabric.setup.yaml
export AIOPS_AZURE_SUBSCRIPTION_ID=<subscription-guid>
export AIOPS_ONTOLOGY_RESOURCE_GROUP=<resource-group>
export AIOPS_ONTOLOGY_JOB_NAME=<scheduled-job-name>
export AIOPS_ONTOLOGY_STATE_WORKSPACE_ID=<phase13-state-workspace-guid>
export AIOPS_ONTOLOGY_STATE_LAKEHOUSE_ID=<phase13-state-lakehouse-guid>
export AIOPS_ONTOLOGY_RBAC_WORKSPACE_ID=<rbac-workspace-guid>
export AIOPS_ONTOLOGY_RBAC_LAKEHOUSE_ID=<rbac-lakehouse-guid>
export AIOPS_ONTOLOGY_RUNTIME_SELECTION=prompt-agent
export FOUNDRY_PROJECT_ENDPOINT=<project-endpoint>
export FOUNDRY_ONTOLOGY_AGENT_NAME=<curator-agent-name>
```

Use a service-principal config created for this deployment by setup; the
neutral `fabric.config.deploy.yaml` requires runtime bindings and is not a
standalone operator config. Existing, independently managed inventory jobs
need the selected deployment scope and Fabric target bindings reconciled
separately before rollout. These bindings do not qualify source publication.

Run the release-closing shadow gate:

```bash
uv run python scripts/validate_ontology_discovery_live.py \
  --shadow \
  --assert-authoritative-model-edge-count-zero \
  --assert-release-status blocked-or-pending \
  --fail-on-threshold \
  --fail-on-missing-evidence
```

The command:

1. validates Azure subscription context and the exact Phase 13 state and RBAC
   Fabric resources;
2. reads the deployed Foundry curator and checks prompt kind, active state,
   `gpt-5.4-mini`, and the exact four read-only tools;
3. captures at least two successful scheduled no-click executions, then starts
   and waits for two finite non-production executions to prove run-now and
   restart behavior;
4. executes duplicate-suppression, restart, 50/200/40 batching,
   8,000/1,200-token, 60-second timeout, injection, scope, identity,
   publication, stale-writer, consumer, rollback, API, and durable-evaluation
   contracts;
5. reruns Promptfoo with `--no-cache`, launches and terminates loopback Phoenix
   for redaction inspection, runs the `/connections` Ontology automation UI
   tests, and emits every sanitized alert-smoke rule;
6. persists a content-addressed `EvaluationSnapshot` and a per-pair readiness
   record in the isolated Phase 13 state lakehouse, then reconstructs fresh and
   stale outcomes from that durable store; and
7. writes `.planning/eval/ontology-discovery-shadow-YYYY-MM-DD.json`.

No API or web application is built, pushed, restarted, or deployed by this
command. The only cloud mutations are bounded manual starts of the existing
non-production coordinator Job and writes beneath the isolated Phase 13
evaluation state prefix.

## Reading the report

For connections with a successful inventory sync, the coordinator's logical
source generation hashes the connection ID and `last_successful_sync_at`.
`sync_state.source_version` is the ingestion query version and can remain
`1.0.0` across many different inventory snapshots; it must not prevent a real
successful refresh from receiving a new discovery run. Metadata-only edits,
progress updates and failed refreshes do not change the last successful
generation. Connections without successful inventory history retain their
legacy source-version or connection-hash behavior.

Deploying this correction gives successful inventory snapshots their corrected
generation identity without resetting old runs. Existing exhausted failures
remain in the audit history; neither editing their ledger nor rewriting the
query version is a valid retry mechanism. Local regression results alone do
not prove that the deployed coordinator uses this correction.

The scheduler expires overdue nonterminal runs through the store's existing
revision-checked transition before claiming them. Their epoch member receives
an exhausted-failure outcome without refreshing inventory, rebinding evidence,
or consuming another attempt. The original checkpoint remains in audit history.

New source runs retain immutable inventory/monitor inputs in content-addressed
documents under the coordinator's existing state root. A fenced checkpoint
binds their digest before downstream processing. Retries verify the digest,
run, connection and source generation and reuse those exact inputs, including
their observation time; they do not refresh inventory or follow a mutable
`current` pointer. Corrupt/missing snapshots and legacy evidence-bound runs
without retained inputs fail closed rather than rebinding existing evidence.
Legacy flat Monitor bindings are revalidated in memory against their retained
inventory and observations, without changing the snapshot. Before dispatch,
every already-persisted batch must match the newly planned batch exactly.
An `evidence_batch_plan_conflict` stops the run before additional dispatch and
requires a separately reviewed recovery; do not delete batches or reset history
to bypass it.
Completed runs retain the snapshot reference for audit. No additional read or
write capability root is required for that retry snapshot. This does not make
the ingestion service's own predecessor state durable across fresh containers;
the currently configured Job has no shared ingestion root. The local connector
loader now preserves the deployed precedence:
`AIOPS_CONNECTOR_OUTPUT_DIR`, YAML `storage.output_dir`, `AIOPS_HOME`, then
`./data`. Setting an override alone does not establish isolation, storage
permissions, or a valid predecessor. A validation-scoped durable root and
its permissions need separate review and approval.

The checkout's production coordinator and publisher configurations now require
an explicit `AIOPS_CONNECTOR_OUTPUT_DIR` pointing to an isolated OneLake
`Files` directory. Both resolve `connections/<connection-id-slug>` beneath
that directory for the connection-specific ingestion root; production publisher
materialization remains closed. When a runtime is built
with an injected environment, connector loading uses that environment rather
than an unrelated process override. Local validation may omit this setting;
an explicitly supplied local root must be absolute.

The optional Terraform input `ontology_ingestion_source_home` supplies the same
value to both Jobs; its empty default leaves their existing environment
unchanged. Before selecting it, verify source-root isolation and grant the
coordinator write access and publisher read access through the reviewed Fabric
access process. Applying this configuration does not repair legacy dispatches,
qualify remote materialization or fencing, or authorize a live publisher run.

### Publisher source and product safety

The logical discovery source generation is not the ingestion manifest's
`runId`. On 2026-11-06, the digest-verified deployed coordinator put the
logical ID in its publish dispatch while ingestion wrote a separate UUID.
The deployed publisher's `run-once` path uses that logical ID as the Fabric
replay generation. Its resolver expects an actual generation directory and,
for an exact replay, the deployed sync service also requires the manifest ID
to match. The configured coordinator writes container-local ingestion data;
the publisher's configured Fabric source root is OneLake. Neither the ID nor
the storage location is bound end to end.

At 04:36Z on 2026-11-06, a bounded operator-credential read found the
publisher's source root but no matching manifest for any of the three distinct
claimable dispatch source IDs. The dispatch ledger's ETag was stable during
the read. This is a point-in-time observation, not proof of the publisher
identity's access or of any live worker execution.

The deployed manual publisher Job was configured with only `native-preview`,
not `run-once`, and supplied no required `--source-generation` argument. If
its runtime configuration loads, that invocation rejects the missing argument
before processing dispatches. Do not switch it to `run-once` or override its
arguments as a workaround: claimable dispatches share the live publication
boundary and require separately approved recovery and isolation.

Binding the correct inventory ID alone is insufficient. The ordinary
publisher materializer replays inventory rather than writing the reconciled
dispatch candidate, and its consumer checks inspect publication metadata rather
than physical products. An offline run with the local cost-preservation repair
and a simulated ID-only correction promoted a candidate containing a retained
cost row even though its actual local Fabric table omitted that row. This is
not evidence of a live promotion. A safe repair must bind immutable source
identity and location, materialize the candidate itself, independently verify
the physical products and recovery, and preserve the existing admission and
publication boundaries.

The local checkout now creates a versioned binding in each new dispatch for
the logical source ID, verified ingestion generation, manifest digest,
connection scope, observation time and exact source-root digest. The local
publisher verifies the bound source before claiming a dispatch and again before
promotion. Inputs already missing, stale, cross-scope or modified at preflight
remain unclaimed; changes detected later block promotion. Legacy dispatches are
not rewritten. A preflight refusal is logged with an allowlisted reason and a
dispatch digest, without source paths or arbitrary exception text; `run-once`
returns a nonzero status when any dispatch is blocked.

Every source-bound candidate, including one containing model-derived
relationships, requires a candidate-bound materializer with source preflight.
The worker leaves such a dispatch unclaimed when the configured materializer
cannot verify its source, and the publisher repeats the preflight before
staging. A generic maintenance materializer without that capability is not
qualified; this requirement does not authorize maintenance or remote writes.

For maintenance admission, an unscoped inventory entity from the verified
connection snapshot is assigned that connection's scope only when its tenant
and subscription match. Existing scope values are not overwritten. Admission
and publisher reauthorization also reject a declared scope that conflicts
with a present tenant or subscription field.

Validation, maintenance admission, restoration and candidate evidence use the
same model-edge classification: source values are trimmed and case-folded,
and an explicit `model_derived: true` also marks a row. Classification does
not make noncanonical rows admissible; the maintenance authorizer still
requires the exact canonical row and current release. Publication requires an
authorization receipt with a valid digest and a model-row count matching the
validated candidate, both before and after staging.

The deterministic publisher path is currently limited to an explicitly
configured, single-connection **local validation** target. Set
`AIOPS_RUNTIME_MODE=local`, `AIOPS_ONTOLOGY_VALIDATION_CONNECTION_ID` and
`AIOPS_ONTOLOGY_VALIDATION_SOURCE_ROOT` to the exact connection-specific source
root, in addition to the normal publisher configuration. Alternatively, set
`AIOPS_CONNECTOR_OUTPUT_DIR` to the shared source home; the connection-specific
root is then derived from the validation connection ID. If both roots are set,
they must identify the same source. It writes the staged
candidate, reads the physical ontology products at pinned Delta versions and
uses the local Fabric sync lock across materialization and pointer promotion.
Before promotion, the complete product table set, row counts, membership
hashes and catalog are recomputed from the immutable staged candidate and its
authorization, not trusted solely because a receipt's own digest matches.
Resumed publication and physical recovery also reject incomplete or
inconsistent retained receipts.
The writable command, dispatch, publication, sink and optional drill roots must
be disjoint filesystem paths, separate from both configured source roots.
URI roots are rejected; network-mounted filesystems are not detected and do
not qualify as a proven local locking boundary.

An explicitly configured local maintenance runtime can use the same validation
connection and source-root settings with its separately supplied maintenance
authorizer and target binding. It verifies the source against that target
before claim, rereads it before promotion, and uses the local Fabric sync lock.
Restoration still requires independent current restore authority, even when the
original source is unavailable. Legacy dispatches without a source binding
retain their previous maintenance authorization path and do not gain source
verification. This local facility does not qualify production publication.

Coordinator, fixture and publisher capability roots, production API capability
roots, and roots checked by the deployment-plan validator must not be equal
or contain one another. The checks resolve local symlinks and conservatively
normalize OneLake URI scheme, case, dot segments, and possible layers of percent
decoding. This may reject distinct literal names when a decoded form overlaps;
other sibling paths are allowed. The checks do not resolve Fabric item names
versus IDs, shortcuts, or changed symlinks after validation. Non-production API
defaults may share a local parent for development. Distinct paths alone do not
prove that Fabric identities have appropriately separated permissions. A saved
plan containing unresolved root values cannot prove their isolation; compare
resolved connection-specific ingestion and consumer roots across components
before starting a live validation.
Connection-scoped ingestion, inventory refresh and Fabric sync renew finite
remote leases and check validity before consequential writes. Their local
guards measure validity from the start of acquisition and renewal; a stalled
or late renewal cannot revive an expired owner, and renewal failure during a
normal shutdown is surfaced. Shutdown waits for an in-flight renewal to return
before releasing the lease. Both remote lock files, Fabric sync directories,
and source dataset directories are created with `If-None-Match: *`, so a
create attempt does not intentionally replace an existing path or break its
lease. Only confirmed existing-path and lease-contention responses are
treated as such; authorization, path conflicts and other service failures
remain errors. This behavior is tested against SDK requests and simulated
service responses, not qualified against live OneLake. Fabric sync rechecks
after progress callbacks,
before Delta commit attempts, between Gold table writes, immediately before
the staged Gold pointer is renamed, and before each rollback attempt; it stops
rollback and does not publish a failure state if the lease is lost. If
ownership is lost after a pointer is already
activated, the active generation can remain changed while its hashes or
watermark remain old; treat that state as requiring reconciliation. Lease
checks cannot fence a remote write that was already in flight at expiry, or
individual network operations and retries inside a call that passed its check.
They do not qualify the remote ingestion or Delta sink for live concurrent
writes. Inventory Delta publication also checks the lease immediately before
each commit. These guard changes are not deployed.
Exact candidate overwrites do not use the `resource_id`/`change_version` skip
shortcut, because other persisted fields can change without a new
`change_version`. If an initial publication fails after a partial write and
there is no authoritative predecessor, the dirty target is not reused
automatically. Existing unowned ontology products are never adopted or
overwritten by this validation path.

If a post-promotion consumer check fails and no predecessor or rollback fence
is available, the local recovery journal is marked critical and the local
locks are released. Promotion remains blocked pending explicit reconciliation.
The pointer is not withdrawn: this implementation has no qualified conditional
withdrawal operation, so consumers may still observe the failed generation.
Treat the target as unsafe until separately reviewed recovery restores a
verified state. If the critical journal write itself fails, that failure is
surfaced and a durable quarantine cannot be assumed. A failed durable-lease
release is also surfaced; local process locks are released even though the
lease may remain in effect until expiry. A failed post-check still initiates
rollback if recording the check fails. When the dispatch failure record can
be persisted, receipt, recovery and cleanup failures are reported by error
class and the dispatch is terminal rather than automatically retried. If that
failure record cannot be persisted, a terminal dispatch cannot be assumed.

This local implementation is not deployed or qualified for remote sinks. It
does not publish the unrelated products of a full Fabric sync, and its local
consumer probes are not evidence that the actual API, agent, export, semantic
model or Fabric endpoints observed the generation. The checkout's ordinary
`run-once` composition now refuses production until a qualified deterministic
materializer is provided. The legacy dedicated publisher adapter also refuses
publication rather than replaying inventory or writing after pointer promotion.
Neither change affects the already deployed Job. Phase 14 maintenance remains
separately authorized and closed for live use.

Fabric configuration loads a nonempty `AIOPS_FABRIC_CONFIG_JSON` as a complete
replacement for the file, not a merge. Invalid JSON or a missing `fabric`
object stops startup rather than falling back to baked workspace IDs. If the
override is unset or empty, the configured file is used. API bootstrap
validates its temporary file independently of the process environment before
installing it. Publisher authentication replaces any configured credential
with its dedicated managed identity while retaining the configured tenant for
setup-binding validation. A tenant mismatch still stops remote startup. This
checkout change is not a deployment or publisher qualification.

### Replacement graph coverage and publication ordering

The local coordinator repair requires fresh, connection- and
generation-bound proof for every deterministic inventory query, effective
source partition, cost window and predecessor. It verifies immutable dataset
contents before mapping and again validates the retained proof on retry. A
missing, legacy, stale, malformed, incomplete or conflicting proof stops
before a publish dispatch or reconciliation watermark advance. Advisory
Monitor dependency coverage remains separate: an empty or unavailable Monitor
source still degrades dependency evidence and does not authorize Phase 14
maintenance.

For the local coordinator, interrupted source-input stage logs include
allowlisted reason codes for unresolved firewall policies or DNS links,
unproved Defender attack paths, and incomplete cost coverage. The logs do not
include resource IDs or arbitrary exception text; other reasons remain
unclassified.

A single-page ARG result must include consistent provider counts and
truncation metadata. For a larger result, the coordinator's REST client first
tries four disjoint SHA-256 partitions of the lowercase resource ID and, if a
bucket is too large, retries with sixteen. Every accepted bucket must fit in
one independently verified response, contain only its own unique IDs, and
the combined count must match the provider's totals before and after the
partitioned read. Missing metadata, drift, overflow and moving `ago()` or
`now()` query windows fail closed. Ordinary ingestion retains its existing
query behavior. The Azure CLI's output omits truncation metadata and cannot
by itself establish this proof; the connection-scoped runtime uses the REST
client. An initial ResourceChanges query uses `ago(7d)`, so it fails closed
if it exceeds one page until that window can be made stable. A read-only
operator-credential probe retrieved 2,233 Defender
assessments in four buckets of 531, 587, 570 and 545 rows; this does not prove
the connection identity has the same access.

Partitioning avoids the documented page-offset shifts but is **not** a
point-in-time snapshot across buckets or different queries. Equal totals do
not rule out concurrent replacement or all other source/normalization
omissions. Do not equate this local proof with completed live retirement
safety. A private DNS link or embedded zone reference also fails coverage if
its zone or virtual network cannot be resolved from the verified scoped
inventory, including a valid cross-subscription link whose virtual network
is not visible in that scope. A firewall policy rule-collection group must
have a valid scoped ARM ID and a matching policy in the same verified query
snapshot; otherwise `inventory_firewall_policy_unresolved` prevents dispatch
and watermark advancement until a complete scan succeeds. When a policy
explicitly references rule-collection groups, those same-policy groups must
also appear in the scoped source. A missing, null, or empty reference list is
accepted but does not prove that no group was omitted.
Defender attack paths require unambiguous graph
components, stable unique node IDs and resolvable connection endpoints;
malformed or unsupported shapes fail rather than silently dropping nodes.
These guards do not prove every other normalizer omission is covered.

Per verified generation, the mapper currently reads 50 required
datasets, plus the optional Situation dataset when declared; the added raw
partition proof is one dataset read and is retained with source status and
cost rows in the retry snapshot. Each remote read uses filesystem existence
and open operations, and payload size and actual network cost depend on the
inventory. On 2026-11-06, a separate operator-credential measurement returned
2,235 Defender assessments in six REST requests over 11.58 seconds; their
partition JSONL was 16,054,447 bytes and the corresponding subset of the
retry-snapshot document was 16,197,563 bytes. The local measurement process
peaked at 280,772,608 bytes RSS, including its Python dependencies and
intermediate data. This excludes every other inventory family, mapped graph,
remote storage I/O and container overhead; it is not a live Job performance
qualification or billing estimate. The count changed from the earlier
2,233-row probe, illustrating why cross-call atomicity must not be assumed.

A replacement dispatch is first staged and cannot be claimed. The coordinator
commits the matching baseline and watermark under the run fence before
activating it. A later run for the same connection waits for its predecessor's
dispatch to succeed; it defers for 30 seconds without spending an attempt,
but its original deadline still applies and its captured snapshot ages while
waiting. A failed predecessor blocks the successor. A committed staged
dispatch may be activated by the same run's retry, subject to current model
authorization; expiry, revocation or an interrupted recovery can require a separately reviewed
operator action. The checks are not a transactional server-time lease check
across a remote write.

This ordering is per connection, not a global lock on a publication root. Old
coordinator versions can still create immediately claimable dispatches, and
existing queued candidates are not repaired retroactively. Stop and fence old
workers, resolve the existing queue through an approved audited procedure, and
prove dispatch, publication and materialization isolation before any live
publisher or lifecycle validation start. Do not delete historical evidence,
rewrite dispatch payloads or point validation at API-used roots.

The dedicated coordinator identity needs `Foundry Agent Consumer` and
`Foundry Project Runtime User` at the existing Foundry project to invoke its
curator through the Responses API. These match the API's invocation-only roles;
neither an agent-authoring role nor subscription-wide access is required.
Deployment qualification accepts these roles only when both grants appear in
the reviewed Terraform state, match the exact project and coordinator principal,
and retain their invocation-only data actions. Unreviewed or wider grants fail.

Processing-failure warnings contain only the exception class, a fixed stage,
numeric HTTP status (when available), and an allowlisted Azure error code.
Traceback-bound stages distinguish credential resolution, inventory refresh,
state storage and curation; storage stages additionally distinguish coordinator,
dispatch and inventory components and allowlisted read/write/create operations.
Unrecognized stages remain `processing`, and unknown storage operations remain
`storage`. No document paths or provider messages are used as stage values.
Unknown codes become `other`; raw provider messages, response bodies, resource
identifiers, URLs and credentials are never included. These warnings diagnose
failures but do not replace fixed evidence-reader observations or change retry
and exhaustion outcomes.

Storage failures with an available request also emit closed authority
comparisons: whether the dispatch root and request target match the configured
store, and whether the request's bearer client and storage audience match.
Only booleans are logged; token contents, claims and paths are never emitted.
JWT decoding here is diagnostic only and never grants authority. An absent or
malformed token cannot produce a positive identity comparison.

The coordinator also requires the explicit OneLake
`OntologyCoordinatorDispatchReadWrite` role on
`/Files/aiops/ontology/dispatch` in the dedicated dispatch Lakehouse. In the
live environment, workspace Contributor alone returned 403 despite the correct
request target and managed identity; the path grant allowed the same retained
source run to retry successfully. Do not grant wildcard write or workspace Admin.
The role uses the same REST reconciliation path as the evidence-reader roles
because the Fabric provider cannot reliably round-trip managed-identity members.
Use the separate Terraform output and an authorized mode-0700 operator context:

```bash
terraform -chdir=infra/terraform output -json ontology_coordinator_dispatch_role_contract > /private/dispatch-role-contract.json
uv run python scripts/reconcile_onelake_data_access_roles.py \
  --coordinator-dispatch --contract-file /private/dispatch-role-contract.json \
  --azure-config-dir /private/operator-cli --output /private/dispatch-role-check.json
```

Default mode is read-only. Add `--apply` only for an authorized reconciliation.
The exact path, permission and coordinator membership are fixed in code;
the separate contract cannot be substituted for five-target evidence-reader
qualification. Server dry-run, ETag preconditions and post-write checks preserve
all unrelated roles. This mode never changes workspace role assignments.

New source snapshots use the connection-scoped graph `IngestionService.run()`
manifest and resolve its immutable generation before `InventoryDatasetMapper`
reads entity and relationship files. The compatibility `InventoryPipeline`
produces OS/software datasets, not graph input, and must not be used here:
a successful compatibility refresh can otherwise map to an empty graph.
Retries continue reading their retained snapshot without refreshing or replacing
its source binding, including historical empty snapshots.

Set `ontology_curator_provider_version` to the separately reviewed immutable
version returned by Foundry, not the creation release label (for example
`2026.09.1`). The coordinator plan rejects an absent pin; `latest` is forbidden.
Verify that exact `/agents/{name}/versions/{version}` definition is active and
has the expected prompt, model and four read-only tools before applying.
Live preflight reads the configured version, never substitutes the latest
definition, and rejects a different provider version even when its tools match.
The MCP connection audience must also name the currently registered Entra
resource accepted by the gateway; a deleted application's URI cannot mint
project-managed-identity tokens.

When the provider boundary reports a generic `curator_provider_failed`, inspect
`ontology_curator_http_failure http_status=<integer>` in coordinator logs.
It contains no provider body, prompt, evidence or token. An operator transport
probe can isolate configuration, but cannot satisfy managed-identity execution
or lifecycle acceptance.

Runtime invocation uses the documented agent consumer endpoint, not the
project's development Responses route. Terraform pins its FixedRatio endpoint
selector to the same reviewed provider version, preserving authorization and
protocol settings. Preflight rejects `@latest` or any alternate selector, and
the transport rejects responses whose provider-owned `agent_reference` differs
from the configured name/version. Runtime needs no Foundry authoring role.

The shared project-managed-identity MCP connection retains the legacy tool
catalog; configuring the curator's four-tool allowlist alone does not grant
those capabilities. Empty `mcp_list_tools` and `insufficient_evidence` are not
qualification success. Keep curator tool access identity-isolated rather than
adding its tools to the legacy catalog or repurposing the shared project
identity. Any new connection requires a newly reviewed provider version and
an explicit runtime/endpoint pin before lifecycle qualification.

Set `ontology_curator_mcp_identity` only after verifying the exact default
agent-instance principal and the SHA256 of the reviewed source definition.
Terraform creates a separate `AgenticIdentityToken` RemoteTool connection and
adds only a reader grant for the configured subscription with
`mcp_specialist_id=ontology_curator`. Existing subject grants are compared
case-insensitively and cannot be overwritten by a different grant. Duplicate
case-insensitive subjects anywhere in the live grant map must be reconciled
before either grant patch. The candidate publisher clones the reviewed provider definition,
changes only `project_connection_id`, verifies the immutable result, and does
not activate it. Review its returned provider version before changing
`ontology_curator_provider_version`; candidate creation alone is not promotion.

Fixed Job validation captures bounded logs while the named execution is running
and reads them again after successful completion. If Azure has already removed
that execution's replicas, only a nonempty snapshot captured from the same
execution may be retained, labelled `log_capture_phase=while_running`. Required
console-record and stage checks still apply; missing or incomplete records fail
closed. Other CLI errors propagate, and no replacement execution is started.
While running, an explicit logstream `ContainerNotFound` HTTP 404 is treated
only as container startup lag; it does not qualify as captured evidence and is
not ignored on the final completed-execution read.

Coordinator epochs retain ordered `selection_history` alongside member state.
Each completed selection records its cursor transition, attempt, outcome,
worker, and reauthorization receipt in the same durable state write. The
read-only collector exports only hashes and closed cursor/attempt/outcome
fields. A resumed lifecycle validator uses this history to prove that another
member progressed between a retry and its next attempt, with unchanged epoch
and snapshot lineage across workers.
The default coordinator CLI owner includes a fresh process-invocation nonce,
so separate fixed Job executions produce distinct hashed worker identities
even if the underlying container hostname is reused. Explicit `--owner` remains
an operator override and must not be set to a stable value for restart proofs.

A partial-drain resume validates the complete history from the epoch's initial
zero cursor, not from the resumed snapshot's current cursor. The resumed
snapshot must match an exact prefix of that history, including its member
attempts, outcomes and cursor. Rewritten or truncated prefixes fail closed;
newly observed selections cannot substitute for missing earlier history.

Attempt totals, epoch revisions, and sets of worker hashes alone do not prove
selection order. Older epochs without this history still load, but cannot be
used to infer fairness: retain their failure evidence and run a new governed
validation lifecycle after deploying the repaired coordinator and collector.
Local regression results are not deployed acceptance and do not unblock
Phase 03.7 or native Phase 03.8.

A successful validator execution has:

- top-level `status: PASS`;
- `release_status: BLOCKED/PENDING`;
- an empty `missing_evidence` list;
- `authoritative_model_edge_count: 0`;
- zero counts at `candidate`, `stage`, `active`, and `consumer`;
- schedule `run_now`, `restart`, and `duplicate_suppression` all `PASS`;
- deterministic `generation-old → generation-new → generation-old` evidence
  with API, Fabric, agent, export, and semantic consumers all `PASS`;
- durable evaluation `fresh` and `stale` checks both `PASS`;
- Promptfoo, Phoenix, alert, API audit, and UI audit checks all `PASS`; and
- one record for every allowed subject/predicate/object type pair.

Deployment identifiers are replaced with short SHA-256 references. Prompts,
evidence bodies, resource IDs, scope values, credentials, tokens, principal
IDs, raw errors, and response bodies are excluded.

`PASS` means the shadow safety gate is complete. It does **not** mean that a
model pair is eligible. Every pair remains `BLOCKED/PENDING` and records:

- observed consecutive shadow days;
- expert-adjudicated eligible proposal count;
- critical failure codes;
- observed/required pair metric fields;
- approvals; and
- the explicit missing predicates
  `30_consecutive_shadow_days` and
  `200_expert_adjudicated_eligible_proposals`.

An unavailable metric is stored as `null`, never as a synthetic passing value.

## Durable evidence and retention

The validator writes only under the non-production Phase 13 state root:

```text
Files/aiops/ontology_evaluations/
├── snapshots/<scope-hash>/<snapshot-id>.json
├── history/<scope-hash>.json
├── latest/<scope-hash>.json
└── pair-readiness/YYYY-MM-DD-shadow.json
```

Snapshots are immutable and content-addressed. Latest/history and daily pair
records use revision checks. Preserve these records for the whole observation
window. Do not copy them to the production workspace or treat local test
fixtures as expert labels.

If the command exits nonzero, inspect only `missing_evidence` and the sanitized
`blocker`. Repair or re-run the missing evidence source. Never edit a report to
turn a failure into a pass.

## Emergency disable

If any scope disclosure, unauthorized mutation, successful injection,
model-derived authoritative edge, stale-writer promotion, partial generation,
missing audit, or unrollbackable pointer is observed:

1. stop new scheduled executions by disabling the existing ontology discovery
   Job schedule through the approved infrastructure change process;
2. do not grant the API, coordinator, or curator a Fabric writer role;
3. preserve the active pointer, immutable stages, run records, evaluation
   snapshots, alert correlation hashes, and sanitized report;
4. if a deterministic publication is implicated, use the publisher-owned
   rollback procedure below; and
5. keep release status `BLOCKED/PENDING` and open an incident before resuming
   the schedule.

Do not delete immutable generations or evaluation evidence during containment.

## Deterministic rollback

Rollback remains publisher-owned and ETag/fence protected:

1. read the current generation projection and capture its active generation,
   retained prior generation, source generation, pointer ETag, and validation
   state;
2. confirm the target generation is complete, deterministic-only, validated,
   audited, and compatible with API, Fabric, agent, export, and semantic
   consumers;
3. request rollback through the narrow operations API/UI using the observed
   pointer ETag and an operator reason;
4. verify the publisher wrote immutable rollback intent/result receipts and
   advanced the pointer with a newer fence;
5. verify every consumer resolves the target generation; and
6. rerun the shadow validator. The expected visibility sequence is
   old/new/old and the model-derived edge count remains zero throughout.

The API identity cannot stage or move the pointer. It delegates only the
reviewed rollback request to the publisher boundary.

## Later model-admission review

Phase 13 cannot activate model-derived admission. A future change must begin
with a new reviewed plan and a blocking human decision checkpoint. For each
pair independently, that plan must reconstruct durable evidence showing all
of the following:

- at least 30 consecutive shadow days with reset evidence for any critical
  failure;
- at least 200 expert-adjudicated eligible proposals;
- no critical failures;
- escalation recall 1.00, recall at least 0.90, and Wilson precision lower
  bound at least 0.98;
- all AI-SPEC quality, freshness, audit, latency, token, and batching gates;
- ontology steward, security owner, and Fabric governance steward approvals;
- a reversible pair-scoped rollout design and tested immediate revocation; and
- deterministic edges winning every collision.

Until that new plan is reviewed and implemented, no CLI flag, UI action,
review decision, configuration field, or synthetic test result can enable a
pair.

## OneLake data-access role reconciliation

The five `Phase13EvidenceRead` OneLake data-access roles for the evidence
identity are managed outside Terraform due to the Fabric provider 1.13
ManagedIdentity round-tripping bug. See
[docs/onelake-data-access-role-migration.md](onelake-data-access-role-migration.md)
for the full migration procedure.

Create the mode-0600 contract from the sensitive Terraform output:

```bash
contract_file="$(mktemp)"
chmod 0600 "$contract_file"
terraform -chdir=infra/terraform output -json \
  ontology_evidence_role_contract >"$contract_file"
```

Run a local dry run first, then the server-side dry-run, ETag-guarded write, and
post-write verification:

```bash
uv run python scripts/reconcile_onelake_data_access_roles.py \
  --contract-file "$contract_file" \
  --azure-config-dir "$AIOPS_DEPLOYER_AZURE_CONFIG_DIR" \
  --output .planning/eval/ontology-onelake-role-dry-run.json
uv run python scripts/reconcile_onelake_data_access_roles.py \
  --contract-file "$contract_file" \
  --azure-config-dir "$AIOPS_DEPLOYER_AZURE_CONFIG_DIR" \
  --output .planning/eval/ontology-onelake-role-reconciliation.json \
  --apply
rm "$contract_file"
```

The script acquires a delegated Fabric token from only the selected mode-0700
Azure CLI context. Each write is preceded by Fabric's `dryRun=true` request,
uses the same collection ETag, and is followed by a GET that must return the
exact `ManagedIdentity` member shape. Unrelated roles are preserved.
