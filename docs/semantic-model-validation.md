# Semantic-model safety and offline health

`fabric.semantic_definition_validator` checks a conservative Direct Lake
subset before `deploy_semantic_model` makes any Fabric call. Invalid candidates
return `deployment-blocked`, reason `InvalidSemanticModelDefinition`, and
sanitized issue codes/paths. This includes an invalid candidate matching an
existing remote definition; equality is not evidence of correctness.

The existing builder still produces a scaffold without columns or a named
Direct Lake source expression. **It is intentionally no longer deployable
through this API.** This change is a safety gate, not a completed semantic
generator or a repair of an already published semantic model.

## Supported local validation

The definition must contain unique `model.bim`, `definition.pbism`, and
`.platform` InlineBase64 JSON-object parts. Tables need unique names, source
columns, supported data types, and entity partitions bound to nonempty named
model expressions. Relationships must resolve both table and column references.
Names are checked for case-insensitive duplicates.

Measures, hierarchies, security roles and calculated columns are deliberately
unsupported by this narrow path. Nonempty requested measures/hierarchies/roles
are rejected rather than silently dropped. Do not map hierarchies to roles or
assume model-level measures implement table-owned measures.

A successful local report does **not** establish full TOM schema compliance,
valid DAX/M, accurate source columns, Fabric acceptance, live bindings or query
results. Those require a separately validated authoring and deployment path.

## Offline snapshot checker

`fabric.publication_health` performs no authentication, network access, source
queries, or provider writes. Supply a JSON object with:

| Field | Contents |
|-------|----------|
| `definition` | The complete saved semantic-model definition envelope |
| `expected_tables` | Nonempty list of expected semantic table names |
| `source_status` | Saved status rows for those tables |
| `row_counts` | Optional mapping of expected table names to nonnegative counts |
| `expected_ontology_generation` | Optional exact `version:generation-id` annotation binding |

Each status row identifies its table using `source_family` or `table_name` and
contains `status`, `availability`, `quality`, `row_count`, and timezone-aware
`observed_at` and/or `ingested_at` timestamps. `requested_scope` is a mapping
from scope dimensions to string lists; serialized `requested_scope_json` is
also supported. Counts must come from observed evidence, not synthesized rows.

```bash
PYTHONPATH=src .venv/bin/python -m fabric.publication_health \
  --input /path/to/saved-snapshot.json \
  --as-of 2026-10-18T14:00:00Z
```

Without `--as-of`, the checker uses the current UTC time. Default freshness
thresholds reuse `FreshnessSloConfig` from `fabric.medallion_health`; Python
callers may supply that existing configuration and a timezone-aware clock.

It evaluates the latest status separately for every represented scope. A
recently ingested old observation remains stale. Missing evidence, unknown
quality/counts, conflicting simultaneous statuses, naive/future timestamps or
invalid scopes cannot produce a healthy aggregate. A fresh successful
zero-count dataset is distinguishable as `healthy-empty`; a missing count is
not represented as an observed zero.

Latest-row selection is independent of input order. Conflicts are evaluated
only at each scope's newest timestamp: a newer consistent attempt supersedes
older conflicts. Simultaneous conflicting latest rows retain the most severe
availability (for example, a failure cannot be hidden by a tied success) and
report `conflicting_latest_status`. Conflicting or missing latest scope counts
yield a null total unless an explicit observed `row_counts` override is
supplied; the override does not clear the conflict. Duplicate evidence and
reordered or repeated scope values do not double-count rows.

Definition failure or table-set mismatch yields `deployment-blocked`.
Otherwise aggregate precedence is unavailable, failed, stale, degraded,
unknown, healthy. Limits are 5 MiB CLI input, 200 expected tables and 10,000
status rows. CLI exit codes are 0 for healthy, 1 for findings, 2 for invalid
input; invalid input errors do not echo payloads or credentials.

Every report explicitly labels `evidence_mode=offline-snapshot`,
`scope_coverage=not-verified`, `native_publication=not-checked`, and
`live_binding_and_queryability=not-checked`. A healthy supplied snapshot is not
proof of exhaustive scope coverage, generation-qualified evidence, native
ontology reconciliation, or release-gate acceptance.

To detect a saved semantic model built for the wrong ontology generation,
set `expected_ontology_generation` to the independently selected compatibility
alias version and generation ID, for example `v1:generation-one`. Exactly one
`aiops.ontologyGeneration` model annotation must match that complete value.
Missing, duplicate (even identical), or mismatched annotations produce
`deployment-blocked` with a sanitized `ontology_generation_*` reason code.
The report does not echo generation values.

`ontology_generation_binding` is `not-checked` when omitted,
`matched-snapshot` on an exact match, or `blocked`. A snapshot match is not
proof that the corresponding native ontology exists or that live sources and
bindings use that generation; the native and live checks remain `not-checked`.
