"""The Copilot inventory drilldown reads through the inventory read port.

Every outcome must equal what the retired direct ``InventoryService`` call produced,
under the in-memory port and the SQL-routed port alike.
"""

from __future__ import annotations

import json

import pytest
from inventory_scope_scenario import OS_KEY, PAAS_KEY, SOFTWARE_KEY, estate, scope_for
from inventory_served_parity import without_row_evidence
from test_inventory_sql_routing import product

from api.errors import ApiError, ErrorCode
from api.routers import copilot
from api.routers.copilot import (
    CanonicalInventorySelector,
    _inventory_executor,
    _server_inventory_result,
)
from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    InventorySqlReader,
)
from intelligence.inventory.software_groups import (
    SoftwareReadMetadata,
    SqlSoftwareGroupReader,
)
from intelligence.inventory.sql_routing import SqlRoutedInventoryReadPort
from operations.tools import STATUS_UNAVAILABLE

__all__ = ["estate", "product"]

SCOPES = (
    "unrestricted", "sub-a", "sub-b", "sub-absent", "env-prod", "env-dev", "env-absent",
    "business-service", "owner", "sub-a-env-prod", "disjoint-subscription",
    "disjoint-subscription-with-env",
)
GROUPS = {
    "os": (OS_KEY, "Ubuntu|22.04", "Missing OS|0"),
    "software": (SOFTWARE_KEY, "Example App|9.9", "Missing|1"),
    "paas": (PAAS_KEY, "microsoft.sql:servers|Unknown|Unknown", "microsoft.none:x|Unknown|Unknown"),
}
CASES = [(family, key) for family, keys in GROUPS.items() for key in keys]


class _Context:
    """The slice of the API context the drilldown touches, with no in-memory service."""

    provider_runtime = None

    def __init__(self, port):
        self._port = port
        self.inventory_read_port_provider = lambda: port

    def inventory_read_port(self):
        return self._port

    def resolve_provider(self, name):
        raise AssertionError(f"drilldown must not resolve provider {name!r}")


def _software_reader(estate):
    legacy = estate.legacy
    return SqlSoftwareGroupReader(
        reader=InventorySqlReader(estate.sql), generation=estate.product.generation,
        metadata=lambda: SoftwareReadMetadata(
            legacy.generation_id, legacy.observed_at, legacy.query_version
        ),
        mappings=lambda: legacy.mapping_repository.read().mappings,
    )


def _port(name, estate):
    if name == "in-memory":
        return estate.local
    return SqlRoutedInventoryReadPort(
        estate.provider, estate.legacy.eol_review,
        software_group_provider=lambda: _software_reader(estate),
    )


def _drilldown(port, family, key, scope):
    selector = CanonicalInventorySelector(family=family, resource_selector=f"group:{key}")
    return _inventory_executor(selector)(
        "inventory_resources", {}, context=_Context(port), scope=scope
    )


def _legacy(estate, family, key, scope):
    """What the drilldown returned before it read through the port."""
    service = estate.legacy
    if family == "software":
        name, version = key.split("|", 1)
        result = service.software_detail(name, version, scope, offset=0, limit=25)
    elif family == "os":
        result = service.detail(key, scope, offset=0, limit=25)
    else:
        result = service.paas_detail(key, scope, offset=0, limit=25)
    return _server_inventory_result(result)


def _bytes(result):
    """Serialize a drilldown result without citations, which SQL serves per generation."""
    payload = without_row_evidence(result.to_dict())
    payload.pop("evidence", None)
    return json.dumps(payload, sort_keys=True, default=str)


@pytest.mark.parametrize("implementation", ["in-memory", "sql-routed"])
@pytest.mark.parametrize("scope_name", SCOPES)
@pytest.mark.parametrize(("family", "key"), CASES)
def test_group_drilldown_is_identical_to_the_direct_service_result(
    estate, implementation, scope_name, family, key
):
    scope = scope_for(scope_name)
    actual = _drilldown(_port(implementation, estate), family, key, scope)
    assert _bytes(actual) == _bytes(_legacy(estate, family, key, scope))


def test_drilldown_covers_present_empty_and_warned_outcomes(estate):
    port = _port("sql-routed", estate)
    present = _drilldown(port, "os", OS_KEY, scope_for("unrestricted"))
    assert present.status == "ok" and present.data["total"] == 3
    absent = _drilldown(port, "os", "Missing OS|0", scope_for("unrestricted"))
    assert absent.status == "empty"
    unattributable = _drilldown(port, "paas", PAAS_KEY, scope_for("business-service"))
    assert unattributable.status == "empty"


def test_unattributable_dimension_reports_its_warning(estate):
    result = _drilldown(_port("sql-routed", estate), "software", SOFTWARE_KEY, scope_for("owner"))
    assert result.status == "empty"
    assert result == _legacy(estate, "software", SOFTWARE_KEY, scope_for("owner"))


@pytest.mark.parametrize("scope_name", SCOPES)
def test_software_collection_port_methods_agree_across_implementations(estate, scope_name):
    scope = scope_for(scope_name)
    expected = _server_inventory_result(
        estate.legacy.software_collection(scope, offset=0, limit=25)
    )
    in_memory = _server_inventory_result(
        _port("in-memory", estate).software_collection(scope, offset=0, limit=25)
    )
    routed_raw = _port("sql-routed", estate).software_collection(scope, offset=0, limit=25)
    routed = _server_inventory_result(routed_raw)
    assert _bytes(in_memory) == _bytes(expected)
    assert "product_generation_id" in routed_raw
    assert routed_raw["evidence"][0]["source_engine"].endswith("SqlSoftwareGroupReader")
    assert routed.status == expected.status
    assert routed.warning == expected.warning
    assert routed.data == expected.data


def test_software_collection_without_a_reader_is_unavailable_never_in_memory(estate):
    port = SqlRoutedInventoryReadPort(estate.provider, estate.legacy.eol_review)
    with pytest.raises(InventoryQueryUnavailableError):
        port.software_collection(scope_for("sub-a"), offset=0, limit=25)


def test_selectorless_family_requests_still_use_the_tool_route(estate, monkeypatch):
    seen = []
    monkeypatch.setattr(
        copilot, "call_tool", lambda name, arguments, **_: seen.append((name, dict(arguments)))
    )
    _inventory_executor(CanonicalInventorySelector(family="software"))(
        "inventory_resources", {}, context=_Context(estate.local), scope=scope_for("sub-a")
    )
    assert seen == [("inventory_resources", {"family": "software"})]


@pytest.mark.parametrize(("family", "key"), [
    ("os", OS_KEY), ("software", SOFTWARE_KEY), ("paas", PAAS_KEY),
])
def test_sql_routed_drilldown_never_resolves_the_in_memory_service(estate, family, key):
    port = _port("sql-routed", estate)
    result = _drilldown(port, family, key, scope_for("unrestricted"))
    assert result.status == "ok"
    served = (
        port.software_detail("Example App", "1.0", scope_for("unrestricted"))
        if family == "software"
        else (port.os_detail if family == "os" else port.paas_detail)(key, scope_for("unrestricted"))
    )
    assert "product_generation_id" in served


def test_api_errors_map_to_an_unavailable_result_with_the_error_message(estate):
    class Failing:
        def os_detail(self, *args, **kwargs):
            raise ApiError(ErrorCode.PROVIDER_UNAVAILABLE, "inventory is down", {})

    result = _drilldown(Failing(), "os", OS_KEY, scope_for("sub-a"))
    assert result.status == STATUS_UNAVAILABLE and result.warning == "inventory is down"


def test_provider_failures_map_to_the_generic_warning(estate):
    from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

    class Failing:
        def paas_detail(self, *args, **kwargs):
            raise InventoryQueryUnavailableError("sql down")

    result = _drilldown(Failing(), "paas", PAAS_KEY, scope_for("sub-a"))
    assert result.status == STATUS_UNAVAILABLE
    assert result.warning == "The scoped inventory provider failed to answer"


def test_the_drilldown_passes_the_server_scope_and_bounds_to_the_port():
    calls = []

    class Port:
        def software_detail(self, name, version, scope, *, offset, limit):
            calls.append((name, version, scope.to_dict(), offset, limit))

    scope = scope_for("sub-a")
    result = _drilldown(Port(), "software", "App|2.0", scope)
    assert result.status == "empty"
    assert calls == [("App", "2.0", {"subscription": ["sub-a"]}, 0, 25)]
