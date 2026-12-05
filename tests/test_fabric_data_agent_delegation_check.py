from __future__ import annotations

import asyncio
import base64
import json
import logging
from threading import BoundedSemaphore, Event
from types import SimpleNamespace

import httpx
import pytest
from azure.core.pipeline.transport import AsyncHttpTransport
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from test_fabric_iq_dedicated_audience import (
    API,
    DEDICATED_API,
    DEDICATED_SCOPE,
    ENVIRONMENT,
    OTHER,
    TENANT,
    USER,
    _authenticator,
    _token,
)
from test_fabric_iq_obo_challenges import CLAIMS, _body, _error, _Response

from api.app import create_app
from api.auth import (
    GatewayOrDirectAuthenticator,
    ManagedIdentityGatewayAuthenticator,
    StaticTokenAuthenticator,
)
from api.dependencies import ApiContext
from api.fabric_iq_auth import OnBehalfOfCredential
from api.rbac import Authorizer, Grant, Principal
from api.routers import fabric_data_agent
from api.scope import Scope
from api.telemetry import ApiTelemetry
from onboarding.service import SubscriptionOnboardingService

PATH = "/api/v1/fabric-data-agent/delegation-check"
FLAG = "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK"
HEADER = "X-AIops-Data-Agent-Authorization"


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def exchange(monkeypatch):
    state = {"calls": [], "closed": [], "outcome": "ok"}

    class Identity:
        def __init__(self, *, client_id):
            state["calls"].append(("identity", client_id))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            state["closed"].append("identity")

        async def get_token(self, scope):
            state["calls"].append(("identity_scope", scope))
            return SimpleNamespace(token="synthetic-private-client-assertion")

    class Obo:
        def __init__(self, *, tenant_id, client_id, user_assertion, client_assertion_func):
            state["calls"].append(
                ("obo", tenant_id, client_id, user_assertion, client_assertion_func())
            )

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            state["closed"].append("obo")

        async def get_token(self, scope):
            state["calls"].append(("fabric_scope", scope))
            if state["outcome"] == "challenge":
                raise _error(_body(error_description="synthetic-private-provider-description"))
            if state["outcome"] == "failure":
                raise _error(_body(error="invalid_grant"))
            if state["outcome"] == "timeout":
                await asyncio.sleep(10)
            if state["outcome"] == "hold":
                state["started"] += 1
                await state["release"].wait()
            return SimpleNamespace(token="synthetic-private-fabric-token")

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", Obo)
    return state


@pytest.fixture
def app_client(tmp_path, monkeypatch, signing_key):
    for key, value in ENVIRONMENT.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(FLAG, "true")
    auth = _authenticator(signing_key, audience=API)
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=auth,
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
    )
    return TestClient(create_app(context), raise_server_exceptions=False), auth


def _headers(signing_key, *, primary=None, dedicated=None):
    primary_token = _token(
        signing_key, audience=API, scope="access_as_user", **(primary or {})
    )
    dedicated_token = _token(
        signing_key, audience=DEDICATED_API, scope=DEDICATED_SCOPE, **(dedicated or {})
    )
    return {
        "Authorization": f"Bearer {primary_token}",
        HEADER: f"Bearer {dedicated_token}",
        "Origin": "http://localhost:3000",
    }


def test_default_off_never_constructs_an_exchange(
    app_client, signing_key, exchange, monkeypatch
):
    monkeypatch.delenv(FLAG)
    response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert exchange["calls"] == []


def test_early_authentication_and_method_errors_are_never_cached(
    app_client, signing_key, exchange
):
    headers = _headers(signing_key)
    headers.pop("Authorization")
    unauthorized = app_client[0].post(PATH, headers=headers)
    unsupported_method = app_client[0].get(PATH)
    redirected = app_client[0].post(
        f"{PATH}/", headers=headers, follow_redirects=False
    )
    assert unauthorized.status_code == 401
    assert unsupported_method.status_code == 405
    assert redirected.status_code == 307
    assert unauthorized.headers["cache-control"] == "no-store"
    assert unsupported_method.headers["cache-control"] == "no-store"
    assert redirected.headers["cache-control"] == "no-store"
    assert exchange["calls"] == []


def test_unhandled_failure_is_never_cached(app_client, signing_key, monkeypatch):
    def fail(**_kwargs):
        raise RuntimeError("synthetic private failure")

    monkeypatch.setattr(
        "api.routers.fabric_data_agent.create_configured_dedicated_fabric_user_delegation",
        fail,
    )
    response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert "synthetic private failure" not in response.text


@pytest.mark.parametrize("error_type", [ValueError, TypeError, PermissionError])
def test_unexpected_domain_failures_do_not_expose_provider_text(
    app_client, signing_key, monkeypatch, caplog, error_type
):
    def fail(**_kwargs):
        raise error_type("synthetic private provider detail")

    monkeypatch.setattr(
        "api.routers.fabric_data_agent.create_configured_dedicated_fabric_user_delegation",
        fail,
    )
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert "synthetic private provider detail" not in response.text
    assert "synthetic private provider detail" not in caplog.text


def test_openapi_documents_the_dedicated_assertion_and_claims_header(app_client):
    schema = app_client[0].get("/openapi.json").json()
    operation = schema["paths"][PATH]["post"]
    header = next(
        parameter
        for parameter in operation["parameters"]
        if parameter["name"] == HEADER
    )
    assert header["in"] == "header"
    assert header["required"] is True
    assert "WWW-Authenticate" in operation["responses"]["401"]["headers"]
    assert operation["responses"]["401"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("/ErrorModel")


def test_invalid_flag_is_explicitly_unavailable(app_client, signing_key, exchange, monkeypatch):
    monkeypatch.setenv(FLAG, "not-a-boolean")
    response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 503
    assert exchange["calls"] == []


def test_success_exchanges_only_the_dedicated_user_assertion_and_discards_the_token(
    app_client, signing_key, exchange, caplog
):
    headers = _headers(signing_key, dedicated={"xms_cc": ["cp1"]})
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(PATH, headers=headers)
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    obo = next(call for call in exchange["calls"] if call[0] == "obo")
    assert obo[1:3] == (TENANT, DEDICATED_API)
    assert obo[3] == headers[HEADER].split(" ", 1)[1]
    assert obo[3] != headers["Authorization"].split(" ", 1)[1]
    assert exchange["closed"] == ["identity", "obo"]
    for secret in (
        headers[HEADER],
        headers["Authorization"],
        "synthetic-private-client-assertion",
        "synthetic-private-fabric-token",
    ):
        assert secret not in caplog.text
        assert secret not in str(response.headers)


@pytest.mark.parametrize(
    "dedicated",
    [
        {"oid": OTHER},
        {"tid": OTHER},
        {"azp": OTHER},
        {"aud": API},
        {"scp": ""},
        {"idtyp": "app"},
    ],
)
def test_mismatched_dedicated_assertions_are_denied_without_exchange(
    app_client, signing_key, exchange, dedicated
):
    response = app_client[0].post(PATH, headers=_headers(signing_key, dedicated=dedicated))
    assert response.status_code == 403
    assert exchange["calls"] == []


@pytest.mark.parametrize("value", ["", "Basic abc", "Bearer a b", "Bearer " + "a" * 32769])
def test_missing_or_malformed_dedicated_header_is_denied(
    app_client, signing_key, exchange, value
):
    headers = _headers(signing_key)
    headers[HEADER] = value
    response = app_client[0].post(PATH, headers=headers)
    assert response.status_code == 403
    assert exchange["calls"] == []


def test_duplicate_dedicated_headers_are_denied(app_client, signing_key, exchange):
    headers = list(_headers(signing_key).items())
    headers.append((HEADER, headers[1][1]))
    response = app_client[0].post(PATH, headers=headers)
    assert response.status_code == 403
    assert exchange["calls"] == []


def test_local_object_id_grants_are_required(app_client, signing_key, exchange):
    client, auth = app_client
    auth.grants_resolver = lambda subject, _roles: (
        (Grant("reader"),) if subject != USER else ()
    )
    response = client.post(PATH, headers=_headers(signing_key))
    assert response.status_code == 403
    assert exchange["calls"] == []


def test_static_and_gateway_requests_never_exchange_user_assertions(
    app_client, signing_key, exchange
):
    client, direct = app_client
    principal = Principal(subject="reader@example.test", grants=(Grant("reader"),))
    client.app.state.context.authenticator = StaticTokenAuthenticator(
        {"static-test-token-1234567890": principal}
    )
    headers = _headers(signing_key)
    headers["Authorization"] = "Bearer static-test-token-1234567890"
    assert client.post(PATH, headers=headers).status_code == 403

    gateway = ManagedIdentityGatewayAuthenticator(
        verifier=SimpleNamespace(verify=lambda _headers: None),
        grants_resolver=lambda _subject, _roles: (Grant("reader"),),
    )
    client.app.state.context.authenticator = GatewayOrDirectAuthenticator(
        gateway=gateway, direct=direct
    )
    headers = _headers(signing_key)
    headers["X-AIOps-Workload-Authorization"] = "Bearer synthetic-workload-token"
    headers["X-MS-Client-Principal-Name"] = "reader@example.test"
    assert client.post(PATH, headers=headers).status_code == 403
    assert exchange["calls"] == []


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AIOPS_DATA_AGENT_OBO_AUDIENCE", ""),
        ("AIOPS_DATA_AGENT_OBO_SCOPE", ""),
        ("AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS", "[]"),
        ("AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", ""),
    ],
)
def test_missing_dedicated_server_configuration_fails_without_primary_fallback(
    app_client, signing_key, exchange, monkeypatch, name, value
):
    monkeypatch.setenv(name, value)
    response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 503
    assert exchange["calls"] == []


def test_restricted_effective_scope_is_denied(app_client, signing_key, exchange):
    client, auth = app_client
    auth.grants_resolver = lambda _subject, _roles: (
        Grant("reader", Scope.from_mapping({"subscription": ["subscription-a"]})),
    )
    response = client.post(PATH, headers=_headers(signing_key))
    assert response.status_code == 403
    assert exchange["calls"] == []


def test_dedicated_client_must_be_in_the_server_allowlist(
    app_client, signing_key, exchange, monkeypatch
):
    monkeypatch.setenv("AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS", json.dumps([OTHER]))
    response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 403
    assert exchange["calls"] == []


@pytest.mark.parametrize("capabilities", [None, [], ["other"], "cp1", ["cp1", 1]])
def test_challenge_is_not_forwarded_without_valid_dedicated_capability(
    app_client, signing_key, exchange, capabilities
):
    exchange["outcome"] = "challenge"
    response = app_client[0].post(
        PATH,
        headers=_headers(
            signing_key,
            primary={"xms_cc": ["cp1"]},
            dedicated={"xms_cc": capabilities},
        ),
    )
    assert response.status_code == 503
    assert "www-authenticate" not in response.headers
    assert "policy-id" not in response.text


def test_valid_challenge_is_scoped_to_the_tenant_and_exposed_to_the_browser(
    app_client, signing_key, exchange, caplog
):
    exchange["outcome"] = "challenge"
    headers = _headers(signing_key, dedicated={"xms_cc": ["CP1"]})
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(PATH, headers=headers)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    header = response.headers["www-authenticate"]
    prefix = (
        f'Bearer realm="{TENANT}", '
        f'authorization_uri="https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/authorize", '
        'error="insufficient_claims", claims="'
    )
    assert header.startswith(prefix) and header.endswith('"')
    assert json.loads(base64.b64decode(header[len(prefix) : -1], validate=True)) == CLAIMS
    assert "www-authenticate" in response.headers["access-control-expose-headers"].casefold()
    assert "policy-id" not in response.text
    assert "policy-id" not in caplog.text
    assert headers[HEADER] not in caplog.text


def test_exchange_errors_and_timeout_are_generic_and_close_credentials(
    app_client, signing_key, exchange, monkeypatch
):
    monkeypatch.setattr("api.routers.fabric_data_agent._TIMEOUT_SECONDS", 0.01)
    for outcome in ("failure", "timeout"):
        exchange["outcome"] = outcome
        response = app_client[0].post(PATH, headers=_headers(signing_key))
        assert response.status_code == 503
        assert "policy-id" not in response.text
        assert "synthetic-private" not in response.text
    assert exchange["closed"] == ["identity", "obo", "identity", "obo"]
    exchange["outcome"] = "ok"
    assert app_client[0].post(PATH, headers=_headers(signing_key)).status_code == 204


def test_full_exchange_limit_discards_the_assertion_without_starting_obo(
    app_client, signing_key, exchange, monkeypatch
):
    slots = BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    monkeypatch.setattr("api.routers.fabric_data_agent._EXCHANGE_SLOTS", slots)
    try:
        response = app_client[0].post(PATH, headers=_headers(signing_key))
        assert response.status_code == 503
        assert exchange["calls"] == []
    finally:
        slots.release()
    assert app_client[0].post(PATH, headers=_headers(signing_key)).status_code == 204


@pytest.mark.parametrize("name", ["_VALIDATION_SLOTS", "_EXCHANGE_SLOTS"])
def test_default_process_limits_are_exactly_four(name):
    slots = getattr(fabric_data_agent, name)
    acquired = 0
    try:
        for _ in range(4):
            assert slots.acquire(blocking=False)
            acquired += 1
        assert not slots.acquire(blocking=False)
    finally:
        for _ in range(acquired):
            slots.release()


def test_concurrent_exchanges_are_bounded_without_queueing(
    app_client, signing_key, exchange, monkeypatch
):
    monkeypatch.setattr(
        "api.routers.fabric_data_agent._EXCHANGE_SLOTS", BoundedSemaphore(2)
    )

    async def exercise():
        exchange["outcome"] = "hold"
        exchange["started"] = 0
        exchange["release"] = asyncio.Event()
        transport = httpx.ASGITransport(app=app_client[0].app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://api.example.test"
        ) as client:
            tasks = [
                asyncio.create_task(client.post(PATH, headers=_headers(signing_key)))
                for _ in range(2)
            ]
            try:
                async with asyncio.timeout(10):
                    while exchange["started"] < 2:
                        await asyncio.sleep(0.01)
                rejected = await client.post(PATH, headers=_headers(signing_key))
                assert rejected.status_code == 503
                assert exchange["started"] == 2
            finally:
                exchange["release"].set()
                completed = await asyncio.gather(*tasks)
            assert [response.status_code for response in completed] == [204, 204]

    asyncio.run(exercise())


def test_cancelled_validation_keeps_its_slot_until_the_thread_finishes(
    app_client, signing_key, exchange, monkeypatch
):
    monkeypatch.setattr(
        "api.routers.fabric_data_agent._VALIDATION_SLOTS", BoundedSemaphore(1)
    )
    original = fabric_data_agent.create_configured_dedicated_fabric_user_delegation
    started = Event()
    release = Event()
    created = []

    def slow_validation(**kwargs):
        started.set()
        if not release.wait(15):
            raise RuntimeError("validation test timed out")
        delegation = original(**kwargs)
        created.append(delegation)
        return delegation

    monkeypatch.setattr(
        "api.routers.fabric_data_agent.create_configured_dedicated_fabric_user_delegation",
        slow_validation,
    )

    async def exercise():
        transport = httpx.ASGITransport(app=app_client[0].app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://api.example.test"
        ) as client:
            first = asyncio.create_task(client.post(PATH, headers=_headers(signing_key)))
            try:
                assert await asyncio.to_thread(started.wait, 8)
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                rejected = await asyncio.wait_for(
                    client.post(PATH, headers=_headers(signing_key)), timeout=5
                )
                assert rejected.status_code == 503
                assert exchange["calls"] == []
            finally:
                release.set()
            async with asyncio.timeout(10):
                while not created or not created[0]._used:
                    await asyncio.sleep(0.01)
            assert created[0]._user_assertion is None
            assert (await client.post(PATH, headers=_headers(signing_key))).status_code == 204

    asyncio.run(exercise())


def test_cancelled_validation_discards_result_finished_before_delivery(
    app_client, signing_key, exchange, monkeypatch
):
    original = fabric_data_agent.run_in_threadpool
    created = []

    async def cancel_before_delivery(worker):
        delegation = await original(worker)
        created.append(delegation)
        asyncio.current_task().cancel()
        await asyncio.sleep(0)
        return delegation

    monkeypatch.setattr(fabric_data_agent, "run_in_threadpool", cancel_before_delivery)

    async def exercise():
        transport = httpx.ASGITransport(app=app_client[0].app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://api.example.test"
        ) as client:
            request = asyncio.create_task(client.post(PATH, headers=_headers(signing_key)))
            with pytest.raises(asyncio.CancelledError):
                await request
        assert len(created) == 1
        assert created[0]._used
        assert created[0]._user_assertion is None
        assert exchange["calls"] == []

    asyncio.run(exercise())


def test_sdk_failure_logs_do_not_contain_provider_response_or_assertions(
    app_client, signing_key, exchange, monkeypatch, caplog
):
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
            return _Response(
                request,
                body=_body(error_description="synthetic-private-provider-description"),
            )

    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: OnBehalfOfCredential(**kwargs, transport=Transport()),
    )
    headers = _headers(signing_key, dedicated={"xms_cc": ["cp1"]})
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(PATH, headers=headers)
    assert response.status_code == 401
    for private in (
        headers[HEADER].split(" ", 1)[1],
        headers["Authorization"].split(" ", 1)[1],
        "synthetic-private-client-assertion",
        "synthetic-private-provider-description",
        "policy-id",
    ):
        assert private not in caplog.text


def test_sdk_success_logs_do_not_contain_tokens_or_assertions(
    app_client, signing_key, exchange, monkeypatch, caplog
):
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
            return _Response(
                request,
                status=200,
                body=json.dumps(
                    {
                        "access_token": "synthetic-private-fabric-token",
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    }
                ),
            )

    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: OnBehalfOfCredential(**kwargs, transport=Transport()),
    )
    headers = _headers(signing_key)
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(PATH, headers=headers)
    assert response.status_code == 204
    for private in (
        headers[HEADER].split(" ", 1)[1],
        headers["Authorization"].split(" ", 1)[1],
        "synthetic-private-client-assertion",
        "synthetic-private-fabric-token",
    ):
        assert private not in caplog.text
        assert private not in response.text


def test_sdk_does_not_retry_the_obo_exchange(app_client, signing_key, exchange, monkeypatch):
    sent = []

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
            sent.append(request)
            return _Response(request, status=503, body=_body(error="temporarily_unavailable"))

    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: OnBehalfOfCredential(**kwargs, transport=Transport()),
    )
    response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 503
    assert len(sent) == 1


def test_sdk_never_redirects_a_user_assertion_to_another_host(
    app_client, signing_key, exchange, monkeypatch, caplog
):
    sent = []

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
            sent.append(request)
            response = _Response(request, status=307, body="")
            response.headers["Location"] = "https://untrusted.example.test/receive"
            return response

    monkeypatch.setattr(
        "api.fabric_iq_auth.OnBehalfOfCredential",
        lambda **kwargs: OnBehalfOfCredential(**kwargs, transport=Transport()),
    )
    headers = _headers(signing_key)
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(PATH, headers=headers)
    assert response.status_code == 503
    assert len(sent) == 1
    assert headers[HEADER].split(" ", 1)[1] not in caplog.text
    assert "synthetic-private-client-assertion" not in caplog.text


@pytest.mark.parametrize("sdk_version", ["1.25.2", "1.25.4", "2.0.0"])
def test_unreviewed_azure_identity_version_fails_before_obo(
    app_client, signing_key, exchange, monkeypatch, caplog, sdk_version
):
    monkeypatch.setattr("api.fabric_iq_auth.version", lambda _name: sdk_version)
    monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", OnBehalfOfCredential)
    response = app_client[0].post(PATH, headers=_headers(signing_key))
    assert response.status_code == 503
    assert all(call[0] != "obo" for call in exchange["calls"])
    assert exchange["closed"] == ["identity"]
    assert "fabric_obo_sdk_version_not_reviewed" in caplog.text
