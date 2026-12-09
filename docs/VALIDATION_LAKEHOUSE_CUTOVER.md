# Validation Lakehouse Cutover

The API-triggered onboarding flow can be validated without deleting or modifying
the existing production Fabric tables. Reuse the existing Fabric workspace, but
configure a new lakehouse and ontology by name:

```yaml
fabric:
  auth:
    mode: managed_identity
  workspace_id: "<existing-workspace-id>"
  lakehouse_name: "OperationalContext_Validation"
  create_lakehouse_if_missing: true
  ontology:
    enabled: true
    ontology_name: "Operational_Context_Graph_Validation"
    ontology_id: ""
```

Set `AIOPS_FABRIC_CONFIG` to this operator-managed configuration before running
the API or deploying the ACA revision. The API identity must be allowed to
resolve the workspace, create the validation lakehouse and ontology when they do
not exist, and write Fabric tables.

## Validation sequence

1. Build and push new `aiops-api` and `aiops-web` images to the existing ACR.
2. Deploy new ACA revisions with the same image tag.
3. Open the web Workbench and onboard a test subscription connection.
4. Run **Validate**, then **Sync** from the Connections page.
5. Confirm progress reaches `succeeded` and includes discovery, ontology
   publication, and Fabric table writing.
6. Verify the validation lakehouse contains the expected inventory, domain, and
   ontology tables and representative rows.
7. Run Sync a second time and confirm schemas, row counts, and content hashes
   remain stable.
8. Compare the validation output with the production baseline before scheduling
   any production cutover.

Do not run the lakehouse deletion script as part of this test. Production Fabric
items are retained for rollback and comparison.

## Inventory product cutover evidence

Deployed evidence for the five-table inventory product is checked offline by a
machine-readable validator that consumes sanitized JSON (counts, digests and
fingerprints only; no rows, secrets or raw Azure/Fabric identifiers):

```bash
python scripts/validate_inventory_product_cutover.py evidence.json --output report.json
```

The exit status is nonzero unless every gate passes: deployed qualification
(identical source generation, deployment, Fabric capacity and config identity;
image digest and git sha provenance), five tables with product p95 at most 110%
of the shadow-stage p95 (5 warmups, 20 measurements per arm), exact totals plus
a nonempty page after offset 10,000 and a generation-pinned complete scan of
the 25,001-row corpus, pointer-only rollback with preserved authorities, and
indistinguishable out-of-scope/absent lookups. There is no legacy baseline or
alias gate; the legacy reader and aliases are retired. The evidence schema is
documented in the script's module docstring.
