"""Verify the publication and ingestion provenance of a Gold entity snapshot."""

from __future__ import annotations

import inspect
import math
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ParamSpec, Protocol, TypeVar

from fabric.medallion_health import FreshnessSloConfig
from onboarding.inventory_coverage import InventoryCoverageError
from storage.bounded_reads import (
    BoundedReadConflictError,
    BoundedReadLimitError,
    BoundedReadUnsupportedError,
)
from storage.datasets import GenerationPointerSnapshot
from storage.onelake_documents import DocumentConflictError, DocumentTooLargeError

from .maintenance_materialization import (
    PinnedProductReader,
    VerifiedProductSnapshot,
    _membership,
    read_verified_staged_generation,
)
from .publisher import PublicationSafetyError
from .source_binding import verify_fresh_bound_source

_TABLE = "ontology_entities"
_P = ParamSpec("_P")
_T = TypeVar("_T")
_SAFE_SOURCE_ERRORS = frozenset(
    {
        "ingestion_source_binding_missing_or_invalid",
        "ingestion_source_binding_invalid",
        "ingestion_source_binding_conflict",
        "ingestion_source_observed_at_invalid",
        "ingestion_source_root_conflict",
        "ingestion_source_manifest_conflict",
        "ingestion_source_stale_or_future",
    }
)


class GoldPublicationReader(Protocol):
    """Read-only publication operations needed for Gold provenance."""

    def read_pointer(self, *, max_bytes: int | None = None) -> GenerationPointerSnapshot: ...

    def read_generation(
        self, generation_id: str, *, max_artifact_bytes: int | None = None
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, repr=False)
class VerifiedGoldEntitySource:
    """A pinned entity product bound to one verified ingestion source.

    This establishes source provenance and a freshness bound only. It does not
    establish lifecycle, caller authorization, citation validity, or which
    generation the Data Agent queried.
    """

    snapshot: VerifiedProductSnapshot
    pointer_etag: str
    source_generation: str
    ingestion_generation: str
    tenant_id: str
    subscription_id: str
    source_observed_at: datetime
    verified_at: datetime


def _aware_now(clock: Callable[[], datetime]) -> datetime:
    value = clock()
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise PublicationSafetyError("gold_source_clock_invalid")
    return value.astimezone(UTC)


def _read_control(
    operation: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs
) -> _T:
    try:
        inspect.signature(operation).bind(*args, **kwargs)
    except (TypeError, ValueError) as exc:
        raise PublicationSafetyError("gold_control_unavailable") from exc
    try:
        return operation(*args, **kwargs)
    except DocumentTooLargeError as exc:
        raise PublicationSafetyError("gold_control_document_limit") from exc
    except DocumentConflictError as exc:
        raise PublicationSafetyError("gold_source_changed") from exc


def verify_gold_entity_source(
    *,
    reader: PinnedProductReader,
    storage: GoldPublicationReader,
    source_root: str | Path,
    connection_id: str,
    expected_target: str,
    freshness: FreshnessSloConfig,
    max_rows: int,
    max_bytes: int,
    max_delta_decoded_bytes: int,
    max_delta_files: int,
    max_staged_artifact_bytes: int,
    max_ingestion_generation_bytes: int,
    max_control_document_bytes: int,
    max_receipt_entries: int,
    clock: Callable[[], datetime] | None = None,
) -> VerifiedGoldEntitySource:
    """Verify one active entity product, its staged generation and source.

    All parameters must come from trusted server configuration, not the Data
    Agent or client metadata. Delta limits cover active-file count and the sum
    of decoded Arrow batch bytes, not a hard memory, I/O, or time bound.
    """
    try:
        if type(freshness) is not FreshnessSloConfig:
            raise ValueError("freshness configuration required")
        if not isinstance(freshness.tables, Mapping):
            raise TypeError("freshness tables invalid")
        entry = freshness.tables.get(_TABLE) or {}
        if not isinstance(entry, Mapping):
            raise TypeError("freshness objective invalid")
        for value in (
            entry.get("cadence_minutes", freshness.default_cadence_minutes),
            entry.get("slo_multiplier", freshness.default_slo_multiplier),
        ):
            if isinstance(value, bool):
                raise TypeError("freshness objective invalid")
            component = float(value)
            if not math.isfinite(component) or component <= 0:
                raise ValueError("freshness objective invalid")
        max_age_seconds = freshness.slo_seconds(_TABLE)
        if not math.isfinite(max_age_seconds) or max_age_seconds <= 0:
            raise ValueError("freshness objective invalid")
    except (OverflowError, TypeError, ValueError) as exc:
        raise PublicationSafetyError("gold_source_freshness_invalid") from exc
    if (
        not isinstance(connection_id, str)
        or not connection_id
        or connection_id != connection_id.strip()
        or not isinstance(expected_target, str)
        or not expected_target
        or expected_target != expected_target.strip()
        or type(max_rows) is not int
        or not 0 < max_rows < sys.maxsize
        or type(max_bytes) is not int
        or not 0 < max_bytes < sys.maxsize
        or type(max_delta_decoded_bytes) is not int
        or not 0 < max_delta_decoded_bytes < sys.maxsize
        or type(max_delta_files) is not int
        or not 0 < max_delta_files < sys.maxsize
        or type(max_staged_artifact_bytes) is not int
        or not 0 < max_staged_artifact_bytes < sys.maxsize
        or type(max_ingestion_generation_bytes) is not int
        or not 0 < max_ingestion_generation_bytes < sys.maxsize
        or type(max_control_document_bytes) is not int
        or not 0 < max_control_document_bytes < sys.maxsize
        or type(max_receipt_entries) is not int
        or not 0 < max_receipt_entries < sys.maxsize
    ):
        raise PublicationSafetyError("gold_source_configuration_invalid")

    read_clock = clock or (lambda: datetime.now(UTC))
    started_at = _aware_now(read_clock)
    controls = {
        "max_control_document_bytes": max_control_document_bytes,
        "max_receipt_entries": max_receipt_entries,
    }
    pointer = _read_control(storage.read_pointer, max_bytes=max_control_document_bytes)
    if (
        pointer.pointer is None
        or not isinstance(pointer.etag, str)
        or not pointer.etag
    ):
        raise PublicationSafetyError("gold_source_pointer_unavailable")
    snapshot_reader = getattr(reader, "read_verified_snapshot", None)
    if not callable(snapshot_reader):
        raise PublicationSafetyError("gold_control_unavailable")
    try:
        parameters = inspect.signature(snapshot_reader).parameters
        if any(
            name not in parameters
            or parameters[name].kind
            not in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
            for name in ("max_delta_decoded_bytes", "max_delta_files")
        ):
            raise TypeError("bounded Delta options are not explicit")
    except (TypeError, ValueError) as exc:
        raise PublicationSafetyError("gold_control_unavailable") from exc
    snapshot = _read_control(
        snapshot_reader,
        _TABLE,
        max_rows=max_rows,
        max_bytes=max_bytes,
        max_delta_decoded_bytes=max_delta_decoded_bytes,
        max_delta_files=max_delta_files,
        **controls,
    )
    generation, receipt = _read_control(reader.active, **controls)
    if (
        generation != snapshot.generation_id
        or pointer.pointer.active_generation != generation
        or receipt is None
        or receipt.get("receipt_digest") != snapshot.receipt_digest
    ):
        raise PublicationSafetyError("gold_source_changed")
    if receipt.get("target") != expected_target:
        raise PublicationSafetyError("gold_source_target_conflict")

    staged = read_verified_staged_generation(
        storage,
        snapshot.generation_id,
        max_artifact_bytes=max_staged_artifact_bytes,
    )
    manifest = staged["manifest"]
    source_generation = manifest.get("source_generation")
    if (
        not isinstance(source_generation, str)
        or not source_generation
        or source_generation != source_generation.strip()
        or pointer.pointer.source_generation != source_generation
        or receipt.get("source_generation") != source_generation
        or any(
            receipt.get(key) != manifest.get(key)
            for key in ("content_hash", "entity_hash", "relationship_hash")
        )
        or staged["validation"].get("passed") is not True
        or _membership(snapshot.rows(), _TABLE) != _membership(staged["entities"], _TABLE)
    ):
        raise PublicationSafetyError("gold_source_generation_conflict")
    try:
        source = verify_fresh_bound_source(
            staged["lineage"].get("source_binding"),
            connection_id=connection_id,
            logical_source_generation=source_generation,
            source_root=source_root,
            now=started_at,
            max_age_seconds=max_age_seconds,
            max_generation_bytes=max_ingestion_generation_bytes,
        )
    except BoundedReadLimitError as exc:
        raise PublicationSafetyError("gold_ingestion_source_limit") from exc
    except BoundedReadConflictError as exc:
        raise PublicationSafetyError("gold_source_changed") from exc
    except BoundedReadUnsupportedError as exc:
        raise PublicationSafetyError("gold_ingestion_read_unsupported") from exc
    except ValueError as exc:
        message = str(exc)
        raise PublicationSafetyError(
            message if message in _SAFE_SOURCE_ERRORS else "gold_source_unverified"
        ) from exc
    except (InventoryCoverageError, OSError, TypeError) as exc:
        raise PublicationSafetyError("gold_source_unverified") from exc

    current_pointer = _read_control(
        storage.read_pointer, max_bytes=max_control_document_bytes
    )
    current_generation, current_receipt = _read_control(reader.active, **controls)
    if (
        current_pointer.pointer is None
        or current_pointer.etag != pointer.etag
        or current_pointer.pointer != pointer.pointer
        or current_generation != snapshot.generation_id
        or current_receipt is None
        or current_receipt.get("receipt_digest") != snapshot.receipt_digest
    ):
        raise PublicationSafetyError("gold_source_changed")
    binding = source.binding()
    verified_at = _aware_now(read_clock)
    if verified_at < started_at:
        raise PublicationSafetyError("gold_source_clock_regressed")
    if (verified_at - source.oldest_observed_at).total_seconds() > max_age_seconds:
        raise PublicationSafetyError("ingestion_source_stale_or_future")
    return VerifiedGoldEntitySource(
        snapshot=snapshot,
        pointer_etag=pointer.etag,
        source_generation=source_generation,
        ingestion_generation=binding["ingestion_generation"],
        tenant_id=binding["tenant_id"],
        subscription_id=binding["subscription_id"],
        source_observed_at=source.oldest_observed_at,
        verified_at=verified_at,
    )
