# 0001. Cut over the inventory readers and retire their legacy and staged paths

Status: Accepted. Scope: the Phase 03.7 inventory and ontology reader migration (owner directive).

## Context

During the inventory and ontology reader migration, legacy in-memory readers and a staged shadow/canary machinery coexisted with the new paths. Every legacy path left old behaviour reachable and added code that had to be verified, kept in parity, and eventually removed.

## Decision

For this migration, the owner directed "no old paths, cut over" (recorded in `03.7-RECONCILIATION.md`). The legacy readers were deleted and the reader stage and canary machinery was removed rather than kept as a rollback aid. Safety for the cut-over paths comes from per-generation checks and the publisher gate ([0002](0002-publication-is-decoupled-gated-and-attested.md)) and from rolling back to a previous API revision, not from a code-path flag.

This record does **not** decide that staged migrations, shadow comparisons or rollback options are abolished in general. A future migration decides its own rollout and rollback approach and, where it departs from this one, should record why.

## Consequences

- Phase 03.7 plans 07 (shadow comparison and staged cutover) and 08 (alias and duplicate-write dispositions) are superseded, and plan 12 (legacy baseline capture) is superseded and historical only. The reconciliation document maps plans 03 to 12 to the pull requests that shipped them or to their supersession, with a pointer for plans 13 to 24; it is the authoritative map, and the plan files themselves are restored by the planning-history recovery (R-01).
- Tests that exist only to compare or stage a legacy reader path should not be ported. For example, rollout and shadow-contract tests for the inventory readers target machinery that no longer exists.
- For these readers, rollback means redeploying a previous revision or restoring the previous generation pointer, which has to be rehearsed deliberately; it is not a runtime switch.
- A removed benchmark gate is not a deployment approval. Production still needs the remote publisher, scoped SQL reads, product integrity, verified rollout and rollback, and the applicable approvals.

## Evidence

- Pull requests: #463 (cut over to the published ontology reader and delete legacy readers), #489 (retire the reader stage and canary machinery), #498 and #499 (always select the SQL software reader; serve SQL-routed responses without the in-memory service).
- `.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-RECONCILIATION.md`.
