"""Unit tests for `storage.onelake_documents.OneLakeDocumentStore`.

The store replaces the PostgreSQL-backed control-plane tables, so the
behaviour that matters is the one the Postgres `UPDATE ... WHERE revision = %s`
guard used to provide: a writer working from a stale read must fail loudly
rather than silently clobber a concurrent update.

These exercise the local-filesystem root, which is the same code path used
against OneLake (the URI only changes which fsspec filesystem is resolved).
"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from storage.datasets import (
    AuthoritativeDatasetPublisher,
    DatasetStore,
    GenerationPointerConditions,
)
from storage.onelake_documents import (
    DocumentConflictError,
    DocumentTooLargeError,
    OneLakeDocumentStore,
)


def test_read_missing_document_returns_empty(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    assert store.read("state/absent.json") == {}


def test_write_then_read_roundtrip(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    store.write("state/registry.json", {"revision": 1, "items": ["a"]}, expected_revision=0)
    assert store.read("state/registry.json") == {"revision": 1, "items": ["a"]}


def test_write_rejects_stale_revision(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    store.write("state/registry.json", {"revision": 1}, expected_revision=0)

    # A second writer that still believes the document is at revision 0 (it
    # read before the write above landed) must be refused, not applied.
    with pytest.raises(DocumentConflictError):
        store.write("state/registry.json", {"revision": 1, "clobbered": True}, expected_revision=0)

    assert store.read("state/registry.json") == {"revision": 1}


def test_corrupt_document_reads_as_empty(tmp_path):
    """A malformed blob must not take the API down: callers treat it the same
    as a missing document and start from scratch."""
    target = tmp_path / "state" / "registry.json"
    target.parent.mkdir(parents=True)
    target.write_text("{not json", encoding="utf-8")

    assert OneLakeDocumentStore(tmp_path).read("state/registry.json") == {}


def test_strict_read_surfaces_a_corrupt_document(tmp_path):
    target = tmp_path / "state" / "registry.json"
    target.parent.mkdir(parents=True)
    target.write_text("{not json", encoding="utf-8")

    with pytest.raises(ValueError):
        OneLakeDocumentStore(tmp_path).read_or_raise("state/registry.json")


def test_snapshot_byte_limit_is_exact_for_local_documents(tmp_path, monkeypatch):
    store = OneLakeDocumentStore(tmp_path)
    store.create_only("state/bounded.json", {"value": "some data"})
    length = (tmp_path / "state" / "bounded.json").stat().st_size
    monkeypatch.setattr(
        "pathlib.Path.read_bytes",
        lambda _path: pytest.fail("bounded snapshots must not read an entire file"),
    )

    snapshot = store.read_snapshot("state/bounded.json", max_bytes=length)
    assert snapshot.payload == {"value": "some data"}
    assert snapshot.etag
    with pytest.raises(DocumentTooLargeError):
        store.read_snapshot("state/bounded.json", max_bytes=length - 1)


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 10**100])
def test_snapshot_rejects_invalid_byte_limits_before_access(tmp_path, limit):
    with pytest.raises(ValueError, match="positive integer"):
        OneLakeDocumentStore(tmp_path).read_snapshot(
            "state/bounded.json", max_bytes=limit
        )


def test_remote_bounded_snapshot_pins_and_limits_its_download(tmp_path):
    from azure.core import MatchConditions

    body = b'{"value":"some data"}'
    calls = []

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"observed"', size=len(body))

        def download_file(self, *, offset, length, etag, match_condition, decompress):
            calls.append((offset, length, etag, match_condition, decompress))
            return SimpleNamespace(readall=lambda: body)

    store = _remote_store(tmp_path, _FileClient())
    snapshot = store.read_snapshot("state/bounded.json", max_bytes=len(body))

    assert snapshot.payload == {"value": "some data"}
    assert snapshot.etag == '"observed"'
    assert calls == [
        (0, len(body) + 1, '"observed"', MatchConditions.IfNotModified, False)
    ]
    with pytest.raises(DocumentTooLargeError):
        store.read_snapshot("state/bounded.json", max_bytes=len(body) - 1)
    assert len(calls) == 1


def test_remote_bounded_snapshot_uses_sdk_range_and_etag_headers(tmp_path):
    from azure.core.pipeline.transport import HttpResponse, HttpTransport
    from azure.core.utils import CaseInsensitiveDict
    from azure.storage.filedatalake import DataLakeFileClient

    body = b'{"value":"data"}'

    class _Stream:
        def __init__(self, response):
            self.response = response
            self.content_length = len(body)

        def __iter__(self):
            return iter((body,))

    class _Response(HttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = 206
            self.headers = CaseInsensitiveDict({
                "Content-Length": str(len(body)),
                "Content-Range": f"bytes 0-{len(body) - 1}/{len(body)}",
                "ETag": '"observed"',
                "x-ms-blob-type": "BlockBlob",
            })
            self.reason = "Partial Content"
            self.content_type = "application/json"
            self.location_mode = None

        def body(self):
            return body

        def stream_download(self, _pipeline, **_kwargs):
            return _Stream(self)

        def close(self):
            pass

    class _Transport(HttpTransport):
        def __init__(self):
            self.requests = []

        def send(self, request, **_kwargs):
            self.requests.append(request)
            return _Response(request)

        def open(self):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    transport = _Transport()
    sdk_client = DataLakeFileClient(
        "https://example.dfs.core.windows.net",
        "workspace",
        "lake/state/bounded.json",
        credential=None,
        transport=transport,
    )

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"observed"', size=len(body))

        def download_file(self, **kwargs):
            return sdk_client.download_file(**kwargs)

    snapshot = _remote_store(tmp_path, _FileClient()).read_snapshot(
        "state/bounded.json", max_bytes=len(body)
    )

    assert snapshot.payload == {"value": "data"}
    assert len(transport.requests) == 1
    request = transport.requests[0]
    assert request.method == "GET"
    assert request.headers["x-ms-range"] == f"bytes=0-{len(body)}"
    assert request.headers["If-Match"] == '"observed"'


@pytest.mark.parametrize(
    ("size", "etag", "download", "error"),
    [
        (None, '"observed"', b"{}", DocumentConflictError),
        (True, '"observed"', b"{}", DocumentConflictError),
        (2, "", b"{}", DocumentConflictError),
        (3, '"observed"', b"{}", DocumentConflictError),
        (2, '"observed"', b'{"oversized":true}', DocumentTooLargeError),
    ],
)
def test_remote_bounded_snapshot_rejects_unreliable_metadata_or_content(
    tmp_path, size, etag, download, error
):
    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag=etag, size=size)

        def download_file(self, **_kwargs):
            return SimpleNamespace(readall=lambda: download)

    with pytest.raises(error):
        _remote_store(tmp_path, _FileClient()).read_snapshot(
            "state/bounded.json", max_bytes=4
        )


def test_remote_bounded_snapshot_fails_on_concurrent_replacement(tmp_path):
    from azure.core.exceptions import ResourceModifiedError

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"observed"', size=2)

        def download_file(self, **_kwargs):
            raise ResourceModifiedError("changed")

    with pytest.raises(DocumentConflictError):
        _remote_store(tmp_path, _FileClient()).read_snapshot(
            "state/bounded.json", max_bytes=4
        )


def test_remote_bounded_snapshot_preserves_inactive_capacity_error(tmp_path):
    error = _not_found_error("CapacityNotActive")

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"observed"', size=2)

        def download_file(self, **_kwargs):
            raise error

    with pytest.raises(type(error)) as raised:
        _remote_store(tmp_path, _FileClient()).read_snapshot(
            "state/bounded.json", max_bytes=4
        )
    assert raised.value is error


def test_put_is_last_writer_wins_and_bumps_revision(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    store.put("cache/feed.json", {"entries": {"a": 1}})
    store.put("cache/feed.json", {"entries": {"a": 2}})

    document = store.read("cache/feed.json")
    assert document["entries"] == {"a": 2}
    assert document["revision"] == 2


def test_list_names_pages_documents_under_prefix(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    for index in range(3):
        store.write(
            f"threads/thread-{index}.json",
            {"revision": 1},
            expected_revision=0,
        )
    store.write("other/ignored.json", {"revision": 1}, expected_revision=0)

    first, continuation = store.list_names("threads", limit=2)
    second, final = store.list_names(
        "threads",
        limit=2,
        continuation=continuation,
    )

    assert first == ["threads/thread-0.json", "threads/thread-1.json"]
    assert second == ["threads/thread-2.json"]
    assert final is None


def test_delete_rejects_stale_revision_and_removes_matching_document(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    store.write("threads/thread.json", {"revision": 1}, expected_revision=0)

    with pytest.raises(DocumentConflictError):
        store.delete("threads/thread.json", expected_revision=0)

    store.delete("threads/thread.json", expected_revision=1)
    assert store.read("threads/thread.json") == {}


@pytest.mark.parametrize("name", ["/absolute.json", "../escape.json", "state/../../escape.json"])
def test_document_names_cannot_escape_the_root(tmp_path, name):
    with pytest.raises(ValueError):
        OneLakeDocumentStore(tmp_path).read(name)


def test_read_treats_onelake_http_response_error_as_missing(tmp_path):
    """OneLake's DFS-only endpoint rejects classic Blob Service calls with
    HttpResponseError. A read() that hits this on the DFS client must degrade
    to "document not found", not crash the caller."""
    from azure.core.exceptions import HttpResponseError

    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True

    class _BoomFileClient:
        def download_file(self):
            raise HttpResponseError(message="Operation not supported on the specified endpoint")

    class _BoomFsClient:
        def get_file_client(self, path):
            return _BoomFileClient()

    store._file_system_client = _BoomFsClient()
    store._base = str(tmp_path)
    assert store.read("state/registry.json") == {}


def _not_found_error(code, *, status=404):
    from azure.core.exceptions import ResourceNotFoundError

    error = ResourceNotFoundError("OneLake request failed")
    error.status_code = status
    error.error_code = code
    return error


def _remote_store(tmp_path, file_client):
    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._file_system_client = SimpleNamespace(
        get_file_client=lambda _path: file_client,
        file_system_name="workspace",
    )
    store._base = str(tmp_path)
    return store


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("CapacityNotActive", 404),
        ("NotFound", 404),
        ("FilesystemNotFound", 404),
        (None, 404),
        ("BlobNotFound", 503),
    ],
)
@pytest.mark.parametrize("operation", ["read", "read_or_raise", "read_snapshot", "write", "delete"])
def test_remote_unknown_or_unavailable_404_is_not_a_missing_document(
    tmp_path, code, status, operation,
):
    from azure.core.exceptions import ResourceNotFoundError

    error = _not_found_error(code, status=status)
    mutations = []

    class _FileClient:
        def get_file_properties(self):
            raise error

        def download_file(self, **_kwargs):
            raise error

        def create_file(self, **_kwargs):
            mutations.append("create")
            raise AssertionError("unavailable storage must not cause a create")

        def delete_file(self, **_kwargs):
            mutations.append("delete")
            raise AssertionError("unavailable storage must not cause a delete")

    store = _remote_store(tmp_path, _FileClient())
    with pytest.raises(ResourceNotFoundError) as raised:
        if operation == "write":
            store.write("state/registry.json", {"revision": 1}, expected_revision=0)
        else:
            getattr(store, operation)("state/registry.json")
    assert raised.value is error
    assert not mutations


@pytest.mark.parametrize("code", ["BlobNotFound", "PathNotFound"])
def test_remote_confirmed_missing_document_preserves_create_and_read_behavior(tmp_path, code):
    calls = []

    class _FileClient:
        def get_file_properties(self):
            raise _not_found_error(code)

        def download_file(self, **_kwargs):
            raise _not_found_error(code)

        def create_file(self, *, if_none_match):
            assert if_none_match == "*"
            calls.append("create")
            return {"etag": '"created"'}

        def append_data(self, data, *, offset, length):
            assert offset == 0 and length == len(data)
            calls.append("append")

        def flush_data(self, _offset):
            calls.append("flush")
            return {"etag": '"flushed"'}

        def rename_file(self, _destination, **kwargs):
            from azure.core import MatchConditions

            assert "etag" not in kwargs
            assert kwargs["match_condition"] is MatchConditions.IfMissing
            assert kwargs["source_etag"] == '"flushed"'
            assert kwargs["source_match_condition"] is MatchConditions.IfNotModified
            calls.append("rename")
            kwargs["raw_response_hook"](SimpleNamespace(
                http_response=SimpleNamespace(status_code=201, headers={"etag": '"committed"'}),
            ))

    store = _remote_store(tmp_path, _FileClient())
    name = "state/registry.json"
    assert store.read(name) == {}
    assert store.read_or_raise(name) == {}
    assert not store.read_snapshot(name).exists
    store.delete(name)
    store.write(name, {"revision": 1}, expected_revision=0)
    assert calls == ["create", "append", "flush", "rename"]


@pytest.mark.parametrize("operation", ["read_snapshot", "write", "delete_read", "delete_commit"])
def test_remote_disappearance_after_properties_is_a_conflict(tmp_path, operation):
    from azure.core import MatchConditions

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"observed"')

        def download_file(self, *, etag, match_condition):
            assert etag == '"observed"'
            assert match_condition is MatchConditions.IfNotModified
            raise _not_found_error("BlobNotFound")

        def delete_file(self, *, etag, match_condition):
            assert operation == "delete_commit"
            assert etag == '"observed"'
            assert match_condition is MatchConditions.IfNotModified
            raise _not_found_error("BlobNotFound")

        def create_file(self, **_kwargs):
            raise AssertionError("a disappeared observed document must not be recreated")

    store = _remote_store(tmp_path, _FileClient())
    name = "state/registry.json"
    with pytest.raises(DocumentConflictError, match="changed"):
        if operation == "write":
            store.write(name, {"revision": 1}, expected_revision=0)
        elif operation == "delete_read":
            store.delete(name, expected_revision=1)
        elif operation == "delete_commit":
            store.delete(name)
        else:
            store.read_snapshot(name)


@pytest.mark.parametrize("operation", ["read_snapshot", "write", "delete_read", "delete_commit"])
def test_remote_outage_after_properties_is_not_a_conflict_or_absence(tmp_path, operation):
    from azure.core.exceptions import ResourceNotFoundError

    error = _not_found_error("CapacityNotActive")

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"observed"')

        def download_file(self, **_kwargs):
            raise error

        def delete_file(self, **_kwargs):
            raise error

        def create_file(self, **_kwargs):
            raise AssertionError("an unavailable document must not be recreated")

    store = _remote_store(tmp_path, _FileClient())
    name = "state/registry.json"
    with pytest.raises(ResourceNotFoundError) as raised:
        if operation == "write":
            store.write(name, {"revision": 1}, expected_revision=0)
        elif operation == "delete_read":
            store.delete(name, expected_revision=1)
        elif operation == "delete_commit":
            store.delete(name)
        else:
            store.read_snapshot(name)
    assert raised.value is error


@pytest.mark.parametrize("code", ["CapacityNotActive", "NotFound", None])
def test_remote_listing_surfaces_unavailable_or_ambiguous_path(tmp_path, code):
    from azure.core.exceptions import ResourceNotFoundError

    error = _not_found_error(code)
    store = _remote_store(tmp_path, object())
    store._file_system_client.get_paths = lambda **_kwargs: (_ for _ in ()).throw(error)
    with pytest.raises(ResourceNotFoundError) as raised:
        store.list_names("state/missing", limit=1)
    assert raised.value is error


def test_remote_listing_of_confirmed_missing_prefix_is_empty(tmp_path):
    store = _remote_store(tmp_path, object())

    def missing_paths(**_kwargs):
        raise _not_found_error("PathNotFound")

    store._file_system_client.get_paths = missing_paths
    assert store.list_names("state/missing", limit=1) == ([], None)


@pytest.mark.parametrize("phase", ["by_page", "next"])
@pytest.mark.parametrize("code", ["PathNotFound", "CapacityNotActive", "NotFound", None])
def test_remote_lazy_listing_only_treats_confirmed_missing_path_as_empty(
    tmp_path, phase, code,
):
    from azure.core.exceptions import ResourceNotFoundError

    error = _not_found_error(code)

    class _Pages:
        def by_page(self, *, continuation_token):
            if phase == "by_page":
                raise error
            return self

        def __next__(self):
            raise error

    store = _remote_store(tmp_path, object())
    store._file_system_client.get_paths = lambda **_kwargs: _Pages()
    if code == "PathNotFound":
        assert store.list_names("state/missing", limit=1) == ([], None)
    else:
        with pytest.raises(ResourceNotFoundError) as raised:
            store.list_names("state/missing", limit=1)
        assert raised.value is error


@pytest.mark.parametrize("code", ["CapacityNotActive", "NotFound", None])
def test_remote_replace_surfaces_unavailable_storage(tmp_path, monkeypatch, code):
    from azure.core.exceptions import ResourceNotFoundError

    error = _not_found_error(code)

    def fail_replacement(*_args, **_kwargs):
        raise error

    monkeypatch.setattr("storage.onelake_documents._replace_remote_bytes_atomic", fail_replacement)
    store = _remote_store(tmp_path, object())
    with pytest.raises(ResourceNotFoundError) as raised:
        store.replace_if_match("state/registry.json", {"revision": 2}, expected_etag='"old"')
    assert raised.value is error


def test_remote_initial_write_uses_native_create_append_flush_not_upload(tmp_path):
    """adlfs routes writes through the classic Blob API (staged-block upload
    or upload_blob), while OneLake rejects ``upload_data(overwrite=False)``
    after its create step. Initial writes stage explicit DFS create/append/flush
    operations and publish via a create-only conditional rename."""
    from azure.core import MatchConditions

    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True

    written: dict[str, bytes] = {}
    staging: dict[str, bytes] = {}
    calls: list[str] = []

    class _FakeFileClient:
        def __init__(self, path):
            self.path = path

        def get_file_properties(self):
            raise _not_found_error("BlobNotFound")

        def create_file(self, *, if_none_match):
            assert if_none_match == "*"
            calls.append("create")
            return {"etag": '"created"'}

        def append_data(self, data, *, offset, length):
            assert offset == 0
            assert length == len(data)
            calls.append("append")
            assert "state/registry.json" not in written
            staging[self.path] = data

        def flush_data(self, offset):
            assert offset == len(staging[self.path])
            calls.append("flush")
            return {"etag": '"flushed"'}

        def rename_file(self, destination, **kwargs):
            assert destination.endswith("/state/registry.json")
            assert "etag" not in kwargs
            assert kwargs["match_condition"] is MatchConditions.IfMissing
            assert kwargs["source_etag"] == '"flushed"'
            assert kwargs["source_match_condition"] is MatchConditions.IfNotModified
            written["state/registry.json"] = staging.pop(self.path)
            calls.append("rename")
            kwargs["raw_response_hook"](SimpleNamespace(
                http_response=SimpleNamespace(status_code=201, headers={"etag": '"committed"'}),
            ))

        def upload_data(self, *_args, **_kwargs):
            raise AssertionError("initial OneLake write must not use upload_data")

    class _FakeFsClient:
        file_system_name = "workspace"

        def get_file_client(self, path):
            return _FakeFileClient(path)

    store._file_system_client = _FakeFsClient()
    store._base = str(tmp_path)

    store.write("state/registry.json", {"revision": 1, "items": ["a"]}, expected_revision=0)

    [(path, data)] = written.items()
    assert path == "state/registry.json"
    assert json.loads(data.decode("utf-8")) == {"revision": 1, "items": ["a"]}
    assert calls == ["create", "append", "flush", "rename"]


def test_remote_conditional_write_rejects_a_replica_that_lost_the_race(
    tmp_path,
):
    """The storage ETag, not a process-local lock, closes the write race."""
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceModifiedError

    state = {
        "body": json.dumps({"revision": 1, "writer": "original"}).encode(),
        "etag": '"etag-1"',
    }

    class _Download:
        def __init__(self, body):
            self._body = body

        def readall(self):
            return self._body

    class _RacingFileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag=state["etag"])

        def download_file(self, *, etag, match_condition):
            assert etag == state["etag"]
            assert match_condition is MatchConditions.IfNotModified
            return _Download(state["body"])

    class _StagedFileClient:
        def create_file(self, *, if_none_match):
            assert if_none_match == "*"
            return {"etag": '"staged"'}

        def append_data(self, data, *, offset, length):
            assert offset == 0 and length == len(data)

        def flush_data(self, offset):
            return {"etag": '"staged"'}

        def delete_file(self, **kwargs):
            assert kwargs["etag"] == '"staged"'

        def rename_file(
            self,
            destination,
            *,
            etag,
            match_condition,
            source_etag,
            source_match_condition,
            raw_response_hook,
        ):
            assert match_condition is MatchConditions.IfNotModified
            assert source_match_condition is MatchConditions.IfNotModified
            assert source_etag == '"staged"'
            # A second replica commits after this writer's read but before its
            # conditional upload reaches storage.
            state["body"] = json.dumps(
                {"revision": 2, "writer": "competitor"}
            ).encode()
            state["etag"] = '"etag-2"'
            if etag != state["etag"]:
                raise ResourceModifiedError("condition not met")

    class _FakeFsClient:
        file_system_name = "workspace"

        def get_file_client(self, path):
            return (
                _RacingFileClient() if path.endswith("/state/registry.json")
                else _StagedFileClient()
            )

    stale_replica = OneLakeDocumentStore(tmp_path)
    stale_replica.is_remote = True
    stale_replica._file_system_client = _FakeFsClient()
    stale_replica._base = str(tmp_path)

    with pytest.raises(DocumentConflictError):
        stale_replica.write(
            "state/registry.json",
            {"revision": 2, "writer": "stale"},
            expected_revision=1,
        )

    assert json.loads(state["body"]) == {
        "revision": 2,
        "writer": "competitor",
    }


@pytest.mark.parametrize(
    "outcome",
    ["success", "expired", "x-ms-lease-id", "If-Match", "x-ms-source-if-match"],
)
def test_remote_replacement_conditions_rename_on_destination_lease(tmp_path, outcome):
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceModifiedError

    calls = []

    class _FileClient:
        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

        def append_data(self, data, *, offset, length):
            assert offset == 0 and length == len(data)

        def flush_data(self, _offset):
            return {"etag": '"staged"'}

        def delete_file(self, **kwargs):
            assert kwargs["etag"] == '"staged"'
            calls.append("delete-staging")

        def rename_file(self, destination, **kwargs):
            assert destination.endswith("/state/current.json")
            assert kwargs["etag"] == '"observed"'
            assert kwargs["match_condition"] is MatchConditions.IfNotModified
            assert kwargs["source_etag"] == '"staged"'
            assert kwargs["source_match_condition"] is MatchConditions.IfNotModified
            assert kwargs["lease"] == "lease-token"
            calls.append("rename")
            if outcome == "expired":
                raise ResourceModifiedError("lease expired")
            headers = {"etag": '"committed"'}
            if outcome not in {"success", "expired"}:
                headers["x-ms-rejected-headers"] = outcome
            kwargs["raw_response_hook"](SimpleNamespace(
                http_response=SimpleNamespace(status_code=201, headers=headers),
            ))

    class _FileSystem:
        file_system_name = "workspace"

        def get_file_client(self, _path):
            return _FileClient()

    store = _remote_store(tmp_path, _FileClient())
    store._file_system_client = _FileSystem()
    if outcome == "success":
        snapshot = store.replace_if_match(
            "state/current.json", {"generation": "new"},
            expected_etag='"observed"', destination_lease_id="lease-token",
        )
        assert snapshot.etag == '"committed"'
        assert calls == ["rename"]
    else:
        error = DocumentConflictError if outcome == "expired" else RuntimeError
        with pytest.raises(error):
            store.replace_if_match(
                "state/current.json", {"generation": "new"},
                expected_etag='"observed"', destination_lease_id="lease-token",
            )
        assert calls == (
            ["rename", "delete-staging"] if outcome == "expired" else ["rename"]
        )


def test_pointer_promotion_passes_lease_to_actual_document_store(tmp_path):
    from azure.core import MatchConditions

    pointer = {
        "generation": "old",
        "source_generation": "source",
        "owner_id": "previous",
        "fence": 1,
    }
    staged = bytearray()
    observed = []

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"observed"')

        def download_file(self, *, etag, match_condition):
            assert etag == '"observed"'
            assert match_condition is MatchConditions.IfNotModified
            return SimpleNamespace(readall=lambda: json.dumps(pointer).encode())

        def create_file(self, *, if_none_match):
            assert if_none_match == "*"

        def append_data(self, data, *, offset, length):
            assert offset == len(staged) and length == len(data)
            staged.extend(data)

        def flush_data(self, offset):
            assert offset == len(staged)
            return {"etag": '"staged"'}

        def rename_file(self, destination, **kwargs):
            observed.append(kwargs["lease"])
            assert kwargs["etag"] == '"observed"'
            assert kwargs["source_etag"] == '"staged"'
            kwargs["raw_response_hook"](SimpleNamespace(
                http_response=SimpleNamespace(status_code=201, headers={"etag": '"committed"'}),
            ))

    documents = _remote_store(tmp_path, _FileClient())
    publisher = AuthoritativeDatasetPublisher(
        DatasetStore(tmp_path), documents, publisher_identity="test"
    )
    conditions = GenerationPointerConditions.from_snapshot(publisher.read_pointer())
    result = publisher.conditional_promote(
        generation_id="new",
        source_generation="source",
        owner_id="next",
        fence=2,
        conditions=conditions,
        destination_lease_id="lease-token",
    )

    assert observed == ["lease-token"]
    assert result.etag == '"committed"'
    assert json.loads(staged)["active_generation"] == "new"


def test_remote_create_reports_rejected_create_condition_as_ambiguous():
    from storage.atomic_documents import _create_remote_bytes_atomic

    class _FileClient:
        def create_file(self, **_kwargs):
            pass

        def append_data(self, *_args, **_kwargs):
            pass

        def flush_data(self, _offset):
            return {"etag": '"staged"'}

        def rename_file(self, _destination, **kwargs):
            kwargs["raw_response_hook"](SimpleNamespace(http_response=SimpleNamespace(
                status_code=201,
                headers={"etag": '"committed"', "x-ms-rejected-headers": "If-None-Match"},
            )))

        def delete_file(self, **_kwargs):
            pytest.fail("the rename may already have committed")

    class _FileSystem:
        file_system_name = "workspace"

        def get_file_client(self, _path):
            return _FileClient()

    with pytest.raises(RuntimeError, match="destination may have changed"):
        _create_remote_bytes_atomic(
            _FileSystem(), "lake/Files/current.json", b"{}", name="current.json",
        )


@pytest.mark.parametrize("lease_id", ["", "  ", 17])
def test_document_replacement_rejects_invalid_lease_before_writing(tmp_path, lease_id):
    store = OneLakeDocumentStore(tmp_path)
    with pytest.raises(ValueError, match="remote destination lease"):
        store.replace_if_match(
            "state/current.json", {"generation": "new"},
            expected_etag='"observed"', destination_lease_id=lease_id,
        )
    assert not (tmp_path / "state" / "current.json").exists()


def test_remote_leased_replacement_emits_sdk_condition_headers(tmp_path):
    from azure.core.pipeline.transport import HttpResponse, HttpTransport
    from azure.core.utils import CaseInsensitiveDict
    from azure.storage.filedatalake import FileSystemClient

    class _Response(HttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = 202 if "action=append" in request.url else 201
            if "action=flush" in request.url:
                self.status_code = 200
            self.headers = CaseInsensitiveDict({"ETag": '"service-etag"', "Content-Length": "0"})
            self.reason = "OK"
            self.content_type = "application/json"

        def body(self):
            return b""

        def close(self):
            pass

    class _Transport(HttpTransport):
        def __init__(self):
            self.requests = []

        def send(self, request, **_kwargs):
            self.requests.append(request)
            return _Response(request)

        def open(self):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    transport = _Transport()
    store = _remote_store(tmp_path, object())
    store._base = "lake/Files"
    store._file_system_client = FileSystemClient(
        "https://example.dfs.core.windows.net",
        "workspace",
        credential=None,
        transport=transport,
    )
    store.replace_if_match(
        "state/current.json", {"generation": "new"}, expected_etag='"observed"',
        destination_lease_id="00000000-0000-0000-0000-000000000001",
    )
    rename = transport.requests[-1]
    assert rename.method == "PUT"
    assert rename.headers["x-ms-lease-id"] == "00000000-0000-0000-0000-000000000001"
    assert rename.headers["If-Match"] == '"observed"'
    assert rename.headers["x-ms-source-if-match"] == '"service-etag"'


def test_remote_list_names_uses_bounded_dfs_paging(tmp_path):
    class _PageIterator:
        continuation_token = "next-page"

        def __init__(self):
            self._served = False

        def __iter__(self):
            return self

        def __next__(self):
            if self._served:
                raise StopIteration
            self._served = True
            return [
                SimpleNamespace(name=f"{tmp_path}/threads/one.json", is_directory=False),
                SimpleNamespace(name=f"{tmp_path}/threads/nested", is_directory=True),
            ]

    class _Paths:
        def by_page(self, *, continuation_token):
            assert continuation_token == "prior-page"
            return _PageIterator()

    class _FakeFsClient:
        def get_paths(self, *, path, recursive, max_results):
            assert path == f"{tmp_path}/threads"
            assert recursive is True
            assert max_results == 2
            return _Paths()

    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._file_system_client = _FakeFsClient()
    store._base = str(tmp_path)

    names, continuation = store.list_names(
        "threads",
        limit=2,
        continuation="prior-page",
    )

    assert names == ["threads/one.json"]
    assert continuation == "next-page"


def test_remote_list_names_treats_missing_prefix_as_empty(tmp_path):
    from azure.core.exceptions import ResourceNotFoundError

    class _MissingPaths:
        def by_page(self, *, continuation_token):
            assert continuation_token is None
            error = ResourceNotFoundError("path not found")
            error.status_code = 404
            error.error_code = "PathNotFound"
            raise error

    class _FakeFsClient:
        def get_paths(self, *, path, recursive, max_results):
            assert path == f"{tmp_path}/missing"
            assert recursive is True
            assert max_results == 10
            return _MissingPaths()

    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._file_system_client = _FakeFsClient()
    store._base = str(tmp_path)

    assert store.list_names("missing", limit=10) == ([], None)


def test_remote_delete_rejects_etag_race(tmp_path):
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceModifiedError

    class _Download:
        def readall(self):
            return json.dumps({"revision": 1}).encode()

    class _RacingFileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"etag-1"')

        def download_file(self, *, etag, match_condition):
            assert etag == '"etag-1"'
            assert match_condition is MatchConditions.IfNotModified
            return _Download()

        def delete_file(self, *, etag, match_condition):
            assert etag == '"etag-1"'
            assert match_condition is MatchConditions.IfNotModified
            raise ResourceModifiedError("condition not met")

    class _FakeFsClient:
        def get_file_client(self, path):
            assert path == f"{tmp_path}/threads/thread.json"
            return _RacingFileClient()

    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._file_system_client = _FakeFsClient()
    store._base = str(tmp_path)

    with pytest.raises(DocumentConflictError):
        store.delete("threads/thread.json", expected_revision=1)


def test_remote_immutable_lines_split_only_on_newline(tmp_path):
    from azure.core import MatchConditions

    text = (
        '{"value":"before\u2028middle\u2029after\u0085end"}\n'
        '{"value":"unterminated\u2028line"}'
    )
    encoded = text.encode("utf-8")
    chunks = [encoded[:19], encoded[19:24], encoded[24:41], encoded[41:]]

    class _Download:
        def chunks(self):
            yield from chunks

    class _FileClient:
        def get_file_properties(self):
            return SimpleNamespace(etag='"artifact-etag"')

        def download_file(self, *, etag, match_condition):
            assert etag == '"artifact-etag"'
            assert match_condition is MatchConditions.IfNotModified
            return _Download()

    class _FsClient:
        def get_file_client(self, path):
            assert path == f"{tmp_path}/artifacts/data.jsonl"
            return _FileClient()

    store = OneLakeDocumentStore(tmp_path)
    store.is_remote = True
    store._file_system_client = _FsClient()
    store._base = str(tmp_path)

    lines = list(store.iter_text_lines_or_raise("artifacts/data.jsonl"))

    assert lines == [
        '{"value":"before\u2028middle\u2029after\u0085end"}\n',
        '{"value":"unterminated\u2028line"}',
    ]
    assert [json.loads(line)["value"] for line in lines] == [
        "before\u2028middle\u2029after\u0085end",
        "unterminated\u2028line",
    ]


def test_immutable_line_iterator_releases_store_lock_before_yield(tmp_path):
    store = OneLakeDocumentStore(tmp_path)
    store.create_text_chunks_only(
        "artifacts/data.jsonl",
        ('{"row":1}\n{"row":2}\n',),
    )
    lines = store.iter_text_lines_or_raise("artifacts/data.jsonl")

    assert next(lines) == '{"row":1}\n'
    assert store._lock.acquire(blocking=False)
    store._lock.release()
    store.put("state/other.json", {"ok": True})
    lines.close()

    assert store.read("state/other.json")["ok"] is True


def test_concurrent_read_does_not_observe_partial_write(tmp_path):
    """Regression test: a read racing a slow, in-flight write must never see
    a partially-written document. Before this fix, ``read()`` held no lock,
    so a reader landing between the local write's ``mkdir``/``write_text``
    calls (or, on OneLake, between the DFS create/append/flush steps) could
    observe a missing/truncated file, fail to parse it, and silently return
    ``{}`` -- indistinguishable from "document never existed". That made an
    existing subscription connection look "not registered" for the instant a
    concurrent sync was persisting ``sync_state``.
    """
    store = OneLakeDocumentStore(tmp_path)
    store.write("state/registry.json", {"revision": 1, "connections": ["demo"]}, expected_revision=0)

    slow_enough = threading.Event()
    release_writer = threading.Event()

    def slow_write(self, name, payload, *, expected_revision):
        # Simulate a slow persist: acquire the lock, signal the reader thread
        # it may now attempt a concurrent read, then hold the lock a bit
        # before actually touching the filesystem.
        with self._lock:
            current = int(self._read_locked(name).get("revision") or 0)
            if current != expected_revision:
                raise DocumentConflictError("stale revision")
            slow_enough.set()
            release_writer.wait(timeout=2)
            body = json.dumps(payload, indent=2, sort_keys=True) + "\n"
            path = self._path(name)
            from pathlib import Path

            local_path = Path(path)
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_text(body, encoding="utf-8")

    store.write = slow_write.__get__(store, OneLakeDocumentStore)

    results: list[dict] = []

    def reader():
        slow_enough.wait(timeout=2)
        results.append(store.read("state/registry.json"))

    reader_thread = threading.Thread(target=reader)
    reader_thread.start()

    writer_thread = threading.Thread(
        target=lambda: store.write(
            "state/registry.json",
            {"revision": 2, "connections": ["demo", "second"]},
            expected_revision=1,
        )
    )
    writer_thread.start()

    time.sleep(0.05)
    release_writer.set()
    writer_thread.join(timeout=2)
    reader_thread.join(timeout=2)

    assert len(results) == 1
    # The reader must see either the pre-write or post-write document in
    # full -- never an empty/partial one produced by observing the write
    # mid-flight.
    assert results[0] in (
        {"revision": 1, "connections": ["demo"]},
        {"revision": 2, "connections": ["demo", "second"]},
    )


def test_create_only_document_is_immutable_across_store_instances(tmp_path):
    first = OneLakeDocumentStore(tmp_path)
    second = OneLakeDocumentStore(tmp_path)

    created = first.create_only(
        "ontology/generations/generation-1/manifest.json",
        {"generation_id": "generation-1"},
    )

    assert created.payload == {"generation_id": "generation-1"}
    assert created.etag
    with pytest.raises(DocumentConflictError, match="already exists"):
        second.create_only(
            "ontology/generations/generation-1/manifest.json",
            {"generation_id": "replacement"},
        )


def test_independent_clients_cannot_both_replace_one_predecessor_etag(tmp_path):
    creator = OneLakeDocumentStore(tmp_path)
    creator.create_only("ontology/current.json", {"generation": "generation-1"})

    first = OneLakeDocumentStore(tmp_path)
    second = OneLakeDocumentStore(tmp_path)
    first_read = first.read_snapshot("ontology/current.json")
    second_read = second.read_snapshot("ontology/current.json")
    assert first_read.etag == second_read.etag

    first.replace_if_match(
        "ontology/current.json",
        {"generation": "generation-2"},
        expected_etag=first_read.etag,
    )
    with pytest.raises(DocumentConflictError, match="ETag"):
        second.replace_if_match(
            "ontology/current.json",
            {"generation": "stale-generation"},
            expected_etag=second_read.etag,
        )

    assert creator.read("ontology/current.json") == {"generation": "generation-2"}


def test_only_approved_publisher_can_open_authoritative_adapter(tmp_path):
    store = DatasetStore(tmp_path)

    with pytest.raises(PermissionError, match="approved publisher"):
        store.authoritative_publisher(
            publisher_identity="api-runtime",
            approved_publisher_identity="ontology-publisher",
        )

    adapter = store.authoritative_publisher(
        publisher_identity="ontology-publisher",
        approved_publisher_identity="ontology-publisher",
    )
    assert adapter.publisher_identity == "ontology-publisher"


def test_pointer_transition_checks_owner_fence_source_active_and_etag(tmp_path):
    adapter = DatasetStore(tmp_path).authoritative_publisher(
        publisher_identity="ontology-publisher",
        approved_publisher_identity="ontology-publisher",
    )
    initial = adapter.read_pointer()
    assert initial.pointer is None

    promoted = adapter.conditional_promote(
        generation_id="generation-1",
        source_generation="source-1",
        owner_id="writer-1",
        fence=1,
        conditions=GenerationPointerConditions.initial(),
    )
    predecessor = promoted.pointer
    assert predecessor is not None

    conditions = GenerationPointerConditions.from_snapshot(promoted)
    winner = adapter.conditional_promote(
        generation_id="generation-2",
        source_generation="source-2",
        owner_id="writer-2",
        fence=2,
        conditions=conditions,
    )
    assert winner.pointer is not None
    assert winner.pointer.active_generation == "generation-2"
    assert winner.pointer.prior_generation == "generation-1"

    stale_attempts = (
        conditions,
        GenerationPointerConditions(
            etag=winner.etag,
            owner_id="wrong-owner",
            fence=predecessor.fence,
            source_generation=predecessor.source_generation,
            active_generation=predecessor.active_generation,
        ),
        GenerationPointerConditions(
            etag=winner.etag,
            owner_id=winner.pointer.owner_id,
            fence=winner.pointer.fence,
            source_generation="wrong-source",
            active_generation=winner.pointer.active_generation,
        ),
        GenerationPointerConditions(
            etag=winner.etag,
            owner_id=winner.pointer.owner_id,
            fence=winner.pointer.fence,
            source_generation=winner.pointer.source_generation,
            active_generation="wrong-active",
        ),
    )
    for stale in stale_attempts:
        with pytest.raises(DocumentConflictError):
            adapter.conditional_promote(
                generation_id="generation-stale",
                source_generation="source-stale",
                owner_id="writer-stale",
                fence=3,
                conditions=stale,
            )

    assert adapter.read_pointer().pointer == winner.pointer


def test_read_snapshot_rejects_a_document_over_the_byte_limit(tmp_path) -> None:
    store = OneLakeDocumentStore(tmp_path)
    store.create_only("state/large.json", {"value": "x" * 64})

    assert store.read_snapshot("state/large.json", max_bytes=1024).payload["value"]
    with pytest.raises(DocumentTooLargeError):
        store.read_snapshot("state/large.json", max_bytes=16)
    with pytest.raises(ValueError, match="positive integer"):
        store.read_snapshot("state/large.json", max_bytes=0)


def test_before_commit_runs_before_the_write_and_can_abort_it(tmp_path) -> None:
    store = OneLakeDocumentStore(tmp_path)
    existed_at_guard: list[bool] = []

    def guard() -> None:
        existed_at_guard.append((tmp_path / "state" / "a.json").exists())

    created = store.create_only("state/a.json", {"v": 1}, before_commit=guard)
    store.replace_if_match(
        "state/a.json", {"v": 2}, expected_etag=created.etag, before_commit=guard
    )
    # The guard ran before the create (absent) and before the replace (present).
    assert existed_at_guard == [False, True]
    assert store.read_snapshot("state/a.json").payload == {"v": 2}

    def deny() -> None:
        raise RuntimeError("lease lost")

    snapshot = store.read_snapshot("state/a.json")
    with pytest.raises(RuntimeError, match="lease lost"):
        store.replace_if_match(
            "state/a.json", {"v": 3}, expected_etag=snapshot.etag, before_commit=deny
        )
    with pytest.raises(RuntimeError, match="lease lost"):
        store.create_only("state/b.json", {"v": 1}, before_commit=deny)
    assert store.read_snapshot("state/a.json").payload == {"v": 2}
    assert store.read_snapshot("state/b.json").etag is None
def test_pointer_promotion_passes_destination_lease_to_conditional_write(tmp_path, monkeypatch):
    adapter = DatasetStore(tmp_path).authoritative_publisher(
        publisher_identity="ontology-publisher",
        approved_publisher_identity="ontology-publisher",
    )
    initial = adapter.conditional_promote(
        generation_id="generation-1", source_generation="source-1",
        owner_id="writer-1", fence=1, conditions=GenerationPointerConditions.initial(),
    )
    observed = {}

    def replace(name, payload, **kwargs):
        observed.update(name=name, payload=payload, **kwargs)
        return SimpleNamespace(etag='"new"')

    monkeypatch.setattr(adapter._documents, "replace_if_match", replace)
    promoted = adapter.conditional_promote(
        generation_id="generation-2", source_generation="source-2",
        owner_id="writer-2", fence=2,
        conditions=GenerationPointerConditions.from_snapshot(initial),
        destination_lease_id="lease-2",
    )
    assert observed["expected_etag"] == initial.etag
    assert observed["destination_lease_id"] == "lease-2"
    assert observed["payload"] == promoted.pointer.to_payload()


def test_initial_pointer_promotion_rejects_nonexistent_destination_lease(tmp_path):
    adapter = DatasetStore(tmp_path).authoritative_publisher(
        publisher_identity="ontology-publisher",
        approved_publisher_identity="ontology-publisher",
    )
    with pytest.raises(DocumentConflictError, match="pointer that does not exist"):
        adapter.conditional_promote(
            generation_id="generation-1", source_generation="source-1",
            owner_id="writer-1", fence=1, conditions=GenerationPointerConditions.initial(),
            destination_lease_id="lease-1",
        )
    assert adapter.read_pointer().pointer is None
