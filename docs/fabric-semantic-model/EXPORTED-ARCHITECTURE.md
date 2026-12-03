# AIOps Fabric semantic model

> **Historical export:** This document and `exported-resources.json` describe a
> previous tenant and workspace. Their identifiers do not match the current
> Terraform state. Preserve the export as evidence; do not use its IDs for
> deployment or import. Verify the current setup, Terraform state, and live
> Fabric item separately.

At the time of export, `aiops_semantic_model` was a Direct Lake semantic model
in the Terraform-managed `aiops-dev-ops` workspace. It read the
`operational_context_graph_v2` Lakehouse through OneLake and was tracked at
`fabric_semantic_model.aiops[0]` in the historical state.

## Dependency path

```text
Fabric workspace: aiops-dev-ops
  -> Lakehouse: operational_context_graph_v2
    -> Semantic model: aiops_semantic_model
```

The exported model definition is TMDL. The Fabric export has 477 parts;
Terraform manages the 476 provider-supported parts under
`infra/terraform/fabric/semantic_models/aiops_semantic_model`. Fabric's
`.platform` Git-integration metadata is excluded because the Fabric provider
does not accept it as a semantic-model definition part.
The copied definition's Direct Lake source is parameterized from the selected
Terraform workspace and Lakehouse; that does not verify the current model or
qualify the exported table definitions for a new deployment.

## Adoption controls

- The imported item was destroy-protected.
- Definition and format changes were ignored during the adoption phase because
  the Fabric provider does not hydrate these fields when importing an existing
  semantic model.
- Removing the lifecycle ignores is the explicit cutover to Terraform-managed
  definition publication and must follow semantic-evolution review.
- No Azure Verified Module applies to Fabric semantic-model items. The
  first-party `microsoft/fabric` provider resource is used directly.

## Configuration review

The exported model was a physical Direct Lake bootstrap rather than a curated
AIOps semantic layer:

- 472 visible Direct Lake tables: 18 Bronze, 30 Silver, 8 Gold, 399 ontology,
  9 metadata, and 8 other tables.
- No tables are hidden and no table descriptions are defined.
- No semantic relationships, measures, or hierarchies are defined.
- 470 common timestamp columns are represented as strings.
- Bronze ingestion tables, metadata internals, and type-specific ontology
  relationship tables are exposed directly to report and Data Agent consumers.

Before definition-management cutover, the governed semantic-evolution workflow
should hide technical tables, select Gold and curated ontology projections,
establish reviewed relationships, type timestamps correctly, and add approved
AIOps measures, hierarchies, descriptions, and synonyms.
