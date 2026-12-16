"""Subprocess probe: peak RSS of the old vs streaming temporal history load.

Usage: python -m tests.exposure_history_memory_probe
<build|old|new|legacy|slim> <table_uri> <rows>
Prints one JSON line. ``old`` is the pre-streaming algorithm (whole table as
Python rows); ``new`` is the streaming history load. ``legacy`` and ``slim``
are the full-history oracle (with dedupe) and the production slim path, measured
end to end (history load, temporal projection, Gold projection and reconciliation).
"""

from __future__ import annotations

import json
import resource
import sys
import time
from pathlib import Path

PROJECTED_AT = "2026-06-01T00:00:00Z"
CHUNK = 20_000


def _peak_rss_bytes() -> int:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def _build(uri: str, rows: int) -> None:
    from fabric.schema_registry import schema_for
    from fabric_pipelines.vulnerability_pipeline import _observation_fabric_row
    from storage.delta_writer import DeltaWriteMode, DeltaWriter
    from tests.exposure_history_reference import synthetic_observation

    writer = DeltaWriter()
    generations = 10
    for start in range(0, rows, CHUNK):
        generation = f"g-{start * generations // rows}"
        chunk = [
            _observation_fabric_row(
                synthetic_observation(
                    index,
                    generation=generation,
                    ingested_at="2026-05-01T00:00:00Z",
                    payload_bytes=1200,
                    event="missing" if index % 5 else "resolved",
                )
            )
            for index in range(start, min(rows, start + CHUNK))
        ]
        writer.write(
            Path(uri),
            chunk,
            mode=DeltaWriteMode.APPEND,
            key_columns=("resource_id",),
            schema=schema_for("silver_exposure_observations"),
            required_columns=None,
        )


def _incoming(start: int):
    from tests.exposure_history_reference import synthetic_observation

    return [
        synthetic_observation(
            index,
            generation="generation-new",
            ingested_at=PROJECTED_AT,
            payload_bytes=1200,
            event="missing" if index % 5 else "resolved",
        )
        for index in range(start, start + 27_000)
    ]


def _run_gold(mode: str, uri: str, rows: int) -> dict[str, int]:
    from fabric_pipelines.exposure_history_slim import (
        SLIM_HISTORY_COLUMNS,
        load_slim_exposure_history,
        materialize_temporal_exposure_tables_slim,
    )
    from fabric_pipelines.vulnerability_pipeline import (
        OBSERVATION_HISTORY_COLUMNS,
        load_exposure_observation_history,
        materialize_temporal_exposure_tables,
    )
    from intelligence.vulnerability.exposure_projection import (
        ExposureTemporalProjection,
        project_exposure_gold,
        reconcile_exposure_gold,
    )
    from storage.delta_writer import DeltaWriter

    projection = ExposureTemporalProjection(
        observations=tuple(_incoming(rows)),
        current=(),
        generation_id="generation-new",
    )
    baseline = _peak_rss_bytes()
    started = time.perf_counter()
    phases: dict[str, int] = {}
    writer = DeltaWriter()
    if mode == "slim":
        history = load_slim_exposure_history(
            writer.iter_row_batches(Path(uri), columns=SLIM_HISTORY_COLUMNS),
            generation_id="generation-new",
            visible_until=PROJECTED_AT,
        )
        phases["load"] = _peak_rss_bytes() - baseline
        result = materialize_temporal_exposure_tables_slim(projection, history=history)
        del history
        phases["temporal"] = _peak_rss_bytes() - baseline
        datasets = {"gold_exposure_current": list(result.current_rows)}
        index = result.provenance
        history_rows = index.history_count
    else:
        history = load_exposure_observation_history(
            writer.iter_row_batches(Path(uri), columns=OBSERVATION_HISTORY_COLUMNS),
            visible_until=PROJECTED_AT,
            observation_dedupe=True,
        )
        phases["load"] = _peak_rss_bytes() - baseline
        result = materialize_temporal_exposure_tables(
            projection, history=history, observation_dedupe=True
        )
        del history
        phases["temporal"] = _peak_rss_bytes() - baseline
        datasets = {
            "gold_exposure_current": list(result.current_rows),
            "silver_exposure_observations": list(result.all_observation_rows),
        }
        index = None
        history_rows = len(result.all_observation_rows)
    gold = project_exposure_gold(
        datasets,
        generation_id="gold-generation",
        projected_at=PROJECTED_AT,
        provenance_index=index,
    )
    phases["gold"] = _peak_rss_bytes() - baseline
    reconcile_exposure_gold(datasets, gold, index)
    return {
        "phases": phases,
        "baseline": baseline,
        "peak": _peak_rss_bytes(),
        "seconds": round(time.perf_counter() - started, 1),
        "rows": history_rows,
        "current": len(result.current_rows),
        "new": len(result.observation_rows),
        "facts": len(gold.facts),
    }


def _run(mode: str, uri: str, rows: int) -> dict[str, int]:
    if mode in {"legacy", "slim"}:
        return _run_gold(mode, uri, rows)
    from fabric_pipelines.vulnerability_pipeline import (
        OBSERVATION_HISTORY_COLUMNS,
        load_exposure_observation_history,
        materialize_temporal_exposure_tables,
    )
    from intelligence.vulnerability.exposure_projection import (
        ExposureTemporalProjection,
    )
    from storage.delta_writer import DeltaWriter
    from tests.exposure_history_reference import (
        reference_materialize,
        reference_visible,
    )

    projection = ExposureTemporalProjection(
        observations=tuple(_incoming(rows)),
        current=(),
        generation_id="generation-new",
    )
    baseline = _peak_rss_bytes()
    writer = DeltaWriter()
    if mode == "old":
        persisted = writer.read(Path(uri))
        existing = reference_visible(persisted, PROJECTED_AT)
        result = reference_materialize(
            projection, existing_rows=existing, known_observation_rows=persisted
        )
    else:
        history = load_exposure_observation_history(
            writer.iter_row_batches(Path(uri), columns=OBSERVATION_HISTORY_COLUMNS),
            visible_until=PROJECTED_AT,
        )
        result = materialize_temporal_exposure_tables(projection, history=history)
        del history
    return {
        "baseline": baseline,
        "peak": _peak_rss_bytes(),
        "rows": len(result.all_observation_rows),
        "current": len(result.current_rows),
        "new": len(result.observation_rows),
    }


if __name__ == "__main__":
    mode, table_uri, row_count = sys.argv[1], sys.argv[2], int(sys.argv[3])
    if mode == "build":
        _build(table_uri, row_count)
        print(json.dumps({"built": row_count}))
    else:
        print(json.dumps(_run(mode, table_uri, row_count)))
