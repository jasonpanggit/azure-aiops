---
phase: quick-261231-qvm
reviewed: 2026-12-31T13:34:47Z
depth: standard
files_reviewed: 9
files_reviewed_list:
  - .github/workflows/ci.yml
  - infra/scripts/README-local-builds.md
  - infra/scripts/build-and-push.sh
  - infra/scripts/deploy.sh
  - scripts/ci_scope.py
  - tests/test_ci_scope.py
  - tests/test_deploy_drift_check.py
  - tests/test_parallel_image_builds.py
  - web/src/components/GovernanceSettingsEditor.tsx
findings:
  critical: 0
  warning: 0
  info: 3
  total: 3
  necessity: 0
status: clean
---

# Quick Task 261231-qvm: Code Review Report

**Reviewed:** 2026-12-31T13:34:47Z
**Depth:** standard
**Files Reviewed:** 9
**Status:** clean (no blockers or warnings; three info items remain)

## Summary

Review at `d9f0cced0`. It adds a ninth file, `web/src/components/GovernanceSettingsEditor.tsx`, to the
earlier review of eight. **The new wording matches the current source. No blocker or warning was found.**

The eight earlier files still hash to the values in the previous review receipt. Their verdict below is
carried over from that review; they were not re-read.

### Ninth file: `GovernanceSettingsEditor.tsx` (commit `bc3592b9c`)

The commit changes one string, the description of `fabric_data_agent_grounding_enabled` (line 73):
"Not working yet: leave this off. The Data Agent does not accept the API's sign-in (managed identity)."
Only this change and how it renders were reviewed, not the rest of the component. The file is identical
to the one on `origin/main`.

Checked against `_load_fabric_iq_adapter` (`src/api/runtime.py:3231`):

- **What the switch does:** with it on, a read that the graph does not serve calls
  `query_data_agent_as_workload` with `WorkloadFabricToken(credential())` (`runtime.py:3421-3428`). So it
  is the API's own sign-in, not the user's.
- **"Managed identity":** the environment-built runtime sets `mode="managed_identity"`
  (`runtime.py:3070-3073`), as do `infra/terraform/fabric_runtime_config.tf` and
  `fabric.config.deploy.yaml`.
- **"Does not accept":** recorded in `03.8-REALIGNMENT.md` (failed canary and probe, and Microsoft's
  documentation). It was not re-tested here.
- **"Leave this off":** a rejected call falls back to the OneLake projection after the failed attempt
  (`runtime.py:3443-3449`). A read with no ontology generation fails outright (`runtime.py:3401-3407`).
  Turning the switch on gains nothing in either case.
- **Scope of the claim:** the separate user-delegated `/api/v1/fabric-data-agent/query` route does not
  read this switch. The text speaks only of the API's sign-in, so it does not misdescribe that route.
- **Rendering:** the key is in `SWITCH_LABELS`, so "Saved as policy only" is not appended (lines 201 and
  208).

## Earlier verdict on the eight files (review at `bfaaf819e`)

**The earlier warning is fixed and no regression was found.** Between `29502876a` and `bfaaf819e` only
`infra/scripts/build-and-push.sh` and `tests/test_parallel_image_builds.py` changed. The other six files
were identical, so their verdict carried over from the review before. For `deploy.sh`, that review covered
only the drift-check change and the code around it.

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

### What that review ran (offline only, not re-run)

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

IN-01 and IN-02 are carried over and deliberately left open. IN-03 is new.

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

### IN-03: Plan 03.8-41 will make the new description wrong

**File:** `web/src/components/GovernanceSettingsEditor.tsx:73`
**Issue:** The text is right today. `03.8-41-PLAN.md` removes the managed-identity call, makes the same
switch gate `/query` under the user's sign-in, and has the owner turn it on. Its `files_modified` does not
list this file, so the page could still say "leave this off" afterwards.
**Fix:** Update the description, and add this file to that plan's scope, when the slice is carried out.

---

_Reviewed: 2026-12-31T13:34:47Z_
_Reviewer: the agent (gsd-code-reviewer)_
_Depth: standard_
