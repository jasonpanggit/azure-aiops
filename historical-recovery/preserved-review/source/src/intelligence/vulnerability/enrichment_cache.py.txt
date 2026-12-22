"""Durable, cross-replica cache for external threat-intelligence lookups.

CVE enrichment (MSRC KB->CVE, NVD detail, EPSS scores, the CISA KEV catalog)
comes from rate-limited public feeds. Caching it in a module-level dict has
two problems in a multi-replica deployment:

- **Cold starts.** Every restart or new revision throws the cache away, so
  the first requests after a deploy fan out into hundreds of upstream calls
  and the UI stalls (or renders CVEs without detail when NVD throttles).
- **No sharing.** Each replica warms its own copy, multiplying upstream load
  by the replica count against feeds that explicitly rate-limit.

This module backs the same TTL semantics with a OneLake document, so the
cache survives restarts and is shared by every replica. The in-memory layer
is kept in front of it as an L1: OneLake reads are cheap but not free, and
a request-path lookup should not pay a network round trip for an entry this
process already has.

Legacy request-path entries remain stored as
``{key: {"at": <epoch>, "value": <payload>}}``. Governed worker records use a
separate ``records`` mapping and compare-and-swap merge each item. A concurrent
writer for one CVE therefore cannot erase a sibling item's last-known-good
payload or failure evidence.
"""

from __future__ import annotations

import copy
import logging
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from storage.onelake_documents import (
    DocumentConflictError,
    OneLakeDocumentStore,
)

from .connector import (
    ENRICHMENT_PAYLOAD_VERSION,
    canonical_enrichment_identifier,
    canonical_enrichment_source,
    enrichment_provenance_hash,
    sanitize_enrichment_payload,
)

_LOGGER = logging.getLogger(__name__)
_DOCUMENT_SCHEMA_VERSION = "2.0.0"
_MAX_CONFLICT_RETRIES = 3
EXPOSURE_ENRICHMENT_DOCUMENT = "enrichment/exposure-items.json"
_SAFE_ERROR_CODES = frozenset(
    {
        "",
        "authorization_failed",
        "malformed_response",
        "payload_too_large",
        "provider_control_content",
        "provider_timeout",
        "provider_unavailable",
        "rate_limited",
        "unsafe_content",
    }
)


class EnrichmentPersistenceError(RuntimeError):
    """A durable worker checkpoint could not be committed."""


def _iso(value: datetime | str) -> str:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        raise ValueError("enrichment timestamps must include a timezone")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parsed(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("enrichment timestamps must include a timezone")
    return parsed.astimezone(UTC)


def _record_key(source: object, identifier: object) -> str:
    canonical_source = canonical_enrichment_source(source)
    canonical_id = canonical_enrichment_identifier(canonical_source, identifier)
    return f"{canonical_source}|{canonical_id}"


def _validated_record(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    required_strings = (
        "enrichment_key",
        "source",
        "identifier",
        "payload_version",
        "provenance_hash",
        "request_hash",
        "attempted_at",
        "refresh_after",
        "status",
        "safe_error_code",
    )
    if any(not isinstance(value.get(field), str) for field in required_strings):
        return None
    try:
        source = canonical_enrichment_source(value["source"])
        identifier = canonical_enrichment_identifier(source, value["identifier"])
        if value["enrichment_key"] != _record_key(source, identifier):
            return None
        if value["status"] not in {"succeeded", "failed"}:
            return None
        if value["safe_error_code"] not in _SAFE_ERROR_CODES:
            return None
        if value["status"] == "succeeded" and value["safe_error_code"]:
            return None
        if value["status"] == "failed" and not value["safe_error_code"]:
            return None
        if re.fullmatch(r"[0-9a-f]{64}", str(value["request_hash"])) is None:
            return None
        _parsed(str(value["attempted_at"]))
        _parsed(str(value["refresh_after"]))
        for field in ("succeeded_at", "enriched_at", "stale_after"):
            timestamp = value.get(field)
            if timestamp not in (None, ""):
                _parsed(str(timestamp))
        payload = value.get("payload")
        if payload is not None:
            payload = sanitize_enrichment_payload(payload)
        if payload is not None:
            provenance_hash = enrichment_provenance_hash(
                source,
                identifier,
                payload,
                source_at=_source_timestamp(value.get("source_at")),
                payload_version=str(value["payload_version"]),
            )
            if value["provenance_hash"] != provenance_hash:
                return None
        elif value["provenance_hash"]:
            return None
    except (TypeError, ValueError):
        return None
    return {
        "enrichment_key": _record_key(source, identifier),
        "source": source,
        "identifier": identifier,
        "payload": payload,
        "payload_version": str(value["payload_version"]),
        "provenance_hash": str(value["provenance_hash"]),
        "request_hash": str(value["request_hash"]),
        "attempted_at": _iso(str(value["attempted_at"])),
        "succeeded_at": (
            _iso(str(value["succeeded_at"])) if value.get("succeeded_at") else None
        ),
        "source_at": _source_timestamp(value.get("source_at")),
        "enriched_at": (
            _iso(str(value["enriched_at"])) if value.get("enriched_at") else None
        ),
        "refresh_after": _iso(str(value["refresh_after"])),
        "stale_after": (
            _iso(str(value["stale_after"])) if value.get("stale_after") else None
        ),
        "status": str(value["status"]),
        "stale": bool(value.get("stale")),
        "safe_error_code": str(value["safe_error_code"]),
    }


def _source_timestamp(value: object) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    if len(text) == 10:
        datetime.fromisoformat(text)
        return text
    return _iso(text)


class EnrichmentCache:
    """Two-tier cache plus durable per-source/per-item worker checkpoints."""

    def __init__(
        self,
        document: str,
        *,
        store: OneLakeDocumentStore | None = None,
        ttl_seconds: float = 6 * 60 * 60,
        clock=time.time,
    ) -> None:
        self.document = document
        self.store = store
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._memory: dict[str, tuple[float, Any]] = {}
        self._records: dict[str, dict[str, Any]] = {}
        self._loaded = False
        self._lock = RLock()

    def _load(self) -> None:
        """Hydrate the in-memory tier from OneLake once per process."""
        with self._lock:
            if self._loaded or self.store is None:
                self._loaded = True
                return
            self._loaded = True
            try:
                payload = self.store.read(self.document)
            except Exception:
                _LOGGER.warning(
                    "enrichment_cache_load_failed document=%s",
                    self.document,
                    exc_info=True,
                )
                return
            entries = payload.get("entries")
            if isinstance(entries, dict):
                for key, entry in entries.items():
                    if isinstance(entry, dict) and "at" in entry:
                        try:
                            self._memory[str(key)] = (
                                float(entry["at"]),
                                entry.get("value"),
                            )
                        except (TypeError, ValueError):
                            continue
            records = payload.get("records")
            if isinstance(records, dict):
                for key, raw_record in records.items():
                    record = _validated_record(raw_record)
                    if record is not None and key == record["enrichment_key"]:
                        self._records[key] = record

    def get(self, key: str, *, ttl_seconds: float | None = None) -> tuple[bool, Any]:
        """Return ``(hit, value)``; ``hit`` is False when absent or expired.

        A tuple is returned rather than a sentinel because a cached *empty*
        value is meaningful: it is how negative results (an NVD lookup that
        failed, a KB with no CVEs) are remembered.
        """
        found, value, age = self.get_entry(key)
        if not found:
            return False, None
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        return (age < ttl), (value if age < ttl else None)

    def get_entry(self, key: str) -> tuple[bool, Any, float]:
        """Return ``(found, value, age_seconds)`` ignoring expiry.

        Callers that apply a different TTL depending on the cached value --
        notably negative caching, where a failed lookup is retried far sooner
        than a successful one is refreshed -- need the age to decide.
        """
        self._load()
        cached = self._memory.get(key)
        if cached is None:
            return False, None, 0.0
        cached_at, value = cached
        return True, value, self.clock() - cached_at

    def set(self, key: str, value: Any) -> None:
        self.set_many({key: value})

    def set_many(self, values: dict[str, Any]) -> None:
        """Write entries to memory, then flush the whole document once.

        Batching matters: enrichment resolves many CVEs per request, and one
        OneLake write per CVE would be far more expensive than the upstream
        call it is meant to save.
        """
        if not values:
            return
        now = self.clock()
        with self._lock:
            for key, value in values.items():
                self._memory[key] = (now, value)
        self._flush()

    def get_record(
        self,
        source: object,
        identifier: object,
        *,
        now: datetime | str | None = None,
    ) -> dict[str, Any] | None:
        """Return one durable item with staleness evaluated at ``now``."""

        self._load()
        key = _record_key(source, identifier)
        with self._lock:
            stored = self._records.get(key)
            if stored is None:
                return None
            record = copy.deepcopy(stored)
        current = (
            datetime.fromtimestamp(self.clock(), tz=UTC)
            if now is None
            else _parsed(_iso(now))
        )
        stale_after = record.get("stale_after")
        record["stale"] = bool(
            record.get("payload") is None
            or (stale_after and current >= _parsed(str(stale_after)))
        )
        return record

    def records(
        self,
        *,
        now: datetime | str | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """Return all valid durable records in stable source/id order."""

        self._load()
        with self._lock:
            identities = [
                (self._records[key]["source"], self._records[key]["identifier"])
                for key in sorted(self._records)
            ]
        return tuple(
            record
            for source, identifier in identities
            if (
                record := self.get_record(
                    source,
                    identifier,
                    now=now,
                )
            )
            is not None
        )

    def is_due(
        self,
        source: object,
        identifier: object,
        *,
        now: datetime | str,
    ) -> bool:
        """A missing item or one exactly at its refresh boundary is due."""

        record = self.get_record(source, identifier, now=now)
        return record is None or _parsed(_iso(now)) >= _parsed(record["refresh_after"])

    def checkpoint_success(
        self,
        *,
        source: object,
        identifier: object,
        payload: object,
        payload_version: str,
        provenance_hash: str,
        request_hash: str,
        attempted_at: datetime | str,
        succeeded_at: datetime | str,
        source_at: str | None,
        enriched_at: datetime | str,
        refresh_after: datetime | str,
        stale_after: datetime | str,
    ) -> dict[str, Any]:
        """Commit one successful item without coupling it to batch siblings."""

        canonical_source = canonical_enrichment_source(source)
        canonical_id = canonical_enrichment_identifier(canonical_source, identifier)
        record = {
            "enrichment_key": _record_key(canonical_source, canonical_id),
            "source": canonical_source,
            "identifier": canonical_id,
            "payload": sanitize_enrichment_payload(payload),
            "payload_version": str(payload_version),
            "provenance_hash": str(provenance_hash),
            "request_hash": str(request_hash),
            "attempted_at": _iso(attempted_at),
            "succeeded_at": _iso(succeeded_at),
            "source_at": _source_timestamp(source_at),
            "enriched_at": _iso(enriched_at),
            "refresh_after": _iso(refresh_after),
            "stale_after": _iso(stale_after),
            "status": "succeeded",
            "stale": False,
            "safe_error_code": "",
        }
        self._checkpoint(record)
        return copy.deepcopy(record)

    def checkpoint_failure(
        self,
        *,
        source: object,
        identifier: object,
        request_hash: str,
        attempted_at: datetime | str,
        refresh_after: datetime | str,
        safe_error_code: str,
        payload_version: str = ENRICHMENT_PAYLOAD_VERSION,
    ) -> dict[str, Any]:
        """Advance failure evidence while retaining the item's exact LKG."""

        canonical_source = canonical_enrichment_source(source)
        canonical_id = canonical_enrichment_identifier(canonical_source, identifier)
        previous = self.get_record(
            canonical_source,
            canonical_id,
            now=attempted_at,
        )
        if safe_error_code not in _SAFE_ERROR_CODES - {""}:
            raise ValueError("unsafe_error_code")
        attempted = _iso(attempted_at)
        record = {
            "enrichment_key": _record_key(canonical_source, canonical_id),
            "source": canonical_source,
            "identifier": canonical_id,
            "payload": copy.deepcopy(previous["payload"]) if previous else None,
            "payload_version": (
                str(previous["payload_version"])
                if previous
                else str(payload_version)
            ),
            "provenance_hash": (
                str(previous["provenance_hash"]) if previous else ""
            ),
            "request_hash": str(request_hash),
            "attempted_at": attempted,
            "succeeded_at": previous["succeeded_at"] if previous else None,
            "source_at": previous["source_at"] if previous else None,
            "enriched_at": previous["enriched_at"] if previous else None,
            "refresh_after": _iso(refresh_after),
            "stale_after": previous["stale_after"] if previous else attempted,
            "status": "failed",
            "stale": bool(previous is None or previous["stale"]),
            "safe_error_code": str(safe_error_code),
        }
        self._checkpoint(record)
        return copy.deepcopy(record)

    def _checkpoint(self, record: dict[str, Any]) -> None:
        validated = _validated_record(record)
        if validated is None:
            raise ValueError("invalid_enrichment_record")
        key = validated["enrichment_key"]
        self._load()
        if self.store is None:
            with self._lock:
                self._records[key] = validated
            return

        if not hasattr(self.store, "write"):
            raise EnrichmentPersistenceError("durable_store_missing_compare_and_swap")

        last_error: Exception | None = None
        for _attempt in range(_MAX_CONFLICT_RETRIES):
            try:
                current = self.store.read(self.document)
                revision = int(current.get("revision") or 0)
                records = current.get("records")
                merged_records = dict(records) if isinstance(records, dict) else {}
                merged_records[key] = validated
                entries = current.get("entries")
                document = {
                    "schema_version": _DOCUMENT_SCHEMA_VERSION,
                    "entries": dict(entries) if isinstance(entries, dict) else {},
                    "records": merged_records,
                    "revision": revision + 1,
                }
                prefetch = current.get("prefetch")
                if isinstance(prefetch, Mapping):
                    document["prefetch"] = dict(prefetch)
                self.store.write(
                    self.document,
                    document,
                    expected_revision=revision,
                )
            except DocumentConflictError as exc:
                last_error = exc
                continue
            except Exception as exc:
                raise EnrichmentPersistenceError(
                    "enrichment_checkpoint_failed"
                ) from exc
            with self._lock:
                self._records[key] = validated
            return
        raise EnrichmentPersistenceError(
            "enrichment_checkpoint_conflict"
        ) from last_error

    def _flush(self) -> None:
        if self.store is None:
            return
        cutoff = self.clock() - self.ttl_seconds
        with self._lock:
            local_entries = {
                key: {"at": cached_at, "value": value}
                for key, (cached_at, value) in self._memory.items()
                if cached_at >= cutoff
            }
        for _attempt in range(_MAX_CONFLICT_RETRIES):
            try:
                current = self.store.read(self.document)
                revision = int(current.get("revision") or 0)
                persisted_entries = current.get("entries")
                entries: dict[str, dict[str, Any]] = {}
                if isinstance(persisted_entries, dict):
                    for key, entry in persisted_entries.items():
                        if not isinstance(entry, dict):
                            continue
                        try:
                            cached_at = float(entry["at"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        if cached_at >= cutoff:
                            entries[str(key)] = entry
                for key, entry in local_entries.items():
                    previous = entries.get(key)
                    if previous is None or float(previous["at"]) <= entry["at"]:
                        entries[key] = entry
                records = current.get("records")
                payload = {
                    **current,
                    "schema_version": _DOCUMENT_SCHEMA_VERSION,
                    "entries": entries,
                    "records": dict(records) if isinstance(records, dict) else {},
                    "revision": revision + 1,
                }
                self.store.write(
                    self.document,
                    payload,
                    expected_revision=revision,
                )
            except DocumentConflictError:
                continue
            except Exception:
                _LOGGER.warning(
                    "enrichment_cache_flush_failed document=%s",
                    self.document,
                    exc_info=True,
                )
                return
            return
        _LOGGER.warning("enrichment_cache_flush_conflict document=%s", self.document)


__all__ = [
    "EXPOSURE_ENRICHMENT_DOCUMENT",
    "EnrichmentCache",
    "EnrichmentPersistenceError",
]
