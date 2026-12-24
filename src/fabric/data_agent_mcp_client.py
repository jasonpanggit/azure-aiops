"""Request-scoped, user-delegated MCP access to a published Fabric Data Agent.

The caller must supply a trusted delegation bound to the authenticated user and
an already-authorized effective scope. This transport does not establish user
identity, delegated consent, deployment approval, or source-level permissions.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import datetime
from enum import Enum, auto
from typing import Protocol

import httpx

from api.scope import Scope
from fabric._data_agent_bindings import (
    canonical_fabric_id,
    validate_setup_fabric_targets,
)
from fabric._strict_json import loads_strict_json

__all__ = [
    "DEFAULT_DATA_AGENT_TIMEOUT_SECONDS",
    "DataAgentMcpUnavailable",
    "UserDelegation",
    "WorkloadFabricToken",
    "query_data_agent",
    "query_data_agent_as_workload",
]

DEFAULT_DATA_AGENT_TIMEOUT_SECONDS = 60.0
_PROTOCOL_VERSION = "2025-06-18"
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_SESSION_ID_LENGTH = 2048
_MAX_TOKEN_LENGTH = 65536
_MAX_TASK_ID_LENGTH = 2048
_MAX_TASK_MILLISECONDS = 2**53 - 1
_TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
_DEFAULT_POLL_SECONDS = 1.0
_MIN_POLL_SECONDS = 0.05
_CLEANUP_RESERVE_SECONDS = 0.2
_CLEANUP_STEP_SECONDS = 0.05

logger = logging.getLogger("aiops.fabric.data_agent_mcp")


class UserDelegation(Protocol):
    """Provide a Fabric token for the current authenticated user's request.

    Implementations must obtain a user-delegated token for
    ``https://api.fabric.microsoft.com/.default`` through an approved exchange.
    The caller owns the delegation's lifetime; this client neither accepts a
    bearer token as an argument nor persists the returned token.
    """

    async def get_fabric_token(self) -> str:
        """Return the request-bound user's Fabric access token."""
        ...


class DataAgentMcpUnavailable(RuntimeError):
    """The Data Agent request was denied, invalid, or unavailable."""


class WorkloadFabricToken:
    """Fabric token for the API's workload identity (not a user delegation).

    Wraps a synchronous Azure credential. The token is requested per query for
    ``https://api.fabric.microsoft.com/.default`` and is never stored.
    """

    def __init__(self, credential: object) -> None:
        self._credential = credential

    async def get_fabric_token(self) -> str:
        access = await asyncio.to_thread(
            self._credential.get_token,  # type: ignore[attr-defined]
            "https://api.fabric.microsoft.com/.default",
        )
        return str(access.token)


class _NetworkDeadlineTransport(httpx.AsyncBaseTransport):
    def __init__(
        self, transport: httpx.AsyncBaseTransport, before_network: Callable[[], bool]
    ) -> None:
        self._transport = transport
        self._before_network = before_network

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self._before_network():
            raise httpx.TimeoutException("Pilot request deadline exceeded", request=request)
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self._transport.aclose()


class _Reason(Enum):
    SCOPE = auto()
    TARGET = auto()
    INPUT = auto()
    DELEGATION = auto()
    AUTHENTICATION = auto()
    DENIED = auto()
    CAPACITY_INACTIVE = auto()
    HTTP = auto()
    NETWORK = auto()
    TIMEOUT = auto()
    PROTOCOL = auto()
    RPC = auto()
    METHOD_NOT_FOUND = auto()
    TOOL = auto()
    TOOL_RESULT = auto()
    TASK_INPUT = auto()
    UNAVAILABLE = auto()


_MESSAGES = {
    _Reason.SCOPE: "Fabric Data Agent requires an unrestricted effective scope",
    _Reason.TARGET: "Fabric Data Agent target is invalid or conflicts with setup",
    _Reason.INPUT: "Fabric Data Agent request parameters are invalid",
    _Reason.DELEGATION: "Fabric Data Agent user delegation is unavailable",
    _Reason.AUTHENTICATION: "Fabric Data Agent authentication failed (HTTP 401)",
    _Reason.DENIED: "Fabric Data Agent access denied (HTTP 403)",
    _Reason.CAPACITY_INACTIVE: "Fabric Data Agent capacity is inactive",
    _Reason.HTTP: "Fabric Data Agent HTTP request failed",
    _Reason.NETWORK: "Fabric Data Agent network request failed",
    _Reason.TIMEOUT: "Fabric Data Agent request timed out",
    _Reason.PROTOCOL: "Malformed or unsupported Fabric Data Agent MCP response",
    _Reason.RPC: "Fabric Data Agent MCP request failed",
    _Reason.METHOD_NOT_FOUND: "Fabric Data Agent MCP request failed",
    _Reason.TOOL: "Fabric Data Agent tool or question schema is not approved",
    _Reason.TOOL_RESULT: "Fabric Data Agent tool execution failed",
    _Reason.TASK_INPUT: "Fabric Data Agent task requires unsupported interactive input",
    _Reason.UNAVAILABLE: "Fabric Data Agent is unavailable",
}


class _Failure(Exception):
    def __init__(self, reason: _Reason) -> None:
        self.reason = reason


def _require_unrestricted(scope: object) -> None:
    if type(scope) is not Scope or not Scope.is_unrestricted(scope):
        raise _Failure(_Reason.SCOPE)


def _validate_targets(
    workspace_id: str, data_agent_id: str, tool_name: str
) -> tuple[str, str]:
    try:
        workspace = canonical_fabric_id(workspace_id, "workspace ID")
        agent = canonical_fabric_id(data_agent_id, "Data Agent ID")
        if not isinstance(tool_name, str) or not tool_name or tool_name != tool_name.strip():
            raise ValueError
        validate_setup_fabric_targets(
            workspace,
            gold_grounding_agent_id=agent,
            gold_grounding_tool_name=tool_name,
        )
    except (TypeError, ValueError):
        raise _Failure(_Reason.TARGET) from None
    return workspace, agent


def _validate_timeout(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Failure(_Reason.INPUT)
    try:
        seconds = float(value)
    except (OverflowError, ValueError):
        raise _Failure(_Reason.INPUT) from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise _Failure(_Reason.INPUT)
    return seconds


async def _delegated_token(delegation: UserDelegation) -> str:
    """Keep arbitrary credential-provider exceptions outside the public error."""
    try:
        token = await delegation.get_fabric_token()
    except Exception:  # noqa: BLE001
        raise _Failure(_Reason.DELEGATION) from None
    if (
        not isinstance(token, str)
        or len(token) > _MAX_TOKEN_LENGTH
        or re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", token) is None
    ):
        raise _Failure(_Reason.DELEGATION)
    return token


def _decode_json(value: bytes | str) -> object:
    try:
        text = value.decode("utf-8") if isinstance(value, bytes) else value
        return loads_strict_json(text)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _Failure(_Reason.PROTOCOL) from None


def _rpc_result(
    message: object, request_id: int, *, allow_notification: bool
) -> dict[str, object] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise _Failure(_Reason.PROTOCOL)
    if "method" in message:
        method = message["method"]
        params = message.get("params")
        if (
            not allow_notification
            or not isinstance(method, str)
            or not method.startswith("notifications/")
            or "id" in message
            or "result" in message
            or "error" in message
            or ("params" in message and not isinstance(params, (dict, list)))
        ):
            raise _Failure(_Reason.PROTOCOL)
        return None
    if type(message.get("id")) is not int or message["id"] != request_id:
        raise _Failure(_Reason.PROTOCOL)
    if ("result" in message) == ("error" in message):
        raise _Failure(_Reason.PROTOCOL)
    if "error" in message:
        error = message["error"]
        if (
            not isinstance(error, dict)
            or type(error.get("code")) is not int
            or not isinstance(error.get("message"), str)
        ):
            raise _Failure(_Reason.PROTOCOL)
        if error["code"] == -32601 and error["message"].startswith(
            "Internal error CapacityNotActive."
        ):
            raise _Failure(_Reason.CAPACITY_INACTIVE)
        if error["code"] == -32601:
            raise _Failure(_Reason.METHOD_NOT_FOUND)
        raise _Failure(_Reason.RPC)
    result = message["result"]
    if not isinstance(result, dict):
        raise _Failure(_Reason.PROTOCOL)
    return result


def _require_identity_encoding(response: httpx.Response) -> None:
    encodings = response.headers.get_list("Content-Encoding")
    if len(encodings) > 1 or (encodings and encodings[0].strip().lower() != "identity"):
        raise _Failure(_Reason.PROTOCOL)


async def _read_limited(response: httpx.Response) -> bytes:
    _require_identity_encoding(response)
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
            raise _Failure(_Reason.PROTOCOL)
        body.extend(chunk)
    return bytes(body)


class _SseLines:
    def __init__(self) -> None:
        self.buffer = bytearray()
        self.scanned = 0
        self.first = True

    def feed(self, chunk: bytes, *, final: bool = False) -> Iterator[str]:
        self.buffer.extend(chunk)
        consumed = 0
        position = self.scanned
        while True:
            breaks = [
                index
                for index in (
                    self.buffer.find(b"\n", position),
                    self.buffer.find(b"\r", position),
                )
                if index >= 0
            ]
            if not breaks:
                position = len(self.buffer)
                break
            boundary = min(breaks)
            if self.buffer[boundary] == 13 and boundary + 1 == len(self.buffer) and not final:
                position = boundary
                break
            end = boundary + 1
            if self.buffer[boundary : boundary + 2] == b"\r\n":
                end += 1
            raw = bytes(self.buffer[consumed:boundary])
            consumed = end
            position = end
            yield self._decode(raw)
        if final and consumed < len(self.buffer):
            yield self._decode(bytes(self.buffer[consumed:]))
            consumed = len(self.buffer)
            position = consumed
        del self.buffer[:consumed]
        self.scanned = position - consumed

    def _decode(self, value: bytes) -> str:
        encoding = "utf-8-sig" if self.first else "utf-8"
        self.first = False
        try:
            return value.decode(encoding)
        except UnicodeDecodeError:
            raise _Failure(_Reason.PROTOCOL) from None


async def _sse_lines(response: httpx.Response) -> AsyncIterator[str]:
    _require_identity_encoding(response)
    lines = _SseLines()
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > _MAX_RESPONSE_BYTES:
            raise _Failure(_Reason.PROTOCOL)
        for line in lines.feed(chunk):
            yield line
    for line in lines.feed(b"", final=True):
        yield line


async def _read_sse(response: httpx.Response, request_id: int) -> dict[str, object]:
    event_type = ""
    data: list[str] = []

    def event_result() -> dict[str, object] | None:
        if not data or event_type not in ("", "message"):
            return None
        return _rpc_result(_decode_json("\n".join(data)), request_id, allow_notification=True)

    async for line in _sse_lines(response):
        if not line:
            result = event_result()
            if result is not None:
                return result
            event_type = ""
            data.clear()
            continue
        if line.startswith(":"):
            continue
        field, separator, value = line.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if field == "event":
            event_type = value
        elif field == "data":
            data.append(value)
    result = event_result()
    if result is None:
        raise _Failure(_Reason.PROTOCOL)
    return result


def _question_property(result: dict[str, object], approved_tool: str) -> tuple[str, bool]:
    tools = result.get("tools")
    if "nextCursor" in result or not isinstance(tools, list) or len(tools) != 1:
        raise _Failure(_Reason.TOOL)
    tool = tools[0]
    if not isinstance(tool, dict) or tool.get("name") != approved_tool:
        raise _Failure(_Reason.TOOL)
    execution = tool.get("execution")
    support: object = None
    if execution is not None:
        if not isinstance(execution, dict):
            raise _Failure(_Reason.TOOL)
        support = execution.get("taskSupport")
        if support is not None and support not in ("optional", "forbidden"):
            raise _Failure(_Reason.TOOL)
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise _Failure(_Reason.TOOL)
    properties = schema.get("properties")
    required = schema.get("required")
    if not isinstance(properties, dict) or not isinstance(required, list) or len(required) != 1:
        raise _Failure(_Reason.TOOL)
    name = required[0]
    if not isinstance(name, str) or not name.strip():
        raise _Failure(_Reason.TOOL)
    definition = properties.get(name)
    if not isinstance(definition, dict) or definition.get("type") != "string":
        raise _Failure(_Reason.TOOL)
    return name, support != "forbidden"


def _validate_tool_result(result: dict[str, object]) -> dict[str, object]:
    if result.get("resultType") not in (None, "complete"):
        raise _Failure(_Reason.PROTOCOL)
    is_error = result.get("isError", False)
    if not isinstance(is_error, bool):
        raise _Failure(_Reason.PROTOCOL)
    if is_error:
        raise _Failure(_Reason.TOOL_RESULT)
    content = result.get("content")
    if not isinstance(content, list):
        raise _Failure(_Reason.PROTOCOL)
    for block in content:
        if (
            not isinstance(block, dict)
            or not isinstance(block.get("type"), str)
            or not block["type"]
        ):
            raise _Failure(_Reason.PROTOCOL)
        if block["type"] == "text" and not isinstance(block.get("text"), str):
            raise _Failure(_Reason.PROTOCOL)
    return result


def _task_id(result: dict[str, object]) -> str:
    value = result.get("taskId")
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_TASK_ID_LENGTH
        or value != value.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise _Failure(_Reason.PROTOCOL)
    return value


def _task_state(
    result: dict[str, object], *, expected_id: str, initial: bool
) -> tuple[str, float]:
    if _task_id(result) != expected_id:
        raise _Failure(_Reason.PROTOCOL)
    if result.get("resultType") != ("task" if initial else "complete"):
        raise _Failure(_Reason.PROTOCOL)
    status = result.get("status")
    if not isinstance(status, str) or status not in {
        "working", "input_required", "completed", "failed", "cancelled"
    }:
        raise _Failure(_Reason.PROTOCOL)
    for field in ("createdAt", "lastUpdatedAt"):
        value = result.get(field)
        if not isinstance(value, str) or not value or len(value) > 64:
            raise _Failure(_Reason.PROTOCOL)
        try:
            timestamp = datetime.fromisoformat(value)
        except ValueError:
            raise _Failure(_Reason.PROTOCOL) from None
        if timestamp.tzinfo is None:
            raise _Failure(_Reason.PROTOCOL)
    if "ttlMs" not in result:
        raise _Failure(_Reason.PROTOCOL)
    ttl = result["ttlMs"]
    if ttl is not None and (
        type(ttl) is not int or ttl < 0 or ttl > _MAX_TASK_MILLISECONDS
    ):
        raise _Failure(_Reason.PROTOCOL)
    interval = result.get("pollIntervalMs")
    if interval is None and "pollIntervalMs" not in result:
        seconds = _DEFAULT_POLL_SECONDS
    elif type(interval) is int and 0 <= interval <= _MAX_TASK_MILLISECONDS:
        seconds = max(_MIN_POLL_SECONDS, interval / 1000)
    else:
        raise _Failure(_Reason.PROTOCOL)
    return status, seconds


async def _cleanup_step(
    operation: Callable[[], Awaitable[None]], *, deadline: float, budget: float
) -> bool:
    """Attempt cleanup without leaking provider errors or replacing the outcome."""
    remaining = min(budget, deadline - asyncio.get_running_loop().time())
    if remaining <= 0:
        return False
    try:
        async with asyncio.timeout(remaining):
            await operation()
    except Exception:  # noqa: BLE001
        return False
    return True


async def _close_client(client: httpx.AsyncClient, *, deadline: float, budget: float) -> None:
    """Attempt to close the client even when no deadline budget remains."""
    close_deadline = min(deadline, asyncio.get_running_loop().time() + budget)
    try:
        async with asyncio.timeout_at(close_deadline):
            await client.aclose()
    except Exception:  # noqa: BLE001
        return


class _Session:
    def __init__(
        self,
        client: httpx.AsyncClient,
        url: str,
        scope: Scope,
        before_network: Callable[[], bool] | None = None,
        *,
        enforce_scope: bool = True,
    ) -> None:
        self.client = client
        self.url = url
        self.scope = scope
        self.enforce_scope = enforce_scope
        self.before_network = before_network
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self.pending_id: int | None = None
        self.active_task_id: str | None = None
        self.next_id = 1

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.protocol_version is not None:
            headers["MCP-Protocol-Version"] = self.protocol_version
        if self.session_id is not None:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _check_session_header(self, response: httpx.Response, *, initial: bool) -> None:
        values = response.headers.get_list("Mcp-Session-Id")
        if len(values) > 1:
            raise _Failure(_Reason.PROTOCOL)
        if not values:
            return
        value = values[0]
        if (
            len(value) > _MAX_SESSION_ID_LENGTH
            or re.fullmatch(r"[\x21-\x7e]+", value) is None
        ):
            raise _Failure(_Reason.PROTOCOL)
        if initial:
            self.session_id = value
        elif value != self.session_id:
            raise _Failure(_Reason.PROTOCOL)

    async def _exchange(
        self,
        payload: dict[str, object],
        *,
        request_id: int | None,
        check_scope: bool = True,
    ) -> dict[str, object] | None:
        if self.before_network is not None and not self.before_network():
            raise _Failure(_Reason.TIMEOUT)
        if check_scope and self.enforce_scope:
            _require_unrestricted(self.scope)
        async with self.client.stream(
            "POST", self.url, headers=self._headers(), json=payload
        ) as response:
            expected_status = 202 if request_id is None else 200
            if response.status_code != expected_status:
                if response.status_code == 401:
                    raise _Failure(_Reason.AUTHENTICATION)
                if response.status_code == 403:
                    raise _Failure(_Reason.DENIED)
                raise _Failure(_Reason.HTTP)
            self._check_session_header(response, initial=payload["method"] == "initialize")
            if request_id is None:
                if await _read_limited(response):
                    raise _Failure(_Reason.PROTOCOL)
                return None
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type == "application/json":
                result = _rpc_result(
                    _decode_json(await _read_limited(response)),
                    request_id,
                    allow_notification=False,
                )
                if result is None:
                    raise _Failure(_Reason.PROTOCOL)
                return result
            if content_type == "text/event-stream":
                return await _read_sse(response, request_id)
            raise _Failure(_Reason.PROTOCOL)

    async def _request(
        self, method: str, params: dict[str, object], *, check_scope: bool = True
    ) -> dict[str, object]:
        request_id = self.next_id
        self.next_id += 1
        self.pending_id = None if method == "initialize" else request_id
        try:
            result = await self._exchange(
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
                request_id=request_id,
                check_scope=check_scope,
            )
        except (asyncio.CancelledError, httpx.RequestError):
            raise
        except Exception:
            self.pending_id = None
            raise
        self.pending_id = None
        if result is None:
            raise _Failure(_Reason.PROTOCOL)
        return result

    async def _notify(
        self, method: str, params: dict[str, object] | None = None, *, check_scope: bool = True
    ) -> None:
        payload: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._exchange(payload, request_id=None, check_scope=check_scope)

    async def _supports_tasks_extension(self) -> bool:
        try:
            discovered = await self._request("server/discover", {})
        except _Failure as exc:
            if exc.reason is _Reason.METHOD_NOT_FOUND:
                return False
            raise
        if discovered.get("resultType") not in (None, "complete"):
            raise _Failure(_Reason.PROTOCOL)
        capabilities = discovered.get("capabilities")
        if not isinstance(capabilities, dict):
            raise _Failure(_Reason.PROTOCOL)
        extensions = capabilities.get("extensions", {})
        if not isinstance(extensions, dict):
            raise _Failure(_Reason.PROTOCOL)
        if _TASKS_EXTENSION not in extensions:
            return False
        if not isinstance(extensions[_TASKS_EXTENSION], dict):
            raise _Failure(_Reason.PROTOCOL)
        return True

    async def _task_result(self, created: dict[str, object]) -> dict[str, object]:
        task_id = _task_id(created)
        self.active_task_id = task_id
        state = created
        initial = True
        while True:
            status, interval = _task_state(state, expected_id=task_id, initial=initial)
            if status in {"failed", "cancelled"}:
                self.active_task_id = None
                if status == "failed" and not initial and not isinstance(state.get("error"), dict):
                    raise _Failure(_Reason.PROTOCOL)
                raise _Failure(_Reason.TOOL_RESULT)
            if status == "input_required":
                raise _Failure(_Reason.TASK_INPUT)
            if status == "completed" and not initial:
                self.active_task_id = None
                result = state.get("result")
                if not isinstance(result, dict):
                    raise _Failure(_Reason.PROTOCOL)
                return _validate_tool_result(result)
            if status == "working":
                await asyncio.sleep(interval)
            state = await self._request("tasks/get", {"taskId": task_id})
            initial = False

    async def query(self, tool_name: str, question: str) -> dict[str, object]:
        initialized = await self._request(
            "initialize",
            {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "azure-aiops-data-agent", "version": "1.0"},
            },
        )
        capabilities = initialized.get("capabilities")
        server = initialized.get("serverInfo")
        if (
            initialized.get("protocolVersion") != _PROTOCOL_VERSION
            or not isinstance(capabilities, dict)
            or not isinstance(capabilities.get("tools"), dict)
            or not isinstance(server, dict)
            or not isinstance(server.get("name"), str)
            or not server["name"]
            or not isinstance(server.get("version"), str)
            or not server["version"]
        ):
            raise _Failure(_Reason.PROTOCOL)
        self.protocol_version = _PROTOCOL_VERSION
        await self._notify("notifications/initialized")
        tools = await self._request("tools/list", {})
        property_name, task_allowed = _question_property(tools, tool_name)
        supports_tasks = await self._supports_tasks_extension() if task_allowed else False
        params: dict[str, object] = {
            "name": tool_name,
            "arguments": {property_name: question},
        }
        if supports_tasks:
            params["_meta"] = {
                "io.modelcontextprotocol/clientCapabilities": {
                    "extensions": {_TASKS_EXTENSION: {}},
                },
            }
        result = await self._request(
            "tools/call",
            params,
        )
        if result.get("resultType") == "task":
            if not supports_tasks:
                raise _Failure(_Reason.PROTOCOL)
            return await self._task_result(result)
        return _validate_tool_result(result)

    async def cleanup(self, *, deadline: float, budget: float) -> None:
        pending = self.pending_id
        self.pending_id = None
        active_task_id = self.active_task_id
        self.active_task_id = None
        try:
            if pending is not None and self.protocol_version is not None:
                await _cleanup_step(
                    lambda: self._notify(
                        "notifications/cancelled",
                        {"requestId": pending},
                        check_scope=False,
                    ),
                    deadline=deadline,
                    budget=budget,
                )
            if active_task_id is not None and self.protocol_version is not None:
                async def cancel_task() -> None:
                    result = await self._request(
                        "tasks/cancel",
                        {"taskId": active_task_id},
                        check_scope=False,
                    )
                    if result.get("resultType") != "complete":
                        raise _Failure(_Reason.PROTOCOL)

                if not await _cleanup_step(cancel_task, deadline=deadline, budget=budget):
                    logger.warning("fabric_data_agent_task_cancel_unconfirmed")
            if self.session_id is not None:
                async def delete() -> None:
                    if self.before_network is not None and not self.before_network():
                        raise _Failure(_Reason.TIMEOUT)
                    async with self.client.stream("DELETE", self.url, headers=self._headers()):
                        pass

                await _cleanup_step(delete, deadline=deadline, budget=budget)
        finally:
            self.session_id = None
            self.protocol_version = None


async def query_data_agent(
    *,
    workspace_id: str,
    data_agent_id: str,
    tool_name: str,
    question: str,
    delegation: UserDelegation,
    effective_scope: Scope,
    timeout_seconds: float = DEFAULT_DATA_AGENT_TIMEOUT_SECONDS,
    before_network: Callable[[], bool] | None = None,
) -> dict[str, object]:
    """Query one approved tool using a request-bound user's delegated access."""
    return await _query_data_agent(
        workspace_id=workspace_id,
        data_agent_id=data_agent_id,
        tool_name=tool_name,
        question=question,
        delegation=delegation,
        effective_scope=effective_scope,
        enforce_unrestricted_scope=True,
        timeout_seconds=timeout_seconds,
        before_network=before_network,
    )


async def query_data_agent_as_workload(
    *,
    workspace_id: str,
    data_agent_id: str,
    tool_name: str,
    question: str,
    token_provider: UserDelegation,
    timeout_seconds: float = DEFAULT_DATA_AGENT_TIMEOUT_SECONDS,
    before_network: Callable[[], bool] | None = None,
) -> dict[str, object]:
    """Query one approved tool with the API workload identity.

    Microsoft documents that the published Data Agent MCP endpoint accepts a
    service-principal token for ``https://api.fabric.microsoft.com/.default``
    and applies that identity's permissions. The result is therefore not
    user-isolated: the caller must filter every returned resource against the
    request's authorized scope before use, and must treat it as enrichment
    evidence only. The same handshake, deadline, task, cancellation and
    cleanup lifecycle as :func:`query_data_agent` applies.
    """
    return await _query_data_agent(
        workspace_id=workspace_id,
        data_agent_id=data_agent_id,
        tool_name=tool_name,
        question=question,
        delegation=token_provider,
        effective_scope=Scope.unrestricted(),
        enforce_unrestricted_scope=False,
        timeout_seconds=timeout_seconds,
        before_network=before_network,
    )


async def _query_data_agent(
    *,
    workspace_id: str,
    data_agent_id: str,
    tool_name: str,
    question: str,
    delegation: UserDelegation,
    effective_scope: Scope,
    enforce_unrestricted_scope: bool,
    timeout_seconds: float,
    before_network: Callable[[], bool] | None,
) -> dict[str, object]:
    """Run the MCP lifecycle against one approved Data Agent tool.

    The effective scope must be explicitly unrestricted: the Data Agent does
    not receive a source-enforceable restricted scope. The deadline covers
    delegation, MCP discovery, optional extension-task polling, and best-effort
    cancellation and session cleanup. An optional caller-supplied network guard
    fences each MCP request and cleanup operation. Requests are never retried. Responses
    must use identity content encoding, and are limited before parsing.

    Returns the MCP ``tools/call`` result. Provider and transport failures are
    reported as sanitized :class:`DataAgentMcpUnavailable` errors; cancellation
    propagates as :class:`asyncio.CancelledError`.
    """
    loop = asyncio.get_running_loop()

    def require_scope() -> None:
        if enforce_unrestricted_scope:
            _require_unrestricted(effective_scope)

    started = loop.time()
    client: httpx.AsyncClient | None = None
    session: _Session | None = None
    headers: dict[str, str] = {}
    token: str | None = None
    result: dict[str, object] | None = None
    failure: _Reason | None = None

    try:
        require_scope()
        seconds = _validate_timeout(timeout_seconds)
        workspace, agent = _validate_targets(workspace_id, data_agent_id, tool_name)
        if not isinstance(question, str) or not question.strip():
            raise _Failure(_Reason.INPUT)
        deadline = started + seconds
        reserve = min(_CLEANUP_RESERVE_SECONDS, seconds * 0.2)
        work_deadline = deadline - reserve
        cleanup_budget = min(_CLEANUP_STEP_SECONDS, reserve / 4)
        if loop.time() >= work_deadline:
            raise _Failure(_Reason.TIMEOUT)
        url = (
            f"https://api.fabric.microsoft.com/v1/mcp/workspaces/{workspace}"
            f"/dataagents/{agent}/agent"
        )

        async with asyncio.timeout_at(deadline):
            try:
                async with asyncio.timeout_at(work_deadline):
                    token = await _delegated_token(delegation)
                    require_scope()
                    headers = {
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream",
                        "Accept-Encoding": "identity",
                        "x-ms-fabric-skill": "onelake-catalog-govern-cli",
                    }
                    transport = (
                        _NetworkDeadlineTransport(
                            httpx.AsyncHTTPTransport(trust_env=False, retries=0),
                            before_network,
                        )
                        if before_network is not None
                        else None
                    )
                    client = httpx.AsyncClient(
                        headers=headers,
                        timeout=None,
                        follow_redirects=False,
                        trust_env=False,
                        **({"transport": transport} if transport is not None else {}),
                    )
                    headers.clear()
                    token = None
                    session = _Session(
                        client,
                        url,
                        effective_scope,
                        before_network,
                        enforce_scope=enforce_unrestricted_scope,
                    )
                    result = await session.query(tool_name, question)
                    require_scope()
                    if loop.time() >= work_deadline or (
                        before_network is not None and not before_network()
                    ):
                        raise _Failure(_Reason.TIMEOUT)
            finally:
                try:
                    if session is not None:
                        await session.cleanup(deadline=deadline, budget=cleanup_budget)
                finally:
                    if client is not None:
                        client.headers.pop("Authorization", None)
                        await _close_client(client, deadline=deadline, budget=cleanup_budget)
            require_scope()
    except _Failure as exc:
        failure = exc.reason
    except (TimeoutError, httpx.TimeoutException):
        failure = _Reason.TIMEOUT
    except httpx.RequestError:
        failure = _Reason.NETWORK
    except Exception:  # noqa: BLE001
        failure = _Reason.UNAVAILABLE
    finally:
        headers.clear()
        token = None
        session = None
        client = None
        del delegation
    if failure is not None:
        raise DataAgentMcpUnavailable(_MESSAGES.get(failure, _MESSAGES[_Reason.UNAVAILABLE]))
    if result is None:
        raise DataAgentMcpUnavailable(_MESSAGES[_Reason.UNAVAILABLE])
    return result
