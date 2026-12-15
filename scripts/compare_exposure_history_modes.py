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

``--simulate-dedupe`` (read-only, counts and digests only) answers, for the
existing table, what ``FABRIC_EXPOSURE_OBSERVATION_DEDUPE=on`` would have done:
which payload field names move between consecutive observations of a key,
rows kept/dropped per family, and per-column differences of the replayed
``gold_exposure_current`` and Gold tables between the full history and the
deduped history. Columns that must show ZERO differences (everything except
``observation_count``, ``last_observed_at``, ``last_observation_id``,
``change_version``, ``timestamp`` and the Gold fact ``source_observation_id`` /
``source_generation_id``) make the exit code 1 when they do not::

    .venv/bin/python scripts/compare_exposure_history_modes.py --table-uri "$TABLE" --simulate-dedupe --output sim.json

It streams the table three times (classify and decide, then one replay per variant), keeps
one compact tuple per row (~0.3 GiB at 500k rows) and then two slim histories
(~1 GiB each, built one after the other); safe on a 24 GiB laptop. Field
names, never values, are reported.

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
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fabric_pipelines.exposure_history_slim import (
    SLIM_HISTORY_COLUMNS,
    load_slim_exposure_history,
    materialize_temporal_exposure_tables_slim,
)
from fabric_pipelines.exposure_observation_dedupe import (
    NESTED_FIELD_CLASSIFICATION,
    PAYLOAD_FIELD_CLASSIFICATION,
    STABLE,
    VOLATILE,
    family_class,
    stable_content_digest,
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
from intelligence.vulnerability.observations import ExposureObservation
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


# --------------------------------------------------------------------------- #
# --simulate-dedupe
# --------------------------------------------------------------------------- #

# Replay-derived columns that must be identical with and without dedupe.
CURRENT_EXPECTED_DIFF = frozenset(
    {
        "observation_count",
        "last_observed_at",
        "last_observation_id",
        "change_version",
        "timestamp",
    }
)
GOLD_EXPECTED_DIFF = frozenset({"source_observation_id", "source_generation_id"})
_OBSERVATION_LEVEL_FIELDS = (
    "event",
    "provider_status",
    "provider_operation_id",
    "operation_succeeded",
    "event_time",
    "source_sequence",
    "source_generation",
    "ingested_at",
    "enriched_at",
    "title",
    "connection_id",
    "source_family",
)
_RUN_LENGTH_BUCKETS = ((1, "1"), (2, "2"), (5, "3-5"), (10, "6-10"), (20, "11-20"))
BatchFactory = Callable[[tuple[str, ...]], Iterable[Iterable[Mapping[str, Any]]]]


def _field_hash(value: object) -> bytes:
    return hashlib.blake2b(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode(),
        digest_size=4,
    ).digest()


def _field_hashes(observation: ExposureObservation) -> dict[str, bytes]:
    """Hash of every observation/payload/nested field; names are the output."""
    hashes = {
        f"observation.{name}": _field_hash(getattr(observation, name))
        for name in _OBSERVATION_LEVEL_FIELDS
    }
    try:
        payload = json.loads(observation.payload_json)
    except json.JSONDecodeError:
        return hashes
    if not isinstance(payload, dict):
        return hashes
    for name, value in payload.items():
        if name != "payload_json":
            hashes[f"payload.{name}"] = _field_hash(value)
            continue
        try:
            nested = json.loads(value) if isinstance(value, str) else value
        except json.JSONDecodeError:
            nested = None
        if isinstance(nested, dict):
            for nested_name, nested_value in nested.items():
                hashes[f"payload_json.{nested_name}"] = _field_hash(nested_value)
        else:
            hashes["payload.payload_json"] = _field_hash(value)
    return hashes


def _field_class(family: str | None, name: str) -> str:
    """stable | volatile | unclassified for a reported field name."""
    scope, _, field = name.partition(".")
    if scope == "observation":
        return VOLATILE if field in {
            "event_time", "source_sequence", "source_generation", "ingested_at", "enriched_at"
        } else STABLE
    if family is None:
        return "unclassified"
    table = (
        NESTED_FIELD_CLASSIFICATION if scope == "payload_json" else PAYLOAD_FIELD_CLASSIFICATION
    )[family]
    return table.get(field, "unclassified")


def _unclassified_names(observation: ExposureObservation, family: str) -> list[str]:
    try:
        payload = json.loads(observation.payload_json)
    except json.JSONDecodeError:
        return ["payload_json:unparsable"]
    names = [
        f"payload.{key}"
        for key in payload
        if key != "payload_json" and key not in PAYLOAD_FIELD_CLASSIFICATION[family]
    ]
    nested = payload.get("payload_json") if isinstance(payload, dict) else None
    try:
        nested = json.loads(nested) if isinstance(nested, str) else nested
    except json.JSONDecodeError:
        return [*names, "payload_json:unparsable"]
    if isinstance(nested, dict):
        names.extend(
            f"payload_json.{key}"
            for key in nested
            if key not in NESTED_FIELD_CLASSIFICATION[family]
        )
    return names


def _near(left: str | None, right: str) -> bool:
    if not left:
        return False
    try:
        delta = abs(
            datetime.fromisoformat(left) - datetime.fromisoformat(right)
        )
    except ValueError:
        return False
    return delta.total_seconds() < 86400


def _bucket(length: int) -> str:
    for limit, label in _RUN_LENGTH_BUCKETS:
        if length <= limit:
            return label
    return "21+"


def classify_and_decide(
    batches: Iterable[Iterable[Mapping[str, Any]]], *, visible_until: str | None
) -> tuple[dict[str, Any], frozenset[str]]:
    """Pass 1: field movement, kept/dropped per family and the dropped id set."""
    strings: dict[str, str] = {}
    layouts: dict[tuple[str, ...], int] = {}
    layout_names: list[tuple[str, ...]] = []
    by_key: dict[str, list[tuple]] = defaultdict(list)
    seen: set[str] = set()
    unclassified: Counter[str] = Counter()
    near_run: Counter[str] = Counter()
    unclassified_rows: Counter[str] = Counter()
    rows = 0
    for batch in batches:
        for raw in batch:
            if visible_until is not None and str(raw.get("ingested_at") or "") > visible_until:
                continue
            observation = ExposureObservation.from_dict(raw)
            if observation.observation_id in seen:
                continue
            seen.add(observation.observation_id)
            rows += 1
            family = family_class(observation.source_family)
            label = family or "unknown_family"
            digest = stable_content_digest(observation)
            if digest is None:
                unclassified_rows[label] += 1
                if family is not None:
                    unclassified.update(
                        f"{family}:{name}" for name in _unclassified_names(observation, family)
                    )
            if _near(observation.event_time, observation.ingested_at):
                near_run[label] += 1
            hashes = _field_hashes(observation)
            names = tuple(sorted(hashes))
            layout = layouts.setdefault(names, len(layouts))
            if layout == len(layout_names):
                layout_names.append(names)
            by_key[observation.current_key].append(
                (
                    observation.ordering_key,
                    observation.observation_id,
                    digest,
                    strings.setdefault(label, label),
                    layout,
                    b"".join(hashes[name] for name in names),
                    strings.setdefault(observation.ingested_at, observation.ingested_at),
                )
            )

    per_family: dict[str, Counter[str]] = defaultdict(Counter)
    movement: dict[str, dict[str, Any]] = {}
    for entries in by_key.values():
        entries.sort(key=lambda item: item[0])
        previous: tuple | None = None
        for entry in entries:
            _, _, _, label, layout, values, _ = entry
            if previous is not None:
                stats = movement.setdefault(
                    label,
                    {"pairs": 0, "identical_stable": 0, "only_volatile_differ": 0,
                     "stable_differ": 0, "unclassified_differ": 0, "field_diff_counts": Counter()},
                )
                stats["pairs"] += 1
                left = dict(zip(layout_names[previous[4]], _chunks(previous[5]), strict=True))
                right = dict(zip(layout_names[layout], _chunks(values), strict=True))
                differing = [
                    name for name in left.keys() | right.keys() if left.get(name) != right.get(name)
                ]
                classes = {
                    _field_class(None if label == "unknown_family" else label, name)
                    for name in differing
                }
                stats["field_diff_counts"].update(differing)
                if "unclassified" in classes:
                    stats["unclassified_differ"] += 1
                if STABLE in classes:
                    stats["stable_differ"] += 1
                elif not classes - {VOLATILE}:
                    stats["only_volatile_differ" if differing else "identical_stable"] += 1
            previous = entry

    # Decisions replay the production rule run by run: rows arrive in
    # ``ingested_at`` order and are compared with the latest kept observation
    # of their key (never with a later, out-of-order one).
    schedule = sorted(
        ((entry[6], entry[0], key, entry) for key, entries in by_key.items() for entry in entries),
        key=lambda item: (item[0], item[1]),
    )
    latest: dict[str, tuple[tuple[object, ...], bytes | None]] = {}
    kept_digests: dict[str, list[bytes | None]] = defaultdict(list)
    runs: dict[str, int] = {}
    run_lengths: Counter[str] = Counter()
    reversions = 0
    dropped: set[str] = set()
    for _, ordering, key, entry in schedule:
        observation_id, digest, label = entry[1], entry[2], entry[3]
        per_family[label]["rows"] += 1
        current = latest.get(key)
        if (
            digest is not None
            and current is not None
            and current[1] == digest
            and ordering >= current[0]
        ):
            dropped.add(observation_id)
            per_family[label]["dropped"] += 1
            runs[key] += 1
            continue
        if key in runs:
            run_lengths[_bucket(runs[key])] += 1
        runs[key] = 1
        history = kept_digests[key]
        if digest is not None and len(history) >= 2 and history[-2] == digest:
            reversions += 1
        history.append(digest)
        per_family[label]["kept"] += 1
        if current is None or ordering > current[0]:
            latest[key] = (ordering, digest)
    for length in runs.values():
        run_lengths[_bucket(length)] += 1
    del schedule
    summary = {
        "rows": rows,
        "keys": len(by_key),
        "rows_without_stable_digest": dict(sorted(unclassified_rows.items())),
        "unclassified_field_names": dict(sorted(unclassified.items())),
        "event_time_within_1_day_of_ingested_at": dict(sorted(near_run.items())),
        "per_family": {label: dict(counts) for label, counts in sorted(per_family.items())},
        "run_of_identical_length_histogram": dict(sorted(run_lengths.items())),
        "reversions_retained": reversions,
        "dropped_ids_digest": _short(sorted(dropped)),
        "field_movement": {
            label: {
                **{k: v for k, v in stats.items() if k != "field_diff_counts"},
                "field_diff_counts": {
                    f"{name} [{_field_class(None if label == 'unknown_family' else label, name)}]": count
                    for name, count in sorted(stats["field_diff_counts"].items())
                },
            }
            for label, stats in sorted(movement.items())
        },
    }
    return summary, frozenset(dropped)


def _chunks(values: bytes) -> list[bytes]:
    return [values[index : index + 4] for index in range(0, len(values), 4)]


def _slim_replay(
    batches: Iterable[Iterable[Mapping[str, Any]]],
    *,
    drop_ids: frozenset[str],
    visible_until: str | None,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Pass 2: slim replay (optionally without ``drop_ids``) -> keyed row dicts."""

    def kept() -> Iterable[list[Mapping[str, Any]]]:
        for batch in batches:
            yield [row for row in batch if row["observation_id"] not in drop_ids]

    projection = ExposureTemporalProjection(
        observations=(), current=(), generation_id=GENERATION_ID
    )
    history = load_slim_exposure_history(
        kept(), generation_id=GENERATION_ID, visible_until=visible_until
    )
    result = materialize_temporal_exposure_tables_slim(projection, history=history)
    del history
    datasets = {"gold_exposure_current": list(result.current_rows)}
    gold = project_exposure_gold(
        datasets,
        generation_id=GOLD_GENERATION_ID,
        projected_at="2099-01-01T00:00:00Z",
        provenance_index=result.provenance,
    )
    tables = {
        "gold_exposure_current": {str(row["current_key"]): dict(row) for row in result.current_rows}
    }
    for name, rows in gold.as_tables().items():
        identity = GOLD_TABLE_IDENTITIES[name]
        tables[name] = {str(row[identity]): dict(row) for row in rows}
    return tables


def _table_diff(
    full: Mapping[str, Mapping[str, Any]], deduped: Mapping[str, Mapping[str, Any]], *, expected: frozenset[str]
) -> dict[str, Any]:
    columns: Counter[str] = Counter()
    for key in full.keys() & deduped.keys():
        left, right = full[key], deduped[key]
        columns.update(
            column for column in left.keys() | right.keys() if left.get(column) != right.get(column)
        )
    return {
        "count_full": len(full),
        "count_deduped": len(deduped),
        "keys_only_in_one": len(full.keys() ^ deduped.keys()),
        "digest_full": _digest(sorted((_short(k), _short(v)) for k, v in full.items())),
        "digest_deduped": _digest(sorted((_short(k), _short(v)) for k, v in deduped.items())),
        "column_diff_key_counts": dict(sorted(columns.items())),
        "unexpected_column_diffs": sorted(set(columns) - expected),
    }


def _quantiles(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    values = sorted(int(row["observation_count"]) for row in rows)
    if not values:
        return {}
    return {
        "p50": values[len(values) // 2],
        "p90": values[min(len(values) - 1, int(len(values) * 0.9))],
        "max": values[-1],
    }


def simulate_dedupe(batch_factory: BatchFactory, *, visible_until: str | None) -> dict[str, Any]:
    """Counts and digests only; ``ok`` is False when a must-be-zero column moved."""
    started = time.perf_counter()
    summary, drop_ids = classify_and_decide(
        batch_factory(SLIM_HISTORY_COLUMNS), visible_until=visible_until
    )
    full = _slim_replay(batch_factory(SLIM_HISTORY_COLUMNS), drop_ids=frozenset(), visible_until=visible_until)
    deduped = _slim_replay(batch_factory(SLIM_HISTORY_COLUMNS), drop_ids=drop_ids, visible_until=visible_until)
    tables = {
        name: _table_diff(
            full[name],
            deduped[name],
            expected=CURRENT_EXPECTED_DIFF if name == "gold_exposure_current" else GOLD_EXPECTED_DIFF,
        )
        for name in full
    }
    violations = sorted(
        f"{name}.{column}"
        for name, diff in tables.items()
        for column in diff["unexpected_column_diffs"]
    ) + sorted(f"{name}: key set differs" for name, diff in tables.items() if diff["keys_only_in_one"])
    return {
        "mode": "simulate-dedupe",
        "visible_until": visible_until,
        "seconds": round(time.perf_counter() - started, 1),
        "peak_rss_gib": _peak_gib(),
        "classification": summary,
        "observation_count": {
            "full": _quantiles(full["gold_exposure_current"].values()),
            "deduped": _quantiles(deduped["gold_exposure_current"].values()),
        },
        "replay_differences": tables,
        "violations": violations,
        "ok": not violations,
    }



def _public(result: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in result.items() if key != "key_digests"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--table-uri", help="silver_exposure_observations Delta URI/path")
    parser.add_argument("--mode", choices=("both", "legacy", "slim"), default="both")
    parser.add_argument("--visible-until", help="source_projected_at of the generation")
    parser.add_argument("--output", help="write counts/digests JSON here (local file)")
    parser.add_argument("--compare", nargs=2, metavar=("LEGACY_JSON", "SLIM_JSON"))
    parser.add_argument(
        "--simulate-dedupe",
        action="store_true",
        help="report what FABRIC_EXPOSURE_OBSERVATION_DEDUPE=on would drop (counts/digests only)",
    )
    args = parser.parse_args(argv)

    if args.simulate_dedupe:
        if not args.table_uri:
            parser.error("--table-uri is required with --simulate-dedupe")
        writer = _delta_writer(args.table_uri)
        try:
            result = simulate_dedupe(
                lambda columns: writer.iter_row_batches(args.table_uri, columns=columns),
                visible_until=args.visible_until,
            )
        except Exception as exc:  # noqa: BLE001 - never print row data
            print(f"simulate-dedupe: failed with {type(exc).__name__}", file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2, sort_keys=True))
        if args.output:
            Path(args.output).write_text(json.dumps(result, sort_keys=True))
        print(
            "OK: every must-be-identical column is identical"
            if result["ok"]
            else "VIOLATIONS: " + ", ".join(result["violations"])
        )
        return 0 if result["ok"] else 1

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
