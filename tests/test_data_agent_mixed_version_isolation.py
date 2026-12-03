"""Delegated records must not appear at legacy replica lookup paths."""

from __future__ import annotations

from copy import deepcopy

import pytest

from api.delegated_identity import (
    DelegatedFabricUserIdentity,
    delegated_user_fingerprint,
)
from api.scope import Scope
from operations.autonomous_investigation import InvestigationLedgerStore
from operations.investigation_thread_store import (
    InvestigationThreadStore,
    ThreadNotFound,
)
from storage.onelake_documents import OneLakeDocumentStore

_SUBJECT = "same-username@example.test"
_SCOPE = Scope.unrestricted()
_USER = DelegatedFabricUserIdentity(
    _SUBJECT,
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
)
_OTHER = DelegatedFabricUserIdentity(
    _SUBJECT,
    _USER.tenant_id,
    "33333333-3333-4333-8333-333333333333",
)
_FINGERPRINT = delegated_user_fingerprint(_USER)
_OTHER_FINGERPRINT = delegated_user_fingerprint(_OTHER)


def _ledger(ledger_id: str, *, delegated: bool) -> dict:
    record = {
        "ledger_id": ledger_id,
        "created_by": _SUBJECT,
        "scope": {},
        "findings": [{"summary": "private evidence"}],
        "decisions": [],
        "approvals": [],
    }
    if delegated:
        record["delegated_user_sha256"] = _FINGERPRINT
    return record


def test_bound_thread_is_invisible_to_legacy_lookup_and_rehydrates(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    store = InvestigationThreadStore(documents=documents)
    thread = store.create(_SUBJECT, _SCOPE, delegated_user_sha256=_FINGERPRINT)
    store.append(
        thread.thread_id,
        _SUBJECT,
        _SCOPE,
        {"snapshot_id": "snap-private", "question": "private question"},
        delegated_user_sha256=_FINGERPRINT,
    )

    assert documents.read(f"threads/{thread.thread_id}.json") == {}
    assert documents.read(f"threads/delegated/{thread.thread_id}.json")["thread_id"] == thread.thread_id
    restarted = InvestigationThreadStore(documents=documents)
    assert restarted.history(
        thread.thread_id, _SUBJECT, _SCOPE, delegated_user_sha256=_FINGERPRINT
    )[0]["question"] == "private question"
    with pytest.raises(ThreadNotFound):
        restarted.history(thread.thread_id, _SUBJECT, _SCOPE)
    with pytest.raises(ThreadNotFound):
        restarted.history(
            thread.thread_id, _SUBJECT, _SCOPE, delegated_user_sha256=_OTHER_FINGERPRINT
        )


def test_bound_ledger_is_invisible_to_legacy_lookup_and_rehydrates(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    ledger_id = "mai-123456789abc"
    InvestigationLedgerStore(documents=documents).add(_ledger(ledger_id, delegated=True))

    assert documents.read(f"ledgers/{ledger_id}.json") == {}
    assert documents.read(f"ledgers/delegated/{ledger_id}.json")["ledger_id"] == ledger_id
    restarted = InvestigationLedgerStore(documents=documents)
    assert restarted.get(ledger_id, _SUBJECT) is None
    assert restarted.get(ledger_id, _SUBJECT, delegated_user_sha256=_OTHER_FINGERPRINT) is None
    assert restarted.get(ledger_id, _SUBJECT, delegated_user_sha256=_FINGERPRINT) is not None
    assert restarted.record_decision(
        ledger_id, _SUBJECT, "accept_finding", {}, delegated_user_sha256=_FINGERPRINT
    ) is not None
    assert InvestigationLedgerStore(documents=documents).get(
        ledger_id, _SUBJECT, delegated_user_sha256=_FINGERPRINT
    )["decisions"]


def test_legacy_and_bound_ledgers_with_same_id_keep_distinct_cache_entries(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    ledger_id = "ctx-123456789abc"
    store = InvestigationLedgerStore(documents=documents)
    bound = _ledger(ledger_id, delegated=True)
    bound["findings"][0]["summary"] = "bound evidence"
    store.add(bound)
    legacy = _ledger(ledger_id, delegated=False)
    legacy["findings"][0]["summary"] = "legacy evidence"
    store.add(legacy)

    assert store.get(ledger_id, _SUBJECT)["findings"][0]["summary"] == "legacy evidence"
    assert store.get(
        ledger_id, _SUBJECT, delegated_user_sha256=_FINGERPRINT
    )["findings"][0]["summary"] == "bound evidence"
    assert store.get(ledger_id, _SUBJECT)["findings"][0]["summary"] == "legacy evidence"


def test_cleanup_discovers_delegated_threads_without_deleting_legacy_record(tmp_path):
    clock = [1_000.0]
    documents = OneLakeDocumentStore(tmp_path)
    store = InvestigationThreadStore(documents=documents, clock=lambda: clock[0])
    thread = store.create(_SUBJECT, _SCOPE, delegated_user_sha256=_FINGERPRINT)
    legacy_copy = deepcopy(thread.to_document())
    legacy_copy["schema_version"] = "1"
    del legacy_copy["delegated_user_sha256"]
    legacy_copy["created_at"] = clock[0] + 1_000
    legacy_copy["last_seen"] = clock[0] + 1_000
    documents.write(f"threads/{thread.thread_id}.json", legacy_copy, expected_revision=0)

    clock[0] += 3_601
    restarted = InvestigationThreadStore(documents=documents, clock=lambda: clock[0])
    assert restarted.cleanup(max_removals=1) == 1
    assert documents.read(f"threads/delegated/{thread.thread_id}.json") == {}
    assert documents.read(f"threads/{thread.thread_id}.json")["thread_id"] == thread.thread_id


def test_earlier_bound_records_in_legacy_paths_are_not_silently_adopted(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    thread_store = InvestigationThreadStore()
    thread = thread_store.create(_SUBJECT, _SCOPE, delegated_user_sha256=_FINGERPRINT)
    documents.write(f"threads/{thread.thread_id}.json", thread.to_document(), expected_revision=0)
    ledger_id = "ctx-123456789abc"
    old_ledger = _ledger(ledger_id, delegated=True)
    old_ledger["delegated_identity_version"] = 1
    documents.put(f"ledgers/{ledger_id}.json", old_ledger)
    persisted_ledger = documents.read(f"ledgers/{ledger_id}.json")

    restarted = InvestigationThreadStore(documents=documents)
    with pytest.raises(ThreadNotFound):
        restarted.history(
            thread.thread_id, _SUBJECT, _SCOPE, delegated_user_sha256=_FINGERPRINT
        )
    with pytest.raises(ThreadNotFound):
        restarted.history(thread.thread_id, _SUBJECT, _SCOPE)
    ledgers = InvestigationLedgerStore(documents=documents)
    assert ledgers.get(ledger_id, _SUBJECT) is None
    assert ledgers.get(ledger_id, _SUBJECT, delegated_user_sha256=_FINGERPRINT) is None
    assert documents.read(f"ledgers/{ledger_id}.json") == persisted_ledger
