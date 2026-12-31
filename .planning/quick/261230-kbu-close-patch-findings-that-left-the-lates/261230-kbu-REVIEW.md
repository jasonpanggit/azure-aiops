---
phase: quick-261230-kbu
reviewed: 2026-12-31T10:28:56+08:00
depth: standard
files_reviewed: 10
files_reviewed_list:
  - src/intelligence/vulnerability/exposure_projection.py
  - src/intelligence/vulnerability/exposure_provenance.py
  - src/fabric_pipelines/vulnerability_pipeline.py
  - src/fabric/dataset_mapper.py
  - src/api/exposure_query.py
  - src/onboarding/registry.py
  - src/onboarding/service.py
  - tests/test_aum_provenance_reconciliation.py
  - tests/test_exposure_query_silver_patch_projection.py
  - tests/test_subscription_onboarding.py
findings:
  critical: 0
  warning: 0
  info: 0
  total: 0
  necessity: 0
status: clean
---

# Quick Task 261230-kbu: Code Review Report

**Reviewed:** 2026-12-31T10:28:56+08:00
**Depth:** standard
**Files Reviewed:** 10
**Status:** clean

## Summary

Reviewed at `838393c47`. The previous WR-01 is fixed, and I found no new defect. Since the last review only
`src/api/exposure_query.py` and `tests/test_exposure_query_silver_patch_projection.py` have changed.

## Narrative Findings (AI reviewer)

No findings.

## The WR-01 fix

`_latest_silver_patch_sql` now ends its ranking on `[resource_id]`.

- **Unique enough to settle ties.** A scan row's `resource_id` is the run ID plus a hash of the case-folded source
  record ID (`_patch_snapshot_finding_row`, `_base` in `fabric/dataset_mapper.py`). AUM rows without a source ID are
  rejected in normalization. Rows would share a value only if they came from the same source record.
- **Both readers use it.** The list statements (count, facets, page) and `active_provenance_evidence` build their source
  from this one function.
- **Order independent.** On SQLite, every insertion order of three tied rows with mixed state and severity returned the
  same row, for equal times and for empty times.
- **Test catches a regression.** With the tiebreaker removed in memory, the new SQL test fails.

The choice among tied rows follows a hash. It is repeatable within a scan, but it does not prefer `missing` over
`installation_failed` or the higher severity.

## The rest of the task

| Point | Result |
|---|---|
| Latest attempt per update | `installed` wins an equal time, so a tie can only be between rows that are all installed or all not. The tiebreaker does not change the pending count. |
| Publication rule | `pending_patch_findings` is used by all three publication callers. The SQL orders the same way: unknown time first, newest, then `installed`. |
| Closure on unscanned connections | Replay and Gold provenance both go through `aum_observation_dropped`, on the history and index paths. |
| One active connection per subscription | `add`, `add_many` and reactivation through `save` go through `check_subscription_free`. The limits of that rule are recorded in the SUMMARY. |

## Limits and unverified assumptions

- **Fabric SQL.** No statement was run on a Fabric SQL analytics endpoint. The SQLite tests and probe replace
  `TRY_CONVERT` with a string comparison.
- **KB detail (existing).** Its ranking breaks an installed/pending tie toward pending and sorts an empty time last, so
  in those two cases it can differ from the list and the publication rule. Whether live rows tie across outcomes is
  unknown.
- **Sub-second strings.** The publication rule compares normalized timestamp strings, as the projection does, and the
  SQL compares times. They can differ only for two attempts in the same second where one has no fraction.
- **Assessment time.** "Latest wins" rests on each row's `last_modified`. If live assessment rows have no provider time,
  an earlier install of the same KB could close an update the assessment still lists. I read no live data.
- **Deployment.** The SUMMARY records that the publication follow-up and the API change are not deployed. Its live run
  and replay were not repeated here.

## Run offline

- 31 test files (those that reference the projection, provenance, publication pipeline or exposure query modules, plus
  the three reviewed tests): 952 passed, 1 skipped.
- A wider selection of 130 files did not finish in the time I gave it and I stopped it, so it has no result. The full
  suite was not run.
- `ruff check` on the ten files: passed.
- In-memory SQLite probes only. No source or test file was changed.
- I read the task diffs and the sections of the large files on these paths, not every line of those files.

---

_Reviewed: 2026-12-31T10:28:56+08:00_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
