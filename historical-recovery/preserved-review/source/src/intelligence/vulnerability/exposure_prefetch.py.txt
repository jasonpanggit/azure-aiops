"""Generation-driven proactive hydration for Exposure enrichment."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore

from .connector import canonical_enrichment_identifier
from .enrichment_worker import (
    EnrichmentRefreshOutcome,
    EnrichmentTarget,
    EnrichmentWorker,
)

DEFAULT_MAX_DISCOVERED_IDENTIFIERS = 100_000
DEFAULT_MAX_SOURCE_ROWS = 500_000
_CHECKPOINT_RETRIES = 3
_CVE_SOURCES = ("nvd", "epss", "kev")
_SOURCE_ORDER = {source: index for index, source in enumerate(("msrc", *_CVE_SOURCES))}


class ExposureTableReader(Protocol):
    """Read selected columns from one exact medallion table."""

    def __call__(
        self,
        table_name: str,
        columns: Sequence[str],
    ) -> Iterable[Mapping[str, Any]]: ...


@dataclass(frozen=True)
class ExposureIdentifierSet:
    """Canonical identifiers discovered from one published Exposure generation."""

    generation_id: str
    kb_ids: tuple[str, ...]
    cve_ids: tuple[str, ...]


@dataclass(frozen=True)
class ExposurePrefetchReport:
    """Sanitized result of one bounded proactive enrichment pass."""

    status: str
    generation_id: str
    discovered_kb_count: int
    direct_cve_count: int
    expanded_cve_count: int
    selected_count: int
    attempted_count: int
    failed_count: int
    outcomes: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the scheduler-safe JSON representation."""

        return asdict(self)


class ExposureGenerationDiscovery:
    """Discover canonical KB/CVE IDs without calling paginated Exposure APIs."""

    _TABLE_COLUMNS: Mapping[str, tuple[str, ...]] = {
        "gold_exposure_facts": (
            "read_model_generation_id",
            "weakness_kind",
            "weakness_id",
            "active",
        ),
        "gold_exposure_current": (
            "projection_generation_id",
            "weakness_kind",
            "weakness_id",
            "active",
        ),
        "gold_container_exposure_current": ("cve_id",),
        "silver_patch_findings": ("kb_id",),
        "silver_defender_findings": ("cve_id",),
        "silver_container_image_exposure": ("cve_ids",),
    }

    def __init__(
        self,
        *,
        pointer_store: OneLakeDocumentStore,
        table_reader: ExposureTableReader,
        pointer_document: str = "exposure/gold-generation-pointer.json",
        max_identifiers: int = DEFAULT_MAX_DISCOVERED_IDENTIFIERS,
        max_rows_per_table: int = DEFAULT_MAX_SOURCE_ROWS,
    ) -> None:
        if max_identifiers < 1:
            raise ValueError("max_identifiers must be positive")
        if max_rows_per_table < 1:
            raise ValueError("max_rows_per_table must be positive")
        self.pointer_store = pointer_store
        self.table_reader = table_reader
        self.pointer_document = pointer_document
        self.max_identifiers = max_identifiers
        self.max_rows_per_table = max_rows_per_table

    def discover(self) -> ExposureIdentifierSet:
        """Read the active pointer and exact current/source tables once."""

        pointer = self.pointer_store.read(self.pointer_document)
        generation_id = str(pointer.get("readable_generation_id") or "").strip()
        if not generation_id:
            raise LookupError("exposure_generation_unavailable")
        tables: dict[str, tuple[Mapping[str, Any], ...]] = {}
        for table_name, columns in self._TABLE_COLUMNS.items():
            rows = tuple(self.table_reader(table_name, columns))
            if len(rows) > self.max_rows_per_table:
                raise ValueError("exposure_source_row_bound_exceeded")
            tables[table_name] = rows
        return extract_canonical_exposure_ids(
            tables,
            generation_id=generation_id,
            max_identifiers=self.max_identifiers,
        )


def extract_canonical_exposure_ids(
    tables: Mapping[str, Iterable[Mapping[str, Any]]],
    *,
    generation_id: str,
    max_identifiers: int = DEFAULT_MAX_DISCOVERED_IDENTIFIERS,
) -> ExposureIdentifierSet:
    """Extract stable, deduplicated IDs from exact Gold and source tables."""

    generation = str(generation_id).strip()
    if not generation:
        raise ValueError("generation_id is required")
    if max_identifiers < 1:
        raise ValueError("max_identifiers must be positive")

    kb_ids: set[str] = set()
    cve_ids: set[str] = set()

    for row in tables.get("gold_exposure_facts", ()):
        if str(row.get("read_model_generation_id") or "").strip() != generation:
            continue
        if row.get("active") is not True:
            continue
        _add_weakness(kb_ids, cve_ids, row)

    for row in tables.get("gold_exposure_current", ()):
        if str(row.get("projection_generation_id") or "").strip() != generation:
            continue
        if row.get("active") is not True:
            continue
        _add_weakness(kb_ids, cve_ids, row)

    for row in tables.get("gold_container_exposure_current", ()):
        _add_identifier(cve_ids, "nvd", row.get("cve_id"))

    for row in tables.get("silver_patch_findings", ()):
        _add_identifier(kb_ids, "msrc", row.get("kb_id"))

    for row in tables.get("silver_defender_findings", ()):
        _add_identifier(cve_ids, "nvd", row.get("cve_id"))

    for row in tables.get("silver_container_image_exposure", ()):
        values = row.get("cve_ids")
        if isinstance(values, (list, tuple, set, frozenset)):
            for value in values:
                _add_identifier(cve_ids, "nvd", value)

    if len(kb_ids) + len(cve_ids) > max_identifiers:
        raise ValueError("exposure_identifier_bound_exceeded")
    return ExposureIdentifierSet(
        generation_id=generation,
        kb_ids=tuple(sorted(kb_ids)),
        cve_ids=tuple(sorted(cve_ids)),
    )


class ExposurePrefetchService:
    """Hydrate a bounded, fair slice of the active Exposure generation."""

    def __init__(
        self,
        *,
        discovery: ExposureGenerationDiscovery,
        worker: EnrichmentWorker,
        checkpoint_store: OneLakeDocumentStore,
        max_items: int = 100,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be positive")
        self.discovery = discovery
        self.worker = worker
        self.checkpoint_store = checkpoint_store
        self.max_items = max_items
        self.checkpoint_document = worker.cache.document
        self.clock = clock or (lambda: datetime.now(UTC))

    def run(self) -> ExposurePrefetchReport:
        """Refresh MSRC first, expand durable KB payloads, then hydrate CVEs."""

        identifiers = self.discovery.discover()
        checkpoint = self._checkpoint()
        outcomes: list[EnrichmentRefreshOutcome] = []
        remaining = self.max_items

        msrc_missing, msrc_due = self._eligible_targets(
            EnrichmentTarget("msrc", identifier) for identifier in identifiers.kb_ids
        )
        msrc_budget = remaining if remaining < 4 else max(1, remaining // 4)
        msrc_cursor = self._cursor(
            checkpoint,
            identifiers.generation_id,
            "msrc_cursor",
        )
        selected_msrc = (
            *_after_cursor(msrc_missing, msrc_cursor),
            *_after_cursor(msrc_due, msrc_cursor),
        )[:msrc_budget]
        if selected_msrc:
            outcomes.extend(self.worker.refresh(selected_msrc))
            remaining -= len(selected_msrc)
            checkpoint = self._save_cursor(
                checkpoint,
                generation_id=identifiers.generation_id,
                field="msrc_cursor",
                value=_target_key(selected_msrc[-1]),
            )

        expanded_cves = set(identifiers.cve_ids)
        for kb_id in identifiers.kb_ids:
            record = self.worker.cache.get_record("msrc", kb_id)
            payload = record.get("payload") if record else None
            if not isinstance(payload, Mapping):
                continue
            values = payload.get("cve_ids")
            if not isinstance(values, (list, tuple, set, frozenset)):
                continue
            for value in values:
                _add_identifier(expanded_cves, "nvd", value)

        cve_missing, cve_due = self._eligible_targets(
            EnrichmentTarget(source, cve_id)
            for cve_id in sorted(expanded_cves)
            for source in _CVE_SOURCES
        )
        cve_cursor = self._cursor(
            checkpoint,
            identifiers.generation_id,
            "cve_cursor",
        )
        selected_cves = (
            *_after_cursor(cve_missing, cve_cursor),
            *_after_cursor(cve_due, cve_cursor),
        )[:remaining]
        if selected_cves:
            outcomes.extend(self.worker.refresh(selected_cves))
            self._save_cursor(
                checkpoint,
                generation_id=identifiers.generation_id,
                field="cve_cursor",
                value=_target_key(selected_cves[-1]),
            )

        safe_outcomes = tuple(_safe_outcome(outcome) for outcome in outcomes)
        failed_count = sum(row["status"] == "failed" for row in safe_outcomes)
        return ExposurePrefetchReport(
            status="partial" if failed_count else "succeeded",
            generation_id=identifiers.generation_id,
            discovered_kb_count=len(identifiers.kb_ids),
            direct_cve_count=len(identifiers.cve_ids),
            expanded_cve_count=len(expanded_cves),
            selected_count=len(outcomes),
            attempted_count=sum(row["status"] != "not_due" for row in safe_outcomes),
            failed_count=failed_count,
            outcomes=safe_outcomes,
        )

    def _eligible_targets(
        self,
        targets: Iterable[EnrichmentTarget],
    ) -> tuple[tuple[EnrichmentTarget, ...], tuple[EnrichmentTarget, ...]]:
        """Partition eligible targets so absent records always precede due LKG."""

        missing: list[EnrichmentTarget] = []
        due: list[EnrichmentTarget] = []
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ValueError("prefetch clock must return a timezone-aware datetime")
        now = now.astimezone(UTC)
        for target in targets:
            record = self.worker.cache.get_record(
                target.source,
                target.identifier,
                now=now,
            )
            if record is None:
                missing.append(target)
            elif self.worker.cache.is_due(
                target.source,
                target.identifier,
                now=now,
            ):
                due.append(target)
        return (
            tuple(sorted(missing, key=_target_key)),
            tuple(sorted(due, key=_target_key)),
        )

    def _checkpoint(self) -> dict[str, Any]:
        checkpoint = self.checkpoint_store.read(self.checkpoint_document)
        return checkpoint if isinstance(checkpoint, dict) else {}

    @staticmethod
    def _cursor(
        checkpoint: Mapping[str, Any],
        generation_id: str,
        field: str,
    ) -> str:
        prefetch = checkpoint.get("prefetch")
        if not isinstance(prefetch, Mapping):
            return ""
        if str(prefetch.get("generation_id") or "") != generation_id:
            return ""
        return str(prefetch.get(field) or "")

    def _save_cursor(
        self,
        checkpoint: Mapping[str, Any],
        *,
        generation_id: str,
        field: str,
        value: str,
    ) -> dict[str, Any]:
        current = dict(checkpoint)
        for _attempt in range(_CHECKPOINT_RETRIES):
            revision = int(current.get("revision") or 0)
            previous_prefetch = current.get("prefetch")
            prefetch = (
                dict(previous_prefetch)
                if (
                    isinstance(previous_prefetch, Mapping)
                    and str(previous_prefetch.get("generation_id") or "")
                    == generation_id
                )
                else {}
            )
            updated = {
                **current,
                "schema_version": str(current.get("schema_version") or "2.0.0"),
                "prefetch": {
                    **prefetch,
                    "schema_version": "1.0.0",
                    "generation_id": generation_id,
                    field: value,
                },
                "revision": revision + 1,
            }
            try:
                self.checkpoint_store.write(
                    self.checkpoint_document,
                    updated,
                    expected_revision=revision,
                )
            except DocumentConflictError:
                current = self._checkpoint()
                continue
            return updated
        raise RuntimeError("exposure_prefetch_checkpoint_conflict")


def _add_identifier(target: set[str], source: str, value: object) -> None:
    try:
        target.add(canonical_enrichment_identifier(source, value))
    except (TypeError, ValueError):
        return


def _add_weakness(
    kb_ids: set[str],
    cve_ids: set[str],
    row: Mapping[str, Any],
) -> None:
    kind = str(row.get("weakness_kind") or "").strip().casefold()
    if kind == "kb":
        _add_identifier(kb_ids, "msrc", row.get("weakness_id"))
    elif kind == "cve":
        _add_identifier(cve_ids, "nvd", row.get("weakness_id"))


def _target_key(target: EnrichmentTarget) -> str:
    return (
        f"{target.identifier}|{_SOURCE_ORDER.get(target.source, len(_SOURCE_ORDER))}"
        f"|{target.source}"
    )


def _after_cursor(
    targets: Sequence[EnrichmentTarget],
    cursor: str,
) -> tuple[EnrichmentTarget, ...]:
    ordered = tuple(sorted(targets, key=_target_key))
    if not ordered or not cursor:
        return ordered
    keys = [_target_key(target) for target in ordered]
    index = bisect_right(keys, cursor)
    return ordered[index:] + ordered[:index]


def _safe_outcome(outcome: EnrichmentRefreshOutcome) -> dict[str, Any]:
    row = outcome.to_dict()
    return {
        field: row.get(field)
        for field in (
            "source",
            "identifier",
            "status",
            "attempted_at",
            "succeeded_at",
            "stale",
            "safe_error_code",
        )
    }


__all__ = [
    "DEFAULT_MAX_DISCOVERED_IDENTIFIERS",
    "DEFAULT_MAX_SOURCE_ROWS",
    "ExposureGenerationDiscovery",
    "ExposureIdentifierSet",
    "ExposurePrefetchReport",
    "ExposurePrefetchService",
    "ExposureTableReader",
    "extract_canonical_exposure_ids",
]
