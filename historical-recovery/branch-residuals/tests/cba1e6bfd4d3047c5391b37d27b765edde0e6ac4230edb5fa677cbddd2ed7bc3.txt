from __future__ import annotations

import re
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from inventory_query_scenario import ScriptedInventorySqlReader

from api.scope import Scope
from intelligence.inventory.fabric_contracts import (
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.models import resource_payload_hash
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from intelligence.inventory.read_port import InventoryReadPort


class SqliteInventoryReader:
    """Execute the generated relational queries against the physical column contracts."""

    def __init__(self) -> None:
        self.endpoint = SimpleNamespace(schema="dbo")
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.create_function(
            "DATALENGTH", 1, lambda value: len(value.encode("utf-8")) if value is not None else None
        )
        self.connection.execute("ATTACH DATABASE ':memory:' AS dbo")
        self.calls = []
        self.contracts = generation_qualified_inventory_contracts()
        for logical in ("inventory/os_observations", "inventory/resource_observations"):
            self.create_table(logical)

    def create_table(self, logical):
        contract = self.contracts[logical]
        columns = ", ".join(f'"{field.name}" TEXT' for field in contract.schema)
        self.connection.execute(f'CREATE TABLE dbo."{contract.table_name}" ({columns})')

    def insert(self, logical, **values):
        table = self.contracts[logical].table_name
        if "subscription_id" in values:
            values["subscription_scope_key"] = str(
                values["subscription_id"] or ""
            ).strip().casefold()
        if logical == "inventory/resource_observations":
            values.setdefault(
                "resource_payload_hash",
                resource_payload_hash(values["tags_json"], values["provider_payload_json"]),
            )
        columns = ", ".join(f'"{key}"' for key in values)
        placeholders = ", ".join("?" for _ in values)
        self.connection.execute(
            f'INSERT INTO dbo."{table}" ({columns}) VALUES ({placeholders})',
            tuple(values.values()),
        )

    def query(self, sql, parameters=(), *, max_rows=None):
        self.calls.append((sql, tuple(parameters), max_rows))
        translated = sql.replace("COUNT_BIG(", "COUNT(")
        translated = translated.replace("COLLATE Latin1_General_100_BIN2_UTF8", "COLLATE BINARY")
        translated = translated.replace("NOT LIKE '%[^ -~]%'", "NOT GLOB '*[^ -~]*'")
        translated = translated.replace(" LIKE '%[^ -~]%'", " GLOB '*[^ -~]*'")
        if "SELECT TOP (1)" in translated:
            translated = translated.replace("SELECT TOP (1)", "SELECT") + " LIMIT 1"
        elif "OFFSET ? ROWS FETCH NEXT ? ROWS ONLY" in translated:
            translated = translated.replace("OFFSET ? ROWS FETCH NEXT ? ROWS ONLY", "LIMIT ? OFFSET ?")
            parameters = (*parameters[:-2], parameters[-1], parameters[-2])
        rows = [dict(row) for row in self.connection.execute(translated, parameters)]
        assert max_rows is not None and len(rows) <= max_rows
        return rows


@pytest.fixture
def inventory():
    reader = SqliteInventoryReader()
    os = "inventory/os_observations"
    resource = "inventory/resource_observations"
    for generation, subscription, resource_id, source in (
        ("gen-1", "sub-a", "/subscriptions/sub-a/vm-b", "azure_vm"),
        ("gen-1", "sub-a", "/subscriptions/sub-a/vm-a", "arc"),
        ("gen-1", "sub-b", "/subscriptions/sub-b/private", "azure_vm"),
        ("gen-2", "sub-a", "/subscriptions/sub-a/new", "azure_vm"),
    ):
        reader.insert(
            os, product_generation_id=generation, subscription_id=subscription,
            resource_id=resource_id, resource_group="rg", machine_name=resource_id,
            source_type=source, environment="Prod",
        )
    for generation, subscription, resource_id in (
        ("gen-1", "sub-a", "/subscriptions/sub-a/app"),
        ("gen-1", "sub-b", "/subscriptions/sub-b/app"),
        ("gen-2", "sub-a", "/subscriptions/sub-a/new-app"),
    ):
        reader.insert(
            resource, product_generation_id=generation, subscription_id=subscription,
            resource_id=resource_id, resource_group="rg", family="paas",
            resource_type="microsoft.web/sites", resource_name="app",
            tenant_id="tenant", source_type="arg", location="west", tags_json='{"t":"v"}',
            provider_payload_json='{"nested":{"x":1}}', provenance_json='{"internal":true}',
        )
    return reader


def test_real_schema_queries_scope_order_page_and_projection(inventory):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    scope = Scope.from_mapping({"subscription": ["SUB-A"]})
    page = adapter.list_resources(scope, offset=1, limit=1)
    assert page.total == 3 and page.has_more and page.generation_id == "gen-1"
    assert [row["resource_id"] for row in page.resources] == ["/subscriptions/sub-a/vm-b"]
    assert page.resources[0]["resource_type"] == "microsoft.compute/virtualmachines"
    assert page.family_availability is None
    assert page.warnings == ()
    paas = adapter.list_resources(scope, family="paas", resource_type="Microsoft.Web/Sites")
    assert paas.total == 1
    assert paas.resources[0]["tags"] == {"t": "v"}
    assert paas.resources[0]["properties"] == {"nested": {"x": 1}}
    assert "provenance_json" not in paas.resources[0]
    assert "provider_payload_json" not in paas.resources[0]
    assert "ordering_source_type" not in paas.resources[0]
    assert adapter.list_resources(scope, offset=20, limit=1).total == 3
    for sql, parameters, max_rows in inventory.calls:
        assert "gen-1" not in sql and "sub-a" not in sql
        assert parameters.count("gen-1") == 2
        assert max_rows in (1, 2, 101)


def test_sql_software_collection_groups_with_exact_scope_and_generation(inventory):
    software = "inventory/software_observations"
    inventory.create_table(software)
    for generation, subscription, name, version, source, join, publisher in (
        ("gen-1", "sub-a", "Widget", "1.0", "azure_vm", "linked", "Acme"),
        ("gen-1", "sub-a", "Widget", "1.0", "arc", "unlinked", "Other"),
        ("gen-1", "sub-a", "Other", "v2", "azure_vm", "linked", ""),
        ("gen-1", "sub-b", "Outside", "1", "azure_vm", "linked", "Outside"),
        ("gen-2", "sub-a", "New", "1", "azure_vm", "linked", "New"),
    ):
        inventory.insert(
            software,
            product_generation_id=generation,
            software_name=name,
            software_version=version,
            canonical_name=name,
            canonical_version=version,
            canonical_identity=f"{name}|{version}",
            raw_software_name=name,
            raw_software_version=version,
            resource_id=f"/subscriptions/{subscription}/{name}",
            machine_name=name,
            source_computer_id=name,
            source_type=source,
            join_status=join,
            subscription_id=subscription,
            resource_group="rg",
            environment="prod",
            publisher=publisher,
            software_type="Application",
            observed_at="2026-01-01T00:00:00Z",
        )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory,
        active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=lambda _: True,
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    all_groups = adapter.list_software_groups(scope, limit=10)
    page = adapter.list_software_groups(scope, offset=1, limit=1)

    assert all_groups.observation_count == 3
    assert all_groups.total == 2
    assert all_groups.groups == [
        {
            "key": "Other|v2",
            "software_name": "Other",
            "software_version": "v2",
            "install_count": 1,
            "source_types": ["azure_vm"],
            "linked_count": 1,
            "unlinked_count": 0,
            "publishers": [],
        },
        {
            "key": "Widget|1.0",
            "software_name": "Widget",
            "software_version": "1.0",
            "install_count": 2,
            "source_types": ["arc", "azure_vm", "unlinked"],
            "linked_count": 1,
            "unlinked_count": 1,
            "publishers": ["Acme", "Other"],
        },
    ]
    assert page.groups == [all_groups.groups[1]]
    assert page.generation_id == all_groups.generation_id == "gen-1"
    assert all("gen-1" not in sql and "sub-a" not in sql for sql, _, _ in inventory.calls)

    calls = len(inventory.calls)
    with pytest.raises(InventoryQueryUnavailableError, match="scope dimensions"):
        adapter.list_software_groups(scope.with_dimension("environment", "prod"))
    assert len(inventory.calls) == calls


def test_sql_software_status_uses_scoped_manifest_status_and_query_count():
    from intelligence.inventory.sql_availability import FabricSqlInventoryAvailability

    generation = "gen-1"
    status_row = {
        "source_type": "logs",
        "state": "degraded",
        "observed_at": "2026-01-01T00:00:00Z",
        "query_version": "inventory-v1",
        "row_count": 99,
        "error": "partial source",
        "workspace_count": 2,
        "requested_scope": '{"subscription":["sub-a"]}',
    }

    class StatusStore:
        def read(self, manifest, logical_name):
            assert manifest.product_generation_id == generation
            assert logical_name == "inventory/software_source_status"
            return [status_row]

    provider = FabricSqlInventoryAvailability(
        reader=SimpleNamespace(endpoint=SimpleNamespace(schema="dbo")),
        status_store=StatusStore(),
        manifest_provider=lambda _: SimpleNamespace(product_generation_id=generation),
        sql_generation_visibility_verifier=lambda value: value == generation,
    )

    result = provider.software_source_status(
        Scope.from_mapping({"subscription": ["SUB-A"]}), generation, 3
    )

    assert result == {
        "logs": {
            "source_type": "logs",
            "state": "degraded",
            "observed_at": "2026-01-01T00:00:00Z",
            "query_version": "inventory-v1",
            "row_count": 3,
            "error": "partial source",
            "workspace_count": 2,
        }
    }


def test_software_collection_canary_requires_full_source_parity(inventory):
    from intelligence.inventory.query_adapter import InventoryShadowReport
    from intelligence.inventory.rollout import (
        InventoryReaderSelector,
        InventoryReaderStage,
        StagedInventoryReadPort,
    )
    from intelligence.inventory.service import InventoryService

    source_generation = "source-1"
    observed_at = "2026-01-01T00:00:00Z"
    query_version = "inventory-v1"
    inventory.create_table("inventory/software_observations")

    class Visibility:
        def __call__(self, generation):
            return generation == "gen-1"

        def manifest_for(self, generation):
            assert generation == "gen-1"
            return SimpleNamespace(
                product_generation_id=generation,
                source_generation=source_generation,
            )

    def software_status(_scope, generation, observation_count):
        assert generation == "gen-1"
        return {
            "logs": {
                "source_type": "logs",
                "state": "ready",
                "observed_at": observed_at,
                "query_version": query_version,
                "row_count": observation_count,
                "error": "",
                "workspace_count": 0,
            }
        }

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory,
        active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=Visibility(),
        software_status_provider=software_status,
    )
    product = InventoryReadPort(
        adapter,
        product_metadata_provider=lambda generation: (
            (query_version, observed_at)
            if generation == source_generation
            else pytest.fail("unexpected inventory source generation")
        ),
    )
    service = InventoryService({
        "generation_id": source_generation,
        "observed_at": observed_at,
        "query_version": query_version,
        "software_source_status": {
            "logs": {
                "state": "ready",
                "observed_at": observed_at,
                "query_version": query_version,
                "row_count": 0,
                "requested_scope": '{"subscription":["sub-a"]}',
            }
        },
    })
    local = InventoryReadPort(service)
    comparisons = []
    staged = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.CANARY, frozenset({"sub-a"})),
        local,
        lambda scope: (
            comparisons.append(scope.to_dict()) or product,
            InventoryShadowReport(()),
        ),
        lambda: pytest.fail("unexpected unavailable comparison"),
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    result = staged.software_collection(scope)
    assert result["source_engine"] == (
        "intelligence.inventory.FabricSqlInventoryQueryAdapter"
    )
    assert result["data"]["generation_id"] == source_generation
    assert result["data"]["groups"] == []
    assert result["data"]["source_status"]["logs"]["state"] == "ready"
    assert len(comparisons) == 1

    inventory.insert(
        "inventory/software_observations",
        product_generation_id="gen-1",
        subscription_id="sub-a",
        software_name="SQL-only",
        software_version="1",
        canonical_name="SQL-only",
        canonical_version="1",
        canonical_identity="SQL-only|1",
        raw_software_name="SQL-only",
        raw_software_version="1",
        resource_id="/subscriptions/sub-a/sql-only",
        machine_name="sql-only",
        source_computer_id="sql-only",
        source_type="azure_vm",
        join_status="linked",
        resource_group="rg",
        environment="prod",
        publisher="Acme",
        software_type="Application",
        observed_at=observed_at,
    )
    with pytest.raises(InventoryQueryUnavailableError, match="canary comparison"):
        staged.software_collection(scope)

    unsupported_scope = scope.with_dimension("environment", "prod")
    fallback = staged.software_collection(unsupported_scope)
    assert fallback["source_engine"] == "intelligence.inventory.InventoryService"
    assert len(comparisons) == 2


def test_scope_and_lookup_are_fail_closed(inventory):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    found = adapter.get_resource(scope, "/SUBSCRIPTIONS/SUB-A/VM-A")
    assert found["resource_type"] == "microsoft.hybridcompute/machines"
    assert found["containment"]["resource_group_id"] == "/subscriptions/sub-a/resourcegroups/rg"
    assert adapter.get_resource(scope, "/subscriptions/sub-b/private") is None
    assert adapter.get_resource(scope, "missing") is None
    disjoint = scope.intersect(Scope.from_mapping({"subscription": ["sub-b"]}))
    assert adapter.list_resources(disjoint).total == 0
    previous = len(inventory.calls)
    for unsupported in ("environment", "region", "business_service", "support_team", "owner",
                        "application", "subscription_connection", "criticality"):
        with pytest.raises(InventoryQueryUnavailableError):
            adapter.list_resources(scope.with_dimension(unsupported, "x"))
        with pytest.raises(InventoryQueryUnavailableError):
            adapter.get_resource(scope.with_dimension(unsupported, "x"), "resource")
    with pytest.raises(InventoryQueryUnavailableError):
        adapter.get_resource(scope, "/subscriptions/sub-a/résource")
    assert len(inventory.calls) == previous


@pytest.mark.parametrize("column", ["tags_json", "provider_payload_json"])
def test_sql_rejects_altered_even_valid_resource_payload(inventory, column):
    table = inventory.contracts["inventory/resource_observations"].table_name
    inventory.connection.execute(
        f'UPDATE dbo."{table}" SET "{column}" = ? WHERE resource_id = ?',
        ('{"changed":true}', "/subscriptions/sub-a/app"),
    )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=lambda _: True,
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    for read in (
        lambda: adapter.list_resources(scope),
        lambda: adapter.get_resource(scope, "/subscriptions/sub-a/app"),
        lambda: list(adapter.scan_resources(scope)),
    ):
        with pytest.raises(InventoryQueryUnavailableError, match="payload integrity"):
            read()


def test_sql_preserves_large_unicode_payload_when_endpoint_returns_it(inventory):
    payload = '{"text":"' + "文字" * 2000 + '"}'
    inventory.insert(
        "inventory/resource_observations", product_generation_id="gen-1",
        subscription_id="sub-a", resource_id="/large", resource_group="rg",
        family="paas", resource_type="custom/type", resource_name="large",
        tenant_id="tenant", source_type="arg", provider_payload_json=payload, tags_json="{}",
    )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    row = adapter.get_resource(Scope.from_mapping({"subscription": ["sub-a"]}), "/large")
    assert row["properties"]["text"] == "文字" * 2000


def test_sql_recovers_large_payload_from_content_addressed_store(inventory, tmp_path):
    from intelligence.inventory.payload_store import InventoryPayloadStore
    from storage.onelake_documents import OneLakeDocumentStore

    payload = '{"text":"' + "文字" * 2000 + '"}'
    digest = resource_payload_hash("{}", payload)
    root = tmp_path / "inventory-products"
    OneLakeDocumentStore(root).create_only(
        f"payloads/{digest}.json", {"tags_json": "{}", "provider_payload_json": payload}
    )
    inventory.insert(
        "inventory/resource_observations", product_generation_id="gen-1",
        subscription_id="sub-a", resource_id="/large", resource_group="rg",
        family="paas", resource_type="custom/type", resource_name="large",
        tenant_id="tenant", source_type="arg", provider_payload_json="{}",
        tags_json="{}", resource_payload_hash=digest,
    )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        resource_payload_provider=InventoryPayloadStore(root).read,
        sql_generation_visibility_verifier=lambda _: True,
    ).pin_generation()
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    assert adapter.get_resource(scope, "/large")["properties"]["text"] == "文字" * 2000
    assert next(row for row in adapter.list_resources(scope).resources
                if row["resource_id"] == "/large")["properties"]["text"] == "文字" * 2000
    assert next(row for batch in adapter.scan_resources(scope) for row in batch.resources
                if row["resource_id"] == "/large")["properties"]["text"] == "文字" * 2000
    assert adapter.get_resource(Scope.from_mapping({"subscription": ["sub-b"]}), "/large") is None


def test_sql_rejects_missing_or_incorrect_recovery(inventory, tmp_path):
    from intelligence.inventory.payload_store import InventoryPayloadStore

    table = inventory.contracts["inventory/resource_observations"].table_name
    inventory.connection.execute(
        f'UPDATE dbo."{table}" SET provider_payload_json = ? WHERE resource_id = ?',
        ("{}", "/subscriptions/sub-a/app"),
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    for provider in (InventoryPayloadStore(tmp_path).read, lambda _: ("{}", "{}")):
        adapter = FabricSqlInventoryQueryAdapter(
            reader=inventory, active_generation_provider=lambda: "gen-1",
            resource_payload_provider=provider,
        )
        with pytest.raises(InventoryQueryUnavailableError, match="payload"):
            adapter.get_resource(scope, "/subscriptions/sub-a/app")


@pytest.mark.parametrize("digest", [None, "", "not-a-digest"])
def test_sql_rejects_missing_digest_even_when_payload_is_null(inventory, digest):
    table = inventory.contracts["inventory/resource_observations"].table_name
    inventory.connection.execute(
        f'UPDATE dbo."{table}" SET resource_payload_hash = ?, '
        'provider_payload_json = NULL, tags_json = NULL WHERE resource_id = ?',
        (digest, "/subscriptions/sub-a/app"),
    )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    with pytest.raises(InventoryQueryUnavailableError, match="payload digest"):
        adapter.get_resource(
            Scope.from_mapping({"subscription": ["sub-a"]}), "/subscriptions/sub-a/app"
        )


def test_subscription_scope_matches_python_unicode_casefold(inventory):
    for subscription, name in (("  ſub-a  ", "folded"), ("Straße", "street"),
                               ("strasxe", "other")):
        inventory.insert(
            "inventory/resource_observations", product_generation_id="gen-1",
            subscription_id=subscription, resource_id=f"/resource/{name}",
            resource_group="rg", resource_name=name, family="paas",
            resource_type="microsoft.web/sites", tenant_id="tenant", source_type="arg",
            provider_payload_json="{}", tags_json="{}",
        )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=lambda _: True,
    )
    scope = Scope.from_mapping({"subscription": ["SUB-A", "STRASSE"]})
    page = adapter.list_resources(scope, limit=20)
    identities = {row["resource_id"] for row in page.resources}
    assert "/resource/folded" in identities
    assert "/resource/street" in identities
    assert "/resource/other" not in identities
    batches = list(adapter.scan_resources(scope, batch_size=2))
    assert batches[-1].complete
    assert {row["resource_id"] for batch in batches for row in batch.resources} == identities
    assert adapter.get_resource(scope, "/resource/street")["resource_id"] == "/resource/street"
    assert adapter.get_resource(scope, "/resource/other") is None


def _availability():
    return {
        "os": {
            "family": "os", "logical_dataset": "inventory/os_observations",
            "row_count": 2, "state": "ready",
        },
        "software": {
            "family": "software", "logical_dataset": "inventory/software_observations",
            "row_count": 0, "state": "degraded",
        },
        "paas": {
            "family": "paas", "logical_dataset": "inventory/resource_observations",
            "row_count": 1, "state": "unavailable",
        },
    }


def test_shadow_comparison_with_real_sql_adapters(inventory):
    from intelligence.inventory.query_adapter import compare_inventory_readers

    class Visibility:
        def __call__(self, generation):
            return generation == "gen-1"

        def manifest_for(self, generation):
            assert generation == "gen-1"
            return SimpleNamespace(
                product_generation_id=generation,
                source_generation="source-1",
            )

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory,
        active_generation_provider=lambda: "gen-1",
        family_availability_provider=lambda _scope, _generation: _availability(),
        sql_generation_visibility_verifier=Visibility(),
    )
    report = compare_inventory_readers(
        adapter, adapter, Scope.from_mapping({"subscription": ["sub-a"]}),
        lookup_ids=("/subscriptions/sub-b/private", "missing"),
    )

    assert not report.blocks_cutover
    assert report.reasons == ()


def test_query_metrics_measure_materialized_sql_rows_and_failures(inventory, monkeypatch):
    class Metrics:
        def __init__(self):
            self.events = []

        def record_inventory_query(self, **event):
            self.events.append(event)

    metrics = Metrics()
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory,
        active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=lambda _: True,
        metrics=metrics,
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    page = adapter.pin_generation().list_resources(scope, limit=1)
    assert [(event["operation"], event["rows_materialized"]) for event in metrics.events] == [
        ("count", 1), ("page", min(2, page.total))
    ]
    adapter.get_resource(scope, "missing")
    list(adapter.scan_resources(scope, batch_size=2))
    adapter.list_containment(scope)
    assert {event["operation"] for event in metrics.events} == {
        "count", "page", "lookup", "scan", "containment"
    }

    def fail_query(*args, **kwargs):
        raise OSError("private SQL details")

    monkeypatch.setattr(inventory, "query", fail_query)
    with pytest.raises(OSError):
        adapter.get_resource(scope, "missing")
    assert metrics.events[-1]["outcome"] == "failure"
    assert metrics.events[-1]["rows_materialized"] == 0
    assert "private" not in repr(metrics.events)


def test_shadow_comparison_binds_local_source_to_verified_sql_product(inventory, tmp_path):
    from intelligence.inventory.local_query_adapter import (
        BoundedLocalInventoryQueryAdapter,
    )
    from intelligence.inventory.query_adapter import compare_inventory_readers
    from intelligence.inventory.service import InventoryService
    from storage.datasets import DatasetStore

    class Visibility:
        def __call__(self, generation):
            return generation == "gen-1"

        def manifest_for(self, generation):
            return SimpleNamespace(product_generation_id=generation, source_generation="source-1")

    store = DatasetStore(tmp_path)
    store.publish(
        {
            "inventory/os_observations": [{
                "resource_id": "/subscriptions/sub-b/private",
                "subscription_id": "sub-b",
                "source_type": "azure_vm",
                "machine_name": "private",
                "resource_group": "rg",
                "observed_at": "2026-01-01T00:00:00Z",
            }],
            "inventory/source_status": [],
            "inventory/software_observations": [],
            "inventory/software_source_status": [],
            "inventory/resource_observations": [],
        },
        {},
        {"runId": "source-1", "status": "completed"},
    )
    verified = InventoryService.from_verified_store(store, "source-1", max_total_bytes=1_000_000)
    service = InventoryService.from_store(store)
    assert service is not None
    assert service.snapshot == verified.snapshot
    local = BoundedLocalInventoryQueryAdapter(verified, max_rows=10)
    sql = FabricSqlInventoryQueryAdapter(
        reader=inventory,
        active_generation_provider=lambda: "gen-1",
        family_availability_provider=lambda scope, _generation: service.family_availability(scope=scope),
        sql_generation_visibility_verifier=Visibility(),
    )
    report = compare_inventory_readers(
        local, sql, Scope.from_mapping({"subscription": ["missing"]})
    )

    assert report.reasons == ()


def test_shadow_comparison_checks_nonempty_verified_source(tmp_path, monkeypatch):
    from api import runtime
    from intelligence.inventory.local_query_adapter import (
        BoundedLocalInventoryQueryAdapter,
    )
    from intelligence.inventory.query_adapter import (
        InventorySqlReader,
        compare_inventory_readers,
    )
    from intelligence.inventory.rollout import (
        InventoryReaderSelector,
        InventoryReaderStage,
        StagedInventoryReadPort,
    )
    from intelligence.inventory.service import InventoryService
    from storage.datasets import DatasetStore

    row = {
        "resource_id": "/subscriptions/sub-a/vm",
        "subscription_id": "sub-a",
        "resource_group": "rg",
        "machine_name": "vm",
        "source_type": "azure_vm",
        "environment": "Unknown",
        "observed_at": "2026-01-01T00:00:00Z",
    }
    store = DatasetStore(tmp_path)
    store.publish(
        {
            "inventory/os_observations": [row],
            "inventory/source_status": [],
            "inventory/software_observations": [],
            "inventory/software_source_status": [],
            "inventory/resource_observations": [],
        },
        {},
        {
            "runId": "source-1",
            "status": "completed",
            "startedAt": "2026-01-02T00:00:00Z",
            "queryVersion": "combined-subscription-connections-v1",
        },
    )
    verified = InventoryService.from_verified_store(store, "source-1", max_total_bytes=1_000_000)
    service = InventoryService.from_store(store)
    assert service is not None
    assert service.snapshot == verified.snapshot
    reader = SqliteInventoryReader()
    reader.insert(
        "inventory/os_observations",
        product_generation_id="product-1",
        **row,
    )

    class Visibility:
        def __call__(self, generation):
            return generation == "product-1"

        def manifest_for(self, generation):
            return SimpleNamespace(product_generation_id=generation, source_generation="source-1")

    local = BoundedLocalInventoryQueryAdapter(verified, max_rows=10)
    sql = FabricSqlInventoryQueryAdapter(
        reader=InventorySqlReader(reader),
        active_generation_provider=lambda: "product-1",
        family_availability_provider=lambda scope, _generation: service.family_availability(scope=scope),
        sql_generation_visibility_verifier=Visibility(),
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    assert local.list_resources(scope).resources == sql.list_resources(scope).resources
    assert compare_inventory_readers(local, sql, scope).reasons == ()
    monkeypatch.setattr(runtime, "aiops_home", lambda: tmp_path)
    product = InventoryReadPort(
        sql,
        product_metadata_provider=lambda source: runtime._inventory_product_source_metadata(
            tmp_path, source
        ),
    )
    monkeypatch.setattr(runtime, "_load_inventory_product_read_port", lambda _: product)
    selected, report = runtime._compare_inventory_product(None, scope, service)
    assert selected is not None
    assert report.reasons == ()
    assert selected.service.source_generation() == "source-1"
    assert runtime._compare_inventory_product(
        None, scope.with_dimension("region", "west"), service
    )[1].reasons == ("unavailable",)
    staged = StagedInventoryReadPort(
        InventoryReaderSelector(InventoryReaderStage.CANARY, frozenset({"sub-a"})),
        InventoryReadPort(service),
        lambda scoped: runtime._compare_inventory_product(None, scoped, service),
        lambda: None,
    )
    page = staged.list_resources(scope)
    assert page["resources"] == local.list_resources(scope).resources
    assert page["query_version"] == service.query_version == "combined-subscription-connections-v1"
    assert page["observed_at"] == service.observed_at == "2026-01-02T00:00:00Z"
    assert page["source_engine"] == "intelligence.inventory.FabricSqlInventoryQueryAdapter"
    assert page["source_table"] == (
        "inventory_os_observations_product_v1,inventory_resource_observations_product_v1"
    )
    empty_page = staged.list_resources(scope, offset=10)
    assert empty_page["resources"] == []
    assert empty_page["observed_at"] == page["observed_at"]
    with pytest.raises(InventoryQueryUnavailableError):
        staged.list_resources(scope.with_dimension("region", "west"))

    original_snapshot = service.snapshot
    service.snapshot = replace(original_snapshot, generation_id="newer-source")
    assert runtime._compare_inventory_product(None, scope, service)[1].reasons == ("generation",)
    with pytest.raises(InventoryQueryUnavailableError):
        staged.list_resources(scope)
    service.snapshot = replace(original_snapshot, query_version="different")
    assert runtime._compare_inventory_product(None, scope, service)[1].reasons == ("projection",)
    with pytest.raises(InventoryQueryUnavailableError):
        staged.list_resources(scope)
    service.snapshot = original_snapshot

    table = reader.contracts["inventory/os_observations"].table_name
    reader.connection.execute(f'UPDATE dbo."{table}" SET "machine_name" = ?', ("changed",))
    assert "projection" in compare_inventory_readers(local, sql, scope).reasons
    assert "projection" in runtime._compare_inventory_product(None, scope, service)[1].reasons
    with pytest.raises(InventoryQueryUnavailableError):
        staged.list_resources(scope)

    reader.connection.execute(f'UPDATE dbo."{table}" SET "machine_name" = ?', ("vm",))
    with monkeypatch.context() as broken_sql:
        def fail_query(*args, **kwargs):
            raise OSError("private SQL transport detail")

        broken_sql.setattr(reader, "query", fail_query)
        with pytest.raises(InventoryQueryUnavailableError):
            staged.list_resources(scope)

    generation = store.generation_path("source-1")
    (generation / "inventory/os_observations.jsonl").write_text("{}\n")
    with pytest.raises(InventoryQueryUnavailableError):
        staged.list_resources(scope)
    (generation / "manifest.json").write_text("{}")
    with pytest.raises(InventoryQueryUnavailableError, match="source metadata"):
        product.list_resources(scope)


def test_generation_can_be_pinned_across_calls_and_status_provider(inventory):
    active = ["gen-1"]
    reads = []
    status_calls = []

    def capture():
        reads.append(active[0])
        return active[0]

    def status(scope, generation):
        status_calls.append((scope, generation))
        return _availability()

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=capture,
        family_availability_provider=status,
    ).pin_generation()
    active[0] = "gen-2"
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    first = adapter.list_resources(scope, offset=0, limit=2)
    second = adapter.list_resources(scope, offset=2, limit=2)
    assert reads == ["gen-1"]
    assert first.generation_id == second.generation_id == "gen-1"
    assert first.total == second.total == 3
    assert len(first.resources) + len(second.resources) == 3
    assert first.family_availability == _availability()
    assert first.warnings == second.warnings == (
        "software inventory source is degraded; results may be incomplete.",
        "paas inventory source is unavailable; results may be incomplete.",
    )
    assert status_calls == [(scope, "gen-1"), (scope, "gen-1")]


def test_read_port_default_scan_uses_valid_sql_batch_size(inventory):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=lambda generation: generation == "gen-1",
    )
    batches = list(
        InventoryReadPort(adapter).scan_resources(
            Scope.from_mapping({"subscription": ["sub-a"]})
        )
    )
    assert len(batches) == 1
    assert batches[0].complete and batches[0].total == 3
    assert len(batches[0].resources) == 3


def test_scoped_containment_is_generation_pinned_and_batched(inventory):
    table = inventory.contracts["inventory/resource_observations"].table_name
    inventory.connection.executemany(
        f'INSERT INTO dbo."{table}" '
        '(product_generation_id, subscription_id, subscription_scope_key, resource_id, resource_group, '
        'family, resource_type, source_type) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        [
            ("gen-1", "sub-a", "sub-a", f"/resource/{index}", f"rg-{index:03d}",
             "paas", "microsoft.web/sites", "arg")
            for index in range(501)
        ],
    )
    captures = []
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory,
        active_generation_provider=lambda: captures.append("gen-1") or "gen-1",
        sql_generation_visibility_verifier=lambda generation: generation == "gen-1",
    )
    rows = InventoryReadPort(adapter).list_containment(
        Scope.from_mapping({"subscription": ["sub-a"]})
    )
    assert captures == ["gen-1"]
    assert len(rows) == 503
    assert rows[-1]["id"] == "/subscriptions/sub-a/resourcegroups/rg-500"
    assert all(row["id"].startswith("/subscriptions/sub-a") for row in rows)
    assert len(inventory.calls) == 2
    assert all(call[2] == 501 for call in inventory.calls)


def test_containment_requires_generation_visibility(inventory):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    with pytest.raises(InventoryQueryUnavailableError, match="visibility"):
        adapter.list_containment(Scope.unrestricted())
    assert not inventory.calls


@pytest.mark.parametrize(
    "malformation",
    ["missing", "extra", "wrong_family", "wrong_dataset", "negative", "bool", "missing_count",
     "empty_state", "null_state"],
)
def test_invalid_family_availability_is_not_silently_reported(inventory, malformation):
    availability = _availability()
    if malformation == "missing":
        del availability["software"]
    elif malformation == "extra":
        availability["other"] = {}
    elif malformation == "wrong_family":
        availability["os"]["family"] = "paas"
    elif malformation == "wrong_dataset":
        availability["os"]["logical_dataset"] = "inventory/resource_observations"
    elif malformation == "negative":
        availability["os"]["row_count"] = -1
    elif malformation == "bool":
        availability["os"]["row_count"] = True
    elif malformation == "missing_count":
        del availability["os"]["row_count"]
    elif malformation == "empty_state":
        availability["os"]["state"] = "  "
    else:
        availability["os"]["state"] = None
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        family_availability_provider=lambda _scope, _generation: availability,
    )
    with pytest.raises(InventoryQueryUnavailableError, match="family availability"):
        adapter.list_resources(Scope.unrestricted())


def test_invalid_requests_never_execute_sql(inventory):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: ""
    )
    scope = Scope.unrestricted()
    with pytest.raises(InventoryQueryUnavailableError):
        adapter.list_resources(scope)
    for offset, limit in ((-1, 1), (0, 0), (False, 1), (0, True), (0, 10001)):
        with pytest.raises(ValueError):
            adapter.list_resources(scope, offset=offset, limit=limit)
    with pytest.raises(TypeError):
        adapter.list_resources(None)
    assert not inventory.calls


def test_scope_and_generation_are_applied_before_filters(inventory):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    adapter.list_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), family="paas",
        resource_type="microsoft.web/sites",
    )
    for sql, params, _ in inventory.calls:
        assert len(re.findall(
            r"\[product_generation_id\] COLLATE Latin1_General_100_BIN2_UTF8 = \?", sql
        )) == 2
        assert sql.index("[product_generation_id]") < sql.index("FROM [scoped]")
        assert params[:4] == ("gen-1", "sub-a", "gen-1", "sub-a")
        assert (
            "[subscription_scope_key] COLLATE Latin1_General_100_BIN2_UTF8 IN (?)"
            in sql
        )
        assert "LOWER([resource_type] COLLATE Latin1_General_100_BIN2_UTF8)" in sql
        for alias in ("os", "resource"):
            assert (
                f"LOWER([{alias}].[resource_id] COLLATE Latin1_General_100_BIN2_UTF8)"
                in sql
            )
    adapter.get_resource(
        Scope.from_mapping({"subscription": ["sub-a"]}), "/subscriptions/sub-a/app"
    )
    lookup_sql = inventory.calls[-1][0]
    assert "LOWER([resource_id] COLLATE Latin1_General_100_BIN2_UTF8)" in lookup_sql
    assert "LOWER(? COLLATE Latin1_General_100_BIN2_UTF8)" in lookup_sql


def test_real_query_pages_past_ten_thousand_rows(inventory):
    table = inventory.contracts["inventory/os_observations"].table_name
    inventory.connection.executemany(
        f'INSERT INTO dbo."{table}" '
        '(product_generation_id, subscription_id, subscription_scope_key, resource_id, machine_name, '
        'source_type, environment, resource_group) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        [
            ("gen-1", "sub-a", "sub-a", f"/bulk/{index:05d}", "bulk", "azure_vm", "prod", "rg")
            for index in range(10_025)
        ],
    )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    page = adapter.list_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), offset=10_000, limit=3
    )
    assert page.total == 10_028 and page.has_more
    assert [row["resource_id"] for row in page.resources] == [
        "/bulk/10000", "/bulk/10001", "/bulk/10002"
    ]


def test_injection_shaped_scope_is_bound_and_does_not_broaden(inventory):
    subscription = "sub-a'; select 1 --"
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    page = adapter.list_resources(Scope.from_mapping({"subscription": [subscription]}))
    assert page.total == 0 and not page.resources
    for sql, parameters, _ in inventory.calls:
        assert subscription not in sql and subscription in parameters


def test_resource_relation_family_does_not_change_its_projection(inventory):
    inventory.insert(
        "inventory/resource_observations", product_generation_id="gen-1",
        subscription_id="sub-a", resource_id="/subscriptions/sub-a/resource",
        resource_group="rg", family="os", resource_type="custom/type",
        resource_name="resource", tenant_id="tenant", source_type="arg",
        provider_payload_json='{"source":"resource"}', tags_json="{}",
    )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    row = adapter.get_resource(
        Scope.from_mapping({"subscription": ["sub-a"]}),
        "/subscriptions/sub-a/resource",
    )
    assert row["family"] == "os"
    assert row["properties"] == {"source": "resource"}
    assert row["tenant_id"] == "tenant"


def test_vm_and_arc_overlap_is_deduplicated_without_losing_resource_only():
    reader = SqliteInventoryReader()
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    vm = "/subscriptions/sub-a/providers/microsoft.compute/virtualmachines/vm"
    arc = "/subscriptions/sub-a/providers/microsoft.hybridcompute/machines/arc"
    vm_only = "/subscriptions/sub-a/providers/microsoft.compute/virtualmachines/only"
    os_rows = [
        {
            "resource_id": resource_id, "machine_name": "machine",
            "source_type": source_type, "subscription_id": "sub-a",
            "resource_group": "rg", "environment": "prod", "observed_at": "2026-01-01",
            "source_status": "ready", "evidence": [],
        }
        for resource_id, source_type in ((vm, "azure_vm"), (arc, "arc"))
    ]
    resource_rows = [
        {
            "resource_id": resource_id, "resource_name": "resource",
            "resource_type": resource_type, "family": "paas", "tenant_id": "tenant",
            "subscription_id": "sub-a", "resource_group": "rg", "observed_at": "2026-01-01",
            "ingestion_run_id": "run", "source_type": "arg", "source_table": "Resources",
            "provider_payload_json": "{}", "tags_json": "{}", "provenance_json": "{}",
        }
        for resource_id, resource_type in (
            (vm, "microsoft.compute/virtualmachines"),
            (arc, "microsoft.hybridcompute/machines"),
            (vm_only, "microsoft.compute/virtualmachines"),
        )
    ]
    for row in os_rows:
        reader.insert(
            "inventory/os_observations", product_generation_id="gen-1",
            **{key: value for key, value in row.items() if key != "evidence"},
        )
    for row in resource_rows:
        reader.insert("inventory/resource_observations", product_generation_id="gen-1", **row)
    adapter = FabricSqlInventoryQueryAdapter(reader=reader, active_generation_provider=lambda: "gen-1")
    first = adapter.list_resources(scope, limit=2)
    second = adapter.list_resources(scope, offset=2, limit=20)
    rows = first.resources + second.resources
    assert first.total == second.total == 3
    assert [row["resource_id"] for row in rows].count(vm) == 1
    assert [row["resource_id"] for row in rows].count(arc) == 1
    assert adapter.get_resource(scope, vm)["family"] == "os"
    assert adapter.get_resource(scope, arc)["family"] == "os"
    assert adapter.get_resource(scope, vm_only)["family"] == "paas"
    assert adapter.list_resources(scope, family="paas").total == 1


def test_suppression_requires_same_generation_and_subscription(inventory):
    old_generation = "/subscriptions/sub-a/providers/microsoft.hybridcompute/machines/old"
    other_subscription = "/subscriptions/sub-a/providers/microsoft.compute/virtualmachines/other"
    for generation, subscription, resource_id, source in (
        ("gen-2", "sub-a", old_generation, "arc"),
        ("gen-1", "sub-b", other_subscription, "azure_vm"),
    ):
        inventory.insert(
            "inventory/os_observations", product_generation_id=generation,
            subscription_id=subscription, resource_id=resource_id, resource_group="rg",
            machine_name="machine", source_type=source, environment="prod",
        )
    for resource_id, resource_type in (
        (old_generation, "microsoft.hybridcompute/machines"),
        (other_subscription, "microsoft.compute/virtualmachines"),
    ):
        inventory.insert(
            "inventory/resource_observations", product_generation_id="gen-1",
            subscription_id="sub-a", resource_id=resource_id, resource_group="rg",
            resource_name="resource", resource_type=resource_type, family="paas",
            tenant_id="tenant", source_type="arg", provider_payload_json="{}", tags_json="{}",
        )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    for resource_id in (old_generation, other_subscription):
        assert adapter.get_resource(scope, resource_id)["family"] == "paas"
    wider = adapter.list_resources(
        Scope.from_mapping({"subscription": ["sub-a", "sub-b"]}), limit=20
    )
    assert any(
        row["resource_id"] == other_subscription and row["subscription_id"] == "sub-a"
        for row in wider.resources
    )


def test_non_ascii_deduplication_is_exact_not_collation_approximated(inventory):
    base = "/subscriptions/sub-a/providers/Microsoft.Compute/virtualMachines/"
    for name in ("résource", "Ä"):
        inventory.insert(
            "inventory/os_observations", product_generation_id="gen-1",
            subscription_id="sub-a", resource_id=base + name, resource_group="rg",
            machine_name="machine", source_type="azure_vm", environment="prod",
        )
    for name in ("résource", "ä"):
        inventory.insert(
            "inventory/resource_observations", product_generation_id="gen-1",
            subscription_id="sub-a", resource_id=base + name, resource_group="rg",
            resource_name="resource", resource_type="microsoft.compute/virtualmachines",
            family="paas", tenant_id="tenant", source_type="arg",
            provider_payload_json="{}", tags_json="{}",
        )
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    rows = adapter.list_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), limit=20
    ).resources
    assert sum(row["resource_id"] == base + "résource" for row in rows) == 1
    assert any(row["resource_id"] == base + "Ä" for row in rows)
    assert any(row["resource_id"] == base + "ä" for row in rows)


def test_resource_type_filter_rejects_non_ascii_casefold_ambiguity(inventory):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1"
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    before = len(inventory.calls)
    with pytest.raises(InventoryQueryUnavailableError, match="resource type"):
        adapter.list_resources(scope, resource_type="microsoft.web/ſites")
    assert len(inventory.calls) == before

    def insert(subscription, generation):
        inventory.insert(
            "inventory/resource_observations", product_generation_id=generation,
            subscription_id=subscription, resource_id=f"/subscriptions/{subscription}/unicode",
            resource_group="rg", resource_name="unicode", family="paas",
            resource_type="microsoft.web/ſites", tenant_id="tenant", source_type="arg",
            provider_payload_json="{}", tags_json="{}",
        )

    # Out-of-scope and other-generation types cannot block this request.
    insert("sub-b", "gen-1")
    insert("sub-a", "gen-2")
    assert adapter.list_resources(scope, resource_type="Microsoft.Web/Sites").total == 1
    insert("sub-a", "gen-1")
    assert adapter.list_resources(scope).total == 4
    before = len(inventory.calls)
    with pytest.raises(InventoryQueryUnavailableError, match="resource type"):
        adapter.list_resources(scope, resource_type="microsoft.web/sites")
    assert len(inventory.calls) == before + 1


def test_scan_pins_generation_and_scope_with_one_count(inventory):
    active = ["gen-1"]
    captures = []
    visibility_checks = []

    def capture():
        captures.append(active[0])
        return active[0]

    def verify(generation):
        visibility_checks.append(generation)
        return generation == "gen-1"

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=capture,
        sql_generation_visibility_verifier=verify,
    )
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    scan = adapter.scan_resources(scope, batch_size=2)
    assert captures == ["gen-1"]
    assert visibility_checks == ["gen-1"]
    scope.dimensions["subscription"] = frozenset({"sub-b"})
    first = next(scan)
    active[0] = "gen-2"
    rest = list(scan)
    batches = [first, *rest]
    assert all(isinstance(batch, InventoryScanBatch) for batch in batches)
    assert [batch.complete for batch in batches] == [False, True]
    assert all(batch.generation_id == "gen-1" and batch.total == 3 for batch in batches)
    assert [row["resource_id"] for batch in batches for row in batch.resources] == [
        "/subscriptions/sub-a/vm-a",
        "/subscriptions/sub-a/vm-b",
        "/subscriptions/sub-a/app",
    ]
    assert captures == ["gen-1"]
    assert visibility_checks == ["gen-1", "gen-1"]
    assert len(inventory.calls) == 3
    assert sum("COUNT_BIG" in sql for sql, _, _ in inventory.calls) == 1
    assert [params[-2:] for _, params, _ in inventory.calls[1:]] == [(0, 3), (2, 3)]
    assert all(max_rows == 3 for _, _, max_rows in inventory.calls[1:])
    assert all(params.count("gen-1") == 2 and "sub-b" not in params
               for _, params, _ in inventory.calls)


@pytest.mark.parametrize(
    ("subscription", "batch_size", "expected_total"),
    [("sub-a", 5, 3), ("sub-a", 3, 3), ("missing", 3, 0)],
)
def test_scan_short_exact_and_empty_terminal_batches(inventory, subscription, batch_size, expected_total):
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=lambda generation: generation == "gen-1",
    )
    batches = list(adapter.scan_resources(
        Scope.from_mapping({"subscription": [subscription]}), batch_size=batch_size
    ))
    assert len(batches) == 1
    assert batches[0].complete and batches[0].total == expected_total
    assert len(batches[0].resources) == expected_total
    assert len(inventory.calls) == 2
    assert inventory.calls[0][2] == 1 and inventory.calls[1][2] == batch_size + 1


@pytest.mark.parametrize(
    ("total", "pages", "first_emitted"),
    [
        (0, [[{"family": "os", "resource_id": "unexpected"}]], False),
        (1, [[]], False),
        (1, [[{"family": "os", "resource_id": "a"},
              {"family": "os", "resource_id": "b"}]], False),
        (3, [[{"family": "os", "resource_id": "a"},
              {"family": "os", "resource_id": "b"},
              {"family": "os", "resource_id": "c"}], []], True),
    ],
)
def test_scan_rejects_count_and_page_contradictions(total, pages, first_emitted):
    reader = ScriptedInventorySqlReader([[{"total_count": total}], *pages])
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader, active_generation_provider=lambda: "gen",
        sql_generation_visibility_verifier=lambda generation: generation == "gen",
    )
    scan = adapter.scan_resources(Scope.unrestricted(), batch_size=2)
    if first_emitted:
        assert not next(scan).complete
    with pytest.raises(InventoryQueryUnavailableError, match="captured count"):
        list(scan)


@pytest.mark.parametrize("count_row", [{}, {"total_count": None}, {"total_count": True},
                                        {"total_count": -1}])
def test_scan_rejects_unusable_exact_counts(count_row):
    reader = ScriptedInventorySqlReader([[count_row]])
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader, active_generation_provider=lambda: "gen",
        sql_generation_visibility_verifier=lambda generation: generation == "gen",
    )
    with pytest.raises(InventoryQueryUnavailableError, match="count"):
        list(adapter.scan_resources(Scope.unrestricted(), batch_size=2))
    assert len(reader.calls) == 1


def test_scan_rejects_invalid_scope_and_batch_before_capturing_generation(inventory):
    captures = []
    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: captures.append("gen") or "gen"
    )
    for batch_size in (0, -1, True, 513):
        with pytest.raises(ValueError):
            adapter.scan_resources(Scope.unrestricted(), batch_size=batch_size)
    with pytest.raises(InventoryQueryUnavailableError):
        adapter.scan_resources(Scope.from_mapping({"support_team": ["team"]}))
    assert not captures and not inventory.calls


@pytest.mark.parametrize("confirmation", [None, False, 1])
def test_scan_refuses_missing_or_nonaffirmative_visibility(inventory, confirmation):
    seen = []

    def verify(generation):
        seen.append(generation)
        return confirmation

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=verify if confirmation is not None else None,
    )
    with pytest.raises(InventoryQueryUnavailableError, match="visibility"):
        adapter.scan_resources(Scope.unrestricted())
    assert not inventory.calls
    assert seen == ([] if confirmation is None else ["gen-1"])


def test_scan_propagates_visibility_verifier_error(inventory):
    def verify(_generation):
        raise RuntimeError("visibility verification failed")

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=verify,
    )
    with pytest.raises(RuntimeError, match="verification failed"):
        adapter.scan_resources(Scope.unrestricted())
    assert not inventory.calls


def test_scan_does_not_complete_if_final_visibility_check_errors(inventory):
    checks = []

    def verify(generation):
        checks.append(generation)
        if len(checks) == 2:
            raise OSError("visibility unavailable")
        return True

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=verify,
    )
    scan = adapter.scan_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), batch_size=2
    )
    assert not next(scan).complete
    with pytest.raises(OSError, match="visibility unavailable"):
        list(scan)
    assert checks == ["gen-1", "gen-1"]


@pytest.mark.parametrize("subscription", ["sub-a", "missing"])
def test_scan_never_completes_when_visibility_is_lost(inventory, subscription):
    confirmations = iter((True, False))
    checked = []

    def verify(generation):
        checked.append(generation)
        return next(confirmations)

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: "gen-1",
        sql_generation_visibility_verifier=verify,
    )
    scan = adapter.scan_resources(
        Scope.from_mapping({"subscription": [subscription]}), batch_size=2
    )
    if subscription == "sub-a":
        assert not next(scan).complete
    with pytest.raises(InventoryQueryUnavailableError, match="visibility"):
        list(scan)
    assert checked == ["gen-1", "gen-1"]


def test_pin_generation_retains_scan_visibility_verifier(inventory):
    active = ["gen-1"]
    checks = []

    def verify(generation):
        checks.append(generation)
        return generation == "gen-1"

    adapter = FabricSqlInventoryQueryAdapter(
        reader=inventory, active_generation_provider=lambda: active[0],
        sql_generation_visibility_verifier=verify,
    ).pin_generation()
    active[0] = "gen-2"
    batches = list(adapter.scan_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), batch_size=2
    ))
    assert batches[-1].complete and all(batch.generation_id == "gen-1" for batch in batches)
    assert checks == ["gen-1", "gen-1"]
