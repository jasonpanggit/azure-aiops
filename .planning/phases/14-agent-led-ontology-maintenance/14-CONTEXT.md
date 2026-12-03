# Phase 14: Agent-led Ontology Maintenance — Context

Gathered: 2026-10-19
Status: Planning; offline preparation authorized; live acceptance pending

## Source and scope

Actual user direction: “plan and work towards using ontology agent as the autonomous ontology-maintenance mechanism”.

The additional constraints below come from the user's planning request, not from an invented discuss-phase interview. Phase 14 explicitly owns autonomous maintenance beyond Phase 13 discovery/shadow operation and Phase 03.8 native consumption. It does not edit, waive, or retrospectively complete either phase's deferred decisions.

## Decisions

- **D-01 — Authority:** Agent-led evidence and advisory proposals feed deterministic validation, scoped review, and the separate least-privilege fenced publisher. A model never owns truth, identity, scope, scheduling, approval, or write credentials.
- **D-02 — Provider honesty:** Native is the desired primary provider, but supported unattended operation, identity, interface, and structured-output proof are prerequisites. Unsupported native capability must be explicit with a reason and deny before transport. Keep the existing Foundry default; any selected Foundry fallback has Foundry provenance, never native provenance. No fabricated native client, successful no-op, browser cookies, or private UI endpoint.
- **D-03 — First executable slice:** Plan 01 runs offline now: provider-neutral Curator injection and a capability gate; dual-source, exact relationship evidence passes the real parser, policy, durable store, review, and restart/replay; authoritative candidate membership and active pointer do not change.
- **D-04 — Evidence and incrementality:** Replace deterministic-pair-only evidence projection with source-derived candidate discovery and genuine independent corroboration. Persist incremental baselines; test additions, changes, retirements, unresolved and stale inputs, full reconciliation, and restart. Wrappers around one observation do not count as independent evidence.
- **D-05 — Schema separation:** Schema proposals are separately typed and reviewed, bound to target, format, base-definition fingerprint, stable IDs, evidence, and binding diffs. Relationship review never authorizes a schema edit.
- **D-06 — Definition compatibility:** Preserve legacy JSON and new TMDL targets. The original `191c9b47…` must not be blindly retargeted to copy `bb479201-8ab1-4fde-ab6c-9f9a16477115` (recorded 163 TMDL parts). Controlled migration requires preservation, normalized comparison, exclusive-writer conflict handling, predecessor/restore, separate approval, and consumer reconnection evidence.
- **D-07 — Admission:** Implement measured, pair/scope/version-bound deterministic admission, publisher revalidation, independent five-consumer convergence, replay, latency/cost bounds, kill and rollback gates. Preserve Phase 13 hard-shadow defaults and the complete inherited acceptance floor; a test-only release switch is not production activation.
- **D-08 — Prerequisite ownership:** Offline preparation may proceed independently. Live integration and production promotion are hard-gated on passing prerequisite phases and Unified Deployment's accepted corrected-target release. Do not duplicate grants, deploys, copies, definitions, repairs, or probes. Preserve Phase 13 Plans 20→21 and Phase 03.7/03.8 gates.
- **D-09 — Exact environment:** Tenant `262a3a77-7d74-4684-8937-897d98d2a17a`, subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`. Existing environments are not mutated by this planning/preparation authorization. Do not infer the original item's full ID from its prefix.
- **D-10 — Workspace discipline:** Approximately five bounded executable plans, tracer-first; actual file interfaces and runnable tests; reversibility and one-way-door decisions explicit. Planning changes only Phase 14 artifacts, additive AMNT requirements/traceability, and the Phase 14 roadmap section. STATE belongs to the user. No commits, branches, deployment, or subagents in this request.

## Proposed/default design choices — not user quotes

- Reuse `contracts.Curator.propose(run, evidence)` and `OntologyCurator`; inject transport only in tests. No native implementation is claimed while research G14-01/02/03 are closed.
- Keep provider receipt metadata outside the closed `ProposalBatch` document, in durable batch result metadata. Preserve proposal content IDs; bind evaluation/admission separately to provider/model/prompt/schema/policy/definition versions.
- Implement additive local/OneLake-compatible state, not another scheduler, hosted agent, UI, or cloud service.
- Initial evidence adapter: explicit ARG dependency declarations plus Azure Monitor `AppDependencies` observations, resolved to already-authorized Application identities. Proposed opt-in declaration key `aiops.dependencyResourceIds` contains a bounded JSON list of exact target resource IDs; unlike current name-based dependency tags it can exercise a pair absent from deterministic output. Existing exact dependency tags remain readable too. This introduces no automatic tag mutation. Names/hostnames alone cannot create identities or corroboration. Missing telemetry, declaration, exact inventory binding, or independent facts results in review/abstention, not generated support. This is a proposed implementation choice, not a claim those facts exist in the current tenant.
- Definition adapters are publisher-owned, preserve unknown parts, and reject unknown/mixed/unsupported edits. No general-purpose model-authored TMDL execution.
- Add a separately selected Phase 14 maintenance mode; unchanged Phase 13 callers retain their denials. Promotion remains closed without real signed/authorized release evidence.
- Native support remains **NOT ESTABLISHED**, rather than universally impossible. On current evidence the executable unattended branch is explicitly Foundry. A positive native activation requires a documented public operation and an implemented/tested adapter; merely changing a receipt cannot activate an unavailable implementation.

## Deferred Ideas / excluded work

- Phase 03.8's every-page/every-specialist adoption, production remediation, and changes to Phase 03.1 closeout remain outside this phase.
- No replacement of inventory identity authority, orchestration, governance, evidence ledger, or publisher with agent memory or native Act.
- No new hosted scheduler, mass backfill, destructive data conversion, environment repair, or tenant-policy changes.

## Honest completion boundary

Offline plans can be implemented and verified before upstream acceptance. They cannot establish live/native or production readiness. Phase 14 remains pending until the chosen supported provider branch and all live release gates are accepted; an explicit native unsupported result is a correct capability result, not native activation.
