# Evidence reconciliation

Date: 2026-10-18

## Independent quick-task outcome

The local deployment guard and offline health checker are implemented without
cloud writes or changing any release gate. The semantic builder remains a
scaffold: deployment is intentionally blocked until a structurally supported
candidate can be authored. Unsupported measures, hierarchies and roles are not
silently emitted in incorrect locations. See
`docs/semantic-model-validation.md` for supported structure, snapshot input,
CLI usage, limitations, and exit codes.

This does not backport the newer canonical builder into the dirty shared
checkout, repair a live semantic model, validate DAX/M, or implement scheduled
native drift polling. The checker consumes saved evidence only. Direct
read-only native comparison remains the release owner's separate responsibility.

## Independent evidence populations

| Evidence | What it establishes | What it does not establish |
|----------|---------------------|----------------------------|
| Owner's native reconciliation receipt | Approved native item, complete normalized 230-part definition, 114 bindings, 117 unchanged pinned Delta heads | Exact Defender-to-running-container-to-application traversal; SQL scale qualification; semantic queryability |
| Fresh local SQL readiness after process-scoped OpenSSL fix | Delegated diagnostic connectivity and eight readiness/schema checks | API managed-identity benchmark qualification or generation-bound 100k evidence |
| 185 container-image Gold rows in one generation | Small observed source population | Mixed server/container 100k scale |
| Offline health checker | Structural and supplied-status findings | Live/native bindings, complete scope coverage, release/generation binding |

Native publication is complete as reported and reconciled by its owner. Do not
republish it or revive the superseded approval/feature blocker.

## Prerequisites remain unchanged

A fresh artifact-presence check found:

| Phase | Verification | Missing summaries |
|-------|--------------|-------------------|
| 03.1 | `gaps_found` | None |
| 07 | Absent | None |
| 09 | `human_needed` | 09-10, 09-11 |
| 13 | `gaps_found` | 13-21, 13-22 |
| 11 | Absent | 11-12 |

Phase 03.7 still has no executed plan summaries or verification. Phase 03.8's
dependency hard-stop remains. No table counts, isolated local benchmarks, or
this quick-task completion clear those gates. The active phase remains 03.1.

Fresh source diagnostics found no AKS/Arc cluster in the inspected
subscription, zero rows in the supported Container Insights tables over the
bounded windows, and no exact supported Defender digests/subassessments.
The user's subsequent clarification makes AKS a required platform workload,
not a candidate for removal from acceptance. Their later request to create
a simple one-node AKS is a separate infrastructure task. Cluster creation
alone will not establish exact vulnerability matching or SQL-scale acceptance.

## Local verification

- 97 focused Python checks passed across semantic validation/deployment,
  offline health, medallion health, and generation consumers.
- Ruff check passed for the six touched Python files.
- Required web lint/fix passed; web tests: 62 files, 708 checks passed.
- `git diff --check` passed.

These are results for this checkout, not the newer owner's canonical release
or live acceptance. No branch changes, commits, pushes, native writes,
publisher execution, grants, schedule changes, or inventory pointer updates
were performed as part of this quick task.

## Corrections retained

Initially, the health wrapper passed zero to the shared helper even when a
saved status supplied a nonzero count. It now passes the observed count.
Missing counts remain unknown/null, and degraded quality remains degraded.
Focused regressions cover both distinctions, old observations with fresh
ingestion timestamps, simultaneous conflicts, and failure precedence.
