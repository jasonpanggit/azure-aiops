"""Route inventory reads to the Fabric SQL product, keeping unbounded shapes in memory.

Whenever Fabric SQL product reading is configured every request whose bounds the SQL
reader can represent is served from SQL; a SQL failure is an explicit 503, never a
silent in-memory answer. Every scope dimension is representable (dimensions no row
attributes match nothing; see ``scope_predicate``) and text encoding never decides the
engine: SQL answers what it computes exactly as Python does, and reads a bounded
superset matched by the in-memory service's own Python helpers for everything else
(see ``text_parity``). Only limits beyond the SQL bounds and unsatisfiable scopes are
answered by the in-memory ``InventoryService`` exactly as before.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from api.scope import Scope

from .product_reader import InventorySqlReadPort
from .query_adapter import InventoryQueryUnavailableError
from .read_port import (
    InventoryAssetRead,
    InventoryComponentRead,
    InventoryExportRead,
    InventoryNarrativeRead,
    InventoryOsGroupRead,
    InventoryOsLifecycleRead,
    InventoryReadPort,
)


def inventory_sql_scope_eligible(scope: Scope) -> bool:
    """A satisfiable scope SQL answers exactly as the in-memory service does.

    Every dimension is representable: unattributable ones match no row (answered
    empty, usually without SQL) and ``environment`` is matched for OS and software
    only, in SQL when that is exact and in Python otherwise.
    """
    if not isinstance(scope, Scope):
        raise TypeError("Inventory SQL routing requires a server-derived Scope")
    return scope.is_satisfiable()


def inventory_sql_page_eligible(scope: Scope, options: Mapping[str, Any]) -> bool:
    """Keep unsatisfiable scopes and unbounded consumers explicitly in memory."""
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
    """Select exact identities, of any text, in scopes SQL can represent."""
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
    representable. Anything that is not a string query and string-valued filters
    keeps its in-memory behaviour.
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


@dataclass(frozen=True)
class SqlRoutedInventoryReadPort:
    """Serve representable requests from SQL and the rest from the in-memory port."""

    local: InventoryReadPort
    product_provider: Callable[[], InventorySqlReadPort]
    software_group_provider: Callable[[], Any] | None = None

    def list_resources(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Use SQL for eligible pages; never catch SQL errors as an in-memory fallback."""
        if inventory_sql_page_eligible(scope, kwargs):
            return self.product_provider().list_resources(scope, **kwargs)
        return self.local.list_resources(scope, **kwargs)

    def get_resource(self, scope: Scope, resource_id: str) -> dict[str, Any] | None:
        """Resolve an exact identity from SQL, else from the in-memory service."""
        if inventory_sql_asset_eligible(scope, resource_id):
            return self.product_provider().get_resource(scope, resource_id)
        return self.local.get_resource(scope, resource_id)

    def resolve_asset(self, scope: Scope, resource_id: str) -> InventoryAssetRead:
        """Resolve an asset identity from SQL when representable."""
        if inventory_sql_asset_eligible(scope, resource_id):
            return self.product_provider().resolve_asset(scope, resource_id)
        return self.local.resolve_asset(scope, resource_id)

    def export_rows(self, scope: Scope) -> InventoryExportRead:
        """Pin exports to the generation the SQL pages report, else the in-memory one."""
        if inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}):
            return self.product_provider().export_rows(scope)
        return self.local.export_rows(scope)

    def list_all_resources(self, scope: Scope) -> dict[str, Any]:
        """Serve the complete listing from a bounded SQL scan when representable."""
        if inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}):
            return self.product_provider().list_all_resources(scope)
        return self.local.list_all_resources(scope)

    def os_collection(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Use SQL for eligible OS collections, filtered or not."""
        if inventory_sql_group_collection_eligible(scope, kwargs):
            return self.product_provider().os_collection(scope, **kwargs)
        return self.local.service.collection(scope, **kwargs)

    def software_collection(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Use the SQL software group reader for eligible collections.

        The runtime always supplies the reader to a configured port; the in-memory
        projection only answers ineligible requests and ports built without one.
        SQL citations name the product table, since the
        reader returns no per-row evidence.
        """
        reader = self.software_group_provider() if self.software_group_provider else None
        if reader is None or not inventory_sql_group_collection_eligible(scope, kwargs):
            return self.local.software_collection(scope, **kwargs)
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
        """Use SQL for eligible PaaS collections, filtered or not."""
        if inventory_sql_group_collection_eligible(scope, kwargs):
            return self.product_provider().paas_collection(scope, **kwargs)
        return self.local.service.paas_collection(scope, **kwargs)

    def os_detail(
        self, key: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Use SQL for eligible OS group details."""
        options = {"offset": offset, "limit": limit}
        if inventory_sql_os_detail_eligible(scope, key, options):
            return self.product_provider().os_detail(
                key, scope, offset=offset, limit=limit
            )
        return self.local.service.detail(key, scope, offset=offset, limit=limit)

    def software_detail(
        self, name: str, version: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Use SQL for eligible software detail in every mapping state."""
        options = {"offset": offset, "limit": limit}
        key = f"{name}|{version}"
        if inventory_sql_os_detail_eligible(scope, key, options):
            return self.product_provider().software_detail(
                name, version, scope, offset=offset, limit=limit
            )
        return self.local.software_detail(name, version, scope, offset=offset, limit=limit)

    def paas_detail(
        self, key: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Use SQL for eligible PaaS group details."""
        options = {"offset": offset, "limit": limit}
        if inventory_sql_paas_detail_eligible(scope, key, options):
            return self.product_provider().paas_detail(
                key, scope, offset=offset, limit=limit
            )
        return self.local.service.paas_detail(key, scope, offset=offset, limit=limit)

    @property
    def eol_review(self) -> Any:
        """The operator-owned lifecycle catalog service shared by every reader."""
        return self.local.eol_review

    def os_lifecycle_group(self, key: str, scope: Scope) -> InventoryOsGroupRead | None:
        """Resolve a lifecycle target group from SQL for representable scopes."""
        eligible = inventory_sql_os_detail_eligible(scope, key, {"offset": 0, "limit": 1})
        if eligible:
            return self.product_provider().os_lifecycle_group(key, scope)
        return self.local.os_lifecycle_group(key, scope)

    def os_lifecycle_review(
        self, key: str, scope: Scope
    ) -> InventoryOsLifecycleRead | None:
        """Review lifecycle from the SQL group aggregate for representable scopes."""
        eligible = inventory_sql_os_detail_eligible(scope, key, {"offset": 0, "limit": 1})
        if eligible:
            return self.product_provider().os_lifecycle_review(key, scope)
        return self.local.os_lifecycle_review(key, scope)

    def narrative(self, scope: Scope) -> InventoryNarrativeRead:
        """Derive narrative aggregates from SQL groups for representable scopes."""
        if inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}):
            return self.product_provider().narrative(scope)
        return self.local.narrative(scope)

    def evidence_observed_at(self, scope: Scope) -> str:
        """Cite the published generation's observation time for SQL-served scopes.

        A timestamp is never data: when the product cannot be resolved the loaded
        projection's own observation time is cited instead of failing the route.
        """
        if inventory_sql_page_eligible(scope, {"limit": 1, "offset": 0}):
            try:
                return self.product_provider().evidence_observed_at(scope)
            except InventoryQueryUnavailableError:
                pass
        return self.local.evidence_observed_at(scope)

    def list_components(self, scope: Scope) -> InventoryComponentRead:
        """Serve declared component mappings from SQL for every scope.

        Tag attribution is evaluated in Python over the generation's component rows, so
        no scope shape is unrepresentable; an unavailable product is an explicit error.
        """
        if not isinstance(scope, Scope):
            raise TypeError("Inventory SQL routing requires a server-derived Scope")
        return self.product_provider().list_components(scope)

    def list_containment(self, scope: Scope) -> list[dict[str, Any]]:
        """Serve containment from SQL for every satisfiable scope SQL can represent."""
        if inventory_sql_scope_eligible(scope):
            return self.product_provider().list_containment(scope)
        return self.local.list_containment(scope)
