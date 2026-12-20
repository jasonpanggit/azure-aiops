"""Deadline enforcement for the Data Agent MCP transport.

Complements ``test_data_agent_mcp_client.py``: these cases cover late results, an expired network guard,
the re-check immediately before send, and stalled work, with no remote cleanup after the deadline.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from api.scope import Scope
from fabric import data_agent_mcp_client as mcp
from fabric.data_agent_mcp_client import DataAgentMcpUnavailable, query_data_agent

_WORKSPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_AGENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_TOOL = "DataAgent_AI_Ops_Data_Agent"
_SESSION = "session-1"
_TOKEN = "synthetic.delegated-user-token"


@pytest.fixture(autouse=True)
def _clear_setup_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "FABRIC_WORKSPACE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ):
        monkeypatch.delenv(name, raising=False)


class _Delegation:
    def __init__(self, value: str = _TOKEN) -> None:
        self.value = value
        self.calls = 0

    async def get_fabric_token(self) -> str:
        self.calls += 1
        return self.value


def _tool(schema: object | None = None, *, name: str = _TOOL) -> dict[str, object]:
    if schema is None:
        schema = {
            "type": "object",
            "properties": {
                "prompt_text": {"type": "string"},
                "optional_flag": {"type": "boolean"},
            },
            "required": ["prompt_text"],
        }
    return {
        "name": name,
        "inputSchema": schema,
        "execution": {"taskSupport": "optional"},
    }


def _response(
    request_id: object,
    result: object,
    *,
    session: bool = False,
) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"Mcp-Session-Id": _SESSION} if session else None,
        json={"jsonrpc": "2.0", "id": request_id, "result": result},
    )


class _Server:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.overrides: dict[str, Callable[..., Any]] = {}
        self.initialize_result: dict[str, object] = {
            "protocolVersion": "2025-06-18",
            "capabilities": {
                "tools": {},
                "tasks": {"requests": {"tools": {"call": {}}}},
            },
            "serverInfo": {"name": "Fabric", "version": "1"},
        }
        self.tools_result: dict[str, object] = {"tools": [_tool()]}
        self.discover_result: dict[str, object] = {"capabilities": {"extensions": {}}}
        self.call_result: dict[str, object] = {
            "content": [{"type": "text", "text": "Résultat"}],
            "structuredContent": {"value": 7},
            "isError": False,
        }

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            payload = json.loads((await request.aread()).decode("utf-8"))
            method = payload["method"]
        else:
            payload = None
            method = request.method
        self.calls.append(
            {
                "method": method,
                "http_method": request.method,
                "url": str(request.url),
                "headers": dict(request.headers),
                "payload": payload,
            }
        )
        override = self.overrides.get(method)
        if override is not None:
            response = override(request, payload)
            return await response if inspect.isawaitable(response) else response
        if method == "initialize":
            return _response(payload["id"], self.initialize_result, session=True)
        if method in {"notifications/initialized", "notifications/cancelled"}:
            return httpx.Response(202)
        if method == "tools/list":
            return _response(payload["id"], self.tools_result)
        if method == "server/discover":
            return _response(payload["id"], self.discover_result)
        if method == "tools/call":
            return _response(payload["id"], self.call_result)
        if method == "DELETE":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected method {method}")


def _install_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[..., Any]
) -> list[httpx.AsyncClient]:
    original = httpx.AsyncClient
    clients: list[httpx.AsyncClient] = []

    def factory(*args: object, **kwargs: Any) -> httpx.AsyncClient:
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        original_transport = kwargs.get("transport")
        mock_transport = httpx.MockTransport(handler)
        kwargs["transport"] = (
            mcp._NetworkDeadlineTransport(mock_transport, original_transport._before_network)
            if isinstance(original_transport, mcp._NetworkDeadlineTransport)
            else mock_transport
        )
        client = original(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(mcp.httpx, "AsyncClient", factory)
    return clients


def _arguments(delegation: object | None = None, **overrides: object) -> dict[str, Any]:
    return {
        "workspace_id": _WORKSPACE,
        "data_agent_id": _AGENT,
        "tool_name": _TOOL,
        "question": "What changed?",
        "delegation": delegation if delegation is not None else _Delegation(),
        "effective_scope": Scope.unrestricted(),
        **overrides,
    }


def _methods(server: _Server) -> list[str]:
    return [call["method"] for call in server.calls]






@pytest.mark.parametrize("expire_at", ["initialize", "tools/call"])
def test_deadline_denies_late_mcp_results_and_remote_cleanup(monkeypatch, expire_at):
    server = _Server()
    open_for_network = [True]

    def expire(request, payload):
        open_for_network[0] = False
        if expire_at == "initialize":
            return _response(payload["id"], server.initialize_result, session=True)
        return _response(payload["id"], server.call_result)

    server.overrides[expire_at] = expire
    _install_transport(monkeypatch, server)
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments(before_network=lambda: open_for_network[0])))
    assert _methods(server)[-1] == expire_at
    assert "DELETE" not in _methods(server)
    assert "notifications/cancelled" not in _methods(server)
    assert "tasks/cancel" not in _methods(server)


def test_expired_network_guard_prevents_initialization(monkeypatch):
    server = _Server()
    _install_transport(monkeypatch, server)
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments(before_network=lambda: False)))
    assert not server.calls


def test_deadline_transport_rechecks_immediately_before_send():
    calls = []
    transport = mcp._NetworkDeadlineTransport(
        httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200)),
        lambda: False,
    )

    async def run():
        try:
            with pytest.raises(httpx.TimeoutException):
                await transport.handle_async_request(httpx.Request("GET", "https://example.invalid"))
        finally:
            await transport.aclose()

    asyncio.run(run())
    assert not calls




def _extension_server() -> _Server:
    server = _Server()
    server.discover_result = {
        "capabilities": {"extensions": {"io.modelcontextprotocol/tasks": {}}}
    }
    server.overrides["tasks/cancel"] = lambda _request, payload: _response(
        payload["id"], {"resultType": "complete"}
    )
    return server


def _task(state: str, *, initial: bool = False, **changes: object) -> dict[str, object]:
    return {
        "resultType": "task" if initial else "complete",
        "taskId": "task-1",
        "status": state,
        "createdAt": "2026-01-01T00:00:00Z",
        "lastUpdatedAt": "2026-01-01T00:00:01Z",
        "ttlMs": 60000,
        "pollIntervalMs": 50,
        **changes,
    }


@pytest.mark.parametrize(
    "stalled_method", ["initialize", "tools/list", "server/discover", "tools/call", "tasks/get"]
)
def test_deadline_cancels_stalled_work_without_remote_cleanup(monkeypatch, stalled_method):
    server = _extension_server()
    server.call_result = _task("working", initial=True, pollIntervalMs=0)

    async def stalled(_request, _payload):
        await asyncio.sleep(10)

    server.overrides[stalled_method] = stalled
    _install_transport(monkeypatch, server)

    async def run():
        loop = asyncio.get_running_loop()
        cutoff = loop.time() + 0.5
        with pytest.raises(TimeoutError):
            async with asyncio.timeout_at(cutoff):
                await query_data_agent(
                    **_arguments(before_network=lambda: loop.time() < cutoff)
                )

    asyncio.run(run())
    assert _methods(server)[-1] == stalled_method
    assert not {"notifications/cancelled", "tasks/cancel", "DELETE"} & set(_methods(server))






































































































