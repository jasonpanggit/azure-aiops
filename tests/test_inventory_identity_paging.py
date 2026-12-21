"""Inventory identity consumers must capture all authorized rows exactly once."""

from __future__ import annotations

import pytest

from api.scope import Scope
from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from onboarding.agent_queries import ContextQueryService
from onboarding.config import ConnectorConfig
from onboarding.ingestion_service import IngestionService
from onboarding.inventory_read_adapter import InventoryReadAdapter

SCOPE = Scope.from_mapping({"subscription": ["sub-a"]})


def _service(count: int) -> InventoryService:
    return InventoryService({
        "generation_id": "generation-a",
        "resource_observations": [
            {
                "resource_id": f"/subscriptions/{subscription}/resource-{index:06d}",
                "resource_name": f"resource-{index:06d}",
                "subscription_id": subscription,
                "tenant_id": "tenant-a",
                "family": "paas",
                "resource_type": "microsoft.web/sites",
                "observed_at": "2026-10-16T01:16:10Z",
                "ingestion_run_id": "source-run",
                "query_version": "resource-observation-v1",
                "provider_payload_json": f'{{"nested":{{"sequence":{index}}}}}',
            }
            for subscription, size in (("sub-a", count), ("sub-b", 1))
            for index in range(size)
        ],
    })


@pytest.mark.parametrize("consumer", ["adapter", "ingestion"])
@pytest.mark.parametrize("count", [0, 1, 10_001])
def test_real_identity_consumers_capture_exact_authorized_total_in_one_scan(
    tmp_path, monkeypatch, consumer, count,
):
    service = _service(count)
    port = InventoryReadPort(service)
    original = service.resources
    calls = []

    def resources(scope, **kwargs):
        calls.append((scope, kwargs))
        return original(scope, **kwargs)

    monkeypatch.setattr(service, "resources", resources)
    if consumer == "adapter":
        result = InventoryReadAdapter(port).resources(SCOPE)
        ids = [row["resource_id"] for row in result]
    else:
        ingestion = IngestionService(
            ConnectorConfig(output_dir=tmp_path, subscriptions=("sub-a",)),
            inventory_read_port=port,
        )
        result = ingestion._identity_rows_from_inventory(["sub-a"])["resources"]
        ids = [row["id"] for row in result]
    assert len(result) == count
    assert set(ids) == {f"/subscriptions/sub-a/resource-{index:06d}" for index in range(count)}
    if count:
        assert result[-1]["properties"] == {"nested": {"sequence": count - 1}}
    # The scan pages through one authorized scope; every read is scope-bound.
    assert calls
    assert all(scope == SCOPE for scope, _ in calls)


def test_agent_query_returns_all_scoped_servers_beyond_old_ceiling():
    def resource_id(subscription, index):
        return (
            f"/subscriptions/{subscription}/resourceGroups/rg/providers/"
            f"Microsoft.Compute/virtualMachines/vm-{index:06d}"
        )

    observations = [
        {
            "resource_id": resource_id(subscription, index),
            "machine_name": f"vm-{index:06d}",
            "source_type": "azure_vm",
            "os_name": "Windows",
            "os_version": "Unknown",
            "subscription_id": subscription,
            "resource_group": "rg",
            "observed_at": "2026-08-26T06:00:00Z",
            "source_status": "ready",
            "evidence": [],
        }
        for subscription, count in (("sub-a", 10_001), ("sub-b", 1))
        for index in range(count)
    ]
    port = InventoryReadPort(InventoryService({"observations": observations}))
    service = ContextQueryService(inventory_adapter=InventoryReadAdapter(port), scope=SCOPE)

    answer = service.answer("show me all vms")

    assert answer["count"] == 10_001
    assert {row["id"] for row in answer["items"]} == {
        resource_id("sub-a", index) for index in range(10_001)
    }


@pytest.mark.parametrize("fault,message", [
    ("total", "total is invalid"),
    ("short", "ended before completion"),
    ("duplicate", "duplicate identities"),
    ("missing", "identity is invalid"),
])
def test_identity_snapshot_rejects_incomplete_or_ambiguous_results(fault, message):
    class BrokenPort:
        def scan_resources(self, scope, *, batch_size):
            assert scope == SCOPE
            rows = [{"resource_id": "a"}, {"resource_id": "b"}]
            total, complete = 2, True
            if fault == "total":
                total = None
            elif fault == "short":
                rows.pop()
                complete = False
            elif fault == "duplicate":
                rows[1] = {"resource_id": "A"}
            elif fault == "missing":
                rows[0] = {"resource_id": ""}
            yield InventoryScanBatch(rows, "generation-a", total, complete)

    with pytest.raises(InventoryQueryUnavailableError, match=message):
        InventoryReadAdapter(BrokenPort()).resources(SCOPE)


def test_identity_snapshot_requires_a_scan_capable_port():
    class PagedOnlyPort:
        def list_resources(self, scope, *, limit):
            raise AssertionError("a whole-snapshot page read must never be attempted")

    with pytest.raises(InventoryQueryUnavailableError, match="scan is unavailable"):
        InventoryReadAdapter(PagedOnlyPort()).resources(SCOPE)
