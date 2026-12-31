---
quick_id: 261231-mlc
slug: fabric-iq-settings-switches-with-cr-02-a
date: 2026-12-31
status: complete
---

# Summary: Fabric IQ settings switches, with CR-02 and WR-06 fixed

Offline implementation and verification only. Nothing was deployed, and no Azure or
Fabric call or change was made.

## Delivered

- **CR-02:** a restricted caller's graph read drops rows whose source resource is
  outside its subscriptions. A name matching several resources returns their ids and no
  merged relationships. A full 50-row page is reported as truncated.
- **WR-06:** the MCP route runs the dispatcher in a threadpool; the call budget is
  reserved under a lock.
- **Switches:** Settings > Fabric IQ has enrichment, native graph and Data Agent
  grounding. They are off by default, need an unrestricted write grant, are read on
  every call and are off when settings cannot be read. The three `AIOPS_ENABLE_*`
  Fabric IQ variables are no longer read.
- **Terraform:** `enable_fabric_iq` is removed. `fabric_iq_graph_model_id` sets
  `FABRIC_IQ_GRAPH_MODEL_ID` only when non-empty.

Planner and executor agents were not spawned; the main session planned and implemented.
`gsd-code-reviewer` reviewed independently. Its warnings (five in all) were fixed, as
were the switch descriptions; the final `261231-mlc-REVIEW.md` is `clean`.

Enrichment on its own returns little or nothing, because the ontology projection lookup
(unchanged here) is called with the read kind, not the subject. Results need the native
graph or Data Agent grounding.

Left open as review info: readiness reports `fabric_iq` loaded while switched off; no
concurrent call-budget test; a cut-off name lookup can resolve to one resource (flagged
`truncated`); ARM ids with parentheses or over 256 characters cannot be asked for by id.

## Evidence (offline)

- Targeted pytest (13 files, including the Phase 03.8 rollout contracts, which keep
  their expected failures) exit 0; `ruff check src tests` passed.
- Editor and governance page vitest (18 tests), `tsc --noEmit` and web lint passed.
- `terraform fmt -check` passed.

Not run: `terraform validate` (providers not cached), the full suites, Playwright and
any live check.

## Before enabling in an environment

1. Deploy the API and web images.
2. For the native graph, set `fabric_iq_graph_model_id` (or `FABRIC_IQ_GRAPH_MODEL_ID`
   on the app).
3. Turn the switches on in Settings.
