---
phase: quick-261231-q9r
reviewed: 2026-12-31T19:30:00+08:00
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
  info: 1
  total: 2
  necessity: 0
status: issues_found
---

# Quick task 261231-q9r: Code Review Report (re-review of 7dce1f120)

## Summary

The previous CR-01 is fixed for resource groups. Both reported questions, and the other cases in the new test, now
plan `web-api`. The same defect remains when a subscription is named before its value ("in subscription X").

No regression found:

- The three permitted test files passed (76 tests, no failures).
- Old and new `_named_resource` were compared offline on string literals from `tests/` and `evals/`. Among strings with
  a graph marker, only the four new resource-group cases changed.

Limits: `investigation.py` (planner section and HEAD diff) and the two test files for named resources and projection
fallback were read directly. The other files were read as diffs against `origin/main`. `test_copilot_evaluation.py`
(listed by `graphify affected`), `test_api_runtime.py`, web tests and lint were not run. No Azure or Fabric calls.

## Narrative Findings (AI reviewer)

## Critical Issues

### CR-01: "in subscription X" still replaces the resource as the graph subject

**File:** `src/operations/investigation.py:229-235` (`_named_resource`)

**Issue:** The words accepted before a location include `resource group`, but not `subscription` or `region`. Those two
are recognised only after the name. Run offline:

| Question | Subject |
|---|---|
| `what does web-api depend on in the contoso-prod-001 subscription?` | `web-api` |
| `what does web-api depend on in subscription contoso-prod-001?` | `contoso-prod-001` |
| `what depends on web-api in the subscription contoso-prod-001?` | `contoso-prod-001` |
| `what does web-api depend on in region eastus2?` | `eastus2` |

This happens when the location has a digit and the resource name does not. Subscriptions are graph nodes
(`src/fabric/dataset_mapper.py:452-454`) with names (`:2198`), and the native query matches `a.name` on any label
(`src/fabric/graph_query_client.py:103-109`). The subscription's neighbourhood would therefore answer a question about
`web-api`. That graph step is from reading source; it was not run. It is not a regression: the old code did the same.

**Fix:** Accept the same words before the name as after it:

```python
located = re.search(
    r"\b(in|within|inside|under|resource group|subscription|region)\s+(the\s+)?$",
    question[: match.start()],
    flags=re.IGNORECASE,
) or ...
```

Add the "in subscription" and "in region" questions to `test_a_location_is_not_preferred_over_the_resource`, expecting
`web-api`.

## Info

### IN-01: Rarer phrasings still pick the location (limits of the heuristic)

**File:** `src/operations/investigation.py:217-237`

**Issue:** Run offline, each of these plans a location as the `fabric_iq_topology` subject:

- `... in resource group 'rg-prod1'?` or `in "rg-prod1"` (a quote sits between the location word and the name)
- `... in RG rg-prod1?`
- `... in the resource group named rg-prod1?`
- `... depend on from rg-prod1?`
- `rg-prod1: what does web-api depend on?`
- `... in rg-prod1 and rg-prod2?` (picks `rg-prod2`, which is not marked as a location)
- `what does payroll depend on in rg-prod1?` (`payroll` has no digit or hyphen, so it is not a candidate)

**Fix:** None required. If wanted, allow an optional quote or backtick in the preceding-word pattern and add `rg` to it.

---

_Reviewed: 2026-12-31T19:30:00+08:00_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
