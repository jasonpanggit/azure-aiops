"""Generation-pinned, complete onboarding scans of a 25,001-row inventory product."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from inventory_harness import (
    InventoryScanFixture,
    inventory_identity_rows,
    legacy_arg_resources,
    scan_scope,
)
from inventory_query_scenario import assert_same, expected_order, inventory_query_rows

from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from onboarding.graph_normalize import Normalizer
from onboarding.inventory_read_adapter import InventoryReadAdapter

SUBSCRIPTIONS = ["sub-a", "sub-b"]
NOW = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
NESTED = {
    "delegations": [{"name": "d", "actions": ["a/b", {"deep": [1, {"ok": True}]}]}],
    "serviceEndpoints": [{"service": "Microsoft.Storage", "locations": ["*"]}],
}


def _rows() -> list[dict[str, Any]]:
    rows = inventory_query_rows()
    for index in range(0, len(rows), 250):
        rows[index]["provider_payload_json"] = json.dumps(NESTED)
        rows[index]["tags_json"] = json.dumps({"owner": f"team-{index}"})
    return rows


@pytest.fixture(scope="module")
def rows() -> list[dict[str, Any]]:
    return _rows()


@pytest.fixture(scope="module")
def estate(rows) -> InventoryScanFixture:
    return InventoryScanFixture({
        "gen-1": rows,
        "gen-2": [{**row, "resource_id": f"{row['resource_id']}-next"} for row in rows[:500]],
    })


def test_inventory_25001_iter_resources_scan_is_complete_without_duplicates_or_omissions(
    rows, estate
) -> None:
    adapter = InventoryReadAdapter(estate.port)
    batches = list(adapter.iter_resources(scan_scope(*SUBSCRIPTIONS), batch_size=500))
    ids = [row["resource_id"] for batch in batches for row in batch]

    assert len(batches) == 51 and all(0 < len(batch) <= 500 for batch in batches)
    assert_same(ids, expected_order(rows), "iter_resources scan")
    assert len(ids) == len(set(ids)) == 25_001
    assert estate.reader.calls[-1].max_rows == 501  # never a full-estate fetch


def test_inventory_25001_ingestion_boundary_materializes_once_after_completion(
    rows, estate, monkeypatch
) -> None:
    seen: dict[str, Any] = {}
    original = InventoryReadAdapter.to_arg_rows

    def spy(containment, resources):
        # The normalizer boundary must only ever see the proven-complete result.
        seen["resources"] = len(resources)
        seen["queries_done"] = len(estate.reader.calls)
        return original(containment, resources)

    monkeypatch.setattr(InventoryReadAdapter, "to_arg_rows", staticmethod(spy))
    metadata: dict[str, Any] = {}
    calls_before = len(estate.reader.calls)
    payload = inventory_identity_rows(estate.port, SUBSCRIPTIONS, metadata)

    assert seen["resources"] == len(payload["resources"]) == 25_001
    assert seen["queries_done"] == len(estate.reader.calls) > calls_before
    assert metadata == {
        "source": "inventory_scan",
        "generation_id": "gen-1",
        "scope": {"subscription": SUBSCRIPTIONS},
        "row_count": 25_001,
        "complete": True,
    }
    assert len({row["id"] for row in payload["resources"]}) == 25_001


def test_inventory_25001_scan_matches_legacy_arg_shape_and_is_lossless(rows, estate) -> None:
    payload = inventory_identity_rows(estate.port, SUBSCRIPTIONS)

    legacy = sorted(legacy_arg_resources(rows), key=lambda row: row["id"])
    assert_same(
        sorted(payload["resources"], key=lambda row: row["id"]), legacy, "ARG-shaped resources"
    )
    nested = [row for row in payload["resources"] if row["properties"] == NESTED]
    assert len(nested) == len(range(0, len(rows), 250))
    assert all(row["tags"]["owner"].startswith("team-") for row in nested)
    groups = {(row["subscriptionId"], row["resourceGroup"]) for row in legacy}
    assert {
        (row["subscriptionId"], row["resourceGroup"])
        for row in payload["resource_containers"]
        if row["resourceGroup"]
    } == groups


def _container(resource_id: str, name: str, subscription: str, group: str) -> dict[str, Any]:
    return {
        "id": resource_id, "name": name,
        "type": (
            "microsoft.resources/subscriptions/resourcegroups"
            if group else "microsoft.resources/subscriptions"
        ),
        "tenantId": "", "subscriptionId": subscription or name, "resourceGroup": group,
        "location": "", "tags": {}, "properties": {},
    }


def test_inventory_scan_normalizes_identically_to_legacy_arg_path(rows) -> None:
    sample = [row for row in rows if int(row["resource_id"][-5:]) < 1_500]
    small = InventoryScanFixture({"gen-1": sample})
    scanned = inventory_identity_rows(small.port, SUBSCRIPTIONS)
    legacy = {"resources": legacy_arg_resources(sample)}

    containers = []
    for subscription in sorted({row["subscription_id"] for row in sample}):
        containers.append(_container(f"/subscriptions/{subscription}", subscription, "", ""))
    for subscription, group in sorted({(r["subscription_id"], r["resource_group"]) for r in sample}):
        containers.append(_container(
            f"/subscriptions/{subscription}/resourceGroups/{group}", group, subscription, group
        ))
    legacy["resource_containers"] = containers

    scan_graph = Normalizer().normalize(scanned, NOW, run_id="r")
    arg_graph = Normalizer().normalize(legacy, NOW, run_id="r")

    def dump(graph) -> str:
        return json.dumps(
            [graph.entities, graph.relationships], sort_keys=True, default=lambda v: v.__dict__
        )

    assert arg_graph.relationships and arg_graph.entities["ResourceGroup"]
    assert len(sample) == 1_500
    assert_same([dump(scan_graph)], [dump(arg_graph)], "normalized graph")


def test_inventory_25001_pinned_generation_survives_concurrent_new_generation(rows) -> None:
    estate = InventoryScanFixture({
        "gen-1": rows,
        "gen-2": [{**row, "resource_id": f"{row['resource_id']}-next"} for row in rows],
    })
    adapter = InventoryReadAdapter(estate.port)
    scanned: list[InventoryScanBatch] = []
    for batch in adapter.iter_scan_batches(scan_scope(*SUBSCRIPTIONS), batch_size=512):
        scanned.append(batch)
        if len(scanned) == 1:
            estate.publish("gen-2")  # a new generation lands mid-scan

    ids = [row["resource_id"] for batch in scanned for row in batch.resources]
    assert {batch.generation_id for batch in scanned} == {"gen-1"}
    assert_same(ids, expected_order(rows), "pinned scan")
    assert len(set(ids)) == 25_001
    assert not any(resource_id.endswith("-next") for resource_id in ids)
    assert scanned[-1].complete and not any(batch.complete for batch in scanned[:-1])
    # The next ingestion run starts on the newly active generation, whole.
    metadata: dict[str, Any] = {}
    inventory_identity_rows(estate.port, SUBSCRIPTIONS, metadata)
    assert metadata["generation_id"] == "gen-2" and metadata["row_count"] == 25_001


def test_inventory_generation_losing_sql_visibility_aborts_before_normalization(
    rows, monkeypatch
) -> None:
    answers = iter([True, False])
    estate = InventoryScanFixture({"gen-1": rows[:600]}, visible=lambda _g: next(answers))
    monkeypatch.setattr(
        InventoryReadAdapter, "to_arg_rows",
        staticmethod(lambda *_a: pytest.fail("partial scan reached normalization")),
    )
    metadata: dict[str, Any] = {}
    with pytest.raises(InventoryQueryUnavailableError):
        inventory_identity_rows(estate.port, SUBSCRIPTIONS, metadata)
    assert metadata == {}


def _row(index: int) -> dict[str, Any]:
    return {"resource_id": f"/subscriptions/sub-a/providers/x/resource-{index}"}


class _ScriptedPort:
    def __init__(self, batches: list[InventoryScanBatch]) -> None:
        self.batches = batches

    def scan_resources(self, scope, *, batch_size):
        yield from self.batches


@pytest.mark.parametrize(
    ("batches", "reason"),
    [
        (
            [InventoryScanBatch([_row(1)], "g1", 2, False), InventoryScanBatch([_row(2)], "g2", 2, True)],
            "generation changed",
        ),
        (
            [InventoryScanBatch([_row(1)], "g1", 2, False), InventoryScanBatch([_row(2)], "g1", 3, True)],
            "total changed",
        ),
        ([InventoryScanBatch([_row(1)], "g1", 2, False)], "ended before completion"),
        (
            [InventoryScanBatch([_row(1)], "g1", 2, False), InventoryScanBatch([], "g1", 2, False)],
            "did not progress",
        ),
        (
            [InventoryScanBatch([_row(1)], "g1", 2, False), InventoryScanBatch([_row(1)], "g1", 2, True)],
            "duplicate identities",
        ),
        ([InventoryScanBatch([_row(1)], "g1", 2, True)], "count is inconsistent"),
        (
            [InventoryScanBatch([_row(1)], "g1", 1, True), InventoryScanBatch([_row(2)], "g1", 1, True)],
            "continued after completion",
        ),
        ([InventoryScanBatch([_row(1)], "", 1, True)], "generation is invalid"),
        ([InventoryScanBatch([_row(1)], "g1", True, True)], "total is invalid"),
        ([InventoryScanBatch([{"resource_id": ""}], "g1", 1, True)], "identity is invalid"),
        (
            [InventoryScanBatch([_row(i) for i in range(501)], "g1", 501, True)],
            "did not progress",
        ),
    ],
    ids=[
        "generation-drift", "total-drift", "incomplete", "non-progress", "duplicate", "omission",
        "continuation", "missing-generation", "boolean-total", "empty-identity", "oversized-batch",
    ],
)
def test_inventory_scan_aborts_before_normalization_on_integrity_failure(
    batches, reason, monkeypatch
) -> None:
    port = _ScriptedPort(batches)
    with pytest.raises(InventoryQueryUnavailableError, match=reason):
        list(InventoryReadAdapter(port).iter_resources(scan_scope("sub-a")))

    monkeypatch.setattr(
        InventoryReadAdapter, "to_arg_rows",
        staticmethod(lambda *_a: pytest.fail("partial scan reached normalization")),
    )
    metadata: dict[str, Any] = {}
    with pytest.raises(InventoryQueryUnavailableError, match=reason):
        inventory_identity_rows(port, ["sub-a"], metadata)
    assert metadata == {}
