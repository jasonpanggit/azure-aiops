# Fabric OneLake Persistence Architecture

The Lakehouse persistence layer feeds the Fabric-native Operational Context Graph described in [ontology-architecture.md](ontology-architecture.md). Typed entity and relationship Delta projections are bound to Microsoft Fabric Ontology through Fabric's public definition API; no custom graph database is introduced.

```mermaid
flowchart LR
    ARG[Azure Resource Graph]
    NORM[AIOps normalized generation]
    CMD[Operator aiops-inventory fabric command]
    SYNC[FabricSyncService]
    DQ[DataQualityValidator]
    MAP[InventoryDatasetMapper]
    DELTA[delta-rs DeltaWriter]
    DFS[OneLake ADLS Gen2 endpoint]
    REST[Microsoft Fabric REST API]
    LH[Fabric Lakehouse]
    SQL[Lakehouse SQL analytics endpoint]
    STATE[metadata_ingestion_state]
    REPORT[metadata_quality_reports]
    OTEL[OpenTelemetry metrics]

    ARG --> NORM
    CMD --> SYNC
    NORM --> MAP
    MAP --> DQ
    DQ -->|pass| DELTA
    DQ -->|report| REPORT
    DELTA --> DFS
    DFS --> LH
    SYNC --> STATE
    SYNC --> OTEL
    SYNC --> REST
    REST -->|resolve workspace/lakehouse| LH
    REST -->|verify tables/create shortcuts| LH
    LH --> SQL
```

## Component responsibilities

- `fabric.auth`: service-principal and managed-identity credentials. Secrets are read from environment variables, never YAML.
- `fabric.fabric_client`: authenticated Fabric REST requests, continuation tokens, long-running operations, and bounded transient retries.
- `fabric.workspace_manager` and `fabric.lakehouse_manager`: deterministic workspace/lakehouse selection, optional lakehouse creation, shortcut creation, and Delta registration verification.
- `storage.onelake_writer`: standard `Files/` directory creation, metadata files, and canonical `Tables/` URIs.
- `storage.delta_writer`: Delta overwrite, append, and merge/upsert using optimistic Delta transactions, retry, and per-run idempotency.
- `fabric.sync_service`: source-generation selection, replay, validation, Bronze/Silver/Ontology writes, state transitions, catalog generation, registration, and metrics.

OneLake is accessed through its ADLS Gen2-compatible endpoint; the implementation uses the Microsoft Azure Data Lake Storage SDK for folders/files and delta-rs for Delta transactions.[1] Fabric workspace, Lakehouse, table, and shortcut operations follow the published Fabric REST API specification.[2]

### Inventory product work in progress

The local product submission stages resource JSON strings larger than 8,000
UTF-8 bytes as content-addressed documents under the inventory product root.
The SQL adapter verifies the source digest and can recover a truncated payload
from those documents after applying the authorized scope. Missing or mismatched
documents fail explicitly. This path is not yet wired to production; remote
publication, access, SQL visibility and live recovery still require validation.

## Security boundaries

- Fabric API token scope: `https://api.fabric.microsoft.com/.default`.
- OneLake token scope: `https://storage.azure.com/.default`.
- The service-principal secret is loaded from `FABRIC_CLIENT_SECRET` or another configured environment variable.
- Managed identity can be system-assigned or user-assigned.
- Source snapshots and configuration paths are resolved and containment-checked.
- Agent calls cannot supply credentials, workspace IDs, Lakehouse IDs, or filesystem roots.

## GQL consumption enhancement

Graph in Microsoft Fabric provides an optional execution layer for relationship
and multi-hop analysis; an ontology's schema graph is not evidence that instance
data has been materialized. Source queries through the Lakehouse SQL endpoint
remain distinct from native GQL queries.

The documented query-only HTTP surface is:

```text
POST /v1/workspaces/{workspaceId}/graphModels/{graphModelId}/executeQuery?beta=true
{"query": "RETURN 1 AS probe LIMIT 1"}
```

The API is beta and Microsoft does not recommend it for production use.[3]
Use managed authorization appropriate to the caller and the Fabric API audience;
never accept an arbitrary graph ID or query from an agent as authorization.
Any future adapter must enforce server-derived tenant/subscription scope,
bounded traversal/results, and a total deadline. Inspect GQL status as well as
HTTP status: HTTP 200 can contain an error. `02000` with `result.nextPage`
means execution is still in progress, not a definitive empty result. Continue
with exactly the same query and the opaque token encoded once. A truncation
warning (`01000`, canonical `01M11`) has no continuation for omitted rows and
must not qualify as complete key/edge parity.

### Read-only qualification checkpoint: 2026-10-21

Live workspace discovery in `aiops-dev-ops`
(`2c1fea36-104d-4c26-86db-12e09e432b41`) found the NewExperience ontology's
existing graph model `e4aa8669-82d3-4ef4-9241-47252fca23fd`.
The constant query above returned `GraphNotQueryable`, `isRetriable: false`:
the service said the graph was not ready and advised checking initial-load or
refresh status. The item's job-history read returned `{"value": []}`. This
establishes neither a completed load nor the reason for its absence; no load or
refresh was triggered.

Follow-up bounded definition retrieval completed at 15:52 UTC, preserving all
six returned parts. Canonical definition SHA-256:
`6da5a0b2ad9f3bfc28c3fdf868cd2ab4c9bea226e4199c93bc58318ad2189200`.
The captured definition has null `nodeTypes`, `edgeTypes`, `dataSources`,
`nodeTables`, and `edgeTables`; no populated projection configuration is
established by this capture. This is definition evidence, not instance-data or
queryability proof, and does not prove that no historical materialization occurred.

The user subsequently approved bounded exposure-to-registry materialization.
The operator reached a supported **Ontology > Manage graph** subset preview
with two eligible entities and one distinct relationship, but did not materialize
it. At 17:01 UTC the Configure Graph surface instead explicitly reported
**"Graph projection isn't available for this ontology"** with no projection
controls. The earlier preview is historical, not a current executable payload.
The generic standalone-GraphModel update/Save proposal was withdrawn because
ontology-owned projections must be managed through the ontology surface.[4]

GQL activation therefore remains blocked on supported projection-surface
availability and exact existing-item target attribution, not missing user
approval or UI-release scheduling. No materialization or alternate write was
performed. The next operator-owned gate is to restore or establish that
supported surface without changing targets or bypassing ontology ownership.
Only after it is queryable can qualification establish the
exposure-to-registry edge, complete source-to-graph parity, freshness,
authorization, and measured correctness/latency against the deterministic
fallback. Graph-backed Data Agent integration remains a separate preview
evaluation, not enabled functionality. This checkpoint changes no native-write
ownership, unattended-maintenance admission, or Phase 4 readiness gates.

### Read-only qualification follow-up: 2026-11-11

The separately approved NewExperience ontology now has a populated graph
projection, and its graph model executes the constant probe with GQL status
`00000`. Its current native definition includes the
`exposes_ContainerImageExposure_ContainerRegistry` relationship and the
`ontology_rel_exposes_container_image_exposure_container_registry` mapping
table. A bounded GQL count returned 116 exposure-to-registry edges; the
Lakehouse mapping table separately contained 116 distinct active pairs. A
subsequent comparison of the complete endpoint-key pairs found 116 distinct
pairs on each side, with none unique to either side. Separate aggregate GQL
queries returned 5,686 nodes and 10,784 edges; those totals do not establish
full graph-to-source membership parity.

These non-atomic reads supersede the October 21 graph-readiness observation,
but do not prove current inventory or continued parity. The latest completed
inventory ingestion was November 2. No ontology definition, graph refresh,
or schedule was changed by this follow-up.

The original ontology's separate graph remains divergent: its 699 node keys
included 30 absent from all 42 bound entity tables, while those tables contained
5,765 keys absent from the graph. The 30 graph-only keys were also absent from
the aggregate `ontology_entities` table. These observations do not establish
why the keys are absent or authorize their removal.

Fabric's retained job history shows one completed manual refresh for the
original graph, on October 18 at 14:16 UTC. The latest completed refresh of
the NewExperience graph was on November 2 at 14:41 UTC. Neither graph has a
configured `RefreshGraph` schedule. The older original refresh is consistent
with stale data, but job history is retention-limited and manual jobs may be
started by external orchestration; these timestamps alone do not prove the
cause of the divergence.

### Automated readiness probe (source-only)

`fabric.gql_readiness.GqlReadinessProbe` provides an unactivated observation
building block for future maintenance. Trusted server composition supplies
the workspace, graph, credential and HTTP client; invocation accepts no target
or query. It sends only `RETURN 1 AS probe LIMIT 1` to the documented beta
endpoint and requires the exact complete scalar result.

The probe defaults to a 30-second acceptance deadline and four requests
(configuration ceilings: 60 seconds and ten requests). All responses combined
are limited to 64 KiB. Continuations keep the query and destination unchanged,
encode opaque tokens once, and never count a pending response as success.
Transport/HTTP errors, execution errors, warnings including truncation, malformed
results and late results raise explicit errors without raw service text.
No transport retry, redirect, graph refresh, configuration write or load occurs.
Credential acquisition and blocking HTTP phases are checked against elapsed
time, but cannot be forcibly interrupted by the acceptance deadline; no late
result is accepted as ready.

This probe is not registered in runtime or a scheduler. Passing it proves only
that the configured graph endpoint can execute the constant query for that
credential. It does not prove entity/edge membership, source freshness, tenant
isolation for other callers, automatic refresh or unattended ontology authoring.
Those qualification and admission gates remain mandatory before recurrence.

### Regenerated exposure-to-registry mapping

Inventory dataset mapping emits
`ontology_rel_exposes_container_image_exposure_container_registry` through
the shared ontology relationship builder. Each row joins the exposure's
`resource_id` (`subject_id`) to its explicitly declared `registryResourceId`
or `registry_resource_id` (`object_id`). The target must already exist as a
`ContainerRegistry` entity. Missing bindings, absent registries and targets of
other types produce no edge; registry hostnames, image paths and generic
`targetResourceId` fields are never used to infer the binding.

The relationship participates in the authoritative vocabulary, aggregate
ontology relationships, typed mapping table and normal graph validation.
Stable identities and semantic versions survive ingestion retries. Source
generation does not itself update a native definition or refresh its graph;
publication and supported materialization remain separately governed.

The sync-to-publisher contract includes this typed table even when it has no
active rows. The existing **legacy JSON** definition generator binds
`subject_id` to the exposure's `resource_id` property and `object_id` to the
registry's `resource_id` property in its relationship contextualization.
This is not a serializer for the current native TMDL definition or a
Configure Graph automation interface. The legacy publisher must continue
rejecting native TMDL targets before any write; reproducing the supported
native mapping-table rebind and Manage graph selection remains a separate,
unqualified authoring step.

`fabric.ontology.native_registry_mapping` provides a separate, pure publication-boundary
projection for this fixed table's native two-column contract. Given complete
active typed relationships, exposures and registries, it requires exact parity
with explicit `registry_resource_id` bindings and same-tenant endpoints, rejects
duplicate identities or pairs, and returns deterministic `subject_id` /
`object_id` rows with a two-nullable-string-column Arrow schema. Explicit empty
registry bindings produce no pair; missing or malformed bindings fail closed.
It does not change the generic relationship schema or aggregate graph metadata.
The helper alone does not activate publication: the caller must retain source
scope, collapse guards, leases, version checks, transaction reconciliation and
rollback, and hash the actual persisted pair payload. Empty output is not
authority to clear a live table, and projection parity is not source freshness.

## Sources

[1] Microsoft, “OneLake access APIs.” https://learn.microsoft.com/en-us/fabric/onelake/onelake-access-api

[2] Microsoft, “Fabric REST API specifications.” https://github.com/microsoft/fabric-rest-api-specs

[3] Microsoft, “GQL Query HTTP API reference.” https://learn.microsoft.com/en-us/fabric/graph/gql-query-api

[4] Microsoft, “Materialize an ontology graph (preview).” https://learn.microsoft.com/en-us/fabric/iq/ontology/how-to-use-ontology-graph
