"""Read-only content-addressed inventory resource payloads."""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from fabric.product_manifest import DomainProduct
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore
from storage.product_reads import BoundedProductDocuments, ProductReadError

from .models import resource_payload_hash

_SQL_STRING_BYTES = 8000
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class InventoryPayloadUnavailableError(ProductReadError):
    """A complete resource payload is absent, invalid or exceeds its byte budget."""


class InventoryPayloadStore:
    """Recover exact JSON strings; it never writes."""

    def __init__(
        self,
        product_root: Path | str,
        *,
        max_bytes: int = 4 * 1024 * 1024,
        cache_entries: int = 0,
        cache_bytes: int = 0,
    ) -> None:
        self._documents = BoundedProductDocuments(product_root, max_document_bytes=max_bytes)
        # Payloads are content-addressed and verified before insertion, so a
        # bounded LRU of them can never serve content that differs from its digest.
        self._cache_entries = cache_entries
        self._cache_bytes = cache_bytes
        self._cache: OrderedDict[str, tuple[str, str, int]] = OrderedDict()
        self._cached_bytes = 0
        self._lock = threading.Lock()

    def read(self, digest: str) -> tuple[str, str]:
        """Return both exact strings only after their content identity is verified."""
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise InventoryPayloadUnavailableError("Invalid inventory payload digest")
        if self._cache_entries > 0:
            with self._lock:
                hit = self._cache.get(digest)
                if hit is not None:
                    self._cache.move_to_end(digest)
                    return hit[0], hit[1]
        tags, payload = self._read_verified(digest)
        self._remember(digest, tags, payload)
        return tags, payload

    def _remember(self, digest: str, tags: str, payload: str) -> None:
        size = len(tags.encode("utf-8")) + len(payload.encode("utf-8"))
        if self._cache_entries <= 0 or size > self._cache_bytes:
            return
        with self._lock:
            if digest in self._cache:
                return
            self._cache[digest] = (tags, payload, size)
            self._cached_bytes += size
            while len(self._cache) > self._cache_entries or self._cached_bytes > self._cache_bytes:
                _, (_, _, evicted) = self._cache.popitem(last=False)
                self._cached_bytes -= evicted

    def _read_verified(self, digest: str) -> tuple[str, str]:
        try:
            snapshot = self._documents.read_snapshot(f"payloads/{digest}.json")
            if not snapshot.exists:
                raise InventoryPayloadUnavailableError("Inventory payload is missing")
            tags, payload = snapshot.payload.get("tags_json"), snapshot.payload.get(
                "provider_payload_json"
            )
            if not isinstance(tags, str) or not isinstance(payload, str):
                raise InventoryPayloadUnavailableError("Inventory payload is invalid")
            if resource_payload_hash(tags, payload) != digest:
                raise InventoryPayloadUnavailableError("Inventory payload integrity mismatch")
            return tags, payload
        except ProductReadError as exc:
            if isinstance(exc, InventoryPayloadUnavailableError):
                raise
            raise InventoryPayloadUnavailableError("Inventory payload is unavailable") from exc


class InventoryPayloadStager:
    """Stage new content-addressed payloads before a product becomes visible."""

    def __init__(self, product_root: Path | str) -> None:
        self._product_root = product_root
        self._reader = InventoryPayloadStore(product_root)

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
        writer = OneLakeDocumentStore(self._product_root)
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
            try:
                writer.create_only(
                    f"payloads/{digest}.json",
                    {"tags_json": tags, "provider_payload_json": payload},
                )
            except DocumentConflictError:
                pass
            if lease_guard is not None:
                lease_guard()
            if self._reader.read(digest) != (tags, payload):
                raise InventoryPayloadUnavailableError("Inventory payload content mismatch")
