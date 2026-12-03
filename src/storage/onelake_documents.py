"""Small revisioned JSON documents stored in OneLake.

The Fabric lakehouse holds two very different kinds of state:

- Large tabular datasets (inventory, ontology, changes) -- Delta tables under
  ``Tables/``, written by :mod:`storage.delta_writer`.
- Small control-plane documents (the subscription-connection registry, risk
  exceptions, cached CVE enrichment) -- single JSON blobs under ``Files/``.

This module owns the second kind. Previously those documents lived in
PostgreSQL; keeping them in OneLake removes the separate database from the
deployment while preserving the two properties the callers depend on:

- **Optimistic concurrency.** :meth:`OneLakeDocumentStore.write` performs a
  compare-and-swap against a ``revision`` field, so a replica that read a
  stale document cannot silently clobber a concurrent writer. This replaces
  the ``UPDATE ... WHERE revision = %s`` guard the Postgres store used.
- **Local development parity.** A plain filesystem root behaves identically,
  so local runs exercise the same code path as production.

Remote reads/writes talk to OneLake through ``azure-storage-file-datalake``'s
native ADLS Gen2 DFS client rather than through ``adlfs``/``fsspec``. OneLake's
endpoint (``onelake.dfs.fabric.microsoft.com``) only implements the DFS REST
surface; ``adlfs`` falls back to classic Blob Service calls (``list_blobs`` for
``exists()``, staged-block/``upload_blob`` for writes) for several operations,
all of which OneLake rejects with ``IncorrectEndpointError``. The DFS-native
client avoids that fallback entirely.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from storage.atomic_documents import (
    _create_remote_bytes,  # noqa: F401
    _create_remote_bytes_atomic,
    _replace_remote_bytes_atomic,
)
from storage.bounded_reads import (
    BoundedReadConflictError,
    BoundedReadLimitError,
    read_bounded_remote_bytes,
)
from storage.document_errors import DocumentConflictError
from storage.fs import ONELAKE_HOST, is_missing_onelake_path, is_onelake_uri

try:  # pragma: no cover - azure-core is always installed alongside adlfs
    from azure.core import MatchConditions
    from azure.core.exceptions import (
        HttpResponseError,
        ResourceExistsError,
        ResourceModifiedError,
        ResourceNotFoundError,
    )
except ImportError:  # pragma: no cover - local-disk-only environments
    MatchConditions = None  # type: ignore[assignment,misc]
    HttpResponseError = ()  # type: ignore[assignment]
    ResourceExistsError = ()  # type: ignore[assignment]
    ResourceModifiedError = ()  # type: ignore[assignment]
    ResourceNotFoundError = ()  # type: ignore[assignment]


class DocumentTooLargeError(ValueError):
    """A document exceeds an explicitly configured read limit."""


@dataclass(frozen=True)
class DocumentSnapshot:
    """One JSON document read together with its storage concurrency token."""

    payload: dict[str, Any]
    etag: str | None

    @property
    def exists(self) -> bool:
        return self.etag is not None


def _document_body(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _local_etag(body: bytes) -> str:
    return f'"sha256:{hashlib.sha256(body).hexdigest()}"'


@contextmanager
def _interprocess_lock(path: Path):
    """Serialize local document updates across processes."""
    lock_path = Path(f"{path}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "nt":  # pragma: no cover - exercised on Windows CI
            import msvcrt

            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":  # pragma: no cover - exercised on Windows CI
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _publish_local_bytes_atomic(
    path: Path, body: bytes, *, create_only: bool, name: str,
    before_commit: Callable[[], None] | None = None,
) -> str:
    """Publish a complete local sibling with an optional create-only condition."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = temporary.name
            temporary.write(body)
            temporary.flush()
            os.fsync(temporary.fileno())
        if before_commit is not None:
            before_commit()
        if create_only:
            try:
                os.link(temporary_path, path)
            except FileExistsError as exc:
                raise DocumentConflictError(f"Document {name} already exists") from exc
        else:
            os.replace(temporary_path, path)
    finally:
        if temporary_path:
            Path(temporary_path).unlink(missing_ok=True)
    return _local_etag(body)


class OneLakeDocumentStore:
    """Revisioned JSON documents under a OneLake (or local) root.

    ``root`` is either a local directory or a OneLake URI of the form
    ``abfss://<workspace>@onelake.dfs.fabric.microsoft.com/<lakehouse>/Files/<path>``.
    Documents are addressed by a relative name (``state/connections.json``).
    ``file_system_client`` can reuse an existing OneLake filesystem connection.
    """

    def __init__(self, root: Path | str, *, file_system_client: Any = None) -> None:
        self.root = str(root).rstrip("/")
        self.is_remote = is_onelake_uri(self.root)
        if file_system_client is not None and not self.is_remote:
            raise ValueError("A file system client requires a OneLake root")
        if file_system_client is not None:
            workspace, _, host = urlparse(self.root).netloc.partition("@")
            if not workspace or host.lower() != ONELAKE_HOST:
                raise ValueError("A file system client requires a valid OneLake root")
        self._lock = threading.Lock()
        self._file_system_client = file_system_client
        self._base = (
            self.root
            if not self.is_remote
            else urlparse(self.root).path.strip("/") if file_system_client is not None else None
        )

    def _client(self):
        # Resolved lazily so constructing a store never requires credentials
        # (tests and local runs build one before any Azure identity exists).
        if self._file_system_client is None:
            from azure.identity import DefaultAzureCredential
            from azure.storage.filedatalake import FileSystemClient

            parsed = urlparse(self.root)
            workspace, _, host = parsed.netloc.partition("@")
            if host.lower() != ONELAKE_HOST:
                raise ValueError(
                    f"Only OneLake roots are supported ({ONELAKE_HOST}); got {self.root!r}."
                )
            self._base = parsed.path.strip("/")
            self._file_system_client = FileSystemClient(
                account_url=f"https://{ONELAKE_HOST}",
                file_system_name=workspace,
                credential=DefaultAzureCredential(),
            )
        return self._file_system_client

    def _path(self, name: str) -> str:
        safe = Path(name)
        if safe.is_absolute() or ".." in safe.parts:
            raise ValueError(f"Document name must be relative and contained: {name}")
        if self.is_remote:
            self._client()
            return f"{self._base}/{safe.as_posix()}"
        return f"{self._base}/{safe.as_posix()}"

    def read(self, name: str) -> dict[str, Any]:
        """Return the document, or ``{}`` when it does not exist yet.

        A missing or malformed document reads as empty rather than raising:
        callers treat "no document" and "unreadable document" identically
        (start from scratch), and a corrupt blob must not take the API down.
        OneLake 404s with an unavailable or unknown cause still raise; only
        confirmed missing-file error codes are treated as an absent document.

        The process-local lock serializes this instance's threads. Cross-replica
        writes publish a complete sibling with a conditional rename; older
        writers that upload directly to the destination do not share that
        protection.
        """
        with self._lock:
            return self._read_locked(name)

    def read_or_raise(self, name: str) -> dict[str, Any]:
        """Return a document while preserving missing-vs-unreadable semantics."""
        with self._lock:
            return self._read_locked(name, suppress_errors=False)

    def read_snapshot(
        self, name: str, *, max_bytes: int | None = None
    ) -> DocumentSnapshot:
        """Read a JSON object and the exact ETag that guarded that read.

        Unlike :meth:`read`, this consequential-write primitive fails closed
        on malformed or unavailable content.  Remote reads pin the download to
        the properties ETag. ``max_bytes`` bounds the raw document before JSON
        decoding; it is not a bound on decoded-object memory or request time.
        """
        if max_bytes is not None and (
            type(max_bytes) is not int or not 0 < max_bytes < sys.maxsize
        ):
            raise ValueError("Document byte limit must be a positive integer")

        with self._lock:
            path = self._path(name)
            if self.is_remote:
                file_client = self._client().get_file_client(path)
                etag = None
                try:
                    if max_bytes is None:
                        properties = file_client.get_file_properties()
                        etag = str(properties.etag)
                        body = file_client.download_file(
                            etag=etag,
                            match_condition=MatchConditions.IfNotModified,
                        ).readall()
                    else:
                        try:
                            body, etag = read_bounded_remote_bytes(
                                file_client, max_bytes=max_bytes
                            )
                        except BoundedReadLimitError as exc:
                            raise DocumentTooLargeError(
                                "Document exceeds byte limit"
                            ) from exc
                        except BoundedReadConflictError as exc:
                            raise DocumentConflictError(
                                "Document changed or has unavailable metadata"
                            ) from exc
                except ResourceNotFoundError as exc:
                    if not is_missing_onelake_path(exc):
                        raise
                    if etag is not None:
                        raise DocumentConflictError(
                            f"Document {name} changed while it was read; reload and retry"
                        ) from exc
                    return DocumentSnapshot(payload={}, etag=None)
                except ResourceModifiedError as exc:
                    raise DocumentConflictError(
                        f"Document {name} changed while it was read; reload and retry"
                    ) from exc
            else:
                local_path = Path(path)
                with _interprocess_lock(local_path):
                    try:
                        if max_bytes is None:
                            body = local_path.read_bytes()
                        else:
                            with local_path.open("rb") as handle:
                                body = handle.read(max_bytes + 1)
                            if len(body) > max_bytes:
                                raise DocumentTooLargeError("Document exceeds byte limit")
                    except FileNotFoundError:
                        return DocumentSnapshot(payload={}, etag=None)
                    etag = _local_etag(body)
            try:
                payload = json.loads(body)
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Document {name} contains invalid JSON") from exc
            if not isinstance(payload, dict):
                raise TypeError(f"Document {name} must contain a JSON object")
            return DocumentSnapshot(payload=payload, etag=etag)

    def create_only(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> DocumentSnapshot:
        """Create an immutable JSON record after any caller-owned lease check."""

        body = _document_body(payload)
        etag = self._create_bytes_only(name, body, before_commit=before_commit)
        return DocumentSnapshot(payload=dict(payload), etag=etag)

    def create_text_only(self, name: str, content: str) -> str:
        """Create immutable UTF-8 text and return its service concurrency token."""

        if not isinstance(content, str):
            raise TypeError("immutable text content must be a string")
        return self._create_bytes_only(name, content.encode("utf-8"))

    def _create_bytes_only(
        self, name: str, body: bytes, *, before_commit: Callable[[], None] | None = None,
    ) -> str:
        with self._lock:
            path = self._path(name)
            if self.is_remote:
                etag = _create_remote_bytes_atomic(
                    self._client(), path, body, name=name,
                    **({"before_commit": before_commit} if before_commit is not None else {}),
                )
            else:
                local_path = Path(path)
                with _interprocess_lock(local_path):
                    etag = _publish_local_bytes_atomic(
                        local_path, body, create_only=True, name=name,
                        before_commit=before_commit,
                    )
        return etag

    def replace_if_match(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        expected_etag: str | None,
        destination_lease_id: str | None = None,
        before_commit: Callable[[], None] | None = None,
    ) -> DocumentSnapshot:
        """Replace an observed document after any caller-owned lease check.

        A lease-conditioned rename may break the destination lease after commit.
        Callers must verify the endpoint's lease semantics independently.
        """

        if not expected_etag:
            raise DocumentConflictError(
                f"Document {name} has no predecessor ETag; use create_only"
            )
        if destination_lease_id is not None and (
            not isinstance(destination_lease_id, str)
            or not destination_lease_id.strip()
            or not self.is_remote
        ):
            raise ValueError("A remote destination lease ID is required")
        body = _document_body(payload)
        with self._lock:
            path = self._path(name)
            if self.is_remote:
                try:
                    etag = _replace_remote_bytes_atomic(
                        self._client(), path, body,
                        expected_etag=expected_etag, name=name,
                        **({"before_commit": before_commit} if before_commit is not None else {}),
                        **(
                            {"destination_lease_id": destination_lease_id}
                            if destination_lease_id is not None else {}
                        ),
                    )
                except (ResourceNotFoundError, ResourceModifiedError) as exc:
                    if isinstance(exc, ResourceNotFoundError) and not is_missing_onelake_path(exc):
                        raise
                    raise DocumentConflictError(
                        f"Document {name} ETag changed; reload and retry"
                    ) from exc
            else:
                local_path = Path(path)
                with _interprocess_lock(local_path):
                    try:
                        current_body = local_path.read_bytes()
                    except FileNotFoundError as exc:
                        raise DocumentConflictError(
                            f"Document {name} ETag changed; reload and retry"
                        ) from exc
                    if _local_etag(current_body) != expected_etag:
                        raise DocumentConflictError(
                            f"Document {name} ETag changed; reload and retry"
                        )
                    temporary_path = ""
                    try:
                        with tempfile.NamedTemporaryFile(
                            mode="wb",
                            dir=local_path.parent,
                            prefix=f".{local_path.name}.",
                            suffix=".tmp",
                            delete=False,
                        ) as temporary:
                            temporary.write(body)
                            temporary.flush()
                            os.fsync(temporary.fileno())
                            temporary_path = temporary.name
                        os.chmod(temporary_path, 0o600)
                        if before_commit is not None:
                            before_commit()
                        os.replace(temporary_path, local_path)
                    finally:
                        if temporary_path:
                            Path(temporary_path).unlink(missing_ok=True)
                    etag = _local_etag(body)
        return DocumentSnapshot(payload=dict(payload), etag=etag)

    def _read_locked(
        self,
        name: str,
        *,
        suppress_errors: bool = True,
    ) -> dict[str, Any]:
        # Validate containment before the fail-open transport boundary. An
        # invalid caller-supplied name is a programming error, not a missing
        # or temporarily unreadable document.
        path = self._path(name)
        try:
            if self.is_remote:
                file_client = self._client().get_file_client(path)
                downloaded = file_client.download_file()
                payload = json.loads(downloaded.readall())
            else:
                local_path = Path(path)
                if not local_path.exists():
                    return {}
                payload = json.loads(local_path.read_text(encoding="utf-8"))
        except ResourceNotFoundError as exc:
            if is_missing_onelake_path(exc):
                return {}
            raise
        except (OSError, ValueError, HttpResponseError):
            if suppress_errors:
                return {}
            raise
        if isinstance(payload, dict):
            return payload
        if suppress_errors:
            return {}
        raise ValueError(f"Document {name} must contain a JSON object")

    def write(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        expected_revision: int,
        before_commit: Callable[[], None] | None = None,
    ) -> None:
        """Persist ``payload`` if the stored revision still matches.

        Local updates use an inter-process lock and atomic replacement.
        OneLake updates use the ETag read with the document as an ``If-Match``
        precondition, so two replicas cannot both commit from one revision.
        ``before_commit`` is rechecked after staging, immediately before
        publishing the replacement.
        """
        with self._lock:
            body = json.dumps(payload, indent=2, sort_keys=True) + "\n"
            path = self._path(name)
            if self.is_remote:
                file_client = self._client().get_file_client(path)
                data = body.encode("utf-8")
                etag = None
                try:
                    properties = file_client.get_file_properties()
                    etag = str(properties.etag)
                    downloaded = file_client.download_file(
                        etag=etag,
                        match_condition=MatchConditions.IfNotModified,
                    )
                    current_payload = json.loads(downloaded.readall())
                    if not isinstance(current_payload, dict):
                        raise TypeError(
                            f"Document {name} must contain a JSON object"
                        )
                except ResourceNotFoundError as exc:
                    if not is_missing_onelake_path(exc):
                        raise
                    if etag is not None:
                        raise DocumentConflictError(
                            f"Document {name} changed while it was read; reload and retry"
                        ) from exc
                    etag = ""
                    current_payload = {}
                except ResourceModifiedError as exc:
                    raise DocumentConflictError(
                        f"Document {name} changed while it was read; reload and retry"
                    ) from exc
                current = int(current_payload.get("revision") or 0)
                if current != expected_revision:
                    raise DocumentConflictError(
                        f"Document {name} changed during update (revision {current}, "
                        f"expected {expected_revision}); reload and retry"
                    )
                if before_commit is not None:
                    before_commit()
                try:
                    if etag:
                        _replace_remote_bytes_atomic(
                            self._client(), path, data,
                            expected_etag=etag, name=name, before_commit=before_commit,
                        )
                    else:
                        _create_remote_bytes_atomic(
                            self._client(), path, data, name=name,
                            before_commit=before_commit,
                        )
                except (ResourceExistsError, ResourceModifiedError) as exc:
                    raise DocumentConflictError(
                        f"Document {name} changed during update; reload and retry"
                    ) from exc
            else:
                local_path = Path(path)
                with _interprocess_lock(local_path):
                    try:
                        current_payload = json.loads(
                            local_path.read_text(encoding="utf-8")
                        )
                    except FileNotFoundError:
                        current_payload = {}
                        existed = False
                    else:
                        existed = True
                        if not isinstance(current_payload, dict):
                            raise ValueError(  # noqa: TRY004 - preserve the strict-read contract
                                f"Document {name} must contain a JSON object"
                            )
                    current = int(current_payload.get("revision") or 0)
                    if current != expected_revision:
                        raise DocumentConflictError(
                            f"Document {name} changed during update "
                            f"(revision {current}, expected {expected_revision}); "
                            "reload and retry"
                        )
                    if before_commit is not None:
                        before_commit()
                    _publish_local_bytes_atomic(
                        local_path, body.encode("utf-8"), create_only=not existed, name=name,
                        before_commit=before_commit,
                    )

    def list_names(
        self,
        prefix: str,
        *,
        limit: int,
        continuation: str | None = None,
    ) -> tuple[list[str], str | None]:
        """List a bounded page of document names below ``prefix``."""

        page_size = max(0, int(limit))
        if page_size == 0:
            return [], continuation
        with self._lock:
            path = self._path(prefix)
            if self.is_remote:
                try:
                    pages = self._client().get_paths(
                        path=path,
                        recursive=True,
                        max_results=page_size,
                    ).by_page(continuation_token=continuation)
                    page = next(pages)
                except ResourceNotFoundError as exc:
                    if not is_missing_onelake_path(exc):
                        raise
                    return [], None
                except StopIteration:
                    return [], None
                base_prefix = f"{self._base}/"
                names = [
                    str(item.name)[len(base_prefix) :]
                    for item in page
                    if not bool(getattr(item, "is_directory", False))
                    and str(item.name).startswith(base_prefix)
                ]
                return names[:page_size], pages.continuation_token

            base = Path(path)
            if not base.exists():
                return [], None
            root = Path(str(self._base))
            names = sorted(
                candidate.relative_to(root).as_posix()
                for candidate in base.rglob("*")
                if candidate.is_file() and not candidate.name.endswith(".lock")
            )
            try:
                offset = max(0, int(continuation or 0))
            except ValueError:
                offset = 0
            page = names[offset : offset + page_size]
            next_offset = offset + len(page)
            next_token = str(next_offset) if next_offset < len(names) else None
            return page, next_token

    def list_flat_names_bounded(self, prefix: str, *, max_entries: int) -> list[str]:
        """Return a complete flat listing, or fail before exceeding its entry limit."""
        if type(max_entries) is not int or not 0 < max_entries < sys.maxsize:
            raise ValueError("Listing entry limit must be a positive integer")
        with self._lock:
            path = self._path(prefix)
            relative_prefix = Path(prefix).as_posix().rstrip("/") + "/"
            names: list[str] = []
            if not self.is_remote:
                try:
                    entries = os.scandir(path)
                except FileNotFoundError:
                    return []
                try:
                    with entries:
                        for count, entry in enumerate(entries, start=1):
                            if count > max_entries:
                                raise BoundedReadLimitError("Listing exceeds entry limit")
                            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                                raise BoundedReadConflictError("Listing contains a non-file entry")
                            if len(entry.name) > 4096:
                                raise BoundedReadConflictError("Listing contains an invalid name")
                            if not entry.name.endswith(".lock"):
                                names.append(f"{relative_prefix}{entry.name}")
                except FileNotFoundError as exc:
                    raise BoundedReadConflictError("Listing changed during traversal") from exc
                return sorted(names)

            expected_prefix = path.rstrip("/") + "/"
            page_size = min(200, max_entries + 1)
            count = 0
            page_count = 0
            seen_names: set[str] = set()
            seen_tokens: set[str] = set()
            try:
                pages = self._client().get_paths(
                    path=path, recursive=True, max_results=page_size
                ).by_page(continuation_token=None)
                while True:
                    try:
                        page = next(pages)
                    except StopIteration:
                        if page_count:
                            raise BoundedReadConflictError("Listing ended before completion")
                        return []
                    page_count += 1
                    if page_count > max_entries + 1:
                        raise BoundedReadLimitError("Listing exceeds page limit")
                    for page_entries, item in enumerate(page, start=1):
                        count += 1
                        if count > max_entries:
                            raise BoundedReadLimitError("Listing exceeds entry limit")
                        if page_entries > page_size:
                            raise BoundedReadConflictError("Listing page exceeds requested size")
                        name = getattr(item, "name", None)
                        is_directory = getattr(item, "is_directory", None)
                        if (
                            type(is_directory) is not bool
                            or is_directory
                            or not isinstance(name, str)
                            or not name.startswith(expected_prefix)
                            or len(name) > 4096
                        ):
                            raise BoundedReadConflictError("Listing contains an invalid entry")
                        leaf = name.removeprefix(expected_prefix)
                        if not leaf or "/" in leaf or leaf in seen_names:
                            raise BoundedReadConflictError("Listing contains an invalid entry")
                        seen_names.add(leaf)
                        names.append(f"{relative_prefix}{leaf}")
                    if not hasattr(pages, "continuation_token"):
                        raise BoundedReadConflictError("Listing continuation is unavailable")
                    token = pages.continuation_token
                    if token is None or token == "":
                        return sorted(names)
                    if (
                        not isinstance(token, str)
                        or len(token) > 8192
                        or token in seen_tokens
                    ):
                        raise BoundedReadConflictError("Listing continuation is invalid")
                    seen_tokens.add(token)
            except ResourceNotFoundError as exc:
                if not is_missing_onelake_path(exc):
                    raise
                if page_count:
                    raise BoundedReadConflictError("Listing changed during traversal") from exc
                return []

    def delete(self, name: str, *, expected_revision: int | None = None) -> None:
        """Delete a document, optionally only at the observed revision."""

        with self._lock:
            path = self._path(name)
            if self.is_remote:
                file_client = self._client().get_file_client(path)
                etag = None
                try:
                    properties = file_client.get_file_properties()
                    etag = str(properties.etag)
                    if expected_revision is not None:
                        downloaded = file_client.download_file(
                            etag=etag,
                            match_condition=MatchConditions.IfNotModified,
                        )
                        payload = json.loads(downloaded.readall())
                        current = int(
                            (
                                payload.get("revision")
                                if isinstance(payload, dict)
                                else 0
                            )
                            or 0
                        )
                        if current != expected_revision:
                            raise DocumentConflictError(
                                f"Document {name} changed during deletion "
                                f"(revision {current}, expected {expected_revision})"
                            )
                    file_client.delete_file(
                        etag=etag,
                        match_condition=MatchConditions.IfNotModified,
                    )
                except ResourceNotFoundError as exc:
                    if not is_missing_onelake_path(exc):
                        raise
                    if etag is not None:
                        raise DocumentConflictError(
                            f"Document {name} changed during deletion; reload and retry"
                        ) from exc
                    return
                except ResourceModifiedError as exc:
                    raise DocumentConflictError(
                        f"Document {name} changed during deletion; reload and retry"
                    ) from exc
                return

            local_path = Path(path)
            with _interprocess_lock(local_path):
                if not local_path.exists():
                    return
                if expected_revision is not None:
                    current = int(
                        self._read_locked(
                            name,
                            suppress_errors=False,
                        ).get("revision")
                        or 0
                    )
                    if current != expected_revision:
                        raise DocumentConflictError(
                            f"Document {name} changed during deletion "
                            f"(revision {current}, expected {expected_revision})"
                        )
                local_path.unlink()

    def put(self, name: str, payload: dict[str, Any]) -> None:
        """Write ``payload`` unconditionally, bumping its revision.

        For last-writer-wins documents (the enrichment cache) where a
        conflict is not worth a retry: losing a concurrent cache write only
        costs one upstream lookup.
        """
        current = int(self.read(name).get("revision") or 0)
        document = dict(payload)
        document["revision"] = current + 1
        try:
            self.write(name, document, expected_revision=current)
        except DocumentConflictError:
            return


__all__ = [
    "DocumentConflictError",
    "DocumentSnapshot",
    "OneLakeDocumentStore",
]
