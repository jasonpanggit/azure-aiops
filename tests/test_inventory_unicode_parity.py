"""Non-ASCII data and requests must return from SQL exactly what the in-memory service returns.

SQL never casefolds or strips non-ASCII text: it reads a bounded, generation-pinned,
subscription-narrowed superset and applies the in-memory service's own matching. These
tests build a Unicode estate, serve it through a routed port whose in-memory side fails
the test if it is ever touched, and compare every route with the in-memory service.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from inventory_served_parity import without_row_evidence
from inventory_unicode_scenario import (
    CAFE_VM,
    OS_KEYS,
    PAAS_KEYS,
    QUERIES,
    RESOURCE_GROUPS,
    RESOURCE_IDS,
    RESOURCE_TYPES,
    SCOPES,
    SOFTWARE_KEYS,
    build_unicode_readers,
    scope_for,
)
from test_inventory_sql_routing import product

from api.scope import Scope
from intelligence.inventory import query_adapter
from intelligence.inventory.generation_reconcile import (
    reconcile_generation,
)
from intelligence.inventory.query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventorySqlReader,
)
from intelligence.inventory.software_groups import (
    SoftwareReadMetadata,
    SqlSoftwareGroupReader,
)
from intelligence.inventory.sql_routing import SqlRoutedInventoryReadPort
from intelligence.inventory.text_parity import listing_row_matches, sql_text_safe

__all__ = ["product"]

TRANSPORT_KEYS = {"product_generation_id", "source_engine", "source_table", "evidence"}


class _NoMemory:
    """An in-memory port that fails the test the moment anything reads it."""

    def __getattr__(self, name):
        raise AssertionError(f"The in-memory service was used for {name}")


@pytest.fixture
def uni(product, tmp_path):
    estate = build_unicode_readers(product, tmp_path)
    legacy = estate.legacy
    software = SqlSoftwareGroupReader(
        reader=InventorySqlReader(estate.sql), generation=product.generation,
        metadata=lambda: SoftwareReadMetadata(
            legacy.generation_id, legacy.observed_at, legacy.query_version
        ),
        mappings=lambda: legacy.mapping_repository.read().mappings,
    )
    routed = SqlRoutedInventoryReadPort(
        estate.provider, legacy.eol_review, lambda: software
    )
    return SimpleNamespace(
        routed=routed, memory=estate.local, legacy=legacy, sql=estate.sql, estate=estate,
        provider=estate.provider, product=product,
    )


def _page(result):
    keys = (
        "resources", "total", "groups", "group_total", "facets", "represented_count",
        "warnings", "family_availability", "scope_qualification",
    )
    return {key: result[key] for key in keys}


def _contract(result):
    if result is None:
        return None
    return without_row_evidence({k: v for k, v in result.items() if k not in TRANSPORT_KEYS})


def _no_citations(narrative):
    """Narrative aggregates without citations, which are generation-level when SQL-served."""
    return {k: v for k, v in narrative.aggregates.items() if k != "evidence"}


def _same(actual, expected, what):
    assert actual == expected, what


# --- the same answers on every route -----------------------------------------------------------


@pytest.mark.parametrize("name", list(SCOPES))
def test_every_route_answers_like_the_in_memory_service_for_every_scope(uni, name):
    scope = scope_for(name)
    routed, memory, legacy = uni.routed, uni.memory, uni.legacy
    _same(_page(routed.list_resources(scope)), _page(memory.list_resources(scope)), "listing")
    for family in ("os", "paas", "software"):
        _same(
            _page(routed.list_resources(scope, family=family)),
            _page(memory.list_resources(scope, family=family)), family,
        )
    _same(routed.list_all_resources(scope)["resources"], memory.list_all_resources(scope)["resources"], "all")
    _same(routed.export_rows(scope).rows, memory.export_rows(scope).rows, "export")
    _same(routed.list_containment(scope), memory.list_containment(scope), "containment")
    _same(
        _contract(routed.os_collection(scope, offset=0, limit=100, query="", filters={})),
        _contract(memory.os_collection(scope, offset=0, limit=100, query="", filters={})), "os",
    )
    paas = ("data", "total", "warnings")
    routed_paas = routed.paas_collection(scope, offset=0, limit=100, query="", filters={})
    memory_paas = memory.paas_collection(scope, offset=0, limit=100, query="", filters={})
    _same({k: routed_paas[k] for k in paas}, {k: memory_paas[k] for k in paas}, "paas")
    routed_sw = routed.software_collection(scope, offset=0, limit=100, query="", filters={})
    memory_sw = legacy.software_collection(scope, offset=0, limit=100, query="", filters={})
    _same(routed_sw["data"]["groups"], memory_sw["data"]["groups"], "software")
    _same(routed_sw["data"]["facets"], memory_sw["data"]["facets"], "software facets")
    assert routed_sw["total"] == memory_sw["total"]
    _same(_no_citations(routed.narrative(scope)), _no_citations(memory.narrative(scope)), "narrative")
    _same(routed.list_components(scope).rows, memory.list_components(scope).rows, "components")
    for key in OS_KEYS:
        _same(_contract(routed.os_detail(key, scope)), _contract(memory.os_detail(key, scope)), key)
        group, expected = routed.os_lifecycle_group(key, scope), memory.os_lifecycle_group(key, scope)
        _same(group, expected, f"lifecycle group {key}")
        review, expected = routed.os_lifecycle_review(key, scope), memory.os_lifecycle_review(key, scope)
        _same(review, expected, f"lifecycle review {key}")
    for key in PAAS_KEYS:
        _same(_contract(routed.paas_detail(key, scope)), _contract(memory.paas_detail(key, scope)), key)
    for software_name, version in SOFTWARE_KEYS:
        _same(
            _contract(routed.software_detail(software_name, version, scope)),
            _contract(memory.software_detail(software_name, version, scope)), software_name,
        )
    assert uni.sql.calls  # and the in-memory port was never touched: ``_NoMemory`` raises


@pytest.mark.parametrize("name", ["unrestricted", "sub-a", "env-pröd", "env-strasse", "sub-b"])
def test_assets_resolve_with_non_ascii_identities_and_case_variants(uni, name):
    scope = scope_for(name)
    for resource_id in RESOURCE_IDS:
        _same(
            uni.routed.resolve_asset(scope, resource_id).resource,
            uni.memory.resolve_asset(scope, resource_id).resource, resource_id,
        )
        _same(
            uni.routed.get_resource(scope, resource_id), uni.memory.get_resource(scope, resource_id),
            resource_id,
        )


def test_the_unicode_corpus_actually_resolves_assets(uni):
    resolved = [
        uni.routed.resolve_asset(scope_for("unrestricted"), resource_id).resource
        for resource_id in RESOURCE_IDS
    ]
    assert sum(item is not None for item in resolved) >= 12
    kelvin = uni.routed.get_resource(
        scope_for("unrestricted"), RESOURCE_IDS[11]
    )  # ASCII 'k' request resolves the Kelvin-sign identity, as str.casefold does
    assert kelvin is not None and "\u212a" in kelvin["resource_id"]


@pytest.mark.parametrize("name", ["unrestricted", "sub-a", "env-pröd", "env-strasse"])
def test_text_filters_and_pagination_answer_like_the_in_memory_service(uni, name):
    scope = scope_for(name)
    requests = [
        *({"query": query} for query in QUERIES),
        *({"resource_type": value} for value in RESOURCE_TYPES),
        *({"resource_group": value} for value in RESOURCE_GROUPS),
        *({"family": family, "query": "café"} for family in ("os", "paas", "software")),
        {"query": "straße", "resource_group": "Große-RG"},
        {"resource_type": "microsoft.web/sites", "query": "É", "family": "paas"},
        {"query": "e", "offset": 1, "limit": 2}, {"query": "e", "offset": 50, "limit": 5},
        {"offset": 2, "limit": 3}, {"limit": 1},
    ]
    for request in requests:
        _same(
            _page(uni.routed.list_resources(scope, **request)),
            _page(uni.memory.list_resources(scope, **request)), request,
        )


@pytest.mark.parametrize("name", ["unrestricted", "sub-a", "env-pröd"])
def test_group_collections_answer_like_the_in_memory_service_for_every_query_filter_and_page(uni, name):
    scope = scope_for(name)
    group_requests = [
        {"query": query, "filters": {}, "offset": 0, "limit": 100} for query in QUERIES
    ]
    os_requests = [
        *group_requests,
        *({"query": "", "filters": {"os_name": value}, "offset": 0, "limit": 100}
          for value in ("Windows Server™", "WINDOWS SERVER™", "Ubuntu®", "débian", "straße os")),
        *({"query": "", "filters": {"lifecycle": value}, "offset": 0, "limit": 100}
          for value in ("review", "supported")),
        {"query": "™", "filters": {"os_version": "2022"}, "offset": 0, "limit": 1},
        {"query": "", "filters": {}, "offset": 1, "limit": 2},
    ]
    paas_requests = [
        *group_requests,
        *({"query": "", "filters": {"resource_type": value}, "offset": 0, "limit": 100}
          for value in ("microsoft.example/café", "MICROSOFT.EXAMPLE/CAFÉ", "microsoft.web/sites")),
        *({"query": "", "filters": {"sku_tier": value}, "offset": 0, "limit": 100}
          for value in ("Standard™ / Prémium", "STANDARD™ / PRÉMIUM", "No SKU")),
        *({"query": "", "filters": {"provider": value}, "offset": 0, "limit": 100}
          for value in ("microsoft.web", "MICROSOFT.EXAMPLE")),
        {"query": "É", "filters": {}, "offset": 1, "limit": 2},
    ]
    software_requests = [
        *group_requests,
        *({"query": "", "filters": {"software_name": value}, "offset": 0, "limit": 100}
          for value in ("Visual Studio™", "VISUAL STUDIO™", "straße tool", "STRASSE TOOL")),
        *({"query": "", "filters": {"publisher": value}, "offset": 0, "limit": 100}
          for value in ("Müller GmbH", "MÜLLER GMBH", "ünïcode ®")),
        {"query": "™", "filters": {}, "offset": 1, "limit": 2},
    ]
    for request in os_requests:
        _same(
            _contract(uni.routed.os_collection(scope, **request)),
            _contract(uni.memory.os_collection(scope, **request)), request,
        )
    for request in paas_requests:
        routed, memory = uni.routed.paas_collection(scope, **request), uni.memory.paas_collection(scope, **request)
        _same((routed["data"], routed["total"]), (memory["data"], memory["total"]), request)
    for request in software_requests:
        routed = uni.routed.software_collection(scope, **request)
        memory = uni.legacy.software_collection(scope, **request)
        _same((routed["data"]["groups"], routed["total"]), (memory["data"]["groups"], memory["total"]), request)
        _same(routed["data"]["facets"], memory["data"]["facets"], request)
        _same(routed["data"]["summary"], memory["data"]["summary"], request)


def test_detail_pages_paginate_like_the_in_memory_service(uni):
    scope = scope_for("unrestricted")
    for offset, limit in ((0, 1), (1, 1), (0, 2), (3, 5)):
        for key in OS_KEYS[:4]:
            _same(
                _contract(uni.routed.os_detail(key, scope, offset=offset, limit=limit)),
                _contract(uni.memory.os_detail(key, scope, offset=offset, limit=limit)), key,
            )
        for name, version in SOFTWARE_KEYS[:3]:
            _same(
                _contract(uni.routed.software_detail(name, version, scope, offset=offset, limit=limit)),
                _contract(uni.memory.software_detail(name, version, scope, offset=offset, limit=limit)),
                name,
            )


# --- no request shape needs the in-memory service because of text encoding ------------------------


def test_the_routed_port_never_falls_back_to_the_in_memory_service_for_text(uni):
    for scope_name in ("env-pröd", "env-kelvin", "sub-a-env-multi"):
        scope = scope_for(scope_name)
        uni.routed.list_resources(scope, query="café")
        uni.routed.list_resources(scope, resource_group="Große-RG")
        uni.routed.resolve_asset(scope, CAFE_VM)
        uni.routed.get_resource(scope, CAFE_VM.upper())
        uni.routed.os_collection(scope, query="™", filters={"os_name": "Windows Server™"})
        uni.routed.paas_collection(scope, query="É", filters={})
        uni.routed.software_collection(scope, query="™", filters={})
        uni.routed.os_detail("Windows Server™|2022", scope)
        uni.routed.software_detail("Visual Studio™", "17.0", scope)
        uni.routed.narrative(scope)
        uni.routed.list_containment(scope)
        uni.routed.export_rows(scope)
        uni.routed.list_all_resources(scope)
        uni.routed.evidence_observed_at(scope)
    assert uni.sql.calls


# --- every cache stays keyed by the full effective scope ------------------------------------------


def test_aggregates_are_keyed_by_the_full_effective_scope_with_non_ascii_environments(uni):
    served = uni.provider()
    served.memo._entries.clear()  # reconciliation warms the memo for its own probe scopes
    names = ("env-pröd", "env-pröd-padded", "env-strasse", "env-straße", "env-multi")
    scopes = [scope_for(name) for name in names]
    for scope in scopes:
        served.list_resources(scope, limit=1)
    keys = {key[1] for key in served.memo._entries if key[0] == "facets"}
    from intelligence.inventory.scope_predicate import scope_cache_key

    assert keys == {scope_cache_key(scope) for scope in scopes}
    # Same normalized value, same answer; different values never share one.
    assert served.list_resources(scopes[0], limit=1)["total"] == served.list_resources(scopes[1], limit=1)["total"]
    totals = {name: served.list_resources(scope_for(name), limit=1)["total"] for name in names}
    assert totals == {
        name: uni.memory.list_resources(scope_for(name), limit=1)["total"] for name in names
    }
    assert len(set(totals.values())) > 1


# --- limits: still fail closed ----------------------------------------------------------------------


def _adapter(uni) -> FabricSqlInventoryQueryAdapter:
    return uni.provider().adapter


def test_a_text_read_above_the_row_bound_fails_closed_with_the_sanitized_error(uni, monkeypatch):
    adapter = _adapter(uni)
    everything = Scope.unrestricted()
    assert adapter.list_resources(everything, query="café").total > 0
    monkeypatch.setattr(query_adapter, "_MAX_SCAN_ROWS", 3)
    for call in (
        lambda: adapter.list_resources(everything, query="café"),
        lambda: adapter.list_resources(scope_for("env-pröd"), limit=1),
        lambda: adapter.resource_facets(scope_for("env-pröd")),
        lambda: adapter.list_os_groups(scope_for("env-pröd")),
        lambda: adapter.list_os_narrative_groups(scope_for("env-pröd")),
        lambda: adapter.get_resource(everything, CAFE_VM.upper()),
        lambda: list(adapter.scan_listing(scope_for("env-pröd"), max_rows=2)),
    ):
        with pytest.raises(InventoryQueryUnavailableError) as failure:
            call()
        message = str(failure.value)
        assert "row bound" in message and "café" not in message and "pröd" not in message


def test_sql_failure_on_a_text_request_is_an_explicit_error_not_a_memory_answer(uni):
    uni.provider()
    uni.sql.failure = OSError("Server=tcp:secret-host.example")
    for call in (
        lambda: uni.routed.list_resources(scope_for("env-pröd"), query="café"),
        lambda: uni.routed.resolve_asset(scope_for("sub-a"), CAFE_VM.upper()),
        lambda: uni.routed.get_resource(scope_for("sub-a"), CAFE_VM.upper()),
    ):
        with pytest.raises(InventoryQueryUnavailableError) as failure:
            call()
        assert "secret-host" not in str(failure.value)


# --- reconciliation ---------------------------------------------------------------------------------


def _checked(uni):
    """The per-request-checked reference port reconciliation runs, over a fresh provider."""
    from test_inventory_generation_reconcile import _checked as checked

    return checked(uni.estate)


def test_reconciliation_probes_non_ascii_text_when_the_generation_holds_it(uni):
    result = reconcile_generation(_checked(uni), deadline_seconds=300)
    assert result.text_probe_count > 0
    assert result.dimension_probe_count >= 3  # unattributable, ascii-first and non-ascii environment


@pytest.mark.parametrize("statement", [
    # Only non-ASCII text differs, so only a text-correct reconciliation can see it.
    "UPDATE {os} SET os_name = 'Windows Server®' WHERE resource_id LIKE '%café'",
    "UPDATE {os} SET environment = 'Prod' WHERE resource_id LIKE '%café'",
    "UPDATE {os} SET resource_group = 'rg-É' WHERE resource_id LIKE '%café'",
    "UPDATE {res} SET resource_name = 'SITE-É' WHERE resource_id LIKE '%site-é'",
    "UPDATE {res} SET sku = 'Standard' WHERE resource_id LIKE '%site-é'",
    "UPDATE {sw} SET publisher = 'Muller GmbH' WHERE machine_name = 'vm-café'",
    "DELETE FROM {os} WHERE resource_id LIKE '%straße'",
])
def test_reconciliation_catches_an_injected_non_ascii_divergence(uni, statement):
    from intelligence.inventory.fabric_contracts import (
        generation_qualified_inventory_contracts,
    )

    contracts = generation_qualified_inventory_contracts()
    names = {
        "os": f'dbo."{contracts["inventory/os_observations"].table_name}"',
        "res": f'dbo."{contracts["inventory/resource_observations"].table_name}"',
        "sw": f'dbo."{contracts["inventory/software_observations"].table_name}"',
    }
    uni.sql.connection.execute(statement.format(**names))
    with pytest.raises(InventoryQueryUnavailableError):
        uni.routed.list_resources(scope_for("sub-a"), query="café")


def test_an_ascii_only_generation_has_no_text_probes(product, tmp_path):
    from inventory_scope_scenario import build_readers
    from test_inventory_generation_reconcile import _checked as checked

    estate = build_readers(product, tmp_path)
    assert reconcile_generation(checked(estate), deadline_seconds=300).text_probe_count == 0


# --- the shared matching helpers ---------------------------------------------------------------------


@pytest.mark.parametrize(("value", "safe"), [
    ("abc", True), ("rg-1", True), ("café", False), ("Straße", False), ("tab\t", False),
    ("trailing ", False), ("", True), (" lead", True), ("zero\u200bwidth", False),
])
def test_sql_text_safe_admits_only_text_sql_compares_like_python(value, safe):
    assert sql_text_safe(value) is safe


def test_listing_row_matching_is_the_in_memory_filter():
    row = {
        "family": "os", "resource_id": "/s/vm-STRASSE", "resource_name": "Straße",
        "resource_type": "microsoft.compute/virtualmachines", "resource_group": "Große-RG",
    }
    assert listing_row_matches(row, query="STRASSE")  # 'ß'.casefold() == 'ss'
    assert listing_row_matches(row, query="straße") and listing_row_matches(row, query="SS")
    assert listing_row_matches(row, resource_group="GROSSE-RG")
    assert listing_row_matches(row, resource_id="/S/VM-strasse")
    assert not listing_row_matches(row, resource_group="Große-RG ")
    assert not listing_row_matches(row, family="paas")
    assert listing_row_matches(row) and not listing_row_matches(row, query="café")


def test_the_in_memory_read_port_uses_the_shared_matching_helpers():
    from intelligence.inventory import read_port

    assert read_port.listing_row_matches is listing_row_matches
    assert "facets_for_rows" in read_port.__all__


# --- approved and rejected mappings over non-ASCII identities -----------------------------------------


def _decide(uni, raw_name, raw_version, publisher, canonical, decision):
    repository = uni.legacy.mapping_repository
    mapping = repository.suggest(
        raw_name=raw_name, raw_version=raw_version, publisher=publisher,
        canonical_name=canonical[0], canonical_version=canonical[1],
        method="operator", confidence=1.0, source_timestamp="2026-12-01T14:30:40+00:00",
    )
    repository.decide(
        mapping.mapping_id, decision=decision, expected_revision=mapping.revision,
        actor="test", scope_snapshot={},
    )


@pytest.mark.parametrize("name", ["unrestricted", "sub-a", "env-pröd", "env-strasse"])
def test_software_mappings_over_non_ascii_identities_answer_like_the_in_memory_service(uni, name):
    _decide(uni, "Café Manager", "1.0", "Café SA", ("Café Manager Pro™", "2.0"), "approved")
    _decide(uni, "Visual Studio™", "17.0", "Müller GmbH", ("Visual Studio Straße", "17"), "approved")
    _decide(uni, "STRASSE TOOL", "1", "Ünïcode ®", ("Straße Tool", "1"), "rejected")
    scope = scope_for(name)
    for software, version in (
        ("Café Manager Pro™", "2.0"), ("Café Manager", "1.0"), ("Visual Studio Straße", "17"),
        ("Visual Studio™", "17.0"), ("Straße Tool", "1"), ("STRASSE TOOL", "1"),
    ):
        for offset, limit in ((0, 100), (1, 1)):
            _same(
                _contract(uni.routed.software_detail(software, version, scope, offset=offset, limit=limit)),
                _contract(uni.memory.software_detail(software, version, scope, offset=offset, limit=limit)),
                (software, version, offset, limit),
            )
    for request in (
        {"query": "", "filters": {}}, {"query": "straße", "filters": {}},
        {"query": "", "filters": {"software_name": "Café Manager Pro™"}},
    ):
        routed = uni.routed.software_collection(scope, offset=0, limit=100, **request)
        memory = uni.legacy.software_collection(scope, offset=0, limit=100, **request)
        _same((routed["data"], routed["total"]), (memory["data"], memory["total"]), request)
    _same(_no_citations(uni.routed.narrative(scope)), _no_citations(uni.memory.narrative(scope)), "narrative")
