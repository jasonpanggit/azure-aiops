"""Verify that a complete, manifest-qualified inventory generation is SQL-visible."""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

import pyarrow as pa

from fabric.product_manifest import DomainProductManifest, schema_hash
from fabric.product_publisher import (
    FabricProductPublisher,
    ProductPublicationSafetyError,
)

from .fabric_contracts import (
    INVENTORY_PRODUCT_SCHEMA_VERSION,
    generation_qualified_inventory_contracts,
)
from .query_adapter import _COLLATION, InventoryQueryUnavailableError, _identifier

_SQL_UNREPRESENTED_FIELDS = {
    "inventory/os_observations": frozenset({"evidence", "lifecycle_evidence"}),
    "inventory/software_observations": frozenset({"evidence", "raw_identity"}),
}


class FabricSqlInventoryGenerationVerifier:
    """Compare every generation-qualified SQL relation with its verified manifest.

    A count match is meaningful only after the publisher has verified the
    immutable Delta tables and the manifest's complete declared table set.
    SQL relation schemas and generation-scoped counts are then checked for all
    five tables, including empty relations.
    """

    _CACHE_SIZE = 32

    def __init__(
        self,
        *,
        reader: Any,
        publisher: FabricProductPublisher,
    ) -> None:
        self._reader = reader
        self._publisher = publisher
        self._verified: OrderedDict[str, DomainProductManifest] = OrderedDict()
        self._verified_manifests: OrderedDict[str, DomainProductManifest] = OrderedDict()
        self._lock = threading.RLock()
        self.last_failure: str | None = None

    def __call__(self, generation: str) -> bool:
        """Return false unless the requested immutable product is fully visible."""
        if not isinstance(generation, str) or not generation.strip():
            return False
        with self._lock:
            self.last_failure = None
            if generation in self._verified:
                self._verified.move_to_end(generation)
                return True
            return self._verify(generation)

    def _verify(self, generation: str) -> bool:
        # A staged generation is immutable even while SQL metadata catches up.
        manifest = self._verified_manifests.get(generation)
        if manifest is None:
            try:
                manifest = self._publisher.read_manifest(generation)
            except ProductPublicationSafetyError as exc:
                raise InventoryQueryUnavailableError(
                    "Inventory product manifest is not verified"
                ) from exc
            self._validate_manifest(manifest, generation)
            self._verified_manifests[generation] = manifest
            if len(self._verified_manifests) > self._CACHE_SIZE:
                self._verified_manifests.popitem(last=False)
        else:
            self._verified_manifests.move_to_end(generation)
        schema = _identifier(
            getattr(getattr(self._reader, "endpoint", None), "schema", "dbo")
        )
        contracts = generation_qualified_inventory_contracts()
        for logical_name, contract in contracts.items():
            try:
                columns = self._reader.column_names(contract.table_name)
            except (AttributeError, KeyError, TypeError) as exc:
                raise InventoryQueryUnavailableError(
                    "Inventory SQL relation schema is unavailable"
                ) from exc
            omitted = _SQL_UNREPRESENTED_FIELDS.get(logical_name, frozenset())
            expected_columns = {
                field.name
                for field in contract.schema
                if not (
                    field.name in omitted
                    and (pa.types.is_list(field.type) or pa.types.is_struct(field.type))
                )
            }
            if columns != expected_columns:
                self.last_failure = (
                    f"schema mismatch in {contract.table_name}: "
                    f"expected={sorted(expected_columns)!r}, "
                    f"observed={sorted(columns)!r}"
                )
                return False
            table = _identifier(contract.table_name)
            rows = self._reader.query(
                f"SELECT COUNT_BIG(*) AS [total_count] FROM {schema}.{table} "
                f"WHERE [product_generation_id] COLLATE {_COLLATION} = ?",
                (generation,),
                max_rows=1,
            )
            count = rows[0].get("total_count") if len(rows) == 1 else None
            expected = next(
                entry.row_count
                for entry in manifest.tables
                if entry.logical_name == logical_name
            )
            if type(count) is not int or count != expected:
                self.last_failure = (
                    f"row-count mismatch in {contract.table_name}: "
                    f"expected={expected}, observed="
                    f"{count if type(count) is int else 'unavailable'}"
                )
                return False
        self._verified[generation] = manifest
        if len(self._verified) > self._CACHE_SIZE:
            self._verified.popitem(last=False)
        return True

    def manifest_for(self, generation: str) -> DomainProductManifest:
        """Return the manifest only after persisted and SQL visibility checks pass."""
        with self._lock:
            if not self(generation):
                raise InventoryQueryUnavailableError(
                    "Inventory SQL generation is not fully visible"
                )
            return self._verified[generation]

    @staticmethod
    def _validate_manifest(manifest: DomainProductManifest, generation: str) -> None:
        contracts = generation_qualified_inventory_contracts()
        entries = {entry.logical_name: entry for entry in manifest.tables}
        if (
            manifest.product_name != "inventory"
            or manifest.atomic_group != "inventory"
            or manifest.product_generation_id != generation
            or manifest.schema_version != INVENTORY_PRODUCT_SCHEMA_VERSION
            or manifest.product_hash != manifest.computed_hash()
            or len(entries) != len(manifest.tables)
            or set(entries) != set(contracts)
        ):
            raise InventoryQueryUnavailableError(
                "Inventory product manifest declaration is invalid"
            )
        for logical_name, contract in contracts.items():
            entry = entries[logical_name]
            if (
                entry.physical_name != contract.table_name
                or entry.schema_version != INVENTORY_PRODUCT_SCHEMA_VERSION
                or entry.schema_hash != schema_hash(contract.schema)
                or entry.row_count < 0
                or not entry.quality.passed
                or entry.quality.failed_records != 0
            ):
                raise InventoryQueryUnavailableError(
                    "Inventory product manifest table is invalid"
                )
