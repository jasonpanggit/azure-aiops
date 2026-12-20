# Recovery batch R-01: planning history import

This folder records what the planning-history import (recovery batch R-01, 2026-12-20) brought into `main`, what it deliberately left out, and where the left-out material is kept.

## Imported (see `R-01-import-manifest.csv` for every file, action and SHA-256)

| Area | Files | Handling |
|---|---|---|
| Phase 03.7 plans 01 to 12, summaries 01 and 02, research, patterns, validation | 17 | **Byte-identical** to the source. The prerequisite verifier hashes the summary and verification files of the 03.7 and 03.8 phases and, for live evidence, the plan file of each summarized plan, so these files must not be edited. |
| Phase 03.8 Native Fabric IQ Adoption (39 plans plus context, research, spec, coverage, validation) | 45 | **Byte-identical.** Imported as history only; no execution is asserted and none of its plans has a summary. |
| Phase 13.1 Agent-led Ontology Maintenance (formerly Phase 14) | 16 | Renumbered; tenant-specific identifiers redacted. See `.planning/phases/13.1-agent-led-ontology-maintenance/13.1-IDENTITY.md`. |
| Debug notes, quick-task notes, exposure and dashboard sketches | 31 | All non-public identifiers redacted. |
| `APP-UI-REVIEW.md` | 1 | Placed in this folder because GSD does not recognise it in the planning root. |

## Withheld from the repository (kept in the owner's local secure archive)

- `.planning/evidence/aum-publication-recovery/**` (7 JSON evidence files).
- The unsubmitted Phase 13.1 release request and the local live-gate output (2 JSON files).
- A session pause file (`.continue-here.md`).

Decision D-5: historical evidence is preserved locally first and is not uploaded to another repository or cloud storage without owner approval.

## Skipped

- `03.1-27-PLAN.md` already exists on `main` and was not overwritten.
- Three planning documents (`.planning/debug/knowledge-base.md` and two quick-task `VERIFICATION.md` files) are superseded by newer versions on `main` and were not imported; they are therefore not rows in the import manifest, which lists only imported files and the `03.1-27-PLAN.md` skip.

## Reading the imported 03.7 plans correctly

Plans 03 to 12 were delivered out of band, partly under a different design, as pull requests on `main`. `.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-RECONCILIATION.md` maps each plan to what actually shipped; plans 07, 08 and 12 are superseded by the "no old paths, cut over" directive. The absence of summaries for these plans is **not** evidence that the work is undone, and their presence here is **not** evidence that each plan was executed as written.

## Not changed

`.planning/STATE.md` and the existing roadmap entries are untouched. The roadmap gained entries for Phases 03.8 and 13.1 only. Reconciling 03.7, STATE and progress counters is a later, separate step.

Related: `semantic-model-recovery-requirements.md` (owner decision D-3).
