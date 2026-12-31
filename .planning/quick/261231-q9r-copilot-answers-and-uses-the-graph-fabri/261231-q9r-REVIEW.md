---
phase: quick-261231-q9r
reviewed: 2026-12-31T19:24:00+08:00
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
  critical: 1
  warning: 0
  info: 0
  total: 1
status: issues_found
---

# Quick task 261231-q9r: Code Review Report (final)

## Summary

Both findings from the previous report are fixed. Hyphenated names are kept whole, and restricted callers get no
projection rows. One wrong-subject case remains.

Five Copilot and Fabric IQ Python test files passed (exit 0; `test_api_runtime.py` was not run).

Limits: existing files were read as diffs and related code, not end to end. Web tests, lint, the impeccable detector and
`graphify affected` were not run. No Azure or Fabric calls.

## Narrative Findings (AI reviewer)

## Critical Issues

### CR-01: A resource group named in the question replaces the resource as the graph subject

**File:** `src/operations/investigation.py:214-231` (`_named_resource`), used at `246-248`

**Issue:** A word with a digit wins over an earlier hyphenated name. `what does web-api depend on in rg-prod1?` and
`what does web-api in rg-prod1 depend on?` both plan `fabric_iq_topology` with `subject="rg-prod1"` (run offline).
`web-api` is never looked up.

With the native graph on, `_subject_filter` matches `a.name` on any node label (`src/fabric/graph_query_client.py:103-109`),
and resource groups are nodes with `contains` edges (`src/fabric/dataset_mapper.py:512`). The group's neighbourhood is
then returned as the answer to the question about `web-api`. This graph step is from reading source; it was not run. The
projection path returned no rows for the group in the offline run.

**Fix:** Treat a name that follows a location word as a fallback subject only:

```python
located = re.search(r"\b(in|within|under|resource group)\s+$", question[:match.start()], re.IGNORECASE)
```

Choose among the names that are not located first (digit, then hyphen or underscore), and use a located one only when
there is no other. Add both questions above to `test_copilot_named_resource_plan.py`, expecting `web-api`.

---

_Reviewed: 2026-12-31T19:24:00+08:00_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
