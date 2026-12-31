---
phase: quick-261231-q9r
reviewed: 2026-12-31T20:51:00+08:00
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
  info: 2
  total: 2
  necessity: 0
status: clean
---

# Quick task 261231-q9r: Code Review Report (HEAD 334b67779)

## Summary

No open Critical or Warning finding. The two Info items below are optional.

The three Info items from the `df5b25608` review are addressed:

- **Lookup scope and skipped words:** the test now goes through `run_investigation` and asserts the exact
  `(scope, word)` pairs. Passing another scope, or removing the skipped words, would change them.
- **Trailing punctuation on a pasted id:** `.);:!]` are stripped. Other wrappers are in IN-01.
- **"Microsoft" subject from a resource id:** the id is removed before subject extraction, and a test covers it.

**Tests:** the six listed Python files ran with `.venv/bin/python -m pytest`: 212 progress dots, no failure or error
markers.

**How the files were read:** each file's `origin/main...HEAD` diff (the two new test files in full), the
`334b67779` diff, and surrounding source for `investigation.py`, `runtime.py`, `copilot.py`, `graph_queries.py` and
`page.tsx`.

**Not run:** web tests, lint, `tsc`, the impeccable detector, `graphify`, other test files, and any Azure or Fabric
call.

Accepted limits (first matching resource, non-inventory entities, 5 candidate words, 10,000 rows) are not findings.

## Narrative Findings (AI reviewer)

## Info

### IN-01: Some wrappers around a pasted resource id still reach the graph subject

**File:** `src/operations/investigation.py:238` (`_RESOURCE_ID`), `:263` (`rstrip`)

**Issue:** Running `_plan` shows that an id wrapped in backticks or `<...>` keeps the trailing `` ` `` or `>`, and
`.../db01/?` keeps the trailing `/`. The graph subject then differs from the resource id. In the other direction,
`dependencies of /subscriptions/s/resourceGroups/rg(prod)` becomes `.../rg(prod`, because `)` is stripped even when it
belongs to the name (Azure resource group names may contain parentheses).

**Fix:** Exclude `` ` ``, `<` and `>` in `_RESOURCE_ID`, strip `/`, and strip `)` only when it has no matching `(`.

### IN-02: A resource id question without graph wording plans only `search`

**File:** `src/operations/investigation.py:251` (`subject`), `:328-329` (`search` fallback)

**Issue:** `what is the impact of /subscriptions/.../virtualMachines/db01` now plans only `search` with the whole
question. That replaces the old wrong subject ("Microsoft"). Where the resource name was the longest capitalized run,
though, the old extraction did pass it to the context tools.

**Fix:** Optionally use the id's last segment as `subject` when the question yields no other one.

---

_Reviewed: 2026-12-31T20:51:00+08:00_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
