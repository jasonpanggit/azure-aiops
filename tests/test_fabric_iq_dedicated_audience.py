from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from urllib.parse import urlparse

import jwt
import pytest
from azure.core.pipeline.transport import AsyncHttpResponse, AsyncHttpTransport
from azure.identity.aio import OnBehalfOfCredential
from cryptography.hazmat.primitives.asymmetric import rsa

from api.auth import EntraJwtAuthenticator
from api.fabric_iq_auth import (
    FABRIC_TOKEN_SCOPE,
    FEDERATED_ASSERTION_SCOPE,
    OBO_AUDIENCE_ENV,
    OBO_CLIENTS_ENV,
    OBO_IDENTITY_ENV,
    OBO_SCOPE_ENV,
    FabricDelegationDenied,
    FabricDelegationUnavailable,
    create_dedicated_fabric_user_delegation,
    create_fabric_user_delegation,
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


def test_dedicated_assertion_is_used_by_the_installed_obo_sdk(
    monkeypatch, signing_key, authenticators
):
    request = _request(
        signing_key,
        authenticators,
        dedicated_claims={"preferred_username": "different-alias@example.test"},
    )
    captured_requests = []
    identity_scopes = []

    class Identity:
        def __init__(self, *, client_id):
            assert client_id == IDENTITY

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, scope):
            identity_scopes.append(scope)
            return SimpleNamespace(token="synthetic-federated-client-assertion")

    class Response(AsyncHttpResponse):
        def __init__(self, original_request):
            super().__init__(original_request, None)
            self.status_code = 200
            self.headers = {"content-type": "application/json"}
            self.content_type = "application/json"
            self._body = json.dumps(
                {"access_token": "synthetic-fabric-user-token", "expires_in": 3600}
            ).encode()

        def body(self):
            return self._body

    class Transport(AsyncHttpTransport):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            await self.close()

        async def open(self):
            pass

        async def close(self):
            pass

        async def send(self, original_request, **_kwargs):
            captured_requests.append((original_request.url, dict(original_request.body)))
            return Response(original_request)

    transport = Transport()
    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: OnBehalfOfCredential(**kwargs, transport=transport),
    )

    delegation = create_dedicated_fabric_user_delegation(**request)
    assert delegation.audit_identity.tenant_id == TENANT
    assert delegation.audit_identity.object_id == USER
    assert delegation.audit_identity.principal_subject == "reader@example.test"
    assert request["dedicated_user_assertion"] not in repr(delegation)
    assert asyncio.run(delegation.get_fabric_token()) == "synthetic-fabric-user-token"
    assert identity_scopes == [FEDERATED_ASSERTION_SCOPE]
    assert len(captured_requests) == 1
    url, body = captured_requests[0]
    assert urlparse(url).hostname == "login.microsoftonline.com"
    assert urlparse(url).path == f"/{TENANT}/oauth2/v2.0/token"
    assert body["client_id"] == DEDICATED_API
    assert body["assertion"] == request["dedicated_user_assertion"]
    assert body["assertion"] != request["headers"]["authorization"].split(" ", 1)[1]
    assert body["client_assertion"] == "synthetic-federated-client-assertion"
    assert body["scope"] == FABRIC_TOKEN_SCOPE
    assert body["requested_token_use"] == "on_behalf_of"
    with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
        asyncio.run(delegation.get_fabric_token())


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": API},
        {"aud": OTHER},
        {"aud": [DEDICATED_API, API]},
        {"iss": f"https://login.microsoftonline.com/{OTHER}/v2.0"},
        {"exp": 1},
        {"scp": ""},
        {"scp": "data_agent_access_extra"},
        {"idtyp": "app"},
        {"oid": OTHER},
        {"oid": "not-a-guid"},
        {"oid": "00000000-0000-0000-0000-000000000000"},
        {"tid": OTHER},
        {"tid": None},
        {"aud": [API, DEDICATED_API]},
        {"azp": OTHER},
        {"azp": None},
        {"azp": "not-a-guid"},
    ],
)
def test_dedicated_assertion_must_match_user_tenant_client_and_scope(
    signing_key, authenticators, claims
):
    request = _request(signing_key, authenticators, dedicated_claims=claims)
    with pytest.raises(FabricDelegationDenied, match="did not match") as error:
        create_dedicated_fabric_user_delegation(**request)
    assert request["dedicated_user_assertion"] not in str(error.value)
    assert request["headers"]["authorization"] not in str(error.value)


@pytest.mark.parametrize(
    "claims",
    [
        {"tid": OTHER},
        {"tid": None},
        {"azp": OTHER},
        {"azp": None},
        {"azp": "not-a-guid"},
    ],
)
def test_original_assertion_must_bind_the_same_tenant_and_client(
    signing_key, authenticators, claims
):
    request = _request(signing_key, authenticators, primary_claims=claims)
    with pytest.raises(FabricDelegationDenied, match="did not match"):
        create_dedicated_fabric_user_delegation(**request)


def test_forged_dedicated_assertion_is_denied(signing_key, authenticators):
    request = _request(signing_key, authenticators)
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    request["dedicated_user_assertion"] = _token(
        attacker_key, audience=DEDICATED_API, scope=DEDICATED_SCOPE
    )
    with pytest.raises(FabricDelegationDenied, match="did not match"):
        create_dedicated_fabric_user_delegation(**request)


def test_stale_audience_validation_cannot_change_the_obo_client(
    signing_key, authenticators
):
    request = _request(signing_key, authenticators, dedicated_claims={"aud": API})
    request["dedicated_authenticator"].valid_audiences = {API}
    with pytest.raises(FabricDelegationDenied, match="did not match"):
        create_dedicated_fabric_user_delegation(**request)


def test_app_id_uri_audiences_are_accepted(signing_key, authenticators):
    request = _request(
        signing_key,
        authenticators,
        primary_claims={"aud": f"api://{API}"},
        dedicated_claims={"aud": f"api://{DEDICATED_API}"},
    )
    delegation = create_dedicated_fabric_user_delegation(**request)
    delegation.close()


def test_matching_but_unapproved_oauth_client_is_denied(signing_key, authenticators):
    request = _request(
        signing_key, authenticators, primary_claims={"azp": OTHER}, dedicated_claims={"azp": OTHER}
    )
    with pytest.raises(FabricDelegationDenied, match="did not match"):
        create_dedicated_fabric_user_delegation(**request)


@pytest.mark.parametrize("approved", [(), ("not-a-guid",), (CLIENT,) * 33, [CLIENT]])
def test_oauth_client_allowlist_must_be_server_configured(
    signing_key, authenticators, approved
):
    request = _request(signing_key, authenticators)
    request["approved_oauth_clients"] = approved
    with pytest.raises(FabricDelegationUnavailable, match="Approved OAuth clients"):
        create_dedicated_fabric_user_delegation(**request)


def test_approved_oauth_client_ids_are_normalized(signing_key, authenticators):
    request = _request(signing_key, authenticators)
    request["approved_oauth_clients"] = (CLIENT.upper(),)
    delegation = create_dedicated_fabric_user_delegation(**request)
    delegation.close()
    with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
        asyncio.run(delegation.get_fabric_token())


@pytest.mark.parametrize("assertion", [None, "", " ", "a" * 32_769])
def test_missing_or_unbounded_dedicated_assertion_never_falls_back(
    signing_key, authenticators, assertion
):
    request = _request(signing_key, authenticators)
    request["dedicated_user_assertion"] = assertion
    with pytest.raises(FabricDelegationDenied, match="did not match"):
        create_dedicated_fabric_user_delegation(**request)


@pytest.mark.parametrize("kind", ["missing", "same-audience", "other-tenant", "no-scope"])
def test_dedicated_server_configuration_must_be_separate_and_complete(
    signing_key, authenticators, kind
):
    request = _request(signing_key, authenticators)
    if kind == "missing":
        request["dedicated_authenticator"] = None
    elif kind == "same-audience":
        request["dedicated_authenticator"] = _authenticator(
            signing_key, audience=API, scope=DEDICATED_SCOPE
        )
    elif kind == "other-tenant":
        request["dedicated_authenticator"] = _authenticator(
            signing_key, audience=DEDICATED_API, tenant=OTHER, scope=DEDICATED_SCOPE
        )
    else:
        request["dedicated_authenticator"] = _authenticator(
            signing_key, audience=DEDICATED_API, scope=""
        )
    with pytest.raises(FabricDelegationUnavailable, match="not configured"):
        create_dedicated_fabric_user_delegation(**request)


def test_restricted_application_scope_cannot_use_dedicated_audience(
    signing_key, authenticators
):
    request = _request(signing_key, authenticators)
    request["effective_scope"] = Scope({"subscription": ["sub-a"]})
    with pytest.raises(FabricDelegationDenied, match="source isolation"):
        create_dedicated_fabric_user_delegation(**request)


@pytest.mark.parametrize(
    "updates",
    [
        {OBO_AUDIENCE_ENV: ""},
        {OBO_SCOPE_ENV: ""},
        {OBO_CLIENTS_ENV: ""},
        {OBO_AUDIENCE_ENV: f"api://{OTHER}"},
        {OBO_AUDIENCE_ENV: f"api://{API}"},
        {OBO_AUDIENCE_ENV: f"API://{DEDICATED_API}"},
        {OBO_SCOPE_ENV: f"api://{DEDICATED_API}/other_scope"},
        {OBO_SCOPE_ENV: f"api://{OTHER}/{DEDICATED_SCOPE}"},
        {OBO_CLIENTS_ENV: json.dumps([OTHER])},
        {OBO_CLIENTS_ENV: json.dumps([CLIENT, CLIENT.upper()])},
        {OBO_CLIENTS_ENV: json.dumps([DEDICATED_API])},
        {OBO_CLIENTS_ENV: "[]"},
        {OBO_CLIENTS_ENV: '{"client": "not-a-list"}'},
        {OBO_CLIENTS_ENV: "[NaN]"},
        {OBO_CLIENTS_ENV: "x" * 2049},
    ],
)
def test_dedicated_delegation_must_match_complete_server_configuration(
    signing_key, authenticators, updates
):
    request = _request(signing_key, authenticators)
    request["environment"] = {**ENVIRONMENT, **updates}
    with pytest.raises(FabricDelegationUnavailable, match="not configured"):
        create_dedicated_fabric_user_delegation(**request)


def test_dedicated_delegation_requires_server_configuration(signing_key, authenticators):
    request = _request(signing_key, authenticators)
    request["environment"] = {
        OBO_IDENTITY_ENV: IDENTITY,
        "AZURE_CLIENT_ID": SHARED_IDENTITY,
    }
    with pytest.raises(FabricDelegationUnavailable, match="not configured"):
        create_dedicated_fabric_user_delegation(**request)


@pytest.mark.parametrize("partial", [False, True])
def test_dedicated_configuration_never_falls_back_to_primary(
    signing_key, authenticators, partial
):
    request = _request(signing_key, authenticators)
    environment = dict(ENVIRONMENT)
    if partial:
        environment.pop(OBO_SCOPE_ENV)
    with pytest.raises(FabricDelegationUnavailable, match="not configured"):
        create_fabric_user_delegation(
            headers=request["headers"],
            authenticator=request["authenticator"],
            principal=request["principal"],
            effective_scope=request["effective_scope"],
            environment=environment,
        )
