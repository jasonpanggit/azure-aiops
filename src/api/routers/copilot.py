"""Operations Copilot route.

The Copilot is a *narration* layer over the Semantic Knowledge Layer, not a
second source of truth. One request does two things in order:

1. Retrieve governed operational context through :class:`SemanticEngine` — the
   same call the ``/search`` route makes, so the Copilot is subject to the
   identical scope filtering and evidence contract.
2. Ask the configured Azure AI Foundry prompt agent to narrate *only* that
   context.

If no agent is configured, or the agent call fails, the route still returns the
retrieved results and records a warning. A degraded answer with visible
evidence is strictly better than a 502 for an assistant surface.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid as _uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from operations.autonomous_investigation import (
    delegated_ledger_binding,
    ledger_store,
    public_ledger,
    run_context_investigation,
)
from operations.azure_mcp import (
    ACTIVITY_LOG_LIST,
    ADVISOR_LIST,
    ADVISOR_SUMMARY,
    AZURE_MCP_TOOLS,
    COMPUTE_VM_GET,
    COST_SUMMARY,
    DEPLOYMENT_STATUS,
    FUNCTIONAPP_GET,
    GROUP_LIST,
    HEALTH_EVENTS_LIST,
    POLICY_ASSIGNMENT_LIST,
    RESOURCE_GRAPH_QUERY,
    RESOURCE_HEALTH_GET,
    RESOURCE_LOG_QUERY,
    ROLE_ASSIGNMENT_LIST,
    SERVICE_GUIDE,
    SUBSCRIPTION_LIST,
    WEBAPP_GET,
    validate_azure_arguments,
)
from operations.copilot_request_store import (
    REQUEST_KEY_PATTERN,
    CopilotRequestStore,
    ReceiptDocuments,
    RequestAlreadyAccepted,
    RequestKeyExpired,
    RequestReceiptNotFound,
    RequestReceiptUnavailable,
)
from operations.foundry_agent import EXECUTIVE_SPECIALIST_ID, FoundryAgentError
from operations.investigation import (
    conversation_store,
    run_investigation,
    tool_catalog,
)
from operations.investigation_thread_store import (
    InvestigationThreadStore,
    ThreadNotFound,
    ThreadRevisionConflict,
    ThreadStoreUnavailable,
    investigation_thread_store,
)
from operations.maf_orchestrator import canonical_orchestration_enabled
from operations.orchestration_contract import (
    COVERAGE_CITATION_ID,
    AzureEntityRef,
    CandidatePlan,
    EvidenceSnapshotV2,
    SnapshotCoverage,
    SnapshotEvidence,
    SnapshotFreshness,
    SpecialistStep,
    ToolCallCandidate,
)
from operations.orchestration_contract import (
    InvestigationRequest as CanonicalInvestigationRequest,
)
from operations.orchestration_policy import OrchestrationPolicy, PolicyViolation
from operations.orchestration_service import (
    OrchestrationService,
    _azure_question_call,
    execute_from_question,
    legacy_session_history,
)
from operations.page_context import PageSnapshot
from operations.specialist_manifest import INVENTORY_DATA_HEALTH_ID
from operations.tools import (
    STATUS_EMPTY,
    STATUS_OK,
    STATUS_UNAVAILABLE,
    ToolResult,
    call_tool,
)

from ..copilot_overview import read_overview
from ..data_agent_grounding import data_agent_unavailable_warnings, merge_warnings
from ..delegated_identity import DelegatedFabricUserIdentity, delegated_user_binding
from ..dependencies import (
    Context,
    CurrentPrincipal,
    DelegatedUser,
    ReadScope,
    RequestedScope,
    get_snapshot_delegated_user,
)
from ..errors import ApiError, ErrorCode
from ..evidence import (
    CONFIDENCE_HIGH,
    CONFIDENCE_MEDIUM,
    Evidence,
    envelope,
)
from ..rbac import Principal
from ..scope import Scope, scope_attributes

logger = logging.getLogger("aiops.api.copilot")
audit_logger = logging.getLogger("aiops.api.copilot.audit")

router = APIRouter(prefix="/api/v1", tags=["copilot"])

SOURCE_ENGINE = "semantic.SemanticEngine"
NARRATION_ENGINE = "operations.FoundryPromptAgent"
# Per-turn wall-clock budget for the whole investigation (planning + every
# tool call + narration). A question that cannot be answered inside this
# budget is reported as partial rather than left to hang the request.
INVESTIGATION_TIMEOUT_SECONDS = 20.0

# Page kinds that have a valid mapping in the canonical EvidenceSnapshotV2
# contract.  Only these may route through _run_context_via_canonical; all
# others fall through to the legacy adapter to avoid masquerading as a
# different page.
CANONICAL_CONTEXT_PAGE_KINDS = frozenset(
    {"network", "vulnerability", "patch", "incident", "governance", "resource"}
)

# `SemanticEngine.search` returns its hits under `items`. `results` is accepted
# too so the route keeps working if the engine is ever normalized to the name
# used by the public API contract.
_RESULT_KEYS = ("items", "results")


class CopilotRequest(BaseModel):
    """A single Copilot turn."""

    question: str = Field(
        min_length=1,
        max_length=1024,
        description=(
            "An operational question. Retrieval is intent-driven (see /search); "
            "an unsupported intent is reported as a warning rather than answered "
            "from the model's own knowledge."
        ),
    )


class InvestigationRequest(BaseModel):
    """A multi-step Copilot turn: plan tools, execute, narrate."""

    question: str = Field(min_length=1, max_length=1024)
    session_id: str = Field(
        default="",
        max_length=128,
        description="Optional bounded conversation id, scoped to the caller.",
    )
    tool: str = Field(
        default="",
        max_length=64,
        description="Optional tool name a UI starter question already knows to call, bypassing the planner.",
    )
    tool_arguments: dict[str, Any] = Field(default_factory=dict)
    request_key: str | None = Field(default=None, pattern=f"^{REQUEST_KEY_PATTERN}$")
    thread_id: str | None = Field(default=None, pattern=r"^thr-[a-f0-9]{32}$")
    expected_thread_revision: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def validate_exact_continuation(self) -> InvestigationRequest:
        """Require one admitted key for an exact thread and revision."""
        if (self.thread_id is None) != (self.expected_thread_revision is None):
            raise ValueError("Exact continuation requires a thread ID and revision")
        if self.thread_id is not None and self.request_key is None:
            raise ValueError("Exact continuation requires a request key")
        return self


class ContextInvestigationRequest(BaseModel):
    """Strict page snapshot submitted by a supported consumer page."""

    snapshot: PageSnapshot


class CanonicalPlanHint(BaseModel):
    """Untrusted UI routing preference validated by orchestration policy."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    specialist_id: str = Field(min_length=1, max_length=80)
    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)


class CanonicalInventorySnapshot(EvidenceSnapshotV2):
    """Inventory-only snapshot accepted by the inventory canonical endpoint."""

    page_kind: Literal["inventory", "connections", "connections_fabric"]


class CanonicalOverviewSnapshot(EvidenceSnapshotV2):
    """Untrusted overview context; the server independently reads its sources."""

    page_kind: Literal["resource"]
    page_id: Literal["operations-overview"]


class CanonicalInvestigationPayload(CanonicalInvestigationRequest):
    """Canonical inventory or exact, durably admitted overview request."""

    snapshot: CanonicalInventorySnapshot | CanonicalOverviewSnapshot
    hint: CanonicalPlanHint | None = None
    request_key: str | None = Field(default=None, pattern=f"^{REQUEST_KEY_PATTERN}$")
    expected_thread_revision: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def validate_overview_continuity(self) -> CanonicalInvestigationPayload:
        """Require admission and an exact predecessor for overview turns."""
        if isinstance(self.snapshot, CanonicalOverviewSnapshot):
            if self.request_key is None:
                raise ValueError("Overview investigations require a request key")
            if (self.thread_id is None) != (self.expected_thread_revision is None):
                raise ValueError("Exact continuation requires a thread ID and revision")
        elif self.request_key is not None or self.expected_thread_revision is not None:
            raise ValueError("Durable request recovery is not available for inventory")
        return self


class CanonicalInventorySelector(BaseModel):
    """Bounded server selector derived from untrusted Inventory page context."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    family: Literal["os", "software", "paas"]
    resource_selector: str | None = Field(default=None, min_length=1, max_length=240)

    def tool_arguments(self) -> dict[str, str]:
        arguments = {"family": self.family}
        if self.resource_selector:
            arguments["resource_type"] = self.resource_selector
        return arguments


_HIDDEN = object()

_INVENTORY_SOURCE_TABS = {
    "inventory/os_observations": "os",
    "inventory/software_observations": "software",
    "inventory/resource_observations": "azure",
}
_INVENTORY_PAGE_TABS = {
    "inventory:os": "os",
    "inventory:software": "software",
    "inventory:azure": "azure",
}
_MAX_SERVER_EVIDENCE = 255


def _bounded_selector_text(
    value: Any,
    *,
    field: str,
    max_length: int = 120,
) -> str:
    text = str(value or "").strip()
    if not text or len(text) > max_length or any(
        character in text for character in ("\x00", "\r", "\n")
    ):
        raise ValueError(f"invalid inventory selector {field}")
    return text


def _inventory_selector(snapshot: Any) -> CanonicalInventorySelector:
    """Derive a bounded selector without treating browser rows as evidence."""

    page_tab = _INVENTORY_PAGE_TABS.get(snapshot.page_id)
    inferred_tabs: set[str] = set()
    selected_rows: list[Mapping[str, Any]] = []
    filters: dict[str, str] | None = None

    for item in snapshot.evidence:
        inferred_tab = _INVENTORY_SOURCE_TABS.get(item.source)
        if inferred_tab is None:
            raise ValueError("unsupported inventory evidence source")
        inferred_tabs.add(inferred_tab)
        data = item.data
        raw_context = data.get("inventory_context")
        if not isinstance(raw_context, Mapping):
            raise TypeError("inventory evidence is missing bounded page context")
        claimed_tab = raw_context.get("tab")
        if claimed_tab != inferred_tab:
            raise ValueError("inventory tab conflicts with evidence shape")
        raw_filters = raw_context.get("filters")
        if not isinstance(raw_filters, Mapping) or len(raw_filters) > 16:
            raise ValueError("inventory filters are invalid")
        normalized_filters = {
            _bounded_selector_text(key, field="filter name", max_length=64):
            _bounded_selector_text(value, field=f"filter {key}", max_length=160)
            for key, value in raw_filters.items()
        }
        if filters is not None and filters != normalized_filters:
            raise ValueError("inventory evidence carries conflicting filters")
        filters = normalized_filters
        if data.get("selected") is True:
            selected_rows.append(data)

    if len(inferred_tabs) > 1 or len(selected_rows) > 1:
        raise ValueError("inventory selector is ambiguous")
    inferred_tab = next(iter(inferred_tabs), None)
    if page_tab and inferred_tab and page_tab != inferred_tab:
        raise ValueError("inventory page conflicts with evidence shape")
    tab = page_tab or inferred_tab
    if tab is None:
        raise ValueError("inventory selector cannot be inferred")

    selector: str | None = None
    selected = selected_rows[0] if selected_rows else None
    active_filters = filters or {}
    if tab == "os":
        os_name = selected.get("os_name") if selected else active_filters.get("os_name")
        os_version = selected.get("os_version") if selected else active_filters.get("os_version")
        if os_name and os_version and os_name != "all" and os_version != "all":
            selector = "group:" + "|".join((
                _bounded_selector_text(os_name, field="os_name"),
                _bounded_selector_text(os_version, field="os_version"),
            ))
        family = "os"
    elif tab == "software":
        software_name = (
            selected.get("software_name")
            if selected
            else active_filters.get("software")
        )
        software_version = selected.get("software_version") if selected else None
        if (
            software_name
            and software_version
            and software_name != "all"
            and software_version != "all"
        ):
            selector = "group:" + "|".join((
                _bounded_selector_text(software_name, field="software_name"),
                _bounded_selector_text(software_version, field="software_version"),
            ))
        family = "software"
    else:
        if selected:
            selector = "group:" + "|".join((
                _bounded_selector_text(
                    selected.get("resource_type"),
                    field="resource_type",
                    max_length=160,
                ).replace("/", ":"),
                _bounded_selector_text(selected.get("sku") or "Unknown", field="sku"),
                _bounded_selector_text(selected.get("tier") or "Unknown", field="tier"),
            ))
        else:
            resource_type = active_filters.get("resource_type")
            if resource_type and resource_type != "all":
                selector = "type:" + _bounded_selector_text(
                    resource_type,
                    field="resource_type",
                    max_length=160,
                )
        family = "paas"

    return CanonicalInventorySelector(
        family=family,
        resource_selector=selector,
    )


def _server_inventory_result(result: Mapping[str, Any] | None) -> ToolResult:
    if result is None:
        return ToolResult(status=STATUS_EMPTY)
    raw_evidence = [
        item
        for item in result.get("evidence", [])
        if isinstance(item, Mapping)
    ]
    evidence = tuple(
        Evidence(
            source_engine=str(item.get("source_engine") or "InventoryService"),
            source_table=str(item.get("source_table") or ""),
            timestamp=str(item.get("timestamp") or ""),
            resource_id=str(item.get("resource_id") or ""),
            confidence=str(item.get("confidence") or CONFIDENCE_HIGH),
        )
        for item in raw_evidence[:_MAX_SERVER_EVIDENCE]
    )
    warnings = [
        str(item).strip()
        for item in result.get("warnings", [])
        if str(item).strip()
    ]
    if len(raw_evidence) > _MAX_SERVER_EVIDENCE:
        warnings.append(
            "Server evidence truncated to "
            f"{_MAX_SERVER_EVIDENCE} of {len(raw_evidence)} records"
        )
    total = int(result.get("total") or 0)
    raw_data = result.get("data")
    data = (
        {**raw_data, "total": total}
        if isinstance(raw_data, Mapping)
        else {"items": raw_data, "total": total}
    )
    return ToolResult(
        status=STATUS_OK if total else STATUS_EMPTY,
        data=data,
        evidence=evidence,
        warning="; ".join(warnings),
    )


def _inventory_executor(
    selector: CanonicalInventorySelector,
    *,
    principal: Principal,
):
    """Execute only the policy-approved inventory call with server-side scope."""

    derived_arguments = selector.tool_arguments()

    def execute(
        name: str,
        arguments: Mapping[str, Any],
        *,
        context: Any,
        scope: Scope,
    ) -> ToolResult:
        if name != "inventory_resources":
            return call_tool(
                name, arguments, context=context, scope=scope, principal=principal
            )
        effective_arguments = dict(arguments) or derived_arguments
        validated = CanonicalInventorySelector(
            family=effective_arguments.get("family"),
            resource_selector=effective_arguments.get("resource_type"),
        )
        resource_selector = validated.resource_selector or ""
        if validated.family in {"os", "paas"} and not resource_selector.startswith("group:"):
            tool_arguments: dict[str, str] = {"family": validated.family}
            if resource_selector.startswith("type:"):
                tool_arguments["resource_type"] = resource_selector.removeprefix("type:")
            return call_tool(
                name,
                tool_arguments,
                context=context,
                scope=scope,
                principal=principal,
            )

        try:
            service = context.resolve_provider("inventory")
            if validated.family == "software":
                if resource_selector.startswith("group:"):
                    name_value, version = resource_selector.removeprefix("group:").split("|", 1)
                    result = service.software_detail(
                        name_value,
                        version,
                        scope,
                        offset=0,
                        limit=25,
                    )
                else:
                    result = service.software_collection(scope, offset=0, limit=25)
            elif validated.family == "os":
                result = service.detail(
                    resource_selector.removeprefix("group:"),
                    scope,
                    offset=0,
                    limit=25,
                )
            else:
                result = service.paas_detail(
                    resource_selector.removeprefix("group:"),
                    scope,
                    offset=0,
                    limit=25,
                )
            return _server_inventory_result(result)
        except ApiError as exc:
            return ToolResult(status=STATUS_UNAVAILABLE, warning=exc.message)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            logger.warning("canonical_inventory_provider_failed error=%s", exc)
            return ToolResult(
                status=STATUS_UNAVAILABLE,
                warning="The scoped inventory provider failed to answer",
            )

    return execute


def _filter_scoped(value: Any, scope: Scope) -> Any:
    """Recursively drop entities the caller is not entitled to see.

    Applied to the *whole* retrieval payload, not just the top-level hit list:
    the engine nests entities under several keys, and a filter that only walked
    one of them would leak out-of-scope facts into the model prompt.
    """
    if isinstance(value, dict):
        attributes = scope_attributes(value)
        if attributes and not scope.matches(attributes):
            return _HIDDEN
        return {
            key: filtered
            for key, child in value.items()
            if (filtered := _filter_scoped(child, scope)) is not _HIDDEN
        }
    if isinstance(value, list):
        return [
            filtered
            for child in value
            if (filtered := _filter_scoped(child, scope)) is not _HIDDEN
        ]
    return value


def _results_of(payload: dict[str, Any]) -> list[Any]:
    """Extract the hit list under whichever key the engine used."""
    for key in _RESULT_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


def _with_data_agent_warning(warnings: Iterable[str]) -> list[str]:
    return merge_warnings(warnings, data_agent_unavailable_warnings())


@router.post("/copilot/ask", summary="Ask the Operations Copilot")
def ask(
    payload: CopilotRequest,
    context: Context,
    scope: ReadScope,
) -> dict[str, Any]:
    """Answer an operational question from governed context.

    Returns the retrieved rows alongside the narrated answer so the UI can show
    both the prose and the underlying evidence.
    """
    question = payload.question.strip()
    warnings: list[str] = []

    try:
        subscription_ids = list(scope.values("subscription"))
        live_search = question.casefold().strip().startswith("show list of") and (
            "vm" in question.casefold() or "server" in question.casefold()
        )
        if (
            context.hybrid_search_provider is not None
            and subscription_ids
            and live_search
        ):
            retrieved = context.hybrid_search_provider(question, subscription_ids)
        else:
            retrieved = context.semantic().search(question)
    except ApiError:
        raise
    except (LookupError, ValueError) as exc:
        # An unsupported intent is a legitimate, expected outcome; report it as
        # a bounded 400 with the supported list rather than letting the model
        # answer a question the knowledge layer cannot ground.
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            str(exc) or "The Copilot cannot ground this question in operational context",
            details={"question": question},
        ) from exc

    # Filter the entire payload before anything is shown or sent to the model,
    # so out-of-scope facts never reach either the caller or Foundry.
    filtered = _filter_scoped(retrieved, scope)
    grounding: dict[str, Any] = filtered if isinstance(filtered, dict) else {}
    results = _results_of(grounding)

    answer: dict[str, Any] | None = None
    warnings = _with_data_agent_warning(warnings)
    agent = context.foundry_agent()
    if agent is None:
        warnings.append(
            "No Foundry prompt agent is configured; returning retrieved context "
            "without a narrated answer."
        )
    else:
        try:
            answer = agent.answer(question=question, context=grounding).to_dict()
        except FoundryAgentError as exc:
            # Never fail the turn on the narration layer: retrieval already
            # produced a usable, fully-evidenced answer.
            logger.warning("foundry_agent_unavailable error=%s", exc)
            if context.provider_runtime is not None:
                context.provider_runtime.record_failure("copilot", exc)
            warnings.append(
                "The Foundry prompt agent could not be reached; showing "
                "retrieved context only."
            )

    evidence = [
        Evidence.from_context(
            retrieved,
            source_engine=SOURCE_ENGINE,
            source_table="ontology_entities",
            confidence=CONFIDENCE_MEDIUM,
        )
    ]
    if answer is not None:
        evidence.append(
            Evidence(
                source_engine=NARRATION_ENGINE,
                source_table=str(answer.get("agent_name") or ""),
                timestamp=str(retrieved.get("freshness") or ""),
                # The narration is a restatement of medium-confidence retrieval;
                # it can never be more trustworthy than the facts it summarizes.
                confidence=CONFIDENCE_MEDIUM,
            )
        )

    return envelope(
        {
            "question": question,
            "intent": retrieved.get("intent"),
            "results": results,
            "answer": answer,
        },
        evidence=evidence,
        scope=scope.to_dict(),
        knowledge_version=str(retrieved.get("knowledge_version") or ""),
        warnings=warnings,
    )


@router.get("/copilot/tools", summary="Governed toolset the Copilot may call")
def tools(context: Context, scope: ReadScope) -> dict[str, Any]:
    """The tool contracts, for docs and for the UI's starter-question hints."""
    return envelope(
        {"tools": [
            *tool_catalog(),
            {
                "name": GROUP_LIST,
                "description": "List resource groups in one authorized subscription via Azure MCP.",
                "parameters": {"subscription": "Canonical subscription UUID"},
            },
            {
                "name": COMPUTE_VM_GET,
                "description": "Get one explicitly named VM in an authorized subscription via Azure MCP.",
                "parameters": {
                    "subscription": "Canonical subscription UUID",
                    "resource-group": "Resource group name",
                    "vm-name": "Virtual machine name",
                },
            },
            {
                "name": RESOURCE_HEALTH_GET,
                "description": "Get health for one explicit, non-nested resource in an authorized subscription via Azure MCP.",
                "parameters": {
                    "subscription": "Canonical subscription UUID",
                    "resourceId": "Full non-nested ARM resource ID",
                },
            },
            {
                "name": ADVISOR_SUMMARY,
                "description": "Summarize Azure Advisor recommendations by category in one authorized subscription.",
                "parameters": {"subscription": "Canonical subscription UUID"},
            },
            {
                "name": ADVISOR_LIST,
                "description": "List Azure Advisor recommendations in one authorized subscription.",
                "parameters": {"subscription": "Canonical subscription UUID"},
            },
            {
                "name": ROLE_ASSIGNMENT_LIST,
                "description": "List role assignments in one authorized subscription.",
                "parameters": {"subscription": "Canonical subscription UUID"},
            },
            {
                "name": HEALTH_EVENTS_LIST,
                "description": "List service health events attributed to one authorized subscription.",
                "parameters": {"subscription": "Canonical subscription UUID"},
            },
            {
                "name": ACTIVITY_LOG_LIST,
                "description": "List activity logs for one explicit, non-nested resource.",
                "parameters": {
                    "subscription": "Canonical subscription UUID",
                    "resourceId": "Full non-nested ARM resource ID",
                    "hours": "Lookback in hours, from 1 to 720",
                },
            },
            {
                "name": SERVICE_GUIDE,
                "description": "Retrieve public Azure Well-Architected guidance for a named service.",
                "parameters": {"service": "Azure service name"},
            },
            {
                "name": DEPLOYMENT_STATUS,
                "description": "Get the status of one named resource-group deployment.",
                "parameters": {
                    "subscription": "Canonical subscription UUID",
                    "resource-group": "Resource group name",
                    "deployment-name": "Deployment name",
                },
            },
            {
                "name": COST_SUMMARY,
                "description": "Get month-to-date pre-tax totals for one authorized subscription.",
                "parameters": {"subscription": "Canonical subscription UUID"},
            },
            {
                "name": SUBSCRIPTION_LIST,
                "description": "List subscriptions when the caller's read scope is unrestricted.",
                "parameters": {},
            },
            {
                "name": RESOURCE_GRAPH_QUERY,
                "description": "Run a read-only Resource Graph query when the caller's read scope is unrestricted.",
                "parameters": {"query": "Resource Graph query"},
            },
            {
                "name": POLICY_ASSIGNMENT_LIST,
                "description": "List subscription policy assignments, including inherited assignments, for an unrestricted reader.",
                "parameters": {"subscription": "Canonical subscription UUID"},
            },
            {
                "name": WEBAPP_GET,
                "description": "Get one explicitly named App Service web app.",
                "parameters": {"subscription": "Canonical subscription UUID", "resource-group": "Resource group name", "app": "App name"},
            },
            {
                "name": FUNCTIONAPP_GET,
                "description": "Get one explicitly named Function App.",
                "parameters": {"subscription": "Canonical subscription UUID", "resource-group": "Resource group name", "function-app": "Function App name"},
            },
            {
                "name": RESOURCE_LOG_QUERY,
                "description": "Query recent or error logs for an unrestricted reader.",
                "parameters": {"subscription": "Canonical subscription UUID", "resourceId": "Full non-nested ARM resource ID", "table": "Log table name", "query": "recent or errors", "hours": "Lookback in hours, from 1 to 720"},
            },
        ]},
        scope=scope.to_dict(),
    )


def _investigate_via_canonical(
    question: str,
    *,
    started: float,
    context: Any,
    scope: Any,
    principal: Any,
    session_id: str,
    hint_tool: str,
    hint_arguments: Mapping[str, Any],
    delegated_user: DelegatedFabricUserIdentity | None = None,
    thread_id: str | None = None,
    expected_thread_revision: int | None = None,
    request_key: str | None = None,
    thread_store: InvestigationThreadStore | None = None,
    replaced_expired: bool = False,
) -> dict[str, Any]:
    """Route ``/copilot/investigate`` through the canonical OrchestrationService.

    Translates the question to a canonical ``InvestigationRequest``, invokes
    ``OrchestrationService.execute`` via the shared adapter, and projects the
    result back to the legacy investigation wire shape so existing consumers
    see the same ``question``/``tool_calls``/``fact_status``/``warnings``
    contract.  Session continuity uses the canonical thread, not the legacy
    ``ConversationStore``.
    """
    additional_uncertainty = data_agent_unavailable_warnings()
    if replaced_expired:
        additional_uncertainty = [
            *additional_uncertainty,
            "The prior session is no longer available; this result starts a new thread.",
        ]
    try:
        result = execute_from_question(
            question,
            scope=scope,
            context=context,
            principal=principal,
            session_id=session_id,
            hint_tool=hint_tool,
            hint_arguments=hint_arguments,
            additional_uncertainty=additional_uncertainty,
            **({"delegated_user": delegated_user} if delegated_user is not None else {}),
            **(
                {
                    "thread_id": thread_id,
                    "expected_thread_revision": expected_thread_revision,
                    "request_key": request_key,
                    "thread_store": thread_store,
                }
                if request_key is not None
                else {}
            ),
        )
    except ThreadStoreUnavailable as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            (
                "Investigation continuity is unavailable. Provider work may have "
                "completed; inspect the receipt and retained history."
                if request_key is not None
                else "Investigation continuity is temporarily unavailable"
            ),
        ) from exc
    except ThreadRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            (
                "The retained thread changed. Provider work may have completed; "
                "inspect the receipt and retained history."
                if request_key is not None
                else "Investigation thread changed; retry the request"
            ),
        ) from exc
    except ThreadNotFound as exc:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            "The investigation thread is no longer available. Provider work may "
            "have completed; inspect retained history.",
        ) from exc
    duration_ms = (time.monotonic() - started) * 1000.0
    if duration_ms > INVESTIGATION_TIMEOUT_SECONDS * 1000.0:
        logger.warning(
            "copilot_investigation_over_budget duration_ms=%.0f question_len=%d",
            duration_ms,
            len(question),
        )
    audit_logger.info(
        "copilot_investigation subject=%s tools=%s statuses=%s fact_status=%s duration_ms=%.0f",
        principal.subject,
        result.selected_tools,
        [tr["status"] for tr in result.tool_results],
        result.status,
        duration_ms,
    )
    warnings = list(result.uncertainty)
    projected: dict[str, Any] = {
        "question": question,
        "tool_calls": [
            {
                "tool": tr["tool"],
                "arguments": dict(tr.get("arguments") or {}),
                "status": tr["status"],
                "data": tr.get("data"),
                "evidence": list(tr.get("evidence", ())),
                "warning": tr.get("warning", ""),
            }
            for tr in result.tool_results
        ],
        "answer": None,
        "fact_status": result.status,
        "warnings": warnings,
        "contract_version": result.contract_version,
        "thread_id": result.thread_id,
        "thread_revision": result.thread_revision,
        "synthesis": result.synthesis,
        "policy_status": result.policy_status,
        "fallback_reason": result.fallback_reason,
        "coverage": result.coverage.model_dump(mode="json"),
        "citations": [
            citation.model_dump(mode="json") for citation in result.citations
        ],
    }
    evidence: list[Evidence] = []
    for tr in result.tool_results:
        for ev in tr.get("evidence", ()):
            evidence.append(
                Evidence(
                    source_engine=str(ev.get("source_engine", "")),
                    source_table=str(ev.get("source_table", "")),
                    timestamp=str(ev.get("timestamp", "")),
                    resource_id=str(ev.get("resource_id", "")),
                    confidence=str(ev.get("confidence", CONFIDENCE_MEDIUM)),
                )
            )
    return envelope(
        projected,
        evidence=evidence,
        scope=scope.to_dict(),
        warnings=warnings,
    )


def _deterministic_session_thread(
    store: InvestigationThreadStore,
    session_id: str,
    principal_subject: str,
    scope: Scope,
    owner: dict[str, str],
    *,
    adopt_canonical_session: bool = False,
) -> tuple[str, int, bool]:
    """Resolve one principal-and-scope-bound durable legacy session."""
    identity = json.dumps(
        [session_id, scope.to_dict()],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    binding = f"deterministic-{hashlib.sha256(identity).hexdigest()}"
    replaced_expired = False
    for _ in range(2):
        thread_id = store.resolve_legacy_binding(binding, principal_subject, **owner)
        if thread_id is None:
            candidate_id = None
            if adopt_canonical_session:
                legacy_id = store.resolve_legacy_binding(session_id, principal_subject, **owner)
                if legacy_id is not None:
                    try:
                        legacy_snapshot = store.read_snapshot(
                            legacy_id, principal_subject, scope, **owner
                        )
                    except ThreadNotFound as exc:
                        if exc.reason in {"missing", "expired_idle", "expired_absolute"}:
                            store.forget_legacy_binding(
                                session_id,
                                principal_subject,
                                expected_thread_id=legacy_id,
                                **owner,
                            )
                            legacy_id = None
                            replaced_expired = True
                        elif exc.reason != "scope_widened":
                            raise
                    else:
                        if legacy_snapshot["continuation_scope_match"]:
                            candidate_id = legacy_id
                if legacy_id is None:
                    candidate = store.create(principal_subject, scope, **owner)
                    legacy_id = store.bind_legacy_session(
                        session_id, principal_subject, candidate.thread_id, **owner
                    )
                    try:
                        legacy_snapshot = store.read_snapshot(
                            legacy_id, principal_subject, scope, **owner
                        )
                    except ThreadNotFound as exc:
                        if exc.reason != "scope_widened":
                            raise
                    else:
                        if legacy_snapshot["continuation_scope_match"]:
                            candidate_id = legacy_id
            if candidate_id is None:
                candidate_id = store.create(principal_subject, scope, **owner).thread_id
            thread_id = store.bind_legacy_session(
                binding, principal_subject, candidate_id, **owner
            )
        try:
            snapshot = store.read_snapshot(thread_id, principal_subject, scope, **owner)
        except ThreadNotFound as exc:
            if exc.reason not in {"expired_idle", "expired_absolute", "missing"}:
                raise
            store.forget_legacy_binding(
                binding,
                principal_subject,
                expected_thread_id=thread_id,
                **owner,
            )
            replaced_expired = True
            continue
        if not snapshot["continuation_scope_match"]:
            raise ThreadNotFound(reason="scope_widened")
        return thread_id, snapshot["thread_revision"], replaced_expired
    raise ThreadRevisionConflict(current_revision=0)


@router.post("/copilot/investigate", summary="Multi-step Operations Copilot investigation")
def investigate(
    payload: InvestigationRequest,
    context: Context,
    scope: ReadScope,
    principal: CurrentPrincipal,
    delegated_user: DelegatedUser = None,
) -> dict[str, Any]:
    """Answer an operational question via a bounded tool-calling loop.

    Unlike ``/copilot/ask`` (single retrieval call), this plans up to
    :data:`MAX_TOOL_CALLS` governed tool invocations -- topology, traffic-flow,
    CVE exposure, incidents, remediation, and ontology context -- executes
    each one scope-filtered, and narrates the aggregate. Every tool call's
    status and evidence is returned alongside the narration so a caller can
    audit exactly what was observed vs. inferred vs. unavailable.
    """
    question = payload.question.strip()
    started = time.monotonic()

    canonical = canonical_orchestration_enabled() or payload.tool in AZURE_MCP_TOOLS
    if canonical and payload.request_key is None:
        return _investigate_via_canonical(
            question,
            started=started,
            context=context,
            scope=scope,
            principal=principal,
            session_id=payload.session_id,
            hint_tool=payload.tool,
            hint_arguments=payload.tool_arguments,
            **({"delegated_user": delegated_user} if delegated_user is not None else {}),
        )

    if not canonical and payload.tool and payload.tool not in tool_catalog_names():
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"Unknown tool {payload.tool!r}",
            details={"supported_tools": sorted(tool_catalog_names())},
        )

    receipt_store: CopilotRequestStore | None = None
    thread_store: InvestigationThreadStore | None = None
    owner: dict[str, str] = {}
    thread_id: str | None = None
    expected_revision = 0
    replaced_expired = False
    if payload.request_key is not None:
        thread_store = investigation_thread_store()
        owner = delegated_user_binding(delegated_user, principal.subject)
        if not isinstance(thread_store.documents, ReceiptDocuments):
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Durable request admission is unavailable; no provider work was "
                "dispatched for this attempt. Earlier requests may have completed.",
            )
        try:
            if payload.thread_id is not None:
                snapshot = thread_store.read_snapshot(
                    payload.thread_id,
                    principal.subject,
                    scope,
                    expected_revision=payload.expected_thread_revision,
                    **owner,
                )
                if not snapshot["continuation_scope_match"]:
                    raise ApiError(
                        ErrorCode.CONFLICT,
                        "Continuation requires the exact retained thread scope; "
                        "no provider work was dispatched for this attempt.",
                    )
                thread_id = payload.thread_id
                expected_revision = snapshot["thread_revision"]
            receipt_store = CopilotRequestStore(thread_store.documents)
            receipt_store.accept(
                principal.subject,
                payload.request_key,
                scope,
                payload.model_dump(exclude={"request_key"}),
                **owner,
            )
            if thread_id is None:
                if payload.session_id:
                    thread_id, expected_revision, replaced_expired = (
                        _deterministic_session_thread(
                            thread_store,
                            payload.session_id,
                            principal.subject,
                            scope,
                            owner,
                            adopt_canonical_session=canonical,
                        )
                    )
                else:
                    thread = thread_store.create(principal.subject, scope, **owner)
                    thread_id = thread.thread_id
        except ThreadNotFound as exc:
            raise ApiError(ErrorCode.NOT_FOUND, "Investigation thread not found") from exc
        except ThreadRevisionConflict as exc:
            raise ApiError(
                ErrorCode.CONFLICT,
                "The retained thread changed since the reviewed revision; "
                "no replacement conversation was opened.",
            ) from exc
        except (RequestAlreadyAccepted, RequestKeyExpired) as exc:
            raise ApiError(ErrorCode.CONFLICT, str(exc)) from exc
        except (RequestReceiptUnavailable, ThreadStoreUnavailable) as exc:
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Durable request admission or continuity is unavailable. "
                "No provider work was dispatched for this attempt. Earlier requests "
                "may have completed; inspect the outcome before starting another.",
            ) from exc

    if canonical:
        assert payload.request_key is not None
        assert thread_id is not None and receipt_store is not None and thread_store is not None
        result = _investigate_via_canonical(
            question,
            started=started,
            context=context,
            scope=scope,
            principal=principal,
            session_id=payload.session_id,
            hint_tool=payload.tool,
            hint_arguments=payload.tool_arguments,
            delegated_user=delegated_user,
            thread_id=thread_id,
            expected_thread_revision=expected_revision,
            request_key=payload.request_key,
            thread_store=thread_store,
            replaced_expired=replaced_expired,
        )
        data = result["data"]
        try:
            receipt_store.complete(
                principal.subject,
                payload.request_key,
                scope,
                thread_id=data["thread_id"],
                thread_revision=data["thread_revision"],
                **owner,
            )
        except RequestReceiptUnavailable as exc:
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "The result could not be durably confirmed. Provider work may have "
                "completed; inspect the receipt and retained history.",
            ) from exc
        data["request_key"] = payload.request_key
        return result

    investigation = run_investigation(
        question,
        context=context,
        scope=scope,
        principal=principal,
        hint_tool=payload.tool or None,
        hint_args=payload.tool_arguments,
    )
    warnings = _with_data_agent_warning(investigation.warnings)
    if expected_revision > 0:
        warnings.append(
            "This deterministic investigation is retained in the selected thread, "
            "but its answer does not use earlier turns as context."
        )
    if replaced_expired:
        warnings.append(
            "The prior session is no longer available; this result starts a new thread."
        )
    investigation = replace(investigation, warnings=tuple(warnings))
    duration_ms = (time.monotonic() - started) * 1000.0
    if duration_ms > INVESTIGATION_TIMEOUT_SECONDS * 1000.0:
        logger.warning(
            "copilot_investigation_over_budget duration_ms=%.0f question_len=%d",
            duration_ms,
            len(question),
        )

    if payload.session_id and payload.request_key is None:
        conversation_store().record(
            payload.session_id,
            principal.subject,
            investigation,
            **delegated_user_binding(delegated_user, principal.subject),
        )

    # Audit trail: which tools ran, their outcome, and who asked -- never the
    # question text or tool payloads, to avoid a secret sink in application
    # logs while still letting an operator reconstruct tool-selection behavior.
    audit_logger.info(
        "copilot_investigation subject=%s tools=%s statuses=%s fact_status=%s duration_ms=%.0f",
        principal.subject,
        [call.tool for call in investigation.calls],
        [call.result.status for call in investigation.calls],
        investigation.fact_status,
        duration_ms,
    )

    evidence: list[Evidence] = []
    for call in investigation.calls:
        evidence.extend(call.result.evidence)
    if investigation.answer is not None:
        evidence.append(
            Evidence(
                source_engine=NARRATION_ENGINE,
                source_table=str(investigation.answer.get("agent_name") or ""),
                confidence=CONFIDENCE_MEDIUM,
            )
        )

    result = investigation.to_dict()
    if payload.request_key is not None:
        assert thread_id is not None and receipt_store is not None and thread_store is not None
        result["request_key"] = payload.request_key
        try:
            thread = thread_store.append(
                thread_id,
                principal.subject,
                scope,
                result,
                expected_revision=expected_revision,
                **owner,
            )
            receipt_store.complete(
                principal.subject,
                payload.request_key,
                scope,
                thread_id=thread.thread_id,
                thread_revision=thread.revision,
                **owner,
            )
        except ThreadNotFound as exc:
            raise ApiError(
                ErrorCode.NOT_FOUND,
                "The investigation thread is no longer available. Provider work "
                "may have completed; inspect retained history.",
            ) from exc
        except ThreadRevisionConflict as exc:
            raise ApiError(
                ErrorCode.CONFLICT,
                "The retained thread changed while this request ran. Provider work "
                "may have completed; no replacement conversation was opened.",
            ) from exc
        except (RequestReceiptUnavailable, ThreadStoreUnavailable) as exc:
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "The result could not be durably confirmed. Provider work may have "
                "completed; inspect the receipt and retained history.",
            ) from exc
        result.update(
            thread_id=thread.thread_id,
            thread_revision=thread.revision,
        )
    return envelope(
        result,
        evidence=evidence,
        scope=scope.to_dict(),
        warnings=list(investigation.warnings),
    )


def _run_context_via_canonical(
    snapshot: PageSnapshot,
    *,
    context: Any,
    scope: Any,
    principal: Principal,
    additional_uncertainty: tuple[str, ...] = (),
    delegated_user: DelegatedFabricUserIdentity | None = None,
) -> dict[str, Any]:
    """Thin canonical adapter: route a context investigation through OrchestrationService.

    Translates the PageSnapshot's actual page kind, submitted evidence,
    freshness, and selected resources into the canonical v2 contract when the
    page kind has a valid canonical mapping.  Selects specialists through the
    canonical proposal→policy→execution loop rather than hardcoding a single
    specialist.  Projects a complete legacy ledger preserving canonical
    findings, evidence, citations, status, and warnings.

    Only called when ``snapshot.page_kind in CANONICAL_CONTEXT_PAGE_KINDS``;
    unsupported page kinds are routed through ``run_context_investigation``
    by the caller. Any delegated user must come from the validated request.
    """

    principal_subject = principal.subject
    ledger_binding = delegated_ledger_binding(delegated_user, principal_subject)
    identity_kwargs = (
        {"delegated_user": delegated_user} if delegated_user is not None else {}
    )

    # Translate PageSnapshot evidence rows into canonical SnapshotEvidence
    canonical_evidence = [
        SnapshotEvidence(
            evidence_id=row.evidence_id,
            source=row.section,
            status=(
                row.status
                if row.status in ("ok", "empty", "partial", "unavailable", "denied")
                else "ok"
            ),
            observed_at=getattr(row, "observed_at", ""),
            resource_id=getattr(row, "resource_id", ""),
            data=getattr(row, "data", {}),
        )
        for row in snapshot.evidence
    ]

    # Translate PageSnapshot freshness into canonical SnapshotFreshness
    canonical_freshness = [
        SnapshotFreshness(
            source=rec.source,
            observed_at=rec.observed_at,
            status=rec.status,
        )
        for rec in snapshot.freshness
    ]

    # Translate selected resources into Azure entity references
    canonical_entities = [
        AzureEntityRef(type="azure", resource_id=res.resource_id)
        for res in snapshot.selected_resources
    ]

    canonical_snapshot = EvidenceSnapshotV2(
        page_kind=snapshot.page_kind,
        page_id=snapshot.page_id,
        coverage=SnapshotCoverage(
            visible_count=len(snapshot.evidence),
            total_count=len(snapshot.evidence),
            complete=False,
        ),
        evidence=canonical_evidence,
        freshness=canonical_freshness,
        selected_entities=canonical_entities,
    )
    request = CanonicalInvestigationRequest(
        question=snapshot.question,
        requested_scope=scope.to_dict(),
        snapshot=canonical_snapshot,
    )
    selected_vnet_id = next(
        (
            resource.resource_id
            for resource in snapshot.selected_resources
            if resource.resource_type.casefold()
            == "microsoft.network/virtualnetworks"
        ),
        "",
    )
    network_planner = None
    if snapshot.page_kind == "network" and selected_vnet_id:
        network_planner = lambda _request: CandidatePlan(
            steps=[
                SpecialistStep(
                    specialist_id="network",
                    tool_calls=[
                        ToolCallCandidate(
                            tool="network_topology",
                            arguments={},
                            citation_ids=[COVERAGE_CITATION_ID],
                        ),
                        ToolCallCandidate(
                            tool="hub_dependents",
                            arguments={"vnet_id": selected_vnet_id},
                            citation_ids=[COVERAGE_CITATION_ID],
                        ),
                    ],
                )
            ],
            estimated_tokens=0,
            max_wall_seconds=5,
            mutation_intent=False,
        )

    def _safe_executor(
        name: str,
        arguments: Mapping[str, Any],
        *,
        context: Any,
        scope: Any,
    ) -> ToolResult:
        try:
            return call_tool(
                name, arguments, context=context, scope=scope, principal=principal
            )
        except (AttributeError, LookupError, RuntimeError, TypeError, ValueError):
            return ToolResult(
                status=STATUS_UNAVAILABLE,
                warning="Tool unavailable in context canonical mode",
            )

    executive_agent = None
    try:
        executive_agent = context.specialist_agent(EXECUTIVE_SPECIALIST_ID)
    except (AttributeError, LookupError, RuntimeError, TypeError, ValueError):
        executive_agent = None

    # Canonical proposal→policy→execution loop (no hardcoded planner)
    result = OrchestrationService(
        planner=network_planner,
        executor=_safe_executor,
        executive_agent=executive_agent,
        additional_uncertainty=additional_uncertainty,
    ).execute(
        request,
        context=context,
        principal_subject=principal_subject,
        effective_scope=scope,
        principal=principal,
        **identity_kwargs,
    )

    now = datetime.now(UTC).isoformat(timespec="seconds")
    selected_agents = [
        {"id": specialist_id}
        for specialist_id in result.selected_specialists
    ]
    tool_calls = [
        {
            "call_id": tr.get("call_id", ""),
            "tool": tr["tool"],
            "status": tr["status"],
            "data": tr.get("data"),
            "warning": tr.get("warning", ""),
            "specialist_id": tr.get("specialist_id", ""),
            "evidence": list(tr.get("evidence", ())),
            "operation": "delegate",
        }
        for tr in result.tool_results
    ]
    agent_runs = [
        {
            "agent_id": specialist_id,
            "status": (
                "not_started"
                if not any(
                    call["specialist_id"] == specialist_id
                    for call in tool_calls
                )
                else "partial"
                if any(
                    call["status"] != STATUS_OK
                    for call in tool_calls
                    if call["specialist_id"] == specialist_id
                )
                else STATUS_OK
            ),
            "tool_calls": [
                call
                for call in tool_calls
                if call["specialist_id"] == specialist_id
            ],
        }
        for specialist_id in result.selected_specialists
    ]
    citations = [
        citation.model_dump(mode="json")
        for citation in result.citations
    ]
    executive_synthesis = dict(result.synthesis or {})
    synthesis_claims = list(executive_synthesis.get("claims") or [])
    synthesis_narration = " ".join(
        str(claim.get("summary") or "").strip()
        for claim in synthesis_claims
        if isinstance(claim, Mapping) and str(claim.get("summary") or "").strip()
    )
    coordinator = executive_synthesis.get("coordinator")
    verified_coordinator = (
        executive_synthesis.get("mode") == "foundry"
        and isinstance(coordinator, Mapping)
        and all(
            isinstance(coordinator.get(field), str) and coordinator[field].strip()
            for field in ("name", "version", "model")
        )
    )
    synthesis_mode = (
        "foundry"
        if executive_synthesis.get("status") == "synthesized"
        and synthesis_narration
        and verified_coordinator
        else "unattributed"
        if executive_synthesis.get("status") == "synthesized" and synthesis_narration
        else "deterministic"
    )
    return {
        "contract_version": result.contract_version,
        "ledger_id": f"ctx-{_uuid.uuid4().hex[:12]}",
        "objective": snapshot.question,
        "scope": scope.to_dict(),
        "created_by": principal_subject,
        **ledger_binding,
        "created_at": now,
        "updated_at": now,
        "status": (
            "synthesized" if result.status in ("ok", "empty") else result.status
        ),
        "page_kind": snapshot.page_kind,
        "orchestration": {
            "runtime": "canonical",
            "strategy": "canonical_service",
            "selected_ids": result.selected_specialists,
            "policy_status": result.policy_status,
            "fallback_reason": result.fallback_reason,
        },
        "selected_agents": selected_agents,
        "agent_runs": agent_runs,
        "tool_calls": tool_calls,
        "findings": [
            {
                "finding_id": tr.get("call_id", ""),
                "tool": tr["tool"],
                "specialist_id": tr.get("specialist_id", ""),
                "status": tr["status"],
                "data": tr.get("data"),
                "citation_ids": [
                    citation["citation_id"]
                    for citation in citations
                    if citation["citation_id"].startswith(
                        f"tool:{tr.get('call_id', '')}:"
                    )
                ],
            }
            for tr in result.tool_results
            if tr.get("data")
        ],
        "synthesis": {
            "mode": synthesis_mode,
            "narration": synthesis_narration,
            "status": result.status,
            "policy_status": result.policy_status,
            "fallback_reason": result.fallback_reason,
            "coverage": result.coverage.model_dump(mode="json"),
            "uncertainty": list(result.uncertainty),
            "executive": executive_synthesis,
        },
        "synthesis_mode": synthesis_mode,
        "synthesis_agent": (
            coordinator["name"]
            if synthesis_mode == "foundry"
            else ""
        ),
        "citations": citations,
        "warnings": list(result.uncertainty),
        "stop_reason": "reassessed",
        "human_controls": {
            "available_actions": [
                "request_more_evidence",
                "approve_plan",
                "stop_investigation",
            ]
        },
        "decisions": [],
        "approvals": [],
        "thread_id": result.thread_id,
    }


@router.post(
    "/copilot/investigate-context",
    summary="Investigate the exact state shown on a supported page",
)
def investigate_context(
    payload: ContextInvestigationRequest,
    request: Request,
    context: Context,
    scope: RequestedScope,
    principal: CurrentPrincipal,
) -> dict[str, Any]:
    """Validate, analyze, and ledger a bounded contextual investigation."""
    snapshot = payload.snapshot
    requested_scope = scope
    additional_uncertainty = data_agent_unavailable_warnings()
    context.authorizer.require(principal, "read")
    try:
        scope = snapshot.validate_effective_scope(scope)
        scope = snapshot.validate_effective_scope(
            context.authorizer.effective_scope(principal, "read", scope)
        )
    except ValueError as exc:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            str(exc),
            details={"field": "snapshot.scope"},
        ) from exc
    delegated_user = get_snapshot_delegated_user(
        request, context, principal,
        requested_scope=requested_scope, effective_scope=scope,
    )
    try:
        if (
            canonical_orchestration_enabled()
            and snapshot.page_kind in CANONICAL_CONTEXT_PAGE_KINDS
        ):
            ledger = _run_context_via_canonical(
                snapshot,
                context=context,
                scope=scope,
                principal=principal,
                additional_uncertainty=additional_uncertainty,
                **(
                    {"delegated_user": delegated_user}
                    if delegated_user is not None
                    else {}
                ),
            )
        else:
            ledger = run_context_investigation(
                snapshot,
                context=context,
                scope=scope,
                principal=principal,
                **(
                    {"delegated_user": delegated_user}
                    if delegated_user is not None
                    else {}
                ),
            )
            if canonical_orchestration_enabled():
                ledger.setdefault("warnings", []).append(
                    f"Canonical context adapter unavailable for {snapshot.page_kind}; "
                    "used the explicit legacy rollback path."
                )
                ledger["orchestration"] = {
                    **dict(ledger.get("orchestration") or {}),
                    "fallback_reason": "unsupported_canonical_page_kind",
                }
    except ThreadStoreUnavailable as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Investigation continuity is temporarily unavailable",
        ) from exc
    except ThreadRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "Investigation thread changed; retry the request",
        ) from exc
    ledger["warnings"] = merge_warnings(
        ledger.get("warnings") or (), additional_uncertainty
    )
    ledger_store().add(ledger)
    evidence = [
        Evidence(
            source_engine="operations.PageSnapshot",
            source_table=f"page_snapshot:{snapshot.page_kind}",
            resource_id=row.resource_id,
            timestamp=row.observed_at,
            confidence=CONFIDENCE_MEDIUM,
        )
        for row in snapshot.evidence
    ]
    return envelope(
        public_ledger(ledger),
        evidence=evidence,
        scope=scope.to_dict(),
        warnings=list(ledger["warnings"]),
    )


def _rejected_overview_before_admission(
    error: ApiError,
    *,
    payload: CanonicalInvestigationPayload,
    scope: Scope,
    principal: CurrentPrincipal,
    owner: dict[str, str],
    receipts: CopilotRequestStore,
    receipt_payload: Mapping[str, Any],
) -> ApiError:
    """Signal rejection only after a create-only fence prevents key admission."""
    assert payload.request_key is not None
    try:
        receipts.reject_before_admission(
            principal.subject,
            payload.request_key,
            scope,
            receipt_payload,
            **owner,
        )
    except (RequestAlreadyAccepted, RequestKeyExpired, RequestReceiptUnavailable):
        return error
    return ApiError(
        error.code,
        error.message,
        {
            **error.details,
            "admission_status": "rejected_before_admission",
            "request_key": payload.request_key,
        },
    )


def _investigate_overview(
    payload: CanonicalInvestigationPayload,
    *,
    context: Context,
    scope: Scope,
    principal: CurrentPrincipal,
    delegated_user: DelegatedFabricUserIdentity | None,
) -> dict[str, Any]:
    """Admit once, read scoped overview evidence, and append by exact revision."""
    assert payload.request_key is not None
    store = investigation_thread_store()
    documents = store.documents if isinstance(store.documents, ReceiptDocuments) else None
    owner = delegated_user_binding(delegated_user, principal.subject)
    receipts = CopilotRequestStore(documents)
    receipt_payload = payload.model_dump(
        exclude={"snapshot", "hint", "request_key"},
        mode="json",
    )

    def rejected(error: ApiError) -> ApiError:
        return _rejected_overview_before_admission(
            error,
            payload=payload,
            scope=scope,
            principal=principal,
            owner=owner,
            receipts=receipts,
            receipt_payload=receipt_payload,
        )

    requested_scope = Scope.from_mapping(payload.requested_scope)
    try:
        authorized_scope = context.authorizer.effective_scope(
            principal, "read", requested_scope
        )
    except ApiError as exc:
        if exc.code != ErrorCode.FORBIDDEN:
            raise
        denial = rejected(exc)
        if denial is exc:
            raise
        raise denial from exc
    if not authorized_scope.is_satisfiable() or authorized_scope != scope:
        raise rejected(ApiError(
            ErrorCode.INVALID_REQUEST,
            "The requested overview scope must match the authorized query scope",
            details={"field": "requested_scope"},
        ))

    if documents is None:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Durable request admission is unavailable; no provider work was dispatched.",
        )
    thread_id = payload.thread_id
    expected_revision = 0
    if thread_id is not None:
        try:
            snapshot = store.read_snapshot(
                thread_id,
                principal.subject,
                scope,
                expected_revision=payload.expected_thread_revision,
                **owner,
            )
        except ThreadNotFound as exc:
            raise rejected(ApiError(
                ErrorCode.NOT_FOUND, "Investigation thread not found"
            )) from exc
        except ThreadRevisionConflict as exc:
            raise rejected(ApiError(
                ErrorCode.CONFLICT,
                "The retained thread changed since the reviewed revision; "
                "no provider work was dispatched.",
            )) from exc
        except ThreadStoreUnavailable as exc:
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Durable request admission or continuity is unavailable. "
                "No provider work was dispatched for this attempt; inspect the receipt.",
            ) from exc
        if not snapshot["continuation_scope_match"]:
            raise rejected(ApiError(
                ErrorCode.CONFLICT,
                "Continuation requires the exact retained thread scope; "
                "no provider work was dispatched.",
            ))
        expected_revision = snapshot["thread_revision"]
    try:
        receipts.accept(
            principal.subject,
            payload.request_key,
            scope,
            receipt_payload,
            **owner,
        )
        if thread_id is None:
            thread_id = store.create(principal.subject, scope, **owner).thread_id
    except ThreadNotFound as exc:
        raise ApiError(ErrorCode.NOT_FOUND, "Investigation thread not found") from exc
    except ThreadRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "Investigation continuity could not be established. This request "
            "may have been admitted; inspect its receipt.",
        ) from exc
    except (RequestAlreadyAccepted, RequestKeyExpired) as exc:
        raise ApiError(ErrorCode.CONFLICT, str(exc)) from exc
    except (RequestReceiptUnavailable, ThreadStoreUnavailable) as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Durable request admission or continuity is unavailable. "
            "No provider work was dispatched for this attempt; inspect the receipt.",
        ) from exc

    if (
        os.environ.get("AIOPS_AZURE_MCP_URL", "").strip()
        and _azure_question_call(payload.question, scope) is not None
    ):
        assert thread_id is not None
        try:
            azure_result = execute_from_question(
                payload.question,
                scope=scope,
                context=context,
                principal=principal,
                delegated_user=delegated_user,
                thread_id=thread_id,
                expected_thread_revision=expected_revision,
                request_key=payload.request_key,
                thread_store=store,
            )
        except ThreadNotFound as exc:
            raise ApiError(
                ErrorCode.NOT_FOUND,
                "The investigation thread is no longer available. Provider work may "
                "have completed; inspect retained history.",
            ) from exc
        except ThreadRevisionConflict as exc:
            raise ApiError(
                ErrorCode.CONFLICT,
                "The retained thread changed while this request ran. Provider work may "
                "have completed; inspect retained history.",
            ) from exc
        except ThreadStoreUnavailable as exc:
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Durable request continuity is unavailable. Provider work may have "
                "completed; inspect the receipt and retained history.",
            ) from exc

        result = azure_result.model_dump(mode="json")
        result["question"] = payload.question
        result["request_key"] = payload.request_key
        evidence = [
            Evidence(**item)
            for tool_result in result["tool_results"]
            for item in tool_result.get("evidence", ())
            if isinstance(item, Mapping)
        ]
        try:
            receipts.complete(
                principal.subject,
                payload.request_key,
                scope,
                thread_id=azure_result.thread_id,
                thread_revision=azure_result.thread_revision,
                **owner,
            )
        except (RequestReceiptUnavailable, ThreadStoreUnavailable) as exc:
            raise ApiError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "The result could not be durably confirmed. Provider work may have "
                "completed; inspect the receipt and retained history.",
            ) from exc
        return envelope(
            result,
            evidence=evidence,
            scope=scope.to_dict(),
            warnings=result["uncertainty"],
        )

    result, evidence = read_overview(
        context=context,
        scope=scope,
        question=payload.question,
        thread_id=thread_id,
        thread_revision=expected_revision + 1,
        request_key=payload.request_key,
        has_previous_turns=expected_revision > 0,
    )
    result["question"] = payload.question
    try:
        retained = store.append(
            thread_id,
            principal.subject,
            scope,
            result,
            expected_revision=expected_revision,
            **owner,
        )
        receipts.complete(
            principal.subject,
            payload.request_key,
            scope,
            thread_id=retained.thread_id,
            thread_revision=retained.revision,
            **owner,
        )
    except ThreadNotFound as exc:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            "The investigation thread is no longer available. Provider work may "
            "have completed; inspect retained history.",
        ) from exc
    except ThreadRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "The retained thread changed while this request ran. Provider work may "
            "have completed; no replacement conversation was opened.",
        ) from exc
    except (RequestReceiptUnavailable, ThreadStoreUnavailable) as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "The result could not be durably confirmed. Provider work may have "
            "completed; inspect the receipt and retained history.",
        ) from exc
    return envelope(
        result,
        evidence=evidence,
        scope=scope.to_dict(),
        warnings=result["uncertainty"],
    )


@router.post(
    "/copilot/investigations",
    summary="Run a canonical governed Operations Copilot investigation",
)
def investigate_canonical(
    payload: CanonicalInvestigationPayload,
    context: Context,
    scope: ReadScope,
    principal: CurrentPrincipal,
    delegated_user: DelegatedUser = None,
) -> dict[str, Any]:
    """Authorize inventory or server-rebuilt overview evidence."""

    if isinstance(payload.snapshot, CanonicalOverviewSnapshot):
        return _investigate_overview(
            payload,
            context=context,
            scope=scope,
            principal=principal,
            delegated_user=delegated_user,
        )

    request = CanonicalInvestigationRequest.model_validate(
        payload.model_dump(exclude={"hint", "request_key", "expected_thread_revision"})
    )
    browser_snapshot = request.snapshot
    try:
        selector = _inventory_selector(browser_snapshot)
    except (TypeError, ValueError) as exc:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            str(exc),
            details={"field": "snapshot.evidence"},
        ) from exc
    request = request.model_copy(
        update={
            "snapshot": browser_snapshot.model_copy(
                update={
                    "coverage": browser_snapshot.coverage.model_copy(
                        update={"complete": False}
                    ),
                    "freshness": [
                        item.model_copy(update={"status": "unavailable"})
                        for item in browser_snapshot.freshness
                    ],
                    # Browser rows select relevant governed tools but are never
                    # promoted into server citations or persisted as authority.
                    "evidence": [],
                }
            )
        }
    )
    azure_call = None
    if os.environ.get("AIOPS_AZURE_MCP_URL", "").strip():
        try:
            requested_scope = OrchestrationPolicy().validate_request(request, scope)
        except PolicyViolation as exc:
            raise ApiError(
                ErrorCode.INVALID_REQUEST,
                str(exc),
                details={"field": "requested_scope", "reason": exc.code},
            ) from exc
        azure_call = _azure_question_call(request.question, requested_scope)
    if azure_call is not None:
        try:
            validate_azure_arguments(*azure_call, requested_scope)
        except (TypeError, ValueError) as exc:
            raise ApiError(
                ErrorCode.INVALID_REQUEST,
                "Invalid Azure tool arguments.",
                details={"field": "hint.arguments"},
            ) from exc
        azure_result = execute_from_question(
            request.question,
            scope=requested_scope,
            context=context,
            principal=principal,
            delegated_user=delegated_user,
        )
        result_data = azure_result.model_dump(mode="json")
        result_data["question"] = request.question
        evidence = [
            Evidence(**item)
            for tool_result in result_data["tool_results"]
            for item in tool_result.get("evidence", ())
            if isinstance(item, Mapping)
        ]
        return envelope(
            result_data,
            evidence=evidence,
            scope=scope.to_dict(),
            warnings=list(azure_result.uncertainty),
        )

    specialist_id = (
        payload.hint.specialist_id
        if payload.hint is not None
        else INVENTORY_DATA_HEALTH_ID
    )
    tool = payload.hint.tool if payload.hint is not None else "inventory_resources"
    derived_arguments = selector.tool_arguments()
    hint_arguments = dict(payload.hint.arguments) if payload.hint is not None else {}
    selector_conflict = any(
        key in hint_arguments and hint_arguments[key] != value
        for key, value in derived_arguments.items()
    )
    candidate_arguments = {
        **hint_arguments,
        **derived_arguments,
        **({"selector_conflict": True} if selector_conflict else {}),
    }
    planner = lambda _request: CandidatePlan(
        steps=[
            SpecialistStep(
                specialist_id=specialist_id,
                tool_calls=[
                    ToolCallCandidate(
                        tool=tool,
                        arguments=candidate_arguments,
                        citation_ids=[COVERAGE_CITATION_ID],
                    )
                ],
            )
        ],
        estimated_tokens=0,
        max_wall_seconds=5,
    )

    additional_uncertainty = data_agent_unavailable_warnings()
    try:
        result = OrchestrationService(
            planner=planner,
            executor=_inventory_executor(selector, principal=principal),
            additional_uncertainty=additional_uncertainty,
        ).execute(
            request,
            context=context,
            principal_subject=principal.subject,
            effective_scope=scope,
            principal=principal,
            **({"delegated_user": delegated_user} if delegated_user is not None else {}),
        )
    except PolicyViolation as exc:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            str(exc),
            details={"field": "requested_scope", "reason": exc.code},
        ) from exc
    except ThreadStoreUnavailable as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Investigation continuity is temporarily unavailable",
        ) from exc
    except ThreadRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "Investigation thread changed; retry the request",
        ) from exc
    except ThreadNotFound as exc:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            "Investigation thread not found",
            details={"field": "thread_id"},
        ) from exc

    result_data = result.model_dump(mode="json")
    warnings = list(result.uncertainty)
    result_data["uncertainty"] = warnings
    result_data["citations"] = [
        citation
        for citation in result_data["citations"]
        if citation["citation_id"].startswith(("tool:", "retained:"))
    ]
    return envelope(
        result_data,
        scope=scope.to_dict(),
        warnings=warnings,
    )


@router.get("/copilot/requests/{request_key}", summary="Inspect a durable request outcome")
def request_receipt(
    request_key: str,
    context: Context,
    scope: ReadScope,
    principal: CurrentPrincipal,
    delegated_user: DelegatedUser = None,
) -> dict[str, Any]:
    """Read only one authorized request outcome; never rerun the question."""
    documents = investigation_thread_store().documents
    if not isinstance(documents, ReceiptDocuments):
        raise ApiError(ErrorCode.PROVIDER_UNAVAILABLE, "Request receipt storage is unavailable")
    try:
        data = CopilotRequestStore(documents).read(
            principal.subject,
            request_key,
            scope,
            **delegated_user_binding(delegated_user, principal.subject),
        )
    except RequestReceiptNotFound as exc:
        raise ApiError(ErrorCode.NOT_FOUND, "Request receipt not found") from exc
    except RequestReceiptUnavailable as exc:
        raise ApiError(ErrorCode.PROVIDER_UNAVAILABLE, str(exc)) from exc
    return envelope(
        data,
        scope=scope.to_dict(),
        warnings=[
            (
                "No provider work was dispatched for this rejected request."
                if data["status"] == "rejected_before_admission"
                else (
                    "Admission does not establish that work is running or was cancelled. "
                    "Only completed receipts identify an exact retained result."
                )
            )
        ],
    )


@router.get("/copilot/threads", summary="Discover retained investigation threads")
def retained_threads(
    context: Context,
    scope: ReadScope,
    principal: CurrentPrincipal,
    page: Annotated[int, Query(ge=0, le=31)] = 0,
    delegated_user: DelegatedUser = None,
) -> dict[str, Any]:
    """List a bounded authorized history page without renewing or executing work."""
    try:
        data = investigation_thread_store().list_owned(
            principal.subject,
            scope,
            page=page,
            **delegated_user_binding(delegated_user, principal.subject),
        )
    except ThreadStoreUnavailable as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Retained thread discovery is temporarily unavailable",
        ) from exc
    return envelope(
        data,
        scope=scope.to_dict(),
        warnings=[
            (
                "Storage pages are not chronological or a stable snapshot; "
                "reading them does not renew retention."
            )
        ],
    )


@router.get("/copilot/threads/{thread_id}/history", summary="Read retained thread history")
def retained_thread_history(
    thread_id: str,
    context: Context,
    scope: ReadScope,
    principal: CurrentPrincipal,
    expected_revision: Annotated[int | None, Query(ge=1)] = None,
    delegated_user: DelegatedUser = None,
) -> dict[str, Any]:
    """Read one exact authorized thread revision without renewing its retention."""
    if re.fullmatch(r"thr-[a-f0-9]{32}", thread_id) is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Investigation thread not found")
    try:
        data = investigation_thread_store().read_snapshot(
            thread_id,
            principal.subject,
            scope,
            expected_revision=expected_revision,
            **delegated_user_binding(delegated_user, principal.subject),
        )
    except ThreadNotFound as exc:
        raise ApiError(ErrorCode.NOT_FOUND, "Investigation thread not found") from exc
    except ThreadRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "Retained thread changed since the reviewed revision. "
            "No newer evidence was substituted.",
        ) from exc
    except ThreadStoreUnavailable as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Investigation history is temporarily unavailable",
        ) from exc
    return envelope(
        data,
        scope=scope.to_dict(),
        warnings=[
            (
                "Retained observations are historical, not current evidence. "
                "Reading them does not renew retention or execute tools."
            )
        ],
    )


@router.get("/copilot/history/{session_id}", summary="Bounded conversation history")
def history(
    session_id: str,
    context: Context,
    scope: ReadScope,
    principal: CurrentPrincipal,
    delegated_user: DelegatedUser = None,
) -> dict[str, Any]:
    """Prior turns for one caller's session -- never visible to another principal."""
    try:
        turns = (
            legacy_session_history(
                session_id,
                principal_subject=principal.subject,
                scope=scope,
                **(
                    {"delegated_user": delegated_user}
                    if delegated_user is not None
                    else {}
                ),
            )
            if canonical_orchestration_enabled()
            else conversation_store().history(
                session_id,
                principal.subject,
                **delegated_user_binding(delegated_user, principal.subject),
            )
        )
    except ThreadStoreUnavailable as exc:
        raise ApiError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Investigation continuity is temporarily unavailable",
        ) from exc
    except ThreadRevisionConflict as exc:
        raise ApiError(
            ErrorCode.CONFLICT,
            "Investigation thread changed; retry the request",
        ) from exc
    return envelope({"session_id": session_id, "turns": turns}, scope=scope.to_dict())


def tool_catalog_names() -> set[str]:
    return {entry["name"] for entry in tool_catalog()}
