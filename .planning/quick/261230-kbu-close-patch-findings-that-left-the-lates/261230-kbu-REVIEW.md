---
phase: quick-261230-kbu
reviewed: 2026-12-30T17:19:17+08:00
depth: standard
files_reviewed: 7
files_reviewed_list:
  - src/fabric_pipelines/vulnerability_pipeline.py
  - src/intelligence/vulnerability/exposure_projection.py
  - src/intelligence/vulnerability/exposure_provenance.py
  - src/onboarding/registry.py
  - src/onboarding/service.py
  - tests/test_aum_provenance_reconciliation.py
  - tests/test_subscription_onboarding.py
findings:
  critical: 0
  warning: 0
  info: 0
  total: 0
  necessity: 0
status: clean
---

# Quick Task 261230-kbu: Code Review Report

**Reviewed:** 2026-12-30T17:19:17+08:00
**Depth:** standard
**Files Reviewed:** 7
**Status:** clean

## Summary

Re-review at `53e235fa7`, which addresses IN-01 and IN-02 of the previous review. Both are resolved, and no defect was
found in that commit. No open findings remain outside the accepted limits in the SUMMARY.

The commit changes `registry.py`, `service.py` and the two test files. The other three files have the same blob hashes
as in the previous review.

### IN-01 (two copies of the one-active-connection rule): resolved

- `check_subscription_free` (`src/onboarding/registry.py:459-479`) is now the only implementation. `_insert_checked`,
  `save` and `_ensure_addable` (`src/onboarding/service.py:1344-1354`) all call it, and no reference to the old private
  helpers remains.
- `add` keeps the stripped `tenant_id` and `subscription_id` (`service.py:306-307`), so the pre-check compares the same
  values the registry stores and runs before `_credential_secret_ref`. The credential scope and environment mappings
  now receive the stripped values too.
- `client_id` is still passed unstripped from `add`. `CredentialReference.__post_init__` strips it, and it is not part
  of the rule, so this has no effect.
- `test_add_rejects_a_padded_duplicate_before_storing_its_secret` failed when run against the parent commit's
  `service.py` (loaded in memory): the secret writer had stored the secret.

### IN-02 (no test of the new closure branch on the publication path): resolved

- `test_unscanned_connection_findings_close_on_the_publication_path`
  (`tests/test_aum_provenance_reconciliation.py:779-805`) runs `load_slim_exposure_history` and
  `materialize_temporal_exposure_tables_slim`, which `src/fabric/projection_coordinator.py` uses, then projects and
  reconciles with `slim.provenance`.
- With the unscanned non-legacy branch of `aum_observation_dropped` disabled in memory for replay, the test failed on
  `authoritative_patch_snapshot`. It therefore depends on the new branch.
- It covers the `seen-only-on-old` history. The previous review's one-off slim probe also covered `seen-on-both`, and
  the three source files behind that path are unchanged.

## Run offline

- `tests/test_aum_provenance_reconciliation.py` and `tests/test_subscription_onboarding.py`: 99 passed.
- The 98 test files that match the registry, onboarding service or exposure module names: exit with no failures
  reported. The full suite was not run.
- `ruff check` on the seven files: passed.
- The two in-memory probes described above. No source file, test file or `uv.lock` was changed.

---

_Reviewed: 2026-12-30T17:19:17+08:00_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
