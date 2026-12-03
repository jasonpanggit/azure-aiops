from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from intelligence.vulnerability.enrichment_cache import EnrichmentCache
from intelligence.vulnerability.enrichment_worker import EnrichmentWorker
from intelligence.vulnerability.exposure_prefetch import (
    ExposureGenerationDiscovery,
    ExposureIdentifierSet,
    ExposurePrefetchService,
    extract_canonical_exposure_ids,
)
from intelligence.vulnerability.models import CVE, SecurityUpdate
from storage.delta_writer import DeltaWriteMode, DeltaWriter
from storage.onelake_documents import OneLakeDocumentStore


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 9, 14, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


class _Discovery:
    def __init__(self, kb_ids: tuple[str, ...], cve_ids: tuple[str, ...]) -> None:
        self.identifiers = ExposureIdentifierSet("generation-7", kb_ids, cve_ids)

    def discover(self) -> ExposureIdentifierSet:
        return self.identifiers


class _Msrc:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def fetch(self, identifiers: tuple[str, ...]) -> tuple[SecurityUpdate, ...]:
        self.events.extend(f"msrc:{identifier}" for identifier in identifiers)
        return tuple(
            SecurityUpdate(
                update_id=identifier,
                kb_id=identifier,
                title="Update",
                cve_ids=("CVE-2026-9001",),
                published_at="2026-09-01",
            )
            for identifier in identifiers
        )


class _Nvd:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.fail = False
        self.source_at = "2026-09-10"

    def fetch_item(self, identifier: str) -> tuple[CVE, str]:
        self.events.append(f"nvd:{identifier}")
        if self.fail:
            raise RuntimeError("secret provider payload")
        return (
            CVE(cve_id=identifier, description="Details", severity="HIGH"),
            self.source_at,
        )


class _Epss:
    def fetch_scores(
        self, identifiers: tuple[str, ...]
    ) -> dict[str, dict[str, float]]:
        return {identifier: {"epss_score": 0.8} for identifier in identifiers}


class _Kev:
    def fetch_catalog(self) -> dict[str, dict[str, str]]:
        return {
            "CVE-2026-9001": {"kev_date_added": "2026-09-01"},
            "CVE-2026-9002": {"kev_date_added": "2026-09-02"},
        }


def _service(
    root: Path,
    clock: _Clock,
    *,
    kb_ids: tuple[str, ...] = (),
    cve_ids: tuple[str, ...] = (),
    max_items: int = 20,
) -> tuple[ExposurePrefetchService, EnrichmentCache, _Nvd, list[str]]:
    events: list[str] = []
    store = OneLakeDocumentStore(root)
    cache = EnrichmentCache(
        "enrichment/items.json",
        store=store,
        clock=lambda: clock.now.timestamp(),
    )
    nvd = _Nvd(events)
    worker = EnrichmentWorker(
        cache,
        msrc_connector=_Msrc(events),
        nvd_connector=nvd,
        epss_connector=_Epss(),
        kev_connector=_Kev(),
        clock=clock,
        refresh_interval_seconds=60,
        failure_retry_seconds=10,
        max_items=max_items,
    )
    return (
        ExposurePrefetchService(
            discovery=_Discovery(kb_ids, cve_ids),
            worker=worker,
            checkpoint_store=store,
            max_items=max_items,
            clock=clock,
        ),
        cache,
        nvd,
        events,
    )


def test_extracts_current_generation_and_source_identifiers() -> None:
    identifiers = extract_canonical_exposure_ids(
        {
            "gold_exposure_facts": (
                {
                    "read_model_generation_id": "generation-7",
                    "active": True,
                    "weakness_kind": "kb",
                    "weakness_id": " kb5030002 ",
                },
                {
                    "read_model_generation_id": "old",
                    "active": True,
                    "weakness_kind": "cve",
                    "weakness_id": "CVE-2026-9999",
                },
                {
                    "read_model_generation_id": "generation-7",
                    "active": False,
                    "weakness_kind": "cve",
                    "weakness_id": "CVE-2026-9998",
                },
            ),
            "gold_exposure_current": (
                {
                    "projection_generation_id": "generation-7",
                    "active": True,
                    "weakness_kind": "cve",
                    "weakness_id": "cve-2026-0002",
                },
            ),
            "gold_container_exposure_current": ({"cve_id": "CVE-2026-0003"},),
            "silver_patch_findings": ({"kb_id": "5030001"}, {"kb_id": "invalid"}),
            "silver_defender_findings": (
                {"cve_id": "CVE-2026-0001"},
                {"cve_id": "cve-2026-0002"},
            ),
            "silver_container_image_exposure": (
                {"cve_ids": ["CVE-2026-0003", "CVE-2026-0004"]},
            ),
        },
        generation_id="generation-7",
    )

    assert identifiers.kb_ids == ("KB5030001", "KB5030002")
    assert identifiers.cve_ids == (
        "CVE-2026-0001",
        "CVE-2026-0002",
        "CVE-2026-0003",
        "CVE-2026-0004",
    )


def test_discovery_requires_a_pointer_and_enforces_bounds(tmp_path: Path) -> None:
    store = OneLakeDocumentStore(tmp_path)

    def read(table: str, _columns: tuple[str, ...]) -> tuple[dict[str, str], ...]:
        if table == "silver_defender_findings":
            return ({"cve_id": "CVE-2026-0001"}, {"cve_id": "CVE-2026-0002"})
        return ()

    discovery = ExposureGenerationDiscovery(pointer_store=store, table_reader=read)
    with pytest.raises(LookupError, match="generation_unavailable"):
        discovery.discover()
    store.write(
        "exposure/gold-generation-pointer.json",
        {"readable_generation_id": "generation-7", "revision": 1},
        expected_revision=0,
    )
    with pytest.raises(ValueError, match="identifier_bound"):
        ExposureGenerationDiscovery(
            pointer_store=store, table_reader=read, max_identifiers=1
        ).discover()
    with pytest.raises(ValueError, match="source_row_bound"):
        ExposureGenerationDiscovery(
            pointer_store=store, table_reader=read, max_rows_per_table=1
        ).discover()


def test_prefetch_expands_kb_cves_and_uses_a_bounded_fair_slice(tmp_path: Path) -> None:
    clock = _Clock()
    service, cache, _nvd, events = _service(
        tmp_path,
        clock,
        kb_ids=("KB5030001",),
        cve_ids=("CVE-2026-9002",),
        max_items=4,
    )

    report = service.run()

    assert report.status == "succeeded"
    assert report.selected_count == 4
    assert report.direct_cve_count == 1
    assert report.expanded_cve_count == 2
    assert events[0] == "msrc:5030001"
    assert cache.get_record("msrc", "KB5030001")["payload"]["cve_ids"] == [
        "CVE-2026-9001"
    ]
    assert cache.get_record("nvd", "CVE-2026-9001")["source_at"] == (
        "2026-09-10T00:00:00Z"
    )
    assert cache.get_record("epss", "CVE-2026-9001") is not None
    assert cache.get_record("kev", "CVE-2026-9001") is not None


def test_missing_targets_precede_due_cached_targets(tmp_path: Path) -> None:
    clock = _Clock()
    first, _cache, _nvd, _events = _service(
        tmp_path, clock, cve_ids=("CVE-2026-9001",), max_items=3
    )
    assert first.run().selected_count == 3
    clock.advance(61)
    second, _cache, _nvd, _events = _service(
        tmp_path,
        clock,
        cve_ids=("CVE-2026-9001", "CVE-2026-9002"),
        max_items=1,
    )

    report = second.run()

    assert [(row["source"], row["identifier"]) for row in report.outcomes] == [
        ("nvd", "CVE-2026-9002")
    ]


def test_new_generation_does_not_inherit_the_previous_cve_cursor(tmp_path: Path) -> None:
    clock = _Clock()
    service, _cache, _nvd, _events = _service(
        tmp_path,
        clock,
        kb_ids=("KB5030001",),
        cve_ids=("CVE-2026-9002",),
        max_items=4,
    )
    service.checkpoint_store.write(
        "enrichment/items.json",
        {
            "revision": 1,
            "prefetch": {
                "generation_id": "generation-6",
                "msrc_cursor": "KB5999999|0|msrc",
                "cve_cursor": "CVE-2026-9001|1|nvd",
            },
        },
        expected_revision=0,
    )

    report = service.run()

    assert [
        (row["source"], row["identifier"]) for row in report.outcomes[1:]
    ] == [
        ("nvd", "CVE-2026-9001"),
        ("epss", "CVE-2026-9001"),
        ("kev", "CVE-2026-9001"),
    ]


def test_checkpoint_survives_item_and_legacy_cache_writes(tmp_path: Path) -> None:
    clock = _Clock()
    service, cache, nvd, _events = _service(
        tmp_path,
        clock,
        cve_ids=("CVE-2026-9001", "CVE-2026-9002"),
        max_items=1,
    )
    nvd.fail = True
    first = service.run()
    cache.set("legacy", {"safe": True})
    clock.advance(11)

    second, _cache, _nvd, _events = _service(
        tmp_path,
        clock,
        cve_ids=("CVE-2026-9001", "CVE-2026-9002"),
        max_items=1,
    )
    report = second.run()

    assert first.outcomes[0]["source"] == "nvd"
    assert report.outcomes[0]["source"] == "epss"
    stored = OneLakeDocumentStore(tmp_path).read("enrichment/items.json")
    assert stored["prefetch"]["cve_cursor"].startswith("CVE-2026-9001|")
    assert "nvd|CVE-2026-9001" in stored["records"]
    assert stored["entries"]["legacy"]["value"] == {"safe": True}


def test_partial_provider_failure_preserves_lkg_and_redacts_report(tmp_path: Path) -> None:
    clock = _Clock()
    service, cache, nvd, _events = _service(
        tmp_path, clock, cve_ids=("CVE-2026-9001",), max_items=3
    )
    service.run()
    previous = cache.get_record("nvd", "CVE-2026-9001", now=clock.now)
    clock.advance(61)
    nvd.fail = True

    report = service.run()

    failed = cache.get_record("nvd", "CVE-2026-9001", now=clock.now)
    assert report.status == "partial"
    assert report.failed_count == 1
    assert failed["payload"] == previous["payload"]
    assert failed["provenance_hash"] == previous["provenance_hash"]
    assert failed["source_at"] == previous["source_at"]
    assert failed["safe_error_code"] == "provider_unavailable"
    assert "secret provider payload" not in json.dumps(report.to_dict())
    assert set(report.outcomes[0]) == {
        "source",
        "identifier",
        "status",
        "attempted_at",
        "succeeded_at",
        "stale",
        "safe_error_code",
    }


def test_invalid_provider_timestamp_is_a_per_item_failure(tmp_path: Path) -> None:
    clock = _Clock()
    service, cache, nvd, _events = _service(
        tmp_path, clock, cve_ids=("CVE-2026-9001",), max_items=3
    )
    service.run()
    previous = cache.get_record("nvd", "CVE-2026-9001", now=clock.now)
    clock.advance(61)
    nvd.source_at = "invalid provider timestamp"

    report = service.run()

    failed = cache.get_record("nvd", "CVE-2026-9001", now=clock.now)
    assert report.status == "partial"
    assert report.failed_count == 1
    assert failed["safe_error_code"] == "malformed_response"
    assert failed["payload"] == previous["payload"]
    assert failed["source_at"] == previous["source_at"]
    assert {row["source"] for row in report.outcomes if row["status"] == "succeeded"} == {
        "epss",
        "kev",
    }


def test_factory_reads_actual_delta_tables_from_aiops_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import refresh_exposure_enrichment as cli

    root = tmp_path / "aiops"
    OneLakeDocumentStore(root).write(
        "exposure/gold-generation-pointer.json",
        {"readable_generation_id": "generation-7", "revision": 1},
        expected_revision=0,
    )
    rows = {
        "gold_exposure_facts": {
            "read_model_generation_id": "generation-7",
            "weakness_kind": "kb",
            "weakness_id": "KB5030001",
            "active": True,
        },
        "gold_exposure_current": {
            "projection_generation_id": "generation-7",
            "weakness_kind": "cve",
            "weakness_id": "CVE-2026-9001",
            "active": True,
        },
        "gold_container_exposure_current": {"cve_id": "CVE-2026-9002"},
        "silver_patch_findings": {"kb_id": "5030002"},
        "silver_defender_findings": {"cve_id": "CVE-2026-9003"},
        "silver_container_image_exposure": {"cve_ids": ["CVE-2026-9004"]},
    }
    writer = DeltaWriter()
    for table, row in rows.items():
        writer.write(
            root / "Tables" / table,
            [{**row, "unrelated": "not projected"}],
            mode=DeltaWriteMode.OVERWRITE,
            required_columns=None,
        )
    monkeypatch.setenv("AIOPS_HOME", str(root))
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", str(root / "connections"))

    service = cli._build_prefetch_service(max_items=1)
    identifiers = service.discovery.discover()

    assert identifiers.generation_id == "generation-7"
    assert identifiers.kb_ids == ("KB5030001", "KB5030002")
    assert identifiers.cve_ids == (
        "CVE-2026-9001",
        "CVE-2026-9002",
        "CVE-2026-9003",
        "CVE-2026-9004",
    )
    assert service.discovery.pointer_store.root == str(root)
    assert service.checkpoint_store.root == str(root)
    assert cli._build_table_reader(str(root))(
        "silver_patch_findings", ("kb_id",)
    ) == ({"kb_id": "5030002"},)
    clock = _Clock()
    service.clock = clock
    service.worker.clock = clock
    service.worker.cache.clock = lambda: clock.now.timestamp()
    service.worker.msrc_connector = _Msrc([])
    output = io.StringIO()

    assert cli.main(
        ["--prefetch-generation", "--max-items", "1"],
        prefetch_factory=lambda *, max_items: service,
        stdout=output,
    ) == 0
    report = json.loads(output.getvalue())
    assert report["selected_count"] == 1
    assert report["outcomes"][0]["source"] == "msrc"
    saved = OneLakeDocumentStore(root).read(service.worker.cache.document)
    assert saved["prefetch"]["generation_id"] == "generation-7"
    assert "msrc|KB5030001" in saved["records"]


@pytest.mark.parametrize(
    ("root", "expected"),
    [
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/aiops",
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Tables",
        ),
        ("/tmp/lakehouse/Files", Path("/tmp/lakehouse/Tables")),
        ("/tmp/aiops", Path("/tmp/aiops/Tables")),
    ],
)
def test_prefetch_resolves_authoritative_table_root(root: str, expected: str | Path) -> None:
    from scripts.refresh_exposure_enrichment import _table_root

    assert _table_root(root) == expected


@pytest.mark.parametrize(
    "conflict",
    (["--all-due"], ["--source", "nvd"], ["--id", "CVE-2026-9001"], ["--force"]),
)
def test_cli_rejects_conflicting_prefetch_modes(conflict: list[str]) -> None:
    from scripts.refresh_exposure_enrichment import main

    output = io.StringIO()
    result = main(
        ["--prefetch-generation", *conflict],
        prefetch_factory=lambda **_kwargs: pytest.fail("must reject before building"),
        stdout=output,
    )

    assert result == 2
    assert json.loads(output.getvalue())["safe_error_code"] == "invalid_refresh_contract"


def test_cli_reports_partial_results_without_provider_payloads(tmp_path: Path) -> None:
    from scripts.refresh_exposure_enrichment import main

    clock = _Clock()
    service, _cache, nvd, _events = _service(
        tmp_path, clock, cve_ids=("CVE-2026-9001",), max_items=3
    )
    nvd.fail = True
    output = io.StringIO()
    result = main(
        ["--prefetch-generation", "--max-items", "3"],
        prefetch_factory=lambda *, max_items: service,
        stdout=output,
    )

    assert result == 0
    assert json.loads(output.getvalue())["status"] == "partial"
    assert json.loads(output.getvalue())["failed_count"] == 1
    assert "secret provider payload" not in output.getvalue()
