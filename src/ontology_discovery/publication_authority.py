"""Exact server-owned publication policy through the existing SQL authority."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from ontology_discovery.maintenance_release import (
    PURPOSE_LIVE,
    MaintenanceDenied,
    MaintenanceReleaseReader,
    TrustContext,
    canonical_json,
    digest,
)
from ontology_discovery.sql_publication_control import (
    SqlPublicationAuthority,
    SqlPublicationControl,
)

_VERSION = "publication-authority-policy/v2"
_TARGET_FIELDS = frozenset({
    "tenant_id", "subscription_id", "connection_id", "workspace_id", "item_id",
    "definition_fingerprint",
})
_PAYLOAD_FIELDS = frozenset({
    "version", "environment", "implementation_digest", "identity_digest",
    "template_digest", "root_capability_digest", "target_id", "target",
    "owner_id", "session_id", "epoch", "attempt_id", "catalog_digest",
    "operation", "release_binding", "evidence_digest", "issued_at",
    "valid_from", "valid_until",
})


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise MaintenanceDenied("publication_authority:" + reason)


def _time(value: Any) -> datetime:
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
        return result.astimezone(UTC)
    except (ValueError, TypeError):
        raise MaintenanceDenied("publication_authority:time_invalid") from None


def _uuid(value: Any) -> str:
    try:
        _require(type(value) is str and str(UUID(value)) == value, "uuid_invalid")
    except (ValueError, AttributeError):
        raise MaintenanceDenied("publication_authority:uuid_invalid") from None
    return value


def _sql_deadline(value: Any) -> datetime:
    try:
        result = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise MaintenanceDenied("publication_authority:sql_deadline_invalid") from None
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)


class PublicationAuthorityIssuer:
    """Validate server-owned policy and issue via the separate SQL authority.

    SQL identity verification, role membership and procedure permissions are
    the authorization boundary. A reader-only diagnostic never records a grant.
    No identity, approval or signing key is accepted from a policy document.
    """

    def __init__(
        self, *, trust: TrustContext, release_reader: MaintenanceReleaseReader,
        control: SqlPublicationControl, authority: SqlPublicationAuthority | None = None,
        target_id: str, expected_target: Mapping[str, str],
        review_source: Callable[[], Mapping[str, Any] | None],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        _require(trust.purpose == PURPOSE_LIVE, "live_policy_required")
        _require(
            set(expected_target) == _TARGET_FIELDS
            and all(type(v) is str and bool(v) for v in expected_target.values()),
            "target_invalid",
        )
        self._target_id = _uuid(target_id)
        self._target = dict(expected_target)
        self._trust, self._release = trust, release_reader
        self._control, self._authority = control, authority
        self._review_source = review_source
        self._clock = clock or (lambda: datetime.now(UTC))

    def _session(self, payload: Mapping[str, Any], now: datetime) -> None:
        control = self._control.read_control(self._target_id)
        _require(
            control.get("target_id") == self._target_id
            and control.get("owner_id") == payload["owner_id"]
            and control.get("session_id") == payload["session_id"]
            and type(control.get("epoch")) is int
            and control["epoch"] == payload["epoch"]
            and _sql_deadline(control.get("session_deadline")) >= _time(payload["valid_until"])
            and _sql_deadline(control.get("session_deadline")) > now,
            "session_changed",
        )

    def issue(self, operation: str) -> str:
        """Record one exact grant under authenticated SQL authority; never retry."""
        authority = self._authority
        if authority is None:
            raise MaintenanceDenied("publication_authority:authority_client_unavailable")
        authority.authorize()
        policy_digest, payload = self._validate_review(operation)
        authority.authorize()
        authority.record_grant(
            self._target_id, payload["session_id"], payload["epoch"],
            catalog_digest=payload["catalog_digest"], operation=operation,
            authority_digest=policy_digest, evidence_digest=payload["evidence_digest"],
            valid_from=_time(payload["valid_from"]), valid_until=_time(payload["valid_until"]),
        )
        return policy_digest

    def validate(self, operation: str) -> str:
        """Read-only diagnostic; a returned digest is not publication authority."""
        policy_digest, _ = self._validate_review(operation)
        return policy_digest

    def _validate_review(self, operation: str) -> tuple[str, dict[str, Any]]:
        _require(type(operation) is str and operation in {"admit", "restore"}, "operation_invalid")
        envelope = self._review_source()
        _require(isinstance(envelope, Mapping), "review_absent")
        _require(
            set(envelope) == {"payload"} and isinstance(envelope["payload"], Mapping),
            "policy_migration_required",
        )
        try:
            envelope = json.loads(canonical_json(envelope))
        except (ValueError, TypeError):
            raise MaintenanceDenied("publication_authority:review_invalid") from None
        payload = envelope["payload"]
        _require(set(payload) == _PAYLOAD_FIELDS, "payload_invalid")
        _require(payload["version"] == _VERSION, "version_invalid")
        for field in (
            "environment", "implementation_digest", "identity_digest",
            "template_digest", "root_capability_digest",
        ):
            _require(
                bool(getattr(self._trust, field))
                and payload[field] == getattr(self._trust, field),
                "deployment_mismatch",
            )
        _require(
            payload["target_id"] == self._target_id and payload["target"] == self._target
            and payload["operation"] == operation,
            "binding_mismatch",
        )
        for field in ("owner_id", "session_id", "attempt_id"):
            _uuid(payload[field])
        _require(type(payload["epoch"]) is int and 1 <= payload["epoch"] < 2**63, "epoch")
        for field in ("catalog_digest", "evidence_digest"):
            _require(
                type(payload[field]) is str
                and re.fullmatch(r"[a-f0-9]{64}", payload[field]) is not None, "digest",
            )
        now = self._clock()
        _require(now.tzinfo is not None and now.utcoffset() is not None, "clock_invalid")
        start, end = _time(payload["valid_from"]), _time(payload["valid_until"])
        _require(_time(payload["issued_at"]) <= now and start <= now < end, "review_expired")
        policy_digest = digest(envelope)
        release = self._release.read(operation)
        _require(
            release.purpose == PURPOSE_LIVE
            and release.authorization_binding() == payload["release_binding"]
            and all(getattr(release, k) == v for k, v in self._target.items())
            and end <= release.expires_at,
            "release_mismatch",
        )
        self._session(payload, now)
        attempt = self._control.read_attempt(
            self._target_id, payload["attempt_id"], payload["catalog_digest"],
        )
        catalog = attempt.get("catalog_json")
        _require(
            type(catalog) is str
            and hashlib.sha256(catalog.encode()).hexdigest() == payload["catalog_digest"],
            "sealed_catalog_mismatch",
        )
        final_now = self._clock()
        _require(start <= final_now < end, "review_expired")
        _require(
            self._release.read(operation).authorization_binding() == release.authorization_binding(),
            "release_changed",
        )
        self._session(payload, final_now)
        _require(self._review_source() == envelope, "policy_changed")
        _require(start <= self._clock() < end, "review_expired")
        return policy_digest, payload
