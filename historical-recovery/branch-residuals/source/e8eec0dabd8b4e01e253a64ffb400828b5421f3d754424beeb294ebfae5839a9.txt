"""OpenTelemetry metrics for Gold-grounding retrieval safety and health."""

from __future__ import annotations

from opentelemetry import metrics

_DEGRADED_REASONS = frozenset({
    "gold grounding not configured",
    "Gold grounding caller token missing",
    "Gold grounding scope unavailable",
    "Gold grounding effective scope unavailable",
    "Gold grounding evidence limit exceeded",
    "Gold grounding inventory validation unavailable",
    "Gold grounding inventory conflicts detected",
    "Gold grounding narration budget exhausted",
    "Gold grounding source isolation unavailable for restricted scope",
    "Gold grounding task requires interactive input",
    "Gold grounding deadline exceeded",
    "Gold grounding capacity exhausted",
    "Fabric Data Agent authentication failed (HTTP 401)",
    "Fabric Data Agent access denied (HTTP 403)",
    "Fabric Data Agent capacity is inactive",
    "Fabric Data Agent endpoint unavailable (HTTP 404)",
    (
        "Fabric Data Agent blocked by cross-region Azure OpenAI storage policy "
        "(DisallowedForStoreDataCrossGeo)"
    ),
    "Gold evidence outside authorized scope",
    "Gold evidence reported degraded",
    "Gold-grounding MCP tool error",
    "Gold-grounding MCP protocol error",
    "Gold-grounding request cancelled",
    "Malformed Gold-grounding MCP response",
    "Malformed Gold-grounding MCP result",
    "empty Gold evidence",
    "unparseable Gold evidence",
})


class GoldGroundingMetrics:
    def __init__(self, meter=None) -> None:
        meter = meter or metrics.get_meter("aiops.gold_grounding", "0.1.0")
        self.queries = meter.create_counter("gold_grounding.queries")
        self.degraded = meter.create_counter(
            "gold_grounding.degraded",
            description="isError / unavailable / stale / deployment-blocked responses",
        )
        self.scope_violations_blocked = meter.create_counter(
            "gold_grounding.scope_violations.blocked"
        )
        self.citation_count = meter.create_histogram("gold_grounding.citations.count")
        self.freshness_age_seconds = meter.create_histogram(
            "gold_grounding.citation.freshness_age", unit="s"
        )
        self.circuit_open = meter.create_counter("gold_grounding.circuit_breaker.opened")
        self.preflight_rejected = meter.create_counter(
            "gold_grounding.publication.preflight_rejected"
        )
        self.inventory_conflict = meter.create_counter(
            "gold_grounding.inventory_conflict.flagged"
        )
        self.latency = meter.create_histogram("gold_grounding.query.duration", unit="ms")

    def record_scope_violation(self) -> None:
        """Record a blocked Gold-scope violation without identifying the caller or evidence."""
        self.scope_violations_blocked.add(1)

    def record_query(
        self, *, degraded: bool, degraded_reason: str, citation_count: int, duration_ms: float
    ) -> None:
        attributes = {"degraded": str(degraded)}
        self.queries.add(1, attributes)
        self.latency.record(duration_ms, attributes)
        self.citation_count.record(citation_count)
        if degraded:
            if degraded_reason.startswith("Gold-grounding Data Agent network request failed after "):
                reason = "Gold-grounding Data Agent network request failed"
            elif degraded_reason.startswith("Gold-grounding Data Agent request timed out after "):
                reason = "Gold-grounding Data Agent request timed out"
            elif degraded_reason.startswith("Fabric Data Agent returned HTTP 429 after "):
                reason = "Fabric Data Agent rate limited"
            elif degraded_reason.startswith("Fabric Data Agent returned HTTP "):
                reason = "Fabric Data Agent HTTP error"
            elif degraded_reason in _DEGRADED_REASONS:
                reason = degraded_reason
            else:
                reason = "other" if degraded_reason else "unspecified"
            self.degraded.add(1, {"reason": reason})
