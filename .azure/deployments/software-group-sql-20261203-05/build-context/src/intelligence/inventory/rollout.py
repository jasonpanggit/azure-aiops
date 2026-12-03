"""Server-owned inventory reader rollout selection."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from typing import Any

from api.scope import Scope

from .query_adapter import (
    InventoryQueryUnavailableError,
    InventoryScanBatch,
    InventoryShadowReport,
)
from .read_port import InventoryReadPort
from .service import InventoryService

_SHADOW_ADMISSION = threading.Lock()


@cache
def _shadow_executor() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="inventory-shadow")


class InventoryReaderStage(StrEnum):
    """Stages for independently selecting the inventory query reader."""

    DEFAULT_OFF = "default-off"
    SHADOW = "shadow"
    CANARY = "canary"
    DEFAULT_ON = "default-on"


@dataclass(frozen=True)
class InventoryReaderSelector:
    """Select a reader using only deployment-owned canary subscriptions."""

    stage: InventoryReaderStage
    canary_subscriptions: frozenset[str] = frozenset()

    def is_canary(self, scope: Scope) -> bool:
        """Return whether the entire effective scope is in the canary."""
        subscriptions = scope.values("subscription")
        return (
            self.stage is InventoryReaderStage.CANARY
            and scope.is_satisfiable()
            and bool(subscriptions)
            and subscriptions <= self.canary_subscriptions
        )


def select_inventory_reader(
    selector: InventoryReaderSelector,
    scope: Scope,
    local: InventoryReadPort,
    compare: Callable[[Scope], tuple[InventoryReadPort | None, InventoryShadowReport]],
    report_unavailable: Callable[[], None],
) -> InventoryReadPort:
    """Keep local authority in shadow and require matching proof for canary."""
    if not isinstance(scope, Scope):
        raise TypeError("inventory rollout requires a server-derived Scope")
    if selector.stage is InventoryReaderStage.SHADOW:
        if not _SHADOW_ADMISSION.acquire(blocking=False):
            report_unavailable()
            return local
        captured_scope = Scope.from_mapping(scope.to_dict())
        try:
            future = _shadow_executor().submit(compare, captured_scope)
        except (OSError, RuntimeError):
            _SHADOW_ADMISSION.release()
            report_unavailable()
            return local

        def finish(result: Future) -> None:
            try:
                if result.cancelled() or result.exception() is not None:
                    report_unavailable()
            finally:
                _SHADOW_ADMISSION.release()

        future.add_done_callback(finish)
        return local
    if selector.stage is InventoryReaderStage.DEFAULT_ON:
        raise InventoryQueryUnavailableError("Default-on requires the product reader")
    if selector.is_canary(scope):
        candidate, report = compare(scope)
        if candidate is None or report.blocks_cutover:
            raise InventoryQueryUnavailableError("Inventory canary comparison is unavailable or mismatched")
        return candidate
    return local


@dataclass(frozen=True)
class StagedInventoryReadPort:
    """Apply shadow/canary selection without changing the existing read envelope."""

    selector: InventoryReaderSelector
    local: InventoryReadPort
    compare: Callable[[Scope], tuple[InventoryReadPort | None, InventoryShadowReport]]
    report_unavailable: Callable[[], None]

    def list_resources(self, scope: Scope, **kwargs: Any) -> dict[str, Any]:
        """Read a scoped page from the selected reader."""
        return select_inventory_reader(
            self.selector, scope, self.local, self.compare, self.report_unavailable
        ).list_resources(scope, **kwargs)

    def software_collection(
        self, scope: Scope, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        """Use SQL for eligible canary scopes only after exact legacy parity."""
        if self.selector.stage is InventoryReaderStage.DEFAULT_ON:
            return select_inventory_reader(
                self.selector, scope, self.local, self.compare, self.report_unavailable
            ).software_collection(scope, offset=offset, limit=limit)

        service = self.local.service
        if (
            not self.selector.is_canary(scope)
            or set(scope.dimensions) - {"subscription"}
            or not isinstance(service, InventoryService)
        ):
            return self.local.software_collection(scope, offset=offset, limit=limit)

        has_visible_mappings = getattr(service, "has_visible_software_mappings", None)
        if callable(has_visible_mappings):
            mappings_visible = has_visible_mappings(scope)
        else:
            mappings_visible = service.mapping_collection(scope, offset=0, limit=1)["total"] > 0
        if mappings_visible:
            return self.local.software_collection(scope, offset=offset, limit=limit)

        selected = select_inventory_reader(
            self.selector, scope, self.local, self.compare, self.report_unavailable
        )
        if selected is self.local:
            return self.local.software_collection(scope, offset=offset, limit=limit)

        legacy = self.local.software_collection(scope, offset=offset, limit=limit)
        product = selected.software_collection(scope, offset=offset, limit=limit)
        legacy_data = legacy["data"]
        product_data = product["data"]
        if any(
            (
                product["total"] != legacy["total"],
                product_data["groups"] != legacy_data["groups"],
                product_data["source_status"] != legacy_data["source_status"],
                product_data["query_version"] != legacy_data["query_version"],
                product_data["observed_at"] != legacy_data["observed_at"],
                product_data["generation_id"] != legacy_data["generation_id"],
                product_data["requested_scope"] != legacy_data["requested_scope"],
            )
        ):
            raise InventoryQueryUnavailableError(
                "Inventory software canary comparison is unavailable or mismatched"
            )
        product["evidence"] = legacy["evidence"]
        product["warnings"] = legacy["warnings"]
        return product

    def get_resource(self, scope: Scope, resource_id: str) -> dict[str, Any] | None:
        """Read a scoped identity from the selected reader."""
        return select_inventory_reader(
            self.selector, scope, self.local, self.compare, self.report_unavailable
        ).get_resource(scope, resource_id)

    def scan_resources(self, scope: Scope, *, batch_size: int = 500) -> Iterator[InventoryScanBatch]:
        """Scan from one reader selected before iteration starts."""
        return select_inventory_reader(
            self.selector, scope, self.local, self.compare, self.report_unavailable
        ).scan_resources(scope, batch_size=batch_size)

    def list_containment(self, scope: Scope) -> list[dict[str, Any]]:
        """Read scoped containment from the selected reader."""
        return select_inventory_reader(
            self.selector, scope, self.local, self.compare, self.report_unavailable
        ).list_containment(scope)
