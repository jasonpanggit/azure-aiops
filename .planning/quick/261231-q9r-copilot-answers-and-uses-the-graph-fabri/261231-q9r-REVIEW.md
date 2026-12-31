---
phase: quick-261231-q9r
reviewed: 2026-12-31T19:16:00+08:00
depth: standard
files_reviewed: 14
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
  - web/src/components/GovernanceSettingsEditor.tsx
findings:
  critical: 1
  warning: 1
  info: 0
  total: 2
status: issues_found
---

# Quick task 261231-q9r: Code Review Report (re-review)

## Summary

The earlier CR-01 (substring match), WR-01 (thread continuation), WR-02 (no in-scope rows case) and WR-04 (command
words) are fixed. The WR-03 fix introduced a regression in subject extraction, and one scoped disclosure remains for
region scope.

Run: `test_copilot_named_resource_plan.py`, `test_fabric_iq_projection_fallback.py`,
`test_fabric_iq_governance.py`, `test_fabric_iq_graph_query.py` and `test_api_copilot_requests.py` passed. Both findings
were reproduced offline.

Limits:

- Large existing files were read at the changed regions and related code, not end to end.
- Web tests, lint, `tsc`, the impeccable detector and `graphify affected` were not run. No Azure or Fabric calls.
- `necessity-review.md` was not read, so necessity was not assessed.
- The branch is one commit behind `origin/main` (`d66cb29a9`, #674). The `GovernanceSettingsEditor.tsx` difference in
  the two-dot diff comes from that commit; this branch does not change the file (three-dot diff). Not a finding.

## Narrative Findings (AI reviewer)

## Critical Issues

### CR-01: Hyphenated business service and application names are cut, so the wrong subject is looked up

**File:** `src/operations/investigation.py:127-130` (patterns at `175-187`)

**Issue:** `_extract_quoted_or_capitalized` now replaces every "descriptive" word with a comma, including words that are
part of a capitalized name. Reproduced:

| Question | `origin/main` subject | Current subject |
|---|---|---|
| What is the impact on Real-Time Payments? | `Real-Time Payments` | `Payments` |
| Tell me about Self-Service Portal | `Self-Service Portal` | `Portal` |
| Tell me about Cross-Border Payments | not run | `Payments` |
| what is the impact on First-Party Lending? | not run | `Lending` |

`risk_context` and the other subject tools then resolve the shortened name exactly
(`semantic_indexes.py:148-168`). The named service is never looked up: the user gets no match, or another entity's data
if one is called `Payments` or `Portal`. This is a regression.

The same patterns also stop `_named_resource` from recognising resources such as `real-time-api`,
`cross-region-lb` or `self-service-portal`, so those get no graph call although the summary says hyphenated names are
recognised.

**Fix:** Keep a descriptive word that is title-cased and followed by another capitalized word:

```python
def drop(match: re.Match[str]) -> str:
    word = match[0].rstrip(".-")
    titled = word[:1].isupper() and re.match(r"\s+[A-Z]", match.string[match.end():])
    return "," if _is_descriptive(word) and not titled else match[0]

question = _WORD.sub(drop, question)
```

In `_named_resource`, apply the adjective filter only where the word modifies a following noun (as the `plural` check
does), not to a name standing as the object ("what does real-time-api depend on?"). Test both.

## Warnings

### WR-01: A region-scoped caller still gets the relationships of an out-of-region resource

**File:** `src/api/runtime.py:3276-3293`; `src/ontology/graph_queries.py:559-574`

**Issue:** Only the returned rows are filtered by scope; the queried resource is not, and `_application_topology` removes
it from the rows (`applications - roots`). Reproduced with `vm1` in `westus` and `vm2` in `eastus`, both tagged
`application=Payroll`: an `eastus`-scoped query for `vm1` returns `vm2`, while an unknown name is withheld. The caller
learns that the out-of-scope `vm1` exists and is related to `vm2`, and the reply does not say anything was filtered.
The graph path instead judges rows by their source. The new scope test uses a region with no rows, so it misses this.

**Fix:** Require the queried entity itself to be in scope, for example by passing an allow-predicate to `_find` so
out-of-scope roots are dropped before traversal. If that is not wanted, refuse every restricted scope before querying:

```python
if not scope.is_unrestricted():
    raise LookupError(withheld)
```

Add a test with one in-region neighbour of an out-of-region subject.

---

_Reviewed: 2026-12-31T19:16:00+08:00_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
