---
phase: 14-agent-led-ontology-maintenance
plan: "05"
subsystem: ontology-maintenance-release
status: blocked
offline_status: complete
live_status: blocked
tags: [offline-verifier, ed25519, owner-handoff, foundry, native-disabled]
requires:
  - phase: "14-01/02/03/04/06"
    provides: "Offline Curator/evidence/schema/admission and actual local products/recovery"
provides:
  - "Saved-file CLI using the exact shared runtime authenticated reader"
  - "Positive offline and complete synthetic live-schema cases, signed negatives and runtime denial parity"
  - "Runbook and closed unsubmitted request with honest blocked acceptance"
affects: ["14-live-acceptance", "unified-deployment-handoff"]
tech-stack:
  added: []
  patterns: ["operator-pinned trust only", "shared live receipt validation", "request is not authority"]
key-files:
  created:
    - scripts/validate_ontology_agent_maintenance.py
    - tests/test_ontology_maintenance_release_evidence.py
    - docs/ontology-agent-maintenance.md
    - .planning/phases/14-agent-led-ontology-maintenance/14-RELEASE-REQUEST.json
    - .planning/phases/14-agent-led-ontology-maintenance/14-ACCEPTANCE.md
    - .planning/phases/14-agent-led-ontology-maintenance/14-LIVE-GATE.json
    - .planning/phases/14-agent-led-ontology-maintenance/14-05-SUMMARY.md
  modified:
    - src/ontology_discovery/maintenance_release.py
key-decisions:
  - "Foundry proposals plus deterministic governance is the proposed implementation branch, not authenticated production selection."
  - "Native remains unsupported/disabled; a receipt cannot implement a missing adapter."
  - "Migration=none, not approved migration; all schema operations remain review-only."
  - "Unified Deployment is sole cloud owner; no Phase14-except01 additions to frozen 338 package."
  - "Missing live trust, corpus, deployment, quality, approvals and observations remain blocked."
requirements-addressed: [AMNT-01, AMNT-04, AMNT-05, AMNT-06]
requirements-completed: []
actuals:
  tokens: 26255
  tasks: 1
  commits: 0
duration: "19min30s through final verification"
started: "2026-10-19T16:14:28Z"
verified_at: "2026-10-19T16:33:58Z"
completed: 2026-10-19
---

# Phase 14 Plan 05: Offline Verifier Complete; Live Acceptance BLOCKED

**Saved bundles now use the exact Ed25519 runtime authentication contract,
including corrected-target owned live receipt bindings; the actual unsigned
request remains closed with no rollout or owner acceptance.**

This is deliberately a **blocked execution summary**, not a successful live
phase or production acceptance summary. No STATE, ROADMAP or REQUIREMENTS
update, git operation, commit, cloud operation, network request, package install
or nested agent was performed.

## Task outcomes

| Task | Status | Evidence / remaining boundary |
|---|---|---|
| 1 — offline verifier/tests/runbook | **Complete offline** | Positive saved offline artifact, positive synthetic live-schema case, signed negatives, CLI/runtime denial equivalence; focused 174 tests and full 914-test regression pass |
| 2 — branch/migration decision | **Disposition recorded; exact production approval BLOCKED** | Proposed Foundry branch; native disabled; migration=none. No exact approved live pair request or role signatures, captures or migration approval inferred |
| 3 — owner handoff and imported acceptance | **BLOCKED at precondition** | Same local shared-reader live-release gate exits 1. Closed request saved but not submitted, signed, endorsed or executed; no accepted live receipts imported |

`actuals.tasks` counts only the one fully completed task. Task 2's bounded
decision record is not counted as an authenticated exact production release.
No routine human prompt was needed: the user supplied implementation direction
and migration=none is the honest disposition without exact captures/approval.

## Implementation

* CLI requires `--input`, `--output`, `--mode offline-qualification/live-release`;
  reports independent offline/native/prerequisite/migration/admission/live
  statuses and nonzero requested-live denial.
* It accepts no trust/key/control/clock/root override and constructs no cloud,
  model or browser client. Production uses the existing operator-owned public
  runtime trust configuration only; tests inject isolated trust in Python.
* `MaintenanceReleaseReader.read_saved` authenticates the same fresh pinned
  release/control as runtime `.read` and additionally requires complete saved
  envelope equality, including signatures. There is no second script-side
  verifier or weakened prerequisite interpretation.
* Native remains unsupported even with forged “qualified adapter”, delegated
  UI/MCP query, definition identity, narrative/private-endpoint/cookie/expired-
  delegation proof. Foundry is never labeled native.
* The runbook documents exact inherited corpus/count/order/current-plan,
  target/deployment/freshness/approval/evaluation conditions and owner receipt
  contracts; OQ-1–OQ-5 have explicit dispositions, accountable roles and gates.
* The bounded request preserves unknown IDs/digests as null and signatures/
  endorsements absent. Local paths/observed hashes identify source records,
  not deployment authority. No original/copy/analytical-model retargeting.

## Necessary narrow shared-verifier maintenance exception

The user explicitly permitted this exception if existing shared behavior
prevented the requirements. All fixes remain in
`src/ontology_discovery/maintenance_release.py`, covered by the owned new tests:

1. **[Rule 2 — prerequisite subset omission]** Existing verification could
   accept caller-specified target subsets. Require exactly 03.7 and 03.8,
   preserving every inherited number and 22-summary expectation. Missing-status
   summaries no longer count as completed.
2. **[Rule 1 — order was completion-only]** Original Plan 20/21 check compared
   completion text/digest mention, not accepted finalization before Plan 21
   start. Live purpose now requires accepted summary fields, exact prerequisite
   digest reference and timezone-aware strict 20-completed < 21-started <=
   21-completed. Existing isolated offline fixtures remain explicitly offline.
3. **[Rule 2 — exact live target/plans/evidence missing]** Live purpose now pins
   corrected tenant/subscription, requires Foundry lineage, actual corresponding
   current-plan hashes and bound inherited-precondition digest, plus independently
   authenticated local owned receipt files for deployment/security/source/replay/
   target preservation/quality/budget/kill/fences/products/recovery/five consumers.
   Enclosing release approvals bind exact receipt bytes. Offline-only signatures
   cannot become a live release by changing purpose.
4. **[Rule 2 — exact product/consumer binding]** Require all actual registered
   canonical/typed/health/quality product names, row hashes and pinned Delta
   versions, catalog digest, exact OLD/NEW/restored products across both failure
   windows and restart, genuinely changed dependency product, and five distinct
   observers bound to the same measured candidate/product fingerprint.
5. **[Rule 2 — saved-envelope substitution]** The added reader seam prevents a
   caller input from replacing the server-pinned envelope or altering only its
   signatures while presenting an otherwise valid payload.

No thresholds, approval roles, upstream counts, target pins, expiry/revocation
requirements or inherited independent blockers were weakened. These are local
verification contracts, not a new Fabric API, deployment system or collector.
Existing production observer/materializer binding denials remain unchanged.

## Actual verification

Every pytest command used the existing environment, with:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest -p no:cacheprovider -o addopts=''
```

| Check | Actual result |
|---|---|
| RED before CLI existed | Collection failed with missing `scripts.validate_ontology_agent_maintenance` |
| Initial focused GREEN | 129 passed |
| Intermediate focused plus inherited admission | 193 passed |
| Final focused Plan 05 + live-evidence selector | **174 passed in 10.72s** |
| Final full inherited command below | **914 passed, 8 warnings in 522.54s** |
| Scoped Ruff on script/new tests/shared verifier | **All checks passed** |
| AST parse without bytecode | Passed |
| Request JSON / closed authority invariants / all local record hashes | Passed |
| Actual Task 3 precondition CLI | **Exit 1, BLOCKED**, no production trust configured |

Final full selector:

```bash
-q tests/test_ontology*.py tests/test_fabric_sync_service.py \
  tests/test_aiops_fabric_ontology_comparison.py \
  tests/test_exposure_ontology_roundtrip.py \
  tests/test_collect_ontology_maintenance_evidence.py
```

An earlier full run was stopped while still running because the final receipt/
consumer binding checks had changed after its collection. It is **not counted
as a passed run**; the final full command above was restarted against final
source and completed successfully. No test skip/xfail/exclusion was added.

The eight pre-existing FastAPI `on_event` deprecation warnings originate in
`src/api/app.py`/FastAPI and remain out of scope. A file-wise whitespace scan
found the already-existing trailing space in shared verifier `_phase_dir`
(now line 193); it was visible in the initial file read and was not changed.
No new stub/TODO/FIXME/skipped-test markers were found in the changed Python.
Empty/null request fields are deliberate closed missing evidence, not
implemented live artifacts. No live human-review check is claimed executed.

## Genuine blocked acceptance and precise owner dependencies

The real saved request's gate reports offline PENDING (no actual offline
attestation supplied), native UNSUPPORTED, prerequisites BLOCKED, migration
NONE, admission BLOCKED and live BLOCKED.

1. **Upstream phase owners:** actual exact inherited accepted corpus and all
   current plans; 03.1's independent live blocker remains intact. Actual local
   diagnostics deny `prerequisite_summary_unfinished:03.1-19` for 03.7 and
   `prerequisite_summary_missing:03.7-01` for 03.8.
2. **Phase 13 owner:** only 20 summaries currently exist; 21/22 are absent and
   verification is `gaps_found`. Reconcile the required 22 contract and supply
   accepted Plan 20 finalization→Plan 21 start/acceptance, without lowering the
   count, fabricating summaries or waiving original conditions.
3. **Unified Deployment/security:** accepted corrected-target immutable exact
   Phase 14 image/code/identity/template/root/connection/workspace/item evidence.
   Merged source, wrong-target history, test qualification and the current
   temporary frozen 338 package cannot substitute.
4. **Security/attestor/steward/governance:** operator-pinned live public trust,
   current controls/revocation/freshness and independently signed digest-bound
   exact pair/scope/version approvals. General user autonomy does not provide
   those identities or signatures.
5. **Quality/evidence owners:** actual >=30-day window, >=200 adjudications,
   unchanged inherited recall/precision/escalation/slice/citation/injection
   gates, plus exact real independently originated source captures.
6. **Existing publisher/observer/deployment owners:** deployed exact candidate/
   product/catalog hashes and versions, remote fencing, physical predecessor
   restore after both post-check and actual failed-CAS windows across restart,
   five direct independent consumers, budget/real-price/latency/kill/revoke and
   qualified production observer/materializer bindings.

Only those owners deliver/import accepted authenticated local receipts.
Rerun the exact command in `14-ACCEPTANCE.md` after the dependencies exist;
runtime still rechecks before invocation/admission/dispatch/stage/materialize/
CAS/restore. Zero wait/polling/cloud actions are authorized by this request.
Migration remains none; a consequential migration needs its own exact request,
full captures and separate operation-specific approvals.

## Artifacts and honesty checks

The closed request and actual gate are byte-bound in `14-ACCEPTANCE.md`.
All source records in the request were verified against their actual local
SHA-256 values. The report is a blocked result, not proof of a signature check
having run without configured trust. All five OQ dispositions and owners are
present in the runbook, report and acceptance matrix.

No production keys, browser credentials, cloud access or live captures were
used. Test private/public keys are isolated simulations, not selectable by
production input. No secrets are persisted. No additional network endpoint,
schema-write capability or collector/deployment lane was introduced.

## Metrics method

`actuals.tokens` uses chars/4, not harness tokens: new owned artifact characters
plus the realized shared-file unified diff and this summary, rounded up.
Because git operations were prohibited, the original shared file was exactly
reconstructed in memory by reversing this session's explicit patches; its
original **645 lines** were asserted. The measured shared-file unified diff is
**18,470 characters**. No baseline file or extra artifact was written.
Commits are zero by direction. The summary is blocked rather than `complete`;
no phase/requirement completion or state advancement is claimed.

## Self-Check: PASSED

All eight owned files exist. The request's local-source hashes, exact request/
gate byte binding, acceptance-record request/report hashes and actual BLOCKED
live result were verified. Final scoped Ruff passes; the final full suite
reports 914 passing tests with only the eight inherited warnings. No missing
file, skipped test, stub or fabricated live acceptance was found. No commit
existence check applies because git operations/commits were explicitly
prohibited; no STATE/ROADMAP/REQUIREMENTS update was performed.
