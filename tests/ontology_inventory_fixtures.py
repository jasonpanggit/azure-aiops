"""Typed inventory coverage inputs for isolated coordinator tests."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from intelligence.vulnerability.acquisition import AcquisitionSuccess, PagingProof
from onboarding.ingestion_service import activate_source_partitions
from onboarding.inventory_coverage import build_inventory_coverage_proof
from onboarding.query_catalog import QueryCatalog, inventory_workspace_query
from ontology_discovery.dispatch_store import PublisherDispatchStore


def typed_inventory_outcomes(
    specs: list, *, connection_id: str, subscription_id: str, now: datetime,
    rows_by_query: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, AcquisitionSuccess]:
    """Create provider-verified outcomes for every supplied query."""
    data = rows_by_query or {}
    outcomes = {}
    for spec in specs:
        rows = tuple(data.get(spec.name, []))
        outcomes[spec.name] = AcquisitionSuccess(
            connection_id=connection_id,
            query_name=spec.name,
            source_family=spec.source_family or spec.name,
            scope=(subscription_id,),
            attempted_at=now,
            completed_at=now,
            paging=PagingProof(1, max(1, len(rows)), 1, len(rows), True, True),
            watermark=None,
            sequence=f"{spec.version}:1:{len(rows)}",
            rows=rows,
        )
    return outcomes


def empty_inventory_proof(
    *, connection_id: str, tenant_id: str, subscription_id: str,
    generation_id: str, now: datetime, previous_generation_id: str = "",
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Build a complete typed proof for mapper-isolated tests."""
    specs = [*QueryCatalog().build(None), inventory_workspace_query()]
    outcomes = typed_inventory_outcomes(
        specs, connection_id=connection_id, subscription_id=subscription_id, now=now
    )
    projection = activate_source_partitions(
        outcomes=outcomes,
        attempted_generation=generation_id,
        completed_at=now.isoformat(),
    )
    proof = build_inventory_coverage_proof(
        specs=specs,
        outcomes=outcomes,
        connection_id=connection_id,
        tenant_id=tenant_id,
        subscriptions=[subscription_id],
        generation_id=generation_id,
        previous_generation_id=previous_generation_id,
        predecessor_consistent=True,
        history_lineage_id=previous_generation_id or generation_id,
        history_ancestors=[previous_generation_id] if previous_generation_id else [],
        identity_source="arg",
        cost={
            "generation_id": generation_id,
            "scope": [subscription_id],
            "completed_scope": [],
            "failed_scope": [],
            "row_count": 0,
            "window_start": now.date().isoformat(),
            "window_end": now.date().isoformat(),
            "status": "disabled",
        },
    )
    return (
        {
            "runId": generation_id,
            "startedAt": now.isoformat(),
            "subscriptions": [subscription_id],
            "ontologyInventory": proof,
        },
        {
            "entities/CostActual": [],
            "situations/source_status": [
                {**status, "tenant_id": tenant_id} for status in projection.statuses
            ],
            "exposure/source_partition_rows": list(projection.partition_rows),
        },
    )


def simulate_publisher_completion(
    dispatches: PublisherDispatchStore, run_id: str, now: datetime
) -> None:
    """Mark a local test dispatch succeeded without claiming live publication."""
    record = next(
        row for row in dispatches.coordinator().list_publish() if row["run_id"] == run_id
    )
    publisher = dispatches.publisher()
    claimed = publisher.claim_publish(
        record["dispatch_id"], expected_revision=record["revision"],
        owner="offline-publisher", now=now,
    )
    publisher.complete_publish(
        claimed["dispatch_id"], expected_revision=claimed["revision"],
        owner="offline-publisher", receipt={"simulation": True}, now=now,
    )
