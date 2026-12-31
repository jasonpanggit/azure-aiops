---
phase: quick-261230-kbu
plan: 01
subsystem: data
tags: [exposure, aum, patch-findings, gold-projection, provenance]

requires: []
provides:
  - "Shared AUM drop predicate used by history replay and Gold provenance"
  - "Findings on unscanned non-legacy connections close in fully authoritative subscriptions"
  - "Reconciliation fails on a leftover active finding on an unscanned connection"
affects: [exposure-publication, 03.7-publication-refresh]

actuals:
  tokens: 6625    # chars/4 over the realized source and test diff (26498 bytes)
  tasks: 3
  commits: 3

commits: 3
plan_head_before: 746181ad4eb6f50ba7af499d35e204e97c4e8453
plan_head_after: 5f2fbccd98445a632becf15d1c057cadbf1430d9

tech-stack:
  added: []
  patterns:
    - "One pure drop predicate, bound to replay inputs and to their Gold equivalents"

key-files:
  created: []
  modified:
    - src/intelligence/vulnerability/exposure_projection.py
    - src/intelligence/vulnerability/exposure_provenance.py
    - src/fabric_pipelines/vulnerability_pipeline.py
    - src/onboarding/registry.py
    - src/onboarding/service.py
    - tests/test_aum_provenance_reconciliation.py
    - tests/test_subscription_onboarding.py

key-decisions:
  - "An unscanned non-legacy connection's finding closes only when the subscription is fully authoritative and no scope reports the key pending"
  - "Provenance excludes dropped connections, but keeps the unfiltered candidates when none would remain so the gate still fails"

requirements-completed: [QUICK-261230-kbu]

coverage:
  - id: D1
    description: "Findings on an unscanned connection close once no authoritative scope reports them pending; history is unchanged"
    requirement: "QUICK-261230-kbu"
    verification:
      - kind: unit
        ref: "tests/test_aum_provenance_reconciliation.py#test_unscanned_connection_findings_close_once_no_scope_reports_them"
        status: pass
      - kind: unit
        ref: "tests/test_aum_provenance_reconciliation.py#test_non_authoritative_sibling_preserves_unscanned_connection_findings"
        status: pass
      - kind: unit
        ref: "tests/test_aum_provenance_reconciliation.py#test_unscanned_subscription_keeps_its_findings"
        status: pass
    human_judgment: false
  - id: D2
    description: "A leftover active finding fails reconciliation on authoritative_patch_snapshot"
    requirement: "QUICK-261230-kbu"
    verification:
      - kind: unit
        ref: "tests/test_aum_provenance_reconciliation.py#test_reconciliation_rejects_leftover_finding"
        status: pass
    human_judgment: false
  - id: D3
    description: "A preserved key is attributed to the evidence that keeps it open, on both Gold paths"
    requirement: "QUICK-261230-kbu"
    verification:
      - kind: unit
        ref: "tests/test_aum_provenance_reconciliation.py#test_preserved_key_is_attributed_to_the_evidence_that_keeps_it_open"
        status: pass
      - kind: unit
        ref: "tests/test_aum_provenance_reconciliation.py#test_preserved_key_attribution_matches_on_the_slim_path"
        status: pass
      - kind: unit
        ref: "tests/test_aum_provenance_reconciliation.py#test_dropped_legacy_observation_is_never_chosen_as_provenance"
        status: pass
    human_judgment: false
  - id: D4
    description: "The dev authoritative_patch_snapshot failure is resolved by a publication run"
    requirement: "QUICK-261230-kbu"
    verification: []
    human_judgment: true
    rationale: "Needs a live publication run that the owner has to authorize; this task ran offline only"

duration: 26min
completed: 2026-12-30
status: complete
---

# Quick Task 261230-kbu: Close patch findings that left the latest complete patch scan

**Exposure replay and Gold provenance now share one AUM drop predicate, so findings left on unscanned connections close in fully authoritative subscriptions and preserved keys name the evidence that keeps them open (offline results only).**

## Accomplishments

- `aum_observation_dropped` is the only place that decides whether an AUM observation is dropped. The replay filter,
  which both materializers call, and both Gold provenance paths use it.
- New rule: an unscanned, non-legacy connection's finding closes when every scanned scope of the subscription is
  authoritative and none reports the key pending. Only current-row selection is filtered; history is unchanged.
- The `authoritative_patch_snapshot` gate now fails on an active AUM fact left on an unscanned connection in a fully
  authoritative subscription.
- Gold provenance no longer picks a dropped connection. The persisted index rows, its contract version and the Gold
  generation identity inputs are unchanged.

## Task Commits

1. **Task 1: close unscanned-connection findings end to end** - `eee75f2ad` (fix)
2. **Task 2: fail publication on a leftover finding** - `ce985298b` (fix)
3. **Task 3: attribute a preserved key to the evidence keeping it open** - `5f2fbccd9` (fix)

## Observed failures before each change (RED)

- Task 1: `seen-on-both` failed with `authoritative_patch_snapshot`; `seen-only-on-old` left `['KB1', 'KB2']` current.
- Task 2: the gate case failed with `DID NOT RAISE ValueError`. The two preservation cases passed, as expected.
- Task 3: the partial-sibling case attributed KB2 to `demo`, the slim parity case failed with
  `authoritative_patch_snapshot`, and the sibling-only cases (history and index) named `legacy:sub-a`. A read-only
  one-off confirmed that the history-path cases also failed the gate. The fallback variants passed before and after.

## Verification (observed)

- `.venv/bin/python -m pytest tests/test_aum_provenance_reconciliation.py tests/test_exposure_history_slim.py tests/test_exposure_history_streaming.py tests/test_exposure_history_resume.py tests/test_exposure_observation_dedupe.py tests/test_exposure_projection.py tests/test_exposure_temporal_projector.py tests/test_vulnerability_pipeline.py tests/test_recover_aum_exposure_publication.py tests/test_fabric_sql_integration.py tests/test_fabric_sync_service.py -p no:warnings`
  : 348 passed, 1 skipped.
- `.venv/bin/python -m ruff check src tests`: All checks passed.
- Extra, not in the plan: 18 other test files (other importers of the changed modules and the two repository guards):
  455 passed.
- `uv.lock` unchanged. No cloud command, `uv sync` or `uv run` was run.

## Known limits

- "Not scanned" means `metadata_patch_snapshot` has no scope for the connection. `_patch_snapshot_rows` omits a scope
  that lacks one of the three AUM source families. The plan assumes the collector emits all three per connection and
  domain refresh rejects unavailable sources.
- "Unscanned" relies on the registry allowing one active connection per subscription and publication including every
  active connection. Review found that only `add` enforced the rule: `enable` and local seeding could reactivate a
  second connection. `ConnectionRegistry.save` now rejects any inactive-to-active change that would do so.
  `fabric/domain_refresh.py` publishes every active connection.
- Not covered by that rule: a `save` that moves an already-active connection to another active connection's
  subscription (an existing domain-refresh test builds that state), and registries that already hold duplicates.
  Publishing both fails on an identity collision when they find the same resource; publishing only one of them with
  `aiops-inventory activate --connection-id` could close the other's findings (read from code, not run).
- A normal publication job run creates a new source generation, so it recomputes current rows. A deliberate replay of
  an earlier generation resumes its checkpoint without replay, and the Gold generation identity does not cover the new
  selection rule (read from code, not run).
- Existing behaviour, not changed here: the scan `freshness` label is trusted without re-checking `freshness_at` at
  publication, and a finding recorded under `legacy-unknown-tenant` matches no real-tenant scan and stays open.
- That the two dev keys have the retired-connection cause is an inference. No live data was read.

## Deviations from Plan

The three planned tasks did not change behaviour or scope from the plan. Review follow-up went beyond the plan's
`files_modified`: `src/onboarding/registry.py` and `tests/test_subscription_onboarding.py` now enforce one active
connection per subscription on activation. Process notes:

- Each task has one commit with its test and code, as instructed, so there are no separate RED commits.
- The Task 2 gate test was renamed to `test_reconciliation_rejects_leftover_finding` when Task 3 parametrized it with
  the fallback variant (leftover on `demo`) and the index path.
- `aum_observation_dropped` was added to the module's `__all__`.
- The executor's commit-ledger file under `.git` was not written; `plan_head_before` is the `git rev-parse HEAD` value
  read before the first commit.
- STATE.md and ROADMAP.md were not edited, and planning documents were not committed; the orchestrator does that.

## Independent review

- A `gsd-code-reviewer` run, with its receipt, replaces the earlier rubber-duck review as this task's review of record
  (`261230-kbu-REVIEW.md`, status `clean`). Its two info findings were fixed in `53e235fa7`: one shared
  one-active-connection rule (`onboarding/registry.py`, `onboarding/service.py`), and a closure test on the publication
  (slim) path.

## Pending

- Publication run and live confirmation: needs owner authorization.

## Live run, 2026-12-31, and follow-up

The owner authorized building `da23dc0a9`, deploying it to the dev publication job and one run
(`aiops-dev-inventory-publication-k0t0t3x`, image `sha256:536efe0f…`).

- The two stale findings this task targeted are closed: replaying the check on the tables that run wrote found no extra
  finding.
- The run still failed `authoritative_patch_snapshot`, the other way round. Two updates had failed and then installed
  successfully within the same scan. The projection closes them because the latest event wins, but the check, and the
  list of pending keys, counted any failed attempt as pending.
- Follow-up: one shared rule, `pending_patch_findings`, now decides it in all three places. A read-only replay of the
  whole reconciliation on the live tables passed with this code. It has not been deployed or run.
- The review found the same mistake in the API's Patch priorities and provenance queries over the scan rows. Both now
  keep only the latest attempt of each update. That part needs an API deployment, which is not authorized yet.

### Confirmed live, 2026-12-31

Built from `17ac116e6` (publication job and API image `sha256:53ffe666…`) under the owner's authorization. Run
`aiops-dev-inventory-publication-povu473` succeeded, so the publication gate passed. The rebuilt view has 2 active
server KB entries, matching the 2 pending updates in the latest scan. API revision `aiops-dev-api--0000033` lists 5
server patch rows with no repeated update; the previous revision listed 12 with 4 repeated. The human verification
item in `261230-kbu-VERIFICATION.md` is for the owner to accept.

## Self-Check: PASSED

Commits `eee75f2ad`, `ce985298b` and `5f2fbccd9` are listed by `git log 746181ad4..HEAD`. With the review follow-up,
this task changed seven `src`/`tests` files (those under `key-files`). On the finished branch, the full backend suite in
four parallel shards had 7 failures, all in three deployment-script test files the branch does not change; those files
run alone gave 201 passed. `ruff check src tests` was clean.
