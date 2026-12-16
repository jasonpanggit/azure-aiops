"""Contracts for inventory source generations used by product publication."""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
import sys
from copy import deepcopy
from dataclasses import asdict, is_dataclass, replace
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
    import fabric.projection_coordinator as projection
    import fabric.sync_service as sync
    import fabric_pipelines.vulnerability_pipeline as vulnerability

    def forbidden(*_args, **_kwargs):
        raise AssertionError("inventory product publication invoked an unrelated projector")

    monkeypatch.setattr(sync.InventoryDatasetMapper, "load", forbidden)
    monkeypatch.setattr(sync.FabricSyncService, "_load_workload_products", forbidden)
    monkeypatch.setattr(sync.FabricSyncService, "_synchronize_ontology", forbidden)
    monkeypatch.setattr(sync.OntologyGenerationPublisher, "publish", forbidden)
    monkeypatch.setattr(sync.ExposureGoldFabricPublisher, "publish", forbidden)
    monkeypatch.setattr(projection.FabricProjectionCoordinator, "project", forbidden)
    for pipeline in (
        projection.change_pipeline,
        projection.predictive_pipeline,
        projection.incident_pipeline,
    ):
        monkeypatch.setattr(pipeline, "run", forbidden)
    monkeypatch.setattr(projection, "materialize_temporal_exposure_tables_slim", forbidden)
    monkeypatch.setattr(projection, "materialize_container_exposure_tables", forbidden)
    monkeypatch.setattr(vulnerability, "materialize_container_exposure_tables", forbidden)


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
    from intelligence.inventory.payload_store import (
        InventoryPayloadStager,
        InventoryPayloadStore,
    )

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
    stager = InventoryPayloadStager(tmp_path / "inventory-products")
    stager.stage(product)
    stager.stage(product)
    payloads = InventoryPayloadStore(tmp_path / "inventory-products")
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
















