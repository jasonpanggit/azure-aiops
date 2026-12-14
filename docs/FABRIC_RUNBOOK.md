# Fabric Inventory Persistence Runbook

## Purpose

Operate, diagnose, replay, and recover the Azure inventory to OneLake synchronization. This runbook covers persistence only; it does not enable semantic models, ontology reasoning, remediation, or Copilot workflows.

## Prerequisites

1. A Fabric workspace on capacity and a Lakehouse.
2. A managed identity or service principal with access to the workspace/Lakehouse and OneLake data paths.
3. A completed local ARG generation under the configured `source_data_root`.
4. The project environment provisioned with `uv sync --extra test`.
5. `AIOPS_FABRIC_CONFIG` set for AIOps gateway agent commands.

Fabric workspace roles govern item operations and OneLake access.[1] Use least privilege and immutable workspace/Lakehouse IDs in production.

## Authentication

### Managed identity

Copy `fabric.config.example.yaml` and set workspace/Lakehouse IDs. For a user-assigned identity, set `managed_identity_client_id`. No secret is stored.

### Service principal

Copy `fabric.service-principal.example.yaml` and export the configured secret variable:

```bash
export FABRIC_CLIENT_SECRET='retrieve-from-approved-secret-store'
```

Never write the secret into YAML, source control, run state, or catalog metadata.

## Standard operations

```bash
# Persist the current normalized ARG generation
uv run aiops-inventory fabric \
  "Sync Azure inventory to OneLake" \
  --config fabric.config.yaml

# Refresh idempotently
uv run aiops-inventory fabric \
  "Refresh inventory lakehouse" \
  --config fabric.config.yaml

# Read durable OneLake state
uv run aiops-inventory fabric \
  "Show ingestion status" \
  --config fabric.config.yaml

uv run aiops-inventory fabric \
  "Show last Fabric sync" \
  --config fabric.config.yaml

# Validate without writing inventory tables
uv run aiops-inventory fabric \
  "Validate inventory data" \
  --config fabric.config.yaml
```

These phrases are operator CLI commands and are intentionally not exposed to agents.

## Replay

List source generations under `<source_data_root>/generations/`, select the immutable source run ID, then run:

```bash
uv run aiops-inventory fabric \
  "Sync Azure inventory to OneLake" \
  --config fabric.config.yaml \
  --replay-source-run-id '<source-run-id>'
```

Replay records a new Fabric ingestion run and retains the original source run ID.

### Empty workload products versus missing sources

An explicitly present empty `exposure/workload_observations.jsonl`,
`exposure/workload_deployments.jsonl`, or
`exposure/workload_source_checkpoints.jsonl` retains its declared typed table
during publication, including first publication. The legacy `workload/` path
is used only when the corresponding canonical file is absent; an empty
canonical file must not revive legacy rows. Missing product files remain
missing inputs and do not request creation or clearing of those tables.
Existing workload APPEND/MERGE modes and rollback version tracking remain
unchanged.

Table/schema availability is not evidence of a successful or fresh workload
acquisition, authoritative zero workloads, tenant-qualified coverage, or an
exact Defender-digest deployment match. Inspect checkpoint scope, source
status, effective generation and provider observation times independently.

### AMA default-stream workload proof

The [documented AMA default Container Insights stream group](https://learn.microsoft.com/azure/azure-monitor/containers/kubernetes-monitoring-enable)
includes `ContainerInventory` and `KubePodInventory`, but not
`ContainerImageInventory`. Deployment proof requires successful acquisition of
the two supported families in the same connection/workspace generation: an
exact immutable Defender digest matched to `ContainerInventory.ImageID`, and
a `KubePodInventory` record linked by the same nonempty `ContainerID`. Both
workload provider timestamps must be valid and within the existing 15-minute
window of the real Defender provider timestamp. Tags, repositories and names
never substitute for digest or container-ID evidence.

`ContainerImageInventory` is still queried independently where available.
Fresh, time-valid exact-digest image rows may add corroborating provenance and
repository/tag metadata, but empty, absent, failed or stale supplemental image
evidence cannot block a valid two-family proof or supply a missing runtime
digest/pod link. Its query failure and partition LKG remain visible in its
checkpoint; they do not force fresh supported-family deployments to carry an
old generation. Failure of either required family retains only its existing
same-tenant deployment LKG; no LKG means unavailable, and a missing required
query means no current proof.

This source-contract alignment is not live acceptance. Generation-bound
connector/projection/persistence/readback evidence, the 100k benchmark,
canary/rollback, approvals and other release gates remain separate and unchanged.

## Failed-run recovery

1. Run `Show ingestion status` and locate the failed row.
2. Read `metadata_quality_reports` for the same `ingestion_run_id`.
3. Correct source/configuration/permission failures; never edit committed Delta log files manually.
4. Run `Validate inventory data`.
5. Run `Refresh inventory lakehouse`.
6. Confirm a later `completed` state row. Failed state remains as audit history.

Current-state Delta tables compare `resource_id` and `change_version`, skip unchanged snapshots, and overwrite changed snapshots so deletions are reconciled. The ResourceChanges feed merges by change ID. Pre-publication write failures restore prior Delta versions or remove new tables. Failures after catalog/registration commit retain coherent graph tables and record failed state for idempotent external-publication retry.

## Common failures

### Gold generation hashing memory

Gold generation identity hashes canonical projection inputs one row at a time
instead of materializing and JSON-serializing a second copy of the complete
snapshot. The generation ID, row ordering, source-status filtering, and
volatile-field exclusions are unchanged; existing pointers remain compatible.
The publisher still retains its input rows and sorts row references, so this
is a reduction in hashing overhead, not a fully streaming ingestion pipeline.

The regression suite checks canonical identity parity, including Unicode and
reordered inputs, and limits additional hashing allocations to less than
8 MiB for 2,000 observations with 8 KiB payloads. An exit code of 137 alone
does not establish an out-of-memory kill; correlate it with memory metrics
and the last completed publication stage before diagnosing a failed run.

| Symptom | Action |
|---|---|
| Workspace/Lakehouse not found | Confirm configured immutable IDs and identity workspace role. |
| 401/403 Fabric REST | Confirm identity, tenant, Fabric API permissions, and workspace role. |
| OneLake 401/403 | Confirm OneLake access and the storage token scope. |
| Table registration timeout | Confirm Delta table is under `Tables/`, inspect `_delta_log`, then check Fabric item provisioning. |
| Data quality failure | Inspect `metadata_quality_reports`; fix missing keys, duplicates, orphans, or subscription mismatch. |
| Delta conflict/transient 429/5xx | The writer retries bounded transient failures; investigate persistent concurrent writers or throttling. |
| State says `started` after interruption | Run refresh. The same source is idempotent; a new completed or failed run is appended. |

### Tables with Delta deletion vectors (`reader features: {'deletionVectors'}`)

Fabric Spark 4.x can create tables with `delta.enableDeletionVectors=true`
(protocol reader v3 / writer v7, reader feature `deletionVectors`). The pinned
`deltalake` (delta-rs) can open, commit to, merge into and checkpoint such a
table, but cannot scan its rows (`DeltaProtocolError: ... reader features:
{'deletionVectors'} but these are not yet supported by the deltalake reader`).
An `OVERWRITE` does not depend on prior contents, so the writer now skips its
"unchanged snapshot" comparison for such a table (logged as
`delta_overwrite_unchanged_check_skipped`) and overwrites it; the table keeps its
deletion-vector protocol. Writes that must read prior rows (`APPEND` replay
validation, `DeltaWriter.read` of remote URIs) fail with
`DeltaUnsupportedReaderFeatureError`, which names the table and is not retried;
the failed run is recorded in `metadata_ingestion_state` with that message.

Operator action (needs the lakehouse owner; the code never drops or rewrites
table protocols). To stop a Spark-created table from being a recurring risk
for readers that lack deletion-vector support, recreate it without the feature:

1. Preferred: stop the publication job, then in a Fabric notebook run
   `DROP TABLE <table>` (or delete the `Tables/<table>` folder in OneLake) and
   run the publication job; delta-rs recreates the table with the 2-column or
   full schema and no deletion vectors. Only do this for tables whose content is
   fully derived from the source generation (all `ontology_*` and
   `gold_*`/`silver_*` snapshot tables); never for append-only history tables.
2. In place (limited): `ALTER TABLE <table> SET TBLPROPERTIES
   ('delta.enableDeletionVectors'='false')`, then `REORG TABLE <table> APPLY
   (PURGE)` to rewrite files that still carry deletion vectors. This stops new
   deletion vectors but does **not** remove the `deletionVectors` reader feature
   from the protocol; use `ALTER TABLE <table> DROP FEATURE deletionVectors`
   (Delta 3.x+ / Spark 4.x, after the PURGE and the retention period) to
   downgrade the protocol. Confirm in `_delta_log` that `readerFeatures` no
   longer lists `deletionVectors`.
3. Verify read-only with `deltalake`: `DeltaTable(uri).to_pyarrow_table()` must
   succeed, then run the publication job once and confirm the run is
   `completed`.

Avoid creating lakehouse tables from Spark with the default
`delta.enableDeletionVectors`; set `spark.databricks.delta.properties.defaults
.enableDeletionVectors=false` for any notebook that creates tables under
`Tables/`.

## Read-only inventory product qualification

`InventoryProductAuthority` in `intelligence.inventory.product_authority`
reads the existing generation-qualified inventory product without importing
or constructing a publisher. Supply `<AIOPS_HOME>/inventory-products`; OneLake
also requires the same lakehouse's explicit `Tables` root and authenticated
Delta storage options. It does not create generations, acquire leases, change
pointers, write sidecars, or migrate table schemas.

Call `read_pointer()` to qualify the active pointer against its exact promotion
receipt, then `read_manifest(pointer.active_generation)` to verify all five
declared Delta tables, schemas, row counts and canonical content hashes.
An absent pointer is distinct from invalid evidence; invalid evidence raises
`ProductReadError`, with the underlying failure retained as its cause.
`InventoryStatusStore` and `InventoryPayloadStore` independently verify their
sidecars against the declared digests. Neither exposes staging methods.

Document reads default to a hard 4 MiB limit and remote reads are ETag-pinned.
Complete Delta verification defaults to acceptance limits of 50,000 rows and
128 MiB across the product; callers can supply explicit budgets. Batches are
small, but these acceptance limits do not bound Delta's internal decoding
memory or establish production-scale qualification.
`read_bounded_verified_generation()` applies a caller-supplied cumulative byte
budget to main's existing complete source verifier. Its `required_datasets`
argument asserts presence; it does not skip integrity checks on other declared
artifacts, and `expected_run_id` retains its existing meaning.

### SQL-routed inventory reads

The managed inventory read port serves inventory from the Fabric SQL product
whenever Fabric is configured and `AIOPS_HOME` is a OneLake URI. There is no
rollout stage and no canary list: the former `AIOPS_INVENTORY_READER_STAGE` and
`AIOPS_INVENTORY_CANARY_SCOPES` settings, and the Terraform variables
`api_inventory_reader_stage` / `api_inventory_canary_scopes`, are retired. The
API never reads those environment variables, so a revision that still carries
them (or carries malformed values) starts and behaves identically; remove them
from the revision at the next convenient deployment. A leftover
`api_inventory_reader_stage` / `api_inventory_canary_scopes` entry in a
`.tfvars` file only produces an "undeclared variable" warning, not an error.
Local, dev and test runtimes have no Fabric SQL endpoint (Fabric not configured
or a non-OneLake home) and keep serving the plain in-memory inventory port; that
is a supported non-production runtime, not a fallback. The product runtime is
initialized lazily on the first eligible request.

Eligible bounded resource pages execute parameterized SQL count/page queries.
The reader verifies the qualified product, SQL visibility of all five tables,
sidecars, and the complete bounded source generation. Returned rows and total
must match that source's main-compatible projection exactly. Facets, grouping,
warnings and family status metadata come from the verified same-generation
source, not a mutable current pointer. SQL failures remain errors; the HTTP
resource route reports sanitized 503 responses, never a successful in-memory
fallback.

Every satisfiable scope and every text request is SQL-served (limits 1..10000,
nonnegative offsets, optional family, `query`, `resource_group` and resource-type
filters). Dimensions no row attributes match nothing and `environment` selects OS
and software rows only. SQL never casefolds or strips non-ASCII text, because
`LOWER`/`LTRIM`/`RTRIM` and collation equal Python `strip().casefold()` only for
printable ASCII. SQL answers only what it provably computes as Python does
(subscription keys, binary equality, printable-ASCII text without trailing
spaces); otherwise the adapter reads a bounded, generation-pinned,
subscription-narrowed superset and applies the in-memory service's own helpers
(`text_parity.py`, `scope_predicate.scope_row_matches`, `service.paas_group_dicts`,
`models.group_key`), so results, ordering, totals, facets, group keys and pages
are identical. That read fails closed (sanitized 503) above 50,000 rows, and an
environment scope with no subscription narrowing reads the whole table. Normal
ASCII data keeps the SQL-only path, which adds one cheap per-scope probe for text
SQL cannot mirror. Stored text is assumed publisher-normalized (stripped,
resource types casefolded), as the in-memory ingest enforces. Exact identity
lookup (`get_resource`) and containment are SQL-served for every scope and are
qualified against the same source projection. Only unbounded slicing
(`limit=None`) and unsatisfiable scopes are answered by the in-memory
`InventoryService` (`sql_routing.py` holds the eligibility predicates). Grouped
OS and PaaS collections with `q` or group filters are SQL-served too: the complete
unfiltered groups (PaaS from one SQL aggregate memoized per exact scope, OS from
the verified source) go through the service's own group paging, so facets,
casefold matching, summaries and paging match the in-memory service and a
filtered request costs no more SQL than an unfiltered one. Never drop scope
constraints to use SQL.

Source qualification happens before promotion, not in the API. The publication
job's candidate gate (`publisher_gate.py`) proves the whole candidate generation
(G1 data fidelity against Fabric SQL; G2 served behaviour against the publisher-held
reference, plus metamorphic invariants) and, only when it passes, writes
`generations/<id>/gate-results/passed.json` (`gate_version`, `generation`,
`product_hash`, `mode`, `outcome`). The API reads that single document from the same
`inventory-products` tree as the pointer and receipts (no extra access needed) and
serves a generation only when `outcome` is `passed`, `generation` and `product_hash`
match the pointer's generation and manifest, `gate_version` is at least
`MIN_ATTESTED_GATE_VERSION` (2) and `mode` is `record` or `enforce`. A generation
without a matching attestation (for example a rollback to one promoted before the
gate existed) returns the sanitized 503 and logs
`inventory_generation_unattested generation=<id>`; a served generation logs
`inventory_generation_attested generation=<id> gate_version=<n> mode=<m>` once.
Attestation documents are immutable. If a stale `passed.json` exists (for example a
lower `gate_version`, another mode or a failed outcome) a later successful run does not
rewrite it: after checking the existing marker against the API's admission policy it
writes `gate-results/passed.v<gate_version>.json`, and the API reads the highest
supported versioned marker first, then `passed.json`, serving the first that satisfies
the policy (the run fails before the CAS if none does). A missing `outcome` is accepted
only for legacy `gate_version` 2 documents written before `outcome` existed
(`LEGACY_OUTCOME_FREE_VERSIONS`; delete that clause once every live generation has been
re-gated by a current build); every other version must state `outcome: passed`.
The API still verifies the pointer/manifest/receipt authority (ETag-memoized, 30
seconds) and, once per generation per process, that the five SQL tables have the
manifest's schema and row counts. A generation that is not yet fully visible in SQL,
or not attested, is remembered for 10 seconds so requests do not repeat those checks.
No replica reconciles anything: a cold replica serves as soon as these structural
checks pass. Selected requests run only their page/count queries (aggregates are
memoized for 60 seconds per exact scope).

**Publisher mode, image and rollback are coupled to the API.** Because the API refuses
every generation without a valid attestation, the job must always run `enforce`
(`inventory_publication_gate_mode` accepts only `enforce`; `record` and `off` are refused
by Terraform validation and by the job itself unless the test-only
`AIOPS_INVENTORY_PUBLISHER_GATE_ALLOW_NON_ENFORCING` is set, which no release sets) and
an immutable `inventory_publication_image_digest` (required when the job is enabled;
there is no discovery-image fallback). Out-of-band `az containerapp job update` changes to
the mode or image are drift: re-apply Terraform rather than relying on them. Rolling back
the publisher image or mode alone is unsafe, because an older publisher writes no
attestation (or a lower `gate_version`) and every generation it promotes would return
503. Roll back in this order: the API reader first (to a revision that accepts the
attestations your generations carry), then the publisher image. A pointer rollback target
must carry an attestation the current API accepts: `FabricProductPublisher.rollback`
refuses a target without one (`rollback target is not admissible to the product reader`)
before auditing or moving the pointer. Every generation promoted before the gate existed
needs a successful gated republish, not a rollback.

**Publication outcome signal.** The job prints exactly one terminal JSON line and logs
`inventory_publication_outcome outcome=<o> generation=<id|none> probe=<id|none>`
(warning level unless `success`), then exits non-zero for every non-success outcome:
`pre_cas_rejection` (the gate, admission, visibility or time budget refused the candidate
before the pointer moved: the previous generation still serves; `probe` names the step,
for example `g1.content.resource_observations` or `admission.budget`),
`uncertain_promotion` (a pointer write may or may not have landed: read `current.json`
before retrying), `downstream_failure` (the product was promoted but domain or graph
refresh failed), `acquisition_incomplete`, `blocked` and `failure`. Fields are fixed
identifiers only (no exception text or row data).

**Alerts.** `infra/terraform/alerting.tf` ships Log Analytics scheduled query rules
(workspace-scoped, existing platform action group, created only when platform alerting is
enabled and `enable_inventory_publication_alerts` is true; the job-bound rules also need the
job). Names are `<base>-...`:

| Alert | Severity | Fires when |
| --- | --- | --- |
| `inventory-publication-outcome` | 2 | the job logs any `inventory_publication_outcome outcome=<o>` (warning line) or terminal JSON line with `"outcome": "<o>"` other than `success` |
| `inventory-publication-job-failed` | 2 | the Container Apps system log reports a failed job pod/container (`has a failed container`, `has exited with status Failed`) or `DeadlineExceeded` (covers crashes with no outcome line) |
| `inventory-generation-unattested` | 1 | the API logs `inventory_generation_unattested` (reads return 503 until the generation is attested or the pointer is rolled back) |
| `inventory-publication-stale` | 2 | no terminal JSON line with `"outcome": "success"` within `inventory_publication_staleness_hours`; disabled by default (`0`) while the schedule is parked |

Frequency and window are `inventory_publication_alert_evaluation_minutes` (default 15) and
`inventory_publication_alert_window_minutes` (default 60).

First response: (1) read the outcome line (`outcome`, `generation`, `probe`) in the job's
console logs and the execution status; (2) read
`generations/<id>/gate-results/` (`passed.json` / `passed.v<n>.json`) for the generation;
(3) read `current.json` to see whether the pointer moved (mandatory after
`uncertain_promotion`); `pre_cas_rejection` means the previous generation still serves;
(4) for an unattested generation, either run a successful gated republish or roll the
pointer back to an attested generation, and if a rollback of images is needed follow the
reader-before-publisher order above.

A SQL-configured runtime (Fabric configured, OneLake home) registers no in-memory
inventory provider and never constructs an `InventoryService` or reads the five
datasets into memory. The service remains the publisher gate's reference and the
engine of local, dev and test runtimes.

This is a bounded hybrid reader, not complete SQL-only metadata or scale
qualification. Main preserves both OS and provider observations; the live
selected source yields 132 observations, independently matching actual SQL.
The older serving projection deduplicates overlapping VMs and yields 131
resources; those counts are different contracts, not interchangeable parity
oracles. Connection-only `demo` currently returns zero on legacy and is not
qualified parity. Retire compatibility consumers only after their operations
and scopes genuinely migrate.

Deployment checkpoint (2026-12-01, historical; it predates the stage cut-over, which
now applies whenever Fabric SQL is configured): staged main integration `82b6f441f` passed
full CI `46692499134`; roadmap/runbook receipt `73eae4214` passed CI
`46713869765`. Serving-compatible candidate
`aiops-dev-api--invsql-20261201-02` uses immutable API image
`sha256:ae766c5c4e2339c82cf038b9f6af8a53d40236ce9ebd0b37b60d6d2f03995638`.
After a node-limit-constrained restart and recycle, the fresh candidate passed
the complete authenticated endpoint probe. Its SQL resource page returns the
expected 131 IDs and pinned generation with
`FabricSqlInventoryQueryAdapter` provenance; readiness and retained governance
paths pass. The candidate is healthy and receives 100% ingress. The healthy
`aiops-dev-api--govagg-20261201-01` remains an explicit rollback revision, and
the original rollback revisions are retained.

This live change qualifies subscription-scoped resource pages only.
Connection-only `demo` stays on legacy and zero rows are not qualified parity;
other inventory operations and unsupported connection/business scopes stay
legacy. Do not retire compatibility readers until those consumers migrate and
are qualified.

Ontology-row providers (semantic, network, business context, reachability) read
only the published product (`FabricSyncService.semantic_graph_snapshot`); the
raw-generation compatibility reader and its `AIOPS_ONTOLOGY_ROWS_READER_STAGE`
and `AIOPS_INVENTORY_COMPATIBILITY_READER_MODE` toggles are removed. Drop both
variables from the live API after deploying; they are ignored. A runtime
without Fabric reports those providers as not configured.

## Scheduling

Use the existing AIOps script-only cron framework. Create a wrapper under `$AIOPS_HOME/scripts/fabric-inventory-sync.sh`:

```bash
#!/usr/bin/env bash
set -euo pipefail
cd /absolute/path/to/azure-aiops
uv run aiops-inventory fabric \
  "Sync Azure inventory to OneLake" \
  --config /absolute/path/to/fabric.config.yaml
```

Then register it:

```bash
aiops cron create "every 30m" "" \
  --name fabric-inventory-sync \
  --script fabric-inventory-sync.sh \
  --no-agent \
  --workdir /absolute/path/to/azure-aiops \
  --deliver local
```

## Sources

[1] Microsoft, “Roles in workspaces in Microsoft Fabric.” https://learn.microsoft.com/en-us/fabric/fundamentals/roles-workspaces
