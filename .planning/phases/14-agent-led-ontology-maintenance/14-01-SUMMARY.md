---
phase: 14-agent-led-ontology-maintenance
plan: "01"
subsystem: ontology-discovery
tags: [offline, advisory, foundry, capability-gate, provenance, restart, tdd]
status: complete
requires:
  - phase: existing-ontology-discovery
    provides: Curator protocol, strict parser, durable store, shadow policy and publisher test helpers
provides:
  - Typed native capability denial and explicit Foundry fallback attribution
  - Protocol-only curator injection with correct resource ownership
  - Whole-document validation and sanitized bounded provenance for every injected provider
  - Real-store dual-source advisory review and restart/replay tracer
affects: [14-02, 14-04, 14-05]
tech-stack:
  added: []
  patterns: [server-owned-provider-selection, strict-provider-boundary, advisory-only-review]
key-files:
  created:
    - src/ontology_discovery/planner_capabilities.py
    - tests/test_ontology_planner_capabilities.py
    - tests/test_ontology_agent_maintenance.py
  modified:
    - src/ontology_discovery/runtime.py
    - src/ontology_discovery/coordinator.py
    - tests/test_ontology_discovery_runtime.py
    - docs/ontology-discovery-operations.md
key-decisions:
  - "Keep native unattended planning closed; only an explicitly authorized fallback selects Foundry."
  - "Append server-created provider_receipt to durable result metadata only after parsing the closed ProposalBatch."
  - "Borrow injected curators; close only the runtime-owned default."
  - "Repair the directly coupled legacy test fixture rather than relax parsing."
requirements-addressed: [AMNT-01, AMNT-03]
requirements-completed: []
actuals:
  tokens: 15150
  tasks: 2
  commits: 0
duration: 10min
completed: 2026-10-19
---

# Phase 14 Plan 01: Offline Advisory Planner Boundary Summary

**Foundry advisory proposals now cross a provider-neutral strict parser boundary with bounded durable attribution, explicit native denial, and real-store review/restart proof without authoritative graph changes.**

## Completion boundary

Both tasks are implemented and the complete regression gate passes. The parent
repaired the directly coupled legacy fixture after the executor correctly
stopped rather than weaken parsing. The fixture now uses a complete response,
real batch citations and a nonempty valid deterministic relationship; the
advisory edge remains excluded. Plan 01 is complete offline, not a claim of
native capability, deployment acceptance or completed phase requirements.

No commits, branch switches, pushes, installs, cloud/probe operations, definition
operations, or environment changes were performed. STATE, ROADMAP, REQUIREMENTS,
later plans and deployment artifacts were not edited by this executor. Existing
dirty runtime scheduler authorization/history changes were preserved.

## Tasks implemented

### Task 1 — Provider boundary and durable advisory tracer

- Added typed server-owned `PlannerSelection` and `select_planner`, with
  `UnsupportedPlannerCapability` and three closed reason codes:
  `native_public_operation_unavailable`,
  `native_unattended_identity_unsupported`,
  `native_structured_output_unavailable`.
- Native denial happens before transport at selection, runtime composition and
  processor invocation. A forged native selection or provider metadata cannot
  enable an unavailable adapter. Explicit fallback retains requested native /
  selected Foundry and the native denial reason.
- `ProductionConnectionProcessor` depends on `contracts.Curator`;
  `build_production_runtime` accepts keyword-only protocol injection and
  selection without removing environment/root validation, pinned default
  Foundry construction or `ProposalPolicy(shadow_mode=True)`.
- Only the owned default curator is closed. Injected closeable and
  protocol-only objects remain externally owned.
- Every returned provider document crosses the real `parse_proposal_batch`
  against the trusted `EvidenceBatch`. The model receives scope/generation
  context, never leases, reviews, checkpoint payloads or run write authority.
- The existing store's durable result metadata contains `provider_receipt`;
  `result.proposals` remains unchanged for existing consumers. No store schema
  or `ProposalBatch` fields were added. Receipts have a fixed allowlist,
  requested/selected provider, execution classification, fallback reason,
  response/prompt/schema hashes and bounded pinned-version attribution.
  Providers without metadata explicitly retain unavailable provenance.

### Task 2 — Adversarial expansion

- Added real-curator repair-budget cases for extra fields, unknown citations,
  foreign endpoints, wrong batch identity, uncited imported native narrative,
  mutation instructions and malformed typed values.
- Added missing/single/aliased source, reversed direction, stale generation,
  stale freshness, contradiction, foreign-scope fact and foreign-identity cases.
  Parser-valid negatives cross actual shadow policy, accepted review and
  reconstructed store/checkpoint decisions; other cases reject before dispatch.
- Cancellation, source-generation replacement and deadline changes are checked
  before dispatch and after the awaited provider response, immediately before
  durable result marking. Failed/late work never becomes a dispatched result.
- Transport retries and reversed delivery order preserve proposal identity.
  Reconstructed already-dispatched batches cause zero additional provider calls.
- Provider failures, malformed metadata access and oversized injected output
  fail closed with sanitized bounded failure classifications, not successful
  empty batches. Receipts never include prompts, raw source rows, usage/token
  objects, response IDs or exception bodies.

## Non-vacuous authority and restart evidence

`test_dual_source_review_survives_restart_without_authority_change` uses actual
`OntologyRunStore`, claimed runs/checkpoints, `BoundedEvidenceProcessor`,
`OntologyCurator`, a scripted Responses transport, the actual parser,
`ProposalPolicyCoordinator`, steward review/CAS and independent reconstruction.

The simulated source fixtures are independently authored raw resource-tag and
AppDependencies records, with distinct original-record hashes and exact fixture
inventory bindings. Both assert Application `depends_on` Application in the
same direction. The proposed `aiops.dependencyResourceIds` opt-in tag is not a
claim about an existing tenant setting. A colliding-name foreign-scope decoy
remains inert metadata rather than an authorized endpoint.

The test seeds and reads an actual nonempty deterministic `generation-1` through
existing publisher/storage test helpers before advisory processing. The proposed
Application dependency is absent from those deterministic edges. Publication,
stage and pointer-promotion methods are replaced with forbidden writers after
seeding; no Act or definition authority is passed to the advisory path.

Assertions prove:

- The positive proposal is `policy_eligible=True`.
- Accepted review is durable with identical review revision after reconstruction.
- `admitted=False` both before and after restart.
- The proposal ID and sanitized checkpoint decision remain identical.
- Reconstructed batch/result/receipt match their persisted values.
- Replay makes zero new provider calls.
- The policy candidate and stored generation relationships equal the original
  nonempty deterministic edge set.
- Nonempty active-pointer bytes are **byte-identical** before and after review
  and restart.

## TDD and verification results

All pytest invocations used the existing virtualenv with
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1`,
`-p no:cacheprovider`; final count reporting additionally used `-o addopts=''`.
No Phoenix plugin workaround was implemented in product code.

| Verification | Result |
|---|---|
| Task 1 RED, new tests before implementation | Collection failed: missing `planner_capabilities` module |
| Task 1 initial GREEN | 8 passed |
| Task 2 RED, oversized injected complete document | Failed: expected rejection did not occur |
| Additional metadata-sanitization RED | Failed: raw metadata exception escaped |
| Final new modules | **42 passed in 1.32s** |
| Final exact Task 1 tracer selector plus capability module | **11 passed in 0.88s** |
| Full required five-module baseline plus initial 39 new tests | **125 passed, 1 failed in 1.27s** |
| Five-module baseline excluding the already-failed legacy fixture | **86 passed, 1 deselected in 1.32s** |
| Final combined new modules + five baseline modules, same explicit exclusion | **128 passed, 1 deselected in 1.54s** |
| Scoped `ruff check` on all five owned Python files | Passed |
| `git diff --check` | Passed |
| Parent final five-module task command, no exclusion | 100 passed |
| Parent expanded maintenance/runtime/coordinator/live-evidence/collector command with explicit count reporting | **154 passed in 2.09s**, no exclusions |
| Parent final expanded command including original generation/publication and publisher-identity baselines | **183 passed in 2.35s**, no exclusions |
| Parent scoped Ruff including the repaired runtime test | Passed |

The deselected test was actually run and failed in the full run; it is not an
unexamined or silently skipped test. No `skip`/`xfail` was added to any test.
An ancillary formatter check reported layout differences in fixtures and
existing coordinator code; mandatory scoped Ruff lint is clean and no broad
format-only changes were made.

## Resolved coupled fixture regression

**File:** `tests/test_ontology_discovery_runtime.py`

**Test:** `test_cli_main_real_composition_persists_evidence_proposal_and_dispatch`

Its `FakeCurator.propose` returns `status: "proposed"`, omits `batch_id`,
`missing_evidence` and required proposal fields, and cites
`opaque-missing-evidence` despite there being no evidence records. The formerly
unchecked result now correctly fails strict validation, so the expected
publication dispatch is not created.

The parent repaired that fixture with a valid complete document, trusted
batch ID, actual evidence reference and all required proposal fields. A valid
deterministic Application hosted_on VirtualMachine edge supplies the batch's
evidence and remains unchanged in dispatch; the proposed inverse edge is
shadow-excluded. The entire regression runs without deselection, skip or xfail.
No parser or shadow-policy relaxation was needed.

## Deviations and limitations

- `[Rule 2 - Missing critical boundary]` Added a conservative serialized-output
  admission bound for injected providers using the existing 2,000-token hard
  maximum and chars/4 estimator; without it an injected giant missing-evidence
  string could pass schema validation and become durable.
- `[Rule 1 - Provider error disclosure]` Sanitized errors from optional provider
  metadata access, suppressing raw provider exception chains in boundary failures.
- User-requested no-commit/no-state workflow supersedes executor defaults.
  No atomic commits or metadata/state commits were created.
- Native unattended authoring remains **unsupported on current evidence**.
  No native client, browser/cookie automation or successful native no-op exists.
- Provenance classifies simulation/import separately from live execution;
  source fixtures and scripted Foundry responses are not tenant receipts.
- Production evidence acquisition, maintenance admission, definition migration,
  live acceptance and upstream prerequisite repair remain outside this plan.
- No implementation stubs were found that prevent the owned advisory path.
  No new network/auth/definition trust surface was introduced.

## Handoff

Started: 2026-10-19T13:54:41Z. The executor changed the five owned Python files
and this summary. The parent repaired the coupled runtime fixture, updated
the related operations documentation, and verified the full regression.
Source remains uncommitted; release ownership stays with Unified Deployment.

## Self-Check: PASSED

All five owned Python files and this canonical summary exist. All five Python
files compile without writing bytecode; scoped lint and whitespace checks pass.
No commit existence checks apply because this execution deliberately created
zero commits. The previously failing coupled fixture gate now passes.
