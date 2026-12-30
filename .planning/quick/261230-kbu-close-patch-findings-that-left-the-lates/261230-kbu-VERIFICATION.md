---
phase: quick-261230-kbu
verified: 2026-12-30T10:17:00Z
status: human_needed
score: 10/10 must-haves verified
covered_files:
  - ".planning/quick/261230-kbu-close-patch-findings-that-left-the-lates/261230-kbu-PLAN.md"
  - ".planning/quick/261230-kbu-close-patch-findings-that-left-the-lates/261230-kbu-SUMMARY.md"
  - "src/fabric_pipelines/vulnerability_pipeline.py"
  - "src/intelligence/vulnerability/exposure_projection.py"
  - "src/intelligence/vulnerability/exposure_provenance.py"
  - "src/onboarding/registry.py"
  - "src/onboarding/service.py"
  - "tests/test_aum_provenance_reconciliation.py"
  - "tests/test_subscription_onboarding.py"
covered_digest: "v4:sha256:68cbfae8e5592f68312e8a75d3b749ff74dd0d8ffe8181ea3f0292aa812c3b7e"
behavior_unverified: 0
overrides_applied: 0
re_verification:
  previous_status: human_needed
  previous_score: 10/10
  gaps_closed: []
  gaps_remaining: []
  regressions: []
human_verification:
  - test: "Live dev publication. With recorded, action-scoped owner authorization, run one publication from an image that contains commits eee75f2ad, ce985298b and 5f2fbccd9, using a new source generation."
    expected: "reconcile_exposure_gold passes (no authoritative_patch_snapshot failure), the Exposure view is rebuilt, and the served open patch keys match the latest complete patch scan or are explained by a non-authoritative scope."
    why_human: "Pending owner-authorized live verification. Building, deploying and running the job are live mutations, and this verification ran offline only. That the two stale dev keys come from an unscanned connection is an inference."
---

# Quick Task 261230-kbu Verification Report

**Task goal:** Close patch findings that left the latest complete patch scan in the Exposure projection
**Verified:** 2026-12-30T10:17:00Z
**Status:** human_needed (all offline must-haves verified; live publication pending owner authorization)
**Re-verification:** Yes, narrow refresh: the corrected SUMMARY only (no source or test change since the last pass)
**Base:** `746181ad4`. Commits checked: `eee75f2ad`, `ce985298b`, `5f2fbccd9`, `d8a395296`, `df57ebdd8`, `f41ef8f51`,
`53e235fa7`. `261230-mom` commits (HEAD `2e51c8bbe` at the time of writing) change none of the covered files.

## Re-verification (narrow)

Latest refresh: no commit follows `2e51c8bbe` and nothing outside `.planning/` is uncommitted. Only the SUMMARY
changed among the covered files. `check-gates --quick 261230-kbu` passes and `ruff check --no-cache src tests
scripts/aiops_hooks.py scripts/gsd_autoloop.py` is clean. The truth, artifact, link and probe results below are carried
forward, not rerun.

In the previous pass, `53e235fa7` had changed four covered files:

- `registry.py` now exports one rule, `check_subscription_free`. `_insert_checked`, `save` and `_ensure_addable`
  (`service.py`) all call it; the rule's condition is unchanged (diff read).
- `SubscriptionOnboardingService.add` now keeps the stripped tenant and subscription ids, so a padded duplicate is
  rejected before its secret is stored (`test_add_rejects_a_padded_duplicate_before_storing_its_secret` passes).
- `test_unscanned_connection_findings_close_on_the_publication_path` covers truth 1 on the slim path. With the new
  branch disabled in memory for replay, it fails on `authoritative_patch_snapshot`; unchanged code passes.

`261230-kbu-REVIEW.md` is `clean` at depth `standard` with a committed receipt, and
`check-gates --quick 261230-kbu` passes. This closes the earlier missing-review warning.

**No material defect found.**

| Path that can write an active record | Covered? |
|--------------------------------------|----------|
| `add`, `add_many` (through `_insert_checked`), including the ontology fixture `add` | Yes |
| `save`, inactive to active: `service.enable` (CLI and API), `local-spn`, `local` seeding | Yes |
| `save` by `update`, `map_metadata`, sync state saves and `disable` | No activation: they keep `is_active` or set it false, so they still work on duplicate records |
| `save` of an already-active record with a changed subscription | **No.** Stated limit; see Warnings |
| `advance_revision`, `delete`, `delete_many` | Activate nothing |

The writer search over `src`, `scripts` and `infra` and the CLI probes are from the previous pass and were not repeated.
One newly refused flow from `f41ef8f51` is intended but visible: `local-spn` or `local` seeding for a disabled
connection with an active sibling raises `DuplicateConnectionError`, which those CLI actions do not catch, so
`scripts/start-api.sh` (`set -e`) then does not start the API in local seed mode. Local development only.

| SUMMARY statement | Result | Evidence |
|-------------------|--------|----------|
| `key-files.modified` lists seven files | Corrected, accurate | `git diff --name-only 746181ad4..HEAD -- src tests` shows these seven and two `261230-mom` test files |
| Deviations: follow-up went beyond `files_modified` with `registry.py` and the onboarding test | **Still incomplete** | `src/onboarding/service.py` is also outside the PLAN's `files_modified` and is still not named here |
| Self-Check: seven `src`/`tests` files, those under `key-files` | Corrected, accurate | Same diff |
| The review is under "Independent review"; "Pending" lists only publication | Corrected, accurate | Review file; `check-gates --quick` passes |
| Review's two info findings fixed in `53e235fa7`: shared rule and publication-path test | Accurate | Diff, review file, probe (previous pass) |
| Not covered: moving an already-active connection to another's subscription; existing duplicates | Accurate, example incomplete | `local-spn` re-run with a changed `AZURE_SUBSCRIPTION_ID` also does it (earlier pass) |
| Full suite: 7 failures in three files the branch does not change; those files alone, 201 passed | Test results not observed by this verifier | Orchestrator-observed. Confirmed here only that the branch does not change the three files |
| Publication limits, checkpoint, freshness and `legacy-unknown-tenant` notes | Unchanged from earlier passes | Read, not run |

The task is the fix recorded in `.planning/STATE.md` under "Publication refresh (2026-12-30, closed)".

## Goal Achievement

### Observable Truths

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | In a fully authoritative subscription, a finding on an unscanned non-legacy connection closes once no authoritative scope reports it pending, and reconciliation passes | VERIFIED | Third branch of `aum_observation_dropped`; `test_unscanned_connection_findings_close_once_no_scope_reports_them` (both variants) passes and fails on base source |
| 2 | A still-pending key keeps its older-connection history and first-detected date | VERIFIED | `pending_subscription_keys` guard; the `seen-on-both` variant asserts `first_detected_at` is day 11 |
| 3 | A non-authoritative sibling, or a subscription with no scan, preserves the findings | VERIFIED | `test_non_authoritative_sibling_preserves_unscanned_connection_findings` and `test_unscanned_subscription_keeps_its_findings` pass |
| 4 | A leftover active AUM fact fails publication on `authoritative_patch_snapshot` | VERIFIED | Gate condition in `_authoritative_patch_reconciliation_coordinates`; `test_reconciliation_rejects_leftover_finding[conn-old-*]` passes and fails on base source |
| 5 | Legacy and scanned-connection behaviour, non-AUM evidence and observation history are unchanged | VERIFIED | Scanned and legacy branches of the predicate are equivalent to the removed code (read from the diff); non-AUM pass-through untouched; history rows asserted unchanged; listed test files pass |
| 6 | With a non-authoritative sibling, a preserved key is attributed to the older connection, with full history and with the provenance index | VERIFIED | `test_preserved_key_is_attributed_to_the_evidence_that_keeps_it_open` and `..._matches_on_the_slim_path` pass, both fail on base source |
| 7 | A newer mapped legacy observation that replay dropped is never chosen as provenance | VERIFIED | `test_dropped_legacy_observation_is_never_chosen_as_provenance[history,index]` passes, fails on base source |
| 8 | Replay and Gold provenance use one shared drop predicate | VERIFIED | Grep: one definition; replay calls it directly, Gold binds it with `partial` in `_bind_aum_observation_dropped`; no second copy of the drop logic |
| 9 | With no candidate left, both paths keep the unfiltered selection and publication still fails on `authoritative_patch_snapshot` | VERIFIED | `or candidates` / `or groups` fallbacks; `test_reconciliation_rejects_leftover_finding[demo-*]` passes on both paths |
| 10 | Gold generation identity inputs and the persisted index row format are unchanged | VERIFIED | `sync_service.py` has no diff; the provenance diff touches only `select` and its import |

**Score:** 10/10 truths verified (0 present, behavior-unverified)

### Required Artifacts

`verify.artifacts`: 4/4 passed.

| Artifact | Status | Details |
|----------|--------|---------|
| `src/intelligence/vulnerability/exposure_projection.py` | VERIFIED | Predicate, cached pending-key set, Gold binding, tightened gate |
| `src/fabric_pipelines/vulnerability_pipeline.py` | VERIFIED | Replay filter calls the predicate |
| `src/intelligence/vulnerability/exposure_provenance.py` | VERIFIED | `select(..., is_dropped=None)` excludes dropped connections |
| `tests/test_aum_provenance_reconciliation.py` | VERIFIED | Close, preserve, attribution and gate cases |

### Key Link Verification

`verify.key-links` reported 0/3 ("Target not referenced in source"). It did not find the target file path in the source; these are Python module imports, so each link was checked by reading the code.

| From | To | Status | Details |
|------|----|--------|---------|
| `exposure_projection.py` | `exposure_provenance.py` | WIRED | `_server_family_provenance` passes the same `is_dropped` to `ExposureProvenanceIndex.select` and `_select_server_provenance` |
| `vulnerability_pipeline.py` | `exposure_projection.py` | WIRED | Import and call in `_current_snapshot_observations` with `ExposureTemporalProjection` inputs |
| `exposure_history_slim.py` | `vulnerability_pipeline.py` | WIRED | `materialize_temporal_exposure_tables_slim` calls `_current_snapshot_observations`; `projection_coordinator.py` uses the slim path |

### Data Flow

In `projection_coordinator.py`, the same `datasets` feed `temporal_products_from_legacy` and later Gold projection, so the replay scope and pending-key sets and their Gold equivalents come from the same `metadata_patch_snapshot` and `silver_patch_snapshot_findings` rows. FLOWING (read from code; no live data).

### Behavioral Spot-Checks

| Check | Result | Status |
|-------|--------|--------|
| The 11 test files in the PLAN verify command (`.venv/bin/python -m pytest`) | Progress output shows 348 passes and 1 skip, no failures | PASS |
| `.venv/bin/python -m ruff check src tests` | All checks passed | PASS |
| New test file run against base `746181ad4` source in a temporary copy (since removed) | 9 failed, 18 passed: the new close, gate and attribution cases fail without the change | PASS |
| `tests/test_identifying_values_guard.py`, `tests/test_global_namespace_placeholders.py` | Passed | PASS |

The rows above are from the initial verification. From the second pass (not repeated; `53e235fa7` does not change the
rule's condition):

| Check | Result | Status |
|-------|--------|--------|
| Probe: `local-spn` and `local` seeding of a disabled connection with an active sibling (temporary home, synthetic values) | Rejected; registry unchanged | PASS |
| Probe: re-seed with no sibling; update of a disabled record beside an active one | Accepted | PASS |
| Probe: `local-spn` re-run of an active connection with the subscription changed to a sibling's | Accepted; two active | Stated limit |

Run at this re-verification:

| Check | Result | Status |
|-------|--------|--------|
| 19 files: the PLAN's 11, `test_subscription_onboarding`, `test_subscription_cli`, `test_connection_preflight`, `test_domain_refresh`, `test_inventory_refresh_endpoint`, `test_inventory_refresh_multi_connection`, `test_api_http`, `test_enterprise_settings_revision` | 633 passed, 1 skipped, exit 0 | PASS |
| `test_identifying_values_guard`, `test_global_namespace_placeholders` (in a six-file gate-test run of 117) | exit 0 | PASS |
| `.venv/bin/python -m ruff check --no-cache src tests` | All checks passed | PASS |
| Publication-path closure test with the new branch disabled in memory | Fails on `authoritative_patch_snapshot` | PASS |

The full backend suite was not run by this verifier. No probes are declared for this task.

**Full backend suite (orchestrator-observed, not run or read by this verifier).** Run after the passes above, in four
shards: 7 failures in `tests/test_api_authorization_deploy.py`, `tests/test_deployment_scripts.py` and
`tests/test_fabric_iq_plan_diagnostic.py`. Those three files run alone gave 201 passed. This is not a single green
full-suite run.

### Requirements Coverage

| Requirement | Description | Status | Evidence |
|-------------|-------------|--------|----------|
| QUICK-261230-kbu | Close patch findings that left the latest complete patch scan | SATISFIED offline | Truths 1 to 10; live effect pending |

### Anti-Patterns Found

No `TBD`, `FIXME`, `XXX`, `TODO`, `HACK` or `PLACEHOLDER` in added source or test lines (checked in earlier passes; the
added `53e235fa7` lines were read and have none). `uv.lock` and `pyproject.toml` have no diff.

### Warnings (not gaps)

**Activation is covered; a subscription change on an active record is not.** `local-spn` (local file registry only)
takes the subscription from the environment, so re-running it for an active connection after changing
`AZURE_SUBSCRIPTION_ID` to a sibling's subscription leaves two active connections. The API and CLI `update` cannot
change a subscription. This is within the SUMMARY's stated limit and the PLAN's single-connection assumption, so it is
not a must-have failure; guarding it is optional. The `d8a395296` comment's "one active connection" holds for adds and
activation, not for this case.

The other limits in the SUMMARY stand as recorded, subject to the "read, not run" notes above.

### Human Verification Required

#### 1. Live dev publication (pending owner authorization)

**Test:** With recorded, action-scoped owner authorization, run one publication from an image that contains the three Exposure behaviour commits (`d8a395296` is comment-only; `df57ebdd8`, `f41ef8f51` and `53e235fa7` change only connection onboarding, activation and tests), using a new source generation. STATE.md records the current publication job image as built from `76e9fac02`, which predates them.
**Expected:** No `authoritative_patch_snapshot` failure; the Exposure view is rebuilt; open patch keys match the latest complete patch scan or are explained by a non-authoritative scope.
**Why human:** Live mutation. Not run, not passed and not self-approved here.
**Who acts:** Owner authorizes; the operator or an authorized agent runs and records the result.

### Independent Review

`261230-kbu-REVIEW.md` (a `gsd-code-reviewer` run at `53e235fa7`, depth `standard`, status `clean`, no findings) and its
committed receipt cover the seven source and test files listed above. It is the review of record. This report is
verification, not that review.

### Gaps Summary

No gaps in the offline must-haves. The status is `human_needed` only because the live effect on dev is unverified and
publication is pending owner authorization.

---

_Verifier: gsd-verifier_
