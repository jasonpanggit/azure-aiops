"""Construct a generation-qualified Fabric SQL inventory reader."""

from __future__ import annotations

from typing import Any

from fabric.product_publisher import ProductPublicationSafetyError

from .payload_store import InventoryPayloadStore
from .query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventorySqlReader,
)
from .sql_availability import FabricSqlInventoryAvailability
from .sql_generation import FabricSqlInventoryGenerationVerifier
from .status_store import InventoryStatusStore


def build_inventory_sql_adapter(
    publisher: Any,
    raw_reader: Any,
    *,
    expected_generation: str = "",
    metrics: Any = None,
) -> FabricSqlInventoryQueryAdapter | None:
    """Build a SQL reader after verifying the active product's complete visibility."""
    pointer = publisher.read_pointer().pointer
    if pointer is None:
        return None
    if expected_generation and pointer.active_generation != expected_generation:
        raise InventoryQueryUnavailableError("Inventory product changed before reader setup")
    if raw_reader is None:
        raise InventoryQueryUnavailableError("Active inventory product requires the Fabric SQL endpoint")
    reader = InventorySqlReader(raw_reader)
    visibility = FabricSqlInventoryGenerationVerifier(reader=reader, publisher=publisher)
    if not visibility(pointer.active_generation):
        raise InventoryQueryUnavailableError("Active inventory product is not fully visible in Fabric SQL")
    availability = FabricSqlInventoryAvailability(
        reader=reader,
        status_store=InventoryStatusStore(publisher.product_root),
        manifest_provider=visibility.manifest_for,
        sql_generation_visibility_verifier=visibility,
    )

    def active_generation() -> str:
        if expected_generation:
            return expected_generation
        try:
            active = publisher.read_pointer().pointer
        except ProductPublicationSafetyError as exc:
            raise InventoryQueryUnavailableError("Inventory product pointer is unavailable") from exc
        if active is None:
            raise InventoryQueryUnavailableError("No active inventory product generation")
        return active.active_generation

    return FabricSqlInventoryQueryAdapter(
        reader=reader,
        active_generation_provider=active_generation,
        family_availability_provider=availability,
        sql_generation_visibility_verifier=visibility,
        resource_payload_provider=InventoryPayloadStore(publisher.product_root).read,
        software_status_provider=availability.software_source_status,
        metrics=metrics,
    )
