"""Scoped inventory family availability from product status and SQL counts."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from api.scope import Scope
from fabric.product_manifest import DomainProductManifest

from .fabric_contracts import generation_qualified_inventory_contracts
from .query_adapter import (
    _COLLATION,
    InventoryQueryUnavailableError,
    _identifier,
    _require_scope,
)
from .registry import default_inventory_registry
from .service import (
    InventorySnapshot,
    _family_availability_from_counts,
    _project_statuses,
)
from .status_store import InventoryStatusStore, InventoryStatusUnavailableError


class FabricSqlInventoryAvailability:
    """Combine manifest-verified statuses and scope-first generation counts.

    The manifest provider must load the immutable verified manifest for the
    requested generation. The visibility verifier must independently establish
    that the complete generation is visible in SQL.
    """

    def __init__(
        self,
        *,
        reader: Any,
        status_store: InventoryStatusStore,
        manifest_provider: Callable[[str], DomainProductManifest],
        sql_generation_visibility_verifier: Callable[[str], bool],
    ) -> None:
        self._reader = reader
        self._statuses = status_store
        self._manifest_provider = manifest_provider
        self._visible = sql_generation_visibility_verifier

    def __call__(self, scope: Scope, generation: str) -> Mapping[str, Any]:
        """Return the existing availability contract for an authorized scope."""
        _require_scope(scope)
        if self._visible(generation) is not True:
            raise InventoryQueryUnavailableError("Inventory SQL generation is not fully visible")
        manifest = self._manifest_provider(generation)
        if manifest.product_generation_id != generation:
            raise InventoryQueryUnavailableError("Inventory product generation mismatch")
        try:
            snapshot = InventorySnapshot.from_payload({
                "source_status": self._statuses.read(manifest, "inventory/source_status"),
                "software_source_status": self._statuses.read(
                    manifest, "inventory/software_source_status"
                ),
            })
        except (InventoryStatusUnavailableError, TypeError, ValueError) as exc:
            raise InventoryQueryUnavailableError("Inventory source status is unavailable") from exc

        schema = _identifier(getattr(getattr(self._reader, "endpoint", None), "schema", "dbo"))
        contracts = generation_qualified_inventory_contracts()
        counts = []
        for logical_name in (
            "inventory/os_observations",
            "inventory/software_observations",
            "inventory/resource_observations",
        ):
            table = _identifier(contracts[logical_name].table_name)
            parameters: list[Any] = [generation]
            conditions = [f"[product_generation_id] COLLATE {_COLLATION} = ?"]
            if logical_name == "inventory/resource_observations":
                conditions.append(f"[family] COLLATE {_COLLATION} = ?")
                parameters.append("paas")
            if not scope.is_satisfiable():
                conditions.append("1 = 0")
            elif values := sorted(scope.values("subscription")):
                placeholders = ", ".join("?" for _ in values)
                conditions.append(
                    f"[subscription_scope_key] COLLATE {_COLLATION} IN ({placeholders})"
                )
                parameters.extend(values)
            result = self._reader.query(
                f"SELECT COUNT_BIG(*) AS [total_count] FROM {schema}.{table} "
                f"WHERE {' AND '.join(conditions)}",
                tuple(parameters),
                max_rows=1,
            )
            count = result[0].get("total_count") if len(result) == 1 else None
            if type(count) is not int or count < 0:
                raise InventoryQueryUnavailableError("Inventory SQL family count is invalid")
            counts.append(count)
        if self._visible(generation) is not True:
            raise InventoryQueryUnavailableError("Inventory SQL generation is not fully visible")
        return _family_availability_from_counts(
            registry=default_inventory_registry(),
            os_count=counts[0],
            software_count=counts[1],
            resource_count=counts[2],
            os_status=_project_statuses(snapshot.source_status, scope=scope, row_counts={}),
            software_status=_project_statuses(
                snapshot.software_source_status, scope=scope, row_counts={}
            ),
        )

    def software_source_status(
        self, scope: Scope, generation: str, observation_count: int
    ) -> Mapping[str, Any]:
        """Return full source metadata for a generation-pinned software query."""
        _require_scope(scope)
        if type(observation_count) is not int or observation_count < 0:
            raise InventoryQueryUnavailableError("Inventory SQL software count is invalid")
        if self._visible(generation) is not True:
            raise InventoryQueryUnavailableError("Inventory SQL generation is not fully visible")
        manifest = self._manifest_provider(generation)
        if manifest.product_generation_id != generation:
            raise InventoryQueryUnavailableError("Inventory product generation mismatch")
        try:
            statuses = self._statuses.read(manifest, "inventory/software_source_status")
            snapshot = InventorySnapshot.from_payload(
                {"software_source_status": statuses}
            )
        except (InventoryStatusUnavailableError, TypeError, ValueError) as exc:
            raise InventoryQueryUnavailableError(
                "Inventory software source status is unavailable"
            ) from exc
        if self._visible(generation) is not True:
            raise InventoryQueryUnavailableError("Inventory SQL generation is not fully visible")
        return _project_statuses(
            snapshot.software_source_status,
            scope=scope,
            row_counts={"logs": observation_count},
        )
