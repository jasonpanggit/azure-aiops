# Architecture decision records

Short records of decisions that shape the Azure AIOps platform, written so a new contributor can see what was decided, why, and where the evidence is. Each record cites merged pull requests, repository files and planning documents. A record states what was decided; it does not authorize any deployment or live change.

| # | Decision | Status |
|---|---|---|
| [0001](0001-cut-over-and-retire-legacy-paths.md) | Cut over the inventory readers and retire their legacy and staged paths (Phase 03.7) | Accepted |
| [0002](0002-publication-is-decoupled-gated-and-attested.md) | Publication is decoupled from serving, gated before promotion, and attested | Accepted |
| [0003](0003-scoped-sql-reads-fail-closed.md) | Inventory reads are scoped in SQL and fail closed | Accepted |
| [0004](0004-copilot-serves-the-compatibility-path.md) | The Copilot serving and evaluated path stays the compatibility path | Accepted |
| [0005](0005-foundry-narration-has-no-tools-and-a-time-budget.md) | Foundry narration runs without tools and within a time budget | Accepted |
| [0006](0006-attestation-signing-is-off-in-dev.md) | Attestation signing is off in development and required before production | Accepted |
| [0007](0007-documented-development-residuals.md) | Two gaps are accepted as documented development residuals | Accepted for development only |
| [0008](0008-development-environment-operating-rules.md) | Development environment operating rules | Accepted |

## Format

Each record has a status, the context, the decision, its consequences, and the evidence. Where a decision came from an owner directive, the record quotes it or points to the document that does. To change a decision, add a new record that supersedes the old one and update the old record's status; do not rewrite history.

## Scope note

These records were assembled from `main`, the Phase 03.7 planning documents (`.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/`), and the project instructions in `.github/copilot-instructions.md`. Where a number comes from a measurement, it is quoted from the document that recorded it. Several planning documents cited here (for example `03.7-UAT.md`, `03.7-RECONCILIATION.md` and `03.7-20-OWNER-APPLY.md`) are restored to `main` by the planning-history recovery, so merge that change before or together with these records.
