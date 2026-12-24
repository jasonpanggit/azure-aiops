"""Complete user-delegated Data Agent MCP lifecycle contract (FIQ-02/FIQ-03).

NAME CLASH NOTE: ``tests/test_data_agent_mcp_client.py`` (pre-03.8, 139 tests)
shares this file's basename.  ``tests/phase_03_8/__init__.py`` makes this directory
a package (modules import as ``phase_03_8.test_*``), which keeps the two modules
distinct under pytest's default import mode.  Do not remove that ``__init__.py``.

Reporting: RED contracts here are *expected failures* (strict ``xfail`` marks that
name the missing behaviour), so the repository-wide CI run stays green while the
contract is red; under ``PHASE_03_8_EXIT=1`` the marks are stripped and they fail
hard (see ``conftest.py``).

Interface under test (plan 15 review correction)
    Everything is exercised through the EXISTING public entry point
    ``fabric.data_agent_mcp_client.query_data_agent`` with ``httpx.MockTransport``
    fakes.  No proposed class name (``DataAgentMcpClient``, ``DataAgentOutcome``,
    ``DataAgentSessionBinding``, ``DataAgentTaskBinding``) is pinned any more: the
    existing function already implements initialize, initialized notification,
    tools/list, server/discover, tools/call, tasks/get, tasks/cancel, a deadline
    that covers cleanup, session DELETE and header disposal, and never retries.

GREEN today (real tests against the existing code)
    The full lifecycle order, task polling under one session, deadline -> cancel ->
    DELETE, no retry on 401/403 and on every other HTTP failure, caller cancellation,
    concurrent-user header isolation, an already-expired deadline or a closed network
    guard making zero token/network calls, a task id from another task being
    rejected, no token state surviving the call, and the async/no-token public
    surface.  The exhaustive protocol tests stay in the pre-existing file.

RED today (genuinely missing behaviour; Plan 07 owns it)
    A bounded retry of transient failures, a circuit that opens after repeated
    failures (zero calls afterwards), and failures carrying a closed outcome
    (``exc.outcome`` in the shared vocabulary).  The empty/stale/conflicting result
    classification is asserted in ``test_fallback_matrix.py`` (call_tool rows), where
    the classification is consumed; here those results are only required to pass
    through once, unretried.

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
# GREEN: more behaviour of the EXISTING interface (formerly pinned to proposed names)
# --------------------------------------------------------------------------- #


def test_an_already_expired_deadline_makes_zero_token_and_zero_network_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replaces the expired-binding contract: expiry is the request deadline."""

    server = FakeServer()
    _install(monkeypatch, server)
    delegation = Delegation()

    with pytest.raises(DataAgentMcpUnavailable, match="timed out"):
        asyncio.run(_query(delegation, timeout_seconds=1e-9))

    assert delegation.calls == 0 and server.calls == []


def test_a_closed_network_guard_makes_zero_network_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    _install(monkeypatch, server)

    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(_query(before_network=lambda: False))

    assert server.calls == []


@pytest.mark.parametrize("status", [404, 500, 503])
def test_other_http_failures_are_not_retried_and_do_not_leak_the_body(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    server = FakeServer()
    clients = _install(monkeypatch, server)
    server.overrides["tools/call"] = lambda _r, _p: httpx.Response(status, text="private detail")

    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(_query())

    assert server.methods.count("tools/call") == 1
    assert "private detail" not in str(caught.value)
    assert server.methods[-1] == "DELETE" and clients[0].is_closed


@pytest.mark.parametrize("terminal", ["empty", "stale", "conflicting"])
def test_empty_stale_and_conflicting_results_pass_through_once_and_are_never_retried(
    monkeypatch: pytest.MonkeyPatch, terminal: str
) -> None:
    """The closed-outcome classification of these is asserted in test_fallback_matrix.py."""

    server = FakeServer()
    _install(monkeypatch, server)
    server.call_result = {"content": [], "isError": False, "structuredContent": {"status": terminal}}

    assert asyncio.run(_query()) == server.call_result
    assert server.methods.count("tools/call") == 1


def test_a_task_id_that_is_not_the_one_started_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """A task id is only honoured for the task of this request's own session."""

    server = FakeServer(tasks=True)
    clients = _install(monkeypatch, server)
    server.call_result = _task("working", initial=True)
    final = {"content": [{"type": "text", "text": "someone else's"}], "isError": False}
    server.overrides["tasks/get"] = lambda _r, payload: _rpc(
        payload["id"], _task("completed", taskId="task-of-another-request", result=final)
    )

    async def instant(_delay: float) -> None:
        return None

    monkeypatch.setattr(mcp.asyncio, "sleep", instant)

    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(_query())

    assert server.methods[-1] == "DELETE" and clients[0].is_closed


def test_concurrent_task_polls_stay_inside_their_own_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer(tasks=True)
    _install(monkeypatch, server)
    server.call_result = _task("working", initial=True)
    final = {"content": [{"type": "text", "text": "done"}], "isError": False}
    server.overrides["tasks/get"] = lambda _r, payload: _rpc(payload["id"], _task("completed", result=final))
    issued = iter(["session-A", "session-B"])

    def initialize(_request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "tasks": {"requests": {"tools": {"call": {}}}}},
            "serverInfo": {"name": "Fabric", "version": "1"},
        }
        return httpx.Response(
            200,
            headers={"Mcp-Session-Id": next(issued)},
            json={"jsonrpc": "2.0", "id": payload["id"], "result": result},
        )

    server.overrides["initialize"] = initialize

    class Named(Delegation):
        def __init__(self, token: str) -> None:
            super().__init__()
            self.token = token

        async def get_fabric_token(self) -> str:
            return self.token

    async def scenario() -> None:
        await asyncio.gather(_query(Named("user-one-token")), _query(Named("user-two-token")))

    asyncio.run(scenario())

    sessions_by_user: dict[str, set[str]] = {}
    for call in server.calls[1:]:
        if call["method"] in {"tasks/get", "tools/call"}:
            sessions_by_user.setdefault(call["headers"]["authorization"], set()).add(
                call["headers"].get("mcp-session-id", "")
            )
    assert all(len(sessions) == 1 for sessions in sessions_by_user.values())
    assert len(set().union(*sessions_by_user.values())) == 2


def test_no_token_state_survives_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    clients = _install(monkeypatch, server)

    asyncio.run(_query())

    assert TOKEN.casefold() not in repr(vars(mcp)).casefold()
    assert "authorization" not in clients[0].headers


# --------------------------------------------------------------------------- #
# RED (Plan 07): genuinely missing behaviour, asserted through query_data_agent
# --------------------------------------------------------------------------- #

AWAITING_PLAN_07 = pytest.mark.xfail(
    strict=True,
    reason=(
        "Plan 07 has not yet added this behaviour to query_data_agent "
        "(the existing client never retries, has no circuit and raises an unclassified error)"
    ),
)


@AWAITING_PLAN_07
def test_retry_allowlist_retries_only_transient_failures_within_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    outcomes = iter([httpx.Response(503), None])

    def flaky(_request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        failure = next(outcomes)
        return failure if failure is not None else _rpc(payload["id"], server.call_result)

    server.overrides["tools/call"] = flaky

    assert asyncio.run(_query()) == server.call_result
    assert server.methods.count("tools/call") == 2  # exactly one bounded retry


@AWAITING_PLAN_07
def test_circuit_opens_after_repeated_failures_and_then_makes_zero_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    server.overrides["tools/call"] = lambda _r, _p: httpx.Response(503)
    delegation = Delegation()

    async def scenario() -> None:
        for _ in range(8):
            with pytest.raises(DataAgentMcpUnavailable):
                await _query(delegation)

    asyncio.run(scenario())
    token_calls, network_calls = delegation.calls, len(server.calls)

    with pytest.raises(DataAgentMcpUnavailable):
        asyncio.run(_query(delegation))

    assert delegation.calls == token_calls, "open circuit must not request a delegated token"
    assert len(server.calls) == network_calls, "open circuit must not reach the network"


@AWAITING_PLAN_07
@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "denied"), (403, "denied"), (404, "unavailable"), (503, "unavailable")],
)
def test_failures_carry_a_closed_outcome_without_provider_detail(
    monkeypatch: pytest.MonkeyPatch, status: int, expected: str
) -> None:
    server = FakeServer()
    _install(monkeypatch, server)
    server.overrides["tools/call"] = lambda _r, _p: httpx.Response(status, text="private detail")

    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(_query())

    outcome = getattr(caught.value, "outcome", None)
    assert outcome == expected and outcome in CLOSED_OUTCOMES
    assert "private detail" not in repr(caught.value)
    assert server.methods.count("tools/call") == 1


@AWAITING_PLAN_07
def test_deadline_failure_carries_the_timeout_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer(tasks=True)
    _install(monkeypatch, server)
    server.call_result = _task("working", initial=True, pollIntervalMs=1000)

    with pytest.raises(DataAgentMcpUnavailable) as caught:
        asyncio.run(_query(timeout_seconds=0.15))

    assert getattr(caught.value, "outcome", None) == "timeout"
    assert server.methods[-2:] == ["tasks/cancel", "DELETE"]
