"""Offline regression coverage for complete bounded document listings."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from azure.core.exceptions import ResourceNotFoundError

from storage.bounded_reads import BoundedReadConflictError, BoundedReadLimitError
from storage.onelake_documents import OneLakeDocumentStore

PREFIX = "maintenance/products/generation-1/"
BASE = "lake/Files/publication"


def test_local_listing_counts_locks_and_rejects_nested_paths(tmp_path, monkeypatch):
    directory = tmp_path / PREFIX
    directory.mkdir(parents=True)
    (directory / "00000001.json").write_text("{}")
    (directory / "00000001.json.lock").write_text("")
    store = OneLakeDocumentStore(tmp_path)
    monkeypatch.setattr(
        Path,
        "rglob",
        lambda *_args, **_kwargs: pytest.fail("unbounded recursive scan attempted"),
    )

    assert store.list_flat_names_bounded(PREFIX, max_entries=2) == [
        f"{PREFIX}00000001.json"
    ]
    with pytest.raises(BoundedReadLimitError):
        store.list_flat_names_bounded(PREFIX, max_entries=1)
    (directory / "unexpected").mkdir()
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(PREFIX, max_entries=3)


def test_local_listing_stops_reading_at_limit_plus_one(tmp_path, monkeypatch):
    directory = tmp_path / PREFIX
    directory.mkdir(parents=True)
    for number in range(6):
        (directory / f"{number}.json").write_text("{}")
    store = OneLakeDocumentStore(tmp_path)
    real_scandir = os.scandir
    consumed = []

    class CountingScan:
        def __init__(self, path):
            self.scan = real_scandir(path)

        def __enter__(self):
            self.scan.__enter__()
            return self

        def __exit__(self, *args):
            return self.scan.__exit__(*args)

        def __iter__(self):
            for entry in self.scan:
                consumed.append(entry.name)
                yield entry

    monkeypatch.setattr(os, "scandir", CountingScan)
    with pytest.raises(BoundedReadLimitError):
        store.list_flat_names_bounded(PREFIX, max_entries=2)
    assert len(consumed) == 3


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
    store = OneLakeDocumentStore(
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/publication"
    )
    store._base = BASE
    store._file_system_client = SimpleNamespace(
        get_paths=lambda **_kwargs: SimpleNamespace(by_page=lambda **_kwargs: pages)
    )
    return store


def _entry(name, *, directory=False):
    return SimpleNamespace(name=f"{BASE}/{PREFIX}{name}", is_directory=directory)


def test_remote_listing_uses_installed_sdk_pagination():
    from azure.core.pipeline.transport import HttpResponse, HttpTransport
    from azure.core.utils import CaseInsensitiveDict
    from azure.storage.filedatalake import FileSystemClient

    class Response(HttpResponse):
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

    class Transport(HttpTransport):
        def __init__(self):
            self.requests = []

        def send(self, request, **_kwargs):
            self.requests.append(request)
            sequence = len(self.requests)
            return Response(
                request,
                [{"name": f"{BASE}/{PREFIX}{sequence:08d}.json"}],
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

    transport = Transport()
    store = _remote_store([])
    store._file_system_client = FileSystemClient(
        "https://example.dfs.core.windows.net",
        "workspace",
        credential=None,
        transport=transport,
    )

    assert store.list_flat_names_bounded(PREFIX, max_entries=2) == [
        f"{PREFIX}00000001.json",
        f"{PREFIX}00000002.json",
    ]
    assert len(transport.requests) == 2
    first, second = (parse_qs(urlsplit(request.url).query) for request in transport.requests)
    assert first["directory"] == [f"{BASE}/{PREFIX.rstrip('/')}"]
    assert first["maxResults"] == ["3"]
    assert first["recursive"] == ["true"]
    assert second["continuation"] == ["second-page"]


@pytest.mark.parametrize(
    "chunks",
    [
        [([_entry("nested", directory=True)], None)],
        [([_entry("nested/file.json")], None)],
        [([], "repeated"), ([], "repeated")],
        [([_entry("00000001.json")], "next")],
        [([_entry("00000001.json")], "next"), ([_entry("00000001.json")], None)],
    ],
)
def test_remote_listing_rejects_invalid_or_incomplete_pages(chunks):
    with pytest.raises(BoundedReadConflictError):
        _remote_store(chunks).list_flat_names_bounded(PREFIX, max_entries=4)


def test_remote_listing_rejects_excess_entries():
    store = _remote_store([([_entry("1.json"), _entry("2.json")], None)])
    with pytest.raises(BoundedReadLimitError):
        store.list_flat_names_bounded(PREFIX, max_entries=1)


def test_remote_listing_preserves_inactive_capacity_error():
    error = ResourceNotFoundError("unavailable")
    error.status_code = 404
    error.error_code = "CapacityNotActive"
    with pytest.raises(ResourceNotFoundError) as raised:
        _remote_store([error]).list_flat_names_bounded(PREFIX, max_entries=2)
    assert raised.value is error


def test_remote_listing_rejects_disappearance_after_first_page():
    error = ResourceNotFoundError("missing")
    error.status_code = 404
    error.error_code = "PathNotFound"
    store = _remote_store([([_entry("1.json")], "next"), error])
    with pytest.raises(BoundedReadConflictError):
        store.list_flat_names_bounded(PREFIX, max_entries=2)
