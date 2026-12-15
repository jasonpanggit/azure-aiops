"""Legacy-vs-slim differential harness for the Exposure history paths."""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from fabric_pipelines.exposure_history_slim import (
    SLIM_HISTORY_COLUMNS,
    load_slim_exposure_history,
    materialize_temporal_exposure_tables_slim,
)
from fabric_pipelines.vulnerability_pipeline import (
    _observation_fabric_row,
    load_exposure_observation_history,
    materialize_temporal_exposure_tables,
)
from intelligence.vulnerability.exposure_projection import (
    ExposureTemporalProjection,
    project_exposure_gold,
    reconcile_exposure_gold,
)
from intelligence.vulnerability.observations import ExposureObservation

GENERATION = "generation-new"
GOLD_GENERATION = "gold-generation"
PROJECTED_AT = "2026-06-01T00:00:00Z"
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
TARGET = (
    "/subscriptions/sub-a/resourceGroups/rg/providers/"
    "Microsoft.Compute/virtualMachines/vm-{}"
)


def projection_of(observations: Iterable[ExposureObservation], **kwargs: Any):
    return ExposureTemporalProjection(
        observations=tuple(observations),
        current=(),
        generation_id=GENERATION,
        **kwargs,
    )


def _batches(rows: list[dict[str, Any]], size: int = 5):
    return [rows[start : start + size] for start in range(0, len(rows), size)]


def run_legacy(
    persisted: list[dict[str, Any]],
    projection: ExposureTemporalProjection,
    *,
    extra: Mapping[str, list[dict[str, Any]]] | None = None,
    projected_at: str = PROJECTED_AT,
    observation_dedupe: str = "off",
) -> tuple[Any, ...]:
    try:
        history = load_exposure_observation_history(
            _batches(persisted),
            visible_until=projected_at,
            observation_dedupe=observation_dedupe,
        )
        materialized = materialize_temporal_exposure_tables(
            projection, history=history, observation_dedupe=observation_dedupe
        )
        datasets = {
            **(extra or {}),
            "gold_exposure_current": list(materialized.current_rows),
            "silver_exposure_observations": list(materialized.all_observation_rows),
        }
        gold = project_exposure_gold(
            datasets, generation_id=GOLD_GENERATION, projected_at=PROJECTED_AT
        )
        manifest = reconcile_exposure_gold(datasets, gold)
        return (
            "ok",
            materialized.observation_rows,
            materialized.current_rows,
            gold.as_tables(),
            manifest,
        )
    except Exception as exc:  # noqa: BLE001 - outcome comparison
        return ("error", type(exc).__name__, str(exc))


def run_slim(
    persisted: list[dict[str, Any]],
    projection: ExposureTemporalProjection,
    *,
    extra: Mapping[str, list[dict[str, Any]]] | None = None,
    projected_at: str = PROJECTED_AT,
    observation_dedupe: str = "off",
) -> tuple[Any, ...]:
    try:
        # Only the slim columns are streamed, like the production reader.
        pruned = [
            {name: row[name] for name in SLIM_HISTORY_COLUMNS} for row in persisted
        ]
        history = load_slim_exposure_history(
            _batches(pruned),
            generation_id=GENERATION,
            visible_until=projected_at,
            observation_dedupe=observation_dedupe,
        )
        materialized = materialize_temporal_exposure_tables_slim(
            projection, history=history, observation_dedupe=observation_dedupe
        )
        datasets = {
            **(extra or {}),
            "gold_exposure_current": list(materialized.current_rows),
        }
        gold = project_exposure_gold(
            datasets,
            generation_id=GOLD_GENERATION,
            projected_at=PROJECTED_AT,
            provenance_index=materialized.provenance,
        )
        manifest = reconcile_exposure_gold(
            datasets, gold, materialized.provenance
        )
        return (
            "ok",
            materialized.observation_rows,
            materialized.current_rows,
            gold.as_tables(),
            manifest,
        )
    except Exception as exc:  # noqa: BLE001 - outcome comparison
        return ("error", type(exc).__name__, str(exc))


def observation(
    key: int,
    *,
    family: str = "defender_subassessment",
    event: str = "missing",
    event_time: str | None,
    ingested_at: str,
    generation: str = "g-old",
    connection: str = "conn-a",
    sequence: str = "",
    succeeded: bool | None = None,
    kind: str = "cve",
    payload: dict[str, Any] | None = None,
    title: str = "",
    operation: str | None = None,
) -> ExposureObservation:
    return ExposureObservation.create(
        tenant_id="tenant-a",
        connection_id=connection,
        source_family=family,
        target_id=TARGET.format(key),
        target_kind="server",
        weakness_id=f"KB{key}" if kind == "kb" else f"CVE-2026-{key:04d}",
        weakness_kind=kind,
        event=event,
        provider_operation_id=operation or f"op-{key}-{event}-{event_time}",
        provider_status=event,
        operation_succeeded=succeeded,
        event_time=event_time,
        source_sequence=sequence,
        source_generation=generation,
        ingested_at=ingested_at,
        payload=payload if payload is not None else {"severity": "High"},
        title=title,
    )


def iso(days: float) -> str:
    return (EPOCH + timedelta(days=days)).isoformat().replace("+00:00", "Z")


def persisted_rows(observations: Iterable[ExposureObservation]) -> list[dict]:
    return [_observation_fabric_row(item) for item in observations]


def random_scenario(seed: int, keys: int = 40):
    """Seeded history + incoming with every replay/provenance edge mixed in."""

    rnd = random.Random(seed)
    families = [
        "azure_update_manager_missing",
        "azure_update_manager_installation",
        "aum",
        "defender_subassessment",
        "defender",
        "Other-Provider",
    ]
    sequences = ["", "9", "10", "2a", "abc", "010"]
    history: list[ExposureObservation] = []
    serial = 0

    def make(key: int, *, future: bool = False, generation: str | None = None):
        nonlocal serial
        serial += 1
        event = rnd.choice(["missing", "missing", "installed", "resolved", "reintroduced"])
        failed = event == "installed" and rnd.random() < 0.3
        event_time = None if rnd.random() < 0.1 else iso(rnd.random() * 100)
        ingested = iso(200 + rnd.random() * 100) if future else iso(rnd.random() * 100)
        return observation(
            key,
            family=rnd.choice(families),
            event=event,
            event_time=event_time,
            ingested_at=ingested,
            generation=generation or rnd.choice(["g-1", "g-2", GENERATION]),
            connection=rnd.choice(["conn-a", "Conn-B", "legacy:sub-a"]),
            sequence=rnd.choice(sequences),
            succeeded=False if failed else (True if event != "missing" else None),
            payload={
                "severity": rnd.choice(["High", "Low", "Critical"]),
                "recommendation": f"rec-{rnd.randint(0, 3)}",
                "n": serial,
            },
            title=rnd.choice(["", "t-a", "t-b"]),
            operation=f"op-{serial}",
        )

    for key in range(keys):
        for _ in range(rnd.randint(1, 9)):
            history.append(make(key, future=rnd.random() < 0.1))
    persisted = persisted_rows(history)
    # Append retries: exact duplicates, and same-identity rows with new run times.
    for row in rnd.sample(persisted, k=min(6, len(persisted))):
        persisted.append(dict(row))
        persisted.append({**row, "ingested_at": iso(5), "source_generation": "g-retry"})
    rnd.shuffle(persisted)
    incoming = [
        make(rnd.randrange(keys + 5), generation=GENERATION)
        for _ in range(rnd.randint(0, 12))
    ]
    incoming.append(rnd.choice(history))
    return persisted, projection_of(incoming)
