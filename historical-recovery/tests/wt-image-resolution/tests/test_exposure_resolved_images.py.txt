"""Container-image resolution records cross the ingestion/publication boundary."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_container_image_exposure import (
    DIGEST_A,
    OBSERVED,
    REGISTRY,
    _granular_image_row,
    _resolution_row,
)
from test_incremental_sync import FIXTURE

import fabric.projection_coordinator as projection_module
from fabric.data_quality import DataQualityValidator
from fabric.dataset_mapper import (
    IMAGE_RESOLUTION_ENTITY_FILE,
    IMAGE_RESOLUTIONS_KEY,
    InventoryDatasetMapper,
    temporal_products_from_legacy,
)
from fabric.sync_service import FabricSyncService
from onboarding.graph_normalize import Normalizer
from onboarding.ingestion_storage import DatasetStore
from storage.delta_writer import DeltaWriter
from storage.onelake_writer import OneLakeWriter

REGISTRY_RESOURCE = {
    "id": REGISTRY,
    "name": "acr1",
    "type": "Microsoft.ContainerRegistry/registries",
    "location": "australiaeast",
    "subscriptionId": "sub1",
    "resourceGroup": "rg1",
    "tenantId": "tenant1",
}
OTHER_DIGEST = f"sha256:{'c' * 64}"
OTHER_TARGET = f"{REGISTRY}/securityentitydata/repositories-api-images-other"


def _assessments() -> list[dict[str, Any]]:
    """One still-unhealthy image and one image whose findings are all healthy."""
    return [
        _granular_image_row("openssl", ["High"], ["CVE-2026-1001"]),
        _resolution_row(
            "zlib", "Healthy", ["CVE-2026-2002"], digest=OTHER_DIGEST, target=OTHER_TARGET
        ),
    ]


def _publish(root: Path, *, with_resolutions: bool = True) -> str:
    payload = json.loads(FIXTURE.read_text())
    payload["resources"] = [*payload.get("resources", []), REGISTRY_RESOURCE]
    payload["defender_assessments"] = _assessments()
    graph = Normalizer({"connection_id": "connection-1"}).normalize(
        payload, datetime(2026, 9, 2, tzinfo=UTC), run_id="generation-1"
    )
    if not with_resolutions:
        graph.entities.pop(IMAGE_RESOLUTION_ENTITY_FILE)
    store = DatasetStore(root)
    store.publish(
        graph,
        payload,
        {"runId": "generation-1", "startedAt": OBSERVED, "status": "completed"},
    )
    snapshot = store.current_generation()
    assert snapshot is not None
    return str(snapshot)


def _service(root: Path, source: Path) -> FabricSyncService:
    return FabricSyncService(
        source_root=source,
        onelake=OneLakeWriter("workspace", "lakehouse", local_root=root / "lakehouse"),
        delta_writer=DeltaWriter(),
        validator=DataQualityValidator(),
    )


def test_mapper_reads_resolution_rows_only_when_asked(tmp_path: Path) -> None:
    snapshot = _publish(tmp_path)

    default = InventoryDatasetMapper().load(snapshot, "run-1")
    requested = InventoryDatasetMapper().load(
        snapshot, "run-1", include_image_resolutions=True
    )

    assert IMAGE_RESOLUTIONS_KEY not in default
    rows = requested[IMAGE_RESOLUTIONS_KEY]
    assert [(r["resolution_level"], r["image_digest"], r["cve_id"]) for r in rows] == [
        ("image", OTHER_DIGEST, "")
    ]
    assert rows[0]["tenant_id"] == "tenant1"
    assert rows[0]["subscription_id"] == "sub1"
    assert rows[0]["status"] == "Healthy"
    assert rows[0]["last_assessed_at"] == OBSERVED


def test_older_generation_without_the_entity_file_reads_as_empty(tmp_path: Path) -> None:
    snapshot = _publish(tmp_path, with_resolutions=False)
    (Path(snapshot) / "entities" / f"{IMAGE_RESOLUTION_ENTITY_FILE}.jsonl").unlink(
        missing_ok=True
    )

    loaded = InventoryDatasetMapper().load(
        snapshot, "run-1", include_image_resolutions=True
    )

    assert loaded[IMAGE_RESOLUTIONS_KEY] == []


def test_resolution_is_never_published_as_a_table_or_silver_exposure_column(
    tmp_path: Path,
) -> None:
    datasets = InventoryDatasetMapper().load(
        _publish(tmp_path), "run-1", include_image_resolutions=True
    )

    published = {name: rows for name, rows in datasets.items() if name != IMAGE_RESOLUTIONS_KEY}
    assert not [name for name in published if "resolution" in name]
    assert OTHER_DIGEST not in json.dumps(published, default=str)
    exposure = datasets["silver_container_image_exposure"]
    assert [row["image_digest"] for row in exposure] == [DIGEST_A]
    assert "connection_id" not in exposure[0]


def test_projection_carries_resolutions_without_creating_observations(
    tmp_path: Path,
) -> None:
    datasets = InventoryDatasetMapper().load(
        _publish(tmp_path), "run-1", include_image_resolutions=True
    )
    resolutions = datasets.pop(IMAGE_RESOLUTIONS_KEY)

    bare = temporal_products_from_legacy(
        datasets, generation_id="g1", ingested_at=OBSERVED
    )
    carried = temporal_products_from_legacy(
        datasets,
        generation_id="g1",
        ingested_at=OBSERVED,
        image_resolutions=resolutions,
    )

    assert bare.image_resolutions == ()
    assert list(carried.image_resolutions) == resolutions
    assert carried.observations == bare.observations
    assert carried.current == bare.current
    assert carried.observations, "the unhealthy image still opens its finding"


def test_coordinator_hands_resolutions_to_the_projection_and_never_publishes_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    _publish(source)
    service = _service(tmp_path, source)
    captured: list[Any] = []
    real = projection_module.temporal_products_from_legacy

    def capture(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        captured.append(result)
        return result

    monkeypatch.setattr(projection_module, "temporal_products_from_legacy", capture)
    coordinator = projection_module.FabricProjectionCoordinator(service)

    products = coordinator.project(coordinator.resolve_source(), project_exposure=True)

    assert len(captured) == 1
    assert [r["image_digest"] for r in captured[0].image_resolutions] == [OTHER_DIGEST]
    assert IMAGE_RESOLUTIONS_KEY not in products.datasets
    assert not [name for name in products.datasets if "resolution" in name]
