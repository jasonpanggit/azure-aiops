"""Fabric vulnerability assessment pipeline.

The API sync path imports this module so Fabric and local tests execute
the same deterministic KB/CVE enrichment and network-correlation logic as the
existing AIOps ``VulnerabilityIntelligenceService``.  This module performs no
provider calls; callers pass Fabric/Lakehouse rows that were acquired by the
inventory and assessment ingestion layers.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa

from fabric.schema_registry import schema_for
from fabric_pipelines.exposure_observation_dedupe import (
    DedupeReport,
    ObservationDedupeIndex,
    family_class,
)
from intelligence.vulnerability.exposure_contracts import (
    EXPOSURE_FINDINGS_DATASET,
    EXPOSURE_METADATA_DATASET,
    validate_exposure_dataset,
)
from intelligence.vulnerability.exposure_projection import (
    EXPOSURE_GOLD_TABLES,
    ContainerExposureProjection,
    ExposureGoldProjection,
    ExposureTemporalProjection,
    project_exposure_gold,
    project_granular_container_exposure,
    reconcile_exposure_gold,
)
from intelligence.vulnerability.exposure_provenance import ExposureProvenanceIndex
from intelligence.vulnerability.observations import ExposureObservation
from intelligence.vulnerability.projector import (
    ExposureCurrent,
    project_all,
    project_current,
)
from intelligence.vulnerability.service import VulnerabilityIntelligenceService
from operations.exposure_metrics import (
    ExposureMetrics,
    ExposureReconciliationPolicy,
    ExposureReconciliationReport,
    reconcile_exposure_arms,
)
from storage.datasets import DatasetStore
from storage.delta_writer import DeltaWriteMode, DeltaWriter, DeltaWriteResult
from storage.onelake_documents import (
    DocumentConflictError,
    OneLakeDocumentStore,
)

OUTPUT_TABLE = "assessment_vulnerability_findings"
SOURCE_TAG = "fabric_pipeline:vulnerability"
EXPOSURE_OBSERVATIONS_TABLE = "silver_exposure_observations"
EXPOSURE_CURRENT_TABLE = "gold_exposure_current"
CONTAINER_PRODUCT_TABLES = (
    "silver_container_registries",
    "silver_container_logical_images",
    "silver_container_image_digests",
    "silver_container_vulnerability_observations",
    "silver_workload_deployments",
    "metadata_workload_source_checkpoints",
)
CONTAINER_EXPOSURE_CURRENT_TABLE = "gold_container_exposure_current"
CONTAINER_EXPOSURE_COVERAGE_TABLE = "gold_container_exposure_coverage"
EXPOSURE_GOLD_GENERATIONS_TABLE = "metadata_exposure_gold_generations"
EXPOSURE_GOLD_POINTER_DOCUMENT = "exposure/gold-generation-pointer.json"
MIN_RETAINED_GOLD_GENERATIONS = 2
GOLD_RETENTION_DAYS = 7


@dataclass(frozen=True)
class VulnerabilityPipelineResult:
    table_name: str
    findings: list[dict[str, Any]]
    exposures: list[dict[str, Any]]
    summary: dict[str, Any]


@dataclass
class VulnerabilityPipeline:
    cves: Iterable[Mapping[str, Any]] = field(default_factory=tuple)
    security_updates: Iterable[Mapping[str, Any]] = field(default_factory=tuple)
    findings: Iterable[Mapping[str, Any]] = field(default_factory=tuple)
    kb_articles: Iterable[Mapping[str, Any]] = field(default_factory=tuple)
    exploitability_signals: Iterable[Mapping[str, Any]] = field(default_factory=tuple)
    supersedence: Iterable[Mapping[str, Any]] = field(default_factory=tuple)
    epss_scores: Mapping[str, Mapping[str, float]] | None = None
    kev_catalog: Mapping[str, Mapping[str, str]] | None = None
    freshness: str = ""

    def execute(
        self,
        *,
        network_resolver: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> VulnerabilityPipelineResult:
        service = VulnerabilityIntelligenceService.from_rows(
            kb_articles=self.kb_articles,
            security_updates=self.security_updates,
            cves=self.cves,
            findings=self.findings,
            exploitability_signals=self.exploitability_signals,
            supersedence=self.supersedence,
            epss_scores=self.epss_scores,
            kev_catalog=self.kev_catalog,
            freshness=self.freshness,
        )
        if network_resolver is not None:
            service = service.correlate_network(network_resolver)

        exposures = service.exposures()
        exposures_by_cve = {row["cve_id"]: row for row in exposures}
        output_rows = [
            _finding_row(finding, exposures_by_cve.get(finding.cve_id, {}))
            for finding in service.findings
        ]
        return VulnerabilityPipelineResult(
            table_name=OUTPUT_TABLE,
            findings=output_rows,
            exposures=exposures,
            summary=service.summary(),
        )


def run(
    *,
    cves: Iterable[Mapping[str, Any]] = (),
    security_updates: Iterable[Mapping[str, Any]] = (),
    findings: Iterable[Mapping[str, Any]] = (),
    kb_articles: Iterable[Mapping[str, Any]] = (),
    exploitability_signals: Iterable[Mapping[str, Any]] = (),
    supersedence: Iterable[Mapping[str, Any]] = (),
    epss_scores: Mapping[str, Mapping[str, float]] | None = None,
    kev_catalog: Mapping[str, Mapping[str, str]] | None = None,
    freshness: str = "",
    network_resolver: Callable[[str], Mapping[str, Any]] | None = None,
) -> VulnerabilityPipelineResult:
    return VulnerabilityPipeline(
        cves=cves,
        security_updates=security_updates,
        findings=findings,
        kb_articles=kb_articles,
        exploitability_signals=exploitability_signals,
        supersedence=supersedence,
        epss_scores=epss_scores,
        kev_catalog=kev_catalog,
        freshness=freshness,
    ).execute(network_resolver=network_resolver)


@dataclass(frozen=True)
class ExposureGoldPublicationResult:
    generation_id: str
    previous_generation_id: str | None
    readable_generation_id: str
    table_writes: dict[str, DeltaWriteResult]
    merge_counts: dict[str, int]
    reconciliation: dict[str, Any]
    retained_generations: dict[str, dict[str, str]]
    shadow_reconciliation: dict[str, Any] | None = None


@dataclass(frozen=True)
class ExposureGoldStageResult:
    """Reconciled persisted Gold generation awaiting pointer activation."""

    generation_id: str
    previous_generation_id: str | None
    table_writes: dict[str, DeltaWriteResult]
    merge_counts: dict[str, int]
    reconciliation: dict[str, Any]
    published_at: str
    retain_until: str
    expected_pointer_revision: int
    expected_readable_generation: str
    shadow_reconciliation: dict[str, Any] | None = None


@dataclass(frozen=True)
class TemporalExposureMaterialization:
    """Validated temporal rows for append, current-state, and Gold inputs."""

    observation_rows: tuple[dict[str, Any], ...]
    current_rows: tuple[dict[str, Any], ...]
    all_observation_rows: tuple[dict[str, Any], ...]
    dedupe: DedupeReport | None = None

    def write_tables(
        self,
        *,
        copy_rows: bool = True,
    ) -> dict[str, list[dict[str, Any]]]:
        """Return normal Fabric rows, copying mutable records by default."""
        if not copy_rows:
            return {
                EXPOSURE_OBSERVATIONS_TABLE: list(self.observation_rows),
                EXPOSURE_CURRENT_TABLE: list(self.current_rows),
            }
        return {
            EXPOSURE_OBSERVATIONS_TABLE: [dict(row) for row in self.observation_rows],
            EXPOSURE_CURRENT_TABLE: [dict(row) for row in self.current_rows],
        }


class ExposureCutoverBlocked(RuntimeError):
    """Raised after an inactive shadow manifest records unsafe drift."""

    def __init__(self, report: ExposureReconciliationReport) -> None:
        super().__init__("Exposure cutover blocked by semantic shadow reconciliation")
        self.report = report


@dataclass
class ExposureGoldFabricPublisher:
    """Stage, reconcile, persist, then atomically activate Gold generations."""

    table_root: Path | str
    delta_writer: DeltaWriter
    pointer_store: OneLakeDocumentStore | None = None
    pointer_document: str = EXPOSURE_GOLD_POINTER_DOCUMENT
    shadow_reader: Callable[[str, str], Iterable[Mapping[str, Any]]] | None = None
    shadow_authorized_scope_keys: frozenset[str] = frozenset()
    shadow_policy: ExposureReconciliationPolicy = field(
        default_factory=ExposureReconciliationPolicy
    )
    metrics: ExposureMetrics = field(default_factory=ExposureMetrics)

    def __post_init__(self) -> None:
        if self.pointer_store is not None:
            return
        root = str(self.table_root).rstrip("/")
        files_root = (
            f"{root[:-len('/Tables')]}/Files"
            if root.endswith("/Tables")
            else f"{root}/Files"
        )
        self.pointer_store = OneLakeDocumentStore(files_root)

    def publish(
        self,
        datasets: Mapping[str, Iterable[Mapping[str, Any]]],
        *,
        generation_id: str,
        projected_at: str,
        published_at: str | None = None,
    ) -> ExposureGoldPublicationResult:
        """Stage and atomically activate one reconciled Gold generation."""
        return self.activate(
            self.stage(
                datasets,
                generation_id=generation_id,
                projected_at=projected_at,
                published_at=published_at,
            )
        )

    def stage(
        self,
        datasets: Mapping[str, Iterable[Mapping[str, Any]]],
        *,
        generation_id: str,
        projected_at: str,
        published_at: str | None = None,
        completed_table_results: Mapping[str, DeltaWriteResult] | None = None,
        expected_before_versions: Mapping[str, int | None] | None = None,
        table_write_intent_callback: (
            Callable[[str, list[dict[str, Any]]], tuple[str, str]] | None
        ) = None,
        table_result_callback: Callable[[str, DeltaWriteResult], None] | None = None,
        provenance_index: ExposureProvenanceIndex | None = None,
    ) -> ExposureGoldStageResult:
        """Persist a reconciled generation without moving the read pointer.

        ``completed_table_results`` contains caller-validated Delta versions
        from an interrupted attempt. Those tables are not written again.
        ``table_write_intent_callback`` durably fences each pending mutation.
        ``table_result_callback`` runs synchronously after each result.
        ``provenance_index`` replaces the full observation history in
        ``datasets`` with its O(keys) provenance reduction.
        """
        projection = project_exposure_gold(
            datasets,
            generation_id=generation_id,
            projected_at=projected_at,
            provenance_index=provenance_index,
        )
        staged_tables = projection.as_tables()
        # All five products exist in memory before validation or persistence.
        if set(staged_tables) != set(EXPOSURE_GOLD_TABLES):
            raise ValueError("Gold Exposure staging set is incomplete")
        reconciliation = reconcile_exposure_gold(
            datasets, projection, provenance_index
        )
        assert self.pointer_store is not None
        staged_pointer = self.pointer_store.read(self.pointer_document)
        expected_pointer_revision = int(staged_pointer.get("revision") or 0)
        expected_readable_generation = str(
            staged_pointer.get("readable_generation_id") or ""
        ).strip()
        previous_generation_id = expected_readable_generation or None

        root = self.table_root
        if isinstance(root, Path) or "://" not in str(root):
            Path(root).mkdir(parents=True, exist_ok=True)
        completed = dict(completed_table_results or {})
        expected_versions = dict(expected_before_versions or {})
        unexpected = set(completed) - {
            *EXPOSURE_GOLD_TABLES,
            EXPOSURE_GOLD_GENERATIONS_TABLE,
        }
        if unexpected:
            raise ValueError("Completed Gold table result set is invalid")
        if any(result.version is None for result in completed.values()):
            raise ValueError("Completed Gold table result has no Delta version")
        if expected_before_versions is not None and set(expected_versions) != {
            *EXPOSURE_GOLD_TABLES,
            EXPOSURE_GOLD_GENERATIONS_TABLE,
        }:
            raise ValueError("Expected Gold table version set is incomplete")
        writes: dict[str, DeltaWriteResult] = {}
        for table_name in EXPOSURE_GOLD_TABLES:
            version_fence = (
                {"expected_version": expected_versions[table_name]}
                if expected_before_versions is not None
                else {}
            )
            transaction = (
                table_write_intent_callback(
                    table_name,
                    staged_tables[table_name],
                )
                if table_write_intent_callback is not None
                and table_name not in completed
                else ("", "")
            )
            writes[table_name] = completed.get(table_name) or self.delta_writer.write(
                _gold_table_uri(root, table_name),
                staged_tables[table_name],
                mode=DeltaWriteMode.MERGE,
                key_columns=("resource_id",),
                partition_by=("read_model_generation_id",),
                schema=schema_for(table_name),
                required_columns=None,
                transaction_id=transaction[0],
                transaction_digest=transaction[1],
                **version_fence,
            )
            if table_result_callback is not None:
                table_result_callback(table_name, writes[table_name])
        merge_counts = _merge_counts(writes.values())
        shadow_report: ExposureReconciliationReport | None = None
        if self.shadow_reader is not None:
            old_rows = tuple(self.shadow_reader("old", generation_id))
            new_rows = tuple(self.shadow_reader("new", generation_id))
            authorized_scope_keys = self.shadow_authorized_scope_keys or frozenset(
                    str(row.get("scope_key") or "")
                    for row in (*old_rows, *new_rows)
                    if row.get("scope_key")
                )
            shadow_report = reconcile_exposure_arms(
                old_rows,
                new_rows,
                generation_id=generation_id,
                old_completeness=_shadow_completeness(old_rows),
                new_completeness=_shadow_completeness(new_rows),
                authorized_scope_keys=authorized_scope_keys,
                policy=self.shadow_policy,
                metrics=self.metrics,
                checkpoint="post_publication",
            )
        publication_time = _canonical_utc(published_at or projected_at)
        retain_until = (
            (
            datetime.fromisoformat(publication_time)
            + timedelta(days=GOLD_RETENTION_DAYS)
            )
            .isoformat()
            .replace("+00:00", "Z")
        )
        retained_at_stage = staged_pointer.get("retained_generations")
        retained_generation = (
            retained_at_stage.get(generation_id)
            if isinstance(retained_at_stage, Mapping)
            else None
        )
        if isinstance(retained_generation, Mapping):
            publication_time = str(
                retained_generation.get("published_at") or publication_time
            )
            retain_until = str(retained_generation.get("retain_until") or retain_until)
        metadata_row = _gold_generation_row(
            projection,
            previous_generation_id=previous_generation_id,
            reconciliation=reconciliation,
            merge_counts=merge_counts,
            published_at=publication_time,
            retain_until=retain_until,
            shadow_reconciliation=shadow_report,
        )
        metadata_transaction = (
            table_write_intent_callback(
                EXPOSURE_GOLD_GENERATIONS_TABLE,
                [metadata_row],
            )
            if table_write_intent_callback is not None
            and EXPOSURE_GOLD_GENERATIONS_TABLE not in completed
            else ("", "")
        )
        writes[EXPOSURE_GOLD_GENERATIONS_TABLE] = completed.get(
            EXPOSURE_GOLD_GENERATIONS_TABLE
        ) or self.delta_writer.write(
            _gold_table_uri(root, EXPOSURE_GOLD_GENERATIONS_TABLE),
            [metadata_row],
            mode=DeltaWriteMode.MERGE,
            key_columns=("resource_id",),
            schema=schema_for(EXPOSURE_GOLD_GENERATIONS_TABLE),
            required_columns=None,
            transaction_id=metadata_transaction[0],
            transaction_digest=metadata_transaction[1],
            **(
                {
                    "expected_version": expected_versions[
                        EXPOSURE_GOLD_GENERATIONS_TABLE
                    ]
                }
                if expected_before_versions is not None
                else {}
            ),
        )
        if table_result_callback is not None:
            table_result_callback(
                EXPOSURE_GOLD_GENERATIONS_TABLE,
                writes[EXPOSURE_GOLD_GENERATIONS_TABLE],
        )
        merge_counts = _merge_counts(writes.values())
        if shadow_report is not None and shadow_report.blocks_cutover:
            self._record_publication_metrics(
                projection,
                datasets=datasets,
                merge_counts=merge_counts,
            )
            raise ExposureCutoverBlocked(shadow_report)
        self._record_publication_metrics(
            projection,
            datasets=datasets,
            merge_counts=merge_counts,
        )
        return ExposureGoldStageResult(
            generation_id=generation_id,
            previous_generation_id=previous_generation_id,
            table_writes=writes,
            merge_counts=merge_counts,
            reconciliation=reconciliation,
            published_at=publication_time,
            retain_until=retain_until,
            expected_pointer_revision=expected_pointer_revision,
            expected_readable_generation=expected_readable_generation,
            shadow_reconciliation=(
                shadow_report.to_manifest() if shadow_report is not None else None
            ),
        )

    def activate(
        self,
        stage: ExposureGoldStageResult,
    ) -> ExposureGoldPublicationResult:
        """Move the readable pointer after all caller finalization succeeds."""
        if not isinstance(stage, ExposureGoldStageResult):
            raise TypeError("stage must be an ExposureGoldStageResult")
        pointer = self._activate(
            stage.generation_id,
            published_at=stage.published_at,
            retain_until=stage.retain_until,
            expected_revision=stage.expected_pointer_revision,
            expected_readable_generation=(stage.expected_readable_generation),
        )
        merge_counts = {
            **stage.merge_counts,
            "conflict": int(pointer.get("activation_conflicts") or 0),
        }
        return ExposureGoldPublicationResult(
            generation_id=stage.generation_id,
            previous_generation_id=stage.previous_generation_id,
            readable_generation_id=str(pointer["readable_generation_id"]),
            table_writes=stage.table_writes,
            merge_counts=merge_counts,
            reconciliation=stage.reconciliation,
            retained_generations={
                str(key): dict(value)
                for key, value in pointer["retained_generations"].items()
            },
            shadow_reconciliation=stage.shadow_reconciliation,
        )

    def _record_publication_metrics(
        self,
        projection: ExposureGoldProjection,
        *,
        datasets: Mapping[str, Iterable[Mapping[str, Any]]],
        merge_counts: Mapping[str, int],
    ) -> None:
        self.metrics.record_merge(merge_counts)
        enrichment_rows = tuple(datasets.get("silver_exposure_enrichment", ()))
        enrichment_succeeded = sum(
            1
            for row in enrichment_rows
            if str(row.get("status") or row.get("state") or "").casefold()
            in {"complete", "fresh", "ok", "succeeded"}
        )
        enrichment_completeness = (
            "healthy-empty"
            if not enrichment_rows
            else "complete"
            if enrichment_succeeded == len(enrichment_rows)
            else "partial"
        )
        self.metrics.record_enrichment(
            attempted=len(enrichment_rows),
            succeeded=enrichment_succeeded,
            completeness=enrichment_completeness,
        )
        facts = tuple(projection.facts)
        represented = sum(
            1
            for row in facts
            if str(row.get("completeness") or "").casefold() == "complete"
        )
        total = len(facts)
        self.metrics.record_coverage(
            represented=represented,
            total=total,
            unknown=max(0, total - represented),
            completeness=(
                "healthy-empty"
                if total == 0
                else "complete"
                if represented == total
                else "partial"
            ),
        )

    def readable_generation_id(self) -> str | None:
        assert self.pointer_store is not None
        pointer = self.pointer_store.read(self.pointer_document)
        value = str(pointer.get("readable_generation_id") or "").strip()
        return value or None

    def activate_generation(self, generation_id: str) -> str:
        """Rollback/read-forward by switching only to a retained success."""

        rows = (
            self.delta_writer.read(
                _gold_table_uri(
                    self.table_root,
                    EXPOSURE_GOLD_GENERATIONS_TABLE,
                )
            )
            if self.delta_writer.exists(
                _gold_table_uri(
                    self.table_root,
                    EXPOSURE_GOLD_GENERATIONS_TABLE,
                )
            )
            else []
        )
        matching = [
            row
            for row in rows
            if str(row.get("read_model_generation_id") or "") == generation_id
            and str(row.get("reconciliation_status") or "") == "reconciled"
        ]
        if not matching:
            raise ValueError("Gold Exposure generation is not retained and reconciled")
        selected = max(
            matching,
            key=lambda row: str(row.get("published_at") or ""),
        )
        assert self.pointer_store is not None
        current_pointer = self.pointer_store.read(self.pointer_document)
        pointer = self._activate(
            generation_id,
            published_at=str(selected["published_at"]),
            retain_until=str(selected["retain_until"]),
            expected_revision=int(current_pointer.get("revision") or 0),
            expected_readable_generation=str(
                current_pointer.get("readable_generation_id") or ""
            ),
        )
        return str(pointer["readable_generation_id"])

    def _activate(
        self,
        generation_id: str,
        *,
        published_at: str,
        retain_until: str,
        expected_revision: int,
        expected_readable_generation: str,
    ) -> dict[str, Any]:
        assert self.pointer_store is not None
        pointer = self.pointer_store.read(self.pointer_document)
        revision = int(pointer.get("revision") or 0)
        previous = str(pointer.get("readable_generation_id") or "").strip()
        if revision != expected_revision or previous != (expected_readable_generation):
            if previous == generation_id:
                return pointer
            raise RuntimeError("Gold Exposure pointer changed after generation staging")
        retained_raw = pointer.get("retained_generations")
        retained = (
            {
                str(key): dict(value)
                for key, value in retained_raw.items()
                if isinstance(value, Mapping)
            }
            if isinstance(retained_raw, Mapping)
            else {}
        )
        retained.setdefault(
            generation_id,
            {
                "published_at": published_at,
                "retain_until": retain_until,
            },
        )
        document = {
            "schema_version": "1.0.0",
            "revision": revision + 1,
            "readable_generation_id": generation_id,
            "previous_generation_id": (
                previous
                if previous and previous != generation_id
                else pointer.get("previous_generation_id")
            ),
            "activated_at": published_at,
            # Generations are not deleted here. Keeping all known
            # successes exceeds the minimum two/seven-day rollback
            # guarantee and lets a separate retention job prune safely.
            "minimum_retained_generations": MIN_RETAINED_GOLD_GENERATIONS,
            "retention_days": GOLD_RETENTION_DAYS,
            "retained_generations": dict(sorted(retained.items())),
            "activation_conflicts": 0,
        }
        try:
            self.pointer_store.write(
                self.pointer_document,
                document,
                expected_revision=revision,
            )
        except DocumentConflictError as exc:
            raise RuntimeError("Gold Exposure generation activation conflict") from exc
        return document


def _gold_generation_row(
    projection: ExposureGoldProjection,
    *,
    previous_generation_id: str | None,
    reconciliation: Mapping[str, Any],
    merge_counts: Mapping[str, int],
    published_at: str,
    retain_until: str,
    shadow_reconciliation: ExposureReconciliationReport | None = None,
) -> dict[str, Any]:
    generation_id = projection.generation_id
    reconciliation_manifest: dict[str, Any] = dict(reconciliation)
    reconciliation_status = str(reconciliation["status"])
    if shadow_reconciliation is not None:
        reconciliation_manifest = {
            "gold": dict(reconciliation),
            "shadow": shadow_reconciliation.to_manifest(),
        }
        if shadow_reconciliation.blocks_cutover:
            reconciliation_status = "shadow_blocked"
    change_version = hashlib.sha256(
        json.dumps(
            {
                "reconciliation_hash": str(reconciliation["reconciliation_hash"]),
                "previous_generation_id": previous_generation_id or "",
                "published_at": published_at,
                "retain_until": retain_until,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return {
        "tenant_id": "system",
        "subscription_id": "not-applicable",
        "resource_id": generation_id,
        "timestamp": published_at,
        "change_version": change_version,
        "ingestion_run_id": generation_id,
        "read_model_generation_id": generation_id,
        "previous_generation_id": previous_generation_id,
        "reconciliation_status": reconciliation_status,
        "reconciliation_hash": str(reconciliation["reconciliation_hash"]),
        "reconciliation_json": json.dumps(
            reconciliation_manifest,
            sort_keys=True,
            separators=(",", ":"),
        ),
        "table_row_counts_json": json.dumps(
            reconciliation["table_row_counts"],
            sort_keys=True,
            separators=(",", ":"),
        ),
        "merge_counts_json": json.dumps(
            dict(merge_counts),
            sort_keys=True,
            separators=(",", ":"),
        ),
        "published_at": published_at,
        "retain_until": retain_until,
    }


def _shadow_completeness(
    rows: Iterable[Mapping[str, Any]],
) -> str:
    values = {
        str(row.get("completeness") or "").strip().casefold()
        for row in rows
        if row.get("completeness")
    }
    if not values:
        return "healthy-empty"
    if values == {"complete"}:
        return "complete"
    if "unavailable" in values:
        return "unavailable"
    if "stale" in values:
        return "stale"
    return "partial"


def _merge_counts(
    writes: Iterable[DeltaWriteResult],
) -> dict[str, int]:
    results = tuple(writes)
    inserted = sum(result.rows_added for result in results)
    updated = sum(result.rows_changed for result in results)
    noop = sum(
        max(
            0,
            result.rows_processed - result.rows_added - result.rows_changed,
        )
        for result in results
    )
    return {
        "insert": inserted,
        "update": updated,
        "noop": noop,
        "conflict": 0,
    }


def _gold_table_uri(root: Path | str, table_name: str) -> Path | str:
    if isinstance(root, Path) or "://" not in str(root):
        return Path(root) / table_name
    return f"{str(root).rstrip('/')}/{table_name}"


def _canonical_utc(value: str) -> str:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Gold Exposure publication time requires a timezone")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class TemporalExposureFabricWriter:
    """Validate and dual-write append-only history plus replaceable current."""

    table_root: Path | str
    delta_writer: DeltaWriter
    write_modes: dict[str, DeltaWriteMode] = field(
        default_factory=lambda: {
            EXPOSURE_OBSERVATIONS_TABLE: DeltaWriteMode.APPEND,
            EXPOSURE_CURRENT_TABLE: DeltaWriteMode.SNAPSHOT_MERGE,
        }
    )

    def publish(
        self,
        projection: ExposureTemporalProjection,
    ) -> dict[str, DeltaWriteResult]:
        root = Path(self.table_root)
        observation_uri = root / EXPOSURE_OBSERVATIONS_TABLE
        current_uri = root / EXPOSURE_CURRENT_TABLE
        existing_rows = (
            self.delta_writer.read(observation_uri)
            if self.delta_writer.exists(observation_uri)
            else []
        )
        materialized = materialize_temporal_exposure_tables(
            projection,
            existing_rows=existing_rows,
        )
        tables = materialized.write_tables()

        root.mkdir(parents=True, exist_ok=True)
        results = {
            EXPOSURE_OBSERVATIONS_TABLE: self.delta_writer.write(
                observation_uri,
                tables[EXPOSURE_OBSERVATIONS_TABLE],
                mode=self.write_modes[EXPOSURE_OBSERVATIONS_TABLE],
                key_columns=("resource_id",),
                schema=schema_for(EXPOSURE_OBSERVATIONS_TABLE),
                required_columns=None,
            )
        }
        results[EXPOSURE_CURRENT_TABLE] = self.delta_writer.write(
            current_uri,
            tables[EXPOSURE_CURRENT_TABLE],
            mode=self.write_modes[EXPOSURE_CURRENT_TABLE],
            key_columns=("resource_id",),
            schema=schema_for(EXPOSURE_CURRENT_TABLE),
            required_columns=None,
        )
        return results


def project_container_exposure(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
) -> ContainerExposureProjection:
    """Public pipeline seam for type-aware container Exposure projection."""

    return project_granular_container_exposure(datasets)


# Columns whose values are unique per observation; interning them gains nothing.
_UNIQUE_OBSERVATION_COLUMNS = frozenset(
    {"observation_id", "resource_id", "change_version"}
)
OBSERVATION_HISTORY_COLUMNS = tuple(
    field_name for field_name in ExposureObservation.__dataclass_fields__
)


def _identity_digest(observation: ExposureObservation) -> bytes:
    return hashlib.blake2b(
        _observation_identity_content(observation).encode("utf-8"),
        digest_size=16,
    ).digest()


@dataclass
class ExposureObservationHistory:
    """Single-pass, bounded view of the persisted append-only observation history.

    Only what the temporal projection needs is retained: the validated Fabric
    row of every observation visible to the source generation (the Gold inputs),
    and a 16-byte identity digest per persisted observation id for the
    immutable-content check. Raw persisted batches are never kept.
    """

    visible_until: str | None = None
    visible_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    known_digests: dict[str, bytes] = field(default_factory=dict)
    visible_count: int = 0
    known_count: int = 0
    # Latest stable digest per key; only built when observation dedupe is on.
    dedupe: ObservationDedupeIndex | None = None
    _strings: dict[str, str] = field(default_factory=dict, repr=False)

    def add(
        self,
        row: Mapping[str, Any],
        *,
        visible: bool | None = None,
        known: bool = True,
    ) -> None:
        """Fold one persisted row in; ``visible`` defaults to the time filter."""
        if visible is None:
            visible = (
                self.visible_until is None
                or str(row.get("ingested_at") or "") <= self.visible_until
            )
        strings = self._strings
        interned = {
            key: (
                strings.setdefault(value, value)
                if type(value) is str and key not in _UNIQUE_OBSERVATION_COLUMNS
                else value
            )
            for key, value in row.items()
        }
        observation = _observation_from_fabric_row(interned)
        digest = _identity_digest(observation)
        if known:
            self.known_digests[observation.observation_id] = digest
            self.known_count += 1
        if not visible:
            return
        self.visible_count += 1
        previous = self.visible_rows.get(observation.observation_id)
        if previous is None:
            self.visible_rows[observation.observation_id] = _observation_fabric_row(
                observation
            )
            if self.dedupe is not None:
                self.dedupe.note(observation)
        elif _identity_digest(_observation_from_fabric_row(previous)) != digest:
            raise ValueError(
                "Conflicting immutable observation content for "
                f"{observation.observation_id}"
            )

    def add_batches(self, batches: Iterable[Iterable[Mapping[str, Any]]]) -> None:
        for batch in batches:
            for row in batch:
                self.add(row)


def load_exposure_observation_history(
    batches: Iterable[Iterable[Mapping[str, Any]]],
    *,
    visible_until: str | None = None,
    observation_dedupe: bool = False,
) -> ExposureObservationHistory:
    """Stream persisted observation batches into a bounded history."""
    history = ExposureObservationHistory(
        visible_until=visible_until,
        dedupe=ObservationDedupeIndex() if observation_dedupe else None,
    )
    history.add_batches(batches)
    return history


def restrict_resolutions_to_open_keys(
    projection: ExposureTemporalProjection,
    persisted_active_families: Callable[[frozenset[str]], Mapping[str, frozenset[str]]],
) -> ExposureTemporalProjection:
    """Keep a Defender sub-assessment resolution only if it closes an open key.

    A source-inactive sub-assessment is a resolved observation, but only for a
    ``current_key`` whose persisted history still has that evidence family
    active; anything else would flood the table with rows for keys that never
    opened. A resolution is also dropped when this run still reports the key
    unhealthy, so a mixed-status duplicate can never close it.
    ``persisted_active_families`` maps the candidate keys to the families the
    already-persisted history leaves active, using the caller's own history.
    """
    candidates = [
        observation
        for observation in projection.observations
        if observation.event == "resolved"
        and family_class(observation.source_family) == "defender_subassessment"
    ]
    if not candidates:
        return projection
    keys = frozenset(observation.current_key for observation in candidates)
    reported_active = {
        (observation.current_key, observation.evidence_family)
        for observation in projection.observations
        if observation.event in {"missing", "reintroduced"}
    }
    persisted = persisted_active_families(keys)
    dropped = {
        observation.observation_id
        for observation in candidates
        if observation.evidence_family
        not in persisted.get(observation.current_key, frozenset())
        or (observation.current_key, observation.evidence_family) in reported_active
    }
    if not dropped:
        return projection
    return replace(
        projection,
        observations=tuple(
            observation
            for observation in projection.observations
            if observation.observation_id not in dropped
        ),
    )


def materialize_temporal_exposure_tables(
    projection: ExposureTemporalProjection,
    *,
    existing_rows: Iterable[Mapping[str, Any]] = (),
    known_observation_rows: Iterable[Mapping[str, Any]] | None = None,
    history: ExposureObservationHistory | None = None,
    stage_callback: Callable[[str, str, int], None] | None = None,
    observation_dedupe: bool = False,
) -> TemporalExposureMaterialization:
    """Build append-only and current rows while retaining full Gold history.

    ``history`` carries the persisted history already folded in one streaming
    pass; ``existing_rows``/``known_observation_rows`` are the equivalent
    in-memory inputs and are folded the same way. ``observation_dedupe`` drops
    unchanged re-observations (``fabric_pipelines.exposure_observation_dedupe``);
    the publication job's slim path always does, this full-history path is
    the test oracle and the backfill writer and leaves it off by default.
    """
    if history is None:
        history = ExposureObservationHistory(
            dedupe=ObservationDedupeIndex() if observation_dedupe else None
        )
        for row in existing_rows:
            history.add(row, visible=True, known=known_observation_rows is None)
        for row in known_observation_rows or ():
            history.add(row, visible=False, known=True)
    elif existing_rows or known_observation_rows is not None:
        raise ValueError("Pass either history or in-memory observation rows")

    def persisted_active_families(
        keys: frozenset[str],
    ) -> dict[str, frozenset[str]]:
        grouped: dict[str, list[ExposureObservation]] = {}
        for row in history.visible_rows.values():
            if row["current_key"] in keys:
                grouped.setdefault(row["current_key"], []).append(
                    _observation_from_fabric_row(row)
                )
        return {
            key: frozenset(
                project_current(rows, generation_id=projection.generation_id)
                .active_source_families
            )
            for key, rows in grouped.items()
        }

    projection = restrict_resolutions_to_open_keys(
        projection, persisted_active_families
    )
    dedupe_plan = None
    if observation_dedupe:
        if history.dedupe is None:
            raise ValueError("Observation dedupe requires a history with a dedupe index")
        dedupe_plan = history.dedupe.plan(
            projection.observations,
            is_known=lambda observation_id: (
                observation_id in history.visible_rows
                or observation_id in history.known_digests
            ),
        )
    drop_ids = dedupe_plan.drop_ids if dedupe_plan is not None else frozenset()
    if stage_callback is not None:
        stage_callback("temporal_observation_combination", "started", 0)
    combined_rows = dict(history.visible_rows)
    incoming: list[tuple[ExposureObservation, bytes]] = []
    incoming_digests: dict[str, bytes] = {}
    for observation in projection.observations:
        digest = _identity_digest(observation)
        incoming.append((observation, digest))
        previous_digest = incoming_digests.get(observation.observation_id)
        if previous_digest is None and observation.observation_id in combined_rows:
            previous_digest = _identity_digest(
                _observation_from_fabric_row(combined_rows[observation.observation_id])
            )
        if previous_digest is not None:
            if previous_digest != digest:
                raise ValueError(
                    "Conflicting immutable observation content for "
                    f"{observation.observation_id}"
                )
            continue
        if observation.observation_id in drop_ids:
            continue
        incoming_digests[observation.observation_id] = digest
        combined_rows[observation.observation_id] = _observation_fabric_row(
            observation
        )
    if stage_callback is not None:
        stage_callback(
            "temporal_observation_combination",
            "completed",
            len(combined_rows),
        )
        stage_callback("temporal_current_projection", "started", 0)
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in combined_rows.values():
        groups.setdefault(row["current_key"], []).append(row)
    current_rows_list: list[dict[str, Any]] = []
    for current_key in sorted(groups):
        selected = _current_snapshot_observations(
            tuple(_observation_from_fabric_row(row) for row in groups[current_key]),
            projection,
        )
        if not selected:
            continue
        current = project_all(selected, generation_id=projection.generation_id)
        projected_at = max(observation.ingested_at for observation in selected)
        current_rows_list.extend(
            _current_fabric_row(item, projected_at=projected_at) for item in current
        )
    del groups
    current_rows = tuple(current_rows_list)
    if stage_callback is not None:
        stage_callback(
            "temporal_current_projection",
            "completed",
            len(current_rows),
        )
        stage_callback("temporal_immutable_checks", "started", 0)
    for observation, digest in incoming:
        previous_digest = history.known_digests.get(observation.observation_id)
        if previous_digest is not None and previous_digest != digest:
            raise ValueError(
                "Conflicting immutable observation content for "
                f"{observation.observation_id}"
            )
    if stage_callback is not None:
        stage_callback(
            "temporal_immutable_checks",
            "completed",
            history.known_count,
        )
    ordered_ids = sorted(combined_rows)
    all_observation_rows = tuple(combined_rows[key] for key in ordered_ids)
    new_observation_ids = {
        observation.observation_id
        for observation, _ in incoming
        if observation.observation_id not in history.known_digests
    }
    observation_rows = tuple(
        combined_rows[key] for key in ordered_ids if key in new_observation_ids
    )
    _validate_temporal_rows(
        list(observation_rows),
        list(current_rows),
        combined_rows.keys(),
    )
    return TemporalExposureMaterialization(
        observation_rows=observation_rows,
        current_rows=current_rows,
        all_observation_rows=all_observation_rows,
        dedupe=None if dedupe_plan is None else dedupe_plan.report,
    )


def _current_snapshot_observations(
    observations: tuple[ExposureObservation, ...],
    projection: ExposureTemporalProjection,
) -> tuple[ExposureObservation, ...]:
    if not projection.authoritative_aum_scopes:
        return observations
    selected: list[ExposureObservation] = []
    for observation in observations:
        if observation.evidence_family != "aum":
            selected.append(observation)
            continue
        subscription_id = _subscription_from_target(observation.target_id)
        scope = (
            observation.tenant_id.casefold(),
            subscription_id.casefold(),
            observation.connection_id.casefold(),
        )
        if scope in projection.aum_snapshot_scopes:
            if scope not in projection.authoritative_aum_scopes or (
                *scope,
                observation.current_key,
            ) in projection.authoritative_aum_current_keys:
                selected.append(observation)
            continue
        if (
            observation.connection_id.casefold().startswith("legacy:")
            and projection.aum_legacy_retirement_coverage.retires(
                tenant_id=scope[0],
                subscription_id=scope[1],
                connection_id=scope[2],
            )
        ):
            continue
        selected.append(observation)
    return tuple(selected)


def materialize_container_exposure_tables(
    datasets: Mapping[str, Iterable[Mapping[str, Any]]],
    *,
    projected_at: str,
    source_generation: str,
) -> dict[str, list[dict[str, Any]]]:
    """Build validated container current and coverage rows without I/O."""
    products = {
        table_name: [dict(row) for row in datasets.get(table_name, ())]
        for table_name in CONTAINER_PRODUCT_TABLES
    }
    projection = project_container_exposure(products)
    current_rows = [_container_current_fabric_row(row) for row in projection.findings]
    observed_at = max(
        (
            str(row.get("observed_at") or "")
            for row in projection.findings
            if row.get("observed_at")
        ),
        default=projected_at,
    )
    coverage_generation = max(
        (
            generation
            for row in projection.findings
            for generation in row["source_generations"]
        ),
        default=source_generation,
    )
    result = {
        CONTAINER_EXPOSURE_CURRENT_TABLE: current_rows,
        CONTAINER_EXPOSURE_COVERAGE_TABLE: [
            _container_coverage_fabric_row(
                projection.coverage,
                projected_at=observed_at,
                source_generation=coverage_generation,
            )
        ],
    }
    _validate_container_fabric_products({**products, **result})
    return result


@dataclass
class ContainerExposureFabricWriter:
    """Validate granular products before publishing additive Silver and Gold."""

    table_root: Path | str
    delta_writer: DeltaWriter
    write_modes: dict[str, DeltaWriteMode] = field(
        default_factory=lambda: {
            "silver_container_registries": DeltaWriteMode.SNAPSHOT_MERGE,
            "silver_container_logical_images": DeltaWriteMode.SNAPSHOT_MERGE,
            "silver_container_image_digests": DeltaWriteMode.SNAPSHOT_MERGE,
            "silver_container_vulnerability_observations": (DeltaWriteMode.APPEND),
            "silver_workload_deployments": DeltaWriteMode.MERGE,
            "metadata_workload_source_checkpoints": DeltaWriteMode.MERGE,
            CONTAINER_EXPOSURE_CURRENT_TABLE: DeltaWriteMode.SNAPSHOT_MERGE,
            CONTAINER_EXPOSURE_COVERAGE_TABLE: DeltaWriteMode.SNAPSHOT_MERGE,
        }
    )

    def publish(
        self,
        datasets: Mapping[str, Iterable[Mapping[str, Any]]],
    ) -> dict[str, DeltaWriteResult]:
        products = {
            table_name: [dict(row) for row in datasets.get(table_name, ())]
            for table_name in CONTAINER_PRODUCT_TABLES
        }
        projected_at = max(
            (
                str(row.get("observed_at") or "")
                for rows in products.values()
                for row in rows
                if row.get("observed_at")
            ),
            default="1970-01-01T00:00:00Z",
        )
        projected = materialize_container_exposure_tables(
            products,
            projected_at=projected_at,
            source_generation="container-exposure",
        )
        publish_rows = {**products, **projected}

        root = Path(self.table_root)
        root.mkdir(parents=True, exist_ok=True)
        results: dict[str, DeltaWriteResult] = {}
        for table_name, rows in publish_rows.items():
            results[table_name] = self.delta_writer.write(
                root / table_name,
                rows,
                mode=self.write_modes[table_name],
                key_columns=("resource_id",),
                schema=schema_for(table_name),
                required_columns=None,
            )
        return results

    def read_products(self) -> dict[str, list[dict[str, Any]]]:
        root = Path(self.table_root)
        return {
            table_name: self.delta_writer.read(root / table_name)
            if self.delta_writer.exists(root / table_name)
            else []
            for table_name in CONTAINER_PRODUCT_TABLES
        }


def _container_current_fabric_row(
    finding: Mapping[str, Any],
) -> dict[str, Any]:
    observed_at = str(finding.get("observed_at") or "")
    source_generations = list(finding.get("source_generations") or ())
    base = {
        "tenant_id": str(finding.get("tenant_id") or ""),
        "subscription_id": str(finding.get("subscription_id") or ""),
        "resource_id": str(finding["container_exposure_id"]),
        "timestamp": observed_at,
        "change_version": str(finding["container_exposure_id"]),
        "ingestion_run_id": (
            source_generations[-1] if source_generations else "container-exposure"
        ),
    }
    return {
        **base,
        **{
            key: value
            for key, value in finding.items()
            if key
            not in {
                "tenant_id",
                "subscription_id",
                "unknown_reason_counts",
            }
        },
        "unknown_reason_counts_json": json.dumps(
            finding.get("unknown_reason_counts") or {},
            sort_keys=True,
            separators=(",", ":"),
        ),
    }


def _container_coverage_fabric_row(
    coverage: Mapping[str, Any],
    *,
    projected_at: str,
    source_generation: str,
) -> dict[str, Any]:
    coverage_id = f"container-coverage:v1:{source_generation}"
    return {
        "tenant_id": "system",
        "subscription_id": "not-applicable",
        "resource_id": coverage_id,
        "timestamp": projected_at,
        "change_version": coverage_id,
        "ingestion_run_id": source_generation,
        "coverage_id": coverage_id,
        "contract_version": "1.0.0",
        "represented_workload_count": int(coverage["represented_workload_count"]),
        "total_workload_count": int(coverage["total_workload_count"]),
        "unknown_workload_count": int(coverage["unknown_workload_count"]),
        "unknown_reason_counts_json": json.dumps(
            coverage.get("unknown_reason_counts") or {},
            sort_keys=True,
            separators=(",", ":"),
        ),
    }


def _validate_container_fabric_products(
    datasets: Mapping[str, list[dict[str, Any]]],
) -> None:
    for table_name in (
        *CONTAINER_PRODUCT_TABLES,
        CONTAINER_EXPOSURE_CURRENT_TABLE,
        CONTAINER_EXPOSURE_COVERAGE_TABLE,
    ):
        pa.Table.from_pylist(
            datasets.get(table_name, []),
            schema=schema_for(table_name),
        )
    observations = datasets["silver_container_vulnerability_observations"]
    if len(
        {str(row.get("vulnerability_observation_id") or "") for row in observations}
    ) != len(observations):
        raise ValueError("Duplicate container vulnerability observation identity")
    if any(
        str(row.get("target_kind") or "") != "container_image" for row in observations
    ):
        raise ValueError("Container observation target kind is unsafe")
    if any(
        row.get("server_patch_eligible") is not False
        for row in datasets[CONTAINER_EXPOSURE_CURRENT_TABLE]
    ):
        raise ValueError("Container exposure cannot enter server patch eligibility")


def _observation_identity_content(
    observation: ExposureObservation,
) -> str:
    row = observation.to_dict()
    for field_name in (
        "ingested_at",
        "run_at",
        "published_at",
        "enriched_at",
        "source_generation",
    ):
        row.pop(field_name, None)
    return json.dumps(row, sort_keys=True, separators=(",", ":"))


def _observation_fabric_row(observation: ExposureObservation) -> dict[str, Any]:
    row = observation.to_dict()
    return {
        "tenant_id": observation.tenant_id,
        "subscription_id": _subscription_from_target(observation.target_id),
        "resource_id": observation.observation_id,
        "timestamp": observation.event_time or observation.ingested_at,
        "change_version": observation.observation_id,
        "ingestion_run_id": observation.source_generation or observation.run_at,
        **row,
    }


def _observation_from_fabric_row(row: Mapping[str, Any]) -> ExposureObservation:
    return ExposureObservation.from_dict(row)


def _current_fabric_row(
    current: ExposureCurrent,
    *,
    projected_at: str,
) -> dict[str, Any]:
    return {
        "tenant_id": current.tenant_id,
        "subscription_id": _subscription_from_target(current.target_id),
        "resource_id": current.current_key,
        "timestamp": current.last_observed_at or projected_at,
        "change_version": current.change_version,
        "ingestion_run_id": current.projection_generation_id,
        "current_key": current.current_key,
        "contract_version": current.contract_version,
        "projection_generation_id": current.projection_generation_id,
        "target_id": current.target_id,
        "target_kind": current.target_kind,
        "weakness_id": current.weakness_id,
        "weakness_kind": current.weakness_kind,
        "state": current.state,
        "active": current.active,
        "active_source_families": list(current.active_source_families),
        "source_states_json": json.dumps(
            dict(current.source_states),
            sort_keys=True,
            separators=(",", ":"),
        ),
        "first_detected_at": current.first_detected_at,
        "first_detection_quality": current.first_detection_quality,
        "episode_started_at": current.episode_started_at,
        "last_observed_at": current.last_observed_at,
        "reintroduction_count": current.reintroduction_count,
        "observation_count": current.observation_count,
        "last_observation_id": current.last_observation_id,
    }


def _validate_temporal_rows(
    observation_rows: list[dict[str, Any]],
    current_rows: list[dict[str, Any]],
    observation_ids: Collection[str],
) -> None:
    observation_schema = schema_for(EXPOSURE_OBSERVATIONS_TABLE)
    current_schema = schema_for(EXPOSURE_CURRENT_TABLE)
    pa.Table.from_pylist(observation_rows, schema=observation_schema)
    pa.Table.from_pylist(current_rows, schema=current_schema)
    if any(row["last_observation_id"] not in observation_ids for row in current_rows):
        raise ValueError("Current Exposure row references an unknown observation")
    if any(
        row["projection_generation_id"] != row["ingestion_run_id"]
        for row in current_rows
    ):
        raise ValueError("Current Exposure row is not generation-qualified")


def _subscription_from_target(target_id: str) -> str:
    parts = [part for part in target_id.split("/") if part]
    for index, part in enumerate(parts[:-1]):
        if part.casefold() == "subscriptions":
            return parts[index + 1].casefold()
    return "not-applicable"


def publish_exposure_page(
    store: DatasetStore,
    findings: Iterable[Mapping[str, Any]],
    *,
    generation_id: str,
    source_status: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate and atomically publish one authoritative Exposure generation."""
    normalized_findings = [dict(row) for row in findings]
    normalized_status = [dict(row) for row in source_status]
    metadata = [
        {
            "read_model_generation_id": generation_id,
            "source_status": normalized_status,
        }
    ]
    reports = (
        validate_exposure_dataset(EXPOSURE_FINDINGS_DATASET, normalized_findings),
        validate_exposure_dataset(EXPOSURE_METADATA_DATASET, metadata),
    )
    generation_values = {
        str(row.get("read_model_generation_id") or "") for row in normalized_findings
    }
    if generation_values != {generation_id}:
        raise ValueError(
            "Exposure quality validation failed: every finding must use the "
            "published generation"
        )
    failed = [report.to_dict() for report in reports if not report.passed]
    if failed:
        raise ValueError(f"Exposure quality validation failed: {failed}")

    return store.publish(
        {
            EXPOSURE_FINDINGS_DATASET: normalized_findings,
            EXPOSURE_METADATA_DATASET: metadata,
        },
        {},
        {
            "runId": generation_id,
            "status": "completed",
            "readModelGenerationId": generation_id,
        },
        ontology={},
    )


def _finding_row(finding: Any, exposure: Mapping[str, Any]) -> dict[str, Any]:
    row = finding.to_dict()
    return {
        "finding_id": row["finding_id"],
        "resource_id": row["server_id"],
        "cve_id": row["cve_id"],
        "missing_kb": row["missing_kb"],
        "severity": row["severity"],
        "network_exposure": row["network_exposure"],
        "reachable": row["reachable"],
        "exploit_signal": row["exploit_signal"],
        "epss_score": exposure.get("epss_score", 0.0),
        "is_known_exploited": exposure.get("is_known_exploited", False),
        "priority_score": exposure.get("priority_score", 0.0),
        "expected_risk_reduction": exposure.get("expected_risk_reduction", 0.0),
        "business_service": row["business_service"],
        "application": row["application"],
        "environment": row["environment"],
        "source": SOURCE_TAG,
    }


__all__ = [
    "CONTAINER_EXPOSURE_COVERAGE_TABLE",
    "CONTAINER_EXPOSURE_CURRENT_TABLE",
    "CONTAINER_PRODUCT_TABLES",
    "EXPOSURE_CURRENT_TABLE",
    "EXPOSURE_GOLD_GENERATIONS_TABLE",
    "EXPOSURE_GOLD_POINTER_DOCUMENT",
    "EXPOSURE_GOLD_TABLES",
    "EXPOSURE_OBSERVATIONS_TABLE",
    "GOLD_RETENTION_DAYS",
    "MIN_RETAINED_GOLD_GENERATIONS",
    "OBSERVATION_HISTORY_COLUMNS",
    "OUTPUT_TABLE",
    "SOURCE_TAG",
    "ContainerExposureFabricWriter",
    "ExposureCutoverBlocked",
    "ExposureGoldFabricPublisher",
    "ExposureGoldPublicationResult",
    "ExposureGoldStageResult",
    "ExposureObservationHistory",
    "TemporalExposureFabricWriter",
    "TemporalExposureMaterialization",
    "VulnerabilityPipeline",
    "VulnerabilityPipelineResult",
    "load_exposure_observation_history",
    "materialize_container_exposure_tables",
    "materialize_temporal_exposure_tables",
    "project_container_exposure",
    "publish_exposure_page",
    "restrict_resolutions_to_open_keys",
    "run",
]
