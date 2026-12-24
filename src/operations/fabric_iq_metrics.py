"""OpenTelemetry metrics for native Fabric IQ / Data Agent enrichment.

Each enrichment call records one outcome so the native-call rate, the
ok/empty/denied/unavailable split, latency, blocked scope violations and the
fallback rate can be read from Application Insights. The ``provenance``
attribute keeps the Data Agent and the OneLake projection distinguishable.
"""

from __future__ import annotations

from opentelemetry import metrics

OUTCOMES = frozenset({"ok", "empty", "denied", "unavailable", "fallback"})


class FabricIqMetrics:
    def __init__(self, meter=None) -> None:
        meter = meter or metrics.get_meter("aiops.fabric_iq", "0.1.0")
        self.calls = meter.create_counter(
            "fabric_iq.enrichment.calls",
            description="Fabric IQ enrichment calls by kind, provenance and outcome",
        )
        self.latency = meter.create_histogram("fabric_iq.enrichment.duration", unit="ms")
        self.scope_violations_blocked = meter.create_counter(
            "fabric_iq.enrichment.scope_violations.blocked"
        )
        self.citation_count = meter.create_histogram("fabric_iq.enrichment.citations.count")

    def record_call(
        self,
        *,
        kind: str,
        provenance: str,
        outcome: str,
        duration_ms: float,
        citations: int = 0,
        reason: str = "",
    ) -> None:
        if outcome not in OUTCOMES:
            outcome = "unavailable"
        attributes = {"kind": kind, "provenance": provenance, "outcome": outcome}
        if reason:
            attributes["reason"] = reason[:120]
        self.calls.add(1, attributes)
        self.latency.record(duration_ms, attributes)
        if citations:
            self.citation_count.record(citations, {"kind": kind})
        if outcome == "denied":
            self.scope_violations_blocked.add(1, {"kind": kind})


__all__ = ["OUTCOMES", "FabricIqMetrics"]
