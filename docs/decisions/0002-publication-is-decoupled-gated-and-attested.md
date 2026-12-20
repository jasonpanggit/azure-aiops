# 0002. Publication is decoupled from serving, gated before promotion, and attested

Status: Accepted.

## Context

Serving previously depended on the publisher and each API replica rebuilt and reconciled its own view of the data. That made startup slow, memory-heavy and hard to reason about, and gave no single place that proved a published generation was fit to serve.

## Decision

- A publication job writes generation-scoped products. A publisher gate (introduced record-only in #501, now enforce-only) runs before the active pointer moves: gate G1 checks data fidelity and gate G2 checks served behaviour.
- Only after the gate passes does the publisher write the attestation document `generations/<id>/gate-results/passed.json`. The API serves a generation only when that attestation is present and verifies it. It does not rebuild an in-memory snapshot or reconcile per replica.
- The job's gate mode is enforce; a failed gate leaves the active pointer where it was.
- Readiness waits for the inventory read port to load, so a replica that is not ready never receives inventory traffic.

## Consequences

- A generation that fails the gate is never served, and the failure is observable: the job emits a terminal outcome signal (#506), and Phase 03.7 UAT test 6 records publication failures as observable.
- Attestation documents are immutable, so a stale attestation cannot validate a newer generation.
- The attestation is plain JSON unless signing is enabled; see [0006](0006-attestation-signing-is-off-in-dev.md).

## Evidence

- Pull requests: #501 (publisher gate before promotion), #502 (recover SQL-truncated payloads in G1), #503 (overwrite Delta tables that carry deletion vectors), #504 (serve on the gate attestation and drop API-side reconciliation), #506 (harden the attestation: software bypass, API admission, enforce-only job, markers, deadlines, outcome signal), #517 (hold `/ready` until the inventory read port has loaded).
- `src/intelligence/inventory/publisher_gate.py`, `src/intelligence/inventory/gate_attestation.py`, `src/intelligence/inventory/product_reader.py`.
- Phase 03.7 UAT tests 1, 2, 4 and 6 in `.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-UAT.md`.
