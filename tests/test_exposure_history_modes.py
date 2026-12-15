from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_incremental_sync import _source_snapshot

import fabric.sync_service as sync_module
from fabric.data_quality import DataQualityValidator
from fabric.sync_service import FabricSyncService
from fabric_pipelines.exposure_history_slim import ExposureHistoryShadowMismatch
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

    def service(self, mode: str) -> FabricSyncService:
        return FabricSyncService(
            source_root=self.source,
            onelake=OneLakeWriter("workspace", "lakehouse", local_root=self.root),
            delta_writer=DeltaWriter(),
            validator=DataQualityValidator(),
            write_workers=1,
            exposure_history_mode=mode,
        )

    def sync(self, mode: str, **kwargs: Any):
        return self.service(mode).sync(exposure_pointer_store=self.pointer, **kwargs)

    def generation(self) -> str:
        return str(self.pointer.read(EXPOSURE_GOLD_POINTER_DOCUMENT)["readable_generation_id"])

    def table(self, name: str) -> list[dict[str, Any]]:
        service = self.service("legacy")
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

    def crash_after_checkpoint(self, mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
        service = self.service(mode)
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
    """Uninterrupted runs, two publications each, for every mode."""
    results = {}
    for mode in ("legacy", "slim", "shadow"):
        lake = _Lake(tmp_path_factory.mktemp(mode))
        lake.sync(mode)
        first = lake.generation()
        lake.sync(mode)
        results[mode] = (lake, first, lake.generation())
    return results


def test_every_mode_publishes_identical_tables_and_only_the_id_format_changes(
    reference,
) -> None:
    legacy_lake, legacy_first, legacy_second = reference["legacy"]
    assert legacy_first == legacy_second
    for mode in ("slim", "shadow"):
        lake, first, second = reference[mode]
        assert first == second
        for table in ("gold_exposure_current", "silver_exposure_observations"):
            assert sorted(
                lake.table(table), key=lambda row: row["resource_id"]
            ) == sorted(legacy_lake.table(table), key=lambda row: row["resource_id"])
        assert _id_free_tables(lake) == _id_free_tables(legacy_lake)
        assert len(lake.table("gold_exposure_facts")) > 0
    # shadow publishes the legacy result; slim moves to the streamed id once.
    assert reference["shadow"][2] == legacy_second
    for name in GOLD_TABLES:
        assert _sorted_table(reference["shadow"][0], name) == _sorted_table(
            legacy_lake, name
        )
    assert reference["slim"][2] != legacy_second
    assert reference["slim"][2].startswith("exposure-gold-")


@pytest.mark.parametrize(
    ("crash_mode", "resume_mode", "expected_kinds", "expects"),
    [
        ("legacy", "legacy", {"exposure_gold_observations"}, "legacy"),
        # A checkpoint written by the old (or legacy-mode) code resumes
        # correctly even though the new code now runs in slim mode.
        ("legacy", "slim", {"exposure_gold_observations"}, "legacy"),
        ("slim", "slim", {"exposure_gold_provenance"}, "slim"),
        ("slim", "legacy", {"exposure_gold_provenance"}, "slim"),
        (
            "shadow",
            "slim",
            {"exposure_gold_observations", "exposure_gold_provenance"},
            "legacy",
        ),
    ],
)
def test_kill_between_checkpoint_and_gold_stage_resumes_to_identical_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reference,
    crash_mode: str,
    resume_mode: str,
    expected_kinds: set[str],
    expects: str,
) -> None:
    lake = _Lake(tmp_path)
    lake.crash_after_checkpoint(crash_mode, monkeypatch)
    kinds = set(lake.checkpoint_artifact_kinds())
    assert expected_kinds <= kinds
    if crash_mode == "slim":
        assert "exposure_gold_observations" not in kinds

    resumed = lake.sync(resume_mode, replay_source_run_id="source-run-1")

    assert resumed.status == "completed"
    reference_lake, _first, reference_generation = reference[expects]
    assert lake.generation() == reference_generation
    for name in GOLD_TABLES:
        assert _sorted_table(lake, name) == _sorted_table(reference_lake, name)


def test_slim_checkpoint_artifact_is_compact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes = {}
    for mode in ("legacy", "slim"):
        lake = _Lake(tmp_path / mode)
        lake.crash_after_checkpoint(mode, monkeypatch)
        manifest = json.loads(
            next((lake.root / "Files").rglob("manifest.json")).read_text(encoding="utf-8")
        )
        sizes[mode] = {item["kind"]: item["utf8_bytes"] for item in manifest["artifacts"]}
    assert "exposure_gold_provenance" in sizes["slim"]
    assert "exposure_gold_observations" not in sizes["slim"]
    assert sum(sizes["slim"].values()) < sum(sizes["legacy"].values())


def test_shadow_mode_fails_the_stage_on_a_difference_without_row_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _Lake(tmp_path)
    lake.sync("shadow")
    original = sync_module.assert_shadow_gold_matches

    def mismatching(*args: Any, **kwargs: Any) -> None:
        raise ExposureHistoryShadowMismatch(
            "Exposure history shadow mismatch in gold_exposure_facts: 1 changed keys"
        )

    monkeypatch.setattr(sync_module, "assert_shadow_gold_matches", mismatching)
    with pytest.raises(ExposureHistoryShadowMismatch, match="gold_exposure_facts"):
        lake.sync("shadow")
    generation = lake.generation()
    monkeypatch.setattr(sync_module, "assert_shadow_gold_matches", original)
    assert lake.generation() == generation


def test_invalid_mode_is_rejected_at_construction(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="FABRIC_EXPOSURE_HISTORY_MODE"):
        _Lake(tmp_path).service("fast")
