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

## Not in this change

Identity churn (every run re-emitting ~every key because `last_assessed_at`
feeds the observation identity), observation ids, `observation_count`
semantics, table schemas, retention, the APPEND preflight rescan in
`DeltaWriter.write` and the API keyed lookup.
