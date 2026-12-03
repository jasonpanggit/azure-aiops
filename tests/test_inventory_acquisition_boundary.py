from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from intelligence.inventory.fabric_publication import InventoryFabricPublisher
from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
from intelligence.inventory.pipeline import InventoryPipeline
from intelligence.inventory.sources.arg import (
    inventory_log_analytics_workspace_specs,
    inventory_os_specs,
    inventory_resource_specs,
)
from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
    AcquisitionSuccess,
    PagingProof,
    safe_error_summary,
)
from onboarding.azure_clients import AzureResourceGraphClient
from onboarding.config import ConnectorConfig
from onboarding.discovery_source import AzureResourceGraphSource
from storage.datasets import DatasetStore
from storage.delta_writer import DeltaWriter
from storage.onelake_writer import OneLakeWriter


def test_software_workspace_discovery_targets_change_tracking_dcrs() -> None:
    [spec] = inventory_log_analytics_workspace_specs()

    assert spec.name == "inventory_log_analytics_workspaces"
    assert spec.version == "inventory-cti-dcr-workspaces-v1"
    assert "microsoft.insights/datacollectionrules" in spec.query
    assert "ChangeTracking-" in spec.query
    assert "destination.workspaceId" in spec.query
    assert "microsoft.operationalinsights/workspaces" not in spec.query


class _Source:
    def __init__(self, defect: str = "") -> None:
        self.defect = defect

    def fetch(self, specs, _subscriptions):
        now = datetime(2026, 11, 6, tzinfo=UTC)
        outcomes = {
            spec.name: AcquisitionSuccess(
                connection_id="conn-a",
                query_name=spec.name,
                source_family=spec.name,
                scope=("sub-a",),
                attempted_at=now,
                completed_at=now,
                paging=PagingProof(
                    pages_fetched=1,
                    page_size=100,
                    max_pages=1,
                    row_count=0,
                    complete=True,
                ),
                watermark=None,
                sequence="test",
                rows=(),
            )
            for spec in specs
        }
        name = "inventory_resources"
        if self.defect == "missing":
            del outcomes[name]
        elif self.defect == "unexpected":
            outcomes["unexpected"] = outcomes[name]
        elif self.defect == "query-name":
            outcomes[name] = replace(outcomes[name], query_name="other")
        elif self.defect == "source-family":
            outcomes[name] = replace(outcomes[name], source_family="other")
        elif self.defect == "scope":
            outcomes[name] = replace(outcomes[name], scope=("sub-b",))
        elif self.defect == "connection":
            outcomes[name] = replace(outcomes[name], connection_id="conn-b")
        elif self.defect == "mixed":
            outcomes[name] = []
        elif self.defect == "failure":
            code = AcquisitionFailureCode.PROVIDER_TIMEOUT
            outcomes[name] = AcquisitionFailure(
                connection_id="conn-a",
                query_name=name,
                source_family=name,
                scope=("sub-a",),
                attempted_at=now,
                completed_at=now,
                error_code=code,
                error_summary=safe_error_summary(code),
            )
        elif self.defect == "raw-missing":
            return {key: [] for key in outcomes if key != name}
        return outcomes


def _pipeline(tmp_path, *, defect: str = ""):
    publisher = SimpleNamespace(
        onelake=None,
        fabric_tables={},
        publish=Mock(return_value={"status": "completed"}),
    )
    pipeline = InventoryPipeline(
        ConnectorConfig(
            output_dir=tmp_path,
            subscriptions=("sub-a",),
            connection_context={"connection_id": "conn-a"},
        ),
        source=_Source(defect),
        publisher=publisher,
    )
    return pipeline, publisher


def _fabric_pipeline(tmp_path, *, live_rows: bool = True):
    pipeline, _ = _pipeline(tmp_path)
    onelake = Mock(spec=InventoryOneLakePublisher)
    onelake.has_primary_rows.return_value = live_rows
    onelake.publish_table.return_value = SimpleNamespace(
        table_uri="table",
        result=SimpleNamespace(
            rows_processed=0, rows_added=0, rows_removed=0, skipped=False, version=0
        ),
    )
    pipeline.publisher = InventoryFabricPublisher(pipeline.store, onelake=onelake)
    return pipeline, onelake


@pytest.mark.parametrize(
    ("defect", "error"),
    [
        ("missing", "query"),
        ("unexpected", "query"),
        ("query-name", "query"),
        ("source-family", "query"),
        ("scope", "scope"),
        ("connection", "connection"),
        ("mixed", "format"),
        ("failure", "acquisitions failed"),
        ("raw-missing", "query"),
    ],
)
def test_inventory_rejects_unbound_or_incomplete_acquisition_before_writing(
    tmp_path, defect: str, error: str
) -> None:
    pipeline, publisher = _pipeline(tmp_path, defect=defect)

    with pytest.raises((RuntimeError, TypeError), match=error):
        pipeline.refresh()

    publisher.publish.assert_not_called()


def test_explicit_empty_source_results_are_valid_for_local_staging(tmp_path) -> None:
    pipeline, publisher = _pipeline(tmp_path)

    assert pipeline.refresh().manifest["status"] == "completed"
    publisher.publish.assert_called_once()


def test_count_conflict_cannot_be_marked_provider_verified() -> None:
    with pytest.raises(ValueError, match="count conflict.*verified"):
        PagingProof(
            pages_fetched=1,
            page_size=1,
            max_pages=1,
            row_count=0,
            complete=True,
            provider_verified=True,
            provider_count_conflict=True,
        )


def test_unscoped_pipeline_rejects_outcomes_bound_to_another_connection(tmp_path) -> None:
    pipeline, publisher = _pipeline(tmp_path)
    pipeline.config = replace(pipeline.config, connection_context={})

    with pytest.raises(RuntimeError, match="connection"):
        pipeline.refresh()

    publisher.publish.assert_not_called()


def test_all_empty_inventory_does_not_replace_fabric_tables(tmp_path) -> None:
    pipeline, onelake = _fabric_pipeline(tmp_path)

    with pytest.raises(RuntimeError, match="all-empty"):
        pipeline.refresh()

    onelake.publish_table.assert_not_called()


def test_empty_inventory_can_initialize_empty_fabric_tables(tmp_path) -> None:
    pipeline, onelake = _fabric_pipeline(tmp_path, live_rows=False)

    assert pipeline.refresh().manifest["status"] == "completed"
    assert onelake.publish_table.call_count == 5


@pytest.mark.parametrize("omit_truncation", [False, True])
def test_provider_count_conflict_does_not_replace_existing_inventory(
    tmp_path, omit_truncation: bool
) -> None:
    specs = [
        *inventory_os_specs(),
        *inventory_resource_specs(),
        *inventory_log_analytics_workspace_specs(),
    ]
    names = {spec.query: spec.name for spec in specs}
    resources = [
        {
            "id": f"/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Web/sites/app-{i}",
            "name": f"app-{i}",
            "type": "microsoft.web/sites",
            "subscriptionId": "sub-a",
        }
        for i in (1, 2)
    ]
    rows_by_name = {
        "inventory_native_vm_os": [{
            "id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-1",
            "name": "vm-1",
            "type": "microsoft.compute/virtualmachines",
            "subscriptionId": "sub-a",
            "resourceGroup": "rg",
        }],
        "inventory_resources": resources,
    }
    incomplete = False

    def request(_method, _url, **kwargs):
        name = names[kwargs["json"]["query"]]
        rows = rows_by_name.get(name, [])
        total = len(rows)
        if incomplete and name == "inventory_resources":
            rows = rows[:1]
        payload = {
            "data": rows,
            "count": len(rows),
            "totalRecords": total,
            "resultTruncated": False,
        }
        if incomplete and omit_truncation:
            payload.pop("resultTruncated")
        return httpx.Response(200, json=payload)

    client = AzureResourceGraphClient(
        SimpleNamespace(get_token=lambda _scope: SimpleNamespace(token="test")),
        requester=request,
    )
    source = AzureResourceGraphSource(mcp=None, arg=client, connection_id="conn-a")
    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lake")
    delta = DeltaWriter()
    store_root = tmp_path / "source"
    publisher = InventoryFabricPublisher(
        store=DatasetStore(store_root),
        onelake=InventoryOneLakePublisher(onelake, delta_writer=delta),
    )
    pipeline = InventoryPipeline(
        ConnectorConfig(
            output_dir=store_root,
            subscriptions=("sub-a",),
            connection_context={"connection_id": "conn-a"},
        ),
        source=source,
        publisher=publisher,
        store=publisher.store,
    )
    pipeline.refresh()
    uri = onelake.table_uri("inventory", "resource_observations")
    before = {row["resource_id"] for row in delta.read(uri)}
    before_version = delta.version(uri)
    before_generation = pipeline.store.current_generation()
    assert before == {row["id"] for row in resources}

    incomplete = True
    with pytest.raises(RuntimeError, match="conflicting provider counts"):
        pipeline.refresh()

    assert {row["resource_id"] for row in delta.read(uri)} == before
    assert delta.version(uri) == before_version
    assert pipeline.store.current_generation() == before_generation

    incomplete = False
    rows_by_name["inventory_resources"] = resources[:1]
    pipeline.refresh()
    assert {row["resource_id"] for row in delta.read(uri)} == {resources[0]["id"]}
    assert delta.version(uri) > before_version


def test_inventory_read_failure_does_not_allow_empty_fabric_publication(tmp_path) -> None:
    pipeline, onelake = _fabric_pipeline(tmp_path)
    onelake.has_primary_rows.side_effect = RuntimeError("Fabric read failed")

    with pytest.raises(RuntimeError, match="Fabric read failed"):
        pipeline.refresh()

    onelake.publish_table.assert_not_called()


def test_carried_forward_software_does_not_mask_empty_primary_inventory(
    tmp_path, monkeypatch
) -> None:
    pipeline, onelake = _fabric_pipeline(tmp_path)
    monkeypatch.setattr(
        pipeline.store,
        "read_datasets",
        lambda _names: {
            "inventory/software_observations": [
                {
                    "software_name": "old",
                    "software_version": "1",
                    "resource_id": "vm-1",
                    "source_computer_id": "machine-1",
                    "subscription_id": "sub-a",
                    "observed_at": "2026-10-01T00:00:00Z",
                }
            ],
            "inventory/software_source_status": [
                {"source_type": "logs", "requested_scope": {"subscription": ["sub-a"]}}
            ],
        },
    )

    with pytest.raises(RuntimeError, match="all-empty"):
        pipeline.refresh()

    onelake.publish_table.assert_not_called()


def test_software_snapshot_read_failure_stops_inventory_publication(
    tmp_path, monkeypatch
) -> None:
    pipeline, publisher = _pipeline(tmp_path)
    monkeypatch.setattr(
        pipeline.store, "read_datasets", Mock(side_effect=RuntimeError("snapshot read failed"))
    )

    with pytest.raises(RuntimeError, match="snapshot read failed"):
        pipeline.refresh()

    publisher.publish.assert_not_called()


@pytest.mark.parametrize(
    ("status", "subscription", "error"),
    [
        ([], "sub-a", "source status"),
        ([{"source_type": "logs"}], "sub-a", "subscription scope"),
        (
            [{"source_type": "logs", "requested_scope": {"subscription": ["sub-a"]}}],
            "sub-b",
            "out-of-scope",
        ),
    ],
)
def test_partial_software_retention_requires_bound_previous_rows(
    tmp_path, monkeypatch, status, subscription: str, error: str
) -> None:
    pipeline, publisher = _pipeline(tmp_path)
    monkeypatch.setattr(
        pipeline.store,
        "read_datasets",
        lambda _names: {
            "inventory/software_observations": [
                {
                    "software_name": "old",
                    "software_version": "1",
                    "subscription_id": subscription,
                    "observed_at": "2026-10-01T00:00:00Z",
                }
            ],
            "inventory/software_source_status": status,
        },
    )

    with pytest.raises(RuntimeError, match=error):
        pipeline.refresh()

    publisher.publish.assert_not_called()


@pytest.mark.parametrize("subscription", ["sub-a", ""])
def test_partial_software_rejects_out_of_scope_resource_id(
    tmp_path, monkeypatch, subscription: str
) -> None:
    pipeline, publisher = _pipeline(tmp_path)
    monkeypatch.setattr(
        pipeline.store,
        "read_datasets",
        lambda _names: {
            "inventory/software_observations": [
                {
                    "software_name": "old",
                    "software_version": "1",
                    "subscription_id": subscription,
                    "resource_id": "/SUBSCRIPTIONS/sub-b/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
                    "observed_at": "2026-10-01T00:00:00Z",
                }
            ],
            "inventory/software_source_status": [
                {"source_type": "logs", "requested_scope": {"subscription": ["sub-a"]}}
            ],
        },
    )

    with pytest.raises(RuntimeError, match="out-of-scope"):
        pipeline.refresh()
    publisher.publish.assert_not_called()


def test_partial_software_rejects_conflicting_in_scope_subscriptions(
    tmp_path, monkeypatch
) -> None:
    pipeline, publisher = _pipeline(tmp_path)
    pipeline.config = replace(pipeline.config, subscriptions=("sub-a", "sub-b"))
    pipeline.source = SimpleNamespace(
        fetch=lambda specs, _subscriptions: {spec.name: [] for spec in specs}
    )
    monkeypatch.setattr(
        pipeline.store,
        "read_datasets",
        lambda _names: {
            "inventory/software_observations": [
                {
                    "software_name": "old",
                    "software_version": "1",
                    "subscription_id": "sub-a",
                    "resource_id": "/subscriptions/sub-b/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
                    "observed_at": "2026-10-01T00:00:00Z",
                }
            ],
            "inventory/software_source_status": [
                {
                    "source_type": "logs",
                    "requested_scope": {"subscription": ["sub-a", "sub-b"]},
                }
            ],
        },
    )

    with pytest.raises(RuntimeError, match="out-of-scope"):
        pipeline.refresh()
    publisher.publish.assert_not_called()


@pytest.mark.parametrize("subscription", ["sub-a", ""])
def test_partial_software_accepts_matching_resource_id(
    tmp_path, monkeypatch, subscription: str
) -> None:
    pipeline, publisher = _pipeline(tmp_path)
    monkeypatch.setattr(
        pipeline.store,
        "read_datasets",
        lambda _names: {
            "inventory/software_observations": [
                {
                    "software_name": "old",
                    "software_version": "1",
                    "subscription_id": subscription,
                    "resource_id": "/SUBSCRIPTIONS/SUB-A/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
                    "observed_at": "2026-10-01T00:00:00Z",
                }
            ],
            "inventory/software_source_status": [
                {"source_type": "logs", "requested_scope": {"subscription": ["sub-a"]}}
            ],
        },
    )

    pipeline.refresh()
    publisher.publish.assert_called_once()


def test_inventory_query_batch_timeout_returns_typed_failures() -> None:
    release = Event()

    class SlowArg:
        def query(self, _spec, _scope):
            release.wait(timeout=1)
            return []

    source = AzureResourceGraphSource(
        mcp=None,
        arg=SlowArg(),
        connection_id="conn-a",
        discovery_timeout_seconds=0.01,
    )
    specs = inventory_os_specs()
    try:
        outcomes = source.fetch(specs, ["sub-a"])
    finally:
        release.set()

    assert set(outcomes) == {spec.name for spec in specs}
    for spec in specs:
        outcome = outcomes[spec.name]
        assert isinstance(outcome, AcquisitionFailure)
        assert outcome.error_code is AcquisitionFailureCode.PROVIDER_TIMEOUT
        assert outcome.source_family == spec.name


def test_timeout_reports_completed_future_not_yet_collected(monkeypatch) -> None:
    class ImmediateArg:
        def query(self, _spec, _scope):
            return []

    def completed_then_timeout(futures, timeout):
        del timeout
        pending = list(futures)
        for future in pending:
            future.result(timeout=2)
        yield pending[0]
        raise TimeoutError()

    monkeypatch.setattr("onboarding.discovery_source.as_completed", completed_then_timeout)
    source = AzureResourceGraphSource(mcp=None, arg=ImmediateArg(), connection_id="conn-a")
    specs = inventory_os_specs()

    outcomes = source.fetch(specs, ["sub-a"])

    assert set(outcomes) == {spec.name for spec in specs}
    assert isinstance(outcomes[specs[0].name], AcquisitionSuccess)
    assert isinstance(outcomes[specs[1].name], AcquisitionFailure)
    assert outcomes[specs[1].name].error_code is AcquisitionFailureCode.PROVIDER_TIMEOUT
