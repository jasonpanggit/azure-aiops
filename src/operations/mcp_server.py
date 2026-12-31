"""Bounded, read-only Model Context Protocol adapter for Operations.

This module deliberately owns protocol concerns only.  Authentication and
effective scope are supplied by the API route; execution remains in the
existing governed ``call_tool`` registry.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from onboarding.log_redaction import TraceId
from operations.specialist_manifest import load_specialist_manifest

LOGGER = logging.getLogger("uvicorn.error.aiops.mcp")
MCP_VERSION = "2025-06-18"
MAX_MESSAGE_BYTES = 128 * 1024
MAX_ARGUMENT_BYTES = 32 * 1024
MAX_RESPONSE_BYTES = 128 * 1024
MAX_CALLS = 100_000  # Coarse per-process circuit breaker, not a per-caller
# limiter (real per-caller throttling lives in APIM's rate-limit-by-key /
# quota-by-key policies). This only exists to bound a single container's
# lifetime tool-call volume before a restart; keep it high enough that no
# legitimate multi-tool-call agent turn can ever exhaust it.
MAX_TOOL_NAME = 64

_SPECIALIST_MANIFEST = load_specialist_manifest()
ONTOLOGY_CURATOR_TOOLS = (
    "list_changed_entities",
    "get_entity_evidence",
    "get_ontology_vocabulary",
    "search_relationship_history",
)
REVIEWED_TOOLS = tuple(
    dict.fromkeys(
        (*_SPECIALIST_MANIFEST.operations_tool_names(), *ONTOLOGY_CURATOR_TOOLS)
    )
)
_LEGACY_REVIEWED_TOOLS = _SPECIALIST_MANIFEST.legacy_operations_mcp_tools
# The same rule as the API's x-correlation-id (api.app._CORRELATION_ID), so records stay joinable.
_AUDIT_CORRELATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")


class MCPRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jsonrpc: str = "2.0"
    id: int | str | None = None
    method: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("jsonrpc")
    @classmethod
    def jsonrpc_version(cls, value: str) -> str:
        if value != "2.0":
            raise ValueError("jsonrpc must be 2.0")
        return value


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    subject: str | None = Field(default=None, min_length=1, max_length=512)
    vnet_id: str | None = Field(default=None, min_length=1, max_length=512)
    source: str | None = Field(default=None, min_length=1, max_length=512)
    destination: str | None = Field(default=None, min_length=1, max_length=512)
    port: int | None = Field(default=None, ge=1, le=65535)
    protocol: str | None = Field(default=None, min_length=1, max_length=16)
    business_service: str | None = Field(default=None, min_length=1, max_length=512)
    cve_id: str | None = Field(default=None, min_length=1, max_length=64)
    kb_id: str | None = Field(default=None, min_length=1, max_length=64)
    incident_id: str | None = Field(default=None, min_length=1, max_length=256)
    resource_type: str | None = Field(default=None, min_length=1, max_length=256)
    family: str | None = Field(default=None, min_length=1, max_length=64)
    query: str | None = Field(default=None, min_length=1, max_length=512)
    generation: str | None = Field(default=None, min_length=1, max_length=256)
    target_kind: str | None = Field(default=None, min_length=1, max_length=64)
    severity: str | None = Field(default=None, min_length=1, max_length=64)
    source_family: str | None = Field(default=None, min_length=1, max_length=64)
    category: str | None = Field(default=None, min_length=1, max_length=128)
    sort_by: str | None = Field(default=None, min_length=1, max_length=64)
    sort_direction: str | None = Field(default=None, min_length=1, max_length=8)
    active: bool | None = None
    entity_id: str | None = Field(default=None, min_length=1, max_length=512)
    scenario: str | None = Field(default=None, min_length=1, max_length=32)
    resource_id: str | None = Field(default=None, min_length=1, max_length=512)
    since: str | None = Field(default=None, min_length=1, max_length=64)
    until: str | None = Field(default=None, min_length=1, max_length=64)


_REQUIRED: dict[str, tuple[str, ...]] = {
    "hub_dependents": ("vnet_id",),
    "traffic_flow": ("source", "destination"),
    "business_service_context": ("name",),
    "application_context": ("name",),
    "risk_context": ("subject",),
    "impact_context": ("subject",),
    "fabric_iq_relationships": ("subject",),
    "fabric_iq_topology": ("subject",),
    "fabric_iq_policy_context": ("subject",),
    "cve_detail": ("cve_id",),
    "kb_detail": ("kb_id",),
    "cve_attack_path": ("cve_id",),
    "remediation_business_decision": ("name",),
    "search": ("query",),
    "get_entity_evidence": ("entity_id",),
    "search_relationship_history": ("entity_id",),
}

# Optional (non-required) arguments per tool, kept separate from _REQUIRED so
# a tool can accept a field without forcing the caller to supply it.
_OPTIONAL: dict[str, tuple[str, ...]] = {
    "firewall_nsg_gaps": ("category",),
    "traffic_flow": ("port", "protocol"),
    "cve_exposure": (
        "business_service",
        "generation",
        "target_kind",
        "severity",
        "source_family",
        "query",
        "sort_by",
        "sort_direction",
        "active",
    ),
    "defender_remediation_cases": ("business_service",),
    "incidents": ("incident_id", "scenario", "resource_id", "since", "until"),
    "inventory_resources": ("resource_type", "family"),
}


def _schema(name: str) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    for field in _REQUIRED.get(name, ()) + _OPTIONAL.get(name, ()):
        properties[field] = {"type": "string", "minLength": 1, "maxLength": 512}
    if name == "traffic_flow":
        properties.update({
            "port": {"type": "integer", "minimum": 1, "maximum": 65535},
            "protocol": {"type": "string", "minLength": 1, "maxLength": 16},
        })
    return {
        "type": "object",
        "properties": properties,
        "required": list(_REQUIRED.get(name, ())),
        "additionalProperties": False,
    }


def tool_definitions() -> list[dict[str, Any]]:
    return _tool_definitions_for_names(REVIEWED_TOOLS)


def _tool_definitions_for_names(names: tuple[str, ...]) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": f"Governed read-only Operations tool: {name}.",
            "inputSchema": _schema(name),
        }
        for name in names
    ]


def reviewed_tools_for_specialist(specialist_id: str) -> tuple[str, ...]:
    """Return the exact reviewed Operations MCP grant for one specialist."""

    if specialist_id == "ontology_curator":
        # Plan 13-07 owns deployment-manifest provisioning. The runtime grant
        # is fixed here first so Plan 13-04 can expose and test the governed
        # boundary without prematurely creating a Foundry agent.
        return ONTOLOGY_CURATOR_TOOLS
    try:
        specialist = load_specialist_manifest().require(specialist_id)
    except ValueError:
        return ()
    grants = specialist.operations_mcp_tools
    if any(tool not in REVIEWED_TOOLS for tool in grants):
        raise RuntimeError(
            f"specialist {specialist_id!r} contains an unreviewed Operations MCP grant"
        )
    return grants


def validate_tool_arguments(
    name: str,
    arguments: Mapping[str, Any],
    *,
    require_required: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    """Validate bounded tool arguments without executing the tool."""

    if not isinstance(arguments, Mapping) or not _safe_size(arguments, MAX_ARGUMENT_BYTES):
        raise ValueError("invalid or oversized tool arguments")
    try:
        validated = ToolArguments.model_validate(arguments)
    except ValidationError as exc:
        raise ValueError("invalid tool arguments") from exc
    if any(
        getattr(validated, field) is None
        for field in validated.model_fields_set
    ):
        raise ValueError("explicit null tool arguments are invalid")
    args = validated.model_dump(exclude_none=True)
    allowed_fields = set(_REQUIRED.get(name, ())) | set(_OPTIONAL.get(name, ()))
    if set(args) - allowed_fields:
        raise ValueError("arguments are not valid for this tool")
    missing = [field for field in _REQUIRED.get(name, ()) if field not in args]
    if require_required and missing:
        raise ValueError(f"missing required arguments: {', '.join(missing)}")
    if name == "incidents" and set(args) & {"scenario", "resource_id", "since", "until"}:
        from operations.observability_scenarios import (
            OBSERVABILITY_SCENARIOS,
        )
        from operations.observability_scenarios import (
            validate_parameters as validate_observability_parameters,
        )

        if args.get("scenario") in OBSERVABILITY_SCENARIOS:
            validate_observability_parameters(args)
        else:
            from operations.incident_scenarios import validate_parameters

            validate_parameters(args)
    return args, missing


def _error(code: int, message: str, request_id: Any = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _safe_size(value: Any, maximum: int) -> bool:
    try:
        return len(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode())
    except (TypeError, ValueError):
        return False


def _audit_authorization(
    correlation_id: str,
    specialist_id: str | None,
    operation: str,
    tool: str,
    decision: str,
    status: str,
    duration_ms: int | None = None,
) -> None:
    correlation = (
        correlation_id
        if isinstance(correlation_id, str) and _AUDIT_CORRELATION.fullmatch(correlation_id)
        else "unknown"
    )
    if not specialist_id:
        specialist = "legacy"
    elif specialist_id == "ontology_curator" or specialist_id in _SPECIALIST_MANIFEST.specialist_ids:
        specialist = specialist_id
    else:
        specialist = "unknown"
    LOGGER.info(
        "mcp_authorization correlation_id=%s specialist=%s operation=%s "
        "tool=%s decision=%s status=%s duration_ms=%s",
        TraceId(correlation), specialist, operation, tool if tool in REVIEWED_TOOLS else "unknown",
        decision, status, duration_ms if duration_ms is not None else "unknown",
    )


class MCPServer:
    """Per-process bounded dispatcher.  It contains no provider access."""

    def __init__(self) -> None:
        self.calls = 0
        self.audit_entries: list[dict[str, Any]] = []
        self._calls_lock = threading.Lock()

    def _reserve_call(self) -> bool:
        """Count one tool call, refusing it when the budget is already spent."""
        with self._calls_lock:
            if self.calls >= MAX_CALLS:
                return False
            self.calls += 1
            return True

    def handle(
        self,
        payload: Mapping[str, Any],
        *,
        context: Any,
        principal: Any,
        scope: Any,
        correlation_id: str,
        specialist_id: str | None = None,
        data_agent_delegation: Any | None = None,
    ) -> dict[str, Any]:
        request_id = payload.get("id")
        if not _safe_size(payload, MAX_MESSAGE_BYTES):
            return _error(-32600, "MCP message exceeds size limit", request_id)
        try:
            request = MCPRequest.model_validate(payload)
        except ValidationError:
            return _error(-32600, "Invalid MCP request", request_id)
        def _budget_exhausted() -> dict[str, Any]:
            _audit_authorization(
                correlation_id, specialist_id, "tools/call",
                str(request.params.get("name") or ""), "not_evaluated", "budget_exhausted",
            )
            return {
                "jsonrpc": "2.0", "id": request.id,
                "result": {
                    "content": [{"type": "text", "text": "MCP call budget exhausted"}],
                    "isError": True,
                },
            }

        if self.calls >= MAX_CALLS and request.method == "tools/call":
            return _budget_exhausted()

        if request.method == "initialize":
            requested = str(request.params.get("protocolVersion") or MCP_VERSION)
            supported = requested if requested in {MCP_VERSION, "2024-11-05", "2025-03-26"} else MCP_VERSION
            return {
                "jsonrpc": "2.0", "id": request.id,
                "result": {
                    "protocolVersion": supported,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "aiops-operations", "version": "1.0.0"},
                },
            }
        if request.method == "tools/list":
            names = (
                reviewed_tools_for_specialist(specialist_id)
                if specialist_id
                else _LEGACY_REVIEWED_TOOLS
            )
            _audit_authorization(
                correlation_id, specialist_id, "tools/list", "", "allowed", "listed",
            )
            return {
                "jsonrpc": "2.0",
                "id": request.id,
                "result": {"tools": _tool_definitions_for_names(names)},
            }
        if request.method != "tools/call":
            return _error(-32601, "Unsupported MCP method", request.id)

        name = str(request.params.get("name") or "")
        arguments = request.params.get("arguments") or {}

        def _tool_error(message: str) -> dict[str, Any]:
            # MCP reserves JSON-RPC-level errors for protocol failures; tool
            # execution problems (bad args, unknown tool) must be reported as
            # a normal result with isError=true so MCP clients that only ever
            # parse result.content[0] (e.g. the Foundry .NET MCP SDK) don't
            # choke on a missing `result` key.
            return {
                "jsonrpc": "2.0", "id": request.id,
                "result": {
                    "content": [{"type": "text", "text": message}],
                    "isError": True,
                },
            }

        if name not in REVIEWED_TOOLS:
            _audit_authorization(correlation_id, specialist_id, "tools/call", name, "denied", "unauthorized")
            return _tool_error("Unknown or unauthorized tool")
        if specialist_id:
            if name not in reviewed_tools_for_specialist(specialist_id):
                _audit_authorization(correlation_id, specialist_id, "tools/call", name, "denied", "unauthorized")
                return _tool_error("Unknown or unauthorized tool")
        elif name not in _LEGACY_REVIEWED_TOOLS:
            _audit_authorization(correlation_id, specialist_id, "tools/call", name, "denied", "unauthorized")
            return _tool_error("Unknown or unauthorized tool")
        try:
            args, missing = validate_tool_arguments(
                name,
                arguments,
                require_required=False,
            )
        except ValueError:
            _audit_authorization(correlation_id, specialist_id, "tools/call", name, "not_evaluated", "invalid_arguments")
            return _tool_error("Invalid tool arguments")

        if name == "incidents":
            from operations.observability_scenarios import OBSERVABILITY_SCENARIOS

            if (
                args.get("scenario") in OBSERVABILITY_SCENARIOS
                and specialist_id != "resource_health_observability"
            ):
                _audit_authorization(correlation_id, specialist_id, "tools/call", name, "denied", "unauthorized")
                return _tool_error("Unknown or unauthorized tool")

        if missing:
            # A missing required argument is a normal outcome, not an error.
            #
            # Foundry aborts the entire run with HTTP 400 when a tool result
            # carries isError=true, so returning an error here meant one
            # speculative call destroyed the whole investigation: asked "what
            # is the root cause of the latest incident?", the governance
            # specialist calls business_service_context with no service name --
            # there isn't one in the question -- and the operator got a bare
            # "Foundry narration unavailable" instead of an answer.
            #
            # Reporting "no subject" as a successful empty result lets the
            # model see that the call yielded nothing and carry on with the
            # tools that did return evidence. The tool still never executes
            # without its arguments, so nothing is under-scoped.
            _audit_authorization(correlation_id, specialist_id, "tools/call", name, "allowed", "missing_arguments")
            return {
                "jsonrpc": "2.0", "id": request.id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": json.dumps({
                            "status": "empty",
                            "tool": name,
                            "missing_arguments": missing,
                            "detail": (
                                f"{name} needs {', '.join(missing)} and none was "
                                "supplied, so no lookup was performed. Use a tool "
                                "that does not need a subject, or name one."
                            ),
                        }),
                    }],
                    "isError": False,
                },
            }

        if not self._reserve_call():
            return _budget_exhausted()
        started = time.monotonic()
        # Lazy import avoids making the API package import its application
        # while the governed registry is itself being imported.
        from operations.tools import STATUS_DENIED, ToolResult, call_tool

        result: ToolResult = call_tool(
            name,
            args,
            context=context,
            scope=scope,
            principal=principal,
            data_agent_delegation=data_agent_delegation,
        )
        output = result.to_dict()
        if not _safe_size(output, MAX_RESPONSE_BYTES):
            result = ToolResult(status=STATUS_DENIED, warning="Tool response exceeded the MCP response budget")
            output = result.to_dict()
        self.audit_entries.append({
            "correlation_id": correlation_id,
            "actor": getattr(principal, "subject", ""),
            "scope": scope.to_dict(),
            "tool": name,
            "status": result.status,
            "evidence": output.get("evidence", []),
        })
        _audit_authorization(
            correlation_id, specialist_id, "tools/call", name, "allowed",
            result.status if result.status in {"ok", "empty", "partial", "unavailable", "denied"} else "unknown",
            max(0, min(round((time.monotonic() - started) * 1000), 86_400_000)),
        )
        return {
            "jsonrpc": "2.0", "id": request.id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(output)}],
                "isError": result.status in {STATUS_DENIED},
                "structuredContent": output,
            },
        }


__all__ = [
    "MCP_VERSION",
    "ONTOLOGY_CURATOR_TOOLS",
    "REVIEWED_TOOLS",
    "MCPServer",
    "reviewed_tools_for_specialist",
    "tool_definitions",
    "validate_tool_arguments",
]
