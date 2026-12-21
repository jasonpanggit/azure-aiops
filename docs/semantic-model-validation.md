# Semantic-model offline validation

The local `fabric.semantic_definition_validator` checks a conservative
Direct Lake subset. It requires unique `model.bim`, `definition.pbism`, and
`.platform` InlineBase64 JSON-object parts, but only checks that the latter
two decode to objects, not that their contents are valid. Tables need uniquely
named source columns, supported data types and entity partitions bound to
named, nonempty model expressions. Relationships must reference existing
tables and columns. The checker rejects nonempty model-level measures,
hierarchies and roles, table-level measures and hierarchies, and calculated
columns. It is not a comprehensive schema or security-role validator.

**This is not a deployment gate.** `deploy_semantic_model` does not invoke this
validator before calling Fabric. The default builder invocation used by
`deploy_semantic_model` produces a scaffold without the columns and named
source expressions required by the validator. Although the builder accepts
column metadata, it still does not produce a named source expression or bind
partitions to one. Do not treat the scaffold as a validated deployable model,
or assume an unchanged remote definition is valid. Integrating a gate requires
a compatible builder and independent review; do not disable validation to make
it pass.

A successful local report is not proof of full TOM schema compliance, correct
source columns, Fabric acceptance, live bindings or query results.

## Builder compatibility

The builder's existing metadata contract accepts relationship objects such as
`{"name": "...", "from": "...", "to": "..."}`. The validator instead
requires `fromTable`, `fromColumn`, `toTable` and `toColumn` to resolve against
the model. The builder also places hierarchies in model-level `roles` and
measures at model level, which this validator rejects. Replacing these
representations or making validation mandatory would change existing behavior.

The historical TMDL export demonstrates an entity partition with an
`expressionSource`, but it is a separate 476-part definition and does not
establish the correct source binding or current column schema for a new JSON
model. Some current Gold schemas include list-valued columns, for which the
local validator has no supported type. A source-backed model needs a
revision-pinned published Gold contract, reviewed supported column/type and
metadata mappings, and a documented source-expression and binding contract.
The historical export alone cannot supply those decisions. This is an offline
design prerequisite, not authorization for a live comparison or deployment.

The historical architecture document described a physical bootstrap exposing
technical ingestion, metadata and ontology tables alongside curated tables,
with many timestamps represented as strings. Treat that description as
historical context, not a validated inventory of the current model. A curated
analytical model should review table visibility, timestamp types and semantic
metadata against current source contracts; visibility alone is not access
control. See the [analytical design](FABRIC_ENHANCEMENT_PLAN.md#6-analytical-semantic-model-design).

## Offline candidate assembly

`fabric.semantic_model_candidate.build_semantic_model_candidate` is an opt-in
offline path. It takes caller-supplied table names, column metadata, a nonempty
named source expression and optional generation/alias information. It binds
each partition to that expression and runs the local structural validator;
structural rejection raises `ValueError`. It does not derive or verify source
schemas or bindings. The validator's unsupported metadata and type
restrictions still apply.

This candidate path is separate from `deploy_semantic_model`: it neither
deploys nor changes the default deployment scaffold or adds a deployment gate.
Local validation does not establish source authority, access, Fabric
acceptance, or queryability.

## Checking a saved snapshot

`fabric.publication_health` inspects supplied evidence offline; it does not
authenticate, query sources or write to a provider. The input JSON object
contains:

| Field | Contents |
| --- | --- |
| `definition` | Saved semantic-model definition envelope |
| `expected_tables` | Nonempty list of expected table names |
| `source_status` | Saved status rows for those tables |
| `row_counts` | Optional mapping from table names to observed nonnegative counts |
| `expected_ontology_generation` | Optional exact `version:generation-id` annotation binding |

Status rows identify a table by `source_family` or `table_name` and contain
status, availability, quality, row count and timezone-aware observation or
ingestion timestamps (the checker also accepts `timestamp` as a fallback).
`requested_scope` is a mapping of dimensions to string lists; serialized
`requested_scope_json` is also supported. Use observed evidence, not invented
counts.

```bash
PYTHONPATH=src python3 -m fabric.publication_health \
  --input /path/to/saved-snapshot.json \
  --as-of 2026-10-18T14:00:00Z
```

Without `--as-of`, the checker uses the current UTC time. It evaluates the
latest status per represented scope, using ingestion time when present, and
flags conflicts at the newest timestamp. It separately checks observation
freshness,
and does not count duplicate evidence twice. Missing or invalid evidence cannot
establish health; a fresh successful observed zero is distinguished as
`healthy-empty`. A row-count override does not clear a status conflict.
Definition failures, table-set mismatches or a missing, duplicate or
mismatched requested generation annotation produce `deployment-blocked`.

The CLI accepts at most 5 MiB of input, 200 expected tables and 10,000 status
rows. Exit codes are 0 for healthy, 1 for findings and 2 for invalid input.
Reports label scope coverage as `not-verified`, and native publication and
live binding/queryability as `not-checked`. Even a matching saved generation
annotation does not establish native ontology state or live source provenance.
The historical 476-part model export is not a validated input to this
three-part JSON-definition checker.
