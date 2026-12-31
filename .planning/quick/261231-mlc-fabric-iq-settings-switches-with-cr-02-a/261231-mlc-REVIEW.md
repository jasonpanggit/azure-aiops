---
phase: quick-261231-mlc
reviewed: 2026-12-31T09:59:20Z
depth: standard
files_reviewed: 18
files_reviewed_list:
  - docs/runbooks/copilot-orchestration-rollout.md
  - fabric.config.deploy.yaml
  - infra/terraform/container_apps.tf
  - infra/terraform/variables.tf
  - src/api/routers/mcp.py
  - src/api/runtime.py
  - src/fabric/graph_query_client.py
  - src/intelligence/governance/settings.py
  - src/operations/mcp_server.py
  - src/operations/tools.py
  - tests/phase_03_8/test_rollout.py
  - tests/test_api_runtime.py
  - tests/test_fabric_iq_governance.py
  - tests/test_fabric_iq_graph_query.py
  - tests/test_mcp_protocol.py
  - tests/test_terraform_deployment_bindings.py
  - web/src/components/GovernanceSettingsEditor.test.tsx
  - web/src/components/GovernanceSettingsEditor.tsx
findings:
  critical: 0
  warning: 0
  info: 4
  total: 4
  necessity: 0
status: clean
---

# Quick task 261231-mlc: Code Review Report (IN-08 follow-up)

**Reviewed:** 2026-12-31T09:59:20Z
**Depth:** standard
**Files Reviewed:** 18 (`git diff origin/main...HEAD` at `8e4e53027`)
**Status:** clean (no critical or warning findings; 4 info findings open)

## Summary

I found no critical or warning issue. IN-08 is resolved. IN-04 to IN-07 still apply.

This was a short follow-up. The only commit since the previous pass (`f85c01036`) is `8e4e53027`, which changes three
description strings in `GovernanceSettingsEditor.tsx`. I checked them against `_load_fabric_iq_adapter`, the adapter in
`operations/tools.py` and `OntologyQueryService`, and re-read the branch's changed hunks. I did not repeat the earlier
analysis of the other files.

### IN-08 verdict: resolved

| Description | Behaviour in source | Verdict |
|---|---|---|
| Enrichment: "The other two Fabric IQ switches need this one, and on its own it returns little or nothing. Takes effect on the next request." | With enrichment off, `query` raises before reading the other switches. The switches are read on every call. On its own the projection gets `entity=kind`: `relationships` and `policy` normally match no supported query and are unavailable, and `topology` looks up entities whose name contains "topology". | Accurate |
| Graph: "Answer topology and relationship reads from the Fabric IQ graph. Needs a graph model configured in the deployment." | The graph is used only with this switch on, `FABRIC_IQ_GRAPH_MODEL_ID` set and the kind `topology` or `relationships`. The untrue "otherwise the ontology projection answers" is gone. | Accurate |
| Data Agent: "Ground the other Fabric IQ reads in the Fabric Data Agent. Needs a Data Agent configured in the deployment." | Every read the graph does not take goes to the Data Agent. With no `FABRIC_GOLD_GROUNDING_AGENT_ID`, those reads are unavailable. | Accurate |

Two limits of the wording, neither a finding: "the other" reads means those the graph does not take, so with the graph
off or unconfigured it includes topology and relationship reads; and a failed graph or Data Agent call still falls back
to the projection, marked with `fallback_from` in the adapter's raw result. The projection's `entity=kind` call is
unchanged from `origin/main`; changing it is optional and for the owner to decide.

## Requirements (carried over from the previous pass)

I found no critical or warning issue against the three requirements.

| Requirement | Result |
|---|---|
| Graph reads stay inside the subscription scope; a name matching several resources is not merged | Met for the native graph path. `parse_neighbourhood` drops rows by their own source and refuses to merge distinct sources. The adapter's scope filter drops out-of-scope ARM neighbours. Scopes with other dimensions do not query the graph. |
| The async MCP route does not block the event loop; the call budget holds under concurrency | Met. The dispatcher runs in the threadpool, and the budget is checked and incremented under one lock. |
| Admin-only Settings switches replace the three flags, off by default, no restart, off when unreadable | Met. The existing `PATCH /settings` route requires an unrestricted write grant, the defaults are off, the adapter reads the document on every call, and a failed read turns all three off. No source, Terraform or script reads the old variables. |

`status: clean` here means no critical or warning finding is open, which is how the repository's review gate reads it.

Checks run this pass: `git diff --check origin/main...HEAD` passed. No test suite, lint or type check was run.

Checks the previous pass recorded as run offline at `f85c01036`, not rerun at `8e4e53027`:

- `test_fabric_iq_graph_query.py`, `test_fabric_iq_governance.py`, `test_mcp_protocol.py`, `test_mcp_tools.py`,
  `phase_03_8/test_rollout.py` and `test_terraform_deployment_bindings.py`: 112 passed, 32 xfailed.
- `test_api_runtime.py -k fabric_iq`: 1 passed, 95 deselected.
- ruff on the 12 changed Python files: passed.
- `GovernanceSettingsEditor.test.tsx`: 14 passed. `tsc --noEmit` in `web/`: exit 0.

Not run: the full suite, web lint, `terraform fmt` or `validate`, and anything against Azure or Fabric. Nothing here
shows how the live graph or the deployed Settings page behaves.

## Narrative Findings (AI reviewer)

## Info

IN-04 to IN-07 were left deliberately after an earlier pass. The files they cite are unchanged since the previous pass, so
they still apply.

### IN-04: Readiness reports `fabric_iq` as loaded while it is switched off

**File:** `src/api/runtime.py:3245-3248`
**Issue:** The loader returns an adapter whenever a Fabric runtime exists, so the cached provider report cannot
distinguish "switched off" from available.
**Fix:** If operators rely on that report, document that the switch state is on the Settings page.

### IN-05: The MCP call budget has no concurrency test

**File:** `src/operations/mcp_server.py:283-289`
**Issue:** The lock is correct as written, but no test would catch its removal.
**Fix:** Add a threaded test with a small `MAX_CALLS`.

### IN-06: A cut-off name lookup can still resolve to one resource

**File:** `src/fabric/graph_query_client.py:166-181`, `src/api/runtime.py:3350-3355`
**Issue:** When a page is full and rows remain from one source, the answer names that anchor with `truncated: true` and
no `detail`. Another resource with the same name may be among the rows cut off. Nothing is merged, but the flag does not
say the anchor may not be the only match.
**Fix:** For a name subject whose query page was full, add a `detail` asking for a resource id to confirm the match.

### IN-07: Some returned ARM ids cannot be asked for again

**File:** `src/fabric/graph_query_client.py:34`, `src/fabric/graph_query_client.py:103-110`
**Issue:** `_SUBJECT` rejects parentheses (legal in resource group names) and ids over 256 characters. Such an id can
appear in `ambiguous_resource_ids`, but asking with it falls back to the projection.
**Fix:** If such ids occur in the estate, widen the allowlist with tests that keep quotes and backslashes rejected.

---

_Reviewed: 2026-12-31T09:59:20Z_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
