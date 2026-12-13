"""SQL-native PaaS groups and resource facets must equal the in-memory projection."""

from __future__ import annotations

from typing import Any

import pytest
from inventory_query_scenario import (
    SqlCall,
    SqliteInventorySqlReader,
    inventory_query_rows,
    inventory_service_payload,
)

from api.scope import Scope
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService

CORPUS = inventory_query_rows()
SUB_A = Scope.from_mapping({"subscription": ["sub-a"]})
SUB_B = Scope.from_mapping({"subscription": ["sub-b"]})
NOBODY = Scope.from_mapping({"subscription": ["sub-missing"]})
ALL = Scope.unrestricted()
FILTERS = {"provider": "", "resource_type": "", "sku_tier": ""}


class SpyReader:
    def __init__(self, reader: SqliteInventorySqlReader) -> None:
        self.reader, self.endpoint, self.calls = reader, reader.endpoint, []

    def query(self, sql: str, parameters: tuple[Any, ...] = (), *, max_rows: int | None = None):
        self.calls.append(SqlCall(sql, tuple(parameters), max_rows))
        return self.reader.query(sql, parameters, max_rows=max_rows)


def _row(index: int, family: str, subscription: str, group: str, resource_type: str,
         sku: Any = None, tier: Any = None, resource_id: str | None = None) -> dict[str, Any]:
    base = dict(CORPUS[0])
    return {
        **base, "family": family, "subscription_id": subscription, "resource_group": group,
        "tenant_id": f"tenant-{subscription}", "resource_type": resource_type,
        "resource_name": f"name-{index}", "sku": sku, "tier": tier,
        "resource_id": resource_id or (
            f"/subscriptions/{subscription}/resourceGroups/{group}"
            f"/providers/{resource_type}/res-{index:03d}"
        ),
    }


def _sample() -> list[dict[str, Any]]:
    web, sql_db, redis = "microsoft.web/sites", "microsoft.sql/servers/databases", "microsoft.cache/redis"
    rows = [
        _row(1, "paas", "sub-a", "rg-1", web, "S1", "Standard"),
        _row(2, "paas", "sub-a", "rg-1", web, "S1", "Standard"),
        _row(3, "paas", "sub-a", "rg-2", web, "P1v3", "PremiumV3"),
        _row(4, "paas", "sub-a", "rg-2", web),  # Unknown / Unknown
        _row(5, "paas", "sub-a", "rg-3", web, "", ""),  # empty strings are also Unknown
        _row(6, "paas", "sub-a", "rg-3", sql_db, "", "GeneralPurpose"),  # tier only
        _row(7, "paas", "sub-a", "rg-3", sql_db, "Basic", ""),  # sku only
        _row(8, "paas", "sub-a", "rg-4", redis, "C1", "Standard"),  # single-row group
        _row(9, "paas", "sub-a", "rg-4", redis, "c1", "standard"),  # case-distinct key
        _row(10, "paas", "sub-b", "rg-9", web, "S1", "Standard"),  # foreign subscription
        _row(11, "os", "sub-a", "rg-1", "microsoft.compute/virtualmachines"),
        _row(12, "os", "sub-a", "rg-5", "microsoft.compute/virtualmachines"),
        _row(13, "os", "sub-b", "rg-9", "microsoft.compute/virtualmachines"),
    ]
    # A merged key whose first row by resource id carries the literal 'Unknown'.
    rows.append(_row(14, "paas", "sub-a", "rg-6", web, "Unknown", "Unknown",
                     resource_id="/subscriptions/sub-a/resourceGroups/rg-0/providers/x/a-first"))
    rows.append(_row(15, "paas", "sub-a", "rg-6", web, None, None,
                     resource_id="/subscriptions/sub-a/resourceGroups/rg-0/providers/x/z-last"))
    return rows


def _fixtures(rows: list[dict[str, Any]], *, extra_generation: list[dict[str, Any]] | None = None):
    generations = {"gen-1": rows, "gen-2": extra_generation or []}
    spy = SpyReader(SqliteInventorySqlReader(generations))
    adapter = FabricSqlInventoryQueryAdapter(
        reader=spy, generation="gen-1", sql_generation_visibility_verifier=lambda _g: True
    )
    service = InventoryService(inventory_service_payload(rows))
    return adapter, service, spy


@pytest.fixture(scope="module")
def sample():
    return _fixtures(_sample(), extra_generation=[
        {**row, "resource_id": row["resource_id"] + "-next"} for row in _sample()
    ])


@pytest.fixture(scope="module")
def corpus():
    return _fixtures(CORPUS)


def _expected_facets(service: InventoryService, scope: Scope) -> dict[str, Any]:
    result = InventoryReadPort(service).list_resources(scope, limit=1)
    return {"facets": result["facets"], "represented_count": result["represented_count"]}


@pytest.mark.parametrize("scope", [SUB_A, SUB_B, ALL, NOBODY])
@pytest.mark.parametrize("fixture_name", ["sample", "corpus"])
def test_facets_equal_in_memory_for_every_scope(request, fixture_name, scope) -> None:
    adapter, service, _spy = request.getfixturevalue(fixture_name)
    facets = adapter.resource_facets(scope)
    expected = _expected_facets(service, scope)
    assert facets.facets == expected["facets"]
    assert facets.represented_count == expected["represented_count"]
    assert facets.generation_id == "gen-1"


@pytest.mark.parametrize("scope", [SUB_A, SUB_B, ALL, NOBODY])
@pytest.mark.parametrize("window", [(0, None), (0, 1), (0, 3), (1, 2), (4, 3), (50, 10)])
@pytest.mark.parametrize("fixture_name", ["sample", "corpus"])
def test_paas_groups_equal_in_memory_for_every_scope_and_window(
    request, fixture_name, scope, window
) -> None:
    adapter, service, _spy = request.getfixturevalue(fixture_name)
    offset, limit = window
    page = adapter.list_paas_groups(scope, offset=offset, limit=limit)
    expected = service.paas_collection(scope, offset=offset, limit=limit, filters=FILTERS)
    assert page.data == {key: expected["data"][key] for key in page.data}
    assert set(page.data) == {"groups", "facets", "represented_group_count", "summary"}
    assert page.total == expected["total"]
    assert page.row_count == expected["data"]["source_status"]["paas"]["row_count"]


def test_unknown_defaults_ordering_and_single_row_groups(sample) -> None:
    adapter, service, _spy = sample
    groups = adapter.list_paas_groups(SUB_A).data["groups"]
    by_key = {group["key"]: group for group in groups}
    assert "microsoft.web:sites|Unknown|Unknown" in by_key
    assert by_key["microsoft.web:sites|Unknown|Unknown"]["resource_count"] == 4
    assert by_key["microsoft.sql:servers:databases|Unknown|GeneralPurpose"]["resource_count"] == 1
    assert by_key["microsoft.sql:servers:databases|Basic|Unknown"]["resource_count"] == 1
    assert [group["key"].casefold() for group in groups] == sorted(
        group["key"].casefold() for group in groups
    )
    assert groups == service.paas_collection(SUB_A, filters=FILTERS)["data"]["groups"]


def test_empty_scope_returns_no_groups_and_zero_counts(sample) -> None:
    adapter, _service, _spy = sample
    page = adapter.list_paas_groups(NOBODY)
    assert page.data["groups"] == [] and page.total == 0 and page.row_count == 0
    facets = adapter.resource_facets(NOBODY)
    assert facets.represented_count == 0
    assert facets.facets == {"family": [], "resource_type": [], "resource_group": []}


def test_scope_and_generation_never_widen(sample) -> None:
    adapter, _service, spy = sample
    spy.calls.clear()
    in_a = adapter.list_paas_groups(SUB_A)
    in_b = adapter.list_paas_groups(SUB_B)
    everything = adapter.list_paas_groups(ALL)
    # gen-2 holds a duplicate of every row and must never be counted.
    assert in_a.row_count == 11 and in_b.row_count == 1 and everything.row_count == 12
    assert adapter.resource_facets(SUB_B).represented_count == 2
    for call in spy.calls[:2]:
        assert ("sub-a" in call.parameters) != ("sub-b" in call.parameters)
        assert call.parameters[0] == "gen-1" and call.parameters[1] in {"sub-a", "sub-b"}
        assert "[subscription_scope_key]" in call.sql
        assert call.sql.count("?") == len(call.parameters)
    # An environment filters paas groups to nothing and an unattributable dimension to
    # nothing, both without SQL; neither widens to the subscription's rows.
    spy.calls.clear()
    assert adapter.list_paas_groups(
        Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]})
    ).row_count == 0
    facets = adapter.resource_facets(
        Scope.from_mapping({"subscription": ["sub-a"], "subscription_connection": ["demo"]})
    )
    assert facets.represented_count == 0 and not spy.calls


def test_sql_round_trips_are_bounded(sample) -> None:
    adapter, _service, spy = sample
    spy.calls.clear()
    adapter.list_paas_groups(SUB_A, offset=2, limit=3)
    assert len(spy.calls) == 1 and spy.calls[0].max_rows
    spy.calls.clear()
    adapter.resource_facets(SUB_A)
    assert len(spy.calls) == 1 and spy.calls[0].max_rows


@pytest.mark.parametrize("column", ["sku", "tier", "resource_type"])
@pytest.mark.parametrize(
    "value", ["Stándard", "Standard™", "S1\u200b", "S1\u00a0P", "Stra\u00dfe", "\u0130stanbul"]
)
def test_non_ascii_grouped_values_equal_the_in_memory_groups(column, value) -> None:
    # Published resource types are casefolded; every published value is stripped.
    rows = _sample()
    rows[0] = {**rows[0], column: value.casefold() if column == "resource_type" else value}
    adapter, service, _spy = _fixtures(rows)
    page = adapter.list_paas_groups(SUB_A)
    expected = service.paas_collection(SUB_A, filters=FILTERS)
    assert page.data == {key: expected["data"][key] for key in page.data}
    assert page.total == expected["total"]
    assert page.row_count == expected["data"]["source_status"]["paas"]["row_count"]


@pytest.mark.parametrize("column", ["resource_group", "resource_type"])
@pytest.mark.parametrize("value", ["rg-é", "rg-\u00a01", "rg-1\u200b", "Gro\u00dfe-RG"])
def test_non_ascii_facet_values_equal_the_in_memory_facets(column, value) -> None:
    rows = _sample()
    rows[0] = {**rows[0], column: value.casefold() if column == "resource_type" else value}
    adapter, service, _spy = _fixtures(rows)
    for scope in (SUB_A, ALL):
        facets = adapter.resource_facets(scope)
        expected = _expected_facets(service, scope)
        assert facets.facets == expected["facets"]
        assert facets.represented_count == expected["represented_count"]


def test_non_ascii_resource_id_groups_equal_the_in_memory_groups() -> None:
    web = "microsoft.web/sites"
    mergeable = [
        _row(1, "paas", "sub-a", "rg-é", web, "Unknown", "Unknown", resource_id="/s/é/a"),
        _row(2, "paas", "sub-a", "rg-é", web, None, None, resource_id="/s/é/b"),
        _row(3, "paas", "sub-a", "rg-é", web, "S1", "Standard", resource_id="/s/É/c"),
    ]
    adapter, service, _spy = _fixtures(mergeable)
    assert adapter.list_paas_groups(SUB_A).data["groups"] == (
        service.paas_collection(SUB_A, filters=FILTERS)["data"]["groups"]
    )
    plain = [_row(1, "paas", "sub-a", "rg-é", web, "S1", "Standard", resource_id="/s/é/a")]
    adapter, service, _spy = _fixtures(plain)
    assert adapter.list_paas_groups(SUB_A).data["groups"] == (
        service.paas_collection(SUB_A, filters=FILTERS)["data"]["groups"]
    )


def test_invalid_pages_are_rejected(sample) -> None:
    adapter, _service, _spy = sample
    with pytest.raises(ValueError):
        adapter.list_paas_groups(SUB_A, offset=-1)
    with pytest.raises(ValueError):
        adapter.list_paas_groups(SUB_A, limit=0)
