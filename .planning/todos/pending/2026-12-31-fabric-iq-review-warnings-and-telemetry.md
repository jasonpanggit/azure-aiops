---
created: 2026-12-31
title: Fix Fabric IQ review warnings and add API telemetry export
area: api
resolves_phase: "03.8"
files:
  - src/api/runtime.py
  - src/operations/fabric_iq_metrics.py
---

## Problem

Deferred by the owner when plan 03.8-40 closed. Both must be done before Phase 03.8 closes.

- `03.8-REVIEW.md` WR-01 to WR-04: the projection answers `relationships` with application topology only; a restricted
  caller can tell from `denied` versus `empty` whether a name exists outside their scope; projection results are
  miscounted or not counted; some fallback tests stub a shape that skips the restricted-scope refusal.
- IN-01: the caller cannot see that a native query failed, and two sequential queries can each take 30 s.
- Plan 41 follow-up review WR-06: the MCP Data Agent path sends `Authorized scope: {}` for unrestricted users
  (`runtime.py`), so by the agent's instructions it would fall back every time. Inferred from source; no live client uses
  this path.
- The API has `APPLICATIONINSIGHTS_CONNECTION_STRING` but configures no exporter, so no telemetry reaches Application
  Insights. Plan 40 required graph call events there.

## Plan (2027-01-02)

`03.8-45-PLAN.md` takes WR-01 to WR-04 and IN-01. Telemetry export and the MCP-path WR-06 are not in step 1 and stay
due before the phase closes.

## Solution

Fix WR-01 to WR-04 with tests and re-review. For telemetry, choose and wire an exporter (a new dependency) and confirm
records arrive in dev.
