"""Durable Copilot request admission never turns an uncertain result into a retry."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from api.scope import Scope
from operations.copilot_request_store import (
    ADMISSION_WINDOW_SECONDS,
    RECEIPT_TTL_SECONDS,
    CopilotRequestStore,
    RequestAlreadyAccepted,
    RequestKeyExpired,
    RequestReceiptNotFound,
    RequestReceiptUnavailable,
    receipt_document_name,
)
from storage.investigation_documents import AtomicInvestigationDocuments
from storage.onelake_documents import OneLakeDocumentStore

NOW = 1_800_000_000.0
KEY = f"req-{int(NOW * 1000)}-{'a' * 32}"
SCOPE = Scope({"subscription": ["sub-a"]})
PAYLOAD = {"question": "Synthetic question", "session_id": "test"}


def _store(tmp_path, *, now=NOW):
    return CopilotRequestStore(OneLakeDocumentStore(tmp_path), clock=lambda: now)


def test_completed_receipt_survives_restart_without_storing_the_question(tmp_path):
    store = _store(tmp_path)
    store.accept("operator", KEY, SCOPE, PAYLOAD)
    accepted = store.read("operator", KEY, SCOPE)
    assert accepted["status"] == "accepted_outcome_unconfirmed"
    assert accepted["thread_id"] == ""

    thread_id = "thr-" + "b" * 32
    store.complete("operator", KEY, SCOPE, thread_id=thread_id, thread_revision=3)
    restarted = _store(tmp_path)
    assert restarted.read("operator", KEY, SCOPE) == {
        "request_key": KEY,
        "status": "completed",
        "durability": "durable",
        "thread_id": thread_id,
        "thread_revision": 3,
    }
    record = store.documents.read_or_raise(receipt_document_name("operator", KEY))
    assert "Synthetic question" not in repr(record)
    with pytest.raises(RequestAlreadyAccepted):
        restarted.accept("operator", KEY, SCOPE, PAYLOAD)


def test_cross_instance_concurrent_admission_has_exactly_one_winner(tmp_path):
    count = 12
    barrier = Barrier(count)

    def attempt(_index):
        store = _store(tmp_path)
        barrier.wait()
        try:
            store.accept("operator", KEY, SCOPE, PAYLOAD)
            return "accepted"
        except RequestAlreadyAccepted:
            return "already accepted"

    with ThreadPoolExecutor(max_workers=count) as executor:
        results = list(executor.map(attempt, range(count)))
    assert results.count("accepted") == 1
    assert results.count("already accepted") == count - 1


def test_rejection_fence_survives_restart_and_prevents_admission(tmp_path):
    store = _store(tmp_path)
    store.reject_before_admission("operator", KEY, SCOPE, PAYLOAD)

    restarted = _store(tmp_path)
    assert restarted.read("operator", KEY, SCOPE) == {
        "request_key": KEY,
        "status": "rejected_before_admission",
        "durability": "durable",
        "thread_id": "",
        "thread_revision": 0,
    }
    with pytest.raises(RequestAlreadyAccepted):
        restarted.accept("operator", KEY, SCOPE, PAYLOAD)
    record = store.documents.read_or_raise(receipt_document_name("operator", KEY))
    assert record["status"] == "rejected_before_admission"
    assert "Synthetic question" not in repr(record)


def test_rejection_receipt_survives_restarting_the_investigation_document_adapter(tmp_path):
    documents = AtomicInvestigationDocuments(OneLakeDocumentStore(tmp_path))
    CopilotRequestStore(documents, clock=lambda: NOW).reject_before_admission(
        "operator", KEY, SCOPE, PAYLOAD
    )
    restarted = CopilotRequestStore(
        AtomicInvestigationDocuments(OneLakeDocumentStore(tmp_path)), clock=lambda: NOW
    )
    assert restarted.read("operator", KEY, SCOPE)["status"] == "rejected_before_admission"
    with pytest.raises(RequestAlreadyAccepted):
        restarted.accept("operator", KEY, SCOPE, PAYLOAD)


def test_concurrent_rejection_and_admission_have_one_cross_instance_winner(tmp_path):
    barrier = Barrier(2)

    def attempt(reject):
        store = _store(tmp_path)
        barrier.wait()
        try:
            if reject:
                store.reject_before_admission("operator", KEY, SCOPE, PAYLOAD)
                return "rejected"
            store.accept("operator", KEY, SCOPE, PAYLOAD)
            return "accepted"
        except RequestAlreadyAccepted:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        rejected, accepted = list(executor.map(attempt, (True, False)))
    assert (rejected, accepted) in {("rejected", "conflict"), ("conflict", "accepted")}
    if rejected == "rejected":
        assert _store(tmp_path).read("operator", KEY, SCOPE)["status"] == (
            "rejected_before_admission"
        )
    else:
        assert _store(tmp_path).read("operator", KEY, SCOPE)["status"] == (
            "accepted_outcome_unconfirmed"
        )


@pytest.mark.parametrize("owner", [None, "a" * 64])
def test_rejection_fence_cannot_replace_an_accepted_key(tmp_path, owner):
    store = _store(tmp_path)
    store.accept("operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=owner)
    with pytest.raises(RequestAlreadyAccepted):
        store.reject_before_admission("operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=owner)
    assert store.read("operator", KEY, SCOPE, delegated_user_sha256=owner)[
        "status"
    ] == "accepted_outcome_unconfirmed"


def test_lost_admission_response_still_prevents_redispatch(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)

    class LostResponseDocuments:
        def read_or_raise(self, name):
            return documents.read_or_raise(name)

        def create_only(self, name, payload):
            documents.create_only(name, payload)
            raise TimeoutError("synthetic lost write response")

    uncertain = CopilotRequestStore(LostResponseDocuments(), clock=lambda: NOW)
    with pytest.raises(RequestReceiptUnavailable):
        uncertain.accept("operator", KEY, SCOPE, PAYLOAD)
    with pytest.raises(RequestAlreadyAccepted):
        _store(tmp_path).accept("operator", KEY, SCOPE, PAYLOAD)
    assert _store(tmp_path).read("operator", KEY, SCOPE)["status"] == (
        "accepted_outcome_unconfirmed"
    )


def test_lost_rejection_write_response_is_recoverable_without_redispatch(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)

    class LostResponseDocuments:
        def read_or_raise(self, name):
            return documents.read_or_raise(name)

        def create_only(self, name, payload):
            documents.create_only(name, payload)
            raise TimeoutError("synthetic lost rejection write response")

    uncertain = CopilotRequestStore(LostResponseDocuments(), clock=lambda: NOW)
    with pytest.raises(RequestReceiptUnavailable):
        uncertain.reject_before_admission("operator", KEY, SCOPE, PAYLOAD)
    restarted = _store(tmp_path)
    assert restarted.read("operator", KEY, SCOPE)["status"] == "rejected_before_admission"
    with pytest.raises(RequestAlreadyAccepted):
        restarted.accept("operator", KEY, SCOPE, PAYLOAD)


@pytest.mark.parametrize("status", ["accepted", "rejected"])
@pytest.mark.parametrize(
    "subject,key,scope,owner",
    [
        ("other", KEY, SCOPE, "a" * 64),
        ("operator", KEY.replace("a" * 32, "c" * 32), SCOPE, "a" * 64),
        ("operator", KEY, Scope({"subscription": ["sub-b"]}), "a" * 64),
        ("operator", KEY, SCOPE, "b" * 64),
        ("operator", KEY, SCOPE, None),
    ],
)
def test_receipt_requires_the_exact_principal_scope_and_delegated_owner(
    tmp_path, status, subject, key, scope, owner
):
    store = _store(tmp_path)
    if status == "accepted":
        store.accept("operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256="a" * 64)
    else:
        store.reject_before_admission(
            "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256="a" * 64
        )
    with pytest.raises(RequestReceiptNotFound):
        store.read(subject, key, scope, delegated_user_sha256=owner)
    assert store.read("operator", KEY, SCOPE, delegated_user_sha256="a" * 64)[
        "status"
    ] == ("accepted_outcome_unconfirmed" if status == "accepted" else "rejected_before_admission")


@pytest.mark.parametrize("age", [ADMISSION_WINDOW_SECONDS + 1, -61])
def test_outside_admission_window_never_dispatches(tmp_path, age):
    with pytest.raises(RequestKeyExpired):
        _store(tmp_path, now=NOW + age).accept("operator", KEY, SCOPE, PAYLOAD)


@pytest.mark.parametrize("status", ["accepted", "rejected"])
def test_expired_receipt_is_not_renewed_or_redispatched(tmp_path, status):
    store = _store(tmp_path)
    if status == "accepted":
        store.accept("operator", KEY, SCOPE, PAYLOAD)
    else:
        store.reject_before_admission("operator", KEY, SCOPE, PAYLOAD)
    expired = _store(tmp_path, now=NOW + RECEIPT_TTL_SECONDS + 1)
    with pytest.raises(RequestReceiptNotFound):
        expired.read("operator", KEY, SCOPE)
    with pytest.raises(RequestKeyExpired):
        expired.accept("operator", KEY, SCOPE, PAYLOAD)
    assert store.read("operator", KEY, SCOPE)["status"] == (
        "accepted_outcome_unconfirmed" if status == "accepted" else "rejected_before_admission"
    )


def test_corrupt_rejection_never_produces_a_non_admission_receipt(tmp_path):
    store = _store(tmp_path)
    store.reject_before_admission("operator", KEY, SCOPE, PAYLOAD)
    name = receipt_document_name("operator", KEY)
    corrupt = store.documents.read_or_raise(name)
    corrupt["thread_id"] = "thr-" + "b" * 32
    corrupt["thread_revision"] = 1
    store.documents.write(name, corrupt, expected_revision=1)
    with pytest.raises(RequestReceiptUnavailable):
        store.read("operator", KEY, SCOPE)


def test_missing_storage_and_invalid_completion_fail_closed(tmp_path):
    with pytest.raises(RequestReceiptUnavailable):
        CopilotRequestStore(None, clock=lambda: NOW).accept("operator", KEY, SCOPE, PAYLOAD)
    store = _store(tmp_path)
    store.accept("operator", KEY, SCOPE, PAYLOAD)
    with pytest.raises(RequestReceiptUnavailable):
        store.complete("operator", KEY, SCOPE, thread_id="invalid", thread_revision=1)
    assert store.read("operator", KEY, SCOPE)["status"] == "accepted_outcome_unconfirmed"


def test_corrupt_existing_marker_cannot_be_replaced(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    documents.create_only(receipt_document_name("operator", KEY), {})
    store = CopilotRequestStore(documents, clock=lambda: NOW)
    with pytest.raises(RequestAlreadyAccepted):
        store.accept("operator", KEY, SCOPE, PAYLOAD)
    assert documents.read_or_raise(receipt_document_name("operator", KEY)) == {}


@pytest.mark.parametrize(
    "accepted_at",
    [float("nan"), float("inf"), NOW - 61, NOW + ADMISSION_WINDOW_SECONDS + 1, "invalid"],
)
def test_corrupt_acceptance_time_never_produces_a_receipt(tmp_path, accepted_at):
    documents = OneLakeDocumentStore(tmp_path)
    store = CopilotRequestStore(documents, clock=lambda: NOW)
    store.accept("operator", KEY, SCOPE, PAYLOAD)
    name = receipt_document_name("operator", KEY)
    corrupt = documents.read_or_raise(name)
    corrupt["accepted_at"] = accepted_at
    documents.write(name, corrupt, expected_revision=1)
    with pytest.raises(RequestReceiptUnavailable):
        store.read("operator", KEY, SCOPE)
    with pytest.raises(RequestReceiptUnavailable):
        store.accept("operator", KEY, SCOPE, PAYLOAD)


@pytest.mark.parametrize(
    "first_owner,second_owner",
    [(None, "a" * 64), ("a" * 64, None), ("a" * 64, "b" * 64)],
)
def test_binding_transition_never_readmits_or_exposes_another_receipt(
    tmp_path, first_owner, second_owner
):
    store = _store(tmp_path)
    store.accept(
        "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=first_owner
    )
    with pytest.raises(RequestAlreadyAccepted):
        _store(tmp_path).accept(
            "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=second_owner
        )
    with pytest.raises(RequestReceiptNotFound):
        _store(tmp_path).read(
            "operator", KEY, SCOPE, delegated_user_sha256=second_owner
        )
    assert _store(tmp_path).read(
        "operator", KEY, SCOPE, delegated_user_sha256=first_owner
    )["status"] == "accepted_outcome_unconfirmed"


def test_concurrent_binding_modes_admit_only_one_request(tmp_path):
    owners = [None, "a" * 64] * 6
    barrier = Barrier(len(owners))

    def attempt(owner):
        store = _store(tmp_path)
        barrier.wait()
        try:
            store.accept("operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=owner)
            return "accepted"
        except RequestAlreadyAccepted:
            return "already accepted"

    with ThreadPoolExecutor(max_workers=len(owners)) as executor:
        results = list(executor.map(attempt, owners))
    assert results.count("accepted") == 1
    assert results.count("already accepted") == len(owners) - 1


@pytest.mark.parametrize("committed", [False, True])
def test_interrupted_bound_admission_fences_both_modes(tmp_path, committed):
    documents = OneLakeDocumentStore(tmp_path)
    owner = "a" * 64
    bound_name = receipt_document_name("operator", KEY, delegated_user_sha256=owner)

    class LostBoundWriteDocuments:
        def read_or_raise(self, name):
            return documents.read_or_raise(name)

        def create_only(self, name, payload):
            if name == bound_name:
                if committed:
                    documents.create_only(name, payload)
                raise TimeoutError("synthetic lost bound admission response")
            return documents.create_only(name, payload)

    uncertain = CopilotRequestStore(LostBoundWriteDocuments(), clock=lambda: NOW)
    with pytest.raises(RequestReceiptUnavailable):
        uncertain.accept("operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=owner)

    restarted = _store(tmp_path)
    assert restarted.read("operator", KEY, SCOPE, delegated_user_sha256=owner)[
        "status"
    ] == "accepted_outcome_unconfirmed"
    if not committed:
        with pytest.raises(RequestReceiptUnavailable):
            restarted.complete(
                "operator",
                KEY,
                SCOPE,
                thread_id="thr-" + "b" * 32,
                thread_revision=1,
                delegated_user_sha256=owner,
            )
    for presented_owner in (owner, None):
        with pytest.raises(RequestAlreadyAccepted):
            restarted.accept(
                "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=presented_owner
            )
    with pytest.raises(RequestReceiptNotFound):
        restarted.read("operator", KEY, SCOPE)


@pytest.mark.parametrize("first_owner,second_owner", [(None, "a" * 64), ("a" * 64, None)])
def test_binding_transition_preserves_rejection_fences(
    tmp_path, first_owner, second_owner
):
    store = _store(tmp_path)
    store.reject_before_admission(
        "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=first_owner
    )
    with pytest.raises(RequestAlreadyAccepted):
        _store(tmp_path).accept(
            "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=second_owner
        )
    with pytest.raises(RequestReceiptNotFound):
        _store(tmp_path).read(
            "operator", KEY, SCOPE, delegated_user_sha256=second_owner
        )


@pytest.mark.parametrize("operation", ["accept", "reject_before_admission"])
def test_invalid_bound_owner_cannot_reserve_a_legacy_request_key(tmp_path, operation):
    store = _store(tmp_path)
    with pytest.raises(ValueError):
        getattr(store, operation)(
            "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256="invalid"
        )
    store.accept("operator", KEY, SCOPE, PAYLOAD)


def test_lost_fence_response_remains_recoverable_without_redispatch(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)

    class LostFenceResponseDocuments:
        def read_or_raise(self, name):
            return documents.read_or_raise(name)

        def create_only(self, name, payload):
            documents.create_only(name, payload)
            raise TimeoutError("synthetic lost fence response")

    owner = "a" * 64
    uncertain = CopilotRequestStore(LostFenceResponseDocuments(), clock=lambda: NOW)
    with pytest.raises(RequestReceiptUnavailable):
        uncertain.accept("operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=owner)
    restarted = _store(tmp_path)
    assert restarted.read("operator", KEY, SCOPE, delegated_user_sha256=owner)[
        "status"
    ] == "accepted_outcome_unconfirmed"
    for presented_owner in (owner, None):
        with pytest.raises(RequestAlreadyAccepted):
            restarted.accept(
                "operator", KEY, SCOPE, PAYLOAD, delegated_user_sha256=presented_owner
            )
