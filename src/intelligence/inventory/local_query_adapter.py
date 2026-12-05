"""Explicit bounded local inventory fallback for tests and rollback."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from api.scope import Scope

from .service import InventoryService, InventorySnapshot

if TYPE_CHECKING:
    from .query_adapter import InventoryResourcePage, InventoryScanBatch


class InventoryFallbackIncompleteError(RuntimeError):
    """Local source coverage exceeds the configured fallback limit."""


def _identity_part(value: Any) -> str:
    text = str(value or "")
    return text.lower() if text.isascii() and text.isprintable() else text


@dataclass(frozen=True)
class BoundedLocalInventoryQueryAdapter:
    """Query an in-memory service only when its scoped result is complete.

    The cap bounds accepted results, not the service's internal materialization.
    """

    service: InventoryService
    max_rows: int
    _pinned_snapshot: InventorySnapshot | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if type(self.max_rows) is not int or self.max_rows < 1:
            raise ValueError("local inventory limit must be a positive integer")

    def pin_generation(self) -> BoundedLocalInventoryQueryAdapter:
        """Bind subsequent reads to the current identified source snapshot."""
        snapshot = self.service.snapshot
        if self._pinned_snapshot is not None and snapshot is not self._pinned_snapshot:
            raise InventoryFallbackIncompleteError("local inventory snapshot changed")
        if not snapshot.generation_id.strip():
            raise InventoryFallbackIncompleteError("local inventory generation is unavailable")
        return replace(self, _pinned_snapshot=snapshot)

    def source_generation(self) -> str:
        """Return the identity of the still-pinned verified source snapshot."""
        snapshot = self._pinned_snapshot
        if snapshot is None or self.service.snapshot is not snapshot:
            raise InventoryFallbackIncompleteError("local inventory snapshot is not pinned")
        if self.service._verified_source_snapshot is not snapshot:
            raise InventoryFallbackIncompleteError("local inventory source is not verified")
        return snapshot.generation_id

    def _all(
        self, scope: Scope, *, scan: bool = False
    ) -> tuple[list[dict[str, Any]], dict[str, Any], InventorySnapshot]:
        if not isinstance(scope, Scope):
            raise TypeError("local inventory queries require a server-derived Scope")
        snapshot = self.service.snapshot
        if self._pinned_snapshot is not None and snapshot is not self._pinned_snapshot:
            raise InventoryFallbackIncompleteError("local inventory snapshot changed")
        physical_limit = self.max_rows * 2
        result = self.service.resources(scope, offset=0, limit=physical_limit + 1)
        if self.service.snapshot is not snapshot:
            raise InventoryFallbackIncompleteError("local inventory snapshot changed during read")
        total = result["total"]
        rows = result["data"]["resources"]
        if (
            type(total) is not int
            or total < 0
            or total > physical_limit
            or len(rows) != total
        ):
            raise InventoryFallbackIncompleteError(
                "local inventory fallback cannot establish complete scoped coverage"
            )
        os_identities = {
            (_identity_part(row.get("subscription_id")), _identity_part(row.get("resource_id")))
            for row in rows
            if "tenant_id" not in row and row.get("family") == "os"
        }
        vm_types = {"microsoft.compute/virtualmachines", "microsoft.hybridcompute/machines"}
        resource_identities = {
            (_identity_part(row.get("subscription_id")), _identity_part(row.get("resource_id")))
            for row in rows if "tenant_id" in row
        }
        canonical = [
            row
            for row in rows
            if not (
                (("tenant_id" not in row and scan) or (
                    "tenant_id" in row and not scan
                    and _identity_part(row.get("resource_type")) in vm_types
                ))
                and (
                    _identity_part(row.get("subscription_id")),
                    _identity_part(row.get("resource_id")),
                )
                in (resource_identities if scan else os_identities)
            )
        ]
        if len(canonical) > self.max_rows:
            raise InventoryFallbackIncompleteError(
                "local inventory fallback cannot establish complete scoped coverage"
            )
        if scan:
            resources = {
                (_identity_part(row.subscription_id), _identity_part(row.resource_id)):
                row.to_scan_dict()
                for row in self.service._scoped_resources(scope)
            }
            canonical = [
                resources.get(
                    (_identity_part(row.get("subscription_id")), _identity_part(row.get("resource_id"))),
                    row,
                )
                for row in canonical
            ]
            if self.service.snapshot is not snapshot:
                raise InventoryFallbackIncompleteError("local inventory snapshot changed during read")
        return canonical, result, snapshot

    def list_resources(
        self,
        scope: Scope,
        *,
        family: str | None = None,
        resource_type: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> InventoryResourcePage:
        """Return a complete, explicitly bounded local result."""
        from .query_adapter import InventoryResourcePage

        if type(offset) is not int or offset < 0:
            raise ValueError("offset must be a nonnegative integer")
        if type(limit) is not int or not 1 <= limit <= 10_000:
            raise ValueError("limit must be between 1 and 10000")
        if family is not None and not isinstance(family, str):
            raise TypeError("family must be a string")
        if resource_type is not None and not isinstance(resource_type, str):
            raise TypeError("resource_type must be a string")
        rows, result, snapshot = self._all(scope)
        if family:
            rows = [row for row in rows if row.get("family") == family]
        if resource_type:
            wanted = resource_type.casefold()
            rows = [
                row for row in rows
                if str(row.get("resource_type") or "").casefold() == wanted
            ]
        rows.sort(key=lambda row: (str(row.get("family") or ""), str(row.get("resource_id") or "")))
        return InventoryResourcePage(
            resources=rows[offset : offset + limit],
            total=len(rows),
            generation_id=snapshot.generation_id or "local",
            has_more=offset + limit < len(rows),
            family_availability=result["data"]["family_availability"],
            warnings=tuple(result["warnings"]),
        )

    def get_resource(self, scope: Scope, resource_id: str) -> dict[str, Any] | None:
        """Return an exact scoped local match without truncating the search."""
        if not isinstance(scope, Scope):
            raise TypeError("local inventory queries require a server-derived Scope")
        if not isinstance(resource_id, str):
            raise TypeError("resource_id must be a string")
        wanted = str(resource_id or "").casefold()
        if not wanted:
            return None
        rows, _result, _snapshot = self._all(scope)
        return next(
            (dict(row) for row in rows if str(row.get("resource_id") or "").casefold() == wanted),
            None,
        )

    def scan_resources(
        self, scope: Scope, *, batch_size: int = 500
    ) -> Iterator[InventoryScanBatch]:
        """Yield provider-backed rows, or bare OS rows when no provider row exists."""
        from .query_adapter import InventoryScanBatch

        if type(batch_size) is not int or not 1 <= batch_size <= 512:
            raise ValueError("batch_size must be between 1 and 512")
        rows, _result, snapshot = self._all(scope, scan=True)
        generation = snapshot.generation_id or "local"
        total = len(rows)

        def batches() -> Iterator[InventoryScanBatch]:
            if not rows:
                if self.service.snapshot is not snapshot:
                    raise InventoryFallbackIncompleteError("local inventory snapshot changed during scan")
                yield InventoryScanBatch([], generation, total, True)
                return
            for offset in range(0, total, batch_size):
                if self.service.snapshot is not snapshot:
                    raise InventoryFallbackIncompleteError("local inventory snapshot changed during scan")
                yield InventoryScanBatch(
                    rows[offset : offset + batch_size],
                    generation,
                    total,
                    offset + batch_size >= total,
                )

        return batches()

    def list_containment(self, scope: Scope) -> list[dict[str, Any]]:
        """Derive containment only after verifying complete scoped coverage."""
        from .query_adapter import _containment_rows

        rows, _result, _snapshot = self._all(scope)
        return _containment_rows(iter(rows))
