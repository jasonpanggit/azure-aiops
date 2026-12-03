"""Authentication for the Operations API.

Ships a pluggable :class:`Authenticator` protocol plus implementations:

* :class:`StaticTokenAuthenticator` — maps bearer tokens to principals from a
  configured table. Intended for local development and tests.
* :class:`ManagedIdentityGatewayAuthenticator` — validates the gateway workload
  before trusting its principal identity headers.
* :class:`EntraJwtAuthenticator` — validates direct Entra access tokens.
* :class:`GatewayOrDirectAuthenticator` — selects the gateway or direct boundary
  for each request.
"""

from __future__ import annotations

import hmac
import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol
from uuid import UUID

from .errors import ApiError, ErrorCode
from .rbac import Grant, Principal
from .workload_identity import WORKLOAD_HEADER, ManagedIdentityVerifier


class Authenticator(Protocol):
    """Resolves request headers into an authenticated principal."""

    def authenticate(self, headers: Mapping[str, str]) -> Principal: ...


def _bearer_token(headers: Mapping[str, str]) -> str:
    raw = headers.get("authorization") or headers.get("Authorization") or ""
    prefix, _, token = str(raw).partition(" ")
    if prefix.strip().casefold() != "bearer" or not token.strip():
        # Deliberately no header contents logged (a malformed value could
        # still carry a fragment of a secret). This print is the only trace
        # of "no bearer token" 401s -- without it, this rejection path is
        # indistinguishable in logs from the JWT-invalid and grant-denied
        # paths, which made a prior production incident (browser calls
        # 401-ing in a burst then self-recovering) unresolvable from logs.
        print(f"bearer_token_missing has_authorization={bool(raw)!r}")
        raise ApiError(ErrorCode.UNAUTHENTICATED, "A bearer token is required")
    return token.strip()


class StaticTokenAuthenticator:
    """Bearer tokens mapped to principals from an in-memory table.

    Comparison is constant-time so the API does not leak token contents through
    response timing.
    """

    def __init__(self, tokens: Mapping[str, Principal]) -> None:
        if not tokens:
            raise ValueError("At least one token must be configured")
        self._tokens: dict[str, Principal] = {}
        for token, principal in tokens.items():
            value = str(token or "").strip()
            if len(value) < 16:
                raise ValueError(
                    "API tokens must be at least 16 characters to resist guessing"
                )
            if not isinstance(principal, Principal):
                raise TypeError("Token table values must be Principal instances")
            self._tokens[value] = principal

    def authenticate(self, headers: Mapping[str, str]) -> Principal:
        presented = _bearer_token(headers)
        for token, principal in self._tokens.items():
            if hmac.compare_digest(token, presented):
                return principal
        raise ApiError(ErrorCode.UNAUTHENTICATED, "Bearer token is not recognized")


class ManagedIdentityGatewayAuthenticator:
    """Trust gateway identity headers only from an authenticated workload."""

    def __init__(
        self,
        *,
        verifier: ManagedIdentityVerifier,
        grants_resolver: Callable[[str, list[str]], tuple[Grant, ...]],
    ) -> None:
        self.subject_header = "x-ms-client-principal-name"
        self.roles_header = "x-ms-client-principal-roles"
        self.org_roles_header = "x-aiops-org-roles"
        self.verifier = verifier
        self.grants_resolver = grants_resolver

    def authenticate(self, headers: Mapping[str, str]) -> Principal:
        self.verifier.verify(headers)
        return self._principal_from_headers(
            {str(key).casefold(): value for key, value in headers.items()}
        )

    def _principal_from_headers(self, folded: Mapping[str, str]) -> Principal:
        subject = str(folded.get(self.subject_header) or "").strip()
        if not subject:
            raise ApiError(
                ErrorCode.UNAUTHENTICATED,
                "Upstream gateway did not assert a principal",
            )
        roles = [
            role.strip().casefold()
            for role in str(folded.get(self.roles_header) or "").split(",")
            if role.strip()
        ]
        org_roles = tuple(
            role.strip()
            for role in str(folded.get(self.org_roles_header) or "").split(",")
            if role.strip()
        )
        if self.grants_resolver is None:
            raise ApiError(
                ErrorCode.UNAUTHENTICATED,
                "Upstream gateway authentication requires a configured grants resolver",
            )
        grants = tuple(self.grants_resolver(subject, roles))
        if not grants:
            raise ApiError(
                ErrorCode.UNAUTHENTICATED,
                f"Principal {subject!r} was asserted without any usable role",
            )
        return Principal(subject=subject, grants=grants, org_roles=org_roles)


def _required_user_scope_name(audience: str, required_user_scope: str) -> str:
    bare_audience = audience.removeprefix("api://")
    prefixes = (f"{audience}/", f"api://{bare_audience}/")
    scope_name = next(
        (
            required_user_scope[len(prefix) :]
            for prefix in prefixes
            if required_user_scope.startswith(prefix)
        ),
        "",
    )
    if (
        not re.fullmatch(r"[\x21\x23-\x5B\x5D-\x7E]{1,120}", scope_name)
        or scope_name.startswith(".")
    ):
        raise ValueError("The required delegated API scope is invalid")
    return scope_name


class EntraJwtAuthenticator:
    """Validate Entra tokens, then apply an optional server-owned claims policy.

    Default grant resolution is unchanged. An explicit policy can bind both
    delegated assertions to the existing resolver subject instead of an OID grant.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        audience: str,
        grants_resolver: Callable[[str, list[str]], tuple[Grant, ...]],
        subject_claim: str = "",
        required_user_scope: str = "",
        claims_policy: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        import jwt

        self.tenant_id = str(tenant_id or "").strip()
        self.audience = str(audience or "").strip()
        if subject_claim not in {"", "oid"}:
            raise ValueError("Unsupported Entra subject claim")
        self.subject_claim = subject_claim
        if not self.tenant_id or not self.audience:
            raise ValueError("Entra tenant and audience are required")
        # Entra may issue the access token audience as either the app-id URI
        # (e.g. "api://<client-id>") or the bare application (client) ID GUID,
        # depending on tenant/token configuration. Accept both forms so
        # validation doesn't reject legitimately-issued tokens.
        bare_audience = self.audience.removeprefix("api://")
        self.valid_audiences = {self.audience, bare_audience}
        self.claims_policy = claims_policy
        self.required_user_scope = None
        if required_user_scope:
            # Microsoft Graph permissionScope values are at most 120 ASCII
            # characters, exclude spaces/quotes/backslashes, and cannot start with ".".
            self.required_user_scope = _required_user_scope_name(
                self.audience, required_user_scope
            )
        self.issuer = (
            f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"
        )
        self.jwks = jwt.PyJWKClient(
            f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys"
        )
        self.grants_resolver = grants_resolver

    def _validated_claims(self, token: str) -> Mapping[str, Any]:
        import jwt

        try:
            signing_key = self.jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=list(self.valid_audiences),
                issuer=self.issuer,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            # No token contents logged -- exc's class name is enough to tell
            # apart expiry, signature/JWKS-key-rollover, and audience/issuer
            # mismatches without risking secret material in logs.
            print(f"entra_token_invalid error={type(exc).__name__}")
            raise ApiError(
                ErrorCode.UNAUTHENTICATED, "Entra access token is invalid"
            ) from exc
        if self.claims_policy is not None:
            self.claims_policy(claims)
        return claims

    def _principal_from_claims(self, claims: Mapping[str, Any]) -> Principal:
        subject = str(
            claims.get(self.subject_claim) or ""
            if self.subject_claim else (
                claims.get("preferred_username")
                or claims.get("upn")
                or claims.get("oid")
                or claims.get("sub")
                or ""
            )
        ).strip()
        roles = [
            str(role).strip().casefold()
            for role in claims.get("roles") or ()
            if str(role).strip()
        ]
        # Literal organizational role claims (Phase 03.5 CR-05 fix),
        # distinct from the RBAC app-role ``roles`` claim above -- an
        # optional custom claim ("org_roles"), a string list, that a
        # tenant's Entra app registration/claims-mapping policy may assert
        # separately from the coarse reader/operator/approver/admin app
        # roles. Absent for every tenant that has not configured one --
        # never an error, exactly like ``grants_resolver``'s own
        # documented interim behavior for unconfigured claims.
        org_roles = tuple(
            str(role).strip()
            for role in claims.get("org_roles") or ()
            if str(role).strip()
        )
        grants = tuple(self.grants_resolver(subject, roles))
        if not subject or not grants:
            # Deliberately no token contents logged. subject/roles are the
            # asserted app-role claim and the resolved subject only -- useful
            # to distinguish "no roles claim" (app role not defined/assigned,
            # or a stale cached token issued before assignment) from
            # "roles present but no matching AIOPS_API_GATEWAY_GRANTS entry"
            # (subject/casefold mismatch, or a role not listed for that
            # subject) without ever exposing token secrets.
            if self.claims_policy is None:
                print(
                    "entra_grant_denied "
                    f"subject={subject!r} roles={roles!r} oid={claims.get('oid')!r} "
                    f"has_grants_resolver={self.grants_resolver is not None}"
                )
            else:
                print("entra_grant_denied")
            raise ApiError(
                ErrorCode.UNAUTHENTICATED,
                "Entra principal has no configured AIOps grants",
            )
        return Principal(subject=subject, grants=grants, org_roles=org_roles)

    def authenticate(self, headers: Mapping[str, str]) -> Principal:
        token = _bearer_token(headers)
        return self._principal_from_claims(self._validated_claims(token))

    def _validated_user_object_id(self, claims: Mapping[str, Any]) -> str:
        scopes = claims.get("scp")
        object_id = claims.get("oid")
        identity_type = claims.get("idtyp")
        if (
            not isinstance(scopes, str)
            or self.required_user_scope is None
            or self.required_user_scope not in scopes.split()
            or (
                identity_type is not None
                and (
                    not isinstance(identity_type, str)
                    or identity_type.strip().casefold() != "user"
                )
            )
            or not isinstance(object_id, str)
            or not object_id.strip()
        ):
            raise ApiError(
                ErrorCode.FORBIDDEN,
                "A validated delegated user assertion is required",
            )
        try:
            stable_object_id = UUID(object_id)
            if stable_object_id.int == 0:
                raise ValueError
            return str(stable_object_id)
        except ValueError:
            raise ApiError(
                ErrorCode.FORBIDDEN,
                "A validated delegated user assertion is required",
            ) from None

    def _validated_user_assertion(
        self, headers: Mapping[str, str], expected_principal: Principal
    ) -> tuple[str, Principal]:
        token = _bearer_token(headers)
        claims = self._validated_claims(token)
        principal = self._principal_from_claims(claims)
        if principal != expected_principal:
            raise ApiError(
                ErrorCode.FORBIDDEN,
                "A validated delegated user assertion is required",
            )
        stable_subject = self._validated_user_object_id(claims)
        roles = [
            str(role).strip().casefold()
            for role in claims.get("roles") or ()
            if str(role).strip()
        ]
        grant_subject = (
            principal.subject if self.claims_policy is not None else stable_subject
        )
        stable_grants = tuple(self.grants_resolver(grant_subject, roles))
        if not stable_grants:
            raise ApiError(
                ErrorCode.FORBIDDEN,
                (
                    "The delegated user has no object-ID-bound grants"
                    if self.claims_policy is None
                    else "The delegated user has no configured grants"
                ),
            )
        return token, Principal(
            subject=stable_subject,
            grants=stable_grants,
            org_roles=principal.org_roles,
        )


class GatewayOrDirectAuthenticator:
    """Authenticate gateway requests or direct Entra browser requests.

    Gateway headers select a trust boundary; they are never proof by
    themselves. Legacy assertion headers cannot fall back to direct auth.
    """

    def __init__(
        self,
        *,
        gateway: ManagedIdentityGatewayAuthenticator,
        direct: EntraJwtAuthenticator,
    ) -> None:
        self.gateway = gateway
        self.direct = direct

    def is_gateway_request(self, headers: Mapping[str, str]) -> bool:
        """Identify gateway requests without treating caller headers as proof."""
        folded = {str(key).casefold(): value for key, value in headers.items()}
        return WORKLOAD_HEADER in folded or "x-aiops-gateway-assertion" in folded

    def authenticate(self, headers: Mapping[str, str]) -> Principal:
        if self.is_gateway_request(headers):
            return self.gateway.authenticate(headers)
        return self.direct.authenticate(headers)
