---
phase: quick-261231-m4t
reviewed: 2026-12-31T06:29:00Z
depth: standard
files_reviewed: 6
files_reviewed_list:
  - .github/workflows/ci.yml
  - pyproject.toml
  - tests/test_ci_backend_shards.py
  - tests/test_exposure_history_slim.py
  - tests/test_exposure_history_streaming.py
  - docs/pilot/CICD.md
findings:
  critical: 0
  warning: 0
  info: 0
  total: 0
  necessity: 0
status: clean
---

# Quick task 261231-m4t: Code Review Report

**Reviewed:** 2026-12-31T06:29:00Z
**Depth:** standard
**Files Reviewed:** 6
**Status:** clean

## Summary

I reviewed the committed content of the six files from commit 8309b16f0. I found no realistic defect in this change.

## Narrative Findings (AI reviewer)

No findings.

## What was checked

**Each collected test runs exactly once.** I ran collect-only on the real repository for the full suite, the
`ci_dedicated` selection and all twelve shard selections.

- The full suite collects 16,636 cases and the dedicated entry collects exactly the two memory tests.
- The twelve shards plus the dedicated entry equal the full collection as a multiset.
- The conftest shard hook partitions before `-m` deselects, so every other test stays in the shard it was in before.
  Only the two memory tests left their shards.

**The `backend` check fails closed.**

- `-m` with a marker that matches nothing exits 5 on this repository (collect-only).
- With `python` stubbed to return 1 or 5, the workflow's script returns the same code for shard 0, shard 11 and
  `dedicated`.
- A failed matrix entry makes `needs.backend-tests.result` something other than `success`, and the unchanged gate
  rejects it.

**Bash.** The array construction and quoting of `"not ci_dedicated"` produce the intended arguments. The
`--ci-shard-index=dedicated` text that substitution puts into the unused branch is never run.

**Memory tests.** The only change to either file is the `@pytest.mark.ci_dedicated` line. The assertions and the
300,000-row default are unchanged. Neither test has a skip marker.

**Shard tests.** `tests/test_ci_backend_shards.py` passed (16 passed). The removed literal checks on the shard index and
count are covered by the new test, which runs the workflow's own script.

**Other consumers.** A search of `tests`, `scripts`, `infra`, `docs` and `.github` found no consumer of the matrix
entry names or artifact names that the new entry breaks.

## Observations (not findings)

- GitHub's shell for a `run` step with no `shell:` key is `bash -e {0}`, without `pipefail`. `-eo pipefail` applies
  when `shell: bash` is set. The script has no pipeline, so it behaves the same either way.
- One existing test, `test_live_plan_freshness_uses_the_source_clock_when_available` in
  `tests/test_remediation_identity_and_audit_continuity.py`, puts the current time in a parameter ID, so its ID differs
  between processes. Sharding is by position, so it still runs once. I normalised that timestamp when comparing
  collections. This change did not introduce it.

## Not verified

I did not run the two memory tests or any shard, and no CI run was observed. The speed gain and the memory tests'
behaviour when run alone on a GitHub runner remain to be measured.

---

_Reviewed: 2026-12-31T06:29:00Z_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
