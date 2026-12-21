"""Unit tests for :class:`ResourceHealthService`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from intelligence.health.service import (
    ResourceHealthNotFound,
    ResourceHealthService,
    _cpu_status,
)


def _connection(connection_id="conn-1", subscription_id="sub-1", is_active=True):
    return SimpleNamespace(
        connection_id=connection_id, subscription_id=subscription_id, is_active=is_active
    )


class _FakeMetricsClient:
    def __init__(self, readings: dict[str, dict[str, float]] | None = None, error=None):
        self.readings = readings or {}
        self.error = error

    def query_resource_metrics(
        self,
        resource_id: str,
        *,
        metric_names: tuple[str, ...] | None = None,
    ) -> dict:
        if self.error is not None:
            raise self.error
        if metric_names is not None:
            assert set(metric_names) == {
                "CpuPercentage",
                "MemoryPercentage",
                "RxBytes",
                "TxBytes",
            }
        return self.readings


def _vm_row(name="vm-1", resource_type="microsoft.compute/virtualmachines"):
    return {
        "id": f"/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/{name}",
        "name": name,
        "type": resource_type,
        "subscriptionId": "sub-1",
        "resourceGroup": "rg",
    }


def _inventory_vm_row(
    name="vm-1",
    *,
    resource_id="/subscriptions/Sub-1/resourceGroups/Rg/providers/Microsoft.Compute/virtualMachines/Vm-1",
    resource_type="microsoft.compute/virtualmachines",
    subscription_id="sub-1",
):
    return {
        "resource_id": resource_id,
        "resource_name": name,
        "resource_type": resource_type,
        "subscription_id": subscription_id,
        "resource_group": "Rg",
    }


def test_snapshot_resource_normalizes_inventory_row_without_listing_resources():
    connection = _connection(subscription_id="sub-1")
    canonical_id = (
        "/subscriptions/Sub-1/resourceGroups/Rg/providers/"
        "Microsoft.Compute/virtualMachines/Vm-1"
    )
    queried: list[str] = []

    class _CaptureMetricsClient:
        def query_resource_metrics(self, resource_id: str) -> dict:
            queried.append(resource_id)
            return {"Percentage CPU": {"value": 42.0}}

    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: pytest.fail(
            "single-resource health must not list resources"
        ),
        metrics_client_factory=lambda _conn: _CaptureMetricsClient(),
    )

    snapshot = service.snapshot_resource(
        _inventory_vm_row(resource_id=canonical_id),
        subscription_ids=["sub-1"],
    )

    assert queried == [canonical_id]
    resource = snapshot.resources[0]
    assert resource.resource_id == canonical_id
    assert resource.resource_name == "vm-1"
    assert resource.resource_type == "microsoft.compute/virtualmachines"
    assert resource.subscription_id == "sub-1"
    assert resource.resource_group == "Rg"
    assert resource.cpu_percent == 42.0
    assert snapshot.to_dict()["unavailable_metrics"] == [
        "memory_percent",
        "disk_free_percent",
    ]


@pytest.mark.parametrize(
    ("row", "subscription_ids", "reason"),
    [
        (
            _inventory_vm_row(resource_type="microsoft.network/virtualnetworks"),
            ["sub-1"],
            "invalid_identity",
        ),
        (
            _inventory_vm_row(subscription_id="other-sub"),
            ["sub-1"],
            "subscription_scope_mismatch",
        ),
    ],
)
def test_snapshot_resource_rejects_unsupported_or_out_of_scope_rows(
    row, subscription_ids, reason,
):
    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: pytest.fail("resource listing is forbidden"),
        metrics_client_factory=lambda _conn: pytest.fail(
            "metrics must not be constructed for an invalid identity"
        ),
    )

    with pytest.raises(ResourceHealthNotFound, match="^Resource health was not found$") as raised:
        service.snapshot_resource(row, subscription_ids=subscription_ids)
    assert raised.value.reason == reason


def test_snapshot_resource_requires_an_active_matching_connection():
    service = ResourceHealthService(
        connections=lambda: [_connection(is_active=False)],
        resource_lister=lambda _conn: pytest.fail("resource listing is forbidden"),
        metrics_client_factory=lambda _conn: pytest.fail(
            "metrics must not be constructed without an active connection"
        ),
    )

    with pytest.raises(ResourceHealthNotFound, match="^Resource health was not found$") as raised:
        service.snapshot_resource(
            _inventory_vm_row(),
            subscription_ids=["sub-1"],
        )
    assert raised.value.reason == "no_active_connection"


def test_snapshot_resource_isolates_a_metrics_failure():
    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: pytest.fail("resource listing is forbidden"),
        metrics_client_factory=lambda _conn: _FakeMetricsClient(
            error=RuntimeError("Monitor Metrics 429")
        ),
    )

    snapshot = service.snapshot_resource(
        _inventory_vm_row(),
        subscription_ids=["sub-1"],
    )

    assert snapshot.resources[0].status == "unknown"
    assert snapshot.resources[0].error == "Monitor Metrics 429"


def test_cpu_status_thresholds():
    assert _cpu_status(None) == "unknown"
    assert _cpu_status(10.0) == "healthy"
    assert _cpu_status(75.0) == "warning"
    assert _cpu_status(95.0) == "critical"


def test_snapshot_returns_utilization_for_supported_resources():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 42.0, "unit": "Percent", "timestamp": "t"}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [_vm_row(), {**_vm_row("net-1"), "type": "microsoft.network/virtualnetworks"}],
        metrics_client_factory=lambda _conn: metrics_client,
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert len(snapshot.resources) == 1
    resource = snapshot.resources[0]
    assert resource.resource_name == "vm-1"
    assert resource.cpu_percent == 42.0
    assert resource.status == "healthy"
    assert snapshot.summary()["healthy"] == 1
    assert snapshot.to_dict()["unavailable_metrics"] == [
        "memory_percent",
        "disk_free_percent",
    ]


def test_snapshot_keeps_container_apps_in_resource_health_results():
    connection = _connection()
    container_app = {
        "id": (
            "/subscriptions/sub-1/resourceGroups/rg/providers/"
            "Microsoft.App/containerApps/api"
        ),
        "name": "api",
        "type": "microsoft.app/containerapps",
        "subscriptionId": "sub-1",
        "resourceGroup": "rg",
    }
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [container_app],
        metrics_client_factory=lambda _conn: _FakeMetricsClient(
            {
                "CpuPercentage": {
                    "value": 22.0,
                    "series": [{"timestamp": "t1", "value": 20.0}],
                },
                "MemoryPercentage": {"value": 48.0},
                "RxBytes": {"value": 1024.0},
                "TxBytes": {"value": 2048.0},
            }
        ),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert [resource.resource_name for resource in snapshot.resources] == ["api"]
    assert snapshot.resources[0].resource_type == "microsoft.app/containerapps"
    assert snapshot.resources[0].cpu_percent == 22.0
    assert snapshot.resources[0].memory_percent == 48.0
    assert snapshot.resources[0].network_in_bytes == 1024.0
    assert snapshot.resources[0].network_out_bytes == 2048.0
    assert snapshot.resources[0].cpu_series == (
        {"timestamp": "t1", "value": 20.0},
    )
    assert snapshot.unavailable_metrics == ()


def test_snapshot_flags_no_matching_connection():
    service = ResourceHealthService(
        connections=lambda: [_connection(subscription_id="other-sub")],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: _FakeMetricsClient(),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert snapshot.resources == ()
    assert snapshot.warnings


def test_snapshot_records_warning_when_resource_listing_fails():
    def _boom(_conn):
        raise RuntimeError("ARG query failed")

    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=_boom,
        metrics_client_factory=lambda _conn: _FakeMetricsClient(),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert snapshot.resources == ()
    assert any("ARG query failed" in warning for warning in snapshot.warnings)


def test_snapshot_records_per_resource_error_without_aborting():
    metrics_client = _FakeMetricsClient(error=RuntimeError("Monitor Metrics 429"))
    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: metrics_client,
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert len(snapshot.resources) == 1
    assert snapshot.resources[0].status == "unknown"
    assert "Monitor Metrics 429" in snapshot.resources[0].error


def test_snapshot_truncates_at_max_resources():
    rows = [_vm_row(name=f"vm-{i}") for i in range(5)]
    metrics_client = _FakeMetricsClient({"Percentage CPU": {"value": 1.0}})
    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: rows,
        metrics_client_factory=lambda _conn: metrics_client,
        max_resources=2,
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    # Per-connection candidates are already capped at max_resources before the
    # global truncation check, so a single over-limit connection is silently
    # capped rather than warned; the warning only fires when multiple
    # connections' results *combined* exceed the cap.
    assert len(snapshot.resources) == 2


class _FakeGuestPerformanceReader:
    def __init__(self, by_workspace: dict[str, dict[str, dict[str, float]]] | None = None, error=None):
        self.by_workspace = by_workspace or {}
        self.error = error
        self.queried: list[str] = []

    def query_guest_performance(self, workspace_id: str) -> dict:
        self.queried.append(workspace_id)
        if self.error is not None:
            raise self.error
        return self.by_workspace.get(workspace_id, {})


def test_snapshot_merges_guest_performance_when_workspace_discovered():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 10.0, "unit": "Percent", "timestamp": "t"}}
    )
    vm_row = _vm_row()
    reader = _FakeGuestPerformanceReader(
        {"law-1": {vm_row["id"].casefold(): {"memory_percent": 55.5, "disk_free_percent": 20.0}}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [vm_row],
        metrics_client_factory=lambda _conn: metrics_client,
        law_lister=lambda _conn: [{"workspaceId": "law-1"}],
        guest_performance_reader_factory=lambda _conn: reader,
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    resource = snapshot.resources[0]
    assert resource.memory_percent == 55.5
    assert resource.disk_free_percent == 20.0
    assert reader.queried == ["law-1"]
    assert snapshot.to_dict()["unavailable_metrics"] == []


def test_snapshot_reports_metrics_unavailable_when_no_workspace_discovered():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 10.0, "unit": "Percent", "timestamp": "t"}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: metrics_client,
        law_lister=lambda _conn: [],
        guest_performance_reader_factory=lambda _conn: _FakeGuestPerformanceReader(),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    resource = snapshot.resources[0]
    assert resource.memory_percent is None
    assert resource.disk_free_percent is None
    assert snapshot.to_dict()["unavailable_metrics"] == [
        "memory_percent",
        "disk_free_percent",
    ]
    assert "no usable workspace IDs" in snapshot.warnings[0]
    assert "cross-subscription telemetry workspaces are not searched" in snapshot.warnings[0]


def test_snapshot_guest_performance_failure_does_not_block_cpu_metrics():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 33.0, "unit": "Percent", "timestamp": "t"}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: metrics_client,
        law_lister=lambda _conn: [{"workspaceId": "law-1"}],
        guest_performance_reader_factory=lambda _conn: _FakeGuestPerformanceReader(
            error=RuntimeError("workspace unreachable")
        ),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    resource = snapshot.resources[0]
    assert resource.cpu_percent == 33.0
    assert resource.memory_percent is None
    assert len(snapshot.warnings) == 1
    assert "Could not read guest performance from a discovered Log Analytics" in snapshot.warnings[0]
    assert "coverage is unknown" in snapshot.warnings[0]


def test_snapshot_law_lister_failure_adds_warning_but_keeps_metrics():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 33.0, "unit": "Percent", "timestamp": "t"}}
    )

    def failing_law_lister(_conn):
        raise RuntimeError("ARG query failed")

    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: metrics_client,
        law_lister=failing_law_lister,
        guest_performance_reader_factory=lambda _conn: _FakeGuestPerformanceReader(),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert snapshot.resources[0].cpu_percent == 33.0
    assert len(snapshot.warnings) == 1
    assert "Log Analytics workspaces" in snapshot.warnings[0]


class _FakeOtelPerformanceReader:
    def __init__(self, by_endpoint: dict[Any, dict[str, dict[str, float]]] | None = None, error=None):
        self.by_endpoint = by_endpoint or {}
        self.error = error
        self.queried: list[Any] = []

    def query_guest_performance(self, endpoint: Any) -> dict:
        self.queried.append(endpoint)
        if self.error is not None:
            raise self.error
        return self.by_endpoint.get(endpoint, {})


def test_snapshot_merges_otel_guest_performance_when_amw_discovered():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 10.0, "unit": "Percent", "timestamp": "t"}}
    )
    vm_row = _vm_row()
    reader = _FakeOtelPerformanceReader(
        {"endpoint-1": {vm_row["id"].casefold(): {"memory_percent": 61.0, "disk_free_percent": 15.0}}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [vm_row],
        metrics_client_factory=lambda _conn: metrics_client,
        amw_lister=lambda _conn: [{"endpoint": "endpoint-1"}],
        otel_performance_reader_factory=lambda _conn: reader,
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    resource = snapshot.resources[0]
    assert resource.memory_percent == 61.0
    assert resource.disk_free_percent == 15.0
    assert reader.queried == ["endpoint-1"]
    assert snapshot.to_dict()["unavailable_metrics"] == []


def test_snapshot_prefers_otel_over_classic_for_same_resource():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 10.0, "unit": "Percent", "timestamp": "t"}}
    )
    vm_row = _vm_row()
    classic_reader = _FakeGuestPerformanceReader(
        {"law-1": {vm_row["id"].casefold(): {"memory_percent": 30.0, "disk_free_percent": 40.0}}}
    )
    otel_reader = _FakeOtelPerformanceReader(
        {"endpoint-1": {vm_row["id"].casefold(): {"memory_percent": 61.0, "disk_free_percent": 15.0}}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [vm_row],
        metrics_client_factory=lambda _conn: metrics_client,
        law_lister=lambda _conn: [{"workspaceId": "law-1"}],
        guest_performance_reader_factory=lambda _conn: classic_reader,
        amw_lister=lambda _conn: [{"endpoint": "endpoint-1"}],
        otel_performance_reader_factory=lambda _conn: otel_reader,
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    resource = snapshot.resources[0]
    assert resource.memory_percent == 61.0
    assert resource.disk_free_percent == 15.0


def test_snapshot_merges_classic_and_otel_for_different_resources():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 10.0, "unit": "Percent", "timestamp": "t"}}
    )
    classic_vm = _vm_row("vm-classic")
    otel_vm = _vm_row("vm-otel")
    classic_reader = _FakeGuestPerformanceReader(
        {"law-1": {classic_vm["id"].casefold(): {"memory_percent": 30.0, "disk_free_percent": 40.0}}}
    )
    otel_reader = _FakeOtelPerformanceReader(
        {"endpoint-1": {otel_vm["id"].casefold(): {"memory_percent": 61.0, "disk_free_percent": 15.0}}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [classic_vm, otel_vm],
        metrics_client_factory=lambda _conn: metrics_client,
        law_lister=lambda _conn: [{"workspaceId": "law-1"}],
        guest_performance_reader_factory=lambda _conn: classic_reader,
        amw_lister=lambda _conn: [{"endpoint": "endpoint-1"}],
        otel_performance_reader_factory=lambda _conn: otel_reader,
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    by_name = {r.resource_name: r for r in snapshot.resources}
    assert by_name["vm-classic"].memory_percent == 30.0
    assert by_name["vm-otel"].memory_percent == 61.0
    assert snapshot.to_dict()["unavailable_metrics"] == []


def test_snapshot_otel_failure_does_not_block_classic_or_cpu_metrics():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 33.0, "unit": "Percent", "timestamp": "t"}}
    )
    vm_row = _vm_row()
    classic_reader = _FakeGuestPerformanceReader(
        {"law-1": {vm_row["id"].casefold(): {"memory_percent": 30.0, "disk_free_percent": 40.0}}}
    )
    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [vm_row],
        metrics_client_factory=lambda _conn: metrics_client,
        law_lister=lambda _conn: [{"workspaceId": "law-1"}],
        guest_performance_reader_factory=lambda _conn: classic_reader,
        amw_lister=lambda _conn: [{"endpoint": "endpoint-1"}],
        otel_performance_reader_factory=lambda _conn: _FakeOtelPerformanceReader(
            error=RuntimeError("AMW unreachable")
        ),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    resource = snapshot.resources[0]
    assert resource.cpu_percent == 33.0
    assert resource.memory_percent == 30.0
    assert len(snapshot.warnings) == 1
    assert "Could not read guest performance from a discovered Azure Monitor" in snapshot.warnings[0]


@pytest.mark.parametrize("source", ["classic", "otel"])
@pytest.mark.parametrize("outcome", ["empty", "failed", "unusable"])
def test_guest_metric_warnings_distinguish_discovery_read_and_no_counters(source, outcome):
    reader = _FakeGuestPerformanceReader(
        error=ValueError("private provider details") if outcome == "failed" else None
    )
    kwargs = (
        {
            "law_lister": lambda _conn: [{}] if outcome == "unusable" else [{"workspaceId": "law-1"}],
            "guest_performance_reader_factory": lambda _conn: reader,
        }
        if source == "classic"
        else {
            "amw_lister": lambda _conn: [{}] if outcome == "unusable" else [{"endpoint": "endpoint-1"}],
            "otel_performance_reader_factory": lambda _conn: reader,
        }
    )
    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: _FakeMetricsClient(
            {"Percentage CPU": {"value": 33.0}}
        ),
        **kwargs,
    )
    snapshot = service.snapshot(subscription_ids=["sub-1"])
    assert snapshot.resources[0].cpu_percent == 33.0
    assert snapshot.resources[0].memory_percent is None
    assert snapshot.resources[0].disk_free_percent is None
    assert len(snapshot.warnings) == 1
    warning = snapshot.warnings[0]
    assert {
        "empty": "returned no guest performance counters",
        "failed": "Could not read guest performance",
        "unusable": "no usable",
    }[outcome] in warning
    assert "private provider details" not in warning
    if outcome == "unusable":
        assert reader.queried == []


def test_unwired_guest_readers_do_not_assert_workspace_absence():
    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: _FakeMetricsClient({}),
    )
    snapshot = service.snapshot(subscription_ids=["sub-1"])
    assert "not configured" in snapshot.warnings[0]
    assert "workspace presence and guest metric coverage are unknown" in snapshot.warnings[0]


def test_authorized_resource_retains_guest_read_warning_and_platform_metrics():
    vm_row = _vm_row()
    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: pytest.fail("No separate resource discovery"),
        metrics_client_factory=lambda _conn: _FakeMetricsClient(
            {"Percentage CPU": {"value": 33.0}}
        ),
        law_lister=lambda _conn: [{"workspaceId": "law-1"}, {"workspaceId": "law-2"}],
        guest_performance_reader_factory=lambda _conn: _FakeGuestPerformanceReader(
            error=RuntimeError("unreadable")
        ),
        amw_lister=lambda _conn: [{"endpoint": "endpoint-1"}],
        otel_performance_reader_factory=lambda _conn: _FakeOtelPerformanceReader(
            {"endpoint-1": {vm_row["id"].casefold(): {"memory_percent": 61.0}}}
        ),
    )
    snapshot = service.snapshot_resource(
        {
            "resource_id": vm_row["id"],
            "resource_name": vm_row["name"],
            "resource_type": vm_row["type"],
            "subscription_id": vm_row["subscriptionId"],
            "resource_group": vm_row["resourceGroup"],
        },
        subscription_ids=["sub-1"],
    )
    assert snapshot.resources[0].cpu_percent == 33.0
    assert snapshot.resources[0].memory_percent == 61.0
    assert snapshot.resources[0].disk_free_percent is None
    assert all("Could not read guest performance" in warning for warning in snapshot.warnings)
    assert len(snapshot.warnings) == 2


def test_snapshot_amw_lister_failure_adds_warning_but_keeps_metrics():
    connection = _connection()
    metrics_client = _FakeMetricsClient(
        {"Percentage CPU": {"value": 33.0, "unit": "Percent", "timestamp": "t"}}
    )

    def failing_amw_lister(_conn):
        raise RuntimeError("ARG query failed")

    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [_vm_row()],
        metrics_client_factory=lambda _conn: metrics_client,
        amw_lister=failing_amw_lister,
        otel_performance_reader_factory=lambda _conn: _FakeOtelPerformanceReader(),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert snapshot.resources[0].cpu_percent == 33.0
    assert len(snapshot.warnings) == 1
    assert "Azure Monitor Workspaces" in snapshot.warnings[0]


def _container_app_row(name="app-1"):
    return {
        "id": f"/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.App/containerApps/{name}",
        "name": name,
        "type": "microsoft.app/containerapps",
        "subscriptionId": "sub-1",
        "resourceGroup": "rg",
    }


@pytest.mark.parametrize("error_type", [RuntimeError, ValueError])
@pytest.mark.parametrize("resource_type", ["vm", "container_app"])
def test_snapshot_resource_isolates_metrics_client_factory_failure(error_type, resource_type):
    source = _vm_row() if resource_type == "vm" else _container_app_row()
    row = {
        "resource_id": source["id"],
        "resource_name": source["name"],
        "resource_type": source["type"],
        "subscription_id": source["subscriptionId"],
        "resource_group": source["resourceGroup"],
    }

    def failing_factory(_connection):
        raise error_type("metrics client unavailable")

    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: pytest.fail("resource listing is forbidden"),
        metrics_client_factory=failing_factory,
    )

    snapshot = service.snapshot_resource(row, subscription_ids=["sub-1"])

    assert len(snapshot.resources) == 1
    resource = snapshot.resources[0]
    assert resource.resource_id == row["resource_id"]
    assert resource.status == "unknown"
    assert resource.error == "metrics client unavailable"
    assert snapshot.unavailable_metrics == (
        ("memory_percent", "disk_free_percent") if resource_type == "vm" else ()
    )


def test_snapshot_returns_utilization_for_container_apps():
    connection = _connection()
    queried_metrics = {}

    class _CaptureMetricsClient:
        def query_resource_metrics(self, resource_id: str, *, metric_names=None) -> dict:
            queried_metrics[resource_id] = metric_names
            return {
                "CpuPercentage": {
                    "value": 25.5,
                    "unit": "Percent",
                    "series": [{"timestamp": "t1", "value": 20.0}, {"timestamp": "t2", "value": 25.5}],
                },
                "MemoryPercentage": {"value": 55.0, "unit": "Percent"},
                "RxBytes": {"value": 1048576.0, "unit": "Bytes"},
                "TxBytes": {"value": 524288.0, "unit": "Bytes"},
            }

    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [_container_app_row()],
        metrics_client_factory=lambda _conn: _CaptureMetricsClient(),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert len(snapshot.resources) == 1
    resource = snapshot.resources[0]
    assert resource.resource_name == "app-1"
    assert resource.resource_type == "microsoft.app/containerapps"
    assert resource.cpu_percent == 25.5
    assert resource.memory_percent == 55.0
    assert resource.network_in_bytes == 1048576.0
    assert resource.network_out_bytes == 524288.0
    assert resource.disk_read_bytes is None
    assert resource.disk_write_bytes is None
    assert resource.os_disk_queue_depth is None
    assert resource.status == "healthy"
    assert len(resource.cpu_series) == 2
    assert snapshot.summary()["healthy"] == 1
    # Since only Container Apps are in scope, no VM guest counters warning is needed
    assert snapshot.to_dict()["unavailable_metrics"] == []
    # Verify metric_names was passed
    app_id = _container_app_row()["id"]
    assert "CpuPercentage" in queried_metrics[app_id]


def test_snapshot_mixes_vms_and_container_apps():
    connection = _connection()

    class _MultiMetricsClient:
        def query_resource_metrics(self, resource_id: str, *, metric_names=None) -> dict:
            if "containerApps" in resource_id:
                return {
                    "CpuPercentage": {"value": 85.0, "unit": "Percent"},
                    "MemoryPercentage": {"value": 40.0, "unit": "Percent"},
                }
            return {
                "Percentage CPU": {"value": 15.0, "unit": "Percent"},
                "Network In Total": {"value": 1000.0, "unit": "Bytes"},
            }

    service = ResourceHealthService(
        connections=lambda: [connection],
        resource_lister=lambda _conn: [_vm_row("vm-1"), _container_app_row("app-1")],
        metrics_client_factory=lambda _conn: _MultiMetricsClient(),
    )

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert len(snapshot.resources) == 2
    by_name = {r.resource_name: r for r in snapshot.resources}
    assert by_name["app-1"].cpu_percent == 85.0
    assert by_name["app-1"].status == "warning"
    assert by_name["app-1"].memory_percent == 40.0
    assert by_name["vm-1"].cpu_percent == 15.0
    assert by_name["vm-1"].status == "healthy"
    assert by_name["vm-1"].memory_percent is None
    # Since a VM is in scope without guest performance, unavailable_metrics is reported for the VM
    assert snapshot.to_dict()["unavailable_metrics"] == [
        "memory_percent",
        "disk_free_percent",
    ]


def _guest_discovery_must_not_run(_conn):
    raise AssertionError("Container App-only scope must not query VM guest sources")


def _container_app_only_service(resource_lister):
    return ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=resource_lister,
        metrics_client_factory=lambda _conn: _FakeMetricsClient({"CpuPercentage": {"value": 12.0}}),
        law_lister=_guest_discovery_must_not_run,
        guest_performance_reader_factory=lambda _conn: _FakeGuestPerformanceReader(),
        amw_lister=_guest_discovery_must_not_run,
        otel_performance_reader_factory=lambda _conn: _FakeOtelPerformanceReader(),
    )


def test_snapshot_skips_vm_guest_sources_for_container_app_only_scope():
    service = _container_app_only_service(lambda _conn: [_container_app_row()])

    snapshot = service.snapshot(subscription_ids=["sub-1"])

    assert snapshot.warnings == ()
    assert snapshot.unavailable_metrics == ()
    assert snapshot.resources[0].cpu_percent == 12.0


def test_snapshot_resource_skips_vm_guest_sources_for_a_container_app():
    service = _container_app_only_service(lambda _conn: pytest.fail("resource_lister must not be called"))
    row = {
        "resource_id": _container_app_row()["id"],
        "resource_name": "app-1",
        "resource_type": "microsoft.app/containerapps",
        "subscription_id": "sub-1",
        "resource_group": "rg",
    }

    snapshot = service.snapshot_resource(row, subscription_ids=["sub-1"])

    assert snapshot.warnings == ()
    assert snapshot.unavailable_metrics == ()
    assert snapshot.resources[0].cpu_percent == 12.0


def test_snapshot_still_reads_guest_sources_when_a_vm_shares_the_connection_with_container_apps():
    discovered = []

    def law_lister(_conn):
        discovered.append("law")
        return []

    service = ResourceHealthService(
        connections=lambda: [_connection()],
        resource_lister=lambda _conn: [_vm_row("vm-1"), _container_app_row("app-1")],
        metrics_client_factory=lambda _conn: _FakeMetricsClient({"Percentage CPU": {"value": 5.0}}),
        law_lister=law_lister,
        guest_performance_reader_factory=lambda _conn: _FakeGuestPerformanceReader(),
    )

    service.snapshot(subscription_ids=["sub-1"])

    assert discovered == ["law"]
