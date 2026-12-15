# Exposure history modes (`FABRIC_EXPOSURE_HISTORY_MODE`)

The publication job replays every persisted `silver_exposure_observations` row
to rebuild `gold_exposure_current` and the five `gold_exposure_*` serving
tables. `FABRIC_EXPOSURE_HISTORY_MODE` selects how:

| Mode | Behaviour |
| --- | --- |
| `legacy` (default) | Unchanged: full history held as row dicts, whole-history checkpoint artifact, whole-history Gold generation hash. |
| `slim` | One streaming, column-pruned pass; each persisted row is validated once and reduced to a small tuple; the unchanged `project_current` replay runs over stand-ins; Gold provenance is reduced into an O(keys) index; the checkpoint stores that index (`exposure_gold_provenance`) instead of every row; the Gold generation id is streamed. Publishes the slim result. |
| `shadow` | Runs both. Fails the stage (sanitized message naming the first differing table and a key digest, never row data) if `gold_exposure_current`, the observation rows, any `gold_exposure_*` table, the fact ids or the reconciliation manifest differ. Publishes the legacy result only. |

An unknown value fails fast when the sync service is constructed.

## Equivalence contract

Slim output equals legacy output table-for-table, including two known quirks
that are deliberately reproduced and pinned by `tests/test_exposure_history_slim.py`:

* Provenance uses the unfiltered history, while `gold_exposure_current` uses
  the AUM-contract-filtered history.
* Provenance ties are ordered by plain string comparison of `source_sequence`
  (`"10" < "9"`), replay by the natural-sort key.

Per-run validation of persisted rows is kept (one `validate_integrity` per row
instead of two or three).

## One-time Gold generation id change

`slim` binds the observation history into the Gold generation id through a
streamed, order-independent digest instead of sorting and re-hashing every row.
The id therefore changes **once** when a deployment moves from `legacy` to
`slim` (`shadow` keeps the legacy id). Ids are only compared for equality, so
retained generations and the pointer stay valid and rollback to `legacy` is a
config flip (it recomputes the legacy id).

## Checkpoint compatibility

A checkpoint is finished with the algorithm it was written for, whatever the
current mode:

* checkpoints with the full `exposure_gold_observations` artifact (written by
  older code, `legacy` or `shadow`) load unchanged and resume on the legacy
  Gold path with the legacy generation id;
* checkpoints with the `exposure_gold_provenance` artifact resume on the slim
  Gold path with the streamed id;
* a `shadow` checkpoint carries both and re-runs the comparison on resume.

## Offline verification

`scripts/compare_exposure_history_modes.py` reads the table (read-only, user
Azure CLI token), runs both paths in local memory and prints only counts and
digests. See its docstring. Memory: slim about 1 GiB, legacy about 3-4 GiB at
436k rows; use `--mode slim|legacy --output` in separate processes on a small
machine.

## Observation dedupe (`FABRIC_EXPOSURE_OBSERVATION_DEDUPE`)

Orthogonal to the history mode (works with `legacy`, `slim` and `shadow`).
Why: for Defender families the provider time behind `event_time` (and the
payload's `last_assessed_at`) moves on every run, so every run mints a new
`observation_id` for every key although nothing about the finding changed
(~28k new rows per run). Observation identity, ids, schemas, the projector and
existing rows are **not** changed; instead an incoming observation is dropped
before it is written when its *stable content* digest equals the digest of the
latest persisted observation of the same `current_key`.

| Mode | Behaviour |
| --- | --- |
| `off` (default) | Byte-for-byte the previous behaviour; no index is built. |
| `shadow` | Computes what `on` would drop, publishes **every** row exactly like `off`, logs one sanitized line `exposure_dedupe_shadow families=... incoming=N would_drop=M would_keep=K` and emits the same counts in a `temporal_observation_dedupe` stage progress event (`dedupe_incoming`, `dedupe_would_drop`, `dedupe_would_keep`). Counts only, never row data; it never fails the stage. |
| `on` | Drops the redundant observations. Implemented and tested, **not enabled anywhere** (Terraform default `off`). |

An unknown value fails fast when the sync service is constructed. Terraform
exposes the job-only variable `inventory_publication_exposure_observation_dedupe`
(`off` default, validated) wired to the job environment; it is never set in a
committed environment file.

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
  `change_version` (see the docstring of the module and the differential tests).
* Allow-list, not deny-list: an observation with an unclassified payload field
  or an unknown source family has no stable digest and is **never** dropped.
  `tests/test_exposure_observation_dedupe.py` fails until every observation
  field, silver column and real collector key is classified.
* State is O(keys): one `(ordering key, 16-byte digest)` per key, built in the
  existing history pass of both the legacy and slim paths.
* A checkpoint is finished with the rows it was staged with (dedupe is decided
  before checkpointing). Rolling back is a flag flip to `off`: the next run
  simply appends one row per key again.

### Owner decisions before `on` (D1-D4)

* **D1 semantic change.** `observation_count` becomes "recorded state changes",
  not "runs seen" (existing keys keep their historic inflated counts, new keys
  start at 1). Gold fact `source_generation_id` / `source_observation_id` and the
  findings' `ingested_at` / `run_at` / `published_at` mean "as of the last
  recorded change". Detection, episode, reintroduction, state, SLA and aging are
  unchanged by construction.
* **D2 last seen.** `last_observed_at` and the Gold current `timestamp` freeze at
  the last recorded change (no `silver_exposure_last_seen` heartbeat table).
  Nothing in the current closure logic reads them as liveness. Also decide
  whether the separate pre-existing gap "Defender findings never close on
  disappearance" is to be scheduled; a heartbeat does not fix it.
* **D3 compaction** of the existing redundant rows (lossy, mutating, separate
  work; never drop the first row of a run, it carries `first_detected_at`).
* **D4 allow-list ownership.** Who reviews additions to the per-family
  allow-list. A field wrongly classified stable only reduces savings; a field
  wrongly classified volatile can hide a real change.

### Offline simulation

`scripts/compare_exposure_history_modes.py --table-uri ... --simulate-dedupe`
(read-only; counts, field names and digests only) reports, for the existing
table: which payload/nested field **names** move between consecutive
observations of a key (and whether each is classified stable, volatile or
unclassified), rows kept/dropped per family, run-of-identical lengths,
A -> B -> A reversions retained, and per-column differences of the replayed
`gold_exposure_current` and Gold tables between the full history and the deduped
history. `state`, `active`, `active_source_families`, `source_states_json`,
`first_detected_at`, `first_detection_quality`, `episode_started_at`,
`reintroduction_count` and every Gold fact column except `source_observation_id`
/ `source_generation_id` (severity, priority, SLA, ...) must show zero
differences; otherwise the exit code is 1. About 0.3 GiB for the per-row
summary plus two slim histories (~1 GiB each, one after the other) at ~500k
rows; the table is streamed three times.

## Not in this change

Observation ids and identity, `observation_count` semantics while the dedupe
stays off, table schemas, retention/compaction, the APPEND preflight rescan in
`DeltaWriter.write` and the API keyed lookup.
