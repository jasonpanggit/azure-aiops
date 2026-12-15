"""Domain projection computed before, and outside, a publication transaction.

``FabricProjectionCoordinator.project`` runs every mapper, workload, temporal,
container, lifecycle, remediation, change, predictive, incident and ontology
candidate computation without holding the OneLake publication lock.
``FabricSyncService.publish_selected_products`` then writes the already-computed
:class:`ProjectedFabricProducts`; it performs no business projection inside the
critical section. Inputs that projection read from the lakehouse are pinned by
``publication_state_basis`` so a publication that advanced them in the interim
is detected under the lock and the stale projection is rejected.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fabric_pipelines import (
    change_pipeline,
    incident_pipeline,
    predictive_pipeline,
)
from fabric_pipelines.exposure_history_slim import (
    SLIM_HISTORY_COLUMNS,
    assert_slim_matches_legacy_temporal,
    load_slim_exposure_history,
    materialize_temporal_exposure_tables_slim,
)
from fabric_pipelines.exposure_observation_dedupe import (
    DedupeReport,
    dedupe_log_line,
)
from fabric_pipelines.vulnerability_pipeline import (
    OBSERVATION_HISTORY_COLUMNS,
    load_exposure_observation_history,
    materialize_container_exposure_tables,
    materialize_temporal_exposure_tables,
)
from intelligence.vulnerability.exposure_provenance import ExposureProvenanceIndex

from .data_quality import QualityReport
from .dataset_mapper import (
    GranularExposureOntologyMapper,
    remediation_decision_ontology_rows,
    remediation_plan_ontology_rows,
    temporal_products_from_legacy,
)
from .publication_checkpoint import PublicationCheckpointError
from .sync_service import (
    _bounded_progress_count,
    _extend_unique_ontology_rows,
    _hash_json,
    _merge_granular_ontology_entities,
    _merge_granular_ontology_relationships,
    _notify_stage_progress,
    _table_source_status_rows,
    _utc_now,
    _with_source_partition_defaults,
)

if TYPE_CHECKING:
    from .sync_service import FabricStageProgress, FabricSyncService

_LOGGER = logging.getLogger(__name__)


def _report_observation_dedupe(
    report: DedupeReport,
    stage_progress_callback: Callable[[FabricStageProgress], None] | None,
) -> None:
    """Emit counts only (log line + stage progress); never fails the stage."""
    try:
        _LOGGER.info(dedupe_log_line(report))
        _notify_stage_progress(
            stage_progress_callback, "temporal_observation_dedupe", "started"
        )
        _notify_stage_progress(
            stage_progress_callback,
            "temporal_observation_dedupe",
            "completed",
            dedupe_incoming=report.incoming,
            dedupe_would_drop=report.dropped,
            dedupe_would_keep=report.kept,
        )
    except Exception:  # noqa: BLE001 - observability must remain best-effort.
        _LOGGER.warning("exposure_dedupe_report_failed")

#: Product groups that own the tables a projection stage produced. Tables that
#: no stage claims belong to the ``inventory`` base and are always published.
PROJECTION_GROUPS: tuple[str, ...] = (
    "inventory",
    "workload",
    "temporal_exposure",
    "container_exposure",
    "topology",
    "lifecycle",
    "change",
    "ontology",
)


@dataclass(frozen=True)
class ProjectionSource:
    """Resolved source generation and run identity for one projection."""

    snapshot: Path | str
    manifest: Mapping[str, Any]
    source_run_id: str
    source_manifest_digest: str
    replay: bool
    run_id: str
    started_at: str
    source_projected_at: str
    started_clock: float
    # A finalized or resumable checkpoint supplies its own prepared datasets,
    # so nothing is projected for it.
    needs_projection: bool = True


@dataclass(frozen=True)
class ProjectedFabricProducts:
    """Immutable-by-contract, already-computed products ready to publish."""

    source: ProjectionSource
    computed: bool = False
    datasets: Mapping[str, list[dict[str, Any]]] = field(default_factory=dict)
    groups: Mapping[str, frozenset[str]] = field(default_factory=dict)
    exposure_gold_observation_rows: list[dict[str, Any]] | None = None
    exposure_gold_provenance: ExposureProvenanceIndex | None = None
    ontology_health: Mapping[str, Any] = field(default_factory=dict)
    ontology_entity_count: int = 0
    ontology_relationship_count: int = 0
    source_watermark: str = ""
    quality_reports: tuple[QualityReport, ...] = ()
    failed_records: int = 0
    publication_state_basis: tuple[Any, ...] = ()

    def owning_group(self, table_name: str) -> str:
        """Return the product group that owns ``table_name``."""
        for group, tables in self.groups.items():
            if table_name in tables:
                return group
        return "inventory"

    def select(self, groups: frozenset[str] | set[str]) -> ProjectedFabricProducts:
        """Return the same computed products restricted to selected groups.

        The inventory base and the ontology group always stay: ontology
        versions finalize every legacy publication marker.
        """
        unknown = set(groups) - set(PROJECTION_GROUPS)
        if unknown:
            raise ValueError(f"Unknown projection groups: {sorted(unknown)}")
        wanted = set(groups) | {"inventory", "ontology"}
        # Gold Exposure is derived from the temporal observations, so it is
        # only published with the temporal group.
        return ProjectedFabricProducts(
            source=self.source,
            computed=self.computed,
            datasets={
                name: rows
                for name, rows in self.datasets.items()
                if self.owning_group(name) in wanted
            },
            groups=self.groups,
            exposure_gold_observation_rows=(
                self.exposure_gold_observation_rows
                if "temporal_exposure" in wanted
                else None
            ),
            exposure_gold_provenance=(
                self.exposure_gold_provenance
                if "temporal_exposure" in wanted
                else None
            ),
            ontology_health=self.ontology_health,
            ontology_entity_count=self.ontology_entity_count,
            ontology_relationship_count=self.ontology_relationship_count,
            source_watermark=self.source_watermark,
            quality_reports=self.quality_reports,
            failed_records=self.failed_records,
            publication_state_basis=self.publication_state_basis,
        )


class FabricProjectionCoordinator:
    """Compute domain products from a source generation without publishing."""

    def __init__(self, service: FabricSyncService) -> None:
        self._service = service

    def resolve_source(self, replay_source_run_id: str = "") -> ProjectionSource:
        """Resolve the exact source and decide whether projection is needed."""
        service = self._service
        started_clock = service.clock()
        run_id = str(uuid.uuid4())
        snapshot = service._resolve_snapshot(replay_source_run_id)
        manifest = service._read_manifest(snapshot)
        source_run_id = str(manifest.get("runId") or replay_source_run_id or "unknown")
        digest = _hash_json(manifest)
        if replay_source_run_id and source_run_id != replay_source_run_id:
            raise ValueError(
                "Exact replay source generation does not match its manifest"
            )
        started_at = _utc_now()
        source_projected_at = str(
            manifest.get("completedAt") or manifest.get("startedAt") or started_at
        )
        needs_projection = True
        checkpoints = service.publication_checkpoints
        # Peeking is advisory and read-only: the exact checkpoint decision is
        # re-made under the publication lock, where invalid state still raises.
        try:
            if replay_source_run_id and (
                checkpoints.finalized_outcome(
                    source_run_id, source_manifest_digest=digest
                )
                is not None
            ):
                needs_projection = False
            else:
                prepared = checkpoints.load(
                    source_run_id, source_manifest_digest=digest
                )
                if prepared is not None:
                    run_id = prepared.run_id
                    started_at = prepared.started_at
                    source_projected_at = prepared.source_projected_at
                    needs_projection = False
        except PublicationCheckpointError:
            needs_projection = True
        return ProjectionSource(
            snapshot=snapshot,
            manifest=manifest,
            source_run_id=source_run_id,
            source_manifest_digest=digest,
            replay=bool(replay_source_run_id),
            run_id=run_id,
            started_at=started_at,
            source_projected_at=source_projected_at,
            started_clock=started_clock,
            needs_projection=needs_projection,
        )

    def project(
        self,
        source: ProjectionSource,
        *,
        requested_scope: dict[str, list[str]] | None = None,
        stage_progress_callback: Callable[[FabricStageProgress], None] | None = None,
        project_exposure: bool = False,
    ) -> ProjectedFabricProducts:
        """Compute every domain product for ``source`` outside any publication lock."""
        if not source.needs_projection:
            return ProjectedFabricProducts(source=source)
        service = self._service
        snapshot = source.snapshot
        run_id = source.run_id
        source_run_id = source.source_run_id
        started_at = source.started_at
        source_projected_at = source.source_projected_at
        groups: dict[str, set[str]] = {}

        def claim(group: str, names: Any) -> None:
            groups.setdefault(group, set()).update(names)

        state_basis = service.publication_state_basis(exposure=project_exposure)
        _notify_stage_progress(stage_progress_callback, "dataset_mapping", "started")
        datasets = service.mapper.load(
            snapshot,
            run_id,
            fs=service._source_fs,
            source_generation_id=source_run_id,
        )
        service._assert_entity_projection_intact(snapshot, datasets)
        _notify_stage_progress(
            stage_progress_callback,
            "dataset_mapping",
            "completed",
            dataset_count=len(datasets),
            failure_count=0,
        )
        datasets["metadata_source_status"] = [
            _with_source_partition_defaults(row)
            for row in datasets.get("metadata_source_status", [])
        ]
        partition_status = service._load_source_partition_status(snapshot, run_id)
        if partition_status:
            partition_families = {row["source_family"] for row in partition_status}
            datasets["metadata_source_status"] = [
                row
                for row in datasets.get("metadata_source_status", [])
                if row.get("source_family") not in partition_families
            ]
            datasets["metadata_source_status"].extend(partition_status)

        _notify_stage_progress(stage_progress_callback, "workload_projection", "started")
        workload_products = service._load_workload_products(snapshot)
        datasets.update(workload_products)
        service._validate_workload_products(datasets)
        claim("workload", workload_products)
        _notify_stage_progress(
            stage_progress_callback,
            "workload_projection",
            "completed",
            entity_count=_bounded_progress_count(
                sum(len(rows) for rows in workload_products.values())
            ),
            relationship_count=0,
            failure_count=0,
        )

        exposure_gold_observation_rows: list[dict[str, Any]] | None = None
        exposure_gold_provenance: ExposureProvenanceIndex | None = None
        history_mode = getattr(service, "exposure_history_mode", "legacy")
        dedupe_mode = getattr(service, "exposure_observation_dedupe", "off")
        if project_exposure:
            observation_uri = service.onelake.table_uri("silver", "exposure_observations")
            _notify_stage_progress(
                stage_progress_callback, "temporal_retained_load", "started"
            )

            def history_batches(columns: tuple[str, ...]) -> Any:
                return (
                    service.delta.iter_row_batches(observation_uri, columns=columns)
                    if service.delta.version(observation_uri) is not None
                    else ()
                )

            # Stream the append-only history once, in bounded batches, keeping
            # only the validated rows visible to this generation plus a digest
            # per persisted id; the full table is never materialised.
            history = (
                None
                if history_mode == "slim"
                else load_exposure_observation_history(
                    history_batches(OBSERVATION_HISTORY_COLUMNS),
                    visible_until=source_projected_at,
                    observation_dedupe=dedupe_mode,
                )
            )
            slim_history = (
                load_slim_exposure_history(
                    history_batches(SLIM_HISTORY_COLUMNS),
                    generation_id=source_run_id,
                    visible_until=source_projected_at,
                    observation_dedupe=dedupe_mode,
                )
                if history_mode in {"slim", "shadow"}
                else None
            )
            _notify_stage_progress(
                stage_progress_callback,
                "temporal_retained_load",
                "completed",
                row_count=(history or slim_history).visible_count,
                failure_count=0,
            )
            _notify_stage_progress(
                stage_progress_callback, "temporal_projection", "started"
            )
            _notify_stage_progress(
                stage_progress_callback, "temporal_legacy_normalization", "started"
            )
            legacy_temporal = temporal_products_from_legacy(
                datasets,
                generation_id=source_run_id,
                ingested_at=source_projected_at,
            )
            _notify_stage_progress(
                stage_progress_callback,
                "temporal_legacy_normalization",
                "completed",
                row_count=len(legacy_temporal.observations),
                failure_count=0,
            )
            def notify_stage(stage: str, status: str, row_count: int) -> None:
                _notify_stage_progress(
                    stage_progress_callback,
                    stage,
                    status,
                    **(
                        {"row_count": row_count, "failure_count": 0}
                        if status == "completed"
                        else {}
                    ),
                )

            if history_mode == "slim":
                temporal = materialize_temporal_exposure_tables_slim(
                    legacy_temporal,
                    history=slim_history,
                    stage_callback=notify_stage,
                    observation_dedupe=dedupe_mode,
                )
                exposure_gold_provenance = temporal.provenance
            else:
                temporal = materialize_temporal_exposure_tables(
                    legacy_temporal,
                    history=history,
                    stage_callback=notify_stage,
                    observation_dedupe=dedupe_mode,
                )
                if history_mode == "shadow":
                    slim_temporal = materialize_temporal_exposure_tables_slim(
                        legacy_temporal,
                        history=slim_history,
                        observation_dedupe=dedupe_mode,
                    )
                    assert_slim_matches_legacy_temporal(
                        temporal.observation_rows,
                        temporal.current_rows,
                        slim_temporal,
                    )
                    exposure_gold_provenance = slim_temporal.provenance
                    del slim_temporal
            del history, slim_history
            if temporal.dedupe is not None:
                _report_observation_dedupe(temporal.dedupe, stage_progress_callback)
            temporal_tables = temporal.write_tables(copy_rows=False)
            datasets.update(temporal_tables)
            claim("temporal_exposure", temporal_tables)
            _notify_stage_progress(
                stage_progress_callback,
                "temporal_projection",
                "completed",
                entity_count=_bounded_progress_count(
                    sum(len(rows) for rows in temporal_tables.values())
                ),
                relationship_count=0,
                failure_count=0,
            )
            _notify_stage_progress(
                stage_progress_callback, "container_projection", "started"
            )
            container_tables = materialize_container_exposure_tables(
                datasets,
                projected_at=source_projected_at,
                source_generation=source_run_id,
            )
            datasets.update(container_tables)
            claim("container_exposure", container_tables)
            _notify_stage_progress(
                stage_progress_callback,
                "container_projection",
                "completed",
                entity_count=_bounded_progress_count(
                    sum(len(rows) for rows in container_tables.values())
                ),
                relationship_count=0,
                failure_count=0,
            )
            granular_entities, granular_relationships = (
                GranularExposureOntologyMapper().build_rows(
                    datasets,
                    ontology_generation_id=source_run_id,
                    allow_empty=True,
                )
            )
            _merge_granular_ontology_entities(
                datasets["ontology_entities"], granular_entities
            )
            _merge_granular_ontology_relationships(
                datasets["ontology_relationships"], granular_relationships
            )
            if history_mode != "slim":
                exposure_gold_observation_rows = list(temporal.all_observation_rows)
            del (
                container_tables,
                granular_entities,
                granular_relationships,
                temporal,
                temporal_tables,
            )
        del workload_products

        _notify_stage_progress(
            stage_progress_callback, "ontology_construction", "started"
        )
        if service.topology_enabled:
            before = set(datasets)
            service._extend_with_topology_tables(
                datasets,
                snapshot=snapshot,
                observed_at=started_at,
                run_id=run_id,
            )
            claim("topology", set(datasets) - before)
        datasets["silver_patch_policies"] = [
            _patch_policy_row(policy, run_id, started_at)
            for policy in service.patch_policies
        ]
        if service.lifecycle_catalog:
            catalog_rows, catalog_entities = service._lifecycle_catalog_rows(
                run_id, source_run_id, started_at
            )
            datasets["metadata_lifecycle_catalog"] = catalog_rows
            datasets["ontology_entities"].extend(catalog_entities)
            claim("lifecycle", ("metadata_lifecycle_catalog",))
        decision_entities: list[dict[str, Any]] = []
        decision_relationships: list[dict[str, Any]] = []
        plan_entities: list[dict[str, Any]] = []
        plan_relationships: list[dict[str, Any]] = []
        if service.remediation_plan_reader is not None:
            plan_entities, plan_relationships = remediation_plan_ontology_rows(
                service.remediation_plan_reader(datasets["ontology_entities"]),
                run_id,
                started_at,
            )
        if service.remediation_decision_reader is not None:
            decision_entities, decision_relationships = (
                remediation_decision_ontology_rows(
                    list(service.remediation_decision_reader()),
                    run_id,
                    started_at,
                )
            )
        _extend_unique_ontology_rows(
            datasets["ontology_entities"], [*plan_entities, *decision_entities]
        )
        _extend_unique_ontology_rows(
            datasets["ontology_relationships"],
            [*decision_relationships, *plan_relationships],
        )
        change_result = change_pipeline.run(
            freshness=started_at, **service._change_pipeline_snapshot()
        )
        datasets["ontology_entities"].extend(change_result.entities)
        datasets["ontology_relationships"].extend(change_result.relationships)
        datasets["assessment_change_findings"] = service._assessment_change_finding_rows(
            change_result.findings, run_id, started_at
        )
        claim("change", ("assessment_change_findings",))
        predictive_result = predictive_pipeline.run(
            freshness=started_at, **service._predictive_pipeline_snapshot()
        )
        datasets["ontology_entities"].extend(predictive_result.entities)
        datasets["ontology_relationships"].extend(predictive_result.relationships)
        incident_result = incident_pipeline.run(
            freshness=started_at, **service._incident_pipeline_snapshot()
        )
        datasets["ontology_entities"].extend(incident_result.entities)
        datasets["ontology_relationships"].extend(incident_result.relationships)
        datasets = service._synchronize_ontology(datasets, source_run_id, started_at)
        claim("ontology", (name for name in datasets if name.startswith("ontology_")))
        ontology_entity_count = _bounded_progress_count(
            len(datasets.get("ontology_entities", ()))
        )
        ontology_relationship_count = _bounded_progress_count(
            len(datasets.get("ontology_relationships", ()))
        )
        _notify_stage_progress(
            stage_progress_callback,
            "ontology_construction",
            "completed",
            entity_count=ontology_entity_count,
            relationship_count=ontology_relationship_count,
            failure_count=0,
        )
        if service.lifecycle_catalog:
            datasets["silver_lifecycle_history"] = service._lifecycle_history_rows(
                datasets, run_id, source_run_id, started_at
            )
            claim("lifecycle", ("silver_lifecycle_history",))
        ontology_health = datasets["ontology_health"][0]
        source_watermark = max(
            (
                str(row.get("timestamp") or "")
                for row in datasets.get("bronze_resource_changes", [])
                if row.get("timestamp")
            ),
            default=str(source.manifest.get("startedAt") or ""),
        )
        _notify_stage_progress(
            stage_progress_callback, "ontology_validation", "started"
        )
        reports = service._validate(datasets)
        failed_records = sum(report.failed_records for report in reports)
        _notify_stage_progress(
            stage_progress_callback,
            "ontology_validation",
            "completed",
            entity_count=ontology_entity_count,
            relationship_count=ontology_relationship_count,
            failure_count=_bounded_progress_count(failed_records),
        )
        datasets["metadata_source_status"] = [
            *datasets.get("metadata_source_status", []),
            *_table_source_status_rows(
                {
                    name: rows
                    for name, rows in datasets.items()
                    if name not in service._DERIVED_EXPOSURE_TABLES
                },
                run_id,
                started_at,
                requested_scope=requested_scope,
            ),
        ]
        return ProjectedFabricProducts(
            source=source,
            computed=True,
            datasets=datasets,
            groups={group: frozenset(names) for group, names in groups.items()},
            exposure_gold_observation_rows=exposure_gold_observation_rows,
            exposure_gold_provenance=exposure_gold_provenance,
            ontology_health=ontology_health,
            ontology_entity_count=ontology_entity_count,
            ontology_relationship_count=ontology_relationship_count,
            source_watermark=source_watermark,
            quality_reports=tuple(reports),
            failed_records=failed_records,
            publication_state_basis=state_basis,
        )


def _patch_policy_row(policy: object, run_id: str, started_at: str) -> dict[str, Any]:
    name = str(getattr(policy, "name", ""))
    environment = str(getattr(policy, "environment", ""))
    max_age = int(getattr(policy, "max_patch_age_days", 0))
    minimum = int(getattr(policy, "minimum_compliance_score", 0))
    return {
        "tenant_id": "not-applicable",
        "subscription_id": "not-applicable",
        "resource_id": "policy://"
        + _hash_json({"name": name, "environment": environment})[:24],
        "timestamp": started_at,
        "change_version": _hash_json(
            {
                "name": name,
                "environment": environment,
                "max_patch_age_days": max_age,
                "minimum_compliance_score": minimum,
            }
        ),
        "ingestion_run_id": run_id,
        "name": name,
        "environment": environment,
        "max_patch_age_days": max_age,
        "minimum_compliance_score": minimum,
    }
