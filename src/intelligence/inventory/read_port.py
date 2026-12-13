from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .local_query_adapter import BoundedLocalInventoryQueryAdapter
from .query_adapter import InventoryScanBatch
from .service import InventoryService

_LOCAL_SCAN_MAX_ROWS = 50_000


@dataclass(frozen=True)
class InventoryAssetRead:
    """Resolved asset identity with the source metadata used for its evidence."""

    resource: dict[str, Any] | None
    source_engine: str = "intelligence.inventory.InventoryService"
    source_table: str = "inventory/resource_observations"
    observed_at: str = ""
    generation_id: str = ""
    product_generation_id: str | None = None
    query_version: str = ""


@dataclass(frozen=True)
class InventoryExportRead:
    """Complete scoped rows with the generation metadata the export is pinned to."""

    rows: list[dict[str, Any]]
    generation_id: str
    query_version: str
    observed_at: str


@dataclass(frozen=True)
class InventoryOsGroupRead:
    """One scoped OS group's identity with the timestamp its evidence cites."""

    os_name: str
    os_version: str
    machine_count: int
    observed_at: str


@dataclass(frozen=True)
class InventoryOsLifecycleRead:
    """A lifecycle review with the timestamp its evidence cites."""

    review: dict[str, Any]
    observed_at: str


@dataclass(frozen=True)
class InventoryNarrativeRead:
    """Scoped narrative aggregates with the metadata their evidence cites."""

    aggregates: dict[str, Any]
    observed_at: str
    query_version: str


@dataclass(frozen=True)
class InventoryComponentRead:
    """Authorized Application Insights component rows and the time their evidence cites."""

    rows: list[dict[str, Any]]
    observed_at: str


@dataclass(frozen=True)
class InventoryReadPort:
    """Scope-required internal read port for Fabric-backed inventory consumers."""

    service: InventoryService | Any

    def narrative(self, scope: Any) -> InventoryNarrativeRead:
        """Return the scoped narrative aggregates from the loaded projection."""
        return InventoryNarrativeRead(
            aggregates=self.service.narrative_aggregates(scope),
            observed_at=self.service.observed_at,
            query_version=self.service.query_version,
        )

    def evidence_observed_at(self, scope: Any) -> str:
        """The observation time inventory-derived evidence cites for this scope."""
        return self.service.observed_at

    def list_components(self, scope: Any) -> InventoryComponentRead:
        """Project the declared component mappings visible in the scope, failing closed."""
        from operations.service_reliability import authorized_components

        _require_scope(scope)
        return InventoryComponentRead(
            rows=authorized_components(self.service.snapshot.resource_observations, scope),
            observed_at=self.service.observed_at,
        )

    @property
    def eol_review(self) -> Any:
        """The operator-owned lifecycle catalog service; it is never snapshot data."""
        return self.service.eol_review

    def os_lifecycle_group(self, key: str, scope: Any) -> InventoryOsGroupRead | None:
        """Resolve the scoped OS group a lifecycle confirmation targets."""
        detail = self.service.detail(key, scope, offset=0, limit=1)
        if detail is None:
            return None
        group = detail["data"]["group"]
        return InventoryOsGroupRead(
            os_name=group["os_name"], os_version=group["os_version"],
            machine_count=detail["total"], observed_at=self.service.observed_at,
        )

    def os_lifecycle_review(self, key: str, scope: Any) -> InventoryOsLifecycleRead | None:
        """Return the lifecycle review for a group visible in the scope."""
        review = self.service.lifecycle_review(key, scope)
        if review is None:
            return None
        return InventoryOsLifecycleRead(review=review, observed_at=self.service.observed_at)

    def list_resources(
        self,
        scope: Any,
        *,
        family: str | None = None,
        resource_type: str | None = None,
        query: str | None = None,
        resource_group: str | None = None,
        offset: int = 0,
        limit: int | None = 100,
    ) -> dict[str, Any]:
        """Read scoped identities; internal full-snapshot consumers use ``limit=None``."""
        _require_scope(scope)
        result = self.service.resources(scope, offset=0, limit=None)
        rows = list(result["data"]["resources"])
        facets = facets_for_rows(rows)
        represented_count = len(rows)
        if family:
            rows = [row for row in rows if row.get("family") == family]
        if resource_type:
            wanted = resource_type.casefold()
            rows = [
                row
                for row in rows
                if str(row.get("resource_type") or "").casefold() == wanted
            ]
        if resource_group:
            rows = [
                row for row in rows
                if str(row.get("resource_group") or "").casefold() == resource_group.casefold()
            ]
        if query:
            wanted_query = query.casefold()
            rows = [
                row for row in rows
                if any(
                    wanted_query in str(row.get(key) or "").casefold()
                    for key in ("resource_name", "resource_id", "resource_type")
                )
            ]
        grouped_result = (
            self.service.collection(scope, offset=0, limit=None)
            if family == "os"
            else self.service.software_collection(scope, offset=0, limit=None)
            if family == "software"
            else self.service.paas_collection(scope, offset=0, limit=None)
            if family == "paas"
            else None
        )
        groups = (
            list(grouped_result["data"]["groups"])
            if grouped_result is not None
            else []
        )
        if resource_type:
            groups = [
                group
                for group in groups
                if str(group.get("resource_type") or "").casefold() == wanted
            ]
        rows.sort(key=lambda row: (str(row.get("family") or ""), str(row.get("resource_id") or "")))
        return {
            "resources": rows[offset : None if limit is None else offset + limit],
            "total": len(rows),
            "groups": groups,
            "group_total": (
                len(groups) if grouped_result is not None else None
            ),
            "family_availability": result["data"]["family_availability"],
            "scope_qualification": result["data"]["scope_qualification"],
            "observed_at": self.service.observed_at,
            "query_version": self.service.query_version,
            "generation_id": self.service.generation_id,
            "warnings": result["warnings"],
            "facets": facets,
            "represented_count": represented_count,
        }

    def get_resource(self, scope: Any, resource_id: str) -> dict[str, Any] | None:
        """Resolve an exact authorized identity without a page-size cutoff."""
        _require_scope(scope)
        wanted = str(resource_id or "").casefold()
        if not wanted:
            return None
        for row in self.service.resources(scope, limit=None)["data"]["resources"]:
            if str(row.get("resource_id") or "").casefold() == wanted:
                resolved = dict(row)
                resolved["containment"] = self._containment_for(row)
                return resolved
        return None

    def resolve_asset(self, scope: Any, resource_id: str) -> InventoryAssetRead:
        """Resolve an asset using the current legacy snapshot and provenance."""
        return InventoryAssetRead(
            resource=self.get_resource(scope, resource_id),
            observed_at=self.service.observed_at,
            generation_id=self.service.generation_id,
            query_version=self.service.query_version,
        )

    def export_rows(self, scope: Any) -> InventoryExportRead:
        """Return every authorized row with the generation the capture is pinned to."""
        _require_scope(scope)
        return InventoryExportRead(
            rows=self.service.resources(scope, limit=None)["data"]["resources"],
            generation_id=self.service.generation_id,
            query_version=self.service.query_version,
            observed_at=self.service.observed_at,
        )

    def list_all_resources(self, scope: Any) -> dict[str, Any]:
        """Return the complete scoped listing and its evidence from the verified source."""
        return self.list_resources(scope, offset=0, limit=None)

    def os_collection(
        self, scope: Any, *, offset: int = 0, limit: int | None = 100,
        query: str = "", filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return the existing grouped OS projection."""
        return self.service.collection(
            scope, offset=offset, limit=limit, query=query, filters=filters
        )

    def os_detail(
        self, key: str, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Return the existing scoped OS group detail."""
        return self.service.detail(key, scope, offset=offset, limit=limit)

    def software_detail(
        self, name: str, version: str, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Return the existing scoped software group detail."""
        return self.service.software_detail(name, version, scope, offset=offset, limit=limit)

    def software_collection(
        self, scope: Any, *, offset: int = 0, limit: int | None = 100,
        query: str = "", filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return the existing grouped installed-software projection."""
        return self.service.software_collection(
            scope, offset=offset, limit=limit, query=query, filters=filters
        )

    def paas_collection(
        self, scope: Any, *, offset: int = 0, limit: int | None = 100,
        query: str = "", filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return the existing grouped PaaS projection."""
        return self.service.paas_collection(
            scope, offset=offset, limit=limit, query=query, filters=filters
        )

    def paas_detail(
        self, key: str, scope: Any, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Return the existing scoped PaaS group detail."""
        return self.service.paas_detail(key, scope, offset=offset, limit=limit)

    def scan_resources(self, scope: Any, *, batch_size: int = 500) -> Iterator[InventoryScanBatch]:
        """Yield one bounded, complete scoped snapshot for identity consumers."""
        _require_scope(scope)
        return self._scan_adapter().scan_resources(scope, batch_size=batch_size)

    def _scan_adapter(self) -> Any:
        """Use a supplied query adapter directly; bound a local service scan."""
        if callable(getattr(self.service, "scan_resources", None)):
            return self.service
        return BoundedLocalInventoryQueryAdapter(
            service=self.service, max_rows=_LOCAL_SCAN_MAX_ROWS
        )

    def list_containment(self, scope: Any) -> list[dict[str, Any]]:
        """Return management-group/subscription/resource-group rows derived
        in-process from existing observation data (no separate ResourceContainers
        acquisition path — ROADMAP success criterion 2)."""
        _require_scope(scope)
        rows = self.service.resources(scope, limit=None)["data"]["resources"]
        containment: dict[str, dict[str, Any]] = {}
        for row in rows:
            subscription_id = str(row.get("subscription_id") or "").strip()
            resource_group = str(row.get("resource_group") or "").strip()
            if not subscription_id:
                continue
            subscription_key = f"/subscriptions/{subscription_id}".casefold()
            if subscription_key not in containment:
                containment[subscription_key] = {
                    "id": subscription_key,
                    "kind": "subscription",
                    "parent_id": None,
                    "subscription_id": subscription_id,
                }
            if resource_group:
                rg_key = f"{subscription_key}/resourcegroups/{resource_group}".casefold()
                if rg_key not in containment:
                    containment[rg_key] = {
                        "id": rg_key,
                        "kind": "resource_group",
                        "parent_id": subscription_key,
                        "subscription_id": subscription_id,
                        "resource_group": resource_group,
                    }
        return sorted(containment.values(), key=lambda item: item["id"])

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


def facets_for_rows(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Count family, resource type and resource group over a complete scoped listing."""
    return {
        key: [
            {"value": value, "count": count}
            for value, count in sorted(
                Counter(str(row.get(key) or "") for row in rows).items()
            )
            if value
        ]
        for key in ("family", "resource_type", "resource_group")
    }


def _require_scope(scope: Any) -> None:
    if scope is None or not hasattr(scope, "matches") or not hasattr(scope, "to_dict"):
        raise TypeError("InventoryReadPort requires a server-derived effective scope")


__all__ = [
    "InventoryAssetRead",
    "InventoryComponentRead",
    "InventoryExportRead",
    "InventoryNarrativeRead",
    "InventoryOsGroupRead",
    "InventoryOsLifecycleRead",
    "InventoryReadPort",
]
