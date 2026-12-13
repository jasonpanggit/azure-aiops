# Fabric-native read model, transactional state and legacy retirement

Status: **planned enhancements** (Roadmap Phases 14-16). No phase here is started. Written 2026-12-03 from a code review
of `origin/main` (`2c664921a`), a live audit of the API, and a read-only/scratch spike in the `aiops-dev-ops` workspace.
Related: [FABRIC_ENHANCEMENT_PLAN.md](FABRIC_ENHANCEMENT_PLAN.md) (medallion contracts, ontology, semantic model).

## 1. Direction

- **Use Fabric capabilities, not hand-built code, for computing and serving data.** Fabric computes aggregates; our code selects.
- **No legacy inventory code.** The API stops loading a full inventory snapshot into memory and answers from SQL.
- **The web only reads through the SQL analytics endpoint** (plus a transactional SQL database for writes). It never reads
  OneLake files or Delta tables directly.

## 2. Findings that motivate the work (verified)

### 2.1 The API does not use only the SQL analytics endpoint
Browser has no Fabric access (it calls the API). The API has five access paths; only two use the SQL endpoint.

| Path | Where | Why it is not SQL today |
|---|---|---|
| Direct OneLake Delta reads (delta-rs) | `api/runtime.py` `_load_inventory_service` loads all five inventory tables into memory; temporal exposure tables read directly | Legacy `InventoryService` computes in-process; no SQL equivalent was built |
| OneLake generation datasets via `DatasetStore` | six provider loaders (governance, situations, exposure, semantic and others) | Generation-pinned immutable documents with atomic pointers; no SQL equivalent |
| OneLake JSON documents as mutable state | 34 call sites, 16 API modules, 40+ modules overall (`OneLakeDocumentStore`, ETag and lease concurrency) | OneLake chosen as the persistence layer |
| Fabric REST / Data Agent | `_load_fabric_iq_adapter` | By design; Data Agent needs the signed-in user's delegated token |
| Medallion browse route | `api/routers/fabric_medallion.py` | Delta time travel by version, which SQL cannot do (partly justified) |

SQL is used by the exposure query service and, only as a cross-check, by the inventory SQL adapter.

### 2.2 Today's "SQL" inventory path still depends on legacy
`product_reader.py` loads the entire verified source generation into API memory (up to 128 MiB) and builds a legacy `InventoryService`
from it. SQL results are accepted only if they match that legacy result. Measured latency of the SQL-qualified routes on the live API:
software groups 8 to 25 s, resources 8.5 to 15 s, versus 0.3 to 1 s for in-memory legacy routes.

### 2.3 The medallion is hand-coded
- No use of materialized lake views (MLV), Spark, notebooks or SQL views anywhere in the repository.
- `schema_registry` declares 70 tables (18 bronze, 44 silver, 8 gold); all layers are written by Python through delta-rs by Jobs.
- About 15,000 lines of transformation code (`sync_service.py` 5,469, `dataset_mapper.py` 3,498, `vulnerability_pipeline.py` 1,369).
  Silver and gold are computed in Job memory: the publisher peaked at 3.7 to 4.0 GiB in the temporal stages and needed 4 to 8 GiB.
- The semantic model is built from gold tables but no API code queries it.
- A transactional design already exists for ontology publication control (`ontology_discovery/sql_publication_control.py`,
  `sql_control/schema.sql`: "Fabric SQLDatabase OLTP pins, never its analytics endpoint"); infra flags do not enable it.

## 3. Target architecture

| Layer | Fabric capability | Role |
|---|---|---|
| Product | Delta tables in OneLake (`inventory_*_product_v1`, `product_generation_id`) | Publisher stays the only writer; promotion, CAS pointer and manifests stay in code |
| Aggregation | **Materialized lake views** (Spark SQL, Fabric-ordered refresh, data-quality constraints) | Pre-computed group and silver/gold tables at additive grain, keyed by generation |
| Serving | **SQL analytics endpoint views** | The only objects the API queries; stable contract, pagination, scope |
| Analytics | **Direct Lake semantic model** | BI measures and Copilot facts via DAX; not per-request web calls |
| Governance | OneLake data access roles plus server-derived scope in the query | The API is a service principal, so scope enforcement stays in the query too |
| Relationships | Fabric IQ Ontology | Source of business-service membership for scope |
| Narrative | Data Agent (user-delegated token only) | Optional, attributable enrichment |
| Transactional | **SQL database in Fabric** | Web-driven writes and read-your-writes; auto-replicates to OneLake |

### 3.1 MLV versus SQL endpoint (they are different layers, not alternatives)
An MLV decides how data is pre-computed; the endpoint decides how it is read. The web reads only through the endpoint.

| Web need | Use |
|---|---|
| Selective lookup or page on existing rows | SQL endpoint, table or view directly |
| Repeated aggregates (groups, facets, counts, top-N) that change per publish | MLV at additive grain, read through an endpoint view |
| Heavy silver-to-gold derivation | MLV chain, not Job memory or request-time compute |
| Per-caller parameters (scope, mappings, search) | Endpoint query over MLV output; never baked into an MLV |
| Writes and read-your-writes | Fabric SQL database |
| BI, ad hoc analysis, Copilot | Direct Lake semantic model |
| Natural-language Q&A | Data Agent |

Not MLV material, stays in code: acquisition from ARG and Log Analytics, atomic generation promotion, CAS and fenced pointers,
content-hash manifests, deterministic identity hashing. MLVs apply only downstream of a promoted generation.
MLV refresh is eventually consistent, so the pointer must flip only after the refresh for that generation is verified.

### 3.2 Decisions recorded (2026-12-03)
1. Lifecycle (EOL) is evaluated in SQL at request time from a bounded rules list built from the EOL repository (immediate effect).
2. Software mappings are applied at request time from the mapping repository, revision-stamped. Implemented in slice 1 by applying them to
   the aggregated rows in Python, which is exact because a mapping depends only on columns in the grouping grain.
3. Scope model: publish a per-generation scope-membership table and join it in SQL.
4. No fallback: if SQL or capacity is unavailable the route returns a clear 503 and alerts; it never serves stale or empty data.

## 4. Spike results (workspace `aiops-dev-ops`, F8, Australia East; every scratch item deleted)

**SQL database in Fabric:** created in 25 s by the app service principal. The `aiops-dev-apps-id` managed identity connected from the
Container Apps environment with no new grants (it already has workspace Contributor): token 0.7 s, cold connect 2.3 s, insert median 7 ms,
select median 2 ms. Verified rowversion optimistic concurrency, unique constraints and full rollback of a failed multi-row transaction.
Data replicated to OneLake as Delta in about 24 s. The mirrored Delta table uses deletion vectors, which the installed `deltalake` reader
cannot read, so read mirrored data through the SQL endpoint or Spark. Not confirmed: GA versus preview status, idle and load capacity cost.

**Materialized lake views:** the existing lakehouse `operational_context_graph_v2` is not schema-enabled (no default schema) and this cannot
be toggled later, so MLVs need a new schema-enabled lakehouse. On a scratch one: MLV created in 12.6 s over 200k rows, refreshed in 9.1 s after
adding 50k rows (2,100 to 4,200 groups, no errors), visible through the SQL endpoint immediately, top-100 query median 143 ms versus 1,215 ms for
the equivalent aggregate on the raw table. Small scale only. Notebook run including Spark start: 111 s. From the docs: incremental refresh needs
change data feed on sources; window or non-deterministic functions force a full refresh; updates and deletes need a declared unique key.

## 5. Slice 1 status: SQL-native software groups
Implemented on branch `feat/inventory-fabric-readmodel-software` (uncommitted when this was written): `intelligence/inventory/software_groups.py`,
route wiring (originally behind `AIOPS_INVENTORY_SOFTWARE_READER=sql`; that flag is retired and the reader is always selected when SQL routing is configured), 92 parity tests plus the existing inventory, runtime and provider suites
passing. Run read-only against the live product it returned 18 groups with the software source `ready`, one workspace, about 0.8 s warm from a
laptop, and groups, generation and source status matched the live API exactly. Not done: deployment, the MLV and SQL view, the detail route,
non-subscription scope dimensions (return empty, as legacy does), and the pointer and manifest still read as small OneLake control documents.

## 6. Phased plan
- **Phase 14, Fabric-native read model:** schema-enabled read-model lakehouse, versioned MLV and view DDL, software groups MLV, tie refresh to
  generation promotion, exposure gold pilot, Spark SQL test harness in CI, incremental-refresh viability, freshness and capacity stance.
- **Phase 15, transactional state on Fabric SQL database:** `TransactionalStore` port, migrate inventory operator state first with dual-write
  verification, then remaining OneLake document stores by write rate and risk; keep OneLake documents only for immutable evidence blobs.
- **Phase 16, legacy retirement and access guard:** migrate every inventory route and consumer to the SQL read model, scope-membership table,
  delete `InventoryService`, the runtime Delta loader, the qualification layer, staged selector, compatibility gate and aliases, and add a CI guard
  blocking direct Delta/OneLake imports in API code (allow-list: publisher and CLI code and the documented time-travel admin route).

## 7. Risks and open questions
- Availability equals Fabric capacity: a paused F8 makes SQL and the OLTP database unavailable; needs an alert and a clear 503.
- Atomic multi-product consistency (generation vector) versus eventually consistent MLV refresh.
- Spark capacity cost on F8 and startup overhead; at today's data size in-process Python is faster, MLVs pay off with scale and memory pressure.
- SQL endpoint metadata sync lag and the `varchar(8000)` truncation of large payload columns (payloads stay content-addressed outside SQL).
- Group-by latency and cost at the 100k-estate scale; the spike was small.
- The `deltalake` reader cannot read deletion-vector tables; either upgrade it or never read mirrored data with delta-rs.
- GA status and limits of SQL database in Fabric; managed-identity behaviour under load.
- Retention of old generations in MLVs and the unique-key hint needed for incremental refresh.
