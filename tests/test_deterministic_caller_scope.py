"""Snapshot routes must reject evidence outside the effective caller scope."""

from __future__ import annotations

import socket

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import StaticTokenAuthenticator
from api.dependencies import ApiContext
from api.errors import ApiError, ErrorCode
from api.rbac import Authorizer, Grant, Principal
from api.routers import copilot, mcp
from api.scope import Scope
from api.telemetry import ApiTelemetry

TOKEN = "synthetic-scope-test-token"


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("network access is forbidden in snapshot scope tests")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "gethostbyname", forbidden)
    monkeypatch.setattr(socket, "gethostbyname_ex", forbidden)
    monkeypatch.setattr(socket, "gethostbyaddr", forbidden)
    monkeypatch.setattr(socket, "getnameinfo", forbidden)


def _client(principal):
    context = ApiContext(
        onboarding=None,
        authenticator=StaticTokenAuthenticator({TOKEN: principal}),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
    )
    return TestClient(create_app(context))


def _snapshot():
    return {
        "page_kind": "network",
        "page_id": "network",
        "question": "Check network topology",
        "scope": {"declared": {"subscription": ["sub-1"]}},
    }


def _forbid_dispatch(monkeypatch, router):
    def forbidden(*_args, **_kwargs):
        pytest.fail("out-of-scope snapshots must not be dispatched or stored")

    monkeypatch.setattr(router, "run_context_investigation", forbidden)
    monkeypatch.setattr(router, "ledger_store", forbidden)
    if router is copilot:
        monkeypatch.setattr(copilot, "_run_context_via_canonical", forbidden)


@pytest.mark.parametrize(
    ("router", "request_type", "route", "error_code"),
    [
        (copilot, copilot.ContextInvestigationRequest, copilot.investigate_context,
         ErrorCode.INVALID_REQUEST),
        (mcp, mcp.SnapshotRequest, mcp.submit_snapshot, ErrorCode.FORBIDDEN),
    ],
)
@pytest.mark.parametrize("violation", ["declared", "selected", "evidence"])
def test_snapshot_routes_reject_out_of_scope_input_before_dispatch(
    monkeypatch, router, request_type, route, error_code, violation
):
    scope = Scope.from_mapping({"subscription": ["sub-1"]})
    principal = Principal(subject="reader@example.test", grants=(Grant("reader", scope),))
    snapshot = _snapshot()
    resource_id = (
        "/subscriptions/sub-2/resourceGroups/rg/providers/"
        "Microsoft.Network/virtualNetworks/vnet"
    )
    if violation == "declared":
        snapshot["scope"] = {"declared": {"subscription": ["sub-1", "sub-2"]}}
    elif violation == "selected":
        snapshot["selected_resources"] = [{
            "resource_id": resource_id,
            "resource_type": "Microsoft.Network/virtualNetworks",
        }]
    else:
        snapshot["evidence"] = [{
            "evidence_id": "e1", "section": "network", "resource_id": resource_id,
        }]

    _forbid_dispatch(monkeypatch, router)

    with pytest.raises(ApiError) as exc:
        route(
            request_type(snapshot=snapshot),
            context=object(),
            scope=scope,
            principal=principal,
        )

    assert exc.value.code == error_code
    assert "scope" in exc.value.message


@pytest.mark.parametrize(
    ("router", "path", "status", "code"),
    [
        (copilot, "/api/v1/copilot/investigate-context", 400, ErrorCode.INVALID_REQUEST),
        (mcp, "/api/v1/mcp/snapshots", 403, ErrorCode.FORBIDDEN),
    ],
)
@pytest.mark.parametrize("limit", ["grant", "query"])
@pytest.mark.parametrize("violation", ["declared", "selected", "evidence"])
def test_http_snapshot_rejects_widening_before_dispatch(
    monkeypatch, router, path, status, code, limit, violation
):
    grant_scope = (
        Scope.from_mapping({"subscription": ["sub-1"]})
        if limit == "grant"
        else Scope.unrestricted()
    )
    principal = Principal(subject="reader@example.test", grants=(Grant("reader", grant_scope),))
    snapshot = _snapshot()
    resource_id = (
        "/subscriptions/sub-2/resourceGroups/rg/providers/"
        "Microsoft.Network/virtualNetworks/vnet"
    )
    if violation == "declared":
        snapshot["scope"] = {"declared": {"subscription": ["sub-1", "sub-2"]}}
    elif violation == "selected":
        snapshot["selected_resources"] = [{
            "resource_id": resource_id,
            "resource_type": "Microsoft.Network/virtualNetworks",
        }]
    else:
        snapshot["evidence"] = [{
            "evidence_id": "e1", "section": "network", "resource_id": resource_id,
        }]

    _forbid_dispatch(monkeypatch, router)
    response = _client(principal).post(
        path,
        params={"subscription": "sub-1"} if limit == "query" else None,
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"snapshot": snapshot},
    )

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    expected_message = {
        "declared": "snapshot scope is wider than the effective read scope",
        "selected": "selected resource is outside the effective read scope",
        "evidence": "evidence resource is outside the effective read scope",
    }[violation]
    assert response.json()["error"]["message"] == expected_message


def test_http_context_route_forwards_authenticated_principal_and_effective_scope(monkeypatch):
    grant_scope = Scope.from_mapping({"subscription": ["sub-1", "sub-2"]})
    principal = Principal(subject="reader@example.test", grants=(Grant("reader", grant_scope),))
    seen = []
    saved = []

    def run(snapshot, *, context, scope, principal_subject, principal):
        seen.append((snapshot, scope, principal_subject, principal))
        return {"warnings": []}

    class Store:
        def add(self, ledger):
            saved.append(ledger)

    def forbidden(*_args, **_kwargs):
        pytest.fail("canonical dispatch must not run in this deterministic test")

    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda **_kwargs: False)
    monkeypatch.setattr(copilot, "run_context_investigation", run)
    monkeypatch.setattr(copilot, "_run_context_via_canonical", forbidden)
    monkeypatch.setattr(copilot, "ledger_store", Store)
    response = _client(principal).post(
        "/api/v1/copilot/investigate-context",
        params={"subscription": "sub-1"},
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"snapshot": _snapshot()},
    )

    assert response.status_code == 200
    assert len(seen) == 1
    snapshot, scope, subject, caller = seen[0]
    assert snapshot.scope.declared == {"subscription": ["sub-1"]}
    assert scope.to_dict() == {"subscription": ["sub-1"]}
    assert subject == principal.subject
    assert caller is principal
    assert saved == [{"warnings": []}]
    assert response.json()["scope"] == {"subscription": ["sub-1"]}
