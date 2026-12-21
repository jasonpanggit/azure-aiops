"""Offline tests for bounded verified-generation reads."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from storage.bounded_reads import BoundedReadLimitError, BoundedReadUnsupportedError
from storage.datasets import DatasetStore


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
    reads = []
    real_open = Path.open

    class GuardedRead:
        def __init__(self, path, *args, **kwargs):
            self.handle = real_open(path, *args, **kwargs)

        def __enter__(self):
            self.handle.__enter__()
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def read(self, size=-1):
            assert 0 < size <= limit + 1
            reads.append(size)
            return self.handle.read(size)

    monkeypatch.setattr(
        Path,
        "open",
        lambda path, *args, **kwargs: GuardedRead(path, *args, **kwargs),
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
    assert reads == [
        limit + 1,
        limit - sizes[0] + 1,
        limit - sizes[0] - sizes[1] + 1,
    ]
    with pytest.raises(BoundedReadLimitError):
        _read(store, limit=limit - 1)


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


def test_remote_source_uses_aggregate_budget_without_unbounded_reads(generation):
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
        open=lambda *_args: pytest.fail("unbounded open attempted"),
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


def test_remote_source_refuses_legacy_filesystem():
    store = DatasetStore.__new__(DatasetStore)
    store.is_remote = True
    store.generations = "workspace/source/generations"
    store.fs = SimpleNamespace(
        open=lambda *_args: pytest.fail("unbounded open attempted"),
        exists=lambda *_args: pytest.fail("generation listing attempted"),
    )
    with pytest.raises(BoundedReadUnsupportedError):
        _read(store, limit=1024)


def test_remote_source_rejects_reader_returning_too_many_bytes():
    store = DatasetStore.__new__(DatasetStore)
    store.is_remote = True
    store.generations = "workspace/source/generations"
    store.fs = SimpleNamespace(read_bounded_bytes=lambda _path, **_kwargs: b"too long")
    with pytest.raises(BoundedReadLimitError):
        _read(store, limit=3)
