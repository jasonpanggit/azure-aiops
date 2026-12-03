"""HTTP owner binding must come from the validated request, not caller metadata."""

from __future__ import annotations

import json
from collections import OrderedDict
from copy import copy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_api_copilot_investigation import _context
from test_api_copilot_snapshot import _body as context_body
from test_api_copilot_unified import _canonical_body
from test_fabric_iq_auth import (
    TENANT,
    USER_ID,
    _headers,
    authenticator,  # noqa: F401
    signing_key,  # noqa: F401
)

from api.app import create_app
from api.auth import (
    GatewayOrDirectAuthenticator,
    ManagedIdentityGatewayAuthenticator,
    StaticTokenAuthenticator,
)
from api.delegated_identity import (
    DelegatedFabricUserIdentity,
    delegated_user_fingerprint,
)
from api.rbac import Grant, Principal
from api.scope import Scope
from operations.autonomous_investigation import InvestigationLedgerStore
from operations.investigation import ConversationStore
from operations.investigation_thread_store import InvestigationThreadStore
from storage.onelake_documents import OneLakeDocumentStore

_OTHER_USER = "ffffffff-ffff-4fff-8fff-ffffffffffff"
_SUBJECT = "reader@example.test"
_FINGERPRINT = delegated_user_fingerprint(
    DelegatedFabricUserIdentity(_SUBJECT, TENANT, USER_ID)
)


@pytest.fixture
def routes(tmp_path, monkeypatch, request):
    import operations.orchestration_service as orchestration
    from api.routers import copilot, mcp, multi_agent
    from operations import investigation

    key = request.getfixturevalue("signing_key")
    direct_authenticator = request.getfixturevalue("authenticator")
    documents = OneLakeDocumentStore(tmp_path / "documents")
    ledgers = InvestigationLedgerStore(documents=documents)
    threads = InvestigationThreadStore(documents=documents)
    monkeypatch.setenv("AIOPS_BIND_DELEGATED_USER_RECORDS", "true")
    monkeypatch.delenv("AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", raising=False)
    monkeypatch.setattr(investigation, "_CONVERSATION_STORE", ConversationStore())
    monkeypatch.setattr(orchestration, "investigation_thread_store", lambda: threads)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())
    for router in (copilot, mcp, multi_agent):
        monkeypatch.setattr(router, "ledger_store", lambda: ledgers)

    context = _context(tmp_path, None)
    context.authenticator = direct_authenticator
    return SimpleNamespace(
        client=TestClient(create_app(context), raise_server_exceptions=False),
        context=context,
        documents=documents,
        ledgers=ledgers,
        threads=threads,
        first=_headers(key),
        second=_headers(key, oid=_OTHER_USER),
    )


@pytest.mark.parametrize("mode", ["canonical", "deterministic"])
def test_question_history_is_bound_across_both_orchestrators(routes, monkeypatch, mode):
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", mode)
    client = routes.client
    path = "/api/v1/copilot/investigate"
    history = "/api/v1/copilot/history/shared-session"

    first = client.post(
        path,
        headers=routes.first,
        json={"question": "Tell me about Retail Banking", "session_id": "shared-session"},
    )
    assert first.status_code == 200, first.text
    assert len(client.get(history, headers=routes.first).json()["data"]["turns"]) == 1
    assert client.get(history, headers=routes.second).json()["data"]["turns"] == []

    second = client.post(
        path,
        headers=routes.second,
        json={"question": "What changed?", "session_id": "shared-session"},
    )
    assert second.status_code == 200, second.text
    assert len(client.get(history, headers=routes.first).json()["data"]["turns"]) == 1
    assert len(client.get(history, headers=routes.second).json()["data"]["turns"]) == 1

    if mode == "canonical":
        thread_id = first.json()["data"]["thread_id"]
        assert routes.documents.read(f"threads/{thread_id}.json") == {}
        assert routes.documents.read(f"threads/delegated/{thread_id}.json")[
            "delegated_user_sha256"
        ] == _FINGERPRINT
        assert second.json()["data"]["thread_id"] != thread_id
    assert _FINGERPRINT not in first.text
    assert routes.first["authorization"] not in first.text


@pytest.mark.parametrize("mode", ["canonical", "deterministic"])
@pytest.mark.parametrize("creator", ["agent", "context", "snapshot"])
def test_ledger_creation_read_action_and_replay_bind_the_same_signed_user(
    routes, monkeypatch, mode, creator
):
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", mode)
    client = routes.client
    if creator == "agent":
        created = client.post(
            "/api/v1/agents/investigations",
            headers=routes.first,
            json={"objective": "Investigate network", "timeout_seconds": 5},
        )
    elif creator == "context":
        created = client.post(
            "/api/v1/copilot/investigate-context",
            headers=routes.first,
            json=context_body(),
        )
    else:
        created = client.post(
            "/api/v1/mcp/snapshots",
            headers=routes.first,
            json=context_body(),
        )

    assert created.status_code == 200, created.text
    public = created.json() if creator == "snapshot" else created.json()["data"]
    ledger_id = public["ledger_id"]
    assert "delegated_user_sha256" not in public
    assert "delegated_identity_version" not in public
    assert routes.first["authorization"] not in json.dumps(public)
    assert routes.documents.read(f"ledgers/{ledger_id}.json") == {}
    assert routes.documents.read(f"ledgers/delegated/{ledger_id}.json")[
        "delegated_user_sha256"
    ] == _FINGERPRINT
    assert routes.ledgers.get(ledger_id, _SUBJECT) is None

    read = f"/api/v1/agents/investigations/{ledger_id}"
    action = f"{read}/actions"
    assert client.get(read, headers=routes.first).status_code == 200
    assert client.get(read, headers=routes.second).status_code == 404
    spoofed = {**routes.second, "x-delegated-user-sha256": _FINGERPRINT}
    assert client.get(read, headers=spoofed).status_code == 404
    assert client.post(
        action,
        headers=spoofed,
        json={"action": "accept_finding", "payload": {"delegated_user_sha256": _FINGERPRINT}},
    ).status_code == 404
    assert client.post(
        action,
        headers=routes.first,
        json={"action": "accept_finding", "payload": {}},
    ).status_code == 200
    assert len(client.get(read, headers=routes.first).json()["data"]["decisions"]) == 1

    replay = f"/api/v1/mcp/snapshots/{ledger_id}/replay"
    if creator == "snapshot":
        assert client.get(replay, headers=routes.first).status_code == 200
    assert client.get(replay, headers=routes.second).status_code == 404


@pytest.mark.parametrize("mode", ["canonical", "deterministic"])
@pytest.mark.parametrize(
    "endpoint", ["/api/v1/copilot/investigate-context", "/api/v1/mcp/snapshots"]
)
def test_narrowed_snapshot_keeps_signed_user_ownership(routes, monkeypatch, mode, endpoint):
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", mode)
    body = context_body()
    body["snapshot"]["scope"] = {"declared": {"subscription": ["sub-1"]}}

    created = routes.client.post(endpoint, headers=routes.first, json=body)
    assert created.status_code == 200, created.text
    data = created.json() if endpoint.endswith("/snapshots") else created.json()["data"]
    ledger_id = data["ledger_id"]
    assert data["scope"] == {"subscription": ["sub-1"]}
    assert routes.documents.read(f"ledgers/{ledger_id}.json") == {}
    assert routes.documents.read(f"ledgers/delegated/{ledger_id}.json")[
        "delegated_user_sha256"
    ] == _FINGERPRINT
    read = f"/api/v1/agents/investigations/{ledger_id}"
    assert routes.client.get(read, headers=routes.first).status_code == 200
    assert routes.client.get(read, headers=routes.second).status_code == 404
    if endpoint.endswith("/snapshots"):
        replay = f"/api/v1/mcp/snapshots/{ledger_id}/replay"
        assert routes.client.get(replay, headers=routes.first).status_code == 200
        assert routes.client.get(replay, headers=routes.second).status_code == 404


@pytest.mark.parametrize(
    "endpoint", ["/api/v1/copilot/investigate-context", "/api/v1/mcp/snapshots"]
)
@pytest.mark.parametrize(
    "failure", ["scope", "object-id-grant", "restricted-object-id-grant", "configuration"]
)
def test_narrowed_snapshot_does_not_fall_back_for_invalid_signed_user(
    routes, request, endpoint, failure
):
    body = context_body()
    body["snapshot"]["scope"] = {"declared": {"subscription": ["sub-1"]}}
    headers = routes.first
    if failure == "scope":
        headers = _headers(request.getfixturevalue("signing_key"), scp="other_permission")
    elif failure == "object-id-grant":
        routes.context.authenticator.grants_resolver = lambda subject, _roles: (
            () if subject == USER_ID else (Grant("reader"),)
        )
    elif failure == "restricted-object-id-grant":
        routes.context.authenticator.grants_resolver = lambda subject, _roles: (
            (Grant("reader", Scope({"subscription": ["sub-1"]})),)
            if subject == USER_ID
            else (Grant("reader"),)
        )
    else:
        routes.context.authenticator.required_user_scope = None

    response = routes.client.post(endpoint, headers=headers, json=body)
    assert response.status_code == (503 if failure == "configuration" else 403), response.text
    assert routes.documents.list_names("ledgers", limit=10)[0] == []


@pytest.mark.parametrize(
    "endpoint", ["/api/v1/copilot/investigate-context", "/api/v1/mcp/snapshots"]
)
def test_restricted_query_keeps_legacy_snapshot_ownership(routes, endpoint):
    body = context_body()
    body["snapshot"]["scope"] = {"declared": {"subscription": ["sub-1"]}}
    created = routes.client.post(
        f"{endpoint}?subscription=sub-1", headers=routes.first, json=body
    )
    assert created.status_code == 200, created.text
    data = created.json() if endpoint.endswith("/snapshots") else created.json()["data"]
    ledger_id = data["ledger_id"]
    assert routes.documents.read(f"ledgers/{ledger_id}.json")["ledger_id"] == ledger_id
    assert routes.documents.read(f"ledgers/delegated/{ledger_id}.json") == {}


def test_canonical_thread_continuation_requires_the_same_signed_user(routes):
    client = routes.client
    path = "/api/v1/copilot/investigations"
    first = client.post(path, headers=routes.first, json=_canonical_body())
    assert first.status_code == 200, first.text
    thread_id = first.json()["data"]["thread_id"]
    assert routes.documents.read(f"threads/{thread_id}.json") == {}
    assert routes.documents.read(f"threads/delegated/{thread_id}.json")[
        "delegated_user_sha256"
    ] == _FINGERPRINT

    continued = _canonical_body(thread_id=thread_id)
    assert client.post(path, headers=routes.second, json=continued).status_code == 404
    assert client.post(path, headers=routes.first, json=continued).status_code == 200


def test_static_and_restricted_callers_cannot_read_bound_ledger(routes):
    created = routes.client.post(
        "/api/v1/mcp/snapshots", headers=routes.first, json=context_body()
    )
    assert created.status_code == 200, created.text
    ledger_id = created.json()["ledger_id"]
    replay = f"/api/v1/mcp/snapshots/{ledger_id}/replay"

    static_context = copy(routes.context)
    static_context.authenticator = StaticTokenAuthenticator(
        {"legacy-token-0123456789": Principal(subject=_SUBJECT, grants=(Grant("reader"),))}
    )
    static_client = TestClient(create_app(static_context), raise_server_exceptions=False)
    assert static_client.get(
        replay,
        headers={
            "Authorization": "Bearer legacy-token-0123456789",
            "x-delegated-user-sha256": _FINGERPRINT,
        },
    ).status_code == 404
    assert routes.client.get(
        f"{replay}?subscription=sub-1", headers=routes.first
    ).status_code == 404


@pytest.mark.parametrize(
    ("claim", "missing_configuration", "expected_status"),
    [
        ("other_permission", False, 403),
        ("access_as_user_extra", False, 403),
        ("", False, 403),
        ("access_as_user", True, 503),
    ],
)
@pytest.mark.parametrize("auth_mode", ["direct", "gateway-direct"])
def test_eligible_direct_user_cannot_fall_back_to_legacy_records(
    routes, request, claim, missing_configuration, expected_status, auth_mode
):
    direct = routes.context.authenticator
    if missing_configuration:
        direct.required_user_scope = None
    if auth_mode == "gateway-direct":
        routes.context.authenticator = GatewayOrDirectAuthenticator(
            gateway=ManagedIdentityGatewayAuthenticator(
                verifier=SimpleNamespace(verify=lambda _headers: None),
                grants_resolver=lambda _subject, _roles: (Grant("reader"),),
            ),
            direct=direct,
        )
    headers = _headers(request.getfixturevalue("signing_key"), scp=claim)

    assert routes.client.get("/api/v1/copilot/tools", headers=headers).status_code == 200
    created = routes.client.post(
        "/api/v1/mcp/snapshots", headers=headers, json=context_body()
    )
    assert created.status_code == expected_status, created.text
    assert routes.documents.list_names("ledgers", limit=10)[0] == []


def test_username_grant_without_object_id_grant_cannot_fall_back(routes):
    routes.context.authenticator.grants_resolver = lambda subject, _roles: (
        () if subject == USER_ID else (Grant("reader"),)
    )
    created = routes.client.post(
        "/api/v1/mcp/snapshots", headers=routes.first, json=context_body()
    )
    assert created.status_code == 403, created.text
    assert routes.documents.list_names("ledgers", limit=10)[0] == []


def test_gateway_caller_keeps_legacy_records_when_binding_is_enabled(routes):
    gateway = ManagedIdentityGatewayAuthenticator(
        verifier=SimpleNamespace(verify=lambda _headers: None),
        grants_resolver=lambda _subject, _roles: (Grant("reader"),),
    )
    routes.context.authenticator = GatewayOrDirectAuthenticator(
        gateway=gateway, direct=routes.context.authenticator
    )
    headers = {
        "x-aiops-workload-authorization": "Bearer synthetic-workload-token",
        "x-ms-client-principal-name": _SUBJECT,
    }

    created = routes.client.post(
        "/api/v1/mcp/snapshots", headers=headers, json=context_body()
    )
    assert created.status_code == 200, created.text
    ledger_id = created.json()["ledger_id"]
    assert routes.documents.read(f"ledgers/{ledger_id}.json")["ledger_id"] == ledger_id
    assert routes.documents.read(f"ledgers/delegated/{ledger_id}.json") == {}


def test_binding_is_default_off_and_does_not_revalidate_legacy_requests(
    routes, monkeypatch
):
    from api import dependencies

    monkeypatch.delenv("AIOPS_BIND_DELEGATED_USER_RECORDS", raising=False)
    monkeypatch.setenv("AIOPS_AGENT_ORCHESTRATION_MODE", "deterministic")

    def unexpected_call(**_kwargs):
        pytest.fail("disabled owner binding must not revalidate the user assertion")

    monkeypatch.setattr(dependencies, "validated_delegated_user_identity", unexpected_call)
    created = routes.client.post(
        "/api/v1/mcp/snapshots", headers=routes.first, json=context_body()
    )
    assert created.status_code == 200, created.text
    ledger_id = created.json()["ledger_id"]
    assert routes.documents.read(f"ledgers/{ledger_id}.json")["ledger_id"] == ledger_id
    assert routes.documents.read(f"ledgers/delegated/{ledger_id}.json") == {}
    assert routes.client.get(
        f"/api/v1/mcp/snapshots/{ledger_id}/replay", headers=routes.first
    ).status_code == 200


@pytest.mark.parametrize("setting", ["tru", "enabled"])
def test_invalid_binding_setting_cannot_read_or_create_legacy_records(
    routes, monkeypatch, setting
):
    monkeypatch.setenv("AIOPS_BIND_DELEGATED_USER_RECORDS", "false")
    created = routes.client.post(
        "/api/v1/mcp/snapshots", headers=routes.first, json=context_body()
    )
    assert created.status_code == 200, created.text
    ledger_id = created.json()["ledger_id"]

    monkeypatch.setenv("AIOPS_BIND_DELEGATED_USER_RECORDS", setting)
    replay = routes.client.get(
        f"/api/v1/mcp/snapshots/{ledger_id}/replay", headers=routes.first
    )
    assert replay.status_code == 503
    assert replay.json()["error"]["code"] == "provider_unavailable"
    denied = routes.client.post(
        "/api/v1/mcp/snapshots", headers=routes.first, json=context_body()
    )
    assert denied.status_code == 503
    assert denied.json()["error"]["code"] == "provider_unavailable"
    assert routes.documents.list_names("ledgers", limit=10)[0] == [
        f"ledgers/{ledger_id}.json"
    ]
