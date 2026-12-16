# Exposure history replay and observation dedupe

Every publication rebuilds `gold_exposure_current` and the five
`gold_exposure_*` serving tables from the persisted
`silver_exposure_observations` history. There are no rollout switches: the
replay is always the streaming ("slim") path and unchanged observations are
always deduplicated at write time. The former `FABRIC_EXPOSURE_HISTORY_MODE`
(`legacy|slim|shadow`) and `FABRIC_EXPOSURE_OBSERVATION_DEDUPE`
(`off|shadow|on`) variables, the Terraform inputs
`inventory_publication_exposure_history_mode` and
`inventory_publication_exposure_observation_dedupe`, and
`scripts/compare_exposure_history_modes.py` were retired once slim + dedupe on
was verified live. Setting the old variables has no effect.

## Streaming replay

`src/fabric_pipelines/exposure_history_slim.py` makes one column-pruned
streaming pass: each persisted row is validated once and reduced to a small
tuple; the unchanged `project_current` replay runs over stand-ins; Gold
provenance is reduced into an O(keys) index; the checkpoint stores that index
(`exposure_gold_provenance`) instead of every row; the Gold generation id is a
streamed, order-independent digest of the history.

Two known quirks of the replay are deliberately preserved and pinned by
`tests/test_exposure_history_slim.py`:

* Provenance uses the unfiltered history, while `gold_exposure_current` uses
  the AUM-contract-filtered history.
* Provenance ties are ordered by plain string comparison of `source_sequence`
  (`"10" < "9"`), replay by the natural-sort key.

The full-history algorithm (`load_exposure_observation_history` /
`materialize_temporal_exposure_tables` in
`src/fabric_pipelines/vulnerability_pipeline.py`) remains only as the test
oracle for the slim path and for `TemporalExposureFabricWriter`
(`scripts/backfill_exposure_observations.py`). Its `observation_dedupe` flag
defaults to off there.

## Checkpoint compatibility

A checkpoint is finished with the algorithm it was written for: checkpoints
with the full `exposure_gold_observations` artifact (written before the
cut-over) resume on the full-history Gold path with their original generation
id; checkpoints with `exposure_gold_provenance` resume on the slim path.

## Observation dedupe

Why: for Defender families the provider time behind `event_time` (and the
payload's `last_assessed_at`) moves on every run, so every run would mint a new
`observation_id` for every key although nothing about the finding changed
(~28k new rows per run). Observation identity, ids, schemas, the projector and
existing rows are **not** changed; instead an incoming observation is dropped
before it is written when its *stable content* digest equals the digest of the
latest persisted observation of the same `current_key`. Each run logs one
sanitized line `exposure_dedupe families=... incoming=N dropped=M kept=K` and
emits the same counts in a `temporal_observation_dedupe` stage progress event
(`dedupe_incoming`, `dedupe_dropped`, `dedupe_kept`).

### Decision rule

* Stable content = source family, connection, target/weakness identity, event,
  provider operation id, provider status, operation outcome, whether the event
  time is known, title and the per-family **allow-list** of semantic payload
  fields (`src/fabric_pipelines/exposure_observation_dedupe.py`).
* Excluded as volatile: `event_time`, `source_sequence`/`change_version`,
  `source_generation`, `ingested_at`, `run_at`, `published_at`, `enriched_at`,
  Defender `last_assessed_at` and the nested collector timestamps
  `lastAssessedAt`, `lastObservedTimestamp`, `createdTimestamp`.
* The comparison is against the **latest persisted observation of the whole
  `current_key`** (not per family or connection) and only when the incoming
  ordering key is not older. A flip A -> B -> A keeps the second A; an
  interleaved source (another family or connection last) keeps the repeat;
  an unknown event time is stable content (dropping it would change
  `first_detected_at`). The replay is then provably unchanged except for
  `observation_count`, `last_observed_at`, `last_observation_id` and
  `change_version` (see the module docstring and the differential tests).
* Allow-list, not deny-list: an observation with an unclassified payload field
  or an unknown source family has no stable digest and is **never** dropped.
  `tests/test_exposure_observation_dedupe.py` fails until every observation
  field, silver column and real collector key is classified.
* State is O(keys): one `(ordering key, 16-byte digest)` per key, built in the
  history pass.
* A checkpoint is finished with the rows it was staged with (dedupe is decided
  before checkpointing).

### Accepted semantics (D1, D2, D4; accepted 2026-12-15)

* **D1.** `observation_count` is "recorded state changes", not "runs seen"
  (existing keys keep their historic inflated counts, new keys start at 1).
  Gold fact `source_generation_id` / `source_observation_id` and the findings'
  `ingested_at` / `run_at` / `published_at` mean "as of the last recorded
  change". Detection, episode, reintroduction, state, SLA and aging are
  unchanged by construction.
* **D2.** `last_observed_at` and the Gold current `timestamp` freeze at the last
  recorded change (no `silver_exposure_last_seen` heartbeat table). Nothing in
  the current closure logic reads them as liveness. The separate pre-existing
  gap "Defender findings never close on disappearance" is not fixed by a
  heartbeat.
* **D4.** Additions to the per-family allow-list are reviewed changes. A field
  wrongly classified stable only reduces savings; a field wrongly classified
  volatile can hide a real change.
* **D3 (not done).** Compaction of the existing redundant rows is lossy,
  mutating, separate work; never drop the first row of a run, it carries
  `first_detected_at`.

## Not covered

Observation ids and identity, table schemas, retention/compaction, the APPEND
preflight rescan in `DeltaWriter.write` and the API keyed lookup.
