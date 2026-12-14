"""Reference (pre-streaming) temporal materialization and synthetic history.

``reference_materialize`` is the algorithm that held the whole persisted
observation table as Python rows. It is kept verbatim as the oracle for the
streaming implementation's differential and memory tests.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from fabric_pipelines.vulnerability_pipeline import (
    TemporalExposureMaterialization,
    _current_fabric_row,
    _current_snapshot_observations,
    _observation_fabric_row,
    _observation_from_fabric_row,
    _observation_identity_content,
    _validate_temporal_rows,
)
from intelligence.vulnerability.exposure_projection import ExposureTemporalProjection
from intelligence.vulnerability.observations import ExposureObservation
from intelligence.vulnerability.projector import project_all

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def reference_visible(rows: Iterable[Mapping[str, Any]], projected_at: str) -> list[dict]:
    return [
        dict(row) for row in rows if str(row.get("ingested_at") or "") <= projected_at
    ]


def reference_materialize(
    projection: ExposureTemporalProjection,
    *,
    existing_rows: Iterable[Mapping[str, Any]] = (),
    known_observation_rows: Iterable[Mapping[str, Any]] | None = None,
) -> TemporalExposureMaterialization:
    existing = tuple(_observation_from_fabric_row(row) for row in existing_rows)
    known = (
        tuple(_observation_from_fabric_row(row) for row in known_observation_rows)
        if known_observation_rows is not None
        else existing
    )
    by_id: dict[str, ExposureObservation] = {}
    for observations in (existing, projection.observations):
        for observation in observations:
            previous = by_id.get(observation.observation_id)
            if previous is not None:
                if _observation_identity_content(
                    previous
                ) != _observation_identity_content(observation):
                    raise ValueError(
                        "Conflicting immutable observation content for "
                        f"{observation.observation_id}"
                    )
                continue
            by_id[observation.observation_id] = observation
    combined = tuple(by_id[key] for key in sorted(by_id))
    current_observations = _current_snapshot_observations(combined, projection)
    current = project_all(current_observations, generation_id=projection.generation_id)
    projected_at_by_current_key: dict[str, str] = {}
    for observation in current_observations:
        previous_at = projected_at_by_current_key.get(observation.current_key)
        if previous_at is None or observation.ingested_at > previous_at:
            projected_at_by_current_key[observation.current_key] = (
                observation.ingested_at
            )
    current_rows = tuple(
        _current_fabric_row(
            item, projected_at=projected_at_by_current_key[item.current_key]
        )
        for item in current
    )
    known_by_id = {item.observation_id: item for item in known}
    for observation in projection.observations:
        previous = known_by_id.get(observation.observation_id)
        if previous is not None and _observation_identity_content(
            previous
        ) != _observation_identity_content(observation):
            raise ValueError(
                "Conflicting immutable observation content for "
                f"{observation.observation_id}"
            )
    all_observation_rows = tuple(_observation_fabric_row(item) for item in combined)
    new_observation_ids = {
        item.observation_id
        for item in projection.observations
        if item.observation_id not in known_by_id
    }
    observation_rows = tuple(
        row
        for row in all_observation_rows
        if row["observation_id"] in new_observation_ids
    )
    _validate_temporal_rows(
        list(observation_rows),
        list(current_rows),
        {item.observation_id for item in combined},
    )
    return TemporalExposureMaterialization(
        observation_rows=observation_rows,
        current_rows=current_rows,
        all_observation_rows=all_observation_rows,
    )


def synthetic_observation(
    index: int,
    *,
    generation: str,
    ingested_at: str,
    event: str = "missing",
    payload_bytes: int = 0,
    source_family: str = "defender",
    connection_id: str = "conn-a",
) -> ExposureObservation:
    target = f"/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-{(index // 8) % 5000}"
    event_time = (EPOCH + timedelta(seconds=index)).isoformat().replace("+00:00", "Z")
    payload: dict[str, Any] = {"severity": "High", "index": index}
    if payload_bytes:
        payload["detail"] = ("x" * 40 + f"{index % 50:02d}") * (payload_bytes // 42)
    return ExposureObservation.create(
        tenant_id="tenant-a",
        connection_id=connection_id,
        source_family=source_family,
        target_id=target,
        target_kind="server",
        weakness_id=f"CVE-2026-{(index // 8 // 5000) % 997:04d}",
        weakness_kind="cve",
        event=event,
        provider_operation_id=f"op-{index}",
        provider_status=event,
        operation_succeeded=True if event != "missing" else None,
        event_time=event_time,
        source_sequence=str(index % 7),
        source_generation=generation,
        ingested_at=ingested_at,
        payload=payload,
        title=f"Finding {index % 997}",
    )
