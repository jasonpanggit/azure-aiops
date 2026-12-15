#!/usr/bin/env python3
"""Read-only offline comparison of the legacy and slim Exposure history paths.

Streams ``silver_exposure_observations`` (the live table or a local copy),
runs the legacy and/or slim temporal projection plus Gold projection entirely
in local memory, and prints/saves ONLY counts and digests -- never row data.
Nothing is written to Azure: the only remote operations are Delta reads with
the signed-in user's Azure CLI token.

Examples (read-only; safe on a laptop for ~436k rows)::

    az login   # your own identity; needs Storage Blob Data Reader on the lakehouse
    TABLE='abfss://<workspace>@onelake.dfs.fabric.microsoft.com/<lakehouse>/Tables/silver_exposure_observations'
    # Both paths in one process (needs ~4 GiB free RAM at 436k rows):
    .venv/bin/python scripts/compare_exposure_history_modes.py --table-uri "$TABLE"
    # Or one path per process (slim needs ~1 GiB; legacy ~3-4 GiB), then diff:
    .venv/bin/python scripts/compare_exposure_history_modes.py --table-uri "$TABLE" --mode slim --output slim.json
    .venv/bin/python scripts/compare_exposure_history_modes.py --table-uri "$TABLE" --mode legacy --output legacy.json
    .venv/bin/python scripts/compare_exposure_history_modes.py --compare legacy.json slim.json

``--visible-until`` pins the history to a published generation's
``source_projected_at``. Scope: history-only replay with an empty incoming
projection and no AUM snapshot contract; Gold is projected from the replayed
``gold_exposure_current`` and the observation history only (no enrichment,
source-status or patch-snapshot inputs). Exit code 0 means equal, 1 a
difference, 2 a failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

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

GENERATION_ID = "offline-compare"
GOLD_GENERATION_ID = "offline-compare-gold"
GOLD_TABLE_IDENTITIES = {
    "gold_exposure_facts": "fact_id",
    "gold_exposure_dimensions": "dimension_key",
    "gold_exposure_facets": "facet_key",
    "gold_exposure_summaries": "summary_key",
    "gold_exposure_evidence": "evidence_id",
}


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _short(value: object) -> str:
    return _digest(value)[:16]


def _keyed(rows: Iterable[Mapping[str, Any]], identity: str) -> dict[str, str]:
    return {_short(str(row[identity])): _short(dict(row)) for row in rows}


def _peak_gib() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round((peak if sys.platform == "darwin" else peak * 1024) / 2**30, 2)


def _table_summary(keyed: Mapping[str, str]) -> dict[str, Any]:
    return {"count": len(keyed), "digest": _digest(sorted(keyed.items()))}


def _delta_writer(table_uri: str) -> DeltaWriter:
    if "://" not in table_uri:
        return DeltaWriter()
    from azure.identity import AzureCliCredential

    from fabric.auth import build_delta_storage_options

    credential = AzureCliCredential()
    return DeltaWriter(
        storage_options_provider=lambda: build_delta_storage_options(credential)
    )


def run_mode(
    mode: str, table_uri: str, *, visible_until: str | None
) -> dict[str, Any]:
    writer = _delta_writer(table_uri)
    projection = ExposureTemporalProjection(
        observations=(), current=(), generation_id=GENERATION_ID
    )
    started = time.perf_counter()
    if mode == "slim":
        history = load_slim_exposure_history(
            writer.iter_row_batches(table_uri, columns=SLIM_HISTORY_COLUMNS),
            generation_id=GENERATION_ID,
            visible_until=visible_until,
        )
        history_rows = history.visible_count
        known_rows = history.known_count
        result = materialize_temporal_exposure_tables_slim(projection, history=history)
        del history
        datasets: dict[str, Any] = {"gold_exposure_current": list(result.current_rows)}
        index = result.provenance
        history_digest = index.history_digest
    else:
        history = load_exposure_observation_history(
            writer.iter_row_batches(table_uri, columns=OBSERVATION_HISTORY_COLUMNS),
            visible_until=visible_until,
        )
        history_rows = history.visible_count
        known_rows = history.known_count
        result = materialize_temporal_exposure_tables(projection, history=history)
        del history
        datasets = {
            "gold_exposure_current": list(result.current_rows),
            "silver_exposure_observations": list(result.all_observation_rows),
        }
        index = None
        history_digest = None
    tables = {
        "gold_exposure_current": _keyed(result.current_rows, "current_key"),
    }
    gold = project_exposure_gold(
        datasets,
        generation_id=GOLD_GENERATION_ID,
        projected_at="2099-01-01T00:00:00Z",
        provenance_index=index,
    )
    manifest = reconcile_exposure_gold(datasets, gold, index)
    for name, rows in gold.as_tables().items():
        tables[name] = _keyed(rows, GOLD_TABLE_IDENTITIES[name])
    return {
        "mode": mode,
        "visible_until": visible_until,
        "visible_rows": history_rows,
        "known_rows": known_rows,
        "seconds": round(time.perf_counter() - started, 1),
        "peak_rss_gib": _peak_gib(),
        "reconciliation_hash": manifest["reconciliation_hash"],
        "summary": {name: _table_summary(keyed) for name, keyed in tables.items()},
        "key_digests": tables,
        "slim_history_digest": history_digest,
    }


def compare(legacy: Mapping[str, Any], slim: Mapping[str, Any]) -> list[str]:
    """Return differences as counts and key digests only."""
    problems: list[str] = []
    for field in ("visible_rows", "known_rows", "reconciliation_hash"):
        if legacy[field] != slim[field]:
            problems.append(f"{field} differs")
    for name in legacy["key_digests"]:
        left, right = legacy["key_digests"][name], slim["key_digests"][name]
        if left == right:
            continue
        only_left = sorted(set(left) - set(right))
        only_right = sorted(set(right) - set(left))
        changed = sorted(k for k in set(left) & set(right) if left[k] != right[k])
        first = (only_left or only_right or changed)[0]
        problems.append(
            f"{name}: {len(only_left)} legacy-only, {len(only_right)} slim-only, "
            f"{len(changed)} changed; first key digest {first}"
        )
    return problems


def _public(result: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in result.items() if key != "key_digests"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--table-uri", help="silver_exposure_observations Delta URI/path")
    parser.add_argument("--mode", choices=("both", "legacy", "slim"), default="both")
    parser.add_argument("--visible-until", help="source_projected_at of the generation")
    parser.add_argument("--output", help="write counts/digests JSON here (local file)")
    parser.add_argument("--compare", nargs=2, metavar=("LEGACY_JSON", "SLIM_JSON"))
    args = parser.parse_args(argv)

    if args.compare:
        legacy, slim = (json.loads(Path(item).read_text()) for item in args.compare)
        problems = compare(legacy, slim)
    else:
        if not args.table_uri:
            parser.error("--table-uri is required unless --compare is used")
        modes = ("legacy", "slim") if args.mode == "both" else (args.mode,)
        results = {}
        for mode in modes:
            try:
                results[mode] = run_mode(
                    mode, args.table_uri, visible_until=args.visible_until
                )
            except Exception as exc:  # noqa: BLE001 - never print row data
                print(f"{mode}: failed with {type(exc).__name__}", file=sys.stderr)
                return 2
            print(json.dumps(_public(results[mode]), indent=2, sort_keys=True))
        if args.output and len(results) == 1:
            Path(args.output).write_text(json.dumps(next(iter(results.values()))))
        if len(results) < 2:
            return 0
        problems = compare(results["legacy"], results["slim"])
    if problems:
        print("DIFFERENT:\n" + "\n".join(problems))
        return 1
    print("EQUAL: legacy and slim outputs are identical (counts and digests match)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
