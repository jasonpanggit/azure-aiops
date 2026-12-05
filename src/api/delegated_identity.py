"""Request-local delegated identity and stable, pseudonymous owner binding."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass

_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, repr=False, slots=True)
class DelegatedFabricUserIdentity:
    """Noncredential identity copied from one validated user assertion."""

    principal_subject: str
    tenant_id: str
    object_id: str


def delegated_user_fingerprint(identity: DelegatedFabricUserIdentity) -> str:
    """Derive a pseudonymous owner binding from a validated delegation."""
    if type(identity) is not DelegatedFabricUserIdentity:
        raise ValueError("A delegated user identity is required")
    try:
        tenant = uuid.UUID(identity.tenant_id)
        principal = uuid.UUID(identity.object_id)
    except (AttributeError, TypeError, ValueError):
        raise ValueError(
            "A validated Entra tenant and user object ID are required"
        ) from None
    if tenant.int == 0 or principal.int == 0:
        raise ValueError("A validated Entra tenant and user object ID are required")
    encoded = json.dumps(
        {
            "kind": "fabric-gold-audit-principal/v1",
            "tenant_id": str(tenant),
            "object_id": str(principal),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def delegated_user_binding(
    identity: DelegatedFabricUserIdentity | None,
    principal_subject: str,
) -> dict[str, str]:
    """Bind a validated request-local user to the matching principal."""
    if identity is None:
        return {}
    if (
        type(identity) is not DelegatedFabricUserIdentity
        or not isinstance(principal_subject, str)
        or not principal_subject.strip()
        or identity.principal_subject != principal_subject
    ):
        raise ValueError("A delegated user matching the principal is required")
    return {"delegated_user_sha256": delegated_user_fingerprint(identity)}


def is_valid_delegated_user_fingerprint(value: object) -> bool:
    """Return whether a value has the canonical owner-fingerprint format."""
    return isinstance(value, str) and _FINGERPRINT.fullmatch(value) is not None


def delegated_user_fingerprints_match(expected: object, presented: object) -> bool:
    """Compare well-formed owner fingerprints without revealing a mismatch."""
    return (
        isinstance(expected, str)
        and isinstance(presented, str)
        and is_valid_delegated_user_fingerprint(expected)
        and is_valid_delegated_user_fingerprint(presented)
        and hmac.compare_digest(expected, presented)
    )
