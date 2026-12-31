---
phase: quick-261230-szu
plan: 01
subsystem: onboarding
tags: [cost-management, ingestion, pagination, retry]
status: complete
requires: []
provides:
  - AzureCostManagementClient.query_actual_costs_with_status
affects: [inventory publication cost coverage]
key-files:
  created: []
  modified:
    - src/onboarding/azure_clients.py
    - tests/test_azure_clients.py
    - .planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-PUBLICATION-REFRESH-2026-12-30.md
key-decisions:
  - A subscription's cost scope is complete only when every response page was read and valid; otherwise its rows are discarded.
  - A nextLink is followed only on the Cost Management endpoint host and that subscription's query path.
requirements-completed: [QUICK-261230-szu]
actuals:
  tokens: 7411
  tasks: 2
  commits: 2
commits: 2
plan_head_before: d249f3a056f9ca666f39bf3fddd3dc6f5c55ab4e
plan_head_after: b8656ea98ab18ab3b0a42b8499c81c3acd5232de
completed: 2026-12-30
---

# Quick Task 261230-szu: Fix cost figures dropped on inventory publication Summary

**Ingestion now gets cost rows and per-subscription completion evidence from the real Cost Management client, with nextLink paging and an uncapped retry boundary. Verified offline only.**

## Cause

`CostActualsSource.fetch_with_status` called `query_actual_costs_with_status`, which did not exist.
`_fetch_cost_actuals` caught the `AttributeError` and recorded status `unavailable` with no rows.

## Commits

| Task | Commit | Content |
|------|--------|---------|
| 1 | `b6ea5ae38` | Status-returning query; `query_actual_costs` delegates to it; ingestion seam test |
| 2 | `b8656ea98` | Paging, failed scopes, retry boundary, unsafe-link checks, 03.7 open item 2 |

`CostActualsSource`, `ingestion_service.py` and `inventory_coverage.py` were not changed.

## Verification run

Baseline on the unchanged tree:

- `python3 -m pytest tests/test_azure_clients.py tests/test_service.py tests/test_arg_transient_retry.py -q`: 111 passed.
- `python3 -m ruff check src tests`: passed.

Task 1:

- Seam test on unchanged source, `python3 -m pytest tests/test_azure_clients.py -q -k real_cost_source`: failed,
  `assert 'unavailable' == 'complete'`, with the `AttributeError` above in the captured log.
- After the fix, the baseline pytest command: 112 passed. Ruff passed after moving one test import (first run
  reported I001).
- Tracer gate: the same commands re-run after the commit, both passed.

Task 2:

- New tests before implementation, `python3 -m pytest tests/test_azure_clients.py -q -k "cost_query"`: 33 test cases
  failed.
- `python3 -m pytest tests/test_azure_clients.py tests/test_service.py tests/test_arg_transient_retry.py tests/test_identifying_values_guard.py -q`:
  170 passed (run again after the record edit).
- `python3 -m ruff check src tests`: passed.

The full test suite and web checks were not run.

## Deviations from Plan

No change to the planned behavior or files.

Process: the `tdd="true"` tasks have one `fix(261230-szu)` commit each, as the plan and dispatch require, so there is
no separate `test(...)` RED commit. RED was observed from pytest output (above). No `.gsd/tdd-evidence` record was
written and `check tdd-red-evidence` was not run. `workflow.tdd_mode` is not set in `.planning/config.json`.

## TDD Gate Compliance

No `test(261230-szu)` commit precedes the two `fix` commits. See the deviation above.

## Not proven

- No live run, Azure or Fabric call, publication run, deployment, push or pull request. The published publication job
  image does not contain the fix.
- That Cost Management expects a POST with the original body for `nextLink` is an assumption that cannot be checked
  offline. It is marked with a comment in `_query_subscription`.
- CostActual rows have not reached Fabric through this path live, so their effect on publication size and time is
  unobserved.

## Observations for review (not changed)

- `properties.columns` is not validated; the plan's list of scope failures does not include it. A page with rows but
  no columns would yield rows with cost 0 and a blank usage date while the scope is recorded complete. From reading
  `inventory_coverage.py`, the blank date would fail `cost_coverage_row_window_invalid`; this was not tested.
- The client keeps `nextLink` out of its own log and exception text. The `httpx` library logs request URLs at INFO.
  The publication job entry point (`publication_cli.py`) leaves third-party loggers at WARNING; other entry points
  were not checked for this.

## Known Stubs

None.

## Pending

Independent review by a separate `gsd-code-reviewer` run writing `261230-szu-REVIEW.md`. STATE.md, ROADMAP.md and the
planning documents were not committed by the executor.

## Review follow-up (orchestrator, supersedes the observations and pending items above)

- CR-01 and WR-01 (`5cbac0d5a`): columns, row length, cost and usage date are now validated; rows differing only in
  resource ID or group casing are added together; exact repeats and mixed currencies fail the subscription.
- WR-02 and IN-02 (follow-up commit): `ResourceId`, `ResourceGroupName`, `ServiceName` and `Currency` columns are
  required when a page has rows; an oversized cost fails only its subscription.
- Older retry fixtures that returned only cost and date columns now use the full response shape; their assertions are
  unchanged.
- The published Cost Management documentation allows two grouping clauses and the request sent three (review IN-01,
  predates this task). The owner chose to fix it before merging: the request now groups by `ResourceId` and
  `ServiceName`, and the resource group is read from the resource ID. A charge with no resource ID has no resource
  group. Column names and the `nextLink` request are still unconfirmed until a live run.
- Review of that change found two more problems, also fixed: the group is lowercased so a change of ID casing cannot
  double-count a charge, and a charge billed to a resource group gets no `incurs_cost` edge, which the ontology does
  not declare and which would have failed the whole publication.

## Confirmed live, 2026-12-31

Run `aiops-dev-inventory-publication-povu473` (image built from `17ac116e6`) succeeded. `silver_cost_actuals` holds
5,196 rows from 21 September to 30 December, USD, with no repeated day, resource and service. Not checked: cost
figures in the API or web; the API's cost summary reports Advisor savings, not actual spend. The `nextLink` request
is still untested, because the query fit on one page.

## Accepted limitations (owner, 2026-12-31)

The re-review found two downstream limits, in files this task did not change, that apply now that cost rows reach
publication. The owner accepted both for now; they need fixing before a larger estate is onboarded.

- The ontology builder accepts at most 50,000 source rows, cost rows included, and a larger run fails the whole
  publication. The reviewer measured 45,000 cost rows publishing and 51,000 failing.
- A past charge for a resource group that is no longer in inventory publishes it as an active `ResourceGroup`.

## Self-Check: PASSED

Commits `b6ea5ae38` and `b8656ea98` are ancestors of HEAD, the three modified files and this summary exist, and
`uv.lock` is unchanged.
