"""Onboarding consumes only verified complete inventory snapshots."""

from datetime import UTC, datetime

import pytest

from api.scope import Scope
from intelligence.inventory.query_adapter import (
    InventoryFallbackIncompleteError,
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from onboarding.graph_normalize import Normalizer
from onboarding.ingestion_service import IngestionService
from onboarding.inventory_read_adapter import InventoryReadAdapter


def _row(number: int) -> dict:
    group = "late" if number == 25000 else "rg"
    return {
        "resource_id": f"/subscriptions/sub/resourceGroups/{group}/providers/Microsoft.Test/items/{number}",
        "resource_name": str(number),
        "resource_type": "microsoft.test/items",
        "subscription_id": "sub",
        "resource_group": group,
        "tenant_id": "tenant",
        "location": "east",
        "tags": {"env": "test"},
        "properties": {"nested": {"values": [number, {"enabled": True}]}},
    }


class _Port:
    def __init__(self, batches):
        self.batches = batches
        self.scopes = []

    def scan_resources(self, scope, *, batch_size):
        self.scopes.append((scope, batch_size))
        return iter(self.batches)

    def list_containment(self, scope):
        raise AssertionError("containment must come from the scanned generation")


def _ingest(port):
    service = IngestionService.__new__(IngestionService)
    service.inventory_read_port = port
    return service._identity_rows_from_inventory(["sub"])


def test_25001_rows_are_scanned_once_and_normalized_with_same_snapshot_containment():
    rows = [_row(i) for i in range(25001)]
    batches = [
        InventoryScanBatch(rows[i:i + 500], "generation", len(rows), i + 500 >= len(rows))
        for i in range(0, len(rows), 500)
    ]
    port = _Port(batches)
    payload = _ingest(port)
    assert len(port.scopes) == 1
    assert port.scopes[0][1] == 500
    assert len(payload["resources"]) == 25001
    assert len({row["id"].casefold() for row in payload["resources"]}) == 25001
    assert payload["resources"][-1]["properties"] == rows[-1]["properties"]
    assert {row["name"] for row in payload["resource_containers"]} == {"sub", "rg", "late"}

    expected_resources = [
        {
            "id": row["resource_id"], "name": row["resource_name"], "type": row["resource_type"],
            "tenantId": row["tenant_id"], "subscriptionId": row["subscription_id"],
            "resourceGroup": row["resource_group"], "location": row["location"],
            "tags": row["tags"], "properties": row["properties"],
        }
        for row in rows
    ]
    expected = {"resources": expected_resources, "resource_containers": payload["resource_containers"]}
    observed = datetime(2026, 8, 25, tzinfo=UTC)
    graph = Normalizer().normalize(payload, observed)
    expected_graph = Normalizer().normalize(expected, observed)
    assert graph.entities == expected_graph.entities
    assert graph.relationships == expected_graph.relationships
    assert len(graph.entities["Resource"]) == 25001
    assert len(graph.relationships) == 25003
    assert InventoryReadAdapter(port).resources(Scope.unrestricted()) == rows


def _batch(rows, generation="generation", total=2, complete=False):
    return InventoryScanBatch(rows, generation, total, complete)


@pytest.mark.parametrize(
    "batches",
    [
        [],
        [_batch([_row(1)])],
        [_batch([_row(1)]), _batch([_row(2)], generation="changed", complete=True)],
        [_batch([_row(1)]), _batch([_row(2)], total=3, complete=True)],
        [_batch([_row(1)]), _batch([{**_row(1), "resource_id": _row(1)["resource_id"].upper()}], complete=True)],
        [_batch([], total=1)],
        [_batch([_row(1)], total=2, complete=True)],
        [_batch([_row(1)], total=1, complete=False)],
        [_batch([_row(1)], generation="", total=1, complete=True)],
        [_batch([_row(1)], total=True, complete=True)],
        [_batch([_row(1)], total=1, complete=True), _batch([], total=1, complete=True)],
        [_batch([{**_row(1), "resource_id": ""}], total=1, complete=True)],
        [_batch([_row(i) for i in range(501)], total=501, complete=True)],
    ],
)
def test_inconsistent_scans_fail_before_translation(monkeypatch, batches):
    def forbidden(*args):
        pytest.fail("partial rows reached translation")

    monkeypatch.setattr(InventoryReadAdapter, "to_arg_rows", forbidden)
    with pytest.raises(InventoryQueryUnavailableError):
        _ingest(_Port(batches))
    with pytest.raises(InventoryQueryUnavailableError):
        InventoryReadAdapter(_Port(batches)).resources(Scope.unrestricted())


def test_interrupted_scan_does_not_translate(monkeypatch):
    class InterruptedPort:
        def scan_resources(self, scope, *, batch_size):
            yield _batch([_row(1)])
            raise InventoryFallbackIncompleteError("local coverage incomplete")

    def forbidden(*args):
        pytest.fail("partial rows reached translation")

    monkeypatch.setattr(InventoryReadAdapter, "to_arg_rows", forbidden)
    with pytest.raises(InventoryFallbackIncompleteError):
        _ingest(InterruptedPort())


def test_empty_complete_scan_is_valid():
    payload = _ingest(_Port([_batch([], total=0, complete=True)]))
    assert payload == {"resource_containers": [], "resources": []}


def test_empty_terminal_marker_can_complete_a_nonempty_scan():
    payload = _ingest(_Port([
        _batch([_row(1)], total=1),
        _batch([], total=1, complete=True),
    ]))
    assert len(payload["resources"]) == 1


def test_real_local_read_port_matches_existing_projection_and_fails_closed():
    rows = [
        {
            **_row(i),
            "family": "paas",
            "observed_at": "2026-08-25T12:00:00Z",
            "ingestion_run_id": "run",
            "provider_payload_json": '{"nested":{"enabled":true}}',
            "tags_json": '{"env":"test"}',
        }
        for i in range(2)
    ]
    port = InventoryReadPort(InventoryService({"resource_observations": rows}))
    scope = Scope.from_mapping({"subscription": ["sub"]})
    expected = port.list_resources(scope)["resources"]
    assert InventoryReadAdapter(port).resources(scope) == expected
    expected_payload = InventoryReadAdapter.to_arg_rows(port.list_containment(scope), expected)
    assert _ingest(port) == expected_payload
    with pytest.raises(InventoryFallbackIncompleteError):
        _ingest(InventoryReadPort(port.service, local_max_rows=1))
