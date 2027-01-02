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

Causes found while planning (2027-01-02), fixed by `03.8-45-PLAN.md`:

- The API queries the graph of `Operational_Context_Ontology_v2`, which has no refresh on record; the publication job
  refreshes the `NewExperience` graph instead.
- Queries follow one link, and `network/subnet` is matched as a literal name.
- The projection answers "dependencies" with application topology only (review WR-01).
- The first call on an Active capacity took 61 s and 77 s against a 30 s timeout.

Found while running `03.8-45` (2027-01-02), after one refresh of the queried graph. A refresh cannot fix these:

- The graph definition binds no node type for cost, Arc server, AKS cluster, patch installation, owner, role
  definition, security alert or risk pattern, and no edge for `loadBalances` or `incurs_cost`: 31 of the 102 active
  relationship shapes (2,523 rows) are unbound. The plan's "all 102 are bound" was wrong.
- Fabric graph caps a string property at 65,535 bytes
  ([limitations](https://learn.microsoft.com/en-us/fabric/graph/limitations)). Three nodes have a longer
  `lineage_json` and are missing: the subscription, the tenant and resource group `aiops-dev-rg`, with their links.
  Fixed in `03.8-45` (owner, 2027-01-02): the per-type tables keep the source ids that fit; `ontology_entities`
  keeps them all. The unbound relationship shapes above are deferred to a follow-up plan (owner, same day).

Measured after deploying `03.8-45` (2027-01-02, `results-graph-v2.json`):

- Completeness on the new questions is 0.48 against 0.80: five of the six incomplete answers need the unbound shapes
  above.
- The environment an application is deployed in ranks behind 25 resource links and is never returned.
- Three-hop topology answers take 21 to 25 s against a 15 s limit.

How to add the missing shapes (read-only check, 2027-01-02): the ontology `Operational_Context_Ontology_v2` already
declares and binds all 108 entity types and 596 relationship shapes. Its graph model `606bbc3e` is a chosen subset
([tutorial](https://learn.microsoft.com/en-us/fabric/iq/ontology/tutorial-3-preview-ontology)). Either update the graph
model definition (keeps the id the API queries; not yet tried on an ontology-managed graph) or pick the types in the
portal (ontology, Manage, Graph; may create a new graph model). Both change Fabric and need the owner's approval.

**Done 2027-01-02 (owner-approved):** the definition of `606bbc3e` was updated through the API, which Fabric accepted,
and refreshed: 50 node types, 103 edge types, counts equal to the tables. The unbound shapes above are closed. Open:

- Ranking: image findings under a registry count as resource links and push its image repositories out; the
  application's environment link is pushed out the same way.
- Types with no table yet (57 entity types, 489 relationship shapes) are not in the graph. The owner wants them
  prebuilt: create the empty tables in publication, generate the graph definition from the code registry, and measure
  the added run time (a run takes about 30 of its 60 minutes).
- Nothing keeps the graph definition in step with the ontology.
