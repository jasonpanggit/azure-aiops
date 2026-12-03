---
phase: 14-agent-led-ontology-maintenance
plan: "02"
subsystem: ontology-discovery
tags: [offline, evidence-projection, incremental, replay, advisory, provenance]

requires:
  - phase: 14-agent-led-ontology-maintenance
    provides: Plan 01 strict parser, provider boundary, hard-shadow policy and durable advisory review
provides:
  - Exact inventory-tag and AppDependencies source facts projected to bounded advisory batches
  - Restart-safe versioned graph baselines, incremental replay and independent full-graph parity
affects: [14-03, 14-04, ontology-discovery, source-qualification]

actuals:
  tokens: 21800
  tasks: 2
  commits: 0

tech-stack:
  added: []
  patterns:
    - exact inventory identity bindings for independent source evidence
    - lineage-keyed baseline persistence with predecessor CAS and full replay authority

key-files:
  created:
    - src/ontology_discovery/evidence_projection.py
    - tests/test_ontology_maintenance_evidence.py
    - tests/test_ontology_maintenance_baselines.py
  modified:
    - src/ontology_discovery/coordinator.py
    - src/ontology_discovery/monitor_evidence.py
    - src/onboarding/monitor_logs.py
    - src/ontology_discovery/runtime.py
    - src/ontology_discovery/store.py
    - src/ontology_discovery/incremental.py
    - tests/test_ontology_discovery_runtime.py
    - tests/test_ontology_discovery_monitor_evidence.py
    - tests/test_ontology_agent_maintenance.py
    - tests/test_ontology_discovery_incremental.py

key-decisions:
  - "Only exact in-scope inventory identities and explicit Monitor bindings can resolve Application endpoints; labels alone never establish identity."
  - "Multiple events from one source remain one source of support; source-generation, freshness and exact origin fingerprints remain explicit."
  - "A committed full graph is the repair authority; partial scans preserve unseen rows and failed dispatch/CAS cannot advance the baseline."
  - "Keep all output advisory under the existing hard-shadow policy; production source qualification remains pending."

requirements-completed: [AMNT-02, AMNT-03]
coverage:
  - id: D1
    description: "Independent exact source facts produce bounded, provenance-preserving advisory candidates without establishing authoritative graph edges."
    requirement: AMNT-02
    verification:
      - kind: unit
        ref: "tests/test_ontology_maintenance_evidence.py"
        status: pass
      - kind: integration
        ref: "tests/test_ontology_agent_maintenance.py#test_dual_source_review_survives_restart_without_authority_change"
        status: pass
    human_judgment: false
  - id: D2
    description: "Versioned committed baselines support restart, incremental replay and independent full-graph parity with failure-safe commits."
    requirement: AMNT-03
    verification:
      - kind: unit
        ref: "tests/test_ontology_maintenance_baselines.py"
        status: pass
      - kind: integration
        ref: "tests/test_ontology_discovery_incremental.py and tests/test_ontology_discovery_runtime.py"
        status: pass
    human_judgment: false
  - id: D3
    description: "Production identity bindings and AppDependencies availability have not been qualified against a tenant."
    verification: []
    human_judgment: true
    rationale: "This execution was explicitly offline; tenant access, bindings, and measurement evidence require approved production qualification."

duration: "unknown (continuation context did not preserve plan start time)"
completed: 2026-10-19
status: complete
---

# Phase 14 Plan 02: Source Evidence and Replay Summary

**Exact inventory declarations and fixed-field AppDependencies observations now feed restart-safe advisory reconciliation with stored baselines and independently reconstructed replay.**

## Performance

- **Duration:** Not measurable across restored execution context; plan start timestamp was not retained.
- **Started:** Unavailable after context restoration.
- **Completed:** 2026-10-19
- **Tasks:** 2
- **Files modified or created for this plan:** 9 implementation/test files, plus this summary (10 total).

## Accomplishments

- Added source projection from the opt-in `aiops.dependencyResourceIds` inventory tag and fixed-field Azure Monitor `AppDependencies` rows. Physical resources resolve only through existing in-scope `member_of` relationships; telemetry role/target labels require unique exact server-supplied inventory bindings.
- Preserved source-system identity, origin fingerprints, provider timestamps, original source generations, batch generation, scope, freshness, expiry and derivation lineage. Duplicate deliveries and repeated observations from one origin do not inflate independent-source support. Missing, stale, ambiguous, synthetic, mismatched or out-of-scope facts remain explicit uncertainty/abstention.
- Added the fixed, bounded AppDependencies Logs query and wired the optional injected source reader through the production advisory processor. The fixed projection excludes arbitrary `Data`, `Name` and `Properties` fields; no live acquisition ran in this execution.
- Added reference-aware batch packing so a candidate and its cited evidence remain together while respecting the existing 50-entity, 200-pair and 40-evidence caps.
- Added versioned durable graph baselines keyed by connection, effective scope and lineage, with integrity checks, restart reads, predecessor CAS and atomic reconciliation/watermark persistence. Incremental replay starts from the committed graph; independent full reconstruction is parity-checked and remains repair authority.
- Partial coverage retains unseen rows and cannot claim a complete baseline. Missing/corrupt/incompatible/drifting baselines select full reconciliation. Failed dispatch, cancellation or stale/concurrent CAS leaves the predecessor baseline unadvanced.
- Preserved Plan 01 parser/provider and hard-shadow behavior: review candidates do not become authoritative graph edges.

## Task Commits

No commits were created, as explicitly directed. The parent workflow owns commits and project-state updates.

## Files Created/Modified

- `src/ontology_discovery/evidence_projection.py` — Exact, source-grounded declaration and telemetry projection.
- `src/onboarding/monitor_logs.py` — Narrow fixed AppDependencies query using the existing query execution boundary.
- `src/ontology_discovery/runtime.py` — Optional source-reader integration, durable source binding, replay and latest-revision lease handling.
- `src/ontology_discovery/store.py` — Versioned baseline persistence, integrity, CAS and restart-safe commit behavior.
- `src/ontology_discovery/incremental.py` — Canonical graph-row hashing, predecessor replay and reference-aware evidence batching.
- `tests/test_ontology_maintenance_evidence.py` — Independent origin, identity ambiguity, stale/unavailable sources, query bounds, production seam and linked batch-cap tests.
- `tests/test_ontology_maintenance_baselines.py` — Restart, delta, partial coverage, dispatch/CAS failure, idempotency, corruption and replay-parity coverage.
- `tests/test_ontology_discovery_runtime.py` — Directly coupled strict-parser and production runtime fixtures.
- `tests/test_ontology_discovery_incremental.py` — Directly coupled complete evidence fixtures and revised full-reconciliation drift expectation.
- `.planning/phases/14-agent-led-ontology-maintenance/14-02-SUMMARY.md` — This execution record.

## Decisions Made

- A telemetry label is not an identity. The emitter resource and AppRoleName binding must resolve to the same exact inventory resource, and Target must resolve independently.
- An AppDependencies row is not corroboration merely because it resembles another wrapper. Source identity is fixed server-side, duplicate telemetry deliveries collapse, and a single source contributes at most one selected fact per exact pair and generation.
- Production uses the connection-scoped Logs client and only queries Log Analytics workspaces linked to in-scope Application Insights components. `AppRoleName` requires an exact `aiops.monitorAppRoleNames` inventory tag on that component, and `Target` requires one exact inventory endpoint match; ambiguity abstains. Local wiring does not prove tenant telemetry availability or live identity configuration.
- The full graph is the repair authority; replay results are independently reconstructed and cannot advance durable state without successful dispatch and predecessor CAS.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Kept source evidence references together when splitting over batch limits**
- **Found during:** Task 1 verification.
- **Issue:** Independent source facts beyond one batch could be separated from the candidate pair that cites them by category-wise slicing.
- **Fix:** Added reference-aware deterministic packing and a regression with 21 connected pairs / 42 evidence records. Each candidate and its cited facts stay in the same bounded batch.
- **Files modified:** `src/ontology_discovery/incremental.py`, `tests/test_ontology_maintenance_evidence.py`.
- **Verification:** Focused linked-batch test and complete combined regression passed.
- **Commit:** None, per user direction.

**2. [Rule 2 - Missing critical] Prevented emitter-label/resource mismatches**
- **Found during:** Task 1 security review.
- **Issue:** A row's `_ResourceId` was checked for inventory presence but could differ from the exact resource bound to `AppRoleName`.
- **Fix:** Abstain with an explicit uncertainty classification unless the exact AppRoleName binding equals the emitting `_ResourceId`.
- **Files modified:** `src/ontology_discovery/evidence_projection.py`.
- **Verification:** Scoped Ruff and combined regression passed.
- **Commit:** None, per user direction.

**3. [Rule 1 - Bug] Collapsed repeated same-source observations without losing independent-source semantics**
- **Found during:** Task 1 fan-out review.
- **Issue:** Retaining every distinct telemetry event for the same pair could overfill the evidence cap and misrepresent repeated observations as additional independent support.
- **Fix:** Select one deterministic fresh/supported source fact per source, pair and generation; keep the chosen exact origin fingerprint and preserve independent-source separation.
- **Files modified:** `src/ontology_discovery/evidence_projection.py`.
- **Verification:** Duplicate-delivery, independent-source and linked-batch regressions passed.
- **Commit:** None, per user direction.

**4. [Rule 3 - Blocking] Fixed seven scoped Ruff findings**
- **Found during:** Task 2 final verification.
- **Issue:** Initial scoped lint reported initialization order, unnecessary timestamp normalization, export ordering, exception type, baseline-key formatting and test-import ordering issues.
- **Fix:** Applied only the directly scoped corrections; no broad formatting pass.
- **Files modified:** `src/ontology_discovery/evidence_projection.py`, `src/ontology_discovery/incremental.py`, `src/ontology_discovery/runtime.py`, `src/ontology_discovery/store.py`, `tests/test_ontology_maintenance_evidence.py`.
- **Verification:** Scoped Ruff passed.
- **Commit:** None, per user direction.

### Coupled Fixture Repairs

- Updated the existing runtime and incremental fixtures to return complete strict-parser documents and use exact source identities, valid freshness and deterministic test times. Updated the drift assertion for the now-required full-reconciliation repair behavior. Parser/policy strictness and test cases were not weakened or skipped.

**Total deviations:** 4 correctness/security/lint fixes, plus directly coupled fixture repairs.
**Impact on plan:** All additions remain within the planned source projection, batching, replay and tests. No unrelated dirty files were changed by this executor; production qualification remains pending.

## Verification Results

| Verification | Result |
|---|---|
| Focused source-only and linked-batch tests | **2 passed** |
| Plan 02 evidence/baseline + Plan 01 maintenance + coupled incremental/runtime suites | **173 passed in 2.60s** |
| Scoped Ruff on 9 Plan 02 implementation/test paths | Passed |
| `git diff --check` | Passed |
| Live tenant/source qualification | Not run, intentionally unavailable/offline |

## Production Qualification Boundary

No production tenant measurement is claimed. Exact tenant inventory bindings, approved AppDependencies availability and telemetry freshness remain pending qualification. The inventory declaration is an opt-in proposed source contract, not a claim that the tag exists in a tenant. No live request, grant, deployment, job start or definition write occurred. The native Foundry hard-shadow capability boundary and technical acceptance gates are unchanged.

## Known Stubs

None found that prevent the offline Plan 02 goal. Production source availability and tenant identity binding are qualification prerequisites, not simulated success or an implementation stub.

## Next Phase Readiness

The offline evidence-to-review and restart/replay paths are covered by passing regressions. Production source qualification and any decision to change advisory authority remain separate gated work; this plan does not open either gate.

## Self-Check: PASSED

- The nine implementation/test paths and this summary exist.
- The combined verification reported 173 passing tests; scoped Ruff and `git diff --check` passed.
- No commit existence checks apply: commits were explicitly prohibited by the user.
- `STATE.md`, `ROADMAP.md`, `REQUIREMENTS.md`, unrelated dirty files and Plan 01/runtime changes outside this scope were not intentionally edited by this executor.

## Continuation Verification

- Wired the production default to reuse the subscription connection's existing Logs client, querying only linked in-scope workspaces. Role and target bindings remain exact inventory matches; ambiguous or absent matches abstain.
- Fixed two coordinator edge cases exposed by the real-composition tests: renewals no longer revise a healthy lease unnecessarily, and each provider result is rechecked against current run ownership, generation, cancellation and deadline before wave acknowledgement. Atomic acknowledgement races are reclassified from the latest run state.
- Tightened inventory scope validation so a supplied subscription field that conflicts with the ARM resource ID cannot authorize a workspace query or target alias.
- Verification: focused Monitor/runtime, maintenance, coordinator and store suites passed; scoped Ruff and whitespace checks passed.
- This remains local/offline verification. It does not qualify tenant workspace links, inventory tags, telemetry freshness or live end-to-end behavior.

---
*Phase: 14-agent-led-ontology-maintenance*
*Completed: 2026-10-19*
