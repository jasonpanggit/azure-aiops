from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
from azure.core.exceptions import ClientAuthenticationError
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from api.auth import GatewayOrDirectAuthenticator, ManagedIdentityGatewayAuthenticator
from api.errors import ApiError
from api.rbac import Grant, Principal
from api.scope import Scope
from api.workload_identity import ManagedIdentityVerifier


def _grants(subject, roles):
    return (
        (Grant(role="reader", scope=Scope({"subscription": {"sub-1"}})),)
        if subject == "operator@example.com" and "reader" in roles
        else ()
    )


TENANT = "11111111-1111-4111-8111-111111111111"
AUDIENCE = "22222222-2222-4222-8222-222222222222"
CLIENT = "33333333-3333-4333-8333-333333333333"
OBJECT = "44444444-4444-4444-8444-444444444444"
RELAY_CLIENT = "55555555-5555-4555-8555-555555555555"


@pytest.fixture
def signed_workload():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = ManagedIdentityVerifier(
        tenant_id=TENANT, audience=f"api://{AUDIENCE}", client_id=CLIENT, object_id=OBJECT
    )
    for jwks in verifier.jwks.values():
        jwks.get_signing_key_from_jwt = lambda _: SimpleNamespace(key=private.public_key())

    def sign(version="2.0", **overrides):
        now = datetime.now(UTC)
        claims = {
            "ver": version,
            "iss": (
                f"https://sts.windows.net/{TENANT}/"
                if version == "1.0"
                else f"https://login.microsoftonline.com/{TENANT}/v2.0"
            ),
            "aud": f"api://{AUDIENCE}" if version == "1.0" else AUDIENCE,
            "tid": TENANT,
            "oid": OBJECT,
            "appid" if version == "1.0" else "azp": CLIENT,
            "iat": now,
            "exp": now + timedelta(minutes=5),
        }
        claims.update(overrides)
        return jwt.encode(claims, private, algorithm="RS256")

    return verifier, sign


@pytest.mark.parametrize("version", ["1.0", "2.0"])
def test_managed_identity_preserves_gateway_grants_and_ignores_scope_headers(
    signed_workload, version
):
    verifier, sign = signed_workload
    auth = ManagedIdentityGatewayAuthenticator(
        verifier=verifier, grants_resolver=_grants
    )
    principal = auth.authenticate(
        {
            "X-AIOps-Workload-Authorization": f"Bearer {sign(version)}",
            "x-ms-client-principal-name": "operator@example.com",
            "x-ms-client-principal-roles": "reader",
            "x-aiops-scope": "attacker",
        }
    )
    assert principal.subject == "operator@example.com"
    assert principal.grants[0].scope.values("subscription") == frozenset({"sub-1"})


@pytest.mark.parametrize(
    "changes",
    [
        {"tid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"},
        {"iss": "https://login.microsoftonline.com/other/v2.0"},
        {"aud": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"},
        {"aud": [AUDIENCE]},
        {"oid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"},
        {"azp": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"},
        {"appid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"},
        {"scp": "user_impersonation"},
        {"idtyp": "user"},
        {"exp": datetime.now(UTC) - timedelta(minutes=1)},
    ],
)
def test_managed_identity_rejects_untrusted_signed_tokens(signed_workload, changes):
    verifier, sign = signed_workload
    with pytest.raises(ApiError):
        verifier.verify({"x-aiops-workload-authorization": f"Bearer {sign(**changes)}"})


def test_managed_identity_rejects_forged_signature_and_missing_token(signed_workload):
    verifier, sign = signed_workload
    token = sign()
    _, payload, _ = token.split(".")
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(jwt.decode(token, options={"verify_signature": False}), other, algorithm="RS256")
    assert forged.split(".")[1] == payload
    for header in ("", "Bearer invalid", f"Bearer {forged}"):
        with pytest.raises(ApiError):
            verifier.verify({"x-aiops-workload-authorization": header})


def test_managed_identity_rejects_key_provider_failure(signed_workload):
    verifier, sign = signed_workload

    def unavailable(_):
        raise jwt.PyJWKClientConnectionError("key endpoint unavailable")

    verifier.jwks["2.0"].get_signing_key_from_jwt = unavailable
    with pytest.raises(ApiError):
        verifier.verify({"x-aiops-workload-authorization": f"Bearer {sign()}"})


def test_invalid_managed_identity_configuration_does_not_downgrade(monkeypatch):
    from api.runtime import build_authenticator

    monkeypatch.setenv("AIOPS_API_AUTH", "gateway")
    monkeypatch.setenv(
        "AIOPS_API_GATEWAY_GRANTS",
        '{"operator@example.com": [{"role": "reader", "scope": {"subscription": ["sub-1"]}}]}',
    )
    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity")
    monkeypatch.setenv("AIOPS_GATEWAY_ASSERTION", "legacy-secret-not-a-fallback")
    monkeypatch.delenv("AIOPS_WORKLOAD_TENANT_ID", raising=False)
    with pytest.raises(ValueError):
        build_authenticator()


def test_relay_invalid_managed_identity_configuration_fails_at_startup(monkeypatch):
    import mcp_server.app as mcp_app

    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity")
    monkeypatch.delenv("AIOPS_WORKLOAD_TENANT_ID", raising=False)
    with pytest.raises(ValueError), TestClient(mcp_app.app):
        pass


def test_managed_identity_gateway_never_trusts_forged_caller_headers(signed_workload):
    from api.auth import GatewayOrDirectAuthenticator

    verifier, sign = signed_workload
    gateway = ManagedIdentityGatewayAuthenticator(
        verifier=verifier, grants_resolver=_grants
    )

    class Direct:
        def authenticate(self, headers):
            return Principal(subject="direct", grants=())

    auth = GatewayOrDirectAuthenticator(gateway=gateway, direct=Direct())
    with pytest.raises(ApiError):
        auth.authenticate(
            {
                "x-aiops-workload-authorization": f"Bearer {sign(oid='wrong')}",
                "x-ms-client-principal-name": "operator@example.com",
                "x-ms-client-principal-roles": "reader",
            }
        )
    assert auth.authenticate({"authorization": "Bearer browser"}).subject == "direct"


def test_assertion_only_gateway_requests_are_rejected_without_direct_fallback(signed_workload):
    verifier, sign = signed_workload
    gateway = ManagedIdentityGatewayAuthenticator(verifier=verifier, grants_resolver=_grants)

    class Direct:
        def authenticate(self, headers):
            return Principal(subject="direct", grants=())

    auth = GatewayOrDirectAuthenticator(gateway=gateway, direct=Direct())
    base = {
        "x-ms-client-principal-name": "operator@example.com",
        "x-ms-client-principal-roles": "reader",
        "x-aiops-gateway-assertion": "legacy-secret",
        "authorization": "Bearer browser",
    }
    with pytest.raises(ApiError):
        auth.authenticate(base)
    assert auth.authenticate({**base, "x-aiops-workload-authorization": f"Bearer {sign()}"}).subject == "operator@example.com"
    assert auth.authenticate({"authorization": "Bearer browser"}).subject == "direct"


@pytest.mark.parametrize("mode", ["legacy", "transition", "unknown", ""])
def test_api_rejects_unsupported_workload_modes(monkeypatch, mode):
    from api.runtime import build_authenticator

    monkeypatch.setenv("AIOPS_API_AUTH", "gateway")
    monkeypatch.setenv("AIOPS_API_GATEWAY_GRANTS", '{"operator@example.com": [{"role": "reader"}]}')
    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", mode)
    with pytest.raises(RuntimeError, match="must be managed_identity"):
        build_authenticator()


def test_relay_uses_its_own_managed_identity_and_never_forwards_untrusted_headers(
    signed_workload, monkeypatch
):
    import mcp_server.app as mcp_app

    verifier, sign = signed_workload
    credential = SimpleNamespace(get_token=lambda scope: SimpleNamespace(token=f"relay-token:{scope}"))
    monkeypatch.delenv("AIOPS_WORKLOAD_AUTH_MODE", raising=False)
    monkeypatch.setenv("AIOPS_OPERATIONS_MCP_URL", "https://api.test/api/v1/mcp")
    monkeypatch.delenv("AIOPS_GATEWAY_ASSERTION", raising=False)
    monkeypatch.setattr(mcp_app, "_configured_managed_identity", lambda: (verifier, credential, "api://api/.default"))
    upstream = AsyncMock(return_value=httpx.Response(200, json={"result": "ok"}))
    monkeypatch.setattr(mcp_app, "_post_upstream", upstream)
    response = TestClient(mcp_app.app).post(
        "/",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "X-AIOps-Workload-Authorization": f"Bearer {sign()}",
            "Authorization": "Bearer original-not-forwarded",
            "X-AIOps-Gateway-Assertion": "not-forwarded",
            "X-MS-Client-Principal-Name": "operator@example.com",
            "X-MS-Client-Principal-Roles": "reader",
            "X-AIOps-Scope": "attacker",
        },
    )
    assert response.status_code == 200
    headers = upstream.await_args.args[2]
    assert headers == {
        "x-ms-client-principal-name": "operator@example.com",
        "x-ms-client-principal-roles": "reader",
        "x-aiops-workload-authorization": "Bearer relay-token:api://api/.default",
        "Content-Type": "application/json",
    }


def test_relay_rejects_forged_identity_without_sending_to_api(signed_workload, monkeypatch):
    import mcp_server.app as mcp_app

    verifier, sign = signed_workload
    credential = SimpleNamespace(get_token=lambda _: pytest.fail("must not acquire token"))
    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity")
    monkeypatch.setattr(mcp_app, "_configured_managed_identity", lambda: (verifier, credential, "scope"))
    upstream = AsyncMock()
    monkeypatch.setattr(mcp_app, "_post_upstream", upstream)
    response = TestClient(mcp_app.app).post(
        "/",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "X-AIOps-Workload-Authorization": f"Bearer {sign(azp='wrong')}",
            "X-MS-Client-Principal-Name": "operator@example.com",
        },
    )
    assert response.status_code == 401
    upstream.assert_not_awaited()


def test_relay_reports_token_acquisition_failure(signed_workload, monkeypatch):
    import mcp_server.app as mcp_app

    verifier, sign = signed_workload

    def failed_token(_):
        raise ClientAuthenticationError("sensitive provider details")

    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity")
    monkeypatch.setenv("AIOPS_OPERATIONS_MCP_URL", "https://api.test/api/v1/mcp")
    monkeypatch.setattr(
        mcp_app,
        "_configured_managed_identity",
        lambda: (verifier, SimpleNamespace(get_token=failed_token), "scope"),
    )
    upstream = AsyncMock()
    monkeypatch.setattr(mcp_app, "_post_upstream", upstream)
    response = TestClient(mcp_app.app).post(
        "/",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-AIOps-Workload-Authorization": f"Bearer {sign()}"},
    )
    assert response.status_code == 503
    assert "sensitive provider details" not in response.text
    upstream.assert_not_awaited()


@pytest.mark.parametrize(
    "url", ["http://api.test/api/v1/mcp", "https://:password@api.test/path", "https://[bad"]
)
def test_relay_does_not_send_managed_token_to_invalid_upstream(
    signed_workload, monkeypatch, url
):
    import mcp_server.app as mcp_app

    verifier, sign = signed_workload
    credential = SimpleNamespace(get_token=lambda _: pytest.fail("must not acquire token"))
    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity")
    monkeypatch.setenv("AIOPS_OPERATIONS_MCP_URL", url)
    monkeypatch.setattr(
        mcp_app, "_configured_managed_identity", lambda: (verifier, credential, "scope")
    )
    upstream = AsyncMock()
    monkeypatch.setattr(mcp_app, "_post_upstream", upstream)
    response = TestClient(mcp_app.app).post(
        "/",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-AIOps-Workload-Authorization": f"Bearer {sign()}"},
    )
    assert response.status_code == 503
    upstream.assert_not_awaited()


@pytest.mark.parametrize("mode", ["legacy", "transition", "unknown", ""])
def test_relay_rejects_unsupported_workload_modes_at_startup_and_request(monkeypatch, mode):
    import mcp_server.app as mcp_app

    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", mode)
    with pytest.raises(RuntimeError, match="must be managed_identity"), TestClient(mcp_app.app):
        pass
    upstream = AsyncMock()
    monkeypatch.setattr(mcp_app, "_post_upstream", upstream)
    response = TestClient(mcp_app.app).post(
        "/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-AIOps-Gateway-Assertion": "legacy-test-value"},
    )
    assert response.status_code == 503
    upstream.assert_not_awaited()


def test_relay_rejects_assertion_only_calls(signed_workload, monkeypatch):
    import mcp_server.app as mcp_app

    verifier, _ = signed_workload
    credential = SimpleNamespace(get_token=lambda _: pytest.fail("must not acquire token"))
    monkeypatch.setenv("AIOPS_WORKLOAD_AUTH_MODE", "managed_identity")
    monkeypatch.setattr(mcp_app, "_configured_managed_identity", lambda: (verifier, credential, "scope"))
    upstream = AsyncMock()
    monkeypatch.setattr(mcp_app, "_post_upstream", upstream)
    response = TestClient(mcp_app.app).post(
        "/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-AIOps-Gateway-Assertion": "legacy-test-value"},
    )
    assert response.status_code == 401
    upstream.assert_not_awaited()
