"""Content-addressed inventory payloads for SQL endpoints with short strings."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from fabric.product_manifest import DomainProduct
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore

from .models import resource_payload_hash

_SQL_STRING_BYTES = 8000
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class InventoryPayloadUnavailableError(RuntimeError):
    """A complete resource payload is not available or does not match its digest."""


class InventoryPayloadStore:
    """Store large resource JSON strings under their content-derived identities."""

    def __init__(self, product_root: Path | str) -> None:
        self._documents = OneLakeDocumentStore(product_root)

    @staticmethod
    def _name(digest: str) -> str:
        if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
            raise InventoryPayloadUnavailableError("Invalid inventory payload digest")
        return f"payloads/{digest}.json"

    def read(self, digest: str) -> tuple[str, str]:
        """Return the exact JSON strings after checking their content identity."""
        snapshot = self._documents.read_snapshot(self._name(digest))
        if not snapshot.exists:
            raise InventoryPayloadUnavailableError("Inventory payload is missing")
        tags = snapshot.payload.get("tags_json")
        payload = snapshot.payload.get("provider_payload_json")
        try:
            actual = resource_payload_hash(tags, payload)
        except TypeError as exc:
            raise InventoryPayloadUnavailableError("Inventory payload is invalid") from exc
        if actual != digest:
            raise InventoryPayloadUnavailableError("Inventory payload integrity mismatch")
        return tags, payload

    def stage(
        self,
        product: DomainProduct,
        *,
        lease_guard: Callable[[], None] | None = None,
    ) -> None:
        """Persist large payloads before a product can become visible."""
        tables = [
            table for table in product.tables
            if table.logical_name == "inventory/resource_observations"
        ]
        if len(tables) != 1:
            raise InventoryPayloadUnavailableError("Inventory resource table is missing")
        for row in tables[0].rows():
            if lease_guard is not None:
                lease_guard()
            tags, payload = row.get("tags_json"), row.get("provider_payload_json")
            try:
                digest = resource_payload_hash(tags, payload)
            except TypeError as exc:
                raise InventoryPayloadUnavailableError("Inventory payload is invalid") from exc
            if digest != row.get("resource_payload_hash"):
                raise InventoryPayloadUnavailableError("Inventory payload integrity mismatch")
            if max(len(tags.encode("utf-8")), len(payload.encode("utf-8"))) <= _SQL_STRING_BYTES:
                continue
            name = self._name(digest)
            body = {"tags_json": tags, "provider_payload_json": payload}
            try:
                self._documents.create_only(name, body)
            except DocumentConflictError:
                pass
            if lease_guard is not None:
                lease_guard()
            if self.read(digest) != (tags, payload):
                raise InventoryPayloadUnavailableError("Inventory payload content mismatch")
