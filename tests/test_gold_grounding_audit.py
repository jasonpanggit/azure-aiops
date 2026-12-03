from __future__ import annotations

import hashlib
import json
import sys
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

import pytest

import operations.gold_grounding_audit as audit_module
from api.delegated_identity import (
    DelegatedFabricUserIdentity,
    delegated_user_fingerprint,
)
from api.scope import Scope
from operations.autonomous_investigation import InvestigationLedgerStore
from operations.gold_grounding_audit import (
    GoldAuditUnavailable,
    persist_gold_audit,
)
from operations.investigation_thread_store import InvestigationThreadStore
from storage.onelake_documents import (
    DocumentConflictError,
    DocumentSnapshot,
    OneLakeDocumentStore,
)

_PRINCIPAL = "private-user@example.test"
_TENANT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_OBJECT_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_RESOURCE = (
    "/subscriptions/sub-a/resourceGroups/rg-a/"
    "providers/Microsoft.Compute/virtualMachines/private-vm"
)
_OBSERVED = datetime(2026, 9, 1, tzinfo=UTC)
_EVIDENCE = {
    "findings": [
        {
            "finding_id": "private-finding",
            "resource_ids": [_RESOURCE],
            "citations": [
                {
                    "gold_table": "ontology_entities",
                    "row_key": _RESOURCE,
                    "as_of": "2026-09-01T00:00:00Z",
                    "confidence": 0.9,
                }
            ],
            "scope_ok": True,
            "degraded": False,
            "degraded_reason": "",
            "summary": "private Data Agent summary",
        }
    ]
}


def _owner(documents: OneLakeDocumentStore, kind: str) -> str:
    fingerprint = delegated_user_fingerprint(
        DelegatedFabricUserIdentity(_PRINCIPAL, _TENANT_ID, _OBJECT_ID)
    )
    if kind == "thread":
        owner_id = (
            InvestigationThreadStore(documents=documents)
            .create(
                _PRINCIPAL,
                Scope.unrestricted(),
                delegated_user_sha256=fingerprint,
            )
            .thread_id
        )
    else:
        owner_id = "ctx-123456789abc"
        InvestigationLedgerStore(documents=documents).add(
            {
                "ledger_id": owner_id,
                "created_by": _PRINCIPAL,
                "delegated_user_sha256": fingerprint,
                "scope": {},
                "decisions": [],
                "approvals": [],
            }
        )
    return owner_id


def _write(documents: Any, owner_id: str, **overrides: Any):
    principal_subject = overrides.pop("principal_subject", _PRINCIPAL)
    principal_tenant_id = overrides.pop("principal_tenant_id", _TENANT_ID)
    principal_object_id = overrides.pop("principal_object_id", _OBJECT_ID)
    kwargs = {
        "documents": documents,
        "owner_id": owner_id,
        "delegated_user": DelegatedFabricUserIdentity(
            principal_subject=principal_subject,
            tenant_id=principal_tenant_id,
            object_id=principal_object_id,
        ),
        "effective_scope": Scope.unrestricted(),
        "generation_id": "generation-1",
        "item_version": "published-version-1",
        "source_observed_at": _OBSERVED,
        "evidence": deepcopy(_EVIDENCE),
        "max_owner_document_bytes": 1_000_000,
        "max_audit_document_bytes": 64_000,
    }
    kwargs.update(overrides)
    return persist_gold_audit(**kwargs)


@pytest.mark.parametrize("kind", ["thread", "ledger"])
def test_gold_audit_is_read_back_without_mutating_owner_or_persisting_raw_data(
    tmp_path, kind
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, kind)
    owner_name = f"{'threads' if kind == 'thread' else 'ledgers'}/delegated/{owner_id}.json"
    before = documents.read_snapshot(owner_name)

    receipt = _write(documents, owner_id)

    after = documents.read_snapshot(owner_name)
    audit = documents.read_snapshot(f"gold-audit/{owner_id}/{receipt.record_id}.json")
    assert before == after
    assert audit.exists
    assert audit.payload["evidence_sha256"] == receipt.evidence_sha256
    assert audit.payload["scope_sha256"] == receipt.scope_sha256
    assert audit.payload["finding_count"] == 1
    assert audit.payload["source"] == "fabric-data-agent-gold"
    assert audit.payload["stage"] == "pre_display"
    assert len(audit.payload["principal_sha256"]) == 64
    serialized = json.dumps(audit.payload)
    for private in (
        _PRINCIPAL,
        _TENANT_ID,
        _OBJECT_ID,
        _RESOURCE,
        "private-finding",
        "private Data Agent summary",
    ):
        assert private not in serialized
    assert "generation-1" not in serialized
    assert "published-version-1" not in serialized
    assert len(audit.payload["citation_sha256"]) == 1


def test_gold_audit_keeps_principal_attribution_after_thread_expiry(tmp_path) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "thread")
    receipt = _write(documents, owner_id)
    documents.delete(f"threads/delegated/{owner_id}.json")

    audit = documents.read_snapshot(f"gold-audit/{owner_id}/{receipt.record_id}.json")
    assert len(audit.payload["principal_sha256"]) == 64
    assert audit.payload["scope_sha256"] == receipt.scope_sha256


def test_gold_audit_pseudonym_is_bound_to_tenant_and_object_id() -> None:
    original = DelegatedFabricUserIdentity(_PRINCIPAL, _TENANT_ID, _OBJECT_ID)
    other_tenant = DelegatedFabricUserIdentity(
        _PRINCIPAL, "cccccccc-cccc-4ccc-8ccc-cccccccccccc", _OBJECT_ID
    )
    other_user = DelegatedFabricUserIdentity(
        _PRINCIPAL, _TENANT_ID, "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    )
    fingerprint = delegated_user_fingerprint(original)
    assert delegated_user_fingerprint(original) == fingerprint
    assert delegated_user_fingerprint(other_tenant) != fingerprint
    assert delegated_user_fingerprint(other_user) != fingerprint


@pytest.mark.parametrize("kind", ["thread", "ledger"])
def test_gold_audit_rejects_an_owner_without_a_stable_user_binding(
    tmp_path, kind
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, kind)
    owner_name = f"{'threads' if kind == 'thread' else 'ledgers'}/delegated/{owner_id}.json"
    snapshot = documents.read_snapshot(owner_name)
    payload = deepcopy(snapshot.payload)
    del payload["delegated_user_sha256"]
    documents.replace_if_match(owner_name, payload, expected_etag=snapshot.etag)

    with pytest.raises(GoldAuditUnavailable):
        _write(documents, owner_id)
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize("kind", ["thread", "ledger"])
def test_gold_audit_rejects_a_reassigned_subject_with_a_different_user_id(
    tmp_path, kind
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, kind)

    with pytest.raises(GoldAuditUnavailable):
        _write(
            documents,
            owner_id,
            principal_object_id="dddddddd-dddd-4ddd-8ddd-dddddddddddd",
        )
    assert documents.list_names("gold-audit", limit=10)[0] == []


def test_gold_audit_receipt_snapshots_evidence_before_a_later_mutation(
    tmp_path,
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    evidence = deepcopy(_EVIDENCE)
    receipt = _write(documents, owner_id, evidence=evidence)
    evidence["findings"][0]["summary"] = "changed after audit"

    snapshot = receipt.evidence_snapshot()
    assert snapshot == _EVIDENCE
    snapshot["findings"][0]["summary"] = "changed copy"
    assert receipt.evidence_snapshot() == _EVIDENCE
    assert "private Data Agent summary" not in repr(receipt)
    audit_name = f"gold-audit/{owner_id}/{receipt.record_id}.json"
    with pytest.raises(DocumentConflictError):
        documents.create_only(audit_name, {"overwritten": True})


def test_gold_audit_verifies_persisted_record_when_writer_mutates_its_copy(
    tmp_path,
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")

    class _MutatesAfterPersist:
        def create_only(self, name, payload):
            created = documents.create_only(name, payload)
            payload["evidence_sha256"] = "0" * 64
            payload["citation_sha256"][0] = "1" * 64
            return created

        def read_snapshot(self, name, *, max_bytes):
            return documents.read_snapshot(name, max_bytes=max_bytes)

    receipt = _write(_MutatesAfterPersist(), owner_id)
    persisted = documents.read_snapshot(
        f"gold-audit/{owner_id}/{receipt.record_id}.json"
    )
    assert persisted.payload["evidence_sha256"] == receipt.evidence_sha256
    assert persisted.payload["citation_sha256"][0] != "1" * 64


class _FaultyDocuments:
    def __init__(self, documents: OneLakeDocumentStore, fault: str) -> None:
        self.documents = documents
        self.fault = fault

    def create_only(self, name: str, payload: dict[str, Any]) -> DocumentSnapshot:
        if self.fault == "conflict":
            raise DocumentConflictError("private storage details")
        if self.fault == "write_error":
            raise RuntimeError("private storage details")
        if self.fault == "lost_ack":
            self.documents.create_only(name, payload)
            raise RuntimeError("private storage details")
        if self.fault == "ignored_write":
            return DocumentSnapshot(payload=deepcopy(payload), etag='"not-written"')
        if self.fault == "empty_create_etag":
            self.documents.create_only(name, payload)
            return DocumentSnapshot(payload=deepcopy(payload), etag="")
        if self.fault == "wildcard_audit_etag":
            self.documents.create_only(name, payload)
            return DocumentSnapshot(payload=deepcopy(payload), etag="*")
        if self.fault == "mutated_write_argument":
            payload["evidence_sha256"] = "0" * 64
            payload["citation_sha256"][0] = "1" * 64
            return self.documents.create_only(name, payload)
        if self.fault in {"float_finding_count", "bool_finding_count"}:
            altered = deepcopy(payload)
            altered["finding_count"] = (
                float(payload["finding_count"])
                if self.fault == "float_finding_count"
                else True
            )
            return self.documents.create_only(name, altered)
        result = self.documents.create_only(name, payload)
        if self.fault == "owner_changed":
            owner_id = payload["owner_id"]
            owner_name = f"ledgers/delegated/{owner_id}.json"
            owner = self.documents.read_snapshot(owner_name)
            self.documents.replace_if_match(
                owner_name,
                {**owner.payload, "concurrent_update": "preserve"},
                expected_etag=owner.etag,
            )
        return result

    def read_snapshot(self, name: str, *, max_bytes: int) -> DocumentSnapshot:
        if name.startswith("gold-audit/") and self.fault == "read_error":
            raise RuntimeError("private storage details")
        snapshot = self.documents.read_snapshot(name, max_bytes=max_bytes)
        if name.startswith("gold-audit/") and self.fault == "corrupt_readback":
            return DocumentSnapshot(
                payload={**snapshot.payload, "evidence_sha256": "wrong"},
                etag=snapshot.etag,
            )
        if name.startswith("gold-audit/") and self.fault == "changed_etag":
            return DocumentSnapshot(payload=snapshot.payload, etag='"changed"')
        if name.startswith("gold-audit/") and self.fault == "empty_read_etag":
            return DocumentSnapshot(payload=snapshot.payload, etag="")
        if name.startswith("gold-audit/") and self.fault == "wildcard_audit_etag":
            return DocumentSnapshot(payload=snapshot.payload, etag="*")
        if name.startswith("ledgers/") and self.fault == "empty_owner_etag":
            return DocumentSnapshot(payload=snapshot.payload, etag="")
        if name.startswith("ledgers/") and self.fault == "wildcard_owner_etag":
            return DocumentSnapshot(payload=snapshot.payload, etag="*")
        return snapshot


@pytest.mark.parametrize(
    "fault",
    [
        "conflict",
        "write_error",
        "lost_ack",
        "ignored_write",
        "read_error",
        "corrupt_readback",
        "changed_etag",
        "empty_create_etag",
        "empty_read_etag",
        "empty_owner_etag",
        "wildcard_audit_etag",
        "wildcard_owner_etag",
        "owner_changed",
        "mutated_write_argument",
        "float_finding_count",
        "bool_finding_count",
    ],
)
def test_gold_audit_failure_never_changes_previous_ledger(
    tmp_path, caplog, fault
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    owner_name = f"ledgers/delegated/{owner_id}.json"
    original = documents.read_snapshot(owner_name)

    with pytest.raises(GoldAuditUnavailable, match="Gold evidence audit unavailable"):
        _write(_FaultyDocuments(documents, fault), owner_id)

    after = documents.read_snapshot(owner_name)
    if fault == "owner_changed":
        assert after.payload == {**original.payload, "concurrent_update": "preserve"}
    else:
        assert after == original
    assert "private storage details" not in caplog.text
    assert _PRINCIPAL not in caplog.text


def test_gold_audit_requires_real_storage_and_cannot_use_cached_ledger(
    tmp_path,
) -> None:
    ledger = {
        "ledger_id": "ctx-123456789abc",
        "created_by": _PRINCIPAL,
        "scope": {},
        "decisions": [],
        "approvals": [],
    }
    store = InvestigationLedgerStore()
    store.add(ledger)
    documents = OneLakeDocumentStore(tmp_path)

    with pytest.raises(GoldAuditUnavailable):
        _write(None, ledger["ledger_id"])
    with pytest.raises(GoldAuditUnavailable):
        _write(documents, ledger["ledger_id"])
    assert store.get(ledger["ledger_id"], _PRINCIPAL) == ledger
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize("kind", ["thread", "ledger"])
def test_gold_audit_owner_document_limit_is_exact(tmp_path, kind) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, kind)
    owner_path = (
        tmp_path
        / ("threads" if kind == "thread" else "ledgers")
        / "delegated"
        / f"{owner_id}.json"
    )
    limit = owner_path.stat().st_size

    receipt = _write(documents, owner_id, max_owner_document_bytes=limit)
    with pytest.raises(GoldAuditUnavailable, match="Gold evidence audit unavailable"):
        _write(documents, owner_id, max_owner_document_bytes=limit - 1)
    assert documents.list_names("gold-audit", limit=10)[0] == [
        f"gold-audit/{owner_id}/{receipt.record_id}.json"
    ]


def test_gold_audit_readback_document_limit_is_exact(tmp_path, monkeypatch) -> None:
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 10, 0, 0, 0, 123456, tzinfo=tz)

    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    observed = _FixedDatetime(2026, 9, 1, tzinfo=UTC)
    monkeypatch.setattr(audit_module, "datetime", _FixedDatetime)
    first = _write(documents, owner_id, source_observed_at=observed)
    audit_path = tmp_path / "gold-audit" / owner_id / f"{first.record_id}.json"
    limit = audit_path.stat().st_size

    assert _write(
        documents, owner_id, source_observed_at=observed,
        max_audit_document_bytes=limit,
    )
    with pytest.raises(GoldAuditUnavailable, match="Gold evidence audit unavailable"):
        _write(
            documents, owner_id, source_observed_at=observed,
            max_audit_document_bytes=limit - 1,
        )


@pytest.mark.parametrize(
    "field", ["max_owner_document_bytes", "max_audit_document_bytes"]
)
@pytest.mark.parametrize("limit", [0, -1, True, 1.5, sys.maxsize])
def test_gold_audit_rejects_invalid_document_limits(tmp_path, field, limit) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    with pytest.raises(ValueError, match="document limits"):
        _write(documents, owner_id, **{field: limit})
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize("variadic", [False, True])
def test_gold_audit_never_uses_an_unbounded_document_reader(
    tmp_path, variadic
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")

    class _LegacyDocuments:
        def create_only(self, name, payload):
            pytest.fail("audit write attempted")

        def read_snapshot(self, name):
            pytest.fail("unbounded read attempted")

    class _VariadicDocuments(_LegacyDocuments):
        def read_snapshot(self, name, **kwargs):
            pytest.fail("unqualified read attempted")

    store = _VariadicDocuments() if variadic else _LegacyDocuments()
    with pytest.raises(GoldAuditUnavailable, match="Gold evidence audit unavailable"):
        _write(store, owner_id)
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize("kind", ["thread", "ledger"])
def test_gold_audit_rejects_another_principal_before_writing(tmp_path, kind) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, kind)

    with pytest.raises(GoldAuditUnavailable):
        _write(documents, owner_id, principal_subject="other@example.test")
    assert documents.list_names("gold-audit", limit=10)[0] == []


def test_gold_audit_rejects_noncanonical_owner_scope_before_writing(tmp_path) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    owner_name = f"ledgers/delegated/{owner_id}.json"
    owner = documents.read_snapshot(owner_name)
    documents.replace_if_match(
        owner_name,
        {**owner.payload, "scope": {"subscription": []}},
        expected_etag=owner.etag,
    )

    with pytest.raises(GoldAuditUnavailable):
        _write(documents, owner_id)
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("owner_id", "../outside"),
        ("principal_tenant_id", "not-a-tenant"),
        ("principal_object_id", "00000000-0000-0000-0000-000000000000"),
        ("effective_scope", Scope({"subscription": ["sub-a"]})),
        ("generation_id", ""),
        ("item_version", "untrusted version with spaces"),
        ("source_observed_at", datetime.fromisoformat("2026-09-01")),
        ("evidence", {"findings": []}),
    ],
)
def test_gold_audit_rejects_invalid_inputs_before_writing(
    tmp_path, field: str, value: Any
) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    kwargs = {field: value}
    if field == "owner_id":
        owner_id = kwargs.pop(field)

    with pytest.raises(ValueError):
        _write(documents, owner_id, **kwargs)
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize("flag", ["degraded", "scope_ok"])
def test_gold_audit_rejects_unadmitted_findings(tmp_path, flag: str) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    evidence = deepcopy(_EVIDENCE)
    evidence["findings"][0][flag] = flag == "degraded"

    with pytest.raises(ValueError):
        _write(documents, owner_id, evidence=evidence)
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize("target", ["finding", "citation"])
def test_gold_audit_rejects_unexpected_evidence_fields(tmp_path, target: str) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    evidence = deepcopy(_EVIDENCE)
    row = evidence["findings"][0]
    target_row = row if target == "finding" else row["citations"][0]
    target_row["unexpected"] = "unverified"

    with pytest.raises(ValueError):
        _write(documents, owner_id, evidence=evidence)
    assert documents.list_names("gold-audit", limit=10)[0] == []


@pytest.mark.parametrize("character", ["a", "é", "😀", '"', "\x00"])
def test_gold_audit_evidence_byte_limit_is_exact(tmp_path, character: str) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    evidence = deepcopy(_EVIDENCE)
    evidence["findings"][0]["finding_id"] = ""
    remaining = audit_module.MAX_SNAPSHOT_BYTES - len(audit_module._canonical(evidence))
    character_bytes = (
        len(json.dumps(character, ensure_ascii=False).encode("utf-8")) - 2
    )
    evidence["findings"][0]["finding_id"] = (
        character * (remaining // character_bytes)
        + "x" * (remaining % character_bytes)
    )
    expected = audit_module._canonical(evidence)
    assert len(expected) == audit_module.MAX_SNAPSHOT_BYTES

    receipt = _write(documents, owner_id, evidence=evidence)
    assert receipt.evidence_sha256 == hashlib.sha256(expected).hexdigest()
    assert receipt.evidence_snapshot() == evidence

    evidence["findings"][0]["finding_id"] += "x"
    with pytest.raises(ValueError, match="bounded, valid findings"):
        _write(documents, owner_id, evidence=evidence)
    assert documents.list_names("gold-audit", limit=10)[0] == [
        f"gold-audit/{owner_id}/{receipt.record_id}.json"
    ]


@pytest.mark.parametrize("over_limit", [False, True])
def test_gold_audit_citation_limit_is_exact(tmp_path, over_limit: bool) -> None:
    documents = OneLakeDocumentStore(tmp_path)
    owner_id = _owner(documents, "ledger")
    evidence = deepcopy(_EVIDENCE)
    citation = evidence["findings"][0]["citations"][0]
    evidence["findings"][0]["citations"] = [citation] * (
        audit_module.MAX_RETAINED_CITATIONS + int(over_limit)
    )

    if over_limit:
        with pytest.raises(ValueError, match="citation count"):
            _write(documents, owner_id, evidence=evidence)
        assert documents.list_names("gold-audit", limit=10)[0] == []
    else:
        receipt = _write(documents, owner_id, evidence=evidence)
        stored = documents.read_snapshot(
            f"gold-audit/{owner_id}/{receipt.record_id}.json"
        )
        assert len(stored.payload["citation_sha256"]) == audit_module.MAX_RETAINED_CITATIONS


@pytest.mark.parametrize(
    "case",
    [
        "long-string",
        "unicode",
        "escaping",
        "aggregate",
        "many-elements",
        "large-int",
        "cycle",
        "depth",
    ],
)
def test_gold_audit_rejects_oversized_or_invalid_input_before_encoding(
    monkeypatch, case: str
) -> None:
    evidence = deepcopy(_EVIDENCE)
    finding = evidence["findings"][0]
    limit = audit_module.MAX_SNAPSHOT_BYTES
    if case == "long-string":
        finding["finding_id"] = "x" * (limit + 1)
    elif case == "unicode":
        finding["finding_id"] = "😀" * (limit // 4 + 1)
    elif case == "escaping":
        finding["finding_id"] = "\x00" * (limit // 6 + 1)
    elif case == "aggregate":
        finding["resource_ids"] = [_RESOURCE] * (limit // len(_RESOURCE) + 1)
    elif case == "many-elements":
        finding["resource_ids"] = [""] * (limit + 1)
    elif case == "large-int":
        finding["citations"][0]["confidence"] = 1 << (4 * (limit + 1))
    elif case == "cycle":
        cycle: list[Any] = []
        cycle.append(cycle)
        finding["resource_ids"] = cycle
    else:
        nested: Any = "invalid"
        for _ in range(12):
            nested = [nested]
        finding["finding_id"] = nested

    def fail_encoding(*_args, **_kwargs):
        pytest.fail("unbounded evidence reached the JSON encoder")

    monkeypatch.setattr(json.JSONEncoder, "iterencode", fail_encoding)
    with pytest.raises(ValueError, match="bounded, valid findings"):
        audit_module._evidence_fingerprints(evidence)


def test_gold_audit_preflights_escaped_strings_in_bounded_chunks(monkeypatch) -> None:
    evidence = deepcopy(_EVIDENCE)
    evidence["findings"][0]["finding_id"] = "\x00" * (
        audit_module.MAX_SNAPSHOT_BYTES // 6 + 1
    )
    original_encoder = json.encoder.encode_basestring

    def bounded_encoder(value: str) -> str:
        assert len(value) <= audit_module._EVIDENCE_PREFLIGHT_CHARS
        return original_encoder(value)

    def fail_encoding(*_args, **_kwargs):
        pytest.fail("oversized escaped evidence reached the JSON encoder")

    monkeypatch.setattr(json.encoder, "encode_basestring", bounded_encoder)
    monkeypatch.setattr(json.JSONEncoder, "iterencode", fail_encoding)
    with pytest.raises(ValueError, match="bounded, valid findings"):
        audit_module._evidence_fingerprints(evidence)


def test_gold_audit_preserves_canonical_json_for_valid_tuple_and_unicode_values() -> None:
    evidence = deepcopy(_EVIDENCE)
    finding = evidence["findings"][0]
    finding["finding_id"] = 'Ω \\" /\n \x00 😀'
    finding["resource_ids"] = tuple(finding["resource_ids"])
    finding["citations"] = tuple(finding["citations"])
    expected = audit_module._canonical(evidence)

    digest, citations, count, actual = audit_module._evidence_fingerprints(evidence)

    assert actual == expected
    assert digest == hashlib.sha256(expected).hexdigest()
    assert len(citations) == 1
    assert count == 1


@pytest.mark.parametrize("confidence", [0, 0.0, -0.0, 1.0, 0.1, 1e-100, 5e-324])
def test_gold_audit_preserves_canonical_numbers_and_shared_citations(
    confidence: float,
) -> None:
    evidence = deepcopy(_EVIDENCE)
    citation = evidence["findings"][0]["citations"][0]
    citation["confidence"] = confidence
    evidence["findings"][0]["citations"].append(citation)
    expected = audit_module._canonical(evidence)

    digest, citations, count, actual = audit_module._evidence_fingerprints(evidence)

    assert actual == expected
    assert digest == hashlib.sha256(expected).hexdigest()
    assert len(citations) == 2
    assert citations[0] == citations[1]
    assert count == 1


@pytest.mark.parametrize("number", [0, 9, 10, 99, -1, -10, 10**100 - 1, 10**100])
def test_gold_audit_integer_preflight_does_not_reject_exactly_sized_json(
    monkeypatch, number: int
) -> None:
    value = {"number": number}
    expected = audit_module._canonical(value)
    monkeypatch.setattr(audit_module, "MAX_SNAPSHOT_BYTES", len(expected))
    assert audit_module._bounded_evidence_json(value) == expected

    monkeypatch.setattr(audit_module, "MAX_SNAPSHOT_BYTES", len(expected) - 1)
    with pytest.raises(ValueError):
        audit_module._bounded_evidence_json(value)


def test_gold_audit_snapshots_values_before_the_original_is_mutated(monkeypatch) -> None:
    evidence = deepcopy(_EVIDENCE)
    original_encoder = json.encoder.encode_basestring
    mutation_observed = False

    def mutate_during_preflight(value: str) -> str:
        nonlocal mutation_observed
        if value == "private-finding" and not mutation_observed:
            mutation_observed = True
            evidence["findings"][0]["finding_id"] = "x" * (
                audit_module.MAX_SNAPSHOT_BYTES + 1
            )
        return original_encoder(value)

    monkeypatch.setattr(json.encoder, "encode_basestring", mutate_during_preflight)
    digest, _, _, encoded = audit_module._evidence_fingerprints(evidence)

    assert mutation_observed
    assert json.loads(encoded) == _EVIDENCE
    assert digest == hashlib.sha256(encoded).hexdigest()


def test_gold_audit_rejects_concurrent_dictionary_size_changes(monkeypatch) -> None:
    evidence = deepcopy(_EVIDENCE)
    original_encoder = json.encoder.encode_basestring
    mutation_observed = False

    def mutate_during_preflight(value: str) -> str:
        nonlocal mutation_observed
        if value == "private-finding" and not mutation_observed:
            mutation_observed = True
            evidence["findings"][0]["unexpected"] = "added concurrently"
        return original_encoder(value)

    monkeypatch.setattr(json.encoder, "encode_basestring", mutate_during_preflight)
    with pytest.raises(ValueError, match="bounded, valid findings"):
        audit_module._evidence_fingerprints(evidence)
    assert mutation_observed


@pytest.mark.parametrize("value", [float("inf"), float("nan"), "\ud800", b"invalid"])
def test_gold_audit_rejects_non_json_or_invalid_utf8_values(value: Any) -> None:
    evidence = deepcopy(_EVIDENCE)
    evidence["findings"][0]["finding_id"] = value
    with pytest.raises(ValueError, match="bounded, valid findings"):
        audit_module._evidence_fingerprints(evidence)
