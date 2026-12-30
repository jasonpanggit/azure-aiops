---
phase: quick-261230-szu
reviewed: 2026-12-30T14:05:05Z
depth: standard
files_reviewed: 3
files_reviewed_list:
  - src/onboarding/azure_clients.py
  - tests/test_azure_clients.py
  - .planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-PUBLICATION-REFRESH-2026-12-30.md
findings:
  critical: 0
  warning: 0
  info: 2
  total: 2
  necessity: 0
status: clean
---

# Quick Task 261230-szu: Code Review Report

**Reviewed:** 2026-12-30T14:05:05Z
**Depth:** standard
**Files Reviewed:** 3
**Status:** clean (no critical or warning finding open; two info items)

## Summary

This is a re-review of `HEAD` (`2054760bb`) on diff base `d249f3a05`.

| Previous finding | Result |
|------------------|--------|
| WR-02, missing attribution or currency columns still verified | Closed. With `ResourceId`, `ResourceGroupName`, `ServiceName` or `Currency` renamed or removed, `IngestionService` gives `partial` and no verified scope. |
| IN-02, oversized integer cost escapes per-subscription handling | Closed. With `10**400` or `-10**400` in one of two subscriptions, only that one fails and the other stays verified with its row. |
| IN-01, three grouping clauses | Still open, unchanged (below). |

**No new defect found in the fix:**

- The column check applies only to pages with rows. An empty page is still `healthy-empty`, and a `Cost` column in
  place of `PreTaxCost` is still accepted.
- Empty and null values in the four columns are still accepted, so unattributed costs do not fail a subscription.
- `OverflowError` is caught per subscription, and only its class name is logged.
- The three updated test bodies now use the full six-column shape and keep their assertions.
- The five new test cases fail against the previous commit's client (loaded in memory) and pass on `HEAD`.

**Live assumption:** all six column names are now required, so they must match what Cost Management returns. This
cannot be confirmed offline. A mismatch fails the subscription, and the coverage gate then rejects the generation
(`inventory_coverage.py:575-599`) instead of accepting blank figures. Check the names at the first authorized live run.

**Seen, not raised:** two rows near `1e308` that differ only in ID casing add up to `inf`, because the finite check
runs before rows are combined. This predates `HEAD` and needs amounts no real bill can reach.

**Rest of the diff:** `HEAD` does not change paging, the `nextLink` check, row combining, the retry boundary or the
03.7 record. The record still says fixed offline, not run live.

**Run:** `python3 -m pytest tests/test_azure_clients.py tests/test_service.py tests/test_arg_transient_retry.py
tests/test_identifying_values_guard.py` passed (189 tests) and `python3 -m ruff check src tests` passed. The full suite
and web checks were not run. No Azure or Fabric call was made.

## Info

### IN-01: The request has three grouping clauses; the cited documentation allows two

**File:** `src/onboarding/azure_clients.py:1061-1065`

**Issue:** An earlier review quoted the 2023-11-01 Query Usage page on `grouping`: "Query can have up to 2 group by
clauses". I did not re-fetch that page. The body sends `ResourceId`, `ResourceGroupName` and `ServiceName`. This task
moved the body without changing it. I cannot verify offline whether the service enforces the limit. If it does, every
subscription fails and no cost figures appear despite this fix.

**Fix:** Confirm it at the first authorized live run and record the result. No change is justified by the documentation
alone.

### IN-02: The parser docstring says blank values are refused, but they are accepted

**File:** `src/onboarding/azure_clients.py:1349`

**Issue:** `_cost_page_rows` says it refuses "any value that would be published as zero or blank". `HEAD` requires the
columns, not their values. An empty or null resource ID, resource group, service or currency is published blank with
status `complete`. Accepting them is reasonable for unattributed costs; the wording overstates the guarantee.

**Fix:**

```python
"""Parse one query page, refusing missing columns and unusable costs or dates."""
```

---

_Reviewed: 2026-12-30T14:05:05Z_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
