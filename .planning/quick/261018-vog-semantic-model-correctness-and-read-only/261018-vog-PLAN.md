---
phase: quick-261018-vog
plan: "01"
type: execute
wave: 1
depends_on: []
autonomous: true
requirements: [MED-03, MED-05]
files_modified:
  - src/fabric/semantic_definition_validator.py
  - src/fabric/semantic_model_manager.py
  - src/fabric/publication_health.py
  - tests/test_semantic_definition_validator.py
  - tests/test_semantic_model_manager.py
  - tests/test_publication_health.py
  - .planning/quick/261018-vog-semantic-model-correctness-and-read-only/261018-vog-EVIDENCE-RECONCILIATION.md
estimate:
  tokens: 22000
  raw_tokens: 22000
  tasks: 3
  confidence: low
must_haves:
  truths:
    - Invalid or unsupported semantic definitions are rejected locally before any Fabric client call, including an invalid candidate that matches the existing item.
    - The current unbound, columnless builder output remains constructible for compatibility but is explicitly deployment-blocked, never treated as publishable.
    - An operator can inspect supplied publication evidence offline without credentials, provider calls, refresh, or activation.
    - Missing, stale, failed, and incomplete publication evidence cannot become aggregate healthy merely because rows exist.
    - Prerequisite reconciliation preserves the independent Phase 03.1, 03.7, and 03.8 gates.
  artifacts:
    - path: src/fabric/semantic_definition_validator.py
      provides: Independent, deterministic fail-closed definition inspection.
    - path: src/fabric/publication_health.py
      provides: Offline publication-health report and module CLI.
    - path: tests/test_semantic_model_manager.py
      provides: Invalid-candidate zero-client-call guard regression.
  key_links:
    - from: src/fabric/semantic_model_manager.py
      to: src/fabric/semantic_definition_validator.py
      via: Validation immediately after candidate construction and before item resolution.
    - from: src/fabric/publication_health.py
      to: src/fabric/medallion_health.py
      via: Existing dataset_status and FreshnessSloConfig with explicit evidence-completeness checks.
    - from: src/fabric/publication_health.py
      to: src/fabric/semantic_definition_validator.py
      via: Definition validity is reported separately from dataset publication health.
---

<objective>
Deliver a bounded local semantic-definition safety gate and read-only publication-health inspection, while reconciling prerequisite evidence without granting phase acceptance.

This file is PLAN ONLY. The parent implements it; the planner changes no production code. Implementation is confined to the listed files, offline tests, and a local reconciliation note. No commit, branch change, reset, cloud write, cloud activation, deployment command, dependency installation, or phase execution is authorized.
</objective>

<execution_context>
@.github/gsd-core/workflows/execute-plan.md
@.github/gsd-core/templates/summary.md
</execution_context>

<context>
@.planning/STATE.md
@.planning/ROADMAP.md
@.planning/REQUIREMENTS.md
@src/fabric/semantic_model_manager.py
@src/fabric/medallion_health.py
@tests/test_semantic_model_manager.py
@tests/test_medallion_health.py

Checkout evidence at planning time:
- Shared dirty checkout HEAD is bb4b1bf47d6b91b9c097e3005cc55fad0818ec65; canonical origin/main is 05ef049765f3447e7eb2e513fbecfd64d12de133. Read canonical files with git show only; neither switch nor copy them over local files.
- Local build_semantic_model_definition accepts generation/table_aliases, not semantic_metadata. It emits entity Direct Lake partitions without columns or a source.expressionSource binding.
- Canonical 05ef04976 accepts semantic_metadata but maps hierarchies into model.roles and measures into model.measures. Those are defect evidence, not a backport recipe.
- deploy_semantic_model has only test call sites in this checkout. Preserve its positional signature and return shape; its old create/update tests currently accept the invalid scaffold.
- dataset_status is reusable but intentionally reports row-count-only observations as healthy/healthy-empty with unknown freshness/quality. A publication verifier needs a stricter wrapper, not a behavioral rewrite of that helper.
- STATE's 2026-10-18 recheck supersedes older local SQL-readiness diagnostics only for delegated local observation. It does not establish application managed-identity readiness, exact workload traversal, qualified 100k scale, promotion/rollback, or human acceptance.
- Discovery level 0: local Python helpers and existing pytest/httpx patterns; no new libraries or external API integration.
</context>

<decisions>
Quick-task user constraints, named here for traceability (not new phase decisions):
- D-01: Start with local semantic correctness and read-only publication health; no cloud activation.
- D-02: Do not backport/rewrite the newer canonical builder or change branches; preserve the shared checkout.
- D-03: Fail closed on unsupported hierarchies/measures and missing Direct Lake binding/columns; preserve compatibility deliberately.
- D-04: Reconcile evidence without weakening Phase 03.1/03.7/03.8 gates or declaring blanket success.
</decisions>

<tasks>

<task type="tracer" tdd="true">
  <name>Task 1: Reject the local invalid scaffold end-to-end before Fabric access</name>
  <files>src/fabric/semantic_definition_validator.py, src/fabric/semantic_model_manager.py, tests/test_semantic_definition_validator.py, tests/test_semantic_model_manager.py</files>
  <read_first>Read the listed existing manager and tests once; inspect canonical metadata behavior using git show 05ef04976:src/fabric/semantic_model_manager.py only if needed. Assert baseline file contents before editing because this is a shared checkout.</read_first>
  <behavior>
    - The unchanged local builder produces deterministic parts, but inspection reports missing columns and missing binding; deploying that candidate returns deployment-blocked/dormant with zero manager calls.
    - Invalid candidates cannot return unchanged even if the remote definition would be byte-identical.
    - A hand-authored structurally complete fixture passes the supported local subset; this is structural validity, not Fabric acceptance.
    - Malformed envelope, duplicate part paths, invalid Base64/UTF-8/JSON, absent model, duplicate/empty tables or columns, missing column source/type, dangling binding, and missing relationship column references produce stable path-addressed issues.
    - Nonempty hierarchies/measures at either model or table level, and model-level roles outside this validator's supported subset, fail closed. Requested unsupported metadata is rejected before it can be silently omitted.
    - Existing create/update/unchanged/error mapping/transient retry logic remains tested with an injected complete candidate, not with the invalid builder scaffold.
  </behavior>
  <action>
    Per D-01/D-02/D-03, first add a failing integration test asserting deploy_semantic_model rejects its actual builder output without invoking iter_items or request. Create the independent pure function validate_semantic_model_definition(definition, *, semantic_metadata=None) returning a JSON-compatible report with valid, validation_scope="supported-local-structure", and sorted issues containing code/path. Never mutate inputs or print payloads.

    Validate a supported model.bim InlineBase64 envelope strictly: required existing three parts, unique paths, decoded JSON objects, nonempty model tables; table names unique case-insensitively; each table has nonempty columns with unique names, nonempty dataType and sourceColumn; partitions have mode directLake, entity source type, nonempty entityName and expressionSource. Require expressionSource to resolve exactly to a named model expression with nonempty expression content. Do not invent endpoint credentials or synthesize a connection expression. Structural resolution is not endpoint/schema verification. Resolve relationship fromTable/toTable and fromColumn/toColumn against declared tables/columns, rejecting dangling references. Reject unexpected definition representations outside this explicit subset with an unsupported reason rather than silently dropping them.

    Reject nonempty hierarchy/measure collections at model/table locations and semantic_metadata requests, irrespective of whether those features could be valid in a fuller implementation. Reject nonempty model.roles as unsupported in this subset so the canonical hierarchy misplacement cannot pass. Do not implement DAX, hierarchy serialization, RLS, the canonical metadata normalizer, or a new builder semantic_metadata parameter. Do not silently strip unsupported content.

    Import the validator into deploy_semantic_model immediately after definition construction, before _resolve_by_name. On invalid output return the existing deployment-blocked/dormant envelope with reason="InvalidSemanticModelDefinition" and sanitized validation issues. Preserve the four positional arguments, valid-candidate result shapes, HTTP/retry behavior, and builder generation/alias behavior. Blocking all currently unbound builder-generated deployments is an intentional safety correction; do not add an opt-out or count equal invalid definitions as unchanged.

    Update prior successful-deployment tests to monkeypatch the builder with a complete test candidate; retain separate assertions proving the real local builder remains blocked. Keep create/update calls confined to fake managers and httpx.MockTransport. Do not add a production candidate override merely to satisfy tests.
  </action>
  <verify>
    <automated>PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_semantic_definition_validator.py tests/test_semantic_model_manager.py</automated>
  </verify>
  <done>The real local candidate is blocked before every client call; a separately constructed valid candidate exercises unchanged/create/update and existing error/retry contracts entirely offline. No builder backport or cloud request occurs.</done>
</task>

<task type="auto" tdd="true">
  <name>Task 2: Inspect publication evidence through a strictly offline health report</name>
  <files>src/fabric/publication_health.py, tests/test_publication_health.py</files>
  <behavior>
    - Complete fresh successful source evidence, complete quality, and a structurally valid definition produce overall_status=healthy with explicit offline/snapshot limitations.
    - Empty expected tables, malformed evidence, missing statuses, row-count-only evidence, unknown freshness/quality, invalid timestamps, and never-published tables cannot yield healthy.
    - Failed/unavailable evidence dominates stale/degraded/unknown; fresh successful zero-row evidence can remain healthy-empty per table without implying failed publication.
    - Invalid definition is deployment-blocked independently of dataset results; healthy datasets cannot clear definition errors.
    - CLI tests use temporary local JSON, capture stdout and exit codes, forbid network/credential acquisition, and prove source files remain byte-identical.
  </behavior>
  <action>
    Per D-01/D-03/D-04, create check_publication_health(*, definition, expected_tables, source_status, row_counts=None, freshness_slo=None, clock=None). Return a deterministic JSON-compatible report with evidence_mode="offline-snapshot", definition_validation, table reports, overall_status, and stable reason codes. Reuse Task 1's validator and medallion_health.dataset_status/FreshnessSloConfig, leaving medallion_health.py and its existing semantics untouched. Require a nonempty explicit unique expected_tables list; reconcile its names against decoded semantic tables and report missing/unexpected tables.

    Select only matching source-status rows for expected tables. For aggregate health require applicable source evidence for every table, a successful latest attempt for every represented scope, parseable nonfuture timestamps, freshness=fresh, and quality=complete. Preserve helper failure/unavailability/staleness/degradation distinctions and zero-row semantics; unknown/missing evidence remains unknown, never healthy through row-count fallback. Do not equate the number of observed scopes with tenant-wide completeness: expose scope_coverage="not-verified" because no authorized expected-scope contract is supplied. Define aggregate precedence in tests: invalid definition => deployment-blocked; otherwise unavailable, failed, stale, degraded, unknown, healthy. Table diagnostics still show all independent failures.

    Add module main runnable as PYTHONPATH=src .venv/bin/python -m fabric.publication_health --input FILE. Input is a local JSON object containing definition, expected_tables, source_status, and optional row_counts; optional --as-of accepts an explicit timezone-aware UTC timestamp for replay. Without it, use UTC now. Bound input to 5 MiB, 200 expected tables, and 10,000 status rows; reject oversized/invalid inputs with code 2 and sanitized errors. Print report JSON to stdout only; exit 0 only for aggregate healthy, 1 for a valid report with unhealthy/unknown/blocked findings, 2 for unusable input. Do not introduce clients, credentials, URL inputs, cloud retrieval, deploy/refresh hooks, SQL scans, generation reconstruction, or output-file side effects. Publication-health here means inspection of supplied durable status snapshots, not a live published-item discovery service.
  </action>
  <verify>
    <automated>PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_publication_health.py tests/test_medallion_health.py</automated>
  </verify>
  <done>An operator can run the offline CLI on saved evidence; missing or uncertain evidence yields a nonzero result, every expected table has a diagnostic, and the process has no cloud or file-mutation capability.</done>
</task>

<task type="auto">
  <name>Task 3: Reconcile prerequisite claims without modifying release evidence</name>
  <files>.planning/quick/261018-vog-semantic-model-correctness-and-read-only/261018-vog-EVIDENCE-RECONCILIATION.md</files>
  <action>
    Per D-02/D-04, write one local note with source path, observation date, revision/provenance, reported result, what it proves, and what it does not prove. Inspect current verification frontmatter and artifact existence only; do not execute phase validators, fetch cloud evidence, or alter existing STATE/ROADMAP/REQUIREMENTS/phase plans, live evidence, or verification conclusions.

    Reconcile the 2026-10-18 STATE recheck against retained Phase 03.1 verification: delegated local SQL binding readiness is now observed, but exact Defender digest-to-supported-workload traversal remains absent, mixed server/container 100k qualification remains unproved, canary/rollback is not demonstrated, and human approval remains unavailable. Native ontology publication is a separate observation, not semantic-model deployment or traversal acceptance.

    Record Phase 03.7's required Phase 03.1/7/9/13 summaries and passing verification independently. Check actual summary/verification existence, including 09-10/09-11 and the final Phase 13 plan set, rather than copying stale ROADMAP absence claims. If artifacts now exist but verification is gaps_found or evidence mismatches the final plan set, record that distinction; existing summaries alone do not satisfy the gate. Phase 03.8 remains dependent on passing 03.7/11/13 evidence and separately governed activation/rollout approvals.

    Document the exact stale/canonical revisions, canonical metadata placement defects, deliberate deployment compatibility change, offline CLI input/exit contract, and observed test results. State that local structural validity and snapshot health are not live Fabric schema acceptance, Direct Lake query success, current managed-identity readiness, complete scope coverage, deployed publication success, or phase acceptance. Include a runnable local CLI example referencing operator-supplied saved JSON, without producing credentials or new cloud evidence. State all cloud activation remains unauthorized.
  </action>
  <verify>
    <automated>PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_semantic_definition_validator.py tests/test_semantic_model_manager.py tests/test_publication_health.py tests/test_medallion_health.py; git diff --check -- src/fabric/semantic_definition_validator.py src/fabric/semantic_model_manager.py src/fabric/publication_health.py tests/test_semantic_definition_validator.py tests/test_semantic_model_manager.py tests/test_publication_health.py .planning/quick/261018-vog-semantic-model-correctness-and-read-only/</automated>
    <human-check>Review the reconciliation note against the cited evidence. No approval or release gate may be marked passed based solely on these offline tests.</human-check>
  </verify>
  <done>The note distinguishes historical failures, newer delegated local observations, present/missing artifacts, and independently unmet prerequisites. Source gates and cloud state remain unchanged.</done>
</task>

</tasks>

<dependency_graph>
Task 1 creates the validator and guarded deployment path. Task 2 consumes its report and existing dataset-health helpers. Task 3 consumes both test outcomes and read-only prerequisite artifacts. Execute 1 → 2 → 3 in this single bounded plan; no parallel agents or phase execution.
</dependency_graph>

<threat_model>
## Trust boundaries
Local definition/evidence JSON → parser/validator; candidate definition → existing Fabric write boundary; saved observations → operator acceptance claims.

| Threat ID | Category | Component | Severity | Disposition | Mitigation Plan |
|-----------|----------|-----------|----------|-------------|-----------------|
| T-vog-01 | Tampering | Definition parts/metadata | high | mitigate | Strict decoding and supported-subset validation; block before item resolution or writes. |
| T-vog-02 | Spoofing | Publication evidence | high | mitigate | Label offline snapshot provenance; unknown coverage and missing evidence cannot certify live publication. |
| T-vog-03 | Information disclosure | CLI/validation diagnostics | medium | mitigate | Emit codes and structural paths, not decoded expressions, tokens, URLs, raw exceptions, or entire status payloads. |
| T-vog-04 | Denial of service | Offline CLI JSON | medium | mitigate | Enforce explicit byte/table/row limits before expensive inspection. |
| T-vog-05 | Elevation of privilege | Existing deploy path and phase gates | high | mitigate | Guard invalid candidates, use only mocks, omit health-check write capabilities, preserve independent release gates. |
| T-vog-SC | Tampering | Package supply chain | low | accept | No package installation or dependency change is planned; existing environment only. |
</threat_model>

## Source coverage audit

| Source | Item | Coverage |
|--------|------|----------|
| GOAL | User-approved correctness + read-only publication health + prerequisite reconciliation | Tasks 1–3 |
| REQ | MED-05 semantic serving definition safety | Task 1; corrective subset only, not reacceptance of Phase 10 |
| REQ | MED-03 status/freshness/quality/rows/lineage evidence | Task 2 reuses existing contract without claiming new live evidence |
| RESEARCH | Local/canonical revision drift and metadata-placement defects observed with git show | Tasks 1 and 3; no canonical backport |
| RESEARCH | Existing dataset_status row-count-only success fallback | Task 2 stricter aggregation, helper behavior preserved |
| CONTEXT | D-01 bounded local/read-only scope | Tasks 1–3 |
| CONTEXT | D-02 checkout and canonical safety | Tasks 1 and 3 |
| CONTEXT | D-03 unsupported features/binding/columns and compatibility | Tasks 1–2 |
| CONTEXT | D-04 prerequisite fidelity and no blanket success | Tasks 2–3 |

No quick-task-specific RESEARCH.md or CONTEXT.md exists; user constraints and inspected source evidence are the inputs. Full Phase 03.7 publication redesign and Phase 03.8 native adoption are outside this approved quick-task scope, not claimed covered here.

<verification>
Use the existing .venv interpreter with PYTHONPATH=src and plugin autoload disabled; do not run dependency-resolving install/sync commands. If that interpreter lacks required existing dependencies, stop and report the environment blocker. Run each pytest command independently and require exit 0; a later successful git diff check cannot mask failed tests. All new test files are created in their owning task before verification, starting red for code behavior. Mock all network-capable deployment tests.

Before/after comparison must preserve pre-existing dirty changes. Inspect only scoped diffs; do not restore, stage, commit, switch branches, run Terraform, publish items, change grants, activate pointers, or invoke phase executors. Record failures honestly rather than rewriting prerequisites.
</verification>

<success_criteria>
The independent validator and deployment guard prevent invalid scaffold transmission, the offline health CLI reports truthful evidence limitations, focused offline regressions pass, and a local reconciliation note preserves every independent gate. No cloud activation or live deployment success is claimed.
</success_criteria>

<output>
Parent execution may create 261018-vog-SUMMARY.md beside this plan with changed paths, offline commands/results, intentional compatibility impact, and remaining limitations. Do not update shared phase status or commit.
</output>
