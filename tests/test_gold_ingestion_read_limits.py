"""Verify bounded ingestion reads used by the Data Agent source proof."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

from ontology_discovery.gold_source_provenance import verify_gold_entity_source
from ontology_discovery.publisher import PublicationSafetyError
from ontology_discovery.source_binding import INVENTORY_GRAPH_DATASETS
from storage.bounded_reads import (
    BoundedReadConflictError,
    BoundedReadLimitError,
    BoundedReadUnsupportedError,
    read_bounded_remote_bytes,
)
from storage.datasets import DatasetStore
from storage.onelake_fs import OneLakeFileSystem
from tests.test_gold_source_provenance import _arguments
from tests.test_ontology_source_binding import _local_worker, _produce


@pytest.fixture
def generation(tmp_path):
    store = DatasetStore(tmp_path / "source")
    store.publish(
        {
            "entities/A": [{"id": "one"}],
            "entities/B": [{"id": "two"}],
        },
        {},
        {"runId": "source-1", "status": "completed"},
    )
    root = store.generations / "source-1"
    files = ("manifest.json", "entities/A.jsonl", "entities/B.jsonl")
    return store, root, files


def _read(store, *, limit):
    return store.read_verified_generation(
        "source-1",
        required_datasets={"entities/A"},
        optional_datasets={"entities/B"},
        max_total_bytes=limit,
    )


def test_local_source_budget_is_aggregate_and_exact(generation, monkeypatch):
    store, root, files = generation
    sizes = [(root / name).stat().st_size for name in files]
    limit = sum(sizes)
    assert max(sizes) < limit - 1
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda *_args, **_kwargs: pytest.fail("unbounded read attempted"),
    )
    monkeypatch.setattr(
        store,
        "generation_path",
        lambda *_args: pytest.fail("bounded reads must not enumerate generations"),
    )

    manifest, datasets = _read(store, limit=limit)
    assert manifest["runId"] == "source-1"
    assert datasets == {
        "entities/A": [{"id": "one"}],
        "entities/B": [{"id": "two"}],
    }
    with pytest.raises(BoundedReadLimitError):
        _read(store, limit=limit - 1)


def test_windows_current_alias_still_requires_the_requested_generation(
    generation, monkeypatch
):
    store, root, files = generation
    limit = sum((root / name).stat().st_size for name in files)
    if store.current.is_symlink():
        store.current.unlink()
        root.rename(store.current)
    else:
        root.rename(root.parent / "moved-source-1")
    monkeypatch.setattr("storage.datasets.sys.platform", "win32")

    assert _read(store, limit=limit)[0]["runId"] == "source-1"
    with pytest.raises(ValueError, match="manifest does not match"):
        store.read_verified_generation(
            "other",
            required_datasets={"entities/A"},
            max_total_bytes=limit,
        )


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 10**100])
def test_invalid_source_budget_fails_before_access(generation, monkeypatch, limit):
    store, _root, _files = generation
    monkeypatch.setattr(
        store,
        "generation_path",
        lambda *_args: pytest.fail("unexpected generation lookup"),
    )
    with pytest.raises(ValueError, match="positive integer"):
        _read(store, limit=limit)


def test_bounded_remote_source_does_not_use_unbounded_filesystem_calls(generation):
    _store, root, files = generation
    contents = {
        f"workspace/source/generations/source-1/{name}": (root / name).read_bytes()
        for name in files
    }
    calls = []

    def bounded(path, *, max_bytes):
        calls.append((path, max_bytes))
        value = contents[path]
        if len(value) > max_bytes:
            raise BoundedReadLimitError("source exceeds limit")
        return value

    filesystem = SimpleNamespace(
        read_bounded_bytes=bounded,
        open=lambda *_args, **_kwargs: pytest.fail("unbounded open attempted"),
        exists=lambda *_args: pytest.fail("generation listing attempted"),
    )
    store = DatasetStore.__new__(DatasetStore)
    store.is_remote = True
    store.generations = "workspace/source/generations"
    store.fs = filesystem
    total = sum(map(len, contents.values()))

    assert _read(store, limit=total)[1]["entities/B"] == [{"id": "two"}]
    assert [path.rsplit("/source-1/", 1)[1] for path, _ in calls] == list(files)
    assert calls[-1][1] == len(contents[calls[-1][0]])
    with pytest.raises(BoundedReadLimitError):
        _read(store, limit=total - 1)


def test_bounded_remote_source_refuses_legacy_filesystem():
    store = DatasetStore.__new__(DatasetStore)
    store.is_remote = True
    store.generations = "workspace/source/generations"
    store.fs = SimpleNamespace(
        open=lambda *_args, **_kwargs: pytest.fail("unbounded open attempted"),
        exists=lambda *_args: pytest.fail("generation listing attempted"),
    )
    with pytest.raises(BoundedReadUnsupportedError):
        _read(store, limit=1024)


def test_bounded_remote_source_rejects_a_reader_that_returns_too_many_bytes():
    store = DatasetStore.__new__(DatasetStore)
    store.is_remote = True
    store.generations = "workspace/source/generations"
    store.fs = SimpleNamespace(read_bounded_bytes=lambda _path, **_kwargs: b"too long")
    with pytest.raises(BoundedReadLimitError):
        _read(store, limit=3)


def test_real_source_proof_requires_an_aggregate_ingestion_budget(tmp_path, monkeypatch):
    clock, ingestion, dispatches, dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(now=clock[0])["succeeded"] == 1
    arguments = _arguments(
        reader=materializer.reader,
        publication=publication,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
    )
    ingestion_generation = dispatch["candidate"]["source_binding"]["ingestion_generation"]
    directory = Path(ingestion.config.output_dir) / "generations" / ingestion_generation
    manifest, _ = ingestion.store.read_verified_generation(
        ingestion_generation,
        required_datasets=INVENTORY_GRAPH_DATASETS,
        optional_datasets={"entities/Situation"},
    )
    names = set(INVENTORY_GRAPH_DATASETS)
    names.update({"entities/Situation"}.intersection(manifest["datasets"]))
    size = (directory / "manifest.json").stat().st_size + sum(
        (directory / f"{name}.jsonl").stat().st_size for name in names
    )

    proof = verify_gold_entity_source(
        **{**arguments, "max_ingestion_generation_bytes": size}
    )
    assert proof.ingestion_generation == ingestion_generation
    with pytest.raises(PublicationSafetyError, match="gold_ingestion_source_limit"):
        verify_gold_entity_source(
            **{**arguments, "max_ingestion_generation_bytes": size - 1}
        )


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 10**100])
def test_invalid_gold_ingestion_budget_fails_before_reads(tmp_path, limit):
    arguments = _arguments(
        reader=SimpleNamespace(),
        publication=SimpleNamespace(),
        source_root=tmp_path,
        clock=lambda: pytest.fail("unexpected clock read"),
    )
    arguments["max_ingestion_generation_bytes"] = limit
    with pytest.raises(PublicationSafetyError, match="gold_source_configuration_invalid"):
        verify_gold_entity_source(**arguments)


def test_source_freshness_is_rechecked_after_final_pointer_reads(tmp_path, monkeypatch):
    clock, ingestion, dispatches, _dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(now=clock[0])["succeeded"] == 1
    arguments = _arguments(
        reader=materializer.reader,
        publication=publication,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
    )
    original = publication.read_pointer
    count = 0

    def delayed_pointer(*, max_bytes):
        nonlocal count
        count += 1
        result = original(max_bytes=max_bytes)
        if count == 2:
            clock[0] += timedelta(hours=4)
        return result

    monkeypatch.setattr(publication, "read_pointer", delayed_pointer)
    with pytest.raises(PublicationSafetyError, match="ingestion_source_stale_or_future"):
        verify_gold_entity_source(**arguments)


class _RemoteFile:
    def __init__(
        self, body=b"source", *, size=None, etag='"observed"', resource_type="file"
    ):
        self.body = body
        self.size = len(body) if size is None else size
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


def test_onelake_raw_read_uses_the_same_range_and_etag_contract():
    client = _RemoteFile()
    filesystem = OneLakeFileSystem.__new__(OneLakeFileSystem)
    filesystem.workspace = "workspace"
    filesystem._client = SimpleNamespace(get_file_client=lambda _path: client)

    assert filesystem.read_bounded_bytes("workspace/lake/file", max_bytes=6) == b"source"
    assert client.downloads == [{
        "offset": 0,
        "length": 7,
        "etag": '"observed"',
        "match_condition": MatchConditions.IfNotModified,
        "decompress": False,
    }]
    with pytest.raises(BoundedReadLimitError):
        filesystem.read_bounded_bytes("workspace/lake/file", max_bytes=5)
    assert len(client.downloads) == 1


def test_empty_remote_file_uses_conditional_type_metadata_without_a_range_request():
    client = _RemoteFile(body=b"")
    assert read_bounded_remote_bytes(client, max_bytes=0) == (b"", '"observed"')
    assert client.downloads == []
    assert client.properties_calls[1]["etag"] == '"observed"'
    assert client.properties_calls[1]["match_condition"] is MatchConditions.IfNotModified


@pytest.mark.parametrize("resource_type", ["directory", "", None])
def test_empty_remote_read_rejects_directory_or_unknown_type(resource_type):
    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(
            _RemoteFile(body=b"", resource_type=resource_type), max_bytes=0
        )


def test_empty_remote_read_rejects_a_conditional_etag_race():
    class _Changed(_RemoteFile):
        def get_file_properties(self, **kwargs):
            if kwargs:
                raise ResourceModifiedError("changed")
            return super().get_file_properties()

    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(_Changed(body=b""), max_bytes=0)


def test_empty_remote_read_uses_sdk_conditional_properties_headers():
    from azure.core.pipeline.transport import HttpResponse, HttpTransport
    from azure.core.utils import CaseInsensitiveDict
    from azure.storage.filedatalake import DataLakeFileClient

    class _Response(HttpResponse):
        def __init__(self, request):
            super().__init__(request, None)
            self.status_code = 200
            self.headers = CaseInsensitiveDict({
                "Content-Length": "0",
                "ETag": '"observed"',
                "x-ms-resource-type": "file",
                "x-ms-blob-type": "BlockBlob",
            })
            self.reason = "OK"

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


@pytest.mark.parametrize(
    ("size", "etag", "body", "error"),
    [
        (None, '"observed"', b"ab", BoundedReadConflictError),
        (True, '"observed"', b"ab", BoundedReadConflictError),
        (2, "", b"ab", BoundedReadConflictError),
        (2, "*", b"ab", BoundedReadConflictError),
        (3, '"observed"', b"ab", BoundedReadConflictError),
        (2, '"observed"', b"too large", BoundedReadLimitError),
    ],
)
def test_raw_remote_read_rejects_unreliable_metadata(size, etag, body, error):
    client = _RemoteFile(body=body, etag=etag)
    client.size = size
    with pytest.raises(error):
        read_bounded_remote_bytes(client, max_bytes=4)


def test_raw_remote_read_rejects_etag_race():
    class _Changed(_RemoteFile):
        def download_file(self, **_kwargs):
            raise ResourceModifiedError("changed")

    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(_Changed(), max_bytes=8)


def test_raw_remote_read_rejects_disappearance_after_metadata():
    error = ResourceNotFoundError("missing")
    error.status_code = 404
    error.error_code = "PathNotFound"

    class _Disappeared(_RemoteFile):
        def download_file(self, **_kwargs):
            raise error

    with pytest.raises(BoundedReadConflictError):
        read_bounded_remote_bytes(_Disappeared(), max_bytes=8)


def test_raw_remote_read_preserves_inactive_capacity_error():
    error = ResourceNotFoundError("unavailable")
    error.status_code = 404
    error.error_code = "CapacityNotActive"

    class _Inactive(_RemoteFile):
        def download_file(self, **_kwargs):
            raise error

    with pytest.raises(ResourceNotFoundError) as raised:
        read_bounded_remote_bytes(_Inactive(), max_bytes=8)
    assert raised.value is error
