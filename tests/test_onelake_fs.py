"""OneLake DFS-native filesystem.

The behaviour that matters here is negative: none of these operations may fall
back to a classic Blob Service call, because OneLake answers those with
``IncorrectEndpointError`` and that is exactly what broke dataset publication
during a subscription sync. The fakes below therefore model the DFS surface
only -- ``get_paths``/``get_file_client``/``get_directory_client`` -- and any
attempt to reach for a Blob-flavoured API raises.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pyarrow.parquet as pq
import pytest
from azure.core.exceptions import (
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.core.pipeline.transport import HttpResponse, HttpTransport
from azure.storage.filedatalake import DataLakeDirectoryClient

from storage.datasets import (
    COMBINED_ACTIVATION_QUERY_VERSION,
    SOURCE_PROVENANCE_CONTRACT,
    DatasetStore,
)
from storage.onelake_fs import OneLakeFileSystem

WORKSPACE = "workspace-id"


def _not_found_error(code, *, status=404):
    error = ResourceNotFoundError("OneLake request failed")
    error.status_code = status
    error.error_code = code
    return error


class FakePathEntry:
    def __init__(self, name: str, is_directory: bool = False, size: int = 0) -> None:
        self.name = name
        self.is_directory = is_directory
        self.content_length = size
        self.last_modified = datetime(2026, 1, 1, tzinfo=UTC)


class FakeFileClient:
    def __init__(self, backend: FakeFileSystemClient, path: str) -> None:
        self._backend = backend
        self._store = backend.files
        self._path = path

    def exists(self) -> bool:
        return self._path in self._store

    def get_file_properties(self):
        if self._path not in self._store:
            raise _not_found_error("BlobNotFound")
        return SimpleNamespace()

    def create_file(self) -> None:
        self._store[self._path] = b""

    def append_data(self, content, *, offset: int, length: int) -> None:
        payload = bytes(content)
        assert length == len(payload)
        assert offset == len(self._store[self._path])
        self._store[self._path] += payload
        self._backend.append_sizes.append(length)

    def flush_data(self, position: int, *, close: bool = False) -> None:
        assert position == len(self._store[self._path])
        self._backend.flush_positions.append(position)
        self._backend.flush_close_flags.append(close)

    def upload_data(self, content, *, overwrite: bool = False) -> None:
        assert overwrite is True
        payload = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        self._store[self._path] = payload
        self._backend.whole_upload_sizes.append(len(payload))

    def download_file(self):
        if self._path not in self._store:
            raise _not_found_error("BlobNotFound")
        payload = self._store[self._path]
        return type("_Download", (), {"readall": lambda _self: payload})()

    def delete_file(self) -> None:
        self._store.pop(self._path, None)

    def rename_file(self, new_name: str) -> None:
        target = new_name.split("/", 1)[1]
        self._store[target] = self._store.pop(self._path, b"")

    # Blob-only surface -- reaching for any of these is the bug under test.
    def stage_block(self, *_args, **_kwargs):
        raise AssertionError("staged-block upload is a Blob-only call")

    def upload_blob(self, *_args, **_kwargs):
        raise AssertionError("upload_blob is a Blob-only call")


class FakeDirectoryClient:
    def __init__(self, directories: set[str], path: str) -> None:
        self._directories = directories
        self._path = path

    def create_directory(self, *, if_none_match: str) -> None:
        assert if_none_match == "*"
        if self._path in self._directories:
            error = ResourceModifiedError(self._path)
            error.status_code = 412
            error.error_code = "ConditionNotMet"
            raise error
        self._directories.add(self._path)

    def delete_directory(self) -> None:
        self._directories.discard(self._path)


class FakeFileSystemClient:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.directories: set[str] = set()
        self.append_sizes: list[int] = []
        self.flush_positions: list[int] = []
        self.flush_close_flags: list[bool] = []
        self.whole_upload_sizes: list[int] = []

    def get_file_client(self, path: str) -> FakeFileClient:
        return FakeFileClient(self, path)

    def get_directory_client(self, path: str) -> FakeDirectoryClient:
        return FakeDirectoryClient(self.directories, path)

    def get_paths(self, path=None, recursive: bool = False):
        prefix = f"{path}/" if path else ""
        known: set[str] = set()
        for name in {*self.directories, *(key.rsplit("/", 1)[0] for key in self.files)}:
            parts = name.split("/")
            for index in range(1, len(parts) + 1):
                known.add("/".join(parts[:index]))
        if path and path not in known:
            raise _not_found_error("PathNotFound")
        seen: set[str] = set()
        for name in sorted({*self.files, *self.directories}):
            if not name.startswith(prefix) or name == path:
                continue
            remainder = name[len(prefix) :]
            head = remainder.split("/", 1)[0]
            full = f"{prefix}{head}"
            if full in seen:
                continue
            seen.add(full)
            is_directory = full in self.directories or "/" in remainder
            yield FakePathEntry(
                full, is_directory=is_directory, size=len(self.files.get(full, b""))
            )

    # Blob-only surface.
    def list_blobs(self, *_args, **_kwargs):
        raise AssertionError("list_blobs is a Blob-only call")


@pytest.fixture()
def filesystem(monkeypatch) -> OneLakeFileSystem:
    backend = FakeFileSystemClient()
    monkeypatch.setattr(
        "azure.storage.filedatalake.FileSystemClient",
        lambda **_kwargs: backend,
    )
    instance = OneLakeFileSystem(WORKSPACE, credential=object())
    instance.backend = backend  # type: ignore[attr-defined]
    return instance


def _path(*parts: str) -> str:
    return "/".join([WORKSPACE, *parts])


def test_write_then_read_round_trips_text(filesystem: OneLakeFileSystem) -> None:
    with filesystem.open(_path("lakehouse/Files/a.json"), "wt") as handle:
        handle.write('{"ok": true}')

    with filesystem.open(_path("lakehouse/Files/a.json"), "rt") as handle:
        assert handle.read() == '{"ok": true}'


def test_write_then_read_round_trips_bytes(filesystem: OneLakeFileSystem) -> None:
    with filesystem.open(_path("lakehouse/Files/a.parquet"), "wb") as handle:
        handle.write(b"PAR1")

    with filesystem.open(_path("lakehouse/Files/a.parquet"), "rb") as handle:
        assert handle.read() == b"PAR1"


def test_write_streams_bounded_dfs_chunks(
    filesystem: OneLakeFileSystem,
    monkeypatch,
) -> None:
    monkeypatch.setattr("storage.onelake_fs._UPLOAD_CHUNK_BYTES", 4)

    with filesystem.open(
        _path("lakehouse/Files/chunked.bin"),
        "wb",
        streaming=True,
    ) as handle:
        handle.write(b"0123456789")

    assert filesystem.backend.append_sizes == [4, 4, 2]  # type: ignore[attr-defined]
    assert filesystem.backend.flush_positions == [10]  # type: ignore[attr-defined]
    assert filesystem.backend.flush_close_flags == [True]  # type: ignore[attr-defined]
    assert filesystem.backend.whole_upload_sizes == []  # type: ignore[attr-defined]
    with filesystem.open(_path("lakehouse/Files/chunked.bin"), "rb") as handle:
        assert handle.read() == b"0123456789"


def test_remote_dataset_writer_streams_jsonl_and_parquet(
    filesystem: OneLakeFileSystem,
    monkeypatch,
) -> None:
    monkeypatch.setattr("storage.onelake_fs._UPLOAD_CHUNK_BYTES", 64)
    store = DatasetStore.__new__(DatasetStore)
    store.is_remote = True
    store.fs = filesystem
    rows = [
        {"id": f"resource-{index}", "payload": {"value": "x" * 128}}
        for index in range(17)
    ]

    store._write_dataset(
        _path("lakehouse/Files/generations/run-1"),
        "entities/Resource",
        rows,
    )

    assert max(filesystem.backend.append_sizes) <= 64  # type: ignore[attr-defined]
    assert filesystem.backend.whole_upload_sizes == []  # type: ignore[attr-defined]
    with filesystem.open(
        _path("lakehouse/Files/generations/run-1/entities/Resource.parquet"),
        "rb",
    ) as handle:
        assert pq.read_table(handle).num_rows == len(rows)


def test_remote_dataset_store_retains_all_immutable_generations(
    filesystem: OneLakeFileSystem,
) -> None:
    root = _path("lakehouse/Files/source")
    store = DatasetStore.__new__(DatasetStore)
    store.retain_raw_queries = False
    store._document_root = root
    store._guarded_publication = None
    store.is_remote = True
    store.uri_root = root
    store.fs = filesystem
    store.root = root
    store.generations = f"{root}/generations"
    store.uri_generations = store.generations
    store.current = f"{root}/current"
    store.pointer_path = f"{root}/current.json"
    store.hash_path = f"{root}/state/dataset_hashes.json"

    for index in range(5):
        store.publish(
            {"entities/Resource": [{"id": f"resource-{index}"}]},
            {},
            {"runId": f"remote-run-{index}", "status": "completed"},
            ontology={},
        )

    retained = {
        path.rsplit("/", 1)[-1]
        for path in filesystem.ls(store.generations)
        if filesystem.isdir(path)
    }
    assert retained == {f"remote-run-{index}" for index in range(5)}
    assert all(
        store.generation_path(f"remote-run-{index}") is not None
        for index in range(5)
    )
    manifest, datasets = store.read_verified_generation(
        "remote-run-4", required_datasets={"entities/Resource"}
    )
    assert manifest["runId"] == "remote-run-4"
    assert datasets["entities/Resource"] == [{"id": "resource-4"}]
    with filesystem.open(f"{store.generations}/remote-run-4/entities/Resource.jsonl", "wt") as handle:
        handle.write('{"id":"tampered"}\n')
    with pytest.raises(ValueError, match="integrity hash mismatch"):
        store.read_verified_generation(
            "remote-run-4", required_datasets={"entities/Resource"}
        )


def test_verified_generation_can_read_all_rows_from_a_bound_alias(tmp_path) -> None:
    store = DatasetStore(tmp_path)
    store.publish(
        {"entities/Resource": [{"id": "resource"}]},
        {},
        {"runId": "source-run", "status": "completed"},
        ontology={"version": 1},
    )
    (store.generations / "source-run").rename(store.generations / "retained-alias")

    manifest, datasets = store.read_verified_generation(
        "retained-alias", expected_run_id="source-run"
    )
    assert manifest["runId"] == "source-run"
    assert datasets["entities/Resource"] == [{"id": "resource"}]
    assert datasets["ontology/ontology"] == [{"version": 1}]
    with pytest.raises(ValueError, match="manifest does not match"):
        store.read_verified_generation("retained-alias", expected_run_id="another-run")


@pytest.mark.parametrize("max_total_bytes", [None, 1_000_000])
def test_verified_generation_rejects_directory_outside_root(tmp_path, max_total_bytes) -> None:
    source = DatasetStore(tmp_path / "source")
    source.publish(
        {"entities/Resource": []},
        {},
        {"runId": "external", "status": "completed"},
        ontology={},
    )
    store = DatasetStore(tmp_path / "target")
    (store.generations / "external").symlink_to(
        source.generations / "external", target_is_directory=True
    )
    with pytest.raises(ValueError):
        store.read_verified_generation("external", max_total_bytes=max_total_bytes)


def test_combined_generation_preserves_source_provenance_validation(tmp_path) -> None:
    store = DatasetStore(tmp_path)
    metadata = {
        "runId": "combined",
        "status": "completed",
        "queryVersion": COMBINED_ACTIVATION_QUERY_VERSION,
        "sourceConnectionIds": ["connection"],
        "sourceRunIds": ["source-run"],
        "sourceProvenance": {
            "contract": SOURCE_PROVENANCE_CONTRACT,
            "sources": [{
                "connectionId": "connection",
                "runId": "source-run",
                "manifestIntegrityHash": "a" * 64,
                "startedAt": "2026-01-01T00:00:00+00:00",
                "completedAt": "2026-01-01T00:01:00+00:00",
                "subscriptions": ["subscription"],
                "queryVersion": "discovery-v1",
                "representation": "normalized_snapshot",
            }],
        },
    }
    store.publish({"entities/Resource": []}, {}, metadata, ontology={})
    assert store.verify_combined_activation_generation("combined")["runId"] == "combined"

    manifest_path = store.generations / "combined" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["sourceProvenance"]["sources"][0]["connectionId"] = "other"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="provenance identities mismatch"):
        store.verify_combined_activation_generation("combined")


def test_exists_distinguishes_present_and_missing(filesystem: OneLakeFileSystem) -> None:
    with filesystem.open(_path("lakehouse/Files/a.json"), "wt") as handle:
        handle.write("{}")

    assert filesystem.exists(_path("lakehouse/Files/a.json")) is True
    assert filesystem.exists(_path("lakehouse/Files/missing.json")) is False


def test_reading_a_missing_file_raises_file_not_found(filesystem: OneLakeFileSystem) -> None:
    with pytest.raises(FileNotFoundError):
        filesystem.open(_path("lakehouse/Files/missing.json"), "rt")


@pytest.mark.parametrize("code", ["CapacityNotActive", "NotFound", None])
@pytest.mark.parametrize("operation", ["exists", "isdir", "info", "open", "ls", "rm"])
def test_unavailable_paths_are_not_treated_as_missing(
    filesystem: OneLakeFileSystem, monkeypatch, code, operation,
) -> None:
    error = _not_found_error(code)

    class _FileClient:
        def exists(self):
            return False

        def get_file_properties(self):
            raise error

        def download_file(self):
            raise error

        def delete_file(self):
            raise error

    def fail_listing(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(filesystem.backend, "get_file_client", lambda _path: _FileClient())
    monkeypatch.setattr(filesystem.backend, "get_paths", fail_listing)
    with pytest.raises(ResourceNotFoundError) as raised:
        getattr(filesystem, operation)(_path("lakehouse/Files/missing.json"))
    assert raised.value is error


@pytest.mark.parametrize("operation", ["exists", "isdir", "info", "ls", "rm"])
def test_non_not_found_http_errors_are_not_treated_as_missing(
    filesystem: OneLakeFileSystem, monkeypatch, operation,
) -> None:
    from azure.core.exceptions import HttpResponseError

    error = HttpResponseError("service unavailable")
    error.status_code = 503

    class _FileClient:
        def exists(self):
            raise error

        def get_file_properties(self):
            raise error

    def fail_listing(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(filesystem.backend, "get_file_client", lambda _path: _FileClient())
    monkeypatch.setattr(filesystem.backend, "get_paths", fail_listing)
    with pytest.raises(HttpResponseError) as raised:
        getattr(filesystem, operation)(_path("lakehouse/Files/file.json"))
    assert raised.value is error


@pytest.mark.parametrize("is_directory", [False, True])
def test_delete_surfaces_capacity_failure_after_path_lookup(
    filesystem: OneLakeFileSystem, monkeypatch, is_directory,
) -> None:
    error = _not_found_error("CapacityNotActive")
    path = _path("lakehouse/Files/target")
    monkeypatch.setattr(filesystem, "isdir", lambda _path: is_directory)

    class _PathClient:
        def delete_file(self):
            raise error

        def delete_directory(self):
            raise error

    monkeypatch.setattr(filesystem.backend, "get_file_client", lambda _path: _PathClient())
    monkeypatch.setattr(filesystem.backend, "get_directory_client", lambda _path: _PathClient())
    with pytest.raises(ResourceNotFoundError) as raised:
        filesystem.rm(path)
    assert raised.value is error


def test_exists_does_not_lose_the_sdk_404_error_code(
    filesystem: OneLakeFileSystem, monkeypatch,
) -> None:
    error = _not_found_error("CapacityNotActive")

    class _FileClient:
        def exists(self):
            return False

        def get_file_properties(self):
            raise error

    monkeypatch.setattr(filesystem.backend, "get_file_client", lambda _path: _FileClient())
    monkeypatch.setattr(filesystem.backend, "get_paths", lambda **_kwargs: [])
    with pytest.raises(ResourceNotFoundError) as raised:
        filesystem.exists(_path("lakehouse/Files/missing.json"))
    assert raised.value is error


@pytest.mark.parametrize("consumer", ["ingestion_state", "dataset_mapper", "current_generation"])
def test_unavailable_filesystem_does_not_create_empty_source_state(
    filesystem: OneLakeFileSystem, monkeypatch, consumer,
) -> None:
    from fabric.dataset_mapper import _read_jsonl
    from onboarding.ingestion_state import StateStore

    error = _not_found_error("CapacityNotActive")

    class _FileClient:
        def get_file_properties(self):
            raise error

    monkeypatch.setattr(filesystem.backend, "get_file_client", lambda _path: _FileClient())
    with pytest.raises(ResourceNotFoundError) as raised:
        if consumer == "ingestion_state":
            state = StateStore.__new__(StateStore)
            state.fs = filesystem
            state.path = _path("lakehouse/Files/state/state.json")
            state.load()
        elif consumer == "dataset_mapper":
            _read_jsonl(filesystem, _path("lakehouse/Files/entities.jsonl"))
        else:
            store = DatasetStore.__new__(DatasetStore)
            store.is_remote = True
            store.fs = filesystem
            store.pointer_path = _path("lakehouse/Files/current.json")
            store.current_generation()
    assert raised.value is error


def test_makedirs_is_idempotent_when_exist_ok(filesystem: OneLakeFileSystem) -> None:
    filesystem.makedirs(_path("lakehouse/Files/generations"), exist_ok=True)
    filesystem.makedirs(_path("lakehouse/Files/generations"), exist_ok=True)

    assert filesystem.isdir(_path("lakehouse/Files/generations")) is True


def test_makedirs_propagates_conflict_when_not_exist_ok(
    filesystem: OneLakeFileSystem,
) -> None:
    filesystem.makedirs(_path("lakehouse/Files/generations"), exist_ok=True)

    with pytest.raises(ResourceExistsError):
        filesystem.makedirs(_path("lakehouse/Files/generations"), exist_ok=False)


def test_makedirs_sends_conditional_sdk_request(
    filesystem: OneLakeFileSystem, monkeypatch,
) -> None:
    class Response(HttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = 201
            self.headers = {"etag": '"created"', "x-ms-request-id": "test"}

        def body(self):
            return b""

        def close(self):
            pass

    class Transport(HttpTransport):
        def __init__(self):
            self.request = None

        def send(self, request, **_kwargs):
            self.request = request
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
    directory = DataLakeDirectoryClient(
        "https://example.dfs.core.windows.net",
        "workspace",
        "lakehouse/Files/generations",
        credential=None,
        transport=transport,
    )
    monkeypatch.setattr(
        filesystem.backend,  # type: ignore[attr-defined]
        "get_directory_client",
        lambda _path: directory,
    )

    filesystem.makedirs(_path("lakehouse/Files/generations"), exist_ok=True)

    assert transport.request.method == "PUT"
    assert transport.request.headers["If-None-Match"] == "*"
    assert "resource=directory" in transport.request.url


def test_makedirs_does_not_hide_unrelated_path_conflicts(
    filesystem: OneLakeFileSystem, monkeypatch,
) -> None:
    error = ResourceExistsError("conflicting path")
    error.status_code = 409
    error.error_code = "PathConflict"

    class ConflictingDirectory:
        def create_directory(self, **_kwargs):
            raise error

    monkeypatch.setattr(
        filesystem.backend,  # type: ignore[attr-defined]
        "get_directory_client",
        lambda _path: ConflictingDirectory(),
    )
    with pytest.raises(ResourceExistsError) as raised:
        filesystem.makedirs(_path("lakehouse/Files/generations"), exist_ok=True)
    assert raised.value is error


def test_ls_returns_workspace_qualified_paths(filesystem: OneLakeFileSystem) -> None:
    for name in ("one", "two"):
        with filesystem.open(_path(f"lakehouse/Files/gen/{name}.json"), "wt") as handle:
            handle.write("{}")

    listed = filesystem.ls(_path("lakehouse/Files/gen"))

    assert listed == [
        _path("lakehouse/Files/gen/one.json"),
        _path("lakehouse/Files/gen/two.json"),
    ]


def test_ls_of_missing_directory_is_empty(filesystem: OneLakeFileSystem) -> None:
    assert filesystem.ls(_path("lakehouse/Files/nope")) == []


def test_listed_paths_round_trip_back_into_info(filesystem: OneLakeFileSystem) -> None:
    """``_cleanup_generations`` feeds ``ls`` output straight into ``info``."""
    with filesystem.open(_path("lakehouse/Files/gen/one.json"), "wt") as handle:
        handle.write("{}")

    (listed,) = filesystem.ls(_path("lakehouse/Files/gen"))

    assert filesystem.info(listed)["type"] == "file"


def test_info_reports_mtime_for_generation_sorting(filesystem: OneLakeFileSystem) -> None:
    with filesystem.open(_path("lakehouse/Files/gen/one.json"), "wt") as handle:
        handle.write("{}")

    assert filesystem.info(_path("lakehouse/Files/gen/one.json"))["mtime"] > 0


def test_info_raises_for_missing_path(filesystem: OneLakeFileSystem) -> None:
    with pytest.raises(FileNotFoundError):
        filesystem.info(_path("lakehouse/Files/missing.json"))


def test_rm_removes_a_file(filesystem: OneLakeFileSystem) -> None:
    with filesystem.open(_path("lakehouse/Files/a.json"), "wt") as handle:
        handle.write("{}")

    filesystem.rm(_path("lakehouse/Files/a.json"))

    assert filesystem.exists(_path("lakehouse/Files/a.json")) is False


def test_rm_of_missing_path_is_silent(filesystem: OneLakeFileSystem) -> None:
    filesystem.rm(_path("lakehouse/Files/missing.json"))


def test_mv_relocates_content(filesystem: OneLakeFileSystem) -> None:
    with filesystem.open(_path("lakehouse/Files/.tmp"), "wt") as handle:
        handle.write("payload")

    filesystem.mv(_path("lakehouse/Files/.tmp"), _path("lakehouse/Files/state.json"))

    assert filesystem.exists(_path("lakehouse/Files/.tmp")) is False
    with filesystem.open(_path("lakehouse/Files/state.json"), "rt") as handle:
        assert handle.read() == "payload"


def test_resolve_fs_selects_the_dfs_native_backend(monkeypatch) -> None:
    """The regression guard: OneLake roots must not resolve to adlfs."""
    monkeypatch.setattr(
        "azure.storage.filedatalake.FileSystemClient", lambda **_kwargs: FakeFileSystemClient()
    )
    monkeypatch.setattr(
        "azure.identity.DefaultAzureCredential", lambda *_args, **_kwargs: object()
    )
    from storage.fs import resolve_fs

    filesystem, root = resolve_fs(
        "abfss://workspace-id@onelake.dfs.fabric.microsoft.com/lakehouse-id/Files/aiops"
    )

    assert isinstance(filesystem, OneLakeFileSystem)
    assert root == "workspace-id/lakehouse-id/Files/aiops"


def test_fenced_remote_publish_bypasses_subclass_publish_overrides(monkeypatch) -> None:
    from contextlib import contextmanager

    class GraphStore(DatasetStore):
        def publish(self, graph, query_results, run_metadata):
            raise AssertionError("fenced publication must not re-enter the subclass")

    store = GraphStore.__new__(GraphStore)
    store._guarded_publication = None
    store.is_remote = True
    seen = {}

    @contextmanager
    def fenced(self, assert_lock_held):
        self._guarded_publication = SimpleNamespace(
            assert_held=lambda: None, documents="docs", snapshots={}, leases={}
        )
        try:
            yield
        finally:
            self._guarded_publication = None

    def publish_locked(self, datasets, query_results, run_metadata, **kwargs):
        seen.update(kwargs)
        return {"published": True}

    monkeypatch.setattr(DatasetStore, "fenced", fenced)
    monkeypatch.setattr(DatasetStore, "_publish", publish_locked)

    held = lambda: None
    result = DatasetStore.publish(store, {}, {}, {}, ontology={}, assert_lock_held=held)

    assert result == {"published": True}
    assert seen["guarded_documents"] == "docs"
    assert seen["ontology"] == {}
