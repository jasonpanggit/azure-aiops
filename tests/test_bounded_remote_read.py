"""Offline regression coverage for bounded, version-pinned remote reads."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

from storage.bounded_reads import (
    BoundedReadConflictError,
    BoundedReadLimitError,
    read_bounded_remote_bytes,
)
from storage.onelake_fs import OneLakeFileSystem


class _RemoteFile:
    def __init__(self, body=b"source", *, etag='"observed"', resource_type="file"):
        self.body = body
        self.size = len(body)
        self.etag = etag
        self.resource_type = resource_type
        self.properties_calls = []
        self.downloads = []

    def get_file_properties(self, **kwargs):
        self.properties_calls.append(kwargs)
        if "raw_response_hook" in kwargs:
            kwargs["raw_response_hook"](
                SimpleNamespace(
                    http_response=SimpleNamespace(
                        headers={"x-ms-resource-type": self.resource_type}
                    )
                )
            )
        return SimpleNamespace(size=self.size, etag=self.etag)

    def download_file(self, **kwargs):
        self.downloads.append(kwargs)
        return SimpleNamespace(readall=lambda: self.body)


def test_onelake_raw_read_bounds_and_pins_download():
    client = _RemoteFile()
    filesystem = OneLakeFileSystem.__new__(OneLakeFileSystem)
    filesystem.workspace = "workspace"
    filesystem._client = SimpleNamespace(get_file_client=lambda _path: client)

    assert (
        filesystem.read_bounded_bytes("workspace/lake/file", max_bytes=6) == b"source"
    )
    assert client.downloads == [
        {
            "offset": 0,
            "length": 7,
            "etag": '"observed"',
            "match_condition": MatchConditions.IfNotModified,
            "decompress": False,
        }
    ]
    with pytest.raises(BoundedReadLimitError):
        filesystem.read_bounded_bytes("workspace/lake/file", max_bytes=5)
    assert len(client.downloads) == 1


def test_empty_remote_read_checks_type_and_version_without_range():
    client = _RemoteFile(body=b"")
    assert read_bounded_remote_bytes(client, max_bytes=0) == (b"", '"observed"')
    assert client.downloads == []
    assert client.properties_calls[1]["etag"] == '"observed"'
    assert (
        client.properties_calls[1]["match_condition"] is MatchConditions.IfNotModified
    )


@pytest.mark.parametrize("resource_type", ["directory", "", None])
def test_empty_remote_read_rejects_directory_or_unknown_type(resource_type):
    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(
            _RemoteFile(body=b"", resource_type=resource_type), max_bytes=0
        )


def test_empty_remote_read_rejects_a_conditional_etag_race():
    class Changed(_RemoteFile):
        def get_file_properties(self, **kwargs):
            if kwargs:
                raise ResourceModifiedError("changed")
            return super().get_file_properties()

    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(Changed(body=b""), max_bytes=0)


def test_empty_remote_read_uses_sdk_conditional_properties_headers():
    from azure.core.pipeline.transport import HttpResponse, HttpTransport
    from azure.core.utils import CaseInsensitiveDict
    from azure.storage.filedatalake import DataLakeFileClient

    class Response(HttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = 200
            self.headers = CaseInsensitiveDict(
                {
                    "Content-Length": "0",
                    "ETag": '"observed"',
                    "x-ms-resource-type": "file",
                    "x-ms-blob-type": "BlockBlob",
                }
            )
            self.reason = "OK"

        def body(self):
            return b""

        def close(self):
            pass

    class Transport(HttpTransport):
        def __init__(self):
            self.requests = []

        def send(self, request, **_kwargs):
            self.requests.append(request)
            return Response(request)

        def open(self):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    transport = Transport()
    client = DataLakeFileClient(
        "https://example.dfs.core.windows.net",
        "workspace",
        "lake/file.jsonl",
        credential=None,
        transport=transport,
    )
    assert read_bounded_remote_bytes(client, max_bytes=0) == (b"", '"observed"')
    assert [request.method for request in transport.requests] == ["HEAD", "HEAD"]
    assert transport.requests[1].headers["If-Match"] == '"observed"'


def test_remote_read_rejects_wildcard_etag():
    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(_RemoteFile(body=b"ab", etag="*"), max_bytes=4)


def test_remote_read_rejects_disappearance_after_metadata():
    error = ResourceNotFoundError("unavailable")
    error.status_code = 404
    error.error_code = "PathNotFound"

    class Unavailable(_RemoteFile):
        def download_file(self, **_kwargs):
            raise error

    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(Unavailable(), max_bytes=8)
