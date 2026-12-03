"""Offline security and isolation tests for the Data Agent pilot."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
import urllib.request
import urllib.response
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import EntraJwtAuthenticator
from api.data_agent_pilot import PILOT_QUESTION, create_app
from api.errors import ApiError

TENANT = "11111111-1111-4111-8111-111111111111"
USER = "22222222-2222-4222-8222-222222222222"
OTHER_USER = "33333333-3333-4333-8333-333333333333"
PRIMARY = "44444444-4444-4444-8444-444444444444"
DEDICATED = "55555555-5555-4555-8555-555555555555"
SPA = "66666666-6666-4666-8666-666666666666"
IDENTITY = "77777777-7777-4777-8777-777777777777"
WORKSPACE = "88888888-8888-4888-8888-888888888888"
AGENT = "99999999-9999-4999-8999-999999999999"
UPN = "pilot@example.invalid"
ORIGIN = "https://pilot.example.invalid"


def test_pilot_image_explicitly_sets_one_worker():
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile.data-agent-pilot"
    commands = [
        json.loads(line.removeprefix("CMD "))
        for line in dockerfile.read_text().splitlines()
        if line.startswith("CMD ")
    ]
    assert len(commands) == 1
    command = commands[0]
    assert command[0:2] == ["uvicorn", "api.data_agent_pilot:create_app"]
    assert command.count("--workers") == 1
    assert command[command.index("--workers") + 1] == "1"


@pytest.fixture
def configured(monkeypatch):
    grants = [{"role": "reader", "scope": {}}]
    submit = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2)
    values = {
        "AIOPS_API_AUTH": "entra",
        "AIOPS_ENTRA_TENANT_ID": TENANT,
        "AIOPS_ENTRA_AUDIENCE": f"api://{PRIMARY}",
        "AIOPS_ENTRA_REQUIRED_USER_SCOPE": f"api://{PRIMARY}/access_as_user",
        "AIOPS_API_CORS_ORIGINS": ORIGIN,
        "AIOPS_API_GATEWAY_GRANTS": json.dumps({UPN: grants}),
        "AIOPS_DATA_AGENT_PILOT_CLAIMS_POLICY": json.dumps({"oid": USER, "tid": TENANT}),
        "AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC": submit.isoformat(),
        "AIOPS_DATA_AGENT_PILOT_POLL_NOT_AFTER_UTC": (submit + timedelta(minutes=9)).isoformat(),
        "AIOPS_DATA_AGENT_PILOT_NOT_AFTER_UTC": (submit + timedelta(minutes=25)).isoformat(),
        "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID": IDENTITY,
        "AIOPS_DATA_AGENT_OBO_AUDIENCE": f"api://{DEDICATED}",
        "AIOPS_DATA_AGENT_OBO_SCOPE": f"api://{DEDICATED}/access_as_user",
        "AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS": json.dumps([SPA]),
        "FABRIC_WORKSPACE_ID": WORKSPACE,
        "FABRIC_GOLD_GROUNDING_AGENT_ID": AGENT,
        "FABRIC_GOLD_GROUNDING_TOOL_NAME": "DataAgent_AI_Ops_Data_Agent",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AZURE_CLIENT_ID", raising=False)
    return values


@pytest.fixture
def signed_tokens():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key()

    def token(audience=PRIMARY, **overrides):
        now = int(time.time())
        claims = {
            "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
            "aud": audience,
            "iat": now,
            "exp": now + 300,
            "tid": TENANT,
            "oid": USER,
            "preferred_username": UPN,
            "azp": SPA,
            "scp": "access_as_user",
        }
        claims.update(overrides)
        return jwt.encode(claims, private, algorithm="RS256")

    return token, public


@pytest.fixture
def pilot(configured, signed_tokens, monkeypatch):
    import api.fabric_iq_auth as delegation
    import api.routers.fabric_data_agent as route

    token, public = signed_tokens
    app = create_app()
    app.state.context.authenticator.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public)
    )
    calls = {"exchange": 0, "query": 0}

    async def exchange(_self):
        calls["exchange"] += 1
        return "synthetic.fabric.token"

    async def query(**_kwargs):
        calls["query"] += 1
        return {"content": [{"type": "text", "text": "42"}]}

    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", exchange)
    monkeypatch.setattr(route, "query_data_agent", query)
    return app, token, calls


def _headers(token, *, direct=None, dedicated=None):
    return {
        "Authorization": f"Bearer {direct or token()}",
        "X-AIops-Data-Agent-Authorization": f"Bearer {dedicated or token(DEDICATED)}",
    }


def test_routes_and_safe_validation(pilot):
    app, token, calls = pilot
    assert {(route.path, frozenset(route.methods)) for route in app.routes} == {
        ("/health", frozenset({"GET"})),
        ("/ready", frozenset({"GET"})),
        ("/api/v1/fabric-data-agent/query", frozenset({"POST"})),
    }
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 200
        assert client.post("/api/v1/fabric-data-agent/delegation-check").status_code == 404
        preflight = client.options(
            "/api/v1/fabric-data-agent/query",
            headers={
                "Origin": ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": (
                    "authorization,content-type,x-aiops-data-agent-authorization"
                ),
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == ORIGIN
        assert preflight.headers["cache-control"] == "no-store"
        rejected = client.options(
            "/api/v1/fabric-data-agent/query",
            headers={"Origin": "https://other.invalid", "Access-Control-Request-Method": "POST"},
        )
        assert "access-control-allow-origin" not in rejected.headers
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": "private-marker-" + "x" * 2100},
        )
        assert response.status_code == 400
        assert "private-marker" not in response.text
        assert response.headers["cache-control"] == "no-store"
        assert calls == {"exchange": 0, "query": 0}


def test_signed_same_user_query_and_origin(pilot):
    app, token, calls = pilot
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers={**_headers(token), "Origin": ORIGIN},
            json={"question": PILOT_QUESTION},
        )
        assert response.status_code == 200
        assert response.json()["data"]["answer"] == "42"
        assert response.headers["access-control-allow-origin"] == ORIGIN
        assert response.headers["cache-control"] == "no-store"
        assert calls == {"exchange": 1, "query": 1}


def test_streamed_oversize_body_is_rejected_before_authentication(pilot, monkeypatch):
    app, _token, calls = pilot
    reads = []
    jwks_calls = []
    monkeypatch.setattr(
        app.state.context.authenticator.jwks,
        "get_signing_key_from_jwt",
        lambda _token: jwks_calls.append(True),
    )

    async def content():
        for chunk in (b"x" * 2048, b"x" * 2049, b"not-read"):
            reads.append(len(chunk))
            yield chunk

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://pilot.example.invalid"
        ) as client:
            response = await client.post(
                "/api/v1/fabric-data-agent/query",
                headers={"Content-Type": "application/json", "Origin": ORIGIN},
                content=content(),
            )
        assert response.status_code == 413
        assert response.headers["access-control-allow-origin"] == ORIGIN
        assert response.headers["cache-control"] == "no-store"
        assert "not-read" not in response.text

    asyncio.run(run())
    assert reads == [2048, 2049]
    assert jwks_calls == []
    assert calls == {"exchange": 0, "query": 0}


def test_query_body_limit_allows_valid_request_at_boundary(pilot):
    from api.data_agent_pilot import _MAX_QUERY_BODY_BYTES

    app, token, calls = pilot
    body = json.dumps({"question": PILOT_QUESTION}).encode()
    body += b" " * (_MAX_QUERY_BODY_BYTES - len(body))
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers={**_headers(token), "Content-Type": "application/json"},
            content=body,
        )
    assert response.status_code == 200
    assert calls == {"exchange": 1, "query": 1}


def test_pilot_selects_single_attempt_credential(pilot, monkeypatch):
    import api.fabric_iq_auth as delegation

    app, token, calls = pilot
    options = []

    async def exchange(self):
        options.append(self._single_attempt)
        calls["exchange"] += 1
        return "synthetic.fabric.token"

    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", exchange)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 200
    assert options == [True]


def test_pilot_rejects_exchange_result_at_deadline(pilot, configured, monkeypatch):
    import api.data_agent_pilot as pilot_module
    import api.fabric_iq_auth as delegation

    app, token, calls = pilot
    cutoff = datetime.fromisoformat(configured["AIOPS_DATA_AGENT_PILOT_POLL_NOT_AFTER_UTC"])
    now = [datetime.fromisoformat(configured["AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC"])
           - timedelta(seconds=1)]
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: now[0])

    async def exchange(_self):
        calls["exchange"] += 1
        now[0] = cutoff
        return "synthetic.fabric.token"

    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", exchange)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 503
    assert calls == {"exchange": 1, "query": 0}


def test_expired_submission_is_rejected_before_jwks_lookup(pilot, configured, monkeypatch):
    import api.data_agent_pilot as pilot_module

    app, token, calls = pilot
    deadline = datetime.fromisoformat(configured["AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC"])
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: deadline)
    lookups = []
    app.state.context.authenticator.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: lookups.append(True)
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers={**_headers(token), "Origin": ORIGIN},
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 503
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert not lookups
    assert calls == {"exchange": 0, "query": 0}


@pytest.mark.parametrize("side", ["primary", "dedicated"])
def test_admitted_request_cannot_refresh_jwks_after_cutoff(
    pilot, configured, signed_tokens, monkeypatch, side
):
    import api.data_agent_pilot as pilot_module

    app, token, calls = pilot
    _, public = signed_tokens
    cutoff = datetime.fromisoformat(configured["AIOPS_DATA_AGENT_PILOT_POLL_NOT_AFTER_UTC"])
    submit = datetime.fromisoformat(configured["AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC"])
    now = [submit - timedelta(seconds=1)]
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: now[0])
    fetched = []
    monkeypatch.setattr(
        pilot_module.urllib.request,
        "build_opener",
        lambda *_args: SimpleNamespace(open=lambda *_a, **_kw: fetched.append(True)),
    )
    guarded = pilot_module._PilotJwksClient("https://example.invalid/jwks")
    primary = token(PRIMARY)
    dedicated = token(DEDICATED)

    def signing_key(assertion):
        if assertion == (primary if side == "primary" else dedicated):
            now[0] = cutoff
            guarded.fetch_data()
        return SimpleNamespace(key=public)

    guarded.get_signing_key_from_jwt = signing_key
    app.state.context.authenticator.jwks = guarded
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token, direct=primary, dedicated=dedicated),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code in {401, 403, 503}
    assert not fetched
    assert calls == {"exchange": 0, "query": 0}


def test_admitted_request_can_fetch_jwks_before_cutoff(pilot, signed_tokens, monkeypatch):
    import api.data_agent_pilot as pilot_module

    app, token, calls = pilot
    _, public = signed_tokens
    fetched = []

    def open_jwks(*_args, **_kwargs):
        fetched.append(True)
        return io.BytesIO(b'{"keys": []}')

    monkeypatch.setattr(
        pilot_module.urllib.request,
        "build_opener",
        lambda *_args: SimpleNamespace(open=open_jwks),
    )
    guarded = pilot_module._PilotJwksClient("https://example.invalid/jwks")

    def signing_key(_assertion):
        guarded.fetch_data()
        return SimpleNamespace(key=public)

    guarded.get_signing_key_from_jwt = signing_key
    app.state.context.authenticator.jwks = guarded
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 200
    assert fetched
    assert calls == {"exchange": 1, "query": 1}


@pytest.mark.parametrize("redirect_status", [301, 302, 303, 307, 308])
def test_jwks_redirect_does_not_dispatch_another_request(monkeypatch, redirect_status):
    import api.data_agent_pilot as pilot_module

    cutoff = datetime(2099, 1, 1, tzinfo=UTC)
    now = [cutoff - timedelta(seconds=1)]
    requests = []
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: now[0])
    monkeypatch.setattr(urllib.request, "getproxies", dict)

    def respond(_handler, request):
        requests.append(request.full_url)
        now[0] = cutoff
        headers = Message()
        headers["Location"] = "http://example.invalid/redirected"
        response = urllib.response.addinfourl(
            io.BytesIO(b""), headers, request.full_url, redirect_status
        )
        response.msg = "Redirect"
        return response

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", respond)

    async def run():
        token = pilot_module._ATTEMPT.set(
            pilot_module._AttemptDeadline(cutoff, max_duration_seconds=120)
        )
        try:
            client = pilot_module._PilotJwksClient("http://example.invalid/jwks")
            with pytest.raises(jwt.PyJWKClientConnectionError):
                client.fetch_data()
        finally:
            pilot_module._ATTEMPT.reset(token)

    asyncio.run(run())
    assert requests == ["http://example.invalid/jwks"]


def test_attempt_deadline_stays_closed_after_clock_moves_back(monkeypatch):
    import api.data_agent_pilot as pilot_module

    cutoff = datetime(2099, 1, 1, tzinfo=UTC)
    now = [cutoff - timedelta(seconds=1)]
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: now[0])

    async def run():
        attempt = pilot_module._AttemptDeadline(cutoff, max_duration_seconds=120)
        assert attempt.open()
        now[0] = cutoff
        assert not attempt.open()
        now[0] = cutoff - timedelta(seconds=1)
        assert not attempt.open()

    asyncio.run(run())


@pytest.mark.parametrize("stalled", ["exchange", "query"])
def test_pilot_bounds_entire_local_attempt(pilot, monkeypatch, stalled):
    import api.data_agent_pilot as pilot_module
    import api.fabric_iq_auth as delegation
    import api.routers.fabric_data_agent as route

    app, token, calls = pilot
    cancelled = []

    class ShortDeadline:
        def __init__(self, _cutoff, *, max_duration_seconds):
            assert max_duration_seconds > 0
            self.end = asyncio.get_running_loop().time() + 0.05

        def remaining(self):
            return max(0.0, self.end - asyncio.get_running_loop().time())

        def open(self):
            return self.remaining() > 0

    async def wait_for_cutoff():
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.append(stalled)

    async def exchange(_self):
        calls["exchange"] += 1
        if stalled == "exchange":
            await wait_for_cutoff()
        return "synthetic.fabric.token"

    async def query(**_kwargs):
        calls["query"] += 1
        await wait_for_cutoff()

    monkeypatch.setattr(pilot_module, "_AttemptDeadline", ShortDeadline)
    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", exchange)
    monkeypatch.setattr(route, "query_data_agent", query)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 503
    assert cancelled == [stalled]
    assert calls == {"exchange": 1, "query": int(stalled == "query")}


def test_relative_deadline_includes_authentication(configured, signed_tokens, monkeypatch):
    import api.fabric_iq_auth as delegation
    import api.routers.fabric_data_agent as route

    token, public = signed_tokens
    monkeypatch.setattr(route, "_QUERY_TIMEOUT_SECONDS", 0.05)
    app = create_app()
    calls = []

    def signing_key(_assertion):
        time.sleep(0.1)
        return SimpleNamespace(key=public)

    async def exchange(_self):
        calls.append("exchange")
        return "synthetic.fabric.token"

    async def query(**_kwargs):
        calls.append("query")
        return {"content": [{"type": "text", "text": "42"}]}

    app.state.context.authenticator.jwks = SimpleNamespace(
        get_signing_key_from_jwt=signing_key
    )
    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", exchange)
    monkeypatch.setattr(route, "query_data_agent", query)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 503
    assert not calls


@pytest.mark.parametrize("side", ["primary", "dedicated"])
def test_stalled_jwks_does_not_hold_response_after_deadline(
    configured, signed_tokens, monkeypatch, side
):
    import api.data_agent_pilot as pilot_module
    import api.fabric_iq_auth as delegation
    import api.routers.fabric_data_agent as route

    token, public = signed_tokens
    primary = token(PRIMARY)
    dedicated = token(DEDICATED)
    attempts, timeouts = [], []
    original_timeout = asyncio.timeout

    class ObservedDeadline(pilot_module._AttemptDeadline):
        def __init__(self, cutoff, *, max_duration_seconds):
            super().__init__(cutoff, max_duration_seconds=max_duration_seconds)
            attempts.append(self)

    def observe_timeout(delay):
        timeout = original_timeout(delay)
        if attempts and not timeouts:
            timeouts.append(timeout)
        return timeout

    monkeypatch.setattr(pilot_module, "_AttemptDeadline", ObservedDeadline)
    monkeypatch.setattr(pilot_module.asyncio, "timeout", observe_timeout)
    monkeypatch.setattr(route, "_QUERY_TIMEOUT_SECONDS", 60.0)
    app = create_app()
    entered, release, finished = Event(), Event(), Event()
    calls = []

    def signing_key(assertion):
        if assertion == (primary if side == "primary" else dedicated):
            entered.set()
            try:
                if not release.wait(15):
                    raise RuntimeError("Synthetic JWKS lookup was not released")
            finally:
                finished.set()
        return SimpleNamespace(key=public)

    app.state.context.authenticator.jwks = SimpleNamespace(
        get_signing_key_from_jwt=signing_key
    )

    async def exchange(_self):
        calls.append("exchange")
        return "synthetic.fabric.token"

    async def query(**_kwargs):
        calls.append("query")
        return {"content": [{"type": "text", "text": "42"}]}

    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", exchange)
    monkeypatch.setattr(route, "query_data_agent", query)

    async def exercise():
        body = json.dumps({"question": PILOT_QUESTION}).encode()
        headers = [
            (key.lower().encode(), value.encode())
            for key, value in _headers(token, direct=primary, dedicated=dedicated).items()
        ]
        headers.append((b"content-type", b"application/json"))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/api/v1/fabric-data-agent/query",
            "raw_path": b"/api/v1/fabric-data-agent/query",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("pilot.example.invalid", 443),
        }
        sent = asyncio.Event()
        messages = []
        stalled_when_sent = []
        first = True

        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                stalled_when_sent.append(
                    entered.is_set() and not release.is_set() and not finished.is_set()
                )
                sent.set()

        task = asyncio.create_task(app(scope, receive, send))
        checked_response = False
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            assert len(attempts) == 1 and timeouts and not sent.is_set()
            attempts[0]._monotonic_cutoff = attempts[0]._loop.time() - 1
            timeouts[0].reschedule(asyncio.get_running_loop().time())
            await asyncio.wait_for(sent.wait(), timeout=2)
            assert stalled_when_sent == [True]
            assert any(
                message["type"] == "http.response.start" and message["status"] == 503
                for message in messages
            )
            checked_response = True
        finally:
            was_entered = entered.is_set()
            release.set()
            if not checked_response and not task.done():
                task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2)
            except asyncio.CancelledError:
                pass
            except TimeoutError:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                raise
            if was_entered:
                assert await asyncio.to_thread(finished.wait, 2)

    asyncio.run(exercise())
    assert not calls


def test_relative_deadline_is_shared_by_exchange_and_query(
    configured, signed_tokens, monkeypatch
):
    import api.data_agent_pilot as pilot_module
    import api.fabric_iq_auth as delegation
    import api.routers.fabric_data_agent as route

    clock = [0.0]

    class ControlledDeadline(pilot_module._AttemptDeadline):
        def __init__(self, cutoff, *, max_duration_seconds):
            super().__init__(cutoff, max_duration_seconds=max_duration_seconds)
            clock[0] = self._loop.time()
            self._loop = SimpleNamespace(time=lambda: clock[0])

    token, public = signed_tokens
    monkeypatch.setattr(pilot_module, "_AttemptDeadline", ControlledDeadline)
    monkeypatch.setattr(route, "_QUERY_TIMEOUT_SECONDS", 10.0)
    app = create_app()
    app.state.context.authenticator.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public)
    )
    calls = []

    async def exchange(_self):
        calls.append("exchange")
        clock[0] += 6.0
        return "synthetic.fabric.token"

    async def query(**_kwargs):
        calls.append("query")
        clock[0] += 6.0
        return {"content": [{"type": "text", "text": "42"}]}

    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", exchange)
    monkeypatch.setattr(route, "query_data_agent", query)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 503
    assert calls == ["exchange", "query"]


@pytest.mark.parametrize(
    ("side", "claims"),
    [
        ("primary", {"oid": OTHER_USER}),
        ("dedicated", {"oid": OTHER_USER}),
        ("primary", {"tid": OTHER_USER}),
        ("dedicated", {"tid": OTHER_USER}),
        ("primary", {"azp": OTHER_USER}),
        ("dedicated", {"azp": OTHER_USER}),
        ("primary", {"scp": "different_scope"}),
        ("dedicated", {"scp": "different_scope"}),
        ("primary", {"aud": OTHER_USER}),
        ("dedicated", {"aud": OTHER_USER}),
        ("primary", {"roles": ["other"]}),
        ("primary", {"preferred_username": "other@example.invalid", "upn": UPN}),
        ("dedicated", {"preferred_username": "other@example.invalid", "upn": UPN}),
        ("primary", {"preferred_username": None}),
        ("dedicated", {"preferred_username": None}),
    ],
)
def test_invalid_identity_is_denied_before_exchange(pilot, side, claims, capsys):
    app, token, calls = pilot
    altered = token(PRIMARY if side == "primary" else DEDICATED, **claims)
    headers = _headers(
        token,
        direct=altered if side == "primary" else None,
        dedicated=altered if side == "dedicated" else None,
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=headers,
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code in {401, 403}
    assert calls == {"exchange": 0, "query": 0}
    output = capsys.readouterr()
    assert all(value not in output.out + output.err for value in (UPN, USER, altered))
    assert PILOT_QUESTION not in response.text


@pytest.mark.parametrize("side", ["primary", "dedicated"])
def test_pilot_accepts_upn_fallback_for_either_assertion(pilot, side):
    app, token, calls = pilot
    altered = token(
        PRIMARY if side == "primary" else DEDICATED,
        preferred_username=None,
        upn=UPN.upper(),
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(
                token,
                direct=altered if side == "primary" else None,
                dedicated=altered if side == "dedicated" else None,
            ),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 200
    assert calls == {"exchange": 1, "query": 1}


@pytest.mark.parametrize(
    "question",
    ["secret-question-marker", f" {PILOT_QUESTION}", f"{PILOT_QUESTION} ", "", 123],
)
def test_other_questions_are_rejected_before_exchange(pilot, question):
    app, token, calls = pilot
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": question},
        )
    assert response.status_code == 400
    assert "secret-question-marker" not in response.text
    assert calls == {"exchange": 0, "query": 0}


def test_failed_authorization_does_not_consume_admission(pilot):
    app, token, calls = pilot
    with TestClient(app) as client:
        path = "/api/v1/fabric-data-agent/query"
        invalid = _headers(token, dedicated=token(DEDICATED, oid=OTHER_USER))
        assert client.post(path, headers=invalid, json={"question": PILOT_QUESTION}).status_code == 403
        assert client.post(
            path, headers=_headers(token), json={"question": PILOT_QUESTION}
        ).status_code == 200
    assert calls == {"exchange": 1, "query": 1}


def test_concurrent_authorized_submissions_allow_one_exchange(pilot):
    app, token, calls = pilot
    headers = _headers(token)
    with TestClient(app) as client:
        def submit(_):
            return client.post(
                "/api/v1/fabric-data-agent/query",
                headers=headers,
                json={"question": PILOT_QUESTION},
            ).status_code

        with ThreadPoolExecutor(max_workers=8) as executor:
            statuses = list(executor.map(submit, range(8)))
        assert statuses.count(200) == 1
        assert all(status in {200, 503} for status in statuses)
        assert submit(0) == 503
    assert calls == {"exchange": 1, "query": 1}


def test_failed_exchange_still_consumes_admission(pilot, monkeypatch):
    import api.fabric_iq_auth as delegation

    app, token, calls = pilot

    async def fail(_self):
        calls["exchange"] += 1
        raise delegation.FabricDelegationUnavailable("Synthetic exchange failure")

    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", fail)
    with TestClient(app) as client:
        for _ in range(2):
            response = client.post(
                "/api/v1/fabric-data-agent/query",
                headers=_headers(token),
                json={"question": PILOT_QUESTION},
            )
            assert response.status_code == 503
    assert calls == {"exchange": 1, "query": 0}


@pytest.mark.parametrize(
    ("offset", "status"),
    [(timedelta(microseconds=-1), 200), (timedelta(0), 503), (timedelta(microseconds=1), 503)],
)
def test_submit_deadline_boundaries(pilot, configured, monkeypatch, offset, status):
    import api.data_agent_pilot as pilot_module

    app, token, calls = pilot
    deadline = datetime.fromisoformat(configured["AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC"])
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: deadline + offset)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == status
    assert calls == ({"exchange": 1, "query": 1} if status == 200 else {"exchange": 0, "query": 0})


def test_submit_admission_stays_closed_after_wall_clock_moves_back(monkeypatch):
    import api.data_agent_pilot as pilot_module

    deadline = datetime(2099, 1, 1, tzinfo=UTC)
    wall = [deadline - timedelta(seconds=5)]
    elapsed = [0.0]
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: wall[0])
    monkeypatch.setattr(pilot_module, "monotonic", lambda: elapsed[0])
    admission = pilot_module._SingleUseAdmission(deadline)

    assert admission.submission_open()
    wall[0] = deadline
    assert not admission.submission_open()
    wall[0] = deadline - timedelta(seconds=5)
    assert not admission.submission_open()
    assert not admission.consume()


def test_submit_admission_uses_monotonic_cutoff_after_wall_clock_moves_back(monkeypatch):
    import api.data_agent_pilot as pilot_module

    deadline = datetime(2099, 1, 1, tzinfo=UTC)
    wall = [deadline - timedelta(seconds=5)]
    elapsed = [0.0]
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: wall[0])
    monkeypatch.setattr(pilot_module, "monotonic", lambda: elapsed[0])
    admission = pilot_module._SingleUseAdmission(deadline)

    wall[0] -= timedelta(seconds=60)
    elapsed[0] = 5.0
    assert not admission.submission_open()
    assert not admission.consume()


def test_submit_cutoff_crossed_during_validation_denies_before_exchange(
    pilot, configured, monkeypatch
):
    import api.data_agent_pilot as pilot_module
    import api.routers.fabric_data_agent as route

    app, token, calls = pilot
    deadline = datetime.fromisoformat(configured["AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC"])
    clock = [deadline - timedelta(microseconds=1)]
    monkeypatch.setattr(pilot_module, "_utc_now", lambda: clock[0])
    original = route.create_configured_dedicated_fabric_user_delegation

    def prepare(**kwargs):
        result = original(**kwargs)
        clock[0] = deadline
        return result

    monkeypatch.setattr(route, "create_configured_dedicated_fabric_user_delegation", prepare)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 503
    assert calls == {"exchange": 0, "query": 0}


def test_shared_router_retains_non_pilot_question_and_admission_behavior(pilot):
    from api.routers.fabric_data_agent import router

    pilot_app, token, calls = pilot
    app = FastAPI()
    app.state.context = pilot_app.state.context
    app.include_router(router)
    with TestClient(app) as client:
        for question in ("First question", "A different question"):
            response = client.post(
                "/api/v1/fabric-data-agent/query",
                headers=_headers(token),
                json={"question": question},
            )
            assert response.status_code == 200
    assert calls == {"exchange": 2, "query": 2}


def test_missing_tokens_and_restricted_scope_do_not_dispatch(pilot):
    app, token, calls = pilot
    with TestClient(app) as client:
        path = "/api/v1/fabric-data-agent/query"
        assert client.post(path, json={"question": PILOT_QUESTION}).status_code == 401
        assert client.post(
            path, headers={"Authorization": "Bearer malformed"}, json={"question": PILOT_QUESTION}
        ).status_code in {401, 403}
        assert client.post(
            path + "?subscription=restricted",
            headers=_headers(token),
            json={"question": PILOT_QUESTION},
        ).status_code == 403
    assert calls == {"exchange": 0, "query": 0}


def test_unexpected_error_is_masked_and_not_logged(pilot, monkeypatch, caplog):
    import api.routers.fabric_data_agent as route

    app, token, calls = pilot

    async def fail(**_kwargs):
        raise RuntimeError("private-question-and-answer-marker")

    monkeypatch.setattr(route, "query_data_agent", fail)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers={**_headers(token), "Origin": ORIGIN},
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "private-question-and-answer-marker" not in response.text + caplog.text
    assert calls == {"exchange": 1, "query": 0}


def test_obo_claims_challenge_is_exposed_to_pilot_origin(pilot, monkeypatch):
    import api.fabric_iq_auth as delegation

    app, token, calls = pilot

    async def challenge(_self):
        raise delegation.FabricDelegationInteractionRequired(
            '{"access_token":{"essential":true}}'
        )

    monkeypatch.setattr(delegation._FabricUserDelegation, "get_fabric_token", challenge)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fabric-data-agent/query",
            headers={
                **_headers(token, dedicated=token(DEDICATED, xms_cc=["cp1"])),
                "Origin": ORIGIN,
            },
            json={"question": PILOT_QUESTION},
        )
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer ")
    assert response.headers["access-control-expose-headers"] == "WWW-Authenticate"
    assert calls == {"exchange": 0, "query": 0}


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("AIOPS_DATA_AGENT_PILOT_CLAIMS_POLICY", ""),
        ("AIOPS_API_CORS_ORIGINS", "https://pilot.example.invalid,https://other.invalid"),
        ("AIOPS_ENTRA_REQUIRED_USER_SCOPE", ""),
        ("AIOPS_API_AUTH", "gateway"),
        ("AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC", ""),
        ("AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC", "2099-01-01T00:20:00"),
        ("AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC", "2020-01-01T00:20:00Z"),
        ("AIOPS_DATA_AGENT_PILOT_POLL_NOT_AFTER_UTC", "2099-01-01T00:29:00+01:00"),
        ("AIOPS_DATA_AGENT_PILOT_NOT_AFTER_UTC", "2099-01-01T00:45:00Z"),
        ("AIOPS_API_GATEWAY_GRANTS", "{}"),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({USER: [{"role": "reader"}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({"reader@@example.invalid": [{"role": "reader"}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({"reader\u00a0@example.invalid": [{"role": "reader"}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({("\U0001F469\u200d\U0001F52C" * 110) + "@x": [{"role": "reader"}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({UPN: ["not-a-grant"]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({UPN: [{"role": "reader", "scope": {"subscription": ["only-one"]}}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({UPN: [{"role": "reader", "scope": ""}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({UPN: [{"role": "reader", "scope": None}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({UPN: [{"role": "reader", "extra": True}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({UPN: [{"role": "reader"}, {"role": "admin"}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({"other@example.invalid": [{"role": "reader"}], UPN: [{"role": "admin"}]})),
        ("AIOPS_API_GATEWAY_GRANTS", json.dumps({"other@example.invalid": [{"role": "reader"}], UPN: [{"role": "reader"}]})),
        ("AZURE_CLIENT_ID", IDENTITY),
    ],
)
def test_invalid_configuration_fails_closed(configured, monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    with pytest.raises(RuntimeError):
        create_app()


def test_authenticator_without_policy_retains_default_behavior(signed_tokens):
    token, public = signed_tokens
    calls = []
    auth = EntraJwtAuthenticator(
        tenant_id=TENANT,
        audience=f"api://{PRIMARY}",
        grants_resolver=lambda subject, roles: calls.append((subject, roles)) or (),
    )
    auth.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public)
    )
    with pytest.raises(ApiError):
        auth.authenticate({"authorization": f"Bearer {token(oid=OTHER_USER)}"})
    assert calls == [(UPN, [])]


def test_factory_does_not_start_workers_or_open_application_home(configured, tmp_path):
    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "must-not-be-created"
    env = {
        **os.environ,
        **configured,
        "PYTHONPATH": str(root / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "AIOPS_HOME": str(home),
    }
    script = """
import os, sys, threading
def forbid_worker(*args, **kwargs):
    raise AssertionError("factory attempted to start a background worker")
threading.Thread.start = forbid_worker
from api.data_agent_pilot import create_app
create_app()
assert "api.runtime" not in sys.modules
assert not os.path.exists(os.environ["AIOPS_HOME"])
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not home.exists()
