"""Generation-pinned SQL scan parity for the internal full-scope inventory consumers."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import Any

import pytest
from inventory_query_scenario import (
    SqliteInventorySqlReader,
    assert_same,
    inventory_query_rows,
    inventory_service_payload,
)

from api.scope import Scope
from intelligence.inventory.product_reader import InventorySqlReadPort
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService


def _complete(row: dict[str, Any]) -> dict[str, Any]:
    """Carry the fields the SQL tables and the source service must both report."""
    if row["family"] == "os":
        return {**row, "environment": "prod", "os_name": "Windows Server", "os_version": "2022"}
    return {
        **row, "sku": "S1", "tier": "Standard", "runtime": "dotnet",
        "provisioning_state": "Succeeded", "os_name": "", "os_version": "",
    }


ROWS = [_complete(row) for row in inventory_query_rows()]
ALL = Scope.unrestricted()
SUB_A = Scope.from_mapping({"subscription": ["sub-a"]})
SUB_B = Scope.from_mapping({"subscription": ["sub-b"]})
OTHER = Scope.from_mapping({"subscription": ["sub-zzz"]})
EMPTY = Scope.from_mapping({"subscription": ["sub-a"]}).intersect(SUB_B)
SCOPES = {"all": ALL, "sub-a": SUB_A, "sub-b": SUB_B, "other": OTHER, "empty": EMPTY}


class CountingReader:
    def __init__(self, reader: SqliteInventorySqlReader) -> None:
        self.reader = reader
        self.endpoint = reader.endpoint
        self.max_rows: list[int | None] = []

    def query(self, sql: str, parameters: tuple[Any, ...] = (), *, max_rows: int | None = None):
        self.max_rows.append(max_rows)
        return self.reader.query(sql, parameters, max_rows=max_rows)


@pytest.fixture(scope="module")
def sql_reader() -> SqliteInventorySqlReader:
    return SqliteInventorySqlReader({"gen-1": ROWS})


@pytest.fixture(scope="module")
def source_service() -> InventoryService:
    payload = inventory_service_payload(ROWS)
    return InventoryService({
        **payload, "generation_id": "source-generation-1",
        "observed_at": "2026-01-01T00:00:00Z", "query_version": "inventory-main-v1",
    })


def _adapter(reader: Any, *, verifier: Any = lambda _generation: True) -> FabricSqlInventoryQueryAdapter:
    return FabricSqlInventoryQueryAdapter(
        reader=reader, generation="gen-1", sql_generation_visibility_verifier=verifier,
    )


def _digest(rows: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def _scan(adapter: Any, scope: Scope, **kwargs: Any) -> tuple[list[dict[str, Any]], list[InventoryScanBatch]]:
    batches = list(adapter.scan_listing(scope, **kwargs))
    return [row for batch in batches for row in batch.resources], batches


@pytest.mark.parametrize("name", list(SCOPES))
def test_listing_scan_matches_legacy_rows_order_count_and_digest(name, sql_reader, source_service) -> None:
    scope = SCOPES[name]
    legacy = source_service.resources(scope, limit=None)["data"]["resources"]
    rows, batches = _scan(_adapter(sql_reader), scope)

    assert len(rows) == len(legacy)
    assert_same(rows, legacy, f"{name} listing scan")
    assert _digest(rows) == _digest(legacy)
    assert {batch.generation_id for batch in batches} == {"gen-1"}
    assert {batch.total for batch in batches} == {len(legacy)}
    assert [batch.complete for batch in batches][-1] is True
    if name in {"empty", "other"}:
        assert rows == [] and len(batches) == 1


def test_estate_scale_scan_is_batched_and_bounded(sql_reader, source_service) -> None:
    counting = CountingReader(sql_reader)
    rows, batches = _scan(_adapter(counting), ALL)
    assert len(rows) == 25_001 and len({row["resource_id"] for row in rows}) == 25_001
    # One count, then ceil(25001 / 2000) = 13 batches each reading at most batch + 1 rows.
    assert counting.max_rows == [1] + [2_001] * 13 and len(batches) == 13


def test_listing_scan_fails_closed_above_the_row_bound_before_reading_rows(sql_reader) -> None:
    counting = CountingReader(sql_reader)
    with pytest.raises(InventoryQueryUnavailableError):
        list(_adapter(counting).scan_listing(ALL, max_rows=25_000))
    assert counting.max_rows == [1]
    assert len(list(_adapter(sql_reader).scan_listing(ALL, max_rows=25_001))) == 13
    for bad in ({"batch_size": 10_001}, {"batch_size": 0}, {"max_rows": 50_001}, {"max_rows": 0}):
        with pytest.raises(ValueError):
            _adapter(sql_reader).scan_listing(ALL, **bad)


def test_listing_scan_beyond_the_published_cap_is_unavailable_not_truncated() -> None:
    extra = [{**row, "resource_id": f"{row['resource_id']}-dup"} for row in ROWS[:25_000]]
    reader = SqliteInventorySqlReader({"gen-1": [*ROWS, *extra]})
    counting = CountingReader(reader)
    with pytest.raises(InventoryQueryUnavailableError):
        list(_adapter(counting).scan_listing(ALL))
    assert counting.max_rows == [1]
    in_b = sum(row["subscription_id"] == "sub-b" for row in [*ROWS, *extra])
    assert len(_scan(_adapter(counting), SUB_B)[0]) == in_b


def test_listing_scan_requires_visible_generation_before_and_after() -> None:
    checks: list[str] = []

    def visible(generation: str) -> bool:
        checks.append(generation)
        return len(checks) < 2

    reader = SqliteInventorySqlReader({"gen-1": ROWS[:50]})
    with pytest.raises(InventoryQueryUnavailableError):
        list(_adapter(reader, verifier=visible).scan_listing(ALL))
    assert checks == ["gen-1", "gen-1"]
    with pytest.raises(InventoryQueryUnavailableError):
        _adapter(reader, verifier=lambda _generation: False).scan_listing(ALL)


def test_listing_scan_stays_pinned_while_the_pointer_moves() -> None:
    current = ["gen-1"]
    reader = SqliteInventorySqlReader({"gen-1": ROWS[:50], "gen-2": ROWS[50:60]})
    adapter = FabricSqlInventoryQueryAdapter(
        reader=reader, active_generation_provider=lambda: current[0],
        sql_generation_visibility_verifier=lambda _generation: True,
    )
    batches = adapter.scan_listing(ALL, batch_size=7)
    current[0] = "gen-2"
    rows = [row for batch in batches for row in batch.resources]
    assert len(rows) == 50 and {row["resource_id"] for row in rows} <= {r["resource_id"] for r in ROWS[:50]}


def _port(sql_reader: Any, service: InventoryService, **kwargs: Any) -> InventorySqlReadPort:
    return InventorySqlReadPort(adapter=_adapter(sql_reader, **kwargs), source=InventoryReadPort(service))


@pytest.mark.parametrize("name", list(SCOPES))
def test_sql_export_rows_are_identical_to_the_verified_source_export(name, sql_reader, source_service) -> None:
    scope = SCOPES[name]
    expected = InventoryReadPort(source_service).export_rows(scope)
    captured = _port(sql_reader, source_service).export_rows(scope)

    assert captured.rows == expected.rows and len(captured.rows) == len(expected.rows)
    assert _digest(captured.rows) == _digest(expected.rows)
    assert (captured.generation_id, captured.query_version, captured.observed_at) == (
        "source-generation-1", "inventory-main-v1", "2026-01-01T00:00:00Z",
    )


def test_complete_listing_with_availability_matches_source_and_pins_generation(
    sql_reader, source_service,
) -> None:
    availability = source_service.family_availability()
    adapter = FabricSqlInventoryQueryAdapter(
        reader=sql_reader, generation="gen-1",
        sql_generation_visibility_verifier=lambda _generation: True,
        family_availability_provider=lambda _scope, _generation: availability,
    )
    port = InventorySqlReadPort(adapter=adapter, source=InventoryReadPort(source_service))
    for scope in SCOPES.values():
        reference = InventoryReadPort(source_service).list_all_resources(scope)
        result = port.list_all_resources(scope)
        assert {k: v for k, v in result.items() if k not in {
            "product_generation_id", "source_engine", "source_table",
        }} == reference
        assert result["product_generation_id"] == "gen-1"


def test_export_fails_closed_when_sql_and_source_differ(sql_reader, source_service) -> None:
    snapshot = source_service.snapshot
    drifted = InventoryService(replace(
        snapshot, observations=snapshot.observations[:-1],
    ))
    with pytest.raises(InventoryQueryUnavailableError):
        _port(sql_reader, drifted).export_rows(ALL)


class _ScriptedAdapter:
    """An adapter whose scan misbehaves the way a mid-flight generation change would."""

    def __init__(self, batches: list[InventoryScanBatch]) -> None:
        self.batches = batches

    def scan_listing(self, scope: Scope, *, batch_size: int, max_rows: int):
        yield from self.batches


def _scripted_port(service: InventoryService, batches: list[InventoryScanBatch]) -> InventorySqlReadPort:
    return InventorySqlReadPort(adapter=_ScriptedAdapter(batches), source=InventoryReadPort(service))


def test_export_fails_closed_on_generation_change_or_inconsistent_scan(source_service) -> None:
    rows = InventoryReadPort(source_service).export_rows(SUB_B).rows
    half = len(rows) // 2
    good = [
        InventoryScanBatch(rows[:half], "gen-1", len(rows), False),
        InventoryScanBatch(rows[half:], "gen-1", len(rows), True),
    ]
    assert _scripted_port(source_service, good).export_rows(SUB_B).rows == rows
    bad_scans = {
        "generation changed": [good[0], replace(good[1], generation_id="gen-2")],
        "total changed": [good[0], replace(good[1], total=len(rows) + 1)],
        "ended early": [good[0]],
        "continued after completion": [replace(good[0], complete=True), good[1]],
        "omission": [good[0], InventoryScanBatch(rows[half:-1], "gen-1", len(rows), True)],
        "duplicate": [good[0], InventoryScanBatch([*rows[half:], rows[0]], "gen-1", len(rows), True)],
        "empty batch": [InventoryScanBatch([], "gen-1", len(rows), False), *good],
    }
    for name, scripted in bad_scans.items():
        with pytest.raises(InventoryQueryUnavailableError):
            _scripted_port(source_service, scripted).export_rows(SUB_B)
        with pytest.raises(InventoryQueryUnavailableError):
            _scripted_port(source_service, scripted).list_all_resources(SUB_B)
        assert name


def test_sql_containment_matches_the_source_projection_at_estate_scale(sql_reader, source_service) -> None:
    for scope in SCOPES.values():
        reference = InventoryReadPort(source_service).list_containment(scope)
        assert _adapter(sql_reader).list_containment(scope) == reference
        assert _port(sql_reader, source_service).list_containment(scope) == reference


def test_export_and_listing_above_the_scan_bound_are_unavailable_not_truncated(source_service) -> None:
    class Oversized:
        def scan_listing(self, scope: Scope, *, batch_size: int, max_rows: int):
            raise InventoryQueryUnavailableError("Inventory SQL scan exceeds its row bound")

    port = InventorySqlReadPort(adapter=Oversized(), source=InventoryReadPort(source_service))
    with pytest.raises(InventoryQueryUnavailableError):
        port.export_rows(ALL)
    with pytest.raises(InventoryQueryUnavailableError):
        port.list_all_resources(ALL)
