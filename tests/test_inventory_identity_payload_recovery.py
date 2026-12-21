"""Identity payload regressions over current inventory scan fixtures."""

from __future__ import annotations

import json

import pytest
from inventory_harness import InventoryScanFixture, inventory_identity_rows
from inventory_query_scenario import SqliteInventorySqlReader, inventory_query_rows

from api.scope import Scope
from intelligence.inventory.fabric_contracts import (
    generation_qualified_inventory_contracts,
)
from intelligence.inventory.local_query_adapter import (
    BoundedLocalInventoryQueryAdapter,
    InventoryFallbackIncompleteError,
)
from intelligence.inventory.models import resource_payload_hash
from intelligence.inventory.normalization import normalize_paas_resources
from intelligence.inventory.payload_store import InventoryPayloadStore
from intelligence.inventory.product_reader import _generation_adapter
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from storage.onelake_documents import OneLakeDocumentStore


def _provider(name, resource_type):
    return {
        "id": f"/subscriptions/sub-a/resourceGroups/rg/providers/{resource_type}/{name}",
        "name": name,
        "type": resource_type,
        "tenantId": "tenant-a",
        "subscriptionId": "sub-a",
        "resourceGroup": "rg",
        "location": "east",
        "tags": {},
        "properties": {},
    }


@pytest.mark.parametrize("after_first_batch", [False, True])
def test_local_identity_scan_rejects_snapshot_change(after_first_batch):
    resources = [
        _provider(name, "microsoft.web/sites")
        for name in ("first", "second")
    ]
    service = InventoryService(
        {
            "generation_id": "gen-1",
            "resource_observations": normalize_paas_resources(
                resources, "2026-01-01", run_id="run"
            ),
        }
    )
    adapter = BoundedLocalInventoryQueryAdapter(service, max_rows=2)
    scan = adapter.scan_resources(Scope.unrestricted(), batch_size=1)
    if after_first_batch:
        assert not next(scan).complete
    service.snapshot = InventoryService({"generation_id": "gen-2"}).snapshot
    with pytest.raises(InventoryFallbackIncompleteError, match="snapshot changed"):
        next(scan)


@pytest.mark.parametrize("backend", ["sql", "local"])
def test_missing_provider_observation_aborts_identity_ingestion(backend):
    resource = _provider("vm", "microsoft.compute/virtualmachines")
    if backend == "sql":
        row = normalize_paas_resources([resource], "2026-01-01", run_id="run")[0]
        reader = SqliteInventorySqlReader({"gen-1": [row]})
        table = generation_qualified_inventory_contracts()[
            "inventory/resource_observations"
        ].table_name
        reader.connection.execute(f'DELETE FROM dbo."{table}"')
        port = FabricSqlInventoryQueryAdapter(
            reader=reader,
            active_generation_provider=lambda: "gen-1",
            sql_generation_visibility_verifier=lambda _generation: True,
        )
    else:
        observation = {
            "resource_id": resource["id"],
            "machine_name": "vm",
            "source_type": "azure_vm",
            "subscription_id": "sub-a",
            "resource_group": "rg",
            "observed_at": "2026-01-01",
            "source_status": "ready",
            "evidence": [],
        }
        service = InventoryService({"generation_id": "gen-1", "observations": [observation]})
        port = BoundedLocalInventoryQueryAdapter(service, max_rows=2)

    metadata = {}
    with pytest.raises(InventoryQueryUnavailableError, match="identity payload is incomplete"):
        inventory_identity_rows(port, ["sub-a"], metadata)
    assert metadata == {}


@pytest.mark.parametrize("field", ["tags", "properties"])
def test_missing_provider_fields_fail_before_normalization(field):
    resource = _provider("vm", "microsoft.compute/virtualmachines")
    del resource[field]
    with pytest.raises(ValueError, match="provider payload is incomplete"):
        normalize_paas_resources([resource], "2026-01-01", run_id="run")


@pytest.mark.parametrize("backend", ["sql", "local"])
def test_nullable_provider_values_survive_identity_scan(backend):
    resource = {
        "id": "/subscriptions/sub-a/resourceGroups/rg/providers/microsoft.compute/virtualmachines/vm",
        "name": "vm",
        "type": "microsoft.compute/virtualmachines",
        "tenantId": "tenant-a",
        "subscriptionId": "sub-a",
        "resourceGroup": "rg",
        "location": "east",
        "tags": None,
        "properties": None,
    }
    row = normalize_paas_resources([resource], "2026-01-01", run_id="run")[0]
    if backend == "sql":
        port = InventoryScanFixture({"gen-1": [row]}).port
    else:
        observation = {
            "resource_id": resource["id"],
            "machine_name": "vm",
            "source_type": "azure_vm",
            "subscription_id": "sub-a",
            "resource_group": "rg",
            "environment": "prod",
            "observed_at": "2026-01-01",
            "source_status": "ready",
            "evidence": [],
        }
        service = InventoryService(
            {
                "generation_id": "gen-1",
                "observations": [observation],
                "resource_observations": [row],
            }
        )
        port = BoundedLocalInventoryQueryAdapter(service, max_rows=2)

    result = inventory_identity_rows(port, [row["subscription_id"]])["resources"][0]
    assert result["tags"] is None
    assert result["properties"] is None


@pytest.mark.parametrize("field", ["tags", "properties"])
def test_missing_provider_fields_fail_identity_ingestion(field):
    row = {
        "resource_id": "/subscriptions/sub-a/resourceGroups/rg/providers/microsoft.web/sites/app",
        "resource_name": "app",
        "resource_type": "microsoft.web/sites",
        "tenant_id": "tenant-a",
        "subscription_id": "sub-a",
        "resource_group": "rg",
        "location": "east",
        "tags": {},
        "properties": {},
    }
    del row[field]

    class IncompleteScan:
        def scan_resources(self, scope, *, batch_size):
            yield InventoryScanBatch([row], "gen-1", 1, True)

    with pytest.raises(
        InventoryQueryUnavailableError, match="identity payload is incomplete"
    ):
        inventory_identity_rows(IncompleteScan(), ["sub-a"])


@pytest.mark.parametrize("tamper", ["none", "sidecar", "provider"])
def test_sql_identity_scan_recovers_oversized_provider_payload_by_digest(
    tmp_path, monkeypatch, tamper
):
    payload = json.dumps({"text": "文字" * 5000}, ensure_ascii=False)
    row = {**inventory_query_rows()[0], "provider_payload_json": payload}
    fixture = InventoryScanFixture({"gen-1": [row]})
    table = generation_qualified_inventory_contracts()[
        "inventory/resource_observations"
    ].table_name
    fixture.reader.connection.execute(
        f'UPDATE dbo."{table}" SET provider_payload_json = ? WHERE resource_id = ?',
        ("{}", row["resource_id"]),
    )
    digest = resource_payload_hash(row["tags_json"], payload)
    OneLakeDocumentStore(tmp_path).create_only(
        f"payloads/{digest}.json",
        {
            "tags_json": row["tags_json"],
            "provider_payload_json": "{}" if tamper == "sidecar" else payload,
        },
    )
    requested: list[str] = []
    read = InventoryPayloadStore.read

    def tracked_read(self, digest):
        requested.append(digest)
        if tamper == "provider":
            return row["tags_json"], "{}"
        return read(self, digest)

    monkeypatch.setattr(InventoryPayloadStore, "read", tracked_read)
    adapter = _generation_adapter(
        fixture.reader,
        "gen-1",
        verifier=lambda _: True,
        product_root=tmp_path,
        availability=lambda _scope, _generation: {},
    )
    port = InventoryReadPort(adapter)
    if tamper != "none":
        with pytest.raises(InventoryQueryUnavailableError):
            inventory_identity_rows(port, [row["subscription_id"]])
    else:
        result = inventory_identity_rows(port, [row["subscription_id"]])
        assert result["resources"][0]["properties"] == json.loads(payload)
    assert requested == [digest]
