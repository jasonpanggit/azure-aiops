"""A scope the inventory cannot attribute is an empty page that says so, never a silent one.

Row, total, authorization and 404 semantics are locked by the scope characterization
tests; these tests cover only the added ``scope_dimension_not_attributable`` warning.
"""

from __future__ import annotations

import pytest
from inventory_scope_routes import build_client, call
from inventory_scope_scenario import SCOPES, estate, scope_for
from test_inventory_scope_characterization import NOT_ATTRIBUTABLE
from test_inventory_sql_routing import _staged, product

from api.scope import Scope
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.scope_attribution import (
    SCOPE_DIMENSION_NOT_ATTRIBUTABLE,
    scope_dimension_warnings,
)

__all__ = ["estate", "product"]

IMPLEMENTATIONS = ("in-memory", "sql-routed")
SECRET = "tok-secret-value"
PREFIX = f"{SCOPE_DIMENSION_NOT_ATTRIBUTABLE}: "
ALL = "os,software,paas"
WARNED_ROUTES = ("resources", "os", "paas", "software", "narrative")


def _port(name, estate):
    return InventoryReadPort(estate.legacy) if name == "in-memory" else _staged(estate)


def _coded(response):
    assert response.status_code == 200
    return [w for w in response.json().get("warnings", []) if w.startswith(PREFIX)]


def _warning(dimensions, families):
    (text,) = scope_dimension_warnings(
        Scope.from_mapping({dimension: ["x"] for dimension in dimensions.split(",")}),
        families.split(","),
    )
    return text


def test_warning_names_dimensions_and_families_in_a_stable_machine_readable_shape():
    (text,) = scope_dimension_warnings(Scope.from_mapping({"owner": ["x"], "region": ["y"]}))
    assert text.startswith(
        f"{PREFIX}dimensions=owner,region; families={ALL}. "
    )
    assert scope_dimension_warnings(
        Scope.from_mapping({"environment": ["prod"], "business_service": ["x"]})
    )[0].startswith(f"{PREFIX}dimensions=business_service,environment; families={ALL}. ")
    (env,) = scope_dimension_warnings(Scope.from_mapping({"environment": ["prod"]}))
    assert env.startswith(f"{PREFIX}dimensions=environment; families=paas. ")


@pytest.mark.parametrize("families", ["os", "software", "os,software"])
def test_environment_is_attributable_for_os_and_software(families):
    assert scope_dimension_warnings(Scope.from_mapping({"environment": ["prod"]}), families.split(",")) == []


@pytest.mark.parametrize("scope", [
    {}, {"subscription": ["sub-a"]}, {"subscription": ["sub-a", "sub-b"]},
])
def test_supported_scopes_are_never_warned(scope):
    assert scope_dimension_warnings(Scope.from_mapping(scope)) == []


def test_an_unsatisfiable_scope_is_not_attributed_to_a_dimension():
    disjoint = Scope.from_mapping({"subscription": ["a"]}).intersect(
        Scope.from_mapping({"subscription": ["b"], "owner": ["x"]})
    )
    assert scope_dimension_warnings(disjoint) == []


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("dimension", NOT_ATTRIBUTABLE)
def test_every_warned_route_names_the_dimension_and_every_family(
    estate, tmp_path, implementation, dimension
):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    scope = {dimension: [SECRET]}
    expected = {
        "resources": _warning(dimension, ALL), "narrative": _warning(dimension, ALL),
        "os": _warning(dimension, "os"), "paas": _warning(dimension, "paas"),
        "software": _warning(dimension, "software"),
    }
    assert set(expected) == set(WARNED_ROUTES)
    for route, text in expected.items():
        assert _coded(call(client, route, scope)) == [text], route


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_environment_warns_for_paas_only(estate, tmp_path, implementation):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    scope = SCOPES["env-prod"]
    paas = _warning("environment", "paas")
    assert _coded(call(client, "paas", scope)) == [paas]
    assert _coded(call(client, "resources", scope)) == [paas]
    assert _coded(call(client, "narrative", scope)) == [paas]
    assert _coded(call(client, "os", scope)) == []
    assert _coded(call(client, "software", scope)) == []
    assert _coded(call(client, "os-detail", scope)) == []
    assert _coded(call(client, "software-detail", scope)) == []


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("name", ["unrestricted", "sub-a", "sub-b", "sub-absent", "sub-a-or-b"])
def test_supported_scopes_carry_no_new_warning(estate, tmp_path, implementation, name):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    for route in (*WARNED_ROUTES, "os-detail", "paas-detail", "software-detail"):
        response = call(client, route, SCOPES[name])
        if response.status_code == 200:
            assert _coded(response) == [], (name, route)


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_the_connection_warning_is_kept_alongside_the_coded_one(estate, tmp_path, implementation):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    warnings = call(client, "resources", SCOPES["connection"]).json()["warnings"]
    assert any(w.startswith(PREFIX + "dimensions=subscription_connection;") for w in warnings)
    assert any("lacks trusted connection attribution" in w for w in warnings)


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("dimension", (*NOT_ATTRIBUTABLE, "environment"))
def test_no_response_echoes_a_supplied_scope_value(estate, tmp_path, implementation, dimension):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    for route in WARNED_ROUTES:
        response = call(client, route, {dimension: [SECRET]})
        assert all(SECRET not in w for w in response.json().get("warnings", [])), route


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_rows_availability_and_404_bodies_are_unchanged_by_the_warning(
    estate, tmp_path, implementation
):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    plain = call(client, "resources", {}).json()["data"]
    warned = call(client, "resources", SCOPES["business-service"]).json()["data"]
    # Availability states are untouched (row counts are already scope-dependent).
    assert {k: v["state"] for k, v in warned["family_availability"].items()} == {
        k: v["state"] for k, v in plain["family_availability"].items()
    }
    assert warned["resources"] == [] and "warnings" not in warned
    for route in ("os-detail", "paas-detail", "software-detail", "asset-vm-prod"):
        body = call(client, route, SCOPES["business-service"]).json()
        assert "warnings" not in body
        assert set(body["error"]["details"]) - {"correlation_id"} == {
            "scope_qualification", "scope_qualification_reason",
        }
        assert SCOPE_DIMENSION_NOT_ATTRIBUTABLE not in str(body)


def test_in_memory_and_sql_routed_warnings_are_identical_for_every_scope(estate):
    memory, routed = _port("in-memory", estate), _port("sql-routed", estate)
    for name in SCOPES:
        scope = scope_for(name)
        assert routed.list_resources(scope)["warnings"] == memory.list_resources(scope)["warnings"]
        assert routed.os_collection(scope)["warnings"] == memory.os_collection(scope)["warnings"]
        assert routed.paas_collection(scope)["warnings"] == memory.paas_collection(scope)["warnings"]
        assert routed.list_all_resources(scope)["warnings"] == memory.list_all_resources(scope)["warnings"]
