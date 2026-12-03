"""Storage backends for :class:`~onboarding.registry.ConnectionRegistry`.

The registry itself only knows how to read/write a single JSON payload with
an optimistic-concurrency revision counter. This module supplies two
interchangeable backends for that payload:

- :class:`FileRegistryStore` -- a single JSON file under
  ``$AIOPS_HOME/state/subscription_connections.json``. Used when
  ``AIOPS_HOME`` is a local path (development).
- :class:`OneLakeRegistryStore` -- persists the same JSON payload as a
  document in OneLake, guarded by the same revision counter
  (compare-and-swap). This is the production backend whenever
  ``AIOPS_HOME`` points at OneLake, since it survives container
  restarts/redeploys without requiring a mounted volume or a separate
  database.

Both backends support legacy revision-checked writes as well as writes
conditionally bound to the exact snapshot read by the registry.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from storage.fs import is_onelake_uri
from storage.onelake_documents import (
    DocumentConflictError,
    DocumentSnapshot,
    OneLakeDocumentStore,
)

REGISTRY_DOCUMENT = "state/subscription_connections.json"


class RegistryStore(Protocol):
    """Backend contract used by :class:`ConnectionRegistry`."""

    @property
    def snapshot_location(self) -> str: ...

    def read(self) -> dict[str, Any]: ...

    def read_or_raise(self) -> dict[str, Any]: ...

    def read_snapshot(self) -> DocumentSnapshot: ...

    def write(
        self,
        payload: dict[str, Any],
        *,
        expected_revision: int,
        snapshot: DocumentSnapshot | None = None,
    ) -> None: ...


class RegistryStoreConflictError(RuntimeError):
    """Raised when a registry revision or storage snapshot changed."""


def _read_snapshot(documents: OneLakeDocumentStore) -> DocumentSnapshot:
    try:
        return documents.read_snapshot(REGISTRY_DOCUMENT)
    except DocumentConflictError as exc:
        raise RegistryStoreConflictError(
            "Registry revision or snapshot changed; reload and retry"
        ) from exc
    except ValueError as exc:
        if isinstance(exc.__cause__, json.JSONDecodeError):
            raise exc.__cause__ from exc
        raise


def _write(
    documents: OneLakeDocumentStore,
    payload: dict[str, Any],
    *,
    expected_revision: int,
    snapshot: DocumentSnapshot | None,
) -> None:
    try:
        if snapshot is None:
            documents.write(
                REGISTRY_DOCUMENT, payload, expected_revision=expected_revision
            )
        elif int(snapshot.payload.get("revision") or 0) != expected_revision:
            raise RegistryStoreConflictError(
                "Registry revision or snapshot changed; reload and retry"
            )
        elif snapshot.etag is None:
            documents.create_only(REGISTRY_DOCUMENT, payload)
        else:
            documents.replace_if_match(
                REGISTRY_DOCUMENT, payload, expected_etag=snapshot.etag
            )
    except DocumentConflictError as exc:
        raise RegistryStoreConflictError(
            "Registry revision or snapshot changed; reload and retry"
        ) from exc


class FileRegistryStore:
    """JSON-file backed store (default for local development)."""

    def __init__(self, root: str) -> None:
        self.root = Path(root).expanduser().resolve()
        self.path = self.root / "state" / "subscription_connections.json"
        self.documents = OneLakeDocumentStore(self.root)

    @property
    def snapshot_location(self) -> str:
        """Return the document root used to bind registry snapshots."""
        return self.documents.root

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            payload = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def read_or_raise(self) -> dict[str, Any]:
        """Return the registry while distinguishing missing from unreadable data."""
        try:
            payload = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        if not isinstance(payload, dict):
            raise TypeError("Registry document must contain a JSON object")
        return payload

    def read_snapshot(self) -> DocumentSnapshot:
        """Return the registry together with its exact storage version."""
        return _read_snapshot(self.documents)

    def write(
        self,
        payload: dict[str, Any],
        *,
        expected_revision: int,
        snapshot: DocumentSnapshot | None = None,
    ) -> None:
        _write(
            self.documents, payload, expected_revision=expected_revision, snapshot=snapshot
        )


class OneLakeRegistryStore:
    """OneLake-backed store for one conditionally updated JSON document.

    Snapshot-bound writes use the original ETag; direct legacy calls may still
    use the document store's revision-based compare-and-swap.
    """

    def __init__(self, root: str) -> None:
        self.documents = OneLakeDocumentStore(root)

    @property
    def snapshot_location(self) -> str:
        """Return the document root used to bind registry snapshots."""
        return self.documents.root

    def read(self) -> dict[str, Any]:
        return self.documents.read(REGISTRY_DOCUMENT)

    def read_or_raise(self) -> dict[str, Any]:
        """Return the registry while distinguishing missing from unreadable data."""
        return self.documents.read_or_raise(REGISTRY_DOCUMENT)

    def read_snapshot(self) -> DocumentSnapshot:
        """Return the registry together with its exact storage version."""
        return _read_snapshot(self.documents)

    def write(
        self,
        payload: dict[str, Any],
        *,
        expected_revision: int,
        snapshot: DocumentSnapshot | None = None,
    ) -> None:
        _write(
            self.documents, payload, expected_revision=expected_revision, snapshot=snapshot
        )


def default_store(root: Path | str) -> RegistryStore:
    """Pick the backend based on the shape of ``root``.

    A OneLake URI selects the OneLake document store; a plain path keeps the
    file-based store, so local development works with zero configuration.
    """
    if is_onelake_uri(root):
        return OneLakeRegistryStore(str(root))
    return FileRegistryStore(str(root))


__all__ = [
    "REGISTRY_DOCUMENT",
    "FileRegistryStore",
    "OneLakeRegistryStore",
    "RegistryStore",
    "RegistryStoreConflictError",
    "default_store",
]
