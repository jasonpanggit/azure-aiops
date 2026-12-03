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

### Deployment bindings

`arg.config.deploy.yaml` and `fabric.config.deploy.yaml` contain
environment-neutral templates. Terraform supplies `AIOPS_DEPLOYMENT_TENANT_ID`
and `AIOPS_DEPLOYMENT_SUBSCRIPTION_ID` from the selected setup inputs and
generates `AIOPS_FABRIC_CONFIG_JSON` from the selected workspace, Lakehouse,
capacity and managed identity. The API and publisher receive different
identity bindings. The template fails closed if runtime bindings are missing;
registered subscription connections retain their own scopes.

When setup bindings are supplied, the medallion API's configured OneLake
fallback validates the Fabric identity, workspace, Lakehouse and platform
subscription before authenticating. The shared Fabric runtime and inventory
publication paths enforce the same bindings before remote authentication or
writes. Role and maintenance helpers validate the default client's identity;
explicitly supplied clients and offline local fixtures remain independent.
The medallion API logs a mismatch and reports platform status as unknown rather
than reading the stale target. If a configured OneLake fallback is needed, a
mismatch returns `provider_unavailable` instead of an empty dataset; verify
the selected setup and runtime bindings before retrying. Activation reports
the safe error code `FABRIC_BINDING_INVALID` for a rejected binding. Capacity
health uses the configured platform subscription, never an arbitrarily selected
inventory subscription. When the effective caller scope excludes the platform
subscription, or its other scope dimensions cannot be established for that
target, capacity, role, maintenance and workspace-link details remain unknown
instead of being queried or exposed.

After a tenant migration, create a separate local service-principal config
from `fabric.service-principal.example.yaml`; do not reuse an old identity or
Data Agent item ID without verifying it in the target tenant. Review any
explicit `ontology_ingestion_source_home` for the target deployment. The
separately managed inventory-publication job also needs the new bindings
before using the neutral templates. Do not start it solely to test this
configuration; publication and Data Agent readiness remain separate gates.
Its image has a publisher-specific entry point; verify that entry point and
the reviewed publication safeguards before replacing it with a standard API
image. The scheduled job entry point is
`python -m intelligence.inventory.publication_cli`: it holds the source lease
through acquisition, publication and any configured graph refresh, and stops
before acquisition when a prior graph refresh remains unresolved or its state
cannot be read. An existing empty state, unrecognized phase or incomplete
terminal receipt is not treated as a missing record; it requires operator
review. It refreshes the graph only after complete publication of a named
source generation. The lease is checked again after staging each graph state
record, immediately before its commit; this is cooperative protection, not
storage-enforced fencing of the graph state.

The local API dispatcher candidate coordinates inventory refresh through a shared
`AIOPS_HOME` lease and persists its start intent before calling ARM. If ARM
returns an asynchronous operation location, the API persists that location and
can resume it after a restart. Execution status is read directly from ARM.
The API refuses a new start when the previous outcome is uncertain or the
identified execution is not yet visible. A scheduled execution occurring near
the same time does not prove which request created it. Investigate an
unresolved start using correlated ARM operation evidence; do not clear or
replace its state merely because the execution list is empty. After operation
recovery, an execution not yet visible returns a conflict rather than a
fabricated running status; retry after ARM exposes the execution.

The scheduled publisher supports `AIOPS_INVENTORY_PUBLICATION_MODE=product`
for inventory acquisition and five-table publication, then invokes the shared
domain-refresh implementation and configured graph refresh under the same
source lease. The CLI defaults to `product`; the legacy full-sync rollback
path remains available only when explicitly selected. Product, broad-domain,
and graph stages run sequentially, and any incomplete stage fails the Job.
When using `AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION`, set
`AIOPS_IDENTITY_SOURCE=inventory` for the publisher. The publisher checks
this combination before starting product publication. In product mode,
inventory acquisition still uses its connection-scoped ARG pipeline; the
domain stage reads identities from the pinned SQL product. The legacy rollback
mode also runs generic ingestion, so its identity-source configuration must be
reviewed separately.
The SQL endpoint omits the inventory product's nested evidence and identity
columns. Publication verifies those fields in the complete persisted Delta
tables, then requires the exact SQL-visible scalar schema and generation row
counts before promoting the product.

The locally implemented independent broad-domain owner is
`python -m fabric.domain_refresh`. It uses `AIOPS_CONFIG_PATH`,
`AIOPS_FABRIC_CONFIG`, and `AIOPS_CONNECTION_HOME`, and the same optional
`AIOPS_GRAPH_REFRESH_WORKSPACE_ID` and `AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID`
settings as the existing Job. It holds the shared source lease, selects a
qualified inventory product and verifies its combined source generation and
per-connection acquisition provenance, refreshes discovery for every active
connection, and writes its
entity-aware replay snapshot under `<source root>/broad-domain-refresh`.
`AIOPS_HOME` owns the Exposure pointer read by the API and prefetch worker;
the connection-registry root may be different. An unavailable source, changed
scope or product pointer, missing retained source, failed publication, or
failed graph refresh fails the run; it never publishes the inventory product.
Set `AIOPS_IDENTITY_SOURCE=inventory` on this owner to read identities from
the qualified, generation-pinned Fabric SQL product rather than acquiring the
generic Resource Graph identity query again. SQL visibility and source
generation must match the pinned inventory product; there is no local fallback
for this path. This workload setting does not change other consumers.
The owner keeps per-connection generations and change watermarks under
`broad-domain-refresh/connections`, separate from shared ingestion and ontology
state. Initial migration requires a verified shared predecessor and retained
data match. For a single active connection without a predecessor, an operator
may explicitly set `AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION` to a retained
combined generation. Its full snapshot, connection, subscription, tenant and
retained-data scope must verify. Tenant scope can be established by a
tenant-bound source status or by a same-run ARG Subscription observation paired
with a complete ResourceContainers status for the bound source generation.
A complete independently proved seven-day ARG change scan must overlap its
source start. Historical rows are retained as snapshot history, not represented
as a proven historical ARG acquisition.
Missing proof, a conflicting shared snapshot or an incomplete scan fails closed.
Terraform passes the optional
`domain_refresh_bootstrap_source_generation` input through to the Job; it
defaults to empty, so a first run without a verified predecessor fails closed.
Set it only to an explicitly reviewed retained generation. The bootstrap path
is not live-verified; do not enable the Job until the selected source and
production behavior have been verified.
The inventory combined manifest binds each acquisition run and manifest hash
to its selected tenant and subscription, without requiring the individual
source generations to remain retained. Products created before this provenance
contract must be refreshed before the independent owner can use them. The
domain source generation records the inventory manifest binding and discovery
source provenance. The standalone `python -m fabric.domain_refresh` entry point is not separately
deployed or live-verified; the scheduled publisher invokes the shared locked
implementation in-process. Do not enable a separate domain-refresh Job or
graph schedule without a coordinated cutover that avoids duplicate writers.
Terraform can create its independent scheduled Job with
`enable_domain_refresh_job`, a reviewed `domain_refresh_image_digest`, the
setup-selected graph workspace and model IDs, and `domain_refresh_schedule`.
The Job is disabled by default; enable it only through a coordinated cutover
that avoids overlapping the existing broad and graph writers.

Set Terraform's `inventory_publication_job_name` to the existing Job in the
selected deployment resource group to enable API-triggered refreshes. The API
uses a dedicated managed identity with Job-scoped start and execution-read
permissions; the shared web and enrichment identity does not receive this
grant. The authenticated refresh endpoint starts the Job and returns an
in-process run ID for polling. The Fabric pipeline definition polls that run
until it succeeds, fails, becomes unavailable, or reaches its timeout. API
restarts or routing to another replica can make the process-local run
unavailable; investigate the Job execution before retrying a start. A
successful Job status alone does not verify the published tables or
downstream outputs.
The inventory product publisher requires Fabric SQL connectivity and ODBC
Driver 18. Before promoting a remote product, it waits up to the configured
`fabric.registration_attempts` for all five staged relations to match their
verified schemas and generation row counts. If they do not, promotion fails
and the previous product remains active.
Inventory refresh and activation build the broad Fabric publisher in publication mode, so
missing Exposure serving tables do not prevent the publisher from repairing
them. API reader construction still requires Exposure SQL readiness.
Configure registry pulls with an attached managed identity that has
registry-scoped pull access rather than relying on registry-admin credentials.
Fabric item discovery rejects malformed pages and repeated continuation
cursors rather than treating an incomplete listing as an empty workspace.
Existing advisory Data Agent definitions are left unchanged unless explicitly
replaced after review; an empty workspace listing is not tenant-wide absence.
Pause other writers during review and replacement because the documented
Data Agent definition API does not provide conditional updates.

Web image builds require `NEXT_PUBLIC_ENTRA_CLIENT_ID`,
`NEXT_PUBLIC_ENTRA_TENANT_ID`, and `NEXT_PUBLIC_ENTRA_API_SCOPE`; the standard
`infra/scripts/build-and-push.sh` reads them from the selected setup file and
checks the CLI and registry subscription. ACR builds archive `HEAD`, not
uncommitted changes. The live
remediation test also requires those settings and `AIOPS_WEB_URL`. It can
trigger real remediation actions and must not be used merely to check tenant
configuration.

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

## Failed-run recovery

1. Run `Show ingestion status` and locate the failed row.
2. Read `metadata_quality_reports` for the same `ingestion_run_id`.
3. Correct source/configuration/permission failures; never edit committed Delta log files manually.
4. Run `Validate inventory data`.
5. Run `Refresh inventory lakehouse`.
6. Confirm a later `completed` state row. Failed state remains as audit history.

Current-state Delta tables compare `resource_id` and `change_version`, skip unchanged snapshots, and overwrite changed snapshots so deletions are reconciled. The ResourceChanges feed merges by change ID. Pre-publication write failures restore prior Delta versions or remove new tables. Failures after catalog/registration commit retain coherent graph tables and record failed state for idempotent external-publication retry.

Before publishing an empty resource projection, the sync checks the live
`bronze_resources` witness. An unreadable Delta log or inaccessible OneLake
filesystem fails the run rather than being treated as an empty bootstrap. The
same check applies when an all-empty primary inventory snapshot would replace
existing inventory tables.

Inventory refresh also stops before publication when ARG reports contradictory
total counts or a total that differs from the rows returned, even when other
verification metadata is missing. A missing usable total remains unverified
rather than being treated as a contradiction; legacy adapters retain their
existing behavior. Neither check proves that multiple pages represent an
atomic provider snapshot.

When a discovery partition fails with no verified last-known-good rows, the
multi-connection refresh can publish the independently acquired inventory but
retains the existing Fabric graph and reports `partial` / `incomplete_source`.
The publication Job exits unsuccessfully in this case; the refresh API reports
a failed run and operators can inspect the Job's summary for details. Stale
partitions with verified retained data can still be published. Integrity checks
detect altered retained data; they do not prove provider completeness.

The publication Job uses a renewable source-root `state/run.lock`. Another
cooperative refresh fails before acquisition while the lease is held. The Job
rechecks its lease before activating combined snapshots and during inventory
and Fabric publication. For Fabric refreshes, it also rechecks active
connection definitions at guarded write boundaries; ordinary health and
sync-status updates do not change the publication scope.
Normal API connection syncs also hold a per-connection renewable ownership
lease from queueing through completion. Orphan reconciliation waits for that
lease and the source lease, and status updates are conditional on the
observed state or run ID. Synchronous refreshes using the compatible service
take the same per-connection lease; they fail instead of overwriting a queued
sync. The transient refresh service does not mark other processes' running
syncs as orphaned. These cooperative checks do not fence writes already in flight
or writers that ignore the lease, and do not make multiple tables atomic.
The Job is the intended inventory writer; older deployed API revisions must
be retired before relying on that ownership.

When a software inventory source is incomplete or its acquisition status is
missing, inventory publication retains an existing Fabric software table
instead of replacing it with a partial snapshot. A missing status is reported
as unavailable, including for a single missing connection. The source status
reports that the table was retained and its source row count describes the
staged acquisition; the inventory API reports the actual visible row count.
Otherwise-ready software sources are marked stale. A missing table can be
initialized with partial observations, and a later complete refresh replaces
it normally. Other inventory tables may still be published; this behavior
does not make the overall publication atomic.

Shared Log Analytics workspaces can contain software observations from other
subscriptions. Acquisition excludes rows outside the connection's subscription
scope. Rows with missing, malformed, or conflicting subscription ownership
make the source incomplete, so prior software observations are retained rather
than replaced.

For publishers that discover ConfigurationData destinations through data
collection rules, an unavailable workspace status means no eligible
destination was found, not necessarily that no Log Analytics workspace exists.
Check the workspace's ChangeTracking solution and data-collection configuration
before enabling software inventory.

## Common failures

| Symptom | Action |
|---|---|
| Workspace/Lakehouse not found | Confirm configured immutable IDs and identity workspace role. |
| 401/403 Fabric REST | Confirm identity, tenant, Fabric API permissions, and workspace role. |
| OneLake 401/403 | Confirm OneLake access and the storage token scope. |
| Table registration timeout | Confirm Delta table is under `Tables/`, inspect `_delta_log`, then check Fabric item provisioning. |
| Data quality failure | Inspect `metadata_quality_reports`; fix missing keys, duplicates, orphans, or subscription mismatch. |
| Delta conflict/transient 429/5xx | The writer retries bounded transient failures; investigate persistent concurrent writers or throttling. |
| State says `started` after interruption | Run refresh. The same source is idempotent; a new completed or failed run is appended. |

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
