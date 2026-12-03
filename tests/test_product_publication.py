"""Contracts for inventory source generations used by product publication."""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
import sys
from copy import deepcopy
from dataclasses import asdict, is_dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from inventory_query_scenario import inventory_query_rows

from intelligence.inventory.combine import (
    _load_combined_inventory_generation,
    publish_combined_inventory_snapshot,
)
from intelligence.inventory.fabric_contracts import (
    INVENTORY_FABRIC_CONTRACTS,
    validate_inventory_dataset,
)
from storage.datasets import DatasetStore, GenerationPointerConditions

INVENTORY_DATASETS = {
    "inventory/os_observations",
    "inventory/source_status",
    "inventory/software_observations",
    "inventory/software_source_status",
    "inventory/resource_observations",
}
RED = "WAVE0_RED: inventory product publication not implemented"

_benchmark_spec = importlib.util.spec_from_file_location(
    "benchmark_fabric_product_publication",
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "benchmark_fabric_product_publication.py",
)
assert _benchmark_spec is not None and _benchmark_spec.loader is not None
_benchmark_module = importlib.util.module_from_spec(_benchmark_spec)
sys.modules[_benchmark_spec.name] = _benchmark_module
_benchmark_spec.loader.exec_module(_benchmark_module)
PublicationBenchmarkArm = _benchmark_module.PublicationBenchmarkArm
PublicationBuildProvenance = _benchmark_module.PublicationBuildProvenance
PublicationBenchmarkReport = _benchmark_module.PublicationBenchmarkReport
LegacyPublicationMeasurement = _benchmark_module.LegacyPublicationMeasurement
run_legacy_publication_baseline = _benchmark_module.run_legacy_publication_baseline
verify_frozen_legacy_source = _benchmark_module.verify_frozen_legacy_source
verify_paired_legacy_sources = _benchmark_module.verify_paired_legacy_sources
verify_fresh_legacy_sync = _benchmark_module.verify_fresh_legacy_sync
write_publication_benchmark_report = _benchmark_module.write_publication_benchmark_report
_write_publication_benchmark_report = _benchmark_module._write_publication_benchmark_report


def _nested_keys(value):
    if isinstance(value, dict):
        return set(value) | {
            key for item in value.values() for key in _nested_keys(item)
        }
    if isinstance(value, (list, tuple)):
        return {key for item in value for key in _nested_keys(item)}
    return set()


def _nested_values(value):
    if isinstance(value, dict):
        return [item for child in value.values() for item in _nested_values(child)]
    if isinstance(value, (list, tuple)):
        return [item for child in value for item in _nested_values(child)]
    return [value]


def _block_unrelated_projectors(monkeypatch):
    import fabric.sync_service as sync
    import fabric_pipelines.vulnerability_pipeline as vulnerability

    def forbidden(*_args, **_kwargs):
        raise AssertionError("inventory product publication invoked an unrelated projector")

    monkeypatch.setattr(sync.InventoryDatasetMapper, "load", forbidden)
    monkeypatch.setattr(sync.FabricSyncService, "_load_workload_products", forbidden)
    monkeypatch.setattr(sync.FabricSyncService, "_synchronize_ontology", forbidden)
    monkeypatch.setattr(sync.OntologyGenerationPublisher, "publish", forbidden)
    monkeypatch.setattr(sync.ExposureGoldFabricPublisher, "publish", forbidden)
    for pipeline in (sync.change_pipeline, sync.predictive_pipeline, sync.incident_pipeline):
        monkeypatch.setattr(pipeline, "run", forbidden)
    for name in ("materialize_temporal_exposure_tables", "materialize_container_exposure_tables"):
        monkeypatch.setattr(sync, name, forbidden)
        monkeypatch.setattr(vulnerability, name, forbidden)


@pytest.fixture
def combined_generation(tmp_path: Path):
    observed_at = "2026-01-01T00:00:00Z"
    source = tmp_path / "source"
    resource = next(row for row in inventory_query_rows() if row["family"] == "paas")
    resource.update(
        timestamp=observed_at,
        change_version="change-1",
        sku="",
        tier="",
        runtime="",
        provisioning_state="",
        os_name="",
        os_version="",
    )
    datasets = {
        "inventory/os_observations": [
            {
                "resource_id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-1",
                "machine_name": "vm-1",
                "source_type": "azure_vm",
                "os_name": "Unknown OS",
                "os_version": "Unknown",
                "subscription_id": "sub-a",
                "resource_group": "rg",
                "environment": "Unknown",
                "observed_at": observed_at,
                "evidence": [],
                "source_status": "ready",
                "lifecycle_status": "Unknown",
                "review_required": False,
                "query_version": "inventory-os-v1",
                "os_type": "",
                "image_publisher": "",
                "image_offer": "",
                "image_sku": "",
                "image_version": "",
                "computer_name": "",
                "machine_status": "",
                "support_channel": "",
            }
        ],
        "inventory/source_status": [
            {
                "source_type": "azure_vm",
                "state": "ready",
                "observed_at": observed_at,
                "query_version": "inventory-os-v1",
                "row_count": 1,
                "error": "",
                "run_id": "source-1",
                "requested_scope": {"subscription": ["sub-a"]},
            }
        ],
        "inventory/software_observations": [],
        "inventory/software_source_status": [
            {
                "source_type": "logs",
                "state": "ready",
                "observed_at": observed_at,
                "query_version": "inventory-software-v1",
                "row_count": 0,
                "error": "",
                "workspace_count": 1,
                "requested_scope": {"subscription": ["sub-a"]},
            }
        ],
        "inventory/resource_observations": [resource],
    }
    DatasetStore(source).publish(
        datasets,
        {},
        {"runId": "source-1", "status": "completed", "startedAt": observed_at},
        ontology={},
    )
    combined_root = tmp_path / "combined"
    manifest = publish_combined_inventory_snapshot({"connection-a": source}, combined_root)
    return DatasetStore(combined_root), manifest


def test_combined_product_source_is_complete_and_quality_checked(combined_generation):
    store, manifest = combined_generation
    datasets, selected = _load_combined_inventory_generation(
        store,
        source_run_id=manifest["runId"],
        expected_manifest_hash=manifest["integrityHash"],
    )

    assert selected == manifest
    assert set(datasets) == INVENTORY_DATASETS == set(INVENTORY_FABRIC_CONTRACTS)
    assert all(
        validate_inventory_dataset(name, rows).passed for name, rows in datasets.items()
    )
    assert datasets["inventory/source_status"][0]["state"] == "ready"
    assert datasets["inventory/software_source_status"][0]["state"] == "ready"


def test_combined_product_source_remains_pinned_after_pointer_change(combined_generation):
    store, manifest = combined_generation
    before, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    store.publish(
        {name: [] for name in INVENTORY_DATASETS},
        {},
        {"runId": "later-source", "status": "completed", "startedAt": "2026-01-02T00:00:00Z"},
        ontology={},
    )

    after, selected = _load_combined_inventory_generation(
        store, source_run_id=manifest["runId"]
    )
    assert selected == manifest
    assert after == before
    assert store.read_dataset("inventory/os_observations") == []


def test_manifest_declares_exact_inventory_atomic_group(combined_generation, monkeypatch):
    import intelligence.inventory.fabric_publication as publication

    store, source = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=source["runId"])
    builder = getattr(publication, "build_inventory_domain_product", None)
    if builder is None:
        pytest.fail(RED)

    _block_unrelated_projectors(monkeypatch)
    product = builder(
        datasets=datasets,
        source_generation=source["runId"],
        product_generation_id="inventory-product-1",
    )
    repeated = builder(
        datasets=datasets,
        source_generation=source["runId"],
        product_generation_id="inventory-product-1",
    )
    manifest = product.manifest
    assert is_dataclass(manifest) and manifest.__dataclass_params__.frozen
    assert manifest.source_generation == source["runId"]
    assert manifest.schema_version and manifest.atomic_group
    manifest_data = asdict(manifest)
    assert {"lineage", "compatibility"} <= set(manifest_data)
    assert re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", manifest.product_hash)
    assert manifest.product_hash == repeated.manifest.product_hash
    changed = deepcopy(datasets)
    changed["inventory/os_observations"][0]["machine_name"] = "different-vm"
    changed_product = builder(
        datasets=changed,
        source_generation=source["runId"],
        product_generation_id="inventory-product-1",
    )
    assert changed_product.manifest.product_hash != manifest.product_hash

    tables = {table.logical_name: table for table in manifest.tables}
    assert set(tables) == INVENTORY_DATASETS
    assert len(manifest.tables) == len(INVENTORY_DATASETS)
    for name, table in tables.items():
        assert table.row_count == len(datasets[name])
        assert table.schema_version and table.quality.passed
        assert re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", table.content_hash)
        assert re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", table.schema_hash)
    for physical in product.tables:
        assert physical.schema.field("product_generation_id").nullable is False
        assert all(
            row["product_generation_id"] == "inventory-product-1"
            for row in physical.rows()
        )
    assert not {
        "page", "page_id", "route", "drawer", "copilot", "page_snapshot"
    } & _nested_keys(manifest_data)


def test_inventory_product_rejects_incomplete_or_physically_invalid_sources(combined_generation):
    from intelligence.inventory.fabric_publication import build_inventory_domain_product

    store, source = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=source["runId"])
    incomplete = {name: rows for name, rows in datasets.items() if name != "inventory/source_status"}
    with pytest.raises(ValueError, match="exact five"):
        build_inventory_domain_product(
            datasets=incomplete, source_generation=source["runId"], product_generation_id="p1"
        )
    invalid = deepcopy(datasets)
    invalid["inventory/os_observations"][0].pop("os_name")
    with pytest.raises(ValueError, match="non-nullable"):
        build_inventory_domain_product(
            datasets=invalid, source_generation=source["runId"], product_generation_id="p1"
        )
    with pytest.raises(ValueError, match="safe path"):
        build_inventory_domain_product(
            datasets=datasets, source_generation=source["runId"], product_generation_id="../p1"
        )


def test_inventory_product_persists_casefolded_subscription_scope_keys(combined_generation):
    from intelligence.inventory.fabric_publication import build_inventory_domain_product

    store, source = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=source["runId"])
    datasets["inventory/os_observations"][0]["subscription_id"] = "  ſub-a  "
    datasets["inventory/resource_observations"][0]["subscription_id"] = " Straße "
    product = build_inventory_domain_product(
        datasets=datasets, source_generation=source["runId"], product_generation_id="p1"
    )
    tables = {table.logical_name: table for table in product.tables}
    assert tables["inventory/os_observations"].rows()[0]["subscription_scope_key"] == "sub-a"
    assert tables["inventory/resource_observations"].rows()[0]["subscription_scope_key"] == "strasse"


def test_inventory_product_hashes_physical_resource_payloads(combined_generation):
    from intelligence.inventory.fabric_publication import build_inventory_domain_product
    from intelligence.inventory.models import resource_payload_hash

    store, manifest = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    datasets["inventory/resource_observations"][0]["provider_payload_json"] = '{"文字":"value"}'
    product = build_inventory_domain_product(
        datasets=datasets, source_generation=manifest["runId"], product_generation_id="product-1"
    )
    table = next(
        table for table in product.tables
        if table.logical_name == "inventory/resource_observations"
    )
    row = table.rows()[0]
    assert row["resource_payload_hash"] == resource_payload_hash(
        row["tags_json"], row["provider_payload_json"]
    )


def test_large_resource_payload_is_staged_and_reusable(combined_generation, tmp_path):
    from intelligence.inventory.fabric_publication import build_inventory_domain_product
    from intelligence.inventory.payload_store import InventoryPayloadStore

    store, manifest = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    original = '{"text":"' + "文字" * 2000 + '"}'
    datasets["inventory/resource_observations"][0]["provider_payload_json"] = original
    product = build_inventory_domain_product(
        datasets=datasets, source_generation=manifest["runId"], product_generation_id="product-1"
    )
    table = next(
        table for table in product.tables
        if table.logical_name == "inventory/resource_observations"
    )
    row = table.rows()[0]
    payloads = InventoryPayloadStore(tmp_path / "inventory-products")
    payloads.stage(product)
    payloads.stage(product)
    assert payloads.read(row["resource_payload_hash"]) == (row["tags_json"], original)


def test_inventory_submission_stages_payload_before_promotion(combined_generation, tmp_path):
    from fabric.product_publisher import FabricProductPublisher
    from intelligence.inventory.fabric_publication import (
        InventoryProductSubmission,
        build_inventory_domain_product,
        inventory_product_table_contracts,
        submit_inventory_domain_product,
    )
    from intelligence.inventory.payload_store import InventoryPayloadStore
    from storage.datasets import GenerationPointerConditions

    store, manifest = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    original = '{"text":"' + "文字" * 2000 + '"}'
    datasets["inventory/resource_observations"][0]["provider_payload_json"] = original
    product = build_inventory_domain_product(
        datasets=datasets, source_generation=manifest["runId"], product_generation_id="product-1"
    )
    publisher = FabricProductPublisher(
        DatasetStore(tmp_path / "products"),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    submit_inventory_domain_product(
        publisher,
        InventoryProductSubmission(
            product=product,
            pointer_conditions=GenerationPointerConditions.initial(),
            owner_id="owner",
            fence=1,
        ),
    )
    table = next(t for t in product.tables if t.logical_name == "inventory/resource_observations")
    row = table.rows()[0]
    assert InventoryPayloadStore(publisher.product_root).read(row["resource_payload_hash"])[1] == original
    assert publisher.read_pointer().pointer.active_generation == "product-1"
    assert publisher.read_manifest("product-1") == product.manifest


def test_inventory_submission_checks_sql_visibility_before_promotion(
    combined_generation, tmp_path
):
    from fabric.product_publisher import (
        FabricProductPublisher,
        ProductPublicationSafetyError,
    )
    from intelligence.inventory.combine import _wait_for_product_sql_visibility
    from intelligence.inventory.fabric_contracts import (
        generation_qualified_inventory_contracts,
    )
    from intelligence.inventory.fabric_publication import (
        InventoryProductSubmission,
        build_inventory_domain_product,
        inventory_product_table_contracts,
        submit_inventory_domain_product,
    )
    from intelligence.inventory.sql_generation import (
        FabricSqlInventoryGenerationVerifier,
    )
    from storage.datasets import GenerationPointerConditions

    store, manifest = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    publisher = FabricProductPublisher(
        DatasetStore(tmp_path / "products"),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )

    def product(generation):
        return build_inventory_domain_product(
            datasets=datasets,
            source_generation=manifest["runId"],
            product_generation_id=generation,
        )

    first = submit_inventory_domain_product(
        publisher,
        InventoryProductSubmission(product("first"), GenerationPointerConditions.initial(), "a", 1),
    )
    candidate = product("second")
    submission = InventoryProductSubmission(
        candidate, GenerationPointerConditions.from_snapshot(first), "b", 2
    )
    class Reader:
        def __init__(self):
            self.endpoint = SimpleNamespace(schema="dbo")
            self.ready = False
            self.queries = []
            self.contracts = generation_qualified_inventory_contracts()
            self.counts = {
                entry.physical_name: entry.row_count for entry in candidate.manifest.tables
            }

        def column_names(self, table):
            if not self.ready and table == list(self.counts)[-1]:
                return set()
            contract = next(
                contract for contract in self.contracts.values()
                if contract.table_name == table
            )
            omitted = {
                "inventory/os_observations": {"evidence", "lifecycle_evidence"},
                "inventory/software_observations": {"evidence", "raw_identity"},
            }
            return set(contract.schema.names) - omitted.get(contract.logical_name, set())

        def query(self, sql, parameters=(), *, max_rows=None):
            self.queries.append((parameters, max_rows))
            table = re.search(r"FROM \[dbo\]\.\[([^]]+)\]", sql).group(1)
            return [{"total_count": self.counts[table]}]

    reader = Reader()
    verifier = FabricSqlInventoryGenerationVerifier(reader=reader, publisher=publisher)

    def check_visibility(generation):
        _wait_for_product_sql_visibility(generation, verifier, attempts=1)

    with pytest.raises(ProductPublicationSafetyError, match="SQL visibility"):
        submit_inventory_domain_product(publisher, submission, visibility_check=check_visibility)
    assert publisher.read_pointer() == first

    reader.ready = True
    promoted = submit_inventory_domain_product(
        publisher, submission, visibility_check=check_visibility
    )
    assert promoted.pointer.active_generation == "second"
    assert len(reader.queries) >= 5
    assert all(params == ("second",) and limit == 1 for params, limit in reader.queries)


@pytest.mark.parametrize("field", ["evidence", "lifecycle_evidence"])
def test_sql_visibility_rejects_tampered_nested_delta_data(
    combined_generation, tmp_path, field
):
    import pyarrow as pa
    from deltalake import write_deltalake

    from fabric.product_publisher import FabricProductPublisher
    from intelligence.inventory.fabric_publication import (
        build_inventory_domain_product,
        inventory_product_table_contracts,
    )
    from intelligence.inventory.query_adapter import InventoryQueryUnavailableError
    from intelligence.inventory.sql_generation import (
        FabricSqlInventoryGenerationVerifier,
    )

    store, manifest = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    product = build_inventory_domain_product(
        datasets=datasets, source_generation=manifest["runId"], product_generation_id="product-1"
    )
    publisher = FabricProductPublisher(
        DatasetStore(tmp_path / "products"),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    publisher.stage(product)
    table = next(t for t in product.tables if t.logical_name == "inventory/os_observations")
    rows = table.rows()
    rows[0][field] = (
        [{"source_engine": "altered"}] if field == "evidence" else ["altered"]
    )
    write_deltalake(
        str(publisher.product_root / "tables" / table.physical_name),
        pa.Table.from_pylist(rows, schema=table.schema),
        mode="overwrite",
    )

    class Reader:
        def column_names(self, _table):
            raise AssertionError("corrupt Delta data must be rejected before SQL checks")

    verifier = FabricSqlInventoryGenerationVerifier(reader=Reader(), publisher=publisher)
    with pytest.raises(InventoryQueryUnavailableError, match="manifest is not verified"):
        verifier("product-1")


def test_inventory_submission_rejects_mismatched_existing_payload(combined_generation, tmp_path):
    from fabric.product_publisher import FabricProductPublisher
    from intelligence.inventory.fabric_publication import (
        InventoryProductSubmission,
        build_inventory_domain_product,
        inventory_product_table_contracts,
        submit_inventory_domain_product,
    )
    from intelligence.inventory.payload_store import InventoryPayloadUnavailableError
    from storage.datasets import GenerationPointerConditions
    from storage.onelake_documents import OneLakeDocumentStore

    store, manifest = combined_generation
    datasets, _ = _load_combined_inventory_generation(store, source_run_id=manifest["runId"])
    datasets["inventory/resource_observations"][0]["provider_payload_json"] = (
        '{"text":"' + "文字" * 2000 + '"}'
    )
    product = build_inventory_domain_product(
        datasets=datasets, source_generation=manifest["runId"], product_generation_id="product-1"
    )
    publisher = FabricProductPublisher(
        DatasetStore(tmp_path / "products"),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    table = next(t for t in product.tables if t.logical_name == "inventory/resource_observations")
    digest = table.rows()[0]["resource_payload_hash"]
    OneLakeDocumentStore(publisher.product_root).create_only(
        f"payloads/{digest}.json", {"tags_json": "{}", "provider_payload_json": "{}"}
    )
    with pytest.raises(InventoryPayloadUnavailableError, match="integrity"):
        submit_inventory_domain_product(
            publisher,
            InventoryProductSubmission(
                product=product,
                pointer_conditions=GenerationPointerConditions.initial(),
                owner_id="owner",
                fence=1,
            ),
        )
    assert publisher.read_pointer().pointer is None


def test_remote_product_table_root_can_select_configured_schema():
    from fabric.product_publisher import (
        ProductPublicationSafetyError,
        _remote_roots,
    )

    documents = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files"
    tables = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Tables"
    schema_tables = f"{tables}/dbo"

    assert _remote_roots(documents, schema_tables) == (documents, schema_tables)
    with pytest.raises(ProductPublicationSafetyError):
        _remote_roots(documents, f"{schema_tables}/unexpected")


def test_ambiguous_pointer_write_is_reported_and_same_transition_can_retry(
    combined_generation, tmp_path, monkeypatch
):
    from fabric.product_publisher import (
        FabricProductPublisher,
        ProductPublicationSafetyError,
    )
    from intelligence.inventory.fabric_publication import (
        build_inventory_domain_product,
        inventory_product_table_contracts,
    )
    from storage.datasets import GenerationPointerConditions

    store, source = combined_generation
    datasets, _ = _load_combined_inventory_generation(
        store, source_run_id=source["runId"]
    )
    product = build_inventory_domain_product(
        datasets=datasets,
        source_generation=source["runId"],
        product_generation_id="product-ambiguous",
    )
    publisher = FabricProductPublisher(
        DatasetStore(tmp_path / "products"),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    conditions = GenerationPointerConditions.initial()
    promote = publisher._pointer.conditional_promote

    def commit_then_lose_response(**kwargs):
        promote(**kwargs)
        raise OSError("simulated lost response")

    monkeypatch.setattr(publisher._pointer, "conditional_promote", commit_then_lose_response)
    with pytest.raises(ProductPublicationSafetyError, match="outcome is uncertain"):
        publisher.publish(
            product,
            pointer_conditions=conditions,
            owner_id="writer-1",
            fence=1,
        )

    restarted_publisher = FabricProductPublisher(
        DatasetStore(tmp_path / "products"),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    published = restarted_publisher.retry_unqualified_promotion()
    assert published.pointer.active_generation == "product-ambiguous"
    assert (
        restarted_publisher.read_pointer().pointer.active_generation
        == "product-ambiguous"
    )


def test_product_publication_rejects_stale_writer(combined_generation, tmp_path, monkeypatch):
    import intelligence.inventory.fabric_publication as publication

    builder = getattr(publication, "build_inventory_domain_product", None)
    if builder is None or importlib.util.find_spec("fabric.product_publisher") is None:
        pytest.fail(RED)
    product_publication = importlib.import_module("fabric.product_publisher")
    publisher_type = getattr(product_publication, "FabricProductPublisher", None)
    safety_error = getattr(product_publication, "ProductPublicationSafetyError", None)
    if publisher_type is None or safety_error is None:
        pytest.fail(RED)

    _block_unrelated_projectors(monkeypatch)
    source_store, source = combined_generation
    datasets, _ = _load_combined_inventory_generation(
        source_store, source_run_id=source["runId"]
    )
    first = builder(
        datasets=datasets,
        source_generation=source["runId"],
        product_generation_id="product-1",
    )
    second = builder(
        datasets=datasets,
        source_generation=source["runId"],
        product_generation_id="product-2",
    )
    stale = builder(
        datasets=datasets,
        source_generation=source["runId"],
        product_generation_id="product-3",
    )
    product_root = tmp_path / "products"
    store = DatasetStore(product_root)
    ontology = store.authoritative_publisher(
        publisher_identity="ontology-publisher",
        approved_publisher_identity="ontology-publisher",
    )
    original_ontology_pointer = ontology.read_pointer()
    publisher = publisher_type(
        store,
        product_name="inventory",
        table_contracts=publication.inventory_product_table_contracts(),
    )
    initial = GenerationPointerConditions.initial()
    publisher.publish(first, pointer_conditions=initial, owner_id="writer-1", fence=1)
    predecessor = GenerationPointerConditions.from_snapshot(publisher.read_pointer())
    publisher.publish(second, pointer_conditions=predecessor, owner_id="writer-1", fence=2)
    with pytest.raises(safety_error):
        publisher.publish(stale, pointer_conditions=predecessor, owner_id="writer-2", fence=3)

    assert publisher.read_pointer().pointer.active_generation == "product-2"
    for index, fault in enumerate(("missing", "extra", "duplicate", "count", "content", "schema", "quality")):
        candidate = builder(
            datasets=datasets,
            source_generation=source["runId"],
            product_generation_id=f"invalid-product-{index}",
        )
        tables = list(candidate.manifest.tables)
        if fault == "missing":
            tables.pop()
        elif fault == "extra":
            tables.append(replace(tables[0], logical_name="inventory/undeclared"))
        elif fault == "duplicate":
            tables.append(tables[0])
        elif fault == "count":
            tables[0] = replace(tables[0], row_count=tables[0].row_count + 1)
        elif fault == "content":
            tables[0] = replace(tables[0], content_hash="0" * 64)
        elif fault == "schema":
            tables[0] = replace(tables[0], schema_hash="0" * 64)
        else:
            tables[0] = replace(tables[0], quality=replace(tables[0].quality, passed=False))
        invalid = replace(candidate, manifest=replace(candidate.manifest, tables=tuple(tables)))
        with pytest.raises(safety_error):
            publisher.publish(
                invalid,
                pointer_conditions=GenerationPointerConditions.from_snapshot(
                    publisher.read_pointer()
                ),
                owner_id="writer-3",
                fence=index + 10,
            )
        assert publisher.read_pointer().pointer.active_generation == "product-2"

    retained_files = {
        path: path.read_bytes()
        for path in product_root.rglob("*")
        if path.is_file() and path.suffix in {".json", ".jsonl"} and path.name != "current.json"
    }
    publisher.rollback(
        target_generation="product-1",
        pointer_conditions=GenerationPointerConditions.from_snapshot(publisher.read_pointer()),
        owner_id="writer-2",
        fence=20,
    )
    restored = publisher.read_pointer().pointer
    assert restored.active_generation == "product-1"
    assert restored.fence == 20
    assert ontology.read_pointer() == original_ontology_pointer
    assert all(path.read_bytes() == contents for path, contents in retained_files.items())
    new_audits = [
        path
        for path in product_root.rglob("*.json")
        if path not in retained_files and "audit" in str(path).casefold()
    ]
    assert any(
        any("rollback" in str(item).casefold() for item in values)
        and "product-1" in values
        and 20 in values
        for values in (
            _nested_values(json.loads(path.read_text(encoding="utf-8")))
            for path in new_audits
        )
    )
    retained_source, retained_manifest = _load_combined_inventory_generation(
        source_store,
        source_run_id=source["runId"],
        expected_manifest_hash=source["integrityHash"],
    )
    assert retained_source == datasets
    assert retained_manifest == source


def _baseline_report(**overrides):
    arm = PublicationBenchmarkArm(
        name="legacy_full_sync",
        table_count=5,
        warmup_ms=(1.0, 1.0, 1.0, 1.0, 1.0),
        measurement_ms=tuple(float(sample) for sample in range(1, 21)),
    )
    fields = {
        "arm": arm,
        "source_generation": "combined-run-2026-01",
        "source_manifest_hash": "sha256:" + "a" * 64,
        "inventory_generation": "inventory-run-2026-01",
        "inventory_manifest_hash": "sha256:" + "9" * 64,
        "captured_at": "2026-11-15T12:00:00Z",
        "deployed_evidence": True,
        "deployment_fingerprint": "sha256:" + "b" * 64,
        "capacity_fingerprint": "sha256:" + "c" * 64,
        "config_digest": "sha256:" + "d" * 64,
        "image_digest": "sha256:" + "e" * 64,
        "implementation_commit": "f" * 40,
        "build_provenance": None,
    }
    fields.update(overrides)
    return PublicationBenchmarkReport(**fields)


def _inventory_result():
    tables = {name: contract.table_name for name, contract in INVENTORY_FABRIC_CONTRACTS.items()}
    return {
        "runId": "inventory-run-2026-01",
        "status": "completed",
        "fabricTables": tables,
        "fabricTableWrites": {
            name: {"rowsProcessed": 0, "skipped": False, "version": 0}
            for name in tables.values()
        },
    }


def _legacy_measurement(table_count=6, *, progress=True):
    result = SimpleNamespace(
        status="completed", failed_records=0,
        source_run_id="combined-run-2026-01", tables=("bronze_resources",),
    )
    event = SimpleNamespace(
        table_name="bronze_resources", resumed_tables=0,
        skipped_tables=0, checkpoint_state="persisted",
        completed_tables=1, total_tables=1, remaining_tables=0, checkpoint_id="checkpoint",
    )
    return LegacyPublicationMeasurement(
        table_count=table_count,
        inventory_generation="inventory-run-2026-01",
        inventory_result=_inventory_result(),
        sync_result=result,
        sync_progress=(event,) if progress else (),
    )


def test_offline_legacy_samples_cannot_be_sealed_as_a_deployed_baseline(tmp_path):
    source_generations = []
    clock_values = iter(index / 1000 for index in range(50))

    report = run_legacy_publication_baseline(
        lambda generation, manifest, inventory, inventory_manifest: (
            source_generations.append((generation, manifest, inventory, inventory_manifest))
            or _legacy_measurement()
        ),
        source_generation="combined-run-2026-01",
        source_manifest_hash="sha256:" + "a" * 64,
        inventory_generation="inventory-run-2026-01",
        inventory_manifest_hash="sha256:" + "9" * 64,
        assert_lock_held=lambda: None,
        deployment_fingerprint="sha256:" + "b" * 64,
        capacity_fingerprint="sha256:" + "c" * 64,
        config_digest="sha256:" + "d" * 64,
        image_digest="sha256:" + "e" * 64,
        implementation_commit="f" * 40,
        captured_at="2026-11-15T12:00:00Z",
        clock=lambda: next(clock_values),
    )
    output = tmp_path / "baseline.json"
    with pytest.raises(RuntimeError, match="unattested"):
        write_publication_benchmark_report(output, report, assert_lock_held=lambda: None)

    assert len(source_generations) == 25
    assert set(source_generations) == {
        (
            "combined-run-2026-01",
            "sha256:" + "a" * 64,
            "inventory-run-2026-01",
            "sha256:" + "9" * 64,
        )
    }
    assert report.inventory_generation == "inventory-run-2026-01"
    assert report.inventory_manifest_hash == "sha256:" + "9" * 64
    assert report.deployed_evidence is False
    assert report.arm.name == "legacy_full_sync"
    assert report.arm.table_count == 6
    assert len(report.arm.warmup_ms) == 5
    assert len(report.arm.measurement_ms) == 20
    assert not output.exists()


def test_offline_samples_accept_build_identity_without_claiming_deployed_evidence():
    image_digest = "sha256:" + "e" * 64
    provenance = PublicationBuildProvenance(
        registry="aiopsdevacr7h0ih3",
        run_id="cr4e",
        run_type="QuickRun",
        image_digest=image_digest,
        source_revision=None,
    )
    published_generations = []
    clock_values = iter(index / 1000 for index in range(50))
    report = run_legacy_publication_baseline(
        lambda generation, manifest, inventory, inventory_manifest: (
            published_generations.append((generation, manifest, inventory, inventory_manifest))
            or _legacy_measurement()
        ),
        source_generation="combined-run-2026-01",
        source_manifest_hash="sha256:" + "a" * 64,
        inventory_generation="inventory-run-2026-01",
        inventory_manifest_hash="sha256:" + "9" * 64,
        assert_lock_held=lambda: None,
        deployment_fingerprint="sha256:" + "b" * 64,
        capacity_fingerprint="sha256:" + "c" * 64,
        config_digest="sha256:" + "d" * 64,
        image_digest=image_digest,
        implementation_commit=None,
        build_provenance=provenance,
        captured_at="2026-11-15T12:00:00Z",
        clock=lambda: next(clock_values),
    )
    assert len(published_generations) == 25
    assert set(published_generations) == {
        (
            "combined-run-2026-01",
            "sha256:" + "a" * 64,
            "inventory-run-2026-01",
            "sha256:" + "9" * 64,
        )
    }
    assert report.deployed_evidence is False
    assert report.implementation_commit is None
    assert report.build_provenance == provenance


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"implementation_commit": None, "build_provenance": None},
            "exactly one",
        ),
        (
            {
                "implementation_commit": "f" * 40,
                "build_provenance": PublicationBuildProvenance(
                    registry="aiopsdevacr7h0ih3",
                    run_id="cr4e",
                    run_type="QuickRun",
                    image_digest="sha256:" + "a" * 64,
                ),
            },
            "exactly one",
        ),
        (
            {
                "implementation_commit": None,
                "build_provenance": PublicationBuildProvenance(
                    registry="aiopsdevacr7h0ih3",
                    run_id="cr4e",
                    run_type="QuickRun",
                    image_digest="sha256:" + "a" * 64,
                ),
            },
            "does not match report",
        ),
    ],
)
def test_baseline_requires_one_build_identity_bound_to_image(overrides, message):
    with pytest.raises(ValueError, match=message):
        _baseline_report(**overrides)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("deployment_fingerprint", ""),
        ("deployment_fingerprint", "/subscriptions/raw-subscription"),
        ("capacity_fingerprint", ""),
        ("capacity_fingerprint", "https://capacity.example"),
        ("config_digest", ""),
        ("config_digest", "client_secret=raw-secret"),
        ("source_manifest_hash", "not-a-hash"),
        ("inventory_generation", "../unsafe"),
        ("inventory_manifest_hash", "not-a-hash"),
        ("image_digest", ""),
        ("image_digest", "mutable:latest"),
        ("implementation_commit", ""),
        ("implementation_commit", "short"),
        ("captured_at", "2026-11-15T12:00:00"),
    ],
)
def test_baseline_rejects_missing_or_unsanitized_identity(field, value):
    with pytest.raises(ValueError):
        _baseline_report(**{field: value})


def test_baseline_rejects_non_boolean_deployed_evidence():
    with pytest.raises(TypeError, match="deployed_evidence"):
        _baseline_report(deployed_evidence="true")


def test_baseline_rejects_later_arm_and_wrong_sample_counts():
    with pytest.raises(ValueError, match="only the legacy_full_sync"):
        PublicationBenchmarkArm(
            name="inventory_product",
            table_count=5,
            warmup_ms=(1.0,) * 5,
            measurement_ms=(1.0,) * 20,
        )
    with pytest.raises(ValueError, match="exactly 5 warmups"):
        PublicationBenchmarkArm(
            name="legacy_full_sync",
            table_count=5,
            warmup_ms=(1.0,) * 4,
            measurement_ms=(1.0,) * 20,
        )
    with pytest.raises(ValueError, match="exactly 20 measurements"):
        PublicationBenchmarkArm(
            name="legacy_full_sync",
            table_count=5,
            warmup_ms=(1.0,) * 5,
            measurement_ms=(1.0,) * 19,
        )


def test_baseline_writer_rejects_an_unverified_deployment_claim(tmp_path):
    output = tmp_path / "baseline.json"
    with pytest.raises(RuntimeError, match="unattested"):
        write_publication_benchmark_report(
            output, _baseline_report(), assert_lock_held=lambda: None
        )
    assert not output.exists()


def test_baseline_report_serialization_is_create_only(tmp_path):
    output = tmp_path / "baseline.json"
    report = _baseline_report()
    _write_publication_benchmark_report(output, report, assert_lock_held=lambda: None)
    original = output.read_bytes()

    with pytest.raises(FileExistsError):
        _write_publication_benchmark_report(
            output,
            _baseline_report(source_generation="another-generation"),
            assert_lock_held=lambda: None,
        )
    assert output.read_bytes() == original


@pytest.mark.parametrize("lost_at", [1, 2])
def test_baseline_report_does_not_seal_after_lease_loss(tmp_path, lost_at):
    output = tmp_path / "baseline.json"
    calls = 0

    def assert_lock_held():
        nonlocal calls
        calls += 1
        if calls == lost_at:
            raise RuntimeError("lease lost")

    with pytest.raises(RuntimeError, match="lease lost"):
        _write_publication_benchmark_report(
            output, _baseline_report(), assert_lock_held=assert_lock_held
        )
    assert calls == lost_at
    assert not output.exists()
    assert list(tmp_path.iterdir()) == []


def test_baseline_runner_rejects_table_count_drift():
    count = 0

    def publish(_generation, _manifest, _inventory, _inventory_manifest):
        nonlocal count
        count += 1
        observation = _legacy_measurement()
        if count < 10:
            return observation
        result = SimpleNamespace(
            status="completed", failed_records=0,
            source_run_id="combined-run-2026-01",
            tables=("bronze_resources", "silver_resources"),
        )
        return replace(
            observation,
            table_count=7,
            sync_result=result,
            sync_progress=(
                SimpleNamespace(
                    **{**vars(observation.sync_progress[0]), "total_tables": 2, "remaining_tables": 1}
                ),
                SimpleNamespace(
                    table_name="silver_resources", resumed_tables=0,
                    skipped_tables=0, checkpoint_state="persisted",
                    completed_tables=2, total_tables=2, remaining_tables=0,
                    checkpoint_id="checkpoint",
                ),
            ),
        )

    with pytest.raises(ValueError, match="table count changed"):
        run_legacy_publication_baseline(
            publish,
            source_generation="combined-run-2026-01",
            source_manifest_hash="sha256:" + "a" * 64,
            inventory_generation="inventory-run-2026-01",
            inventory_manifest_hash="sha256:" + "9" * 64,
            assert_lock_held=lambda: None,
            deployment_fingerprint="sha256:" + "b" * 64,
            capacity_fingerprint="sha256:" + "c" * 64,
            config_digest="sha256:" + "d" * 64,
            image_digest="sha256:" + "e" * 64,
            implementation_commit="f" * 40,
            clock=lambda: 1.0,
        )


def test_baseline_runner_rejects_same_count_table_set_drift():
    calls = 0

    def publish(_generation, _manifest, _inventory, _inventory_manifest):
        nonlocal calls
        calls += 1
        observation = _legacy_measurement()
        if calls < 3:
            return observation
        result = SimpleNamespace(
            status="completed", failed_records=0,
            source_run_id="combined-run-2026-01", tables=("bronze_other",),
        )
        event = SimpleNamespace(
            table_name="bronze_other", resumed_tables=0,
            skipped_tables=0, checkpoint_state="persisted",
            completed_tables=1, total_tables=1, remaining_tables=0, checkpoint_id="checkpoint",
        )
        return LegacyPublicationMeasurement(
            table_count=observation.table_count,
            inventory_generation=observation.inventory_generation,
            inventory_result=observation.inventory_result,
            sync_result=result,
            sync_progress=(event,),
        )

    with pytest.raises(ValueError, match="table set changed"):
        run_legacy_publication_baseline(
            publish,
            source_generation="combined-run-2026-01",
            source_manifest_hash="sha256:" + "a" * 64,
            inventory_generation="inventory-run-2026-01",
            inventory_manifest_hash="sha256:" + "9" * 64,
            assert_lock_held=lambda: None,
            deployment_fingerprint="sha256:" + "b" * 64,
            capacity_fingerprint="sha256:" + "c" * 64,
            config_digest="sha256:" + "d" * 64,
            image_digest="sha256:" + "e" * 64,
            implementation_commit="f" * 40,
            clock=lambda: 1.0,
        )
    assert calls == 3


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("image_digest", "latest", "immutable sha256"),
        ("inventory_generation", "../unsafe", "inventory_generation"),
        ("inventory_manifest_hash", "bad-hash", "inventory_manifest_hash"),
    ],
)
def test_baseline_runner_validates_identity_before_publishing(field, value, message):
    published = False

    def publish(_generation, _manifest, _inventory, _inventory_manifest):
        nonlocal published
        published = True
        return _legacy_measurement()

    arguments = {
        "source_generation": "combined-run-2026-01",
        "source_manifest_hash": "sha256:" + "a" * 64,
        "inventory_generation": "inventory-run-2026-01",
        "inventory_manifest_hash": "sha256:" + "9" * 64,
        "deployment_fingerprint": "sha256:" + "b" * 64,
        "capacity_fingerprint": "sha256:" + "c" * 64,
        "config_digest": "sha256:" + "d" * 64,
        "image_digest": "sha256:" + "e" * 64,
        "implementation_commit": "f" * 40,
    }
    arguments[field] = value
    with pytest.raises(ValueError, match=message):
        run_legacy_publication_baseline(publish, assert_lock_held=lambda: None, **arguments)
    assert not published


@pytest.mark.parametrize("cached_index", [0, 5, 24])
def test_baseline_runner_rejects_cached_sync_before_accepting_a_sample(cached_index):
    calls = []

    def publish(generation, _manifest, _inventory, _inventory_manifest):
        calls.append(generation)
        return _legacy_measurement(progress=len(calls) <= cached_index)

    with pytest.raises(ValueError, match="no fresh"):
        run_legacy_publication_baseline(
            publish,
            source_generation="combined-run-2026-01",
            source_manifest_hash="sha256:" + "a" * 64,
            inventory_generation="inventory-run-2026-01",
            inventory_manifest_hash="sha256:" + "9" * 64,
            assert_lock_held=lambda: None,
            deployment_fingerprint="sha256:" + "b" * 64,
            capacity_fingerprint="sha256:" + "c" * 64,
            config_digest="sha256:" + "d" * 64,
            image_digest="sha256:" + "e" * 64,
            implementation_commit="f" * 40,
        )
    assert calls == ["combined-run-2026-01"] * (cached_index + 1)


def test_baseline_runner_rejects_wrong_inventory_generation():
    observation = _legacy_measurement()
    wrong_source = LegacyPublicationMeasurement(
        table_count=observation.table_count,
        inventory_generation="other-inventory-generation",
        inventory_result=observation.inventory_result,
        sync_result=observation.sync_result,
        sync_progress=observation.sync_progress,
    )
    with pytest.raises(ValueError, match="inventory generation"):
        run_legacy_publication_baseline(
            lambda _generation, _manifest, _inventory, _inventory_manifest: wrong_source,
            source_generation="combined-run-2026-01",
            source_manifest_hash="sha256:" + "a" * 64,
            inventory_generation="inventory-run-2026-01",
            inventory_manifest_hash="sha256:" + "9" * 64,
            assert_lock_held=lambda: None,
            deployment_fingerprint="sha256:" + "b" * 64,
            capacity_fingerprint="sha256:" + "c" * 64,
            config_digest="sha256:" + "d" * 64,
            image_digest="sha256:" + "e" * 64,
            implementation_commit="f" * 40,
        )


@pytest.mark.parametrize(
    "failure",
    [
        "failed", "wrong_generation", "missing_table", "bad_write",
        "missing_version", "retained_rows", "invalid_retained",
    ],
)
def test_baseline_runner_rejects_incomplete_inventory_publication(failure):
    observation = _legacy_measurement()
    result = deepcopy(observation.inventory_result)
    if failure == "failed":
        result["status"] = "failed"
    elif failure == "wrong_generation":
        result["runId"] = "wrong-run"
    elif failure == "missing_table":
        result["fabricTableWrites"].pop(next(iter(result["fabricTableWrites"])))
    elif failure == "bad_write":
        result["fabricTableWrites"][next(iter(result["fabricTableWrites"]))]["skipped"] = "yes"
    elif failure == "missing_version":
        result["fabricTableWrites"][next(iter(result["fabricTableWrites"]))].pop("version")
    elif failure == "retained_rows":
        write = result["fabricTableWrites"]["inventory_software_observations"]
        write.update(skipped=True, retained=True)
    else:
        result["fabricTableWrites"]["inventory_software_observations"]["retained"] = "false"

    with pytest.raises(ValueError, match="inventory publication"):
        run_legacy_publication_baseline(
            lambda _generation, _manifest, _inventory, _inventory_manifest: replace(
                observation, inventory_result=result
            ),
            source_generation="combined-run-2026-01",
            source_manifest_hash="sha256:" + "a" * 64,
            inventory_generation="inventory-run-2026-01",
            inventory_manifest_hash="sha256:" + "9" * 64,
            assert_lock_held=lambda: None,
            deployment_fingerprint="sha256:" + "b" * 64,
            capacity_fingerprint="sha256:" + "c" * 64,
            config_digest="sha256:" + "d" * 64,
            image_digest="sha256:" + "e" * 64,
            implementation_commit="f" * 40,
        )


def test_baseline_runner_accepts_unchanged_inventory_table():
    observation = _legacy_measurement()
    result = deepcopy(observation.inventory_result)
    result["fabricTableWrites"]["inventory_software_observations"]["skipped"] = True
    result["fabricTableWrites"]["inventory_software_observations"]["retained"] = False
    report = run_legacy_publication_baseline(
        lambda _generation, _manifest, _inventory, _inventory_manifest: replace(
            observation, inventory_result=result
        ),
        source_generation="combined-run-2026-01",
        source_manifest_hash="sha256:" + "a" * 64,
        inventory_generation="inventory-run-2026-01",
        inventory_manifest_hash="sha256:" + "9" * 64,
        assert_lock_held=lambda: None,
        deployment_fingerprint="sha256:" + "b" * 64,
        capacity_fingerprint="sha256:" + "c" * 64,
        config_digest="sha256:" + "d" * 64,
        image_digest="sha256:" + "e" * 64,
        implementation_commit="f" * 40,
    )
    assert report.arm.table_count == 6


@pytest.mark.parametrize(("lost_at", "published"), [(1, 0), (2, 1), (3, 1), (50, 25)])
def test_baseline_runner_checks_lease_around_every_sample(lost_at, published):
    guards = 0
    calls = 0

    def assert_lock_held():
        nonlocal guards
        guards += 1
        if guards == lost_at:
            raise RuntimeError("lease lost")

    def publish(_generation, _manifest, _inventory, _inventory_manifest):
        nonlocal calls
        calls += 1
        return _legacy_measurement()

    with pytest.raises(RuntimeError, match="lease lost"):
        run_legacy_publication_baseline(
            publish,
            source_generation="combined-run-2026-01",
            source_manifest_hash="sha256:" + "a" * 64,
            inventory_generation="inventory-run-2026-01",
            inventory_manifest_hash="sha256:" + "9" * 64,
            assert_lock_held=assert_lock_held,
            deployment_fingerprint="sha256:" + "b" * 64,
            capacity_fingerprint="sha256:" + "c" * 64,
            config_digest="sha256:" + "d" * 64,
            image_digest="sha256:" + "e" * 64,
            implementation_commit="f" * 40,
        )
    assert calls == published
    assert guards == lost_at


@pytest.fixture
def legacy_activation_generation(combined_generation, tmp_path):
    source_store, source_manifest = combined_generation
    _, datasets = source_store.read_verified_generation(
        source_manifest["runId"], required_datasets=INVENTORY_DATASETS
    )
    datasets["entities/virtual_machines"] = [{"id": "vm-1"}]
    store = DatasetStore(tmp_path / "legacy-activation")
    manifest = store.publish(
        datasets,
        {},
        {
            "runId": "activation-1",
            "status": "completed",
            "queryVersion": "combined-subscription-connections-v1",
            "sourceConnectionIds": ["connection-a"],
            "sourceRunIds": ["discovery-1"],
        },
        ontology={},
    )
    return store, manifest


def test_baseline_source_preflight_pins_both_families_and_scope(legacy_activation_generation):
    store, manifest = legacy_activation_generation
    calls = []
    verify_frozen_legacy_source(
        store,
        source_generation=manifest["runId"],
        source_manifest_hash="sha256:" + manifest["integrityHash"],
        expected_connection_ids=["connection-a"],
        assert_lock_held=lambda: calls.append("held"),
    )
    assert len(calls) == 3


@pytest.mark.parametrize("mismatch", ["manifest", "scope", "discovery", "inventory"])
def test_baseline_source_preflight_rejects_mismatches(legacy_activation_generation, mismatch):
    store, manifest = legacy_activation_generation
    fingerprint = "sha256:" + manifest["integrityHash"]
    connection_ids = ["connection-a"]
    if mismatch == "manifest":
        fingerprint = "sha256:" + "0" * 64
    elif mismatch == "scope":
        connection_ids = ["another-connection"]
    elif mismatch in {"discovery", "inventory"}:
        dataset = (
            "entities/virtual_machines.jsonl"
            if mismatch == "discovery"
            else "inventory/resource_observations.jsonl"
        )
        generation = Path(store.generation_path(manifest["runId"]))
        (generation / dataset).write_text('{"tampered": true}\n')
    with pytest.raises((ValueError, RuntimeError)):
        verify_frozen_legacy_source(
            store,
            source_generation=manifest["runId"],
            source_manifest_hash=fingerprint,
            expected_connection_ids=connection_ids,
            assert_lock_held=lambda: None,
        )


def test_baseline_source_preflight_stops_if_lease_is_lost(legacy_activation_generation):
    store, manifest = legacy_activation_generation
    calls = 0

    def assert_lock_held():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("lease lost")

    with pytest.raises(RuntimeError, match="lease lost"):
        verify_frozen_legacy_source(
            store,
            source_generation=manifest["runId"],
            source_manifest_hash="sha256:" + manifest["integrityHash"],
            expected_connection_ids=["connection-a"],
            assert_lock_held=assert_lock_held,
        )
    assert calls == 2


def test_baseline_preflight_binds_narrow_and_broad_inventory(combined_generation):
    store, narrow = combined_generation
    inventory, _ = _load_combined_inventory_generation(
        store, source_run_id=narrow["runId"]
    )
    broad = store.publish(
        {**inventory, "entities/virtual_machines": [{"id": "vm-1"}]},
        {},
        {
            "runId": "broad-1",
            "status": "completed",
            "queryVersion": "combined-subscription-connections-v1",
            "sourceConnectionIds": ["connection-a"],
            "sourceRunIds": ["discovery-1"],
        },
        ontology={},
    )
    arguments = {
        "source_generation": broad["runId"],
        "source_manifest_hash": "sha256:" + broad["integrityHash"],
        "inventory_generation": narrow["runId"],
        "inventory_manifest_hash": "sha256:" + narrow["integrityHash"],
        "expected_connection_ids": ["connection-a"],
        "assert_lock_held": lambda: None,
    }
    verify_paired_legacy_sources(store, **arguments)
    with pytest.raises(RuntimeError, match="expected manifest"):
        verify_paired_legacy_sources(
            store, **{**arguments, "inventory_manifest_hash": "sha256:" + "0" * 64}
        )

    inventory["inventory/resource_observations"] = []
    different = store.publish(
        inventory,
        {},
        {
            "runId": "narrow-different",
            "status": "completed",
            "sourceConnectionIds": ["connection-a"],
        },
        ontology={},
    )
    with pytest.raises(ValueError, match="inventory rows differ"):
        verify_paired_legacy_sources(
            store,
            **{
                **arguments,
                "inventory_generation": different["runId"],
                "inventory_manifest_hash": "sha256:" + different["integrityHash"],
            },
        )


@pytest.mark.parametrize(
    "failure",
    [
        None, "missing_provenance", "missing_source", "manifest_hash", "wrong_run",
        "wrong_scope", "missing_proof", "second_missing_proof", "partial_query", "missing_dataset",
        "tampered_dataset", "stale", "lease_lost",
    ],
)
def test_baseline_discovery_coverage_requires_pinned_complete_sources(
    tmp_path, combined_generation, failure
):
    from onboarding.inventory_coverage import InventoryCoverageError
    from ontology_discovery.source_binding import INVENTORY_GRAPH_DATASETS
    from tests.ontology_inventory_fixtures import empty_inventory_proof

    now = datetime(2026, 11, 15, 16, tzinfo=UTC)
    snapshots = []
    sources = {}
    for suffix in ("a", "b"):
        connection, subscription, run = f"connection-{suffix}", f"sub-{suffix}", f"discovery-{suffix}"
        metadata, datasets = empty_inventory_proof(
            connection_id=connection, tenant_id="tenant-a", subscription_id=subscription,
            generation_id=run, now=now,
        )
        if (suffix == "a" and failure == "missing_proof") or (
            suffix == "b" and failure == "second_missing_proof"
        ):
            metadata.pop("ontologyInventory")
        if suffix == "a" and failure == "partial_query":
            metadata["ontologyInventory"]["queries"][0]["status"] = "failed"
        datasets = {**{name: [] for name in INVENTORY_GRAPH_DATASETS}, **datasets}
        if suffix == "a" and failure == "missing_dataset":
            datasets.pop("relationships/relationships")
        source_store = DatasetStore(tmp_path / f"discovery-{suffix}")
        source_manifest = source_store.publish(
            datasets, {}, {**metadata, "status": "completed"}, ontology={}
        )
        snapshots.append({
            "connectionId": connection,
            "runId": "unexpected" if suffix == "a" and failure == "wrong_run" else run,
            "manifestIntegrityHash": (
                "0" * 64 if suffix == "a" and failure == "manifest_hash"
                else source_manifest["integrityHash"]
            ),
            "startedAt": source_manifest.get("startedAt"),
            "completedAt": source_manifest.get("completedAt"),
            "subscriptions": source_manifest.get("subscriptions"),
            "queryVersion": source_manifest.get("queryVersion"),
            "representation": "normalized_snapshot",
        })
        sources[connection] = _benchmark_module.LegacyDiscoverySource(
            store=source_store,
            tenant_id="tenant-a",
            subscription_id="wrong" if suffix == "a" and failure == "wrong_scope" else subscription,
        )
        if suffix == "a" and failure == "tampered_dataset":
            generation = Path(source_store.generation_path(run))
            (generation / "relationships/relationships.jsonl").write_text('{"tampered": true}\n')
    if failure == "missing_source":
        sources.pop("connection-b")
    inventory_store, inventory_manifest = combined_generation
    _, inventory = inventory_store.read_verified_generation(
        inventory_manifest["runId"], required_datasets=INVENTORY_DATASETS
    )
    broad_metadata = {
        "runId": "broad-coverage-1",
        "status": "completed",
        "queryVersion": "combined-subscription-connections-v1",
        "sourceConnectionIds": ["connection-a", "connection-b"],
        "sourceRunIds": ["discovery-a", "discovery-b"],
    }
    if failure != "missing_provenance":
        broad_metadata["sourceProvenance"] = {
            "contract": "combined-source-provenance/v1",
            "sources": snapshots,
        }
    broad_store = DatasetStore(tmp_path / "broad-coverage")
    if failure == "wrong_run":
        with pytest.raises(ValueError, match="source provenance identities mismatch"):
            broad_store.publish(
                {**inventory, "entities/virtual_machines": [{"id": "vm-1"}]},
                {}, broad_metadata, ontology={},
            )
        return
    broad = broad_store.publish(
        {**inventory, "entities/virtual_machines": [{"id": "vm-1"}]},
        {}, broad_metadata, ontology={},
    )
    guard_calls = 0

    def guard():
        nonlocal guard_calls
        guard_calls += 1
        if failure == "lease_lost" and guard_calls == 3:
            raise RuntimeError("lease lost")

    def verify():
        return _benchmark_module.verify_legacy_discovery_coverage(
            broad_store,
            source_generation=broad["runId"],
            source_manifest_hash="sha256:" + broad["integrityHash"],
            sources=sources,
            observed_at=now,
            now=now + (timedelta(days=2) if failure == "stale" else timedelta()),
            assert_lock_held=guard,
        )

    if failure is None:
        verify()
    else:
        errors = {
            "missing_provenance": (ValueError, "source provenance is missing or invalid"),
            "missing_source": (ValueError, "do not match the combined connection scope"),
            "manifest_hash": (ValueError, "does not match combined provenance"),
            "wrong_scope": (InventoryCoverageError, "inventory_coverage_scope_or_generation_conflict"),
            "missing_proof": (InventoryCoverageError, "inventory_coverage_proof_missing_or_legacy"),
            "second_missing_proof": (
                InventoryCoverageError, "inventory_coverage_proof_missing_or_legacy"
            ),
            "partial_query": (InventoryCoverageError, "inventory_query_unavailable:"),
            "missing_dataset": (ValueError, "required declarations are missing"),
            "tampered_dataset": (ValueError, "row count mismatch"),
            "stale": (InventoryCoverageError, "inventory_query_stale_or_invalid:"),
            "lease_lost": (RuntimeError, "lease lost"),
        }
        error, message = errors[failure]
        with pytest.raises(error, match=message):
            verify()


@pytest.mark.parametrize(
    "failure",
    [None, "not_isolated", "nested_replay", "wrong_hash", "wrong_sources", "different_rows",
     "missing_dataset", "tampered", "lease_lost"],
)
def test_baseline_discovery_replay_matches_all_verified_datasets(
    tmp_path, combined_generation, failure
):
    source, narrow = combined_generation
    _, datasets = source.read_verified_generation(
        narrow["runId"], required_datasets=INVENTORY_DATASETS
    )
    datasets["entities/virtual_machines"] = [{"id": "vm-1"}]
    provenance = {
        "contract": "combined-source-provenance/v1",
        "sources": [{
            "connectionId": "connection-a", "runId": "discovery-1",
            "manifestIntegrityHash": "1" * 64, "startedAt": None, "completedAt": None,
            "subscriptions": ["sub-a"], "queryVersion": None,
            "representation": "normalized_snapshot",
        }],
    }

    def publish(store, run_id, rows, proof):
        return store.publish(
            rows, {},
            {
                "runId": run_id,
                "status": "completed",
                "queryVersion": "combined-subscription-connections-v1",
                "sourceConnectionIds": ["connection-a"],
                "sourceRunIds": ["discovery-1"],
                "sourceProvenance": proof,
            },
            ontology={},
        )

    original_store = DatasetStore(tmp_path / "original")
    original = publish(original_store, "original-1", datasets, provenance)
    if failure == "not_isolated":
        replay_store, replay = original_store, original
    else:
        replay_store = DatasetStore(
            tmp_path / "original" / "nested" if failure == "nested_replay"
            else tmp_path / "replay"
        )
        replay_datasets = deepcopy(datasets)
        if failure == "different_rows":
            replay_datasets["entities/virtual_machines"][0]["id"] = "vm-2"
        elif failure == "missing_dataset":
            replay_datasets.pop("inventory/source_status")
        replay_provenance = deepcopy(provenance)
        if failure == "wrong_sources":
            replay_provenance["sources"][0]["manifestIntegrityHash"] = "2" * 64
        replay = publish(replay_store, "replay-1", replay_datasets, replay_provenance)
        if failure == "tampered":
            generation = Path(replay_store.generation_path(replay["runId"]))
            (generation / "entities/virtual_machines.jsonl").write_text('{"id": "tampered"}\n')
    guard_calls = 0

    def guard():
        nonlocal guard_calls
        guard_calls += 1
        if failure == "lease_lost" and guard_calls == 2:
            raise RuntimeError("lease lost")

    def verify():
        _benchmark_module.verify_legacy_discovery_replay(
            original_store,
            source_generation=original["runId"],
            source_manifest_hash="sha256:" + original["integrityHash"],
            replay_store=replay_store,
            replay_generation=replay["runId"],
            replay_manifest_hash=(
                "sha256:" + "0" * 64
                if failure == "wrong_hash" else "sha256:" + replay["integrityHash"]
            ),
            assert_lock_held=guard,
        )

    if failure is None:
        verify()
    else:
        errors = {
            "not_isolated": (ValueError, "must be isolated"),
            "nested_replay": (ValueError, "must be isolated"),
            "wrong_hash": (ValueError, "replay generation or manifest hash"),
            "wrong_sources": (ValueError, "source provenance differs"),
            "different_rows": (ValueError, "dataset contents differ"),
            "missing_dataset": (ValueError, "dataset contents differ"),
            "tampered": (ValueError, "integrity"),
            "lease_lost": (RuntimeError, "lease lost"),
        }
        error, message = errors[failure]
        with pytest.raises(error, match=message):
            verify()


def test_baseline_rejects_cached_or_resumed_broad_sync():
    result = SimpleNamespace(
        status="completed", failed_records=0, source_run_id="activation-1",
        tables=("bronze_resources",),
    )
    event = SimpleNamespace(
        table_name="bronze_resources", resumed_tables=0,
        skipped_tables=0, checkpoint_state="persisted",
        completed_tables=1, total_tables=1, remaining_tables=0, checkpoint_id="checkpoint",
    )
    verify_fresh_legacy_sync(result, [event], source_generation="activation-1")

    with pytest.raises(ValueError, match="no fresh"):
        verify_fresh_legacy_sync(result, [], source_generation="activation-1")
    for changed in (
        {"resumed_tables": 1},
        {"skipped_tables": 1},
        {"checkpoint_state": "restored"},
        {"table_name": "not-in-result"},
    ):
        resumed = SimpleNamespace(**{**vars(event), **changed})
        with pytest.raises(ValueError, match="resumed or inconsistent"):
            verify_fresh_legacy_sync(result, [resumed], source_generation="activation-1")
    for changed in (
        {"completed_tables": 2},
        {"total_tables": 2},
        {"remaining_tables": 1},
        {"checkpoint_id": ""},
    ):
        inconsistent = SimpleNamespace(**{**vars(event), **changed})
        with pytest.raises(ValueError, match="inconsistent"):
            verify_fresh_legacy_sync(result, [inconsistent], source_generation="activation-1")
    with pytest.raises(ValueError, match="inconsistent"):
        verify_fresh_legacy_sync(result, [event, event], source_generation="activation-1")
    with pytest.raises(ValueError, match="successful source"):
        verify_fresh_legacy_sync(result, [event], source_generation="another-generation")
    missing_event = SimpleNamespace(
        **{**vars(result), "tables": ("bronze_resources", "silver_resources")}
    )
    with pytest.raises(ValueError, match="incomplete table"):
        verify_fresh_legacy_sync(missing_event, [event], source_generation="activation-1")


def test_baseline_cli_rejects_unverified_runtime_before_publication(monkeypatch, tmp_path, capsys):
    import fabric.config

    def unexpected_load(*_args, **_kwargs):
        pytest.fail("unverified capture must not load a Fabric configuration")

    monkeypatch.setattr(fabric.config.FabricRuntimeConfig, "load", unexpected_load)
    destination = tmp_path / "baseline.json"
    result = _benchmark_module.main([
        "--legacy-only",
        "--require-deployed-baseline",
        "--output", str(destination),
        "--source-root", "abfss://example@onelake.dfs.fabric.microsoft.com/lake/Files/inventory",
        "--fabric-config", "fabric.config.yaml",
        "--source-run-id", "combined-run-2026-01",
        "--source-manifest-hash", "sha256:" + "a" * 64,
        "--inventory-generation", "inventory-run-2026-01",
        "--inventory-manifest-hash", "sha256:" + "9" * 64,
        "--deployment-fingerprint", "sha256:" + "b" * 64,
        "--capacity-fingerprint", "sha256:" + "c" * 64,
        "--config-digest", "sha256:" + "d" * 64,
        "--image-digest", "sha256:" + "e" * 64,
        "--build-registry", "aiopsdevacr",
        "--build-run-id", "cr4e",
        "--build-run-type", "QuickRun",
    ])

    assert result != 0
    assert "deployed execution" in capsys.readouterr().err
    assert not destination.exists()
