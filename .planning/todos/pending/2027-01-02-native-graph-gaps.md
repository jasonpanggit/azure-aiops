---
title: Native graph gaps found in the plan 43 comparison
created: 2027-01-02
source: .planning/phases/03.8-native-fabric-iq-adoption/03.8-43-SUMMARY.md
---

The native graph is on in dev by owner decision although it failed the plan 43 thresholds. Evidence is in
`.planning/eval/data-agent-grounding/comparison.json`.

- `AzureBastionSubnet` is active in `ontology_relationships` but the graph does not return it, and the graph returns
  rows the table no longer has. Check how the graph model is refreshed.
- A subject written as `network/subnet` returns nothing.
- A neighbourhood is one link, so a network path is not reached.
- The first calls after a capacity resume took 30 to 37 seconds; one timed out.
- The projection fallback returned no relationships for any of the 11 questions. The cause was not investigated.
