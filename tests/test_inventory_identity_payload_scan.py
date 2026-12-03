"""Provider-backed identity scans retain machine payloads and fail closed."""

import pytest
from test_inventory_product_query_new import SqliteInventoryReader

from api.scope import Scope
from intelligence.inventory.local_query_adapter import (
    BoundedLocalInventoryQueryAdapter,
    InventoryFallbackIncompleteError,
)
from intelligence.inventory.models import resource_payload_hash
from intelligence.inventory.normalization import normalize_paas_resources
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
)
from intelligence.inventory.service import InventoryService
from onboarding.ingestion_service import IngestionService


def _provider(kind, name, subscription="sub-a"):
    return {
        "id": f"/subscriptions/{subscription}/resourceGroups/rg/providers/{kind}/{name}",
        "name": name,
        "type": kind,
        "tenantId": "tenant",
        "subscriptionId": subscription,
        "resourceGroup": "rg",
        "location": "east",
        "tags": {"owner": "team"},
        "properties": {"nested": {"disks": [1, {"encrypted": True}]}},
    }


def _os(row):
    return {
        "resource_id": row["id"], "machine_name": row["name"],
        "source_type": "arc" if "hybridcompute" in row["type"] else "azure_vm",
        "subscription_id": row["subscriptionId"], "resource_group": "rg",
        "environment": "prod", "observed_at": "2026-01-01",
        "source_status": "ready", "evidence": [],
    }


def _ingest(adapter):
    service = IngestionService.__new__(IngestionService)
    service.inventory_read_port = adapter
    return service._identity_rows_from_inventory(["sub-a"])


@pytest.mark.parametrize("backend", ["sql", "local"])
def test_scan_prefers_provider_payload_without_changing_list_projection(backend):
    vm = _provider("microsoft.compute/virtualmachines", "vm")
    arc = _provider("microsoft.hybridcompute/machines", "arc")
    app = _provider("microsoft.web/sites", "app")
    excluded = _provider("microsoft.compute/virtualmachines", "other", "sub-b")
    provider_rows = normalize_paas_resources(
        [vm, arc, app, excluded], "2026-01-01", run_id="run"
    )
    os_rows = [_os(vm), _os(arc), _os(excluded)]
    if backend == "sql":
        reader = SqliteInventoryReader()
        for row in os_rows:
            reader.insert("inventory/os_observations", product_generation_id="g1",
                          **{k: v for k, v in row.items() if k != "evidence"})
        for row in provider_rows:
            reader.insert("inventory/resource_observations", product_generation_id="g1", **row)
        adapter = FabricSqlInventoryQueryAdapter(
            reader=reader, active_generation_provider=lambda: "g1",
            sql_generation_visibility_verifier=lambda generation: generation == "g1",
        )
    else:
        service = InventoryService({
            "generation_id": "g1", "observations": os_rows,
            "resource_observations": provider_rows,
        })
        adapter = BoundedLocalInventoryQueryAdapter(service, max_rows=3)
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    # The local list cap applies to physical rows; allow its legacy projection.
    if backend == "local":
        adapter = BoundedLocalInventoryQueryAdapter(service, max_rows=5)
    assert "properties" not in adapter.get_resource(scope, vm["id"])
    if backend == "local":
        adapter = BoundedLocalInventoryQueryAdapter(service, max_rows=3)
    batches = list(adapter.scan_resources(scope, batch_size=2))
    rows = [row for batch in batches for row in batch.resources]
    assert len(rows) == 3 and batches[-1].complete
    assert {batch.generation_id for batch in batches} == {"g1"}
    for source in (vm, arc, app):
        result = next(row for row in rows if row["resource_id"] == source["id"])
        assert result["tenant_id"] == "tenant"
        assert result["tags"] == source["tags"]
        assert result["properties"] == source["properties"]
    translated = _ingest(adapter)["resources"]
    assert next(row for row in translated if row["id"] == vm["id"])["properties"] == vm["properties"]
    assert next(row for row in translated if row["id"] == arc["id"])["tags"] == arc["tags"]


@pytest.mark.parametrize("backend", ["sql", "local"])
def test_missing_provider_observation_is_not_published(backend):
    vm = _provider("microsoft.compute/virtualmachines", "vm")
    if backend == "sql":
        reader = SqliteInventoryReader()
        reader.insert("inventory/os_observations", product_generation_id="g1",
                      **{k: v for k, v in _os(vm).items() if k != "evidence"})
        adapter = FabricSqlInventoryQueryAdapter(
            reader=reader, active_generation_provider=lambda: "g1",
            sql_generation_visibility_verifier=lambda generation: True,
        )
    else:
        adapter = BoundedLocalInventoryQueryAdapter(
            InventoryService({"generation_id": "g1", "observations": [_os(vm)]}), max_rows=10
        )
    with pytest.raises(InventoryQueryUnavailableError, match="identity payload is incomplete"):
        _ingest(adapter)


@pytest.mark.parametrize("field", ["tags", "properties"])
def test_missing_provider_fields_fail_before_normalization(field):
    row = _provider("microsoft.compute/virtualmachines", "vm")
    del row[field]
    with pytest.raises(ValueError, match="provider payload is incomplete"):
        normalize_paas_resources([row], "2026-01-01", run_id="run")


@pytest.mark.parametrize("backend", ["sql", "local"])
def test_nullable_provider_values_are_preserved_by_scan(backend):
    row = _provider("microsoft.compute/virtualmachines", "vm")
    row["tags"] = row["properties"] = None
    observation = normalize_paas_resources([row], "2026-01-01", run_id="run")[0]
    if backend == "sql":
        reader = SqliteInventoryReader()
        reader.insert("inventory/os_observations", product_generation_id="g1",
                      **{k: v for k, v in _os(row).items() if k != "evidence"})
        reader.insert("inventory/resource_observations", product_generation_id="g1", **observation)
        adapter = FabricSqlInventoryQueryAdapter(
            reader=reader, active_generation_provider=lambda: "g1",
            sql_generation_visibility_verifier=lambda generation: True,
        )
    else:
        adapter = BoundedLocalInventoryQueryAdapter(
            InventoryService({
                "generation_id": "g1", "observations": [_os(row)],
                "resource_observations": [observation],
            }),
            max_rows=2,
        )
    result = _ingest(adapter)["resources"][0]
    assert result["tags"] is None and result["properties"] is None


def test_vm_scan_recovers_oversized_provider_payload_by_digest():
    vm = _provider("microsoft.compute/virtualmachines", "vm")
    vm["properties"] = {"text": "文字" * 5000}
    row = normalize_paas_resources([vm], "2026-01-01", run_id="run")[0]
    tags, properties = row["tags_json"], row["provider_payload_json"]
    digest = resource_payload_hash(tags, properties)
    reader = SqliteInventoryReader()
    reader.insert("inventory/os_observations", product_generation_id="g1",
                  **{k: v for k, v in _os(vm).items() if k != "evidence"})
    reader.insert("inventory/resource_observations", product_generation_id="g1",
                  **{**row, "provider_payload_json": "{}", "resource_payload_hash": digest})
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader, active_generation_provider=lambda: "g1",
        sql_generation_visibility_verifier=lambda generation: True,
        resource_payload_provider=lambda requested: (tags, properties) if requested == digest else ("", ""),
    )
    assert _ingest(adapter)["resources"][0]["properties"] == vm["properties"]


def test_local_scan_handles_25001_machines_with_provider_overlaps():
    rows = [_provider("microsoft.compute/virtualmachines", str(i)) for i in range(25_001)]
    observations = normalize_paas_resources(rows, "2026-01-01", run_id="run")
    adapter = BoundedLocalInventoryQueryAdapter(
        InventoryService({
            "generation_id": "g1", "observations": [_os(row) for row in rows],
            "resource_observations": observations,
        }),
        max_rows=25_001,
    )
    batches = list(adapter.scan_resources(Scope.from_mapping({"subscription": ["sub-a"]})))
    assert sum(len(batch.resources) for batch in batches) == 25_001
    assert batches[-1].total == 25_001 and batches[-1].complete
    assert all("properties" in row for batch in batches for row in batch.resources)


@pytest.mark.parametrize("after_first_batch", [False, True])
def test_local_scan_fails_when_snapshot_changes(after_first_batch):
    rows = [_provider("microsoft.web/sites", str(i)) for i in range(2)]
    service = InventoryService({
        "generation_id": "g1",
        "resource_observations": normalize_paas_resources(rows, "2026-01-01", run_id="run"),
    })
    adapter = BoundedLocalInventoryQueryAdapter(service, max_rows=2)
    scan = adapter.scan_resources(Scope.unrestricted(), batch_size=1)
    if after_first_batch:
        assert not next(scan).complete
    service.snapshot = InventoryService({"generation_id": "g2"}).snapshot
    with pytest.raises(InventoryFallbackIncompleteError, match="snapshot changed"):
        next(scan)
