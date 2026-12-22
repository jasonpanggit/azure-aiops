"""Unit tests for `intelligence.vulnerability.enrichment_cache.EnrichmentCache`.

The cache exists so external CVE enrichment (MSRC/NVD/EPSS/KEV) survives a
restart and is shared across replicas rather than each one cold-starting and
multiplying load on rate-limited public feeds. The behaviours worth pinning
are therefore: TTL expiry, that a cached *empty* value is a real hit (negative
caching), durability across process restarts, and that a broken store degrades
to an in-memory cache instead of breaking the caller.
"""

from __future__ import annotations

import pytest

from intelligence.vulnerability.enrichment_cache import EnrichmentCache
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def test_miss_then_hit(tmp_path):
    cache = EnrichmentCache("cache/feed.json", store=OneLakeDocumentStore(tmp_path))
    assert cache.get("CVE-1") == (False, None)

    cache.set("CVE-1", {"score": 1})
    assert cache.get("CVE-1") == (True, {"score": 1})


def test_empty_value_is_a_hit(tmp_path):
    """Negative caching depends on this: an empty payload must be
    distinguishable from an absent key, or a throttled upstream is retried on
    every single request."""
    cache = EnrichmentCache("cache/feed.json", store=OneLakeDocumentStore(tmp_path))
    cache.set("CVE-1", {})

    hit, value = cache.get("CVE-1")
    assert hit is True
    assert value == {}


def test_entry_expires_after_ttl(tmp_path):
    clock = _Clock()
    cache = EnrichmentCache(
        "cache/feed.json", store=OneLakeDocumentStore(tmp_path), ttl_seconds=60, clock=clock
    )
    cache.set("CVE-1", {"score": 1})

    clock.now += 59
    assert cache.get("CVE-1")[0] is True

    clock.now += 2
    assert cache.get("CVE-1") == (False, None)


def test_get_entry_exposes_age_for_per_value_ttls(tmp_path):
    clock = _Clock()
    cache = EnrichmentCache(
        "cache/feed.json", store=OneLakeDocumentStore(tmp_path), ttl_seconds=60, clock=clock
    )
    cache.set("CVE-1", {})
    clock.now += 100

    found, value, age = cache.get_entry("CVE-1")
    assert (found, value) == (True, {})
    assert age == pytest.approx(100)


def test_cache_survives_a_new_process(tmp_path):
    """The whole point of the OneLake tier: a fresh instance (a restarted
    replica) reads back what a previous one wrote."""
    EnrichmentCache("cache/feed.json", store=OneLakeDocumentStore(tmp_path)).set("CVE-1", {"score": 1})

    revived = EnrichmentCache("cache/feed.json", store=OneLakeDocumentStore(tmp_path))
    assert revived.get("CVE-1") == (True, {"score": 1})


def test_expired_entries_are_dropped_on_flush(tmp_path):
    """Otherwise the document grows without bound as CVE ids churn."""
    clock = _Clock()
    store = OneLakeDocumentStore(tmp_path)
    cache = EnrichmentCache("cache/feed.json", store=store, ttl_seconds=60, clock=clock)
    cache.set("old", {"score": 1})
    clock.now += 120
    cache.set("new", {"score": 2})

    assert set(store.read("cache/feed.json")["entries"]) == {"new"}


def test_legacy_flush_preserves_concurrent_worker_and_prefetch_updates(
    tmp_path, monkeypatch
):
    clock = _Clock()
    store = OneLakeDocumentStore(tmp_path)
    document = "cache/feed.json"
    store.write(
        document,
        {
            "schema_version": "2.0.0",
            "entries": {},
            "records": {"old": {"payload": "old"}},
            "prefetch": {"generation_id": "g1", "cve_cursor": "old"},
            "revision": 1,
        },
        expected_revision=0,
    )
    original_read = store.read
    injected = False

    def read_with_concurrent_update(name):
        nonlocal injected
        snapshot = original_read(name)
        if not injected:
            injected = True
            store.write(
                name,
                {
                    **snapshot,
                    "entries": {"other": {"at": clock.now, "value": "other"}},
                    "records": {
                        **snapshot["records"],
                        "new": {"payload": "new"},
                    },
                    "prefetch": {"generation_id": "g1", "cve_cursor": "new"},
                    "revision": snapshot["revision"] + 1,
                },
                expected_revision=snapshot["revision"],
            )
        return snapshot

    monkeypatch.setattr(store, "read", read_with_concurrent_update)
    cache = EnrichmentCache(document, store=store, clock=clock)

    cache.set("local", "local")

    stored = original_read(document)
    assert stored["records"] == {
        "old": {"payload": "old"},
        "new": {"payload": "new"},
    }
    assert stored["prefetch"]["cve_cursor"] == "new"
    assert set(stored["entries"]) == {"local", "other"}
    assert stored["revision"] == 3


def test_legacy_flush_keeps_a_newer_value_from_another_replica(tmp_path):
    clock = _Clock()
    store = OneLakeDocumentStore(tmp_path)
    older = EnrichmentCache("cache/feed.json", store=store, clock=clock)
    older.set("shared", "old")
    clock.now += 1
    EnrichmentCache("cache/feed.json", store=store, clock=clock).set("shared", "new")
    clock.now += 1

    older.set("local", "local")

    assert store.read("cache/feed.json")["entries"]["shared"]["value"] == "new"


def test_legacy_flush_logs_exhausted_conflicts_and_retains_memory(
    tmp_path, monkeypatch, caplog
):
    store = OneLakeDocumentStore(tmp_path)

    def conflict(*_args, **_kwargs):
        raise DocumentConflictError("concurrent write")

    monkeypatch.setattr(store, "write", conflict)
    cache = EnrichmentCache("cache/feed.json", store=store)
    cache.set("CVE-1", {"score": 1})

    assert cache.get("CVE-1") == (True, {"score": 1})
    assert "enrichment_cache_flush_conflict" in caplog.text
    assert store.read("cache/feed.json") == {}


def test_without_a_store_the_cache_is_memory_only():
    cache = EnrichmentCache("cache/feed.json", store=None)
    cache.set("CVE-1", {"score": 1})
    assert cache.get("CVE-1") == (True, {"score": 1})


def test_store_failures_never_reach_the_caller(tmp_path):
    """A cache must degrade, not break the endpoint it accelerates."""

    class _BrokenStore:
        def read(self, name):
            raise RuntimeError("onelake unavailable")

        def put(self, name, payload):
            raise RuntimeError("onelake unavailable")

    cache = EnrichmentCache("cache/feed.json", store=_BrokenStore())
    cache.set("CVE-1", {"score": 1})
    assert cache.get("CVE-1") == (True, {"score": 1})
