"""Server-owned evidence for the Operations overview Copilot."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from operations.foundry_agent import (
    FoundryAgentError,
    executive_synthesis_input,
    validate_executive_synthesis,
    verified_executive_coordinator,
)

from .dependencies import Pagination
from .evidence import Evidence
from .scope import Scope

_NETWORK_DIMENSIONS = frozenset(
    {"subscription", "subscription_connection", "environment", "business_service", "application", "owner"}
)
_CONNECTION_DIMENSIONS = frozenset(
    {"subscription", "subscription_connection", "environment", "business_service", "criticality"}
)
_VULNERABILITY_DIMENSIONS = frozenset(
    {
        "subscription", "subscription_connection", "environment", "business_service",
        "application", "owner", "region", "criticality",
    }
)
_PAGE_LIMIT = 100


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _page_total(response: Mapping[str, Any], rows: list[Any]) -> int:
    pagination = response.get("pagination")
    total = _number(pagination.get("total")) if isinstance(pagination, Mapping) else None
    if total is None or total < len(rows):
        raise ValueError("invalid overview page coverage")
    return total


def _situation_facts(response: Mapping[str, Any]) -> tuple[dict[str, Any], str, bool]:
    rows = response.get("data")
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise ValueError("invalid situation page")
    total = _page_total(response, rows)
    priority_count = sum(row.get("priority") == "P1" for row in rows)
    data = {"loaded_count": len(rows), "total_count": total, "loaded_p1_count": priority_count}
    summary = (
        f"The loaded situation page contains {len(rows)} of {total} scoped situations; "
        f"{priority_count} loaded situations have priority P1."
    )
    return data, summary, total > len(rows)


def _summary_facts(
    response: Mapping[str, Any],
    fields: tuple[tuple[str, str], ...],
    label: str,
) -> tuple[dict[str, Any], str, bool]:
    raw = response.get("data")
    if not isinstance(raw, Mapping):
        raise TypeError("invalid overview summary")
    data = {
        key: value
        for key, _ in fields
        if (value := _number(raw.get(key))) is not None
    }
    if not data:
        raise ValueError("overview summary has no usable counts")
    parts = [f"{value} {description}" for key, description in fields if (value := data.get(key)) is not None]
    return data, f"The scoped {label} summary reports " + ", ".join(parts) + ".", False


def _connection_facts(response: Mapping[str, Any]) -> tuple[dict[str, Any], str, bool]:
    rows = response.get("data")
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise ValueError("invalid connection page")
    total = _page_total(response, rows)
    review_count = sum(
        row.get("health_status") == "stale" or row.get("sync_status") == "failed"
        for row in rows
    )
    data = {
        "loaded_count": len(rows),
        "total_count": total,
        "loaded_stale_or_failed_count": review_count,
    }
    summary = (
        f"The loaded connection registry page contains {len(rows)} of {total} scoped connections; "
        f"{review_count} loaded connections report stale health or a failed sync. "
        "Registry status does not establish publication or resource health."
    )
    return data, summary, total > len(rows)


def _evidence(response: Mapping[str, Any]) -> list[Evidence]:
    raw = response.get("evidence")
    if not isinstance(raw, list) or not raw or len(raw) > 16:
        raise ValueError("overview source lacks bounded provenance")
    fields = {
        "source_engine",
        "source_table",
        "timestamp",
        "subscription_connection",
        "resource_id",
        "confidence",
        "freshness",
        "freshness_threshold_seconds",
        "freshness_source_family",
    }
    return [
        Evidence(**{key: value for key, value in item.items() if key in fields})
        for item in raw
        if isinstance(item, Mapping)
    ]


def read_overview(
    *,
    context: Any,
    scope: Scope,
    question: str,
    thread_id: str,
    thread_revision: int,
    request_key: str,
    has_previous_turns: bool,
) -> tuple[dict[str, Any], list[Evidence]]:
    """Re-read the four overview projections under the authorized scope."""
    from .routers import connections, network, situations, vulnerability

    page = Pagination(offset=0, limit=_PAGE_LIMIT)
    sources: tuple[
        tuple[str, Callable[[], Mapping[str, Any]], Callable[..., tuple[dict[str, Any], str, bool]]],
        ...,
    ] = (
        (
            "situations",
            lambda: situations.list_situations(context, scope, page, q="", priority=""),
            _situation_facts,
        ),
        (
            "network",
            lambda: network.network_summary(context, scope),
            lambda result: _summary_facts(result, (("gap_count", "network gaps"),), "network"),
        ),
        (
            "vulnerabilities",
            lambda: vulnerability.vulnerability_summary(context, scope),
            lambda result: _summary_facts(
                result,
                (
                    ("cve_count", "CVEs"),
                    ("affected_server_count", "affected servers"),
                    ("reachable_server_count", "findings marked reachable"),
                    ("internet_exposed_count", "internet-exposed findings"),
                    ("critical_count", "critical findings"),
                ),
                "vulnerability",
            ),
        ),
        (
            "connections",
            lambda: connections.list_connections(context, scope, page, include_disabled=True),
            _connection_facts,
        ),
    )
    unsupported = {
        "network": set(scope.dimensions) - _NETWORK_DIMENSIONS,
        "vulnerabilities": set(scope.dimensions) - _VULNERABILITY_DIMENSIONS,
        "connections": set(scope.dimensions) - _CONNECTION_DIMENSIONS,
    }
    tool_results: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    evidence: list[Evidence] = []
    claims: list[dict[str, Any]] = []
    uncertainty = [
        "Overview sources were re-read on the server and may differ from the displayed page.",
        "This overview does not establish complete estate coverage or authorize changes.",
        "Aggregate counts do not establish individual service rankings or remediation priorities.",
        "Situation freshness reflects the latest observation, not every situation.",
    ]
    if has_previous_turns:
        uncertainty.append(
            "Earlier turns remain historical and are not used as context for this answer."
        )

    for name, read, project in sources:
        call_id = f"{thread_id}:rev-{thread_revision}:overview:{name}"
        try:
            if unsupported.get(name):
                raise ValueError("source cannot enforce every requested scope dimension")
            response = read()
            data, summary, truncated = project(response)
            source_evidence = _evidence(response)
            if not source_evidence:
                raise ValueError("overview source has no usable provenance")
        except Exception:  # noqa: BLE001 - isolate unavailable source providers
            uncertainty.append(f"{name} overview evidence is unavailable for this scope.")
            tool_results.append({
                "call_id": call_id,
                "specialist_id": "",
                "tool": f"overview_{name}",
                "status": "unavailable",
                "data": None,
                "evidence": [],
                "warning": "The scoped overview source is unavailable.",
            })
            continue

        evidence.extend(source_evidence)
        refs = []
        for index, item in enumerate(source_evidence):
            citation_id = f"tool:{call_id}:{index}"
            refs.append(citation_id)
            citations.append({
                "citation_id": citation_id,
                "source": f"{item.source_engine}:{item.source_table}",
                "status": "ok",
                "observed_at": item.timestamp,
                "resource_id": item.resource_id,
            })
        freshness = (
            "fresh"
            if all(item.freshness == "fresh" for item in source_evidence)
            else "stale"
            if any(item.freshness == "stale" for item in source_evidence)
            else "unknown"
        )
        if freshness != "fresh":
            uncertainty.append(f"{name} overview evidence freshness is {freshness}.")
        if truncated:
            uncertainty.append(f"{name} overview evidence is limited to the first {_PAGE_LIMIT} rows.")
        tool_results.append({
            "call_id": call_id,
            "specialist_id": "",
            "tool": f"overview_{name}",
            "status": "ok",
            "data": data,
            "evidence": [item.to_dict() for item in source_evidence],
            "warning": "",
        })
        claims.append({
            "finding_id": call_id,
            "summary": summary,
            "evidence_refs": refs,
            "confidence": min(
                (item.confidence for item in source_evidence),
                key=("unknown", "low", "medium", "high").index,
            ),
            "freshness": freshness,
            "uncertainty": [f"{name} evidence is truncated."] if truncated else [],
        })

    synthesis: dict[str, Any] = {
        "status": "skipped" if not claims else "degraded",
        "reason": "no_cited_findings" if not claims else "direct_overview_evidence",
        "domain_count": len(claims),
        "claims": claims,
        "warning": "",
        "mode": "deterministic",
    }
    if claims:
        try:
            agent = context.specialist_agent("executive_summary")
            if agent is None:
                raise FoundryAgentError("executive synthesis unavailable")
            findings = [
                {
                    **claim,
                    "specialist_id": f"overview_{index}",
                    "status": "ok",
                    "observation_status": "current",
                }
                for index, claim in enumerate(claims)
            ]
            synthesis_input = executive_synthesis_input(findings)
            synthesis_input["uncertainty"] = list(uncertainty)
            refs = {ref for item in synthesis_input["findings"] for ref in item["evidence_refs"]}
            answer = agent.answer(
                question=(
                    "Use only the cited aggregate findings; do not infer individual service "
                    "rankings or remediation priorities, and disclose relevant uncertainty. "
                    f"Operator question: {question}"
                ),
                context=synthesis_input,
                timeout_seconds=5,
            )
            narrated = validate_executive_synthesis(answer.text, evidence_refs=refs)
            if not narrated:
                raise FoundryAgentError("executive synthesis returned no cited findings")
        except Exception:  # noqa: BLE001 - narration is optional and untrusted
            synthesis["warning"] = "Executive narration was unavailable; scoped source findings are shown."
            uncertainty.append(synthesis["warning"])
        else:
            coordinator = verified_executive_coordinator(agent, answer)
            synthesis.update(
                status="synthesized",
                reason="overview_evidence",
                agent_id="executive_summary",
                claims=narrated,
                mode="foundry" if coordinator is not None else "unattributed",
                narration=" ".join(str(item["summary"]).strip() for item in narrated),
            )
            if coordinator is not None:
                synthesis["coordinator"] = coordinator

    available = sum(result["status"] == "ok" for result in tool_results)
    result = {
        "contract_version": "1",
        "request_key": request_key,
        "status": "unavailable" if not available else "partial",
        "policy_status": "accepted",
        "fallback_reason": "",
        "selected_specialists": [],
        "selected_tools": [result["tool"] for result in tool_results],
        "tool_results": tool_results,
        "uncertainty": uncertainty,
        "coverage": {"visible_count": 0, "total_count": 0, "complete": False},
        "citations": citations,
        "thread_id": thread_id,
        "thread_revision": thread_revision,
        "synthesis": synthesis,
        "mutation_authorized": False,
    }
    return result, evidence
