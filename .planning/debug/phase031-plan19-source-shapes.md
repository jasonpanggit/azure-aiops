---
status: awaiting_human_verify
trigger: "Implement and test the three Phase 03.1 Plan 19 source-shape fixes identified by the read-only diagnosis. Do not run any Azure/Fabric mutation, deployment, publication, refresh, job, Terraform apply, image build/push, or pointer update. Do not commit. Work in the existing dirty checkout and preserve unrelated changes."
created: 2026-09-13T15:43:55+08:00
updated: 2026-09-13T16:49:00+08:00
---

## Current Focus

hypothesis: Confirmed — three deterministic provider-contract mismatches independently prevent exact workload evidence: wrong KQL tag field, assessment rows excluded at ingestion, and missing nested digest/provider-time handling in workload matching.
test: Await human confirmation that the source-level implementation and local validation satisfy the requested checkpoint without running prohibited live mutations.
expecting: User confirms the source-shape fixes are accepted while acknowledging live exact workload round-trip remains blocked by absent monitored AKS evidence.
next_action: Ask the user to confirm fixed, or report any remaining source-level failure.
reasoning_checkpoint:
  hypothesis: "The Plan 19 workload evidence path is false-empty because ContainerImageInventory KQL requests Tag instead of live ImageTag, ingestion passes only defender_subassessments instead of classified container assessments plus compatible subassessments, and matching omits resourceAdditionalData.Digest while allowing acquisition completed_at to stand in for missing workload provider time."
  confirming_evidence:
    - "The ImageTag regression test directly observes unchanged KQL projecting Tag and fails."
    - "The nested assessment direct test returns malformed_defender_digest, and the assessment ingestion parameter persists zero deployments while the subassessment parameter passes."
    - "Source inspection directly shows completed_at included in workload observed_at fallback and no explicit missing-provider-time reason."
  falsification_test: "The hypothesis would be wrong if unchanged source passed tests requiring Tag=ImageTag, assessment-driven ingestion, nested Digest matching, and no deployment when either provider event time is absent."
  fix_rationale: "Alias only the live query field, widen only the workload evidence input to the two supported Defender families while filtering assessments through the existing container classifier, parse only documented digest shapes, and remove time fallback from the fields used by the exact join."
  blind_spots: "No live monitored AKS workload exists in the canary, so query compilation and end-to-end Fabric/ontology round-trip cannot be validated locally; provider payload variants beyond the diagnosed assessment and established subassessment fixtures remain untested."
  candidate_causes:
    - "code: hard-coded query/input/extractor contracts are inconsistent with the live provider shape"
    - "data: canary Container Insights tables are empty because no monitored AKS workload is present"
  and_gate: "The historical live failure requires code contract repair plus non-empty monitored workload data to pass end-to-end; each code defect is independently reproducible, while the external data blocker is intentionally not repaired or masked."
known_pattern_candidate: None; the knowledge base has adjacent container publication/replay incidents but no matching source-shape or provider-time diagnosis.
bug_class: Bohrbug (deterministic data-shape/API-contract mismatch)
candidate_causes:
  - "code: hard-coded source field names and row-family selection do not match live provider contracts"
  - "data: the canary currently has no Container Insights workload rows, independently preventing live round-trip validation after code repair"
and_gate: "yes for the historical false-empty path (all three code mismatches can independently block an exact relationship); no for unit-level reproduction of each mismatch; the external absent-workload condition remains an independent live blocker"

## Symptoms

expected: Monitor image inventory projects the live ImageTag field into the canonical downstream tag contract; workload matching supports live digest-bearing Defender assessments while retaining legitimate subassessment compatibility; exact digest joins use supported provider event time and fail closed within the 15-minute window.
actual: Monitor query projects Tag from ContainerImageInventory; ingestion feeds defender_subassessments into workload matching despite digest-bearing live records being assessments; workload parsing omits properties.resourceAdditionalData.Digest and does not explicitly fail closed when provider event time is absent.
errors: Live-evidence source-shape diagnosis found no monitored AKS workload in the canary and identified the three contract mismatches above.
reproduction: Inspect the named source paths and execute focused tests covering ImageTag aliasing, assessment/subassessment inputs, nested Digest extraction, provider event-time extraction, and missing-time no-match behavior.
started: Identified during Phase 03.1 Plan 19 read-only diagnosis; exact introduction date not supplied.

## Eliminated

## Evidence

- timestamp: 2026-09-13T15:50:00+08:00
  checked: Phase 03.1 Plan 19 scope and live evidence
  found: Plan 19 explicitly requires exact Defender digest to supported Container Insights workload evidence and keeps Phase 4 blocked when the path is unknown; current live evidence remains blocked because the canary has zero monitored AKS/Container Insights inventory rows.
  implication: The requested source fixes are in scope, but documentation/evidence must not be changed to passing and live deployment validation is impossible in this task.

- timestamp: 2026-09-13T15:50:00+08:00
  checked: src/onboarding/monitor_logs.py
  found: CONTAINER_IMAGE_INVENTORY_QUERY projects Tag directly from ContainerImageInventory.
  implication: The fixed KQL does not compile against the diagnosed live schema exposing ImageTag; aliasing ImageTag to Tag preserves the downstream row contract.

- timestamp: 2026-09-13T16:05:00+08:00
  checked: src/onboarding/ingestion_service.py workload call
  found: Ingestion passes only query_results['defender_subassessments'] to activate_workload_partitions even though QueryCatalog independently acquires defender_assessments and the existing Defender normalizer classifies container-image assessments.
  implication: Live digest-bearing assessment rows never reach workload matching; assessment rows should be included while retaining subassessment rows.

- timestamp: 2026-09-13T16:05:00+08:00
  checked: src/intelligence/vulnerability/workload_inventory.py digest and time extraction
  found: _defender_digest reads only top-level imageDigest/image_digest and properties.additionalData imageDigest; it omits properties.resourceAdditionalData.Digest. _defender_observed_at accepts ambiguous normalized fields and additionalData.publishedTime, while workload observation construction substitutes completed_at when TimeGenerated is absent.
  implication: The live assessment digest is missed, and missing provider observation time can be replaced by acquisition time before the exact 15-minute join instead of failing closed.

- timestamp: 2026-09-13T16:05:00+08:00
  checked: Existing workload tests and source fixtures
  found: Existing happy-path tests exercise only properties.additionalData.imageDigest plus properties.timeGenerated subassessment-style rows; no test covers assessment resourceAdditionalData, ingestion compatibility for both row families, ImageTag aliasing, or absent provider event time.
  implication: The diagnosed regressions are unguarded and can be reproduced with focused unit/integration tests in the existing container exposure test module.

- timestamp: 2026-09-13T16:05:00+08:00
  checked: Spectrum-based fault localization prerequisites
  found: No currently failing test covers these supplied live shapes, so there is no failing/passing per-test coverage spectrum to rank.
  implication: SBFL is skipped; deterministic regression tests and working backwards from the live contracts are the appropriate route.

- timestamp: 2026-09-13T16:05:00+08:00
  checked: Git status for target source and test files
  found: The four target source files and tests/test_container_image_exposure.py are clean; tests/test_api_semantic.py and numerous unrelated files are already modified.
  implication: Changes can be isolated to clean target files and the debug session file while preserving unrelated dirty-checkout work.

- timestamp: 2026-09-13T16:10:00+08:00
  checked: Initial focused pytest invocation
  found: Test collection was blocked before project code loaded because an auto-discovered Phoenix plugin raises a Python 3.11 dataclass mutable-default ValueError.
  implication: This is an unrelated local test-environment plugin issue; rerun with PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 to isolate the repository tests.

- timestamp: 2026-09-13T16:12:00+08:00
  checked: Focused test run with plugin autoload disabled
  found: The new ImageTag alias assertion fails because the query still contains `Repository, Tag, _SubscriptionId`.
  implication: Root cause 1 is reproduced deterministically before any source fix.

- timestamp: 2026-09-13T16:18:00+08:00
  checked: Remaining new assessment, provider-time, and ingestion tests
  found: Four tests fail as predicted. Direct nested assessment matching reports malformed_defender_digest; both missing-time cases cannot reach explicit time reasons because the digest is unrecognized; assessment ingestion publishes zero deployments. The existing subassessment ingestion parameter passes.
  implication: Root causes 2 and 3 are reproduced, and preserving subassessment compatibility is an observed acceptance constraint.

- timestamp: 2026-09-13T16:25:00+08:00
  checked: Focused regression tests after source changes
  found: All six selected cases pass: ImageTag alias, nested assessment digest/provider time, missing Defender time, missing workload time, assessment ingestion, and legacy subassessment ingestion.
  implication: The fixes address the reproduced contracts directly; broader adjacent tests and lint remain required.

- timestamp: 2026-09-13T16:32:00+08:00
  checked: Directly relevant test modules
  found: tests/test_container_image_exposure.py, tests/test_exposure_source_checkpoints.py, and tests/test_queries.py all pass (88 tests).
  implication: Existing exact digest, source partition/LKG, acquisition, query catalog, and container projection behavior remains compatible.

- timestamp: 2026-09-13T16:32:00+08:00
  checked: Repository-standard `uv run ruff check .`
  found: Ruff reported one agent-authored FURB162 in the new boundary test plus 27 unrelated pre-existing violations in infra/scripts and scripts.
  implication: Fix the one in-scope lint issue and verify changed files clean; do not alter unrelated dirty/out-of-scope scripts.

- timestamp: 2026-09-13T16:36:00+08:00
  checked: Ruff after correcting the in-scope boundary test
  found: All five changed Python files pass Ruff. Repository-wide Ruff still reports exactly 27 violations, all in unrelated infra/scripts and scripts files.
  implication: The implementation is lint-clean; the repository-wide command remains non-zero solely because of pre-existing out-of-scope debt preserved as requested.

- timestamp: 2026-09-13T16:42:00+08:00
  checked: Fix-acceptance revert and reconfirm
  found: With only the four source-file fixes stashed, five driving cases failed and the legacy subassessment parameter still passed; after restoring the named stash, all six selected cases passed.
  implication: The source changes, rather than unrelated checkout state or test changes, cause the corrected behavior and preserve subassessment compatibility.

- timestamp: 2026-09-13T16:49:00+08:00
  checked: Final focused diff and no-op/deletion guard
  found: The source diff is targeted and additive: one KQL alias, one typed input-selection helper, dynamic/JSON assessment parsing, and fail-closed event-time classification. It does not delete matching behavior or weaken assertions.
  implication: The fix addresses the confirmed source contracts rather than suppressing workload projection.

- timestamp: 2026-09-13T16:49:00+08:00
  checked: Mutation testing availability
  found: No Stryker, mutmut, or Cosmic Ray configuration is present.
  implication: The mutation signal is skipped explicitly; specified regression oracles plus revert/reconfirm provide the available anti-overfitting evidence.

- timestamp: 2026-09-13T16:49:00+08:00
  checked: Related Phase 03.1 operational documentation
  found: No directly related document states that ingestion, publication, current time, or provider vulnerability publication time may substitute for workload join evidence time.
  implication: No documentation update is necessary; live evidence remains correctly blocked.

- timestamp: 2026-09-13T16:49:00+08:00
  checked: Final targeted tests and changed-file lint
  found: All 88 directly relevant tests pass and Ruff passes all five changed Python files after source restoration.
  implication: Local source-level implementation is validated; only the explicitly external live workload prerequisite remains.

## Resolution

root_cause: "Three provider source-shape mismatches: ContainerImageInventory query projects nonexistent Tag instead of aliasing ImageTag; ingestion excludes defender_assessments from workload matching; workload matching omits properties.resourceAdditionalData.Digest and substitutes acquisition completion time for absent workload provider time while lacking explicit missing-time unknown reasons."
fix: "Alias live ImageTag to canonical Tag in fixed KQL; pass classified container assessments plus compatible subassessments into workload matching; accept mapping/JSON resourceAdditionalData and nested Digest; whitelist provider event-time fields, remove completed_at from workload observed_at, and emit explicit missing/malformed provider-time unknown reasons."
verification:
  target_test:
    result: pass
    detail: "Six focused source-shape cases pass after failing against baseline source."
  mutation_check:
    result: skipped
    reason_if_skipped: "No Python mutation runner is configured."
    mutant_killed: false
  no_op_deletion:
    result: pass
    deletion_justified_by_rca: true
    detail: "Only unsafe time fallbacks were removed; query/input/parsing behavior was added."
  adjacent_tests:
    result: pass
    suites_run:
      - "tests/test_container_image_exposure.py"
      - "tests/test_exposure_source_checkpoints.py"
      - "tests/test_queries.py"
    detail: "88 tests passed; changed-file Ruff passed. Repository-wide Ruff has 27 unrelated pre-existing violations."
  revert_and_reconfirm:
    result: pass
    bug_returned_on_revert: true
    fixed_on_reapply: true
  guardrail_verdict: accepted
  external_blocker: "The canary has no monitored AKS workload and zero Container Insights inventory rows, so no live exact digest-to-workload Fabric/ontology round trip can be demonstrated without later authorized environment work."
files_changed:
  - src/onboarding/monitor_logs.py
  - src/onboarding/ingestion_service.py
  - src/onboarding/defender_normalize.py
  - src/intelligence/vulnerability/workload_inventory.py
  - tests/test_container_image_exposure.py
oracle_type: specified
