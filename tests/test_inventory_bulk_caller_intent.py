"""Whole-inventory consumers are converted by intent, never by blind substitution.

``scan_listing`` preserves the paged listing projection and order; ``scan_resources``
prefers the provider (onboarding) projection. Both are generation-pinned, count-checked
and bounded, and a scan above its cap is unavailable, never truncated.
"""

from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from typing import Any

import pytest
from inventory_query_scenario import SqliteInventorySqlReader
from inventory_scope_scenario import SQL_SERVED, estate, scope_for
from test_inventory_scan_consumers import (
    ALL,
    ROWS,
    SCOPES,
    CountingReader,
    _adapter,
)
from test_inventory_sql_routing import _staged, product

from api.errors import ApiError, ErrorCode
from api.routers.inventory import _export_capture
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
)
from onboarding.inventory_read_adapter import InventoryReadAdapter

__all__ = ["estate", "product"]


def _bytes(value: Any, *, ordered: bool = False) -> str:
    """Serialize rows; key order is only significant between two SQL projections."""
    return json.dumps(value, sort_keys=not ordered, default=str)


def _paged(adapter: Any, scope: Any, size: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    while True:
        page = adapter.list_resources(scope, offset=len(rows), limit=size)
        rows.extend(page.resources)
        if not page.has_more:
            return rows


def _scanned(adapter: Any, scope: Any, method: str, **kwargs: Any) -> list[dict[str, Any]]:
    return [row for batch in getattr(adapter, method)(scope, **kwargs) for row in batch.resources]


@pytest.mark.parametrize("name", sorted(SQL_SERVED))
def test_listing_scan_equals_paged_listing_for_every_scenario_scope(estate, name) -> None:
    adapter = estate.provider().adapter
    scope = scope_for(name)
    scanned = _scanned(adapter, scope, "scan_listing", batch_size=3)
    assert _bytes(scanned, ordered=True) == _bytes(_paged(adapter, scope, 2), ordered=True)
    assert _bytes(scanned) == _bytes(estate.local.list_resources(scope)["resources"])


@pytest.mark.parametrize("name", list(SCOPES))
def test_listing_scan_equals_paged_listing_on_the_25001_row_corpus(name) -> None:
    adapter = _adapter(SqliteInventorySqlReader({"gen-1": ROWS}))
    scope = SCOPES[name]
    assert _bytes(_scanned(adapter, scope, "scan_listing"), ordered=True) == _bytes(
        _paged(adapter, scope, 10_000), ordered=True
    )


@pytest.mark.parametrize("name", sorted(SQL_SERVED))
def test_provider_scan_differs_from_listing_scan_on_os_rows_only(estate, name) -> None:
    adapter = estate.provider().adapter
    scope = scope_for(name)
    listing = _scanned(adapter, scope, "scan_listing")
    provider = _scanned(adapter, scope, "scan_resources", batch_size=3)
    assert [row["resource_id"] for row in listing] == [row["resource_id"] for row in provider]
    for left, right in zip(listing, provider, strict=True):
        if left["family"] == "os":
            assert left != right and set(left) ^ set(right) == {"source_type"}
        else:
            assert left == right
    if any(row["family"] == "os" for row in listing):
        assert listing != provider


@pytest.mark.parametrize("name", sorted(SQL_SERVED))
def test_export_and_complete_listing_are_byte_identical_to_the_source(estate, name) -> None:
    scope = scope_for(name)
    sql_port, local = estate.provider(), estate.local
    export = sql_port.export_rows(scope)
    assert _bytes(export.rows) == _bytes(local.export_rows(scope).rows)
    assert export.generation_id == local.export_rows(scope).generation_id
    listing = sql_port.list_all_resources(scope)
    assert _bytes(listing["resources"]) == _bytes(local.list_all_resources(scope)["resources"])
    routed = _staged(estate)
    assert _bytes(routed.export_rows(scope).rows) == _bytes(export.rows)
    assert _bytes(routed.list_all_resources(scope)["resources"]) == _bytes(listing["resources"])


@pytest.mark.parametrize("name", sorted(SQL_SERVED))
def test_identity_adapter_reads_the_provider_projection_of_the_scan(estate, name) -> None:
    scope = scope_for(name)
    adapter = estate.provider().adapter
    port = SimpleNamespace(scan_resources=adapter.scan_resources)
    rows = InventoryReadAdapter(port).resources(scope)
    assert _bytes(rows) == _bytes(_scanned(adapter, scope, "scan_resources"))


@pytest.mark.parametrize("method", ["scan_listing", "scan_resources"])
def test_scan_above_the_bound_is_unavailable_before_any_row_is_read(method) -> None:
    counting = CountingReader(SqliteInventorySqlReader({"gen-1": ROWS[:300]}))
    with pytest.raises(InventoryQueryUnavailableError, match="row bound"):
        list(getattr(_adapter(counting), method)(ALL, max_rows=299))
    assert counting.max_rows == [1]
    assert len(_scanned(_adapter(counting), ALL, method, max_rows=300)) == 300
    for bad in ({"max_rows": 50_001}, {"max_rows": 0}, {"max_rows": True}):
        with pytest.raises(ValueError):
            getattr(_adapter(counting), method)(ALL, **bad)


@pytest.mark.parametrize("method", ["scan_listing", "scan_resources"])
def test_scan_default_cap_is_the_published_maximum(method) -> None:
    default = inspect.signature(getattr(FabricSqlInventoryQueryAdapter, method)).parameters["max_rows"]
    assert default.default == 50_000


def test_identity_adapter_without_a_scan_is_unavailable_not_a_whole_snapshot_read() -> None:
    class PagedOnly:
        def list_resources(self, scope: Any, **kwargs: Any) -> dict[str, Any]:
            raise AssertionError("whole-snapshot reads are not a fallback")

    with pytest.raises(InventoryQueryUnavailableError):
        InventoryReadAdapter(PagedOnly()).resources(ALL)


def test_export_route_reports_an_oversized_scan_as_the_sanitized_unavailable() -> None:
    class Oversized:
        def export_rows(self, scope: Any) -> Any:
            raise InventoryQueryUnavailableError("Inventory SQL scan exceeds its row bound")

    port = Oversized()
    context = SimpleNamespace(
        provider_runtime=None, inventory_read_port_provider=lambda: port,
        inventory_read_port=lambda: port,
    )
    with pytest.raises(ApiError) as raised:
        _export_capture(context, ALL)
    assert raised.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert raised.value.message == "The selected inventory SQL export is unavailable"
    assert raised.value.details == {"capability": "inventory", "provider_state": "unavailable"}
    assert "bound" not in raised.value.message
