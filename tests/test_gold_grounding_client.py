from __future__ import annotations

import asyncio
import inspect
import json
import time
import traceback
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from api.scope import SCOPE_DIMENSIONS, Scope
from fabric import data_agent_mcp_client as mcp
from fabric.gold_grounding_client import (
    GoldGroundingToolError,
    GoldGroundingUnavailable,
    query_gold_grounding,
)
from operations.gold_grounding_metrics import GoldGroundingMetrics

_WORKSPACE_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_AGENT_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_OTHER_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_TOOL_NAME = "DataAgent_AI_Ops_Data_Agent"
_TOKEN = "synthetic.delegated-user-token"
_SECRET = "PRIVATE_PROVIDER_DETAIL"


@pytest.fixture(autouse=True)
def _clear_setup_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "FABRIC_WORKSPACE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ):
        monkeypatch.delenv(name, raising=False)


class _Delegation:
    def __init__(self) -> None:
        self.calls = 0

    async def get_fabric_token(self) -> str:
        self.calls += 1
        return _TOKEN


class _Server:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self.overrides: dict[str, Callable[..., Any]] = {}
        self.tool_name = _TOOL_NAME
        self.schema: object = {
            "type": "object",
            "properties": {"prompt_text": {"type": "string"}},
            "required": ["prompt_text"],
        }
        self.result = {"isError": False, "content": [{"type": "text", "text": "ok"}]}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(await request.aread()) if request.method == "POST" else None
        method = payload["method"] if payload else request.method
        self.calls.append((method, payload))
        override = self.overrides.get(method)
        if override is not None:
            response = override(request, payload)
            return await response if inspect.isawaitable(response) else response
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {
                    "tools": {},
                    "tasks": {"requests": {"tools": {"call": {}}}},
                },
                "serverInfo": {"name": "Fabric", "version": "1"},
            }
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "session-1"},
                json={"jsonrpc": "2.0", "id": payload["id"], "result": result},
            )
        if method in {"notifications/initialized", "notifications/cancelled"}:
            return httpx.Response(202)
        if method == "tools/list":
            result = {
                "tools": [{
                    "name": self.tool_name,
                    "inputSchema": self.schema,
                    "execution": {"taskSupport": "optional"},
                }]
            }
        elif method == "server/discover":
            result = {"capabilities": {"extensions": {}}}
        elif method == "tools/call":
            result = self.result
        elif method == "DELETE":
            return httpx.Response(204)
        else:
            raise AssertionError(f"Unexpected method {method}")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})


def _install_server(monkeypatch: pytest.MonkeyPatch, server: _Server) -> None:
    original = httpx.AsyncClient

    def factory(*args: object, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(server)
        return original(*args, **kwargs)

    monkeypatch.setattr(mcp.httpx, "AsyncClient", factory)


def _arguments(delegation: object | None = None, **overrides: object) -> dict[str, Any]:
    return {
        "workspace_id": _WORKSPACE_ID,
        "data_agent_id": _AGENT_ID,
        "tool_name": _TOOL_NAME,
        "question": "what changed?",
        "delegation": delegation if delegation is not None else _Delegation(),
        "effective_scope": Scope.unrestricted(),
        **overrides,
    }


def _query(delegation: object | None = None, **overrides: object) -> dict[str, object]:
    return asyncio.run(query_gold_grounding(**_arguments(delegation, **overrides)))


def _assert_sanitized(exc: BaseException) -> None:
    rendered = "".join(traceback.format_exception(exc))
    for secret in (_TOKEN, _SECRET, "PRIVATE_REQUEST"):
        assert secret not in str(exc)
        assert secret not in rendered
    assert exc.__cause__ is None
    assert exc.__context__ is None


def _methods(server: _Server) -> list[str]:
    return [method for method, _payload in server.calls]


def test_public_interface_requires_request_scoped_delegation_and_scope() -> None:
    signature = inspect.signature(query_gold_grounding)
    assert inspect.iscoroutinefunction(query_gold_grounding)
    assert list(signature.parameters) == [
        "workspace_id",
        "data_agent_id",
        "tool_name",
        "question",
        "delegation",
        "effective_scope",
        "timeout_seconds",
    ]
    assert mcp.DEFAULT_DATA_AGENT_TIMEOUT_SECONDS == 60.0
    assert signature.parameters["timeout_seconds"].default == mcp.DEFAULT_DATA_AGENT_TIMEOUT_SECONDS
    with pytest.raises(TypeError, match="token"):
        query_gold_grounding(**_arguments(), token=_TOKEN)


def test_query_returns_result_and_discovers_question_property(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server()
    _install_server(monkeypatch, server)
    delegation = _Delegation()

    result = _query(delegation)

    assert result == server.result
    assert delegation.calls == 1
    assert _methods(server) == [
        "initialize", "notifications/initialized", "tools/list",
        "server/discover", "tools/call", "DELETE"
    ]
    initialize = server.calls[0][1]
    assert initialize["params"]["capabilities"] == {}
    call = server.calls[4][1]
    assert call["params"] == {"name": _TOOL_NAME, "arguments": {"prompt_text": "what changed?"}}


def test_unsupported_task_input_is_reported_without_provider_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable(**_kwargs: object) -> dict[str, object]:
        raise mcp.DataAgentMcpUnavailable(
            "Fabric Data Agent task requires unsupported interactive input"
        )

    monkeypatch.setattr("fabric.gold_grounding_client.query_data_agent", unavailable)
    with pytest.raises(GoldGroundingUnavailable, match="task requires interactive input"):
        _query()


def test_inactive_capacity_is_reported_by_the_gold_facade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable(**_kwargs: object) -> dict[str, object]:
        raise mcp.DataAgentMcpUnavailable("Fabric Data Agent capacity is inactive")

    monkeypatch.setattr("fabric.gold_grounding_client.query_data_agent", unavailable)
    with pytest.raises(GoldGroundingUnavailable, match="capacity is inactive") as exc:
        _query()
    _assert_sanitized(exc.value)


@pytest.mark.parametrize(
    ("target", "unexpected"),
    [
        ("workspace_id", _OTHER_ID),
        ("data_agent_id", _OTHER_ID),
        ("tool_name", "DataAgent_unapproved"),
        ("tool_name", "dataagent_ai_ops_data_agent"),
    ],
)
def test_conflicting_targets_fail_before_delegation_or_transport(
    monkeypatch: pytest.MonkeyPatch, target: str, unexpected: str
) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_TOOL_NAME", _TOOL_NAME)
    server = _Server()
    _install_server(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(GoldGroundingUnavailable, match="target conflicts with setup") as exc:
        _query(delegation, **{target: unexpected})
    _assert_sanitized(exc.value)
    assert delegation.calls == 0
    assert server.calls == []


@pytest.mark.parametrize("variable", ["FABRIC_WORKSPACE_ID", "FABRIC_GOLD_GROUNDING_AGENT_ID"])
def test_invalid_setup_ids_fail_before_delegation(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE_ID)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT_ID)
    monkeypatch.setenv(variable, "invalid-id")
    server = _Server()
    _install_server(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(GoldGroundingUnavailable, match="target conflicts with setup"):
        _query(delegation)
    assert delegation.calls == 0
    assert server.calls == []


@pytest.mark.parametrize("target", ["workspace_id", "data_agent_id", "tool_name"])
@pytest.mark.parametrize("invalid", [None, "", " "])
def test_incomplete_targets_fail_before_delegation(
    monkeypatch: pytest.MonkeyPatch, target: str, invalid: str | None
) -> None:
    server = _Server()
    _install_server(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(GoldGroundingUnavailable, match="target conflicts with setup"):
        _query(delegation, **{target: invalid})
    assert delegation.calls == 0
    assert server.calls == []


def test_equivalent_setup_ids_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", _WORKSPACE_ID.upper())
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", _AGENT_ID.upper())
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_TOOL_NAME", _TOOL_NAME)
    server = _Server()
    _install_server(monkeypatch, server)
    assert _query() == server.result


@pytest.mark.parametrize("dimension", SCOPE_DIMENSIONS)
def test_restricted_scopes_fail_before_transport_and_token(
    monkeypatch: pytest.MonkeyPatch, dimension: str
) -> None:
    server = _Server()
    _install_server(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(GoldGroundingUnavailable, match="restricted scope") as exc:
        _query(delegation, effective_scope=Scope.from_mapping({dimension: ["restricted"]}))
    _assert_sanitized(exc.value)
    assert delegation.calls == 0
    assert server.calls == []


@pytest.mark.parametrize("effective_scope", [None, object(), "unrestricted"])
def test_missing_or_invalid_scope_fails_closed(
    monkeypatch: pytest.MonkeyPatch, effective_scope: object
) -> None:
    server = _Server()
    _install_server(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(GoldGroundingUnavailable, match="effective scope unavailable"):
        _query(delegation, effective_scope=effective_scope)
    assert delegation.calls == 0
    assert server.calls == []


def test_scope_subclass_cannot_spoof_unrestricted(monkeypatch: pytest.MonkeyPatch) -> None:
    class _SpoofedScope(Scope):
        def is_unrestricted(self) -> bool:
            return True

    server = _Server()
    _install_server(monkeypatch, server)
    delegation = _Delegation()
    with pytest.raises(GoldGroundingUnavailable, match="effective scope unavailable"):
        _query(delegation, effective_scope=_SpoofedScope.from_mapping({"subscription": ["x"]}))
    assert delegation.calls == 0
    assert server.calls == []


@pytest.mark.parametrize("method", ["initialize", "tools/list", "tools/call"])
@pytest.mark.parametrize(
    ("status_code", "message"),
    [
        (400, "Fabric Data Agent HTTP request failed"),
        (401, "Fabric Data Agent authentication failed (HTTP 401)"),
        (403, "Fabric Data Agent access denied (HTTP 403)"),
        (404, "Fabric Data Agent HTTP request failed"),
        (422, "Fabric Data Agent HTTP request failed"),
        (429, "Fabric Data Agent HTTP request failed"),
        (500, "Fabric Data Agent HTTP request failed"),
        (503, "Fabric Data Agent HTTP request failed"),
    ],
)
def test_http_failures_never_retry_and_are_sanitized(
    monkeypatch: pytest.MonkeyPatch, method: str, status_code: int, message: str
) -> None:
    server = _Server()
    server.overrides[method] = lambda _request, _payload: httpx.Response(
        status_code, json={"detail": _SECRET}
    )
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable) as exc:
        _query()
    assert str(exc.value) == message
    _assert_sanitized(exc.value)
    assert _methods(server).count(method) == 1
    assert _methods(server).count("tools/call") <= 1


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (httpx.ConnectError(_SECRET), "Gold-grounding Data Agent network request failed"),
        (httpx.ReadTimeout(_SECRET), "Gold grounding deadline exceeded"),
    ],
)
@pytest.mark.parametrize("method", ["initialize", "tools/list", "tools/call"])
def test_network_and_timeout_failures_never_retry(
    monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str, method: str
) -> None:
    server = _Server()

    def fail(_request: httpx.Request, _payload: object) -> httpx.Response:
        raise error

    server.overrides[method] = fail
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable) as exc:
        _query()
    assert str(exc.value) == reason
    _assert_sanitized(exc.value)
    assert _methods(server).count(method) == 1
    assert _methods(server).count("tools/call") <= 1


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "not an object",
        {},
        {"jsonrpc": "1.0", "id": 4, "result": {"content": []}},
        {"jsonrpc": "2.0", "id": 2, "result": {"content": []}},
        {"jsonrpc": "2.0", "id": True, "result": {"content": []}},
        {"jsonrpc": "2.0", "id": 4},
        {"jsonrpc": "2.0", "id": 4, "result": None},
        {"jsonrpc": "2.0", "id": 4, "result": []},
        {"jsonrpc": "2.0", "id": 4, "result": {}},
        {"jsonrpc": "2.0", "id": 4, "result": {"content": None}},
        {"jsonrpc": "2.0", "id": 4, "result": {"content": "not a list"}},
        {"jsonrpc": "2.0", "id": 4, "result": {"content": [], "isError": "false"}},
        {"jsonrpc": "2.0", "id": 4, "error": []},
        {"jsonrpc": "2.0", "id": 4, "error": None, "result": {"content": []}},
        {"jsonrpc": "2.0", "id": 4, "error": {}, "result": {"content": []}},
    ],
)
def test_malformed_mcp_responses_fail_without_retry(
    monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    server = _Server()
    server.overrides["tools/call"] = lambda _request, _payload: httpx.Response(200, json=payload)
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable, match="Malformed Gold-grounding MCP response") as exc:
        _query()
    _assert_sanitized(exc.value)
    assert _methods(server).count("tools/call") == 1


def test_invalid_json_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server()
    server.overrides["tools/call"] = lambda _request, _payload: httpx.Response(
        200, headers={"Content-Type": "application/json"}, content=b"{invalid"
    )
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable, match="Malformed Gold-grounding MCP response"):
        _query()
    assert _methods(server).count("tools/call") == 1


@pytest.mark.parametrize(
    "error",
    [
        {"code": -32602, "message": _SECRET},
        {
            "code": -32003,
            "message": "OpenAI usage disallowed: DisallowedForStoreDataCrossGeo",
            "data": {"requestId": "PRIVATE_REQUEST"},
        },
        {"code": -32602, "message": "OpenAI usage disallowed: DisallowedForStoreDataCrossGeo"},
        {"code": -32003, "message": f"DisallowedForStoreDataCrossGeo {_SECRET}"},
    ],
)
def test_rpc_errors_including_cross_region_are_generic_and_not_retried(
    monkeypatch: pytest.MonkeyPatch, error: dict[str, object]
) -> None:
    server = _Server()
    server.overrides["tools/call"] = lambda _request, payload: httpx.Response(
        200, json={"jsonrpc": "2.0", "id": payload["id"], "error": error}
    )
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable, match="Gold-grounding MCP protocol error") as exc:
        _query()
    _assert_sanitized(exc.value)
    assert "DisallowedForStoreDataCrossGeo" not in str(exc.value)
    assert _methods(server).count("tools/call") == 1


@pytest.mark.parametrize("content", [None, [], ["unexpected"], [{}], [{"type": "text", "text": _SECRET}]])
def test_tool_errors_are_generic_even_without_usable_content(
    monkeypatch: pytest.MonkeyPatch, content: object
) -> None:
    server = _Server()
    server.result = {"isError": True, "content": content}
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingToolError, match="Gold-grounding MCP tool error") as exc:
        _query()
    _assert_sanitized(exc.value)
    assert _methods(server).count("tools/call") == 1


@pytest.mark.parametrize(
    ("name", "schema"),
    [
        ("unapproved", {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}),
        (_TOOL_NAME, {"type": "object", "properties": {"q": {"type": "integer"}}, "required": ["q"]}),
        (_TOOL_NAME, {"type": "object", "properties": {"q": {"type": "string"}}, "required": []}),
    ],
)
def test_unapproved_tool_or_schema_never_executes(
    monkeypatch: pytest.MonkeyPatch, name: str, schema: object
) -> None:
    server = _Server()
    server.tool_name, server.schema = name, schema
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable, match="tool or question schema is not approved"):
        _query()
    assert "tools/call" not in _methods(server)


def test_sse_result_is_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server()
    server.overrides["tools/call"] = lambda _request, payload: httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text=f'data: {json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": server.result})}\n\n',
    )
    _install_server(monkeypatch, server)
    assert _query() == server.result
    assert _methods(server).count("tools/call") == 1


@pytest.mark.parametrize("method", ["initialize", "tools/list", "tools/call"])
def test_cancellation_propagates_and_never_retries(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    server = _Server()
    started = asyncio.Event()

    async def block(_request: httpx.Request, _payload: object) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    server.overrides[method] = block
    _install_server(monkeypatch, server)

    async def run() -> None:
        task = asyncio.create_task(query_gold_grounding(**_arguments()))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert _methods(server).count(method) == 1
    assert _methods(server).count("tools/call") <= 1
    if method != "initialize":
        assert _methods(server)[-2:] == ["notifications/cancelled", "DELETE"]


def test_deadline_includes_delegation_and_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    class _SlowDelegation:
        async def get_fabric_token(self) -> str:
            await asyncio.Event().wait()
            return _TOKEN

    server = _Server()
    _install_server(monkeypatch, server)
    started = time.monotonic()
    with pytest.raises(GoldGroundingUnavailable, match="deadline exceeded") as exc:
        _query(_SlowDelegation(), timeout_seconds=0.1)
    _assert_sanitized(exc.value)
    assert time.monotonic() - started < 1
    assert server.calls == []


@pytest.mark.parametrize(
    "error",
    [
        mcp.DataAgentMcpUnavailable(f"{_TOKEN} {_SECRET}"),
        RuntimeError(f"{_TOKEN} {_SECRET}"),
    ],
)
def test_unknown_delegation_and_transport_exceptions_are_closed(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    async def fail(**_kwargs: object) -> dict[str, object]:
        raise error

    monkeypatch.setattr("fabric.gold_grounding_client.query_data_agent", fail)
    with pytest.raises(GoldGroundingUnavailable, match="Data Agent unavailable") as exc:
        _query()
    _assert_sanitized(exc.value)


def test_raw_token_is_not_a_valid_delegation(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server()
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable, match="user delegation unavailable") as exc:
        _query(_TOKEN)
    _assert_sanitized(exc.value)
    assert server.calls == []


def test_credential_provider_failure_is_sanitized_before_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FailingDelegation:
        async def get_fabric_token(self) -> str:
            raise RuntimeError(f"{_TOKEN} {_SECRET}")

    server = _Server()
    _install_server(monkeypatch, server)
    with pytest.raises(GoldGroundingUnavailable, match="user delegation unavailable") as exc:
        _query(_FailingDelegation())
    _assert_sanitized(exc.value)
    assert server.calls == []


def test_untrusted_string_subclass_cannot_escape_error_sanitization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _MaliciousMessage(str):
        def __hash__(self) -> int:
            raise RuntimeError(f"{_TOKEN} {_SECRET}")

    async def fail(**_kwargs: object) -> dict[str, object]:
        raise mcp.DataAgentMcpUnavailable(_MaliciousMessage("unexpected"))

    monkeypatch.setattr("fabric.gold_grounding_client.query_data_agent", fail)
    with pytest.raises(GoldGroundingUnavailable, match="Data Agent unavailable") as exc:
        _query()
    _assert_sanitized(exc.value)


def test_metrics_record_query_uses_only_low_cardinality_attributes() -> None:
    class _Counter:
        def __init__(self) -> None:
            self.calls: list[tuple[int, dict | None]] = []

        def add(self, value: int, attributes: dict | None = None) -> None:
            self.calls.append((value, attributes))

    class _Histogram:
        def __init__(self) -> None:
            self.calls: list[tuple[float, dict | None]] = []

        def record(self, value: float, attributes: dict | None = None) -> None:
            self.calls.append((value, attributes))

    class _Meter:
        def __init__(self) -> None:
            self.created_counters: dict[str, _Counter] = {}
            self.created_histograms: dict[str, _Histogram] = {}

        def create_counter(self, name: str, **_kwargs) -> _Counter:
            counter = _Counter()
            self.created_counters[name] = counter
            return counter

        def create_histogram(self, name: str, **_kwargs) -> _Histogram:
            histogram = _Histogram()
            self.created_histograms[name] = histogram
            return histogram

    meter = _Meter()
    metrics = GoldGroundingMetrics(meter=meter)

    metrics.record_query(
        degraded=True,
        degraded_reason="this-reason-string-is-deliberately-longer-than-forty-characters",
        citation_count=3,
        duration_ms=12.5,
    )
    metrics.record_query(
        degraded=True,
        degraded_reason="unparseable Gold evidence",
        citation_count=0,
        duration_ms=8.0,
    )
    reasons = (
        ("Gold grounding caller token missing", "Gold grounding caller token missing"),
        ("Gold grounding effective scope unavailable", "Gold grounding effective scope unavailable"),
        ("Gold grounding evidence limit exceeded", "Gold grounding evidence limit exceeded"),
        ("Gold grounding deadline exceeded", "Gold grounding deadline exceeded"),
        ("Gold grounding capacity exhausted", "Gold grounding capacity exhausted"),
        (
            "Gold grounding task requires interactive input",
            "Gold grounding task requires interactive input",
        ),
        (
            "Gold grounding source isolation unavailable for restricted scope",
            "Gold grounding source isolation unavailable for restricted scope",
        ),
        (
            "Fabric Data Agent authentication failed (HTTP 401)",
            "Fabric Data Agent authentication failed (HTTP 401)",
        ),
        ("Fabric Data Agent access denied (HTTP 403)", "Fabric Data Agent access denied (HTTP 403)"),
        ("Fabric Data Agent capacity is inactive", "Fabric Data Agent capacity is inactive"),
        (
            "Fabric Data Agent endpoint unavailable (HTTP 404)",
            "Fabric Data Agent endpoint unavailable (HTTP 404)",
        ),
        (
            (
                "Fabric Data Agent blocked by cross-region Azure OpenAI storage policy "
                "(DisallowedForStoreDataCrossGeo)"
            ),
            (
                "Fabric Data Agent blocked by cross-region Azure OpenAI storage policy "
                "(DisallowedForStoreDataCrossGeo)"
            ),
        ),
        ("Fabric Data Agent returned HTTP 429 after 3 attempts", "Fabric Data Agent rate limited"),
        ("Fabric Data Agent returned HTTP 503 after 3 attempts", "Fabric Data Agent HTTP error"),
        (
            "Gold-grounding Data Agent network request failed after 3 attempts",
            "Gold-grounding Data Agent network request failed",
        ),
        (
            "Gold-grounding Data Agent request timed out after 3 attempts",
            "Gold-grounding Data Agent request timed out",
        ),
        ("Gold grounding user delegation unavailable", "other"),
        (
            "Gold grounding inventory validation unavailable",
            "Gold grounding inventory validation unavailable",
        ),
        (
            "Gold grounding inventory conflicts detected",
            "Gold grounding inventory conflicts detected",
        ),
        ("Gold grounding narration budget exhausted", "Gold grounding narration budget exhausted"),
        ("Gold-grounding Data Agent network request failed", "other"),
        ("Fabric Data Agent HTTP request failed", "other"),
    )
    for reason, _expected in reasons:
        metrics.record_query(
            degraded=True,
            degraded_reason=reason,
            citation_count=0,
            duration_ms=0.0,
        )
    metrics.record_scope_violation()

    assert meter.created_counters["gold_grounding.queries"].calls == [
        (1, {"degraded": "True"})
    ] * (2 + len(reasons))
    assert meter.created_histograms["gold_grounding.query.duration"].calls == [
        (12.5, {"degraded": "True"}),
        (8.0, {"degraded": "True"}),
    ] + [(0.0, {"degraded": "True"})] * len(reasons)
    assert meter.created_histograms["gold_grounding.citations.count"].calls == [
        (3, None),
        (0, None),
    ] + [(0, None)] * len(reasons)
    assert meter.created_counters["gold_grounding.degraded"].calls == [
        (1, {"reason": "other"}),
        (1, {"reason": "unparseable Gold evidence"}),
    ] + [(1, {"reason": expected}) for _reason, expected in reasons]
    assert meter.created_counters["gold_grounding.scope_violations.blocked"].calls == [
        (1, None)
    ]
