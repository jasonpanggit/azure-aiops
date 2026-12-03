"""A minimal DFS-native filesystem for OneLake dataset storage.

OneLake only implements the ADLS Gen2 *DFS* REST surface. ``adlfs``/``fsspec``
silently fall back to classic Blob Service operations for several calls --
``list_blobs`` behind ``exists()``, staged-block ``upload_blob`` behind writes,
``get_blob_properties`` behind ``info()`` -- and OneLake rejects every one of
them with ``IncorrectEndpointError``. That is why dataset publication (the
sync path) failed even though the small-document store, which was already
ported to the DFS-native client, worked.

This class exposes only the handful of operations the dataset/state stores
actually use, implemented directly on ``azure-storage-file-datalake``. It is
deliberately duck-typed rather than an ``fsspec.AbstractFileSystem`` subclass:
the callers only need these methods, and staying off the fsspec base class
keeps the instance cache, protocol stripping, and buffered-file machinery --
each of which has its own Blob-flavoured assumptions -- out of the path.

Paths handed in and out keep the ``<workspace>/<lakehouse>/...`` shape that
:func:`storage.fs.resolve_fs` returns, so callers that round-trip
a path through :meth:`ls` and back into :meth:`info`/:meth:`rm` keep working.
"""

from __future__ import annotations

import io
from contextlib import suppress
from typing import Any

from azure.core.exceptions import ResourceNotFoundError

from storage.bounded_reads import read_bounded_remote_bytes
from storage.fs import _create_onelake_path_if_absent, is_missing_onelake_path

ONELAKE_HOST = "onelake.dfs.fabric.microsoft.com"
_UPLOAD_CHUNK_BYTES = 4 * 1024 * 1024


class _UploadBuffer(io.BytesIO):
    """Buffer a small control file and replace it with one SDK upload."""

    def __init__(self, file_client: Any) -> None:
        super().__init__()
        self._file_client = file_client
        self._uploaded = False

    def close(self) -> None:
        if not self._uploaded:
            self._uploaded = True
            self._file_client.upload_data(self.getvalue(), overwrite=True)
        super().close()


class _StreamingUpload(io.RawIOBase):
    """Append a bounded buffer to OneLake through the DFS file API.

    OneLake rejects Blob staged-block operations, but supports the native DFS
    create/append/flush sequence. Keeping only one chunk resident prevents
    large JSONL and Parquet artifacts from being copied into a whole-file
    ``BytesIO`` before upload.
    """

    def __init__(self, file_client: Any, *, chunk_size: int | None = None) -> None:
        super().__init__()
        self._file_client = file_client
        self._chunk_size = chunk_size or _UPLOAD_CHUNK_BYTES
        self._buffer = bytearray()
        self._offset = 0
        self._finalized = False
        self._failed = False
        self._file_client.create_file()

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def tell(self) -> int:
        return self._offset + len(self._buffer)

    def write(self, value: bytes | bytearray | memoryview) -> int:
        if self.closed:
            raise ValueError("I/O operation on closed file")
        payload = memoryview(value).cast("B")
        size = len(payload)
        while payload:
            capacity = self._chunk_size - len(self._buffer)
            consumed = min(capacity, len(payload))
            self._buffer.extend(payload[:consumed])
            payload = payload[consumed:]
            if len(self._buffer) == self._chunk_size:
                self._append(self._chunk_size)
        return size

    def flush(self) -> None:
        if self.closed or self._finalized or self._failed:
            return
        self._append(len(self._buffer))

    def close(self) -> None:
        if self.closed:
            return
        try:
            self.flush()
            self._file_client.flush_data(self._offset, close=True)
            self._finalized = True
        except Exception:
            self._failed = True
            with suppress(Exception):
                self._file_client.delete_file()
            raise
        finally:
            super().close()

    def _append(self, size: int) -> None:
        if size <= 0:
            return
        payload = bytes(self._buffer[:size])
        del self._buffer[:size]
        self._file_client.append_data(
            payload,
            offset=self._offset,
            length=len(payload),
        )
        self._offset += len(payload)


class OneLakeFileSystem:
    """DFS-native OneLake filesystem covering the dataset-store surface."""

    def __init__(self, workspace: str, credential: Any) -> None:
        from azure.storage.filedatalake import FileSystemClient

        self.workspace = workspace.strip("/")
        self._client = FileSystemClient(
            account_url=f"https://{ONELAKE_HOST}",
            file_system_name=self.workspace,
            credential=credential,
        )

    # -- path helpers ----------------------------------------------------
    def _relative(self, path: str) -> str:
        """Strip the workspace prefix that callers carry on every path."""
        text = str(path).strip("/")
        if text == self.workspace:
            return ""
        return text.removeprefix(f"{self.workspace}/")

    def _absolute(self, relative: str) -> str:
        return f"{self.workspace}/{str(relative).strip('/')}"

    def _stat(self, path: str) -> Any | None:
        """Return the directory listing entry for ``path``, or ``None``.

        Resolved by listing the parent rather than fetching properties
        directly: the listing is the one call that reliably distinguishes a
        directory from a file on OneLake.
        """
        relative = self._relative(path)
        if not relative:
            return None
        parent, _, name = relative.rpartition("/")
        try:
            for entry in self._client.get_paths(path=parent or None, recursive=False):
                if str(entry.name).rstrip("/").rsplit("/", 1)[-1] == name:
                    return entry
        except ResourceNotFoundError as exc:
            if is_missing_onelake_path(exc):
                return None
            raise
        return None

    # -- filesystem operations -------------------------------------------
    def exists(self, path: str) -> bool:
        relative = self._relative(path)
        if not relative:
            return True
        try:
            self._client.get_file_client(relative).get_file_properties()
            return True
        except ResourceNotFoundError as exc:
            if not is_missing_onelake_path(exc):
                raise
        return self._stat(path) is not None

    def isdir(self, path: str) -> bool:
        entry = self._stat(path)
        return bool(entry is not None and getattr(entry, "is_directory", False))

    def info(self, path: str) -> dict[str, Any]:
        entry = self._stat(path)
        if entry is None:
            raise FileNotFoundError(path)
        modified = getattr(entry, "last_modified", None)
        return {
            "name": self._absolute(self._relative(path)),
            "type": "directory" if getattr(entry, "is_directory", False) else "file",
            "size": getattr(entry, "content_length", 0) or 0,
            "mtime": modified.timestamp() if hasattr(modified, "timestamp") else 0,
        }

    def makedirs(self, path: str, exist_ok: bool = False) -> None:
        relative = self._relative(path)
        if not relative:
            return
        directory = self._client.get_directory_client(relative)
        _create_onelake_path_if_absent(directory.create_directory, exist_ok=exist_ok)

    def ls(self, path: str, detail: bool = False) -> list[Any]:
        relative = self._relative(path)
        try:
            entries = list(self._client.get_paths(path=relative or None, recursive=False))
        except ResourceNotFoundError as exc:
            if is_missing_onelake_path(exc):
                return []
            raise
        if not detail:
            return [self._absolute(str(entry.name)) for entry in entries]
        return [
            {
                "name": self._absolute(str(entry.name)),
                "type": "directory" if getattr(entry, "is_directory", False) else "file",
                "size": getattr(entry, "content_length", 0) or 0,
            }
            for entry in entries
        ]

    def open(
        self,
        path: str,
        mode: str = "rb",
        *,
        streaming: bool = False,
        **_: Any,
    ) -> Any:
        relative = self._relative(path)
        file_client = self._client.get_file_client(relative)
        if "w" in mode:
            buffer: Any = (
                _StreamingUpload(file_client)
                if streaming
                else _UploadBuffer(file_client)
            )
            return io.TextIOWrapper(buffer, encoding="utf-8") if "b" not in mode else buffer
        try:
            content = file_client.download_file().readall()
        except ResourceNotFoundError as exc:
            if is_missing_onelake_path(exc):
                raise FileNotFoundError(path) from exc
            raise
        if isinstance(content, str):
            content = content.encode("utf-8")
        reader: Any = io.BytesIO(content)
        return io.TextIOWrapper(reader, encoding="utf-8") if "b" not in mode else reader

    def read_bounded_bytes(self, path: str, *, max_bytes: int) -> bytes:
        """Read a OneLake file within a byte limit and a single observed ETag."""
        file_client = self._client.get_file_client(self._relative(path))
        try:
            body, _etag = read_bounded_remote_bytes(file_client, max_bytes=max_bytes)
            return body
        except ResourceNotFoundError as exc:
            if is_missing_onelake_path(exc):
                raise FileNotFoundError(path) from exc
            raise

    def rm(self, path: str, recursive: bool = False) -> None:
        relative = self._relative(path)
        if not relative:
            return
        if self.isdir(path):
            try:
                self._client.get_directory_client(relative).delete_directory()
            except ResourceNotFoundError as exc:
                if not is_missing_onelake_path(exc):
                    raise
            return
        try:
            self._client.get_file_client(relative).delete_file()
        except ResourceNotFoundError as exc:
            if not is_missing_onelake_path(exc):
                raise

    def mv(self, source: str, destination: str) -> None:
        relative_source = self._relative(source)
        relative_destination = self._relative(destination)
        self._client.get_file_client(relative_source).rename_file(
            new_name=f"{self.workspace}/{relative_destination}"
        )


__all__ = ["OneLakeFileSystem"]
