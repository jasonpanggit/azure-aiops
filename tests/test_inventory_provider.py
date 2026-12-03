from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from api.scope import Scope
from intelligence.inventory import InventoryService, MachineObservation
from intelligence.inventory.normalization import canonicalize_os, normalize_os_inventory
from intelligence.inventory.pipeline import InventoryPipeline
from intelligence.inventory.software_normalization import normalize_configuration_data
from intelligence.inventory.sources.arg import inventory_os_specs
from intelligence.lifecycle import EOLCatalog, LifecycleStatus
from onboarding.config import ConnectorConfig
from onboarding.monitor_logs import AzureMonitorLogsClient
from storage.datasets import DatasetStore

FIXTURE = Path(__file__).parent / "fixtures" / "mock_inventory_arg.json"
SOFTWARE_FIXTURE = Path(__file__).parent / "fixtures" / "mock_configurationdata.json"


def _scope(**kwargs: list[str]) -> Scope:
    return Scope.from_mapping(kwargs)


@pytest.fixture
def service() -> InventoryService:
    return InventoryService.from_fixture(
        FIXTURE,
        catalog=EOLCatalog.default(),
    )


def test_fixture_groups_native_and_arc_after_scope_filter(service: InventoryService) -> None:
    result = service.collection(_scope(subscription=["sub-a"]))

    groups = {row["key"]: row for row in result["data"]["groups"]}
    windows = groups["Windows Server|2019"]
    assert windows["machine_count"] == 2
    assert list(windows["source_types"]) == ["arc", "azure_vm"]
    assert "sub-b" not in json.dumps(result)
    assert result["data"]["source_status"]["azure_vm"]["row_count"] == 2


def test_detail_is_exact_resource_join_and_preserves_environment(service: InventoryService) -> None:
    result = service.detail("Windows Server|2019", _scope(subscription=["sub-a"]))

    assert result is not None
    assert [row["resource_id"] for row in result["data"]["machines"]] == [
        "/subscriptions/sub-a/resourceGroups/rg-prod/providers/Microsoft.Compute/virtualMachines/web-01",
        "/subscriptions/sub-a/resourceGroups/rg-prod/providers/Microsoft.HybridCompute/machines/shared-name",
    ]
    assert {row["source_type"] for row in result["data"]["machines"]} == {"azure_vm", "arc"}
    assert all(row["environment"] == "prod" for row in result["data"]["machines"])
    assert all(row["evidence"] for row in result["data"]["machines"])
    assert len({row["resource_id"] for row in result["data"]["machines"]}) == 2


def test_unknown_lifecycle_requires_review(service: InventoryService) -> None:
    result = service.detail("Windows Server|2099-preview", _scope(subscription=["sub-a"]))

    assert result is not None
    machine = result["data"]["machines"][0]
    assert machine["lifecycle_status"] == "Unknown"
    assert machine["support_end"] is None
    assert machine["review_required"] is True


def test_scope_is_applied_before_group_counts_and_pagination(service: InventoryService) -> None:
    result = service.collection(_scope(subscription=["sub-b"]), offset=0, limit=1)

    assert result["total"] == 1
    assert result["data"]["groups"][0]["machine_count"] == 1
    assert result["data"]["requested_scope"] == {"subscription": ["sub-b"]}


def test_source_failure_is_not_successful_empty(service: InventoryService) -> None:
    result = service.collection(Scope.unrestricted())

    assert result["data"]["source_status"]["arc"]["state"] == "partial"
    assert result["data"]["source_status"]["arc"]["error"]
    assert any("partial" in warning for warning in result["warnings"])


def test_fabric_inventory_payload_preserves_software_source_status() -> None:
    service = InventoryService(
        {
            "software_source_status": [
                {
                    "source_type": "logs",
                    "state": "partial",
                    "observed_at": "2026-11-02T14:32:23Z",
                    "query_version": "inventory-software-v1",
                    "error": "workspace query incomplete",
                    "workspace_count": 2,
                }
            ]
        }
    )

    result = service.software_collection(Scope.unrestricted())
    status = result["data"]["source_status"]["logs"]
    assert status["state"] == "partial"
    assert status["error"] == "workspace query incomplete"
    assert status["workspace_count"] == 2
    assert any("partial" in warning for warning in result["warnings"])


def test_empty_success_is_distinct_from_unavailable() -> None:
    empty = InventoryService(
        [
            {
                "resource_id": "vm-1",
                "machine_name": "vm-1",
                "source_type": "azure_vm",
                "os_name": "Windows Server",
                "os_version": "2019",
                "subscription_id": "sub-a",
                "resource_group": "rg",
                "environment": "prod",
                "observed_at": "2026-08-25T10:00:00Z",
                "source_status": "ready",
                "evidence": [],
            }
        ]
    )
    assert empty.source_status()["azure_vm"]["state"] == "ready"

    payload = {"source_status": {"azure_vm": {"state": "unavailable", "error": "timeout"}, "arc": "ready"}}
    unavailable = InventoryService.from_fixture(_write_payload(payload))
    assert unavailable.collection(Scope.unrestricted())["data"]["source_status"]["azure_vm"]["state"] == "unavailable"


def test_native_and_arc_queries_are_versioned_and_independent() -> None:
    specs = {spec.name: spec for spec in inventory_os_specs()}

    native = specs["inventory_native_vm_os"]
    arc = specs["inventory_arc_os"]
    assert native.version == "inventory-native-vm-os-v1"
    assert arc.version == "inventory-arc-os-v1"
    assert native.query != arc.query
    assert "imageVersion" in native.query
    assert "osVersion" in arc.query
    assert "| order by id asc" in native.query
    assert "| order by id asc" in arc.query


def test_generated_inventory_rows_preserve_source_identity_and_image_uncertainty(
    tmp_path: Path,
) -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    observations, statuses = normalize_os_inventory(
        {
            "inventory_native_vm_os": fixture["inventory_native_vm_os"],
            "inventory_arc_os": fixture["inventory_arc_os"],
        },
        "2026-08-25T10:00:00+00:00",
        run_id="inventory-run",
        requested_scope={"subscription": ["sub-a", "sub-b"]},
    )

    native = next(row for row in observations if row["source_type"] == "azure_vm")
    arc = next(row for row in observations if row["source_type"] == "arc")
    assert native["os_name"] == "Windows Server"
    assert native["os_version"] == "2019"
    assert native["image_sku"] == "2019-Datacenter"
    assert native["image_version"] == "latest"
    assert native["environment"] == "prod"
    assert arc["os_name"] == "Ubuntu"
    assert arc["os_version"] == "22.04 LTS"
    assert arc["environment"] == "prod"
    assert native["resource_id"].startswith("/subscriptions/sub-a/")
    assert native["evidence"][0]["query_version"] == "inventory-native-vm-os-v1"

    store = DatasetStore(tmp_path)
    store.publish(
        {
            "inventory/os_observations": observations,
            "inventory/source_status": statuses,
        },
        {},
        {"runId": "inventory-run", "status": "completed"},
    )
    loaded = InventoryService.from_store(store)
    assert loaded is not None
    result = loaded.detail("Windows Server|2019", Scope.from_mapping({"subscription": ["sub-a"]}))
    assert result is not None
    # Both the native VM (image SKU "2019-Datacenter") and the Arc machine
    # resolve to the same lifecycle group, so both sources appear in the detail.
    assert sorted(row["source_type"] for row in result["data"]["machines"]) == [
        "arc",
        "azure_vm",
    ]


def test_inventory_latest_state_deduplicates_by_exact_source_and_resource() -> None:
    payload = {
        "query_version": "inventory-os-v1",
        "observations": [
            {
                "id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
                "name": "vm",
                "type": "microsoft.compute/virtualMachines",
                "subscriptionId": "sub-a",
                "resourceGroup": "rg",
                "tags": {"ENV": "stage", "EnvironmentName": "prod"},
                "osName": "Windows",
                "osVersion": "2022",
                "observed_at": "2026-08-25T09:00:00Z",
            },
            {
                "id": "/SUBSCRIPTIONS/SUB-A/RESOURCEGROUPS/rg/providers/Microsoft.Compute/virtualMachines/vm",
                "name": "vm",
                "type": "microsoft.compute/virtualMachines",
                "subscriptionId": "sub-a",
                "resourceGroup": "rg",
                "tags": {"ENV": "stage", "EnvironmentName": "prod"},
                "osName": "Windows",
                "osVersion": "2025",
                "observed_at": "2026-08-25T10:00:00Z",
            },
        ],
    }
    service = InventoryService(payload)
    assert len(service.snapshot.observations) == 1
    row = service.snapshot.observations[0]
    assert row.os_version == "2025"
    assert row.environment == "stage"


def test_failed_inventory_family_remains_visible_without_erasing_other_family() -> None:
    observations, status_rows = normalize_os_inventory(
        {
            "inventory_native_vm_os": [
                {
                    "id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
                    "name": "vm",
                    "type": "microsoft.compute/virtualMachines",
                    "subscriptionId": "sub-a",
                    "resourceGroup": "rg",
                    "tags": {},
                    "osType": "Windows",
                }
            ],
            "inventory_arc_os": [
                {
                    "status": "failed",
                    "provider_status": "failed",
                    "error": "Arc query timed out",
                }
            ],
        },
        "2026-08-25T10:00:00+00:00",
        run_id="inventory-failure-run",
        requested_scope=None,
    )
    statuses = {row["source_type"]: row for row in status_rows}
    assert len(observations) == 1
    assert statuses["azure_vm"]["state"] == "ready"
    assert statuses["arc"]["state"] == "degraded"
    assert statuses["arc"]["error"] == "Arc query timed out"


def test_configuration_data_normalizes_and_exactly_joins_machine_context() -> None:
    machine_service = InventoryService.from_fixture(FIXTURE)
    rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    software = normalize_configuration_data(rows, machine_service.snapshot.observations)

    assert len(software) == 2
    seven_zip = next(row for row in software if row.software_name == "7-Zip")
    assert seven_zip.software_version == "19.00"
    assert seven_zip.raw_software_name == "7-Zip v19.00"
    assert seven_zip.join_status == "linked"
    assert seven_zip.environment == "prod"
    assert seven_zip.resource_group == "rg-prod"
    orphan = next(row for row in software if row.software_name == "Contoso Agent")
    assert orphan.join_status == "unlinked"
    assert orphan.source_type is None
    assert orphan.environment == "Unknown"
    assert orphan.resource_group == "Unknown"


def test_software_collection_and_exact_version_detail_are_scope_first() -> None:
    machine_service = InventoryService.from_fixture(FIXTURE)
    rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    payload["software_observations"] = [
        row.to_dict()
        for row in normalize_configuration_data(rows, machine_service.snapshot.observations)
    ]
    payload["software_source_status"] = {
        "logs": {
            "state": "ready",
            "observed_at": "2026-08-25T11:00:00Z",
            "query_version": "inventory-software-v1",
        }
    }
    service = InventoryService(payload)

    collection = service.software_collection(_scope(subscription=["sub-a"]))
    assert [group["key"] for group in collection["data"]["groups"]] == [
        "7-Zip|19.00",
        "Contoso Agent|4.2",
    ]
    detail = service.software_detail("7-Zip", "19.00", _scope(subscription=["sub-a"]))
    assert detail is not None
    assert detail["data"]["machines"][0]["resource_join_status"] == "linked"
    assert detail["data"]["machines"][0]["environment"] == "prod"
    assert service.software_detail("7-Zip", "18.00", _scope(subscription=["sub-a"])) is None


def test_software_latest_guard_handles_duplicates_case_changes_and_hostname_collisions() -> None:
    machine = {
        "id": "/subscriptions/sub-a/resourceGroups/rg-prod/providers/Microsoft.HybridCompute/machines/arc-01",
        "name": "shared-name",
        "type": "microsoft.hybridcompute/machines",
        "subscriptionId": "sub-a",
        "resourceGroup": "rg-prod",
        "tags": {"Environment": "stage"},
        "osName": "Ubuntu",
        "osVersion": "22.04",
        "observed_at": "2026-08-25T08:00:00Z",
    }
    rows = [
        {
            "ConfigDataType": "Software",
            "SoftwareName": "7-Zip 19.00",
            "CurrentVersion": "19.00",
            "Computer": "shared-name",
            "SourceComputerId": "arc-agent",
            "_ResourceId": machine["id"],
            "_SubscriptionId": "sub-a",
            "TimeGenerated": "2026-08-25T09:00:00Z",
        },
        {
            "ConfigDataType": "Software",
            "SoftwareName": "7-Zip v19.00",
            "CurrentVersion": "v19.00",
            "Computer": "shared-name",
            "SourceComputerId": "arc-agent",
            "_ResourceId": machine["id"].upper(),
            "_SubscriptionId": "sub-a",
            "TimeGenerated": "2026-08-25T10:00:00Z",
        },
        {
            "ConfigDataType": "Software",
            "SoftwareName": "7-Zip",
            "CurrentVersion": "18.00",
            "Computer": "shared-name",
            "SourceComputerId": "arc-agent",
            "_ResourceId": machine["id"],
            "_SubscriptionId": "sub-a",
            "TimeGenerated": "2026-08-25T07:00:00Z",
        },
        {
            "ConfigDataType": "Software",
            "SoftwareName": "7-Zip",
            "CurrentVersion": "19.00",
            "Computer": "shared-name",
            "SourceComputerId": "arc-agent",
            "_ResourceId": machine["id"],
            "_SubscriptionId": "sub-a",
            "TimeGenerated": "2026-08-25T10:00:00Z",
        },
        {
            "ConfigDataType": "Software",
            "SoftwareName": "Agent",
            "CurrentVersion": "1",
            "Computer": "shared-name",
            "SourceComputerId": "unlinked-a",
            "_SubscriptionId": "sub-a",
            "TimeGenerated": "2026-08-25T10:00:00Z",
        },
        {
            "ConfigDataType": "Software",
            "SoftwareName": "Agent",
            "CurrentVersion": "1",
            "Computer": "shared-name",
            "SourceComputerId": "unlinked-b",
            "_SubscriptionId": "sub-a",
            "TimeGenerated": "2026-08-25T10:00:00Z",
        },
    ]
    normalized_machine = MachineObservation.from_mapping(machine)
    normalized = normalize_configuration_data(rows, [normalized_machine])

    seven_zip = [row for row in normalized if row.software_name == "7-Zip"]
    agents = [row for row in normalized if row.software_name == "Agent"]
    assert len(seven_zip) == 1
    assert seven_zip[0].software_version == "19.00"
    assert seven_zip[0].source_type == "arc"
    assert seven_zip[0].subscription_id == "sub-a"
    assert seven_zip[0].resource_group == "rg-prod"
    assert seven_zip[0].environment == "stage"
    assert len(agents) == 2
    assert all(row.join_status == "unlinked" for row in agents)
    assert all(row.source_type is None and row.environment == "Unknown" for row in agents)


def test_software_logs_source_failure_is_distinct_from_empty_success() -> None:
    failed = InventoryService(
        {
            "software_observations": [],
            "software_source_status": {
                "logs": {"state": "degraded", "error": "Logs timeout", "row_count": 0}
            },
        }
    )
    failed_result = failed.software_collection(Scope.unrestricted())
    assert failed_result["data"]["groups"] == []
    assert failed_result["data"]["source_status"]["logs"]["state"] == "degraded"
    assert failed_result["warnings"]

    empty = InventoryService(
        {
            "software_observations": [],
            "software_source_status": {"logs": {"state": "ready", "row_count": 0}},
        }
    )
    empty_result = empty.software_collection(Scope.unrestricted())
    assert empty_result["data"]["source_status"]["logs"]["state"] == "ready"
    assert empty_result["warnings"] == []


class _InventorySource:
    def __init__(self, rows: list[dict], law_workspaces: list[dict] | None = None) -> None:
        self.rows = rows
        self.law_workspaces = law_workspaces or []

    def list_subscriptions(self) -> list[dict]:
        return [{"subscriptionId": "sub-a"}]

    def fetch(self, specs, subscription_ids: list[str]) -> dict[str, list[dict]]:
        rows = {
            "inventory_native_vm_os": self.rows,
            "inventory_log_analytics_workspaces": self.law_workspaces,
        }
        return {spec.name: list(rows.get(spec.name, [])) for spec in specs}


class _LogsSource:
    def __init__(self, results: dict[str, list[dict]] | None = None, failures: set[str] | None = None) -> None:
        self.results = results or {}
        self.failures = failures or set()
        self.calls: list[str] = []

    def query_configuration_data(self, workspace_id: str) -> list[dict]:
        self.calls.append(workspace_id)
        if workspace_id in self.failures:
            raise RuntimeError("workspace access denied")
        return self.results.get(workspace_id, [])


def _ingestion(
    tmp_path: Path,
    logs: _LogsSource,
    *,
    law_workspaces: list[dict] | None = None,
) -> InventoryPipeline:
    if law_workspaces is None:
        law_workspaces = [{"workspaceId": "workspace-1"}]
    inventory = json.loads(FIXTURE.read_text(encoding="utf-8"))["inventory_native_vm_os"]
    config = ConnectorConfig(
        output_dir=tmp_path,
        subscriptions=("sub-a",),
        connection_context={"connection_id": "connection-1"},
        cost_management_enabled=False,
    )
    return InventoryPipeline(
        config,
        source=_InventorySource(inventory[:1], law_workspaces),
        logs_client=logs,
        clock=lambda: datetime.fromisoformat("2026-08-25T12:00:00+00:00"),
    )


def test_discovered_workspace_publishes_software_in_the_active_generation(
    tmp_path: Path,
) -> None:
    logs_rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:2]
    logs = _LogsSource({"workspace-1": logs_rows})
    ingestion = _ingestion(tmp_path, logs)

    manifest = ingestion.refresh().manifest
    store = DatasetStore(tmp_path)
    software = store.read_dataset("inventory/software_observations")
    loaded = InventoryService.from_store(store)

    assert logs.calls == ["workspace-1"]
    assert manifest["datasets"]["inventory/software_observations"]["rowCount"] == 1
    assert len(software) == 1
    assert software[0]["environment"] == "prod"
    assert software[0]["resource_join_status"] == "linked"
    assert loaded is not None
    assert loaded.software_source_status()["logs"]["state"] == "ready"
    assert loaded.generation_id


def test_workspace_failures_retain_last_known_rows_and_mark_degraded(
    tmp_path: Path,
) -> None:
    logs_rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:1]
    first = _ingestion(tmp_path, _LogsSource({"workspace-1": logs_rows}))
    first.refresh()

    failed = _ingestion(
        tmp_path,
        _LogsSource(failures={"workspace-1"}),
    )
    failed.refresh()
    loaded = InventoryService.from_store(DatasetStore(tmp_path))

    assert loaded is not None
    assert len(loaded.snapshot.software_observations) == 1
    status = loaded.software_source_status()["logs"]
    assert status["state"] == "degraded"
    assert "access denied" in status["error"]


def test_product_publication_preserves_connection_software_after_source_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fabric.auth import FabricAuthConfig
    from fabric.config import FabricRuntimeConfig
    from fabric.product_publisher import FabricProductPublisher
    from intelligence.inventory.combine import (
        publish_combined_inventory_product,
        publish_combined_inventory_snapshot,
    )
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )

    connection_root = tmp_path / "connection"
    target_root = tmp_path / "combined"
    config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=target_root,
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_onelake_root=tmp_path / "lakehouse",
    )
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: config)
    software = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:1]
    _ingestion(connection_root, _LogsSource({"workspace-1": software})).refresh()

    def publish_current() -> tuple[dict, list[dict]]:
        manifest = publish_combined_inventory_snapshot(
            {"connection-1": connection_root}, target_root
        )
        result = publish_combined_inventory_product(
            target_root, "fabric.yaml", source_run_id=manifest["runId"]
        )
        publisher = FabricProductPublisher(
            DatasetStore(target_root),
            product_name="inventory",
            table_contracts=inventory_product_table_contracts(),
        )
        product = publisher.read_manifest(result["inventoryProduct"]["generationId"])
        table = next(
            table for table in product.tables
            if table.logical_name == "inventory/software_observations"
        )
        return manifest, publisher._read_table(table, product.product_generation_id).rows()

    _, previous = publish_current()
    assert len(previous) == 1
    _ingestion(connection_root, _LogsSource(failures={"workspace-1"})).refresh()
    manifest, retained = publish_current()
    assert [(row["resource_id"], row["canonical_identity"]) for row in retained] == [
        (row["resource_id"], row["canonical_identity"]) for row in previous
    ]
    assert all(row["product_generation_id"] == manifest["runId"] for row in retained)
    statuses = DatasetStore(target_root).read_dataset("inventory/software_source_status")
    assert statuses[0]["state"] == "degraded"


def test_missing_logs_columns_preserve_previous_software(tmp_path: Path) -> None:
    import httpx

    from onboarding.monitor_logs import AzureMonitorLogsClient

    logs_rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:1]
    _ingestion(tmp_path, _LogsSource({"workspace-1": logs_rows})).refresh()
    store = DatasetStore(tmp_path)
    previous = store.read_dataset("inventory/software_observations")

    class Credential:
        def get_token(self, scope):
            return type("Token", (), {"token": "test-token"})()

    def requester(method, url, **kwargs):
        return httpx.Response(
            200,
            json={"tables": [{"columns": [{"name": "TimeGenerated"}], "rows": []}]},
        )

    ingestion = _ingestion(tmp_path, _LogsSource())
    ingestion.logs_client = AzureMonitorLogsClient(Credential(), requester=requester)
    ingestion.refresh()
    assert store.read_dataset("inventory/software_observations") == previous
    status = store.read_dataset("inventory/software_source_status")[0]
    assert status["state"] == "degraded"
    assert "required columns" in status["error"]


def test_partial_software_refresh_retains_previous_snapshot_until_complete(
    tmp_path: Path,
) -> None:
    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    workspaces = [{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}]
    _ingestion(
        tmp_path,
        _LogsSource({"workspace-1": [fixture[0]], "workspace-2": [fixture[3]]}),
        law_workspaces=workspaces,
    ).refresh()
    store = DatasetStore(tmp_path)
    previous = store.read_dataset("inventory/software_observations")
    assert len(previous) == 2
    refreshed = {
        **fixture[0],
        "CurrentVersion": "20.00",
        "SoftwareName": "7-Zip 20.00",
        "TimeGenerated": "2026-08-26T10:00:00Z",
    }

    _ingestion(
        tmp_path,
        _LogsSource({"workspace-1": [refreshed]}, failures={"workspace-2"}),
        law_workspaces=workspaces,
    ).refresh()

    loaded = InventoryService.from_store(store)
    assert loaded is not None
    assert store.read_dataset("inventory/software_observations") == previous
    assert store.read_dataset("inventory/software_source_status")[0]["row_count"] == 1
    status = loaded.software_source_status()["logs"]
    assert status["state"] == "partial"
    assert status["row_count"] == 2
    assert status["observed_at"] == max(row["observed_at"] for row in previous)
    assert "workspace-2" in status["error"]

    _ingestion(
        tmp_path,
        _LogsSource({"workspace-1": [refreshed], "workspace-2": []}),
        law_workspaces=workspaces,
    ).refresh()
    recovered = InventoryService.from_store(store)
    assert recovered is not None
    assert [(row.software_name, row.software_version) for row in recovered.snapshot.software_observations] == [
        ("7-Zip", "20.00")
    ]
    assert recovered.software_source_status()["logs"]["state"] == "ready"


@pytest.mark.parametrize("recovery_has_rows", [False, True])
@pytest.mark.parametrize("same_staging", [False, True])
def test_partial_software_retains_fabric_with_or_without_staging_baseline(
    tmp_path: Path, recovery_has_rows: bool, same_staging: bool,
) -> None:
    from api.scope import Scope
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from intelligence.inventory.service import InventoryService
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    workspaces = [{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}]
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    delta = DeltaWriter()
    target = InventoryOneLakePublisher(onelake, delta_writer=delta)
    software_uri = onelake.table_uri("inventory", "software_observations")
    status_uri = onelake.table_uri("inventory", "software_source_status")

    first = _ingestion(
        tmp_path / "first",
        _LogsSource({"workspace-1": [fixture[0]], "workspace-2": [fixture[3]]}),
        law_workspaces=workspaces,
    )
    first.publisher = InventoryFabricPublisher(first.store, onelake=target)
    first.refresh()
    previous = delta.read(software_uri)
    previous_version = delta.version(software_uri)
    assert len(previous) == 2

    staging_root = tmp_path / ("first" if same_staging else "new-staging")
    partial = _ingestion(
        staging_root,
        _LogsSource({"workspace-1": [fixture[0]]}, failures={"workspace-2"}),
        law_workspaces=workspaces,
    )
    partial.publisher = InventoryFabricPublisher(partial.store, onelake=target)
    result = partial.refresh()

    assert delta.read(software_uri) == previous
    assert delta.version(software_uri) == previous_version + 1
    write = result.manifest["fabricTableWrites"]["inventory_software_observations"]
    assert write["skipped"] is True
    assert write["retained"] is True
    assert write["version"] == previous_version + 1
    status = delta.read(status_uri)[0]
    assert status["state"] == "partial"
    assert status["row_count"] == 1
    assert "retained" in status["error"].lower()
    assert "staged" in status["error"].lower()
    visible_status = InventoryService(
        {"software_observations": previous, "software_source_status": [status]}
    ).software_collection(Scope.unrestricted())["data"]["source_status"]["logs"]
    assert visible_status["row_count"] == 2

    refreshed = {
        **fixture[0],
        "CurrentVersion": "20.00",
        "SoftwareName": "7-Zip 20.00",
        "TimeGenerated": "2026-08-26T10:00:00Z",
    }
    recovered = _ingestion(
        staging_root,
        _LogsSource(
            {"workspace-1": [refreshed] if recovery_has_rows else [], "workspace-2": []}
        ),
        law_workspaces=workspaces,
    )
    recovered.publisher = InventoryFabricPublisher(recovered.store, onelake=target)
    recovered.refresh()

    software = delta.read(software_uri)
    assert [(row["software_name"], row["software_version"]) for row in software] == (
        [("7-Zip", "20.00")] if recovery_has_rows else []
    )
    assert delta.version(software_uri) > previous_version
    assert delta.read(status_uri)[0]["state"] == "ready"


def test_partial_software_can_bootstrap_fabric_without_a_prior_table(
    tmp_path: Path,
) -> None:
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    delta = DeltaWriter()
    ingestion = _ingestion(
        tmp_path / "staging",
        _LogsSource({"workspace-1": [fixture[0]]}, failures={"workspace-2"}),
        law_workspaces=[{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}],
    )
    ingestion.publisher = InventoryFabricPublisher(
        ingestion.store,
        onelake=InventoryOneLakePublisher(onelake, delta_writer=delta),
    )

    result = ingestion.refresh()

    assert len(delta.read(onelake.table_uri("inventory", "software_observations"))) == 1
    assert delta.read(onelake.table_uri("inventory", "software_source_status"))[0]["state"] == (
        "partial"
    )
    write = result.manifest["fabricTableWrites"]["inventory_software_observations"]
    assert write["skipped"] is False
    assert write.get("retained") is not True


def test_partial_software_retains_an_existing_empty_fabric_table(
    tmp_path: Path,
) -> None:
    from intelligence.inventory.fabric_contracts import contract_for_logical_name
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    delta = DeltaWriter()
    target = InventoryOneLakePublisher(onelake, delta_writer=delta)
    software_uri = onelake.table_uri("inventory", "software_observations")
    target.publish_table(contract_for_logical_name("inventory/software_observations"), [])
    version = delta.version(software_uri)
    ingestion = _ingestion(
        tmp_path / "staging",
        _LogsSource({"workspace-1": [fixture[0]]}, failures={"workspace-2"}),
        law_workspaces=[{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}],
    )
    ingestion.publisher = InventoryFabricPublisher(ingestion.store, onelake=target)

    result = ingestion.refresh()

    assert delta.read(software_uri) == []
    assert delta.version(software_uri) == version + 1
    assert result.manifest["fabricTableWrites"]["inventory_software_observations"]["retained"]
    status = delta.read(onelake.table_uri("inventory", "software_source_status"))[0]
    assert status["state"] == "partial"
    assert "retained" in status["error"].lower()


@pytest.mark.parametrize("status_kind", ["missing", "empty", "other-source"])
def test_missing_software_status_retains_fabric_and_reports_unavailable(
    tmp_path: Path, status_kind: str,
) -> None:
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    delta = DeltaWriter()
    target = InventoryOneLakePublisher(onelake, delta_writer=delta)
    software_uri = onelake.table_uri("inventory", "software_observations")
    ingestion = _ingestion(
        tmp_path / "staging",
        _LogsSource({"workspace-1": [fixture[0], fixture[3]]}),
        law_workspaces=[{"workspaceId": "workspace-1"}],
    )
    publisher = InventoryFabricPublisher(ingestion.store, onelake=target)
    ingestion.publisher = publisher
    ingestion.refresh()
    previous = delta.read(software_uri)
    version = delta.version(software_uri)
    datasets = {"inventory/software_observations": previous[:1]}
    if status_kind == "empty":
        datasets["inventory/software_source_status"] = []
    elif status_kind == "other-source":
        prior_status = delta.read(onelake.table_uri("inventory", "software_source_status"))[0]
        datasets["inventory/software_source_status"] = [
            {**prior_status, "source_type": "arc"}
        ]

    result = publisher.publish(datasets, persist_compatibility=False)

    assert delta.read(software_uri) == previous
    assert delta.version(software_uri) == version
    assert result["fabricTableWrites"]["inventory_software_observations"]["retained"]
    status = next(
        row for row in delta.read(onelake.table_uri("inventory", "software_source_status"))
        if row["source_type"] == "logs"
    )
    assert status["state"] == "unavailable"
    assert "missing" in status["error"].lower()
    assert "retained" in status["error"].lower()


def test_retained_fabric_software_marks_other_connections_stale(
    tmp_path: Path,
) -> None:
    from api.scope import Scope
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from intelligence.inventory.service import InventoryService
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    delta = DeltaWriter()
    target = InventoryOneLakePublisher(onelake, delta_writer=delta)
    software_uri = onelake.table_uri("inventory", "software_observations")
    status_uri = onelake.table_uri("inventory", "software_source_status")
    ingestion = _ingestion(
        tmp_path / "staging",
        _LogsSource({"workspace-1": [fixture[0], fixture[3]]}),
        law_workspaces=[{"workspaceId": "workspace-1"}],
    )
    publisher = InventoryFabricPublisher(ingestion.store, onelake=target)
    ingestion.publisher = publisher
    ingestion.refresh()
    previous = delta.read(software_uri)
    source_status = delta.read(status_uri)[0]
    statuses = [
        {
            **source_status,
            "state": "partial",
            "error": "workspace unavailable",
            "requested_scope": {"subscription": ["sub-a"], "subscription_connection": ["a"]},
        },
        {
            **source_status,
            "state": "ready",
            "requested_scope": {"subscription": ["sub-b"], "subscription_connection": ["b"]},
        },
    ]

    publisher.publish(
        {
            "inventory/software_source_status": statuses,
            "inventory/software_observations": [
                {
                    **previous[0],
                    "resource_id": previous[0]["resource_id"].upper(),
                    "canonical_identity": previous[0]["canonical_identity"].upper(),
                }
            ],
        },
        persist_compatibility=False,
    )

    assert delta.read(software_uri) == previous
    published_statuses = delta.read(status_uri)
    assert [row["state"] for row in published_statuses] == ["partial", "stale"]
    assert all("retained" in row["error"].lower() for row in published_statuses)
    assert statuses[1]["state"] == "ready"
    service = InventoryService(
        {"software_observations": previous, "software_source_status": published_statuses}
    )
    status_b = service.software_collection(Scope.from_mapping({"subscription": ["sub-b"]}))[
        "data"
    ]["source_status"]["logs"]
    assert status_b["state"] == "stale"


@pytest.mark.parametrize(
    "invalid_workspace",
    [{}, {"workspaceId": "  "}, {"workspaceId": 123}, {"workspaceId": "../other"}],
)
@pytest.mark.parametrize("new_rows", [True, False])
def test_missing_workspace_id_does_not_replace_previous_software(
    tmp_path: Path, invalid_workspace: dict, new_rows: bool
) -> None:
    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    _ingestion(
        tmp_path,
        _LogsSource({"workspace-1": [fixture[0]], "workspace-2": [fixture[3]]}),
        law_workspaces=[{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}],
    ).refresh()
    store = DatasetStore(tmp_path)
    previous = store.read_dataset("inventory/software_observations")
    logs = _LogsSource({"workspace-1": [fixture[0]] if new_rows else []})

    _ingestion(
        tmp_path,
        logs,
        law_workspaces=[{"workspaceId": "workspace-1"}, invalid_workspace],
    ).refresh()

    assert logs.calls == ["workspace-1"]
    assert store.read_dataset("inventory/software_observations") == previous
    status = store.read_dataset("inventory/software_source_status")[0]
    assert status["state"] == ("partial" if new_rows else "degraded")
    assert "workspace ID" in status["error"]


def test_only_invalid_workspace_ids_are_reported_without_querying(
    tmp_path: Path,
) -> None:
    logs = _LogsSource()
    _ingestion(tmp_path, logs, law_workspaces=[{}]).refresh()
    status = DatasetStore(tmp_path).read_dataset("inventory/software_source_status")[0]
    assert logs.calls == []
    assert status["state"] == "unavailable"
    assert "workspace ID" in status["error"]


def test_partial_software_refresh_rejects_a_different_scope(
    tmp_path: Path,
) -> None:
    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    _ingestion(tmp_path, _LogsSource({"workspace-1": [fixture[0]]})).refresh()
    store = DatasetStore(tmp_path)
    previous = store.read_dataset("inventory/software_observations")
    new_scope_row = {
        **fixture[0],
        "_ResourceId": fixture[0]["_ResourceId"].replace("sub-a", "sub-b"),
        "_SubscriptionId": "sub-b",
    }
    ingestion = _ingestion(
        tmp_path,
        _LogsSource({"workspace-1": [new_scope_row]}, failures={"workspace-2"}),
        law_workspaces=[{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}],
    )
    ingestion.config = replace(ingestion.config, subscriptions=("sub-b",))

    with pytest.raises(RuntimeError, match="scope changed"):
        ingestion.refresh()

    assert store.read_dataset("inventory/software_observations") == previous
    ingestion.logs_client = _LogsSource({"workspace-1": [new_scope_row], "workspace-2": []})
    ingestion.refresh()
    rows = store.read_dataset("inventory/software_observations")
    assert len(rows) == 1
    assert rows[0]["subscription_id"] == "sub-b"


def test_shared_workspace_software_is_limited_to_connection_subscriptions(
    tmp_path: Path,
) -> None:
    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    resource_scoped = {**fixture[3], "_SubscriptionId": ""}
    subscription_scoped = {**fixture[0], "_SubscriptionId": "SUB-A"}
    foreign_subscription = "00000000-0000-0000-0000-000000000002"
    foreign = {
        **fixture[3],
        "_ResourceId": fixture[3]["_ResourceId"].replace("sub-a", foreign_subscription),
        "_SubscriptionId": foreign_subscription,
        "SoftwareName": "Foreign software",
    }

    _ingestion(
        tmp_path, _LogsSource({"workspace-1": [resource_scoped, subscription_scoped, foreign]})
    ).refresh()

    store = DatasetStore(tmp_path)
    software = store.read_dataset("inventory/software_observations")
    assert {row["software_name"] for row in software} == {"7-Zip", "Contoso Agent"}
    assert store.read_dataset("inventory/software_source_status")[0]["state"] == "ready"


def test_shared_workspace_with_only_other_subscriptions_is_ready_empty(
    tmp_path: Path,
) -> None:
    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    _ingestion(tmp_path, _LogsSource({"workspace-1": [fixture[0]]})).refresh()
    foreign_subscription = "00000000-0000-0000-0000-000000000002"
    foreign = {
        **fixture[3],
        "_ResourceId": fixture[3]["_ResourceId"].replace("sub-a", foreign_subscription),
        "_SubscriptionId": foreign_subscription,
    }

    _ingestion(
        tmp_path,
        _LogsSource(
            {"workspace-1": [foreign, {**foreign, "_SubscriptionId": ""}, {**foreign, "_ResourceId": ""}]}
        ),
    ).refresh()

    store = DatasetStore(tmp_path)
    assert store.read_dataset("inventory/software_observations") == []
    assert store.read_dataset("inventory/software_source_status")[0]["state"] == "ready"


@pytest.mark.parametrize(
    "ambiguous_kind",
    [
        "missing",
        "conflicting",
        "conflicting-reversed",
        "invalid-subscription",
        "invalid-resource",
        "malformed-resource",
        "misplaced-subscription",
        "malformed-subscription",
        "malformed-resource-subscription",
    ],
)
@pytest.mark.parametrize("has_scoped_rows", [False, True])
def test_ambiguous_workspace_software_retains_previous_observations(
    tmp_path: Path, ambiguous_kind: str, has_scoped_rows: bool,
) -> None:
    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    _ingestion(tmp_path, _LogsSource({"workspace-1": [fixture[0], fixture[3]]})).refresh()
    store = DatasetStore(tmp_path)
    previous = store.read_dataset("inventory/software_observations")
    scope_fields = {
        "missing": {"_ResourceId": "", "_SubscriptionId": ""},
        "conflicting": {
            "_ResourceId": fixture[3]["_ResourceId"].replace("sub-a", "sub-b"),
            "_SubscriptionId": "sub-a",
        },
        "conflicting-reversed": {"_SubscriptionId": "sub-b"},
        "invalid-subscription": {"_SubscriptionId": 123},
        "invalid-resource": {"_ResourceId": []},
        "malformed-resource": {"_ResourceId": "not-an-arm-id"},
        "misplaced-subscription": {"_ResourceId": "/not-an-arm-id/subscriptions/sub-a/vm"},
        "malformed-subscription": {"_ResourceId": "", "_SubscriptionId": "not-a-subscription"},
        "malformed-resource-subscription": {
            "_ResourceId": "/subscriptions/not-a-subscription/vm",
            "_SubscriptionId": "",
        },
    }
    ambiguous = {**fixture[3], **scope_fields[ambiguous_kind]}

    current = [fixture[0], ambiguous] if has_scoped_rows else [ambiguous]
    _ingestion(tmp_path, _LogsSource({"workspace-1": current})).refresh()

    assert store.read_dataset("inventory/software_observations") == previous
    status = store.read_dataset("inventory/software_source_status")[0]
    assert status["state"] == ("partial" if has_scoped_rows else "degraded")
    assert status["row_count"] == int(has_scoped_rows)
    assert "subscription" in status["error"].lower()


@pytest.mark.parametrize("partial_status", [200, 206])
def test_partial_logs_response_preserves_inventory_snapshot(
    tmp_path: Path, partial_status: int
) -> None:
    fixture = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))
    workspaces = [{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}]
    _ingestion(
        tmp_path,
        _LogsSource({"workspace-1": [fixture[0]], "workspace-2": [fixture[3]]}),
        law_workspaces=workspaces,
    ).refresh()
    store = DatasetStore(tmp_path)
    previous = store.read_dataset("inventory/software_observations")

    def requester(_method: str, url: str, **_kwargs):
        is_partial = "workspace-2" in url
        row = fixture[3] if is_partial else fixture[0]
        payload = {
            "tables": [
                {
                    "columns": [{"name": name} for name in row],
                    "rows": [] if is_partial else [list(row.values())],
                }
            ]
        }
        if is_partial:
            if partial_status == 200:
                payload["error"] = {"code": "PartialError", "message": "private detail"}
            return httpx.Response(partial_status, json=payload)
        return httpx.Response(200, json=payload)

    credential = SimpleNamespace(get_token=lambda _scope: SimpleNamespace(token="test-token"))
    _ingestion(
        tmp_path,
        AzureMonitorLogsClient(credential, requester=requester),
        law_workspaces=workspaces,
    ).refresh()

    assert store.read_dataset("inventory/software_observations") == previous
    status = store.read_dataset("inventory/software_source_status")[0]
    assert status["state"] == "partial"
    assert "private detail" not in status["error"]


def test_successful_empty_workspace_replaces_previous_rows_as_ready_empty(
    tmp_path: Path,
) -> None:
    logs_rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:1]
    _ingestion(tmp_path, _LogsSource({"workspace-1": logs_rows})).refresh()
    _ingestion(tmp_path, _LogsSource({"workspace-1": []})).refresh()

    loaded = InventoryService.from_store(DatasetStore(tmp_path))
    assert loaded is not None
    assert loaded.snapshot.software_observations == ()
    assert loaded.software_source_status()["logs"]["state"] == "ready"
    assert loaded.software_source_status()["logs"]["row_count"] == 0


def test_multiple_discovered_workspaces_report_partial_without_browser_input(
    tmp_path: Path,
) -> None:
    logs = _LogsSource(
        {"workspace-1": json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:1]},
        failures={"workspace-2"},
    )
    ingestion = _ingestion(
        tmp_path,
        logs,
        law_workspaces=[{"workspaceId": "workspace-1"}, {"workspaceId": "workspace-2"}],
    )

    ingestion.refresh()
    loaded = InventoryService.from_store(DatasetStore(tmp_path))

    assert logs.calls == ["workspace-1", "workspace-2"]
    assert loaded is not None
    status = loaded.software_source_status()["logs"]
    assert status["state"] == "partial"
    assert status["workspace_count"] == 2
    assert status["row_count"] == 1
    assert len(loaded.snapshot.software_observations) == 1


def test_no_discovered_workspaces_is_unavailable_and_never_queries_arbitrary_id(
    tmp_path: Path,
) -> None:
    logs = _LogsSource({"attacker-workspace": json.loads(SOFTWARE_FIXTURE.read_text())})
    _ingestion(tmp_path, logs, law_workspaces=[]).refresh()
    loaded = InventoryService.from_store(DatasetStore(tmp_path))

    assert logs.calls == []
    assert loaded is not None
    status = loaded.software_source_status()["logs"]
    assert status["state"] == "unavailable"
    assert "for software inventory" in status["error"]
    assert loaded.snapshot.software_observations == ()


def test_dynamic_law_discovery_queries_arg_discovered_workspace(tmp_path: Path) -> None:
    logs_rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:1]
    logs = _LogsSource({"discovered-ws": logs_rows})
    ingestion = _ingestion(
        tmp_path,
        logs,
        law_workspaces=[{"workspaceId": "discovered-ws", "name": "law-a"}],
    )

    ingestion.refresh()
    loaded = InventoryService.from_store(DatasetStore(tmp_path))

    assert logs.calls == ["discovered-ws"]
    assert loaded is not None
    status = loaded.software_source_status()["logs"]
    assert status["state"] == "ready"
    assert status["workspace_count"] == 1


def test_discovered_workspaces_are_deduplicated(tmp_path: Path) -> None:
    logs_rows = json.loads(SOFTWARE_FIXTURE.read_text(encoding="utf-8"))[:1]
    logs = _LogsSource({"workspace-1": logs_rows, "discovered-ws": []})
    ingestion = _ingestion(
        tmp_path,
        logs,
        law_workspaces=[
            {"workspaceId": "discovered-ws"},
            {"workspaceId": "workspace-1"},
            {"workspaceId": "WORKSPACE-1"},
        ],
    )

    ingestion.refresh()
    loaded = InventoryService.from_store(DatasetStore(tmp_path))

    assert logs.calls == ["discovered-ws", "workspace-1"]
    assert loaded is not None
    assert loaded.software_source_status()["logs"]["workspace_count"] == 2


def _write_payload(payload: dict) -> str:
    path = Path("/tmp/inventory-empty-success-test.json")
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def test_narrative_aggregates_are_scoped_bounded_and_row_free() -> None:
    from api.scope import Scope

    service = InventoryService.from_fixture(FIXTURE)
    aggregates = service.narrative_aggregates(Scope.from_mapping({"subscription": ["sub-a"]}))

    assert aggregates["os_machine_count"] == 4
    assert all(group["machine_count"] <= 4 for group in aggregates["os_groups"])
    assert "machines" not in aggregates
    assert "software_rows" not in aggregates
    assert all("resource_id" not in group for group in aggregates["os_groups"])
    assert aggregates["source_status"]["arc"]["row_count"] == 2
    assert aggregates["os_source_status"]["arc"]["row_count"] == 2
    assert aggregates["software_source_status"]
    assert sum(aggregates["lifecycle_counts"].values()) == 4


def test_narrative_aggregate_limits_bound_group_payload() -> None:
    from intelligence.inventory.narrative import build_inventory_narrative

    rows = [
        {
            "id": f"/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-{index}",
            "name": f"vm-{index}",
            "type": "Microsoft.Compute/virtualMachines",
            "os_name": "OS",
            "os_version": str(index),
            "subscription_id": "sub-a",
            "resource_group": "rg",
            "environment": "prod",
            "observed_at": "2026-08-25T10:00:00Z",
        }
        for index in range(30)
    ]
    service = InventoryService(rows)
    aggregates = service.narrative_aggregates(
        Scope.from_mapping({"subscription": ["sub-a"]})
    )
    assert len(aggregates["os_groups"]) == 12
    assert aggregates["os_group_count"] == 30
    assert sum(aggregates["lifecycle_counts"].values()) == 30
    captured: dict[str, object] = {}

    class FakeNarrator:
        def answer(self, *, question: str, context: dict[str, object]):
            from operations.foundry_agent import AgentAnswer

            captured["context"] = context
            return AgentAnswer(text="Bounded.", agent_name="test")

    result = build_inventory_narrative(service, Scope.from_mapping({"subscription": ["sub-a"]}), FakeNarrator())
    context = captured["context"]
    assert isinstance(context, dict)
    assert len(context["facts"]["fact_items"]) <= 5
    assert context["aggregate_limits"]["max_os_groups"] == 12
    assert result["data"]["status"] == "narrated"


def test_unsupported_inventory_citation_is_not_rendered() -> None:
    from intelligence.inventory.narrative import _citations

    citations = _citations(
        [
            {"source_engine": "untrusted", "source_table": "secret/raw_rows", "timestamp": "now"},
            {"source_engine": "InventoryService", "source_table": "Resources", "timestamp": "now"},
        ]
    )

    assert len(citations) == 1
    assert citations[0]["source_table"] == "Resources"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Native VM: the OS is only discoverable from the marketplace image SKU.
        (
            {
                "os_type": "Windows",
                "image_publisher": "MicrosoftWindowsServer",
                "image_offer": "WindowsServer",
                "image_sku": "2016-datacenter-gensecond",
            },
            ("Windows Server", "2016"),
        ),
        # Arc: the agent reports a build number instead of a release year.
        (
            {
                "os_name": "windows",
                "os_version": "10.0.14393.9140",
                "os_type": "Windows Server 2016 Datacenter",
            },
            ("Windows Server", "2016"),
        ),
        ({"os_name": "Ubuntu", "os_version": "22.04"}, ("Ubuntu", "22.04 LTS")),
        (
            {
                "os_type": "Linux",
                "image_publisher": "Canonical",
                "image_offer": "0001-com-ubuntu-server-jammy",
                "image_sku": "22_04-lts-gen2",
            },
            ("Ubuntu", "22.04 LTS"),
        ),
        (
            {"os_name": "RHEL", "os_version": "8.9"},
            ("Red Hat Enterprise Linux", "8"),
        ),
    ],
)
def test_canonicalize_os_emits_lifecycle_catalog_keys(
    raw: dict[str, str], expected: tuple[str, str]
) -> None:
    """Normalization must emit the ``(product, version)`` pair the catalog is keyed on.

    Regression guard: the catalog lookup is an exact match, so emitting
    ``("Windows", "Windows Server 2016")`` silently degraded every machine to
    "EOL date needs review" even though the release was well known.
    """
    assert canonicalize_os(**raw) == expected

    product, version = expected
    classification = EOLCatalog.default().classify_product(
        product, version, now=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert classification.support_end is not None
    assert classification.status is not LifecycleStatus.UNKNOWN


def test_both_sources_for_one_machine_agree_on_lifecycle_group() -> None:
    """A VM seen as both a native VM and an Arc machine must land in one group."""
    native = canonicalize_os(
        os_type="Windows",
        image_publisher="MicrosoftWindowsServer",
        image_offer="WindowsServer",
        image_sku="2016-datacenter-gensecond",
    )
    arc = canonicalize_os(
        os_name="windows",
        os_version="10.0.14393.9140",
        os_type="Windows Server 2016 Datacenter",
    )
    assert native == arc
