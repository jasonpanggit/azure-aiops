from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_incremental_sync import _source_snapshot

from fabric.data_quality import DataQualityValidator
from fabric.sync_service import FabricSyncService
from fabric_pipelines.vulnerability_pipeline import EXPOSURE_GOLD_POINTER_DOCUMENT
from storage.delta_writer import DeltaWriter
from storage.onelake_documents import OneLakeDocumentStore
from storage.onelake_writer import OneLakeWriter

GOLD_TABLES = (
    "gold_exposure_facts",
    "gold_exposure_dimensions",
    "gold_exposure_facets",
    "gold_exposure_summaries",
    "gold_exposure_evidence",
)


class SimulatedProcessDeath(BaseException):
    pass


class _Lake:
    """One local lakehouse + pointer store shared by successive 'processes'."""

    def __init__(self, tmp_path: Path) -> None:
        self.source = tmp_path / "source"
        self.root = tmp_path / "lakehouse"
        self.pointer = OneLakeDocumentStore(tmp_path / "registry")
        _source_snapshot(self.source)

    def service(self) -> FabricSyncService:
        return FabricSyncService(
            source_root=self.source,
            onelake=OneLakeWriter("workspace", "lakehouse", local_root=self.root),
            delta_writer=DeltaWriter(),
            validator=DataQualityValidator(),
            write_workers=1,
        )

    def sync(self, **kwargs: Any):
        return self.service().sync(exposure_pointer_store=self.pointer, **kwargs)

    def generation(self) -> str:
        return str(self.pointer.read(EXPOSURE_GOLD_POINTER_DOCUMENT)["readable_generation_id"])

    def table(self, name: str) -> list[dict[str, Any]]:
        service = self.service()
        for layer in ("gold", "silver"):
            uri = service.onelake.table_uri(layer, name.split("_", 1)[1])
            if service.delta.exists(uri):
                return service.delta.read(uri)
        raise AssertionError(f"missing table {name}")

    def checkpoint_artifact_kinds(self) -> list[str]:
        manifests = list((self.root / "Files").rglob("manifest.json"))
        assert len(manifests) == 1
        manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
        return sorted(item["kind"] for item in manifest["artifacts"])

    def crash_after_checkpoint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = self.service()
        original = service.publication_checkpoints.persist

        def persist_then_die(**kwargs: Any):
            original(**kwargs)
            raise SimulatedProcessDeath("between checkpoint persist and Gold stage")

        with monkeypatch.context() as patch:
            patch.setattr(service.publication_checkpoints, "persist", persist_then_die)
            with pytest.raises(SimulatedProcessDeath):
                service.sync(exposure_pointer_store=self.pointer)
        assert self.pointer.read(EXPOSURE_GOLD_POINTER_DOCUMENT) == {}


def _id_free_tables(lake: _Lake) -> dict[str, list[dict[str, Any]]]:
    """Gold tables minus every column derived from the generation id."""
    generation = lake.generation()
    out = {}
    for name in GOLD_TABLES:
        out[name] = sorted(
            (
                {
                    key: value
                    for key, value in row.items()
                    if key != "change_version"
                    and not (
                        isinstance(value, str)
                        and ("gold-exposure-" in value or generation in value)
                    )
                }
                for row in lake.table(name)
            ),
            key=lambda row: json.dumps(row, sort_keys=True, default=str),
        )
    return out


def _sorted_table(lake: _Lake, name: str) -> list[dict[str, Any]]:
    return sorted(lake.table(name), key=lambda row: json.dumps(row, sort_keys=True, default=str))


@pytest.fixture
def reference(tmp_path_factory: pytest.TempPathFactory):
    """An uninterrupted run, two publications."""
    lake = _Lake(tmp_path_factory.mktemp("reference"))
    lake.sync()
    first = lake.generation()
    lake.sync()
    return lake, first, lake.generation()


def test_repeated_publication_is_stable_and_uses_the_streamed_generation_id(
    reference,
) -> None:
    lake, first, second = reference
    assert first == second
    assert second.startswith("exposure-gold-")
    assert len(lake.table("gold_exposure_facts")) > 0


def test_kill_between_checkpoint_and_gold_stage_resumes_to_identical_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reference
) -> None:
    lake = _Lake(tmp_path)
    lake.crash_after_checkpoint(monkeypatch)
    kinds = set(lake.checkpoint_artifact_kinds())
    assert "exposure_gold_provenance" in kinds
    assert "exposure_gold_observations" not in kinds

    resumed = lake.sync(replay_source_run_id="source-run-1")

    assert resumed.status == "completed"
    reference_lake, _first, reference_generation = reference
    assert lake.generation() == reference_generation
    for name in GOLD_TABLES:
        assert _sorted_table(lake, name) == _sorted_table(reference_lake, name)


def test_checkpoint_carries_a_compact_provenance_index_not_history_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _Lake(tmp_path)
    lake.crash_after_checkpoint(monkeypatch)
    manifest = json.loads(
        next((lake.root / "Files").rglob("manifest.json")).read_text(encoding="utf-8")
    )
    sizes = {item["kind"]: item["utf8_bytes"] for item in manifest["artifacts"]}
    assert "exposure_gold_provenance" in sizes
    assert "exposure_gold_observations" not in sizes
