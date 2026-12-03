from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory.local_query_adapter import (
    BoundedLocalInventoryQueryAdapter,
    InventoryFallbackIncompleteError,
)
from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    InventoryResourcePage,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from onboarding.service import SubscriptionOnboardingService
from storage.datasets import DatasetStore

TOKEN = "inventory-read-port-token"


def _service() -> InventoryService:
    return InventoryService(
        {
            "observations": [
                {
                    "resource_id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
                    "machine_name": "vm",
                    "source_type": "azure_vm",
                    "os_name": "Windows",
                    "os_version": "Unknown",
                    "subscription_id": "sub-a",
                    "resource_group": "rg",
                    "environment": "prod",
                    "observed_at": "2026-08-26T06:00:00Z",
                    "source_status": "ready",
                    "evidence": [],
                },
                {
                    "resource_id": "/subscriptions/sub-b/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-b",
                    "machine_name": "vm-b",
                    "source_type": "azure_vm",
                    "os_name": "Windows",
                    "os_version": "Unknown",
                    "subscription_id": "sub-b",
                    "resource_group": "rg",
                    "environment": "prod",
                    "observed_at": "2026-08-26T06:00:00Z",
                    "source_status": "ready",
                    "evidence": [],
                },
            ],
            "resource_observations": [
                {
                    "tenant_id": "tenant-a",
                    "subscription_id": "sub-a",
                    "resource_id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Web/sites/app",
                    "timestamp": "2026-08-26T06:00:00Z",
                    "change_version": "v1",
                    "ingestion_run_id": "run-1",
                    "resource_name": "app",
                    "resource_type": "microsoft.web/sites",
                    "resource_group": "rg",
                    "location": "australiaeast",
                    "family": "paas",
                    "sku": "P1v3",
                    "tier": "PremiumV3",
                    "runtime": "PYTHON|3.11",
                    "provisioning_state": "Running",
                    "os_name": "",
                    "os_version": "",
                    "source_type": "arg",
                    "source_table": "Resources",
                    "observed_at": "2026-08-26T06:00:00Z",
                    "query_version": "resource-observation-v1",
                    "provider_payload_json": "{\"secret\":\"internal\"}",
                    "tags_json": "{}",
                    "provenance_json": "{}",
                }
            ],
            "software_source_status": {"logs": {"state": "degraded", "error": "timeout"}},
        }
    )


def test_read_port_scope_family_type_and_lookup_semantics() -> None:
    port = InventoryReadPort(_service())
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    listed = port.list_resources(scope)
    narrowed = port.list_resources(scope, family="paas", resource_type="microsoft.web/sites")
    absent = port.get_resource(scope, "missing")
    out_of_scope = port.get_resource(
        scope,
        "/subscriptions/sub-b/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-b",
    )

    assert {row["family"] for row in listed["resources"]} == {"os", "paas"}
    assert [row["resource_name"] for row in narrowed["resources"]] == ["app"]
    assert absent is None
    assert out_of_scope is None
    assert listed["family_availability"]["software"]["state"] == "degraded"


def test_local_read_port_refuses_results_above_configured_bound() -> None:
    port = InventoryReadPort(_service(), local_max_rows=1)
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    with pytest.raises(InventoryFallbackIncompleteError):
        port.list_resources(scope, family="paas")
    with pytest.raises(InventoryFallbackIncompleteError):
        port.get_resource(scope, "missing")
    with pytest.raises(InventoryFallbackIncompleteError):
        port.list_containment(scope)


def test_local_read_port_deduplicates_only_overlapping_vm_resources() -> None:
    resource_id = "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm"
    resource = {
        "tenant_id": "tenant",
        "subscription_id": "sub-a",
        "resource_id": resource_id.upper(),
        "resource_name": "vm",
        "resource_type": "microsoft.compute/virtualmachines",
        "resource_group": "rg",
        "family": "os",
        "ingestion_run_id": "run",
        "observed_at": "2026-01-01",
    }
    service = InventoryService(
        {
            "observations": [
                {
                    "resource_id": resource_id,
                    "machine_name": "vm",
                    "source_type": "azure_vm",
                    "subscription_id": "sub-a",
                    "resource_group": "rg",
                    "observed_at": "2026-01-01",
                    "source_status": "ready",
                }
            ],
            "resource_observations": [
                resource,
                {**resource, "resource_id": "/subscriptions/sub-a/vm-only"},
            ],
        }
    )
    result = InventoryReadPort(service).list_resources(Scope.from_mapping({"subscription": ["sub-a"]}))
    assert result["total"] == 2
    assert {row["resource_id"] for row in result["resources"]} == {
        resource_id,
        "/subscriptions/sub-a/vm-only",
    }


def test_local_scan_is_bounded_complete_and_refuses_truncation(monkeypatch) -> None:
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    batches = list(InventoryReadPort(_service()).scan_resources(scope, batch_size=1))
    assert [len(batch.resources) for batch in batches] == [1, 1]
    assert [batch.complete for batch in batches] == [False, True]
    assert {batch.total for batch in batches} == {2}
    assert len({batch.generation_id for batch in batches}) == 1

    empty = list(
        InventoryReadPort(_service()).scan_resources(
            Scope.from_mapping({"subscription": ["missing"]}), batch_size=1
        )
    )
    assert len(empty) == 1 and empty[0].complete and empty[0].total == 0
    with pytest.raises(InventoryFallbackIncompleteError):
        list(InventoryReadPort(_service(), local_max_rows=1).scan_resources(scope))

    service = _service()
    resources = service.resources

    def replace_snapshot(*args, **kwargs):
        result = resources(*args, **kwargs)
        service.snapshot = _service().snapshot
        return result

    monkeypatch.setattr(service, "resources", replace_snapshot)
    with pytest.raises(InventoryFallbackIncompleteError, match="snapshot changed"):
        list(InventoryReadPort(service).scan_resources(scope))


def test_local_page_reports_its_snapshot_generation() -> None:
    service = InventoryService({"generation_id": "source-generation-1"})
    adapter = BoundedLocalInventoryQueryAdapter(service, max_rows=10)
    scope = Scope.unrestricted()

    assert adapter.list_resources(scope).generation_id == "source-generation-1"
    assert next(adapter.scan_resources(scope)).generation_id == "source-generation-1"


def test_pinned_local_reader_rejects_replaced_or_unidentified_snapshot() -> None:
    service = InventoryService({"generation_id": "source-generation-1"})
    pinned = BoundedLocalInventoryQueryAdapter(service, max_rows=10).pin_generation()
    scope = Scope.unrestricted()

    assert pinned.list_resources(scope).generation_id == "source-generation-1"
    service.snapshot = InventoryService({"generation_id": "source-generation-2"}).snapshot
    with pytest.raises(InventoryFallbackIncompleteError, match="snapshot changed"):
        pinned.list_resources(scope)
    with pytest.raises(InventoryFallbackIncompleteError, match="snapshot changed"):
        pinned.pin_generation()

    unidentified = BoundedLocalInventoryQueryAdapter(_service(), max_rows=10)
    with pytest.raises(InventoryFallbackIncompleteError, match="generation is unavailable"):
        unidentified.pin_generation()


def test_local_source_proof_requires_an_integrity_verified_store(tmp_path: Path) -> None:
    store = DatasetStore(tmp_path)
    store.publish(
        {
            "inventory/os_observations": [{
                "resource_id": "/subscriptions/sub-a/vm",
                "subscription_id": "sub-a",
                "source_type": "azure_vm",
                "machine_name": "vm",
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
    ordinary = InventoryService.from_store(store)
    verified = InventoryService.from_verified_store(
        store, "source-1", max_total_bytes=1_000_000
    )
    assert ordinary is not None and verified is not None
    with pytest.raises(InventoryFallbackIncompleteError, match="source is not verified"):
        BoundedLocalInventoryQueryAdapter(ordinary, max_rows=10).pin_generation().source_generation()
    pinned = BoundedLocalInventoryQueryAdapter(verified, max_rows=10).pin_generation()
    assert pinned.source_generation() == "source-1"
    verified.snapshot = ordinary.snapshot
    with pytest.raises(InventoryFallbackIncompleteError, match="not pinned"):
        pinned.source_generation()

    generation = store.generation_path("source-1")
    assert generation is not None
    (Path(generation) / "inventory/os_observations.jsonl").write_text("{}\n")
    with pytest.raises(ValueError, match="integrity|hash"):
        InventoryService.from_verified_store(store, "source-1", max_total_bytes=1_000_000)


def test_local_store_loader_reads_one_captured_generation(tmp_path: Path, monkeypatch) -> None:
    store = DatasetStore(tmp_path)
    for generation in ("first", "second"):
        store.publish(
            {"inventory/os_observations": [{
                "resource_id": f"/subscriptions/sub-a/{generation}",
                "subscription_id": "sub-a",
                "source_type": "azure_vm",
                "machine_name": generation,
                "resource_group": "rg",
                "observed_at": "2026-01-01T00:00:00Z",
            }]},
            {},
            {"runId": generation, "status": "completed"},
        )
    first = store.generation_path("first")
    second = store.generation_path("second")
    captured = []

    def changing_pointer():
        captured.append(True)
        return str(first if len(captured) == 1 else second)

    monkeypatch.setattr(store, "current_generation", changing_pointer)
    service = InventoryService.from_store(store)

    assert service is not None
    assert service.snapshot.generation_id == "first"
    assert [row.resource_id for row in service.snapshot.observations] == [
        "/subscriptions/sub-a/first"
    ]
    assert len(captured) == 1


def test_local_store_does_not_read_legacy_alias_when_canonical_resources_exist(
    tmp_path: Path,
) -> None:
    store = DatasetStore(tmp_path)
    store.publish(
        {
            "inventory/resource_observations": [{
                "resource_id": "/subscriptions/sub-a/app",
                "family": "paas",
                "subscription_id": "sub-a",
                "observed_at": "2026-01-01T00:00:00Z",
                "ingestion_run_id": "source-1",
            }],
            "inventory_resource_observations": [],
        },
        {},
        {"runId": "source-1", "status": "completed"},
    )
    generation = store.generation_path("source-1")
    assert generation is not None
    (Path(generation) / "inventory_resource_observations.jsonl").write_text("invalid\n")
    service = InventoryService.from_store(store)
    assert service is not None
    assert service.snapshot.resource_observations[0].resource_id == "/subscriptions/sub-a/app"


def test_verified_source_requires_complete_bounded_inventory(tmp_path: Path) -> None:
    store = DatasetStore(tmp_path)
    store.publish(
        {"inventory/os_observations": []},
        {},
        {"runId": "incomplete", "status": "completed"},
    )
    with pytest.raises(ValueError, match="required declarations are missing"):
        InventoryService.from_verified_store(store, "incomplete", max_total_bytes=1_000_000)

    store.publish(
        {
            "inventory/os_observations": [],
            "inventory/source_status": [],
            "inventory/software_observations": [],
            "inventory/software_source_status": [],
            "inventory/resource_observations": [],
            "inventory_resource_observations": [{"legacy_only": "ignored"}],
        },
        {},
        {"runId": "empty", "status": "completed"},
    )
    service = InventoryService.from_verified_store(store, "empty", max_total_bytes=1_000_000)
    assert not service.snapshot.resource_observations
    assert BoundedLocalInventoryQueryAdapter(service, max_rows=1).pin_generation().source_generation() == "empty"
    with pytest.raises(ValueError, match="limit|budget|exceed"):
        InventoryService.from_verified_store(store, "empty", max_total_bytes=1)


@pytest.mark.parametrize("operation", ["list", "lookup", "containment"])
def test_local_reads_reject_a_snapshot_changed_during_projection(
    monkeypatch, operation: str
) -> None:
    service = _service()
    resources = service.resources

    def replace_snapshot(*args, **kwargs):
        result = resources(*args, **kwargs)
        service.snapshot = _service().snapshot
        return result

    monkeypatch.setattr(service, "resources", replace_snapshot)
    adapter = BoundedLocalInventoryQueryAdapter(service, max_rows=10)
    scope = Scope.unrestricted()
    with pytest.raises(InventoryFallbackIncompleteError, match="snapshot changed"):
        if operation == "list":
            adapter.list_resources(scope)
        elif operation == "lookup":
            adapter.get_resource(scope, "missing")
        else:
            adapter.list_containment(scope)


def test_read_port_refuses_unknown_family_availability() -> None:
    class UnavailableStatusAdapter:
        def list_resources(self, scope, **kwargs):
            return InventoryResourcePage([], 0, "generation", False)

        def get_resource(self, scope, resource_id):
            return None

        def scan_resources(self, scope, *, batch_size=1000):
            return iter(())

    with pytest.raises(InventoryQueryUnavailableError, match="family availability"):
        InventoryReadPort(UnavailableStatusAdapter()).list_resources(Scope.unrestricted())


def test_api_cross_family_route_matches_read_port(tmp_path: Path) -> None:
    service = _service()
    context = ApiContext(
        authenticator=StaticTokenAuthenticator(
            {TOKEN: Principal(subject="operator@example.com", grants=(Grant("admin"),))}
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        onboarding=SubscriptionOnboardingService(tmp_path / "onboarding"),
        inventory_provider=lambda: service,
    )
    response = TestClient(create_app(context), raise_server_exceptions=False).get(
        "/api/v1/inventory/resources",
        params={"subscription": "sub-a", "limit": 100},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["resources"] == InventoryReadPort(service).list_resources(
        Scope.from_mapping({"subscription": ["sub-a"]}), limit=100
    )["resources"]


def test_list_containment_returns_strict_parent_chain() -> None:
    port = InventoryReadPort(_service())
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    rows = port.list_containment(scope)

    by_id = {row["id"]: row for row in rows}
    subscription_id = "/subscriptions/sub-a"
    rg_id = "/subscriptions/sub-a/resourcegroups/rg"
    assert subscription_id in by_id
    assert by_id[subscription_id]["kind"] == "subscription"
    assert by_id[subscription_id]["parent_id"] is None
    assert rg_id in by_id
    assert by_id[rg_id]["kind"] == "resource_group"
    assert by_id[rg_id]["parent_id"] == subscription_id


def test_list_containment_requires_scope() -> None:
    port = InventoryReadPort(_service())
    try:
        port.list_containment(None)
    except TypeError:
        pass
    else:
        raise AssertionError("list_containment(None) should raise TypeError")


def test_get_resource_includes_containment_sub_object() -> None:
    port = InventoryReadPort(_service())
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    resolved = port.get_resource(
        scope,
        "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Web/sites/app",
    )

    assert resolved is not None
    containment = resolved["containment"]
    assert containment["subscription_id"] == "/subscriptions/sub-a"
    assert containment["resource_group_id"] == "/subscriptions/sub-a/resourcegroups/rg"
    assert containment["management_group_id"] is None


def test_get_resource_without_resource_group_resolves_subscription_only_containment() -> None:
    service = InventoryService(
        {
            "observations": [],
            "resource_observations": [
                {
                    "tenant_id": "tenant-a",
                    "subscription_id": "sub-a",
                    "resource_id": "/subscriptions/sub-a/providers/Microsoft.Resources/deployments/dep",
                    "timestamp": "2026-08-26T06:00:00Z",
                    "change_version": "v1",
                    "ingestion_run_id": "run-1",
                    "resource_name": "dep",
                    "resource_type": "microsoft.resources/deployments",
                    "resource_group": "",
                    "location": "australiaeast",
                    "family": "paas",
                    "sku": "",
                    "tier": "",
                    "runtime": "",
                    "provisioning_state": "Succeeded",
                    "os_name": "",
                    "os_version": "",
                    "source_type": "arg",
                    "source_table": "Resources",
                    "observed_at": "2026-08-26T06:00:00Z",
                    "query_version": "resource-observation-v1",
                    "provider_payload_json": "{}",
                    "tags_json": "{}",
                    "provenance_json": "{}",
                }
            ],
        }
    )
    port = InventoryReadPort(service)
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    resolved = port.get_resource(
        scope,
        "/subscriptions/sub-a/providers/Microsoft.Resources/deployments/dep",
    )

    assert resolved is not None
    containment = resolved["containment"]
    assert containment["subscription_id"] == "/subscriptions/sub-a"
    assert containment["resource_group_id"] is None


def test_guard_no_direct_inventory_dataset_reads_outside_inventory() -> None:
    offenders: list[str] = []
    for path in Path("src").rglob("*.py"):
        if "src/intelligence/inventory/" in str(path):
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"read_dataset\(\s*['\"]inventory/", text):
            offenders.append(str(path))
    assert offenders == []


def test_guard_aiops_has_no_inventory_lifecycle_ownership_symbols() -> None:
    allowed = {"src/onboarding/cli.py"}
    patterns = re.compile(
        r"_fetch_software_inventory|normalize_configuration_data|_inventory_specs|"
        r"inventory/(os|software|resource)_observations|inventory_source_status|"
        r"inventory_software|inventory_resource|inventory_os"
    )
    offenders = []
    for path in Path("src/onboarding").rglob("*.py"):
        if str(path) in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        if patterns.search(text):
            offenders.append(str(path))
    assert offenders == []
