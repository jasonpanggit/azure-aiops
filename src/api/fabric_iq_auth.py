"""Request-scoped user delegation for the Fabric Data Agent."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from uuid import UUID

from azure.core.exceptions import (
    ClientAuthenticationError,
    HttpResponseError,
    ServiceRequestError,
    ServiceResponseError,
)
from azure.core.pipeline.policies import SansIOHTTPPolicy
from azure.core.pipeline.transport import AioHttpTransport, AsyncHttpTransport
from azure.identity.aio import ManagedIdentityCredential
from azure.identity.aio import OnBehalfOfCredential as _AzureOnBehalfOfCredential

from fabric._strict_json import loads_strict_json

from .auth import (
    EntraJwtAuthenticator,
    GatewayOrDirectAuthenticator,
    _required_user_scope_name,
)
from .delegated_identity import DelegatedFabricUserIdentity
from .errors import ApiError
from .rbac import ACTION_READ, Authorizer, Principal
from .scope import Scope

FABRIC_TOKEN_SCOPE = "https://api.fabric.microsoft.com/.default"
FEDERATED_ASSERTION_SCOPE = "api://AzureADTokenExchange/.default"
OBO_IDENTITY_ENV = "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID"
OBO_AUDIENCE_ENV = "AIOPS_DATA_AGENT_OBO_AUDIENCE"
OBO_SCOPE_ENV = "AIOPS_DATA_AGENT_OBO_SCOPE"
OBO_CLIENTS_ENV = "AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS"
_MAX_OBO_ERROR_BYTES = 16_384
_MAX_OBO_CLAIMS_BYTES = 4_096
_MAX_OBO_CLAIMS_DEPTH = 16
_REVIEWED_AZURE_IDENTITY_VERSION = "1.25.3"
_LOGGER = logging.getLogger(__name__)


class _NetworkDeadlinePolicy(SansIOHTTPPolicy):
    def __init__(self, before_network: Callable[[], bool]) -> None:
        self._before_network = before_network

    def on_request(self, request) -> None:
        if not self._before_network():
            raise ServiceRequestError("Pilot request deadline exceeded")


class _NetworkDeadlineTransport(AsyncHttpTransport):
    def __init__(self, before_network: Callable[[], bool]) -> None:
        self._before_network = before_network
        self._transport = AioHttpTransport()

    async def __aenter__(self):
        await self.open()
        return self

    async def __aexit__(self, *_args):
        await self.close()

    async def open(self) -> None:
        await self._transport.open()

    async def close(self) -> None:
        await self._transport.close()

    async def send(self, request, **kwargs):
        if not self._before_network():
            raise ServiceRequestError("Pilot request deadline exceeded")
        return await self._transport.send(request, **kwargs)


class _RedactedAuthenticationError(ClientAuthenticationError):
    def __init__(self, error: ClientAuthenticationError) -> None:
        super().__init__(message="Fabric user delegation failed")
        self.response = error.response

    def __str__(self) -> str:
        return "Fabric user delegation failed"


class _RedactedOnBehalfOfCredential(_AzureOnBehalfOfCredential):
    """Keep the SDK's own failure logging from rendering the token response."""

    def __init__(self, *args, **kwargs) -> None:
        try:
            sdk_version = version("azure-identity")
        except PackageNotFoundError:
            sdk_version = ""
        if sdk_version != _REVIEWED_AZURE_IDENTITY_VERSION:
            _LOGGER.error("fabric_obo_sdk_version_not_reviewed")
            raise FabricDelegationUnavailable("Fabric user delegation is unavailable")
        kwargs["logging_enable"] = False
        kwargs["retry_total"] = 0
        kwargs["redirect_max"] = 0
        super().__init__(*args, **kwargs)

    async def _request_token(self, *scopes: str, **kwargs):
        try:
            return await super()._request_token(*scopes, **kwargs)
        except ClientAuthenticationError as error:
            raise _RedactedAuthenticationError(error) from None
        except (HttpResponseError, ServiceRequestError, ServiceResponseError):
            raise ClientAuthenticationError(message="Fabric user delegation failed") from None


OnBehalfOfCredential = _RedactedOnBehalfOfCredential


class FabricDelegationError(RuntimeError):
    """A request cannot obtain a delegated Fabric credential."""


class FabricDelegationDenied(FabricDelegationError):
    """The request cannot safely delegate its caller to Fabric."""


class FabricDelegationNotEligible(FabricDelegationDenied):
    """A legacy caller is not eligible for delegated-user record binding."""


class FabricDelegationUnavailable(FabricDelegationError):
    """The configured on-behalf-of exchange is unavailable."""


class FabricDelegationInteractionRequired(FabricDelegationUnavailable):
    """A bounded OBO claims request needs a fresh user assertion.

    The claims are request-local and must not be logged or persisted. An API
    and client must explicitly implement the claims-challenge protocol before
    conveying them to the authenticated user.
    """

    def __init__(self, claims: str) -> None:
        super().__init__("Fabric user delegation requires additional authentication")
        self.claims = claims


def _exceeds_json_depth(value: object, limit: int) -> bool:
    """Bound nesting without relying on the interpreter's recursion limit."""
    stack = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, dict):
            children = current.values()
        elif isinstance(current, list):
            children = current
        else:
            continue
        if depth > limit:
            return True
        stack.extend((child, depth + 1) for child in children)
    return False


def _obo_interaction_claims(
    error: ClientAuthenticationError, *, tenant_id: str
) -> str | None:
    response = error.response
    if response is None or response.status_code not in (400, 401):
        return None
    try:
        request = response.request
        if (
            getattr(request, "method", None) != "POST"
            or getattr(request, "url", None)
            != f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
        ):
            return None
        body = response.text()
        if (
            not isinstance(body, str)
            or len(body) > _MAX_OBO_ERROR_BYTES
            or len(body.encode("utf-8")) > _MAX_OBO_ERROR_BYTES
        ):
            return None
        content = loads_strict_json(body)
        if not isinstance(content, dict) or content.get("error") != "interaction_required":
            return None
        claims = content.get("claims")
        if (
            not isinstance(claims, str)
            or not claims
            or len(claims) > _MAX_OBO_CLAIMS_BYTES
            or len(claims.encode("utf-8")) > _MAX_OBO_CLAIMS_BYTES
        ):
            return None
        decoded = loads_strict_json(claims)
        if (
            not isinstance(decoded, dict)
            or set(decoded) != {"access_token"}
            or not isinstance(decoded["access_token"], dict)
            or not decoded["access_token"]
        ):
            return None
        if _exceeds_json_depth(decoded, _MAX_OBO_CLAIMS_DEPTH):
            return None
        normalized = json.dumps(decoded, separators=(",", ":"), allow_nan=False)
        if len(normalized.encode("utf-8")) > _MAX_OBO_CLAIMS_BYTES:
            return None
        return normalized
    except (AttributeError, RuntimeError, TypeError, UnicodeError, ValueError, RecursionError):
        return None


def _configured_uuid(value: str, message: str) -> str:
    try:
        parsed = UUID(value)
        if parsed.int == 0:
            raise ValueError
        return str(parsed)
    except (AttributeError, TypeError, ValueError):
        raise FabricDelegationUnavailable(message) from None


def _configured_dedicated_audience(
    environment: Mapping[str, str], *, primary_client_id: str
) -> tuple[str, str, frozenset[str]] | None:
    audience = environment.get(OBO_AUDIENCE_ENV, "")
    scope = environment.get(OBO_SCOPE_ENV, "")
    clients = environment.get(OBO_CLIENTS_ENV, "")
    if audience == scope == clients == "":
        return None
    message = "Dedicated user delegation is not configured"
    if (
        not isinstance(audience, str)
        or not isinstance(scope, str)
        or not isinstance(clients, str)
        or not audience
        or not scope
        or not clients
        or len(scope) > 256
        or len(clients) > 2048
    ):
        raise FabricDelegationUnavailable(message)
    client_id = _configured_uuid(audience.removeprefix("api://"), message)
    if audience not in {client_id, f"api://{client_id}"} or client_id == primary_client_id:
        raise FabricDelegationUnavailable(message)
    try:
        scope_name = _required_user_scope_name(audience, scope)
        decoded_clients = loads_strict_json(clients)
    except (TypeError, ValueError, RecursionError):
        raise FabricDelegationUnavailable(message) from None
    if type(decoded_clients) is not list or not 1 <= len(decoded_clients) <= 32:
        raise FabricDelegationUnavailable(message)
    approved_clients = frozenset(
        _configured_uuid(value, message) for value in decoded_clients
    )
    if len(approved_clients) != len(decoded_clients) or client_id in approved_clients:
        raise FabricDelegationUnavailable(message)
    return client_id, scope_name, approved_clients


def _direct_authenticator(
    authenticator: object, headers: Mapping[str, str]
) -> EntraJwtAuthenticator:
    if isinstance(authenticator, GatewayOrDirectAuthenticator):
        if authenticator.is_gateway_request(headers):
            raise FabricDelegationNotEligible(
                "Gateway requests do not carry a validated user assertion"
            )
        authenticator = authenticator.direct
    if not isinstance(authenticator, EntraJwtAuthenticator):
        raise FabricDelegationNotEligible("Direct Entra user authentication is required")
    return authenticator


def _authorized_direct_request(
    *,
    headers: Mapping[str, str],
    authenticator: object,
    principal: Principal,
    effective_scope: Scope,
) -> EntraJwtAuthenticator:
    if type(effective_scope) is not Scope or not Scope.is_unrestricted(effective_scope):
        raise FabricDelegationNotEligible(
            "Data Agent source isolation is unavailable for the effective scope"
        )
    if not isinstance(principal, Principal):
        raise FabricDelegationNotEligible("A validated delegated user is required")
    try:
        authorized_scope = Authorizer().effective_scope(
            principal, ACTION_READ, effective_scope
        )
    except ApiError:
        raise FabricDelegationNotEligible("Data Agent access is not authorized") from None
    if not authorized_scope.is_unrestricted():
        raise FabricDelegationNotEligible(
            "Data Agent source isolation is unavailable for the effective scope"
        )
    return _direct_authenticator(authenticator, headers)


def _validated_direct_user(
    *,
    direct: EntraJwtAuthenticator,
    headers: Mapping[str, str],
    principal: Principal,
    effective_scope: Scope,
    tenant_id: str,
) -> tuple[str, DelegatedFabricUserIdentity]:
    if direct.required_user_scope is None:
        raise FabricDelegationUnavailable("Delegated API scope is not configured")
    try:
        assertion, stable_principal = direct._validated_user_assertion(
            headers, principal
        )
    except ApiError:
        raise FabricDelegationDenied("A validated delegated user is required") from None
    try:
        stable_scope = Authorizer().effective_scope(
            stable_principal, ACTION_READ, effective_scope
        )
    except ApiError:
        raise FabricDelegationDenied("Data Agent access is not authorized") from None
    if not stable_scope.is_unrestricted():
        raise FabricDelegationDenied(
            "Data Agent source isolation is unavailable for the effective scope"
        )
    return assertion, DelegatedFabricUserIdentity(
        principal_subject=principal.subject,
        tenant_id=tenant_id,
        object_id=stable_principal.subject,
    )


def validated_delegated_user_identity(
    *,
    headers: Mapping[str, str],
    authenticator: object,
    principal: Principal,
    effective_scope: Scope,
) -> DelegatedFabricUserIdentity:
    """Derive a noncredential identity from an authorized direct user request."""
    direct = _authorized_direct_request(
        headers=headers,
        authenticator=authenticator,
        principal=principal,
        effective_scope=effective_scope,
    )
    tenant_id = _configured_uuid(direct.tenant_id, "Entra tenant is not configured")
    _, identity = _validated_direct_user(
        direct=direct,
        headers=headers,
        principal=principal,
        effective_scope=effective_scope,
        tenant_id=tenant_id,
    )
    return identity


def _assertion_claim_uuid(claims: Mapping[str, object], name: str) -> str:
    value = claims.get(name)
    if not isinstance(value, str):
        raise FabricDelegationDenied("Dedicated user delegation did not match the request")
    try:
        identifier = UUID(value)
        if identifier.int == 0:
            raise ValueError
        return str(identifier)
    except ValueError:
        raise FabricDelegationDenied(
            "Dedicated user delegation did not match the request"
        ) from None


def _assertion_audience_uuid(claims: Mapping[str, object]) -> str:
    audience = claims.get("aud")
    if not isinstance(audience, str):
        raise FabricDelegationDenied("Dedicated user delegation did not match the request")
    return _assertion_claim_uuid({"aud": audience.removeprefix("api://")}, "aud")


def _validated_dedicated_assertion(
    *,
    direct: EntraJwtAuthenticator,
    direct_assertion: str,
    dedicated: EntraJwtAuthenticator,
    dedicated_assertion: str,
    identity: DelegatedFabricUserIdentity,
    approved_oauth_clients: frozenset[str],
    primary_client_id: str,
    dedicated_client_id: str,
) -> tuple[str, bool]:
    if (
        not isinstance(dedicated_assertion, str)
        or not dedicated_assertion
        or len(dedicated_assertion) > 32_768
        or dedicated_assertion.strip() != dedicated_assertion
    ):
        raise FabricDelegationDenied("Dedicated user delegation did not match the request")
    try:
        direct_claims = direct._validated_claims(direct_assertion)
        dedicated_claims = dedicated._validated_claims(dedicated_assertion)
        dedicated_user = dedicated._validated_user_object_id(dedicated_claims)
    except ApiError:
        raise FabricDelegationDenied(
            "Dedicated user delegation did not match the request"
        ) from None
    direct_client = _assertion_claim_uuid(direct_claims, "azp")
    if (
        _assertion_audience_uuid(direct_claims) != primary_client_id
        or _assertion_audience_uuid(dedicated_claims) != dedicated_client_id
        or _assertion_claim_uuid(direct_claims, "tid") != identity.tenant_id
        or _assertion_claim_uuid(dedicated_claims, "tid") != identity.tenant_id
        or direct_client != _assertion_claim_uuid(dedicated_claims, "azp")
        or direct_client not in approved_oauth_clients
        or dedicated_user != identity.object_id
    ):
        raise FabricDelegationDenied("Dedicated user delegation did not match the request")
    capabilities = dedicated_claims.get("xms_cc")
    challenge_capable = (
        isinstance(capabilities, list)
        and all(isinstance(value, str) for value in capabilities)
        and any(value.casefold() == "cp1" for value in capabilities)
    )
    return dedicated_assertion, challenge_capable


class _FabricUserDelegation:
    """Exchange one validated user assertion through an API-only identity."""

    def __init__(
        self,
        *,
        tenant_id: str,
        client_id: str,
        identity_client_id: str,
        user_assertion: str,
        audit_identity: DelegatedFabricUserIdentity,
        challenge_capable: bool = False,
        single_attempt: bool = False,
        before_network: Callable[[], bool] | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._identity_client_id = identity_client_id
        self._user_assertion: str | None = user_assertion
        self._audit_identity = audit_identity
        self._challenge_capable = challenge_capable
        self._single_attempt = single_attempt
        self._before_network = before_network
        self._used = False

    @property
    def audit_identity(self) -> DelegatedFabricUserIdentity:
        """Return this request's validated identity without its credentials."""
        return self._audit_identity

    @property
    def challenge_capable(self) -> bool:
        """Report whether the validated dedicated assertion advertises cp1."""
        return self._challenge_capable

    async def get_fabric_token(self) -> str:
        """Return a Fabric token for this one validated user request."""
        assertion = self._user_assertion
        if self._used or not assertion:
            raise FabricDelegationUnavailable("User delegation is no longer available")
        self._used = True
        self._user_assertion = None
        failed = False
        interaction_claims: str | None = None
        token_value: str | None = None
        retry_options: dict[str, Any] = {"retry_total": 0} if self._single_attempt else {}
        if self._before_network is not None:
            retry_options["_per_retry_policies"] = [
                _NetworkDeadlinePolicy(self._before_network)
            ]
        try:
            identity_options = dict(retry_options)
            if self._before_network is not None:
                identity_options["transport"] = _NetworkDeadlineTransport(
                    self._before_network
                )
            async with ManagedIdentityCredential(
                client_id=self._identity_client_id, **identity_options
            ) as identity:
                client_assertion = await identity.get_token(FEDERATED_ASSERTION_SCOPE)
            if self._before_network is not None:
                retry_options["transport"] = _NetworkDeadlineTransport(
                    self._before_network
                )
            async with OnBehalfOfCredential(
                tenant_id=self._tenant_id,
                client_id=self._client_id,
                user_assertion=assertion,
                client_assertion_func=lambda: client_assertion.token,
                **retry_options,
            ) as credential:
                try:
                    token = await credential.get_token(FABRIC_TOKEN_SCOPE)
                except ClientAuthenticationError as error:
                    interaction_claims = _obo_interaction_claims(
                        error, tenant_id=self._tenant_id
                    )
                    if interaction_claims is None:
                        raise
                else:
                    if not isinstance(token.token, str) or not token.token:
                        raise FabricDelegationUnavailable(
                            "Fabric user delegation returned no token"
                        )
                    token_value = token.token
        except (
            ClientAuthenticationError,
            ServiceRequestError,
            ServiceResponseError,
            TimeoutError,
        ):
            failed = True
        finally:
            assertion = None
            client_assertion = None
            identity = None
            credential = None
            token = None
        if failed:
            raise FabricDelegationUnavailable("Fabric user delegation failed")
        if interaction_claims is not None:
            raise FabricDelegationInteractionRequired(interaction_claims)
        if token_value is None:
            raise FabricDelegationUnavailable("Fabric user delegation returned no token")
        return token_value

    def close(self) -> None:
        """Discard an unconsumed assertion when the request finishes early."""
        self._used = True
        self._user_assertion = None


def create_fabric_user_delegation(
    *,
    headers: Mapping[str, str],
    authenticator: object,
    principal: Principal,
    effective_scope: Scope,
    environment: Mapping[str, str] | None = None,
) -> _FabricUserDelegation:
    """Bind a direct Entra request and unrestricted local scope to one exchange."""
    return _create_fabric_user_delegation(
        headers=headers,
        authenticator=authenticator,
        principal=principal,
        effective_scope=effective_scope,
        environment=environment,
        dedicated_authenticator=None,
        dedicated_user_assertion=None,
        approved_oauth_clients=None,
    )


def create_dedicated_fabric_user_delegation(
    *,
    headers: Mapping[str, str],
    authenticator: object,
    principal: Principal,
    effective_scope: Scope,
    dedicated_authenticator: EntraJwtAuthenticator,
    dedicated_user_assertion: str,
    approved_oauth_clients: tuple[str, ...],
    environment: Mapping[str, str] | None = None,
    single_attempt: bool = False,
    before_network: Callable[[], bool] | None = None,
) -> _FabricUserDelegation:
    """Bind a separate, server-configured API audience to the same user request.

    The dedicated assertion must belong to the same tenant, user, and OAuth
    client as the validated API request, and the client must be in the
    server-owned allowlist. It is redeemed using its own audience and never
    falls back to the existing API audience. ``single_attempt`` disables
    credential HTTP retries; ``before_network`` fences each network operation.
    """
    if type(dedicated_authenticator) is not EntraJwtAuthenticator:
        raise FabricDelegationUnavailable("Dedicated user delegation is not configured")
    if not isinstance(dedicated_user_assertion, str) or not dedicated_user_assertion:
        raise FabricDelegationDenied("Dedicated user delegation did not match the request")
    if type(approved_oauth_clients) is not tuple or not 1 <= len(approved_oauth_clients) <= 32:
        raise FabricDelegationUnavailable("Approved OAuth clients are not configured")
    approved = frozenset(
        _configured_uuid(value, "Approved OAuth clients are not configured")
        for value in approved_oauth_clients
    )
    return _create_fabric_user_delegation(
        headers=headers,
        authenticator=authenticator,
        principal=principal,
        effective_scope=effective_scope,
        environment=environment,
        dedicated_authenticator=dedicated_authenticator,
        dedicated_user_assertion=dedicated_user_assertion,
        approved_oauth_clients=approved,
        single_attempt=single_attempt,
        before_network=before_network,
    )


def create_configured_dedicated_fabric_user_delegation(
    *,
    headers: Mapping[str, str],
    authenticator: object,
    principal: Principal,
    effective_scope: Scope,
    dedicated_user_assertion: str,
    environment: Mapping[str, str] | None = None,
    single_attempt: bool = False,
    before_network: Callable[[], bool] | None = None,
) -> _FabricUserDelegation:
    """Create a dedicated delegation with the primary request's claims policy.

    Optional single-attempt and network guards leave existing callers unchanged.
    """
    direct = _authorized_direct_request(
        headers=headers,
        authenticator=authenticator,
        principal=principal,
        effective_scope=effective_scope,
    )
    tenant_id = _configured_uuid(direct.tenant_id, "Entra tenant is not configured")
    primary_client = _configured_uuid(
        direct.audience.removeprefix("api://"),
        "Entra API audience is not an application client ID",
    )
    env = os.environ if environment is None else environment
    configured = _configured_dedicated_audience(env, primary_client_id=primary_client)
    if configured is None:
        raise FabricDelegationUnavailable("Dedicated user delegation is not configured")
    _, _, approved_clients = configured
    dedicated = EntraJwtAuthenticator(
        tenant_id=tenant_id,
        audience=env[OBO_AUDIENCE_ENV],
        required_user_scope=env[OBO_SCOPE_ENV],
        grants_resolver=direct.grants_resolver,
        claims_policy=direct.claims_policy,
    )
    dedicated.jwks = direct.jwks
    return create_dedicated_fabric_user_delegation(
        headers=headers,
        authenticator=authenticator,
        principal=principal,
        effective_scope=effective_scope,
        dedicated_authenticator=dedicated,
        dedicated_user_assertion=dedicated_user_assertion,
        approved_oauth_clients=tuple(sorted(approved_clients)),
        environment=env,
        single_attempt=single_attempt,
        before_network=before_network,
    )


def _create_fabric_user_delegation(
    *,
    headers: Mapping[str, str],
    authenticator: object,
    principal: Principal,
    effective_scope: Scope,
    environment: Mapping[str, str] | None,
    dedicated_authenticator: EntraJwtAuthenticator | None,
    dedicated_user_assertion: str | None,
    approved_oauth_clients: frozenset[str] | None,
    single_attempt: bool = False,
    before_network: Callable[[], bool] | None = None,
) -> _FabricUserDelegation:
    direct = _authorized_direct_request(
        headers=headers,
        authenticator=authenticator,
        principal=principal,
        effective_scope=effective_scope,
    )
    tenant_id = _configured_uuid(direct.tenant_id, "Entra tenant is not configured")
    client_id = _configured_uuid(
        direct.audience.removeprefix("api://"),
        "Entra API audience is not an application client ID",
    )
    if (dedicated_authenticator is None) != (dedicated_user_assertion is None) or (
        dedicated_authenticator is None
    ) != (approved_oauth_clients is None):
        raise FabricDelegationUnavailable("Dedicated user delegation is not fully configured")
    env = os.environ if environment is None else environment
    configured_dedicated = _configured_dedicated_audience(
        env, primary_client_id=client_id
    )
    if (dedicated_authenticator is None) != (configured_dedicated is None):
        raise FabricDelegationUnavailable("Dedicated user delegation is not configured")
    if dedicated_authenticator is not None and configured_dedicated is not None:
        dedicated_tenant = _configured_uuid(
            dedicated_authenticator.tenant_id, "Dedicated Entra tenant is not configured"
        )
        dedicated_client = _configured_uuid(
            dedicated_authenticator.audience.removeprefix("api://"),
            "Dedicated Entra audience is not an application client ID",
        )
        configured_client, configured_scope, configured_clients = configured_dedicated
        if (
            dedicated_tenant != tenant_id
            or dedicated_client == client_id
            or dedicated_client != configured_client
            or dedicated_authenticator.required_user_scope != configured_scope
            or approved_oauth_clients != configured_clients
        ):
            raise FabricDelegationUnavailable("Dedicated user delegation is not configured")
    identity_client_id = _configured_uuid(
        env.get(OBO_IDENTITY_ENV, ""),
        "An API-only OBO identity is not configured",
    )
    shared_identity = env.get("AZURE_CLIENT_ID", "").strip()
    if shared_identity:
        shared_identity = _configured_uuid(
            shared_identity, "The existing application identity is invalid"
        )
        if identity_client_id == shared_identity:
            raise FabricDelegationUnavailable(
                "The shared application identity cannot be used for OBO"
            )
    assertion, identity = _validated_direct_user(
        direct=direct,
        headers=headers,
        principal=principal,
        effective_scope=effective_scope,
        tenant_id=tenant_id,
    )
    challenge_capable = False
    if (
        dedicated_authenticator is not None
        and dedicated_user_assertion is not None
        and approved_oauth_clients is not None
    ):
        assertion, challenge_capable = _validated_dedicated_assertion(
            direct=direct,
            direct_assertion=assertion,
            dedicated=dedicated_authenticator,
            dedicated_assertion=dedicated_user_assertion,
            identity=identity,
            approved_oauth_clients=approved_oauth_clients,
            primary_client_id=client_id,
            dedicated_client_id=dedicated_client,
        )
        client_id = dedicated_client
    return _FabricUserDelegation(
        tenant_id=tenant_id,
        client_id=client_id,
        identity_client_id=identity_client_id,
        user_assertion=assertion,
        audit_identity=identity,
        challenge_capable=challenge_capable,
        single_attempt=single_attempt,
        before_network=before_network,
    )
