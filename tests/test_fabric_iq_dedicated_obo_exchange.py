"""Dedicated-audience OBO exchange behaviour for the Data Agent pilot authentication.

Complements ``test_fabric_iq_dedicated_audience.py``: validated policy reuse, untrusted signatures, redacted and
single-use OBO failures, retries disabled, the credential deadline, and the reviewed-SDK fail-closed rule.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import jwt
import pytest
from azure.core.exceptions import ClientAuthenticationError, ServiceRequestError
from azure.core.pipeline.transport import AsyncHttpResponse, AsyncHttpTransport
from azure.identity.aio import ManagedIdentityCredential
from cryptography.hazmat.primitives.asymmetric import rsa

from api.auth import EntraJwtAuthenticator
from api.errors import ApiError, ErrorCode
from api.fabric_iq_auth import (
    OBO_AUDIENCE_ENV,
    OBO_CLIENTS_ENV,
    OBO_IDENTITY_ENV,
    OBO_SCOPE_ENV,
    FabricDelegationDenied,
    FabricDelegationUnavailable,
    create_configured_dedicated_fabric_user_delegation,
    create_dedicated_fabric_user_delegation,
)
from api.rbac import Grant
from api.scope import Scope

TENANT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
API = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
DEDICATED_API = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
IDENTITY = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
USER = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
CLIENT = "ffffffff-ffff-4fff-8fff-ffffffffffff"
OTHER = "11111111-1111-4111-8111-111111111111"
SHARED_IDENTITY = "22222222-2222-4222-8222-222222222222"
DEDICATED_SCOPE = "data_agent_access"
ENVIRONMENT = {
    OBO_IDENTITY_ENV: IDENTITY,
    "AZURE_CLIENT_ID": SHARED_IDENTITY,
    OBO_AUDIENCE_ENV: f"api://{DEDICATED_API}",
    OBO_SCOPE_ENV: f"api://{DEDICATED_API}/{DEDICATED_SCOPE}",
    OBO_CLIENTS_ENV: json.dumps([CLIENT]),
}


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _authenticator(signing_key, *, audience, tenant=TENANT, scope="access_as_user"):
    direct = EntraJwtAuthenticator(
        tenant_id=tenant,
        audience=f"api://{audience}",
        required_user_scope=f"api://{audience}/{scope}" if scope else "",
        grants_resolver=lambda _subject, _roles: (Grant("reader"),),
    )
    direct.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(
            key=signing_key.public_key()
        )
    )
    return direct


def _token(signing_key, *, audience, scope, **overrides):
    now = int(time.time())
    claims = {
        "aud": audience,
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "iat": now,
        "exp": now + 300,
        "tid": TENANT,
        "oid": USER,
        "azp": CLIENT,
        "preferred_username": "reader@example.test",
        "scp": scope,
    }
    claims.update(overrides)
    return jwt.encode(claims, signing_key, algorithm="RS256")


@pytest.fixture
def authenticators(signing_key):
    return (
        _authenticator(signing_key, audience=API),
        _authenticator(signing_key, audience=DEDICATED_API, scope=DEDICATED_SCOPE),
    )


def _request(signing_key, authenticators, *, primary_claims=None, dedicated_claims=None):
    direct, dedicated = authenticators
    primary = _token(
        signing_key, audience=API, scope="access_as_user", **(primary_claims or {})
    )
    secondary = _token(
        signing_key,
        audience=DEDICATED_API,
        scope=DEDICATED_SCOPE,
        **(dedicated_claims or {}),
    )
    headers = {"authorization": f"Bearer {primary}"}
    return {
        "headers": headers,
        "authenticator": direct,
        "principal": direct.authenticate(headers),
        "effective_scope": Scope.unrestricted(),
        "dedicated_authenticator": dedicated,
        "dedicated_user_assertion": secondary,
        "approved_oauth_clients": (CLIENT,),
        "environment": ENVIRONMENT,
    }


@pytest.mark.parametrize(
    ("primary_override", "dedicated_override"),
    [
        ({}, {}),
        ({"oid": OTHER}, {}),
        ({"tid": OTHER}, {}),
        ({}, {"oid": OTHER}),
        ({}, {"tid": OTHER}),
    ],
)
def test_configured_dedicated_audience_uses_validated_primary_policy(
    monkeypatch, signing_key, primary_override, dedicated_override
):
    observed = []
    grants = []
    dispatch = []

    def policy(claims):
        observed.append(claims["aud"])
        if claims.get("oid") != USER or claims.get("tid") != TENANT:
            raise ApiError(ErrorCode.FORBIDDEN, "Pilot user is not authorized")

    def resolve(subject, roles):
        grants.append((subject, roles))
        return (Grant("reader"),)

    direct = _authenticator(signing_key, audience=API)
    direct.claims_policy = policy
    direct.grants_resolver = resolve
    primary = _token(signing_key, audience=API, scope="access_as_user", **primary_override)
    dedicated = _token(
        signing_key, audience=DEDICATED_API, scope=DEDICATED_SCOPE, **dedicated_override
    )
    headers = {"authorization": f"Bearer {primary}"}
    monkeypatch.setattr(
        "api.fabric_iq_auth.ManagedIdentityCredential", lambda **kwargs: dispatch.append(kwargs)
    )
    if primary_override:
        with pytest.raises(ApiError):
            direct.authenticate(headers)
        assert not grants
        assert observed == [API]
    else:
        principal = direct.authenticate(headers)
        args = {
            "headers": headers,
            "authenticator": direct,
            "principal": principal,
            "effective_scope": Scope.unrestricted(),
            "dedicated_user_assertion": dedicated,
            "environment": ENVIRONMENT,
        }
        if dedicated_override:
            with pytest.raises(FabricDelegationDenied):
                create_configured_dedicated_fabric_user_delegation(**args)
        else:
            delegation = create_configured_dedicated_fabric_user_delegation(**args)
            delegation.close()
        assert observed[-1] == DEDICATED_API
    assert dispatch == []


def test_pilot_oid_policy_reuses_existing_upn_keyed_grant(signing_key):
    resolved = []
    direct = _authenticator(signing_key, audience=API)

    def policy(claims):
        if claims.get("oid") != USER or claims.get("tid") != TENANT:
            raise ApiError(ErrorCode.FORBIDDEN, "Pilot user is not authorized")

    def resolve(subject, roles):
        resolved.append((subject, roles))
        return (Grant("reader"),) if subject == "reader@example.test" else ()

    direct.claims_policy = policy
    direct.grants_resolver = resolve
    token = _token(signing_key, audience=API, scope="access_as_user")
    headers = {"authorization": f"Bearer {token}"}

    principal = direct.authenticate(headers)
    _, delegated_principal = direct._validated_user_assertion(headers, principal)

    assert [subject for subject, _ in resolved] == [
        "reader@example.test",
        "reader@example.test",
        "reader@example.test",
    ]
    assert delegated_principal.subject == USER
    assert delegated_principal.grants == (Grant("reader"),)


def test_configured_dedicated_audience_without_policy_preserves_behavior(signing_key):
    direct = _authenticator(signing_key, audience=API)
    assert direct.claims_policy is None
    primary = _token(signing_key, audience=API, scope="access_as_user")
    dedicated = _token(signing_key, audience=DEDICATED_API, scope=DEDICATED_SCOPE)
    headers = {"authorization": f"Bearer {primary}"}
    delegation = create_configured_dedicated_fabric_user_delegation(
        headers=headers,
        authenticator=direct,
        principal=direct.authenticate(headers),
        effective_scope=Scope.unrestricted(),
        dedicated_user_assertion=dedicated,
        environment=ENVIRONMENT,
    )
    delegation.close()


def test_untrusted_dedicated_signature_never_reaches_claims_policy(signing_key):
    observed = []
    direct = _authenticator(signing_key, audience=API)
    direct.claims_policy = lambda claims: observed.append(claims["aud"])
    primary = _token(signing_key, audience=API, scope="access_as_user")
    bad_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    dedicated = _token(bad_key, audience=DEDICATED_API, scope=DEDICATED_SCOPE)
    headers = {"authorization": f"Bearer {primary}"}
    with pytest.raises(FabricDelegationDenied):
        create_configured_dedicated_fabric_user_delegation(
            headers=headers,
            authenticator=direct,
            principal=direct.authenticate(headers),
            effective_scope=Scope.unrestricted(),
            dedicated_user_assertion=dedicated,
            environment=ENVIRONMENT,
        )
    assert DEDICATED_API not in observed


def test_obo_failure_is_redacted_and_assertion_is_single_use(monkeypatch, signing_key):
    direct = _authenticator(signing_key, audience=API)
    primary = _token(signing_key, audience=API, scope="access_as_user")
    dedicated = _token(signing_key, audience=DEDICATED_API, scope=DEDICATED_SCOPE)
    headers = {"authorization": f"Bearer {primary}"}
    calls = []

    class Identity:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, _scope):
            return SimpleNamespace(token="synthetic-client-assertion")

    class Credential:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, _scope):
            calls.append(1)
            raise ClientAuthenticationError(message="synthetic-provider-secret")

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", Credential)
    delegation = create_configured_dedicated_fabric_user_delegation(
        headers=headers,
        authenticator=direct,
        principal=direct.authenticate(headers),
        effective_scope=Scope.unrestricted(),
        dedicated_user_assertion=dedicated,
        environment=ENVIRONMENT,
    )
    with pytest.raises(FabricDelegationUnavailable) as failure:
        asyncio.run(delegation.get_fabric_token())
    assert "synthetic-provider-secret" not in str(failure.value)
    assert dedicated not in str(failure.value)
    with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
        asyncio.run(delegation.get_fabric_token())
    assert calls == [1]


@pytest.mark.parametrize("failure", [429, 500, 503, "connection"])
def test_pilot_obo_disables_http_retries(monkeypatch, signing_key, authenticators, failure):
    from api.fabric_iq_auth import _RedactedOnBehalfOfCredential

    identity_options = []
    requests = []

    class Identity:
        def __init__(self, **kwargs):
            identity_options.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, _scope):
            return SimpleNamespace(token="synthetic-federated-client-assertion")

    class Response(AsyncHttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = failure
            self.headers = {"content-type": "application/json"}
            self.content_type = "application/json"

        def body(self):
            return b'{"error":"temporarily_unavailable"}'

    class Transport(AsyncHttpTransport):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            await self.close()

        async def open(self):
            pass

        async def close(self):
            pass

        async def send(self, request, **_kwargs):
            requests.append(request.method)
            if failure == "connection":
                raise ServiceRequestError("synthetic connection failure")
            return Response(request)

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: _RedactedOnBehalfOfCredential(
            **kwargs, transport=Transport(), retry_backoff_factor=0
        ),
    )
    delegation = create_dedicated_fabric_user_delegation(
        **_request(signing_key, authenticators), single_attempt=True
    )
    with pytest.raises(FabricDelegationUnavailable):
        asyncio.run(delegation.get_fabric_token())
    assert identity_options == [{"client_id": IDENTITY, "retry_total": 0}]
    assert requests == ["POST"]


@pytest.mark.parametrize("stage", ["identity", "obo"])
@pytest.mark.parametrize("expire_at", ["policy", "transport"])
def test_pilot_credential_pipeline_stops_at_deadline(
    monkeypatch, signing_key, authenticators, stage, expire_at
):
    from api.fabric_iq_auth import _RedactedOnBehalfOfCredential

    requests = []
    checks = []

    def before_network():
        checks.append(1)
        return expire_at == "transport" and len(checks) == 1

    class Transport(AsyncHttpTransport):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            await self.close()

        async def open(self):
            pass

        async def close(self):
            pass

        async def send(self, request, **_kwargs):
            requests.append(request.method)
            raise AssertionError("The deadline guard must precede network transport")

    class Identity:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, _scope):
            return SimpleNamespace(token="synthetic-federated-client-assertion")

    monkeypatch.setattr("api.fabric_iq_auth.AioHttpTransport", Transport)
    if stage == "identity":
        monkeypatch.setenv("IDENTITY_ENDPOINT", "http://127.0.0.1:1234/identity")
        monkeypatch.setenv("IDENTITY_HEADER", "synthetic-identity-header")
        monkeypatch.setattr(
            "api.fabric_iq_auth.ManagedIdentityCredential",
            lambda **kwargs: ManagedIdentityCredential(**kwargs),
        )
    else:
        monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: _RedactedOnBehalfOfCredential(**kwargs),
    )
    delegation = create_dedicated_fabric_user_delegation(
        **_request(signing_key, authenticators),
        single_attempt=True,
        before_network=before_network,
    )
    with pytest.raises(FabricDelegationUnavailable):
        asyncio.run(delegation.get_fabric_token())
    assert not requests
    assert len(checks) == (1 if expire_at == "policy" else 2)


def test_unreviewed_obo_sdk_version_fails_closed(monkeypatch):
    from api.fabric_iq_auth import _RedactedOnBehalfOfCredential

    monkeypatch.setattr("api.fabric_iq_auth.version", lambda _: "0.0.0")
    with pytest.raises(FabricDelegationUnavailable):
        _RedactedOnBehalfOfCredential()






























