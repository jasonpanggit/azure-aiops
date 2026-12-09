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

Gates are tri-state (`passed`, `failed`, `unmeasured`): deployed qualification
(identical source generation, deployment, Fabric capacity and config identity;
image digest and git sha provenance); five tables with the
`inventory_product` arm measured (5 warmups, 20 measurements); exact totals plus
a nonempty page after offset 10,000 and a generation-pinned complete scan of
the 25,001-row corpus; pointer-only rollback with preserved authorities; and
indistinguishable out-of-scope/absent lookups. There is no legacy baseline or
alias gate; the legacy reader and aliases are retired. The evidence schema is
documented in the script's module docstring.

- `publication.arms.shadow_stage` is optional (the staged shadow reader no
  longer exists in production). When present, the product p95 must be at most
  110% of it (same warmup/measurement minimums). When absent, the product p95 is
  recorded in the gate details as `record_only` with no ratio claim.
- An entirely absent `fabric_scale` or `scope_isolation` section fails by
  default. `--accept-unmeasured fabric_scale,scope_isolation` (only those names;
  anything else exits 2) reports such a gate as `unmeasured`, never `passed`. A
  present but invalid section always fails.
- An `authorized_estate` smaller than 25,001 rows (the live estate has 145
  resources) is accepted only with `"scale_target_met": false` in `fabric_scale`.
  Totals, filtered total, full scan, duplicate and omission checks still run in
  full and the offset-10,000 page may be empty, but the gate is `unmeasured`
  because the 25,001-row/offset-10,000 requirement was not measured. The label
  is rejected for a `deterministic_fabric_corpus` or an `expected_total` of
  25,001 or more.
- The report exposes `passed` (true only with no failed and no unmeasured
  gate), `complete` (true only with nothing unmeasured), `failed_gates` and
  `unmeasured_gates`. Exit status is 0 when no gate failed (a prominent
  `UNMEASURED` line goes to stderr when any gate is unmeasured, so check
  `passed`/`complete` for a full pass), 1 on any failure, 2 for unreadable
  evidence or a bad flag.

### Drill-scoped rollback evidence

The live product pointer is not moved to prove rollback. Instead the real
`FabricProductPublisher.rollback` code may be exercised in an **isolated OneLake
prefix inside the deployed lakehouse** (its own generations), producing a
sanitized `rollback-drill/v1` report. The `rollback` section may cite it with
`"drill_scope": "isolated_prefix"`, which additionally requires:

- `drill_report_digest` (`sha256:<64 hex>` of the drill report),
  `drill_root_kind: "onelake"` (a local-root drill is rejected) and
  `drill_passed: true`;
- the usual `moved` (selector/pointer only) and the six `preserved` categories
  with `before == after` and `deleted == 0`;
- an explicit `preserved.audit_records` entry `{"before": N, "after": M,
  "deleted": 0}` with `M >= N` (rollback may add audit records, never remove
  them).

The drill has its own generations, so its four identity fields must be
well-formed sanitized fingerprints but are **not** required to equal the
identity of the other sections. Without `drill_scope` the section keeps the live
rules (identity must match, counts equal). A drill-evidenced gate is never
live-pointer proof: the report lists it in `drill_scope_gates` (`passed`
semantics are unchanged) and the CLI prints `DRILL-SCOPED: rollback` to stderr.

### Drill-scoped scale evidence

`fabric_scale` may likewise be evidenced by a `scale-drill/v1` run that pushes
the deterministic 25,001-row corpus through the real publisher/read path in an
**isolated OneLake prefix inside the deployed lakehouse** (its own generation).
The section cites it with `"drill_scope": "isolated_prefix"` and additionally
requires `drill_report_digest` (`sha256:<64 hex>`), `drill_root_kind:
"onelake"` (a local root is rejected), `drill_passed: true` and
`corpus_kind: "deterministic_fabric_corpus"`.

Every full-scale requirement is unchanged: `expected_total >= 25001`, exact
unfiltered and filtered totals, a nonempty page at offset >= 10,000, a full
scan pinned to the section's own `source_generation` with no duplicates or
omissions, and ordered-id digest equality. A drill-scoped scale section is
never `unmeasured` and must not carry `scale_target_met` (that label stays
reserved for an undersized `authorized_estate`). Its four identity fields must
be well-formed sanitized fingerprints but, like a rollback drill, are not
required to equal the other sections' identity. When `rollback` and
`fabric_scale` are both drill-scoped, `drill_scope_gates` lists both and the
CLI prints `DRILL-SCOPED: ...` naming each on stderr. Unknown `drill_scope`
values, a missing digest, `drill_passed: false`, a local root and secret-like
keys remain rejected.
