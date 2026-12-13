"""Comparison helpers for SQL-served responses against the in-memory reference."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from intelligence.inventory.product_reader import ReconciledInventorySqlReadPort
from intelligence.inventory.served_generation import ServedGeneration
from intelligence.inventory.software_groups import SoftwareReadMetadata

ROW_LISTS = ("machines", "installations")


def software_reader_for(readers: Any) -> Any:
    """The SQL software group reader a configured runtime supplies to its routed port."""
    from intelligence.inventory.query_adapter import InventorySqlReader
    from intelligence.inventory.software_groups import SqlSoftwareGroupReader

    legacy = readers.legacy
    metadata = SoftwareReadMetadata(
        legacy.generation_id, legacy.observed_at, legacy.query_version
    )
    repository = legacy.mapping_repository
    return SqlSoftwareGroupReader(
        reader=InventorySqlReader(readers.sql), generation=readers.product.generation,
        metadata=lambda: metadata, mappings=lambda: repository.read().mappings,
    )


def routed_port(readers: Any, provider: Any = None) -> Any:
    """The routed port of a configured runtime: SQL product, catalog and software reader only."""
    from intelligence.inventory.sql_routing import SqlRoutedInventoryReadPort

    reader = software_reader_for(readers)
    return SqlRoutedInventoryReadPort(
        provider or readers.provider, readers.legacy.eol_review, lambda: reader
    )


def served_generation_from(service: Any, product_generation_id: str) -> ServedGeneration:
    """The published identity a fixture service stands for, read without loading rows."""
    snapshot = service.snapshot
    states = service.software_source_status()
    return ServedGeneration(
        metadata=SoftwareReadMetadata(
            service.generation_id, service.observed_at, service.query_version
        ),
        product_generation_id=product_generation_id,
        os_statuses=tuple(snapshot.source_status),
        software_state=next(iter(states.values()))["state"] if states else "unavailable",
        os_row_count=len(snapshot.observations),
        software_row_count=len(snapshot.software_observations),
        resource_row_count=len(snapshot.resource_observations),
    )


def served_port(
    adapter: Any, service: Any, *, product_generation_id: str = "gen-1", now: Any = None
) -> ReconciledInventorySqlReadPort:
    """A served port over ``adapter`` that holds no in-memory service, only what it publishes."""
    return ReconciledInventorySqlReadPort(
        adapter=adapter, generation=served_generation_from(service, product_generation_id),
        eol_review=service.eol_review, mapping_repository=service.mapping_repository,
        now=now or (lambda: service.now or datetime.now(UTC)),
    )


def without_row_evidence(result: Any) -> Any:
    """Drop per-row citations, the one field SQL does not publish.

    Served rows cite the generation instead (published table, generation, row time), so
    every other byte of a response is compared exactly.
    """
    if isinstance(result, dict):
        return {
            key: (
                [{k: v for k, v in row.items() if k != "evidence"} for row in value]
                if key in ROW_LISTS and isinstance(value, list)
                else without_row_evidence(value)
            )
            for key, value in result.items()
        }
    if isinstance(result, list):
        return [without_row_evidence(item) for item in result]
    return result
