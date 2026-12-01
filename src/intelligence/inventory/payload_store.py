"""Read-only content-addressed inventory resource payloads."""

from __future__ import annotations

import re
from pathlib import Path

from storage.product_reads import BoundedProductDocuments, ProductReadError

from .models import resource_payload_hash

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class InventoryPayloadUnavailableError(ProductReadError):
    """A complete resource payload is absent, invalid or exceeds its byte budget."""


class InventoryPayloadStore:
    """Recover exact JSON strings without staging or changing product content."""

    def __init__(self, product_root: Path | str, *, max_bytes: int = 4 * 1024 * 1024) -> None:
        self._documents = BoundedProductDocuments(product_root, max_document_bytes=max_bytes)

    def read(self, digest: str) -> tuple[str, str]:
        """Return both exact strings only after their content identity is verified."""
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise InventoryPayloadUnavailableError("Invalid inventory payload digest")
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
