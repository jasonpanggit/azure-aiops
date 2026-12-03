"""HTTP-level exact request admission and historical recovery."""

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_api_copilot_investigation import HEADERS, TOKEN, StubAgent, _context

from api.app import create_app
from api.delegated_identity import DelegatedFabricUserIdentity
from api.dependencies import get_delegated_user
from api.rbac import Grant, Principal
from api.routers import copilot
from api.scope import Scope
from operations import orchestration_service
from operations.investigation_thread_store import InvestigationThreadStore
from operations.tools import ToolResult
from storage.onelake_documents import OneLakeDocumentStore

PATH = "/api/v1/copilot/investigate"
QUESTION = "Tell me about Retail Banking"


def _key():
    return f"req-{int(time.time() * 1000)}-{uuid.uuid4().hex}"


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    documents = OneLakeDocumentStore(tmp_path / "documents")
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: False)
    agent = StubAgent()
    context = _context(
        tmp_path,
        agent,
        principals={
            TOKEN: Principal(subject="admin@example.com", grants=(Grant("admin"),)),
            "other-token-0123456789abcdef01": Principal(
                subject="other@example.com", grants=(Grant("admin"),)
            ),
        },
    )
    client = TestClient(create_app(context), raise_server_exceptions=False)
    return client, store, documents, agent


def test_real_turn_receipt_history_and_same_key_retry(recovery):
    client, _, _, agent = recovery
    key = _key()
    body = {"question": QUESTION, "request_key": key, "session_id": "root"}
    response = client.post(PATH, json=body, params={"subscription": "sub-a"}, headers=HEADERS)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["request_key"] == key
    assert data["thread_id"].startswith("thr-")
    assert data["thread_revision"] == 1
    assert data["answer"]["text"] == "Narrated answer."

    receipt = client.get(
        f"/api/v1/copilot/requests/{key}",
        params={"subscription": "sub-a"},
        headers=HEADERS,
    )
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["data"] == {
        "request_key": key,
        "status": "completed",
        "durability": "durable",
        "thread_id": data["thread_id"],
        "thread_revision": 1,
    }
    history = client.get(
        f"/api/v1/copilot/threads/{data['thread_id']}/history",
        params={"subscription": "sub-a", "expected_revision": 1},
        headers=HEADERS,
    )
    assert history.status_code == 200, history.text
    assert history.json()["data"]["turns"][0]["question"] == QUESTION
    assert history.json()["data"]["turns"][0]["observation_status"] == "historical"
    assert history.json()["data"]["continuation_scope_match"] is True
    catalog = client.get(
        "/api/v1/copilot/threads", params={"subscription": "sub-a"}, headers=HEADERS
    )
    assert [row["thread_id"] for row in catalog.json()["data"]["threads"]] == [
        data["thread_id"]
    ]

    duplicate = client.post(
        PATH,
        json={**body, "question": "A different question"},
        params={"subscription": "sub-a"},
        headers=HEADERS,
    )
    assert duplicate.status_code == 409, duplicate.text
    assert len(agent.calls) == 1


def test_canonical_keyed_turn_and_exact_continuation_are_recoverable(recovery, monkeypatch):
    client, _, _, _ = recovery
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    provider = Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"}))
    monkeypatch.setattr(orchestration_service, "call_tool", provider)
    key = _key()
    body = {"question": "Show network topology", "request_key": key, "session_id": "root"}
    first = client.post(PATH, json=body, headers=HEADERS)
    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert data["request_key"] == key
    assert data["thread_revision"] == 1
    assert provider.call_count > 0
    calls = provider.call_count
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 409
    assert provider.call_count == calls
    receipt = client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS)
    assert receipt.json()["data"]["status"] == "completed"
    history = client.get(
        f"/api/v1/copilot/threads/{data['thread_id']}/history",
        params={"expected_revision": 1},
        headers=HEADERS,
    )
    assert history.json()["data"]["turns"][0]["request_key"] == key

    next_key = _key()
    continuation = {
        "question": "Show network topology again",
        "request_key": next_key,
        "thread_id": data["thread_id"],
        "expected_thread_revision": 1,
    }
    second = client.post(PATH, json=continuation, headers=HEADERS)
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_revision"] == 2
    assert second.json()["data"]["thread_id"] == data["thread_id"]
    calls = provider.call_count
    stale = client.post(PATH, json={**continuation, "request_key": _key()}, headers=HEADERS)
    assert stale.status_code == 409
    assert provider.call_count == calls


@pytest.mark.parametrize("keyed_first", [False, True])
def test_canonical_session_continues_across_keyed_and_unkeyed_calls(
    recovery, monkeypatch, keyed_first
):
    client, store, _, _ = recovery
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(
        orchestration_service,
        "call_tool",
        Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"})),
    )
    body = {"question": "Show network topology", "session_id": "shared-session"}
    first = client.post(
        PATH, json={**body, **({"request_key": _key()} if keyed_first else {})},
        headers=HEADERS,
    )
    assert first.status_code == 200, first.text
    second = client.post(
        PATH, json={**body, **({} if keyed_first else {"request_key": _key()})},
        headers=HEADERS,
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_id"] == first.json()["data"]["thread_id"]
    assert second.json()["data"]["thread_revision"] == 2
    history = client.get("/api/v1/copilot/history/shared-session", headers=HEADERS)
    assert history.status_code == 200, history.text
    assert len(history.json()["data"]["turns"]) == 2


@pytest.mark.parametrize("keyed_first", [False, True])
def test_expired_canonical_session_rebinds_keyed_and_unkeyed_calls(
    recovery, monkeypatch, keyed_first
):
    client, store, _, _ = recovery
    now = [time.time()]
    store._clock = lambda: now[0]
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(
        orchestration_service,
        "call_tool",
        Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"})),
    )
    body = {"question": "Show network topology", "session_id": "expired-session"}
    first = client.post(
        PATH, json={**body, **({"request_key": _key()} if keyed_first else {})},
        headers=HEADERS,
    )
    assert first.status_code == 200, first.text
    now[0] += store._idle_ttl_seconds + 1
    second = client.post(PATH, json={**body, "request_key": _key()}, headers=HEADERS)
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_id"] != first.json()["data"]["thread_id"]
    assert any("no longer available" in item for item in second.json()["warnings"])
    third = client.post(PATH, json=body, headers=HEADERS)
    assert third.status_code == 200, third.text
    assert third.json()["data"]["thread_id"] == second.json()["data"]["thread_id"]
    assert third.json()["data"]["thread_revision"] == 2
    history = client.get("/api/v1/copilot/history/expired-session", headers=HEADERS)
    assert len(history.json()["data"]["turns"]) == 2


def test_canonical_session_does_not_adopt_another_scope(recovery, monkeypatch):
    client, store, _, _ = recovery
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(
        orchestration_service,
        "call_tool",
        Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"})),
    )
    body = {"question": "Show network topology", "session_id": "scoped-session"}
    first = client.post(PATH, json=body, params={"subscription": "sub-a"}, headers=HEADERS)
    assert first.status_code == 200, first.text
    second = client.post(
        PATH,
        json={**body, "request_key": _key()},
        params={"subscription": "sub-b"},
        headers=HEADERS,
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_id"] != first.json()["data"]["thread_id"]
    assert second.json()["data"]["thread_revision"] == 1
    original = client.get(
        "/api/v1/copilot/history/scoped-session",
        params={"subscription": "sub-a"},
        headers=HEADERS,
    )
    assert len(original.json()["data"]["turns"]) == 1


@pytest.mark.parametrize("operation", ["investigate", "history"])
def test_stale_canonical_cleanup_cannot_remove_replacement(
    recovery, monkeypatch, operation
):
    client, store, _, _ = recovery
    now = [time.time()]
    store._clock = lambda: now[0]
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    provider = Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"}))
    monkeypatch.setattr(orchestration_service, "call_tool", provider)
    body = {"question": "Show network topology", "session_id": "racing-session"}
    first = client.post(PATH, json=body, headers=HEADERS)
    assert first.status_code == 200, first.text
    old_id = first.json()["data"]["thread_id"]
    now[0] += store._idle_ttl_seconds + 1
    replacement = store.create("admin@example.com", Scope.unrestricted())
    forget = store.forget_legacy_binding

    def replace_before_forget(session_id, principal, **kwargs):
        assert kwargs["expected_thread_id"] == old_id
        forget(session_id, principal, **kwargs)
        store.bind_legacy_session(session_id, principal, replacement.thread_id)
        return forget(session_id, principal, **kwargs)

    monkeypatch.setattr(store, "forget_legacy_binding", replace_before_forget)
    calls = provider.call_count
    response = (
        client.post(PATH, json=body, headers=HEADERS)
        if operation == "investigate"
        else client.get("/api/v1/copilot/history/racing-session", headers=HEADERS)
    )
    assert response.status_code == 409, response.text
    assert provider.call_count == calls
    assert store.resolve_legacy_binding(
        "racing-session", "admin@example.com"
    ) == replacement.thread_id


def test_canonical_failed_receipt_completion_never_redispatches(recovery, monkeypatch):
    client, _, documents, _ = recovery
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    provider = Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"}))
    monkeypatch.setattr(orchestration_service, "call_tool", provider)
    actual_write = documents.write

    def fail_receipt_completion(name, payload, *, expected_revision):
        if name.startswith("copilot-requests/"):
            raise OSError("synthetic receipt completion failure")
        return actual_write(name, payload, expected_revision=expected_revision)

    monkeypatch.setattr(documents, "write", fail_receipt_completion)
    key = _key()
    body = {"question": "Show network topology", "request_key": key}
    response = client.post(PATH, json=body, headers=HEADERS)
    assert response.status_code == 503
    calls = provider.call_count
    assert calls > 0
    receipt = client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS)
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 409
    assert provider.call_count == calls
    catalog = client.get("/api/v1/copilot/threads", headers=HEADERS).json()["data"]
    thread_id = catalog["threads"][0]["thread_id"]
    history = client.get(f"/api/v1/copilot/threads/{thread_id}/history", headers=HEADERS)
    assert history.json()["data"]["turns"][0]["request_key"] == key


def test_canonical_overlapping_same_key_dispatches_once(recovery, monkeypatch):
    client, _, _, _ = recovery
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    entered, finish = Event(), Event()

    def blocked_provider(*args, **kwargs):
        entered.set()
        assert finish.wait(timeout=10)
        return ToolResult(status="ok", data={"summary": "Evidence"})

    provider = Mock(side_effect=blocked_provider)
    monkeypatch.setattr(orchestration_service, "call_tool", provider)
    body = {"question": "Show network topology", "request_key": _key()}
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(client.post, PATH, json=body, headers=HEADERS)
        assert entered.wait(timeout=10)
        try:
            duplicate = client.post(PATH, json=body, headers=HEADERS)
            assert duplicate.status_code == 409, duplicate.text
            assert provider.call_count == 1
        finally:
            finish.set()
        assert first.result(timeout=10).status_code == 200


def test_canonical_concurrent_thread_change_is_not_reconciled(recovery, monkeypatch):
    client, store, _, _ = recovery
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda: True)
    provider = Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"}))
    monkeypatch.setattr(orchestration_service, "call_tool", provider)
    first = client.post(
        PATH, json={"question": "Show network topology", "request_key": _key()}, headers=HEADERS
    )
    assert first.status_code == 200, first.text
    thread_id = first.json()["data"]["thread_id"]

    def concurrent_turn(*args, **kwargs):
        store.append(
            thread_id,
            "admin@example.com",
            Scope.unrestricted(),
            {"question": "Another committed turn", "tool_calls": []},
            expected_revision=1,
        )
        return ToolResult(status="ok", data={"summary": "Evidence"})

    provider.side_effect = concurrent_turn
    key = _key()
    response = client.post(
        PATH,
        json={
            "question": "Show network topology",
            "request_key": key,
            "thread_id": thread_id,
            "expected_thread_revision": 1,
        },
        headers=HEADERS,
    )
    assert response.status_code == 409, response.text
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).json()["data"][
        "status"
    ] == "accepted_outcome_unconfirmed"
    history = client.get(f"/api/v1/copilot/threads/{thread_id}/history", headers=HEADERS)
    assert [turn["question"] for turn in history.json()["data"]["turns"]] == [
        "Show network topology",
        "Another committed turn",
    ]


def test_exact_continuation_appends_only_the_reviewed_revision(recovery):
    client, _, _, agent = recovery
    first = client.post(
        PATH, json={"question": QUESTION, "request_key": _key()}, headers=HEADERS
    ).json()["data"]
    next_key = _key()
    continuation = {
        "question": "Tell me about payments",
        "request_key": next_key,
        "thread_id": first["thread_id"],
        "expected_thread_revision": 1,
    }
    second = client.post(PATH, json=continuation, headers=HEADERS)
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_id"] == first["thread_id"]
    assert second.json()["data"]["thread_revision"] == 2
    assert any("does not use earlier turns" in warning for warning in second.json()["warnings"])
    old_history = client.get(
        f"/api/v1/copilot/threads/{first['thread_id']}/history",
        params={"expected_revision": 1},
        headers=HEADERS,
    )
    assert old_history.status_code == 409
    stale = client.post(
        PATH, json={**continuation, "request_key": _key()}, headers=HEADERS
    )
    assert stale.status_code == 409
    assert len(agent.calls) == 2
    history = client.get(
        f"/api/v1/copilot/threads/{first['thread_id']}/history",
        params={"expected_revision": 2},
        headers=HEADERS,
    ).json()["data"]
    assert [turn["question"] for turn in history["turns"]] == [
        QUESTION,
        "Tell me about payments",
    ]


def test_implicit_session_is_durable_and_isolated_by_scope(recovery, monkeypatch):
    client, _, documents, agent = recovery
    body = {"question": QUESTION, "session_id": "root", "request_key": _key()}
    first = client.post(PATH, json=body, params={"subscription": "sub-a"}, headers=HEADERS)
    assert first.status_code == 200, first.text
    first_data = first.json()["data"]

    restarted = InvestigationThreadStore(documents=OneLakeDocumentStore(documents.root))
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: restarted)
    second = client.post(
        PATH,
        json={**body, "question": "Tell me about payments", "request_key": _key()},
        params={"subscription": "sub-a"},
        headers=HEADERS,
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_id"] == first_data["thread_id"]
    assert second.json()["data"]["thread_revision"] == 2
    assert any("does not use earlier turns" in warning for warning in second.json()["warnings"])

    another_scope = client.post(
        PATH,
        json={**body, "request_key": _key()},
        params={"subscription": "sub-b"},
        headers=HEADERS,
    )
    assert another_scope.status_code == 200, another_scope.text
    assert another_scope.json()["data"]["thread_id"] != first_data["thread_id"]
    assert another_scope.json()["data"]["thread_revision"] == 1
    assert len(agent.calls) == 3


@pytest.mark.parametrize("sweep", [False, True])
def test_unavailable_implicit_session_starts_new_thread_with_warning(recovery, sweep):
    client, store, _, _ = recovery
    now = [time.time()]
    store._clock = lambda: now[0]
    body = {"question": QUESTION, "session_id": "root", "request_key": _key()}
    first = client.post(PATH, json=body, headers=HEADERS)
    assert first.status_code == 200, first.text
    now[0] += store._idle_ttl_seconds + 1
    if sweep:
        store.cleanup()

    second = client.post(PATH, json={**body, "request_key": _key()}, headers=HEADERS)
    assert second.status_code == 200, second.text
    assert second.json()["data"]["thread_id"] != first.json()["data"]["thread_id"]
    assert second.json()["data"]["thread_revision"] == 1
    assert any("no longer available" in warning for warning in second.json()["warnings"])


def test_receipt_and_history_are_caller_and_scope_bound(recovery):
    client, _, _, _ = recovery
    key = _key()
    data = client.post(
        PATH,
        json={"question": QUESTION, "request_key": key},
        params={"subscription": "sub-a"},
        headers=HEADERS,
    ).json()["data"]
    foreign_headers = {"Authorization": "Bearer other-token-0123456789abcdef01"}
    for headers, subscription in ((foreign_headers, "sub-a"), (HEADERS, "sub-b")):
        assert client.get(
            f"/api/v1/copilot/requests/{key}",
            params={"subscription": subscription},
            headers=headers,
        ).status_code == 404
        assert client.get(
            f"/api/v1/copilot/threads/{data['thread_id']}/history",
            params={"subscription": subscription},
            headers=headers,
        ).status_code == 404


def test_narrowed_history_withholds_the_original_request_key(recovery):
    client, _, _, _ = recovery
    key = _key()
    response = client.post(
        PATH, json={"question": QUESTION, "request_key": key}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    thread_id = response.json()["data"]["thread_id"]
    history = client.get(
        f"/api/v1/copilot/threads/{thread_id}/history",
        params={"subscription": "sub-a"},
        headers=HEADERS,
    )
    assert history.status_code == 200, history.text
    turn = history.json()["data"]["turns"][0]
    assert turn["status"] == "historical_scope_restricted"
    assert "request_key" not in turn


def test_delegated_user_binding_applies_to_admission_and_recovery(recovery):
    client, _, _, _ = recovery
    tenant = "00000000-0000-0000-0000-000000000001"
    first = DelegatedFabricUserIdentity(
        "admin@example.com", tenant, "00000000-0000-0000-0000-000000000002"
    )
    second = DelegatedFabricUserIdentity(
        "admin@example.com", tenant, "00000000-0000-0000-0000-000000000003"
    )
    client.app.dependency_overrides[get_delegated_user] = lambda: first
    key = _key()
    response = client.post(PATH, json={"question": QUESTION, "request_key": key}, headers=HEADERS)
    assert response.status_code == 200, response.text
    thread_id = response.json()["data"]["thread_id"]
    client.app.dependency_overrides[get_delegated_user] = lambda: second
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).status_code == 404
    assert client.get(f"/api/v1/copilot/threads/{thread_id}/history", headers=HEADERS).status_code == 404
    assert client.get("/api/v1/copilot/threads", headers=HEADERS).json()["data"]["threads"] == []
    client.app.dependency_overrides[get_delegated_user] = lambda: first
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).status_code == 200
    assert client.get(f"/api/v1/copilot/threads/{thread_id}/history", headers=HEADERS).status_code == 200


@pytest.mark.parametrize("bound_first", [False, True])
def test_binding_change_cannot_dispatch_the_same_request_twice(recovery, bound_first):
    client, _, _, agent = recovery
    user = DelegatedFabricUserIdentity(
        "admin@example.com",
        "00000000-0000-0000-0000-000000000001",
        "00000000-0000-0000-0000-000000000002",
    )
    first_owner, second_owner = (user, None) if bound_first else (None, user)
    client.app.dependency_overrides[get_delegated_user] = lambda: first_owner
    key = _key()
    body = {"question": QUESTION, "request_key": key}
    first = client.post(PATH, json=body, headers=HEADERS)
    assert first.status_code == 200, first.text

    client.app.dependency_overrides[get_delegated_user] = lambda: second_owner
    duplicate = client.post(PATH, json=body, headers=HEADERS)
    assert duplicate.status_code == 409, duplicate.text
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).status_code == 404
    client.app.dependency_overrides[get_delegated_user] = lambda: first_owner
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).status_code == 200
    assert len(agent.calls) == 1


def test_overlapping_same_key_requests_dispatch_once(recovery, monkeypatch):
    client, _, _, agent = recovery
    entered, finish = Event(), Event()
    actual_run = copilot.run_investigation

    def blocked_provider(*args, **kwargs):
        entered.set()
        assert finish.wait(timeout=10)
        return actual_run(*args, **kwargs)

    monkeypatch.setattr(copilot, "run_investigation", blocked_provider)
    body = {"question": QUESTION, "request_key": _key()}
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(client.post, PATH, json=body, headers=HEADERS)
        assert entered.wait(timeout=10)
        try:
            duplicate = client.post(PATH, json=body, headers=HEADERS)
            assert duplicate.status_code == 409, duplicate.text
        finally:
            finish.set()
        assert first.result(timeout=10).status_code == 200
    assert len(agent.calls) == 1


def test_failed_completion_retains_actual_history_but_never_redispatches(
    recovery, monkeypatch
):
    client, _, documents, agent = recovery
    actual_write = documents.write

    def fail_receipt_completion(name, payload, *, expected_revision):
        if name.startswith("copilot-requests/"):
            raise OSError("synthetic receipt completion failure")
        return actual_write(name, payload, expected_revision=expected_revision)

    monkeypatch.setattr(documents, "write", fail_receipt_completion)
    key = _key()
    body = {"question": QUESTION, "request_key": key}
    response = client.post(PATH, json=body, headers=HEADERS)
    assert response.status_code == 503
    receipt = client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS)
    assert receipt.status_code == 200
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 409
    catalog = client.get("/api/v1/copilot/threads", headers=HEADERS).json()["data"]
    assert len(catalog["threads"]) == 1
    thread_id = catalog["threads"][0]["thread_id"]
    history = client.get(f"/api/v1/copilot/threads/{thread_id}/history", headers=HEADERS)
    assert history.json()["data"]["turns"][0]["question"] == QUESTION
    assert len(agent.calls) == 1


def test_unconfirmed_receipt_can_be_correlated_with_identical_retained_questions(
    recovery, monkeypatch
):
    client, _, documents, agent = recovery
    first_key, second_key = _key(), _key()
    body = {"question": QUESTION, "session_id": "same-session"}
    first = client.post(PATH, json={**body, "request_key": first_key}, headers=HEADERS)
    assert first.status_code == 200, first.text
    thread_id = first.json()["data"]["thread_id"]

    actual_write = documents.write

    def fail_receipt_completion(name, payload, *, expected_revision):
        if name.startswith("copilot-requests/"):
            raise OSError("synthetic receipt completion failure")
        return actual_write(name, payload, expected_revision=expected_revision)

    monkeypatch.setattr(documents, "write", fail_receipt_completion)
    second_body = {**body, "request_key": second_key}
    second = client.post(PATH, json=second_body, headers=HEADERS)
    assert second.status_code == 503
    receipt = client.get(f"/api/v1/copilot/requests/{second_key}", headers=HEADERS)
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=second_body, headers=HEADERS).status_code == 409

    restarted = InvestigationThreadStore(documents=OneLakeDocumentStore(documents.root))
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: restarted)
    history = client.get(
        f"/api/v1/copilot/threads/{thread_id}/history",
        params={"expected_revision": 2},
        headers=HEADERS,
    )
    assert history.status_code == 200, history.text
    turns = history.json()["data"]["turns"]
    assert [turn["question"] for turn in turns] == [QUESTION, QUESTION]
    assert [turn["request_key"] for turn in turns] == [first_key, second_key]
    assert all(turn["observation_status"] == "historical" for turn in turns)
    assert len(agent.calls) == 2


@pytest.mark.parametrize("committed", [False, True])
def test_ambiguous_thread_write_never_invents_or_redispatches_a_result(
    recovery, monkeypatch, committed
):
    client, _, documents, agent = recovery
    actual_write = documents.write

    def fail_thread_write(name, payload, *, expected_revision):
        if name.startswith("threads/") and payload.get("thread_revision") == 1:
            if committed:
                actual_write(name, payload, expected_revision=expected_revision)
            raise TimeoutError("synthetic thread write failure")
        return actual_write(name, payload, expected_revision=expected_revision)

    monkeypatch.setattr(documents, "write", fail_thread_write)
    key = _key()
    body = {"question": QUESTION, "request_key": key}
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 503
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).json()["data"][
        "status"
    ] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 409

    restarted = InvestigationThreadStore(documents=OneLakeDocumentStore(documents.root))
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: restarted)
    threads = client.get("/api/v1/copilot/threads", headers=HEADERS).json()["data"]["threads"]
    assert len(threads) == 1
    history = client.get(
        f"/api/v1/copilot/threads/{threads[0]['thread_id']}/history", headers=HEADERS
    )
    assert history.status_code == 200, history.text
    assert [turn["request_key"] for turn in history.json()["data"]["turns"]] == (
        [key] if committed else []
    )
    assert len(agent.calls) == 1


def test_lost_completion_response_recovers_the_committed_receipt(recovery, monkeypatch):
    client, _, documents, agent = recovery
    actual_write = documents.write

    def lose_completion_response(name, payload, *, expected_revision):
        actual_write(name, payload, expected_revision=expected_revision)
        if name.startswith("copilot-requests/"):
            raise TimeoutError("synthetic lost completion response")

    monkeypatch.setattr(documents, "write", lose_completion_response)
    key = _key()
    body = {"question": QUESTION, "request_key": key}
    response = client.post(PATH, json=body, headers=HEADERS)
    assert response.status_code == 503
    receipt = client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS)
    assert receipt.status_code == 200
    assert receipt.json()["data"]["status"] == "completed"
    thread_id = receipt.json()["data"]["thread_id"]
    history = client.get(
        f"/api/v1/copilot/threads/{thread_id}/history",
        params={"expected_revision": receipt.json()["data"]["thread_revision"]},
        headers=HEADERS,
    )
    assert history.json()["data"]["turns"][0]["question"] == QUESTION
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 409
    assert len(agent.calls) == 1


def test_thread_failure_after_admission_does_not_dispatch(recovery, monkeypatch):
    client, store, _, _ = recovery
    monkeypatch.setattr(store, "create", Mock(side_effect=copilot.ThreadStoreUnavailable()))
    provider = Mock(side_effect=AssertionError("provider must not run"))
    monkeypatch.setattr(copilot, "run_investigation", provider)
    key = _key()
    body = {"question": QUESTION, "request_key": key}
    response = client.post(PATH, json=body, headers=HEADERS)
    assert response.status_code == 503
    assert "no provider work was dispatched for this attempt" in response.text.lower()
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).json()["data"][
        "status"
    ] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 409
    provider.assert_not_called()


def test_provider_failure_never_redispatches_the_accepted_key(recovery, monkeypatch):
    client, _, _, _ = recovery
    provider = Mock(side_effect=RuntimeError("synthetic provider failure"))
    monkeypatch.setattr(copilot, "run_investigation", provider)
    key = _key()
    body = {"question": QUESTION, "request_key": key}
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 500
    assert client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS).json()["data"][
        "status"
    ] == "accepted_outcome_unconfirmed"
    assert client.post(PATH, json=body, headers=HEADERS).status_code == 409
    provider.assert_called_once()


def test_thread_conflict_does_not_replace_the_reviewed_conversation(recovery, monkeypatch):
    client, store, _, agent = recovery
    first = client.post(
        PATH, json={"question": QUESTION, "request_key": _key()}, headers=HEADERS
    ).json()["data"]
    actual_run = copilot.run_investigation

    def concurrent_turn(*args, **kwargs):
        result = actual_run(*args, **kwargs)
        store.append(
            first["thread_id"],
            "admin@example.com",
            Scope.unrestricted(),
            {"question": "Another committed turn", "tool_calls": []},
            expected_revision=1,
        )
        return result

    monkeypatch.setattr(copilot, "run_investigation", concurrent_turn)
    key = _key()
    response = client.post(
        PATH,
        json={
            "question": "A concurrent question",
            "request_key": key,
            "thread_id": first["thread_id"],
            "expected_thread_revision": 1,
        },
        headers=HEADERS,
    )
    assert response.status_code == 409
    assert "Provider work may have completed" in response.text
    receipt = client.get(f"/api/v1/copilot/requests/{key}", headers=HEADERS)
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    assert len(agent.calls) == 2


def test_missing_durable_storage_rejects_before_provider(recovery, monkeypatch):
    client, _, _, _ = recovery
    monkeypatch.setattr(copilot, "investigation_thread_store", InvestigationThreadStore)
    provider = Mock(side_effect=AssertionError("provider must not run"))
    monkeypatch.setattr(copilot, "run_investigation", provider)
    response = client.post(
        PATH, json={"question": QUESTION, "request_key": _key()}, headers=HEADERS
    )
    assert response.status_code == 503
    assert "no provider work was dispatched" in response.text
    provider.assert_not_called()
