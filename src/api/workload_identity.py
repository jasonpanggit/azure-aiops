"""Verify Entra managed-identity tokens at internal service boundaries."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import jwt

from .errors import ApiError, ErrorCode

WORKLOAD_HEADER = "x-aiops-workload-authorization"


def _configured_uuid(value: str, name: str) -> str:
    try:
        identifier = UUID(value.strip())
        if not identifier.int:
            raise ValueError
        return str(identifier)
    except (AttributeError, ValueError):
        raise ValueError(f"{name} must be a nonzero UUID") from None


class ManagedIdentityVerifier:
    """Validate an app-only access token for one explicitly allowed identity."""

    def __init__(
        self, *, tenant_id: str, audience: str, client_id: str, object_id: str
    ) -> None:
        self.tenant_id = _configured_uuid(tenant_id, "Workload tenant ID")
        self.client_id = _configured_uuid(client_id, "Workload client ID")
        self.object_id = _configured_uuid(object_id, "Workload object ID")
        raw_audience = str(audience or "").strip()
        audience_id = _configured_uuid(
            raw_audience.removeprefix("api://"), "Workload audience"
        )
        self.audiences = (audience_id, f"api://{audience_id}")
        self.jwks = {
            "1.0": jwt.PyJWKClient(
                f"https://login.microsoftonline.com/{self.tenant_id}/discovery/keys"
            ),
            "2.0": jwt.PyJWKClient(
                f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys"
            ),
        }

    @classmethod
    def from_environment(cls, environment: Mapping[str, str]) -> ManagedIdentityVerifier:
        """Build a verifier from non-secret workload identity configuration."""
        return cls(
            tenant_id=environment.get("AIOPS_WORKLOAD_TENANT_ID", ""),
            audience=environment.get("AIOPS_WORKLOAD_AUDIENCE", ""),
            client_id=environment.get("AIOPS_WORKLOAD_ALLOWED_CLIENT_ID", ""),
            object_id=environment.get("AIOPS_WORKLOAD_ALLOWED_OBJECT_ID", ""),
        )

    def verify(self, headers: Mapping[str, str]) -> Mapping[str, Any]:
        """Reject absent, invalid, delegated, or unexpected workload tokens."""
        folded = {str(key).casefold(): value for key, value in headers.items()}
        header = str(folded.get(WORKLOAD_HEADER) or "")
        scheme, separator, token = header.partition(" ")
        if (
            scheme.casefold() != "bearer"
            or not separator
            or not token
            or len(token) > 32768
            or token.strip() != token
        ):
            raise ApiError(ErrorCode.UNAUTHENTICATED, "Workload token is required")
        try:
            unverified = jwt.decode(token, options={"verify_signature": False})
            version = unverified.get("ver")
            if not isinstance(version, str) or version not in self.jwks:
                raise jwt.InvalidTokenError("Unsupported token version")
            issuer = (
                f"https://sts.windows.net/{self.tenant_id}/"
                if version == "1.0"
                else f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"
            )
            key = self.jwks[version].get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=list(self.audiences),
                issuer=issuer,
                options={"require": ["exp", "iat", "iss", "aud", "tid", "oid", "ver"]},
            )
            client_claim = "appid" if version == "1.0" else "azp"
            other_client_claim = "azp" if version == "1.0" else "appid"
            if (
                claims.get("ver") != version
                or not isinstance(claims.get("aud"), str)
                or claims.get("tid") != self.tenant_id
                or claims.get("oid") != self.object_id
                or claims.get(client_claim) != self.client_id
                or (
                    other_client_claim in claims
                    and claims[other_client_claim] != self.client_id
                )
                or "scp" in claims
                or claims.get("idtyp", "app") != "app"
            ):
                raise jwt.InvalidTokenError("Unexpected workload identity")
        except jwt.PyJWTError as exc:
            raise ApiError(
                ErrorCode.UNAUTHENTICATED, "Workload token is invalid"
            ) from exc
        return claims
