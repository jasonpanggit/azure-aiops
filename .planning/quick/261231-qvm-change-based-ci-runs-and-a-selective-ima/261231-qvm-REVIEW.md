---
phase: quick-261231-qvm
reviewed: 2026-12-31T13:32:51Z
depth: standard
files_reviewed: 8
files_reviewed_list:
  - .github/workflows/ci.yml
  - infra/scripts/README-local-builds.md
  - infra/scripts/build-and-push.sh
  - infra/scripts/deploy.sh
  - scripts/ci_scope.py
  - tests/test_ci_scope.py
  - tests/test_deploy_drift_check.py
  - tests/test_parallel_image_builds.py
findings:
  critical: 0
  warning: 0
  info: 2
  total: 2
  necessity: 0
status: clean
---

# Quick Task 261231-qvm: Code Review Report

**Reviewed:** 2026-12-31T13:32:51Z
**Depth:** standard
**Files Reviewed:** 8
**Status:** clean (no blockers or warnings; two info items remain)

## Summary

Re-review at `bfaaf819e`. **The earlier warning is fixed and no regression was found.** Since the previous
review (`29502876a`) only `infra/scripts/build-and-push.sh` and `tests/test_parallel_image_builds.py`
changed. The other six files are identical, so their verdict carries over from that review; they were not
re-read. For `deploy.sh`, that review covered only the drift-check change and the code around it.

### WR-01: full build reusing an existing MCP tag (fixed)

`build_image` (`build-and-push.sh:383-386`) now refuses an existing `mcp-server` or `azure-mcp` tag unless
`AIOPS_FORCE_REBUILD=1`, which rebuilds the image. No path records an image it did not build. A refused
full build leaves `terraform.tfvars` unchanged, so `image_tag` and the `# --only` pins stay.

Regression checks on removing the reuse path:

- `setup-platform.py:694` is the only scripted caller found. Its default tag is timestamped, and a rerun
  with an `--image-tag` already pushed for the API was refused before this change too.
- API-only authorization releases and reviewed source builds do not reach the changed branch with a
  different result.
- A full build can now stop in its second batch after API and web were pushed under that tag. Nothing is
  recorded, and a new tag recovers, as the error message says.
- The two full-build tests cover the refusal after `--only` and the release of marked pins only.

### What was run (offline only)

- `test_parallel_image_builds.py`, `test_deploy_drift_check.py`, `test_ci_scope.py`: 50 passed.
- Those three with `test_deployment_scripts.py`, `test_setup_platform.py`,
  `test_specialist_manifest_packaging.py`, `test_topology_pipeline.py` and
  `test_vulnerability_intelligence.py`: one failure, a `ModuleNotFoundError` in a subprocess caused by a
  relative `PYTHONPATH=src`. That test passed (6 cases) with an absolute path.
- `/bin/bash -n` (3.2.57) on `build-and-push.sh`, Ruff on the changed test file, `git diff --check`: passed.
- `graphify affected "build_image"`: only `build_application_images` and the script itself.

No full suite, Azure calls, image builds or source edits.

## Narrative Findings (AI reviewer)

## Info

Both are carried over and deliberately left open.

### IN-01: The drift check cannot tell that a targeted app stayed on the old tag

**File:** `infra/scripts/deploy.sh:1053-1056`
**Issue:** `--only` leaves `image_tag` unchanged, and any app ending in `:<image_tag>` is accepted. An app
with a newly recorded digest that still shows the old tag is therefore reported `ok`. Any recorded digest
is also accepted for any app. This is no weaker than the earlier check for API and web.
**Fix:** Optional: compare each app with its own expected reference.

### IN-02: Readers reached through a test helper are not followed

**File:** `scripts/ci_scope.py:47-57`
**Issue:** `tests/network_baseline.py` reads a file under `.planning/`.
`tests/test_network_downstream_contracts.py` imports that helper and is not selected for a `.planning/`
change. `tests/test_network_prephase_baseline.py`, which uses the same helper, is selected, and `main`
runs everything.
**Fix:** Optional: treat non-test modules under `tests/` like the scripts in `_readers`.

---

_Reviewed: 2026-12-31T13:32:51Z_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
