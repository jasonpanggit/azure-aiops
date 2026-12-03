"""Gold-grounding pre-stage for specialist narration calls."""

from __future__ import annotations

import asyncio
import contextvars
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from api.scope import Scope
from fabric.data_agent_mcp_client import UserDelegation
from fabric.deployment_bindings import validate_setup_fabric_targets
from fabric.gold_grounding_client import (
    MCP_TOOLS_CALL_TIMEOUT_SECONDS,
    GoldGroundingToolError,
    GoldGroundingUnavailable,
    query_gold_grounding,
)
from fabric_pipelines.gold_grounding_contract import (
    GoldGroundedFinding,
    parse_gold_grounded_findings,
)
from operations.foundry_agent import (
    _MAX_CONTEXT_CHARS,
    AgentAnswer,
    FoundryAgentError,
    MicrosoftAgentFrameworkFoundryAgent,
    parse_specialist_findings,
)
from operations.gold_grounding_metrics import GoldGroundingMetrics
from operations.orchestration_contract import MAX_RETAINED_CITATIONS
from operations.page_context import (
    MAX_SELECTED_RESOURCES,
    MAX_SNAPSHOT_BYTES,
    _canonical_resource_attributes,
    _canonical_resource_id,
)

_DEFAULT_GOLD_TOOL_NAME = "DataAgent_AI_Ops_Data_Agent"
_GOLD_CONTEXT_BUDGET_CHARS = 6_000
_GOLD_TEXT_CHUNK_CHARS = 4096
_GOLD_CONTEXT_KEYS = frozenset({
    "gold_grounding",
    "gold_grounding_degraded",
    "gold_grounding_inventory_conflicts",
    "gold_grounding_inventory_conflict_notice",
})
_GOLD_GROUNDING_MAX_INFLIGHT = 8
_GOLD_GROUNDING_EXECUTOR = ThreadPoolExecutor(
    max_workers=_GOLD_GROUNDING_MAX_INFLIGHT,
    thread_name_prefix="gold-grounding",
)
_GOLD_GROUNDING_SLOTS = threading.BoundedSemaphore(_GOLD_GROUNDING_MAX_INFLIGHT)
_SAFE_GOLD_FAILURES = frozenset({
    "Gold grounding capacity exhausted",
    "Gold grounding deadline exceeded",
    "Gold grounding effective scope unavailable",
    "Gold grounding evidence limit exceeded",
    "Gold grounding inventory validation unavailable",
    "Gold grounding narration budget exhausted",
    "Gold grounding source isolation unavailable for restricted scope",
    "Gold grounding target conflicts with setup",
    "Gold grounding task requires interactive input",
    "Gold grounding tool or question schema is not approved",
    "Gold grounding user delegation unavailable",
    "Fabric Data Agent authentication failed (HTTP 401)",
    "Fabric Data Agent access denied (HTTP 403)",
    "Fabric Data Agent capacity is inactive",
    "Fabric Data Agent HTTP request failed",
    "Gold-grounding Data Agent network request failed",
    "Gold-grounding Data Agent unavailable",
    "Gold-grounding MCP protocol error",
    "Malformed Gold-grounding MCP response",
    "Gold evidence outside authorized scope",
    "empty Gold evidence",
    "unparseable Gold evidence",
})


@dataclass(frozen=True)
class GoldGroundingScope:
    """Target bindings and authorized evidence IDs, without credential state."""

    fabric_workspace_id: str
    gold_grounding_agent_id: str
    gold_grounding_tool_name: str
    evidence_refs: set[str]
    resource_ids: set[str]


def gold_grounding_configured(scope: Any) -> bool:
    """Report target bindings, not the availability or authorization of a query."""
    workspace_id, data_agent_id, tool_name = _resolve_gold_grounding_config(scope)
    return bool(
        workspace_id
        and data_agent_id
        and _gold_target_matches_setup(workspace_id, data_agent_id, tool_name)
    )


async def answer_with_gold_grounding(
    *,
    question: str,
    ontology_context: dict[str, Any],
    scope: Any,
    agent: Any,
    delegation: UserDelegation | None = None,
    provider_context: Any | None = None,
    effective_scope: Scope | None = None,
    gold_timeout_seconds: float | None = None,
    metrics: GoldGroundingMetrics | None = None,
) -> AgentAnswer:
    """Merge Gold evidence only for an explicitly unrestricted effective scope.

    The caller must derive the effective scope and resource IDs from server-side
    authorization. Narrowed scopes cannot use this source until equivalent
    source-level isolation is enforced before the Data Agent query.
    ``delegation`` must be bound to the current authenticated user. A missing
    delegation never falls back to an environment or service credential.
    Inventory must be available and the entire finding batch must pass its
    checks before any Gold evidence reaches narration. Inventory agreement
    alone does not establish generation or freshness admission.
    ``gold_timeout_seconds`` bounds retrieval and validation, defaulting to
    60 seconds; narration is outside that budget. Saturated Gold capacity
    degrades to ontology-only context.
    """

    if gold_timeout_seconds is None:
        timeout_seconds = MCP_TOOLS_CALL_TIMEOUT_SECONDS
    else:
        if isinstance(gold_timeout_seconds, bool) or not isinstance(
            gold_timeout_seconds, (int, float)
        ):
            raise ValueError("Gold grounding timeout must be a finite nonnegative number")
        try:
            timeout_seconds = float(gold_timeout_seconds)
        except OverflowError:
            raise ValueError(
                "Gold grounding timeout must be a finite nonnegative number"
            ) from None
        if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
            raise ValueError("Gold grounding timeout must be a finite nonnegative number")

    metrics = metrics or GoldGroundingMetrics()
    started = time.monotonic()
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    ontology_context = {
        key: value for key, value in ontology_context.items() if key not in _GOLD_CONTEXT_KEYS
    }
    gold_evidence: dict[str, Any] | None = None
    inventory_conflicts: list[dict[str, Any]] = []
    degraded_reason = ""

    workspace_id, data_agent_id, tool_name = _resolve_gold_grounding_config(scope)
    authorized_resource_ids = _authorized_gold_resource_ids(scope, effective_scope)
    if not (workspace_id and data_agent_id):
        degraded_reason = "gold grounding not configured"
    elif not _gold_target_matches_setup(workspace_id, data_agent_id, tool_name):
        degraded_reason = "Gold grounding target conflicts with setup"
    elif not authorized_resource_ids:
        degraded_reason = "Gold grounding scope unavailable"
    elif type(effective_scope) is not Scope:
        degraded_reason = "Gold grounding effective scope unavailable"
    elif not Scope.is_unrestricted(effective_scope):
        degraded_reason = "Gold grounding source isolation unavailable for restricted scope"
    elif delegation is None:
        degraded_reason = "Gold grounding user delegation unavailable"
    elif provider_context is None:
        degraded_reason = "Gold grounding inventory validation unavailable"
    elif timeout_seconds == 0 or asyncio.get_running_loop().time() >= deadline:
        degraded_reason = "Gold grounding deadline exceeded"
    else:
        cancel_event = threading.Event()
        timeout = asyncio.timeout_at(deadline)
        try:
            async with timeout:
                retrieval = await _run_gold_retrieval(
                    workspace_id=workspace_id,
                    data_agent_id=data_agent_id,
                    tool_name=tool_name,
                    question=question,
                    authorized_resource_ids=authorized_resource_ids,
                    delegation=delegation,
                    effective_scope=effective_scope,
                    deadline=deadline,
                    cancel_event=cancel_event,
                    metrics=metrics,
                    ontology_context=ontology_context,
                    provider_context=provider_context,
                    scope=scope,
                )
                if asyncio.get_running_loop().time() >= deadline:
                    cancel_event.set()
                    raise GoldGroundingUnavailable("Gold grounding deadline exceeded")
                degraded_reason, gold_evidence, inventory_conflicts = retrieval
        except asyncio.CancelledError:
            cancel_event.set()
            raise
        except TimeoutError:
            cancel_event.set()
            degraded_reason = (
                "Gold grounding deadline exceeded"
                if timeout.expired()
                else "Gold grounding unavailable"
            )
        except GoldGroundingToolError:
            degraded_reason = "Gold-grounding MCP tool error"
        except GoldGroundingUnavailable as exc:
            degraded_reason = _safe_gold_failure(exc)
        except Exception:  # noqa: BLE001
            degraded_reason = "Gold grounding unavailable"

    if inventory_conflicts:
        gold_evidence = None
        degraded_reason = "Gold grounding inventory conflicts detected"

    if gold_evidence is not None and (
        type(effective_scope) is not Scope or not Scope.is_unrestricted(effective_scope)
    ):
        gold_evidence = None
        inventory_conflicts = []
        degraded_reason = "Gold grounding source isolation unavailable for restricted scope"

    merged_context: dict[str, Any] = {
        **ontology_context,
        "gold_grounding": gold_evidence,
        "gold_grounding_degraded": degraded_reason or None,
    }
    if inventory_conflicts:
        notice = (
            "Gold evidence was withheld because inventory verification found a "
            "conflict or unresolved citation. Inventory is authoritative."
        )
        merged_context = {
            "gold_grounding_inventory_conflict_notice": notice,
            **merged_context,
        }

    evidence_refs = set(getattr(scope, "evidence_refs", set()) or set())
    evidence_refs.discard("gold_grounding")
    if gold_evidence and (gold_evidence.get("findings") or []):
        evidence_refs.add("gold_grounding")
    resource_ids = set(getattr(scope, "resource_ids", set()) or set()) or None

    answer = await _answer_findings_async(
        agent=agent,
        question=question,
        merged_context=merged_context,
        evidence_refs=evidence_refs,
        resource_ids=resource_ids,
        max_output_tokens=800,
    )

    metrics.record_query(
        degraded=bool(degraded_reason),
        degraded_reason=degraded_reason,
        citation_count=_citation_count(gold_evidence),
        duration_ms=(time.monotonic() - started) * 1000.0,
    )
    return answer


async def _run_gold_retrieval(
    *,
    workspace_id: str,
    data_agent_id: str,
    tool_name: str,
    question: str,
    authorized_resource_ids: frozenset[str],
    delegation: UserDelegation,
    effective_scope: Scope,
    deadline: float,
    cancel_event: threading.Event,
    metrics: GoldGroundingMetrics,
    ontology_context: dict[str, Any],
    provider_context: Any | None,
    scope: Any,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    slots = _GOLD_GROUNDING_SLOTS
    if not slots.acquire(blocking=False):
        raise GoldGroundingUnavailable("Gold grounding capacity exhausted")
    transferred = False
    try:
        context = contextvars.copy_context()
        resolver = _GOLD_GROUNDING_EXECUTOR.submit(
            context.run, _preflight_inventory_port, provider_context
        )
        resolving = asyncio.wrap_future(resolver)
        resolving.add_done_callback(_observe_gold_worker_result)
        try:
            inventory_port = await asyncio.shield(resolving)
        except asyncio.CancelledError:
            cancel_event.set()
            transferred = True
            resolver.add_done_callback(lambda _finished: slots.release())
            raise
        _raise_if_gold_cancelled(cancel_event)
        _raise_if_gold_scope_restricted(effective_scope)
        structured_question = _structured_gold_question(question, authorized_resource_ids)
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise GoldGroundingUnavailable("Gold grounding deadline exceeded")
        result = await query_gold_grounding(
            workspace_id=workspace_id,
            data_agent_id=data_agent_id,
            tool_name=tool_name,
            question=structured_question,
            delegation=delegation,
            effective_scope=effective_scope,
            timeout_seconds=remaining,
        )
        _raise_if_gold_cancelled(cancel_event)
        if asyncio.get_running_loop().time() >= deadline:
            raise GoldGroundingUnavailable("Gold grounding deadline exceeded")
        _raise_if_gold_scope_restricted(effective_scope)
        context = contextvars.copy_context()
        worker = _GOLD_GROUNDING_EXECUTOR.submit(
            context.run,
            _retrieve_gold_findings,
            result,
            authorized_resource_ids,
            cancel_event,
            metrics,
            ontology_context,
            inventory_port,
            effective_scope,
            scope,
        )
        worker.add_done_callback(lambda _finished: slots.release())
        transferred = True
    finally:
        if not transferred:
            slots.release()
    future = asyncio.wrap_future(worker)
    future.add_done_callback(_observe_gold_worker_result)
    try:
        # A timeout must not free a slot while synchronous validation still runs.
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        cancel_event.set()
        raise


def _observe_gold_worker_result(
    future: asyncio.Future[Any],
) -> None:
    if not future.cancelled():
        future.exception()


def _retrieve_gold_findings(
    result: dict[str, object],
    authorized_resource_ids: frozenset[str],
    cancel_event: threading.Event,
    metrics: GoldGroundingMetrics,
    ontology_context: dict[str, Any],
    inventory_port: Any,
    effective_scope: Scope,
    scope: Any,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    _raise_if_gold_cancelled(cancel_event)
    _raise_if_gold_scope_restricted(effective_scope)
    findings = _parse_gold_findings(result)
    _raise_if_gold_cancelled(cancel_event)
    _raise_if_gold_scope_restricted(effective_scope)
    degraded_reason, gold_evidence = _validate_and_format_gold_findings(
        findings, authorized_resource_ids, metrics
    )
    _raise_if_gold_cancelled(cancel_event)
    _raise_if_gold_scope_restricted(effective_scope)
    try:
        inventory_conflicts = _collect_inventory_conflicts(
            gold_evidence=gold_evidence,
            inventory_port=inventory_port,
            effective_scope=effective_scope,
            scope=scope,
            metrics=metrics,
            cancel_event=cancel_event,
        )
    except Exception:  # noqa: BLE001
        inventory_conflicts = None
    _raise_if_gold_cancelled(cancel_event)
    _raise_if_gold_scope_restricted(effective_scope)
    if inventory_conflicts is None:
        raise GoldGroundingUnavailable("Gold grounding inventory validation unavailable")
    if not inventory_conflicts:
        gold_evidence = _truncate_gold_evidence(
            ontology_context=ontology_context,
            gold_evidence=gold_evidence,
            degraded_reason=degraded_reason,
        )
        if isinstance(gold_evidence, dict) and not gold_evidence.get("findings"):
            gold_evidence = None
            degraded_reason = "Gold grounding narration budget exhausted"
    _raise_if_gold_cancelled(cancel_event)
    _raise_if_gold_scope_restricted(effective_scope)
    return degraded_reason, gold_evidence, inventory_conflicts


def _raise_if_gold_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise GoldGroundingUnavailable("Gold-grounding request cancelled")


def _raise_if_gold_scope_restricted(scope: Scope) -> None:
    if type(scope) is not Scope or not Scope.is_unrestricted(scope):
        raise GoldGroundingUnavailable(
            "Gold grounding source isolation unavailable for restricted scope"
        )


def _resolve_gold_grounding_config(scope: Any) -> tuple[str, str, str]:
    workspace_id = _scope_or_env(scope, "fabric_workspace_id", "FABRIC_WORKSPACE_ID")
    data_agent_id = _scope_or_env(
        scope,
        "gold_grounding_agent_id",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
    )
    tool_name = _scope_or_env(
        scope,
        "gold_grounding_tool_name",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ) or _DEFAULT_GOLD_TOOL_NAME
    return workspace_id, data_agent_id, tool_name


def _safe_gold_failure(exc: GoldGroundingUnavailable) -> str:
    message = exc.args[0] if len(exc.args) == 1 and type(exc.args[0]) is str else ""
    return message if message in _SAFE_GOLD_FAILURES else "Gold grounding unavailable"


def _scope_or_env(scope: Any, scope_attr: str, env_name: str) -> str:
    scoped = str(getattr(scope, scope_attr, "") or "").strip()
    if scoped:
        return scoped
    return os.environ.get(env_name, "").strip()


def _gold_target_matches_setup(workspace_id: str, data_agent_id: str, tool_name: str) -> bool:
    try:
        validate_setup_fabric_targets(
            workspace_id,
            gold_grounding_agent_id=data_agent_id,
            gold_grounding_tool_name=tool_name,
        )
    except (TypeError, ValueError):
        return False
    return True


def _structured_gold_question(question: str, resource_ids: frozenset[str]) -> str:
    """Request structured evidence; source authorization remains a caller responsibility."""
    return (
        "Answer the operational question using the configured ontology tables. "
        "Return one compact JSON object per finding on its own line, without markdown. "
        "Each object must contain finding_id, resource_ids, citations, scope_ok, "
        "degraded, degraded_reason, and summary. resource_ids must be an array "
        "of full Azure Resource Manager IDs from the target list. Each citation "
        "must contain gold_table, row_key, as_of, and confidence: use the cited "
        "table name, its actual row resource_id, an ISO 8601 timestamp from that "
        "row, and a number between 0 and 1. Keep summary at most 240 characters. "
        "Set scope_ok true and degraded false only when the evidence supports the "
        "finding. When degraded is false, degraded_reason must be the empty string "
        "\"\" and never null. If required evidence is unavailable, say so instead "
        "of inventing a finding."
        f"\nTarget resource IDs (JSON): {json.dumps(sorted(resource_ids))}"
        f"\nQuestion (JSON): {json.dumps(question)}"
    )


def _authorized_gold_resource_ids(scope: Any, effective_scope: Any | None) -> frozenset[str]:
    resource_ids = getattr(scope, "resource_ids", None)
    if (
        not isinstance(resource_ids, (list, tuple, set, frozenset))
        or not resource_ids
        or len(resource_ids) > MAX_SELECTED_RESOURCES
        or any(
            not isinstance(resource_id, str) or resource_id != resource_id.strip()
            for resource_id in resource_ids
        )
    ):
        return frozenset()
    try:
        canonical_ids = frozenset(_canonical_resource_id(resource_id) for resource_id in resource_ids)
    except ValueError:
        return frozenset()
    if effective_scope is not None:
        if type(effective_scope) is not Scope or not effective_scope.is_satisfiable():
            return frozenset()
        if any(
            not effective_scope.matches(_canonical_resource_attributes(resource_id))
            for resource_id in canonical_ids
        ):
            return frozenset()
    return canonical_ids


def _validate_gold_scope(
    findings: list[GoldGroundedFinding],
    authorized_resource_ids: frozenset[str],
    metrics: GoldGroundingMetrics,
) -> None:
    for finding in findings:
        try:
            resource_ids = {
                _canonical_resource_id(resource_id) for resource_id in finding.resource_ids
            }
        except ValueError:
            resource_ids = set()
        if not finding.scope_ok or not resource_ids or not resource_ids <= authorized_resource_ids:
            metrics.record_scope_violation()
            raise GoldGroundingUnavailable("Gold evidence outside authorized scope")


def _validate_and_format_gold_findings(
    findings: list[GoldGroundedFinding],
    authorized_resource_ids: frozenset[str],
    metrics: GoldGroundingMetrics,
) -> tuple[str, dict[str, Any] | None]:
    _validate_gold_scope(findings, authorized_resource_ids, metrics)
    degraded_reason = _degraded_reason_from_findings(findings)
    if degraded_reason:
        return degraded_reason, None
    return "", {"findings": [finding.model_dump(mode="json") for finding in findings]}


def _parse_gold_findings(result: dict[str, Any]) -> list[GoldGroundedFinding]:
    content = result.get("content") if isinstance(result, dict) else None
    lines: list[str] = []
    remaining_bytes = MAX_SNAPSHOT_BYTES
    examined_chars = 0
    if isinstance(content, list):
        if len(content) > MAX_SNAPSHOT_BYTES:
            raise GoldGroundingUnavailable("Gold grounding evidence limit exceeded")
        for index, row in enumerate(content):
            if index >= MAX_SNAPSHOT_BYTES:
                raise GoldGroundingUnavailable("Gold grounding evidence limit exceeded")
            if isinstance(row, dict):
                text = row.get("text")
            else:
                text = row
            if not isinstance(text, str):
                continue
            if len(text) > MAX_SNAPSHOT_BYTES - examined_chars:
                raise GoldGroundingUnavailable("Gold grounding evidence limit exceeded")
            examined_chars += len(text)
            if not text or text.isspace():
                continue
            separator_bytes = int(bool(lines))
            if len(text) + separator_bytes > remaining_bytes:
                raise GoldGroundingUnavailable("Gold grounding evidence limit exceeded")
            remaining_bytes -= separator_bytes
            try:
                for start in range(0, len(text), _GOLD_TEXT_CHUNK_CHARS):
                    remaining_bytes -= len(
                        text[start : start + _GOLD_TEXT_CHUNK_CHARS].encode("utf-8")
                    )
                    if remaining_bytes < 0:
                        raise GoldGroundingUnavailable(
                            "Gold grounding evidence limit exceeded"
                        )
            except UnicodeEncodeError:
                raise GoldGroundingUnavailable("unparseable Gold evidence") from None
            lines.append(text)
    if not lines:
        raise GoldGroundingUnavailable("empty Gold evidence")
    response_text = "\n".join(lines)
    findings = parse_gold_grounded_findings(response_text, tool_call_id="gold-grounding")
    if not findings or any(
        finding.degraded and finding.degraded_reason == "unparseable Gold evidence"
        for finding in findings
    ):
        raise GoldGroundingUnavailable("unparseable Gold evidence")
    if sum(len(finding.citations) for finding in findings) > MAX_RETAINED_CITATIONS:
        raise GoldGroundingUnavailable("Gold grounding evidence limit exceeded")
    return findings


def _degraded_reason_from_findings(findings: list[GoldGroundedFinding]) -> str:
    for finding in findings:
        if finding.degraded:
            return "Gold evidence reported degraded"
    return ""


def _citation_count(gold_evidence: dict[str, Any] | None) -> int:
    if not isinstance(gold_evidence, dict):
        return 0
    total = 0
    for finding in gold_evidence.get("findings") or []:
        if isinstance(finding, dict):
            citations = finding.get("citations") or []
            if isinstance(citations, list):
                total += len(citations)
    return total


def _truncate_gold_evidence(
    *,
    ontology_context: dict[str, Any],
    gold_evidence: dict[str, Any] | None,
    degraded_reason: str,
) -> dict[str, Any] | None:
    if not isinstance(gold_evidence, dict):
        return gold_evidence
    findings = gold_evidence.get("findings")
    if not isinstance(findings, list) or not findings:
        return gold_evidence
    merged = {
        **ontology_context,
        "gold_grounding": gold_evidence,
        "gold_grounding_degraded": degraded_reason or None,
    }
    if (
        len(json.dumps(merged, default=str, ensure_ascii=False)) <= _MAX_CONTEXT_CHARS
        and len(json.dumps(gold_evidence, default=str, ensure_ascii=False))
        <= _GOLD_CONTEXT_BUDGET_CHARS
    ):
        return gold_evidence

    trimmed_findings = [_ranked_finding(dict(finding)) for finding in findings if isinstance(finding, dict)]
    while True:
        candidate = {"findings": trimmed_findings}
        merged = {
            **ontology_context,
            "gold_grounding": candidate,
            "gold_grounding_degraded": degraded_reason or None,
        }
        merged_size = len(json.dumps(merged, default=str, ensure_ascii=False))
        gold_size = len(json.dumps(candidate, default=str, ensure_ascii=False))
        if merged_size <= _MAX_CONTEXT_CHARS and gold_size <= _GOLD_CONTEXT_BUDGET_CHARS:
            return candidate
        if not _drop_lowest_ranked_citation(trimmed_findings):
            return candidate


def _ranked_finding(finding: dict[str, Any]) -> dict[str, Any]:
    citations = finding.get("citations") or []
    if not isinstance(citations, list):
        finding["citations"] = []
        return finding
    finding["citations"] = sorted(citations, key=_citation_rank_key, reverse=True)
    return finding


def _citation_rank_key(citation: Any) -> tuple[float, float]:
    if not isinstance(citation, dict):
        return (0.0, 0.0)
    confidence = float(citation.get("confidence") or 0.0)
    as_of_raw = str(citation.get("as_of") or "").strip()
    as_of_epoch = 0.0
    if as_of_raw:
        try:
            normalized = as_of_raw.replace("Z", "+00:00")
            as_of_epoch = datetime.fromisoformat(normalized).astimezone(UTC).timestamp()
        except ValueError:
            as_of_epoch = 0.0
    return confidence, as_of_epoch


def _drop_lowest_ranked_citation(findings: list[dict[str, Any]]) -> bool:
    tails: list[tuple[tuple[float, float], int]] = []
    for index, finding in enumerate(findings):
        citations = finding.get("citations") or []
        if citations:
            tails.append((_citation_rank_key(citations[-1]), index))
    if not tails:
        return False
    _worst_rank, worst_index = min(tails, key=lambda item: item[0])
    worst_finding = findings[worst_index]
    citations = worst_finding.get("citations") or []
    citations.pop()
    if not citations:
        findings.pop(worst_index)
    return True


def _collect_inventory_conflicts(
    *,
    gold_evidence: dict[str, Any] | None,
    inventory_port: Any,
    effective_scope: Any | None,
    scope: Any,
    metrics: GoldGroundingMetrics,
    cancel_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    _raise_if_gold_cancelled(cancel_event)
    findings = (gold_evidence or {}).get("findings") if isinstance(gold_evidence, dict) else None
    if not isinstance(findings, list) or not findings:
        return []
    _raise_if_gold_cancelled(cancel_event)
    if inventory_port is None or not callable(getattr(inventory_port, "get_resource", None)):
        raise GoldGroundingUnavailable("Gold grounding inventory validation unavailable")

    inventory_scope = _resolve_inventory_scope(effective_scope=effective_scope, scope=scope)
    if inventory_scope is None:
        conflicts: list[dict[str, Any]] = []
        for finding in findings:
            _raise_if_gold_cancelled(cancel_event)
            if not isinstance(finding, dict):
                continue
            for citation in _citations(finding):
                _raise_if_gold_cancelled(cancel_event)
                conflict = {
                    "reason": "inventory_scope_missing",
                    "citation": citation,
                    "inventory": None,
                }
                conflicts.append(conflict)
                _record_inventory_conflict(metrics)
        return conflicts

    conflicts: list[dict[str, Any]] = []
    inventory_by_key: dict[str, dict[str, Any] | None] = {}
    for finding in findings:
        _raise_if_gold_cancelled(cancel_event)
        if not isinstance(finding, dict):
            continue
        resource_ids = [
            str(resource_id).strip()
            for resource_id in (finding.get("resource_ids") or [])
            if str(resource_id).strip()
        ]
        citations = _citations(finding)
        if not citations or not resource_ids:
            continue
        resource_ids_by_key = {
            _canonical_resource_id(resource_id): resource_id for resource_id in resource_ids
        }
        citations_by_resource: dict[str, list[dict[str, Any]]] = {
            key: [] for key in resource_ids_by_key
        }
        for citation in citations:
            _raise_if_gold_cancelled(cancel_event)
            resource_id = _citation_resource_id(citation, resource_ids_by_key)
            if resource_id is None:
                conflicts.append(
                    {
                        "reason": "citation_resource_unresolved",
                        "citation": citation,
                        "inventory": None,
                    }
                )
                _record_inventory_conflict(metrics)
                continue
            citations_by_resource[_canonical_resource_id(resource_id)].append(citation)
        for key, resource_id in resource_ids_by_key.items():
            _raise_if_gold_cancelled(cancel_event)
            if cancel_event is not None:
                _raise_if_gold_scope_restricted(effective_scope)
            if key not in inventory_by_key:
                inventory_by_key[key] = inventory_port.get_resource(inventory_scope, resource_id)
                _raise_if_gold_cancelled(cancel_event)
                if cancel_event is not None:
                    _raise_if_gold_scope_restricted(effective_scope)
            for citation in citations_by_resource[key] or [None]:
                conflict = _inventory_conflict_for(
                    resource_id=resource_id,
                    inventory=inventory_by_key[key],
                    citation=citation,
                )
                if conflict is None:
                    continue
                conflicts.append(conflict)
                _record_inventory_conflict(metrics)
    return conflicts


def _citation_resource_id(
    citation: dict[str, Any], resource_ids_by_key: dict[str, str]
) -> str | None:
    row_key = str(citation.get("row_key") or "").strip()
    try:
        canonical_row_key = _canonical_resource_id(row_key)
    except ValueError:
        canonical_row_key = None

    table = str(citation.get("gold_table") or "").strip().casefold().split(".")[-1]
    if table == "ontology_entities":
        if canonical_row_key is None:
            return None
        return resource_ids_by_key.get(canonical_row_key)
    if canonical_row_key is not None and canonical_row_key not in resource_ids_by_key:
        return None
    if len(resource_ids_by_key) == 1:
        return next(iter(resource_ids_by_key.values()))
    return None


def _preflight_inventory_port(provider_context: Any) -> Any:
    try:
        resolver = getattr(provider_context, "resolve_provider", None)
        port = resolver("inventory_read_port") if callable(resolver) else None
        if port is not None and callable(getattr(port, "get_resource", None)):
            return port
    except Exception:  # noqa: BLE001
        raise GoldGroundingUnavailable(
            "Gold grounding inventory validation unavailable"
        ) from None
    raise GoldGroundingUnavailable("Gold grounding inventory validation unavailable")


def _resolve_inventory_scope(*, effective_scope: Any | None, scope: Any) -> Any | None:
    if effective_scope is not None and hasattr(effective_scope, "matches") and hasattr(
        effective_scope, "to_dict"
    ):
        return effective_scope
    if hasattr(scope, "matches") and hasattr(scope, "to_dict"):
        return scope
    return None


def _citations(finding: dict[str, Any]) -> list[dict[str, Any]]:
    citations_raw = finding.get("citations") or []
    citations: list[dict[str, Any]] = []
    for citation in citations_raw:
        if isinstance(citation, dict):
            citations.append(citation)
    return citations


def _inventory_conflict_for(
    *,
    resource_id: str,
    inventory: dict[str, Any] | None,
    citation: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if inventory is None:
        return {
            "reason": "resource_not_found",
            "resource_id": resource_id,
            "citation": citation,
            "inventory": None,
        }

    try:
        identity_matches = _canonical_resource_id(
            str(inventory.get("resource_id") or "")
        ) == _canonical_resource_id(resource_id)
    except ValueError:
        identity_matches = False
    if not identity_matches:
        return {
            "reason": "resource_identity_mismatch",
            "resource_id": resource_id,
            "citation": citation,
            "inventory": None,
        }

    expected_subscription, expected_resource_group = _parse_resource_identity(resource_id)
    inventory_subscription = str(inventory.get("subscription_id") or "").strip()
    inventory_resource_group = str(inventory.get("resource_group") or "").strip()
    subscription_mismatch = bool(expected_subscription) and (
        inventory_subscription.casefold() != expected_subscription.casefold()
    )
    resource_group_mismatch = bool(expected_resource_group) and (
        inventory_resource_group.casefold() != expected_resource_group.casefold()
    )
    if subscription_mismatch or resource_group_mismatch:
        return {
            "reason": "subscription_mismatch",
            "resource_id": resource_id,
            "citation": citation,
            "inventory": {
                "resource_id": inventory.get("resource_id"),
                "subscription_id": inventory.get("subscription_id"),
                "resource_group": inventory.get("resource_group"),
                "lifecycle_status": inventory.get("lifecycle_status"),
            },
        }

    lifecycle = str(inventory.get("lifecycle_status") or "").strip().casefold()
    if lifecycle in {"retired", "deleted", "deleting", "decommissioned", "terminated"}:
        return {
            "reason": "lifecycle_mismatch",
            "resource_id": resource_id,
            "citation": citation,
            "inventory": {
                "resource_id": inventory.get("resource_id"),
                "subscription_id": inventory.get("subscription_id"),
                "resource_group": inventory.get("resource_group"),
                "lifecycle_status": inventory.get("lifecycle_status"),
            },
        }
    if lifecycle != "active":
        return {
            "reason": "lifecycle_unverified",
            "resource_id": resource_id,
            "citation": citation,
            "inventory": None,
        }

    return None


def _parse_resource_identity(resource_id: str) -> tuple[str, str]:
    parts = [part for part in str(resource_id).strip("/").split("/") if part]
    expected_subscription = ""
    expected_resource_group = ""
    for index, part in enumerate(parts):
        lowered = part.casefold()
        if lowered == "subscriptions" and index + 1 < len(parts):
            expected_subscription = parts[index + 1]
        if lowered == "resourcegroups" and index + 1 < len(parts):
            expected_resource_group = parts[index + 1]
    return expected_subscription, expected_resource_group


def _record_inventory_conflict(metrics: GoldGroundingMetrics) -> None:
    recorder = getattr(metrics, "record_inventory_conflict", None)
    if callable(recorder):
        recorder()
        return
    counter = getattr(metrics, "inventory_conflict", None)
    add = getattr(counter, "add", None)
    if callable(add):
        add(1)


async def _answer_findings_async(
    *,
    agent: Any,
    question: str,
    merged_context: dict[str, Any],
    evidence_refs: set[str],
    resource_ids: set[str] | None,
    max_output_tokens: int,
) -> AgentAnswer:
    if isinstance(agent, MicrosoftAgentFrameworkFoundryAgent):
        return await _answer_maf_findings_async(
            agent=agent,
            question=question,
            merged_context=merged_context,
            evidence_refs=evidence_refs,
            resource_ids=resource_ids,
            max_output_tokens=max_output_tokens,
        )

    answer = agent.answer_findings(
        question=question,
        context=merged_context,
        evidence_refs=evidence_refs,
        resource_ids=resource_ids,
        max_output_tokens=max_output_tokens,
    )
    if asyncio.iscoroutine(answer):
        answer = await answer
    return answer


async def _answer_maf_findings_async(
    *,
    agent: MicrosoftAgentFrameworkFoundryAgent,
    question: str,
    merged_context: dict[str, Any],
    evidence_refs: set[str],
    resource_ids: set[str] | None,
    max_output_tokens: int,
) -> AgentAnswer:
    prompt = agent.build_prompt(question, merged_context)
    try:
        response = await agent._run_agent(prompt, max_output_tokens=max_output_tokens)
    except Exception as exc:
        raise FoundryAgentError(
            "Microsoft Agent Framework Foundry agent request failed"
        ) from exc
    text = str(getattr(response, "text", "") or "").strip()
    if not text:
        raise FoundryAgentError("Microsoft Agent Framework agent returned an empty answer")
    parse_specialist_findings(
        text,
        evidence_refs=evidence_refs,
        resource_ids=resource_ids,
        agent_id=agent.specialist_id,
    )
    return AgentAnswer(
        text=text,
        agent_name=agent.agent_name,
        model="microsoft-agent-framework",
        grounded=True,
        agent_version=agent.agent_version,
    )


__all__ = [
    "GoldGroundingScope",
    "answer_with_gold_grounding",
    "gold_grounding_configured",
]
