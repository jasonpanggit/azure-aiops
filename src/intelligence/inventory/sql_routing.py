"""Route every inventory read to the Fabric SQL product; nothing is answered from memory.

Whenever Fabric SQL product reading is configured every request is served from SQL,
from the published generation alone; a SQL failure, or a request outside the bounds
SQL can represent, is an explicit unavailable error, never a silent in-memory answer.
Every scope dimension is representable (dimensions no row attributes match nothing,
unsatisfiable scopes select nothing; see ``scope_predicate``) and text encoding never
decides the engine: SQL answers what it computes exactly as Python does, and reads a
bounded superset matched by the same Python helpers for everything else (see
``text_parity``).

The in-memory ``InventoryService`` is not reachable from this port. The API serves a
generation on the publisher gate's attestation (see ``gate_attestation``); the service
remains only the publisher gate's reference and the engine of unconfigured (local, dev,
test) runtimes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from api.scope import Scope

from .product_reader import ReconciledInventorySqlReadPort
from .query_adapter import InventoryQueryUnavailableError
from .read_port import (
    InventoryAssetRead,
    InventoryComponentRead,
    InventoryExportRead,
    InventoryNarrativeRead,
    InventoryOsGroupRead,
    InventoryOsLifecycleRead,
)


def inventory_sql_scope_eligible(scope: Scope) -> bool:
    """Every server-derived scope SQL answers exactly as the in-memory service does.

    Every dimension is representable: unattributable ones, and an unsatisfiable scope,
    match no row (answered empty without SQL) and ``environment`` is matched for OS and
    software only, in SQL when that is exact and in Python otherwise.
    """
    if not isinstance(scope, Scope):
        raise TypeError("Inventory SQL routing requires a server-derived Scope")
    return True


def inventory_sql_page_eligible(scope: Scope, options: Mapping[str, Any]) -> bool:
    """Bounded pages of string filters; unbounded consumers use the scan operations."""
    limit, offset = options.get("limit", 100), options.get("offset", 0)
    return (
        inventory_sql_scope_eligible(scope)
        and type(limit) is int and 1 <= limit <= 10_000
        and type(offset) is int and offset >= 0
        and all(
            not options.get(name) or isinstance(options[name], str)
            for name in ("resource_type", "query", "resource_group")
        )
    )


def inventory_sql_asset_eligible(scope: Scope, resource_id: str) -> bool:
    """Select exact identities, of any text."""
    return (
        isinstance(scope, Scope)
        and inventory_sql_scope_eligible(scope)
        and isinstance(resource_id, str)
        and bool(resource_id)
    )


def inventory_sql_group_collection_eligible(
    scope: Scope, options: Mapping[str, Any]
) -> bool:
    """Route grouped collections, with or without text search and filters, to SQL.

    Group text matching is done in Python over complete unfiltered group dictionaries,
    never in SQL, so any string query or filter value (including non-ASCII) is
    representable. Anything that is not a string query and string-valued filters is
    unsupported.
    """
    query, filters = options.get("query") or "", options.get("filters") or {}
    return (
        inventory_sql_page_eligible(scope, {
            "offset": options.get("offset", 0), "limit": options.get("limit", 100),
        })
        and isinstance(query, str)
        and isinstance(filters, Mapping)
        and all(isinstance(key, str) and isinstance(value, str) for key, value in filters.items())
    )


def inventory_sql_paas_detail_eligible(
    scope: Scope, key: str, options: Mapping[str, Any]
) -> bool:
    """Select bounded PaaS group identities of three nonempty parts."""
    parts = key.split("|") if isinstance(key, str) else []
    return (
        inventory_sql_page_eligible(scope, options)
        and len(parts) == 3
        and all(parts)
    )


def inventory_sql_os_detail_eligible(
    scope: Scope, key: str, options: Mapping[str, Any]
) -> bool:
    """Select bounded group identities of two nonempty parts."""
    parts = key.split("|") if isinstance(key, str) else []
    return (
        inventory_sql_page_eligible(scope, options)
        and len(parts) == 2
        and all(parts)
    )


def _supported(eligible: bool) -> None:
    if not eligible:
        raise InventoryQueryUnavailableError("Inventory SQL operation is unsupported")


@dataclass(frozen=True)
class SqlRoutedInventoryReadPort:
    """Serve every read from the reconciled SQL product of the active generation."""

    product_provider: Callable[[], ReconciledInventorySqlReadPort]
    eol_review: Any
    software_group_provider: Callable[[], Any] | None = None

    def list_resources(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Serve a bounded page from SQL; SQL errors are never an in-memory fallback."""
        _supported(inventory_sql_page_eligible(scope, kwargs))
        return self.product_provider().list_resources(scope, **kwargs)

    def get_resource(self, scope: Scope, resource_id: str) -> dict[str, Any] | None:
        """Resolve an exact identity from SQL."""
        _supported(inventory_sql_asset_eligible(scope, resource_id))
        return self.product_provider().get_resource(scope, resource_id)

    def resolve_asset(self, scope: Scope, resource_id: str) -> InventoryAssetRead:
        """Resolve an asset identity from SQL."""
        _supported(inventory_sql_asset_eligible(scope, resource_id))
        return self.product_provider().resolve_asset(scope, resource_id)

    def export_rows(self, scope: Scope) -> InventoryExportRead:
        """Pin exports to the generation the SQL pages report."""
        _supported(inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}))
        return self.product_provider().export_rows(scope)

    def list_all_resources(self, scope: Scope) -> dict[str, Any]:
        """Serve the complete listing from a bounded SQL scan."""
        _supported(inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}))
        return self.product_provider().list_all_resources(scope)

    def os_collection(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Serve OS collections, filtered or not."""
        _supported(inventory_sql_group_collection_eligible(scope, kwargs))
        return self.product_provider().os_collection(scope, **kwargs)

    def software_collection(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Serve software collections from the SQL software group reader.

        The runtime always supplies the reader to a configured port. SQL citations
        name the product table, since the reader returns no per-row evidence.
        """
        reader = self.software_group_provider() if self.software_group_provider else None
        if reader is None:
            raise InventoryQueryUnavailableError("Inventory software reader is unavailable")
        _supported(inventory_sql_group_collection_eligible(scope, kwargs))
        result = reader.collection(scope, **kwargs)
        if result.get("evidence"):
            return result
        return {
            **result,
            "evidence": [{
                "source_engine": result["source_engine"],
                "source_table": result["source_table"],
                "timestamp": str(result["data"]["observed_at"]),
                "confidence": "high",
            }],
        }

    def paas_collection(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Serve PaaS collections, filtered or not."""
        _supported(inventory_sql_group_collection_eligible(scope, kwargs))
        return self.product_provider().paas_collection(scope, **kwargs)

    def os_detail(
        self, key: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Serve OS group details."""
        _supported(inventory_sql_os_detail_eligible(scope, key, {"offset": offset, "limit": limit}))
        return self.product_provider().os_detail(key, scope, offset=offset, limit=limit)

    def software_detail(
        self, name: str, version: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Serve software detail in every mapping state."""
        _supported(inventory_sql_os_detail_eligible(
            scope, f"{name}|{version}", {"offset": offset, "limit": limit}
        ))
        return self.product_provider().software_detail(
            name, version, scope, offset=offset, limit=limit
        )

    def paas_detail(
        self, key: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Serve PaaS group details."""
        _supported(inventory_sql_paas_detail_eligible(
            scope, key, {"offset": offset, "limit": limit}
        ))
        return self.product_provider().paas_detail(key, scope, offset=offset, limit=limit)

    def os_lifecycle_group(self, key: str, scope: Scope) -> InventoryOsGroupRead | None:
        """Resolve a lifecycle target group from the SQL aggregate."""
        _supported(inventory_sql_os_detail_eligible(scope, key, {"offset": 0, "limit": 1}))
        return self.product_provider().os_lifecycle_group(key, scope)

    def os_lifecycle_review(
        self, key: str, scope: Scope
    ) -> InventoryOsLifecycleRead | None:
        """Review lifecycle from the SQL group aggregate."""
        _supported(inventory_sql_os_detail_eligible(scope, key, {"offset": 0, "limit": 1}))
        return self.product_provider().os_lifecycle_review(key, scope)

    def narrative(self, scope: Scope) -> InventoryNarrativeRead:
        """Derive narrative aggregates from SQL groups."""
        _supported(inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}))
        return self.product_provider().narrative(scope)

    def evidence_observed_at(self, scope: Scope) -> str:
        """Cite the published generation's observation time.

        An unresolvable product raises the same unavailable error every SQL read does;
        callers that only cite a timestamp fall back to their own.
        """
        _supported(inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}))
        return self.product_provider().evidence_observed_at(scope)

    def list_components(self, scope: Scope) -> InventoryComponentRead:
        """Serve declared component mappings from SQL for every scope.

        Tag attribution is evaluated in Python over the generation's component rows, so
        no scope shape is unrepresentable; an unavailable product is an explicit error.
        """
        if not isinstance(scope, Scope):
            raise TypeError("Inventory SQL routing requires a server-derived Scope")
        return self.product_provider().list_components(scope)

    def list_containment(self, scope: Scope) -> list[dict[str, Any]]:
        """Serve containment from SQL for every scope."""
        _supported(inventory_sql_scope_eligible(scope))
        return self.product_provider().list_containment(scope)
