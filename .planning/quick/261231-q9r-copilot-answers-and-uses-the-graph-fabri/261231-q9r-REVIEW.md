---
phase: quick-261231-q9r
reviewed: 2026-12-31T22:11:00+08:00
depth: standard
files_reviewed: 13
files_reviewed_list:
  - src/api/routers/copilot.py
  - src/api/runtime.py
  - src/fabric/sync_service.py
  - src/ontology/graph_queries.py
  - src/operations/investigation.py
  - tests/test_api_copilot_requests.py
  - tests/test_api_runtime.py
  - tests/test_copilot_named_resource_plan.py
  - tests/test_fabric_iq_governance.py
  - tests/test_fabric_iq_graph_query.py
  - tests/test_fabric_iq_projection_fallback.py
  - web/src/app/copilot/page.test.tsx
  - web/src/app/copilot/page.tsx
findings:
  critical: 0
  warning: 0
  info: 3
  total: 3
  necessity: 0
status: clean
---

# Quick task 261231-q9r: Code Review Report (HEAD 6acb37049)

## Summary

No open Critical or Warning finding. The three Info items below are optional.

Since the last clean review (334b67779), only `investigation.py` and `test_copilot_named_resource_plan.py` differ
among the 13 task files. The change pages the resource-name lookup.

**Paging check:**

- **Termination:** a pass either returns or adds `len(rows) > 0` to `offset`. It returns on an empty page or when
  `offset >= total`, so a finite `total` bounds the loop.
- **In-memory port** (`read_port.py`, `InventoryReadPort.list_resources`): `total` is the filtered count before
  slicing, and rows are sorted before `rows[offset:offset + limit]`. Offsets are consistent.
- **SQL ports** (`product_reader.py`, `query_adapter.py`): `total` is the filtered count. A page whose length does not
  match `total` and `offset` raises `InventoryQueryUnavailableError`, so short pages are not accepted silently. SQL
  orders by `_LISTING_ORDER`.
- **Bounds:** page size 1,000 is within the SQL eligibility and `_validate_page` range of 1 to 10,000.
- **Errors:** `InventoryQueryUnavailableError` is a `RuntimeError`, which `find_resource` catches and reports as a
  warning.
- **Test:** the new test puts the exact name at index 1,500, so a single page of 1,000 would miss it.

**Cost:** one call per page per looked-up word, with at most 5 words. It stops early on an exact match. See IN-03.

**Tests:** `tests/test_copilot_named_resource_plan.py`, `tests/test_inventory_consumer_guards.py` and
`tests/test_api_copilot_requests.py` ran with `.venv/bin/python -m pytest -q`; the run reached 100% with no failure
or error.

**How the files were read:** the two Python test files for the planner and projection fallback in full; the other
files through their `origin/main...HEAD` diff, plus surrounding source for the lookup, the read ports and the
compatibility response mapping.

**Not run:** web tests, lint, `tsc`, the impeccable detector, other test files, and any Azure or Fabric call.
`graphify affected` found no unique node for `_inventory_name` or `_inventory_resource`; callers were checked with
code search.

Accepted limits (first matching resource, non-inventory entities, 5 looked-up words) are not findings.

## Narrative Findings (AI reviewer)

## Info

### IN-01: Some wrappers around a pasted resource id still reach the graph subject

**File:** `src/operations/investigation.py:251` (`_RESOURCE_ID`), `:276` (`rstrip`)

**Issue:** An id wrapped in backticks or `<...>` keeps the trailing `` ` `` or `>`, and `.../db01/?` keeps the trailing
`/`. In the other direction, `.../resourceGroups/rg(prod)` loses its closing `)`, which belongs to the name.

**Fix:** Exclude `` ` ``, `<` and `>` in `_RESOURCE_ID`, strip `/`, and strip `)` only when it has no matching `(`.

### IN-02: A resource id question without graph wording plans only `search`

**File:** `src/operations/investigation.py:264` (`subject`), `:342` (`search` fallback)

**Issue:** For `what is the impact of /subscriptions/.../virtualMachines/db01`, the id is removed before subject
extraction, so no context tool gets a subject.

**Fix:** Optionally use the id's last segment as `subject` when the question yields no other one.

### IN-03: A broad word reads many pages, and pages are not pinned to one generation

**File:** `src/operations/investigation.py:219-230` (`_inventory_name`)

**Issue:** `query` also matches `resource_id` and `resource_type`, so a word such as `compute` or `network` can match
much of the estate. If no resource has that exact name, every page is read. Each in-memory page call rebuilds, filters
and sorts the scoped listing; SQL Python-matching fallbacks reread the generation per page. Separately, the served SQL
port resolves the active generation on each call. A publication between two pages can shift offsets and skip the exact
name, in which case the graph is not queried for that turn. A wrong resource cannot be returned, because the name must
match exactly.

**Fix:** None required for this task. If the read contract gains an exact-name filter, use it and drop the loop.

---

_Reviewed: 2026-12-31T22:11:00+08:00_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
