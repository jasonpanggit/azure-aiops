---
phase: quick-261230-kbu
plan: 01
type: execute
wave: 1
depends_on: []
files_modified:
  - src/intelligence/vulnerability/exposure_projection.py
  - src/fabric_pipelines/vulnerability_pipeline.py
  - src/intelligence/vulnerability/exposure_provenance.py
  - tests/test_aum_provenance_reconciliation.py
autonomous: true
requirements: [QUICK-261230-kbu]

estimate:
  tokens: 55000
  raw_tokens: 55000
  tasks: 3
  confidence: low

must_haves:
  truths:
    - "In a subscription whose scanned patch scopes are all authoritative, an AUM finding known from a non-legacy connection that is no longer scanned closes once no authoritative scope reports it pending, and Gold reconciliation passes."
    - "A key that is still pending keeps its older-connection history, so its first-detected date does not change."
    - "A non-authoritative sibling scope, or a subscription with no scan, preserves the unscanned-connection findings."
    - "An active AUM fact left on an unscanned connection in a fully authoritative subscription fails publication on authoritative_patch_snapshot."
    - "Legacy and scanned-connection behaviour, non-AUM evidence and immutable observation history are unchanged."
    - "With a non-authoritative sibling, a key with older-connection history that leaves a scanned authoritative connection stays open, its Gold fact names the older connection, and reconciliation passes with full history and with the provenance index."
    - "A newer mapped legacy observation that replay dropped is never chosen as Gold provenance: a key kept open by a non-authoritative sibling's older evidence is attributed to that sibling and reconciliation passes."
    - "Replay and Gold provenance exclusion decide drops through one shared predicate."
    - "When exclusion would leave no provenance candidate, both paths keep the unfiltered selection and publication still fails on authoritative_patch_snapshot."
    - "Gold generation identity inputs and the persisted provenance index row format are unchanged."
  artifacts:
    - path: "src/intelligence/vulnerability/exposure_projection.py"
      provides: "Shared AUM drop predicate, per-projection pending key set and the tightened reconciliation gate"
      contains: "aum_observation_dropped"
    - path: "src/fabric_pipelines/vulnerability_pipeline.py"
      provides: "Replay filter that drops AUM observations through the shared predicate"
      contains: "aum_observation_dropped"
    - path: "src/intelligence/vulnerability/exposure_provenance.py"
      provides: "Connection exclusion in ExposureProvenanceIndex.select"
      contains: "is_dropped"
    - path: "tests/test_aum_provenance_reconciliation.py"
      provides: "Close, preserve, attribution and gate cases"
  key_links:
    - from: "src/intelligence/vulnerability/exposure_projection.py"
      to: "src/intelligence/vulnerability/exposure_provenance.py"
      via: "_server_family_provenance passes the same is_dropped callable to ExposureProvenanceIndex.select and _select_server_provenance"
    - from: "src/fabric_pipelines/vulnerability_pipeline.py"
      to: "src/intelligence/vulnerability/exposure_projection.py"
      via: "_current_snapshot_observations calls aum_observation_dropped with inputs from ExposureTemporalProjection"
    - from: "src/fabric_pipelines/exposure_history_slim.py"
      to: "src/fabric_pipelines/vulnerability_pipeline.py"
      via: "the slim (publication) path calls _current_snapshot_observations, so it needs no edit"
---

<objective>
Close patch findings that left the latest complete patch scan but were last recorded under an earlier,
non-legacy connection that is no longer scanned.

Purpose: today those observations are kept forever. When the same key was also seen on the current connection,
`reconcile_exposure_gold` fails on `authoritative_patch_snapshot` on every run, so the Exposure view is not rebuilt.
The same gate also fails while a sibling scope is non-authoritative: replay correctly keeps the key open from older
evidence, but Gold provenance still names the authoritative connection that no longer reports it.
Output: one AUM drop predicate shared by the replay filter (with one new rule) and Gold provenance exclusion, a
matching tightening of the gate, and focused tests.

Offline only. No Azure or Fabric command, publication run or deployment. The publication run that follows needs
separate owner authorization.
</objective>

<execution_context>
@.github/gsd-core/workflows/execute-plan.md
@.github/gsd-core/templates/summary.md
</execution_context>

<context>
@.github/copilot-instructions.md
@.planning/phases/03.7-fabric-publication-decoupling-and-query-scale/03.7-PUBLICATION-REFRESH-2026-12-30.md
@src/fabric_pipelines/vulnerability_pipeline.py
@src/intelligence/vulnerability/exposure_projection.py
@src/intelligence/vulnerability/exposure_provenance.py
@tests/test_aum_provenance_reconciliation.py

<interfaces>
`ExposureTemporalProjection` (frozen dataclass, no slots, `exposure_projection.py`):
- `aum_snapshot_scopes`, `authoritative_aum_scopes`: frozenset of (tenant, subscription, connection), casefolded
- `authoritative_aum_current_keys`: frozenset of (tenant, subscription, connection, current_key); only authoritative scopes
- `aum_legacy_retirement_coverage.fully_authoritative_subscriptions`: frozenset of (tenant, subscription)

`_current_snapshot_observations(observations, projection)` (`vulnerability_pipeline.py`) is called once per
current_key by both materializers, and by the test oracle `tests/exposure_history_reference.py`.

`_authoritative_patch_reconciliation_coordinates(datasets, facts)` (`exposure_projection.py`) returns
(expected, projected) coordinate sets.

Test helpers in `tests/test_aum_provenance_reconciliation.py`: `_finding`, `_snapshot`, `_merge_snapshots`,
`_gold_datasets`.

Gold provenance (`exposure_projection.py`): `_server_family_provenance` is the only caller of both
`_select_server_provenance` (full history) and `ExposureProvenanceIndex.select` (slim). It is reached from
`project_exposure_gold` (via `_server_gold_facts`) and from `_canonical_fact_coordinates` (used by the gate).
`_authoritative_patch_scopes(datasets)` returns casefolded (tenant, subscription, connection) to generation.
`_authoritative_aum_connections(datasets)` returns (tenant, subscription, current_key) to connection for pending keys.
The projection's scope and key sets come from `_authoritative_aum_snapshot_contract` (`fabric/dataset_mapper.py`).
Gold's equivalents: all `_patch_scope` values of `metadata_patch_snapshot`, `_authoritative_patch_scopes`,
`_authoritative_aum_connections` and `aum_legacy_retirement_coverage`.

Slim path (`exposure_history_slim.py`): `load_slim_exposure_history(batches, generation_id=...)`, then
`materialize_temporal_exposure_tables_slim(projection, history=...)` returns `current_rows` and `provenance`.
`project_exposure_gold(..., provenance_index=...)` and `reconcile_exposure_gold(datasets, gold, provenance)`.
The index `generation_id` must equal the current rows' `projection_generation_id`.
</interfaces>

<known_limits>
Record these in the SUMMARY. Do not engineer around them.
- "Not scanned" means `metadata_patch_snapshot` has no scope for the connection. `_patch_snapshot_rows` omits a scope
  that lacks one of the three AUM source families. The plan assumes the collector emits all three per connection and
  domain refresh rejects unavailable sources.
- "Unscanned" relies on publication combining every enabled connection (`fabric/domain_refresh.py`). Publishing one
  connection's generation alone for a two-connection subscription would close the other connection's findings.
- The later, separately authorized publication run needs a new source generation: an unfinished prepared checkpoint
  for the same generation resumes without replay (read from code, not run).
- That the two dev keys have the retired-connection cause is an inference. No live data was read.
</known_limits>
</context>

<tasks>

<task type="tracer" tdd="true">
  <name>Task 1: Close unscanned-connection findings end to end (history, current rows, Gold, gate)</name>
  <files>tests/test_aum_provenance_reconciliation.py, src/intelligence/vulnerability/exposure_projection.py, src/fabric_pipelines/vulnerability_pipeline.py</files>
  <behavior>
    - History: `conn-old` reports KB1 and KB2 (day 11); optionally `demo` reports KB1 and KB2 (day 12); `demo` then reports only KB1 (day 13). Parametrize over the optional step. Each step has its own generation, `observed_at` and `ingested_at`.
    - Expected in both variants: current rows hold only KB1; KB1 `first_detected_at` is the day 11 time; every earlier observation row is still present and unchanged; Gold facts are only KB1 on `demo`; `reconcile_exposure_gold` passes.
    - On current code the variant with day 12 fails the gate, and the variant without it leaves KB2 active on `conn-old`.
  </behavior>
  <action>
    Write the parametrized test first and confirm both variants fail for the reasons above. Drive the real path:
    `temporal_products_from_legacy`, `materialize_temporal_exposure_tables` (passing the previous step's
    `all_observation_rows` as `existing_rows`), `project_exposure_gold`, `reconcile_exposure_gold`. A small local helper
    for one scan step is enough.

    In `exposure_projection.py`, add to `ExposureTemporalProjection` a `functools.cached_property` returning a frozenset
    of (tenant, subscription, current_key) derived from `authoritative_aum_current_keys`. It must be built once per
    projection, not once per key, because the history is large and the filter runs for every current_key.

    Also in `exposure_projection.py`, add a module-level pure function `aum_observation_dropped`, the only place that
    decides whether an AUM observation is dropped. Keyword inputs: tenant, subscription, connection, current_key, the
    scanned scopes, the authoritative scopes, the pending (scope, current_key) set, the pending (tenant, subscription,
    current_key) set and the `AumLegacyRetirementCoverage`. Casefold tenant, subscription and connection, not
    current_key. It returns True by the first matching case:
    (1) scanned scope: the scope is authoritative and (scope, current_key) is not pending;
    (2) unscanned connection starting with `legacy:`: the coverage `retires` it, as today;
    (3) any other unscanned connection: (tenant, subscription) is in `fully_authoritative_subscriptions` and
    (tenant, subscription, current_key) is not pending. This is the new rule; mapped legacy scopes do not apply to it,
    and a still-pending key keeps its older history.

    `_current_snapshot_observations` keeps its early return and its non-AUM pass-through, and replaces its two AUM
    branches with a call to this function, taking the inputs from the projection. Only the current-row selection is
    filtered; never remove anything from observation history.

    Do not edit `exposure_history_slim.py`; it calls the same function.
  </action>
  <verify>
    <automated>.venv/bin/python -m pytest tests/test_aum_provenance_reconciliation.py tests/test_exposure_history_slim.py tests/test_exposure_history_streaming.py</automated>
  </verify>
  <done>Both new variants pass, the existing tests in the three files pass unmodified, replay decides AUM drops only through `aum_observation_dropped`, and the pending set is a cached property of the projection.</done>
</task>

<task type="auto" tdd="true">
  <name>Task 2: Fail publication on a leftover finding, and guard the preservation cases</name>
  <files>tests/test_aum_provenance_reconciliation.py, src/intelligence/vulnerability/exposure_projection.py</files>
  <behavior>
    - Gate: materialize `conn-old` KB1 and KB2, then pair those unfiltered current rows with a healthy-empty `demo` snapshot's datasets. After `project_exposure_gold`, `reconcile_exposure_gold` raises `authoritative_patch_snapshot`. On current code it passes, so this test fails first.
    - Non-authoritative sibling: `conn-old` history, then healthy-empty `demo` plus a partial `connection-b`. Both keys stay current and active, and reconciliation passes.
    - No scan for a subscription: history also holds one `conn-old` finding whose subscription and target are in `sub-b`; only `sub-a` is scanned (healthy-empty `demo`). The `sub-a` keys close, the `sub-b` key stays active, and reconciliation passes.
  </behavior>
  <action>
    Add the three cases. The partial-sibling case is a preservation guard and passes before and after the change.

    In the non-legacy branch of `_authoritative_patch_reconciliation_coordinates`, stop skipping an active AUM fact whose
    scope is not authoritative when its (tenant, subscription) is in
    `legacy_retirement.fully_authoritative_subscriptions` (such a scope is necessarily unscanned). It then counts as
    projected, so a leftover produces a set mismatch. Keep skipping in every other non-authoritative case and leave the
    legacy branch unchanged.

    No documentation edit: no file under `docs/`, and none of `ARCHITECTURE.md`, `DATA_SOURCES.md`, `README.md` or
    `FABRIC_INTEGRATION.md`, describes AUM retirement. Do not touch cost figures, the coverage-drop guard or the
    `anyio` cap, and do not weaken existing tests.
  </action>
  <verify>
    <automated>.venv/bin/python -m pytest tests/test_aum_provenance_reconciliation.py tests/test_exposure_history_slim.py tests/test_exposure_history_streaming.py tests/test_exposure_history_resume.py tests/test_exposure_observation_dedupe.py tests/test_exposure_projection.py tests/test_exposure_temporal_projector.py tests/test_vulnerability_pipeline.py tests/test_recover_aum_exposure_publication.py tests/test_fabric_sql_integration.py tests/test_fabric_sync_service.py && .venv/bin/python -m ruff check src tests</automated>
  </verify>
  <done>The new cases pass, all listed test files pass, and ruff reports no findings. Baseline before the change: these files pass with one skip and ruff is clean. `uv.lock` is unchanged (do not run `uv sync` or `uv run`).</done>
</task>

<task type="auto" tdd="true">
  <name>Task 3: Attribute a preserved key to the evidence that keeps it open</name>
  <files>tests/test_aum_provenance_reconciliation.py, src/intelligence/vulnerability/exposure_projection.py, src/intelligence/vulnerability/exposure_provenance.py</files>
  <behavior>
    - Partial sibling: `conn-old` reports KB1 and KB2 (day 11); `demo` reports KB1 and KB2 (day 12); then `demo` reports only KB1 alongside a partial `connection-b` with no findings (day 13). Current rows hold KB1 and KB2, both active. Gold facts are KB1 on `demo` and KB2 on `conn-old`, with KB2 `source_observation_id` equal to the day 11 `conn-old` observation. `reconcile_exposure_gold` passes.
    - Parity: the day 13 step run through the slim path over the day 12 history gives the same current rows and Gold tables, and passes reconciliation with its provenance index.
    - On current code KB2 is attributed to `demo` and both paths raise `authoritative_patch_snapshot`.
    - Sibling-only: `connection-b` reports KB1 (day 11); `legacy:sub-a` reports KB1 with no snapshot metadata (day 12); then healthy-empty `demo`, replacing `legacy:sub-a`, alongside a partial `connection-b` with no findings (day 13). KB1 stays current and active, its Gold fact names `connection-b` with the day 11 observation as `source_observation_id`, and reconciliation passes with full history and with `ExposureProvenanceIndex.from_observation_rows`. Before this task's change it is attributed to `legacy:sub-a` and fails the gate.
    - Fallback guard: add a variant to the Task 2 gate case where the leftover history is on `demo` itself (no other candidate). Both the full-history path and `ExposureProvenanceIndex.from_observation_rows` still raise `authoritative_patch_snapshot`.
  </behavior>
  <action>
    Write the partial-sibling and sibling-only tests first and confirm they fail as described. Build each index with
    `generation_id` set to the current rows' `projection_generation_id`.

    In `exposure_projection.py`, bind Task 1's `aum_observation_dropped` once to inputs built from the datasets (see
    interfaces; both pending sets come from `_authoritative_aum_connections`). Build it in both `project_exposure_gold`
    and `_canonical_fact_coordinates` (they must select the same way or `fact_coordinates` fails) and thread it to
    `_server_family_provenance`, through `_server_gold_facts` for the former.

    In `_server_family_provenance`, for evidence family `aum` only, form one `is_dropped(connection_id)` callable from
    the current row's tenant, subscription and current_key, and pass it to both selection paths. A callable is needed
    because the set of unscanned connections cannot be listed from the datasets. Add no separate pending-key condition
    and no second copy of the drop logic. Keep the existing authoritative-connection filter.

    In `ExposureProvenanceIndex.select` (keyword argument defaulting to None) and in `_select_server_provenance`, drop
    candidates for whose connection id `is_dropped` is true, after the authoritative-connection filter and before the
    current-generation preference. If that would leave no candidate, keep the unfiltered candidates so the existing
    reconciliation gate fails closed; add no new exception. Leave the returned source-family set unfiltered.

    Do not change the index `add`, `to_rows`, `from_rows` or contract version, and do not change
    `_exposure_gold_generation_id` in `sync_service.py` or its inputs.
  </action>
  <verify>
    <automated>.venv/bin/python -m pytest tests/test_aum_provenance_reconciliation.py tests/test_exposure_history_slim.py tests/test_exposure_history_streaming.py tests/test_exposure_history_resume.py tests/test_exposure_observation_dedupe.py tests/test_exposure_projection.py tests/test_exposure_temporal_projector.py tests/test_vulnerability_pipeline.py tests/test_recover_aum_exposure_publication.py tests/test_fabric_sql_integration.py tests/test_fabric_sync_service.py && .venv/bin/python -m ruff check src tests</automated>
  </verify>
  <done>The partial-sibling, sibling-only and fallback cases pass, all listed test files pass unmodified apart from the added cases, ruff reports no findings, and `uv.lock` is unchanged.</done>
</task>

</tasks>

<threat_model>
## Trust Boundaries

| Boundary | Description |
|----------|-------------|
| Patch scan metadata to published Exposure | Scan completeness decides whether a finding is shown as open |

## STRIDE Threat Register

| Threat ID | Category | Component | Severity | Disposition | Mitigation Plan |
|-----------|----------|-----------|----------|-------------|-----------------|
| T-261230-kbu-01 | Tampering | `_current_snapshot_observations` closes a finding that is still open | high | mitigate | Require full authoritative coverage of the subscription and no pending report of the key; preservation tests in Task 2 |
| T-261230-kbu-02 | Repudiation | Closed finding loses its evidence | medium | mitigate | Filter current-row selection only; Task 1 asserts earlier observation rows are unchanged |
| T-261230-kbu-03 | Tampering | A scope silently missing from scan metadata is treated as unscanned | medium | accept | Recorded assumption in known_limits |
| T-261230-kbu-04 | Repudiation | Provenance exclusion names the wrong evidence or hides a gate failure | medium | mitigate | AUM only, same predicate as replay; unfiltered fallback keeps the gate failing; Task 3 asserts the source observation and both paths |
| T-261230-kbu-SC | Tampering | npm/pip/cargo installs | high | mitigate | This plan installs nothing; any install needs the package legitimacy checkpoint |
</threat_model>

<verification>
The Task 3 command passes. `git diff --stat` shows only the four files in `files_modified` among source and tests.
These are offline results; whether the dev `authoritative_patch_snapshot` failure is resolved stays unverified until an
owner-authorized publication run.
</verification>

<success_criteria>
- All `must_haves.truths` are covered by passing tests or unchanged existing tests.
- Both materializers get the replay change through the one shared filter.
- Replay and both provenance paths use the same drop predicate.
- No cloud command was run.
</success_criteria>

<output>
Create `.planning/quick/261230-kbu-close-patch-findings-that-left-the-lates/261230-kbu-SUMMARY.md` when done, including
the `known_limits` entries.
</output>
