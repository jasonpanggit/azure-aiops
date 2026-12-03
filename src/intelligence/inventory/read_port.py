from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from .local_query_adapter import BoundedLocalInventoryQueryAdapter
from .query_adapter import (
    FabricSqlInventoryQueryAdapter,
    InventoryQueryAdapter,
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)
from .service import InventoryService

_LOCAL_MAX_ROWS = 50_000


@dataclass(frozen=True)
class InventoryReadPort:
    """Scope-required read port with optional generation-bound product metadata."""

    service: InventoryService | InventoryQueryAdapter
    local_max_rows: int = _LOCAL_MAX_ROWS
    product_metadata_provider: Callable[[str], tuple[str, str]] | None = None

    def _adapter(self) -> InventoryQueryAdapter:
        if isinstance(self.service, InventoryService):
            return BoundedLocalInventoryQueryAdapter(
                service=self.service, max_rows=self.local_max_rows
            )
        return self.service

    def list_resources(
        self,
        scope: Any,
        *,
        family: str | None = None,
        resource_type: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        _require_scope(scope)
        adapter = self._adapter()
        product_adapter = None
        if self.product_metadata_provider is not None:
            if not isinstance(adapter, FabricSqlInventoryQueryAdapter):
                raise InventoryQueryUnavailableError("inventory product metadata is unavailable")
            product_adapter = adapter.pin_generation()
            adapter = product_adapter
        page = adapter.list_resources(
            scope, family=family, resource_type=resource_type, offset=offset, limit=limit
        )
        if page.family_availability is None:
            raise InventoryQueryUnavailableError("inventory family availability is unavailable")
        if self.product_metadata_provider is not None and product_adapter is not None:
            query_version, observed_at = self.product_metadata_provider(
                product_adapter.source_generation()
            )
        elif isinstance(self.service, InventoryService):
            query_version, observed_at = self.service.query_version, self.service.observed_at
        else:
            query_version = page.generation_id
            observed_at = max(
                (
                    str(resource.get("observed_at") or "")
                    for resource in page.resources
                ),
                default="",
            )
        if isinstance(adapter, FabricSqlInventoryQueryAdapter):
            from .fabric_contracts import generation_qualified_inventory_contracts

            contracts = generation_qualified_inventory_contracts()
            source_engine = "intelligence.inventory.FabricSqlInventoryQueryAdapter"
            source_table = ",".join(
                contracts[name].table_name
                for name in ("inventory/os_observations", "inventory/resource_observations")
            )
        else:
            source_engine = "intelligence.inventory.InventoryService"
            source_table = "inventory/resource_observations"
        return {
            "resources": page.resources,
            "total": page.total,
            "family_availability": page.family_availability,
            "warnings": list(page.warnings),
            "query_version": query_version,
            "observed_at": observed_at,
            "source_engine": source_engine,
            "source_table": source_table,
        }

    def software_collection(
        self, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        """Return a scoped grouped-software page from the selected reader."""
        _require_scope(scope)
        if isinstance(self.service, InventoryService):
            result = self.service.software_collection(
                scope, offset=offset, limit=limit
            )
            result["source_engine"] = "intelligence.inventory.InventoryService"
            result["source_table"] = "inventory/software_observations"
            return result

        adapter = self._adapter()
        if not isinstance(adapter, FabricSqlInventoryQueryAdapter):
            raise InventoryQueryUnavailableError(
                "Inventory software query adapter is unavailable"
            )
        if self.product_metadata_provider is None:
            raise InventoryQueryUnavailableError(
                "Inventory software product metadata is unavailable"
            )
        product_adapter = adapter.pin_generation()
        page = product_adapter.list_software_groups(
            scope, offset=offset, limit=limit
        )
        source_generation = product_adapter.source_generation()
        query_version, observed_at = self.product_metadata_provider(source_generation)
        source_status = product_adapter.software_source_status(
            scope, page.generation_id, page.observation_count
        )
        from .fabric_contracts import generation_qualified_inventory_contracts
        from .service import _status_warnings

        table = generation_qualified_inventory_contracts()[
            "inventory/software_observations"
        ].table_name
        return {
            "data": {
                "groups": page.groups,
                "source_status": source_status,
                "observed_at": observed_at,
                "query_version": query_version,
                "generation_id": source_generation,
                "requested_scope": scope.to_dict(),
            },
            "total": page.total,
            "evidence": [],
            "warnings": _status_warnings(source_status),
            "source_engine": "intelligence.inventory.FabricSqlInventoryQueryAdapter",
            "source_table": table,
        }

    def get_resource(self, scope: Any, resource_id: str) -> dict[str, Any] | None:
        _require_scope(scope)
        result = self._adapter().get_resource(scope, resource_id)
        if result is None:
            return None
        resolved = dict(result)
        resolved["containment"] = self._containment_for(result)
        return resolved

    def scan_resources(self, scope: Any, *, batch_size: int = 500) -> Iterator[InventoryScanBatch]:
        """Yield one scoped generation; exhaust and validate its completion marker.

        Matching provider observations replace bare OS rows. An unmatched OS
        row has no provider payload and must not be used as a complete identity.
        """
        _require_scope(scope)
        return self._adapter().scan_resources(scope, batch_size=batch_size)

    def list_containment(self, scope: Any) -> list[dict[str, Any]]:
        """Return management-group/subscription/resource-group rows derived
        in-process from existing observation data (no separate ResourceContainers
        acquisition path — ROADMAP success criterion 2)."""
        _require_scope(scope)
        return self._adapter().list_containment(scope)

    def _containment_for(self, row: dict[str, Any]) -> dict[str, Any]:
        subscription_id = str(row.get("subscription_id") or "").strip()
        resource_group = str(row.get("resource_group") or "").strip()
        subscription_key = f"/subscriptions/{subscription_id}".casefold() if subscription_id else ""
        resource_group_key = (
            f"{subscription_key}/resourcegroups/{resource_group}".casefold()
            if subscription_key and resource_group
            else ""
        )
        return {
            # Management group ancestry is not yet carried on ResourceObservation
            # rows (Phase 7 scope); left None until a management-group-aware
            # ingestion source populates it. Absent, not fabricated.
            "management_group_id": None,
            "subscription_id": subscription_key or None,
            "resource_group_id": resource_group_key or None,
        }


def _require_scope(scope: Any) -> None:
    if scope is None or not hasattr(scope, "matches") or not hasattr(scope, "to_dict"):
        raise TypeError("InventoryReadPort requires a server-derived effective scope")


__all__ = ["InventoryReadPort"]
