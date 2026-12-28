# Single-connection qualification workstream

Planning only. This workstream does not modify or satisfy the root roadmap,
Phase 03.7, Phase 11, Phase 13, Phase 03.8, or any release gate.

## Phase 1: Offline evidence separation

**Goal:** Plan the smallest offline increment that keeps full evidence
separate and can produce a distinct actual-run candidate receipt without
issuing any live or release authority.
**Requirements:** SCQ-01, SCQ-02, SCQ-03, SCQ-04
**Depends on:** None within this workstream.
**Plans:** 01-01 (conditional draft).

**Success criteria:**
1. An actual isolated fixture run may produce a candidate-linked local
   receipt; test fixtures and syntax validation cannot stand in for that run,
   establish deployment, or credit full-topology isolation.
2. Full and narrow paths reject each other's artifacts, including mixed
   marked data at actual consumers. Full evaluator admission requires
   the complete consistent emitter shape; preserve unmodified emitter
   outputs and full gate semantics. Acceptance does not authenticate origin.
3. Incomplete observations and recognizable incomplete full inputs record
   non-release HOLD. Invalid or revisionless evidence is a pre-token
   input error. Future independent qualification requirements remain intact.
4. An operator must explicitly authorize implementation after independent
   GSD plan-checker and rubber-duck review. Planning grants no implementation.

## Progress

| Phase | Plans Complete | Status |
|---|---:|---|
| 1. Offline evidence separation | 0/1 | Conditional draft; implementation on hold |
