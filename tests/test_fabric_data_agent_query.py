from __future__ import annotations

import asyncio
import logging

import httpx
import pytest
from test_data_agent_mcp_client import (
    _AGENT,
    _TOOL,
    _WORKSPACE,
    _install_transport,
    _Server,
)
from test_fabric_data_agent_delegation_check import (
    FLAG,
    HEADER,
    _headers,
)
from test_fabric_iq_dedicated_audience import OTHER

from api.routers import fabric_data_agent
from fabric.data_agent_mcp_client import DataAgentMcpUnavailable

PATH = "/api/v1/fabric-data-agent/query"
pytest_plugins = ("test_fabric_data_agent_delegation_check",)


@pytest.fixture
def configured_target(app_client, monkeypatch):
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_TOOL_NAME", _TOOL)
    monkeypatch.delenv(FLAG, raising=False)
    settings = _Settings()
    app_client[0].app.state.context.settings_store = settings
    return settings


class _Settings:
    """The merged Settings document the query gate reads."""

    def __init__(self) -> None:
        self.persistent = True
        self.agent_policy = {
            "fabric_iq_enrichment_enabled": True,
            "fabric_data_agent_grounding_enabled": True,
        }

    def read_versioned(self):
        return {"persistent": self.persistent, "agent_policy": self.agent_policy}


class _UnreadableSettings:
    def read_versioned(self):
        raise OSError("synthetic private storage detail")


@pytest.mark.parametrize(
    "case", ["default", "grounding-off", "enrichment-off", "not-durable", "unreadable", "no-store"]
)
def test_query_is_refused_before_any_delegation_unless_the_switch_is_on(
    app_client, signing_key, exchange, configured_target, monkeypatch, case
):
    context = app_client[0].app.state.context
    if case == "default":
        configured_target.agent_policy = {}
    elif case == "grounding-off":
        configured_target.agent_policy["fabric_data_agent_grounding_enabled"] = False
    elif case == "enrichment-off":
        configured_target.agent_policy["fabric_iq_enrichment_enabled"] = False
    elif case == "not-durable":
        configured_target.persistent = False
    else:
        context.settings_store = _UnreadableSettings() if case == "unreadable" else None
    calls: list[str] = []
    monkeypatch.setattr(
        fabric_data_agent,
        "create_configured_dedicated_fabric_user_delegation",
        lambda **_kwargs: calls.append("factory"),
    )
    monkeypatch.setattr(
        fabric_data_agent, "query_data_agent", lambda **_kwargs: calls.append("data-agent")
    )

    response = app_client[0].post(
        PATH, headers=_headers(signing_key), json={"question": "How many?"}
    )

    assert response.status_code == 503
    assert response.json()["error"]["message"] == "Fabric Data Agent is switched off in Settings"
    assert response.headers["cache-control"] == "no-store"
    assert calls == [] and exchange["calls"] == []


def test_query_sends_the_authorized_subscriptions_with_the_question(
    app_client, signing_key, exchange, configured_target, monkeypatch
):
    server = _Server()
    server.call_result["content"] = [{"type": "text", "text": "Entities: 7534"}]
    _install_transport(monkeypatch, server)
    monkeypatch.setattr(
        fabric_data_agent, "live_subscription_ids", lambda *_args, **_kwargs: ["sub-b", "sub-a"]
    )

    response = app_client[0].post(PATH, headers=_headers(signing_key), json={"question": "How many?"})

    assert response.status_code == 200
    tool_call = next(call for call in server.calls if call["method"] == "tools/call")
    assert tool_call["payload"]["params"]["arguments"] == {
        "prompt_text": 'How many?\n\nAUTHORIZED_SCOPE: {"subscription": ["sub-a", "sub-b"]}'
    }


def test_query_exchanges_current_user_and_calls_the_real_mcp_transport(
    app_client, signing_key, exchange, configured_target, monkeypatch, caplog
):
    server = _Server()
    server.call_result["content"] = [{"type": "text", "text": "Entities: 7534"}]
    clients = _install_transport(monkeypatch, server)
    headers = _headers(signing_key)
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(
            PATH, headers=headers, json={"question": " How many entities? "}
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["data"] == {
        "answer": "Entities: 7534",
        "source": "Fabric Data Agent",
    }
    assert body["evidence"] == []
    assert body["scope"] == {}
    assert "not verified Copilot evidence" in body["warnings"][0]
    assert [call["method"] for call in server.calls] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "server/discover",
        "tools/call",
        "DELETE",
    ]
    tool_call = next(call for call in server.calls if call["method"] == "tools/call")
    assert tool_call["payload"]["params"]["arguments"] == {
        "prompt_text": "How many entities?"
    }
    assert "synthetic-private-fabric-token" in tool_call["headers"]["authorization"]
    assert all(client.is_closed for client in clients)
    assert exchange["closed"] == ["identity", "obo"]
    for secret in (
        headers[HEADER],
        headers["Authorization"],
        "synthetic-private-client-assertion",
        "synthetic-private-fabric-token",
    ):
        assert secret not in response.text
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "headers_change",
    ["missing", "duplicate", "mismatched-user"],
)
def test_query_rejects_invalid_user_binding_without_exchange(
    app_client, signing_key, exchange, configured_target, headers_change
):
    headers = _headers(
        signing_key, dedicated={"oid": OTHER} if headers_change == "mismatched-user" else None
    )
    if headers_change == "missing":
        headers.pop(HEADER)
    if headers_change == "duplicate":
        items = list(headers.items())
        items.append((HEADER, headers[HEADER]))
        headers = items
    response = app_client[0].post(PATH, headers=headers, json={"question": "How many?"})
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    assert exchange["calls"] == []


def test_query_rejects_restricted_selected_scope_before_exchange(
    app_client, signing_key, exchange, configured_target
):
    response = app_client[0].post(
        PATH,
        params={"environment": "prod"},
        headers=_headers(signing_key),
        json={"question": "How many?"},
    )
    assert response.status_code == 403
    assert exchange["calls"] == []


def test_query_reports_missing_target_without_exchange(app_client, signing_key, exchange):
    response = app_client[0].post(
        PATH, headers=_headers(signing_key), json={"question": "How many?"}
    )
    assert response.status_code == 503
    assert response.json()["error"]["message"] == "Fabric Data Agent is not configured"
    assert exchange["calls"] == []


@pytest.mark.parametrize("question", ["", "  ", "x" * 2001])
def test_query_validates_question_without_echoing_it(
    app_client, signing_key, exchange, configured_target, question
):
    response = app_client[0].post(
        PATH, headers=_headers(signing_key), json={"question": question}
    )
    assert response.status_code == 400
    assert response.headers["cache-control"] == "no-store"
    assert "x" * 2001 not in response.text
    assert exchange["calls"] == []


def test_query_forwards_tenant_bound_claims_challenge(
    app_client, signing_key, exchange, configured_target, monkeypatch
):
    exchange["outcome"] = "challenge"

    async def unexpected(**_kwargs):
        pytest.fail("The Data Agent must not be queried before a successful exchange")

    monkeypatch.setattr(fabric_data_agent, "query_data_agent", unexpected)
    response = app_client[0].post(
        PATH,
        headers=_headers(signing_key, dedicated={"xms_cc": ["cp1"]}),
        json={"question": "How many?"},
    )
    assert response.status_code == 401
    assert "insufficient_claims" in response.headers["www-authenticate"]
    assert "www-authenticate" in response.headers["access-control-expose-headers"].casefold()
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("reason", "status", "message"),
    [
        ("Fabric Data Agent access denied (HTTP 403)", 403, "access was denied"),
        ("Fabric Data Agent capacity is inactive", 503, "capacity is inactive"),
        ("synthetic-private-provider-detail", 503, "query is unavailable"),
    ],
)
def test_query_returns_safe_downstream_failures(
    app_client, signing_key, exchange, configured_target, monkeypatch, caplog,
    reason, status, message,
):
    async def fail(**_kwargs):
        raise DataAgentMcpUnavailable(reason)

    monkeypatch.setattr(fabric_data_agent, "query_data_agent", fail)
    with caplog.at_level(logging.DEBUG):
        response = app_client[0].post(
            PATH, headers=_headers(signing_key), json={"question": "How many?"}
        )
    assert response.status_code == status
    assert message in response.json()["error"]["message"]
    assert response.headers["cache-control"] == "no-store"
    assert "synthetic-private-provider-detail" not in response.text
    assert "synthetic-private-provider-detail" not in caplog.text


def test_nontext_content_is_reported_as_omitted(
    app_client, signing_key, exchange, configured_target, monkeypatch
):
    async def answer(**_kwargs):
        return {"content": [{"type": "text", "text": "Result"}, {"type": "image"}]}

    monkeypatch.setattr(fabric_data_agent, "query_data_agent", answer)
    response = app_client[0].post(
        PATH, headers=_headers(signing_key), json={"question": "How many?"}
    )
    assert response.status_code == 200
    assert "Non-text Data Agent output was omitted." in response.json()["warnings"]


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"content": []},
        {"content": [{"type": "text", "text": "x" * (8 * 1024 * 1024 + 1)}]},
    ],
)
def test_empty_or_oversized_answers_fail_explicitly(
    app_client, signing_key, exchange, configured_target, monkeypatch, result
):
    async def answer(**_kwargs):
        return result

    monkeypatch.setattr(fabric_data_agent, "query_data_agent", answer)
    response = app_client[0].post(
        PATH, headers=_headers(signing_key), json={"question": "How many?"}
    )
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


def test_query_cancellation_discards_unconsumed_fabric_token(
    app_client, signing_key, exchange, configured_target, monkeypatch
):
    async def exercise():
        entered = asyncio.Event()
        held = []

        async def hold(**kwargs):
            held.append(kwargs["delegation"])
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(fabric_data_agent, "query_data_agent", hold)
        transport = httpx.ASGITransport(app=app_client[0].app)
        async with httpx.AsyncClient(transport=transport, base_url="https://api.example.test") as client:
            request = asyncio.create_task(
                client.post(PATH, headers=_headers(signing_key), json={"question": "How many?"})
            )
            async with asyncio.timeout(10):
                await entered.wait()
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        assert held[0]._token is None

    asyncio.run(exercise())


def test_query_errors_and_redirects_are_never_cached(app_client, signing_key, configured_target):
    headers = _headers(signing_key)
    headers.pop("Authorization")
    unauthorized = app_client[0].post(PATH, headers=headers, json={"question": "How many?"})
    unsupported_method = app_client[0].get(PATH)
    redirected = app_client[0].post(
        f"{PATH}/", headers=headers, json={"question": "How many?"}, follow_redirects=False
    )
    assert (unauthorized.status_code, unsupported_method.status_code, redirected.status_code) == (
        401, 405, 307
    )
    for response in (unauthorized, unsupported_method, redirected):
        assert response.headers["cache-control"] == "no-store"
