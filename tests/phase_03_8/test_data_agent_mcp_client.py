"""Complete user-delegated Data Agent MCP lifecycle contract (FIQ-02/FIQ-03).

NAME CLASH NOTE: ``tests/test_data_agent_mcp_client.py`` (pre-03.8, 139 tests)
shares this file's basename.  ``tests/phase_03_8/__init__.py`` makes this directory
a package (modules import as ``phase_03_8.test_*``), which keeps the two modules
distinct under pytest's default import mode.  Do not remove that ``__init__.py``.

Reporting: RED contracts here are *expected failures* (``pytest.xfail`` from the
shared ``require_interface`` helper), so the repository-wide CI run stays green
while the contract is red.  They execute for real once Plan 07 delivers the
interface.

What is GREEN today
    A lifecycle *conformance* subset against the existing request-scoped
    ``query_data_agent`` (initialize -> initialized notification -> tools/list ->
    server/discover -> tools/call -> tasks/get -> tasks/cancel on deadline ->
    session DELETE -> header disposal), proving the pre-03.8 transport already
    honours the contract Plan 07 must keep.  The exhaustive protocol tests stay in
    the pre-existing file; they are not duplicated here.

What is RED by design (Plan 07 owns it)
    ``DataAgentMcpClient``, ``DataAgentSessionBinding``, ``DataAgentTaskBinding``
    and ``DataAgentOutcome`` do not exist in ``fabric.data_agent_mcp_client``.
    Those tests fail with "Phase 03.8 production interface missing".  Constructor
    and method names below are the proposal in 03.8-PATTERNS "New Source Symbol
    Registry" and may be refined by Plan 07; the *behaviours* are the contract:
    session/task binding, retry allowlist (transient only), circuit-open zero
    calls, closed outcomes, cancellation and disposal.

Anti-analog: ``fabric.gold_grounding_client`` (one-shot synchronous, static tool
name, ``token`` argument, ``time.sleep``) must not be the model for any of it.

Everything runs against ``httpx.MockTransport``; no network, no credential.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from api.scope import Scope
from fabric import data_agent_mcp_client as mcp
from fabric.data_agent_mcp_client import DataAgentMcpUnavailable, query_data_agent

WORKSPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
AGENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
TOOL = "DataAgent_AI_Ops_Data_Agent"
SESSION = "session-03-8"
TOKEN = "synthetic-delegated-token-0123456789"
URL = f"https://api.fabric.microsoft.com/v1/mcp/workspaces/{WORKSPACE}/dataagents/{AGENT}/agent"
CLOSED_OUTCOMES = (
    "ok", "empty", "partial", "denied", "stale", "timeout",
    "malformed", "conflicting", "unavailable", "cancelled",
)  # fmt: skip


@pytest.fixture(autouse=True)
def _clear_setup_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("FABRIC_WORKSPACE_ID", "FABRIC_GOLD_GROUNDING_AGENT_ID", "FABRIC_GOLD_GROUNDING_TOOL_NAME"):
        monkeypatch.delenv(name, raising=False)


class Delegation:
    def __init__(self) -> None:
        self.calls = 0

    async def get_fabric_token(self) -> str:
        self.calls += 1
        return TOKEN


def _rpc(request_id: object, result: object, *, session: bool = False) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"Mcp-Session-Id": SESSION} if session else None,
        json={"jsonrpc": "2.0", "id": request_id, "result": result},
    )


def _tool() -> dict[str, object]:
    return {
        "name": TOOL,
        "inputSchema": {
            "type": "object",
            "properties": {"prompt_text": {"type": "string"}},
            "required": ["prompt_text"],
        },
        "execution": {"taskSupport": "optional"},
    }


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


class FakeServer:
    """Minimal Fabric Data Agent MCP server with an independent call log."""

    def __init__(self, *, tasks: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.overrides: dict[str, Callable[[httpx.Request, dict[str, Any]], Any]] = {}
        extensions = {"io.modelcontextprotocol/tasks": {}} if tasks else {}
        self.discover = {"capabilities": {"extensions": extensions}}
        self.call_result: dict[str, object] = {
            "content": [{"type": "text", "text": "grounded"}],
            "isError": False,
        }

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads((await request.aread()).decode()) if request.method == "POST" else {}
        method = payload.get("method", request.method)
        self.calls.append({"method": method, "headers": dict(request.headers), "payload": payload})
        if method in self.overrides:
            response = self.overrides[method](request, payload)
            return await response if inspect.isawaitable(response) else response
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}, "tasks": {"requests": {"tools": {"call": {}}}}},
                "serverInfo": {"name": "Fabric", "version": "1"},
            }
            return _rpc(payload["id"], result, session=True)
        if method in {"notifications/initialized", "notifications/cancelled"}:
            return httpx.Response(202)
        if method == "tools/list":
            return _rpc(payload["id"], {"tools": [_tool()]})
        if method == "server/discover":
            return _rpc(payload["id"], self.discover)
        if method == "tools/call":
            return _rpc(payload["id"], self.call_result)
        if method == "tasks/cancel":
            return _rpc(payload["id"], {"resultType": "complete"})
        if method == "DELETE":
            return httpx.Response(204)
        raise AssertionError(f"unexpected MCP method {method}")

    @property
    def methods(self) -> list[str]:
        return [call["method"] for call in self.calls]


def _install(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> list[httpx.AsyncClient]:
    original = httpx.AsyncClient
    clients: list[httpx.AsyncClient] = []

    def factory(*args: object, **kwargs: Any) -> httpx.AsyncClient:
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        kwargs["transport"] = httpx.MockTransport(server)
        client = original(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(mcp.httpx, "AsyncClient", factory)
    return clients


def _query(delegation: Delegation | None = None, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "workspace_id": WORKSPACE,
        "data_agent_id": AGENT,
        "tool_name": TOOL,
        "question": "What changed?",
        "delegation": delegation or Delegation(),
        "effective_scope": Scope.unrestricted(),
    }
    arguments.update(overrides)
    return query_data_agent(**arguments)


# --------------------------------------------------------------------------- #
# GREEN: the existing transport already honours the lifecycle contract
# --------------------------------------------------------------------------- #


def test_one_normal_call_runs_the_complete_lifecycle_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    clients = _install(monkeypatch, server)
    delegation = Delegation()

    result = asyncio.run(_query(delegation))

    assert result == server.call_result
    assert delegation.calls == 1
    assert server.methods == [
        "initialize", "notifications/initialized", "tools/list", "server/discover", "tools/call", "DELETE",
    ]  # fmt: skip
    # The question tool and its input property are discovered, never hard-coded.
    assert server.calls[4]["payload"]["params"] == {"name": TOOL, "arguments": {"prompt_text": "What changed?"}}
    # The session is closed and the authorization header disposed.
    assert clients[0].is_closed
    assert "authorization" not in clients[0].headers


def test_task_backed_call_polls_tasks_get_under_the_same_session(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer(tasks=True)
    _install(monkeypatch, server)
    server.call_result = _task("working", initial=True)
    final = {"content": [{"type": "text", "text": "done"}], "isError": False}
    states = iter([_task("working"), _task("completed", result=final)])
    server.overrides["tasks/get"] = lambda _r, payload: _rpc(payload["id"], next(states))

    async def instant(_delay: float) -> None:
        return None

    monkeypatch.setattr(mcp.asyncio, "sleep", instant)

    assert asyncio.run(_query()) == final
    assert server.methods[-4:] == ["tools/call", "tasks/get", "tasks/get", "DELETE"]
    session_ids = {call["headers"].get("mcp-session-id") for call in server.calls[1:]}
    assert session_ids == {SESSION}


def test_deadline_cancels_the_task_then_closes_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer(tasks=True)
    clients = _install(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=1000)
    started = time.monotonic()

    with pytest.raises(DataAgentMcpUnavailable, match="timed out"):
        asyncio.run(_query(timeout_seconds=0.15))

    assert time.monotonic() - started < 0.5
    assert server.methods[-2:] == ["tasks/cancel", "DELETE"]
    assert clients[0].is_closed and "authorization" not in clients[0].headers


@pytest.mark.parametrize("status", [401, 403])
def test_authentication_and_authorization_failures_are_never_retried(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    server.overrides["tools/call"] = lambda _r, _p: httpx.Response(status, text=f"detail {TOKEN}")

    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(_query())

    assert server.methods.count("tools/call") == 1
    assert TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None


def test_cancelled_caller_notifies_the_server_and_closes_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    clients = _install(monkeypatch, server)
    started = asyncio.Event()

    async def hang(_request: httpx.Request, _payload: dict[str, Any]) -> httpx.Response:
        started.set()
        await asyncio.sleep(30)
        return httpx.Response(500)

    server.overrides["tools/call"] = hang

    async def scenario() -> None:
        task = asyncio.create_task(_query())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    assert "notifications/cancelled" in server.methods
    assert server.methods[-1] == "DELETE"
    assert clients[0].is_closed


def test_session_headers_are_not_shared_between_concurrent_users(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    _install(monkeypatch, server)

    class Named(Delegation):
        def __init__(self, token: str) -> None:
            super().__init__()
            self.token = token

        async def get_fabric_token(self) -> str:
            return self.token

    async def scenario() -> None:
        await asyncio.gather(_query(Named("user-one-token")), _query(Named("user-two-token")))

    asyncio.run(scenario())

    by_token: dict[str, set[str]] = {}
    for call in server.calls:
        by_token.setdefault(call["headers"]["authorization"], set()).add(call["headers"].get("mcp-session-id", ""))
    assert set(by_token) == {"Bearer user-one-token", "Bearer user-two-token"}


def test_public_surface_has_no_token_parameter_and_is_async() -> None:
    assert inspect.iscoroutinefunction(query_data_agent)
    assert "token" not in inspect.signature(query_data_agent).parameters
    assert inspect.iscoroutinefunction(mcp.UserDelegation.get_fabric_token)


# --------------------------------------------------------------------------- #
# RED (Plan 07): the bound session/task client and closed outcomes
# --------------------------------------------------------------------------- #


@pytest.fixture
def plan07(fakes: Any) -> Any:
    return fakes.require_interface(
        "fabric.data_agent_mcp_client",
        "DataAgentMcpClient",
        "DataAgentSessionBinding",
        "DataAgentTaskBinding",
        "DataAgentOutcome",
    )


def _binding(plan07: Any, **overrides: Any) -> Any:
    values: dict[str, Any] = {
        "provider": "fabric-data-agent-gold",
        "principal_hash": "p" * 64,
        "scope_fingerprint": "scope-fp-0123456789abcdef",
        "request_id": "request-0001",
        "expires_in_seconds": 30,
    }
    values.update(overrides)
    return plan07.DataAgentSessionBinding(**values)


def _client(plan07: Any, **overrides: Any) -> Any:
    values: dict[str, Any] = {"workspace_id": WORKSPACE, "data_agent_id": AGENT, "tool_name": TOOL}
    values.update(overrides)
    return plan07.DataAgentMcpClient(**values)


async def _run(plan07: Any, client: Any, delegation: Delegation, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "question": "What changed?",
        "delegation": delegation,
        "effective_scope": Scope.unrestricted(),
        "binding": _binding(plan07),
        "timeout_seconds": 5.0,
    }
    arguments.update(overrides)
    return await client.query(**arguments)


def test_session_binding_is_immutable_pseudonymous_and_credential_free(plan07: Any) -> None:
    binding = _binding(plan07)

    with pytest.raises((AttributeError, TypeError, ValueError)):
        binding.scope_fingerprint = "other"
    rendered = repr(binding).casefold()
    for forbidden in ("token", "bearer", "authorization", SESSION):
        assert forbidden.casefold() not in rendered
    assert binding.provider == "fabric-data-agent-gold"


def test_task_binding_is_pinned_to_its_session_and_expiry(plan07: Any) -> None:
    session = _binding(plan07)
    task = plan07.DataAgentTaskBinding(task_id="task-1", session=session)

    assert task.session == session
    with pytest.raises((ValueError, TypeError)):
        plan07.DataAgentTaskBinding(task_id="", session=session)
    other = _binding(plan07, request_id="request-0002")
    assert not task.matches(other), "a task id must never be honoured under another request's session"


def test_expired_binding_makes_zero_token_and_zero_network_calls(
    plan07: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    delegation = Delegation()

    outcome = asyncio.run(_run(plan07, _client(plan07), delegation, binding=_binding(plan07, expires_in_seconds=0)))

    assert outcome.outcome == "timeout"
    assert delegation.calls == 0 and server.calls == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "denied"), (403, "denied"), (404, "unavailable")],
)
def test_client_maps_permanent_http_failures_to_closed_outcomes_without_retry(
    plan07: Any, monkeypatch: pytest.MonkeyPatch, status: int, expected: str
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    server.overrides["tools/call"] = lambda _r, _p: httpx.Response(status, text="private detail")

    outcome = asyncio.run(_run(plan07, _client(plan07), Delegation()))

    assert outcome.outcome == expected and outcome.outcome in CLOSED_OUTCOMES
    assert server.methods.count("tools/call") == 1
    assert "private detail" not in repr(outcome)


def test_retry_allowlist_retries_only_transient_failures_within_budget(
    plan07: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    responses = iter([httpx.Response(503), httpx.Response(200, json={"jsonrpc": "2.0", "id": 5, "result": {}})])

    def flaky(_request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        first = next(responses)
        if first.status_code == 503:
            return first
        return _rpc(payload["id"], server.call_result)

    server.overrides["tools/call"] = flaky

    outcome = asyncio.run(_run(plan07, _client(plan07), Delegation()))

    assert outcome.outcome == "ok"
    assert server.methods.count("tools/call") == 2  # exactly one bounded retry


@pytest.mark.parametrize("terminal", ["empty", "stale", "conflicting"])
def test_empty_stale_and_conflicting_results_are_never_retried(
    plan07: Any, monkeypatch: pytest.MonkeyPatch, terminal: str
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    server.call_result = {"content": [], "isError": False, "structuredContent": {"status": terminal}}

    outcome = asyncio.run(_run(plan07, _client(plan07), Delegation()))

    assert outcome.outcome == terminal
    assert server.methods.count("tools/call") == 1


def test_circuit_opens_after_repeated_failures_and_then_makes_zero_calls(
    plan07: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    server.overrides["tools/call"] = lambda _r, _p: httpx.Response(503)
    client = _client(plan07)
    delegation = Delegation()

    async def scenario() -> None:
        for _ in range(8):
            await _run(plan07, client, delegation)

    asyncio.run(scenario())
    token_calls, network_calls = delegation.calls, len(server.calls)

    outcome = asyncio.run(_run(plan07, client, delegation))

    assert outcome.outcome == "unavailable"
    assert delegation.calls == token_calls, "open circuit must not request a delegated token"
    assert len(server.calls) == network_calls, "open circuit must not reach the network"


def test_caller_cancellation_yields_cancelled_outcome_after_task_cancel_and_cleanup(
    plan07: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer(tasks=True)
    clients = _install(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=1000)

    async def scenario() -> Any:
        task = asyncio.create_task(_run(plan07, _client(plan07), Delegation(), timeout_seconds=0.15))
        return await task

    outcome = asyncio.run(scenario())

    assert outcome.outcome in {"timeout", "cancelled"}
    assert server.methods[-2:] == ["tasks/cancel", "DELETE"]
    assert clients[0].is_closed and "authorization" not in clients[0].headers


def test_client_instances_never_retain_a_token_between_requests(
    plan07: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    client = _client(plan07)

    asyncio.run(_run(plan07, client, Delegation()))

    state = repr(vars(client)).casefold()
    assert TOKEN.casefold() not in state and "bearer" not in state
