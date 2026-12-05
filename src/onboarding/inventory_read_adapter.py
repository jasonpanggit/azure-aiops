"""Pure translation layer: InventoryReadPort output -> Normalizer input rows.

This adapter is additive only (Phase 8 D-08): it does not remove or modify
`queries.py`'s existing ARG specs. It exists to prove that AIOps's existing
normalizers (`normalize.py`, `network_normalize.py`) can be fed identity data
sourced from the inventory read port instead of a direct ARG query, producing
byte-identical `NormalizedGraph` output (ROADMAP success criterion 3).

The translation must not re-derive or drop any nested property: the full
`provider_payload` (Phase 7 D-08) is passed through unchanged as the row's
``properties`` field, exactly as ``Normalizer.normalize()`` already expects
from a raw ARG ``resources``/``resource_containers`` payload
(`queries.py` projection: id, name, type, tenantId, subscriptionId,
resourceGroup, location, tags, properties).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from intelligence.inventory.query_adapter import (
    InventoryQueryUnavailableError,
    InventoryScanBatch,
)


class InventoryReadAdapter:
    """Translates `InventoryReadPort` containment/resource rows back into the
    exact `resources`/`resource_containers` row shape `Normalizer.normalize()`
    already consumes."""

    @staticmethod
    def to_arg_rows(
        containment_rows: list[dict[str, Any]],
        resource_rows: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        return {
            "resource_containers": _containment_to_arg_rows(containment_rows),
            "resources": _resources_to_arg_rows(resource_rows),
        }

    @staticmethod
    def from_output_dir(output_dir: str) -> InventoryReadAdapter:
        """Compatibility factory for the legacy local query seam.

        The adapter owns the old graph-shaped storage translation. Consumers
        still receive an InventoryReadPort and never open a dataset themselves.
        When only a legacy graph exists, reads enforce scope on its stored
        attributes before projecting identity; missing constrained attributes
        do not match.
        """
        from intelligence.inventory.service import InventoryService
        from storage.datasets import DatasetStore

        service = InventoryService.from_store(DatasetStore(output_dir))
        if service is not None:
            from intelligence.inventory.read_port import InventoryReadPort

            return InventoryReadAdapter(InventoryReadPort(service), output_dir)
        return InventoryReadAdapter(None, output_dir, legacy=True)

    def __init__(
        self,
        port: Any | None = None,
        output_dir: str | None = None,
        legacy: bool = False,
    ) -> None:
        self.port = port
        self.output_dir = output_dir
        self.legacy = legacy

    def resources(self, scope: Any) -> list[dict[str, Any]]:
        """Return every identity from one immutable scoped read-port snapshot.

        Capture once rather than repeatedly project/sort the full snapshot for
        every page. Reject incomplete results instead of silently truncating.
        """
        from api.scope import scope_attributes

        if scope is None or not hasattr(scope, "matches") or not hasattr(scope, "to_dict"):
            raise TypeError("InventoryReadAdapter requires a server-derived effective scope")
        if self.port is None:
            if not self.legacy or not self.output_dir:
                return []
            rows = self._legacy_rows("VirtualMachine") + self._legacy_rows("ArcServer")
            return [
                {
                    "family": "os",
                    "resource_id": row.get("id"),
                    "resource_name": row.get("name"),
                    "resource_type": row.get("resourceType") or row.get("type"),
                    "subscription_id": row.get("subscriptionId"),
                    "resource_group": row.get("resourceGroup"),
                    "environment": row.get("environment", ""),
                    "source_type": "arc" if "hybridcompute" in str(row.get("resourceType") or row.get("type", "")).casefold() else "azure_vm",
                    "os_name": row.get("osName", ""),
                    "os_version": row.get("osVersion", ""),
                    "observed_at": row.get("lastObservedTimestamp", ""),
                }
                for row in rows
                if scope.matches(scope_attributes(row))
            ]
        if not callable(getattr(self.port, "scan_resources", None)):
            snapshot = self.port.list_resources(scope, limit=None)
            total = snapshot.get("total")
            if type(total) is not int or total < 0:
                raise RuntimeError("Inventory identity snapshot requires a nonnegative exact total")
            rows = snapshot.get("resources")
            if not isinstance(rows, list) or len(rows) != total:
                raise RuntimeError("Inventory identity snapshot is incomplete")
            identities: set[str] = set()
            for row in rows:
                identity = str(row.get("resource_id") or "").casefold()
                if not identity or identity in identities:
                    raise RuntimeError(
                        "Inventory identity snapshot contains a missing or duplicate identity"
                    )
                identities.add(identity)
            return list(rows)
        return [row for batch in self.iter_resources(scope) for row in batch]

    def iter_resources(
        self, scope: Any, *, batch_size: int = 500
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield validated batches from a complete, single-generation scan.

        Callers must exhaust the iterator before using any rows as complete.
        """
        for batch in self.iter_scan_batches(scope, batch_size=batch_size):
            yield batch.resources

    def iter_scan_batches(
        self, scope: Any, *, batch_size: int = 500
    ) -> Iterator[InventoryScanBatch]:
        """Yield validated batches, including their captured generation and total."""
        if self.port is None:
            raise InventoryQueryUnavailableError("inventory scan is unavailable")
        if type(batch_size) is not int or not 1 <= batch_size <= 512:
            raise ValueError("batch_size must be between 1 and 512")
        generation: str | None = None
        total: int | None = None
        count = 0
        complete = False
        identities: set[str] = set()
        for batch in self.port.scan_resources(scope, batch_size=batch_size):
            if complete:
                raise InventoryQueryUnavailableError("inventory scan continued after completion")
            if not isinstance(batch.generation_id, str) or not batch.generation_id.strip():
                raise InventoryQueryUnavailableError("inventory scan generation is invalid")
            if generation is None:
                generation = batch.generation_id
            elif batch.generation_id != generation:
                raise InventoryQueryUnavailableError("inventory scan generation changed")
            if type(batch.total) is not int or batch.total < 0:
                raise InventoryQueryUnavailableError("inventory scan total is invalid")
            if total is None:
                total = batch.total
            elif batch.total != total:
                raise InventoryQueryUnavailableError("inventory scan total changed")
            if type(batch.complete) is not bool or not isinstance(batch.resources, list):
                raise InventoryQueryUnavailableError("inventory scan batch is invalid")
            if len(batch.resources) > batch_size or (not batch.resources and not batch.complete):
                raise InventoryQueryUnavailableError("inventory scan batch did not progress")
            count += len(batch.resources)
            if count > total or (batch.complete and count != total):
                raise InventoryQueryUnavailableError("inventory scan count is inconsistent")
            for row in batch.resources:
                if not isinstance(row, dict):
                    raise InventoryQueryUnavailableError("inventory scan resource is invalid")
                resource_id = row.get("resource_id")
                if not isinstance(resource_id, str) or not resource_id.strip():
                    raise InventoryQueryUnavailableError("inventory scan identity is invalid")
                identity = resource_id.strip().casefold()
                if identity in identities:
                    raise InventoryQueryUnavailableError("inventory scan contains duplicate identities")
                identities.add(identity)
            complete = batch.complete
            yield batch
        if not complete:
            raise InventoryQueryUnavailableError("inventory scan ended before completion")

    @staticmethod
    def containment_from_resources(resource_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Derive the existing containment projection from the scanned snapshot."""
        containment: dict[str, dict[str, Any]] = {}
        for row in resource_rows:
            subscription_id = str(row.get("subscription_id") or "").strip()
            resource_group = str(row.get("resource_group") or "").strip()
            if not subscription_id:
                continue
            subscription_key = f"/subscriptions/{subscription_id}".casefold()
            containment.setdefault(
                subscription_key,
                {
                    "id": subscription_key,
                    "kind": "subscription",
                    "parent_id": None,
                    "subscription_id": subscription_id,
                },
            )
            if resource_group:
                group_key = f"{subscription_key}/resourcegroups/{resource_group}".casefold()
                containment.setdefault(
                    group_key,
                    {
                        "id": group_key,
                        "kind": "resource_group",
                        "parent_id": subscription_key,
                        "subscription_id": subscription_id,
                        "resource_group": resource_group,
                    },
                )
        return sorted(containment.values(), key=lambda item: item["id"])

    def patch_assessments(self) -> list[dict[str, Any]]:
        """Read patch-domain rows for the compatibility query projection.

        Patch assessments are deliberately not exposed by InventoryReadPort:
        they are joined to identity rows by resource ID in the consumer.
        """
        if not self.output_dir:
            return []
        return self._legacy_rows("PatchAssessment")

    def recommendations(self) -> list[dict[str, Any]]:
        if not self.output_dir:
            return []
        return self._legacy_rows("AdvisorRecommendation")

    def _legacy_rows(self, entity: str) -> list[dict[str, Any]]:
        """Read only the compatibility graph projection with path checks."""
        import json
        from pathlib import Path

        root = Path(self.output_dir).expanduser().resolve()
        current = root / "current"
        resolved_root = current.resolve(strict=True)
        try:
            resolved_root.relative_to(root)
        except ValueError as exc:
            raise ValueError(
                f"Current dataset pointer resolves outside configured data root: {current}"
            ) from exc
        path = (current / "entities" / entity).with_suffix(".jsonl")
        if not path.exists():
            return []
        resolved = path.resolve(strict=True)
        try:
            resolved.relative_to(resolved_root)
        except ValueError as exc:
            raise ValueError(f"Dataset path resolves outside configured data root: {path}") from exc
        if not resolved.is_file():
            raise ValueError(f"Dataset path is not a regular file: {path}")
        return [json.loads(line) for line in resolved.read_text().splitlines() if line.strip()]


def _containment_to_arg_rows(containment_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in containment_rows:
        kind = row.get("kind")
        subscription_id = str(row.get("subscription_id") or "")
        if kind == "subscription":
            rows.append(
                {
                    "id": f"/subscriptions/{subscription_id}",
                    "name": subscription_id,
                    "type": "microsoft.resources/subscriptions",
                    "tenantId": "",
                    "subscriptionId": subscription_id,
                    "resourceGroup": "",
                    "location": "",
                    "tags": {},
                    "properties": {},
                }
            )
        elif kind == "resource_group":
            resource_group = str(row.get("resource_group") or "")
            rows.append(
                {
                    "id": f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}",
                    "name": resource_group,
                    "type": "microsoft.resources/subscriptions/resourcegroups",
                    "tenantId": "",
                    "subscriptionId": subscription_id,
                    "resourceGroup": resource_group,
                    "location": "",
                    "tags": {},
                    "properties": {},
                }
            )
    return rows


def _resources_to_arg_rows(resource_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in resource_rows:
        rows.append(
            {
                "id": row.get("resource_id") or "",
                "name": row.get("resource_name") or "",
                "type": row.get("resource_type") or "",
                "tenantId": row.get("tenant_id") or "",
                "subscriptionId": row.get("subscription_id") or "",
                "resourceGroup": row.get("resource_group") or "",
                "location": row.get("location") or "",
                "tags": row.get("tags", {}),
                # Full raw provider payload, passed through unchanged. This is
                # the lossless-properties proof (Pitfall 1 / INV-11): nothing
                # nested (delegations, serviceEndpoints, etc.) is re-derived
                # or dropped en route.
                "properties": row.get("properties", {}),
            }
        )
    return rows


__all__ = ["InventoryReadAdapter"]
