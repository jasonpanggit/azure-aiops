"""Build main-compatible SQL resource pages from read-only, same-generation evidence."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from azure.core.exceptions import AzureError

from storage.product_reads import ProductReadError, read_bounded_verified_generation

from .fabric_contracts import generation_qualified_inventory_contracts
from .payload_store import InventoryPayloadStore
from .product_authority import InventoryProductAuthority
from .query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventorySqlReader,
)
from .read_port import InventoryReadPort
from .service import InventoryService
from .sql_availability import FabricSqlInventoryAvailability
from .sql_generation import FabricSqlInventoryGenerationVerifier
from .status_store import InventoryStatusStore


@dataclass(frozen=True)
class InventorySqlReadPort:
    """SQL-owned resource pages with verified-source facets, grouping and provenance."""

    adapter: FabricSqlInventoryQueryAdapter
    source: InventoryReadPort

    def list_resources(self, scope: Any, **kwargs: Any) -> dict[str, Any]:
        """Return SQL rows only after exact same-generation main projection qualification."""
        if kwargs.get("query") or kwargs.get("resource_group") or kwargs.get("limit", 100) is None:
            raise InventoryQueryUnavailableError("Inventory SQL page operation is unsupported")
        expected = self.source.list_resources(scope, **kwargs)
        try:
            page = self.adapter.list_resources(
                scope, family=kwargs.get("family"), resource_type=kwargs.get("resource_type"),
                offset=kwargs.get("offset", 0), limit=kwargs.get("limit", 100),
            )
        except (AzureError, ProductReadError, OSError) as exc:
            raise InventoryQueryUnavailableError("Inventory SQL page is unavailable") from exc
        if (
            page.total != expected["total"] or page.resources != expected["resources"]
            or page.family_availability != expected["family_availability"]
            or list(page.warnings) != expected["warnings"]
        ):
            raise InventoryQueryUnavailableError(
                "Inventory SQL page differs from its verified source projection"
            )
        contracts = generation_qualified_inventory_contracts()
        return {
            **expected, "resources": page.resources, "total": page.total,
            "generation_id": self.source.service.generation_id,
            "product_generation_id": page.generation_id,
            "source_engine": "intelligence.inventory.FabricSqlInventoryQueryAdapter",
            "source_table": ",".join(contracts[name].table_name for name in (
                "inventory/os_observations", "inventory/resource_observations"
            )),
        }


def inventory_product_provider(
    authority: InventoryProductAuthority,
    raw_reader: Any,
    *,
    source_root: Path | str,
    legacy: InventoryService,
) -> Callable[[], InventorySqlReadPort]:
    """Cache two verified immutable products, never pointer or initialization failures."""
    if raw_reader is None:
        raise InventoryQueryUnavailableError("Inventory SQL endpoint is unavailable")
    reader = InventorySqlReader(raw_reader)
    verifier = FabricSqlInventoryGenerationVerifier(reader=reader, authority=authority)
    lock = threading.Lock()

    @lru_cache(maxsize=2)
    def load(generation: str) -> InventorySqlReadPort:
        manifest = verifier.manifest_for(generation)
        source_manifest, datasets = read_bounded_verified_generation(
            source_root, manifest.source_generation, max_total_bytes=128 * 1024 * 1024,
            required_datasets=tuple(generation_qualified_inventory_contracts()),
        )
        if source_manifest.get("runId") != manifest.source_generation:
            raise InventoryQueryUnavailableError("Inventory source generation mismatch")
        status = InventoryStatusStore(authority.product_root)
        for name in ("inventory/source_status", "inventory/software_source_status"):
            status.read(manifest, name)
        source = InventoryService(
            {
                "observations": datasets["inventory/os_observations"],
                "software_observations": datasets["inventory/software_observations"],
                "resource_observations": datasets["inventory/resource_observations"],
                "source_status": {
                    str(item["source_type"]): item for item in datasets["inventory/source_status"]
                },
                "software_source_status": {
                    str(item["source_type"]): item
                    for item in datasets["inventory/software_source_status"]
                },
                "generation_id": source_manifest["runId"],
                "observed_at": str(source_manifest.get("startedAt") or ""),
                "query_version": str(source_manifest.get("queryVersion") or "inventory-os-v1"),
            },
            catalog=legacy.catalog, eol_review=legacy.eol_review,
            mapping_repository=legacy.mapping_repository,
        )
        if not source.observed_at:
            raise InventoryQueryUnavailableError("Inventory source timestamp is missing")
        availability = FabricSqlInventoryAvailability(
            reader=reader, generation=generation, source=source
        )
        return InventorySqlReadPort(
            adapter=FabricSqlInventoryQueryAdapter(
                reader=reader, generation=generation,
                family_availability_provider=availability,
                resource_payload_provider=InventoryPayloadStore(authority.product_root).read,
            ),
            source=InventoryReadPort(source),
        )

    def get() -> InventorySqlReadPort:
        try:
            pointer = authority.read_pointer().pointer
            if pointer is None:
                raise InventoryQueryUnavailableError("No active inventory product")
            with lock:
                product = load(pointer.active_generation)
            if product.source.service.generation_id != pointer.source_generation:
                raise InventoryQueryUnavailableError("Inventory pointer source changed")
            return product
        except (ProductReadError, AzureError, OSError, ValueError, TypeError) as exc:
            raise InventoryQueryUnavailableError("Inventory product evidence is unavailable") from exc

    return get
