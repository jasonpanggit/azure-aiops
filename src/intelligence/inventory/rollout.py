"""Server-owned inventory stages with explicit operation and scope eligibility."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from typing import Any

from api.scope import Scope

from .product_reader import InventorySqlReadPort
from .query_adapter import InventoryQueryUnavailableError
from .read_port import (
    InventoryAssetRead,
    InventoryExportRead,
    InventoryNarrativeRead,
    InventoryOsGroupRead,
    InventoryOsLifecycleRead,
    InventoryReadPort,
)

_SHADOW_ADMISSION = threading.Lock()


@cache
def _shadow_executor() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="inventory-shadow")


class InventoryReaderStage(StrEnum):
    """Existing independently configured inventory query reader rollout stages."""

    DEFAULT_OFF = "default-off"
    SHADOW = "shadow"
    CANARY = "canary"
    DEFAULT_ON = "default-on"


@dataclass(frozen=True)
class InventoryReaderSelector:
    """Select canaries from server-owned subscription IDs, never request flags."""

    stage: InventoryReaderStage
    canary_subscriptions: frozenset[str] = frozenset()

    def is_canary(self, scope: Scope) -> bool:
        """Require the complete satisfiable subscription scope to belong to the canary."""
        subscriptions = scope.values("subscription")
        return (
            self.stage is InventoryReaderStage.CANARY and scope.is_satisfiable()
            and bool(subscriptions) and subscriptions <= self.canary_subscriptions
        )


def _sql_text(value: Any) -> bool:
    """SQL mirrors Python casefolding only for printable ASCII text."""
    return isinstance(value, str) and value.isascii() and value.isprintable()


def inventory_sql_page_eligible(scope: Scope, options: Mapping[str, Any]) -> bool:
    """Keep unsupported scopes, filters and unbounded consumers explicitly on legacy."""
    if not isinstance(scope, Scope):
        raise TypeError("Inventory rollout requires a server-derived Scope")
    limit, offset = options.get("limit", 100), options.get("offset", 0)
    return (
        scope.is_satisfiable() and not (set(scope.dimensions) - {"subscription"})
        and type(limit) is int and 1 <= limit <= 10_000
        and type(offset) is int and offset >= 0
        and all(
            not options.get(name) or _sql_text(options[name])
            for name in ("resource_type", "query", "resource_group")
        )
    )


def inventory_sql_asset_eligible(scope: Scope, resource_id: str) -> bool:
    """Select only exact ASCII identities in subscription-only scopes."""
    return (
        isinstance(scope, Scope)
        and scope.is_satisfiable()
        and not (set(scope.dimensions) - {"subscription"})
        and isinstance(resource_id, str)
        and bool(resource_id)
        and resource_id.isascii()
        and resource_id.isprintable()
    )


def inventory_sql_group_collection_eligible(
    scope: Scope, options: Mapping[str, Any]
) -> bool:
    """Keep grouping filters on legacy until SQL can qualify their semantics."""
    filters = options.get("filters") or {}
    return (
        inventory_sql_page_eligible(scope, {
            "offset": options.get("offset", 0), "limit": options.get("limit", 100),
        })
        and not options.get("query")
        and isinstance(filters, Mapping)
        and not any(filters.values())
    )


def inventory_sql_paas_detail_eligible(
    scope: Scope, key: str, options: Mapping[str, Any]
) -> bool:
    """Select only representable, bounded PaaS group identities."""
    parts = key.split("|") if isinstance(key, str) else []
    return (
        inventory_sql_page_eligible(scope, options)
        and len(parts) == 3
        and all(part.isascii() and part.isprintable() for part in parts)
        and all(parts)
    )


def inventory_sql_os_detail_eligible(
    scope: Scope, key: str, options: Mapping[str, Any]
) -> bool:
    """Select only representable, bounded OS group identities."""
    parts = key.split("|") if isinstance(key, str) else []
    return (
        inventory_sql_page_eligible(scope, options)
        and len(parts) == 2
        and all(part.isascii() and part.isprintable() for part in parts)
        and all(parts)
    )


@dataclass(frozen=True)
class StagedInventoryReadPort:
    """Serve eligible SQL pages without changing main's other identity operations."""

    selector: InventoryReaderSelector
    local: InventoryReadPort
    product_provider: Callable[[], InventorySqlReadPort]
    report_unavailable: Callable[[], None]

    def _read(
        self, scope: Scope, options: dict[str, Any], *, compare_local: bool,
        snapshot: Any = None,
    ) -> dict[str, Any]:
        if snapshot is None:
            snapshot = self.local.service.snapshot
        product = self.product_provider()
        if compare_local and snapshot != product.source.service.snapshot:
            raise InventoryQueryUnavailableError(
                "Inventory canary source generation or projection does not match legacy"
            )
        result = product.list_resources(scope, **options)
        if compare_local and self.local.service.snapshot is not snapshot:
            raise InventoryQueryUnavailableError("Inventory snapshot changed during comparison")
        return result

    def list_resources(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Use SQL for eligible selected pages; never catch selected SQL errors as fallback."""
        stage = self.selector.stage
        if stage is InventoryReaderStage.DEFAULT_OFF or not inventory_sql_page_eligible(scope, kwargs):
            return self.local.list_resources(scope, **kwargs)
        if stage is InventoryReaderStage.SHADOW:
            snapshot = self.local.service.snapshot
            result = self.local.list_resources(scope, **kwargs)
            if self.local.service.snapshot is not snapshot:
                self.report_unavailable()
                return result
            if not _SHADOW_ADMISSION.acquire(blocking=False):
                self.report_unavailable()
                return result
            captured_scope = Scope.from_mapping(scope.to_dict())
            try:
                future = _shadow_executor().submit(
                    self._read, captured_scope, dict(kwargs), compare_local=True, snapshot=snapshot
                )
            except (OSError, RuntimeError):
                _SHADOW_ADMISSION.release()
                self.report_unavailable()
                return result

            def finish(completed: Future[dict[str, Any]]) -> None:
                try:
                    if completed.cancelled() or completed.exception() is not None:
                        self.report_unavailable()
                finally:
                    _SHADOW_ADMISSION.release()

            future.add_done_callback(finish)
            return result
        if stage is InventoryReaderStage.DEFAULT_ON or self.selector.is_canary(scope):
            return self._read(
                scope, dict(kwargs), compare_local=stage is InventoryReaderStage.CANARY
            )
        return self.local.list_resources(scope, **kwargs)

    def _selected(self, scope: Scope) -> bool:
        return (
            self.selector.stage is InventoryReaderStage.DEFAULT_ON
            or self.selector.is_canary(scope)
        )

    def get_resource(self, scope: Scope, resource_id: str) -> dict[str, Any] | None:
        """Resolve an exact identity from SQL for selected scopes, else from legacy."""
        if self._selected(scope) and inventory_sql_asset_eligible(scope, resource_id):
            return self.product_provider().get_resource(scope, resource_id)
        return self.local.get_resource(scope, resource_id)

    def resolve_asset(self, scope: Scope, resource_id: str) -> InventoryAssetRead:
        """Select SQL for eligible canary identities; retain legacy elsewhere."""
        selected = (
            self.selector.stage is InventoryReaderStage.DEFAULT_ON
            or self.selector.is_canary(scope)
        )
        if selected and inventory_sql_asset_eligible(scope, resource_id):
            return self.product_provider().resolve_asset(scope, resource_id)
        return self.local.resolve_asset(scope, resource_id)

    def export_rows(self, scope: Scope) -> InventoryExportRead:
        """Pin exports to the generation the selected SQL pages report, else legacy's."""
        if self._selected(scope) and inventory_sql_page_eligible(
            scope, {"limit": 1, "offset": 0}
        ):
            return self.product_provider().export_rows(scope)
        return self.local.export_rows(scope)

    def list_all_resources(self, scope: Scope) -> dict[str, Any]:
        """Serve the complete listing from a bounded SQL scan for selected scopes."""
        if self._selected(scope) and inventory_sql_page_eligible(
            scope, {"limit": 1, "offset": 0}
        ):
            return self.product_provider().list_all_resources(scope)
        return self.local.list_all_resources(scope)

    def os_collection(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Use SQL for eligible unfiltered OS collections in selected stages."""
        selected = (
            self.selector.stage is InventoryReaderStage.DEFAULT_ON
            or self.selector.is_canary(scope)
        )
        if selected and inventory_sql_group_collection_eligible(scope, kwargs):
            return self.product_provider().os_collection(scope, **kwargs)
        return self.local.service.collection(scope, **kwargs)

    def paas_collection(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Use SQL for eligible unfiltered PaaS collections in selected stages."""
        selected = (
            self.selector.stage is InventoryReaderStage.DEFAULT_ON
            or self.selector.is_canary(scope)
        )
        if selected and inventory_sql_group_collection_eligible(scope, kwargs):
            return self.product_provider().paas_collection(scope, **kwargs)
        return self.local.service.paas_collection(scope, **kwargs)

    def os_detail(
        self, key: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Use SQL for eligible OS group details in selected stages."""
        selected = (
            self.selector.stage is InventoryReaderStage.DEFAULT_ON
            or self.selector.is_canary(scope)
        )
        options = {"offset": offset, "limit": limit}
        if selected and inventory_sql_os_detail_eligible(scope, key, options):
            return self.product_provider().os_detail(
                key, scope, offset=offset, limit=limit
            )
        return self.local.service.detail(key, scope, offset=offset, limit=limit)

    def software_detail(
        self, name: str, version: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Use SQL for eligible software detail in every mapping state."""
        selected = (
            self.selector.stage is InventoryReaderStage.DEFAULT_ON
            or self.selector.is_canary(scope)
        )
        options = {"offset": offset, "limit": limit}
        key = f"{name}|{version}"
        if selected and inventory_sql_os_detail_eligible(scope, key, options):
            return self.product_provider().software_detail(
                name, version, scope, offset=offset, limit=limit
            )
        return self.local.software_detail(name, version, scope, offset=offset, limit=limit)

    def paas_detail(
        self, key: str, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any] | None:
        """Use SQL for eligible PaaS group details in selected stages."""
        selected = (
            self.selector.stage is InventoryReaderStage.DEFAULT_ON
            or self.selector.is_canary(scope)
        )
        options = {"offset": offset, "limit": limit}
        if selected and inventory_sql_paas_detail_eligible(scope, key, options):
            return self.product_provider().paas_detail(
                key, scope, offset=offset, limit=limit
            )
        return self.local.service.paas_detail(key, scope, offset=offset, limit=limit)

    @property
    def eol_review(self) -> Any:
        """The operator-owned lifecycle catalog service shared by every reader."""
        return self.local.eol_review

    def os_lifecycle_group(self, key: str, scope: Scope) -> InventoryOsGroupRead | None:
        """Resolve a lifecycle target group from SQL for selected, representable scopes."""
        if self._selected(scope) and inventory_sql_os_detail_eligible(
            scope, key, {"offset": 0, "limit": 1}
        ):
            return self.product_provider().os_lifecycle_group(key, scope)
        return self.local.os_lifecycle_group(key, scope)

    def os_lifecycle_review(
        self, key: str, scope: Scope
    ) -> InventoryOsLifecycleRead | None:
        """Review lifecycle from the SQL group aggregate for selected, representable scopes."""
        if self._selected(scope) and inventory_sql_os_detail_eligible(
            scope, key, {"offset": 0, "limit": 1}
        ):
            return self.product_provider().os_lifecycle_review(key, scope)
        return self.local.os_lifecycle_review(key, scope)

    def narrative(self, scope: Scope) -> InventoryNarrativeRead:
        """Derive narrative aggregates from SQL groups for selected subscription scopes."""
        if self._selected(scope) and inventory_sql_page_eligible(
            scope, {"limit": 1, "offset": 0}
        ):
            return self.product_provider().narrative(scope)
        return self.local.narrative(scope)

    def evidence_observed_at(self, scope: Scope) -> str:
        """Cite the published generation's observation time for selected scopes.

        A timestamp is never data: when the product cannot be resolved the loaded
        projection's own observation time is cited instead of failing the route.
        """
        if self._selected(scope) and inventory_sql_page_eligible(
            scope, {"limit": 1, "offset": 0}
        ):
            try:
                return self.product_provider().evidence_observed_at(scope)
            except InventoryQueryUnavailableError:
                pass
        return self.local.evidence_observed_at(scope)

    def list_containment(self, scope: Scope) -> list[dict[str, Any]]:
        """Serve containment from SQL for selected subscription-only scopes."""
        if (
            self._selected(scope) and scope.is_satisfiable()
            and not (set(scope.dimensions) - {"subscription"})
        ):
            return self.product_provider().list_containment(scope)
        return self.local.list_containment(scope)
