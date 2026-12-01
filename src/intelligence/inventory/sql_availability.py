"""SQL availability qualification preserving current-main's source-status semantics."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from api.scope import Scope

from .fabric_contracts import generation_qualified_inventory_contracts
from .query_adapter import (
    _COLLATION,
    InventoryQueryUnavailableError,
    InventorySqlReader,
    _identifier,
    _require_scope,
)
from .service import InventoryService


class FabricSqlInventoryAvailability:
    """Qualify scoped SQL family counts against a bounded verified source service.

    Main's family states are global source-status projections; its API replaces
    their counts using authorized facets. Keep that contract rather than copying
    the older checkout's incompatible status aggregation implementation.
    """

    def __init__(
        self, *, reader: InventorySqlReader, generation: str, source: InventoryService
    ) -> None:
        self._reader = reader
        self._generation = generation
        self._source = source

    def __call__(self, scope: Scope, generation: str) -> Mapping[str, Any]:
        """Reject scoped count mismatches; return main's unchanged family state contract."""
        _require_scope(scope)
        if generation != self._generation:
            raise InventoryQueryUnavailableError("Inventory availability generation mismatch")
        expected = (
            len(self._source._scoped(scope)),
            len(self._source._scoped_software(scope)),
            len(self._source._scoped_resources(scope, family="paas")),
        )
        schema = _identifier(self._reader.endpoint.schema or "dbo")
        contracts = generation_qualified_inventory_contracts()
        for name, count in zip((
            "inventory/os_observations", "inventory/software_observations",
            "inventory/resource_observations",
        ), expected, strict=True):
            parameters: list[Any] = [generation]
            conditions = [f"[product_generation_id] COLLATE {_COLLATION} = ?"]
            if name == "inventory/resource_observations":
                conditions.append(f"[family] COLLATE {_COLLATION} = ?")
                parameters.append("paas")
            if not scope.is_satisfiable():
                conditions.append("1 = 0")
            elif values := sorted(scope.values("subscription")):
                conditions.append(
                    f"[subscription_scope_key] COLLATE {_COLLATION} IN "
                    f"({', '.join('?' for _ in values)})"
                )
                parameters.extend(values)
            rows = self._reader.query(
                f"SELECT COUNT_BIG(*) AS [total_count] FROM "
                f"{schema}.{_identifier(contracts[name].table_name)} "
                f"WHERE {' AND '.join(conditions)}",
                tuple(parameters), max_rows=1,
            )
            actual = rows[0].get("total_count") if len(rows) == 1 else None
            if type(actual) is not int or actual != count:
                raise InventoryQueryUnavailableError("Inventory scoped family count mismatch")
        return self._source.family_availability()
