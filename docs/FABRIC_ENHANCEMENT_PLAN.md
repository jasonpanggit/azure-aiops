# Fabric AIOps enhancement plan

**Reviewed:** 2026-10-19. **State:** design and bounded correctness implementation;
not a deployment approval or completion of Phase 03.7/03.8.

## 1. Findings and evidence boundaries

The persistence, temporal Exposure products, scoped APIs, and governed ontology
lifecycle are substantial foundations. The main problem is not a missing storage
technology: it is coupling between products, ambiguous readiness evidence, and
drift between configuration, documentation, deployed artifacts, and consumers.

| Finding | Repository or owner evidence | Consequence |
|---|---|---|
| Control-plane separation already exists | Unified Deployment's corrected-target handoff: distinct state, command, dispatch, publication and source/ops workspace/item bindings | Do not treat these workspaces as Bronze/Silver/Gold or consolidate away capability isolation |
| Historical defaults are not the current environment | `fabric.config.deploy.yaml` still names the historical tenant/workspace; deployment owner reports a corrected effective configuration | Resolve effective configuration and exact target before any deployment; do not deploy baked defaults blindly |
| Medallion classification is prefix-based | `fabric_medallion.py::_layer_for_table`; schema registry and producer determine actual semantics | Naming alone cannot establish lineage, quality, ownership or whether a table is in use |
| Publication does too much in one lifecycle | `FabricSyncService`; existing Phase 03.7 context and plans | Unrelated products contend for a writer and repeat projection work; reuse planned domain-product boundaries |
| Readiness conflates different artifacts | `_semantic_readiness` accepts a generic successful publication attempt; Data Agent readiness uses configuration | Neither proves a queryable semantic model, native Ontology, or reachable Data Agent |
| Frontend transport success can become data freshness | `/connections/fabric` supplies `fresh` when layer HTTP data exists; the page and panel repeat common reads | Operators and Copilot can receive overstated freshness; eliminate invented health before adding dashboards |
| Analytical bootstrap is overly physical | Historical exported model contains 472 tables; current builder explicitly returns a non-deployable scaffold | Do not regenerate a model by enumerating every Lakehouse table |
| Existing Gold names can obscure analytical grain | `exposure_projection.py` generates fact IDs per source state/generation and generic dimension/facet rows | Facts, unique exposures, resources and facet counts are not interchangeable; a generic facet dictionary is not a conformed star dimension |
| Native diagnostics have advanced beyond the old absence report | Current STATE records a migrated native Ontology and successful Application count through native MCP and independent SQL | Native item existence/query diagnostics are not proof of qualified unattended publication or production cutover |

The 472-table count is a historical survey, not a fresh inventory of the corrected
environment. The exported-model architecture document is likewise an adoption
baseline, not current live model inspection. A large number of typed ontology
tables is not, by itself, evidence of redundancy.

The original September publication test proved Delta writes. It did not prove
native Ontology definition publication or semantic-model deployment. Keep those
claims separate in logs, APIs, UI, tests and release reports.

## 2. Workspace and environment design

Use three independent concepts:

1. **Environment boundary:** development, validation/test and production. Promote
   versioned definitions/configuration between environments; never copy production
   data or access grants implicitly.
2. **Capability boundary:** source acquisition, coordinator state, command intake,
   dispatch and authoritative publication. Preserve existing distinct roots and
   identities, including their fixed-template and no-override protections.
3. **Data layer:** Bronze, Silver, Gold, ontology projections and operational
   metadata. These are data contracts, not a required workspace-per-layer design.

**Near term:** retain the existing source/ops Lakehouse and layer-prefixed tables.
Keep native Ontology and its bound source tables on a supported, verified path.
Do not move existing items simply to improve naming. Record effective tenant,
subscription, workspace, item, region, capacity, identity and config digest in
deployment receipts, keeping credentials out of artifacts and browsers.

**Later, only if justified:** isolate ingestion and serving workspaces where access
or workload measurements require it. Prefer supported shortcuts over duplicate
physical copies when they preserve security and source/generation semantics.
Validate cross-workspace native bindings, Direct Lake access, lineage and
rollback first. Schema-enabled Lakehouse migration needs explicit compatibility
work: current Terraform documents the flat-table-listing limitation. Do not
replace the existing Lakehouse to enable schemas in place.

Capacity assignment is a separate cost/performance decision. Do not create more
capacities by default. Measure existing capacity contention and reconcile scheduled
publication with planned pause windows before proposing a resize or relocation.

**Target layout decision:** Microsoft's current medallion guidance recommends
separate Lakehouses/warehouses for the layers. A future migration candidate is
an engineering workspace containing source landing/Bronze and conformed Silver,
plus a serving workspace containing Gold and analytical items, with the existing
state/command/dispatch/publication capability boundaries retained separately.
Development, validation and production use independent environment bindings.
This is an explicit proposed target, not the current physical layout.

The near-term single-Lakehouse decision is a deliberate compatibility exception,
not a claim that prefixes provide security isolation. Before adopting the target,
prove dual-read parity, supported shortcuts, source retention, effective access,
native binding compatibility and old/new/old rollback on a non-production copy.
Retain aliases through a measured consumer cutover; move no existing item or data
until that reviewed migration is executable. Additional Lakehouses/workspaces
must have an access or lifecycle purpose, not merely reproduce the medallion
labels in the workspace list.

## 3. Medallion and data-product contracts

ARG and Log Analytics are **sources**, not Bronze tables. Versioned source
generations under `Files/` are the landing/replay boundary. Those generations can
already contain normalized entities; do not advertise them as pristine provider
payloads unless actual capture fidelity establishes that.

| Family | Purpose and grain | Design requirements |
|---|---|---|
| Landing | Provider/source-family observations and acquisition receipts | Immutable source-run identity, observation/collection times, scope, completeness and replay provenance |
| Bronze | Source-aligned typed observations/snapshots | Preserve source provenance; define append, current-snapshot and deletion semantics per table, not globally |
| Silver | Conformed resource, software, workload, vulnerability and relationship products | Deterministic scoped identity, deduplication, source priority, provider time, temporal validity and explicit unknowns |
| Gold | API/analytics-ready facts, summaries and evidence | Document grain, additive/nonadditive measures, target kinds, generation boundaries and serving/query SLOs |
| Ontology | Typed entity/relationship projections and native bindings | Stable entity/edge identity, endpoint validation, provenance, lifecycle and reviewed taxonomy |
| Metadata/control | Source status, quality, manifests, attempts and audit | Distinguish latest attempt from last successful generation; retain failure and degraded evidence |

Reuse `schema_registry.py`, inventory-owned `fabric_contracts.py`, existing
manifests and source status; do not create a second schema authority. Extend their
contracts where needed with product owner, semantic layer, grain, consumers,
keys, freshness objective, retention, schema version and deprecation state.
Non-prefixed inventory/topology tables must have an explicit family and owner,
not be renamed or hidden merely to make the medallion diagram tidy.

Implement the existing Phase 03.7 tracer first after its gate passes: publish the
five-table inventory product without invoking unrelated ontology/Exposure/
incident projectors. A product manifest binds schema/content hashes, row counts,
source generations, quality, lineage and its atomic group. Preserve authoritative
CAS/fences, retained generations and audited rollback. Independent products may
advance separately; consumers needing several products must pin a compatible
generation vector rather than join whichever pointers happen to be newest.

Deletion requires a fresh target-specific inventory, source/code and runtime
consumer evidence, a named owner, a retained recovery path and explicit approval.
Zero rows or an old Delta commit are insufficient: content-identical dedup can
validly skip a write. First classify retain, compatibility alias, deprecate or
investigate; observe use before removing aliases. This plan deletes nothing.

## 4. Publication and orchestration

Use Fabric Data Factory for scheduling, dependencies and visible run orchestration
where supported. Reuse the deployed trigger/poll contract and governed fixed Job
templates. Data Factory is not a substitute for the deterministic Python
projectors, identity isolation, writer fencing or durable state.

The preferred compute boundary is a finite durable publisher worker, not a
multi-hour API thread. The API should authenticate/enqueue and expose bounded
status; lifecycle history must survive revision/replica changes. Do not add a
parallel ungoverned Job-start endpoint or let a request select image/command/root.
Move work only through the already planned lifecycle/publication separation.

Report independent stages: acquisition, product validation/materialization,
registration, ontology projection, native definition publication, semantic model
publication/binding, and consumer verification. A stage can be disabled, blocked,
failed, unknown or succeeded without converting unrelated stages to green.
Track last attempt and last known good separately. Lock contention should be
classified according to the worker's actual retry/skip contract, not swallowed as
success. A paused capacity is a dependency state, not healthy-empty data.

## 5. Ontology design

Keep the canonical inventory identity authority and deterministic taxonomy. Model
resources/workloads, business service/application/environment/owner, findings,
changes and remediation evidence with clear edge direction and source provenance.
Stable entity IDs are tenant-qualified; edge identity includes endpoints/predicate.
Review inverse relationships semantically: current `member_of` and `hosted_on`
edges are intentionally both produced and must not be deleted on model advice.

Maintain separate artifacts for:

- immutable candidate/generation and its quality report;
- entity/relationship Delta tables;
- native Fabric Ontology definition and bindings;
- native transport/query evidence and application consumer selection.

The migrated new-experience Ontology has a different definition representation
(STATE records 163 TMDL parts versus 230 legacy JSON parts). Export/readback and
format compatibility are prerequisites to retargeting any publisher. Preserve
the original and existing clients until reviewed migration and rollback are
demonstrated. A native diagnostic query does not authorize automatic publication.

Keep business semantics source-backed: define Application versus Business
Service versus Environment, each relationship's direction/cardinality and its
evidence predicate. Use descriptions and synonyms to explain those differences
to native agents. Proposed ChangeEvent-to-asset links require actual provider
resource/time evidence; do not synthesize them to make the graph connected.
Version taxonomy/binding changes and assess existing tool and UI consumers
before removing types or relationships.

Use AI asynchronously to propose missing relationships, descriptions and quality
findings. Bind proposals/citations to exact generations and scope; deterministic
validation, reviewer separation of duties and publisher authority remain intact.
Adopt native traversal first for the planned topology/blast-radius and governance
use cases, with separately labeled projection fallback and a kill switch.

## 6. Analytical semantic-model design

Native Ontology expresses relationships and operational semantics. The Power BI
semantic model expresses analytical grain, filtering and measures. One does not
replace the other and neither should mirror all physical tables.

Design a curated Direct Lake candidate from actual source schemas:

| Candidate analytical object | Source and constraints |
|---|---|
| Exposure facts | `gold_exposure_facts`; document target/weakness/source-state/generation grain; distinguish fact count from distinct exposure count |
| Exposure evidence | `gold_exposure_evidence`; validated many-to-one fact linkage within the selected generation; normally drillthrough rather than headline aggregation |
| Resource/target dimension | Build only from verified canonical identity; handle server and container/image target kinds explicitly; never join every `resource_id` by name |
| Subscription/connection, severity, source-family and status dimensions | Prove keys/uniqueness and compatible scope; materialize reviewed dimension contracts if existing generic facet rows cannot provide them |
| Date dimension | Source-generated UTC date keys and role-specific dates; preserve timestamp provenance and avoid string-only time analysis |
| Ownership/application/environment | Include only when grounded mappings and grain/unknown semantics are verified |
| Existing facets/summaries | Preserve for API serving; expose separately with declared scope/grain or omit from the analytical model to avoid double-counting |

Start the curated model with Exposure because it has established Gold contracts
and a canonical scoped query service. Add inventory, changes, cost and service
analytics only when their Gold product grain and conformed keys are ready.
Do not invent missing facts/dimensions in DAX or make the native graph's hundreds
of relationship projections visible as analytical tables.

Do not connect the generic `gold_exposure_dimensions` dictionary directly to every
fact column or sum facets across multiple dimension names/scope levels. Its key
includes scope, dimension name/value and generation. Fact IDs also encode
generation and are not globally stable resource IDs.

Use one-to-many, single-direction relationships with unique compatible keys.
Create explicit measures for active distinct exposures, affected targets,
overdue/indeterminate SLA and coverage using defined denominators; reconcile
them against canonical API queries for the same scope/generation. Do not sum
repeated workload counts or average percentages blindly.

Hide technical columns and Bronze/Silver/control internals from analytical
consumers; use readable names, descriptions, units, display folders and verified
filter propagation. Visibility is not access control: require effective
identity/security tests for the selected Direct Lake mode and serving path.
Keep app-side scope enforcement and do not assume workspace membership alone
implements end-user row isolation.

Choose and record Direct Lake on OneLake versus Direct Lake on SQL endpoints
explicitly: their security/fallback capabilities differ. Source existence,
successful framing, successful DAX and effective scoped data access are distinct
checks. A refresh of Direct Lake metadata is not a new source-ingestion run or
evidence that all products advanced atomically.

The current semantic builder is explicitly a scaffold. The narrow offline
validator rejects measures/hierarchies/roles and cannot certify DAX, live bindings
or Fabric acceptance. Do not extend its success label into deployment proof or
silently bypass it to publish a richer model. Use a reviewed full authoring path,
source-schema validation, model-engine queries, isolated deployment/readback,
comparison and rollback before definition-management cutover. Preserve
Terraform's existing destroy protection and definition ignores until that explicit
ownership transition.

## 7. Frontend and API consumption

Extend the existing Connections/Fabric experience rather than add a second console.

| User workflow | Backend evidence and UI behavior |
|---|---|
| Platform overview | Environment/workspace/capacity identity plus independently evidenced publication, native Ontology, semantic-model and Data Agent states |
| Data-product explorer | Family/layer, owner, grain, scope, row count, observed freshness, quality, generation and consumers; ontology/metadata remain distinct families |
| Lineage drilldown | Source run -> Bronze -> Silver -> Gold -> native bindings/model, with immutable references and explicit missing links |
| Publication operations | Attempt versus last-known-good, stage progress, duration, lock/capacity blockers, failures and retained rollback reference; commands remain role/approval gated |
| Native ontology inspection | Types/relationships/bindings and exact native-versus-projection provenance; link to supported Fabric UI rather than imply an app-side graph engine |
| Analytical readiness | Model identity/version, supported business metrics, binding/query verification and generation compatibility; configured is not verified |
| Exposure/Inventory/Topology | Existing scoped domain APIs, bounded server queries, stable drillthrough and compatible generation selection; no browser Delta queries |
| Copilot | Only current scoped visible evidence, real freshness and limitations; native/Data Agent results remain attributable optional enrichment |

First implement honest existing health semantics: successful HTTP data is not
freshness; generic publication success is not semantic-model proof; missing
evidence is unknown, not zero/green. Preserve independent-section errors, scoped
URL state, cancellation and keyboard/mobile behavior. Reuse common loaded data
where practical to avoid duplicate page/panel calls.

Initial UI acceptance scenarios:

1. HTTP 200 carrying stale/unknown evidence retains that state in both the panel
   and Copilot snapshot; unavailable sections do not erase other valid sections.
2. A generic successful projection attempt does not turn the semantic model
   green; a failed projection remains visible in ingestion history.
3. A configured Data Agent reads as configured/not verified, while an unconfigured
   agent reads as disabled; neither implies a successful query.
4. An empty ingestion history does not become a successful ingestion run.
5. The standalone page loads each shared layer/manifest/governance/capabilities
   endpoint once per refresh/scope, while embedded panel consumers still work.
   Dataset detail calls are separate and must not be included in that count.
6. Switching scope cannot retain an apparently current response from the previous
   scope. Keyboard focus, section errors, retry and loading states remain usable.

Future backend extensions should be additive/versioned and bounded, carrying
product/artifact kind, evidence mode, observed time, source/generation, status,
reason codes and last-good reference. These are proposed fields, not an already
implemented API. Publish the contract and consumer tests before frontend adoption.
No frontend credentials, client-selected authority roots or browser-based
publisher ownership. No page-specific Fabric tables.

Data Agent consumption should use the curated analytical model or explicitly
selected Gold products, not the full physical Lakehouse. Measure asynchronous
quality, citation validity and latency before considering synchronous Copilot
grounding. Preserve delegated identity/scope requirements; a service credential
or configured endpoint is not evidence of end-user delegation. AI suggestions
never approve themselves or directly alter analytical measures/native bindings.

The existing Gold-grounding pre-stage degrades to ontology-only context on MCP
protocol or tool errors, malformed responses, or missing evidence. Provider tool
error text is not forwarded to the specialist or its metrics. An empty response
alone does not establish a healthy-empty source; that requires source-status
evidence. Local behavior does not prove that the configured Data Agent is live
or queryable.

On 2026-11-09, a direct signed-in-user MCP probe failed at initialization with
Fabric's `CapacityNotActive` response. Azure reported the setup-bound F8
capacity as paused, and its activity log showed daily pauses by the
`MCAPSGovernance-AutomationApp` service principal. The capacity serves six
visible workspaces, so resuming it incurs charges and can restart scheduled
work. The user authorized resuming it again as needed for this work, but not
changing its governance schedule. Sustained availability still needs
coordination with the governance owner; a temporary resume does not change
the daily policy. The transport recognizes the observed Fabric error without
exposing provider details or mistaking it for unsupported task discovery. This
diagnostic is not an application OBO test.

The delegated MCP client uses asynchronous requests and one deadline for token
exchange, discovery, tool execution, task polling and cleanup. It negotiates
the `io.modelcontextprotocol/tasks` extension when advertised, while retaining
normal calls for servers without it. A task requiring interactive input
degrades instead of being answered automatically. Cancellation is best effort
and does not prove that the Fabric task stopped. Evidence parsing and inventory
validation run in a dedicated pool limited to eight active workers per process;
the slot remains occupied until a worker finishes. This is not a cross-replica
rate limit. The transport requests `Accept-Encoding: identity` and rejects
compressed or ambiguous encodings before reading JSON, event-stream, or
notification bodies. Its 8 MiB accumulated-response limit is not a hard
network or HTTP client memory limit. One signed-in-user query through this
identity-only transport succeeded on 2026-11-10 and matched independent Gold
source counts; this is a point-in-time compatibility check, not application
OBO or cross-user authorization proof. Three sequential signed-in-user calls
through the local transport on 2026-11-10 took 22.34, 22.90 and 15.84 seconds,
with every answer matching independently checked source counts. An earlier
direct-user call took 37.71 seconds. The transport, Gold facade and optional
pre-stage therefore default to a bounded 60-second retrieval budget; callers
may supply a different deadline. These samples do not establish an availability
or latency guarantee,
and production wiring still needs a retrieval budget coordinated with overall
request and narration deadlines. A subsequent direct-user call without a
timeout override succeeded in 24.04 seconds and matched the independent Gold
counts. A separate direct-user structured question returned one parseable,
in-scope finding whose entity citation and timestamp matched a unique SQL row
read before and after the answer. These samples were not application OBO
requests; one matching row neither verifies the finding's prose nor proves
generation identity, isolation, lifecycle, or future output reliability.

The pre-stage requires a caller-authorized resource set and rejects the whole
Gold batch if any structured finding has missing, explicitly rejected, or
out-of-scope resource IDs or any finding fails validation. The caller must
derive the set and effective scope from server-side authorization. Until
equivalent source-level isolation is enforced before the Data Agent query, the
pre-stage falls back to ontology-only context for a missing or restricted
effective scope. An explicitly unrestricted scope does not itself authenticate
the caller or prove the token's identity. Output checks still do not constrain
the Data Agent's query or prove that its summaries and aggregates exclude data
outside the requested resource set; server-side source authorization and
per-user isolation remain prerequisites for production integration.

On 2026-11-09 UTC, read-only inspection found one OneLake `DefaultReader` role
with wildcard Read for item `ReadAll` members and no row constraints on either
ontology table. The role-list ETag was unchanged across two listings. On
2026-11-10, the user reported that the Terraform-matched SQL endpoint had
**Delegated identity mode** selected; the browser controller could not inspect
the settings frame independently. A read-only SQL check as the signed-in
Azure CLI user confirmed `VIEW DEFINITION` and SELECT access to both ontology
tables, and found no enabled security predicates on them, no `OLS_` roles,
and no direct `public` grants at the database, `dbo` schema, or selected-table
level. The caller was not a member of `db_owner` or `db_datareader`; the
visible SQL metadata does not explain every effective access path. These
observations do not establish effective permissions for another user.
Microsoft's SQL analytics endpoint documentation distinguishes user identity
mode, which applies OneLake rules, from delegated identity mode, which applies
SQL permissions using the item owner's OneLake identity. That mode is
independent of OAuth OBO to the Data Agent. Confirm current grants,
synchronization, and allowed/denied restricted queries before assuming source
isolation. Do not switch modes without reviewing the documented workspace-wide
query disruption and security-object impact.

Inventory validation checks the entire batch before citations are truncated.
A missing provider, missing resource, mismatched identity or ownership,
unverified lifecycle, or unresolved citation withholds the entire Gold batch;
only a bounded conflict notice reaches narration. Resource selection, response
size, retained citations, and Gold narration size are bounded; exceeding an
admission limit degrades rather than validating only a partial batch. The
current inventory read port does not expose an authoritative active/retired
lifecycle for these resource rows, so it cannot yet satisfy this check. The
finding contract also
does not bind citations to an authoritative Gold generation or prove
freshness. These checks and an integrated durable audit must be in place before
Gold evidence reaches application narration or display.

Local source-verification groundwork now reads the active, receipt-pinned
ontology entity table and matches its complete membership against the
hash-verified staged generation. It also checks the publication target,
source binding, ingestion manifest and coverage, rejects future or stale
source observations using the entity table's configured freshness objective,
and rechecks the publication pointer and receipt after verification. This
proves neither the generation queried by the Data Agent nor a resource's
current lifecycle, caller authorization, citation membership, remote storage
immutability, or source-level isolation. Staged-generation JSON artifacts have
an explicit per-artifact input-byte limit, and the ingestion manifest and
selected JSONL artifacts share a separate aggregate byte budget. Remote
nonempty artifacts use ETag-pinned, bounded reads; a zero-length artifact uses
conditional ETag and file-type metadata without issuing an invalid range
request; missing type metadata fails closed, and OneLake's live response is
not yet qualified. Publication-pointer and receipt JSON reads also require a
per-document limit; receipt enumeration requires a complete, flat,
entry-limited scan that rejects ambiguous pagination and unexpected entries.
The installed SDK's pagination behavior is exercised locally, but a bounded
listing is not an atomic OneLake snapshot or proof of immutable retention.
The Gold verifier also requires a receipt-pinned Delta scan with trusted
active-file and aggregate decoded Arrow-byte limits. It uses small row batches,
disables Arrow read-ahead and Parquet pre-buffering, and checks receipt row
counts and serialized JSON bytes incrementally. This does not bound Delta log
and file-list loading, Parquet metadata, any individual Arrow or Python
allocation, remote I/O, or elapsed time; it is not a hard memory or deadline
guarantee. The verifier is not wired into application routes.
An independent candidate reconstructor uses Data Agent entity citations only
as resource selectors. It rejects the whole batch for unsupported, missing,
ambiguous, unauthorized, or cross-source rows and rebuilds fields from the
pinned entity product. Each selected ontology row must be active and
non-retired with a valid, nonfuture start; the resulting timestamp describes
that published ontology record, not the current Azure resource lifecycle.
It rechecks source freshness, pointer ETag, and receipt after reconstruction
without carrying forward model prose, timestamps, confidence, or lifecycle
claims. These candidates are not yet admitted to narration: authoritative
resource lifecycle, audit, remote storage durability, and live bounded-read
behavior still require separate qualification.

A local audit primitive can create a redacted, principal- and scope-bound record,
read it back with its storage ETag, and recheck the owning investigation or
thread. Readback is compared against a separate expected record with strict
JSON value types, and missing or wildcard ETags fail closed. Owner and audit
documents each require an explicit server-owned raw-byte read limit; a reader
that cannot accept the bound is rejected. Audit evidence is snapshotted from
built-in JSON values with string object keys, bounded nesting and cycle checks;
tuples are encoded as arrays. Escaped UTF-8 string sizes are checked in small
chunks before canonical serialization, which accepts up to exactly 128 KiB and
preserves the prior canonical bytes and digests. The snapshot binds the audit
to what was encoded, but is not an atomic view of a concurrently modified
input. Response collection separately limits the number of content entries,
the total text characters examined (including ignored whitespace), and the
UTF-8 bytes of retained text including separators. Oversized ignored text now
fails the whole batch rather than being skipped.

These are local input and output bounds, not a hard process-memory or elapsed
time guarantee: upstream MCP buffering and already-materialized Python values,
encoder/decoder and model overhead, sorting, integer conversion, and remote
reads remain separate costs. The audit requires the owner to have been bound at
creation to the validated tenant and user object ID, rather than only a
mutable username. Thread and
ledger stores can now create an optional stable-user binding and require it on
every bound read, update and history operation; malformed or missing binding
metadata fails closed. Public ledger responses omit the binding. Existing
unbound records retain their old behavior for legacy access but cannot pass the
delegated-user read or audit gate. A canonical service request carrying a
validated user identity creates a bound thread and requires that binding for
continuation and revision retries; it cannot adopt an unbound legacy thread.
The question-only adapter also supports separate session bindings per validated
user, without importing username-only legacy history. Public routes can pass
that identity behind the separate default-off record-binding switch described
below; the switch does not enable Data Agent evidence.
Canonical and legacy investigation builders can likewise bind their ledgers to
that identity; the canonical builders bind the associated thread to the same
user. A separate, default-off `AIOPS_BIND_DELEGATED_USER_RECORDS` switch supplies
the identity to the public investigation, history, decision and snapshot
surfaces only after direct user-token validation and unrestricted object-ID
authorization. The exact configured incoming API scope must also occur in the
signed token's `scp` claim. If that scope or object-ID authorization fails
for an eligible direct request, the request fails instead of silently creating
or reading an unbound legacy record; missing scope configuration is reported
as unavailable. Static, gateway and restricted-query requests continue using
legacy records; they cannot read the bound namespace. A snapshot can narrow an
otherwise unrestricted authorized query without losing its user binding; that
narrowed scope still governs its tools, evidence and ledger. This switch does
not enable Data Agent enrichment, and should not be enabled until mixed-version
and continuity checks are complete.
New bound threads and ledgers use `threads/delegated/` and
`ledgers/delegated/`, separate from the legacy lookup paths. A legacy replica
using those ordinary lookup paths cannot read the new records; it may return
not found instead. Previously created bound records in legacy paths are not
silently migrated or adopted and must be handled under an explicit migration
and rollout plan. This local isolation does not qualify every deployed image
or prove cross-version continuity.
Before enabling them, every running replica must
enforce the new bound-record format; older code can ignore that format.
Read-only inspection on 2026-11-09 found five active API revisions with five
different images and a shared OneLake document root. Only the newest receives
ordinary ingress traffic, but all five revision-specific health URLs were
reachable; the older revisions have not been qualified for the new format.
The three Data Agent/identity switches were absent from their revision
configuration. Zero traffic weight alone is not a safe rollout or retirement
proof, and no revision was deactivated by this inspection. Attempts to list
the old owner-document paths returned OneLake `CapacityNotActive`; that does
not establish that the paths are absent or that legacy records are safe.
On 2026-11-10, after the capacity was resumed, a read-only inspection using
the signed-in user observed one legacy thread and 113 legacy ledgers without
delegated binding markers, and no thread-binding documents. Bounded listings
returned the same names before and after the document reads, and OneLake
rejected a deliberately incorrect read ETag with HTTP 412. These are
observations within that user's access and the inspection limits, not an
atomic inventory, a cross-user isolation proof, or a migration authorization.
The observed owner strings all matched the current user's sign-in name, but a
name match does not establish a stable Entra object-ID binding for old records.
The five API revisions remained active, so legacy continuity and mixed-version
rollout still need a separately validated plan.

On 2026-11-10, all four zero-traffic revisions again returned HTTP 200 on
their revision-specific health URLs. As [Microsoft documents](https://learn.microsoft.com/en-us/azure/container-apps/managed-identity),
adding a managed identity does not create a new revision, and app-assigned
identities are available to containers by default; a new revision alone would
not isolate the credential from the older revisions. A targeted API Terraform
plan was rejected before apply:
the selected gateway assertion, grants and orchestration settings, and the
specialist activation mapping did not match the saved API snapshot. The live
environment had two additional validation-root bindings but no changed
overlapping snapshot values. A read-only Terraform evaluation found that the
effective desired grant map omits one live subject, selects `maf` rather than
the live `deterministic` orchestration mode, and selects unversioned legacy
specialists rather than the live promotion. Refreshing the snapshot alone is
not proof that these differences are reconciled. No revision or API setting
was changed by this check.

A subsequent read-only check found that all five revision images are pinned
by digest and still readable in the registry. Request metrics show recent
hits on each older revision, but ingress HTTP diagnostic logging is not
configured, so those hits cannot be attributed to health checks or other
callers. ARM reports `maxInactiveRevisions = 0`, and no inactive revisions
are currently listed. [Microsoft documents](https://learn.microsoft.com/azure/container-apps/revisions#inactive-status)
a general default of 100 inactive revisions, but does not explain the observed
zero value; do not assume deactivation will preserve a rollback target without
verifying retention. The current ingress sends 100% of ordinary
traffic to the latest ready revision, so a new revision is not a zero-traffic
test by default. A rollback must also prevent reactivated legacy revisions
from receiving access to the OBO identity.

The same signed-in user successfully queried the published Data Agent; its
entity and relationship counts matched independent Gold SQL counts before and
after the answer. This tests direct user access, not an application OBO
exchange or denied-user behavior. Read-only inspection found that both live
instruction sets still differ from the repository's structured-finding
template. The remaining template checks passed when the expected instructions
were substituted in memory; no definition was changed or published.
On 2026-11-13, the existing draft and published instructions were confirmed
to be identical prefixes of that template. The draft instructions were updated
and published, and both stages passed the definition checks; the datasource
and table selection were preserved. This does not establish a fresh signed-in
query or deploy the local application changes.
A subsequent service-principal MCP entity-count answer was 12,270, matching
SQL endpoint counts before and after the answer over 27.8 seconds. This is a
bounded count comparison, not proof of generation freshness or user-delegated
application access.
The primitive retains a request-local serialized evidence snapshot for a future
caller to use after readback. It does not independently validate the supplied
identity, source generation, citation membership, or freshness, and it is not
wired into the pre-stage or routes. Its fingerprint is pseudonymous, not
anonymous. Create-only behavior is enforced by the application; remote OneLake
durability and immutable/WORM retention have not been established.

The local direct-API delegation component validates the request's Entra user
assertion and requires a read grant mapped to the signed user object ID, rather
than relying on a mutable username alone. It exchanges that assertion for a
Fabric user token. Its
`AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID` setting identifies a dedicated
API-only managed identity used as the API application's confidential-client
credential; it is not a Data Agent identity or a replacement for the user.
The existing shared application identity is rejected. Terraform can optionally
declare a separate identity with `enable_fabric_data_agent_obo_identity`.
Attaching it to the API requires the separate default-off
`enable_fabric_data_agent_obo_identity_attachment`; `deploy.sh` selects that
switch only from `AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY` in the protected setup.
Review all active revisions before attachment. Provisioning requires the Fabric
deployment target, a setup-selected incoming API scope, and an API application
distinct from the selected deployment service principal. Neither switch enables
enrichment. `deploy.sh` derives that scope from
`NEXT_PUBLIC_ENTRA_API_SCOPE`; Terraform binds it to
`AIOPS_ENTRA_REQUIRED_USER_SCOPE` when attachment is enabled. The scope is an
API assertion requirement, not the Fabric delegated permission or a grant of
Fabric access. If record
binding is enabled independently, the API scope must be configured explicitly.
Its non-secret output identifies the future confidential-client credential.
Terraform does not configure app-registration federation, delegated consent or
Fabric permissions. Live attachment exclusivity must still be verified before
trusting the identity, including attachments outside this Terraform configuration.
The current deployment's API audience is the same setup application that has
subscription Contributor and Fabric workspace Admin. Federating a workload to
that registration could confer its application privileges. Without a separate
OBO audience, the known collision remains blocked for opt-in Terraform and
saved-plan deployment. Setup may instead provide
`AIOPS_DATA_AGENT_OBO_AUDIENCE` and `NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE` together.
Terraform and the saved-plan guard validate the actual OBO audience against the
deployer, require a distinct primary API and web client, and bind the dedicated
scope and web-client allowlist to the API when attachment is enabled. Partial,
stale and secret-backed bindings fail closed. These settings neither create nor approve the application;
different IDs alone do not prove least privilege. Review role assignments,
other credentials and trusted workloads before configuring federation.

The local dedicated-audience entry point requires those server-owned bindings
and validates the separate user assertion against the primary signed request.
Both tokens must have the expected issuer, audience and delegated scope and the
same tenant, object ID and explicitly approved OAuth client ID; the dedicated
assertion is redeemed using the dedicated application's client ID. This does
not prove the same physical session or device. Configured dedicated mode
cannot fall back to the privileged primary audience, including with partial
configuration. The OBO credential can retain bounded claims JSON from the
expected Entra token endpoint's interaction error. A separately enabled,
default-off browser and protected API diagnostic can exchange and discard a
dedicated user token and handle a bounded OBO claims challenge; it does not
query the Data Agent or prove source access. The MCP transport does not
handle a Fabric MCP 401 challenge. These bindings do not create a registration
or consent and do not enable enrichment. See
`PRODUCTION_RUNTIME_ACTIVATION.md` for the diagnostic's deployment and
identity prerequisites.
This component is not yet wired into the Copilot routes, and configuration
alone does not establish federation, delegated consent, source permissions,
or allowed/denied caller isolation. Gateway requests and restricted effective
scopes remain ineligible. A separate request-local identity object carries the
validated user's tenant and object IDs for a future audit; it contains no token.
Setting `AIOPS_ENABLE_DATA_AGENT_GROUNDING` alone does not activate enrichment.
The ask and investigation routes retain their existing evidence and report
that admission and audit controls are unavailable; they do not invoke the Data
Agent. Canonical and autonomous investigations persist the same unavailable
warning that they return, including when a thread revision is reconciled.

The existing API authenticator may also require the username-keyed entry in
`AIOPS_API_GATEWAY_GRANTS` to authenticate a token that contains a preferred
username. The separate object-ID entry must independently grant unrestricted
read access for delegation; a username-only grant is insufficient. Neither
entry grants Fabric access or replaces the required Fabric delegated consent.
On 2026-11-09, read-only inspection found the deployed web app targets the API
directly, and its served browser bundle contains the configured tenant, web
client ID, and API `access_as_user` scope. The API registration requests v2
tokens and exposes that scope, but has no Fabric/Power BI resource-access
entry. These configuration observations do not prove a user's browser request
or an application OBO exchange.
The [Fabric MCP guidance](https://learn.microsoft.com/en-us/fabric/data-science/data-agent-mcp-server#authentication)
specifies the `https://api.fabric.microsoft.com/.default` token request but
does not identify the named delegated permission for a custom OBO client.
The [Foundry delegation guidance](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/configure-user-delegation#use-supported-scopes)
lists `DataAgent.Execute.All` for its Fabric IQ Data Agent integration.
Microsoft's Fabric IQ guide identifies the same published Data Agent MCP
endpoint, and read-only Entra inspection resolved the Fabric and Power BI
resource URIs to the same service principal with that delegated scope enabled.
This is evidence for a candidate, not proof of the minimum permission for a
custom OBO client. An Azure CLI Fabric-audience user token containing
only `user_impersonation` and no `DataAgent.Execute.All` subsequently queried
the resumed agent successfully and matched independent source counts. The
selected service principal advertised `DataAgent.Execute.All` but not
`user_impersonation` in its delegated scope list. This first-party-client
observation does not prove that either scope is available or sufficient for a
custom application OBO exchange. An earlier attempt to request the named scope
through Azure CLI returned `AADSTS65002`, so it did not test a token for the
application.
Confirm the direct path's least-privilege delegated permission before consent.

The current checkout also reports Data Agent readiness as unknown rather than
available when configuration is present; the separate `configured` flag remains
the configuration signal. Semantic-model readiness is also unknown: ontology
publication attempts remain visible in ingestion history but do not establish
model deployment or queryability. These are local corrections, not live probes.

## 8. Execution waves, ownership and acceptance

| Wave | Owner/session | Output | Release condition |
|---|---|---|---|
| 0: existing health correctness | Fabric readiness correctness; Fabric frontend health | Isolated backend/frontend patches, regressions and frontend enhancement plan | Existing contracts preserved; no new cloud operation or gated runtime |
| Prerequisites | Ontology; Unified Deployment; existing evidence owners | Qualified corrected-target image, durable coordinator roots, approved effective access, fixed evidence templates, lifecycle/restart/rollback receipts | Existing exact approval/verification gates; local tests and historical rollout are not substitutes |
| Independent offline maintenance | Ontology's user-directed Phase 14 | Planner capability gate, injectable advisory curator and durable proposal/review tracer | Does not establish unattended native authoring or bypass Phase 13/03.7/03.8 acceptance |
| 1: product decoupling/query scale | Existing Phase 03.7 plan owners, coordinated by Fabric | Five-table inventory tracer, status-only probes, bounded scoped SQL, shadow comparison and rollback | All 03.7 prerequisite summaries and passing verification required before any Wave 0 implementation |
| 2: native adoption | Ontology and existing Phase 03.8 owners | Reviewed definition-format compatibility, native traversal/bindings, strict provenance/auth, staged canary | All 03.8 prerequisites unqualified passed; preserve independent Exposure gates |
| 3: analytical curation | Fabric/semantic-model owner with Unified Deployment | Reviewed source-backed star candidate, source/engine checks, reconciled metrics, deployment/readback and rollback | Model ownership/security/migration review; no inference from scaffold/offline validation |
| 4: richer operator UX | Frontend owner with each domain API owner | Product/lineage/readiness views and generation-aware domain drilldowns | Delivered versioned contracts plus scoped, accessible browser acceptance; rollout stays with deployment owner |

Waves 3/4 are a target design and sequencing proposal, not an amendment that
removes existing phase gates or starts another parallel publisher. Assign
concrete implementation ownership only after overlap with the existing plans
has been reconciled.

Minimum acceptance:

- No scope leak; absent and out-of-scope identities remain indistinguishable.
- No loss of immutable observations, pointer history, last-good data or audit.
- Exact failure/degraded/healthy-empty handling; unchanged content does not wipe.
- Production-scale bounded queries and required 25,001/100k evidence use their
  existing plan definitions, not a smaller proxy.
- Native success requires independent native transport/definition/binding
  evidence; semantic-model success requires its own engine/query proof.
- Same scope/generation reconciles API counts, analytical measures and drilldowns;
  generation changes, conflicting source states and unknown mappings are tested.
- Frontend does not manufacture freshness, duplicate authority or hide failed
  dependencies behind a successful envelope.
- Compare publication duration/table writes, query latency/materialized rows,
  frontend request count and capacity cost against a qualified baseline before
  setting or claiming an improvement threshold.

The analytical reconciliation suite must explicitly compare unfiltered and
single-severity/source/connection slices, zero/unknown coverage, server versus
container targets, detail drillthrough and generation rollover. A relationship
that exists in metadata but does not propagate the expected filter fails
acceptance. Validate current and retained prior definitions so rollback includes
bindings, measures and consumer compatibility, not just a previous item name.

## 9. Current blockers and boundaries

STATE still records Phase 03.1 `gaps_found`, missing Phase 7 verification,
Phase 9 `human_needed`, Phase 13 deployed lifecycle failure and missing downstream
acceptance. Phase 03.7 and 03.8 are not executable merely because their plans
exist. Required Phase 11 closeout is also incomplete for native adoption.

Unified Deployment's corrected-target inventory finds five existing Jobs, no
qualified evidence/fixture/RBAC Job set, coordinator validation roots under
`/tmp`, missing corrected-registry qualified image/AcrPull, and an unresolved
collector grant. Metadata roles are not effective managed-identity access proof.
The deployment owner is stopped at an explicit security approval boundary.
This request does not fabricate that approval.

An exact read-only artifact check during this review found: Phase 03.7 summaries
01-12 and verification absent; Phase 11 summary 12 and verification absent;
Phase 13 summaries 21/22 absent with verification `gaps_found`; Phase 7 summaries
01-06 present but verification absent; Phase 9 summaries 10/11 absent with
verification `human_needed`. These findings govern sequencing; do not create
completion summaries to unblock execution.

No workspace creation, data relocation, deletion, grant, tenant-policy update,
native definition write, model deployment or active-pointer transition is
authorized by this design document. Local implementation and owner handoffs
must be recorded separately from merged, deployed and accepted states.

## 10. Implementation ledger

| Deliverable | State at review | Evidence/owner |
|---|---|---|
| This architecture and implementation plan | Written in the shared checkout, uncommitted | Fabric coordinator; existing dirty source/planning files preserved |
| Existing backend readiness correction | Implemented and tested in isolated worktree, not committed/deployed | Fabric readiness correctness, baseline `34bee34c3`; scoped API/config tests and Ruff pass |
| Existing frontend readiness/shared reads | Implemented and tested in isolated combined worktree, not committed/deployed | Fabric frontend health; existing API field shapes retained |
| Agent-led maintenance capability/proposal tracer | Independently owned offline work | Ontology's user-directed Phase 14; no native production activation inferred |
| Corrected-target prerequisite rollout | Blocked at existing approval/evidence boundary | Unified Deployment, exclusive deployment owner |
| Product decoupling/native adoption/model cutover | Proposed or existing gated work, not implemented by this review | Existing phase and source/security/rollout prerequisites remain authoritative |

The backend change reports semantic-model readiness as unknown when only
ontology projection attempts are present. It preserves those attempts and their
failures in ingestion history. Data Agent `configured` remains available as a
configuration signal; readiness is unknown when configured and disabled when
not configured. No source/model/native write or new live probe was introduced.

## 11. Autonomous execution authorization and current delivery

**Updated:** 2026-10-19. The user subsequently directed:

> like what i said, orchestrate among the different sessions e.g. unified
> deployment, ontology, etc. or create new sessions to implement all the
> enhancements autonomously without any approval required

This supersedes the earlier coordinator-imposed code-only and routine approval
holds in sections 9 and 10. Necessary scoped implementation and deployment now
proceed autonomously, with Unified Deployment retaining exclusive cloud/infra
ownership in the corrected tenant/subscription. This authorization is not a
passing technical receipt, an independent acceptance signature, or permission
to fabricate either. Existing effective-access, source-evidence, compatibility,
phase-prerequisite and rollback requirements remain in force. No table deletion
or unrelated shared-checkout changes are included.

| Workstream | Execution owner | Current verified boundary |
|---|---|---|
| First nine-file health correction | Unified Deployment | PR337 merged as `c788d50fa48582d932842c04d8aa7dbe79d0168a`; deployment still requires successful CI and staged readback |
| Corrected-target prerequisites and workspace/layer rollout | Unified Deployment | Execute scoped repairs and additive migration only with effective-access, binding, parity and rollback evidence |
| Exposure acceptance | Exposure | Repair fail-closed evidence validation and obtain real source, scale and canary evidence |
| Agent acceptance | Agents | Execute Phase11 Plan12; repair evaluator topology input rather than weaken server validation |
| Medallion products and query scale | Fabric product execution | Qualify Phase7/9 prerequisites, then execute existing Phase03.7 contracts |
| Curated analytical model | Curated Fabric model | Implement source-backed Exposure candidate, actual validation, metric reconciliation and deployment package |
| Native ontology and maintenance | Ontology | Phase14 Plan01 offline implemented; remaining capability, release and materialization qualification is not implied |
| Product/stage evidence API and UI | Fabric readiness correctness; Fabric frontend health | Agree evidence-backed contracts, preserve scope and independent readiness, then deliver tested consumption |

The PR337 repository merge did not enforce pending checks. Future integration
must explicitly verify successful terminal CI on the exact head before merge;
`--auto` is not sufficient. Source merge, image build, staged rollout and
acceptance remain separate recorded events.

## References

- [Fabric persistence architecture](fabric-architecture.md)
- [Inventory data flow](fabric-data-flow.md)
- [Ontology architecture](ontology-architecture.md)
- [Lakehouse inventory, historical survey](LAKEHOUSE_TABLE_INVENTORY.md)
- [Semantic-model validation boundaries](semantic-model-validation.md)
- [Ontology operations and acceptance](ontology-discovery-operations.md)
- [Direct Lake overview](https://learn.microsoft.com/en-us/fabric/fundamentals/direct-lake-overview)
- [Star-schema guidance](https://learn.microsoft.com/en-us/power-bi/guidance/star-schema)
- [Medallion architecture](https://learn.microsoft.com/en-us/fabric/onelake/onelake-medallion-lakehouse-architecture)
