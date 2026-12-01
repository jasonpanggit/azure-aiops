"""Read-only integrity-checked inventory status sidecars."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fabric.product_manifest import DomainProductManifest, ProductTable
from storage.product_reads import BoundedProductDocuments, ProductReadError

from .fabric_contracts import generation_qualified_inventory_contracts
from .product_authority import validate_inventory_manifest

_STATUS_NAMES = frozenset({"inventory/source_status", "inventory/software_source_status"})


class InventoryStatusUnavailableError(ProductReadError):
    """Status evidence is missing or does not match the complete product manifest."""


class InventoryStatusStore:
    """Read complete statuses without exposing sidecar staging or mutation."""

    def __init__(self, product_root: Path | str, *, max_bytes: int = 4 * 1024 * 1024) -> None:
        self._documents = BoundedProductDocuments(product_root, max_document_bytes=max_bytes)

    def read(self, manifest: DomainProductManifest, logical_name: str) -> list[dict[str, Any]]:
        """Return full status rows only when count, generation and digest match."""
        try:
            validate_inventory_manifest(manifest)
            if logical_name not in _STATUS_NAMES:
                raise InventoryStatusUnavailableError("Invalid inventory status relation")
            contract = generation_qualified_inventory_contracts()[logical_name]
            entry = next(item for item in manifest.tables if item.logical_name == logical_name)
            snapshot = self._documents.read_snapshot(f"statuses/{entry.content_hash}.json")
            if not snapshot.exists or not isinstance(snapshot.payload.get("rows"), list):
                raise InventoryStatusUnavailableError("Inventory status rows are missing")
            table = ProductTable.from_rows(
                logical_name=logical_name,
                physical_name=contract.table_name,
                schema=contract.schema,
                rows=snapshot.payload["rows"],
            )
            if (
                len(table.canonical_rows) != entry.row_count
                or table.content_hash != entry.content_hash
                or any(row["product_generation_id"] != manifest.product_generation_id
                       for row in table.rows())
            ):
                raise InventoryStatusUnavailableError("Inventory status integrity mismatch")
            return table.rows()
        except (ValueError, TypeError, KeyError, ProductReadError) as exc:
            if isinstance(exc, InventoryStatusUnavailableError):
                raise
            raise InventoryStatusUnavailableError("Inventory status rows are invalid") from exc
