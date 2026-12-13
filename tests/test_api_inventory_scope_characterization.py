"""Characterize inventory route outcomes per scope, implementation and principal.

Tests lock today's observable HTTP behaviour so that moving non-subscription scope
dimensions onto SQL cannot change status codes, empty-vs-unavailable outcomes,
warnings, qualification or authorization. Per-scope digests live in
``fixtures/inventory_scope_routes_characterization.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from inventory_scope_routes import (
    MISSING_ASSET,
    ROUTES,
    build_client,
    call,
    digest,
    headers,
    route_shapes,
    shape,
)
from inventory_scope_scenario import (
    SCOPES,
    SITE_A,
    SOFTWARE_KEY,
    SQL_SERVED,
    SUB_1,
    UBUNTU_KEY,
    VM_B,
    estate,
)
from test_inventory_scope_characterization import (
    COMPONENT_OUTCOMES,
    COMPONENT_SCOPES,
    MAPPING_VISIBILITY,
    component_observations,
    mapping_repository,
)
from test_inventory_sql_routing import _staged, product

from api.errors import ErrorCode
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.service import InventoryService, InventorySnapshot

__all__ = ["estate", "product"]

GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures" / "inventory_scope_routes_characterization.json").read_text()
)
IMPLEMENTATIONS = ("in-memory", "sql-routed")
SERVED_NAMES = sorted(SQL_SERVED)
# Text SQL cannot casefold is matched in Python over a bounded read; it is still SQL-served.
NON_ASCII_SCOPES = {
    "environment-non-ascii": {"environment": ["pr\u00f6d"]},
    "environment-sharp-s": {"subscription": ["sub-a"], "environment": ["Stra\u00dfe", "PROD"]},
}


def _port(name, estate):
    return InventoryReadPort(estate.legacy) if name == "in-memory" else _staged(estate)


def _body(response):
    """Status and body without the per-request correlation id."""
    body = response.json()
    error = body.get("error")
    if error:
        details = {k: v for k, v in (error.get("details") or {}).items() if k != "correlation_id"}
        return response.status_code, {**error, "details": details}
    return response.status_code, body


def test_golden_covers_every_scope_and_route():
    assert set(GOLDEN) == set(SCOPES)
    assert all(set(routes) == set(ROUTES) for routes in GOLDEN.values())


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("name", list(SCOPES))
def test_every_route_and_scope_matches_the_locked_digest(estate, tmp_path, implementation, name):
    shapes = route_shapes(estate, _port(implementation, estate), SCOPES[name], tmp_path)
    assert {route: digest(route, outcome) for route, outcome in shapes.items()} == GOLDEN[name]


@pytest.mark.parametrize("name", list(SCOPES))
def test_sql_routed_routes_answer_exactly_like_the_in_memory_routes(estate, tmp_path, name):
    memory = route_shapes(estate, _port("in-memory", estate), SCOPES[name], tmp_path / "memory")
    routed = route_shapes(estate, _port("sql-routed", estate), SCOPES[name], tmp_path / "routed")
    assert routed == memory


def test_environment_scope_serves_os_and_software_but_never_paas_over_http(estate, tmp_path):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    resources = shape("resources", call(client, "resources", SCOPES["env-prod"]))
    assert resources["names"] == ["vm-b", "vm-caps", "vm-prod"]
    assert resources["facets"]["family"] == {"os": 3}
    assert resources["scope_qualification"] == {"status": "supported", "unsupported_dimensions": []}
    # Family availability is whole-snapshot, not scoped: PaaS reads "ready" with zero rows.
    assert resources["family_availability"]["paas"] == {"state": "ready", "row_count": 0}
    assert shape("paas", call(client, "paas", SCOPES["env-prod"]))["groups"] == {}
    assert call(client, "asset-vm-prod", SCOPES["env-prod"]).status_code == 200
    assert call(client, "asset-site-a", SCOPES["env-prod"]).status_code == 404
    assert shape("software", call(client, "software", SCOPES["env-prod"]))["groups"] == {
        "Example App|1.0": 2
    }


@pytest.mark.parametrize("name", [
    "business-service", "connection", "application", "owner", "support-team", "region",
    "criticality", "sub-a-business-service",
])
def test_unattributable_dimension_is_an_empty_ok_page_not_an_error_or_unavailable(
    estate, tmp_path, name
):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    resources = shape("resources", call(client, "resources", SCOPES[name]))
    assert resources["status"] == 200 and resources["total"] == 0 and resources["names"] == []
    for route in ("os", "paas", "software"):
        outcome = shape(route, call(client, route, SCOPES[name]))
        assert outcome["status"] == 200 and outcome["groups"] == {} and outcome["total"] == 0
    for route in ("os-detail", "paas-detail", "software-detail", "asset-vm-prod"):
        assert call(client, route, SCOPES[name]).status_code == 404
    narrative = shape("narrative", call(client, "narrative", SCOPES[name]))
    assert narrative["status"] == 200
    export = call(client, "export-create", SCOPES[name])
    assert export.status_code == 400
    assert export.json()["error"]["message"] == (
        "Inventory capture requires 1\u201350000 rows; narrow the selected scope"
    )


def test_connection_is_the_only_unsupported_qualification_and_it_reaches_404_details(
    estate, tmp_path
):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    for name in SCOPES:
        for route in ("asset-vm-b", "os-detail-absent", "paas-detail-absent",
                      "software-detail-absent"):
            response = call(client, route, SCOPES[name])
            if response.status_code != 404:
                continue
            details = response.json()["error"]["details"]
            connection = "subscription_connection" in SCOPES[name]
            assert details["scope_qualification"] == ("unsupported" if connection else "supported")
            assert details["scope_qualification_reason"] == (
                "connection_attribution_unavailable" if connection else ""
            )


def test_finding_os_lifecycle_404_omits_scope_qualification_details(estate, tmp_path):
    """Observed inconsistency: sibling 404s carry scope_qualification, this one does not."""
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    lifecycle = call(client, "os-lifecycle", SCOPES["connection"])
    sibling = call(client, "os-detail", SCOPES["connection"])
    assert lifecycle.status_code == sibling.status_code == 404
    assert lifecycle.json()["error"]["details"].keys() == {"correlation_id"}
    assert sibling.json()["error"]["details"]["scope_qualification"] == "unsupported"


# (out-of-scope lookup, absent lookup) for the same request scope.
LOOKUP_PAIRS = {
    "asset": (
        ("get", "/api/v1/inventory/asset", {"resource_id": VM_B}, {"subscription": ["sub-a"]}),
        ("get", "/api/v1/inventory/asset", {"resource_id": MISSING_ASSET},
         {"subscription": ["sub-a"]}),
    ),
    "asset-environment": (
        ("get", "/api/v1/inventory/asset", {"resource_id": SITE_A}, {"environment": ["prod"]}),
        ("get", "/api/v1/inventory/asset", {"resource_id": MISSING_ASSET},
         {"environment": ["prod"]}),
    ),
    "os": (
        ("get", f"/api/v1/inventory/os/{UBUNTU_KEY}", {}, {"subscription": ["sub-b"]}),
        ("get", "/api/v1/inventory/os/Nope|0", {}, {"subscription": ["sub-b"]}),
    ),
    "paas": (
        ("get", "/api/v1/inventory/paas/microsoft.sql:servers|Unknown|Unknown", {},
         {"subscription": ["sub-b"]}),
        ("get", "/api/v1/inventory/paas/microsoft.none:none|Unknown|Unknown", {},
         {"subscription": ["sub-b"]}),
    ),
    "software": (
        ("get", f"/api/v1/inventory/software/{SOFTWARE_KEY}", {}, {"environment": ["unknown"]}),
        ("get", "/api/v1/inventory/software/Nope|0", {}, {"environment": ["unknown"]}),
    ),
    "os-lifecycle": (
        ("get", f"/api/v1/inventory/os/{UBUNTU_KEY}/lifecycle", {}, {"subscription": ["sub-b"]}),
        ("get", "/api/v1/inventory/os/Nope|0/lifecycle", {}, {"subscription": ["sub-b"]}),
    ),
}


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("kind", LOOKUP_PAIRS)
def test_absent_and_out_of_scope_lookups_return_the_identical_404_body(
    estate, tmp_path, implementation, kind
):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)

    def fetch(spec):
        method, path, params, scope = spec
        query = [(d, v) for d, values in scope.items() for v in values] + list(params.items())
        return getattr(client, method)(path, params=query, headers=headers("admin"))

    hidden, absent = (fetch(spec) for spec in LOOKUP_PAIRS[kind])
    assert hidden.status_code == absent.status_code == 404
    hidden_status, hidden_body = _body(hidden)
    absent_status, absent_body = _body(absent)
    assert hidden_body == absent_body
    assert hidden_status == absent_status


def test_the_target_of_each_hidden_lookup_really_exists_in_another_scope(estate, tmp_path):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    assert call(client, "asset-vm-b", SCOPES["sub-b"]).status_code == 200
    assert client.get(
        f"/api/v1/inventory/os/{UBUNTU_KEY}", params={"subscription": "sub-a"},
        headers=headers("admin"),
    ).status_code == 200
    assert call(client, "paas-detail", SCOPES["sub-b"]).status_code == 200
    assert call(client, "software-detail", SCOPES["env-prod"]).status_code == 200


# (principal, requested scope) -> (status, effective scope, resources, error message prefix)
GREEN = ["site-a", "sql-a", "vm-caps", "vm-dev", "vm-prod", "vm-unknown"]
ALL = ["site-a", "site-b", "sql-a", "vm-b", "vm-caps", "vm-dev", "vm-prod", "vm-unknown"]
FORBIDDEN = "is not permitted the requested scope"
AMBIGUOUS = "Multiple scoped grants require an explicit scope that selects one compatible grant shape"
SUB_A, SUB_B, SUB_Z = {"subscription": ["sub-a"]}, {"subscription": ["sub-b"]}, {"subscription": ["sub-z"]}
BS = {"business_service": ["payroll"]}
BS_SUB_A = {"business_service": ["payroll"], "subscription": ["sub-a"]}
RBAC_MATRIX = [
    ("admin", {}, 200, {}, ALL),
    ("admin", BS, 200, BS, []),
    ("admin", {"business_service": [" PayRoll "]}, 200, BS, []),
    ("admin", SUB_Z, 200, SUB_Z, []),
    ("reader-unrestricted", {}, 200, {}, ALL),
    ("reader-unrestricted", SUB_B, 200, SUB_B, ["site-b", "vm-b"]),
    ("reader-unrestricted", BS, 200, BS, []),
    ("reader-sub-a", {}, 200, SUB_A, GREEN),
    ("reader-sub-a", SUB_A, 200, SUB_A, GREEN),
    ("reader-sub-a", {"subscription": ["sub-a", "sub-b"]}, 200, SUB_A, GREEN),
    ("reader-sub-a", {"environment": ["prod"]}, 200,
     {"environment": ["prod"], "subscription": ["sub-a"]}, ["vm-caps", "vm-prod"]),
    ("reader-sub-a", BS, 200, BS_SUB_A, []),
    ("reader-sub-a", SUB_B, 403, None, FORBIDDEN),
    ("reader-sub-a", SUB_Z, 403, None, FORBIDDEN),
    ("reader-sub-a", {"business_service": ["payroll"], "subscription": ["sub-b"]}, 403, None,
     FORBIDDEN),
    ("reader-business-service", {}, 200, BS, []),
    ("reader-business-service", SUB_A, 200, BS_SUB_A, []),
    ("reader-business-service", SUB_B, 200, {**BS, **SUB_B}, []),
    ("reader-business-service", {"environment": ["prod"]}, 200,
     {**BS, "environment": ["prod"]}, []),
    ("reader-business-service", {"business_service": ["other"]}, 403, None, FORBIDDEN),
    ("reader-sub-a-and-business-service", {}, 200, BS_SUB_A, []),
    ("reader-sub-a-and-business-service", SUB_B, 403, None, FORBIDDEN),
    ("reader-sub-a-and-business-service", {"business_service": ["other"]}, 403, None, FORBIDDEN),
    ("reader-incompatible", {}, 200, SUB_Z, []),
    ("reader-incompatible", SUB_A, 403, None, FORBIDDEN),
    ("reader-incompatible", {"subscription": ["sub-a", "sub-b"]}, 403, None, FORBIDDEN),
    ("reader-incompatible", BS, 200, {**BS, **SUB_Z}, []),
    ("reader-two-shapes", {}, 403, None, AMBIGUOUS),
    ("reader-two-shapes", SUB_A, 403, None, AMBIGUOUS),
    ("reader-two-shapes", BS, 403, None, AMBIGUOUS),
    ("reader-two-shapes", {"environment": ["prod"]}, 403, None, AMBIGUOUS),
    ("reader-two-shapes", SUB_B, 200, {**BS, **SUB_B}, []),
    ("reader-two-shapes", {"business_service": ["other"]}, 200,
     {"business_service": ["other"], **SUB_A}, []),
]


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize(
    "principal,requested,status,effective,expected", RBAC_MATRIX,
    ids=[f"{p}-{'-'.join(sorted(r)) or 'none'}-{i}" for i, (p, r, *_rest) in enumerate(RBAC_MATRIX)],
)
def test_effective_scope_per_principal_decides_status_scope_and_rows(
    estate, tmp_path, implementation, principal, requested, status, effective, expected
):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    response = call(client, "resources", requested, principal)
    assert response.status_code == status, response.text
    if status == 403:
        assert response.json()["error"]["code"] == ErrorCode.FORBIDDEN
        assert expected in response.json()["error"]["message"]
        return
    outcome = shape("resources", response)
    assert outcome["scope"] == {k: sorted(v) for k, v in effective.items()}
    assert outcome["names"] == expected


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("principal,requested,effective", [
    ("reader-unrestricted", {}, {}),
    ("reader-unrestricted", SCOPES["env-prod"], SCOPES["env-prod"]),
    ("reader-sub-a", {}, SUB_A),
    ("reader-sub-a", {"subscription": ["sub-a", "sub-b"]}, SUB_A),
    ("reader-business-service", {}, BS),
    ("reader-business-service", SUB_B, {**BS, **SUB_B}),
    ("reader-sub-a-and-business-service", {}, BS_SUB_A),
    ("reader-incompatible", {}, SUB_Z),
])
def test_a_principal_sees_every_route_exactly_as_an_admin_asking_for_the_effective_scope(
    estate, tmp_path, implementation, principal, requested, effective
):
    port = _port(implementation, estate)
    as_principal = route_shapes(estate, port, requested, tmp_path / "p", principal)
    as_admin = route_shapes(estate, port, effective, tmp_path / "a", "admin")
    assert as_principal == as_admin


class _Tripwire:
    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        raise AssertionError("a forbidden request reached a read provider")


@pytest.mark.parametrize("principal,requested", [
    ("reader-sub-a", SUB_B),
    ("reader-incompatible", SUB_A),
    ("reader-business-service", {"business_service": ["other"]}),
    ("reader-two-shapes", {}),
])
@pytest.mark.parametrize("route", list(ROUTES))
def test_incompatible_grants_are_rejected_with_403_before_any_read(
    estate, tmp_path, principal, requested, route
):
    port_provider, legacy_provider = _Tripwire(), _Tripwire()
    context_client = build_client(
        estate, None, export_root=tmp_path, provider=legacy_provider,
        mapping_repository=mapping_repository(),
    )
    context_client.app.state.context.inventory_read_port_provider = port_provider
    estate.sql.calls.clear()
    response = call(context_client, route, requested, principal)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == ErrorCode.FORBIDDEN
    assert port_provider.calls == legacy_provider.calls == 0
    assert not estate.sql.calls


def test_unauthenticated_callers_are_rejected_before_any_read(estate, tmp_path):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    assert client.get("/api/v1/inventory/resources").status_code == 401


@pytest.mark.parametrize("name", SERVED_NAMES)
def test_sql_failure_is_503_for_sql_served_scopes(estate, tmp_path, name):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    estate.sql.failure = OSError("Server=tcp:secret-host.example")
    response = call(client, "resources", SCOPES[name])
    assert response.status_code == 503, response.text
    assert response.json()["error"]["message"] == "The selected inventory SQL page is unavailable"
    assert "secret-host" not in response.text


@pytest.mark.parametrize("name", NON_ASCII_SCOPES)
def test_non_ascii_environment_scopes_answer_like_the_in_memory_service(estate, tmp_path, name):
    scope = NON_ASCII_SCOPES[name]
    expected = route_shapes(estate, _port("in-memory", estate), scope, tmp_path / "memory")
    actual = route_shapes(estate, _port("sql-routed", estate), scope, tmp_path / "sql")
    assert actual == expected
    assert estate.sql.calls


@pytest.mark.parametrize("name", NON_ASCII_SCOPES)
def test_sql_failure_is_an_explicit_error_for_non_ascii_scopes_never_a_memory_answer(
    estate, tmp_path, name
):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path)
    scope = NON_ASCII_SCOPES[name]
    estate.sql.failure = OSError("Server=tcp:secret-host.example")
    response = call(client, "resources", scope)
    assert response.status_code == 503, response.text
    assert "secret-host" not in response.text


@pytest.mark.parametrize("source", ["mapping-service", "in-memory-service"])
@pytest.mark.parametrize("name", MAPPING_VISIBILITY)
def test_mapping_list_is_scope_overlap_visibility_independent_of_observations(
    estate, tmp_path, source, name
):
    repository = mapping_repository()
    if source == "mapping-service":
        client = build_client(estate, _port("sql-routed", estate), mapping_repository=repository)
    else:
        client = build_client(
            estate, _port("sql-routed", estate),
            provider=lambda: InventoryService(estate.legacy.snapshot, mapping_repository=repository),
        )
    response = call(client, "mappings", SCOPES[name])
    assert response.status_code == 200, response.text
    body = response.json()
    assert {item["raw_name"] for item in body["data"]["mappings"]} == MAPPING_VISIBILITY[name]
    assert body["pagination"]["total"] == len(MAPPING_VISIBILITY[name])
    assert body["scope"] == {k: sorted(v) for k, v in SCOPES[name].items() if any(v)}


def test_hidden_and_absent_mapping_details_are_indistinguishable(estate):
    repository = mapping_repository()
    client = build_client(estate, _port("sql-routed", estate), mapping_repository=repository)
    by_name = {item.raw_name: item.mapping_id for item in repository.read().mappings}
    base = "/api/v1/inventory/software/mappings"
    scope = {"business_service": "payroll"}
    visible = client.get(f"{base}/{by_name['bs-payroll']}", params=scope, headers=headers("admin"))
    hidden = client.get(f"{base}/{by_name['bs-other']}", params=scope, headers=headers("admin"))
    absent = client.get(f"{base}/does-not-exist", params=scope, headers=headers("admin"))
    assert visible.status_code == 200
    assert hidden.status_code == absent.status_code == 404
    assert _body(hidden) == _body(absent)


def _component_client(estate, tmp_path):
    source = InventoryService(InventorySnapshot(
        observations=(), source_status=(), resource_observations=tuple(component_observations()),
        observed_at="2026-12-01T00:00:00Z", generation_id="generation-a",
    ))
    # Components are read through the port, so the port carries the component rows.
    return build_client(estate, InventoryReadPort(source), export_root=tmp_path,
                        provider=lambda: source)


def _components(client, scope, principal):
    query = [(d, v) for d, values in scope.items() for v in values]
    response = client.get(
        "/api/v1/service-reliability/components", params=query, headers=headers(principal)
    )
    names = (
        {row["resource_name"] for row in response.json()["data"]["components"]}
        if response.status_code == 200 else None
    )
    return response.status_code, names


@pytest.mark.parametrize("name", COMPONENT_OUTCOMES)
def test_components_route_attributes_by_tags_where_inventory_returns_empty(
    estate, tmp_path, name
):
    client = _component_client(estate, tmp_path)
    assert _components(client, COMPONENT_SCOPES[name], "admin") == (200, COMPONENT_OUTCOMES[name])


@pytest.mark.parametrize("principal,requested,status,names", [
    ("reader-business-service", {}, 200, {"alias-case", "full", "other-sub"}),
    ("reader-business-service", {"environment": ["prod"]}, 200, {"full"}),
    ("reader-component-subscription", {}, 200, {"alias-case", "full", "untagged"}),
    ("reader-component-subscription", {"business_service": ["payroll"]}, 200,
     {"alias-case", "full"}),
    ("reader-sub-a", {}, 200, set()),
    ("reader-incompatible", {}, 200, set()),
    ("reader-component-subscription", {"subscription": [SUB_1.replace("1", "2")]}, 403, None),
    ("reader-two-shapes", {}, 403, None),
])
def test_components_route_applies_the_full_effective_scope_per_principal(
    estate, tmp_path, principal, requested, status, names
):
    client = _component_client(estate, tmp_path)
    assert _components(client, requested, principal) == (status, names)


def test_components_route_reads_the_port_and_never_the_in_memory_service(estate, tmp_path):
    client = build_client(estate, _port("sql-routed", estate), export_root=tmp_path,
                          provider=lambda: None)
    response = client.get("/api/v1/service-reliability/components", headers=headers("admin"))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["components"] == []


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_repeating_an_export_for_the_same_exact_scope_conflicts(estate, tmp_path, implementation):
    client = build_client(estate, _port(implementation, estate), export_root=tmp_path)
    assert call(client, "export-create", SCOPES["env-prod"]).status_code == 201
    repeated = call(client, "export-create", SCOPES["env-padded-upper"])
    assert repeated.status_code == 409
