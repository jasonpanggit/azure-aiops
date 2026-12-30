---
phase: quick-261230-szu
reviewed: 2026-12-30T17:05:11Z
depth: standard
files_reviewed: 4
files_reviewed_list:
  - src/onboarding/azure_clients.py
  - src/ontology/relationship_builder.py
  - tests/test_azure_clients.py
  - tests/test_relationship_builder.py
findings:
  critical: 0
  warning: 0
  info: 0
  total: 0
  necessity: 0
status: clean
---

# Quick Task 261230-szu: Code Review Report

**Reviewed:** 2026-12-30T17:05:11Z
**Depth:** standard
**Files Reviewed:** 4
**Status:** clean

## Summary

This re-review covers `HEAD` (`bf2717550`). I reviewed the Cost Management code in `azure_clients.py`, the `CostActual`
edge in `relationship_builder.py`, and their tests.

I found no defect beyond the two limitations the owner has accepted. This is an offline result. It does not show that
the live Cost Management API behaves as the code assumes.

## Owner-accepted limitations (not findings)

The previous report raised these as warnings. The owner chose "A. Accept for now and record" on 2026-12-31, and the
task SUMMARY records them under "Accepted limitations". They are in files this task did not change.

- The ontology builder accepts at most 50,000 source rows, cost rows included. A larger run fails the whole
  publication.
- A past charge for a resource group that is no longer in inventory publishes it as an active `ResourceGroup`.

I did not re-measure either one. The SUMMARY says both need fixing before a larger estate is onboarded.

## Notes (not findings)

- **Live assumptions:** these are unconfirmed until an authorized live run: the returned column names, the POST to
  `nextLink`, the retry header names, and returned resource IDs belonging to the queried subscription.
- **Undeclared cost targets:** the builder skips only resource groups. The other entity types without a declared
  `incurs_cost` triple appear to be management groups, assessments, recommendations and network child objects. I know
  of no charge billed to those IDs, but I could not verify this offline.
- **Silver history:** `silver_cost_actuals` is merged, so rows that age out of the 30-day window stay there.
  `bronze_cost_actuals` is overwritten with the current window.
- **Outside this task:** a second local `sync()` over the service test fixture failed with `Append row mutation` on an
  `audit://` key. It failed the same way with cost disabled. I did not investigate it.

## What was run

- `.venv/bin/python -m pytest tests/test_azure_clients.py tests/test_relationship_builder.py tests/test_service.py
  tests/test_arg_transient_retry.py tests/test_identifying_values_guard.py -q` reached 100% with no failures.
- `.venv/bin/python -m ruff check src tests` passed.
- Two successive ingestions and local publications, using the real cost client with a fake HTTP response. I emptied the
  fixture's `audit_events.jsonl` to get past the failure above.
  - A restated amount replaced the old one in bronze and silver.
  - A sliding date window and an empty second result both published.
  - A mixed set published twice. It included negative and zero amounts, a charge with no resource ID, a reservation
    order ID, a subscription ID, a resource group ID, a child ID and a resource group not in inventory.
- Random inputs to the `Retry-After` parsing raised no exception.
- Random links that `_check_next_link` accepted never resolved in `httpx` to another host.

The probes used temporary directories that were removed. The full test suite and web checks were not run. No Azure or
Fabric operation was performed.

---

_Reviewed: 2026-12-30T17:05:11Z_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
