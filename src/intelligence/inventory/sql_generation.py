"""Verify complete inventory SQL visibility against the read-only product authority."""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

import pyarrow as pa

from fabric.product_manifest import DomainProductManifest
from fabric.product_publisher import ProductPublicationSafetyError
from storage.product_reads import ProductReadError

from .fabric_contracts import generation_qualified_inventory_contracts
from .product_authority import InventoryProductAuthority, validate_inventory_manifest
from .query_adapter import (
    _COLLATION,
    InventoryQueryUnavailableError,
    InventorySqlReader,
    _identifier,
)

_SQL_UNREPRESENTED_FIELDS = {
    "inventory/os_observations": frozenset({"evidence", "lifecycle_evidence"}),
    "inventory/software_observations": frozenset({"evidence", "raw_identity"}),
}


def sql_represented_columns(logical_name: str, schema: pa.Schema) -> list[str]:
    """Columns SQL carries for a table: the schema minus unrepresented nested fields."""
    omitted = _SQL_UNREPRESENTED_FIELDS.get(logical_name, frozenset())
    return [
        field.name for field in schema
        if not (field.name in omitted and (
            pa.types.is_list(field.type) or pa.types.is_struct(field.type)
        ))
    ]


class FabricSqlInventoryGenerationVerifier:
    """Require independent Delta integrity plus all five SQL schemas and row counts."""

    def __init__(
        self,
        *,
        reader: InventorySqlReader,
        authority: InventoryProductAuthority | None = None,
        publisher: Any = None,
    ) -> None:
        if (authority is None) == (publisher is None):
            raise ValueError("Exactly one manifest authority is required")
        self._reader = reader
        self._authority = authority if authority is not None else publisher
        self._verified: OrderedDict[str, DomainProductManifest] = OrderedDict()
        self._lock = threading.RLock()
        self.last_failure: str | None = None

    def __call__(self, generation: str) -> bool:
        """Return false if a complete verified product has not reached every SQL relation."""
        if not isinstance(generation, str) or not generation.strip():
            return False
        with self._lock:
            self.last_failure = None
            if generation in self._verified:
                self._verified.move_to_end(generation)
                return True
            try:
                manifest = self._authority.read_manifest(generation)
                validate_inventory_manifest(manifest)
            except (ProductReadError, ProductPublicationSafetyError) as exc:
                raise InventoryQueryUnavailableError("Inventory product manifest is not verified") from exc
            if manifest.product_generation_id != generation:
                raise InventoryQueryUnavailableError("Inventory product generation mismatch")
            schema = _identifier(self._reader.endpoint.schema or "dbo")
            for name, contract in generation_qualified_inventory_contracts().items():
                expected_columns = set(sql_represented_columns(name, contract.schema))
                if self._reader.column_names(contract.table_name) != expected_columns:
                    self.last_failure = f"schema mismatch in {contract.table_name}"
                    return False
                rows = self._reader.query(
                    f"SELECT COUNT_BIG(*) AS [total_count] FROM "
                    f"{schema}.{_identifier(contract.table_name)} "
                    f"WHERE [product_generation_id] COLLATE {_COLLATION} = ?",
                    (generation,), max_rows=1,
                )
                count = rows[0].get("total_count") if len(rows) == 1 else None
                entry = next(item for item in manifest.tables if item.logical_name == name)
                if type(count) is not int or count != entry.row_count:
                    self.last_failure = f"row-count mismatch in {contract.table_name}"
                    return False
            self._verified[generation] = manifest
            if len(self._verified) > 32:
                self._verified.popitem(last=False)
            return True

    def manifest_for(self, generation: str) -> DomainProductManifest:
        """Expose a manifest only after persisted integrity and complete SQL visibility."""
        with self._lock:
            if not self(generation):
                raise InventoryQueryUnavailableError("Inventory SQL generation is not fully visible")
            return self._verified[generation]
