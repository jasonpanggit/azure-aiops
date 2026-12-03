"""Integrity-checked inventory status rows for Fabric SQL consumers."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fabric.product_manifest import (
    DomainProduct,
    DomainProductManifest,
    ProductTable,
    schema_hash,
)
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore

from .fabric_contracts import (
    INVENTORY_PRODUCT_SCHEMA_VERSION,
    generation_qualified_inventory_contracts,
)

_STATUS_NAMES = frozenset({"inventory/source_status", "inventory/software_source_status"})


class InventoryStatusUnavailableError(RuntimeError):
    """Authoritative status rows are absent or fail their manifest integrity check."""


class InventoryStatusStore:
    """Store complete status rows by their manifest content hash."""

    def __init__(self, product_root: Path | str) -> None:
        self._documents = OneLakeDocumentStore(product_root)

    @staticmethod
    def _table_manifest(manifest: DomainProductManifest, logical_name: str):
        if (
            logical_name not in _STATUS_NAMES
            or manifest.product_name != "inventory"
            or manifest.atomic_group != "inventory"
            or manifest.schema_version != INVENTORY_PRODUCT_SCHEMA_VERSION
            or manifest.product_hash != manifest.computed_hash()
        ):
            raise InventoryStatusUnavailableError("Inventory product manifest is invalid")
        contract = generation_qualified_inventory_contracts()[logical_name]
        entries = [item for item in manifest.tables if item.logical_name == logical_name]
        if len(entries) != 1:
            raise InventoryStatusUnavailableError("Inventory status manifest is missing")
        entry = entries[0]
        if (
            entry.physical_name != contract.table_name
            or entry.schema_version != INVENTORY_PRODUCT_SCHEMA_VERSION
            or entry.schema_hash != schema_hash(contract.schema)
            or re.fullmatch(r"[0-9a-f]{64}", entry.content_hash) is None
            or not entry.quality.passed
            or entry.quality.failed_records != 0
        ):
            raise InventoryStatusUnavailableError("Inventory status manifest is invalid")
        return contract, entry

    def read(self, manifest: DomainProductManifest, logical_name: str) -> list[dict[str, Any]]:
        """Return full status rows only when they match the product manifest."""
        contract, entry = self._table_manifest(manifest, logical_name)
        snapshot = self._documents.read_snapshot(f"statuses/{entry.content_hash}.json")
        if not snapshot.exists or not isinstance(snapshot.payload.get("rows"), list):
            raise InventoryStatusUnavailableError("Inventory status rows are missing")
        rows = snapshot.payload["rows"]
        try:
            table = ProductTable.from_rows(
                logical_name=logical_name,
                physical_name=contract.table_name,
                schema=contract.schema,
                rows=rows,
            )
        except (TypeError, ValueError, KeyError) as exc:
            raise InventoryStatusUnavailableError("Inventory status rows are invalid") from exc
        if (
            len(table.canonical_rows) != entry.row_count
            or table.content_hash != entry.content_hash
            or any(
                row["product_generation_id"] != manifest.product_generation_id
                for row in table.rows()
            )
        ):
            raise InventoryStatusUnavailableError("Inventory status integrity mismatch")
        return table.rows()

    def stage(
        self,
        product: DomainProduct,
        *,
        lease_guard: Callable[[], None] | None = None,
    ) -> None:
        """Persist the complete source statuses before promoting a product."""
        for logical_name in sorted(_STATUS_NAMES):
            if lease_guard is not None:
                lease_guard()
            contract, entry = self._table_manifest(product.manifest, logical_name)
            tables = [table for table in product.tables if table.logical_name == logical_name]
            if (
                len(tables) != 1
                or tables[0].physical_name != contract.table_name
                or schema_hash(tables[0].schema) != entry.schema_hash
                or tables[0].content_hash != entry.content_hash
                or len(tables[0].canonical_rows) != entry.row_count
            ):
                raise InventoryStatusUnavailableError("Inventory status table mismatch")
            rows = tables[0].rows()
            if any(
                row["product_generation_id"] != product.manifest.product_generation_id
                for row in rows
            ):
                raise InventoryStatusUnavailableError("Inventory status generation mismatch")
            try:
                self._documents.create_only(f"statuses/{entry.content_hash}.json", {"rows": rows})
            except DocumentConflictError:
                pass
            if lease_guard is not None:
                lease_guard()
            if self.read(product.manifest, logical_name) != rows:
                raise InventoryStatusUnavailableError("Inventory status content mismatch")
