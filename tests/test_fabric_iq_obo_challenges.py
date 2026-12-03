from __future__ import annotations

import asyncio
import json
import traceback
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ClientAuthenticationError
from azure.core.pipeline.transport import (
    AsyncHttpResponse,
    AsyncHttpTransport,
    HttpRequest,
)
from azure.identity.aio import OnBehalfOfCredential
from test_data_agent_mcp_client import _arguments
from test_fabric_iq_auth import (
    TENANT,
    _delegation,
    _headers,
    authenticator,  # noqa: F401
    signing_key,  # noqa: F401
)
from test_fabric_iq_dedicated_audience import (
    API,
    DEDICATED_API,
    DEDICATED_SCOPE,
    _authenticator,
    _request,
)

from api.fabric_iq_auth import (
    FabricDelegationInteractionRequired,
    FabricDelegationUnavailable,
    _obo_interaction_claims,
    create_dedicated_fabric_user_delegation,
)
from fabric.data_agent_mcp_client import DataAgentMcpUnavailable, query_data_agent

TOKEN_URL = f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
CLAIMS = {"access_token": {"polids": {"essential": True, "values": ["policy-id"]}}}


class _Response(AsyncHttpResponse):
    def __init__(self, request, *, status=400, body=""):
        super().__init__(request, None)
        self.status_code = status
        self.headers = {"content-type": "application/json"}
        self.content_type = "application/json"
        self._body = body.encode()

    def body(self):
        return self._body


def _error(body, *, status=400, method="POST", url=TOKEN_URL):
    response = _Response(HttpRequest(method, url), status=status, body=body)
    return ClientAuthenticationError(message="synthetic provider message", response=response)


def _body(claims=None, *, error="interaction_required", **extra):
    return json.dumps(
        {
            "error": error,
            "claims": json.dumps(CLAIMS) if claims is None else claims,
            **extra,
        }
    )


@pytest.mark.parametrize("status", [400, 401])
def test_obo_claims_are_extracted_only_as_a_bounded_access_token_request(status):
    error = _error(_body(error_description="private diagnostic"), status=status)
    claims = _obo_interaction_claims(error, tenant_id=TENANT)

    assert claims == json.dumps(CLAIMS, separators=(",", ":"))
    assert "private diagnostic" not in claims


@pytest.mark.parametrize(
    ("body", "status", "method", "url"),
    [
        (_body(), 403, "POST", TOKEN_URL),
        (_body(), 200, "POST", TOKEN_URL),
        (_body(), 400, "GET", TOKEN_URL),
        (_body(), 400, "POST", TOKEN_URL.replace("https:", "http:")),
        (_body(), 400, "POST", TOKEN_URL.replace("login.microsoftonline.com", "evil.test")),
        (_body(), 400, "POST", TOKEN_URL.replace(TENANT, "11111111-1111-4111-8111-111111111111")),
        (_body(), 400, "POST", TOKEN_URL + "?extra=1"),
        (_body(error="invalid_grant"), 400, "POST", TOKEN_URL),
        (json.dumps({"error": "interaction_required", "claims": None}), 400, "POST", TOKEN_URL),
        ("not json", 400, "POST", TOKEN_URL),
        ('{"error":"interaction_required","error":"invalid_grant","claims":"{}"}', 400, "POST", TOKEN_URL),
        (_body(claims=""), 400, "POST", TOKEN_URL),
        (_body(claims="not json"), 400, "POST", TOKEN_URL),
        (_body(claims="[]"), 400, "POST", TOKEN_URL),
        (_body(claims='{"access_token":{}}'), 400, "POST", TOKEN_URL),
        (_body(claims='{"access_token":[]}'), 400, "POST", TOKEN_URL),
        (_body(claims='{"id_token":{"auth_time":null}}'), 400, "POST", TOKEN_URL),
        (_body(claims='{"access_token":{"x":null},"id_token":{}}'), 400, "POST", TOKEN_URL),
        (_body(claims='{"access_token":{"x":null,"x":null}}'), 400, "POST", TOKEN_URL),
        (_body(claims='{"access_token":{"x":NaN}}'), 400, "POST", TOKEN_URL),
        (_body(claims='{"access_token":{"x":1e999}}'), 400, "POST", TOKEN_URL),
    ],
)
def test_untrusted_or_malformed_responses_do_not_produce_claims(body, status, method, url):
    assert _obo_interaction_claims(
        _error(body, status=status, method=method, url=url), tenant_id=TENANT
    ) is None


def test_missing_response_and_excessive_or_recursive_claims_fail_closed():
    assert _obo_interaction_claims(
        ClientAuthenticationError(message="private diagnostic"), tenant_id=TENANT
    ) is None

    prefix = '{"access_token":{"x":{"value":"'
    suffix = '"}}}'
    at_limit = prefix + "x" * (4096 - len(prefix) - len(suffix)) + suffix
    assert len(at_limit.encode()) == 4096
    assert _obo_interaction_claims(_error(_body(at_limit)), tenant_id=TENANT) == at_limit
    assert _obo_interaction_claims(
        _error(_body(at_limit.replace('"value":"', '"value":"x'))), tenant_id=TENANT
    ) is None
    assert _obo_interaction_claims(
        _error(_body(error_description="x" * 16_384)), tenant_id=TENANT
    ) is None
    recursive = '{"access_token":{"x":' + "[" * 1100 + "null" + "]" * 1100 + "}}"
    assert _obo_interaction_claims(_error(_body(recursive)), tenant_id=TENANT) is None


def test_error_body_and_normalized_claims_obey_exact_byte_limits():
    base = _body(error_description="")
    padding = "x" * (16_384 - len(base.encode()))
    bounded = base.replace('"error_description": ""', f'"error_description": "{padding}"')
    assert len(bounded.encode()) == 16_384
    expected = json.dumps(CLAIMS, separators=(",", ":"))
    assert _obo_interaction_claims(_error(bounded), tenant_id=TENANT) == expected
    oversized = bounded.replace(padding, padding + "x")
    assert len(oversized.encode()) == 16_385
    assert _obo_interaction_claims(_error(oversized), tenant_id=TENANT) is None

    unicode_claims = json.dumps(
        {"access_token": {"x": {"value": "\u00e9" * 1000}}}, ensure_ascii=False
    )
    assert len(unicode_claims.encode()) < 4096
    assert _obo_interaction_claims(_error(_body(unicode_claims)), tenant_id=TENANT) is None


def test_installed_obo_sdk_preserves_claims_without_exposing_its_response(
    monkeypatch, request
):
    closed = []
    requests = []
    key = request.getfixturevalue("signing_key")
    direct = request.getfixturevalue("authenticator")
    headers = _headers(key)
    user_assertion = headers["authorization"].split(" ", 1)[1]

    class Identity:
        def __init__(self, *, client_id):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            closed.append("identity")

        async def get_token(self, _scope):
            return SimpleNamespace(token="synthetic-private-client-assertion")

    class Transport(AsyncHttpTransport):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            await self.close()

        async def open(self):
            pass

        async def close(self):
            closed.append("obo")

        async def send(self, request, **_kwargs):
            requests.append((request.url, dict(request.body)))
            return _Response(
                request,
                body=_body(error_description="synthetic-private-provider-description"),
            )

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: OnBehalfOfCredential(**kwargs, transport=Transport()),
    )
    delegation = _delegation(direct, headers)
    with pytest.raises(FabricDelegationInteractionRequired) as caught:
        asyncio.run(delegation.get_fabric_token())

    error = caught.value
    assert isinstance(error, FabricDelegationUnavailable)
    assert error.claims == json.dumps(CLAIMS, separators=(",", ":"))
    assert error.__context__ is None
    assert not hasattr(error, "response")
    formatted = "".join(traceback.format_exception(error)) + repr(error)
    for private in (
        user_assertion,
        "synthetic-private-client-assertion",
        "synthetic-private-provider-description",
        "policy-id",
    ):
        assert private not in formatted
    assert closed == ["identity", "obo"]
    assert len(requests) == 1
    assert requests[0][0] == TOKEN_URL
    assert requests[0][1]["assertion"] == user_assertion
    with pytest.raises(FabricDelegationUnavailable, match="no longer available"):
        asyncio.run(delegation.get_fabric_token())

    for name in (
        "FABRIC_WORKSPACE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    client_creations = []

    def unexpected_client(*_args, **_kwargs):
        client_creations.append(True)
        raise AssertionError("MCP must not be contacted without a delegated token")

    monkeypatch.setattr(
        "fabric.data_agent_mcp_client.httpx.AsyncClient", unexpected_client
    )
    with pytest.raises(DataAgentMcpUnavailable, match="user delegation is unavailable") as caught:
        asyncio.run(query_data_agent(**_arguments(_delegation(direct, headers))))
    assert caught.value.__context__ is None
    assert not hasattr(caught.value, "claims")
    assert "policy-id" not in "".join(traceback.format_exception(caught.value))
    assert client_creations == []
    assert closed == ["identity", "obo", "identity", "obo"]
    assert len(requests) == 2

    authenticators = (
        _authenticator(key, audience=API),
        _authenticator(key, audience=DEDICATED_API, scope=DEDICATED_SCOPE),
    )
    dedicated_request = _request(key, authenticators)
    dedicated_delegation = create_dedicated_fabric_user_delegation(**dedicated_request)
    with pytest.raises(FabricDelegationInteractionRequired) as caught:
        asyncio.run(dedicated_delegation.get_fabric_token())
    assert caught.value.claims == json.dumps(CLAIMS, separators=(",", ":"))
    assert caught.value.__context__ is None
    assert requests[2][1]["client_id"] == DEDICATED_API
    assert requests[2][1]["assertion"] == dedicated_request["dedicated_user_assertion"]
    assert requests[2][1]["assertion"] != (
        dedicated_request["headers"]["authorization"].split(" ", 1)[1]
    )


def test_managed_identity_errors_cannot_become_user_claims(
    monkeypatch, request
):
    key = request.getfixturevalue("signing_key")
    direct = request.getfixturevalue("authenticator")

    class Identity:
        def __init__(self, *, client_id):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, _scope):
            raise _error(_body())

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    delegation = _delegation(direct, _headers(key))
    with pytest.raises(FabricDelegationUnavailable, match="user delegation failed") as caught:
        asyncio.run(delegation.get_fabric_token())
    assert type(caught.value) is FabricDelegationUnavailable
    assert caught.value.__context__ is None
