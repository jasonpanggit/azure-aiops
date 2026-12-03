---
status: resolved
trigger: "Investigate why Log Analytics coverage remains partial"
created: "2026-09-12T23:04:30+08:00"
updated: "2026-09-13T01:32:14+08:00"
---

## Symptoms

- expected: Installed Software reports Log Analytics source state `ready` with complete authorized workspace coverage.
- actual: Installed Software returned trustworthy rows but reported Log Analytics source state `partial`.
- reproduction: Open the authenticated Inventory page, select Installed Software, and inspect the Log Analytics source status.

## Resolution

root_cause: "Inventory queried every Log Analytics workspace in the subscription. Five unrelated workspaces lacked the `ConfigurationData` table and returned `SEM0100`; only `aiopsdemolaw` was a DCR-backed `Microsoft-ConfigurationData` destination. Separately, the Fabric WebActivity inherited a one-minute timeout and returned HTTP 408, while schedule deployment accumulated seven duplicate disabled hourly schedules."
fix: "Filter workspace discovery to DCR destinations carrying `Microsoft-ConfigurationData`; set the Inventory Refresh WebActivity timeout to ten minutes; reconcile deployment to one enabled hourly schedule and keep six duplicates disabled; run a fresh Inventory publication."
verification:
  local:
    result: pass
    evidence: "64 adjacent tests, 8 focused tests, Ruff, py_compile, and mutation/reversion checks passed."
  production:
    result: pass
    evidence: "API revision `aiops-dev-api--0000306` on digest `sha256:b8a6493bb95c51ddcc1aadb962fbf2a1d00a035a1c76b931ca4ef44b68b68ea3` is Healthy/Ready at 100% traffic with zero restarts. Inventory generation `inventory-activation-bee96cee-0980-4aae-bc8d-732782257e24` completed with five Inventory tables; Fabric publication `f3c99530-0522-4232-84a0-f4696fa351aa` completed with 449 tables."
  pipeline:
    result: pass
    evidence: "Fabric DataPipeline `Inventory Refresh` (`d879af68-e020-4c6f-941e-aa9967544b13`) deploys `TriggerInventoryRefresh` as POST `/api/v1/inventory/refresh` with `httpRequestTimeout: 00:10:00`."
  schedule:
    result: pass
    evidence: "Seven schedules exist: exactly one enabled reconciled hourly UTC schedule (`7309b4ec-0dd5-467c-ac8f-441edb210ab6`, interval 60) and six disabled duplicates."
  live_source:
    result: pass
    evidence: "Authenticated `/api/v1/inventory/software?offset=0&limit=20` returns HTTP 200 with `source_status.logs.state=ready`, `workspace_count=1`, `row_count=38`, empty error, and the fresh generation."
  browser:
    result: pass
    evidence: "Authenticated Inventory UI shows `Log Analytics · ready`, 20/20 visible rows, 38 observations across 12 narrative groups, one deduplicated source label, all five Inventory requests HTTP 200, and zero application console errors."
files_changed:
  - src/intelligence/inventory/sources/arg.py
  - infra/scripts/push_inventory_refresh_pipeline.py
  - tests/test_inventory_provider.py
  - tests/test_inventory_refresh_pipeline_script.py

## Evidence

- timestamp: "2026-09-13T01:32:14+08:00"
  checked: "Unified production rollout and read-only Fabric/API/browser verification"
  found: "The corrected API, pipeline timeout, reconciled schedule, fresh publication, source status, endpoint behavior, and authenticated UI all meet the specified acceptance criteria."
  implication: "Log Analytics partial coverage is resolved end-to-end."
