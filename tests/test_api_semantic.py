"""API tests against a real semantic knowledge graph.

Builds the ontology through the real ingestion pipeline (the same harness used
by the connection lineage tests) and serves it through the API, so the context
routes are proven against real entities rather than stubs.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_connection_lineage_integration import _build_engine, make_connection

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.rbac import Authorizer, Grant, Principal
from api.scope import Scope
from api.telemetry import ApiTelemetry
from onboarding.service import SubscriptionOnboardingService

TOKEN = "admin-token-0123456789abcdef"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
SCOPED_TOKEN = "retail-reader-token-01234567"


@pytest.fixture
def client(tmp_path) -> TestClient:
    engine = _build_engine(make_connection())
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator(
            {TOKEN: Principal(subject="admin@example.com", grants=(Grant("admin"),))}
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        semantic_provider=lambda: engine,
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


@pytest.fixture
def retail_scoped_client(tmp_path) -> TestClient:
    retail = make_connection()
    wealth = replace(
        make_connection(
            business_service="Wealth",
            application="Advisory",
            environment="production",
        ),
        connection_id="wealth-core",
        name="Wealth Core",
        subscription_id="sub-wealth",
    )
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator(
            {
                SCOPED_TOKEN: Principal(
                    subject="retail-reader@example.com",
                    grants=(
                        Grant(
                            "reader",
                            Scope.from_mapping(
                                {"business_service": ["Retail Banking"]}
                            ),
                        ),
                    ),
                )
            }
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        semantic_provider=lambda: _build_engine(retail, wealth),
    )
    return TestClient(create_app(context), raise_server_exceptions=False)


def test_health_reports_the_snapshot_is_loaded(client):
    assert client.get("/health").json()["semantic_snapshot_loaded"] is True


def test_application_context_is_served_from_the_semantic_layer(client):
    response = client.get("/api/v1/applications/Payments", headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["subject"]
    evidence = body["evidence"][0]
    assert evidence["source_engine"] == "semantic.SemanticEngine"
    assert evidence["source_table"] == "ontology_entities"
    assert evidence["timestamp"] == "2026-01-01T00:00:00Z"
    assert evidence["freshness"] in {"fresh", "aging", "stale", "unknown"}


def test_business_service_context(client):
    response = client.get("/api/v1/business-services/Retail Banking", headers=HEADERS)
    assert response.status_code == 200


def test_subscription_connection_context_exposes_lineage(client):
    """The full Business Service -> Application -> Environment -> Connection chain."""
    response = client.get(
        "/api/v1/subscription-connections/prod-core/context", headers=HEADERS
    )
    assert response.status_code == 200
    sections = response.json()["data"]["sections"]
    assert sections["application_mappings"]
    assert sections["environment_mappings"]
    assert sections["business_service_linkages"]


def test_search_supports_the_documented_intents(client):
    response = client.get("/api/v1/search?q=production applications", headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["evidence"][0]["confidence"] == "medium"


def test_unsupported_search_lists_the_supported_intents(client):
    """The semantic search surface is intent-driven, not free text. An
    unsupported phrase must tell the caller what *is* supported rather than
    returning zero results, which the UI would render as 'nothing found'.
    """
    response = client.get("/api/v1/search?q=Payments", headers=HEADERS)
    assert response.status_code == 400
    assert "production applications" in response.json()["error"]["message"]


def test_dependency_graph(client):
    response = client.get(
        "/api/v1/graph/dependencies/Payments?direction=both", headers=HEADERS
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert "upstream" in data and "downstream" in data


def test_unknown_subject_is_404_not_500(client):
    response = client.get("/api/v1/applications/NoSuchApp", headers=HEADERS)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_scope_is_echoed_on_every_read(client):
    body = client.get("/api/v1/applications/Payments", headers=HEADERS).json()
    assert "scope" in body


def test_incident_route_reports_unavailable_when_no_engine_is_registered(client):
    """An unregistered engine must not look like an incident-free estate."""
    response = client.get("/api/v1/incidents", headers=HEADERS)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_unavailable"
    assert response.json()["error"]["details"]["capability"] == "incidents"


@pytest.mark.parametrize("has_incident", [False, True])
def test_unrestricted_incidents_use_all_active_onboarded_subscriptions(
    tmp_path,
    has_incident: bool,
) -> None:
    onboarding = SubscriptionOnboardingService(tmp_path / "aiops")
    active_subscription_ids = [
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
    ]
    for index, subscription_id in enumerate(active_subscription_ids, start=1):
        onboarding.add(
            connection_id=f"active-{index}",
            name=f"Active {index}",
            tenant_id="33333333-3333-3333-3333-333333333333",
            subscription_id=subscription_id,
            client_id=f"44444444-4444-4444-4444-{index:012d}",
            secret_ref=f"keyvault://example/secrets/active-{index}",
        )
    onboarding.add(
        connection_id="disabled",
        name="Disabled",
        tenant_id="33333333-3333-3333-3333-333333333333",
        subscription_id="55555555-5555-5555-5555-555555555555",
        client_id="66666666-6666-6666-6666-666666666666",
        secret_ref="keyvault://example/secrets/disabled",
    )
    onboarding.disable("disabled")
    captured_subscription_ids: list[list[str]] = []

    class LiveIncidentProvider:
        def report(self) -> dict[str, object]:
            return {
                "generated_at": "2026-09-13T00:00:00Z",
                "incidents": [
                    {
                        "incident_id": "incident-live-1",
                        "subscription_id": active_subscription_ids[0],
                    }
                ] if has_incident else [],
            }

    def hybrid_incidents(subscription_ids: list[str]) -> LiveIncidentProvider:
        captured_subscription_ids.append(subscription_ids)
        return LiveIncidentProvider()

    context = ApiContext(
        onboarding=onboarding,
        authenticator=StaticTokenAuthenticator(
            {TOKEN: Principal(subject="admin@example.com", grants=(Grant("admin"),))}
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        incident_provider=lambda: None,
        hybrid_incident_provider=hybrid_incidents,
    )
    live_client = TestClient(create_app(context), raise_server_exceptions=False)

    response = live_client.get("/api/v1/incidents", headers=HEADERS)

    assert response.status_code == 200, response.text
    assert captured_subscription_ids == [active_subscription_ids]
    incidents = response.json()["data"]["incidents"]
    assert [item["incident_id"] for item in incidents] == (
        ["incident-live-1"] if has_incident else []
    )


def test_unrestricted_service_detail_routes_use_active_subscription_hybrid_fallbacks(
    tmp_path,
) -> None:
    onboarding = SubscriptionOnboardingService(tmp_path / "aiops")
    subscription_id = "11111111-1111-1111-1111-111111111111"
    onboarding.add(
        connection_id="active-service",
        name="Active service",
        tenant_id="33333333-3333-3333-3333-333333333333",
        subscription_id=subscription_id,
        client_id="44444444-4444-4444-4444-444444444444",
        secret_ref="keyvault://example/secrets/active-service",
    )
    calls: list[tuple[str, list[str]]] = []

    def service_fallback(_name: str, subscription_ids: list[str]) -> dict:
        calls.append(("service", subscription_ids))
        return {
            "subject": {
                "entity_type": "BusinessService",
                "name": "Demo",
                "business_service": "Demo",
            },
            "sections": {},
            "source_status": {"semantic-graph": "unavailable"},
            "warnings": ["Semantic graph service context is unavailable."],
        }

    def risk_fallback(_subject: str, subscription_ids: list[str]) -> dict:
        calls.append(("risk", subscription_ids))
        return {
            "subject": {"name": "Demo", "business_service": "Demo"},
            "risk": {},
            "source_status": {"semantic-graph": "unavailable"},
            "warnings": ["Service risk evidence is unavailable."],
        }

    def impact_fallback(_subject: str, subscription_ids: list[str]) -> dict:
        calls.append(("impact", subscription_ids))
        return {
            "root": {"name": "Demo", "business_service": "Demo"},
            "sections": {},
            "source_status": {"semantic-graph": "unavailable"},
            "warnings": [
                "Dependency evidence is unavailable; no dependency facts are asserted."
            ],
        }

    context = ApiContext(
        onboarding=onboarding,
        authenticator=StaticTokenAuthenticator(
            {TOKEN: Principal(subject="admin@example.com", grants=(Grant("admin"),))}
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        semantic_provider=lambda: None,
        hybrid_business_service_provider=service_fallback,
        hybrid_risk_provider=risk_fallback,
        hybrid_impact_provider=impact_fallback,
    )
    live_client = TestClient(create_app(context), raise_server_exceptions=False)

    for path in (
        "/api/v1/business-services/Demo",
        "/api/v1/risk/Demo",
        "/api/v1/impact/Demo",
    ):
        response = live_client.get(path, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["data"]["source_status"]["semantic-graph"] == (
            "unavailable"
        )

    assert calls == [
        ("service", [subscription_id]),
        ("risk", [subscription_id]),
        ("impact", [subscription_id]),
    ]


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/applications/Advisory",
        "/api/v1/business-services/Wealth",
        "/api/v1/graph/dependencies/Advisory",
        "/api/v1/risk/Advisory",
        "/api/v1/impact/Advisory",
    ],
)
def test_scoped_reader_cannot_access_out_of_scope_semantic_subject(
    retail_scoped_client, path
):
    """Regression for F1/F2: semantic subjects must never bypass read scope."""
    response = retail_scoped_client.get(
        path, headers={"Authorization": f"Bearer {SCOPED_TOKEN}"}
    )
    assert response.status_code == 404
