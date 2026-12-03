"""Canonical governed orchestration service for the Inventory tracer."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from api.delegated_identity import (
    DelegatedFabricUserIdentity,
    delegated_user_binding,
)
from api.errors import ApiError
from api.rbac import Principal
from api.scope import Scope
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
    RESOURCE_HEALTH_GET,
    ROLE_ASSIGNMENT_LIST,
    SERVICE_GUIDE,
    SUBSCRIPTION_LIST,
    WEBAPP_GET,
    execute_azure_tool,
    validate_azure_arguments,
)
from operations.foundry_agent import (
    FoundryAgentError,
    executive_synthesis_input,
    narration_only_required,
    normalize_cited_findings,
    validate_executive_synthesis,
    verified_executive_coordinator,
)
from operations.investigation_thread_store import (
    OBSERVATION_CURRENT,
    OBSERVATION_HISTORICAL,
    InvestigationThread,
    InvestigationThreadStore,
    ThreadNotFound,
    ThreadRevisionConflict,
    ThreadStoreUnavailable,
    investigation_thread_store,
    scope_within,
)
from operations.maf_orchestrator import (
    build_deterministic_fallback,
    select_specialists_for_turn,
)
from operations.mcp_server import validate_tool_arguments
from operations.orchestration_contract import (
    COVERAGE_CITATION_ID,
    MAX_RESULT_UNCERTAINTY,
    CandidatePlan,
    Citation,
    EvidenceSnapshotV2,
    InvestigationRequest,
    OrchestrationResult,
    SnapshotCoverage,
    SpecialistStep,
    ToolCallCandidate,
)
from operations.orchestration_policy import OrchestrationPolicy, PolicyViolation
from operations.specialist_manifest import (
    PageMapping,
    SpecialistDefinition,
    load_specialist_manifest,
)
from operations.tools import (
    STATUS_DENIED,
    STATUS_EMPTY,
    STATUS_OK,
    STATUS_UNAVAILABLE,
    ToolResult,
    call_tool,
)

Planner = Callable[[InvestigationRequest], CandidatePlan | Mapping[str, Any]]
Executor = Callable[..., ToolResult]
_MAX_LEGACY_SESSIONS = 2_000
_legacy_session_lock = threading.Lock()
_legacy_session_threads: OrderedDict[tuple[str, str, str | None], str] = OrderedDict()
_STABLE_QUESTION_ROUTES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "incident",
        "incident",
        (
            r"\bincident(?:s)?\b",
            r"\boutage(?:s)?\b",
            r"\balert(?:s)?\b",
            r"\broot cause\b",
            r"\btimeline\b",
        ),
    ),
    (
        "vulnerability",
        "vulnerability",
        (
            r"\bcve(?:s)?\b",
            r"\bvulnerab\w*\b",
            r"\bexploit\w*\b",
            r"\bexposure\b",
            r"\battack path\b",
        ),
    ),
    (
        "governance",
        "governance",
        (
            r"\bowner(?:s|ship)?\b",
            r"\bgovernance\b",
            r"\bapprov\w*\b",
            r"\bpolicy\b",
            r"\bcompliance\b",
        ),
    ),
    (
        "network",
        "network",
        (
            r"\bnetwork\b",
            r"\btraffic\b",
            r"\bfirewall\b",
            r"\bnsg\b",
            r"\broute(?:s|d|ing)?\b",
            r"\breach(?:able|ability)?\b",
            r"\btopology\b",
        ),
    ),
)


def _merge_result_uncertainty(
    existing: Sequence[str], additions: Sequence[str]
) -> list[str]:
    merged = list(existing)
    for warning in additions:
        if warning not in merged:
            merged.append(warning)
    if len(merged) > MAX_RESULT_UNCERTAINTY:
        return [
            *merged[: MAX_RESULT_UNCERTAINTY - 1],
            "\n".join(merged[MAX_RESULT_UNCERTAINTY - 1 :]),
        ]
    return merged


class PlannerUnavailableError(RuntimeError):
    """The configured planner adapter cannot currently produce a proposal."""


class PlannerTimeoutError(TimeoutError):
    """The configured planner adapter exceeded its bounded response time."""


def _default_executor(
    name: str,
    arguments: Mapping[str, Any],
    *,
    context: Any,
    scope: Scope,
) -> ToolResult:
    return call_tool(name, arguments, context=context, scope=scope)


def _fallback_candidate(request: InvestigationRequest) -> CandidatePlan:
    """Construct a keyword-selected deterministic fallback.

    Delegates to ``build_deterministic_fallback`` so the same keyword
    selection and page-constraint logic produces a candidate that passes
    the identical policy validator applied to model-proposed plans.
    """
    return build_deterministic_fallback(request, load_specialist_manifest())


def _preferred_page_kind(specialist: SpecialistDefinition) -> PageMapping:
    """Return the stable primary page mapping for a selected specialist."""

    return specialist.page_mappings[0]


def _question_route(
    question: str,
    *,
    hint_tool: str,
) -> tuple[PageMapping, SpecialistDefinition | None]:
    """Resolve a question or tool hint to one manifest-backed page identity."""

    manifest = load_specialist_manifest()
    if hint_tool:
        for specialist in manifest.specialists:
            if hint_tool in specialist.operations_mcp_tools or (
                hint_tool in AZURE_MCP_TOOLS
                and AZURE_MCP_TOOLS[hint_tool] in specialist.azure_mcp_tools
            ):
                return _preferred_page_kind(specialist), specialist

    lowered = question.casefold()
    for page_kind, specialist_id, patterns in _STABLE_QUESTION_ROUTES:
        if any(re.search(pattern, lowered) for pattern in patterns):
            return page_kind, manifest.require(specialist_id)

    catalog = tuple(
        type(
            "_CatalogEntry",
            (),
            {"id": specialist.id, "keywords": specialist.intent_examples},
        )()
        for specialist in manifest.specialists
    )
    decision = select_specialists_for_turn(
        page_kind="investigate",
        question=question,
        page_specialists=manifest.page_mapping_projection(),
        catalog=catalog,
        limit=1,
    )
    if decision.selected_ids and decision.strategy != "page_fallback":
        specialist = manifest.require(decision.selected_ids[0])
        return _preferred_page_kind(specialist), specialist
    return "copilot", None


def _azure_question_call(
    question: str, scope: Scope
) -> tuple[str, dict[str, Any]] | None:
    """Build one Azure MCP call only when the question supplies exact selectors."""

    lowered = question.casefold()
    subscription_ids = re.findall(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        lowered,
    )
    scoped_subscriptions = scope.values("subscription")
    subscription = (
        subscription_ids[0]
        if len(set(subscription_ids)) == 1
        else next(iter(scoped_subscriptions))
        if not subscription_ids and len(scoped_subscriptions) == 1
        else ""
    )
    resource_id_match = re.search(
        r"(/subscriptions/[^\s\"']+/providers/[^\s\"']+)",
        question,
        flags=re.IGNORECASE,
    )

    def named_value(label: str) -> str:
        match = re.search(
            rf"\b{label}\s+(?:named\s+|called\s+)?[\"']?"
            r"([A-Za-z0-9_.()-]{1,90})[\"']?"
            r"(?=\s+(?:in|under|within|,|$)|$)",
            question,
            flags=re.IGNORECASE,
        )
        return match.group(1) if match else ""

    if not resource_id_match and re.search(
        r"\b(list|show|which|what)\b.*\bsubscriptions\b", lowered
    ):
        return SUBSCRIPTION_LIST, {}
    if re.search(r"\bresource groups\b", lowered) and subscription:
        return GROUP_LIST, {"subscription": subscription}
    if re.search(r"\badvisor\b", lowered) and subscription:
        if re.search(r"\b(summary|summarize|breakdown|by category|categories)\b", lowered):
            return ADVISOR_SUMMARY, {"subscription": subscription}
        if re.search(r"\b(recommendations?|list|show|which)\b", lowered):
            return ADVISOR_LIST, {"subscription": subscription}
    if re.search(r"\b(cost|spend|finops)\b", lowered) and subscription:
        return COST_SUMMARY, {"subscription": subscription}
    if re.search(r"\b(policy assignments?|effective policies)\b", lowered) and subscription:
        return POLICY_ASSIGNMENT_LIST, {"subscription": subscription}
    if re.search(r"\b(role assignments?|rbac permissions?)\b", lowered) and subscription:
        return ROLE_ASSIGNMENT_LIST, {"subscription": subscription}
    if re.search(r"\b(service health|health events?)\b", lowered) and subscription:
        return HEALTH_EVENTS_LIST, {"subscription": subscription}

    if resource_id_match and subscription:
        resource_id = resource_id_match.group(1).rstrip(".,;)")
        if re.search(r"\b(activity|change) logs?\b", lowered):
            hours_match = re.search(r"\blast\s+([0-9]{1,3})\s+hours?\b", lowered)
            if hours_match:
                return ACTIVITY_LOG_LIST, {
                    "subscription": subscription,
                    "resourceId": resource_id,
                    "hours": int(hours_match.group(1)),
                }
        if re.search(r"\b(resource )?health|availability\b", lowered):
            return RESOURCE_HEALTH_GET, {
                "subscription": subscription,
                "resourceId": resource_id,
            }

    if re.search(r"\b(virtual machine|vm)\b", lowered) and subscription:
        vm_name = named_value(r"(?:virtual machine|vm)")
        resource_group = named_value(r"resource group")
        if vm_name and resource_group:
            return COMPUTE_VM_GET, {
                "subscription": subscription,
                "resource-group": resource_group,
                "vm-name": vm_name,
            }
    if re.search(r"\bfunction app\b", lowered) and subscription:
        app_name = named_value(r"function app")
        resource_group = named_value(r"resource group")
        if app_name and resource_group:
            return FUNCTIONAPP_GET, {
                "subscription": subscription,
                "resource-group": resource_group,
                "function-app": app_name,
            }
    if re.search(r"\b(app service|web app)\b", lowered) and subscription:
        app_name = named_value(r"(?:app service|web app)")
        resource_group = named_value(r"resource group")
        if app_name and resource_group:
            return WEBAPP_GET, {
                "subscription": subscription,
                "resource-group": resource_group,
                "app": app_name,
            }
    if re.search(r"\bdeployment status\b", lowered) and subscription:
        deployment_name = named_value(r"deployment(?!\s+status)")
        resource_group = named_value(r"resource group")
        if deployment_name and resource_group:
            return DEPLOYMENT_STATUS, {
                "subscription": subscription,
                "resource-group": resource_group,
                "deployment-name": deployment_name,
            }
    if re.search(r"\b(well.architected|service guide|best practices?)\b", lowered):
        match = re.search(
            r"\b(?:for|about)\s+([A-Za-z0-9][A-Za-z0-9 _-]{0,80}?)(?:[?.!,]|$)",
            question,
            flags=re.IGNORECASE,
        )
        if match:
            return SERVICE_GUIDE, {"service": match.group(1).strip()}
    return None


def _azure_question_specialist(
    tool: str,
    selected: SpecialistDefinition | None,
) -> SpecialistDefinition | None:
    """Keep automatic Azure routing inside the manifest's read-only grants."""

    if selected is not None and AZURE_MCP_TOOLS[tool] in selected.azure_mcp_tools:
        return selected
    preferred = {
        GROUP_LIST: "inventory_data_health",
        SUBSCRIPTION_LIST: "inventory_data_health",
        ADVISOR_LIST: "finops",
        ADVISOR_SUMMARY: "finops",
        COST_SUMMARY: "finops",
        POLICY_ASSIGNMENT_LIST: "governance",
        ROLE_ASSIGNMENT_LIST: "identity_access",
        HEALTH_EVENTS_LIST: "resource_health_observability",
        RESOURCE_HEALTH_GET: "resource_health_observability",
        ACTIVITY_LOG_LIST: "resource_health_observability",
        COMPUTE_VM_GET: "patch",
        FUNCTIONAPP_GET: "patch",
        WEBAPP_GET: "patch",
        DEPLOYMENT_STATUS: "change",
        SERVICE_GUIDE: "governance",
    }.get(tool)
    if preferred is None:
        return None
    candidate = load_specialist_manifest().require(preferred)
    return (
        candidate
        if AZURE_MCP_TOOLS[tool] in candidate.azure_mcp_tools
        else None
    )


def _legacy_session_thread(
    session_id: str,
    principal_subject: str,
    *,
    delegated_user_sha256: str | None = None,
) -> str | None:
    if not session_id:
        return None
    key = (principal_subject, session_id, delegated_user_sha256)
    with _legacy_session_lock:
        store = investigation_thread_store()
        thread_id = (
            store.resolve_legacy_binding(
                session_id,
                principal_subject,
                delegated_user_sha256=delegated_user_sha256,
            )
            if store.is_durable
            else _legacy_session_threads.get(key)
        )
        if thread_id is not None:
            _legacy_session_threads[key] = thread_id
            _legacy_session_threads.move_to_end(key)
            while len(_legacy_session_threads) > _MAX_LEGACY_SESSIONS:
                _legacy_session_threads.popitem(last=False)
        return thread_id


def _legacy_session_thread_for_execution(
    session_id: str,
    principal_subject: str,
    scope: Scope,
    *,
    delegated_user_sha256: str | None = None,
) -> str | None:
    """Atomically bind a first legacy turn to one canonical thread."""

    if not session_id:
        return None
    key = (principal_subject, session_id, delegated_user_sha256)
    with _legacy_session_lock:
        store = investigation_thread_store()
        thread_id = (
            store.resolve_legacy_binding(
                session_id,
                principal_subject,
                delegated_user_sha256=delegated_user_sha256,
            )
            if store.is_durable
            else _legacy_session_threads.get(key)
        )
        if thread_id is None:
            thread_id = _adopt_or_create_thread(
                session_id,
                principal_subject,
                scope,
                delegated_user_sha256=delegated_user_sha256,
            )
            thread_id = store.bind_legacy_session(
                session_id,
                principal_subject,
                thread_id,
                delegated_user_sha256=delegated_user_sha256,
            )
        _legacy_session_threads[key] = thread_id
        _legacy_session_threads.move_to_end(key)
        while len(_legacy_session_threads) > _MAX_LEGACY_SESSIONS:
            _legacy_session_threads.popitem(last=False)
        return thread_id


def _adopt_or_create_thread(
    session_id: str,
    principal_subject: str,
    scope: Scope,
    *,
    delegated_user_sha256: str | None = None,
) -> str:
    """Adopt an active legacy conversation, or start an empty thread.

    The import is opportunistic: an operator who is mid-conversation when the
    canonical path takes over keeps their context instead of silently starting
    over. The legacy store is only read -- its turns are copied and stamped
    historical -- so old records stay byte-for-byte as they were written.
    """

    if delegated_user_sha256 is not None:
        return investigation_thread_store().create(
            principal_subject,
            scope,
            delegated_user_sha256=delegated_user_sha256,
        ).thread_id

    try:
        from operations.investigation import conversation_store

        legacy_turns = conversation_store().history(session_id, principal_subject)
    except Exception:  # noqa: BLE001 - continuity import is never load-bearing.
        legacy_turns = []
    if legacy_turns:
        imported = investigation_thread_store().import_legacy_turns(
            principal_subject,
            scope,
            legacy_turns,
        )
        if imported is not None:
            return imported.thread_id
    return investigation_thread_store().create(principal_subject, scope).thread_id


def _remember_legacy_session_thread(
    session_id: str,
    principal_subject: str,
    thread_id: str,
    *,
    delegated_user_sha256: str | None = None,
) -> None:
    if not session_id:
        return
    key = (principal_subject, session_id, delegated_user_sha256)
    with _legacy_session_lock:
        thread_id = investigation_thread_store().bind_legacy_session(
            session_id,
            principal_subject,
            thread_id,
            delegated_user_sha256=delegated_user_sha256,
        )
        _legacy_session_threads[key] = thread_id
        _legacy_session_threads.move_to_end(key)
        while len(_legacy_session_threads) > _MAX_LEGACY_SESSIONS:
            _legacy_session_threads.popitem(last=False)


def _forget_legacy_session_thread(
    session_id: str,
    principal_subject: str,
    *,
    expected_thread_id: str | None,
    delegated_user_sha256: str | None = None,
) -> None:
    if not session_id:
        return
    key = (principal_subject, session_id, delegated_user_sha256)
    with _legacy_session_lock:
        store = investigation_thread_store()
        if not store.is_durable and _legacy_session_threads.get(key) != expected_thread_id:
            raise ThreadRevisionConflict(current_revision=0)
        store.forget_legacy_binding(
            session_id,
            principal_subject,
            delegated_user_sha256=delegated_user_sha256,
            expected_thread_id=expected_thread_id,
        )
        if _legacy_session_threads.get(key) == expected_thread_id:
            _legacy_session_threads.pop(key, None)


_EXECUTIVE_INTENT_PATTERNS: tuple[str, ...] = (
    r"\bexecutive\b",
    r"\bexec summary\b",
    r"\bleadership\b",
    r"\bbrief(?:ing)?\s+(?:for|the)\b",
    r"\bboard\b",
    r"\bcross[- ]domain\b",
    r"\boverall (?:posture|picture|risk)\b",
)


@dataclass(frozen=True)
class SynthesisDecision:
    """Deterministic admission verdict for one turn."""

    admitted: bool
    reason: str
    domain_count: int


@dataclass(frozen=True)
class ExecutiveSynthesis:
    """What conditional synthesis produced, including why it did not run."""

    status: str
    reason: str
    domain_count: int
    claims: list[dict[str, Any]] = field(default_factory=list)
    warning: str = ""
    used_retained_evidence: list[dict[str, Any]] = field(default_factory=list)
    coordinator: dict[str, str] | None = None


@dataclass(frozen=True)
class OrchestrationTurn:
    """One canonical result plus the synthesis outcome that accompanied it."""

    result: OrchestrationResult
    synthesis: ExecutiveSynthesis


def executive_synthesis_decision(
    question: str,
    findings: Sequence[Mapping[str, Any]],
) -> SynthesisDecision:
    """Decide, before any model is contacted, whether aggregation is warranted.

    A second model call is only worth its latency, cost, and fabrication risk
    when there is actually something to reconcile: either the operator asked
    for an executive view outright, or two different domains produced material
    findings that cite evidence. One domain restating itself is not synthesis,
    and no cited findings leave synthesis nothing honest to say.
    """

    domains = {
        str(item.get("specialist_id") or "")
        for item in findings
        if isinstance(item, Mapping) and item.get("evidence_refs")
    }
    domains.discard("")
    domain_count = len(domains)
    if not domain_count:
        return SynthesisDecision(False, "no_cited_findings", 0)
    lowered = str(question or "").casefold()
    if any(re.search(pattern, lowered) for pattern in _EXECUTIVE_INTENT_PATTERNS):
        return SynthesisDecision(True, "explicit_intent", domain_count)
    if domain_count >= 2:
        return SynthesisDecision(True, "multi_domain", domain_count)
    return SynthesisDecision(False, "single_domain", domain_count)


def _delegated_thread_binding(
    delegated_user: DelegatedFabricUserIdentity | None,
    principal_subject: str,
) -> dict[str, str]:
    try:
        return delegated_user_binding(delegated_user, principal_subject)
    except ValueError:
        raise ThreadNotFound(reason="principal_mismatch") from None


class OrchestrationService:
    """Execute a fully validated plan and persist only authorized result state."""

    def __init__(
        self,
        *,
        planner: Planner | None = None,
        executor: Executor = _default_executor,
        policy: OrchestrationPolicy | None = None,
        thread_store: InvestigationThreadStore | None = None,
        clock: Callable[[], float] = time.monotonic,
        executive_agent: Any = None,
        telemetry: Any = None,
        additional_uncertainty: Sequence[str] = (),
    ) -> None:
        self.planner = planner
        self.executor = executor
        self.policy = policy or OrchestrationPolicy()
        self.thread_store = thread_store or investigation_thread_store()
        self.clock = clock
        self.executive_agent = executive_agent
        self.telemetry = telemetry
        self.additional_uncertainty = tuple(additional_uncertainty)

    def execute(
        self,
        request: InvestigationRequest,
        *,
        context: Any,
        principal_subject: str,
        effective_scope: Scope,
        principal: Principal | None = None,
        max_wall_seconds: float | None = None,
        delegated_user: DelegatedFabricUserIdentity | None = None,
        expected_thread_revision: int | None = None,
        request_key: str | None = None,
    ) -> OrchestrationResult:
        """Execute one canonical request and return only the canonical result.

        A supplied delegated user must come from the validated request.
        """

        return self.execute_turn(
            request,
            context=context,
            principal_subject=principal_subject,
            effective_scope=effective_scope,
            principal=principal,
            max_wall_seconds=max_wall_seconds,
            delegated_user=delegated_user,
            expected_thread_revision=expected_thread_revision,
            request_key=request_key,
        ).result

    def execute_turn(
        self,
        request: InvestigationRequest,
        *,
        context: Any,
        principal_subject: str,
        effective_scope: Scope,
        principal: Principal | None = None,
        max_wall_seconds: float | None = None,
        delegated_user: DelegatedFabricUserIdentity | None = None,
        expected_thread_revision: int | None = None,
        request_key: str | None = None,
    ) -> OrchestrationTurn:
        """Execute a request; any delegated user must be validated by its caller."""

        thread_binding = _delegated_thread_binding(delegated_user, principal_subject)
        if self.telemetry is None:
            api_telemetry = getattr(context, "telemetry", None)
            self.telemetry = getattr(api_telemetry, "orchestration", None)
        if self.executive_agent is None:
            resolver = getattr(context, "specialist_agent", None)
            if callable(resolver):
                try:
                    self.executive_agent = resolver("executive_summary")
                except (ApiError, ConnectionError, FoundryAgentError, TimeoutError):
                    self.executive_agent = None

        requested_scope = self.policy.validate_request(request, effective_scope)
        if request.thread_id:
            thread = self.thread_store.authorize(
                request.thread_id,
                principal_subject,
                requested_scope,
                **thread_binding,
            )
            thread_outcome = "continued"
        else:
            thread = self.thread_store.create(
                principal_subject, requested_scope, **thread_binding
            )
            thread_outcome = "created"
        if expected_thread_revision is not None and thread.revision != expected_thread_revision:
            raise ThreadRevisionConflict(current_revision=thread.revision)
        self._record_thread_metric(thread_outcome, thread.durability)
        started = self.clock()
        candidate, policy_status, fallback_reason = self._resolve_candidate(
            request,
            effective_scope,
        )
        wall_seconds = min(
            candidate.max_wall_seconds,
            self.policy.limits.max_wall_seconds,
        )
        if max_wall_seconds is not None:
            wall_seconds = min(wall_seconds, max(0.0, max_wall_seconds))
        deadline = started + wall_seconds
        tool_results: list[dict[str, Any]] = []
        tool_statuses: list[str] = []
        citations = self._snapshot_citations(request)
        selected_specialists: list[str] = []
        selected_tools: list[str] = []
        budget_exhausted = False
        turn_qualifier = (
            f"{thread.thread_id}:rev-{thread.revision + 1}:turn-{uuid.uuid4().hex}"
        )

        for step_index, step in enumerate(candidate.steps):
            selected_specialists.append(step.specialist_id)
            for call_index, call in enumerate(step.tool_calls):
                if self.clock() >= deadline:
                    budget_exhausted = True
                    break
                selected_tools.append(call.tool)
                if call.tool in AZURE_MCP_TOOLS:
                    result = execute_azure_tool(
                        tool=call.tool,
                        arguments=call.arguments,
                        scope=requested_scope,
                        specialist_id=step.specialist_id,
                        principal=principal,
                        principal_subject=principal_subject,
                        context=context,
                        timeout_seconds=max(0.001, deadline - self.clock()),
                    )
                else:
                    result = self.executor(
                        call.tool,
                        call.arguments,
                        context=context,
                        scope=requested_scope,
                    )
                if not isinstance(result, ToolResult):
                    raise TypeError("orchestration executor must return ToolResult")
                tool_statuses.append(result.status)
                self._record_delegation_metric(
                    specialist_id=step.specialist_id,
                    tool=call.tool,
                    status=result.status,
                    policy_status=policy_status,
                    started=started,
                    evidence_count=len(result.evidence),
                )
                call_id = (
                    f"{turn_qualifier}:{step_index}:{call_index}:"
                    f"{step.specialist_id}:{call.tool}"
                )
                tool_results.append(
                    {
                        "call_id": call_id,
                        "specialist_id": step.specialist_id,
                        "tool": call.tool,
                        "arguments": dict(call.arguments),
                        **result.to_dict(),
                    }
                )
                for index, evidence in enumerate(result.evidence):
                    citations.append(
                        Citation(
                            citation_id=f"tool:{call_id}:{index}",
                            source=(
                                evidence.source_engine
                                if not evidence.source_table
                                else f"{evidence.source_engine}:{evidence.source_table}"
                            ),
                            status=result.status,
                            observed_at=evidence.timestamp,
                            resource_id=evidence.resource_id,
                        )
                    )
                if self.clock() >= deadline:
                    budget_exhausted = True
                    break
            if budget_exhausted:
                break

        uncertainty = self._uncertainty(
            request,
            tool_statuses,
            budget_exhausted=budget_exhausted,
        )
        status = self._result_status(
            tool_statuses,
            uncertainty,
            budget_exhausted=budget_exhausted,
        )
        retained_evidence = self._retained_evidence(thread, requested_scope)
        synthesis = self._synthesize(
            request.question,
            tool_results,
            retained_evidence=retained_evidence,
            selected_resource_ids=[
                str(getattr(entity, "resource_id", "") or "")
                for entity in request.snapshot.selected_entities
            ],
            deadline=deadline,
        )
        if synthesis.warning:
            uncertainty = [*uncertainty, synthesis.warning]
        citations.extend(
            Citation(
                citation_id=str(item["evidence_id"]),
                source=str(item["source"]),
                status=str(item["status"]),
            )
            for item in synthesis.used_retained_evidence
        )
        budget_exhausted = budget_exhausted or self.clock() >= deadline
        self._record_budget_metric(budget_exhausted, started)
        if policy_status == "fallback":
            self._record_fallback_metric(fallback_reason)
        result = OrchestrationResult(
            status=status,
            policy_status=policy_status,
            fallback_reason=fallback_reason,
            selected_specialists=selected_specialists,
            selected_tools=selected_tools,
            tool_results=tool_results,
            uncertainty=uncertainty,
            coverage=request.snapshot.coverage,
            citations=self._deduplicate_citations(citations),
            thread_id=thread.thread_id,
            thread_revision=thread.revision + 1,
            synthesis={
                "status": synthesis.status,
                "reason": synthesis.reason,
                "domain_count": synthesis.domain_count,
                "claims": synthesis.claims,
                "warning": synthesis.warning,
                **(
                    {
                        "mode": "foundry",
                        "narration": " ".join(
                            str(claim["summary"]).strip()
                            for claim in synthesis.claims
                            if str(claim["summary"]).strip()
                        ),
                        "coordinator": synthesis.coordinator,
                    }
                    if synthesis.coordinator is not None
                    else {}
                ),
            },
        )
        return OrchestrationTurn(
            result=self._record_turn(
                thread,
                principal_subject=principal_subject,
                requested_scope=requested_scope,
                question=request.question,
                result=result,
                expected_thread_revision=expected_thread_revision,
                request_key=request_key,
                **thread_binding,
            ),
            synthesis=synthesis,
        )

    # -- conditional executive synthesis ----------------------------------

    @staticmethod
    def _retained_evidence(
        thread: InvestigationThread,
        current_scope: Scope,
    ) -> list[dict[str, Any]]:
        """Project the thread's retained citations for synthesis reconciliation.

        Only identity, source, status, and observation status travel: carried
        evidence exists so synthesis can say "this was true an hour ago", not
        so a second model can re-read raw provider payloads.
        """

        retained: list[dict[str, Any]] = []
        for turn in thread.turns:
            if not scope_within(turn.scope, current_scope):
                continue
            turn_revision = int(turn.payload.get("thread_revision") or 0)
            turn_identity = (
                f"rev-{turn_revision}"
                if turn_revision > 0
                else "turn-"
                + uuid.uuid5(
                    uuid.NAMESPACE_OID,
                    (
                        f"{thread.thread_id}:{turn.recorded_at}:"
                        + json.dumps(
                            turn.payload,
                            default=str,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                    ),
                ).hex
            )
            for citation_index, citation in enumerate(
                turn.payload.get("citations") or []
            ):
                if not isinstance(citation, Mapping):
                    continue
                original_id = str(citation.get("citation_id") or "")
                if not original_id:
                    continue
                citation_token = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    original_id,
                ).hex[:16]
                retained.append(
                    {
                        "evidence_id": (
                            f"retained:{thread.thread_id}:{turn_identity}:"
                            f"citation-{citation_index}:{citation_token}"
                        ),
                        "original_evidence_id": original_id,
                        "source": str(citation.get("source") or ""),
                        "status": str(citation.get("status") or ""),
                        "observation_status": OBSERVATION_HISTORICAL,
                    }
                )
        return retained

    def _synthesize(
        self,
        question: str,
        tool_results: Sequence[Mapping[str, Any]],
        *,
        retained_evidence: Sequence[Mapping[str, Any]],
        selected_resource_ids: Sequence[str] = (),
        deadline: float | None = None,
    ) -> ExecutiveSynthesis:
        """Run at most one citation-closed aggregation call, or none at all."""

        findings = normalize_cited_findings(
            tool_results,
            selected_resource_ids=selected_resource_ids,
        )
        decision = executive_synthesis_decision(question, findings)
        if not decision.admitted:
            synthesis = ExecutiveSynthesis(
                status="skipped",
                reason=decision.reason,
                domain_count=decision.domain_count,
            )
            self._record_synthesis_metric(synthesis)
            return synthesis
        if deadline is not None and self.clock() >= deadline:
            synthesis = ExecutiveSynthesis(
                status="degraded",
                reason=decision.reason,
                domain_count=decision.domain_count,
                warning=(
                    "Executive synthesis was skipped because the canonical "
                    "wall-clock budget was exhausted."
                ),
            )
            self._record_synthesis_metric(synthesis)
            return synthesis
        if self.executive_agent is None:
            synthesis = ExecutiveSynthesis(
                status="degraded",
                reason=decision.reason,
                domain_count=decision.domain_count,
                warning=(
                    "Executive synthesis was unavailable; direct specialist "
                    "findings are shown instead."
                ),
            )
            self._record_synthesis_metric(synthesis)
            return synthesis

        stage_started = self.clock()
        synthesis_input = executive_synthesis_input(
            findings,
            retained_evidence=retained_evidence,
        )
        evidence_refs = {
            ref
            for finding in synthesis_input["findings"]
            for ref in finding["evidence_refs"]
        }
        evidence_refs.update(
            str(item.get("evidence_id") or "")
            for item in synthesis_input["retained_evidence"]
            if item.get("evidence_id")
        )
        remaining_seconds = (
            max(0.0, deadline - self.clock())
            if deadline is not None
            else None
        )
        if remaining_seconds is not None and remaining_seconds <= 0:
            synthesis = ExecutiveSynthesis(
                status="degraded",
                reason=decision.reason,
                domain_count=decision.domain_count,
                warning=(
                    "Executive synthesis was skipped because the canonical "
                    "wall-clock budget was exhausted."
                ),
            )
            self._record_synthesis_metric(synthesis)
            return synthesis
        try:
            answer_kwargs = {
                "question": question,
                "context": synthesis_input,
            }
            if remaining_seconds is not None:
                answer_kwargs["timeout_seconds"] = remaining_seconds
            answer = self.executive_agent.answer(**answer_kwargs)
            claims = validate_executive_synthesis(
                getattr(answer, "text", ""),
                evidence_refs=evidence_refs,
            )
        except FoundryAgentError:
            # A rejected or unreachable narrator must not remove the evidence
            # the specialists already produced, so the turn degrades to their
            # direct findings and says so rather than failing.
            synthesis = ExecutiveSynthesis(
                status="degraded",
                reason=decision.reason,
                domain_count=decision.domain_count,
                warning=(
                    "Executive synthesis was withheld; direct specialist "
                    "findings are shown instead."
                ),
            )
        except (AttributeError, ConnectionError, TimeoutError, TypeError, ValueError):
            synthesis = ExecutiveSynthesis(
                status="degraded",
                reason=decision.reason,
                domain_count=decision.domain_count,
                warning=(
                    "Executive synthesis was withheld; direct specialist "
                    "findings are shown instead."
                ),
            )
        else:
            used_refs = {
                str(ref)
                for claim in claims
                for ref in claim.get("evidence_refs") or []
            }
            coordinator = verified_executive_coordinator(self.executive_agent, answer)
            synthesis = ExecutiveSynthesis(
                status="synthesized",
                reason=decision.reason,
                domain_count=decision.domain_count,
                claims=claims,
                coordinator=coordinator,
                used_retained_evidence=[
                    dict(item)
                    for item in synthesis_input["retained_evidence"]
                    if item.get("evidence_id") in used_refs
                ],
            )
        self._record_stage_metric("synthesis", stage_started)
        self._record_synthesis_metric(synthesis)
        return synthesis

    # -- telemetry --------------------------------------------------------

    def _record_delegation_metric(
        self,
        *,
        specialist_id: str,
        tool: str,
        status: str,
        policy_status: str,
        started: float,
        evidence_count: int,
    ) -> None:
        if self.telemetry is None:
            return
        self.telemetry.record_delegation(
            stage="specialist",
            specialist_id=specialist_id,
            tool=tool,
            status=status,
            policy_status=policy_status,
            duration_ms=(self.clock() - started) * 1000.0,
        )
        if evidence_count:
            self.telemetry.record_evidence(
                status=status,
                observation_status=OBSERVATION_CURRENT,
                count=evidence_count,
            )

    def _record_stage_metric(self, stage: str, started: float) -> None:
        if self.telemetry is None:
            return
        self.telemetry.record_stage_latency(
            stage=stage,
            duration_ms=(self.clock() - started) * 1000.0,
        )

    def _record_budget_metric(self, exhausted: bool, started: float) -> None:
        if self.telemetry is None:
            return
        duration_ms = (self.clock() - started) * 1000.0
        self.telemetry.record_budget(
            outcome="exhausted" if exhausted else "within_budget",
            duration_ms=duration_ms,
        )
        self.telemetry.record_stage_latency(stage="total", duration_ms=duration_ms)

    def _record_fallback_metric(self, reason: str) -> None:
        if self.telemetry is None:
            return
        self.telemetry.record_fallback(reason=reason or "none")

    def _record_synthesis_metric(self, synthesis: ExecutiveSynthesis) -> None:
        if self.telemetry is None:
            return
        self.telemetry.record_synthesis(
            decision=synthesis.reason,
            status=synthesis.status,
            domain_count=synthesis.domain_count,
        )

    def _record_thread_metric(self, outcome: str, durability: str) -> None:
        if self.telemetry is None:
            return
        self.telemetry.record_thread(outcome=outcome, durability=durability)

    def unsupported(
        self,
        request: InvestigationRequest,
        *,
        principal_subject: str,
        effective_scope: Scope,
        reason: str = "unsupported_intent",
        delegated_user: DelegatedFabricUserIdentity | None = None,
        expected_thread_revision: int | None = None,
        request_key: str | None = None,
    ) -> OrchestrationResult:
        """Persist a no-I/O turn; any delegated user must be caller-validated."""

        thread_binding = _delegated_thread_binding(delegated_user, principal_subject)
        requested_scope = self.policy.validate_request(request, effective_scope)
        if request.thread_id:
            thread = self.thread_store.authorize(
                request.thread_id,
                principal_subject,
                requested_scope,
                **thread_binding,
            )
        else:
            thread = self.thread_store.create(
                principal_subject, requested_scope, **thread_binding
            )
        if expected_thread_revision is not None and thread.revision != expected_thread_revision:
            raise ThreadRevisionConflict(current_revision=thread.revision)
        result = OrchestrationResult(
            status=STATUS_UNAVAILABLE,
            policy_status="fallback",
            fallback_reason=reason,
            uncertainty=[
                "No planned tool is available to this specialist with the supplied arguments."
                if reason == "no_granted_planned_tool"
                else "No supported specialist intent matched the question."
            ],
            coverage=request.snapshot.coverage,
            citations=self._snapshot_citations(request),
            thread_id=thread.thread_id,
            thread_revision=thread.revision + 1,
        )
        return self._record_turn(
            thread,
            principal_subject=principal_subject,
            requested_scope=requested_scope,
            question=request.question,
            result=result,
            expected_thread_revision=expected_thread_revision,
            request_key=request_key,
            **thread_binding,
        )

    def _record_turn(
        self,
        thread: InvestigationThread,
        *,
        principal_subject: str,
        requested_scope: Scope,
        question: str,
        result: OrchestrationResult,
        delegated_user_sha256: str | None = None,
        expected_thread_revision: int | None = None,
        request_key: str | None = None,
    ) -> OrchestrationResult:
        """Append one turn under optimistic concurrency and report the outcome.

        Legacy turns reconcile a superseded revision once and report it in
        ``uncertainty``. Keyed turns retain their exact admitted revision and
        fail on conflict instead of rebasing.
        """

        if self.additional_uncertainty:
            result = result.model_copy(
                update={
                    "uncertainty": _merge_result_uncertainty(
                        result.uncertainty, self.additional_uncertainty
                    )
                }
            )
        payload = {"question": question, **result.model_dump(mode="json")}
        if request_key is not None:
            payload["request_key"] = request_key
        thread_binding = (
            {"delegated_user_sha256": delegated_user_sha256}
            if delegated_user_sha256 is not None
            else {}
        )
        try:
            updated = self.thread_store.append(
                thread.thread_id,
                principal_subject,
                requested_scope,
                payload,
                expected_revision=(
                    expected_thread_revision
                    if expected_thread_revision is not None
                    else thread.revision
                ),
                **thread_binding,
            )
        except ThreadRevisionConflict as conflict:
            if expected_thread_revision is not None:
                raise
            reconciliation_warning = (
                "A concurrent turn superseded this thread revision."
            )
            reconciled = result.model_copy(
                update={
                    "thread_revision": conflict.current_revision + 1,
                    "uncertainty": _merge_result_uncertainty(
                        result.uncertainty, (reconciliation_warning,)
                    ),
                }
            )
            reconciled_payload = {
                "question": question,
                **reconciled.model_dump(mode="json"),
            }
            updated = self.thread_store.append(
                thread.thread_id,
                principal_subject,
                requested_scope,
                reconciled_payload,
                expected_revision=conflict.current_revision,
                **thread_binding,
            )
            return reconciled.model_copy(
                update={"thread_revision": updated.revision}
            )
        return result.model_copy(update={"thread_revision": updated.revision})

    def _resolve_candidate(
        self,
        request: InvestigationRequest,
        effective_scope: Scope,
    ) -> tuple[CandidatePlan, str, str]:
        if self.planner is None:
            return self._validated_fallback(
                request,
                effective_scope,
                "planner_unavailable",
            )
        try:
            proposal = self.planner(request)
            candidate = (
                proposal
                if isinstance(proposal, CandidatePlan)
                else CandidatePlan.model_validate(proposal)
            )
        except (PlannerTimeoutError, TimeoutError):
            return self._validated_fallback(
                request,
                effective_scope,
                "planner_timeout",
            )
        except (ConnectionError, FoundryAgentError, PlannerUnavailableError):
            return self._validated_fallback(
                request,
                effective_scope,
                "planner_unavailable",
            )
        except (TypeError, ValueError, ValidationError):
            return self._validated_fallback(
                request,
                effective_scope,
                "planner_parse_error",
            )
        try:
            return (
                self.policy.validate(
                    request=request,
                    candidate=candidate,
                    effective_scope=effective_scope,
                ),
                "accepted",
                "",
            )
        except PolicyViolation as exc:
            return self._validated_fallback(
                request,
                effective_scope,
                f"candidate_rejected:{exc.code}",
            )

    def _validated_fallback(
        self,
        request: InvestigationRequest,
        effective_scope: Scope,
        reason: str,
    ) -> tuple[CandidatePlan, str, str]:
        fallback = _fallback_candidate(request)
        validated = self.policy.validate(
            request=request,
            candidate=fallback,
            effective_scope=effective_scope,
        )
        return validated, "fallback", reason

    @staticmethod
    def _snapshot_citations(request: InvestigationRequest) -> list[Citation]:
        coverage = request.snapshot.coverage
        coverage_status = (
            STATUS_EMPTY
            if coverage.complete and coverage.total_count == 0
            else STATUS_OK
            if coverage.complete
            else "partial"
        )
        return [
            Citation(
                citation_id=COVERAGE_CITATION_ID,
                source=f"page_snapshot:{request.snapshot.page_kind}:coverage",
                status=coverage_status,
            ),
            *[
            Citation(
                citation_id=item.evidence_id,
                source=item.source,
                status=item.status,
                observed_at=item.observed_at,
                resource_id=item.resource_id,
            )
            for item in request.snapshot.evidence
            ],
        ]

    @staticmethod
    def _deduplicate_citations(citations: list[Citation]) -> list[Citation]:
        retained: dict[str, Citation] = {}
        for citation in citations:
            retained.setdefault(citation.citation_id, citation)
        return list(retained.values())

    @staticmethod
    def _uncertainty(
        request: InvestigationRequest,
        tool_statuses: list[str],
        *,
        budget_exhausted: bool,
    ) -> list[str]:
        uncertainty: list[str] = []
        if budget_exhausted:
            uncertainty.append("orchestration wall-clock budget exhausted")
        if not request.snapshot.coverage.complete:
            uncertainty.append("visible subset is incomplete")
        for item in request.snapshot.freshness:
            if item.status != "fresh":
                uncertainty.append(f"{item.source} freshness is {item.status}")
        for status in tool_statuses:
            if status in {STATUS_UNAVAILABLE, STATUS_DENIED}:
                uncertainty.append(f"inventory tool status is {status}")
        return list(dict.fromkeys(uncertainty))

    @staticmethod
    def _result_status(
        tool_statuses: list[str],
        uncertainty: list[str],
        *,
        budget_exhausted: bool,
    ) -> str:
        if budget_exhausted:
            return "partial"
        if not tool_statuses or all(status == STATUS_UNAVAILABLE for status in tool_statuses):
            return STATUS_UNAVAILABLE
        if all(status == STATUS_DENIED for status in tool_statuses):
            return STATUS_DENIED
        if all(status == STATUS_EMPTY for status in tool_statuses):
            return STATUS_EMPTY
        if uncertainty or any(status != STATUS_OK for status in tool_statuses):
            return "partial"
        return STATUS_OK


def execute_from_question(
    question: str,
    *,
    scope: Scope,
    context: Any,
    principal: Principal,
    session_id: str = "",
    hint_tool: str = "",
    hint_arguments: Mapping[str, Any] | None = None,
    max_wall_seconds: float | None = None,
    additional_uncertainty: Sequence[str] = (),
    delegated_user: DelegatedFabricUserIdentity | None = None,
    thread_id: str | None = None,
    expected_thread_revision: int | None = None,
    request_key: str | None = None,
    thread_store: InvestigationThreadStore | None = None,
) -> OrchestrationResult:
    """Canonical orchestration adapter for question-only legacy routes.

    Intent and optional hints select a real manifest page identity before
    deterministic policy validates the candidate. Legacy session IDs map to
    opaque, principal-scoped canonical threads and never become authority.
    A delegated user, when supplied, must come from a validated request.
    """

    exact_fields = (request_key, thread_id, expected_thread_revision, thread_store)
    if any(value is not None for value in exact_fields) and any(
        value is None for value in exact_fields
    ):
        raise ValueError("Exact recovery requires a key, thread, revision, and store")

    principal_subject = principal.subject
    thread_binding = _delegated_thread_binding(delegated_user, principal_subject)
    identity_kwargs = (
        {"delegated_user": delegated_user} if delegated_user is not None else {}
    )

    def _safe_executor(
        name: str,
        arguments: Mapping[str, Any],
        *,
        context: Any,
        scope: Scope,
    ) -> ToolResult:
        try:
            return call_tool(
                name, arguments, context=context, scope=scope, principal=principal
            )
        except (AttributeError, LookupError, RuntimeError, TypeError, ValueError):
            return ToolResult(
                status=STATUS_UNAVAILABLE,
                warning="Tool unavailable in canonical question mode",
            )

    page_kind, hinted_specialist = _question_route(
        question,
        hint_tool=hint_tool,
    )
    request = InvestigationRequest(
        question=question,
        requested_scope=scope.to_dict(),
        thread_id=(
            thread_id
            if thread_id is not None
            else _legacy_session_thread_for_execution(
                session_id,
                principal_subject,
                scope,
                **thread_binding,
            )
        ),
        snapshot=EvidenceSnapshotV2(
            page_kind=page_kind,
            page_id="copilot",
            coverage=SnapshotCoverage(
                visible_count=0,
                total_count=0,
                complete=False,
            ),
        ),
    )
    planner: Planner | None = None
    validated_hint_arguments: dict[str, Any] | None = None
    invalid_hint_reason = ""
    unavailable_plan_reason = ""
    if hint_tool and hinted_specialist is not None:
        specialist_id = hinted_specialist.id
        try:
            if hint_tool in AZURE_MCP_TOOLS:
                validated_hint_arguments = validate_azure_arguments(
                    hint_tool, dict(hint_arguments or {}), scope
                )
            else:
                validated_hint_arguments, _ = validate_tool_arguments(
                    hint_tool,
                    dict(hint_arguments or {}),
                )
        except (TypeError, ValueError):
            invalid_hint_reason = (
                "missing_required_arguments"
                if not hint_arguments
                else "invalid_hint_arguments"
            )

        def _hint_planner(_request: InvestigationRequest) -> CandidatePlan:
            return CandidatePlan(
                steps=[
                    SpecialistStep(
                        specialist_id=specialist_id,
                        tool_calls=[
                            ToolCallCandidate(
                                tool=hint_tool,
                                arguments=validated_hint_arguments or {},
                                citation_ids=[COVERAGE_CITATION_ID],
                            )
                        ],
                    )
                ],
                estimated_tokens=0,
                max_wall_seconds=20 if hint_tool in AZURE_MCP_TOOLS else 5,
                mutation_intent=False,
            )

        planner = _hint_planner
    elif not hint_tool and narration_only_required():
        from operations.investigation import _plan

        calls: list[ToolCallCandidate] = []
        omitted = False
        azure_call = (
            _azure_question_call(question, scope)
            if os.environ.get("AIOPS_AZURE_MCP_URL", "").strip()
            else None
        )
        selected_specialist = (
            _azure_question_specialist(azure_call[0], hinted_specialist)
            if azure_call is not None
            else hinted_specialist
        )
        if azure_call is not None and selected_specialist is not None:
            page_kind = _preferred_page_kind(selected_specialist)
            request = request.model_copy(
                update={
                    "snapshot": request.snapshot.model_copy(
                        update={"page_kind": page_kind}
                    )
                }
            )
        if azure_call is not None and selected_specialist is not None:
            planned_calls = [azure_call]
        elif hinted_specialist is not None:
            planned_calls = _plan(question)
        else:
            planned_calls = []
        for tool, arguments in planned_calls:
            if tool in AZURE_MCP_TOOLS:
                if (
                    selected_specialist is None
                    or AZURE_MCP_TOOLS[tool] not in selected_specialist.azure_mcp_tools
                ):
                    omitted = True
                    continue
                try:
                    validated = validate_azure_arguments(tool, arguments, scope)
                except (TypeError, ValueError):
                    omitted = True
                    continue
            else:
                if (
                    hinted_specialist is None
                    or tool not in hinted_specialist.operations_mcp_tools
                ):
                    omitted = True
                    continue
                try:
                    validated, _ = validate_tool_arguments(tool, arguments)
                except (TypeError, ValueError):
                    omitted = True
                    continue
            calls.append(
                ToolCallCandidate(
                    tool=tool,
                    arguments=validated,
                    citation_ids=[COVERAGE_CITATION_ID],
                )
            )
        if calls:
            assert selected_specialist is not None or hinted_specialist is not None
            specialist_id = (
                selected_specialist or hinted_specialist
            ).id

            def _question_planner(_request: InvestigationRequest) -> CandidatePlan:
                return CandidatePlan(
                    steps=[SpecialistStep(specialist_id=specialist_id, tool_calls=calls)],
                    estimated_tokens=0,
                    max_wall_seconds=(
                        20
                        if any(call.tool in AZURE_MCP_TOOLS for call in calls)
                        else 5
                    ),
                    mutation_intent=False,
                )

            planner = _question_planner
        else:
            unavailable_plan_reason = "no_granted_planned_tool"
        if omitted:
            additional_uncertainty = (
                *additional_uncertainty,
                (
                    "Some planned tools were omitted because they were not granted "
                    "to the selected specialist or lacked valid arguments."
                ),
            )

    service = OrchestrationService(
        planner=planner,
        executor=_safe_executor,
        thread_store=thread_store,
        additional_uncertainty=additional_uncertainty,
    )
    exact_kwargs = (
        {
            "expected_thread_revision": expected_thread_revision,
            "request_key": request_key,
        }
        if expected_thread_revision is not None
        else {}
    )

    def _supports_empty_arguments(specialist: SpecialistDefinition) -> bool:
        for tool in specialist.operations_mcp_tools:
            try:
                validate_tool_arguments(tool, {})
            except ValueError:
                continue
            return True
        return False

    def _execute(active_request: InvestigationRequest) -> OrchestrationResult:
        if invalid_hint_reason:
            return service.unsupported(
                active_request,
                principal_subject=principal_subject,
                effective_scope=scope,
                reason=invalid_hint_reason,
                **identity_kwargs,
                **exact_kwargs,
            )
        if unavailable_plan_reason:
            return service.unsupported(
                active_request,
                principal_subject=principal_subject,
                effective_scope=scope,
                reason=unavailable_plan_reason,
                **identity_kwargs,
                **exact_kwargs,
            )
        if hinted_specialist is None and planner is None:
            reason = "unsupported_tool_hint" if hint_tool else "unsupported_intent"
            return service.unsupported(
                active_request,
                principal_subject=principal_subject,
                effective_scope=scope,
                reason=reason,
                **identity_kwargs,
                **exact_kwargs,
            )
        if (
            not hint_tool
            and hinted_specialist is not None
            and planner is None
            and not _supports_empty_arguments(hinted_specialist)
        ):
            return service.unsupported(
                active_request,
                principal_subject=principal_subject,
                effective_scope=scope,
                reason="missing_required_arguments",
                **identity_kwargs,
                **exact_kwargs,
            )
        return service.execute(
            active_request,
            context=context,
            principal_subject=principal_subject,
            effective_scope=scope,
            principal=principal,
            max_wall_seconds=max_wall_seconds,
            **identity_kwargs,
            **exact_kwargs,
        )

    try:
        result = _execute(request)
    except ThreadStoreUnavailable:
        raise
    except ThreadNotFound:
        if expected_thread_revision is not None:
            raise
        _forget_legacy_session_thread(
            session_id,
            principal_subject,
            expected_thread_id=request.thread_id,
            **thread_binding,
        )
        result = _execute(
            request.model_copy(
                update={
                    "thread_id": _legacy_session_thread_for_execution(
                        session_id,
                        principal_subject,
                        scope,
                        **thread_binding,
                    )
                }
            )
        )
        result = result.model_copy(
            update={
                "uncertainty": [
                    *result.uncertainty,
                    "Legacy session continuity was reset after reauthorization.",
                ]
            }
        )
    if expected_thread_revision is None:
        _remember_legacy_session_thread(
            session_id,
            principal_subject,
            result.thread_id,
            **thread_binding,
        )
    return result


def legacy_session_history(
    session_id: str,
    *,
    principal_subject: str,
    scope: Scope,
    delegated_user: DelegatedFabricUserIdentity | None = None,
) -> list[dict[str, Any]]:
    """Read canonical turns associated with a principal-owned legacy session.

    A delegated user, when supplied, must come from a validated request.
    """

    thread_binding = _delegated_thread_binding(delegated_user, principal_subject)
    thread_id = _legacy_session_thread(
        session_id, principal_subject, **thread_binding
    )
    if thread_id is None:
        return []
    try:
        return investigation_thread_store().history(
            thread_id,
            principal_subject,
            scope,
            **thread_binding,
        )
    except ThreadStoreUnavailable:
        raise
    except ThreadNotFound:
        _forget_legacy_session_thread(
            session_id,
            principal_subject,
            expected_thread_id=thread_id,
            **thread_binding,
        )
        return []


__all__ = [
    "ExecutiveSynthesis",
    "OrchestrationService",
    "OrchestrationTurn",
    "PlannerTimeoutError",
    "PlannerUnavailableError",
    "SynthesisDecision",
    "execute_from_question",
    "executive_synthesis_decision",
    "legacy_session_history",
]
