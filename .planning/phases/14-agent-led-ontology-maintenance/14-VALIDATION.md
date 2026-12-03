---
phase: 14
slug: agent-led-ontology-maintenance
status: draft
nyquist_compliant: false
wave_0_complete: false
created: 2026-10-19
---

# Phase 14 — Validation and source coverage

## Boundary and current evidence

Planning produced no implementation or cloud changes. Subsequent Plan 01
implementation is recorded below; remaining plans and all live gates remain
pending. No commit, deployment, grant, definition call or tenant probe is
claimed by this validation artifact.

**Current execution disposition:** Plans01/02/03/04/06 are complete offline;
Plan05 Task1 (shared local release verifier) is complete and live Tasks2/3
remain BLOCKED. Independent tracing reopened six gaps after the historical
914-test run. Corrections now check actual per-proposal receipts, fresh policy
and evidence (including after final callbacks), exact restore target/current
per-write authority, local in-flight sink exclusion, identical audit replay,
and durable nondecreasing run budgets. Final shared-checkout regression on
the corrected bytes: **1009 passed, 8 warnings in 1301.12s, exit 0**.
The real 707-product recovery took 47.71s versus over 150s before the bounded
verification correction. Actual corpus bytes and current membership are
reread at each boundary; cached parsing never substitutes for fresh authority.
Between-write mutations are covered by real Delta-write tests.

These results qualify only offline/local behavior. Remote OneLake cross-host
sink exclusion is unsupported/closed (`remote_mutation_lock_unqualified`);
local flock is not distributed qualification. Native unattended authoring,
live consumer observations, production signing/approvals, quality evidence,
and upstream Phase13 acceptance remain unqualified. The saved request still
fails the authenticated live-release verifier. No cloud action or release is
inferred. A main-based ownership-filtered patch requires its own application
and hash-preservation receipt; the dirty checkout is not a release artifact.

Discovery uses completed 14-RESEARCH.md and the actual curator/contracts/coordinator/runtime/policy/store/incremental/publisher/validator/definition-manager and mapper seams. No new SDK or package installation. A public read of the AppDependencies table schema verified Plan 02's fixed projection; it is not a tenant observation. `TenantId` in that table identifies the Log Analytics workspace, not the Entra tenant.

**Prior planning baseline on 2026-10-19:** the recorded 87-test run below and prior five-plan/decision validations are historical offline evidence, not tests rerun by this revision. Checker follow-up revises planning only: Plan 01 is unchanged, Plan 06 is added and Plan 05 moves to wave 5. No new implementation test has been run or marked passing here. Read-only GSD structural validation and local dependency/coverage/scope checks are recorded in the revision checks below. No independent subagent checker was invoked.

**Subsequent verification:** independent final plan-checker review passed all
four repaired planning blockers. Plan 01 then passed its full offline task
command without exclusions; an expanded maintenance/runtime/coordinator/
live-evidence/collector regression reports **154 passed in 2.09s**. Scoped Ruff
and whitespace checks pass. The coupled legacy runtime fixture was corrected
to supply a complete valid provider response and real batch citations; parsing
was not relaxed. Native authoring, other implementation plans, upstream
acceptance and corrected-target deployment are not qualified by these results.
The final expanded run also included the original generation/publication and
publisher-identity baselines: **183 passed in 2.35s**, with no exclusions.
After Plan 02, the integrated maintenance/source/baseline/incremental/runtime/
publication/coordinator/lifecycle/collector suite reports **309 passed in
2.53s**, with scoped Ruff passing. The separately exported Plan 01-only patch
applied to archived merged main `c788d50` reports **184 passed**; its receipt
is retained with Unified Deployment, excluding Plan 02 and shared dirty files.

## Runtime and repeatable commands

Use the existing `.venv/bin/python` (Python 3.11). Do not run `uv run` if it would synchronize/install flagged packages. Disable unrelated plugin autoload: research observed a Phoenix plugin collection failure without it.

Existing quick check, runnable **now**:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -q \
  tests/test_ontology_curator_agent.py tests/test_ontology_proposal_policy.py
```

Existing five-module regression, **executed successfully during planning**:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -q \
  tests/test_ontology_curator_agent.py \
  tests/test_ontology_proposal_policy.py \
  tests/test_ontology_generation_publication.py \
  tests/test_ontology_discovery_runtime.py \
  tests/test_ontology_publisher_identity.py
```

Plan 01 exact tracer selector, **created first by 14-01 Task 1**, not claimed present during planning:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -q \
  tests/test_ontology_agent_maintenance.py::test_dual_source_review_survives_restart_without_authority_change \
  tests/test_ontology_planner_capabilities.py -x
```

Final offline suite, runnable after all named test files have been implemented:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -q \
  tests/test_ontology_planner_capabilities.py \
  tests/test_ontology_agent_maintenance.py \
  tests/test_ontology_maintenance_evidence.py \
  tests/test_ontology_maintenance_baselines.py \
  tests/test_ontology_schema_proposals.py \
  tests/test_ontology_definition_compatibility.py \
  tests/test_ontology_maintenance_admission.py \
  tests/test_ontology_maintenance_publication.py \
  tests/test_ontology_maintenance_gates.py \
  tests/test_ontology_maintenance_materialization.py \
  tests/test_ontology_maintenance_recovery.py \
  tests/test_ontology_maintenance_release_evidence.py \
  tests/test_ontology_curator_agent.py \
  tests/test_ontology_proposal_policy.py \
  tests/test_ontology_generation_publication.py \
  tests/test_ontology_discovery_runtime.py \
  tests/test_ontology_publisher_identity.py
```

New test modules target a sub-30-second quick run; measure rather than assume it and keep each focused task command under 60 seconds. Each task runs its focused selectors, each wave runs its new modules plus the existing five-module baseline, and final offline qualification runs the entire command above. These are future implementation checks. This revision runs no tests/code/cloud/git/delegation; it checks planning artifacts only with read-only validators, scope fingerprints and structural audits.

## Task-level Nyquist map / Wave 0

The MISSING/planned labels in this original planning map are historical; the
current execution disposition above supersedes them. They do not reopen the
completed offline source work or qualify the separately blocked live tasks.

Test infrastructure is already installed; no separate install/scaffold plan is needed. Each behavior-producing task starts RED and creates its missing test file before implementation. Until execution, the new selectors are **MISSING — owned by the named task**, not green validation.

| Task | Requirements | Exact focused selector(s), prefixed with the pytest command above | Status |
|---|---|---|---|
| 14-01-1 | AMNT-01/03 | `tests/test_ontology_agent_maintenance.py::test_dual_source_review_survives_restart_without_authority_change` and `tests/test_ontology_planner_capabilities.py` | PASS — offline only |
| 14-01-2 | AMNT-01/03 | `tests/test_ontology_agent_maintenance.py tests/test_ontology_planner_capabilities.py` | PASS — offline only; production gates unchanged |
| 14-02-1 | AMNT-02/03 | `tests/test_ontology_maintenance_evidence.py::test_source_only_pair_reaches_review_with_independent_support` | MISSING — Task 1 creates |
| 14-02-2 | AMNT-02/03 | `tests/test_ontology_maintenance_baselines.py::test_committed_baseline_survives_restart_and_delta_replay` plus `tests/test_ontology_discovery_incremental.py` | New selector MISSING — Task 2 creates; existing module present |
| 14-03-1 | AMNT-04 | `tests/test_ontology_schema_proposals.py::test_schema_import_review_restart_and_base_conflict` | MISSING — Task 1 creates |
| 14-03-2 | AMNT-04 | `tests/test_ontology_definition_compatibility.py::test_legacy_publisher_denies_tmdl_before_update` and `tests/test_ontology_definition_compatibility.py::test_definition_roundtrip_preserves_unknown_parts_and_stable_ids` | MISSING — Task 2 creates |
| 14-04-1 | AMNT-03/05/06 | `tests/test_ontology_maintenance_admission.py::test_authorized_pair_crosses_production_processor_validator_and_durable_dispatch` | MISSING — Task 1 creates; includes complete canonical row and authenticated prerequisite negatives |
| 14-04-2 | AMNT-05/06 | `tests/test_ontology_maintenance_publication.py::test_maintenance_dispatch_reauthorizes_to_immutable_stage` plus `tests/test_ontology_generation_publication.py` | New selector MISSING — Task 2 creates; actual product promotion qualified by Plan 06 |
| 14-04-3 | AMNT-05/06 | `tests/test_ontology_maintenance_gates.py` | MISSING — Task 3 creates |
| 14-05-1 | AMNT-01/04/05/06 | `tests/test_ontology_maintenance_release_evidence.py::test_saved_release_bundle_validates_without_network` | MISSING — Task 1 creates |
| 14-05-1 shared contract | AMNT-05/06 | `tests/test_ontology_maintenance_release_evidence.py::test_cli_and_runtime_share_authenticated_attestation_contract` and `::test_inherited_prerequisite_manifest_cannot_be_weakened` in the same module | MISSING — Task 1 creates; identical CLI/coordinator/publisher dispositions |
| 14-05-2 | AMNT-01/04/05/06 | `tests/test_ontology_maintenance_release_evidence.py` plus blocking human decision | Automated tests cannot supply human approval |
| 14-05-3 | AMNT-04/05/06 | Local `validate_ontology_agent_maintenance.py --mode live-release --input .../14-RELEASE-REQUEST.json --output .../14-LIVE-GATE.json` | BLOCKED on prerequisites, human decisions and actual live captures |
| 14-06-1 | AMNT-03/05/06 | `tests/test_ontology_maintenance_materialization.py::test_production_materializer_writes_exact_immutable_candidate_products` and `::test_consumer_readers_pin_products_to_authoritative_generation` in the same module | MISSING — Task 1 creates; real Delta/OneLake local products |
| 14-06-2 | AMNT-03/05/06 | `tests/test_ontology_maintenance_recovery.py::test_failed_postcheck_rematerializes_predecessor_products`, `::test_materialized_then_failed_cas_rematerializes_predecessor_products`, `::test_restart_reconciles_materialization_and_recovery_intents` in the same module | MISSING — Task 2 creates; physical old/new/old, both failure windows and restart |

The full exact command for 14-05-3 is in its PLAN. That script/CLI is a new implementation artifact, not a claimed existing tool. It is a local evidence validator, not a cloud runner.

## Non-vacuous evidence assertions

- Plan 01 uses the actual strict parser for **all** Curators; an injected valid-looking mapping cannot bypass validation. An actual positive dual-source policy decision and accepted durable review are required; two empty results do not prove safety.
- Seed an existing nonempty deterministic generation and active pointer. Compare exact candidate edge membership and pointer bytes before/after the advisory path and restart. Merely leaving an absent pointer absent is insufficient.
- Source fixtures retain raw source-specific fields, record fingerprints and independently asserted exact direction. Relabeling two copies of an inventory edge is forbidden. The proposed opt-in declaration tag is clearly a design choice, not deployed evidence; the AppDependencies fixture is simulated telemetry, not a live native response.
- Reconstruct fresh store/processor objects, replay the batch without a new provider call, and compare durable proposal/review/checkpoint decision identity.
- Run genuine negative cases: scope collision, unknown reference, extra schema field, reversed edge, stale generation/freshness, missing or aliased corroboration, contradiction, injection, cancellation and late response.
- Baseline tests apply a delta to retained prior state and compare with an independently rebuilt graph. A copied full graph is not replay.
- New JSON/TMDL fixtures carry provenance and preserve ontology-specific relationships, rules, namespaces, metrics, stable IDs and untouched parts. Small synthetic fixtures cannot certify the 163-part live item.
- Phase 13's policy/publisher/default validator denials remain green even after maintenance is implemented. A model edge is never relabeled deterministic.
- Maintenance convergence rejects five copies of one manifest; local tests use distinct consumer projections. Live acceptance requires independently captured deployed observations.
- A policy-positive decision is not a canonical ontology relationship. Plan 04 Task 1 must run the actual production processor, unchanged ordinary graph validator and durable dispatch, assert every required scope/timestamp/version/lifecycle/JSON/lineage field and recover the exact novel source=model row after restart. Provider row metadata and mocked validator success do not count.
- Plan 04 runtime release readers and Plan 05 CLI use the same authenticated attestation contract, with authorized issuer/key/role, exact target/immutable implementation/prerequisite/deployment digests, freshness/revocation and digest-bound approvals. Mutation between admission/dispatch/stage/materialization/CAS must deny. Offline test-key contexts cannot be selected by production.
- Plan 06 cannot call source-only service.sync as maintenance materialization. Actual canonical and typed product row membership/hash/version readback must equal the immutable authorized candidate; completed-only responses and successful callback doubles are insufficient.
- Observe physical old/new/old products after both post-check failure and materialized-but-failed-CAS, including reconstructed stores/service/workers. A pointer or manifest old/new/old without real predecessor product rematerialization is failure. Lost ownership/newer winners cannot be overwritten by stale restore; uncertain recovery is critically blocked.

## Dependency graph and execution waves

| Plan | Needs | Creates | Checkpoint | Wave |
|---|---|---|---|---|
| 14-01 | Existing Curator/parser/policy/store; installed local environment | Capability/injection/provenance and durable advisory tracer | No | 1 |
| 14-03 | Existing definition publisher/manager/document store | Typed schema lane, captured-format guard and preservation | No | 1 |
| 14-02 | 14-01 provider/durable seam | Independent source projection and committed baselines | No | 2 |
| 14-04 | 14-01/02/03 lineage, evidence, base/format | Canonical processor/validator/dispatch, authenticated shared reader, independent staging/safety | No production activation; materialization unqualified until 06 | 3 |
| 14-06 | 14-04 authorized canonical dispatch and reader/observer contracts | Exact candidate→physical products, verified hashes/versions and fenced durable recovery | No production activation | 4 |
| 14-05 | 14-01/02/03/04/06 outputs | Shared evidence verifier, explicit decisions, bounded owner handoff | Blocking provider/migration decision; exact live preconditions | 5 |

Same-wave files do not overlap. Shared runtime/publisher/sync-service files are ordered by dependencies. Plans 01/02/03/04/05/06 have 2/2/2/3/3/2 tasks; no implementation task modifies more than five files. Plan 06 extracts real physical publication/recovery rather than overloading admission or silently reducing its scope. The user's approximate five-plan guidance is expanded to six under the explicit follow-up authorization for this slice. Read-only estimate calibration returned factor 1, zero samples, confidence low; projected tokens in numerical plan order are 24k/38k/36k/49k/26k/42k, advisory estimates rather than measured execution costs.

## Pending live/capability gates — none passed by planning

| Gate | Required evidence / owner | Current state |
|---|---|---|
| G14-01 | Public native unattended proposal operation, exact schema/version/lifecycle and implemented qualified adapter | NOT ESTABLISHED / native disabled |
| G14-02 | Operation-specific supported identity, exact server scope, expiry/revocation and no browser dependency | NOT ESTABLISHED for native unattended; delegated query success is separate |
| G14-03 | Complete machine-checkable native proposal/citations with actual source/base identity | NOT ESTABLISHED; fixture/import is not live proof |
| G14-04 | Independent fresh exact-source corroboration, novel candidate and negative lookalike | Offline implementation planned; live declaration/telemetry/identity bindings unverified |
| G14-05 | Real durable review/checkpoint/restart/replay and unchanged advisory authority | Existing baseline passes; new tracer pending |
| G14-06 | Complete legacy/TMDL target captures, preserving all parts, separate schema approval, exclusive writer, normalized readback and old/new/old restore | Pending; no target swap or definition call |
| G14-07 | Exact inherited 03.7 prerequisites: 03.1-19/20, 07-01–06, all eleven Phase 09 summaries, every Phase 13 roadmap summary and passing verification; exact 03.8 prerequisites: 03.7-01–12, 11-01–16, 13-01–22 and unqualified passed/no prohibited markers; Phase 03.8 own acceptance; resolved 13 count and accepted 20 finalization before 21; signed accepted corrected-target immutable deployment/implementation | BLOCKED / upstream owner handoff; no count weakening, offline substitution, duplicate repair or probe |
| G14-08 | 30 consecutive shadow days, ≥200 independent expert adjudications, zero critical failures, escalation recall 1, recall ≥.90, 95% Wilson lower precision ≥.98, all AI-SPEC slice/citation/injection/replay gates and three approvers; exact provider/model/prompt/schema/policy/source/base binding | BLOCKED/PENDING; offline tests cannot accumulate the real shadow window |
| G14-09 | Least-privilege writer/target ownership/fence/CAS, exact candidate/product hashes, five direct consumers and pinned version reads, physical predecessor rematerialization after post-check and pre-CAS failure across restart, real usage/cost/deadline and immediate kill | Plan 06 offline implementation planned; no fixed-success materializer or pointer-only restore; owned live evidence pending |

Additional human decisions: explicit provider branch, exact pair/scope release and **separate** schema/target migration authorization; lack of human availability is not approval. Existing target values are tenant `262a3a77-7d74-4684-8937-897d98d2a17a`, subscription `890c9bfc-d09c-4143-9ce5-465e75e3eecc`; historical rollout in another target does not qualify.

Unified Deployment owns prerequisite rollout, release capability/observer bindings and immutable image proof. Phase 14 consumes accepted receipts and never substitutes source presence for deployed acceptance. Phase 13 Plan 22/count ambiguity, if unresolved in current upstream artifacts at execution, is an explicit preflight block rather than permission to edit that phase.

## Multi-source coverage audit

“COVERED” means a concrete implementation or enforced prerequisite/decision task exists. It does **not** mean implemented or live-passed. Unsupported native capability is intentionally covered as an explicit deny/decision branch; missing public capability/adapter remains a disclosed blocker.

| Source | ID | Feature / constraint | Plan/task | Status |
|---|---|---|---|---|
| GOAL | Phase 14 | Agent-led evidence/proposals, deterministic measured admission, exact-product separate publisher/recovery, capability-gated native and truthful Foundry branch | 01–06 | COVERED |
| REQ | AMNT-01 | Curator neutrality, native denial, truthful provider selection | 01-1/2, 05-1/2 | COVERED |
| REQ | AMNT-02 | Novel source pairs, independence, durable baseline/parity | 02-1/2 | COVERED |
| REQ | AMNT-03 | Restart/review/decision lineage, canonical dispatch and physical recovery, advisory authority invariance | 01-1/2, 02-2, 04-1/2, 06-1/2 | COVERED |
| REQ | AMNT-04 | Typed schema/base/target/format lane and controlled migration | 03-1/2, 05-2/3 | COVERED |
| REQ | AMNT-05 | Measured allowlist, canonical rows, independent exact-product publisher/convergence/rollback | 04-1/2/3, 06-1/2, 05-1/3 | COVERED |
| REQ | AMNT-06 | Authenticated owned prerequisite/deployment release, native proof, cost/kill/recovery/canary/human gates | 04-1/2/3, 06-1/2, 05-1/2/3 | COVERED |
| CONTEXT | D-01 | Agent advisory, inventory/scope/policy/publisher authorities retained | 01-1, 04-1/2/3 | COVERED |
| CONTEXT | D-02 | Native-first gated; unsupported reasons; no private/browser automation; explicit Foundry | 01-1/2, 05-1/2/3 | COVERED |
| CONTEXT | D-03 | Immediately executable real-store dual-source offline tracer | 01-1/2 | COVERED |
| CONTEXT | D-04 | Genuine source discovery and stored incremental baseline | 02-1/2 | COVERED |
| CONTEXT | D-05 | Separate typed schema proposal and authorization | 03-1, 05-2/3 | COVERED |
| CONTEXT | D-06 | Legacy/TMDL preservation and separately approved migration | 03-2, 05-2/3 | COVERED |
| CONTEXT | D-07 | Canonical deterministic admission, exact-product publisher/convergence/replay/cost/kill and physical restore | 04-1/2/3, 06-1/2, 05-3 | COVERED |
| CONTEXT | D-08 | Offline permitted; live prerequisite gates/Unified Deployment; no upstream rewrite | 01-1/2, 05-1/3 | COVERED |
| CONTEXT | D-09 | Exact tenant/subscription and no existing-environment mutation | 01-1, 03-2, 05-1/3 | COVERED |
| CONTEXT | D-10 | Small tracer plans, exact tests, no code during planning/STATE/commit/branch/subagent/deploy | All plan scope/output contracts; planning file allowlist | COVERED |
| RESEARCH | G14-01/02/03 | Native UI vs MCP vs Foundry vs item REST; identity/output proof not inferred | 01-1/2, 05-1/2 | COVERED |
| RESEARCH | G14-04 | Real source independence, exact support, direction and scope; no confidence truth | 02-1, 04-1 | COVERED |
| RESEARCH | G14-05 | Batch/proposal/review/checkpoint/provenance reconstruction/idempotency | 01-1/2, 02-2 | COVERED |
| RESEARCH | G14-06 | Closed schema ops/base, full unknown-part/ID/binding preservation, readback/default elision, no fake CAS | 03-1/2, 05-3 | COVERED |
| RESEARCH | G14-07 | Authenticated exact corrected deployment, immutable implementation, inherited preconditions/count, Plan 20→21 and upstream acceptance | 04-1/2/3 common reader, 05-1/3 same verifier/preconditions | COVERED |
| RESEARCH | G14-08 | Complete inherited quality thresholds/three approvals and lineage invalidation | 04-1, 05-1/3 | COVERED |
| RESEARCH | G14-09 | Exclusive publisher/validation/stage/audit/target ownership/fence/CAS, exact products and physical independent consumer restore | 04-2/3, 06-1/2, 05-1/3 | COVERED |
| RESEARCH | Responsibility map | Existing coordinator/leases; no new scheduler or hosted runtime; backend scope/evidence; publisher-only definition work | 01, 02, 03, 04 | COVERED |
| RESEARCH | Preview limits | Query row limits not exhaustive evidence; no automatic binding assumptions, inherited rules not enforced policy, no native rollback assumption | 02-1 exact evidence; 03-2 preservation; 05-1/3 proof/restore | COVERED |
| RESEARCH | Identity/data protection | No browser/ROPC/private UI; getDefinition credentials not given to curator; sanitized captured schema projection only | 01, 03, 05 | COVERED |
| RESEARCH | Retention/region/preview risk | No inferred conversation retention, cross-region consent, production SLA or tenant-setting changes | 05-1/2 evidence/decision gate; no native transport | COVERED |
| RESEARCH | Bounds | 50/200/40; 8k/1.2k normal, 2k hard output; 2 retries/repairs, 60s attempts; outer deadline/cumulative cost | 01 regressions, 04-3 | COVERED |
| RESEARCH | Runtime state | Additive versioned stores, historical records preserved, no backfill/rehost/service rename or secret/config migration | 02-2, 03-1/2, 05-3 | COVERED |
| RESEARCH | Package legitimacy | Existing stack only; SUS packages need blocking human verification before any new install/rebuild | Every threat model; no installation tasks | COVERED |
| RESEARCH | Observed vs supported | Delegated UI/MCP query success not autonomous authoring; fixture/native/import provenance separate | 01-1/2, 05-1/2/3 | COVERED |
| RESEARCH | Inverse edges | Do not delete intentional host/member inverse pairs on model advice | 02-1 evidence constraints, 03 typed review | COVERED |
| RESEARCH | Legacy retirement | Recorded Jan 31, 2027 deadline informs migration urgency, not permission to create another copy/cut over | 03-2, 05-2/3 | COVERED |
| RESEARCH | OQ-1 | Native unattended operation/identity not established→disabled; provider-integration/security owners; first-party proof and qualified adapter required | 01 unchanged, 05-1/2/3; research disposition table | COVERED, capability pending |
| RESEARCH | OQ-2 | Native machine output not established→disabled; provider-integration/steward owners; complete actual proposals/citations required | 01 unchanged, 05-1/2/3; research disposition table | COVERED, capability pending |
| RESEARCH | OQ-3 | Upstream/deployment-owned pending; exact inherited summaries/status/count/20→21/accepted implementation attestations | 04-1/2/3, 05-1/3; research disposition table | COVERED, acceptance pending |
| RESEARCH | OQ-4 | Adopted initial Application depends_on Application pair class and description-only review class; steward owns exact live pair/schema rubric | 02-1, 03-1, 04-1, 05-1/2; research disposition table | COVERED, exact live approval pending |
| RESEARCH | OQ-5 | Publisher/deployment/governance-owned preservation/concurrency, full capture/exclusive writer/readback/real restore gates | 03-2, 06-1/2, 05-1/2/3; research disposition table | COVERED, target qualification pending |

Excluded from this audit as out of scope: Phase 03.8 every-page adoption, production remediation, replacing inventory/approval authority, hosted-agent rehosting and changes to independent Phase 03.1 closeout. These are preserved exclusions, not missing Phase 14 tasks.

## Review findings addressed before handoff

- Provider-neutral injection initially could have trusted a returned mapping: all providers now traverse the real parser before durable dispatch.
- Concrete `aclose` assumption conflicts with protocol injection: Plan 01 explicitly handles optional close/ownership.
- Pointer absence and copied replay can yield vacuous safety: require nonempty seeded pointer and independently reconstructed replay.
- Run source ID currently comes from connection config: bind actual captured manifest/observation lineage rather than stamping old evidence with the run ID.
- Current dependency tags already generate deterministic edges: a clearly proposed opt-in exact-ID declaration allows a non-fabricated absent-edge test without removing a real deterministic edge. Its live availability remains unverified.
- Existing validator and publisher both deny model edges: Plan 04 explicitly extends both through separately trusted maintenance authorization while retaining both default denials.
- Existing five-consumer callback repeats a manifest boolean: it cannot be used for maintenance acceptance; independent deployed receipts/bindings remain mandatory.
- Checker blocker 1: sparse policy mapping now has a required trusted canonical materializer and actual processor→ordinary validator→durable dispatch positive in 04-1.
- Checker blocker 2: Plan 06 extracts candidate-bound real products, exact hash/version checks and predecessor rematerialization after both post-check and failed-CAS, with restart and winner-safe recovery. Plan 05 depends on 06.
- Checker blocker 3: MaintenanceRelease requires authenticated exact prerequisite/deployment/implementation attestation; the same verifier powers runtime and CLI, with explicit inherited/count/order/wrong-target/unaccepted-deployment/offline-substitution negatives.
- Checker blocker 4: all five research questions now have concrete dispositions, accountable owner roles and blocking gates. Native remains not-established/disabled; upstream and target qualification remain pending, never live accepted.

## Revision checks — planning artifacts only

Read-only checks executed for this revision:

- `query frontmatter.validate <plan> --schema plan` and `query verify.plan-structure <plan>`: all six plans valid, zero errors/warnings; revised 04/05/06 checked again after their substantive edits.
- `query check.decision-coverage-plan .planning/phases/14-agent-led-ontology-maintenance .planning/phases/14-agent-led-ontology-maintenance/14-CONTEXT.md`: passed, 10/10 decisions covered, no uncovered items. An initial invocation omitted the required context argument and correctly failed closed; the corrected explicit-path invocation is the passing result.
- Local Python/YAML/text audit: all six AMNT IDs covered, 2–3 tasks per plan, leading tracer and automated checks present, at most five files per implementation task, exact file ownership, dependency/wave ordering and zero same-wave overlap; Plan 05 depends on 06 in wave 5.
- Source audit: all five OQ IDs have explicit dispositions/owner roles/blocking gates; roadmap lists six plans, Plan 06 maps to AMNT-03/05/06, changed action blocks have no forbidden scope reductions/fenced code, and revised plan whitespace is clean. Research's pre-existing Markdown line-break whitespace is retained.
- SHA-256 comparisons: Plan 01, STATE, Plans 02/03 and CONTEXT unchanged; all roadmap bytes before Phase 14 and all non-AMNT requirement lines unchanged. Only the seven listed planning artifacts were edited by this revision.

Exact changed files: `14-04-PLAN.md`, `14-05-PLAN.md`, new `14-06-PLAN.md`, `14-RESEARCH.md`, `14-VALIDATION.md` under this Phase 14 directory; `.planning/ROADMAP.md` Phase 14 section only; `.planning/REQUIREMENTS.md` AMNT-03/05/06 mapping rows only. No git command or implementation test is part of these revision checks.

All new task tests remain MISSING until the implementation owners create/run them. No prerequisite, production/native release, physical product behavior or live acceptance is established by a structural planning check.

## Sign-off checklist

- [x] Research and relevant actual code read; existing 87-test baseline executed
- [x] Six-plan revision frontmatter/structure and 10/10 decision coverage validation recorded
- [x] Requirements, decisions, research constraints and goal have plan coverage
- [x] Waves have no same-wave file conflicts; each task has an automated check
- [x] No source implementation, upstream plan/STATE edit, commit, branch, deploy or cloud mutation by planning
- [ ] New RED→GREEN tests executed by implementation owners
- [ ] Independent checker approval if required by caller before Plan 01 execution
- [ ] Accepted upstream corrected-target release and native capability decision
- [ ] Separate human approvals and live quality/convergence/restore/cost/kill evidence

Keep `nyquist_compliant: false` and `wave_0_complete: false` until implementation supplies the missing tests and evidence. A structural plan check is not Nyquist completion or live acceptance.
