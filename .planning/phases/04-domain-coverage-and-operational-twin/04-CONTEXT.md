# Phase 4: Domain Coverage and Operational Twin - Context

- **Gathered:** 2026-12-22
- **Status:** Planning and offline implementation authorized on 2026-12-22; begin implementation only after the outstanding Git integration is verified. Live execution and deployment are not authorized.

<domain>

## Phase boundary

Validate the integrated operator workflow for incident/change correlation, Defender/Policy exposure, vulnerability prioritization, and operational-twin discrepancies. An auditor must be able to replay the evidence snapshot and append-only history behind a historical recommendation, including the relevant graph and source context. Controlled pilot readiness remains Phase 5.

</domain>

<decisions>

## Implementation decisions

- **D-01:** The owner selected **incident/change correlation and historical replay** as the first end-to-end case. Keep the other three cases in scope and plan them after the first case establishes the replay and authorization contract.
- **D-02:** Phase 3 is conditionally closed for implementation only; live UAT remains pending. Preserve the Phase 03.1 entry gates: exact supported digest-to-workload traversal, the qualified 100k benchmark, and canary/rollback evidence.
- **D-03:** Separate offline correctness and regression evidence from live acceptance. The owner authorized planning and offline implementation while Phase 3 live UAT is pending. This does not waive live entry gates, authorize cloud mutations or deployment, or allow self-approval of independent verification.

Research should determine which existing snapshots and audit records already support replay and which gaps require work. Do not select a new persistence or orchestration mechanism until that review.

</decisions>

<canonical_refs>

## Canonical references

- `.planning/ROADMAP.md` — Phase 4 goal, prerequisites, and success criteria.
- `.planning/REQUIREMENTS.md` — PILOT-01 through PILOT-03; PILOT-04 belongs to Phase 5.
- `.planning/STATE.md` — Current checkpoint and outstanding entry gates.
- `.planning/phases/03-safe-remediation-execution/03-CLOSURE.md` — Conditional implementation closeout and remaining live UAT.
- `.planning/phases/03.1-exposure-reliability-and-scale/03.1-20-SUMMARY.md` — Exposure closeout and retained Phase 4 gates.
- `.github/copilot-instructions.md` — Authorization boundaries and independent verification.

</canonical_refs>

<code_context>

## Existing code to assess

- Start with `src/api/routers/situations.py`, `src/api/routers/changes.py`, and `web/src/app/situations/[id]/page.tsx`. Establish whether the existing correlation, timeline, evidence and audit contracts support the chosen tracer without substituting current evidence for historical evidence.
- Assess `src/api/routers/twin.py` and the existing Exposure and twin pages for subsequent cases. Reuse scoped contracts where practical; an existing route is not proof of scenario acceptance.

</code_context>

<deferred>

## Deferred

Phase 5 rollout readiness and failure exercises. Phase 4 live acceptance, deployment, and any cloud mutation remain separately gated.

</deferred>
