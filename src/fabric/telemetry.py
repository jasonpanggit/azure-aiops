from __future__ import annotations

import logging
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import metrics

from operations.exposure_metrics import ExposureMetrics

logger = logging.getLogger(__name__)


class FabricMetrics:
    def __init__(self, meter=None) -> None:
        meter = meter or metrics.get_meter("aiops.operations_graph.fabric", "0.1.0")
        self.exposure = ExposureMetrics(meter=meter)
        self.duration = meter.create_histogram("fabric.ingestion.duration", unit="s")
        self.rows_processed = meter.create_counter("fabric.ingestion.rows.processed")
        self.rows_added = meter.create_counter("fabric.ingestion.rows.added")
        self.rows_changed = meter.create_counter("fabric.ingestion.rows.changed")
        self.rows_removed = meter.create_counter("fabric.ingestion.rows.removed")
        self.failed_records = meter.create_counter("fabric.ingestion.records.failed")
        self.ontology_entities = meter.create_histogram("fabric.ontology.entities", unit="{entity}")
        self.ontology_relationships = meter.create_histogram(
            "fabric.ontology.relationships", unit="{relationship}"
        )
        self.ontology_orphans = meter.create_histogram("fabric.ontology.orphan_resources")
        self.ontology_missing_ownership = meter.create_histogram(
            "fabric.ontology.missing_ownership"
        )
        self.ontology_missing_tags = meter.create_histogram("fabric.ontology.missing_tags")
        self.ontology_duration = meter.create_histogram("fabric.ontology.sync.duration", unit="s")
        self.ontology_errors = meter.create_counter("fabric.ontology.sync.errors")
        # MED-01: ontology publish preflight rejections and retries. Counters
        # only -- no request payloads, headers, principals, or scope values
        # (see 10-03 threat model T-10-03-01) -- so the diagnostic string a
        # rejection carries (which may echo a caller-influenced entity/
        # relationship type name) never becomes a telemetry attribute.
        self.publish_preflight_rejected = meter.create_counter(
            "fabric.ontology.publish.preflight_rejected"
        )
        self.publish_retry = meter.create_counter("fabric.ontology.publish.retry")
        self.compatibility_reader_use = meter.create_counter(
            "fabric.compatibility.reader.use"
        )
        self.published_reader_use = meter.create_counter(
            "fabric.published_reader.use"
        )
        self.inventory_shadow_comparisons = meter.create_counter(
            "fabric.inventory.shadow.comparisons"
        )
        self.inventory_shadow_reasons = meter.create_counter(
            "fabric.inventory.shadow.reasons"
        )
        self.inventory_query_duration = meter.create_histogram(
            "fabric.inventory.query.duration", unit="s"
        )
        self.inventory_query_rows = meter.create_histogram(
            "fabric.inventory.query.rows.materialized", unit="{row}"
        )
        self.inventory_query_events = meter.create_counter(
            "fabric.inventory.query.events"
        )
        self.inventory_product_duration = meter.create_histogram(
            "fabric.inventory.product.duration", unit="s"
        )
        self.inventory_product_events = meter.create_counter(
            "fabric.inventory.product.events"
        )
        self.inventory_product_tables = meter.create_histogram(
            "fabric.inventory.product.tables", unit="{table}"
        )

    @contextmanager
    def inventory_product_phase(self, phase: str) -> Iterator[None]:
        """Measure an inventory publication boundary with closed dimensions."""
        if phase not in {"projection", "stage", "verification", "pointer", "publication"}:
            raise ValueError("Invalid inventory product phase")
        started = time.perf_counter()
        completed = False
        try:
            yield
            completed = True
        finally:
            attributes = {
                "phase": phase,
                "outcome": "completed" if completed else "not_completed",
            }
            self._record_inventory_product_metric(
                self.inventory_product_duration.record, time.perf_counter() - started, attributes
            )
            self._record_inventory_product_metric(
                self.inventory_product_events.add, 1, attributes
            )

    @staticmethod
    def _record_inventory_product_metric(record, value, attributes) -> None:
        try:
            record(value, attributes)
        except Exception:  # noqa: BLE001 - metrics must not alter publication outcomes
            logger.warning("Inventory product telemetry recording failed")

    def record_inventory_product_tables(self, *, kind: str, count: int) -> None:
        """Record declared or verified table counts without table identifiers."""
        if kind not in {"declared", "verified"} or type(count) is not int or count < 0:
            raise ValueError("Invalid inventory product table count")
        self._record_inventory_product_metric(
            self.inventory_product_tables.record, count, {"kind": kind}
        )

    def record_inventory_query(
        self, *, operation: str, duration_seconds: float, rows_materialized: int, outcome: str
    ) -> None:
        """Record bounded SQL result materialization without query or scope values."""
        if (
            operation not in {"count", "page", "lookup", "scan", "containment"}
            or outcome not in {"success", "failure"}
            or isinstance(duration_seconds, bool)
            or not isinstance(duration_seconds, (int, float))
            or not math.isfinite(duration_seconds)
            or duration_seconds < 0
            or type(rows_materialized) is not int
            or rows_materialized < 0
        ):
            raise ValueError("Invalid inventory query metric")
        attributes = {"operation": operation, "outcome": outcome}
        self.inventory_query_duration.record(duration_seconds, attributes)
        self.inventory_query_rows.record(rows_materialized, attributes)
        self.inventory_query_events.add(1, attributes)

    def record_inventory_shadow(self, *, reasons: tuple[str, ...]) -> None:
        """Record one comparison and its finite, non-identifying drift reasons."""
        from typing import get_args

        from intelligence.inventory.query_adapter import InventoryShadowReason

        allowed = frozenset(get_args(InventoryShadowReason))
        if (
            not isinstance(reasons, tuple)
            or any(not isinstance(reason, str) or reason not in allowed for reason in reasons)
            or len(set(reasons)) != len(reasons)
        ):
            raise ValueError("Invalid inventory shadow metric reasons")
        self.inventory_shadow_comparisons.add(
            1, {"outcome": "blocked" if reasons else "matched"}
        )
        for reason in reasons:
            self.inventory_shadow_reasons.add(1, {"reason": reason})

    def record_compatibility_reader_use(
        self, *, mode: str, provider: str, outcome: str
    ) -> None:
        """Record one remap using only bounded, non-identifying dimensions."""
        allowed = {
            "mode": {"disabled", "legacy", "local", "test", "rollback"},
            "provider": {"inventory", "snapshot"},
            "outcome": {"success", "failure"},
        }
        attributes = {"mode": mode, "provider": provider, "outcome": outcome}
        if any(value not in allowed[name] for name, value in attributes.items()):
            raise ValueError("Invalid compatibility reader metric dimension")
        self.compatibility_reader_use.add(1, attributes)

    def record_published_reader_use(
        self, *, stage: str, provider: str, outcome: str
    ) -> None:
        """Record one published-product read or shadow comparison, bounded dimensions only."""
        allowed = {
            "stage": {"shadow", "on"},
            "provider": {"ontology_rows"},
            "outcome": {"success", "failure", "match", "mismatch", "unavailable"},
        }
        attributes = {"stage": stage, "provider": provider, "outcome": outcome}
        if any(value not in allowed[name] for name, value in attributes.items()):
            raise ValueError("Invalid published reader metric dimension")
        self.published_reader_use.add(1, attributes)

    def record_table(self, table: str, result) -> None:
        attributes = {"table": table}
        self.rows_processed.add(result.rows_processed, attributes)
        self.rows_added.add(result.rows_added, attributes)
        self.rows_changed.add(result.rows_changed, attributes)
        self.rows_removed.add(result.rows_removed, attributes)

    def record_run(self, duration_seconds: float, failed_records: int, status: str) -> None:
        self.duration.record(duration_seconds, {"status": status})
        if failed_records:
            self.failed_records.add(failed_records, {"status": status})

    def record_ontology(self, health: dict, duration_seconds: float, errors: int = 0) -> None:
        self.ontology_entities.record(int(health.get("entity_count") or 0))
        self.ontology_relationships.record(int(health.get("relationship_count") or 0))
        self.ontology_orphans.record(int(health.get("orphan_resources") or 0))
        self.ontology_missing_ownership.record(int(health.get("missing_ownership") or 0))
        self.ontology_missing_tags.record(int(health.get("missing_tags") or 0))
        self.ontology_duration.record(duration_seconds)
        if errors:
            self.ontology_errors.add(errors)

    def record_publish_preflight_rejected(self) -> None:
        """Ontology publish rejected at preflight validation (never retried).

        No dimensions/attributes are attached: the rejection diagnostic text
        (which may embed a caller-influenced entity/relationship type name)
        must never flow into telemetry, only into the durable
        `PublicationAttemptRecord` (`ontology.publication_state`).
        """
        self.publish_preflight_rejected.add(1)

    def record_publish_retry(self, status_code: int | None) -> None:
        """One retryable ontology-publish Fabric REST failure.

        Tagged only with the (low-cardinality) HTTP status code that
        triggered the retry -- never headers, payloads, or scope/principal
        values, per the same discipline as every other `FabricMetrics`
        counter.
        """
        self.publish_retry.add(1, {"status_code": str(status_code)})
