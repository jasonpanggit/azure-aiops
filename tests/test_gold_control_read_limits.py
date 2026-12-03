"""Bound publication controls before using them as Gold source evidence."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from azure.core.exceptions import ResourceNotFoundError

from ontology_discovery.gold_source_provenance import verify_gold_entity_source
from ontology_discovery.maintenance_materialization import ProductReceiptStore
from ontology_discovery.publisher import PublicationSafetyError
from storage.bounded_reads import BoundedReadConflictError, BoundedReadLimitError
from storage.onelake_documents import OneLakeDocumentStore
from tests.test_gold_source_provenance import _arguments
from tests.test_ontology_source_binding import _local_worker, _produce

_PREFIX = "maintenance/products/generation-1/"
_BASE = "lake/Files/publication"


def test_local_complete_listing_counts_all_entries_without_recursive_scan(tmp_path, monkeypatch):
    directory = tmp_path / _PREFIX
    directory.mkdir(parents=True)
    (directory / "00000001.json").write_text("{}")
    (directory / ".00000002.json.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.tmp").write_text("")
    store = OneLakeDocumentStore(tmp_path)
    monkeypatch.setattr(
        Path,
        "rglob",
        lambda *_args, **_kwargs: pytest.fail("unbounded recursive scan attempted"),
    )

    names = store.list_flat_names_bounded(_PREFIX, max_entries=2)
    assert len(names) == 2
    with pytest.raises(BoundedReadLimitError):
        store.list_flat_names_bounded(_PREFIX, max_entries=1)


def test_local_complete_listing_counts_lock_files_and_rejects_nested_paths(tmp_path):
    directory = tmp_path / _PREFIX
    directory.mkdir(parents=True)
    (directory / "00000001.json").write_text("{}")
    (directory / "00000001.json.lock").write_text("")
    store = OneLakeDocumentStore(tmp_path)

    assert store.list_flat_names_bounded(_PREFIX, max_entries=2) == [
        f"{_PREFIX}00000001.json"
    ]
    with pytest.raises(BoundedReadLimitError):
        store.list_flat_names_bounded(_PREFIX, max_entries=1)
    (directory / "unexpected").mkdir()
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(_PREFIX, max_entries=3)


class _Pages:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.continuation_token = None

    def __iter__(self):
        return self

    def __next__(self):
        chunk = next(self.chunks)
        if isinstance(chunk, Exception):
            raise chunk
        entries, self.continuation_token = chunk
        return iter(entries)


def _remote_store(chunks):
    pages = _Pages(chunks)
    requests = []

    def get_paths(*, path, recursive, max_results):
        requests.append((path, recursive, max_results))
        return SimpleNamespace(by_page=lambda **_kwargs: pages)

    store = OneLakeDocumentStore(
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/publication"
    )
    store._base = _BASE
    store._file_system_client = SimpleNamespace(get_paths=get_paths)
    return store, requests


def _entry(name, *, directory=False):
    return SimpleNamespace(name=f"{_BASE}/{_PREFIX}{name}", is_directory=directory)


def test_remote_complete_listing_reads_all_bounded_pages():
    store, requests = _remote_store([
        ([_entry("00000001.json")], "page-two"),
        ([_entry("00000002.json")], None),
    ])
    assert store.list_flat_names_bounded(_PREFIX, max_entries=2) == [
        f"{_PREFIX}00000001.json",
        f"{_PREFIX}00000002.json",
    ]
    assert requests == [(f"{_BASE}/{_PREFIX.rstrip('/')}", True, 3)]


def test_remote_complete_listing_uses_installed_sdk_pagination():
    from azure.core.pipeline.transport import HttpResponse, HttpTransport
    from azure.core.utils import CaseInsensitiveDict
    from azure.storage.filedatalake import FileSystemClient

    class _Response(HttpResponse):
        def __init__(self, request, entries, continuation):
            super().__init__(request, None)
            self.status_code = 200
            self.headers = CaseInsensitiveDict({"Content-Type": "application/json"})
            if continuation:
                self.headers["x-ms-continuation"] = continuation
            self.reason = "OK"
            self._body = json.dumps({"paths": entries}).encode()

        def body(self):
            return self._body

        def close(self):
            pass

    class _Transport(HttpTransport):
        def __init__(self):
            self.requests = []

        def send(self, request, **_kwargs):
            self.requests.append(request)
            sequence = len(self.requests)
            return _Response(
                request,
                [{"name": f"{_BASE}/{_PREFIX}{sequence:08d}.json"}],
                "second-page" if sequence == 1 else None,
            )

        def open(self):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    transport = _Transport()
    store = OneLakeDocumentStore(
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/publication"
    )
    store._base = _BASE
    store._file_system_client = FileSystemClient(
        "https://example.dfs.core.windows.net",
        "workspace",
        credential=None,
        transport=transport,
    )

    assert store.list_flat_names_bounded(_PREFIX, max_entries=2) == [
        f"{_PREFIX}00000001.json",
        f"{_PREFIX}00000002.json",
    ]
    assert len(transport.requests) == 2
    first, second = (parse_qs(urlsplit(request.url).query) for request in transport.requests)
    assert first["directory"] == [f"{_BASE}/{_PREFIX.rstrip('/')}"]
    assert first["maxResults"] == ["3"]
    assert first["recursive"] == ["true"]
    assert second["continuation"] == ["second-page"]


def test_remote_complete_listing_rejects_extra_entries_or_nested_paths():
    store, _ = _remote_store([
        ([_entry("00000001.json"), _entry("00000002.json")], None)
    ])
    with pytest.raises(BoundedReadLimitError):
        store.list_flat_names_bounded(_PREFIX, max_entries=1)
    store, _ = _remote_store([([_entry("nested", directory=True)], None)])
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(_PREFIX, max_entries=2)
    store, _ = _remote_store([([_entry("nested/file.json")], None)])
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(_PREFIX, max_entries=2)


def test_remote_complete_listing_rejects_duplicate_continuations():
    store, _ = _remote_store([
        ([], "repeated"),
        ([], "repeated"),
    ])
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(_PREFIX, max_entries=4)


def test_remote_complete_listing_rejects_incomplete_or_duplicate_pages():
    store, _ = _remote_store([([_entry("00000001.json")], "next")])
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(_PREFIX, max_entries=4)
    store, _ = _remote_store([
        ([_entry("00000001.json")], "next"),
        ([_entry("00000001.json")], None),
    ])
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(_PREFIX, max_entries=4)


def test_remote_complete_listing_preserves_inactive_capacity_error():
    error = ResourceNotFoundError("unavailable")
    error.status_code = 404
    error.error_code = "CapacityNotActive"
    store, _ = _remote_store([error])
    with pytest.raises(ResourceNotFoundError) as raised:
        store.list_flat_names_bounded(_PREFIX, max_entries=2)
    assert raised.value is error


def test_remote_complete_listing_does_not_treat_disappearance_as_empty():
    error = ResourceNotFoundError("missing")
    error.status_code = 404
    error.error_code = "PathNotFound"
    store, _ = _remote_store([([_entry("00000001.json")], "next"), error])
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(_PREFIX, max_entries=2)


def test_bounded_receipt_read_requires_complete_canonical_sequence(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    receipts = ProductReceiptStore(documents)
    first = receipts.put("generation-1", {"generation_id": "generation-1"})
    second = receipts.put("generation-1", {"generation_id": "generation-1"})
    directory = tmp_path / _PREFIX
    max_bytes = max(path.stat().st_size for path in directory.glob("*.json"))
    assert receipts.latest(
        "generation-1", max_document_bytes=max_bytes, max_entries=10
    ) == second
    assert first["sequence"] == 1
    (directory / "00000001.json").unlink()
    with pytest.raises(PublicationSafetyError, match="product_receipt_listing_invalid"):
        receipts.latest("generation-1", max_document_bytes=max_bytes, max_entries=10)


def test_bounded_receipt_read_rejects_unrecognized_earlier_names(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    receipts = ProductReceiptStore(documents)
    receipts.put("generation-1", {"generation_id": "generation-1"})
    directory = tmp_path / _PREFIX
    (directory / "!unexpected").write_text("{}")
    with pytest.raises(PublicationSafetyError, match="product_receipt_listing_invalid"):
        receipts.latest("generation-1", max_document_bytes=100_000, max_entries=10)


def test_bounded_receipt_read_checks_size_before_decoding(tmp_path):
    documents = OneLakeDocumentStore(tmp_path)
    receipts = ProductReceiptStore(documents)
    receipts.put("generation-1", {"generation_id": "generation-1"})
    path = tmp_path / _PREFIX / "00000001.json"
    assert receipts.latest(
        "generation-1", max_document_bytes=path.stat().st_size, max_entries=10
    )
    with pytest.raises(PublicationSafetyError, match="product_receipt_byte_limit"):
        receipts.latest(
            "generation-1", max_document_bytes=path.stat().st_size - 1, max_entries=10
        )


def test_gold_source_control_limits_are_required_and_effective(tmp_path, monkeypatch):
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
    proof = verify_gold_entity_source(**arguments)
    receipt_dir = (
        tmp_path / "publication" / "maintenance" / "products" / proof.snapshot.generation_id
    )
    pointer = tmp_path / "publication" / "current.json"
    limit = max(pointer.stat().st_size, *(p.stat().st_size for p in receipt_dir.glob("*.json")))
    entry_limit = sum(1 for _ in receipt_dir.iterdir())
    assert verify_gold_entity_source(
        **{
            **arguments,
            "max_control_document_bytes": limit,
            "max_receipt_entries": entry_limit,
        }
    ).snapshot.generation_id == proof.snapshot.generation_id
    with pytest.raises(PublicationSafetyError, match="(?:gold_control|product_receipt)_.*limit"):
        verify_gold_entity_source(
            **{
                **arguments,
                "max_control_document_bytes": limit - 1,
                "max_receipt_entries": entry_limit,
            }
        )
    with pytest.raises(PublicationSafetyError, match="product_receipt_entry_limit"):
        verify_gold_entity_source(
            **{
                **arguments,
                "max_control_document_bytes": limit,
                "max_receipt_entries": entry_limit - 1,
            }
        )


@pytest.mark.parametrize("field", ["max_control_document_bytes", "max_receipt_entries"])
@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 10**100])
def test_invalid_gold_control_limits_fail_before_reads(tmp_path, field, limit):
    arguments = _arguments(
        reader=SimpleNamespace(),
        publication=SimpleNamespace(),
        source_root=tmp_path,
        clock=lambda: pytest.fail("unexpected clock read"),
    )
    arguments[field] = limit
    with pytest.raises(PublicationSafetyError, match="gold_source_configuration_invalid"):
        verify_gold_entity_source(**arguments)


def test_gold_control_read_never_falls_back_to_an_unbounded_pointer(tmp_path):
    class _LegacyPublication:
        def read_pointer(self):
            pytest.fail("unbounded pointer read attempted")

    arguments = _arguments(
        reader=SimpleNamespace(),
        publication=_LegacyPublication(),
        source_root=tmp_path,
        clock=lambda: datetime.now(UTC),
    )
    with pytest.raises(PublicationSafetyError, match="gold_control_unavailable"):
        verify_gold_entity_source(**arguments)


def test_gold_control_read_does_not_hide_an_internal_type_error(tmp_path):
    class _BrokenPublication:
        def read_pointer(self, *, max_bytes):
            raise TypeError("pointer implementation failed")

    arguments = _arguments(
        reader=SimpleNamespace(),
        publication=_BrokenPublication(),
        source_root=tmp_path,
        clock=lambda: datetime.now(UTC),
    )
    with pytest.raises(TypeError, match="pointer implementation failed"):
        verify_gold_entity_source(**arguments)
