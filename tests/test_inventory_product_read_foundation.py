"""Compatibility and fail-closed tests for the read-only product foundation."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ClientAuthenticationError, ResourceModifiedError
from deltalake import write_deltalake

from fabric.product_manifest import (
    DomainProduct,
    DomainProductManifest,
    ProductQuality,
    ProductTable,
    ProductTableManifest,
    schema_hash,
)
from intelligence.inventory.fabric_contracts import (
    INVENTORY_FABRIC_CONTRACTS,
    INVENTORY_PRODUCT_SCHEMA_VERSION,
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.gate_attestation import ATTESTATION_DOCUMENT
from intelligence.inventory.models import resource_payload_hash
from intelligence.inventory.payload_store import (
    InventoryPayloadStore,
    InventoryPayloadUnavailableError,
)
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.publisher_gate import GATE_VERSION
from intelligence.inventory.status_store import (
    InventoryStatusStager,
    InventoryStatusStore,
    InventoryStatusUnavailableError,
)
from storage.datasets import DatasetStore, GenerationPointer
from storage.onelake_documents import OneLakeDocumentStore
from storage.product_reads import (
    BoundedProductDocuments,
    ProductReadError,
    read_bounded_verified_generation,
)

_PUBLISHED_SCHEMA_HASHES = {
    "inventory/os_observations": "13d8e37aade1fa066f93f3a362845f74c647a43ae149e22cdcde49c2cf9251dc",
    "inventory/source_status": "22c0a258abc6beae1a4c7857075f42da3fc0f67af762c6bcebb670dc60ff8f2a",
    "inventory/software_observations": "11da1acf2745cd228454ff0e8d76699baec8974e74658b9ed3515f5834fb109e",
    "inventory/software_source_status": "22afcc1a23cc73cf127b3d829dc5c96a30605e3da898e8b975774c2b439faaad",
    "inventory/resource_observations": "743856c4ba233ecc03c5b50dc094d3829a3a8f91cfcee9908b39a36558fffc16",
}


def _write(root: Path, name: str, payload: dict) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _manifest(root: Path, manifest: DomainProductManifest) -> None:
    generation = manifest.product_generation_id
    _write(root, f"generations/{generation}/manifest.json", {**asdict(manifest), "complete": True})
    _write(root, f"generations/{generation}/stage-intent.json",
           {"product_hash": manifest.product_hash})
    # A fixture generation stands in for one the publisher gate passed; tests that need an
    # ungated or differently attested generation overwrite or delete this document.
    _attest(root, manifest)


def _attest(root: Path, manifest: DomainProductManifest, **overrides) -> None:
    generation = manifest.product_generation_id
    _write(root, f"generations/{generation}/{ATTESTATION_DOCUMENT}", {
        "gate_version": GATE_VERSION, "generation": generation, "outcome": "passed",
        "product_hash": manifest.product_hash, "mode": "record", "attempt": 1,
        "recorded_at": "2026-12-01T14:30:40+00:00", **overrides,
    })


@pytest.fixture
def product(tmp_path):
    root = tmp_path / "inventory-products"
    generation = "inventory-activation-one"
    tables = []
    for logical, contract in generation_qualified_inventory_contracts().items():
        rows = []
        if logical == "inventory/resource_observations":
            row = {field.name: "" for field in contract.schema}
            row.update(
                resource_id="/subscriptions/sub-a/providers/Microsoft.Web/sites/site",
                resource_name="site",
                resource_type="microsoft.web/sites",
                subscription_id="sub-a",
                subscription_scope_key="sub-a",
                family="paas",
                tags_json='{"name":"日本語"}',
                provider_payload_json='{"properties":{"message":"complete"}}',
                product_generation_id=generation,
            )
            row["resource_payload_hash"] = resource_payload_hash(
                row["tags_json"], row["provider_payload_json"]
            )
            rows = [row]
            _write(root, f"payloads/{row['resource_payload_hash']}.json", {
                "tags_json": row["tags_json"],
                "provider_payload_json": row["provider_payload_json"],
            })
        if logical == "inventory/software_source_status":
            rows = [{
                "source_type": "logs", "state": "degraded", "row_count": 0,
                "workspace_count": 1, "error": "scope-preserved",
                "observed_at": "2026-12-01T01:00:00Z", "query_version": "v1",
                "requested_scope": json.dumps({"subscription": [f"sub-{i}" for i in range(1500)]}),
                "product_generation_id": generation,
            }]
        table = ProductTable.from_rows(
            logical_name=logical, physical_name=contract.table_name,
            schema=contract.schema, rows=rows,
        )
        tables.append(table)
        write_deltalake(str(root / "tables" / contract.table_name),
                        pa.Table.from_pylist(table.rows(), schema=contract.schema))
        _write(root, f"generations/{generation}/schemas/{contract.table_name}.json", {
            "arrow_schema": base64.b64encode(contract.schema.serialize().to_pybytes()).decode("ascii"),
        })
        if logical in {"inventory/source_status", "inventory/software_source_status"}:
            _write(root, f"statuses/{table.content_hash}.json", {"rows": table.rows()})
    manifest = DomainProductManifest(
        product_name="inventory", product_generation_id=generation,
        source_generation="source-run", schema_version=INVENTORY_PRODUCT_SCHEMA_VERSION,
        atomic_group="inventory", lineage=("source-run",), compatibility=("inventory-reader/v1",),
        product_hash="",
        tables=tuple(ProductTableManifest(
            logical_name=table.logical_name, physical_name=table.physical_name,
            schema_version=INVENTORY_PRODUCT_SCHEMA_VERSION,
            row_count=len(table.canonical_rows), content_hash=table.content_hash,
            schema_hash=schema_hash(table.schema), quality=ProductQuality(True, 0),
        ) for table in tables),
    )
    manifest = replace(manifest, product_hash=manifest.computed_hash())
    _manifest(root, manifest)
    pointer = GenerationPointer(generation, None, "source-run", "owner", 1)
    _write(root, "current.json", pointer.to_payload())
    current = BoundedProductDocuments(root).read_snapshot("current.json")
    owner_hash = hashlib.sha256(pointer.owner_id.encode()).hexdigest()
    receipt = f"generations/{generation}/promotion-receipts/1-{owner_hash}.json"
    _write(root, receipt, {
        "event": "product_qualified", "pointer": pointer.to_payload(),
        "etag": current.etag, "product_hash": manifest.product_hash,
    })
    return SimpleNamespace(
        root=root, generation=generation, manifest=manifest,
        tables=tables, pointer=pointer, receipt=receipt,
    )


def test_read_schemas_match_exact_existing_product_without_changing_legacy_contracts():
    legacy = {key: (value.schema, value.identity_fields)
              for key, value in INVENTORY_FABRIC_CONTRACTS.items()}
    products = generation_qualified_inventory_contracts()
    assert {name: schema_hash(contract.schema) for name, contract in products.items()} == (
        _PUBLISHED_SCHEMA_HASHES
    )
    for name, product in products.items():
        original = INVENTORY_FABRIC_CONTRACTS[name]
        assert product.table_name == f"{original.table_name}_product_v1"
        assert product.schema.field("product_generation_id").nullable is False
        assert product.identity_fields[0] == "product_generation_id"
        if "source_status" in name:
            assert product.identity_fields == (
                "product_generation_id", "source_type", "requested_scope"
            )
        assert (original.schema, original.identity_fields) == legacy[name]


def test_status_stager_rejects_mismatched_table_schema_before_write(product, monkeypatch):
    tables = tuple(
        replace(table, schema=pa.schema([]))
        if table.logical_name == "inventory/software_source_status"
        else table
        for table in product.tables
    )
    candidate = DomainProduct(manifest=product.manifest, tables=tables)

    def forbidden(*args, **kwargs):
        pytest.fail("invalid status table reached the document writer")

    monkeypatch.setattr(OneLakeDocumentStore, "create_only", forbidden)
    with pytest.raises(InventoryStatusUnavailableError, match="status table mismatch"):
        InventoryStatusStager(product.root).stage(candidate)


def test_product_and_receipt_verify_without_any_writes(product, monkeypatch):
    before = {str(path.relative_to(product.root)): path.read_bytes()
              for path in product.root.rglob("*") if path.is_file()}

    def forbidden(*args, **kwargs):
        raise AssertionError("Reader attempted a mutation")

    for method in ("mkdir", "write_bytes", "write_text", "unlink", "rename", "chmod"):
        monkeypatch.setattr(Path, method, forbidden)
    for method in ("create_only", "replace_if_match", "write", "delete", "read_snapshot"):
        monkeypatch.setattr(OneLakeDocumentStore, method, forbidden)
    for method in ("publish", "__init__"):
        monkeypatch.setattr(DatasetStore, method, forbidden)
    authority = InventoryProductAuthority(product.root)
    assert authority.read_pointer().pointer == product.pointer
    assert authority.read_manifest(product.generation) == product.manifest
    assert InventoryStatusStore(product.root).read(
        product.manifest, "inventory/software_source_status"
    ) == product.tables[3].rows()
    resource = product.tables[4].rows()[0]
    assert InventoryPayloadStore(product.root).read(resource["resource_payload_hash"]) == (
        resource["tags_json"], resource["provider_payload_json"]
    )
    assert {str(path.relative_to(product.root)): path.read_bytes()
            for path in product.root.rglob("*") if path.is_file()} == before
    for reader in (authority, InventoryStatusStore(product.root), InventoryPayloadStore(product.root)):
        assert not any(hasattr(reader, method) for method in (
            "stage", "publish", "promote", "rollback", "create_only", "compare_and_swap"
        ))


@pytest.mark.parametrize("fault", [
    "missing-table", "extra-table", "schema", "count", "content", "quality",
    "source", "hash", "complete", "stage", "physical-schema", "schema-sidecar", "delta",
    "missing-delta",
])
def test_corrupt_or_incomplete_products_reject(product, fault):
    manifest = product.manifest
    entry = manifest.tables[0]
    if fault == "missing-table":
        manifest = replace(manifest, tables=manifest.tables[:-1])
    elif fault == "extra-table":
        manifest = replace(manifest, tables=(*manifest.tables, entry))
    elif fault in {"schema", "count", "content", "quality"}:
        changes = {
            "schema": {"schema_hash": "f" * 64},
            "count": {"row_count": 1},
            "content": {"content_hash": "f" * 64},
            "quality": {"quality": ProductQuality(False, 1)},
        }
        manifest = replace(manifest, tables=(replace(entry, **changes[fault]), *manifest.tables[1:]))
    elif fault == "source":
        manifest = replace(manifest, source_generation="")
    elif fault == "hash":
        manifest = replace(manifest, product_hash="f" * 64)
    elif fault == "complete":
        _write(product.root, f"generations/{product.generation}/manifest.json",
               {**asdict(manifest), "complete": False})
    elif fault == "stage":
        (product.root / f"generations/{product.generation}/stage-intent.json").unlink()
    elif fault == "schema-sidecar":
        _write(product.root,
               f"generations/{product.generation}/schemas/{entry.physical_name}.json",
               {"arrow_schema": "corrupt"})
    elif fault == "physical-schema":
        schema = pa.schema([*product.tables[0].schema, pa.field("wrong", pa.string())])
        write_deltalake(str(product.root / "tables" / entry.physical_name),
                        pa.Table.from_pylist([], schema=schema),
                        mode="overwrite", schema_mode="merge")
    elif fault == "delta":
        resource = product.tables[4]
        rows = resource.rows()
        rows[0]["resource_name"] = "tampered"
        write_deltalake(str(product.root / "tables" / resource.physical_name),
                        pa.Table.from_pylist(rows, schema=resource.schema), mode="overwrite")
    elif fault == "missing-delta":
        path = product.root / "tables" / entry.physical_name
        path.rename(path.with_name("unavailable"))
    unchanged_manifest = {
        "complete", "stage", "physical-schema", "schema-sidecar", "delta", "missing-delta"
    }
    if fault not in {"hash", *unchanged_manifest}:
        manifest = replace(manifest, product_hash=manifest.computed_hash())
    if fault not in unchanged_manifest:
        _manifest(product.root, manifest)
    with pytest.raises(ProductReadError):
        InventoryProductAuthority(product.root).read_manifest(product.generation)


def test_delta_verification_is_pinned_to_the_requested_generation(product):
    resource = product.tables[4]
    rows = resource.rows()
    rows[0]["product_generation_id"] = "different-product"
    rows[0]["resource_name"] = "not-in-the-requested-generation"
    write_deltalake(str(product.root / "tables" / resource.physical_name),
                    pa.Table.from_pylist(rows, schema=resource.schema), mode="append")
    assert InventoryProductAuthority(product.root).read_manifest(
        product.generation
    ) == product.manifest


@pytest.mark.parametrize("fault", ["absent", "etag", "owner", "source", "product_hash"])
def test_pointer_requires_its_exact_transition_receipt(product, fault):
    path = product.root / product.receipt
    if fault == "absent":
        path.unlink()
    else:
        receipt = json.loads(path.read_text())
        if fault in {"owner", "source"}:
            receipt["pointer"]["owner_id" if fault == "owner" else "source_generation"] = "other"
        else:
            receipt[fault] = "other"
        _write(product.root, product.receipt, receipt)
    with pytest.raises(ProductReadError, match="unqualified"):
        InventoryProductAuthority(product.root).read_pointer()


def test_read_budgets_and_missing_products_fail_without_creating_directories(product, tmp_path):
    missing = tmp_path / "does-not-exist"
    reader = InventoryProductAuthority(missing)
    assert reader.read_pointer().pointer is None
    with pytest.raises(ProductReadError, match="missing"):
        reader.read_manifest("generation")
    assert not missing.exists()
    for budgets in ({"max_rows": 1}, {"max_total_bytes": 1}, {"max_document_bytes": 32}):
        with pytest.raises(ProductReadError, match="limit|budget"):
            InventoryProductAuthority(product.root, **budgets).read_manifest(product.generation)


def test_content_addressed_sidecars_reject_truncation_and_wrong_generation(product):
    resource = product.tables[4].rows()[0]
    digest = resource["resource_payload_hash"]
    _write(product.root, f"payloads/{digest}.json",
           {"tags_json": resource["tags_json"], "provider_payload_json": "truncated"})
    with pytest.raises(InventoryPayloadUnavailableError, match="integrity"):
        InventoryPayloadStore(product.root).read(digest)
    table = product.tables[3]
    rows = table.rows()
    assert len(rows[0]["requested_scope"]) > 8000
    rows[0]["product_generation_id"] = "wrong"
    _write(product.root, f"statuses/{table.content_hash}.json", {"rows": rows})
    with pytest.raises(InventoryStatusUnavailableError, match="integrity"):
        InventoryStatusStore(product.root).read(
            product.manifest, "inventory/software_source_status"
        )


def test_local_documents_reject_escape_symlinks_and_oversized_content(tmp_path):
    root = tmp_path / "root"
    _write(root, "nested/document.json", {"value": "a" * 100})
    reader = BoundedProductDocuments(root, max_document_bytes=32)
    for name in ("../escape.json", "/absolute.json", "nested/../escape.json"):
        with pytest.raises(ProductReadError):
            reader.read_snapshot(name)
    with pytest.raises(ProductReadError, match="limit"):
        reader.read_snapshot("nested/document.json")
    (root / "link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ProductReadError, match="escapes"):
        reader.read_snapshot("link/outside.json")


def test_remote_documents_pin_etag_and_range_and_preserve_transport_errors(monkeypatch):
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/inventory-products"
    body = b'{"value":"complete"}'
    calls = []

    class ReadOnlyFile:
        failure: Exception | None = None
        size = len(body)

        def get_file_properties(self):
            return SimpleNamespace(size=self.size, etag='"version"')

        def download_file(self, **kwargs):
            calls.append(kwargs)
            if self.failure is not None:
                raise self.failure
            return SimpleNamespace(readall=lambda: body)

    client = ReadOnlyFile()
    reader = BoundedProductDocuments(root, max_document_bytes=32)
    reader._store._base = "lakehouse/Files/inventory-products"
    reader._store._file_system_client = SimpleNamespace(get_file_client=lambda path: client)
    result = reader.read_snapshot("current.json")
    assert result.payload == {"value": "complete"}
    assert result.etag == '"version"'
    assert calls == [{
        "offset": 0, "length": len(body), "etag": '"version"',
        "match_condition": MatchConditions.IfNotModified, "decompress": False,
    }]
    client.size = 33
    with pytest.raises(ProductReadError, match="limit"):
        reader.read_snapshot("current.json")
    assert len(calls) == 1
    client.size = len(body)
    for failure in (ClientAuthenticationError("denied"), ResourceModifiedError("changed")):
        client.failure = failure
        with pytest.raises(type(failure)):
            reader.read_snapshot("current.json")


@pytest.mark.parametrize("table_root", [
    None,
    "abfss://other@onelake.dfs.fabric.microsoft.com/lakehouse/Tables/dbo",
    "abfss://workspace@onelake.dfs.fabric.microsoft.com/other/Tables/dbo",
    "abfss://workspace@not-onelake.example/lakehouse/Tables/dbo",
    "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/dbo",
])
def test_remote_product_roots_cannot_cross_lakehouse_boundaries(table_root):
    with pytest.raises(ValueError):
        InventoryProductAuthority(
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/inventory-products",
            table_root=table_root, storage_options_provider=dict,
        )


def test_canonical_rows_and_schema_hashes_keep_exact_publisher_semantics():
    schema = pa.schema([pa.field("name", pa.string()), pa.field("count", pa.int64())])
    rows = [{"name": "b", "count": 2}, {"name": "a", "count": 1}]
    first = ProductTable.from_rows(
        logical_name="inventory/example", physical_name="example", schema=schema, rows=rows
    )
    second = ProductTable.from_rows(
        logical_name="inventory/example", physical_name="example", schema=schema,
        rows=list(reversed(rows)),
    )
    rows[0]["name"] = "changed"
    assert first.rows() == second.rows()
    assert first.content_hash == second.content_hash
    duplicated = ProductTable.from_rows(
        logical_name="inventory/example", physical_name="example", schema=schema,
        rows=second.rows() + second.rows()[:1],
    )
    assert duplicated.content_hash != first.content_hash
    item = pa.schema([pa.field("values", pa.list_(pa.field("item", pa.string())))])
    element = pa.schema([pa.field("values", pa.list_(pa.field("element", pa.string())))])
    assert schema_hash(item) == schema_hash(element)
    assert schema_hash(schema) != schema_hash(pa.schema([
        pa.field("name", pa.string(), nullable=False), pa.field("count", pa.int64())
    ]))
    with pytest.raises(ValueError, match="schema-level metadata"):
        schema_hash(item.with_metadata({b"owner": b"inventory"}))


def test_bounded_source_reuses_main_integrity_and_expected_run_identity(tmp_path, monkeypatch):
    root = tmp_path / "source"
    store = DatasetStore(root)
    store.publish(
        {"inventory/os_observations": [], "inventory/source_status": []}, {},
        {"runId": "source-run", "status": "completed", "startedAt": "2026-12-01T01:00:00Z"},
        ontology={},
    )
    original = store.read_verified_generation("source-run")
    generation = root / "generations/source-run"
    generation.rename(root / "generations/selected-directory")

    def forbidden(*args, **kwargs):
        raise AssertionError("Source reader attempted a mutation")

    monkeypatch.setattr(DatasetStore, "__init__", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    result = read_bounded_verified_generation(
        root, "selected-directory", expected_run_id="source-run",
        max_total_bytes=1024 * 1024, required_datasets=("inventory/os_observations",),
    )
    assert result == original
    with pytest.raises(ValueError, match="requested ID"):
        read_bounded_verified_generation(root, "selected-directory", max_total_bytes=1024 * 1024)
    with pytest.raises(ProductReadError, match="limit"):
        read_bounded_verified_generation(root, "selected-directory", expected_run_id="source-run",
                                         max_total_bytes=16)
    with pytest.raises(ProductReadError, match="missing"):
        read_bounded_verified_generation(root, "selected-directory", expected_run_id="source-run",
                                         max_total_bytes=1024 * 1024,
                                         required_datasets=("inventory/missing",))
    (root / "generations/selected-directory/inventory/os_observations.jsonl").write_text(
        '{"tampered":true}\n'
    )
    with pytest.raises(ValueError, match="mismatch"):
        read_bounded_verified_generation(root, "selected-directory", expected_run_id="source-run",
                                         max_total_bytes=1024 * 1024)
