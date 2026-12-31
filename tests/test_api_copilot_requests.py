"""Opt-in request admission is durable, authorized, and never redispatched."""
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_api_copilot_history import PARAMS, SCOPE
from test_api_multi_agent import TOKEN, _auth, _client
from test_investigation_thread_store import FakeClock

from api.auth import StaticTokenAuthenticator
from api.rbac import Grant, Principal
from api.routers import copilot
from operations import orchestration_service
from operations.copilot_request_store import receipt_document_name
from operations.investigation_thread_store import InvestigationThreadStore
from operations.tools import ToolResult
from storage.onelake_documents import OneLakeDocumentStore
from tests.copilot_authorization_fixtures import enable_authorized_canary

_CANONICAL_ADAPTER = copilot._investigate_via_canonical


def _fixture(tmp_path, monkeypatch):
    client = _client(tmp_path)
    documents = OneLakeDocumentStore(tmp_path / "receipts")
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: InvestigationThreadStore(documents=documents))
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda **_: True)
    execute = Mock(return_value={"data": {"thread_id": f"thr-{'b' * 32}", "thread_revision": 2}})
    monkeypatch.setattr(copilot, "_investigate_via_canonical", execute)
    key = f"req-{int(time.time() * 1000)}-{'a' * 32}"
    payload = {"question": "Review current evidence", "session_id": "root", "request_key": key}
    return client, documents, execute, key, payload


def test_admission_completion_and_replay_never_repeat_execution(tmp_path, monkeypatch):
    client, _, execute, key, payload = _fixture(tmp_path, monkeypatch)
    assert client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload).status_code == 200
    for changed in [payload, {**payload, "question": "Different question"}]:
        replay = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=changed)
        assert replay.status_code == 409
    receipt = client.get(f"/api/v1/copilot/requests/{key}", params=PARAMS, headers=_auth())
    assert receipt.status_code == 200
    assert receipt.json()["scope"] == SCOPE.to_dict()
    assert receipt.json()["data"]["status"] == "completed"
    assert receipt.json()["data"]["thread_revision"] == 2
    assert "Review current evidence" not in receipt.text
    execute.assert_called_once()


def test_compatibility_path_answers_a_keyed_request_without_claiming_a_receipt(tmp_path, monkeypatch):
    client, _, execute, key, payload = _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda **_: False)
    # A private session id: the compatibility path records turns in a process-wide store.
    payload = {**payload, "session_id": "compatibility-only"}
    response = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["fallback_reason"] == "compatibility_rollout"
    assert data["tool_calls"]
    assert "request_key" not in data
    assert "thread_id" not in data
    assert client.get(f"/api/v1/copilot/requests/{key}", params=PARAMS, headers=_auth()).status_code == 404
    execute.assert_not_called()


def test_compatibility_path_refuses_a_continuation_before_any_tool_runs(tmp_path, monkeypatch):
    client, _, execute, _, payload = _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(copilot, "canonical_orchestration_enabled", lambda **_: False)
    investigate = Mock()
    monkeypatch.setattr(copilot, "run_investigation", investigate)
    payload = {**payload, "thread_id": f"thr-{'b' * 32}", "expected_thread_revision": 1}
    response = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload)
    assert response.status_code == 503, response.text
    assert "requires canonical orchestration" in response.text
    investigate.assert_not_called()
    execute.assert_not_called()


@pytest.mark.parametrize("unavailable", ["storage", "configuration"])
def test_admission_unavailable_never_dispatches(tmp_path, monkeypatch, unavailable):
    client, documents, execute, _, payload = _fixture(tmp_path, monkeypatch)
    if unavailable == "configuration":
        monkeypatch.setattr(copilot, "investigation_thread_store", lambda: InvestigationThreadStore())
    else:
        monkeypatch.setattr(documents, "create_only", Mock(side_effect=OSError("write failed")))
    response = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload)
    assert response.status_code == 503
    execute.assert_not_called()


def test_completion_write_failure_retains_unknown_outcome_without_reexecution(tmp_path, monkeypatch):
    client, documents, execute, key, payload = _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(documents, "replace_if_match", Mock(side_effect=OSError("completion failed")))
    first = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload)
    assert first.status_code == 503
    assert client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload).status_code == 409
    receipt = client.get(f"/api/v1/copilot/requests/{key}", params=PARAMS, headers=_auth())
    assert receipt.json()["data"]["status"] == "accepted_outcome_unconfirmed"
    execute.assert_called_once()


def test_receipt_authorization_not_found_and_unavailable_are_not_success(tmp_path, monkeypatch):
    client, documents, execute, key, payload = _fixture(tmp_path, monkeypatch)
    path = f"/api/v1/copilot/requests/{key}"
    assert client.get(path, params=PARAMS, headers=_auth()).status_code == 404
    assert client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload).status_code == 200
    assert client.get(path, params=PARAMS).status_code == 401
    assert client.get(path, params={**PARAMS, "owner": "different"}, headers=_auth()).status_code == 404
    client.app.state.context.authenticator = StaticTokenAuthenticator({TOKEN: Principal(subject="foreign", grants=(Grant("admin"),))})
    assert client.get(path, params=PARAMS, headers=_auth()).status_code == 404
    client.app.state.context.authenticator = StaticTokenAuthenticator({TOKEN: Principal(subject="operator@example.com", grants=(Grant("reader", copilot.Scope({"subscription": ["elsewhere"]})),))})
    assert client.get(path, params=PARAMS, headers=_auth()).status_code == 403
    client.app.state.context.authenticator = StaticTokenAuthenticator({TOKEN: Principal(subject="operator@example.com", grants=(Grant("admin"),))})
    monkeypatch.setattr(documents, "read_snapshot", Mock(side_effect=OSError("unavailable")))
    assert client.get(path, params=PARAMS, headers=_auth()).status_code == 503
    execute.assert_called_once()


def test_empty_receipt_is_unavailable_without_dispatch(tmp_path, monkeypatch):
    client, documents, execute, key, payload = _fixture(tmp_path, monkeypatch)
    path = f"/api/v1/copilot/requests/{key}"
    assert client.get(path, params=PARAMS, headers=_auth()).status_code == 404
    documents.create_only(receipt_document_name("operator@example.com", key), {})
    assert client.get(path, params=PARAMS, headers=_auth()).status_code == 503
    assert client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload).status_code == 503
    execute.assert_not_called()


def test_keyless_consumers_keep_existing_execution_contract(tmp_path, monkeypatch):
    client, _, execute, _, payload = _fixture(tmp_path, monkeypatch)
    del payload["request_key"]
    assert client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload).status_code == 200
    execute.assert_called_once()


def test_real_canonical_adapter_records_one_retained_turn_and_exact_receipt(tmp_path, monkeypatch):
    client, documents, _, key, payload = _fixture(tmp_path, monkeypatch)
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(copilot, "_investigate_via_canonical", _CANONICAL_ADAPTER)
    response = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["request_key"] == key
    assert data["thread_revision"] == 1
    assert client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload).status_code == 409
    receipt = client.get(f"/api/v1/copilot/requests/{key}", params=PARAMS, headers=_auth()).json()["data"]
    assert receipt["thread_id"] == data["thread_id"]
    assert receipt["thread_revision"] == 1
    history = client.get(f"/api/v1/copilot/threads/{data['thread_id']}/history", params={**PARAMS, "expected_revision": 1}, headers=_auth())
    assert history.status_code == 200
    assert len(history.json()["data"]["turns"]) == 1
    assert history.json()["data"]["turns"][0]["observation_status"] == "historical"


@pytest.mark.parametrize("keyed_first", [False, True])
def test_canonical_session_continues_across_keyed_and_unkeyed_calls(tmp_path, monkeypatch, keyed_first):
    enable_authorized_canary(monkeypatch)
    client, documents, _, key, _ = _fixture(tmp_path, monkeypatch)
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration_service, "_legacy_session_threads", OrderedDict())
    monkeypatch.setattr(copilot, "_investigate_via_canonical", _CANONICAL_ADAPTER)
    provider = Mock(return_value=ToolResult(status="ok", data={"summary": "Evidence"}))
    monkeypatch.setattr(orchestration_service, "call_tool", provider)
    body = {"question": "Show network topology", "session_id": "shared-session"}
    first = client.post(
        "/api/v1/copilot/investigate", params=PARAMS, headers=_auth(),
        json={**body, **({"request_key": key} if keyed_first else {})},
    )
    assert first.status_code == 200, first.text
    first_calls = provider.call_count
    assert first_calls > 0
    assert first.json()["data"]["tool_calls"][0]["data"]["summary"] == "Evidence"
    second = client.post(
        "/api/v1/copilot/investigate", params=PARAMS, headers=_auth(),
        json={**body, **({} if keyed_first else {"request_key": key})},
    )
    assert second.status_code == 200, second.text
    assert provider.call_count > first_calls
    assert second.json()["data"]["tool_calls"][0]["data"]["summary"] == "Evidence"
    assert second.json()["data"]["thread_id"] == first.json()["data"]["thread_id"]
    assert second.json()["data"]["thread_revision"] == 2
    history = client.get("/api/v1/copilot/history/shared-session", params=PARAMS, headers=_auth())
    assert history.status_code == 200, history.text
    assert len(history.json()["data"]["turns"]) == 2


def test_overlapping_canonical_requests_with_same_key_dispatch_once(tmp_path, monkeypatch):
    enable_authorized_canary(monkeypatch)
    client, documents, _, key, payload = _fixture(tmp_path, monkeypatch)
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration_service, "_legacy_session_threads", OrderedDict())
    execute = Mock(wraps=_CANONICAL_ADAPTER)
    monkeypatch.setattr(copilot, "_investigate_via_canonical", execute)
    entered, finish = Event(), Event()

    def blocked_provider(*args, **kwargs):
        entered.set()
        assert finish.wait(timeout=10)
        return ToolResult(status="ok", data={"summary": "Evidence"})

    provider = Mock(side_effect=blocked_provider)
    monkeypatch.setattr(orchestration_service, "call_tool", provider)
    admission_barrier = Barrier(2)
    create_only = documents.create_only
    receipt_name = receipt_document_name("operator@example.com", key)

    def synchronized_create(name, document):
        if name == receipt_name:
            admission_barrier.wait(timeout=10)
        return create_only(name, document)

    monkeypatch.setattr(documents, "create_only", synchronized_create)
    payload["question"] = "Show network topology"
    preflight = client.post(
        "/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json={},
    )
    assert preflight.status_code == 400, preflight.text
    assert preflight.json()["error"]["code"] == "invalid_request"
    clients = [TestClient(client.app) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        requests = [
            executor.submit(
                request_client.post,
                "/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload,
            )
            for request_client in clients
        ]
        provider_entered = entered.wait(timeout=12)
        try:
            if provider_entered:
                duplicate = client.post(
                    "/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload,
                )
                assert duplicate.status_code == 409, duplicate.text
        finally:
            finish.set()
        responses = [request.result(timeout=15) for request in requests]
    details = [(response.status_code, str(response.request.url), response.text) for response in responses]
    assert provider_entered, details
    assert sorted(response.status_code for response in responses) == [200, 409], details
    execute.assert_called_once()
    assert provider.call_count > 0


def _exact_fixture(tmp_path, monkeypatch):
    client, documents, _, key, payload = _fixture(tmp_path, monkeypatch)
    clock = FakeClock(time.time())
    store = InvestigationThreadStore(documents=documents, clock=clock)
    monkeypatch.setattr(copilot, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(copilot, "_investigate_via_canonical", _CANONICAL_ADAPTER)
    legacy = Mock(side_effect=AssertionError("Explicit continuation must not resolve a legacy session"))
    remember = Mock(side_effect=AssertionError("Explicit continuation must not rebind a legacy session"))
    monkeypatch.setattr(orchestration_service, "_legacy_session_thread_for_execution", legacy)
    monkeypatch.setattr(orchestration_service, "_remember_legacy_session_thread", remember)
    thread = store.create("operator@example.com", SCOPE)
    store.append(thread.thread_id, "operator@example.com", SCOPE, {"question": "Original retained question"})
    payload.update(thread_id=thread.thread_id, expected_thread_revision=1)
    return client, documents, store, clock, thread, key, payload, legacy, remember


def test_exact_continuation_appends_only_selected_revision_without_session_rebinding(tmp_path, monkeypatch):
    client, _, store, _, thread, key, payload, legacy, remember = _exact_fixture(tmp_path, monkeypatch)
    response = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["thread_id"] == thread.thread_id
    assert response.json()["data"]["thread_revision"] == 2
    assert response.json()["data"]["request_key"] == key
    retained = store.read_snapshot(thread.thread_id, "operator@example.com", SCOPE, expected_revision=2)
    assert len(retained["turns"]) == 2
    assert retained["turns"][0]["question"] == "Original retained question"
    legacy.assert_not_called()
    remember.assert_not_called()


def test_narrowed_history_read_is_allowed_but_cannot_restore_into_different_scope(tmp_path, monkeypatch):
    client, _, store, _, _, _, payload, legacy, remember = _exact_fixture(tmp_path, monkeypatch)
    thread = store.create("operator@example.com", copilot.Scope({"subscription": ["sub-prod"]}))
    store.append(thread.thread_id, "operator@example.com", copilot.Scope({"subscription": ["sub-prod"]}), {"question": "Broader private question"})
    payload.update(thread_id=thread.thread_id, expected_thread_revision=1)
    history = client.get(f"/api/v1/copilot/threads/{thread.thread_id}/history", params=PARAMS, headers=_auth())
    assert history.status_code == 200
    assert history.json()["data"]["continuation_scope_match"] is False
    assert "Broader private question" not in history.text
    response = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json=payload)
    assert response.status_code == 404
    assert store.read_snapshot(thread.thread_id, "operator@example.com", copilot.Scope({"subscription": ["sub-prod"]}))["thread_revision"] == 1
    legacy.assert_not_called()
    remember.assert_not_called()

@pytest.mark.parametrize("failure,status", [("stale", 409), ("missing", 404), ("foreign", 404), ("scope", 404), ("expired", 404)])
def test_exact_continuation_never_resets_identity_or_substitutes_new_thread(tmp_path, monkeypatch, failure, status):
    client, documents, store, clock, thread, _, payload, legacy, remember = _exact_fixture(tmp_path, monkeypatch)
    params = dict(PARAMS)
    payload["question"] = "show list of VMs"
    tool = Mock(side_effect=AssertionError("Rejected exact continuation cannot execute tools"))
    monkeypatch.setattr(orchestration_service, "call_tool", tool)
    if failure == "stale":
        payload["expected_thread_revision"] = 2
    elif failure == "missing":
        payload["thread_id"] = f"thr-{'f' * 32}"
    elif failure == "foreign":
        client.app.state.context.authenticator = StaticTokenAuthenticator({TOKEN: Principal(subject="foreign", grants=(Grant("admin"),))})
    elif failure == "scope":
        params["owner"] = "different"
    else:
        clock.advance(3601)
    before, _ = documents.list_names("threads/", limit=64)
    response = client.post("/api/v1/copilot/investigate", params=params, headers=_auth(), json=payload)
    assert response.status_code == status, response.text
    after, _ = documents.list_names("threads/", limit=64)
    assert set(after) <= set(before)
    if failure != "expired":
        assert store.read_snapshot(thread.thread_id, "operator@example.com", SCOPE)["thread_revision"] == 1
    legacy.assert_not_called()
    remember.assert_not_called()
    tool.assert_not_called()


@pytest.mark.parametrize("fields", [
    {"thread_id": f"thr-{'b' * 32}"},
    {"expected_thread_revision": 1},
    {"thread_id": "bad", "expected_thread_revision": 1},
    {"thread_id": f"thr-{'b' * 32}", "expected_thread_revision": 0},
    {"thread_id": f"thr-{'b' * 32}", "expected_thread_revision": 1, "request_key": None},
])
def test_incomplete_or_invalid_exact_target_rejected_before_dispatch(tmp_path, monkeypatch, fields):
    client, _, execute, _, payload = _fixture(tmp_path, monkeypatch)
    response = client.post("/api/v1/copilot/investigate", params=PARAMS, headers=_auth(), json={**payload, **fields})
    assert response.status_code in {400, 422}
    execute.assert_not_called()
