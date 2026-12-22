"""Strict, redacted audit persistence for optional Gold evidence."""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import logging
import re
import sys
import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from api.delegated_identity import (
    DelegatedFabricUserIdentity,
    delegated_user_fingerprint,
    delegated_user_fingerprints_match,
)
from api.scope import Scope
from fabric_pipelines.gold_grounding_contract import (
    GoldGroundedCitation,
    GoldGroundedFinding,
)
from operations.orchestration_contract import MAX_RETAINED_CITATIONS
from operations.owner_document_paths import ledger_document_name, thread_document_name
from operations.page_context import MAX_SNAPSHOT_BYTES
from storage.onelake_documents import DocumentSnapshot

_LOGGER = logging.getLogger(__name__)
_OWNER_ID = re.compile(r"(?:thr-[0-9a-f]{32}|(?:ctx|mai)-[0-9a-f]{12})")
_SOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
_EVIDENCE_PREFLIGHT_CHARS = 4096
_MAX_EVIDENCE_DEPTH = 8


class GoldAuditUnavailable(RuntimeError):
    """A Gold audit could not be durably verified."""


class GoldAuditDocuments(Protocol):
    """Strict document operations required for Gold audit persistence."""

    def create_only(self, name: str, payload: dict[str, Any]) -> DocumentSnapshot: ...

    def read_snapshot(
        self, name: str, *, max_bytes: int
    ) -> DocumentSnapshot: ...


@dataclass(frozen=True)
class PersistedGoldAudit:
    """A read-back audit and its immutable, request-local evidence snapshot.

    The receipt proves persistence only; it is not an evidence-admission or
    authorization decision.
    """

    record_id: str
    evidence_sha256: str
    scope_sha256: str
    _evidence_json: bytes = field(repr=False, compare=False)

    def evidence_snapshot(self) -> dict[str, Any]:
        """Return a fresh copy of the exact evidence bound to the audit."""
        return json.loads(self._evidence_json)


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _bounded_evidence_json(evidence: dict[str, Any]) -> bytes:
    remaining = MAX_SNAPSHOT_BYTES
    active: set[int] = set()

    def snapshot(value: Any, depth: int) -> Any:
        nonlocal remaining
        # Charge a lower bound for each JSON node and the exact encoded strings.
        remaining -= 1
        if remaining < 0:
            raise ValueError("Gold evidence exceeds the audit size limit")
        kind = type(value)
        if kind is str:
            if len(value) + 1 > remaining:
                raise ValueError("Gold evidence exceeds the audit size limit")
            remaining -= 1
            for start in range(0, len(value), _EVIDENCE_PREFLIGHT_CHARS):
                part = value[start : start + _EVIDENCE_PREFLIGHT_CHARS]
                remaining -= len(json.encoder.encode_basestring(part).encode("utf-8")) - 2
                if remaining < 0:
                    raise ValueError("Gold evidence exceeds the audit size limit")
            return value
        if kind is int:
            max_digits = remaining + 1
            # 3.322 is a conservative upper bound for log2(10).
            if value.bit_length() > (max_digits * 3322 + 999) // 1000:
                raise ValueError("Gold evidence exceeds the audit size limit")
            return value
        if kind in (float, bool) or value is None:
            return value
        if kind not in (dict, list, tuple):
            raise TypeError("Gold evidence must contain JSON values")
        if depth >= _MAX_EVIDENCE_DEPTH or len(value) > remaining:
            raise ValueError("Gold evidence exceeds the audit structure limit")
        identity = id(value)
        if identity in active:
            raise ValueError("Gold evidence contains a cycle")
        active.add(identity)
        try:
            if kind is dict:
                copied = {}
                for key, item in value.items():
                    if type(key) is not str:
                        raise TypeError("Gold evidence must contain string keys")
                    copied[snapshot(key, depth + 1)] = snapshot(item, depth + 1)
                return copied
            return [snapshot(item, depth + 1) for item in value]
        finally:
            active.remove(identity)

    # Snapshot before encoding so concurrent mutation cannot bypass preflight.
    bounded = snapshot(evidence, 0)
    encoder = json.JSONEncoder(
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    encoded = bytearray()
    for part in encoder.iterencode(bounded):
        available = MAX_SNAPSHOT_BYTES - len(encoded)
        if len(part) > available:
            raise ValueError("Gold evidence exceeds the audit size limit")
        chunk = part.encode("utf-8")
        if len(chunk) > available:
            raise ValueError("Gold evidence exceeds the audit size limit")
        encoded.extend(chunk)
    return bytes(encoded)


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _owner_document_name(owner_id: str, *, delegated_user_sha256: str) -> str:
    if not isinstance(owner_id, str) or not _OWNER_ID.fullmatch(owner_id):
        raise ValueError("A server-generated investigation or thread ID is required")
    if owner_id.startswith("thr-"):
        return thread_document_name(
            owner_id, delegated_user_sha256=delegated_user_sha256
        )
    return ledger_document_name(owner_id, delegated_user_sha256=delegated_user_sha256)


def _source_fingerprint(value: str) -> str:
    if not isinstance(value, str) or not _SOURCE_ID.fullmatch(value):
        raise ValueError("A bounded server-derived source identifier is required")
    return _digest(value.encode("utf-8"))


def _evidence_fingerprints(
    evidence: dict[str, Any],
) -> tuple[str, list[str], int, bytes]:
    if not isinstance(evidence, dict) or len(evidence) != 1 or "findings" not in evidence:
        raise ValueError("Gold audit requires a structured finding batch")
    findings = evidence.get("findings")
    if not isinstance(findings, list) or not findings:
        raise ValueError("Gold audit requires a nonempty finding batch")
    try:
        encoded = _bounded_evidence_json(evidence)
        snapshot = json.loads(encoded)
        if (
            not isinstance(snapshot, dict)
            or set(snapshot) != {"findings"}
            or not isinstance(snapshot["findings"], list)
            or not snapshot["findings"]
        ):
            raise ValueError("Gold evidence contains an invalid finding batch")
        if any(
            not isinstance(row, dict)
            or set(row) != set(GoldGroundedFinding.model_fields)
            or not isinstance(row["citations"], list)
            or any(
                not isinstance(citation, dict)
                or set(citation) != set(GoldGroundedCitation.model_fields)
                for citation in row["citations"]
            )
            for row in snapshot["findings"]
        ):
            raise ValueError("Gold evidence contains unsupported fields")
        parsed = [
            GoldGroundedFinding.model_validate(row) for row in snapshot["findings"]
        ]
    except (TypeError, ValueError, RuntimeError):
        raise ValueError("Gold audit requires bounded, valid findings") from None
    if any(not finding.scope_ok or finding.degraded for finding in parsed):
        raise ValueError("Gold audit requires non-degraded, scope-checked findings")
    citations = [
        _digest(_canonical(citation.model_dump(mode="json")))
        for finding in parsed
        for citation in finding.citations
    ]
    if not citations or len(citations) > MAX_RETAINED_CITATIONS:
        raise ValueError("Gold audit citation count is out of bounds")
    return _digest(encoded), sorted(citations), len(parsed), encoded


def _valid_snapshot(snapshot: Any) -> bool:
    return (
        isinstance(snapshot, DocumentSnapshot)
        and isinstance(snapshot.etag, str)
        and bool(snapshot.etag.strip())
        and snapshot.etag.strip() != "*"
    )


def _same_audit_value(actual: Any, expected: Any) -> bool:
    if type(actual) is not type(expected):
        return False
    if type(expected) is dict:
        return (
            len(actual) == len(expected)
            and all(type(key) is str for key in actual)
            and all(
                key in actual and _same_audit_value(actual[key], value)
                for key, value in expected.items()
            )
        )
    if type(expected) is list:
        return len(actual) == len(expected) and all(
            _same_audit_value(item, expected_item)
            for item, expected_item in zip(actual, expected, strict=True)
        )
    return type(expected) in (str, int, bool, type(None)) and actual == expected


def _owner_matches(
    snapshot: DocumentSnapshot,
    *,
    owner_id: str,
    principal_subject: str,
    principal_sha256: str,
    scope: Scope,
    scope_sha256: str,
) -> bool:
    if not _valid_snapshot(snapshot):
        return False
    payload = snapshot.payload
    if not isinstance(payload, dict):
        return False
    is_thread = owner_id.startswith("thr-")
    id_key = "thread_id" if is_thread else "ledger_id"
    subject_key = "principal_subject" if is_thread else "created_by"
    subject = payload.get(subject_key)
    owner_fingerprint = payload.get("delegated_user_sha256")
    binding_version = (
        payload.get("schema_version") == "2"
        if is_thread
        else type(payload.get("delegated_identity_version")) is int
        and payload.get("delegated_identity_version") == 1
    )
    if (
        payload.get(id_key) != owner_id
        or not binding_version
        or not isinstance(subject, str)
        or not hmac.compare_digest(subject.encode(), principal_subject.encode())
        or not delegated_user_fingerprints_match(owner_fingerprint, principal_sha256)
        or not isinstance(payload.get("scope"), dict)
    ):
        return False
    try:
        recorded_scope = Scope.from_mapping(payload["scope"])
    except (TypeError, ValueError):
        return False
    if recorded_scope != scope or payload["scope"] != recorded_scope.to_dict():
        return False
    return not is_thread or payload.get("scope_fingerprint") == scope_sha256


def persist_gold_audit(
    *,
    documents: GoldAuditDocuments | None,
    owner_id: str,
    delegated_user: DelegatedFabricUserIdentity,
    effective_scope: Scope,
    generation_id: str,
    item_version: str,
    source_observed_at: datetime,
    evidence: dict[str, Any],
    max_owner_document_bytes: int,
    max_audit_document_bytes: int,
) -> PersistedGoldAudit:
    """Persist and read back a redacted audit candidate before Gold display.

    The owner must already be a durable, principal- and scope-matched ledger or
    thread whose ``delegated_user_sha256`` was bound at creation to that user.
    Generation, item version, freshness, and evidence must be verified
    independently by the caller; this function verifies persistence, not source
    authority. The caller must take the identity from the same validated
    delegation used for the query, never from client-provided metadata. Its
    pseudonymous fingerprint remains after thread expiry. Principal names,
    findings, citations, and credentials are not written to the audit. Callers
    must use the receipt's evidence snapshot, not the mutable input.
    Document limits must come from trusted server configuration and bound raw
    reads, not decoded memory or elapsed time.
    """
    if (
        type(max_owner_document_bytes) is not int
        or not 0 < max_owner_document_bytes < sys.maxsize
        or type(max_audit_document_bytes) is not int
        or not 0 < max_audit_document_bytes < sys.maxsize
    ):
        raise ValueError("Gold audit document limits must be positive integers")
    principal_sha256 = delegated_user_fingerprint(delegated_user)
    owner_name = _owner_document_name(owner_id, delegated_user_sha256=principal_sha256)
    principal_subject = delegated_user.principal_subject
    if not isinstance(principal_subject, str) or not principal_subject.strip():
        raise ValueError("A principal subject is required")
    if type(effective_scope) is not Scope or not effective_scope.is_unrestricted():
        raise ValueError("Gold audit requires an unrestricted effective scope")
    if (
        not isinstance(source_observed_at, datetime)
        or source_observed_at.tzinfo is None
        or source_observed_at.utcoffset() is None
    ):
        raise ValueError("An aware source observation time is required")
    generation_sha256 = _source_fingerprint(generation_id)
    item_version_sha256 = _source_fingerprint(item_version)
    evidence_sha256, citations, finding_count, evidence_json = _evidence_fingerprints(
        evidence
    )
    scope_sha256 = _digest(_canonical(effective_scope.to_dict()))
    if documents is None:
        raise GoldAuditUnavailable("Gold evidence audit unavailable")

    try:
        read_snapshot = documents.read_snapshot
        try:
            signature = inspect.signature(read_snapshot)
            parameter = signature.parameters.get("max_bytes")
            if parameter is None or parameter.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise TypeError("bounded document option is not explicit")
            signature.bind(owner_name, max_bytes=max_owner_document_bytes)
        except (TypeError, ValueError):
            raise GoldAuditUnavailable("Gold evidence audit unavailable") from None
        owner = read_snapshot(owner_name, max_bytes=max_owner_document_bytes)
        if not _owner_matches(
            owner,
            owner_id=owner_id,
            principal_subject=principal_subject,
            principal_sha256=principal_sha256,
            scope=effective_scope,
            scope_sha256=scope_sha256,
        ):
            raise GoldAuditUnavailable("Gold evidence audit unavailable")
        record_id = uuid.uuid4().hex
        name = f"gold-audit/{owner_id}/{record_id}.json"
        record = {
            "schema": "fabric-data-agent-gold-audit/v1",
            "record_id": record_id,
            "owner_id": owner_id,
            "owner_etag_sha256": _digest(owner.etag.encode()),
            "principal_sha256": principal_sha256,
            "scope_sha256": scope_sha256,
            "source": "fabric-data-agent-gold",
            "query_surface": "fabric-data-agent-mcp",
            "generation_sha256": generation_sha256,
            "item_version_sha256": item_version_sha256,
            "source_observed_at": source_observed_at.astimezone(UTC).isoformat(),
            "evidence_sha256": evidence_sha256,
            "citation_sha256": citations,
            "finding_count": finding_count,
            "recorded_at": datetime.now(UTC).isoformat(),
            "stage": "pre_display",
        }
        created = documents.create_only(name, deepcopy(record))
        readback = read_snapshot(name, max_bytes=max_audit_document_bytes)
        owner_after = read_snapshot(owner_name, max_bytes=max_owner_document_bytes)
        if (
            not _valid_snapshot(created)
            or not _valid_snapshot(readback)
            or readback.etag != created.etag
            or not _same_audit_value(readback.payload, record)
            or not _owner_matches(
                owner_after,
                owner_id=owner_id,
                principal_subject=principal_subject,
                principal_sha256=principal_sha256,
                scope=effective_scope,
                scope_sha256=scope_sha256,
            )
            or owner_after.etag != owner.etag
        ):
            raise GoldAuditUnavailable("Gold evidence audit unavailable")
    except GoldAuditUnavailable:
        _LOGGER.warning("gold_evidence_audit_unavailable")
        raise
    except Exception:  # noqa: BLE001
        _LOGGER.warning("gold_evidence_audit_unavailable")
        raise GoldAuditUnavailable("Gold evidence audit unavailable") from None
    return PersistedGoldAudit(
        record_id=record_id,
        evidence_sha256=evidence_sha256,
        scope_sha256=scope_sha256,
        _evidence_json=evidence_json,
    )
