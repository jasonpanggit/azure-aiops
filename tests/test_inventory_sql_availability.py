from __future__ import annotations

import json
import re
from dataclasses import replace
from types import SimpleNamespace

import pyarrow as pa
import pytest
from test_inventory_product_query_new import SqliteInventoryReader

from api.scope import Scope
from fabric.product_manifest import schema_hash
from intelligence.inventory.fabric_contracts import (
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.fabric_publication import build_inventory_domain_product
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
)
from intelligence.inventory.sql_availability import FabricSqlInventoryAvailability
from intelligence.inventory.sql_generation import FabricSqlInventoryGenerationVerifier
from intelligence.inventory.status_store import (
    InventoryStatusStore,
    InventoryStatusUnavailableError,
)
from storage.onelake_documents import OneLakeDocumentStore


def _sql_columns(contract):
    omitted = {
        "inventory/os_observations": {"evidence", "lifecycle_evidence"},
        "inventory/software_observations": {"evidence", "raw_identity"},
    }
    return set(contract.schema.names) - omitted.get(contract.logical_name, set())


@pytest.fixture
def product():
    datasets = {name: [] for name in generation_qualified_inventory_contracts()}
    for source in ("azure_vm", "arc"):
        datasets["inventory/source_status"].append({
            "source_type": source, "state": "ready", "observed_at": "2026-01-01T00:00:00Z",
            "query_version": "v1", "row_count": 0, "error": "", "run_id": "run",
            "requested_scope": {"subscription": ["Straße"]},
        })
    datasets["inventory/software_source_status"] = [
        {
            "source_type": "logs", "state": state, "observed_at": "2026-01-01T00:00:00Z",
            "query_version": "v1",
            "row_count": 0, "error": "", "workspace_count": 1,
            "requested_scope": {"subscription": [subscription]},
        }
        for state, subscription in (("degraded", "Straße"), ("ready", "sub-b"))
    ]
    return build_inventory_domain_product(
        datasets=datasets, source_generation="source", product_generation_id="product-1"
    )


def test_status_store_roundtrip_and_integrity(product, tmp_path):
    status = InventoryStatusStore(tmp_path)
    with pytest.raises(InventoryStatusUnavailableError, match="missing"):
        status.read(product.manifest, "inventory/source_status")
    status.stage(product)
    status.stage(product)
    table = next(t for t in product.tables if t.logical_name == "inventory/source_status")
    assert status.read(product.manifest, table.logical_name) == table.rows()
    forged = replace(product.manifest, product_generation_id="another")
    with pytest.raises(InventoryStatusUnavailableError, match="manifest"):
        status.read(forged, table.logical_name)


def test_conflicting_status_document_cannot_promote(product, tmp_path):
    entry = next(t for t in product.manifest.tables if t.logical_name == "inventory/source_status")
    OneLakeDocumentStore(tmp_path).create_only(f"statuses/{entry.content_hash}.json", {"rows": []})
    with pytest.raises(InventoryStatusUnavailableError, match="integrity"):
        InventoryStatusStore(tmp_path).stage(product)


def test_status_scope_larger_than_sql_string_limit_is_preserved(product, tmp_path):
    datasets = {name: [] for name in generation_qualified_inventory_contracts()}
    for table in product.tables:
        datasets[table.logical_name] = [
            {key: value for key, value in row.items() if key != "product_generation_id"}
            for row in table.rows()
        ]
    requested_scope = json.dumps({"subscription": [f"sub-{i:05}" for i in range(1500)]})
    assert len(requested_scope.encode("utf-8")) > 8000
    datasets["inventory/source_status"][0]["requested_scope"] = requested_scope
    expanded = build_inventory_domain_product(
        datasets=datasets, source_generation="source", product_generation_id="product-2"
    )
    status = InventoryStatusStore(tmp_path)
    status.stage(expanded)
    rows = status.read(expanded.manifest, "inventory/source_status")
    assert any(row["requested_scope"] == requested_scope for row in rows)


def test_scoped_availability_uses_status_not_page_contents(product, tmp_path):
    status = InventoryStatusStore(tmp_path)
    status.stage(product)
    reader = SqliteInventoryReader()
    contract = reader.contracts["inventory/software_observations"]
    columns = ", ".join(f'"{field.name}" TEXT' for field in contract.schema)
    reader.connection.execute(f'CREATE TABLE dbo."{contract.table_name}" ({columns})')
    reader.insert(
        "inventory/os_observations", product_generation_id="product-1",
        subscription_id="Straße", resource_id="r", source_type="arc",
    )
    reader.insert(
        "inventory/os_observations", product_generation_id="PRODUCT-1",
        subscription_id="Straße", resource_id="other", source_type="arc",
    )
    reader.insert(
        "inventory/software_observations", product_generation_id="product-1",
        subscription_id="Straße",
    )
    provider = FabricSqlInventoryAvailability(
        reader=reader,
        status_store=status,
        manifest_provider=lambda _: product.manifest,
        sql_generation_visibility_verifier=lambda _: True,
    )
    result = provider(Scope.from_mapping({"subscription": ["STRASSE"]}), "product-1")
    assert result["os"]["state"] == "ready" and result["os"]["row_count"] == 1
    assert result["software"]["state"] == "degraded" and result["software"]["row_count"] == 1
    assert result["paas"]["state"] == "unavailable"
    other = provider(Scope.from_mapping({"subscription": ["sub-b"]}), "product-1")
    assert other["os"]["state"] == "unavailable"
    assert other["software"]["state"] == "ready" and other["software"]["row_count"] == 0
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=lambda: "product-1",
        family_availability_provider=provider,
    )
    page = adapter.list_resources(
        Scope.from_mapping({"subscription": ["STRASSE"]}), family="paas"
    )
    assert page.resources == [] and page.family_availability == result
    for sql, params, maximum in reader.calls:
        assert "Straße" not in sql and "STRASSE" not in sql
        assert "product-1" not in sql and params[0] == "product-1"
        assert maximum in (1, 101)


def test_availability_requires_visible_generation(product, tmp_path):
    provider = FabricSqlInventoryAvailability(
        reader=SqliteInventoryReader(),
        status_store=InventoryStatusStore(tmp_path),
        manifest_provider=lambda _: product.manifest,
        sql_generation_visibility_verifier=lambda _: False,
    )
    with pytest.raises(InventoryQueryUnavailableError, match="not fully visible"):
        provider(Scope.unrestricted(), "product-1")


def test_invalid_status_content_is_reported_as_unavailable(product):
    class MalformedStatus:
        def read(self, _manifest, logical_name):
            if logical_name == "inventory/source_status":
                return [{"source_type": "azure_vm", "row_count": "private invalid value"}]
            return []

    provider = FabricSqlInventoryAvailability(
        reader=SqliteInventoryReader(),
        status_store=MalformedStatus(),
        manifest_provider=lambda _: product.manifest,
        sql_generation_visibility_verifier=lambda _: True,
    )
    with pytest.raises(InventoryQueryUnavailableError, match="source status") as error:
        provider(Scope.unrestricted(), "product-1")
    assert "private" not in str(error.value)


def test_runtime_wires_active_product_to_manifest_and_sql_verifiers(
    product, tmp_path, monkeypatch
):
    import api.runtime as runtime_module
    import fabric.auth
    import fabric.product_publisher
    import storage.datasets

    InventoryStatusStore(tmp_path).stage(product)
    pointer_failure = []

    class Publisher:
        def __init__(self, _store, **kwargs):
            self.product_root = tmp_path
            self.table_contracts = kwargs["table_contracts"]

        def read_pointer(self):
            if pointer_failure:
                raise fabric.product_publisher.ProductPublicationSafetyError(
                    "private pointer detail"
                )
            return SimpleNamespace(
                pointer=SimpleNamespace(active_generation="product-1")
            )

        def read_manifest(self, generation):
            assert generation == "product-1"
            return product.manifest

    class Reader:
        endpoint = SimpleNamespace(schema="dbo")

        def __init__(self):
            self.calls = []
            self.contracts = generation_qualified_inventory_contracts()

        def column_names(self, table):
            return next(
                _sql_columns(contract)
                for contract in self.contracts.values()
                if contract.table_name == table
            )

        def query(self, sql, parameters=(), *, max_rows=None):
            self.calls.append((sql, parameters, max_rows))
            table = re.search(r"FROM \[dbo\]\.\[([^]]+)\]", sql).group(1)
            entry = next(
                entry for entry in product.manifest.tables
                if entry.physical_name == table
            )
            return [{"total_count": entry.row_count}]

    reader = Reader()
    runtime = SimpleNamespace(
        config=SimpleNamespace(table_schema="", auth=object()),
        workspace={"id": "workspace"},
        lakehouse={"id": "lakehouse"},
        service=SimpleNamespace(sql_reader=reader),
    )
    monkeypatch.setattr(runtime_module, "aiops_home", lambda: (
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files"
    ))
    monkeypatch.setattr(storage.datasets, "DatasetStore", lambda _root: object())
    monkeypatch.setattr(fabric.product_publisher, "FabricProductPublisher", Publisher)
    monkeypatch.setattr(fabric.auth, "build_credential", lambda _auth: object())
    monkeypatch.setattr(fabric.auth, "build_delta_storage_options", lambda _credential: {})

    port = runtime_module._load_inventory_product_read_port(runtime)

    assert isinstance(port.service, FabricSqlInventoryQueryAdapter)
    assert port.service._active_generation_provider() == "product-1"
    assert len(reader.calls) == len(generation_qualified_inventory_contracts())
    assert all(params == ("product-1",) and limit == 1 for _, params, limit in reader.calls)
    pointer_failure.append(True)
    with pytest.raises(InventoryQueryUnavailableError, match="pointer") as error:
        port.list_resources(Scope.from_mapping({"subscription": ["sub-a"]}))
    assert "private" not in str(error.value)


def test_product_reader_binds_requested_generation(product, tmp_path):
    from intelligence.inventory.product_reader import build_inventory_sql_adapter

    class Publisher:
        product_root = tmp_path

        def read_pointer(self):
            return SimpleNamespace(pointer=SimpleNamespace(active_generation="product-1"))

        def read_manifest(self, generation):
            assert generation == "product-1"
            return product.manifest

    class Reader:
        endpoint = SimpleNamespace(schema="dbo")

        def column_names(self, table):
            return next(
                _sql_columns(contract)
                for contract in generation_qualified_inventory_contracts().values()
                if contract.table_name == table
            )

        def query(self, sql, parameters=(), *, max_rows=None):
            table = re.search(r"FROM \[dbo\]\.\[([^]]+)\]", sql).group(1)
            entry = next(entry for entry in product.manifest.tables if entry.physical_name == table)
            return [{"total_count": entry.row_count}]

    publisher, reader = Publisher(), Reader()
    with pytest.raises(InventoryQueryUnavailableError, match="changed before reader setup"):
        build_inventory_sql_adapter(publisher, reader, expected_generation="other")
    adapter = build_inventory_sql_adapter(publisher, reader, expected_generation="product-1")
    assert adapter.source_generation() == "source"
    publisher.read_pointer = lambda: SimpleNamespace(
        pointer=SimpleNamespace(active_generation="product-2")
    )
    assert adapter.source_generation() == "source"


@pytest.mark.parametrize("mismatch", ["none", "missing_rows", "extra_rows", "schema", "extra_column"])
def test_generation_visibility_requires_all_manifest_tables(product, mismatch):
    class Publisher:
        def read_manifest(self, generation):
            assert generation == "product-1"
            return product.manifest

    class Reader:
        endpoint = type("Endpoint", (), {"schema": "dbo"})()

        def __init__(self):
            self.contracts = generation_qualified_inventory_contracts()
            self.calls = []
            self.counts = {
                entry.physical_name: entry.row_count for entry in product.manifest.tables
            }

        def column_names(self, table):
            contract = next(
                item for item in self.contracts.values() if item.table_name == table
            )
            columns = _sql_columns(contract)
            if mismatch == "schema" and table == next(iter(self.counts)):
                columns.remove("product_generation_id")
            if mismatch == "extra_column" and table == next(iter(self.counts)):
                columns.add("unexpected_column")
            return columns

        def query(self, sql, parameters=(), *, max_rows=None):
            self.calls.append((sql, parameters, max_rows))
            table = re.search(r"FROM \[dbo\]\.\[([^]]+)\]", sql).group(1)
            count = self.counts[table]
            if mismatch == "missing_rows" and table == next(iter(self.counts)):
                count -= 1
            if mismatch == "extra_rows" and table == next(iter(self.counts)):
                count += 1
            return [{"total_count": count}]

    reader = Reader()
    verifier = FabricSqlInventoryGenerationVerifier(reader=reader, publisher=Publisher())
    assert verifier("product-1") is (mismatch == "none")
    if mismatch in {"schema", "extra_column"}:
        assert not reader.calls
        assert verifier.last_failure is not None
        assert "schema mismatch" in verifier.last_failure
    elif mismatch in {"missing_rows", "extra_rows"}:
        assert len(reader.calls) == 1
        assert verifier.last_failure is not None
        assert "row-count mismatch" in verifier.last_failure
    else:
        assert verifier.last_failure is None
        assert len(reader.calls) == len(generation_qualified_inventory_contracts())
        assert all(
            "product-1" not in sql and params == ("product-1",) and limit == 1
            for sql, params, limit in reader.calls
        )
        assert verifier("product-1")
        assert len(reader.calls) == len(generation_qualified_inventory_contracts())
        assert verifier.last_failure is None


@pytest.mark.parametrize("change", ["unknown_nested", "known_scalar"])
def test_generation_visibility_rejects_unexpected_sql_omissions(product, monkeypatch, change):
    from intelligence.inventory import sql_generation

    contracts = generation_qualified_inventory_contracts()
    logical_name = "inventory/os_observations"
    contract = contracts[logical_name]
    if change == "unknown_nested":
        schema = contract.schema.append(pa.field("new_nested_field", pa.list_(pa.string())))
        missing = "new_nested_field"
    else:
        index = contract.schema.get_field_index("evidence")
        schema = contract.schema.set(index, pa.field("evidence", pa.string()))
        missing = "evidence"
    contracts[logical_name] = replace(contract, schema=schema)
    entries = tuple(
        replace(entry, schema_hash=schema_hash(schema))
        if entry.logical_name == logical_name else entry
        for entry in product.manifest.tables
    )
    manifest = replace(product.manifest, tables=entries)
    manifest = replace(manifest, product_hash=manifest.computed_hash())
    monkeypatch.setattr(sql_generation, "generation_qualified_inventory_contracts", lambda: contracts)

    class Publisher:
        def read_manifest(self, _generation):
            return manifest

    class Reader:
        endpoint = SimpleNamespace(schema="dbo")

        def column_names(self, table):
            selected = next(item for item in contracts.values() if item.table_name == table)
            columns = _sql_columns(selected)
            columns.discard(missing)
            return columns

        def query(self, *_args, **_kwargs):
            raise AssertionError("schema mismatch must prevent the count query")

    verifier = FabricSqlInventoryGenerationVerifier(reader=Reader(), publisher=Publisher())
    assert not verifier("product-1")
    assert missing in verifier.last_failure


def test_generation_visibility_rechecks_sql_without_rereading_immutable_product(product):
    class Publisher:
        calls = 0

        def read_manifest(self, generation):
            self.calls += 1
            assert generation == "product-1"
            return product.manifest

    class Reader:
        endpoint = type("Endpoint", (), {"schema": "dbo"})()

        def __init__(self):
            self.ready = False
            self.calls = 0
            self.contracts = generation_qualified_inventory_contracts()
            self.counts = {
                entry.physical_name: entry.row_count for entry in product.manifest.tables
            }

        def column_names(self, table):
            if not self.ready:
                return set()
            return _sql_columns(next(
                item for item in self.contracts.values()
                if item.table_name == table
            ))

        def query(self, sql, parameters=(), *, max_rows=None):
            self.calls += 1
            table = re.search(r"FROM \[dbo\]\.\[([^]]+)\]", sql).group(1)
            return [{"total_count": self.counts[table]}]

    publisher = Publisher()
    reader = Reader()
    verifier = FabricSqlInventoryGenerationVerifier(reader=reader, publisher=publisher)
    assert not verifier("product-1")
    reader.ready = True
    assert verifier("product-1")
    assert publisher.calls == 1
    assert reader.calls == 5
