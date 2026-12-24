from __future__ import annotations

import asyncio
import gzip
import inspect
import json
import time
import traceback
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from api.scope import Scope
from fabric import data_agent_mcp_client as mcp
from fabric.data_agent_mcp_client import DataAgentMcpUnavailable, query_data_agent

_WORKSPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_AGENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_OTHER = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_TOOL = "DataAgent_AI_Ops_Data_Agent"
_SESSION = "session-1"
_TOKEN = "synthetic.delegated-user-token"
_URL = (
    "https://api.fabric.microsoft.com/v1/mcp/workspaces/"
    f"{_WORKSPACE}/dataagents/{_AGENT}/agent"
)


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
        kwargs["transport"] = httpx.MockTransport(handler)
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


def _assert_sanitized(exc: BaseException, *secrets: str) -> None:
    rendered = "".join(traceback.format_exception(exc))
    for secret in secrets:
        assert secret not in str(exc)
        assert secret not in rendered
    assert exc.__cause__ is None
    assert exc.__context__ is None


def test_public_interface_requires_delegation_not_a_token() -> None:
    signature = inspect.signature(query_data_agent)
    assert list(signature.parameters) == [
        "workspace_id",
        "data_agent_id",
        "tool_name",
        "question",
        "delegation",
        "effective_scope",
        "timeout_seconds",
        "before_network",
    ]
    assert mcp.DEFAULT_DATA_AGENT_TIMEOUT_SECONDS == 60.0
    assert signature.parameters["timeout_seconds"].default == mcp.DEFAULT_DATA_AGENT_TIMEOUT_SECONDS
    assert inspect.iscoroutinefunction(mcp.UserDelegation.get_fabric_token)


def test_complete_lifecycle_discovers_schema_and_uses_one_normal_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE.upper())
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT.upper())
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_TOOL_NAME", _TOOL)
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    delegation = _Delegation()

    result = asyncio.run(query_data_agent(**_arguments(delegation)))

    assert result == server.call_result
    assert delegation.calls == 1
    assert _methods(server) == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "server/discover",
        "tools/call",
        "DELETE",
    ]
    initialize = server.calls[0]["payload"]
    assert initialize["params"]["protocolVersion"] == "2025-06-18"
    assert initialize["params"]["capabilities"] == {}
    assert "mcp-session-id" not in server.calls[0]["headers"]
    assert "mcp-protocol-version" not in server.calls[0]["headers"]
    assert "id" not in server.calls[1]["payload"]
    for call in server.calls:
        assert call["url"] == _URL
        assert call["headers"]["authorization"] == f"Bearer {_TOKEN}"
        assert "application/json" in call["headers"]["accept"]
        assert "text/event-stream" in call["headers"]["accept"]
        assert call["headers"]["accept-encoding"] == "identity"
    for call in server.calls[1:]:
        assert call["headers"]["mcp-session-id"] == _SESSION
        assert call["headers"]["mcp-protocol-version"] == "2025-06-18"
    params = server.calls[4]["payload"]["params"]
    assert params == {"name": _TOOL, "arguments": {"prompt_text": "What changed?"}}
    assert clients[0].is_closed
    assert "authorization" not in clients[0].headers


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


def test_legacy_server_without_discovery_uses_normal_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.overrides["server/discover"] = lambda _request, payload: httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": payload["id"],
            "error": {"code": -32601, "message": "Method not found"},
        },
    )

    assert asyncio.run(query_data_agent(**_arguments())) == server.call_result
    call = next(item for item in server.calls if item["method"] == "tools/call")
    assert "_meta" not in call["payload"]["params"]
    assert "tasks/get" not in _methods(server)


@pytest.mark.parametrize("method", ["initialize", "server/discover", "tools/call"])
def test_inactive_capacity_does_not_fall_back_or_expose_provider_details(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.overrides[method] = lambda _request, payload: httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": payload["id"],
            "error": {
                "code": -32601,
                "message": f"Internal error CapacityNotActive.Capacity private {_TOKEN} is not active",
            },
        },
    )

    with pytest.raises(DataAgentMcpUnavailable, match="capacity is inactive") as caught:
        asyncio.run(query_data_agent(**_arguments()))
    _assert_sanitized(caught.value, _TOKEN, "private", "CapacityNotActive")
    assert _methods(server).count(method) == 1
    assert _methods(server).count("tools/call") == (1 if method == "tools/call" else 0)


def test_discovery_errors_other_than_method_not_found_do_not_fall_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.overrides["server/discover"] = lambda _request, payload: httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": payload["id"],
            "error": {"code": -32000, "message": f"private {_TOKEN}"},
        },
    )

    with pytest.raises(DataAgentMcpUnavailable, match="MCP request failed") as caught:
        asyncio.run(query_data_agent(**_arguments()))
    _assert_sanitized(caught.value, _TOKEN, "private")
    assert "tools/call" not in _methods(server)


@pytest.mark.parametrize(
    "discovery",
    [
        {},
        {"capabilities": None},
        {"capabilities": {"extensions": "invalid"}},
        {"capabilities": {"extensions": {"io.modelcontextprotocol/tasks": True}}},
    ],
)
def test_malformed_extension_discovery_fails_before_tool_call(
    monkeypatch: pytest.MonkeyPatch, discovery: dict[str, object]
) -> None:
    server = _Server()
    server.discover_result = discovery
    _install_transport(monkeypatch, server)

    with pytest.raises(DataAgentMcpUnavailable, match="MCP response"):
        asyncio.run(query_data_agent(**_arguments()))
    assert "tools/call" not in _methods(server)


def test_extension_can_return_a_normal_tool_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)

    assert asyncio.run(query_data_agent(**_arguments())) == server.call_result
    call = next(item for item in server.calls if item["method"] == "tools/call")
    assert call["payload"]["params"]["_meta"] == {
        "io.modelcontextprotocol/clientCapabilities": {
            "extensions": {"io.modelcontextprotocol/tasks": {}}
        }
    }
    assert "tasks/get" not in _methods(server)


def test_tool_forbidding_tasks_is_called_without_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    server.tools_result = {"tools": [{**_tool(), "execution": {"taskSupport": "forbidden"}}]}
    _install_transport(monkeypatch, server)

    assert asyncio.run(query_data_agent(**_arguments())) == server.call_result
    assert "server/discover" not in _methods(server)
    call = next(item for item in server.calls if item["method"] == "tools/call")
    assert "_meta" not in call["payload"]["params"]


def test_extension_task_polls_until_completed_and_returns_the_tool_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    clients = _install_transport(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=75)
    tool_result = {"content": [{"type": "text", "text": "completed"}], "isError": False}
    states = iter(
        [
            _task("working", pollIntervalMs=100),
            _task("completed", result=tool_result),
        ]
    )
    server.overrides["tasks/get"] = lambda _request, payload: _response(
        payload["id"], next(states)
    )
    delays: list[float] = []

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(mcp.asyncio, "sleep", record_sleep)
    assert asyncio.run(query_data_agent(**_arguments())) == tool_result
    assert delays == [0.075, 0.1]
    assert _methods(server)[-4:] == ["tools/call", "tasks/get", "tasks/get", "DELETE"]
    assert all(
        item["payload"]["params"] == {"taskId": "task-1"}
        for item in server.calls
        if item["method"] == "tasks/get"
    )
    assert "tasks/cancel" not in _methods(server)
    assert clients[0].is_closed and "authorization" not in clients[0].headers


def test_unnegotiated_task_is_never_accepted_as_a_normal_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.call_result = {
        **_task("working", initial=True),
        "content": [{"type": "text", "text": "must not be shown"}],
    }

    with pytest.raises(DataAgentMcpUnavailable, match="MCP response"):
        asyncio.run(query_data_agent(**_arguments()))
    assert "tasks/get" not in _methods(server)
    assert "tasks/cancel" not in _methods(server)


def test_already_completed_task_is_fetched_without_an_initial_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)
    tool_result = server.call_result
    server.call_result = _task("completed", initial=True)
    server.overrides["tasks/get"] = lambda _request, payload: _response(
        payload["id"], _task("completed", result=tool_result)
    )
    delays: list[float] = []

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(mcp.asyncio, "sleep", record_sleep)
    assert asyncio.run(query_data_agent(**_arguments())) == tool_result
    assert delays == []
    assert _methods(server)[-2:] == ["tasks/get", "DELETE"]


@pytest.mark.parametrize(
    ("field", "value", "cancel"),
    [
        ("taskId", "", False),
        ("taskId", "bad\nid", False),
        ("status", [], True),
        ("status", "unknown", True),
        ("createdAt", "not-a-timestamp", True),
        ("lastUpdatedAt", "2026-01-01T00:00:00", True),
        ("ttlMs", -1, True),
        ("ttlMs", True, True),
        ("pollIntervalMs", -1, True),
        ("pollIntervalMs", True, True),
        ("pollIntervalMs", None, True),
    ],
)
def test_malformed_task_handles_fail_closed_and_cancel_when_identifiable(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object, cancel: bool
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)
    server.call_result = _task("working", initial=True, **{field: value})

    with pytest.raises(DataAgentMcpUnavailable, match="MCP response"):
        asyncio.run(query_data_agent(**_arguments()))
    assert "tasks/get" not in _methods(server)
    assert ("tasks/cancel" in _methods(server)) is cancel


@pytest.mark.parametrize("status", ["input_required", "failed", "cancelled"])
def test_unsupported_or_terminal_task_states_never_reach_the_caller(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)
    server.call_result = _task(status, initial=True)

    reason = "interactive input" if status == "input_required" else "tool execution failed"
    with pytest.raises(DataAgentMcpUnavailable, match=reason):
        asyncio.run(query_data_agent(**_arguments()))
    assert ("tasks/cancel" in _methods(server)) is (status == "input_required")
    assert "tasks/get" not in _methods(server)


def test_changed_task_identity_is_rejected_and_original_task_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=0)
    server.overrides["tasks/get"] = lambda _request, payload: _response(
        payload["id"], _task("completed", taskId="other-task", result=server.call_result)
    )

    with pytest.raises(DataAgentMcpUnavailable, match="MCP response"):
        asyncio.run(query_data_agent(**_arguments()))
    cancelled = next(item for item in server.calls if item["method"] == "tasks/cancel")
    assert cancelled["payload"]["params"] == {"taskId": "task-1"}


def test_failed_task_details_are_sanitized_and_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=0)
    server.overrides["tasks/get"] = lambda _request, payload: _response(
        payload["id"], _task("failed", error={"code": -32000, "message": f"private {_TOKEN}"})
    )

    with pytest.raises(DataAgentMcpUnavailable, match="tool execution failed") as caught:
        asyncio.run(query_data_agent(**_arguments()))
    _assert_sanitized(caught.value, _TOKEN, "private")
    assert _methods(server).count("tasks/get") == 1
    assert "tasks/cancel" not in _methods(server)


def test_task_timeout_cancels_within_the_original_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    clients = _install_transport(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=1000)
    before = time.monotonic()

    with pytest.raises(DataAgentMcpUnavailable, match="timed out"):
        asyncio.run(query_data_agent(**_arguments(timeout_seconds=0.15)))
    assert time.monotonic() - before < 0.4
    assert _methods(server)[-2:] == ["tasks/cancel", "DELETE"]
    assert "tasks/get" not in _methods(server)
    assert clients[0].is_closed and "authorization" not in clients[0].headers


def test_cancelled_poll_cancels_both_request_and_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    clients = _install_transport(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=0)

    async def run() -> None:
        started = asyncio.Event()

        async def block(_request: httpx.Request, _payload: object) -> httpx.Response:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        server.overrides["tasks/get"] = block
        query = asyncio.create_task(query_data_agent(**_arguments(timeout_seconds=2)))
        await asyncio.wait_for(started.wait(), 1)
        query.cancel()
        with pytest.raises(asyncio.CancelledError):
            await query

    asyncio.run(run())
    assert _methods(server)[-4:] == [
        "tasks/get", "notifications/cancelled", "tasks/cancel", "DELETE"
    ]
    assert clients[0].is_closed and "authorization" not in clients[0].headers


def test_failed_task_cancellation_is_logged_without_provider_details(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=1000)
    server.overrides["tasks/cancel"] = lambda _request, _payload: httpx.Response(
        500, text=f"private {_TOKEN}"
    )

    with pytest.raises(DataAgentMcpUnavailable, match="timed out") as caught:
        asyncio.run(query_data_agent(**_arguments(timeout_seconds=0.15)))
    assert "fabric_data_agent_task_cancel_unconfirmed" in caplog.text
    assert _TOKEN not in caplog.text and "private" not in caplog.text
    _assert_sanitized(caught.value, _TOKEN, "private")
    assert _methods(server)[-2:] == ["tasks/cancel", "DELETE"]


def test_scope_revocation_during_task_cancels_without_returning_a_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    _install_transport(monkeypatch, server)
    scope = Scope.unrestricted()

    def create(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        scope.dimensions["subscription"] = frozenset({"one"})  # type: ignore[index]
        return _response(payload["id"], _task("working", initial=True, pollIntervalMs=0))

    server.overrides["tools/call"] = create
    with pytest.raises(DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(query_data_agent(**_arguments(effective_scope=scope)))
    assert "tasks/get" not in _methods(server)
    assert _methods(server)[-2:] == ["tasks/cancel", "DELETE"]


def test_concurrent_extension_tasks_keep_user_tokens_and_task_ids_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _extension_server()
    clients = _install_transport(monkeypatch, server)

    def create(request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        suffix = request.headers["Authorization"][-1]
        return _response(
            payload["id"],
            _task("working", initial=True, taskId=f"task-{suffix}", pollIntervalMs=0),
        )

    def poll(request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        suffix = request.headers["Authorization"][-1]
        assert payload["params"] == {"taskId": f"task-{suffix}"}
        result = {"content": [{"type": "text", "text": suffix}]}
        return _response(payload["id"], _task("completed", taskId=f"task-{suffix}", result=result))

    server.overrides["tools/call"] = create
    server.overrides["tasks/get"] = poll

    async def run() -> list[dict[str, object]]:
        return await asyncio.gather(
            query_data_agent(**_arguments(_Delegation("delegated-token-A"))),
            query_data_agent(**_arguments(_Delegation("delegated-token-B"))),
        )

    results = asyncio.run(run())
    assert [item["content"][0]["text"] for item in results] == ["A", "B"]
    assert all(client.is_closed and "authorization" not in client.headers for client in clients)


def test_call_result_is_accepted_by_the_existing_gold_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from operations.gold_grounding_specialist import _parse_gold_findings

    server = _Server()
    _install_transport(monkeypatch, server)
    finding = {
        "finding_id": "finding-1",
        "resource_ids": ["/subscriptions/sub/resourceGroups/rg/providers/example/resource"],
        "citations": [
            {
                "gold_table": "gold_business_service_health",
                "row_key": "row-1",
                "as_of": "2026-09-01T00:00:00Z",
                "confidence": 0.9,
            }
        ],
        "scope_ok": True,
        "degraded": False,
        "degraded_reason": "",
        "summary": "gold finding",
    }
    server.call_result = {
        "content": [{"type": "text", "text": json.dumps(finding)}],
        "isError": False,
    }
    result = asyncio.run(query_data_agent(**_arguments()))
    parsed = _parse_gold_findings(result)
    assert len(parsed) == 1
    assert parsed[0].finding_id == "finding-1"
    assert parsed[0].summary == "gold finding"


@pytest.mark.parametrize(
    "scope",
    [
        None,
        object(),
        Scope.from_mapping({"subscription": ["one"]}),
        Scope.from_mapping({"subscription": ["one"]}).intersect(
            Scope.from_mapping({"subscription": ["two"]})
        ),
    ],
)
def test_restricted_or_invalid_scope_fails_before_delegation_and_transport(
    monkeypatch: pytest.MonkeyPatch, scope: object
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(query_data_agent(**_arguments(delegation, effective_scope=scope)))
    assert delegation.calls == 0
    assert clients == []
    assert server.calls == []


def test_scope_subclass_is_not_treated_as_an_authoritative_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _OtherScope(Scope):
        pass

    server = _Server()
    clients = _install_transport(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(
            query_data_agent(**_arguments(delegation, effective_scope=_OtherScope.unrestricted()))
        )
    assert delegation.calls == 0
    assert clients == []
    assert server.calls == []


def test_scope_is_rechecked_after_delegation_before_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    scope = Scope.unrestricted()

    class _ChangingDelegation:
        async def get_fabric_token(self) -> str:
            scope.dimensions["subscription"] = frozenset({"one"})  # type: ignore[index]
            return _TOKEN

    with pytest.raises(DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(
            query_data_agent(**_arguments(_ChangingDelegation(), effective_scope=scope))
        )
    assert clients == []
    assert server.calls == []


@pytest.mark.parametrize("stage", ["tools/call", "DELETE"])
def test_scope_revocation_during_call_or_cleanup_discards_result(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    scope = Scope.unrestricted()

    def revoke(_request: httpx.Request, payload: dict[str, object] | None) -> httpx.Response:
        scope.dimensions["subscription"] = frozenset({"one"})  # type: ignore[index]
        if payload is None:
            return httpx.Response(204)
        return _response(payload["id"], server.call_result)

    server.overrides[stage] = revoke
    with pytest.raises(DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(query_data_agent(**_arguments(effective_scope=scope)))
    assert _methods(server).count("tools/call") == 1
    assert _methods(server)[-1] == "DELETE"
    assert clients[0].is_closed


def test_scope_change_after_initialize_stops_query_and_closes_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    scope = Scope.unrestricted()

    def initialize(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        scope.dimensions["subscription"] = frozenset({"one"})  # type: ignore[index]
        return _response(payload["id"], server.initialize_result, session=True)

    server.overrides["initialize"] = initialize
    with pytest.raises(DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(query_data_agent(**_arguments(effective_scope=scope)))
    assert _methods(server) == ["initialize", "DELETE"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workspace_id", "../workspace"),
        ("workspace_id", "00000000-0000-0000-0000-000000000000"),
        ("data_agent_id", f"{_AGENT}/other"),
        ("tool_name", ""),
        ("question", "   "),
        ("timeout_seconds", 0),
        ("timeout_seconds", -1),
        ("timeout_seconds", float("nan")),
        ("timeout_seconds", float("inf")),
        ("timeout_seconds", True),
    ],
)
def test_invalid_input_fails_without_token_or_network(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments(delegation, **{field: value})))
    assert delegation.calls == 0
    assert clients == []
    assert server.calls == []


@pytest.mark.parametrize(
    ("binding", "value"),
    [
        ("FABRIC_WORKSPACE_ID", _OTHER),
        ("FABRIC_WORKSPACE_ID", "not-a-uuid"),
        ("FABRIC_GOLD_GROUNDING_AGENT_ID", _OTHER),
        ("FABRIC_GOLD_GROUNDING_TOOL_NAME", "another-tool"),
    ],
)
def test_setup_binding_conflict_fails_before_token_and_transport(
    monkeypatch: pytest.MonkeyPatch, binding: str, value: str
) -> None:
    monkeypatch.setenv(binding, value)
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(DataAgentMcpUnavailable, match="target"):
        asyncio.run(query_data_agent(**_arguments(delegation)))
    assert delegation.calls == 0
    assert clients == []
    assert server.calls == []


@pytest.mark.parametrize(
    "tools_result",
    [
        {"tools": []},
        {"tools": [_tool(name="not-approved")]},
        {"tools": [_tool(), _tool(name="another")]},
        {"tools": [_tool()], "nextCursor": "another-page"},
        {"tools": [_tool({"type": "array", "properties": {}, "required": []})]},
        {"tools": [_tool({"type": "object", "properties": {}, "required": ["q"]})]},
        {
            "tools": [
                _tool(
                    {
                        "type": "object",
                        "properties": {"q": {"type": "number"}},
                        "required": ["q"],
                    }
                )
            ]
        },
        {
            "tools": [
                _tool(
                    {
                        "type": "object",
                        "properties": {"q": {"type": "string"}, "r": {"type": "string"}},
                        "required": ["q", "r"],
                    }
                )
            ]
        },
        {"tools": [{**_tool(), "execution": {"taskSupport": "required"}}]},
        {"tools": [{**_tool(), "execution": {"taskSupport": "unknown"}}]},
    ],
)
def test_unapproved_or_ambiguous_tool_schema_is_never_called(
    monkeypatch: pytest.MonkeyPatch, tools_result: dict[str, object]
) -> None:
    server = _Server()
    server.tools_result = tools_result
    clients = _install_transport(monkeypatch, server)
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server) == ["initialize", "notifications/initialized", "tools/list", "DELETE"]
    assert clients[0].is_closed
    assert "authorization" not in clients[0].headers


@pytest.mark.parametrize(("status", "text"), [(401, "authentication"), (403, "denied")])
@pytest.mark.parametrize("stage", ["initialize", "tools/call"])
def test_authentication_and_authorization_fail_closed_without_retry(
    monkeypatch: pytest.MonkeyPatch, status: int, text: str, stage: str
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    server.overrides[stage] = lambda _request, _payload: httpx.Response(
        status, text=f"private server detail {_TOKEN}"
    )
    with pytest.raises(DataAgentMcpUnavailable, match=text) as caught:
        asyncio.run(query_data_agent(**_arguments()))
    _assert_sanitized(caught.value, _TOKEN, "private server detail")
    assert _methods(server).count(stage) == 1
    assert "notifications/cancelled" not in _methods(server)
    if stage == "initialize":
        assert _methods(server) == ["initialize"]
    else:
        assert _methods(server)[-1] == "DELETE"
    assert clients[0].is_closed


@pytest.mark.parametrize(
    "envelope",
    [
        {"jsonrpc": "2.0", "id": 999, "result": {"content": []}},
        {"jsonrpc": "2.0", "id": True, "result": {"content": []}},
        {"jsonrpc": "1.0", "id": 4, "result": {"content": []}},
        {"jsonrpc": "2.0", "id": 4, "result": {}, "error": {"code": 1, "message": "x"}},
        {"jsonrpc": "2.0", "id": 4, "result": []},
        {"jsonrpc": "2.0", "id": 4, "result": {"content": "not-an-array"}},
        {"jsonrpc": "2.0", "id": 4, "result": {"content": [], "isError": "false"}},
        {"jsonrpc": "2.0", "id": 4, "result": {"content": [{"type": "text"}]}},
    ],
)
def test_malformed_or_mismatched_response_is_rejected(
    monkeypatch: pytest.MonkeyPatch, envelope: object
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    server.overrides["tools/call"] = lambda _request, _payload: httpx.Response(
        200, json=envelope
    )
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server).count("tools/call") == 1
    assert _methods(server)[-1] == "DELETE"
    assert clients[0].is_closed


@pytest.mark.parametrize(
    "kind",
    ["jsonrpc", "tool", "duplicate-keys", "invalid-json", "NaN", "Infinity", "-Infinity"],
)
def test_untrusted_error_details_are_never_returned(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)

    def bad_response(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        if kind == "jsonrpc":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "error": {"code": -32000, "message": f"private {_TOKEN}"},
                },
            )
        if kind == "tool":
            return _response(
                payload["id"],
                {"isError": True, "content": [{"type": "text", "text": f"private {_TOKEN}"}]},
            )
        if kind == "duplicate-keys":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                content=b'{"jsonrpc":"2.0","id":4,"id":4,"result":{"content":[]}}',
            )
        if kind in {"NaN", "Infinity", "-Infinity"}:
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                text=f'{{"jsonrpc":"2.0","id":4,"result":{{"content":[],"extra":{kind}}}}}',
            )
        return httpx.Response(
            200, headers={"Content-Type": "application/json"}, text=f"invalid {_TOKEN}"
        )

    server.overrides["tools/call"] = bad_response
    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(query_data_agent(**_arguments()))
    _assert_sanitized(caught.value, _TOKEN, "private")
    assert _methods(server).count("tools/call") == 1


def test_delegation_and_network_exceptions_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)

    class _BrokenDelegation:
        async def get_fabric_token(self) -> str:
            raise RuntimeError(f"credential failure {_TOKEN}")

    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(query_data_agent(**_arguments(_BrokenDelegation())))
    _assert_sanitized(caught.value, _TOKEN, "credential failure")
    assert clients == []
    assert server.calls == []

    def network_error(_request: httpx.Request, _payload: object) -> httpx.Response:
        raise httpx.ReadError(f"network failure {_TOKEN}")

    server.overrides["tools/call"] = network_error
    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(query_data_agent(**_arguments()))
    _assert_sanitized(caught.value, _TOKEN, "network failure")
    assert _methods(server).count("tools/call") == 1
    assert clients[-1].is_closed


@pytest.mark.parametrize("token", ["", " ", "bad\r\nInjected: value", "Bearer value"])
def test_invalid_delegation_result_is_rejected_before_client_creation(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments(_Delegation(token))))
    assert clients == []
    assert server.calls == []


class _OpenStream(httpx.AsyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.closed = False

    async def __aiter__(self):
        for byte in self.data:
            yield bytes([byte])
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


def test_streaming_sse_processes_notifications_and_returns_before_stream_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    streams: list[_OpenStream] = []

    def sse(result: object, *, session: bool = False) -> Callable[..., httpx.Response]:
        def respond(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
            answer = json.dumps(
                {"jsonrpc": "2.0", "id": payload["id"], "result": result},
                ensure_ascii=False,
            )
            data = (
                ": heartbeat\r\n"
                "event: message\r\n"
                'data: {"jsonrpc":"2.0",\r\n'
                'data: "method":"notifications/progress","params":{"progress":1}}\r\n\r\n'
                f"event: message\r\ndata: {answer}\r\n\r\n"
            ).encode()
            stream = _OpenStream(data)
            streams.append(stream)
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}
            if session:
                headers["Mcp-Session-Id"] = _SESSION
            return httpx.Response(200, headers=headers, stream=stream)

        return respond

    server.overrides["initialize"] = sse(server.initialize_result, session=True)
    server.overrides["tools/list"] = sse(server.tools_result)
    server.overrides["tools/call"] = sse(server.call_result)
    result = asyncio.run(query_data_agent(**_arguments(timeout_seconds=2)))
    assert result == server.call_result
    assert len(streams) == 3
    assert all(stream.closed for stream in streams)


def test_mismatched_sse_response_id_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.overrides["tools/call"] = lambda _request, _payload: httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content=b'data: {"jsonrpc":"2.0","id":123,"result":{"content":[]}}\n\n',
    )
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server).count("tools/call") == 1
    assert _methods(server)[-1] == "DELETE"


@pytest.mark.parametrize("content_type", ["application/json", "text/event-stream"])
def test_oversized_response_is_rejected_without_retry(
    monkeypatch: pytest.MonkeyPatch, content_type: str
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)

    def respond(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        monkeypatch.setattr(mcp, "_MAX_RESPONSE_BYTES", 128)
        message = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"content": [{"type": "text", "text": "x" * 256}]},
            }
        )
        body = f"data: {message}\n\n" if content_type == "text/event-stream" else message
        return httpx.Response(200, headers={"Content-Type": content_type}, content=body.encode())

    server.overrides["tools/call"] = respond
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server).count("tools/call") == 1
    assert _methods(server)[-1] == "DELETE"


@pytest.mark.parametrize("content_type", ["application/json", "text/event-stream"])
@pytest.mark.parametrize("extra_bytes", [0, 1])
def test_streamed_response_exact_8_mib_boundary(
    monkeypatch: pytest.MonkeyPatch, content_type: str, extra_bytes: int
) -> None:
    class _ChunkedStream(httpx.AsyncByteStream):
        def __init__(self, content: bytes) -> None:
            self.content = content
            self.bytes_sent = 0
            self.closed = False

        async def __aiter__(self):
            for offset in range(0, len(self.content), 65536):
                chunk = self.content[offset : offset + 65536]
                self.bytes_sent += len(chunk)
                yield chunk

        async def aclose(self) -> None:
            self.closed = True

    server = _Server()
    clients = _install_transport(monkeypatch, server)
    streams: list[_ChunkedStream] = []
    expected_text_size = 0
    limit = 8 * 1024 * 1024
    assert mcp._MAX_RESPONSE_BYTES == limit

    def respond(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        nonlocal expected_text_size
        message = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"content": [{"type": "text", "text": ""}]},
            },
            separators=(",", ":"),
        ).encode()
        body = b"data: " + message + b"\n\n" if content_type == "text/event-stream" else message
        expected_text_size = limit + extra_bytes - len(body)
        body = body.replace(
            b'"text":""', b'"text":"' + b"x" * expected_text_size + b'"', 1
        )
        assert len(body) == limit + extra_bytes
        stream = _ChunkedStream(body)
        streams.append(stream)
        return httpx.Response(200, headers={"Content-Type": content_type}, stream=stream)

    server.overrides["tools/call"] = respond
    if extra_bytes:
        with pytest.raises(DataAgentMcpUnavailable) as caught:
            asyncio.run(query_data_agent(**_arguments()))
        _assert_sanitized(caught.value, _TOKEN, "x" * 64)
    else:
        result = asyncio.run(query_data_agent(**_arguments()))
        assert len(result["content"][0]["text"]) == expected_text_size
    assert len(streams) == 1 and streams[0].bytes_sent == limit + extra_bytes
    assert streams[0].closed
    assert _methods(server).count("tools/call") == 1
    assert _methods(server)[-1] == "DELETE"
    assert clients[0].is_closed and "authorization" not in clients[0].headers


@pytest.mark.parametrize("phase", ["json", "sse", "notification"])
@pytest.mark.parametrize(
    "encodings",
    [("gzip",), ("deflate",), ("br",), ("identity, gzip",), ("identity", "gzip"), ("",)],
)
def test_encoded_response_is_rejected_before_body_is_read(
    monkeypatch: pytest.MonkeyPatch, phase: str, encodings: tuple[str, ...]
) -> None:
    class _ProbeStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.reads = 0
            self.closed = False

        async def __aiter__(self):
            self.reads += 1
            yield gzip.compress(b"x" * 4096)

        async def aclose(self) -> None:
            self.closed = True

    server = _Server()
    clients = _install_transport(monkeypatch, server)
    stream = _ProbeStream()
    method = "notifications/initialized" if phase == "notification" else "tools/list"

    def respond(_request: httpx.Request, _payload: object) -> httpx.Response:
        monkeypatch.setattr(mcp, "_MAX_RESPONSE_BYTES", 256)
        content_type = "text/event-stream" if phase == "sse" else "application/json"
        headers = [("Content-Type", content_type)] + [
            ("Content-Encoding", encoding) for encoding in encodings
        ]
        return httpx.Response(
            202 if phase == "notification" else 200,
            headers=headers,
            stream=stream,
        )

    server.overrides[method] = respond
    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(query_data_agent(**_arguments()))
    assert stream.reads == 0
    assert stream.closed
    assert _methods(server).count(method) == 1
    assert _methods(server)[-1] == "DELETE"
    assert clients[0].is_closed and "authorization" not in clients[0].headers
    _assert_sanitized(caught.value, _TOKEN, "x" * 64)


@pytest.mark.parametrize("content_type", ["application/json", "text/event-stream"])
def test_explicit_identity_encoded_response_is_accepted(
    monkeypatch: pytest.MonkeyPatch, content_type: str
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)

    def respond(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        message = json.dumps(
            {"jsonrpc": "2.0", "id": payload["id"], "result": server.call_result}
        )
        body = f"data: {message}\n\n" if content_type == "text/event-stream" else message
        return httpx.Response(
            200,
            headers={"Content-Type": content_type, "Content-Encoding": "identity"},
            content=body.encode(),
        )

    server.overrides["tools/call"] = respond
    assert asyncio.run(query_data_agent(**_arguments())) == server.call_result
    assert _methods(server)[-1] == "DELETE"


@pytest.mark.parametrize(
    "event",
    [
        b'data: {"jsonrpc":"2.0","method":"notifications/progress","params":null}\n\n',
        b'data: {"jsonrpc":"2.0","id":4,"result":{"content":[{"type":"text","text":"\xff"}]}}\n\n',
    ],
)
def test_invalid_sse_notifications_and_utf8_are_rejected(
    monkeypatch: pytest.MonkeyPatch, event: bytes
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.overrides["tools/call"] = lambda _request, _payload: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, content=event
    )
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server).count("tools/call") == 1
    assert _methods(server)[-1] == "DELETE"


def test_sse_response_may_end_without_a_final_blank_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)

    def respond(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        message = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": server.call_result})
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=f"data: {message}".encode(),
        )

    server.overrides["tools/call"] = respond
    assert asyncio.run(query_data_agent(**_arguments())) == server.call_result


def test_stateless_session_has_no_session_header_or_delete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    server.overrides["initialize"] = lambda _request, payload: _response(
        payload["id"], server.initialize_result
    )
    assert asyncio.run(query_data_agent(**_arguments())) == server.call_result
    assert _methods(server) == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "server/discover",
        "tools/call",
    ]
    assert all("mcp-session-id" not in call["headers"] for call in server.calls)
    assert all(
        call["headers"]["mcp-protocol-version"] == "2025-06-18" for call in server.calls[1:]
    )
    assert clients[0].is_closed


@pytest.mark.parametrize("invalid", ["", "invalid session", "x" * 2049])
def test_invalid_session_id_fails_without_reusing_it(
    monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)
    server.overrides["initialize"] = lambda _request, payload: httpx.Response(
        200,
        headers={"Mcp-Session-Id": invalid},
        json={"jsonrpc": "2.0", "id": payload["id"], "result": server.initialize_result},
    )
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server) == ["initialize"]
    assert clients[0].is_closed


def test_session_and_protocol_mismatches_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.initialize_result["protocolVersion"] = "2024-11-05"
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server) == ["initialize", "DELETE"]
    assert "mcp-protocol-version" not in server.calls[-1]["headers"]

    server.calls.clear()
    server.initialize_result["protocolVersion"] = "2025-06-18"
    server.overrides["tools/list"] = lambda _request, payload: httpx.Response(
        200,
        headers={"Mcp-Session-Id": "different-session"},
        json={"jsonrpc": "2.0", "id": payload["id"], "result": server.tools_result},
    )
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server) == ["initialize", "notifications/initialized", "tools/list", "DELETE"]
    assert server.calls[-1]["headers"]["mcp-session-id"] == _SESSION


def test_redirect_is_not_followed_or_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    server.overrides["tools/call"] = lambda _request, _payload: httpx.Response(
        307, headers={"Location": "https://not-fabric.invalid/agent"}
    )
    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(query_data_agent(**_arguments()))
    assert _methods(server).count("tools/call") == 1
    assert all(call["url"] == _URL for call in server.calls)


def test_concurrent_requests_keep_delegations_and_sessions_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)

    async def initialize(request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        await asyncio.sleep(0.01)
        suffix = request.headers["Authorization"][-1]
        return httpx.Response(
            200,
            headers={"Mcp-Session-Id": f"session-{suffix}"},
            json={"jsonrpc": "2.0", "id": payload["id"], "result": server.initialize_result},
        )

    server.overrides["initialize"] = initialize

    async def run() -> list[dict[str, object]]:
        return await asyncio.gather(
            query_data_agent(**_arguments(_Delegation("delegated-token-A"))),
            query_data_agent(**_arguments(_Delegation("delegated-token-B"))),
        )

    assert asyncio.run(run()) == [server.call_result, server.call_result]
    for suffix in ("A", "B"):
        calls = [
            call
            for call in server.calls
            if call["headers"]["authorization"] == f"Bearer delegated-token-{suffix}"
        ]
        assert [call["method"] for call in calls] == [
            "initialize",
            "notifications/initialized",
            "tools/list",
            "server/discover",
            "tools/call",
            "DELETE",
        ]
        assert all(call["headers"]["mcp-session-id"] == f"session-{suffix}" for call in calls[1:])
    assert len(clients) == 2
    assert all(client.is_closed and "authorization" not in client.headers for client in clients)


def test_cancellation_notifies_pending_call_and_closes_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)

    async def run() -> None:
        started = asyncio.Event()

        async def block(_request: httpx.Request, _payload: object) -> httpx.Response:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        server.overrides["tools/call"] = block
        task = asyncio.create_task(query_data_agent(**_arguments(timeout_seconds=2)))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert _methods(server) == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "server/discover",
        "tools/call",
        "notifications/cancelled",
        "DELETE",
    ]
    assert server.calls[5]["payload"]["params"]["requestId"] == server.calls[4]["payload"]["id"]
    assert clients[0].is_closed
    assert "authorization" not in clients[0].headers


def test_cancelled_initialization_only_closes_the_partial_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)

    async def run() -> None:
        started = asyncio.Event()

        class _PendingInitialization(httpx.AsyncByteStream):
            def __init__(self) -> None:
                self.closed = False

            async def __aiter__(self):
                yield b": heartbeat\n\n"
                started.set()
                await asyncio.Event().wait()

            async def aclose(self) -> None:
                self.closed = True

        stream = _PendingInitialization()
        server.overrides["initialize"] = lambda _request, _payload: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream", "Mcp-Session-Id": _SESSION},
            stream=stream,
        )
        task = asyncio.create_task(query_data_agent(**_arguments(timeout_seconds=2)))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.closed

    asyncio.run(run())
    assert _methods(server) == ["initialize", "DELETE"]
    assert server.calls[-1]["headers"]["mcp-session-id"] == _SESSION
    assert "mcp-protocol-version" not in server.calls[-1]["headers"]
    assert clients[0].is_closed
    assert "authorization" not in clients[0].headers


def test_deadline_covers_token_and_network_and_still_attempts_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)

    class _SlowDelegation:
        async def get_fabric_token(self) -> str:
            await asyncio.sleep(1)
            return _TOKEN

    before = time.monotonic()
    with pytest.raises(DataAgentMcpUnavailable, match="timed out"):
        asyncio.run(query_data_agent(**_arguments(_SlowDelegation(), timeout_seconds=0.08)))
    assert time.monotonic() - before < 0.4
    assert server.calls == []
    assert clients == []

    async def block(_request: httpx.Request, _payload: object) -> httpx.Response:
        await asyncio.sleep(1)
        raise AssertionError("unreachable")

    server.overrides["tools/call"] = block
    before = time.monotonic()
    with pytest.raises(DataAgentMcpUnavailable, match="timed out"):
        asyncio.run(query_data_agent(**_arguments(timeout_seconds=0.15)))
    assert time.monotonic() - before < 0.4
    assert _methods(server).count("tools/call") == 1
    assert _methods(server)[-2:] == ["notifications/cancelled", "DELETE"]
    assert clients[0].is_closed


def test_one_deadline_is_shared_by_delegation_and_multiple_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)

    class _DelayedDelegation:
        async def get_fabric_token(self) -> str:
            await asyncio.sleep(0.09)
            return _TOKEN

    async def initialize(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        await asyncio.sleep(0.09)
        return _response(payload["id"], server.initialize_result, session=True)

    async def list_tools(_request: httpx.Request, payload: dict[str, object]) -> httpx.Response:
        await asyncio.sleep(0.09)
        return _response(payload["id"], server.tools_result)

    server.overrides["initialize"] = initialize
    server.overrides["tools/list"] = list_tools
    before = time.monotonic()
    with pytest.raises(DataAgentMcpUnavailable, match="timed out"):
        asyncio.run(query_data_agent(**_arguments(_DelayedDelegation(), timeout_seconds=0.3)))
    assert time.monotonic() - before < 0.7
    assert "tools/call" not in _methods(server)
    assert _methods(server)[-2:] == ["notifications/cancelled", "DELETE"]
    assert clients[0].is_closed


def test_cleanup_is_best_effort_and_bounded_by_the_same_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    clients = _install_transport(monkeypatch, server)

    async def block(_request: httpx.Request, _payload: object) -> httpx.Response:
        await asyncio.sleep(1)
        raise AssertionError("unreachable")

    server.overrides["tools/call"] = block
    server.overrides["notifications/cancelled"] = block
    server.overrides["DELETE"] = block
    before = time.monotonic()
    with pytest.raises(DataAgentMcpUnavailable, match="timed out"):
        asyncio.run(query_data_agent(**_arguments(timeout_seconds=0.15)))
    assert time.monotonic() - before < 0.4
    assert _methods(server).count("tools/call") == 1
    assert clients[0].is_closed
    assert "authorization" not in clients[0].headers


def test_client_close_is_attempted_even_if_the_deadline_has_expired() -> None:
    async def run() -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200)))
        await mcp._close_client(client, deadline=asyncio.get_running_loop().time() - 1, budget=0.01)
        assert client.is_closed

    asyncio.run(run())


def _workload_arguments(provider: object | None = None, **overrides: object) -> dict[str, Any]:
    return {
        "workspace_id": _WORKSPACE,
        "data_agent_id": _AGENT,
        "tool_name": _TOOL,
        "question": "What changed?",
        "token_provider": provider if provider is not None else _Delegation(),
        **overrides,
    }


def test_workload_query_runs_the_documented_handshake_without_a_user_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    provider = _Delegation()

    result = asyncio.run(mcp.query_data_agent_as_workload(**_workload_arguments(provider)))

    assert result == server.call_result
    assert provider.calls == 1
    assert _methods(server) == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "server/discover",
        "tools/call",
        "DELETE",
    ]
    assert server.calls[0]["headers"]["authorization"] == f"Bearer {_TOKEN}"


def test_user_path_still_rejects_a_restricted_scope_after_the_workload_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _install_transport(monkeypatch, server)
    with pytest.raises(DataAgentMcpUnavailable, match="unrestricted"):
        asyncio.run(
            query_data_agent(
                **_arguments(effective_scope=Scope.from_mapping({"subscription": ["sub-a"]}))
            )
        )
    assert server.calls == []


def test_workload_token_requests_the_fabric_scope_and_does_not_keep_the_token() -> None:
    requested: list[tuple[object, ...]] = []

    class Credential:
        def get_token(self, *scopes: object) -> Any:
            requested.append(scopes)
            return type("Token", (), {"token": _TOKEN})()

    provider = mcp.WorkloadFabricToken(Credential())

    assert asyncio.run(provider.get_fabric_token()) == _TOKEN
    assert requested == [("https://api.fabric.microsoft.com/.default",)]
    assert _TOKEN not in repr(vars(provider))
