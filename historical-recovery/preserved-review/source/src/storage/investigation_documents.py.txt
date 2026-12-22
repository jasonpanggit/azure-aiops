"""Atomic document operations isolated to investigation continuity."""

from __future__ import annotations

import json
from typing import Any

from storage.atomic_documents import (
    _create_remote_bytes_atomic,
    _replace_remote_bytes_atomic,
)
from storage.document_errors import DocumentConflictError, is_missing_onelake_path
from storage.onelake_documents import DocumentSnapshot, OneLakeDocumentStore

try:  # pragma: no cover - azure-core is always installed alongside adlfs
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError
except ImportError:  # pragma: no cover - local-disk-only environments
    MatchConditions = None  # type: ignore[assignment,misc]
    ResourceModifiedError = ()  # type: ignore[assignment]
    ResourceNotFoundError = ()  # type: ignore[assignment]


class AtomicInvestigationDocuments:
    """Provide atomic OneLake continuity without changing other document writers."""

    def __init__(self, base: OneLakeDocumentStore) -> None:
        self._base = base

    def read(self, name: str) -> dict[str, Any]:
        """Read a continuity document without treating storage failures as absence."""
        return self.read_or_raise(name)

    def read_or_raise(self, name: str) -> dict[str, Any]:
        """Read one complete revision, or return an empty object for a missing path."""
        if not self._base.is_remote:
            return self._base.read_or_raise(name)
        with self._base._lock:
            file = self._base._client().get_file_client(self._base._path(name))
            etag = None
            try:
                etag = str(file.get_file_properties().etag)
                body = file.download_file(
                    etag=etag, match_condition=MatchConditions.IfNotModified
                ).readall()
            except ResourceNotFoundError as exc:
                if not is_missing_onelake_path(exc):
                    raise
                if etag is not None:
                    raise DocumentConflictError(
                        f"Document {name} changed while it was read; reload and retry"
                    ) from exc
                return {}
            except ResourceModifiedError as exc:
                raise DocumentConflictError(
                    f"Document {name} changed while it was read; reload and retry"
                ) from exc
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise TypeError(f"Document {name} must contain a JSON object")
            return payload

    def create_only(self, name: str, payload: dict[str, Any]) -> DocumentSnapshot:
        """Publish a complete document only when its destination is absent."""
        if not self._base.is_remote:
            return self._base.create_only(name, payload)
        body = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()
        with self._base._lock:
            etag = _create_remote_bytes_atomic(
                self._base._client(), self._base._path(name), body, name=name
            )
        return DocumentSnapshot(payload=dict(payload), etag=etag)

    def write(self, name: str, payload: dict[str, Any], *, expected_revision: int) -> None:
        """Replace only the exact stored predecessor with the expected revision."""
        if not self._base.is_remote:
            self._base.write(name, payload, expected_revision=expected_revision)
            return
        body = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()
        with self._base._lock:
            path = self._base._path(name)
            file = self._base._client().get_file_client(path)
            etag = None
            try:
                etag = str(file.get_file_properties().etag)
                current = json.loads(
                    file.download_file(
                        etag=etag, match_condition=MatchConditions.IfNotModified
                    ).readall()
                )
                if not isinstance(current, dict):
                    raise TypeError(f"Document {name} must contain a JSON object")
            except ResourceNotFoundError as exc:
                if not is_missing_onelake_path(exc):
                    raise
                if etag is not None:
                    raise DocumentConflictError(
                        f"Document {name} changed while it was read; reload and retry"
                    ) from exc
                current = {}
            except ResourceModifiedError as exc:
                raise DocumentConflictError(
                    f"Document {name} changed while it was read; reload and retry"
                ) from exc
            revision = int(current.get("revision") or 0)
            if revision != expected_revision:
                raise DocumentConflictError(
                    f"Document {name} changed during update; reload and retry"
                )
            if etag is None:
                _create_remote_bytes_atomic(self._base._client(), path, body, name=name)
            else:
                _replace_remote_bytes_atomic(
                    self._base._client(), path, body, expected_etag=etag, name=name
                )

    def list_names(
        self, prefix: str, *, limit: int, continuation: str | None = None
    ) -> tuple[list[str], str | None]:
        """List bounded document names without changing retention."""
        return self._base.list_names(prefix, limit=limit, continuation=continuation)

    def delete(self, name: str, *, expected_revision: int | None = None) -> None:
        """Delete a document through the base store's conditional cleanup."""
        self._base.delete(name, expected_revision=expected_revision)
