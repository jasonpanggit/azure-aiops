"""Service-reliability components read through the inventory read port.

The legacy in-memory source, the in-memory port and the SQL-routed port must answer
GET /components and authorize PUT /objectives identically, while the SQL-routed route
never touches the in-memory ``InventoryService``.
"""

from __future__ import annotations

import itertools

import inventory_scope_scenario as scenario
import pytest
from fastapi.testclient import TestClient
from inventory_scope_scenario import SUB_1, SUB_2, arm, build_readers
from test_inventory_sql_routing import TOKEN, product

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from intelligence.inventory import product_reader
from intelligence.inventory.generation_reconcile import InventoryReconciliationError
from intelligence.inventory.query_adapter import InventoryQueryUnavailableError
from intelligence.inventory.read_port import InventoryReadPort
from intelligence.inventory.sql_routing import SqlRoutedInventoryReadPort
from onboarding.service import SubscriptionOnboardingService
from operations.service_reliability import ServiceObjectiveStore
from storage.onelake_documents import OneLakeDocumentStore

__all__ = ["product"]

TYPE = "Microsoft.Insights/components"
PAY = arm(SUB_1, "apps", TYPE, "pay")
ALT = arm(SUB_1, "apps", TYPE, "alt")
CAMEL = arm(SUB_2, "apps", TYPE, "camel")
BARE = arm(SUB_2, "apps", TYPE, "bare")
CONFLICT = arm(SUB_2, "apps", TYPE, "conflict")
PADDED = arm(SUB_2, "apps", TYPE, "padded")
# Tags decide attribution; subscription tags never override the native subscription.
COMPONENTS = (
    (PAY, {"business_service": "Payroll", "environment": "prod", "subscription_connection": "conn-a"}),
    (ALT, {"business_service_name": "Billing", "environment_name": "dev", "connection_id": "conn-b"}),
    (CAMEL, {"businessService": "Payroll", "environmentName": "prod", "connectionId": "conn-a"}),
    (BARE, {}),
    (CONFLICT, {"business_service": "Conflict", "subscription": SUB_1, "subscription_id": SUB_1}),
    (PADDED, {"business_service": "  PAYROLL  ", "environment": " Prod "}),
)
OTHER_PAAS = scenario.PAAS_ROWS
IDENTITIES = {key.casefold() for key, _tags in COMPONENTS}

SCOPES = {
    "unrestricted": {},
    "sub-1": {"subscription": [SUB_1]},
    "sub-2": {"subscription": [SUB_2]},
    "sub-both": {"subscription": [SUB_1, SUB_2]},
    "sub-absent": {"subscription": ["33333333-3333-3333-3333-333333333333"]},
    "sub-upper": {"subscription": [SUB_1.upper()]},
    "business-service": {"business_service": ["payroll"]},
    "business-service-padded": {"business_service": ["  Payroll "]},
    "business-service-absent": {"business_service": ["unknown-service"]},
    "business-service-multi": {"business_service": ["payroll", "billing"]},
    "environment": {"environment": ["prod"]},
    "environment-dev": {"environment": ["dev"]},
    "connection": {"subscription_connection": ["conn-a"]},
    "connection-b": {"subscription_connection": ["conn-b"]},
    "sub-business-service": {"subscription": [SUB_2], "business_service": ["payroll"]},
    "all-attributed": {
        "subscription": [SUB_1], "business_service": ["payroll"], "environment": ["prod"],
        "subscription_connection": ["conn-a"],
    },
    "unattributed-dimension": {"owner": ["finance"]},
    "sub-owner": {"subscription": [SUB_1], "owner": ["finance"]},
}
DISJOINT = Scope.from_mapping({"subscription": [SUB_1]}).intersect(
    Scope.from_mapping({"subscription": [SUB_2]})
)
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
READER_TOKEN = TOKEN + "-reader"
URL = "/api/v1/service-reliability"
OBJECTIVE = {"success_target_basis_points": 9950, "window_hours": 24, "expected_revision": 0}


@pytest.fixture
def estate(product, tmp_path, monkeypatch):
    monkeypatch.setattr(scenario, "PAAS_ROWS", (
        *OTHER_PAAS, *((key, TYPE.casefold(), tags) for key, tags in COMPONENTS),
    ))
    return build_readers(product, tmp_path)


class _NoService:
    """A local port that fails the test if the SQL-routed port ever falls back to it."""

    def __getattr__(self, name):
        raise AssertionError(f"in-memory inventory service was used: {name}")


def _port(name, estate):
    if name == "in-memory":
        return estate.local
    local = _NoService() if name == "sql-no-service" else estate.local
    return SqlRoutedInventoryReadPort(local, estate.provider)


def _client(estate, variant, tmp_path):
    def forbidden():
        raise AssertionError("in-memory inventory service was resolved")

    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator({
            TOKEN: Principal(subject="admin@example.com", grants=(Grant("admin"),)),
            READER_TOKEN: Principal(subject="reader@example.com", grants=(
                Grant("reader", Scope.from_mapping({"subscription": [SUB_2]})),
            )),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        inventory_provider=(lambda: estate.legacy) if variant == "legacy" else forbidden,
        inventory_read_port_provider=(
            None if variant == "legacy" else (lambda: _port(variant, estate))
        ),
        service_objective_store=ServiceObjectiveStore(OneLakeDocumentStore(tmp_path / "objectives")),
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


VARIANTS = ("legacy", "in-memory", "sql-routed", "sql-no-service")


def _params(scope):
    return [(key, value) for key, values in scope.items() for value in values]


def _stable(value, clocks):
    """Drop only per-write clocks; every other field must match exactly."""
    if isinstance(value, dict):
        return {k: _stable(v, clocks) for k, v in value.items() if k not in clocks}
    if isinstance(value, list):
        return [_stable(item, clocks) for item in value]
    return value


def _answer(response):
    clocks = {"correlation_id"}
    if response.request.method == "PUT":
        clocks |= {"updated_at", "timestamp"}
    return response.status_code, _stable(response.json(), clocks)


def _put(client, tmp_path, scope, resource_id, tag):
    client.app.state.context.service_objective_store = ServiceObjectiveStore(
        OneLakeDocumentStore(tmp_path / f"objectives-{tag}")
    )
    return client.put(
        f"{URL}/objectives", headers=HEADERS, params=_params(scope),
        json={"resource_id": resource_id, **OBJECTIVE},
    )


def test_every_variant_lists_the_same_components_for_every_scope(estate, tmp_path):
    clients = {name: _client(estate, name, tmp_path) for name in VARIANTS}
    seen = set()
    for name, scope in SCOPES.items():
        answers = {
            variant: _answer(client.get(f"{URL}/components", headers=HEADERS, params=_params(scope)))
            for variant, client in clients.items()
        }
        assert {a[0] for a in answers.values()} == {200}, (name, answers)
        assert len({str(a) for a in answers.values()}) == 1, name
        seen.add(name)
    assert seen == set(SCOPES)


def test_component_listing_matches_the_declared_tag_semantics(estate, tmp_path):
    client = _client(estate, "sql-no-service", tmp_path)

    def ids(scope, **extra):
        response = client.get(f"{URL}/components", headers=HEADERS, params=[*_params(scope), *extra.items()])
        assert response.status_code == 200, response.text
        return [row["resource_id"] for row in response.json()["data"]["components"]]

    assert ids({}) == sorted(IDENTITIES)
    assert ids(SCOPES["business-service"]) == sorted(
        key.casefold() for key in (PAY, CAMEL, PADDED)
    )
    assert ids(SCOPES["environment-dev"]) == [ALT.casefold()]
    assert ids(SCOPES["connection"]) == sorted(key.casefold() for key in (PAY, CAMEL))
    assert ids(SCOPES["unattributed-dimension"]) == []
    # A conflicting subscription tag never moves a component out of its native subscription.
    rows = client.get(f"{URL}/components", headers=HEADERS, params=_params(SCOPES["sub-2"])).json()
    conflict = next(r for r in rows["data"]["components"] if r["resource_id"] == CONFLICT.casefold())
    assert conflict["subscription_id"] == SUB_2
    assert CONFLICT.casefold() not in ids(SCOPES["sub-1"])
    assert ids({}, q="PAYROLL") == sorted(key.casefold() for key in (PAY, CAMEL, PADDED))
    assert ids({}, q="/components/bare") == [BARE.casefold()]
    assert ids({}, q="no-such-text") == []
    assert ids({}, limit=2, offset=1) == sorted(IDENTITIES)[1:3]


def test_components_are_found_by_business_service_while_inventory_pages_are_empty(estate):
    scope = Scope.from_mapping(SCOPES["business-service"])
    for port in (estate.local, _port("sql-routed", estate)):
        assert port.list_resources(scope)["total"] == 0
        assert [r["resource_id"] for r in port.list_components(scope).rows] == sorted(
            key.casefold() for key in (PAY, CAMEL, PADDED)
        )


def test_filters_and_pagination_agree_across_variants(estate, tmp_path):
    clients = {name: _client(estate, name, tmp_path) for name in VARIANTS}
    for extra in ({"q": "pay"}, {"q": "APPS"}, {"limit": 1}, {"limit": 2, "offset": 2}, {"offset": 50}):
        answers = {
            variant: _answer(client.get(f"{URL}/components", headers=HEADERS, params=extra))
            for variant, client in clients.items()
        }
        assert len({str(a) for a in answers.values()}) == 1, extra
        assert answers["legacy"][0] == 200


def test_scoped_reader_sees_the_same_components_in_every_variant(estate, tmp_path):
    answers = [
        _answer(_client(estate, variant, tmp_path).get(
            f"{URL}/components", headers={"Authorization": f"Bearer {READER_TOKEN}"},
            params=_params(SCOPES["sub-2"]),
        ))
        for variant in VARIANTS
    ]
    assert len({str(a) for a in answers}) == 1 and answers[0][0] == 200


def test_evidence_cites_the_published_generation_time(estate, tmp_path):
    for variant in VARIANTS:
        body = _client(estate, variant, tmp_path).get(f"{URL}/components", headers=HEADERS).json()
        assert body["evidence"][0]["timestamp"] == scenario.OBSERVED_AT


def test_objective_authorization_is_identical_across_variants(estate, tmp_path):
    clients = {name: _client(estate, name, tmp_path) for name in VARIANTS}
    cases = [
        (SCOPES["unrestricted"], PAY), (SCOPES["sub-1"], PAY), (SCOPES["sub-1"], ALT),
        (SCOPES["business-service"], PAY), (SCOPES["business-service"], CAMEL),
        (SCOPES["business-service"], ALT), (SCOPES["business-service"], BARE),
        (SCOPES["environment"], CAMEL), (SCOPES["connection-b"], ALT),
        (SCOPES["unrestricted"], BARE),  # no business-service tag: refused, not absent
        (SCOPES["sub-1"], CAMEL),  # present, but out of scope
        (SCOPES["sub-1"], CONFLICT),  # tag-vs-native subscription conflict
        (SCOPES["sub-2"], CONFLICT),
        (SCOPES["unrestricted"], arm(SUB_1, "apps", TYPE, "absent")),
        (SCOPES["sub-absent"], PAY), (SCOPES["unattributed-dimension"], PAY),
    ]
    for index, (scope, resource_id) in enumerate(cases):
        answers = {
            variant: _answer(_put(client, tmp_path, scope, resource_id, f"{variant}-{index}"))
            for variant, client in clients.items()
        }
        assert len({str(a) for a in answers.values()}) == 1, (index, answers)
    absent = _answer(_put(clients["sql-no-service"], tmp_path, {}, arm(SUB_1, "apps", TYPE, "absent"), "a"))
    foreign = _answer(_put(clients["sql-no-service"], tmp_path, SCOPES["sub-1"], CAMEL, "f"))
    assert absent[0] == foreign[0] == 404
    assert absent[1]["error"]["message"] == foreign[1]["error"]["message"]
    assert _put(clients["sql-no-service"], tmp_path, SCOPES["sub-1"], PAY, "ok").status_code == 200
    assert _put(clients["sql-no-service"], tmp_path, SCOPES["unrestricted"], BARE, "bare").status_code == 400


@pytest.mark.parametrize("rows,message", [
    (((PAY, {}), (PAY.upper().replace("/RESOURCEGROUPS/", "/resourcegroups/"), {})), "ambiguous"),
    (((PAY + "/extra", {}),), "invalid"),
])
def test_invalid_or_ambiguous_identity_fails_identically(product, tmp_path, monkeypatch, rows, message):
    monkeypatch.setattr(scenario, "PAAS_ROWS", (
        *OTHER_PAAS, *((key, TYPE.casefold(), tags) for key, tags in rows),
    ))
    estate = build_readers(product, tmp_path)
    scope = Scope.unrestricted()
    for name in ("in-memory", "sql-no-service"):
        with pytest.raises(RuntimeError, match=message):
            _port(name, estate).list_components(scope)
    answers = {
        variant: _answer(_client(estate, variant, tmp_path).get(f"{URL}/components", headers=HEADERS))
        for variant in VARIANTS
    }
    assert len({str(a) for a in answers.values()}) == 1
    assert answers["legacy"][0] == 503
    saved = {
        variant: _answer(_put(_client(estate, variant, tmp_path), tmp_path, {}, PAY, variant))
        for variant in VARIANTS
    }
    assert len({str(a) for a in saved.values()}) == 1 and saved["legacy"][0] == 503


def test_unsatisfiable_scope_is_empty_without_sql_in_every_port(estate):
    estate.sql.calls.clear()
    for name in ("in-memory", "sql-no-service"):
        read = _port(name, estate).list_components(DISJOINT)
        assert read.rows == [] and read.observed_at == scenario.OBSERVED_AT


def test_sql_routed_route_never_touches_the_in_memory_service(estate, tmp_path):
    client = _client(estate, "sql-no-service", tmp_path)
    assert client.get(f"{URL}/components", headers=HEADERS).status_code == 200
    assert _put(client, tmp_path, SCOPES["sub-1"], PAY, "x").status_code == 200
    assert any("microsoft.insights/components" in str(call[1]) for call in estate.sql.calls)


def test_sql_reads_only_component_rows_with_a_subscription_only_predicate(estate):
    estate.provider()
    estate.sql.calls.clear()
    scope = Scope.from_mapping({"subscription": [SUB_1], "business_service": ["payroll"], "owner": ["x"]})
    _port("sql-no-service", estate).list_components(scope)
    assert estate.sql.calls
    for sql, parameters, _max in estate.sql.calls:
        assert "business_service" not in sql and "owner" not in sql
        assert "x" not in parameters and "payroll" not in parameters
    assert any(
        "microsoft.insights/components" in call[1] and SUB_1 in call[1] for call in estate.sql.calls
    )


def test_sql_failure_and_cap_are_explicit_errors_never_in_memory_fallbacks(estate, tmp_path, monkeypatch):
    client = _client(estate, "sql-no-service", tmp_path)
    assert client.get(f"{URL}/components", headers=HEADERS).status_code == 200
    monkeypatch.setattr(product_reader, "_COMPONENT_MAX_ROWS", 2)
    response = client.get(f"{URL}/components", headers=HEADERS)
    assert response.status_code == 503
    assert _put(client, tmp_path, SCOPES["unrestricted"], PAY, "cap").status_code == 503
    monkeypatch.undo()
    estate.sql.failure = OSError("sql down")
    assert client.get(f"{URL}/components", headers=HEADERS).status_code == 503
    assert _put(client, tmp_path, SCOPES["unrestricted"], PAY, "down").status_code == 503


def test_reconciliation_fails_a_generation_whose_sql_components_differ(estate, monkeypatch):
    estate.provider()
    estate.provider.reconciler._reconciled.clear()
    monkeypatch.setattr(product_reader.InventorySqlReadPort, "_sql_components", lambda self, scope: [])
    with pytest.raises((InventoryReconciliationError, InventoryQueryUnavailableError)):
        estate.provider()


def test_in_memory_port_matches_authorized_components_over_the_snapshot(estate):
    from operations.service_reliability import authorized_components

    for scope in itertools.chain((Scope.from_mapping(v) for v in SCOPES.values()), (DISJOINT,)):
        read = InventoryReadPort(estate.legacy).list_components(scope)
        assert read.rows == authorized_components(estate.legacy.snapshot.resource_observations, scope)
        assert read.observed_at == estate.legacy.observed_at
