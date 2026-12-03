---
phase: 14-agent-led-ontology-maintenance
plan: "03"
subsystem: ontology-maintenance
tags: [schema-proposals, definition-compatibility, legacy-json, tmdl, offline]
requires: []
provides:
  - Separate advisory schema-proposal envelope, durable review store and local CLI import/review
  - Captured-definition classification, preservation/comparison and offline materialization plans
  - Legacy OntologyPublisher format/target gate before updateDefinition
affects: [14-05, 14-06]
key-files:
  created:
    - src/ontology_discovery/schema_proposals.py
    - src/ontology_discovery/schema_proposal_store.py
    - src/ontology/definition_compatibility.py
    - tests/test_ontology_schema_proposals.py
    - tests/test_ontology_definition_compatibility.py
    - tests/fixtures/ontology_maintenance_definitions.json
  modified:
    - src/ontology_discovery/cli.py
    - src/ontology/ontology_publisher.py
    - tests/test_ontology_fabric_integration.py
requirements: [AMNT-04]
status: complete
actuals:
  tasks: 2
  commits: 0
---

# Phase 14 Plan 03: Schema review and definition compatibility Summary

Closed typed schema proposals reviewed in their own CAS store (base/target/operation-digest bound), plus a captured-definition preservation layer and a publisher gate that denies TMDL/mixed/unknown/wrong-target items before updateDefinition. Offline only; no commits made (per instruction).

## What was built
- **Task 1 (tracer):** `schema_proposals.py` (strict discriminated ops: description_change, declare_entity, declare_relationship, binding_change; no patch/TMDL fields; relationship batches reject), `schema_proposal_store.py` (create-only immutable proposal + append-only review events under `schema-proposals/`; steward authority from trusted local context, `AIOPS_SCHEMA_STEWARDS`, never payload roles; stale revision and base drift deny), CLI `schema-proposal-import` / `schema-proposal-review` (local store roots only; remote URIs rejected; run-once default unchanged).
- **Task 2:** `definition_compatibility.py` (bounded decode, classify, exact fingerprint, normalized projection with documented null/empty elision and opaque TMDL text, stable-ID extraction, fail-closed compare, unexecuted MaterializationPlan with exclusive-writer/pre-write recheck/readback/restore, `native_cas_claimed=False`). `OntologyPublisher.publish` gets the gate (optional `expected_item_id`) before equality/update.

## Verification
- Task 1 command (`test_ontology_schema_proposals.py` + `test_ontology_discovery_coordinator.py`): 28 passed.
- Task 2 command (compatibility + publish durability + fabric integration): 36 passed.
- Combined five suites: 64 passed. New suites alone: 35 passed.
- Scoped Ruff: all checks passed. `git diff --check`: clean.

## Fixture provenance
- `legacy_json`: real local `OntologyPublisher.build_definition` output (synthetic IDs); not a live capture.
- `ontology_tmdl`, default-elided, unknown, mixed: **synthetic**. No sanitized real round-trip capture exists locally; the recorded 163-part `bb479201...` capture is unavailable. Fixture `_provenance` states this.

## Deviations from Plan
1. **[Rule 1/3] Legacy fixture repaired** in `tests/test_ontology_fabric_integration.py::test_failed_definition_update_restores_the_previous_active_graph`: its predecessor was `{"path":"old","payload":"old"}` (undecodable, unknown path). The new gate correctly fails closed on that, so the fixture now uses a valid legacy `definition.json` part. Assertions unchanged.
2. Operation materialization is deliberately narrow: only legacy `binding_change` (documented `sourceTableName`) is planned. Description change, declarations and any TMDL edit are denied as unmodeled, because no documented description field or TMDL serializer is established. Plan allowed this ("unrecognized semantics deny").
3. Repo had substantial unrelated dirt (including a prior-plan edit to `cli.py`); preserved untouched. No STATE/ROADMAP/REQUIREMENTS edits.

## Unpassed live gates (not success)
Full-target (163-part TMDL) capture and preservation, normalized real readback, exclusive-writer proof, predecessor restore, rules/version-history disposition, binding/format migration approval and consumer reconnection remain pending Plan 05. No cloud call, definition write, native agent client, or target swap occurred; the original `191c9b47...` and the TMDL copy remain distinct and untouched.

## Known Stubs
None.

## Self-Check: PASSED
