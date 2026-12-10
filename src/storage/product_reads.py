"""Bounded read-only document access for immutable product evidence."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, cast

from azure.core import MatchConditions
from azure.core.exceptions import ResourceNotFoundError

from .onelake_documents import DocumentSnapshot, OneLakeDocumentStore


class ProductReadError(RuntimeError):
    """Product evidence is missing, changed, corrupt or outside its read budget."""


class BoundedProductDocuments:
    """Read documents without locks, directory creation, leases or write methods."""

    def __init__(self, root: Path | str, *, max_document_bytes: int = 4 * 1024 * 1024) -> None:
        if type(max_document_bytes) is not int or max_document_bytes < 1:
            raise ValueError("Document byte limit must be a positive integer")
        self._store = OneLakeDocumentStore(root)
        self.max_document_bytes = max_document_bytes

    def read_bytes(self, name: str, *, max_bytes: int | None = None) -> tuple[bytes, str]:
        """Read a contained file with bounded bytes and an ETag for that exact content."""
        parts = PurePosixPath(name).parts
        if not parts or name.startswith("/") or "\\" in name or any(
            part in {".", ".."} for part in name.split("/")
        ):
            raise ProductReadError("Invalid product document path")
        limit = self.max_document_bytes if max_bytes is None else min(
            self.max_document_bytes, max_bytes
        )
        if type(limit) is not int or limit < 0:
            raise ValueError("Read byte limit must be a nonnegative integer")
        if self._store.is_remote:
            client = self._store._client().get_file_client(self._store._path(name))
            properties = client.get_file_properties()
            size, etag = properties.size, properties.etag
            if (
                type(size) is not int or size < 0
                or not isinstance(etag, str) or not etag.strip() or etag.strip() == "*"
            ):
                raise ProductReadError("Product document metadata is unavailable")
            if size > limit:
                raise ProductReadError("Product document exceeds byte limit")
            if size == 0:
                confirmed = client.get_file_properties(
                    etag=etag, match_condition=MatchConditions.IfNotModified
                )
                if confirmed.size != 0 or confirmed.etag != etag:
                    raise ProductReadError("Product document changed during read")
                return b"", etag
            body = client.download_file(
                offset=0,
                length=size,
                etag=etag,
                match_condition=MatchConditions.IfNotModified,
                decompress=False,
            ).readall()
            if not isinstance(body, bytes) or len(body) != size:
                raise ProductReadError("Product document size changed during read")
        else:
            root = Path(self._store.root).resolve()
            path = root.joinpath(*parts).resolve()
            if not path.is_relative_to(root):
                raise ProductReadError("Product document escapes its root")
            with path.open("rb") as handle:
                body = handle.read(limit + 1)
            if len(body) > limit:
                raise ProductReadError("Product document exceeds byte limit")
            etag = f'"sha256:{hashlib.sha256(body).hexdigest()}"'
        return body, etag

    def probe_etag(self, name: str) -> str | None:
        """Return the document's current ETag without downloading it; ``None`` if absent.

        The value is the same identity ``read_bytes`` reports, so an unchanged
        ETag proves the previously read content is still current.
        """
        if self._store.is_remote:
            if not name or name.startswith("/") or "\\" in name or any(
                part in {".", ".."} for part in name.split("/")
            ):
                raise ProductReadError("Invalid product document path")
            client = self._store._client().get_file_client(self._store._path(name))
            try:
                etag = client.get_file_properties().etag
            except ResourceNotFoundError as exc:
                if getattr(exc, "error_code", None) not in {"PathNotFound", "BlobNotFound"}:
                    raise
                return None
            if not isinstance(etag, str) or not etag.strip() or etag.strip() == "*":
                raise ProductReadError("Product document metadata is unavailable")
            return etag
        try:
            return self.read_bytes(name)[1]
        except FileNotFoundError:
            return None

    def read_snapshot(self, name: str) -> DocumentSnapshot:
        """Read one bounded JSON object; only genuinely missing files are absent."""
        try:
            body, etag = self.read_bytes(name)
        except FileNotFoundError:
            return DocumentSnapshot(payload={}, etag=None)
        except ResourceNotFoundError as exc:
            # Do not translate permission or unsupported-endpoint responses into absence.
            if getattr(exc, "error_code", None) not in {"PathNotFound", "BlobNotFound"}:
                raise
            return DocumentSnapshot(payload={}, etag=None)
        try:
            payload: Any = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise ProductReadError("Product document is invalid JSON") from exc
        if not isinstance(payload, dict):
            raise ProductReadError("Product document must be an object")
        return DocumentSnapshot(payload=payload, etag=etag)


def read_bounded_verified_generation(
    root: Path | str,
    generation_id: str,
    *,
    max_total_bytes: int,
    expected_run_id: str | None = None,
    required_datasets: tuple[str, ...] = (),
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Run main's exact source verifier over byte-bounded, read-only artifacts.

    All declared artifacts remain verified; ``required_datasets`` checks presence
    rather than skipping integrity checks. ``expected_run_id`` retains main's
    directory-name/manifest-identity distinction.
    """
    from .datasets import DatasetStore, _safe_generation_id
    from .fs import is_onelake_uri

    if type(max_total_bytes) is not int or max_total_bytes < 1:
        raise ValueError("Source byte limit must be a positive integer")
    if not isinstance(required_datasets, tuple) or any(
        not isinstance(name, str) or not name for name in required_datasets
    ):
        raise ValueError("Required datasets must be a tuple of nonempty names")

    class SourceEvidence:
        # Borrow only main's verifier and decoders, not its mutating constructor
        # or publication surface.
        def __init__(self) -> None:
            self.is_remote = is_onelake_uri(root)
            self.root = str(root).rstrip("/") if self.is_remote else Path(root).resolve()
            self.remaining = max_total_bytes

        def generation_path(self, generation: str) -> Path | str:
            name = _safe_generation_id(generation)
            if self.is_remote:
                return f"{self.root}/generations/{name}"
            return Path(self.root) / "generations" / name

        def _read_required_text(
            self, generation: Path | str, relative_path: str, *, budget: object = None
        ) -> str:
            documents = BoundedProductDocuments(
                generation, max_document_bytes=max_total_bytes
            )
            body, _ = documents.read_bytes(relative_path, max_bytes=self.remaining)
            self.remaining -= len(body)
            return body.decode("utf-8")

        def _read_required_json_object(
            self, generation: Path | str, relative_path: str, *, budget: object = None
        ) -> dict[str, Any]:
            return DatasetStore._read_required_json_object(
                cast(DatasetStore, self), generation, relative_path
            )

        def _read_required_jsonl(
            self, generation: Path | str, relative_path: str, *, budget: object = None
        ) -> list[dict[str, Any]]:
            return DatasetStore._read_required_jsonl(
                cast(DatasetStore, self), generation, relative_path
            )

    manifest, datasets = DatasetStore.read_verified_generation(
        cast(DatasetStore, SourceEvidence()), generation_id, expected_run_id=expected_run_id
    )
    if missing := set(required_datasets) - set(datasets):
        raise ProductReadError(f"Verified source datasets are missing: {sorted(missing)}")
    return manifest, datasets
