"""SQL-served OS and PaaS group collections with filters and free-text search.

The SQL read port feeds complete, unfiltered, authorized group dictionaries to the
service's own ``_group_page`` (facets before filtering, Python casefold matching,
summaries over matches, page last), so every request the web client can send must
equal the in-memory service's response and cost no more SQL than an unfiltered one.
"""

from __future__ import annotations

import itertools
import json
import random
from types import SimpleNamespace
from typing import Any

import pytest
from inventory_query_scenario import SqliteInventorySqlReader, inventory_query_rows
from inventory_served_parity import served_generation_from, served_port
from test_inventory_sql_narrative import _load_software, _payload

from api.scope import Scope
from intelligence.inventory.product_reader import (
    InventorySqlReadPort,
    ReconciledInventorySqlReadPort,
)
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventorySqlReader,
)
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService
from intelligence.inventory.sql_availability import FabricSqlInventoryAvailability
from intelligence.inventory.sql_routing import inventory_sql_group_collection_eligible

ALL = Scope.unrestricted()
SUB_A = Scope.from_mapping({"subscription": ["sub-a"]})
SUB_B = Scope.from_mapping({"subscription": ["sub-b"]})
NOBODY = Scope.from_mapping({"subscription": ["sub-zzz"]})
SCOPES = [ALL, SUB_A, SUB_B, NOBODY]

_OS_SPECS = [
    ("Windows Server", "2012 R2"), ("Windows Server", "2022"), ("Ubuntu", "18.04"),
    ("Ubuntu", "22.04"), ("Red Hat Enterprise Linux", "7.9"), ("CentOS Linux", "7"),
    ("windows server", "2022"), ("Debian", "12"),
]
_PAAS_SPECS = [
    ("microsoft.web/sites", "S1", "Standard"), ("microsoft.web/sites", "P1v3", "PremiumV3"),
    ("microsoft.web/sites", "", ""), ("microsoft.storage/storageaccounts", "Standard_LRS", "Standard"),
    ("microsoft.sql/servers", "GP_Gen5", "GeneralPurpose"), ("microsoft.web/sites", "s1", "standard"),
    ("microsoft.web/serverfarms", "", "Standard"), ("microsoft.keyvault/vaults", "standard", ""),
]


def _corpus(os_specs=_OS_SPECS, paas_specs=_PAAS_SPECS, rows=None) -> list[dict[str, Any]]:
    """Vary the 25,001-row corpus so every group dimension has several values."""
    result = []
    for sequence, row in enumerate(rows if rows is not None else inventory_query_rows()):
        if row["family"] == "os":
            name, version = os_specs[sequence % len(os_specs)]
            result.append({
                **row, "environment": "prod", "os_name": name, "os_version": version,
                "os_source_type": ("azure_vm", "arc")[(sequence // 5) % 2],
                "review_required": sequence % 11 == 0 and name == "Ubuntu",
            })
        else:
            resource_type, sku, tier = paas_specs[sequence % len(paas_specs)]
            result.append({
                **row, "resource_type": resource_type, "sku": sku, "tier": tier,
                "runtime": "dotnet", "provisioning_state": "Succeeded",
                "os_name": "", "os_version": "",
            })
    return result


def _ports(rows: list[dict[str, Any]]) -> SimpleNamespace:
    sql = SqliteInventorySqlReader({"gen-1": rows})
    _load_software(sql, "gen-1", [])
    source = InventoryService(_payload(rows, []))
    reader = InventorySqlReader(sql)

    def adapter(availability: Any) -> FabricSqlInventoryQueryAdapter:
        return FabricSqlInventoryQueryAdapter(
            reader=reader, generation="gen-1", family_availability_provider=availability,
            sql_generation_visibility_verifier=lambda _generation: True,
        )

    def served() -> ReconciledInventorySqlReadPort:
        """A cold port: its aggregate memo is empty, and it holds no in-memory service."""
        return served_port(
            adapter(lambda _scope, _generation: served_generation_from(
                source, "gen-1"
            ).family_availability()),
            source,
        )

    checked = InventorySqlReadPort(
        adapter=adapter(FabricSqlInventoryAvailability(
            reader=reader, generation="gen-1", source=source, published_software_counts=True
        )),
        source=InventoryReadPort(source),
    )
    return SimpleNamespace(sql=sql, source=source, served=served, checked=checked)


@pytest.fixture(scope="module")
def estate() -> SimpleNamespace:
    return _ports(_corpus())


def _contract(result: dict[str, Any]) -> str:
    """Key order matters for byte-identical responses, so compare serialized forms."""
    return json.dumps(
        {key: result[key] for key in ("data", "total", "warnings")}, default=str
    )


def _routed(result: dict[str, Any]) -> dict[str, Any]:
    drop = {"product_generation_id", "source_engine", "source_table", "evidence"}
    return {key: value for key, value in result.items() if key not in drop}


def _os_request(**overrides: Any) -> dict[str, Any]:
    filters = {"os_name": "", "os_version": "", "source_type": "", "lifecycle": ""}
    filters.update(overrides.pop("filters", {}))
    return {"offset": 0, "limit": 100, "query": "", "filters": filters, **overrides}


def _paas_request(**overrides: Any) -> dict[str, Any]:
    filters = {"provider": "", "resource_type": "", "sku_tier": ""}
    filters.update(overrides.pop("filters", {}))
    return {"offset": 0, "limit": 200, "query": "", "filters": filters, **overrides}


def _singles(request, filters: dict[str, list[str]], queries: list[str]) -> list[dict[str, Any]]:
    requests = [request()]
    requests += [request(filters={name: value}) for name, values in filters.items() for value in values]
    requests += [request(query=query) for query in queries]
    return requests


def _combinations(request, filters: dict[str, list[str]], queries: list[str], count: int):
    """Seeded combinations of every filter value together with a query."""
    names = list(filters)
    pool = [
        {name: value for name, value in zip(names, picked, strict=True)}
        for picked in itertools.product(*(["", *filters[name]] for name in names))
    ]
    chosen = random.Random(471).sample(pool, count)
    return [
        request(filters=combo, query=queries[index % len(queries)])
        for index, combo in enumerate(chosen)
    ]


_OS_FILTERS = {
    "os_name": ["Windows Server", "WINDOWS SERVER", " Windows Server", "windows server ", "Ubuntu",
                "ubuntu", "Debian", "nope", "é"],
    "os_version": ["2022", "7", "7.9", "18.04", "12", "2012 R2", "2012 r2", "none"],
    "source_type": ["azure_vm", "arc", "logs"],
    "lifecycle": ["expired", "expiring", "supported", "review", "EXPIRED", "other"],
}
_OS_QUERIES = ["windows", "  SERVER 2022 ", "server 20", "ubuntu 18", "é", "zzz", " ", "r2", "linux"]
_PAAS_FILTERS = {
    "provider": ["microsoft.web", "MICROSOFT.WEB", "microsoft.sql", "microsoft.storage", "nope", "é"],
    "resource_type": ["microsoft.web/sites", "MICROSOFT.WEB/SITES", "microsoft.keyvault/vaults", "x"],
    "sku_tier": ["S1 / Standard", "s1 / standard", "No SKU", "\u2014 / Standard", "standard / \u2014",
                 "P1v3 / PremiumV3", "none"],
}
_PAAS_QUERIES = ["web", "  SITES s1 ", "premium", "standard_lrs", "keyvault", "é", "zzz", "s1 standard"]
_PAGES = [(0, 100), (0, 1), (1, 2), (3, 2), (1000, 10), (0, 500), (2, 1)]


def _os_requests() -> list[dict[str, Any]]:
    requests = _singles(_os_request, _OS_FILTERS, _OS_QUERIES)
    requests += _combinations(_os_request, _OS_FILTERS, _OS_QUERIES, 8)
    return [
        {**request, "offset": offset, "limit": limit}
        for request, (offset, limit) in zip(requests, itertools.cycle(_PAGES), strict=False)
    ]


def _paas_requests() -> list[dict[str, Any]]:
    requests = _singles(_paas_request, _PAAS_FILTERS, _PAAS_QUERIES)
    requests += _combinations(_paas_request, _PAAS_FILTERS, _PAAS_QUERIES, 60)
    return [
        {**request, "offset": offset, "limit": limit}
        for request, (offset, limit) in zip(requests, itertools.cycle(_PAGES), strict=False)
    ]


def test_corpus_has_several_values_in_every_filter_dimension(estate) -> None:
    os_facets = estate.source.collection(ALL, limit=500)["data"]["facets"]
    paas = estate.source.paas_collection(ALL, limit=500)
    assert len(os_facets["lifecycle"]) >= 2
    assert {item["value"] for item in os_facets["source_type"]} == {"azure_vm", "arc"}
    assert len(os_facets["os_name"]) >= 5 and len(paas["data"]["facets"]["resource_type"]) >= 5
    assert any(group["review_required"] for group in estate.source.collection(ALL, limit=500)["data"]["groups"])
    assert paas["data"]["represented_group_count"] >= 8


@pytest.mark.parametrize("scope", SCOPES)
def test_paas_groups_match_the_in_memory_service_for_every_client_filter(estate, scope) -> None:
    port = estate.served()
    for request in _paas_requests():
        expected = estate.source.paas_collection(scope, **request)
        result = port.paas_collection(scope, **request)
        assert _contract(result) == _contract(expected), request
        assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")
        assert _contract(estate.checked.paas_collection(scope, **request)) == _contract(expected)


@pytest.mark.parametrize("scope", [ALL, SUB_B, NOBODY])
def test_os_groups_match_the_in_memory_service_for_every_client_filter(estate, scope) -> None:
    port = estate.served()
    for request in _os_requests():
        expected = estate.source.collection(scope, **request)
        result = port.os_collection(scope, **request)
        assert _routed(result) == _routed(expected), request
        assert _contract(result) == _contract(expected), request
        assert result["source_engine"].endswith("FabricSqlInventoryQueryAdapter")


def test_filtered_results_are_meaningful_and_facets_precede_filtering(estate) -> None:
    port = estate.served()
    everything = port.paas_collection(ALL, **_paas_request())["data"]
    web = port.paas_collection(
        ALL, **_paas_request(filters={"provider": "Microsoft.Web"}, limit=1)
    )
    assert 0 < web["total"] < everything["represented_group_count"]
    assert len(web["data"]["groups"]) == 1
    assert web["data"]["facets"] == everything["facets"]
    assert web["data"]["represented_group_count"] == everything["represented_group_count"]
    assert web["data"]["summary"]["resource_count"] < everything["summary"]["resource_count"]
    assert port.paas_collection(ALL, **_paas_request(query="zzz"))["total"] == 0
    review = port.os_collection(ALL, **_os_request(filters={"lifecycle": "review"}))
    assert review["data"]["summary"]["review_group_count"] == review["total"] > 0


def test_group_review_required_is_ored_across_rows_while_lifecycle_follows_the_selected_row(estate) -> None:
    served = estate.served().os_collection(ALL, **_os_request(filters={"os_name": "Ubuntu"}))
    expected = estate.source.collection(ALL, **_os_request(filters={"os_name": "Ubuntu"}))
    assert served["data"]["groups"] == expected["data"]["groups"]
    assert any(group["review_required"] for group in served["data"]["groups"])
    assert not all(group["review_required"] for group in estate.source.collection(ALL, limit=500)["data"]["groups"])


def test_case_variant_sku_groups_tie_in_the_same_order_as_the_in_memory_service(estate) -> None:
    request = _paas_request(filters={"resource_type": "microsoft.web/sites"})
    served = estate.served().paas_collection(ALL, **request)
    keys = [group["key"] for group in served["data"]["groups"]]
    assert {"microsoft.web:sites|S1|Standard", "microsoft.web:sites|s1|standard"} <= set(keys)
    assert keys == [group["key"] for group in estate.source.paas_collection(ALL, **request)["data"]["groups"]]


def test_scope_never_widens_for_a_filtered_request(estate) -> None:
    port = estate.served()
    sub_b_rows = sum(
        1 for row in inventory_query_rows() if row["family"] == "paas" and row["subscription_id"] == "sub-b"
    )
    for filters in ({}, {"provider": "microsoft.web"}, {"sku_tier": "S1 / Standard"}):
        wide = port.paas_collection(ALL, **_paas_request(filters=filters))["data"]["summary"]["resource_count"]
        narrow = port.paas_collection(SUB_B, **_paas_request(filters=filters))["data"]["summary"]["resource_count"]
        assert narrow < wide
    everything_in_b = port.paas_collection(SUB_B, **_paas_request())["data"]
    assert everything_in_b["summary"]["resource_count"] == sub_b_rows
    nobody = port.paas_collection(NOBODY, **_paas_request(query="web"))
    assert nobody["total"] == 0 and nobody["data"]["groups"] == []
    assert nobody["data"]["represented_group_count"] == 0


def _counts(estate, scope, call, requests) -> list[int]:
    counts = []
    for request in requests:
        port = estate.served()
        estate.sql.calls.clear()
        call(port, scope, **request)
        counts.append(len(estate.sql.calls))
    return counts


@pytest.mark.parametrize("scope", [ALL, SUB_B])
def test_a_filtered_request_costs_no_more_sql_than_an_unfiltered_one(estate, scope) -> None:
    for call, unfiltered, requests in (
        (lambda port, scope, **kw: port.paas_collection(scope, **kw), _paas_request(), _paas_requests()[:40]),
        (lambda port, scope, **kw: port.os_collection(scope, **kw), _os_request(), _os_requests()[:8]),
    ):
        baseline = _counts(estate, scope, call, [unfiltered])[0]
        assert baseline <= 2
        assert max(_counts(estate, scope, call, requests)) <= baseline


def test_repeated_filtered_requests_reuse_the_memoized_aggregates(estate) -> None:
    port = estate.served()
    port.paas_collection(SUB_A, **_paas_request())
    estate.sql.calls.clear()
    for request in _paas_requests()[:30]:
        port.paas_collection(SUB_A, **request)
    assert estate.sql.calls == []
    port.paas_collection(SUB_B, **_paas_request(query="web"))
    assert len(estate.sql.calls) >= 1  # a different effective scope never reuses another's aggregate


@pytest.mark.parametrize(
    ("sku", "tier"),
    [("Standard\u2013\u00e9", "Standard"), ("S1", "Standard\u2122"), ("S1\u200b", "Stra\u00dfe")],
)
def test_non_ascii_paas_values_match_the_in_memory_service_for_every_request(sku, tier) -> None:
    rows = _corpus(rows=inventory_query_rows()[:200])
    paas = [row for row in rows if row["family"] == "paas"]
    paas[0].update(sku=sku, tier=tier)
    ports = _ports(rows)
    port = ports.served()
    for request in (
        _paas_request(), _paas_request(query="web"), _paas_request(filters={"provider": "microsoft.web"}),
        _paas_request(query="\u00e9"), _paas_request(filters={"sku_tier": sku}),
        _paas_request(query="STRASSE"), _paas_request(filters={"sku_tier": f"{sku} / {tier}"}),
    ):
        assert _contract(port.paas_collection(ALL, **request)) == _contract(
            ports.source.paas_collection(ALL, **request)
        )


def test_non_ascii_requests_over_ascii_data_match_the_in_memory_service(estate) -> None:
    port = estate.served()
    for request in (
        _paas_request(query="caf\u00e9"), _paas_request(filters={"resource_type": "\u0130STANBUL"}),
        _paas_request(query="STRASSE", filters={"provider": "stra\u00dfe"}),
    ):
        assert _contract(port.paas_collection(ALL, **request)) == _contract(
            estate.source.paas_collection(ALL, **request)
        )
    for request in (_os_request(query="caf\u00e9"), _os_request(filters={"os_name": "\u00dc"})):
        assert _contract(port.os_collection(ALL, **request)) == _contract(
            estate.source.collection(ALL, **request)
        )


@pytest.mark.parametrize(("scope", "options", "eligible"), [
    (SUB_A, {"query": "caf\u00e9", "filters": {"os_name": "\u00dc"}}, True),
    (SUB_A, {"query": "", "filters": {"lifecycle": "review"}, "offset": 5, "limit": 10}, True),
    (SUB_A, {"query": None, "filters": None}, True),
    (SUB_A, {"query": "x", "limit": 0}, False),
    (SUB_A, {"query": "x", "limit": 10_001}, False),
    (SUB_A, {"query": 5}, False),
    (SUB_A, {"filters": {"os_name": 5}}, False),
    (SUB_A, {"filters": ["os_name"]}, False),
    # Every environment is routed to SQL: it is matched in Python when SQL cannot compare it.
    (Scope.from_mapping({"subscription": ["sub-a"], "environment": ["pr\u00f6d"]}), {"query": "x"}, True),
    (Scope.from_mapping({"subscription": ["sub-a"], "environment": ["prod"]}), {"query": "x"}, True),
    (Scope.from_mapping({"subscription": ["sub-a"], "subscription_connection": ["c"]}), {}, True),
])
def test_group_collection_routing_eligibility(scope, options, eligible) -> None:
    assert inventory_sql_group_collection_eligible(scope, options) is eligible
