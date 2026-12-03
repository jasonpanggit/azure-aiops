---
phase: 14-agent-led-ontology-maintenance
plan: "04"
subsystem: ontology-maintenance
tags: [ed25519, attestation, canonical-model-rows, publisher-authorization, budgets, offline]
requires: ["14-01", "14-02", "14-03"]
provides:
  - shared Ed25519 release/prerequisite verifier (coordinator, publisher, Plan 05)
  - canonical model-row materialization in ProductionConnectionProcessor
  - independent publisher-stage authorizer (MaintenanceAuthorizer)
  - consumer-observation, budget, kill and deadline contracts
affects: ["14-05", "14-06"]
key-files:
  created:
    - src/ontology_discovery/maintenance_release.py
    - src/ontology_discovery/maintenance_admission.py
    - src/ontology_discovery/maintenance_relationships.py
    - src/ontology_discovery/maintenance_consumers.py
    - tests/test_ontology_maintenance_admission.py
    - tests/test_ontology_maintenance_publication.py
    - tests/test_ontology_maintenance_gates.py
  modified:
    - src/ontology_discovery/runtime.py
    - src/ontology_discovery/publisher.py
    - src/ontology_discovery/publisher_worker.py
    - src/ontology_discovery/publisher_cli.py
    - src/ontology_discovery/curator.py
    - src/ontology/ontology_validator.py
status: complete-offline-only
actuals:
  tasks: 3
  commits: 0
---

# Phase 14 Plan 04: Offline Maintenance Admission Summary

Signed (Ed25519) release/prerequisite verification, exact canonical `source=model` row materialization through the real processor and durable dispatch, and an independent publisher-stage authorizer. Status is **offline slice complete**. Nothing is live-qualified.

**Final correction disposition:** all six independently reopened contracts have
targeted regression coverage and the final shared-source suite reports 1009
passed (exit 0). Publisher authorization resolves each reviewed proposal to its
strictly validated durable response and provider/model receipt, reruns fresh
policy, and rechecks after final callbacks before CAS. Durable per-run budgets
reserve before transport and never decrease across restart. Main-based
integration preserves the current scheduler/collector/fixture and renewable
publication contracts, with 223 focused selectors passing. Live signing,
quality, upstream acceptance and remote sink exclusion remain closed.

## What was built
- **Verifier** (`maintenance_release.py`): authenticated attestation (issuer/approver Ed25519 keys, three independently signed approvals, expiry, environment, implementation/identity/template/root digests, revocation revision, kill flag). Prerequisite corpus is read from real files with exact counts (03.1: 19-20, 07: 1-6, 09: 1-11, 13: 1-22, 03.7: 1-12, 11: 1-16, all 03.8 plans) and passed verification. Plan 20 precedes 21 via the digest. The existing `evaluate_release_eligibility` floor is mandatory. The reader is read-only and re-verifies on every call. `build_production_reader` refuses test/offline trust and returns None unless a live config is set.
- **Admission** (`maintenance_admission.py`, `maintenance_relationships.py`): policy eligible → accepted review → fresh release read → lineage/scope/source/definition checks → trusted-fact row built (stable ID, first-admission ledger, `change_version` tracks source versions). The processor merges rows before the ordinary validator and dispatch. Provider is skipped when the release is closed. An outer deadline bounds retries. The release is re-checked immediately before dispatch.
- **Publisher** (`publisher.py`, `publisher_worker.py`): fresh re-authorization at pre_stage, post_stage, pre_materialization, post_materialization and pre_cas. The authorizer recomputes the exact canonical row from durable proposal, review, evidence and release, and requires equality. The worker demands `maintenance_observer` consumer checks.
- **Gates** (`maintenance_consumers.py`): five independent observations (distinct observer/source/capture/result, freshness, generation/stage/definition binding, product fingerprint after materialization), durable budget ledger, cost unknown when no price, p95 and batch caps.

## Tests (all offline, real stores, unpatched ordinary validator)
Command: `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q` over the three new modules plus proposal_policy, generation_publication, publisher_identity, publisher_runtime, curator_agent, maintenance_evidence, maintenance_baselines, discovery_runtime, validator, discovery_coordinator, agent_maintenance, planner_capabilities: **333 passed at original completion; 353 after corrective pass**. New modules: admission 34, publication 5, gates 20. Scoped `ruff check` passes on all changed/new files. `git diff --check` clean.

## Deviations
- **[Rule 2]** Authorizer exact-row recomputation added after my own test showed a tampered `confidence` would otherwise pass.
- `publish` fails with `materializer_unqualified` when model rows exist, until Plan 06 supplies a candidate-bound materializer. No fixed-success materializer is used as a happy path.

## Corrective pass (post-review; supersedes the three removed deviations above)
The three gaps originally listed as deviations were genuine unmet plan requirements and are now corrected offline:
1. **Trusted lineage/time.** The coordinator persists, in the existing `FirstAdmissionLedger` store (same file, create-only/conflict-denying entries): a `source-observation://<source_generation_id>` record (observed-at from the captured manifest, ingestion run, manifest digest) and a `first-admission://<resource_id>` record with provenance. `MaintenanceAuthorizer` takes a read-only `TrustedRecordReader` (`FirstAdmissionLedger.reader()`), reloads both records on every authorization and compares the WHOLE canonical row. Missing records/port, a changed record, or candidate-supplied `timestamp`/`ingestion_run_id`/`valid_from` deny. Restart with differing observation/run/manifest raises `trusted_record_conflict`. Files: `maintenance_relationships.py`, `maintenance_admission.py`, `runtime.py`.
2. **Mandatory model.** A release must carry `lineage.model` (`release_model_lineage_required`), and admission requires an observed non-empty model equal to it. The final correction binds that model to each proposal's durable `provider_receipt`, not the curator's last call. Missing/empty/changed models and conflicting duplicate receipts deny. Phase 13 shadow behavior is preserved.
3. **Immutable stage-authorization audit.** After post-stage reauthorization and before any materializer, `publisher.py` writes a create-only record (generation, source generation, content hash, authorization/attestation digests, release id, model-row count, publisher/owner/fence) via the existing `AuthoritativeDatasetPublisher.persist_rollback_audit` (no `datasets.py` edit). Caveat: that API names the file `publication-audits/rollback-<fence>-<owner>-<generation>.json`; the payload `event` is `maintenance_stage_authorization`. A duplicate/conflicting write denies. The step receipt is retained.

Corrective tests: new `tests/test_ontology_maintenance_corrections.py` (10 tests: tampered time/run/valid_from, missing/changed trusted records, create-only restart drift, absent/empty/missing/changed model via real processor, release without model, audit-before-materializer with real local store, duplicate conflict, no audit on denial). Updated fixtures in `test_ontology_maintenance_admission.py` (release model) and `test_ontology_maintenance_publication.py` (trusted reader). Same command as above over the same set plus the new module and publish_durability: **353 passed**; scoped `ruff check` clean. The `materializer_unqualified` denial, trust, prerequisite counts and gates are unchanged.

## Remaining live gates (unmet)
1. **Real Phase 13 corpus is BLOCKED**: it has 20 summaries and a `gaps_found` verification, so the verifier denies it (asserted by `test_real_repository_corpus_is_blocked_and_not_lowered`). Counts were not lowered.
2. Live key/trust provisioning, signed release and control artifacts. Test keys cannot load in production.
3. Deployed consumer-observer bindings. `publisher_cli` fails closed (`maintenance_observer_bindings_unapproved`) and the coordinator needs `ONTOLOGY_MAINTENANCE_LEDGER_PATH` when maintenance is selected.
4. Plan 05 acceptance, Plan 06 product materialization/recovery and Unified Deployment. Production stays default-closed, native stays unsupported, and no product mutation was made.

## Ownership
No STATE/ROADMAP/REQUIREMENTS edits, no commits, no cloud, no edits to `storage/renewing_run.py`, DatasetStore lock callbacks or inventory/ingestion lease renewal. Plan 01/02/03 changes preserved.

## Self-Check: PASSED
All listed files exist; 333 tests pass; no commits made.

## Integration finding 6 addendum — durable maintenance budgets (2026-10-19)

This addendum supersedes the earlier snapshot-based budget description only.
Authorizer, materializer, publisher audit, provider/AgentAnswer usage, upstream
acceptance and live qualification remain outside this corrective slice.

### Changes

- `maintenance_consumers.py`: each real transport attempt must first atomically
  reserve a unique run-scoped attempt record under the shared ledger lock.
  Request input/output upper bounds, timeout allowance and pinned-version price
  charges count before dispatch. Atomic replacement plus file/directory fsync
  retains reservations across process loss. Nine attempts, cumulative input and
  output token limits, charged elapsed time, wall-clock run age and finite cost
  caps are enforced before another attempt. Separate ledger handles cannot both
  claim the last remaining slot.
- Settlement records safe actual token usage after success, failure, timeout or
  cancellation; replaying a settlement does not charge twice. Reservations are
  intentionally **non-refundable**, even with smaller known actual usage:
  charged totals cannot decrease. Missing/malformed usage is not free. A provider
  reporting more tokens than its bound is charged the larger amount, the result
  is denied, and that run is durably poisoned against additional attempts.
  Prices are pinned per attempt, so repricing after restart cannot reduce costs.
- Legacy `record` snapshots retain high-water marks instead of replacing totals.
  They cannot establish unique attempt identity and therefore cannot qualify
  further maintenance invocation for that run. Production no longer reads
  process-global curator counters/history as accounting.
- `curator.py`: task-local budget scopes isolate concurrent run attribution.
  Every actual transport retry and schema-repair request crosses reserve and
  `finally` settlement. The 64-entry history and process counter remain
  diagnostics only. Failure logs use bounded stable messages without raw
  provider errors or response identifiers.
- `runtime.py`: selected maintenance requires server-owned budget bindings:
  `ONTOLOGY_MAINTENANCE_BUDGET_PATH`,
  `ONTOLOGY_MAINTENANCE_PRICING_JSON` (nonempty version and finite positive
  input/output per-million rates),
  `ONTOLOGY_MAINTENANCE_MAX_COST_USD`,
  `ONTOLOGY_MAINTENANCE_INPUT_OVERHEAD_TOKENS`; optional
  `ONTOLOGY_MAINTENANCE_MAX_SECONDS` defaults to 1800. Prompt UTF-8 bytes plus the
  explicitly configured pinned-agent overhead form the conservative input
  bound; the existing hard output limit remains 2000. Missing/unknown bindings
  fail closed. A protocol-only injected curator cannot qualify admission by a
  boolean. Production requires the concrete bounded curator; direct composition
  also verifies the actual bounded attempt/scope methods and permits an
  overridden proposal method only with the real isolated offline trust reader.
  Default shadow/protocol injection remains unchanged.
- The separately authorized `Env.processor` fixture in
  `test_ontology_maintenance_admission.py` now explicitly binds offline pricing,
  zero hidden scripted-prompt overhead, finite limits and a real budgeted
  transport seam around its scripted curator. Authority contracts are unchanged.
  No shared Phase 13 fixture needed a budget binding. No coordinator hooks were
  necessary.

### Exact local verification

All commands use the already installed `.venv`, with plugin autoload and pytest
cache disabled and project addopts cleared:

```text
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q \
  tests/test_ontology_maintenance_durable_budgets.py
35 passed

PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -p no:cacheprovider -o addopts='' -q \
  tests/test_ontology_maintenance_admission.py \
  tests/test_ontology_maintenance_gates.py \
  tests/test_ontology_maintenance_corrections.py \
  tests/test_ontology_maintenance_publication.py \
  tests/test_ontology_discovery_runtime.py \
  tests/test_ontology_curator_agent.py \
  tests/test_ontology_agent_maintenance.py \
  tests/test_ontology_discovery_coordinator.py
143 passed
```

Final result across those two commands: **178 passed**. Before the final two
history-truncation/concurrent-scope regressions were added, the same nine modules
also passed together: **176 passed**. Scoped Ruff,
without autofix, passes for `runtime.py`, `curator.py`,
`maintenance_consumers.py`, the admission fixture module and the new durable
budget module. Tests cover actual processor/curator retry and repair attempts,
failure exhaustion, precall token/cost/time denial, unknown usage, timeout,
cancellation, two connections/runs, restart, dispatched replay, idempotent
settlement, outstanding crash reservations, nondecreasing charges, pinned
pricing, concurrent ledger handles, concurrent curator scopes, accounting after
the diagnostic history drops old entries, and actual production composition
bindings. Owned-file whitespace validation also passed.

### Remaining limits / independent findings

- These are offline tests, not deployed/live cost qualification. Server-owned
  pricing and pinned-agent hidden-input overhead must be independently verified;
  zero overhead is explicit only for the isolated scripted fixture. A backend
  violating the supplied upper bound cannot have its already-incurred billing
  undone; the violation is retained and further work denied.
- The ledger requires an approved persistent shared filesystem providing the
  tested lock, atomic replacement and fsync semantics. This work does not
  provision or verify that deployment binding, key/trust artifacts, or the
  blocked upstream acceptance corpus.
- Non-refundable bounds conservatively overcharge the maintenance allowance
  compared with smaller known actual usage; raw billed usage is retained in
  separate per-attempt fields. This is intentional safety headroom, not an exact
  billing report.
- An earlier wider 10-module run including materialization/recovery returned
  **162 passed, 22 failed**. One owned timeout-message regression was fixed and
  its existing curator regression now passes above. The remaining **21 failures**
  were in materialization/recovery (including
  `maintenance_target_binding_unqualified`), assigned to the independent
  materializer owner; no changes or success claims for those paths are made.
  That wider set was not rerun in hopes concurrent edits would resolve it.

### Addendum self-check

The new regression file exists and all claimed owned-module checks passed.
Only budget-owned runtime/curator/ledger code, the explicitly authorized budget
fixture, the new test module and this addendum were edited. No cloud operation,
dependency installation, nested agent, source bypass or git mutation was made.
