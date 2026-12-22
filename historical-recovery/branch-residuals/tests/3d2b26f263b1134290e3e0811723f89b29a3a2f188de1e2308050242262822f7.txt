"""Historical Copilot recovery stays scoped, exact, and read-only."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier

import pytest
from test_investigation_thread_store import (
    BROAD,
    SUB_A,
    SUB_B,
    FakeClock,
    FakeDocuments,
)

from operations.investigation_thread_store import (
    IDLE_TTL_SECONDS,
    InvestigationThreadStore,
    ThreadNotFound,
    ThreadRevisionConflict,
    ThreadStoreUnavailable,
)
from storage.onelake_documents import OneLakeDocumentStore


def _turn(question="Retained question"):
    return {
        "question": question,
        "fact_status": "ok",
        "tool_calls": [
            {"tool": "inventory", "evidence": [{"resource_id": "resource-a"}]}
        ],
    }


def test_snapshot_is_exact_historical_and_does_not_renew_storage():
    documents, clock = FakeDocuments(), FakeClock()
    store = InvestigationThreadStore(documents=documents, clock=clock)
    thread = store.create("operator", SUB_A, delegated_user_sha256="a" * 64)
    store.append(
        thread.thread_id,
        "operator",
        SUB_A,
        _turn(),
        delegated_user_sha256="a" * 64,
    )
    before = deepcopy(documents.documents)
    clock.advance(30)

    snapshot = store.read_snapshot(
        thread.thread_id,
        "operator",
        SUB_A,
        expected_revision=1,
        delegated_user_sha256="a" * 64,
    )
    assert snapshot["thread_id"] == thread.thread_id
    assert snapshot["thread_revision"] == 1
    assert snapshot["durability"] == "durable"
    assert snapshot["observation_status"] == "historical"
    assert snapshot["continuation_scope_match"] is True
    assert snapshot["turns"][0]["question"] == "Retained question"
    assert snapshot["turns"][0]["tool_calls"][0]["observation_status"] == "historical"
    assert snapshot["turns"][0]["tool_calls"][0]["evidence"][0][
        "observation_status"
    ] == "historical"
    assert documents.documents == before
    assert documents.deleted == []
    with pytest.raises(ThreadRevisionConflict):
        store.read_snapshot(
            thread.thread_id,
            "operator",
            SUB_A,
            expected_revision=2,
            delegated_user_sha256="a" * 64,
        )
    assert documents.documents == before


def test_narrowed_scope_withholds_historical_turn_and_disallows_continuation():
    documents = FakeDocuments()
    store = InvestigationThreadStore(documents=documents)
    thread = store.create("operator", BROAD)
    store.append(thread.thread_id, "operator", BROAD, _turn())
    before = deepcopy(documents.documents)

    snapshot = store.read_snapshot(thread.thread_id, "operator", SUB_A)
    assert snapshot["continuation_scope_match"] is False
    assert snapshot["turns"][0]["status"] == "historical_scope_restricted"
    assert "Retained question" not in repr(snapshot)
    assert documents.documents == before


@pytest.mark.parametrize(
    "subject,scope,owner",
    [
        ("other", SUB_A, "a" * 64),
        ("operator", SUB_B, "a" * 64),
        ("operator", SUB_A, "b" * 64),
        ("operator", SUB_A, None),
        ("operator", SUB_A, "invalid"),
    ],
)
def test_snapshot_withholds_foreign_or_invalid_owner_scope(subject, scope, owner):
    store = InvestigationThreadStore(documents=FakeDocuments())
    thread = store.create("operator", SUB_A, delegated_user_sha256="a" * 64)
    store.append(
        thread.thread_id,
        "operator",
        SUB_A,
        _turn(),
        delegated_user_sha256="a" * 64,
    )
    with pytest.raises(ThreadNotFound):
        store.read_snapshot(
            thread.thread_id, subject, scope, delegated_user_sha256=owner
        )


def test_expired_history_read_does_not_delete_or_renew():
    documents, clock = FakeDocuments(), FakeClock()
    store = InvestigationThreadStore(documents=documents, clock=clock)
    thread = store.create("operator", SUB_A)
    store.append(thread.thread_id, "operator", SUB_A, _turn())
    before = deepcopy(documents.documents)
    clock.advance(IDLE_TTL_SECONDS + 1)

    with pytest.raises(ThreadNotFound):
        store.read_snapshot(thread.thread_id, "operator", SUB_A)
    assert documents.documents == before
    assert documents.deleted == []


def test_catalog_is_owner_bound_and_never_renews_history():
    documents = FakeDocuments()
    store = InvestigationThreadStore(documents=documents)
    own = store.create("operator", SUB_A, delegated_user_sha256="a" * 64)
    store.append(
        own.thread_id, "operator", SUB_A, _turn(), delegated_user_sha256="a" * 64
    )
    foreign = store.create("other", SUB_A, delegated_user_sha256="a" * 64)
    store.append(
        foreign.thread_id, "other", SUB_A, _turn("Foreign"), delegated_user_sha256="a" * 64
    )
    other_owner = store.create("operator", SUB_A, delegated_user_sha256="b" * 64)
    store.append(
        other_owner.thread_id,
        "operator",
        SUB_A,
        _turn("Other owner"),
        delegated_user_sha256="b" * 64,
    )
    before = deepcopy(documents.documents)

    result = store.list_owned("operator", SUB_A, delegated_user_sha256="a" * 64)
    assert [item["thread_id"] for item in result["threads"]] == [own.thread_id]
    assert result["threads"][0]["question"] == "Retained question"
    assert documents.documents == before
    assert documents.deleted == []
    assert store.list_owned("operator", SUB_A)["threads"] == []


def test_history_storage_failure_is_explicit():
    documents = FakeDocuments()
    store = InvestigationThreadStore(documents=documents)
    thread = store.create("operator", SUB_A)
    documents.fail_reads = True
    with pytest.raises(ThreadStoreUnavailable):
        store.read_snapshot(thread.thread_id, "operator", SUB_A)


def test_expired_binding_cannot_remove_a_newer_winner():
    store = InvestigationThreadStore(documents=FakeDocuments())
    old = store.create("operator", SUB_A)
    new = store.create("operator", SUB_A)
    assert store.bind_legacy_session("session", "operator", old.thread_id) == old.thread_id
    store.forget_legacy_binding("session", "operator", expected_thread_id=old.thread_id)
    assert store.bind_legacy_session("session", "operator", new.thread_id) == new.thread_id
    with pytest.raises(ThreadRevisionConflict):
        store.forget_legacy_binding(
            "session", "operator", expected_thread_id=old.thread_id
        )
    assert store.resolve_legacy_binding("session", "operator") == new.thread_id


def test_cross_instance_continuations_cannot_both_commit_the_same_revision(tmp_path):
    first = InvestigationThreadStore(documents=OneLakeDocumentStore(tmp_path))
    second = InvestigationThreadStore(documents=OneLakeDocumentStore(tmp_path))
    thread = first.create("operator", SUB_A)
    first.append(thread.thread_id, "operator", SUB_A, _turn("First"))
    barrier = Barrier(2)

    def append(store, question):
        store.read_snapshot(thread.thread_id, "operator", SUB_A, expected_revision=1)
        barrier.wait()
        try:
            store.append(
                thread.thread_id,
                "operator",
                SUB_A,
                _turn(question),
                expected_revision=1,
            )
            return "committed"
        except ThreadRevisionConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda pair: append(*pair), [(first, "A"), (second, "B")]))
    assert sorted(results) == ["committed", "conflict"]
    snapshot = second.read_snapshot(thread.thread_id, "operator", SUB_A, expected_revision=2)
    assert len(snapshot["turns"]) == 2
    assert snapshot["turns"][1]["question"] in {"A", "B"}
