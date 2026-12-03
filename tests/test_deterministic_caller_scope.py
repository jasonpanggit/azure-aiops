"""Authenticated caller and scope regressions for deterministic dispatch."""

from __future__ import annotations

import pytest
from test_api_multi_agent import TOKEN, _client

from api.auth import StaticTokenAuthenticator
from api.delegated_identity import DelegatedFabricUserIdentity
from api.rbac import Grant, Principal
from api.scope import Scope
from operations import autonomous_investigation
from operations.tools import ToolResult

SNAPSHOT_ROUTES = (
    "/api/v1/copilot/investigate-context",
    "/api/v1/mcp/snapshots",
)


class _LedgerStore:
    def __init__(self):
        self.saved = []

    def add(self, ledger):
        self.saved.append(ledger)


def _setup(tmp_path, monkeypatch, principal):
    from api.routers import copilot, mcp, multi_agent

    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "deterministic")
    monkeypatch.setenv("AIOPS_BIND_DELEGATED_USER_RECORDS", "false")
    client = _client(tmp_path)
    client.app.state.context.authenticator = StaticTokenAuthenticator(
        {TOKEN: principal}
    )
    store = _LedgerStore()
    for router in (copilot, mcp, multi_agent):
        monkeypatch.setattr(router, "ledger_store", lambda: store)
    return client, store


def _principal(*grants):
    return Principal(subject="operator@example.com", grants=grants)


def _snapshot(**overrides):
    snapshot = {
        "page_kind": "network",
        "page_id": "network",
        "question": "Check network topology",
        "scope": {"declared": {"subscription": ["sub-1"]}},
    }
    snapshot.update(overrides)
    return snapshot


def _post(client, endpoint, snapshot):
    return client.post(
        endpoint,
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"snapshot": snapshot},
    )


@pytest.mark.parametrize(
    "endpoint",
    (*SNAPSHOT_ROUTES, "/api/v1/agents/investigations?subscription=sub-1"),
)
def test_deterministic_dispatch_preserves_caller_and_narrowed_scope(
    tmp_path, monkeypatch, endpoint
):
    principal = _principal(
        Grant("reader", Scope.from_mapping({"subscription": ["sub-1", "sub-2"]}))
    )
    client, store = _setup(tmp_path, monkeypatch, principal)
    observed = []

    def call(name, arguments, *, context, scope, principal=None):
        observed.append((name, principal, scope))
        return ToolResult(status="unavailable")

    monkeypatch.setattr(autonomous_investigation, "call_tool", call)
    if "/agents/" in endpoint:
        response = client.post(
            endpoint,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"objective": "Check network topology"},
        )
    else:
        response = _post(
            client,
            endpoint,
            _snapshot(
                selected_resources=[{
                    "resource_id": (
                        "/subscriptions/sub-1/resourceGroups/rg/"
                        "providers/Microsoft.Network/virtualNetworks/vnet"
                    ),
                    "resource_type": "virtualNetworks",
                }],
                evidence=[{"evidence_id": "e1", "section": "network"}],
                rechecks=["e1"],
            ),
        )

    assert response.status_code == 200, response.text
    assert store.saved[-1]["scope"] == {"subscription": ["sub-1"]}
    assert observed
    assert all(caller == principal for _, caller, _ in observed)
    assert all(scope.to_dict() == {"subscription": ["sub-1"]} for _, _, scope in observed)
    assert sum(name == "network_topology" for name, _, _ in observed) >= 2
    if endpoint in SNAPSHOT_ROUTES:
        assert any(name.startswith("fabric_iq_") for name, _, _ in observed)
        assert any(
            call["operation"] == "request-evidence"
            for call in store.saved[-1]["tool_calls"]
        )


@pytest.mark.parametrize("endpoint", SNAPSHOT_ROUTES)
@pytest.mark.parametrize("kind", ["selected", "evidence"])
def test_snapshot_rejects_resource_outside_its_declared_scope(
    tmp_path, monkeypatch, endpoint, kind
):
    principal = _principal(
        Grant("reader", Scope.from_mapping({"subscription": ["sub-1", "sub-2"]}))
    )
    client, store = _setup(tmp_path, monkeypatch, principal)
    resource = (
        "/subscriptions/sub-2/resourceGroups/rg/"
        "providers/Microsoft.Network/virtualNetworks/vnet"
    )
    if kind == "selected":
        snapshot = _snapshot(
            selected_resources=[{"resource_id": resource, "resource_type": "virtualNetworks"}]
        )
    else:
        snapshot = _snapshot(
            evidence=[{"evidence_id": "e1", "section": "network", "resource_id": resource}]
        )

    response = _post(client, endpoint, snapshot)
    assert response.status_code in {400, 403}, response.text
    assert not store.saved


@pytest.mark.parametrize("endpoint", SNAPSHOT_ROUTES)
@pytest.mark.parametrize("limit", ["grant", "query"])
def test_snapshot_cannot_widen_authorized_or_requested_scope(
    tmp_path, monkeypatch, endpoint, limit
):
    grant = (
        Grant("reader", Scope.from_mapping({"subscription": ["sub-1"]}))
        if limit == "grant"
        else Grant("reader")
    )
    client, store = _setup(tmp_path, monkeypatch, _principal(grant))
    if limit == "query":
        endpoint += "?subscription=sub-1"
    response = _post(
        client,
        endpoint,
        _snapshot(scope={"declared": {"subscription": ["sub-1", "sub-2"]}}),
    )
    assert response.status_code in {400, 403}, response.text
    assert not store.saved


@pytest.mark.parametrize("endpoint", SNAPSHOT_ROUTES)
def test_snapshot_declaration_selects_a_compatible_grant(
    tmp_path, monkeypatch, endpoint
):
    principal = _principal(
        Grant(
            "reader",
            Scope.from_mapping({"subscription": ["sub-1"], "business_service": ["one"]}),
        ),
        Grant(
            "reader",
            Scope.from_mapping({"subscription": ["sub-2"], "business_service": ["two"]}),
        ),
    )
    client, store = _setup(tmp_path, monkeypatch, principal)
    monkeypatch.setattr(
        autonomous_investigation,
        "call_tool",
        lambda *_args, **_kwargs: ToolResult(status="empty"),
    )

    selected = _post(client, endpoint, _snapshot())
    assert selected.status_code == 200, selected.text
    assert store.saved[-1]["scope"] == {
        "subscription": ["sub-1"],
        "business_service": ["one"],
    }
    unselected = _post(client, endpoint, _snapshot(scope={"declared": {}}))
    assert unselected.status_code == 403
    assert len(store.saved) == 1


@pytest.mark.parametrize("endpoint", SNAPSHOT_ROUTES)
def test_snapshot_can_narrow_an_unconstrained_dimension(tmp_path, monkeypatch, endpoint):
    principal = _principal(
        Grant("reader", Scope.from_mapping({"subscription": ["sub-1"]}))
    )
    client, store = _setup(tmp_path, monkeypatch, principal)
    monkeypatch.setattr(
        autonomous_investigation,
        "call_tool",
        lambda *_args, **_kwargs: ToolResult(status="empty"),
    )

    response = _post(
        client,
        endpoint,
        _snapshot(scope={"declared": {
            "subscription": ["sub-1"],
            "environment": ["prod"],
        }}),
    )
    assert response.status_code == 200, response.text
    assert store.saved[-1]["scope"] == {
        "environment": ["prod"],
        "subscription": ["sub-1"],
    }


@pytest.mark.parametrize("endpoint", SNAPSHOT_ROUTES)
def test_delegated_user_validation_receives_the_effective_snapshot_scope(
    tmp_path, monkeypatch, endpoint
):
    from api import dependencies

    principal = _principal(
        Grant("reader", Scope.from_mapping({"subscription": ["sub-1", "sub-2"]}))
    )
    client, store = _setup(tmp_path, monkeypatch, principal)
    monkeypatch.setenv("AIOPS_BIND_DELEGATED_USER_RECORDS", "true")
    observed = []

    def validated_identity(*, effective_scope, **_kwargs):
        observed.append(effective_scope)
        return DelegatedFabricUserIdentity(
            principal_subject=principal.subject,
            tenant_id="11111111-1111-4111-8111-111111111111",
            object_id="22222222-2222-4222-8222-222222222222",
        )

    monkeypatch.setattr(dependencies, "validated_delegated_user_identity", validated_identity)
    monkeypatch.setattr(
        autonomous_investigation,
        "call_tool",
        lambda *_args, **_kwargs: ToolResult(status="empty"),
    )
    response = _post(client, endpoint, _snapshot())
    assert response.status_code == 200, response.text
    assert [scope.to_dict() for scope in observed] == [{"subscription": ["sub-1"]}]
    assert "delegated_user_sha256" in store.saved[-1]
    assert "delegated_user_sha256" not in response.text


@pytest.mark.parametrize(
    "endpoint",
    (
        "/api/v1/copilot/investigate-context",
        "/api/v1/copilot/investigate?subscription=sub-1",
        "/api/v1/agents/investigations?subscription=sub-1",
    ),
)
def test_canonical_dispatch_preserves_authenticated_caller(
    tmp_path, monkeypatch, endpoint
):
    from api.routers import copilot
    from operations import orchestration_service

    principal = _principal(Grant("reader"))
    client, _ = _setup(tmp_path, monkeypatch, principal)
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "canonical")
    observed = []

    def call(name, arguments, *, context, scope, principal=None):
        observed.append((name, principal, scope))
        return ToolResult(status="empty")

    monkeypatch.setattr(copilot, "call_tool", call)
    monkeypatch.setattr(orchestration_service, "call_tool", call)
    if "investigate-context" in endpoint:
        response = _post(client, endpoint, _snapshot())
    else:
        field = "objective" if "/agents/" in endpoint else "question"
        response = client.post(
            endpoint,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={field: "Check network topology"},
        )

    assert response.status_code == 200, response.text
    assert observed
    assert all(caller == principal for _, caller, _ in observed)
    assert all(scope.to_dict() == {"subscription": ["sub-1"]} for _, _, scope in observed)


@pytest.mark.parametrize("tool", ["inventory_resources", "governance_summary"])
def test_canonical_inventory_executor_preserves_authenticated_caller(
    monkeypatch, tool
):
    from api.routers import copilot

    principal = _principal(Grant("reader"))
    scope = Scope.from_mapping({"subscription": ["sub-1"]})
    observed = []

    def call(name, arguments, *, context, scope, principal=None):
        observed.append(principal)
        return ToolResult(status="empty")

    monkeypatch.setattr(copilot, "call_tool", call)
    executor = copilot._inventory_executor(
        copilot.CanonicalInventorySelector(family="os"),
        principal=principal,
    )
    executor(tool, {}, context=object(), scope=scope)
    assert observed == [principal]
