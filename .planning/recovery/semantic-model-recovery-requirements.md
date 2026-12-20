# Semantic model as code: review and drift-assessment requirements

Status: **requirements only. Nothing here is implemented, planned for live change, or approved for apply.** Owner decision D-3 (2026-12-20): retain the Terraform-managed semantic model recovery package, do not discard it, and prepare its review and drift-assessment requirements before any implementation or live change.

## What exists (verified 2026-12-20)

- A working-tree export of a semantic model definition: 476 files under `infra/terraform/fabric/semantic_models/aiops_semantic_model/` (one `.pbism` and 475 `.tmdl`, 472 of them table definitions), plus a modified `infra/terraform/fabric.tf` that points a Terraform local at that folder. It is **not** on `main`, and `main` has no reference to it.
- `main` already has runtime writers for the live semantic model: `src/fabric/semantic_model_manager.py`, `src/fabric/semantic_definition_validator.py`, `infra/scripts/setup-platform.py`, and routes in `src/api/routers/fabric_medallion.py`. A default-off "operations semantic evolution" automation was added and later enabled in the deployed configuration (#296, #297).
- 473 of the 476 files contain GUID-shaped values. None match the identifiers in the owner's own gitignored configuration. They are probably TMDL `lineageTag` values, but that was not confirmed.

## Open decision that blocks implementation

**Which system is authoritative for the definition: the repository (Terraform) or the live item (runtime manager and evolution automation)?** Making Terraform own a model that a runtime automation also evolves creates two writers. Terraform would revert runtime changes on the next apply, or the automation would be flagged as drift. No PR should be prepared until the owner chooses one of:

1. **Repository-authoritative.** Terraform owns the definition; the runtime manager and evolution automation become proposal-only or are disabled for definition writes. Highest drift control, largest behaviour change.
2. **Live-authoritative.** The live item stays runtime-managed. The export is archived as a reviewed snapshot and is not applied by Terraform. Lowest risk; closes the recovery by archiving rather than delivering.
3. **Hybrid.** Repository holds a baseline; the runtime manager extends it under a documented merge rule and a drift check gates releases.

## Requirements before any implementation

1. **Read-only drift assessment of the export against the live definition.**
   - Obtain the live definition with a supported read operation only, using an existing authorized principal (evaluate existing identities first; request approval only for permissions they lack).
   - Normalize both sides (TMDL ordering, whitespace, lineage tags) and compare tables, columns, relationships, measures, hierarchies, expressions and annotations.
   - Record counts and a categorized diff (missing in repo, missing live, changed). Keep the raw exports local; commit only counts and category summaries.
   - If the Fabric capacity is paused, resuming it is a live mutation that needs its own authorization. Do not resume it for this assessment without that.
2. **Terraform review (plan-only).** Run `terraform validate` and a plan from an isolated copy with the owner's gitignored inputs, supply the sensitive API environment snapshot the repository's plans require, delete the copy afterwards, and never apply. Expected result if the export is in sync: no change to the semantic model resource. Any change must be explained and independently reviewed.
3. **Identifier and secret review.** Scan every committed file for tenant, subscription, workspace and item identifiers, connection strings and credentials. Embedded data-source expressions must be parameterized. Run a real secret scanner (none is installed locally) in CI and locally.
4. **Security review (independent).** Confirm the semantic model definition does not widen access, does not embed delegated tokens, and keeps source-level authorization intact. Delegated-scope rules apply: no new delegated scopes for Microsoft-owned APIs through the first-party Azure CLI client.
5. **Tests.** Definition validation must run through `semantic_definition_validator`. Add tests that fail if a definition references a table or column absent from the published Gold contract. Use real schema shapes; do not tune fixtures to pass.
6. **Rollout and rollback.** Retain a full export of the previous live definition before any change. Define the rollback as restoring that export. No live change is authorized by this document.
7. **Ownership documentation.** Update `docs/SEMANTIC_RUNBOOK.md` with the chosen authority model and who may write the definition.

## Acceptance for the recovery item

The item is closed only when one of the following is true and independently verified: (a) a reviewed PR delivers the chosen model with a recorded zero-drift (or explained-drift) result and a plan-only Terraform review; or (b) the owner chooses live-authoritative and the export is archived with a checksum manifest and an index entry. Either way the export itself must not be discarded.
