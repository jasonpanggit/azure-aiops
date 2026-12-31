---
quick_id: 261231-mlc
slug: fabric-iq-settings-switches-with-cr-02-a
date: 2026-12-31
---

# Fabric IQ settings switches, with CR-02 and WR-06 fixed first

Owner request: "are there still flags in code? it should be in the settings page so
that we can just turn on and off without redeployment". Chosen scope: the three
Fabric IQ switches, admin-only, off by default, with review finding CR-02 fixed
first. Offline only: no Azure or Fabric action and no deployment.

## Task 1: CR-02 and WR-06

- `src/fabric/graph_query_client.py`, `src/api/runtime.py` (`graph_query`): for a
  restricted scope, drop rows whose source resource is outside it; refuse a name that
  matches more than one resource, naming only in-scope candidates.
- `src/api/routers/mcp.py`: run the dispatcher off the event loop.
- `src/operations/mcp_server.py`: make the call budget check-and-increment atomic.
- Verify: tests with same-named anchors in two subscriptions in both row orders, and
  one that the MCP route does not run the dispatcher on the loop thread.

## Task 2: Settings switches replace the environment flags

- `src/intelligence/governance/settings.py`: `agent_policy` booleans
  `fabric_iq_enrichment_enabled`, `fabric_iq_graph_enabled` and
  `fabric_data_agent_grounding_enabled`, all off.
- `src/api/runtime.py`: read them on every call, from durable settings; all off when
  unreadable. Remove `AIOPS_ENABLE_FABRIC_IQ`, `AIOPS_ENABLE_FABRIC_IQ_GRAPH` and
  `AIOPS_ENABLE_FABRIC_DATA_AGENT_GROUNDING`.
- `web/src/components/GovernanceSettingsEditor.tsx`: a "Fabric IQ" group.
- Terraform: remove `enable_fabric_iq`; add `fabric_iq_graph_model_id` so an apply
  keeps `FABRIC_IQ_GRAPH_MODEL_ID`. `FABRIC_GOLD_GROUNDING_AGENT_ID` is unchanged.
- Docs: `docs/runbooks/copilot-orchestration-rollout.md`.
- Verify: targeted pytest, ruff, the editor's vitest file, lint and type check, and
  `terraform fmt -check` and `validate` where they run offline.

## Out of scope

`AIOPS_ENABLE_FABRIC` and other flags; other 03.7 findings and review files.
