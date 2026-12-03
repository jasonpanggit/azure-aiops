"""Delegated identity isolation for the question-only orchestration adapter."""

from __future__ import annotations

import json
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

import operations.orchestration_service as orchestration
from api.delegated_identity import (
    DelegatedFabricUserIdentity,
    delegated_user_fingerprint,
)
from api.rbac import Grant, Principal
from api.scope import Scope
from operations.investigation_thread_store import (
    InvestigationThreadStore,
    ThreadNotFound,
    thread_document_name,
)
from operations.orchestration_contract import OrchestrationResult
from operations.tools import ToolResult
from storage.onelake_documents import OneLakeDocumentStore

_SUBJECT = "operator@example.com"
_SCOPE = Scope({"subscription": ["sub-a"]})
_PRINCIPAL = Principal(subject=_SUBJECT, grants=(Grant("admin"),))
_USER_A = DelegatedFabricUserIdentity(
    principal_subject=_SUBJECT,
    tenant_id="11111111-1111-4111-8111-111111111111",
    object_id="22222222-2222-4222-8222-222222222222",
)
_USER_B = DelegatedFabricUserIdentity(
    principal_subject=_SUBJECT,
    tenant_id=_USER_A.tenant_id,
    object_id="33333333-3333-4333-8333-333333333333",
)


def _execute(
    question: str, user: DelegatedFabricUserIdentity | None = None,
) -> OrchestrationResult:
    return orchestration.execute_from_question(
        question,
        scope=_SCOPE,
        context=object(),
        principal=_PRINCIPAL,
        session_id="shared-session",
        delegated_user=user,
    )


def _history(
    user: DelegatedFabricUserIdentity | None = None,
) -> list[dict[str, Any]]:
    return orchestration.legacy_session_history(
        "shared-session",
        principal_subject=_SUBJECT,
        scope=_SCOPE,
        delegated_user=user,
    )


@pytest.mark.parametrize("durable", [False, True])
def test_sessions_isolate_same_username_and_do_not_adopt_legacy_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, durable: bool,
) -> None:
    documents = OneLakeDocumentStore(tmp_path) if durable else None
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(orchestration, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())
    monkeypatch.setattr(
        orchestration, "call_tool", lambda *_args, **_kwargs: ToolResult(status="empty")
    )
    legacy_reads: list[str] = []

    class LegacyStore:
        def history(self, session_id: str, _subject: str) -> list[dict[str, Any]]:
            legacy_reads.append(session_id)
            return []

    monkeypatch.setattr("operations.investigation.conversation_store", LegacyStore)

    legacy = _execute("Explain the legacy view")
    assert legacy_reads == ["shared-session"]
    first = _execute("Explain user A's view", _USER_A)
    assert legacy_reads == ["shared-session"]
    assert _history(_USER_B) == []
    second = _execute("Show network topology", _USER_A)
    other = _execute("Explain user B's view", _USER_B)

    assert len({legacy.thread_id, first.thread_id, other.thread_id}) == 3
    assert first.thread_id == second.thread_id
    assert [turn["question"] for turn in _history()] == ["Explain the legacy view"]
    assert [turn["question"] for turn in _history(_USER_A)] == [
        "Explain user A's view",
        "Show network topology",
    ]
    assert [turn["question"] for turn in _history(_USER_B)] == ["Explain user B's view"]
    assert legacy_reads == ["shared-session"]
    with pytest.raises(ThreadNotFound):
        store.history(
            first.thread_id,
            _SUBJECT,
            _SCOPE,
            delegated_user_sha256=delegated_user_fingerprint(_USER_B),
        )
    serialized = json.dumps(first.model_dump(mode="json"))
    assert _USER_A.object_id not in serialized
    assert delegated_user_fingerprint(_USER_A) not in serialized


def test_bound_session_survives_restart_and_resets_only_its_missing_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(orchestration, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())

    first = _execute("First user A question", _USER_A)
    other = _execute("First user B question", _USER_B)
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())

    continued = _execute("Second user A question", _USER_A)
    assert continued.thread_id == first.thread_id
    assert len(_history(_USER_A)) == 2

    documents.delete(
        thread_document_name(
            first.thread_id, delegated_user_sha256=delegated_user_fingerprint(_USER_A)
        )
    )
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())
    replacement = _execute("Replacement user A question", _USER_A)

    assert replacement.thread_id != first.thread_id
    assert "Legacy session continuity was reset after reauthorization." in (
        replacement.uncertainty
    )
    assert [turn["question"] for turn in _history(_USER_A)] == [
        "Replacement user A question"
    ]
    assert [turn["question"] for turn in _history(_USER_B)] == ["First user B question"]
    assert _execute("Second user B question", _USER_B).thread_id == other.thread_id


def test_bound_session_never_imports_a_misbound_legacy_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    store = InvestigationThreadStore(documents=documents)
    monkeypatch.setattr(orchestration, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())
    legacy = _execute("Legacy question")
    store.bind_legacy_session(
        "shared-session",
        _SUBJECT,
        legacy.thread_id,
        delegated_user_sha256=delegated_user_fingerprint(_USER_A),
    )

    result = _execute("Delegated question", _USER_A)

    assert result.thread_id != legacy.thread_id
    assert [turn["question"] for turn in _history(_USER_A)] == ["Delegated question"]
    assert [turn["question"] for turn in _history()] == ["Legacy question"]


def test_durable_history_reads_keep_the_session_cache_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InvestigationThreadStore(documents=OneLakeDocumentStore(tmp_path))
    monkeypatch.setattr(orchestration, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())
    monkeypatch.setattr(orchestration, "_MAX_LEGACY_SESSIONS", 2)
    fingerprint = delegated_user_fingerprint(_USER_A)
    for index in range(3):
        thread = store.create(_SUBJECT, _SCOPE, delegated_user_sha256=fingerprint)
        store.bind_legacy_session(
            f"session-{index}",
            _SUBJECT,
            thread.thread_id,
            delegated_user_sha256=fingerprint,
        )
        orchestration.legacy_session_history(
            f"session-{index}", principal_subject=_SUBJECT, scope=_SCOPE,
            delegated_user=_USER_A,
        )

    assert len(orchestration._legacy_session_threads) == 2
    assert (
        _SUBJECT, "session-0", fingerprint
    ) not in orchestration._legacy_session_threads


@pytest.mark.parametrize(
    "user",
    [
        DelegatedFabricUserIdentity(
            principal_subject="another@example.com",
            tenant_id=_USER_A.tenant_id,
            object_id=_USER_A.object_id,
        ),
        DelegatedFabricUserIdentity(
            principal_subject=_SUBJECT,
            tenant_id=_USER_A.tenant_id,
            object_id="00000000-0000-0000-0000-000000000000",
        ),
    ],
)
def test_invalid_user_fails_before_session_io(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user: DelegatedFabricUserIdentity,
) -> None:
    store = InvestigationThreadStore(documents=OneLakeDocumentStore(tmp_path))
    monkeypatch.setattr(orchestration, "investigation_thread_store", lambda: store)
    monkeypatch.setattr(orchestration, "_legacy_session_threads", OrderedDict())

    with pytest.raises(ThreadNotFound):
        _execute("Explain this view", user)
    with pytest.raises(ThreadNotFound):
        _history(user)
    assert not list(tmp_path.iterdir())
