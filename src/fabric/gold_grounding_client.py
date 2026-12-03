"""Request-scoped, user-delegated access to the Gold-grounding Data Agent."""

from __future__ import annotations

from api.scope import Scope
from fabric.data_agent_mcp_client import (
    DEFAULT_DATA_AGENT_TIMEOUT_SECONDS,
    DataAgentMcpUnavailable,
    UserDelegation,
    query_data_agent,
)

MCP_TOOLS_CALL_TIMEOUT_SECONDS = DEFAULT_DATA_AGENT_TIMEOUT_SECONDS


class GoldGroundingUnavailable(RuntimeError):
    """The Gold-grounding Data Agent could not be queried."""


class GoldGroundingToolError(GoldGroundingUnavailable):
    """The Data Agent reported a tool execution failure."""


_TRANSPORT_ERRORS = {
    "Fabric Data Agent authentication failed (HTTP 401)": (
        "Fabric Data Agent authentication failed (HTTP 401)"
    ),
    "Fabric Data Agent access denied (HTTP 403)": "Fabric Data Agent access denied (HTTP 403)",
    "Fabric Data Agent capacity is inactive": "Fabric Data Agent capacity is inactive",
    "Fabric Data Agent HTTP request failed": "Fabric Data Agent HTTP request failed",
    "Fabric Data Agent network request failed": "Gold-grounding Data Agent network request failed",
    "Fabric Data Agent request timed out": "Gold grounding deadline exceeded",
    "Fabric Data Agent user delegation is unavailable": "Gold grounding user delegation unavailable",
    "Fabric Data Agent target is invalid or conflicts with setup": (
        "Gold grounding target conflicts with setup"
    ),
    "Fabric Data Agent requires an unrestricted effective scope": (
        "Gold grounding source isolation unavailable for restricted scope"
    ),
    "Fabric Data Agent tool or question schema is not approved": (
        "Gold grounding tool or question schema is not approved"
    ),
    "Malformed or unsupported Fabric Data Agent MCP response": "Malformed Gold-grounding MCP response",
    "Fabric Data Agent MCP request failed": "Gold-grounding MCP protocol error",
    "Fabric Data Agent tool execution failed": "Gold-grounding MCP tool error",
    "Fabric Data Agent task requires unsupported interactive input": (
        "Gold grounding task requires interactive input"
    ),
}


async def query_gold_grounding(
    *,
    workspace_id: str,
    data_agent_id: str,
    tool_name: str,
    question: str,
    delegation: UserDelegation,
    effective_scope: Scope,
    timeout_seconds: float = MCP_TOOLS_CALL_TIMEOUT_SECONDS,
) -> dict[str, object]:
    """Query the approved Gold tool with a request-bound user delegation.

    Only an explicitly unrestricted server-derived scope is eligible. The
    delegated MCP transport owns the deadline, cancellation, and session
    cleanup; this facade does not retry or accept a bearer token.
    """
    if type(effective_scope) is not Scope:
        raise GoldGroundingUnavailable("Gold grounding effective scope unavailable")
    if not Scope.is_unrestricted(effective_scope):
        raise GoldGroundingUnavailable(
            "Gold grounding source isolation unavailable for restricted scope"
        )

    reason = "Gold-grounding Data Agent unavailable"
    tool_error = False
    try:
        return await query_data_agent(
            workspace_id=workspace_id,
            data_agent_id=data_agent_id,
            tool_name=tool_name,
            question=question,
            delegation=delegation,
            effective_scope=effective_scope,
            timeout_seconds=timeout_seconds,
        )
    except DataAgentMcpUnavailable as exc:
        message = exc.args[0] if len(exc.args) == 1 and type(exc.args[0]) is str else ""
        reason = _TRANSPORT_ERRORS.get(message, reason)
        tool_error = message == "Fabric Data Agent tool execution failed"
    except Exception:  # noqa: BLE001
        reason = "Gold-grounding Data Agent unavailable"
    if tool_error:
        raise GoldGroundingToolError(reason)
    raise GoldGroundingUnavailable(reason)
