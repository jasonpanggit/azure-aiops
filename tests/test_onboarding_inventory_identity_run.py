"""Inventory-backed identity skips ARG acquisition and records scan provenance."""

import json
from dataclasses import replace

import pytest
from test_ontology_inventory_coverage import (
    CONNECTION,
    NOW,
    TypedSource,
    _service,
    _validate,
)

from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from onboarding.inventory_coverage import InventoryCoverageError


class RecordingSource(TypedSource):
    def __init__(self, *, failure="", missing=""):
        super().__init__(lambda: NOW, failure=failure, missing=missing)
        self.requested = []

    def fetch(self, specs, subscriptions):
        self.requested.append([spec.name for spec in specs])
        return super().fetch(specs, subscriptions)


class InventoryPort:
    def __init__(self, batches):
        self.batches = batches

    def scan_resources(self, scope, *, batch_size):
        assert scope.values("subscription") == {"sub-1"}
        yield from self.batches


def _vm():
    return {
        "family": "os",
        "resource_id": "/subscriptions/sub-1/resourceGroups/rg/providers/microsoft.compute/virtualmachines/vm",
        "resource_name": "vm",
        "resource_type": "microsoft.compute/virtualmachines",
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "resource_group": "rg",
        "location": "east",
        "tags": {"owner": "ops"},
        "properties": {"nested": {"values": [1, {"ok": True}]}},
    }


def test_inventory_run_skips_arg_identity_and_publishes_truthful_scan(tmp_path):
    source = RecordingSource(failure="resources")
    empty_group = {
        "id": "/subscriptions/sub-1/resourceGroups/empty-rg",
        "name": "empty-rg",
        "type": "microsoft.resources/subscriptions/resourcegroups",
        "tenantId": "tenant-1",
        "subscriptionId": "sub-1",
        "resourceGroup": "empty-rg",
        "location": "westus",
        "tags": {"owner": "empty-team"},
        "properties": {"provisioningState": "Succeeded"},
    }
    source.payload["resource_containers"].append(empty_group)
    service = _service(tmp_path / "inventory", source, lambda: NOW)
    service.config = replace(service.config, identity_source="inventory")
    service.inventory_read_port = InventoryPort([
        InventoryScanBatch([_vm()], "product-generation", 1, True),
    ])

    manifest = service.run()
    assert "resources" not in source.requested[0]
    assert "resource_containers" in source.requested[0]
    assert "resource_changes" in source.requested[0]
    proof = manifest["ontologyInventory"]
    assert proof["identity_source"] == "inventory"
    queries = {query["query_name"]: query for query in proof["queries"]}
    assert "resources" not in queries
    assert queries["resource_containers"]["status"] == "complete"
    assert proof["identity_scan"] == {
        "source": "inventory_scan",
        "generation_id": "product-generation",
        "scope": {"subscription": ["sub-1"]},
        "row_count": 1,
        "complete": True,
    }
    vm = service.store.read_dataset("entities/VirtualMachine")[0]
    assert vm["properties"] == _vm()["properties"]
    assert vm["tags"] == _vm()["tags"]
    assert vm["sourceSystem"] == "arg:Resources"
    groups = service.store.read_dataset("entities/ResourceGroup")
    group = next(row for row in groups if row["name"] == "empty-rg")
    assert group["tenantId"] == "tenant-1"
    assert group["tags"] == empty_group["tags"] and group["location"] == "westus"
    subscription = service.store.read_dataset("entities/Subscription")[0]
    assert subscription["displayName"] == "Contoso Production"
    assert subscription["state"] == "Enabled"
    assert subscription["tags"] == {"CostCentre": "CC-100"}
    arg_source = RecordingSource()
    arg_source.payload["resource_containers"].append(empty_group)
    arg_service = _service(tmp_path / "arg-comparison", arg_source, lambda: NOW)
    arg_service.run()
    for kind in ("Subscription", "ResourceGroup"):
        assert service.store.read_dataset(f"entities/{kind}") == arg_service.store.read_dataset(
            f"entities/{kind}"
        )
    statuses = service.store.read_dataset("situations/source_status")
    assert not any(row["source_family"] == "resources" for row in statuses)
    container_status = next(row for row in statuses if row["source_family"] == "resource_containers")
    assert container_status["completeness"] == "complete"
    container_rows = [
        json.loads(row["payload_json"])
        for row in service.store.read_dataset("exposure/source_partition_rows")
        if row["query_name"] == "resource_containers"
    ]
    assert sorted(container_rows, key=lambda row: row["id"]) == sorted(
        source.payload["resource_containers"], key=lambda row: row["id"]
    )
    status = next(row for row in statuses if row["source_family"] == "inventory_identity_scan")
    assert status["scan_generation_id"] == "product-generation"
    assert status["freshness"] == status["quality"] == "unknown"
    datasets = {
        name: service.store.read_dataset(name)
        for name in (
            "situations/source_status", "exposure/source_partition_rows", "entities/CostActual"
        )
    }
    with pytest.raises(InventoryCoverageError, match="scope_or_generation_conflict"):
        _validate(manifest, datasets)

    service.inventory_read_port = InventoryPort([
        InventoryScanBatch([_vm()], "product-generation", 2, False),
    ])
    with pytest.raises(InventoryQueryUnavailableError, match="ended before completion"):
        service.run()
    assert service.state.load()["lastRunId"] == manifest["runId"]
    assert service.store.current_generation() == str(service.store.generation_path(manifest["runId"]))


def test_arg_only_coverage_still_requires_identity_query(tmp_path):
    service = _service(tmp_path / "arg", RecordingSource(missing="resources"), lambda: NOW)
    manifest = service.run()
    datasets = {
        name: service.store.read_dataset(name)
        for name in (
            "situations/source_status", "exposure/source_partition_rows", "entities/CostActual"
        )
    }
    assert manifest["ontologyInventory"]["identity_source"] == "arg"
    assert CONNECTION.subscription_id == "sub-1"
    with pytest.raises(InventoryCoverageError, match="inventory_query_unavailable:resources"):
        _validate(manifest, datasets)


def test_failed_container_acquisition_is_not_replaced_by_derived_rows(tmp_path):
    source = RecordingSource(failure="resource_containers")
    service = _service(tmp_path / "inventory", source, lambda: NOW)
    service.config = replace(service.config, identity_source="inventory")
    service.inventory_read_port = InventoryPort([
        InventoryScanBatch([_vm()], "product-generation", 1, True),
    ])
    manifest = service.run()
    queries = {item["query_name"]: item for item in manifest["ontologyInventory"]["queries"]}
    assert queries["resource_containers"]["status"] == "failed"
    status = next(
        row for row in service.store.read_dataset("situations/source_status")
        if row["source_family"] == "resource_containers"
    )
    assert status["completeness"] == "unavailable"
    assert service.store.read_dataset("entities/ResourceGroup") == []


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": "other-tenant"},
        {"subscription_id": "other-subscription"},
        {"resource_id": "/subscriptions/other-subscription/resourceGroups/rg/providers/type/vm"},
    ],
)
def test_inventory_run_rejects_out_of_scope_identity(tmp_path, change):
    service = _service(tmp_path / "inventory", RecordingSource(), lambda: NOW)
    service.config = replace(service.config, identity_source="inventory")
    service.inventory_read_port = InventoryPort([
        InventoryScanBatch([{**_vm(), **change}], "product-generation", 1, True),
    ])
    with pytest.raises(InventoryQueryUnavailableError, match="outside scope"):
        service.run()
    assert service.store.current_generation() is None
