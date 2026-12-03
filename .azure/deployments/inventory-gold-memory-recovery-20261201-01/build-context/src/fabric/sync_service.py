from __future__ import annotations

import gc
import hashlib
import inspect
import json
import logging
import re
import stat
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import copy, deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlsplit

import pyarrow as pa
from azure.core.exceptions import ResourceNotFoundError
from deltalake import DeltaTable

from fabric_pipelines import (
    change_pipeline,
    incident_pipeline,
    predictive_pipeline,
)
from fabric_pipelines.topology_pipeline import derive_edges, to_topology_edge_row
from fabric_pipelines.vulnerability_pipeline import (
    EXPOSURE_GOLD_GENERATIONS_TABLE,
    EXPOSURE_GOLD_TABLES,
    ExposureGoldFabricPublisher,
    ExposureGoldStageResult,
    materialize_container_exposure_tables,
    materialize_temporal_exposure_tables,
)
from ontology.entity_builder import entity_change_version
from ontology.ontology_sync import OntologyGraphSynchronizer
from ontology.ontology_validator import OntologyValidator
from ontology.publication_manifest import PublicationManifestStore
from ontology.relationship_builder import relationship_change_version
from ontology_discovery.publisher import (
    OntologyGenerationCandidate,
    OntologyGenerationPublisher,
    PublicationSafetyError,
)
from storage.delta_writer import (
    DeltaHistoryTruncatedError,
    DeltaWriteMode,
    DeltaWriter,
    DeltaWriteResult,
)
from storage.locking import LeaseLostError
from storage.onelake_documents import OneLakeDocumentStore
from storage.onelake_writer import OneLakeWriter
from storage.partitioning import PartitioningPolicy

from .data_quality import DataQualityValidator, QualityReport
from .dataset_mapper import (
    ONTOLOGY_ENTITY_TYPES,
    ONTOLOGY_RELATIONSHIP_TYPES,
    GranularExposureOntologyMapper,
    InventoryDatasetMapper,
    container_exposure_ontology_rows,
    exposure_gold_products_from_datasets,
    filter_legacy_granular_exposure_graph,
    ontology_entity_table,
    ontology_relationship_table,
    remediation_decision_ontology_rows,
    remediation_plan_ontology_rows,
    temporal_products_from_legacy,
)
from .lakehouse_manager import LakehouseManager
from .maintenance_output import (
    GenerationOutputContext,
    GenerationOutputPolicy,
    LocalDestinationSnapshot,
    canonical_json,
    describe_outputs,
    output_digest,
    target_fingerprint,
)
from .native_registry_mapping import (
    KEY_COLUMNS as NATIVE_MAPPING_KEYS,
)
from .native_registry_mapping import (
    TABLE as NATIVE_MAPPING_TABLE,
)
from .native_registry_mapping import (
    native_registry_mapping_schema,
    project_native_registry_mapping,
)
from .publication_checkpoint import (
    PreparedPublicationCheckpoint,
    PublicationCheckpointError,
    PublicationCheckpointStore,
    PublicationResumePlan,
    TableWriteIntent,
)
from .publication_mutations import (
    PublicationMutationLedger,
    TrackedDeltaWriter,
    recover_pending_mutation,
)
from .schema_registry import schema_for
from .telemetry import FabricMetrics

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class FabricSyncResult:
    run_id: str
    source_run_id: str
    status: str
    replay: bool
    rows_processed: int
    rows_added: int
    rows_changed: int
    rows_removed: int
    failed_records: int
    tables: tuple[str, ...]
    duration_seconds: float


@dataclass(frozen=True)
class FabricTableWriteProgress:
    """Best-effort bounded notification for table publication progress."""

    completed_tables: int
    total_tables: int
    table_name: str
    result: DeltaWriteResult
    remaining_tables: int = 0
    resumed_tables: int = 0
    skipped_tables: int = 0
    checkpoint_id: str = ""
    checkpoint_state: str = ""
    current_phase: str = "table_publication"


class FabricStageProgress(TypedDict, total=False):
    """Best-effort low-cardinality Fabric lifecycle stage notification.

    ``stage`` and ``status`` are always present. Completion events include
    only the aggregate fields assigned to that stage; every count is a
    non-boolean integer in the inclusive range 0..2,147,483,647. Checkpoint
    events additionally expose only an opaque SHA-256 identity and bounded
    lifecycle labels, never source identifiers or payloads.
    """

    stage: str
    status: str
    dataset_count: int
    entity_count: int
    relationship_count: int
    failure_count: int
    row_count: int
    checkpoint_rows_written: int
    checkpoint_bytes_written: int
    completed: int
    total: int
    remaining_tables: int
    resumed_tables: int
    skipped_tables: int
    checkpoint_id: str
    checkpoint_state: str
    publication_id: str
    current_phase: str


_FABRIC_STAGE_FIELDS: dict[str, frozenset[str]] = {
    "dataset_mapping": frozenset({"dataset_count", "failure_count"}),
    "workload_projection": frozenset(
        {"entity_count", "relationship_count", "failure_count"}
    ),
    "temporal_projection": frozenset(
        {"entity_count", "relationship_count", "failure_count"}
    ),
    "temporal_retained_load": frozenset({"row_count", "failure_count"}),
    "temporal_legacy_normalization": frozenset({"row_count", "failure_count"}),
    "temporal_observation_combination": frozenset({"row_count", "failure_count"}),
    "temporal_current_projection": frozenset({"row_count", "failure_count"}),
    "temporal_immutable_checks": frozenset({"row_count", "failure_count"}),
    "container_projection": frozenset(
        {"entity_count", "relationship_count", "failure_count"}
    ),
    "ontology_construction": frozenset(
        {"entity_count", "relationship_count", "failure_count"}
    ),
    "ontology_validation": frozenset(
        {"entity_count", "relationship_count", "failure_count"}
    ),
    "table_publication": frozenset(),
    "fabric_asset_registration": frozenset(),
    "ontology_publication": frozenset(),
    "gold_staging": frozenset(),
    "shortcut_finalization": frozenset(),
    "pointer_activation": frozenset(),
    "checkpoint_persistence": frozenset(
        {
            "dataset_count",
            "failure_count",
            "checkpoint_rows_written",
            "checkpoint_bytes_written",
            "checkpoint_id",
            "checkpoint_state",
            "publication_id",
            "current_phase",
        }
    ),
    "checkpoint_restore": frozenset(
        {
            "dataset_count",
            "failure_count",
            "checkpoint_id",
            "checkpoint_state",
            "publication_id",
            "current_phase",
        }
    ),
    "publication_resume": frozenset(
        {
            "completed",
            "total",
            "remaining_tables",
            "resumed_tables",
            "skipped_tables",
            "checkpoint_id",
            "checkpoint_state",
            "publication_id",
            "current_phase",
        }
    ),
    "checkpoint_finalization": frozenset(
        {
            "checkpoint_id",
            "checkpoint_state",
            "publication_id",
            "current_phase",
        }
    ),
    "checkpoint_activation_pending": frozenset(
        {
            "checkpoint_id",
            "checkpoint_state",
            "publication_id",
            "current_phase",
        }
    ),
}
_MAX_PROGRESS_COUNT = 2_147_483_647
# Manifest dataset-name prefix for the typed entity files every inventory
# generation carries. A generation published without them (e.g. the combined
# inventory activation path, which emits only `inventory/*`) projects to zero
# rows for every entity-derived table.
_ENTITY_DATASET_PREFIX = "entities/"
# `bronze_resources` is a 1:1 typed passthrough of the Resource,
# VirtualMachine and ArcServer entity files, so it is empty if and only if the
# entity projection collapsed. It is the cheapest reliable witness for that.
_ENTITY_PROJECTION_WITNESS = "bronze_resources"
_EXPOSURE_GOLD_INPUT_TABLES = (
    "gold_exposure_current",
    "silver_exposure_observations",
    "metadata_patch_snapshot",
    "silver_patch_snapshot_findings",
    "gold_container_exposure_current",
    "silver_container_vulnerability_observations",
    "metadata_source_status",
    "silver_exposure_enrichment",
    "silver_defender_secure_scores",
)


def _bounded_progress_count(value: int) -> int:
    return min(max(int(value), 0), _MAX_PROGRESS_COUNT)


def _release_transient_publication_memory() -> None:
    gc.collect()
    pa.default_memory_pool().release_unused()


def _notify_stage_progress(
    callback: Callable[[FabricStageProgress], None] | None,
    stage: str,
    status: str,
    **payload: int | str,
) -> None:
    if callback is None:
        return
    expected = (
        _FABRIC_STAGE_FIELDS.get(stage)
        if status == "completed"
        else frozenset()
        if status == "started"
        else None
    )
    if expected is None or frozenset(payload) != expected:
        return
    event: FabricStageProgress = {"stage": stage, "status": status}
    for field, value in payload.items():
        event[field] = (
            _bounded_progress_count(value)
            if isinstance(value, int) and not isinstance(value, bool)
            else str(value)
        )
    try:
        callback(event)
    except Exception:  # noqa: BLE001 - observability must remain best-effort.
        _LOGGER.warning(
            "fabric_stage_progress_callback_failed",
            extra={"error_code": "FABRIC_STAGE_PROGRESS_CALLBACK_FAILED"},
        )


def _notify_table_progress(
    callback: Callable[[FabricTableWriteProgress], None] | None,
    event: FabricTableWriteProgress,
) -> None:
    if callback is None:
        return
    try:
        callback(event)
    except Exception:  # noqa: BLE001 - observability must remain best-effort.
        _LOGGER.warning(
            "fabric_table_progress_callback_failed",
            extra={"error_code": "FABRIC_TABLE_PROGRESS_CALLBACK_FAILED"},
        )


def _partition_patch_publication_items(
    publish_items: list[tuple[str, list[dict[str, Any]]]],
    *,
    patch_tables: tuple[str, ...],
    barrier_table: str,
) -> tuple[
    list[tuple[str, list[dict[str, Any]]]],
    tuple[str, list[dict[str, Any]]] | None,
    list[tuple[str, list[dict[str, Any]]]],
]:
    by_name = dict(publish_items)
    patch_items = [
        (table_name, by_name[table_name])
        for table_name in patch_tables
        if table_name in by_name
    ]
    barrier_item = (
        (barrier_table, by_name[barrier_table]) if barrier_table in by_name else None
    )
    early_names = {table_name for table_name, _rows in patch_items}
    if barrier_item is not None:
        early_names.add(barrier_table)
    remaining = [item for item in publish_items if item[0] not in early_names]
    return patch_items, barrier_item, remaining


def _commit_patch_publication(
    written_versions: dict[str, tuple[str, int | None]],
    *,
    patch_tables: tuple[str, ...],
    barrier_table: str,
) -> None:
    for table_name in (*patch_tables, barrier_table):
        written_versions.pop(table_name, None)


def _should_publish_table(
    table_name: str,
    rows: list[dict[str, Any]],
    *,
    patch_barrier_present: bool,
    patch_tables: tuple[str, ...],
    barrier_table: str,
) -> bool:
    return (
        bool(rows)
        or table_name
        in {
            "ontology_entities",
            "ontology_relationships",
            "silver_workload_observations",
            "silver_workload_deployments",
            "metadata_workload_source_checkpoints",
        }
        or (patch_barrier_present and table_name in {*patch_tables, barrier_table})
    )


def _prepare_publish_items(
    datasets: Mapping[str, list[dict[str, Any]]],
    *,
    onelake: OneLakeWriter,
    delta: DeltaWriter,
    patch_barrier_present: bool,
    patch_tables: tuple[str, ...],
    barrier_table: str,
) -> tuple[
    list[tuple[str, list[dict[str, Any]]]],
    dict[str, int | None],
]:
    known_versions: dict[str, int | None] = {}
    publish_items: list[tuple[str, list[dict[str, Any]]]] = []
    patch_group = {*patch_tables, barrier_table}
    for table_name, rows in datasets.items():
        # Patch findings and their metadata barrier are one atomic publication
        # group. A full sync without a newly generated barrier must not clear
        # or republish any existing member merely because the Delta table
        # already exists.
        if not patch_barrier_present and table_name in patch_group:
            continue
        selected = _should_publish_table(
            table_name,
            rows,
            patch_barrier_present=patch_barrier_present,
            patch_tables=patch_tables,
            barrier_table=barrier_table,
        )
        table_uri = onelake.table_uri(
            table_name.split("_", 1)[0],
            table_name.split("_", 1)[1],
        )
        if selected:
            if not rows:
                known_versions[table_name] = delta.version(table_uri)
            publish_items.append((table_name, rows))
            continue
        version = delta.version(table_uri)
        if version is not None:
            known_versions[table_name] = version
            publish_items.append((table_name, rows))
    return publish_items, known_versions


class DedicatedOntologyPublisherAdapter:
    """Keep generation and Fabric writes behind one publisher-only boundary.

    The request factory supplies fencing and pointer preconditions but is
    forbidden from supplying either the candidate or publisher identity.
    Those values are bound by this adapter, so API/coordinator input cannot
    substitute a broader credential.
    """

    def __init__(
        self,
        *,
        generation_publisher: OntologyGenerationPublisher,
        fabric_sync_service: FabricSyncService,
        publisher_identity: str,
        request_factory: Callable[
            [Mapping[str, Any], OntologyGenerationCandidate],
            Mapping[str, Any],
        ],
        status_reader: Callable[[str], Mapping[str, Any]],
    ) -> None:
        identity = str(publisher_identity or "").strip()
        if not identity:
            raise ValueError("publisher_identity must not be empty")
        self._generation_publisher = generation_publisher
        self._fabric_sync_service = fabric_sync_service
        self._publisher_identity = identity
        self._request_factory = request_factory
        self._status_reader = status_reader

    async def publish(
        self,
        *,
        run: Mapping[str, Any],
        candidate: OntologyGenerationCandidate,
    ) -> Mapping[str, Any]:
        if not isinstance(candidate, OntologyGenerationCandidate):
            raise TypeError("candidate must be an OntologyGenerationCandidate")
        request = dict(self._request_factory(run, candidate))
        forbidden = {"candidate", "publisher_identity"} & request.keys()
        if forbidden:
            raise PermissionError(
                "publisher request cannot override candidate or publisher identity"
            )
        try:
            materialization: dict[str, Any] = {}

            def materialize(
                published: OntologyGenerationCandidate,
            ) -> Mapping[str, Any]:
                publication = self._fabric_sync_service.sync(
                    replay_source_run_id=published.source_generation
                )
                materialization.update(
                    run_id=publication.run_id,
                    status=publication.status,
                    tables=list(publication.tables),
                )
                return {
                    "status": publication.status,
                    "run_id": publication.run_id,
                    "tables": list(publication.tables),
                }

            promoted = self._generation_publisher.publish(
                candidate,
                publisher_identity=self._publisher_identity,
                materialize_generation=materialize,
                **request,
            )
        except PublicationSafetyError as exc:
            # If the publisher committed and the coordinator died before its
            # own success checkpoint, immutable restaging is an expected
            # retry.  Only that precise condition may be treated as complete.
            if "immutable" not in str(exc).casefold():
                raise
            durable = await self.publication_status(str(run.get("run_id") or ""))
            if (
                durable.get("run_id") != run.get("run_id")
                or durable.get("active_generation") != candidate.generation_id
            ):
                raise
            promoted = type(
                "_RecoveredPointer",
                (),
                {
                    "pointer": type(
                        "_RecoveredGeneration",
                        (),
                        {"active_generation": candidate.generation_id},
                    )(),
                    "etag": durable.get("pointer_etag"),
                },
            )()

        # Compatibility with protocol doubles that predate the ordered
        # materialization callback. Real OntologyGenerationPublisher instances
        # always invoke the callback before pointer CAS.
        if not materialization:
            materialize(candidate)
        return {
            "generation_id": candidate.generation_id,
            "active_generation": promoted.pointer.active_generation,
            "pointer_etag": promoted.etag,
            "fabric_run_id": materialization["run_id"],
            "fabric_status": materialization["status"],
            "fabric_tables": materialization["tables"],
        }

    async def publication_status(self, run_id: str) -> Mapping[str, Any]:
        status = self._status_reader(run_id)
        if inspect.isawaitable(status):
            status = await status
        if not isinstance(status, Mapping):
            raise TypeError("publisher status reader must return a mapping")
        return dict(status)


class FabricSyncService:
    ontology_product_reader: Any = None

    _PATCH_PUBLICATION_TABLES: tuple[str, ...] = (
        "bronze_patchassessment",
        "bronze_patchassessmentdetail",
        "bronze_patchinstallation",
        "silver_compliance",
        "silver_patch_history",
        "silver_patch_installations",
        "silver_patch_findings",
        "silver_patch_snapshot_findings",
    )
    _PATCH_PUBLICATION_BARRIER = "metadata_patch_snapshot"
    _MERGE_WRITE_TABLES: frozenset[str] = frozenset(
        {
            "bronze_resource_changes",
            "silver_patch_history",
            "silver_lifecycle_history",
            "silver_defender_secure_scores",
            "silver_change_history",
            "silver_incident_history",
            "silver_predictive_history",
            "silver_cost_actuals",
        }
    )
    # Full-state (current-snapshot) tables keyed by resource_id: rows must
    # disappear once the underlying resource is gone, which plain MERGE can't
    # express, but a full OVERWRITE rewrites the whole table even when only a
    # handful of rows changed. SNAPSHOT_MERGE upserts changed keys and
    # deletes keys absent from this run, giving OVERWRITE's replace semantics
    # at MERGE's cost for the largest, least-churny tables.
    _SNAPSHOT_MERGE_WRITE_TABLES: frozenset[str] = frozenset(
        {
            "bronze_resources",
            "silver_vm_inventory",
            "silver_server_inventory",
        }
    )
    _WORKLOAD_APPEND_WRITE_TABLES: frozenset[str] = frozenset(
        {
            "silver_exposure_observations",
            "silver_container_vulnerability_observations",
            "silver_workload_observations",
            "silver_patch_snapshot_findings",
        }
    )
    _APPEND_REPLAY_COLUMNS: Mapping[str, frozenset[str]] = {
        "silver_container_vulnerability_observations": frozenset(
            {
                "timestamp",
                "change_version",
                "observed_at",
                "ingested_at",
            }
        ),
        "silver_workload_observations": frozenset({
            "timestamp", "change_version", "attempted_generation", "effective_generation",
        }),
    }
    _APPEND_REPLAY_JSON_FIELDS: Mapping[
        str,
        Mapping[str, frozenset[str]],
    ] = {
        "silver_container_vulnerability_observations": {
            "provenance_json": frozenset({"ingested_at"}),
        },
    }
    _WORKLOAD_MERGE_WRITE_TABLES: frozenset[str] = frozenset(
        {
            "silver_container_image_digests",
            "silver_container_logical_images",
            "silver_container_registries",
            "silver_workload_deployments",
            "metadata_workload_source_checkpoints",
        }
    )
    _EXPOSURE_SNAPSHOT_WRITE_TABLES: frozenset[str] = frozenset(
        {
            "gold_exposure_current",
            "gold_container_exposure_current",
            "gold_container_exposure_coverage",
        }
    )
    _DERIVED_EXPOSURE_TABLES: frozenset[str] = frozenset(
        {
            "silver_exposure_observations",
            *_EXPOSURE_SNAPSHOT_WRITE_TABLES,
        }
    )

    def __init__(
        self,
        *,
        source_root: Path | str,
        onelake: OneLakeWriter,
        delta_writer: DeltaWriter,
        validator: DataQualityValidator,
        mapper: InventoryDatasetMapper | None = None,
        partitioning: PartitioningPolicy | None = None,
        metrics: FabricMetrics | None = None,
        lakehouse_manager: LakehouseManager | None = None,
        lakehouse_id: str = "",
        shortcuts: tuple[object, ...] = (),
        registration_attempts: int = 20,
        write_workers: int = 4,
        topology_enabled: bool = False,
        ontology_publisher=None,
        ontology_id: str = "",
        ontology_name: str = "Operational_Context_Graph",
        patch_policies: tuple[object, ...] = (),
        lifecycle_catalog: tuple[dict[str, Any], ...] = (),
        remediation_decision_reader=None,
        remediation_plan_reader=None,
        rollback_sleep=time.sleep,
        clock=time.monotonic,
        sql_reader=None,
        publication_checkpoint_store: PublicationCheckpointStore | None = None,
        semantic_evolution_callback: Callable[..., None] | None = None,
        native_registry_mapping: bool = False,
    ) -> None:
        # ``source_root`` is normally a local disk path (CLI/manual sync), but
        # the API-triggered refresh path (``inventory_orchestration.
        # run_inventory_refresh_all_connections``) passes the connection
        # registry's combined-snapshot root, which is an ``abfss://`` OneLake
        # URI whenever ``AIOPS_HOME`` points at OneLake (the production
        # default -- see ``arg.config.deploy.yaml``). ``pathlib.Path``
        # mangles that URI's ``//`` (producing paths like
        # ``/app/abfss:/workspace@onelake...``), so remote roots must use
        # ``storage.fs.resolve_root`` instead, exactly like ``DatasetStore``
        # and ``RunLock`` already do.
        from storage.fs import is_onelake_uri, resolve_fs, resolve_root

        self._source_root_is_remote = is_onelake_uri(source_root)
        if self._source_root_is_remote:
            self.source_root = resolve_root(str(source_root))
            self._source_fs, self._resolved_source_root = resolve_fs(
                str(self.source_root)
            )
        else:
            self.source_root = Path(source_root).resolve()
            self._source_fs = None
            self._resolved_source_root = str(self.source_root)
        self.onelake = onelake
        self.delta = delta_writer
        self.validator = validator
        self.mapper = mapper or InventoryDatasetMapper()
        self.partitioning = partitioning or PartitioningPolicy()
        self.metrics = metrics or FabricMetrics()
        self.lakehouse_manager = lakehouse_manager
        self.lakehouse_id = lakehouse_id
        self.shortcuts = shortcuts
        self.registration_attempts = registration_attempts
        if write_workers < 1:
            raise ValueError("write_workers must be positive")
        self.write_workers = write_workers
        self.topology_enabled = topology_enabled
        self.ontology_publisher = ontology_publisher
        self.native_registry_mapping = native_registry_mapping
        self.ontology_id = ontology_id
        self.ontology_name = ontology_name
        self.patch_policies = patch_policies
        self.lifecycle_catalog = tuple(dict(row) for row in lifecycle_catalog)
        self.remediation_decision_reader = remediation_decision_reader
        self.remediation_plan_reader = remediation_plan_reader
        self.rollback_sleep = rollback_sleep
        self.clock = clock
        # Optional read accelerator. When present, aggregate reads (freshness
        # watermarks) are pushed down to the Lakehouse SQL endpoint instead of
        # materializing whole Delta tables. Writes always go through Delta.
        self.sql_reader = sql_reader
        self.semantic_evolution_callback = semantic_evolution_callback
        self.publication_checkpoints = (
            publication_checkpoint_store
            or PublicationCheckpointStore(
                _publication_document_store(onelake)
            )
        )

    def sync(
        self,
        *,
        replay_source_run_id: str = "",
        raise_on_quality_failure: bool = True,
        requested_scope: dict[str, list[str]] | None = None,
        progress_callback: Callable[[FabricTableWriteProgress], None] | None = None,
        stage_progress_callback: Callable[[FabricStageProgress], None] | None = None,
        exposure_pointer_store: OneLakeDocumentStore | None = None,
        assert_source_lock_held: Callable[[], None] | None = None,
    ) -> FabricSyncResult:
        """Publish one snapshot and optionally report best-effort progress.

        Table callbacks retain the existing post-success
        :class:`FabricTableWriteProgress` contract. Stage callbacks receive
        exact, low-cardinality lifecycle mappings with bounded aggregate
        counts; callback failures never affect publication or expose dynamic
        exception data. An optional source lease is checked alongside the
        Fabric sync lease before guarded writes.
        """
        with self.onelake.sync_lock() as sync_lock:
            def assert_publication_locks_held() -> None:
                if assert_source_lock_held is not None:
                    assert_source_lock_held()
                sync_lock.assert_held()

            publisher = self._tracked_publication_service(
                assert_publication_locks_held,
                replay_source_run_id=replay_source_run_id,
                checkpointed=True,
            )
            return publisher._sync_locked(
                replay_source_run_id=replay_source_run_id,
                raise_on_quality_failure=raise_on_quality_failure,
                requested_scope=requested_scope,
                progress_callback=progress_callback,
                stage_progress_callback=stage_progress_callback,
                exposure_pointer_store=exposure_pointer_store,
                assert_lock_held=assert_publication_locks_held,
            )

    def sync_patch_tables(
        self,
        *,
        replay_source_run_id: str = "",
        progress_callback: Callable[[FabricTableWriteProgress], None] | None = None,
    ) -> FabricSyncResult:
        """Publish only ARG-backed patch Bronze/Silver tables and their barrier."""

        with self.onelake.sync_lock() as sync_lock:
            publisher = self._tracked_publication_service(
                sync_lock.assert_held,
                replay_source_run_id=replay_source_run_id,
                checkpointed=False,
            )
            sync_lock.assert_held()
            started_clock = publisher.clock()
            run_id = str(uuid.uuid4())
            snapshot = publisher._resolve_snapshot(replay_source_run_id)
            manifest = publisher._read_manifest(snapshot)
            source_run_id = str(
                manifest.get("runId") or replay_source_run_id or "unknown"
            )
            if source_run_id == "unknown":
                raise ValueError(
                    "Patch-only publication requires a source generation"
                )
            if publisher._patch_publication_is_current(source_run_id):
                publisher._fence_preserved_patch_tables(
                    assert_lock_held=sync_lock.assert_held,
                )
                return _result(
                    run_id,
                    source_run_id,
                    "skipped",
                    bool(replay_source_run_id),
                    {},
                    0,
                    publisher.clock() - started_clock,
                )
            datasets = publisher.mapper.load(
                snapshot,
                run_id,
                fs=publisher._source_fs,
                source_generation_id=source_run_id,
            )
            patch_items = [
                (table_name, datasets.get(table_name, []))
                for table_name in publisher._PATCH_PUBLICATION_TABLES
            ]
            barrier_rows = datasets.get(publisher._PATCH_PUBLICATION_BARRIER, [])
            if not barrier_rows:
                raise ValueError(
                    "Patch-only publication requires a complete patch snapshot manifest"
                )
            if any(
                str(row.get("combined_source_generation") or "")
                != source_run_id
                or str(row.get("status") or "").casefold() != "succeeded"
                or str(row.get("completeness") or "").casefold()
                not in {"complete", "healthy-empty"}
                for row in barrier_rows
            ):
                raise ValueError(
                    "Patch-only publication requires a complete AUM source barrier"
                )

            table_results: dict[str, DeltaWriteResult] = {}
            written_versions: dict[str, tuple[str, int | None]] = {}
            total_tables = len(patch_items) + 1
            try:
                for table_name, rows in [
                    *patch_items,
                    (publisher._PATCH_PUBLICATION_BARRIER, barrier_rows),
                ]:
                    sync_lock.assert_held()
                    layer, logical_name = table_name.split("_", 1)
                    table_uri = publisher.onelake.table_uri(layer, logical_name)
                    before_version = publisher.delta.version(table_uri)
                    result = publisher.delta.write(
                        table_uri,
                        rows,
                        mode=publisher._write_mode_for_table(table_name),
                        key_columns=("resource_id",),
                        partition_by=(
                            (
                                *publisher.partitioning.columns_for(table_name),
                                "ingestion_run_id",
                            )
                            if table_name == "silver_patch_snapshot_findings"
                            else publisher.partitioning.columns_for(table_name)
                        ),
                        schema=schema_for(table_name),
                        append_scan_partition_columns=(
                            ("ingestion_run_id",)
                            if table_name == "silver_patch_snapshot_findings"
                            else ()
                        ),
                        before_commit=sync_lock.assert_held,
                        fenced_snapshot=True,
                    )
                    table_results[table_name] = result
                    if result.version != before_version:
                        written_versions[table_name] = (
                            str(table_uri),
                            before_version,
                        )
                    _notify_table_progress(
                        progress_callback,
                        FabricTableWriteProgress(
                            completed_tables=len(table_results),
                            total_tables=total_tables,
                            table_name=table_name,
                            result=result,
                            remaining_tables=max(
                                total_tables - len(table_results),
                                0,
                            ),
                        ),
                    )
                sync_lock.assert_held()
                publisher._register_fabric_assets(set(table_results))
                _commit_patch_publication(
                    written_versions,
                    patch_tables=publisher._PATCH_PUBLICATION_TABLES,
                    barrier_table=publisher._PATCH_PUBLICATION_BARRIER,
                )
            except Exception as exc:
                try:
                    rollback_errors = publisher._rollback(
                        written_versions, assert_lock_held=sync_lock.assert_held,
                    )
                    sync_lock.assert_held()
                except LeaseLostError as lost:
                    if lost is exc:
                        raise
                    raise lost from exc
                if rollback_errors:
                    raise RuntimeError(
                        "Patch-only sync failed and rollback was incomplete: "
                        + " | ".join(rollback_errors)
                    ) from exc
                raise
            duration = publisher.clock() - started_clock
            return _result(
                run_id,
                source_run_id,
                "completed",
                bool(replay_source_run_id),
                table_results,
                0,
                duration,
            )

    def _tracked_publication_service(
        self,
        assert_lock_held: Callable[[], None],
        *,
        replay_source_run_id: str,
        checkpointed: bool,
    ) -> FabricSyncService:
        """Recover interrupted mutations and isolate this lease's Delta writer."""

        assert_lock_held()
        ledger = PublicationMutationLedger(
            _publication_document_store(self.onelake)
        )
        for mutation in ledger.start(before_commit=assert_lock_held):
            recover_pending_mutation(
                self, ledger, mutation, before_commit=assert_lock_held,
            )
        source_run_id = ""
        source_manifest_digest = ""
        if checkpointed:
            snapshot = self._resolve_snapshot(replay_source_run_id)
            manifest = self._read_manifest(snapshot)
            source_run_id = str(
                manifest.get("runId") or replay_source_run_id or "unknown"
            )
            source_manifest_digest = _hash_json(manifest)

        def table_name_for(uri: str) -> str:
            table_name = uri.rsplit("/", 1)[-1]
            layer, separator, logical_name = table_name.partition("_")
            if (
                not separator
                or not logical_name
                or str(self.onelake.table_uri(layer, logical_name)) != uri
            ):
                raise ValueError("Publication table URI is outside the configured lakehouse")
            return table_name

        publisher = copy(self)
        publisher.delta = TrackedDeltaWriter(
            self.delta,
            ledger,
            table_name_for,
            checkpoint_source_run_id=source_run_id,
            checkpoint_manifest_digest=source_manifest_digest,
        )
        return publisher

    def _sync_locked(
        self,
        *,
        replay_source_run_id: str = "",
        raise_on_quality_failure: bool = True,
        requested_scope: dict[str, list[str]] | None = None,
        progress_callback: Callable[[FabricTableWriteProgress], None] | None = None,
        stage_progress_callback: Callable[[FabricStageProgress], None] | None = None,
        exposure_pointer_store: OneLakeDocumentStore | None = None,
        assert_lock_held: Callable[[], None],
    ) -> FabricSyncResult:
        assert_lock_held()
        started_clock = self.clock()
        run_id = str(uuid.uuid4())
        snapshot = self._resolve_snapshot(replay_source_run_id)
        manifest = self._read_manifest(snapshot)
        source_run_id = str(manifest.get("runId") or replay_source_run_id or "unknown")
        source_manifest_digest = _hash_json(manifest)
        if replay_source_run_id and source_run_id != replay_source_run_id:
            raise ValueError(
                "Exact replay source generation does not match its manifest"
            )
        replay = bool(replay_source_run_id)
        started_at = _utc_now()
        source_projected_at = str(
            manifest.get("completedAt") or manifest.get("startedAt") or started_at
        )
        if replay:
            finalized_outcome = self.publication_checkpoints.finalized_outcome(
                source_run_id,
                source_manifest_digest=source_manifest_digest,
            )
            if finalized_outcome is not None:
                assert_lock_held()
                return FabricSyncResult(
                    **{
                        **finalized_outcome,
                        "replay": True,
                        "tables": tuple(finalized_outcome["tables"]),
                    }
                )
        else:
            # A normal sync always creates a new publication after a terminal
            # checkpoint. Only unfinished, exactly matching state is resumed.
            # Finalized state may be stale because a later partial write can
            # change the source manifest after its result became durable.
            assert_lock_held()
            self.publication_checkpoints.supersede_finalized(
                source_run_id, assert_lock_held=assert_lock_held,
            )
        prepared_checkpoint = self.publication_checkpoints.load(
            source_run_id,
            source_manifest_digest=source_manifest_digest,
        )
        checkpoint_restored = prepared_checkpoint is not None
        if prepared_checkpoint is not None:
            run_id = prepared_checkpoint.run_id
            started_at = prepared_checkpoint.started_at
            source_projected_at = prepared_checkpoint.source_projected_at
        assert_lock_held()
        self.onelake.ensure_standard_structure()
        assert_lock_held()
        self._write_state(
            _state_row(
                run_id,
                source_run_id,
                status="started",
                timestamp=started_at,
                replay=replay,
            ),
            assert_lock_held=assert_lock_held,
        )
        assert_lock_held()

        table_results: dict[str, DeltaWriteResult] = {}
        written_versions: dict[str, tuple[str, int | None]] = {}
        completed_tables = 0
        resumed_table_count = 0
        skipped_tables = 0
        failed_records = 0
        ontology_started = self.clock()
        ontology_health: dict[str, Any] = {}
        exposure_gold_observation_rows: list[dict[str, Any]] | None = None
        exposure_gold_publisher: ExposureGoldFabricPublisher | None = None
        exposure_gold_stage = None
        data_committed = False
        publication_plan: PublicationResumePlan | None = None
        try:
            _notify_stage_progress(
                stage_progress_callback,
                "dataset_mapping",
                "started",
            )
            datasets = (
                prepared_checkpoint.datasets
                if prepared_checkpoint is not None
                else self.mapper.load(
                    snapshot,
                    run_id,
                    fs=self._source_fs,
                    source_generation_id=source_run_id,
                )
            )
            self._assert_entity_projection_intact(snapshot, datasets)
            _notify_stage_progress(
                stage_progress_callback,
                "dataset_mapping",
                "completed",
                dataset_count=len(datasets),
                failure_count=0,
            )
            if checkpoint_restored:
                _notify_stage_progress(
                    stage_progress_callback,
                    "checkpoint_restore",
                    "started",
                )
                exposure_gold_observation_rows = (
                    prepared_checkpoint.exposure_gold_observation_rows
                    if prepared_checkpoint is not None
                    else None
                )
                ontology_health = (
                    prepared_checkpoint.ontology_health
                    if prepared_checkpoint is not None
                    else {}
                )
                failed_records = (
                    prepared_checkpoint.failed_records
                    if prepared_checkpoint is not None
                    else 0
                )
                source_watermark = (
                    prepared_checkpoint.source_watermark
                    if prepared_checkpoint is not None
                    else ""
                )
                ontology_entity_count = (
                    prepared_checkpoint.ontology_entity_count
                    if prepared_checkpoint is not None
                    else 0
                )
                ontology_relationship_count = (
                    prepared_checkpoint.ontology_relationship_count
                    if prepared_checkpoint is not None
                    else 0
                )
                _notify_stage_progress(
                    stage_progress_callback,
                    "checkpoint_restore",
                    "completed",
                    dataset_count=len(datasets),
                    failure_count=0,
                    checkpoint_id=prepared_checkpoint.checkpoint_id,
                    checkpoint_state="restored",
                    publication_id=prepared_checkpoint.checkpoint_id,
                    current_phase="checkpoint_restore",
                )
            else:
                datasets["metadata_source_status"] = [
                    _with_source_partition_defaults(row)
                    for row in datasets.get("metadata_source_status", [])
                ]
                partition_status = self._load_source_partition_status(snapshot, run_id)
                if partition_status:
                    partition_families = {
                        row["source_family"] for row in partition_status
                    }
                    datasets["metadata_source_status"] = [
                        row
                        for row in datasets.get("metadata_source_status", [])
                        if row.get("source_family") not in partition_families
                    ]
                    datasets["metadata_source_status"].extend(partition_status)
            _notify_stage_progress(
                stage_progress_callback,
                "workload_projection",
                "started",
            )
            workload_products = (
                {} if checkpoint_restored else self._load_workload_products(snapshot)
            )
            if not checkpoint_restored:
                datasets.update(workload_products)
                self._validate_workload_products(datasets)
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
            if exposure_pointer_store is not None and not checkpoint_restored:
                observation_uri = self.onelake.table_uri(
                    "silver",
                    "exposure_observations",
                )
                persisted_observations = (
                    self.delta.read(observation_uri)
                    if self.delta.version(observation_uri) is not None
                    else []
                )
                existing_observations = _observation_rows_at_or_before(
                    persisted_observations,
                    projected_at=source_projected_at,
                )
                _notify_stage_progress(
                    stage_progress_callback,
                    "temporal_retained_load",
                    "started",
                )
                _notify_stage_progress(
                    stage_progress_callback,
                    "temporal_retained_load",
                    "completed",
                    row_count=len(existing_observations),
                    failure_count=0,
                )
                _notify_stage_progress(
                    stage_progress_callback,
                    "temporal_projection",
                    "started",
                )
                _notify_stage_progress(
                    stage_progress_callback,
                    "temporal_legacy_normalization",
                    "started",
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
                temporal = materialize_temporal_exposure_tables(
                    legacy_temporal,
                    existing_rows=existing_observations,
                    known_observation_rows=persisted_observations,
                    stage_callback=lambda stage, status, row_count: (
                        _notify_stage_progress(
                            stage_progress_callback,
                            stage,
                            status,
                            **(
                                {
                                    "row_count": row_count,
                                    "failure_count": 0,
                                }
                                if status == "completed"
                                else {}
                            ),
                        )
                    ),
                )
                del persisted_observations, existing_observations
                temporal_tables = temporal.write_tables(copy_rows=False)
                datasets.update(temporal_tables)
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
                    stage_progress_callback,
                    "container_projection",
                    "started",
                )
                container_tables = materialize_container_exposure_tables(
                    datasets,
                    projected_at=source_projected_at,
                    source_generation=source_run_id,
                )
                datasets.update(container_tables)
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
                    datasets["ontology_entities"],
                    granular_entities,
                )
                _merge_granular_ontology_relationships(
                    datasets["ontology_relationships"],
                    granular_relationships,
                )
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
                stage_progress_callback,
                "ontology_construction",
                "started",
            )
            if self.topology_enabled and not checkpoint_restored:
                self._extend_with_topology_tables(
                    datasets,
                    snapshot=snapshot,
                    observed_at=started_at,
                    run_id=run_id,
                )
            datasets["silver_patch_policies"] = (
                datasets.get("silver_patch_policies", [])
                if checkpoint_restored
                else [
                    {
                        "tenant_id": "not-applicable",
                        "subscription_id": "not-applicable",
                        "resource_id": "policy://"
                        + _hash_json(
                            {
                                "name": str(getattr(policy, "name", "")),
                                "environment": str(getattr(policy, "environment", "")),
                            }
                        )[:24],
                        "timestamp": started_at,
                        "change_version": _hash_json(
                            {
                                "name": str(getattr(policy, "name", "")),
                                "environment": str(getattr(policy, "environment", "")),
                                "max_patch_age_days": int(
                                    getattr(policy, "max_patch_age_days", 0)
                                ),
                                "minimum_compliance_score": int(
                                    getattr(policy, "minimum_compliance_score", 0)
                                ),
                            }
                        ),
                        "ingestion_run_id": run_id,
                        "name": str(getattr(policy, "name", "")),
                        "environment": str(getattr(policy, "environment", "")),
                        "max_patch_age_days": int(
                            getattr(policy, "max_patch_age_days", 0)
                        ),
                        "minimum_compliance_score": int(
                            getattr(policy, "minimum_compliance_score", 0)
                        ),
                    }
                    for policy in self.patch_policies
                ]
            )
            if self.lifecycle_catalog and not checkpoint_restored:
                catalog_rows, catalog_entities = self._lifecycle_catalog_rows(
                    run_id, source_run_id, started_at
                )
                datasets["metadata_lifecycle_catalog"] = catalog_rows
                datasets["ontology_entities"].extend(catalog_entities)
            decision_entities: list[dict[str, Any]] = []
            decision_relationships: list[dict[str, Any]] = []
            plan_entities: list[dict[str, Any]] = []
            plan_relationships: list[dict[str, Any]] = []
            if self.remediation_plan_reader is not None and not checkpoint_restored:
                plan_entities, plan_relationships = remediation_plan_ontology_rows(
                    self.remediation_plan_reader(datasets["ontology_entities"]),
                    run_id,
                    started_at,
                )
            if self.remediation_decision_reader is not None and not checkpoint_restored:
                decision_entities, decision_relationships = (
                    remediation_decision_ontology_rows(
                        list(self.remediation_decision_reader()),
                        run_id,
                        started_at,
                    )
                )
            _extend_unique_ontology_rows(
                datasets["ontology_entities"],
                [*plan_entities, *decision_entities],
            )
            _extend_unique_ontology_rows(
                datasets["ontology_relationships"],
                [*decision_relationships, *plan_relationships],
            )
            if not checkpoint_restored:
                change_pipeline_result = change_pipeline.run(
                    freshness=started_at,
                    **self._change_pipeline_snapshot(),
                )
                datasets["ontology_entities"].extend(change_pipeline_result.entities)
                datasets["ontology_relationships"].extend(
                    change_pipeline_result.relationships
                )
                datasets["assessment_change_findings"] = (
                    self._assessment_change_finding_rows(
                        change_pipeline_result.findings,
                        run_id,
                        started_at,
                    )
                )
                predictive_pipeline_result = predictive_pipeline.run(
                    freshness=started_at,
                    **self._predictive_pipeline_snapshot(),
                )
                datasets["ontology_entities"].extend(
                    predictive_pipeline_result.entities
                )
                datasets["ontology_relationships"].extend(
                    predictive_pipeline_result.relationships
                )
                incident_pipeline_result = incident_pipeline.run(
                    freshness=started_at,
                    **self._incident_pipeline_snapshot(),
                )
                datasets["ontology_entities"].extend(incident_pipeline_result.entities)
                datasets["ontology_relationships"].extend(
                    incident_pipeline_result.relationships
                )
                datasets = self._synchronize_ontology(
                    datasets,
                    source_run_id,
                    started_at,
                )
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
            if self.lifecycle_catalog and not checkpoint_restored:
                datasets["silver_lifecycle_history"] = self._lifecycle_history_rows(
                    datasets, run_id, source_run_id, started_at
                )
            ontology_health = datasets["ontology_health"][0]
            source_watermark = (
                prepared_checkpoint.source_watermark
                if prepared_checkpoint is not None
                else max(
                    (
                        str(row.get("timestamp") or "")
                        for row in datasets.get("bronze_resource_changes", [])
                        if row.get("timestamp")
                    ),
                    default=str(manifest.get("startedAt") or ""),
                )
            )
            _notify_stage_progress(
                stage_progress_callback,
                "ontology_validation",
                "started",
            )
            reports = [] if checkpoint_restored else self._validate(datasets)
            failed_records = sum(report.failed_records for report in reports)
            _notify_stage_progress(
                stage_progress_callback,
                "ontology_validation",
                "completed",
                entity_count=ontology_entity_count,
                relationship_count=ontology_relationship_count,
                failure_count=_bounded_progress_count(failed_records),
            )
            if not checkpoint_restored:
                assert_lock_held()
                self._write_quality_report(
                    run_id,
                    source_run_id,
                    reports,
                    started_at,
                    assert_lock_held=assert_lock_held,
                )
            assert_lock_held()
            source_status_rows = (
                list(datasets.get("metadata_source_status", []))
                if checkpoint_restored
                else [
                    *datasets.get("metadata_source_status", []),
                    *_table_source_status_rows(
                        {
                            name: rows
                            for name, rows in datasets.items()
                            if name not in self._DERIVED_EXPOSURE_TABLES
                        },
                        run_id,
                        started_at,
                        requested_scope=requested_scope,
                    ),
                ]
            )
            datasets["metadata_source_status"] = source_status_rows
            if source_status_rows and not checkpoint_restored:
                assert_lock_held()
                table_uri = self.onelake.table_uri("metadata", "source_status")
                before_version = self.delta.version(table_uri)
                assert_lock_held()
                result = self.delta.write(
                    table_uri,
                    source_status_rows,
                    mode=DeltaWriteMode.MERGE,
                    key_columns=("resource_id",),
                    schema=schema_for("metadata_source_status"),
                    before_commit=assert_lock_held,
                    fenced_snapshot=True,
                )
                table_results["metadata_source_status"] = result
                if result.version != before_version:
                    written_versions["metadata_source_status"] = (
                        table_uri,
                        before_version,
                    )
                self.metrics.record_table("metadata_source_status", result)
                assert_lock_held()
            if failed_records:
                assert_lock_held()
                failed = _state_row(
                    run_id,
                    source_run_id,
                    status="failed",
                    timestamp=_utc_now(),
                    replay=replay,
                    failed_records=failed_records,
                    error="Data quality validation failed",
                )
                self._write_state(failed, assert_lock_held=assert_lock_held)
                duration = self.clock() - started_clock
                self.metrics.record_run(duration, failed_records, "failed")
                result = _result(
                    run_id,
                    source_run_id,
                    "failed",
                    replay,
                    table_results,
                    failed_records,
                    duration,
                )
                if raise_on_quality_failure:
                    raise ValueError(
                        f"Fabric data quality validation failed: {failed_records} records"
                    )
                return result

            if prepared_checkpoint is None:
                _notify_stage_progress(
                    stage_progress_callback,
                    "checkpoint_persistence",
                    "started",
                )
                assert_lock_held()
                prepared_checkpoint = self.publication_checkpoints.persist(
                    source_run_id=source_run_id,
                    source_manifest_digest=source_manifest_digest,
                    run_id=run_id,
                    started_at=started_at,
                    source_projected_at=source_projected_at,
                    source_watermark=source_watermark,
                    failed_records=failed_records,
                    ontology_health=ontology_health,
                    ontology_entity_count=ontology_entity_count,
                    ontology_relationship_count=ontology_relationship_count,
                    datasets=datasets,
                    exposure_gold_observation_rows=(exposure_gold_observation_rows),
                    assert_lock_held=assert_lock_held,
                )
                assert_lock_held()
                _notify_stage_progress(
                    stage_progress_callback,
                    "checkpoint_persistence",
                    "completed",
                    dataset_count=len(datasets),
                    failure_count=0,
                    checkpoint_rows_written=(
                        prepared_checkpoint.persisted_row_count
                    ),
                    checkpoint_bytes_written=(
                        prepared_checkpoint.persisted_utf8_bytes
                    ),
                    checkpoint_id=prepared_checkpoint.checkpoint_id,
                    checkpoint_state="persisted",
                    publication_id=prepared_checkpoint.checkpoint_id,
                    current_phase="checkpoint_persistence",
                )

            _release_transient_publication_memory()
            def write_table(
                item: tuple[str, list[dict[str, Any]]],
            ) -> tuple[
                str,
                str,
                int | None,
                DeltaWriteResult,
                TableWriteIntent,
            ]:
                assert_lock_held()
                table_name, rows = item
                _LOGGER.info(
                    "fabric_table_write_started",
                    extra={
                        "table_name": table_name,
                        "row_count": _bounded_progress_count(len(rows)),
                    },
                )
                layer, logical_name = table_name.split("_", 1)
                mode = self._write_mode_for_table(table_name)
                table_uri = self.onelake.table_uri(layer, logical_name)
                before_version = known_versions.get(table_name)
                if table_name not in known_versions and rows:
                    before_version = self.delta.version(table_uri)
                intent = self.publication_checkpoints.begin_table_write(
                    prepared_checkpoint,
                    publication_plan,
                    table_name=table_name,
                    outcome_digest=_table_write_outcome_digest(
                        table_name,
                        rows,
                        mode=mode,
                        key_columns=self._key_columns_for_table(table_name),
                        partition_by=(
                            (
                                *self.partitioning.columns_for(table_name),
                                "ingestion_run_id",
                            )
                            if table_name
                            == "silver_patch_snapshot_findings"
                            else self.partitioning.columns_for(table_name)
                        ),
                        checkpoint_digest=prepared_checkpoint.manifest_digest,
                    ),
                    before_commit=assert_lock_held,
                )
                assert_lock_held()
                result = self.delta.write(
                    table_uri,
                    rows,
                    mode=mode,
                    key_columns=self._key_columns_for_table(table_name),
                    partition_by=(
                        (*self.partitioning.columns_for(table_name), "ingestion_run_id")
                        if table_name == "silver_patch_snapshot_findings"
                        else self.partitioning.columns_for(table_name)
                    ),
                    schema=self._schema_for_table(table_name),
                    **(
                        {"required_columns": NATIVE_MAPPING_KEYS}
                        if self._native_mapping_active(table_name)
                        else {}
                    ),
                    append_replay_columns=self._APPEND_REPLAY_COLUMNS.get(
                        table_name,
                        (),
                    ),
                    append_replay_json_fields=(
                        self._APPEND_REPLAY_JSON_FIELDS.get(table_name)
                    ),
                    append_scan_partition_columns=(
                        ("ingestion_run_id",)
                        if table_name == "silver_patch_snapshot_findings"
                        else ()
                    ),
                    transaction_id=intent.intent_id,
                    transaction_digest=intent.outcome_digest,
                    expected_version=before_version,
                    before_commit=assert_lock_held,
                    fenced_snapshot=True,
                )
                assert_lock_held()
                return table_name, table_uri, before_version, result, intent

            # Empty projections do not need a Fabric transaction unless the
            # table already exists and must be cleared for this snapshot.
            patch_barrier_present = bool(datasets.get(self._PATCH_PUBLICATION_BARRIER))
            publish_items, known_versions = _prepare_publish_items(
                datasets,
                onelake=self.onelake,
                delta=self.delta,
                patch_barrier_present=patch_barrier_present,
                patch_tables=self._PATCH_PUBLICATION_TABLES,
                barrier_table=self._PATCH_PUBLICATION_BARRIER,
            )
            publish_items = self._native_mapping_publish_items(
                publish_items,
                datasets,
            )
            _LOGGER.info(
                "Preparing Fabric publish: %d datasets (%d non-empty, %d empty skipped)",
                len(publish_items),
                sum(bool(rows) for _, rows in publish_items),
                len(datasets) - len(publish_items),
            )
            gold_table_count = (
                len(EXPOSURE_GOLD_TABLES) + 1
                if exposure_gold_observation_rows is not None
                and exposure_pointer_store is not None
                else 0
            )
            total_publish_tables = len(publish_items) + gold_table_count
            gold_table_names = (
                (*EXPOSURE_GOLD_TABLES, EXPOSURE_GOLD_GENERATIONS_TABLE)
                if gold_table_count
                else ()
            )
            exposure_table_root: Path | str | None = None
            if gold_table_names:
                sample_table_uri = self.onelake.table_uri(
                    "gold",
                    "exposure_facts",
                )
                exposure_table_root = (
                    str(sample_table_uri).rsplit("/", 1)[0]
                    if "://" in str(sample_table_uri)
                    else Path(str(sample_table_uri)).parent
                )
            table_uris = {
                table_name: self.onelake.table_uri(
                    table_name.split("_", 1)[0],
                    table_name.split("_", 1)[1],
                )
                for table_name, _rows in publish_items
            }
            if exposure_table_root is not None:
                table_uris.update(
                    {
                        table_name: _table_uri_under_root(
                            exposure_table_root,
                            table_name,
                        )
                        for table_name in gold_table_names
                    }
                )
            observed_before_versions = {
                table_name: self.delta.version(table_uri)
                for table_name, table_uri in table_uris.items()
            }
            assert prepared_checkpoint is not None
            publication_plan = self.publication_checkpoints.prepare_table_plan(
                prepared_checkpoint,
                table_names=table_uris,
                expected_before_versions=observed_before_versions,
                before_commit=assert_lock_held,
            )
            publication_plan = self._reconcile_publication_intents(
                prepared_checkpoint,
                publication_plan,
                table_uris=table_uris,
                assert_lock_held=assert_lock_held,
            )
            known_versions.update(publication_plan.expected_before_versions)
            validated_completed_names = _validate_checkpoint_table_versions(
                publication_plan,
                table_uris=table_uris,
                version_reader=self.delta.version,
            )
            _notify_stage_progress(
                stage_progress_callback,
                "table_publication",
                "started",
            )

            def record_table_result(
                table_name: str,
                table_uri: str,
                before_version: int | None,
                result: DeltaWriteResult,
                intent: TableWriteIntent | None = None,
                *,
                resumed: bool = False,
                current_phase: str = "table_publication",
            ) -> None:
                nonlocal completed_tables, skipped_tables
                assert_lock_held()
                table_results[table_name] = result
                completed_tables += 1
                if resumed:
                    skipped_tables += 1
                if not resumed and result.version != before_version:
                    written_versions[table_name] = (table_uri, before_version)
                if not resumed:
                    assert prepared_checkpoint is not None
                    assert publication_plan is not None
                    if intent is None:
                        raise PublicationCheckpointError(
                            f"Table {table_name} result has no durable intent"
                        )
                    self.publication_checkpoints.record_table_result(
                        prepared_checkpoint,
                        publication_plan,
                        table_name=table_name,
                        expected_before_version=before_version,
                        result=result,
                        intent=intent,
                        before_commit=assert_lock_held,
                    )
                self.metrics.record_table(table_name, result)
                _notify_table_progress(
                    progress_callback,
                    FabricTableWriteProgress(
                        completed_tables=completed_tables,
                        total_tables=total_publish_tables,
                        table_name=table_name,
                        result=result,
                        remaining_tables=max(
                            total_publish_tables - completed_tables,
                            0,
                        ),
                        resumed_tables=resumed_table_count,
                        skipped_tables=skipped_tables,
                        checkpoint_id=prepared_checkpoint.checkpoint_id,
                        checkpoint_state=(
                            "restored" if checkpoint_restored else "persisted"
                        ),
                        current_phase=current_phase,
                    ),
                )

            patch_items, barrier_item, publish_items = (
                _partition_patch_publication_items(
                    publish_items,
                    patch_tables=self._PATCH_PUBLICATION_TABLES,
                    barrier_table=self._PATCH_PUBLICATION_BARRIER,
                )
            )

            patch_plan_names = {table_name for table_name, _rows in patch_items}
            if barrier_item is not None:
                patch_plan_names.add(barrier_item[0])
            completed_names = set(validated_completed_names)
            completed_patch_names = completed_names & patch_plan_names
            patch_group_resumed = bool(patch_plan_names) and (
                completed_patch_names == patch_plan_names
            )
            if completed_patch_names and not patch_group_resumed:
                ordered_reset_names = sorted(
                    completed_patch_names,
                    key=lambda name: (
                        name != self._PATCH_PUBLICATION_BARRIER,
                        name,
                    ),
                )
                for table_name in ordered_reset_names:
                    completed = publication_plan.completed[table_name]
                    restore_target = (
                        completed.resulting_version
                        if table_name == "silver_patch_snapshot_findings"
                        else completed.expected_before_version
                    )
                    restore_digest = _hash_json(
                        {
                            "operation": "patch_reset",
                            "table_name": table_name,
                            "restore_target_version": restore_target,
                            "restore_from_version": completed.resulting_version,
                        }
                    )
                    intent = self.publication_checkpoints.begin_table_restore(
                        prepared_checkpoint,
                        publication_plan,
                        table_name=table_name,
                        restore_target_version=restore_target,
                        outcome_digest=restore_digest,
                        before_commit=assert_lock_held,
                    )
                    self._finish_table_restore_intent(
                        prepared_checkpoint,
                        publication_plan,
                        intent,
                        table_uri=table_uris[table_name],
                        assert_lock_held=assert_lock_held,
                    )
                publication_plan = (
                    self.publication_checkpoints.prepare_table_plan(
                        prepared_checkpoint,
                        table_names=publication_plan.table_names,
                        expected_before_versions={
                            table_name: self.delta.version(
                                table_uris[table_name]
                            )
                            for table_name in publication_plan.table_names
                        },
                        before_commit=assert_lock_held,
                    )
                )
                known_versions.update(
                    publication_plan.expected_before_versions
                )
                completed_names = set(publication_plan.completed)
            resumed_table_count = len(completed_names)
            if checkpoint_restored:
                _notify_stage_progress(
                    stage_progress_callback,
                    "publication_resume",
                    "started",
                )
                _notify_stage_progress(
                    stage_progress_callback,
                    "publication_resume",
                    "completed",
                    completed=resumed_table_count,
                    total=total_publish_tables,
                    remaining_tables=max(
                        total_publish_tables - resumed_table_count,
                        0,
                    ),
                    resumed_tables=resumed_table_count,
                    skipped_tables=resumed_table_count,
                    checkpoint_id=prepared_checkpoint.checkpoint_id,
                    checkpoint_state="restored",
                    publication_id=prepared_checkpoint.checkpoint_id,
                    current_phase="table_publication",
                )

            def restore_completed_result(table_name: str) -> None:
                completed = publication_plan.completed[table_name]
                record_table_result(
                    table_name,
                    str(table_uris[table_name]),
                    completed.expected_before_version,
                    completed.result,
                    resumed=True,
                )

            if patch_group_resumed:
                for table_name, _rows in patch_items:
                    restore_completed_result(table_name)
                if barrier_item is not None:
                    restore_completed_result(barrier_item[0])
                assert_lock_held()
                self._register_fabric_assets(patch_plan_names)
                assert_lock_held()
                patch_items = []
                barrier_item = None

            resumable_completed = (
                completed_names - patch_plan_names - set(gold_table_names)
            )
            for table_name in sorted(resumable_completed):
                restore_completed_result(table_name)
            publish_items = [
                item for item in publish_items if item[0] not in resumable_completed
            ]
            for item in patch_items:
                record_table_result(*write_table(item))
            if barrier_item is not None:
                record_table_result(*write_table(barrier_item))
                assert_lock_held()
                self._register_fabric_assets(
                    {
                        *(table_name for table_name, _rows in patch_items),
                        self._PATCH_PUBLICATION_BARRIER,
                    }
                )
                assert_lock_held()
                _commit_patch_publication(
                    written_versions,
                    patch_tables=self._PATCH_PUBLICATION_TABLES,
                    barrier_table=self._PATCH_PUBLICATION_BARRIER,
                )

            with ThreadPoolExecutor(max_workers=self.write_workers) as executor:
                futures = [executor.submit(write_table, item) for item in publish_items]
                write_error = None
                for future in as_completed(futures):
                    try:
                        (
                            table_name,
                            table_uri,
                            before_version,
                            result,
                            intent,
                        ) = future.result()
                    except Exception as exc:  # noqa: BLE001 - collect all worker failures before rollback.
                        write_error = write_error or exc
                        continue
                    record_table_result(
                        table_name,
                        table_uri,
                        before_version,
                        result,
                        intent,
                    )
                if write_error is not None:
                    raise write_error

            self._assert_no_wholesale_inventory_wipe(datasets, table_results)

            catalog = _catalog_metadata(
                datasets,
                table_results,
                run_id,
                source_run_id,
            )
            _notify_stage_progress(
                stage_progress_callback,
                "fabric_asset_registration",
                "started",
            )
            assert_lock_held()
            self._register_fabric_assets(set(table_results))
            assert_lock_held()
            _notify_stage_progress(
                stage_progress_callback,
                "fabric_asset_registration",
                "completed",
            )
            if self.topology_enabled:
                self._write_topology_manifest(
                    run_id=run_id,
                    observed_at=started_at,
                    assert_lock_held=assert_lock_held,
                )
            assert_lock_held()
            self.onelake.write_json(
                "ontology/metadata/catalog.json",
                catalog,
                before_commit=assert_lock_held,
            )
            assert_lock_held()
            data_committed = True
            _notify_stage_progress(
                stage_progress_callback,
                "ontology_publication",
                "started",
            )
            self._publish_ontology(datasets)
            assert_lock_held()
            _notify_stage_progress(
                stage_progress_callback,
                "ontology_publication",
                "completed",
            )
            if (
                exposure_gold_observation_rows is not None
                and exposure_pointer_store is not None
            ):
                exposure_gold_datasets = {
                    table_name: (
                        exposure_gold_observation_rows
                        if table_name == "silver_exposure_observations"
                        else datasets.get(table_name, [])
                    )
                    for table_name in _EXPOSURE_GOLD_INPUT_TABLES
                }
                if exposure_table_root is None:
                    raise PublicationCheckpointError(
                        "Exposure Gold table plan is missing its table root"
                    )
                gold_generation_id = _exposure_gold_generation_id(
                    source_run_id,
                    exposure_gold_datasets,
                )
                gold_tables = exposure_gold_products_from_datasets(
                    exposure_gold_datasets,
                    generation_id=gold_generation_id,
                    projected_at=source_projected_at,
                )
                exposure_gold_publisher = ExposureGoldFabricPublisher(
                    table_root=exposure_table_root,
                    delta_writer=self.delta,
                    pointer_store=exposure_pointer_store,
                )
                _notify_stage_progress(
                    stage_progress_callback,
                    "gold_staging",
                    "started",
                )
                gold_write_intents: dict[str, TableWriteIntent] = {}

                def record_gold_table_result(
                    table_name: str,
                    result: DeltaWriteResult,
                ) -> None:
                    record_table_result(
                        table_name,
                        str(table_uris[table_name]),
                        publication_plan.expected_before_versions[table_name],
                        result,
                        gold_write_intents.get(table_name),
                        resumed=table_name in publication_plan.completed,
                        current_phase="gold_staging",
                    )

                def begin_gold_table_write(
                    table_name: str,
                    rows: list[dict[str, Any]],
                ) -> tuple[str, str]:
                    outcome_digest = _table_write_outcome_digest(
                        table_name,
                        rows,
                        mode=DeltaWriteMode.MERGE,
                        key_columns=("resource_id",),
                        partition_by=(
                            ("read_model_generation_id",)
                            if table_name in EXPOSURE_GOLD_TABLES
                            else ()
                        ),
                        checkpoint_digest=(
                            prepared_checkpoint.manifest_digest
                        ),
                    )
                    intent = self.publication_checkpoints.begin_table_write(
                        prepared_checkpoint,
                        publication_plan,
                        table_name=table_name,
                        outcome_digest=outcome_digest,
                        before_commit=assert_lock_held,
                    )
                    assert_lock_held()
                    gold_write_intents[table_name] = intent
                    return intent.intent_id, intent.outcome_digest

                if publication_plan.activation_pending is not None:
                    if (
                        publication_plan.activation_pending["generation_id"]
                        != gold_generation_id
                    ):
                        raise PublicationCheckpointError(
                            "Activation-pending Gold generation does not match"
                        )
                    for table_name in gold_table_names:
                        completed = publication_plan.completed.get(table_name)
                        if completed is None:
                            raise PublicationCheckpointError(
                                "Activation-pending checkpoint has incomplete Gold tables"
                            )
                        record_table_result(
                            table_name,
                            str(table_uris[table_name]),
                            completed.expected_before_version,
                            completed.result,
                            resumed=True,
                            current_phase="gold_staging",
                        )
                    exposure_gold_stage = _exposure_stage_from_checkpoint(
                        publication_plan.activation_pending,
                        table_results=table_results,
                    )
                else:
                    exposure_gold_stage = exposure_gold_publisher.stage(
                        exposure_gold_datasets,
                        generation_id=gold_generation_id,
                        projected_at=source_projected_at,
                        published_at=started_at,
                        completed_table_results={
                            table_name: completed.result
                            for table_name, completed in publication_plan.completed.items()
                            if table_name in gold_table_names
                        },
                        expected_before_versions={
                            table_name: publication_plan.expected_before_versions[
                                table_name
                            ]
                            for table_name in gold_table_names
                        },
                        table_write_intent_callback=begin_gold_table_write,
                        table_result_callback=record_gold_table_result,
                        assert_lock_held=assert_lock_held,
                    )
                assert_lock_held()
                _notify_stage_progress(
                    stage_progress_callback,
                    "gold_staging",
                    "completed",
                )
                datasets.update(gold_tables)

                _notify_stage_progress(
                    stage_progress_callback,
                    "fabric_asset_registration",
                    "started",
                )
                assert_lock_held()
                self._register_fabric_assets(set(exposure_gold_stage.table_writes))
                assert_lock_held()
                _notify_stage_progress(
                    stage_progress_callback,
                    "fabric_asset_registration",
                    "completed",
                )
                assert_lock_held()
                self.onelake.write_json(
                    "ontology/metadata/catalog.json",
                    _catalog_metadata(
                        datasets,
                        table_results,
                        run_id,
                        source_run_id,
                    ),
                    before_commit=assert_lock_held,
                )
                assert_lock_held()
            assert_lock_held()
            ontology_entity_version = _required_table_version(
                table_results,
                "ontology_entities",
            )
            ontology_relationship_version = _required_table_version(
                table_results,
                "ontology_relationships",
            )
            completed = _state_row(
                run_id,
                source_run_id,
                status="completed",
                timestamp=_utc_now(),
                replay=replay,
                rows_processed=sum(
                    value.rows_processed for value in table_results.values()
                ),
                rows_added=sum(value.rows_added for value in table_results.values()),
                rows_changed=sum(
                    value.rows_changed for value in table_results.values()
                ),
                rows_removed=sum(
                    value.rows_removed for value in table_results.values()
                ),
                watermark=source_watermark,
                ontology_entity_version=ontology_entity_version,
                ontology_relationship_version=ontology_relationship_version,
            )
            _notify_stage_progress(
                stage_progress_callback,
                "shortcut_finalization",
                "started",
            )
            assert_lock_held()
            self._create_shortcuts()
            assert_lock_held()
            _notify_stage_progress(
                stage_progress_callback,
                "shortcut_finalization",
                "completed",
            )
            assert_lock_held()
            self._write_state(completed, assert_lock_held=assert_lock_held)
            assert_lock_held()
            assert prepared_checkpoint is not None
            assert publication_plan is not None
            if exposure_gold_publisher is not None and exposure_gold_stage is not None:
                if publication_plan.activation_pending is None:
                    _notify_stage_progress(
                        stage_progress_callback,
                        "checkpoint_activation_pending",
                        "started",
                    )
                    self.publication_checkpoints.mark_activation_pending(
                        prepared_checkpoint,
                        publication_plan,
                        _exposure_stage_checkpoint(exposure_gold_stage),
                        before_commit=assert_lock_held,
                    )
                    assert_lock_held()
                    _notify_stage_progress(
                        stage_progress_callback,
                        "checkpoint_activation_pending",
                        "completed",
                        checkpoint_id=prepared_checkpoint.checkpoint_id,
                        checkpoint_state="activation_pending",
                        publication_id=prepared_checkpoint.checkpoint_id,
                        current_phase="pointer_activation",
                    )
                _notify_stage_progress(
                    stage_progress_callback,
                    "pointer_activation",
                    "started",
                )
                assert_lock_held()
                exposure_gold_publisher.activate(
                    exposure_gold_stage, assert_lock_held=assert_lock_held,
                )
                assert_lock_held()
                if (
                    exposure_gold_publisher.readable_generation_id()
                    != exposure_gold_stage.generation_id
                ):
                    raise PublicationCheckpointError(
                        "Gold pointer activation was not observable"
                    )
                _notify_stage_progress(
                    stage_progress_callback,
                    "pointer_activation",
                    "completed",
                )
            _notify_stage_progress(
                stage_progress_callback,
                "checkpoint_finalization",
                "started",
            )
            assert_lock_held()
            duration = self.clock() - started_clock
            final_result = _result(
                run_id,
                source_run_id,
                "completed",
                replay,
                table_results,
                0,
                duration,
            )
            self.publication_checkpoints.finalize(
                prepared_checkpoint,
                publication_plan,
                outcome=_sync_result_document(final_result),
                before_commit=assert_lock_held,
            )
            if self.semantic_evolution_callback is not None:
                try:
                    self.semantic_evolution_callback(
                        source_generation_id=source_run_id,
                        run_id=run_id,
                        table_rows={
                            name: rows for name, rows in publish_items
                        },
                        versions={
                            name: result.version
                            for name, result in table_results.items()
                        },
                    )
                except Exception:  # noqa: BLE001 - advisory work is best effort.
                    _LOGGER.warning(
                        "semantic_evolution_callback_failed",
                        extra={"error_code": "SEMANTIC_EVOLUTION_CALLBACK_FAILED"},
                    )
            assert_lock_held()
            _notify_stage_progress(
                stage_progress_callback,
                "checkpoint_finalization",
                "completed",
                checkpoint_id=prepared_checkpoint.checkpoint_id,
                checkpoint_state="finalized",
                publication_id=prepared_checkpoint.checkpoint_id,
                current_phase="checkpoint_finalization",
            )
            self.metrics.record_ontology(
                ontology_health, self.clock() - ontology_started
            )
            self.metrics.record_run(duration, 0, "completed")
            return final_result
        except Exception as exc:
            self.metrics.record_ontology(
                ontology_health, self.clock() - ontology_started, errors=1
            )
            lock_error: Exception | None = None
            try:
                assert_lock_held()
            except LeaseLostError as lost:
                lock_error = lost
            ambiguous_mutation = False
            if prepared_checkpoint is not None:
                try:
                    ambiguous_mutation = self.publication_checkpoints.has_in_flight(
                        source_run_id
                    )
                except PublicationCheckpointError:
                    ambiguous_mutation = True
            rolled_back_tables: set[str] = set()
            rollback_errors = []
            if (
                not data_committed
                and lock_error is None
                and not ambiguous_mutation
            ):
                try:
                    rollback_errors = self._rollback_publication(
                        written_versions,
                        checkpoint=prepared_checkpoint,
                        plan=publication_plan,
                        restored_tables=rolled_back_tables,
                        assert_lock_held=assert_lock_held,
                    )
                except LeaseLostError as lost:
                    lock_error = lost
            if (
                not data_committed
                and lock_error is None
                and not ambiguous_mutation
                and not rollback_errors
                and prepared_checkpoint is not None
            ):
                try:
                    self.publication_checkpoints.abandon(
                        source_run_id, assert_lock_held=assert_lock_held,
                    )
                except LeaseLostError as lost:
                    lock_error = lost
            if (
                not isinstance(exc, ValueError)
                or "data quality validation failed" not in str(exc).lower()
            ):
                error_message = str(exc)
                if data_committed:
                    error_message += (
                        "; committed graph tables were retained for idempotent retry"
                    )
                if rollback_errors:
                    error_message += (
                        "; rollback incomplete; automatic resume requires "
                        "operator review: "
                        + " | ".join(rollback_errors)
                        + "; repair the failed rollback and resume only after "
                        "version verification, or explicitly abandon the "
                        "publication checkpoint before restarting"
                    )
                if lock_error is None:
                    try:
                        assert_lock_held()
                        self._write_state(
                            _state_row(
                                run_id,
                                source_run_id,
                                status="failed",
                                timestamp=_utc_now(),
                                replay=replay,
                                failed_records=max(failed_records, 1),
                                error=error_message[:2048],
                            ),
                            assert_lock_held=assert_lock_held,
                        )
                    except LeaseLostError as lost:
                        lock_error = lost
                self.metrics.record_run(
                    self.clock() - started_clock, max(failed_records, 1), "failed"
                )
            if lock_error is not None:
                if lock_error is exc:
                    raise
                raise lock_error from exc
            if rollback_errors:
                raise RuntimeError(
                    "Fabric sync failed and rollback was incomplete; automatic "
                    "resume requires operator review: "
                    + " | ".join(rollback_errors)
                    + "; repair the failed rollback and resume only after "
                    "version verification, or explicitly abandon the publication "
                    "checkpoint before restarting"
                ) from exc
            raise

    def _rollback_publication(
        self,
        written_versions: dict[str, tuple[str, int | None]],
        *,
        checkpoint: PreparedPublicationCheckpoint | None,
        plan: PublicationResumePlan | None,
        restored_tables: set[str] | None = None,
        assert_lock_held: Callable[[], None],
    ) -> list[str]:
        """Rollback changed tables and make retained checkpoint results truthful."""

        restored = restored_tables if restored_tables is not None else set()
        if checkpoint is None or plan is None:
            return self._rollback(
                written_versions,
                restored_tables=restored,
                assert_lock_held=assert_lock_held,
            )
        try:
            plan = self.publication_checkpoints.prepare_table_plan(
                checkpoint,
                table_names=plan.table_names,
                expected_before_versions=plan.expected_before_versions,
                before_commit=assert_lock_held,
            )
        except LeaseLostError:
            raise
        except Exception as checkpoint_error:  # noqa: BLE001 - preserve actionable state.
            return [f"checkpoint rollback reconciliation: {checkpoint_error}"]
        if plan.in_flight:
            return ["checkpoint rollback reconciliation: in-flight table mutation"]

        errors: list[str] = []
        for table_name, (table_uri, before_version) in reversed(written_versions.items()):
            if table_name == "silver_patch_snapshot_findings":
                continue
            if table_name not in plan.table_names:
                errors.extend(
                    self._rollback(
                        {table_name: (table_uri, before_version)},
                        restored_tables=restored,
                        assert_lock_held=assert_lock_held,
                    )
                )
                continue
            completed = plan.completed.get(table_name)
            if completed is None:
                errors.append(f"{table_name}: checkpoint has no completed write")
                continue
            digest = _hash_json(
                {
                    "operation": "rollback",
                    "table_name": table_name,
                    "restore_target_version": before_version,
                    "restore_from_version": completed.resulting_version,
                }
            )
            intent = None
            for attempt in range(1, 4):
                assert_lock_held()
                try:
                    if intent is None:
                        intent = self.publication_checkpoints.begin_table_restore(
                            checkpoint,
                            plan,
                            table_name=table_name,
                            restore_target_version=before_version,
                            outcome_digest=digest,
                            before_commit=assert_lock_held,
                        )
                    self._finish_table_restore_intent(
                        checkpoint,
                        plan,
                        intent,
                        table_uri=table_uri,
                        assert_lock_held=assert_lock_held,
                    )
                    restored.add(table_name)
                    break
                except LeaseLostError:
                    raise
                except Exception as rollback_error:  # noqa: BLE001 - continue all rollback actions.
                    if attempt == 3:
                        errors.append(f"{table_name}: {rollback_error}")
                    else:
                        self.rollback_sleep(min(2 ** (attempt - 1), 5))
        return errors

    def _rollback(
        self,
        written_versions: dict[str, tuple[str, int | None]],
        *,
        restored_tables: set[str] | None = None,
        assert_lock_held: Callable[[], None],
    ) -> list[str]:
        errors: list[str] = []
        for table_name, (table_uri, before_version) in reversed(
            written_versions.items()
        ):
            if table_name == "silver_patch_snapshot_findings":
                continue
            for attempt in range(1, 4):
                assert_lock_held()
                try:
                    if before_version is not None:
                        self.delta.restore(
                            table_uri, before_version, before_commit=assert_lock_held,
                        )
                    else:
                        self.delta.clear(table_uri, before_commit=assert_lock_held)
                    if restored_tables is not None:
                        restored_tables.add(table_name)
                    break
                except LeaseLostError:
                    raise
                except Exception as rollback_error:  # noqa: BLE001 - continue all rollback actions.
                    if attempt == 3:
                        errors.append(f"{table_name}: {rollback_error}")
                    else:
                        self.rollback_sleep(min(2 ** (attempt - 1), 5))
        return errors

    def _reconcile_publication_intents(
        self,
        checkpoint: PreparedPublicationCheckpoint,
        plan: PublicationResumePlan,
        *,
        table_uris: Mapping[str, Path | str],
        assert_lock_held: Callable[[], None],
    ) -> PublicationResumePlan:
        """Resolve durable write/restore intents before version validation."""

        uncommitted: list[TableWriteIntent] = []
        for table_name in sorted(plan.in_flight):
            assert_lock_held()
            intent = plan.in_flight[table_name]
            table_uri = table_uris[table_name]
            if intent.operation == "write":
                current = self.delta.version(table_uri)
                if current == intent.expected_before_version:
                    uncommitted.append(intent)
                    continue
                try:
                    committed = self.delta.committed_transaction(
                        table_uri,
                        transaction_id=intent.intent_id,
                        transaction_digest=intent.outcome_digest,
                    )
                    fenced = self.delta.fenced_transaction(
                        table_uri,
                        transaction_id=intent.intent_id,
                        transaction_digest=intent.outcome_digest,
                        expected_before_version=intent.expected_before_version,
                    )
                except DeltaHistoryTruncatedError as history_error:
                    raise PublicationCheckpointError(
                        f"In-flight table {table_name} cannot be reconciled "
                        "because Delta transaction history is truncated; verify "
                        "the table head and explicitly abandon the checkpoint if "
                        "the intent cannot be proven"
                    ) from history_error
                if fenced is not None:
                    committed, fenced_version = fenced
                    if committed is None:
                        self.publication_checkpoints.clear_fenced_table_intent(
                            checkpoint,
                            plan,
                            intent,
                            fenced_version=fenced_version,
                            before_commit=assert_lock_held,
                        )
                        continue
                    committed = replace(committed, version=fenced_version)
                elif committed is not None:
                    raise PublicationCheckpointError(
                        f"In-flight table {table_name} Delta version drifted"
                    )
                if committed is not None:
                    self.publication_checkpoints.record_table_result(
                        checkpoint,
                        plan,
                        table_name=table_name,
                        expected_before_version=intent.expected_before_version,
                        result=committed,
                        intent=intent,
                        before_commit=assert_lock_held,
                    )
                else:
                    raise PublicationCheckpointError(
                        f"In-flight table {table_name} has no matching Delta commit"
                    )
                continue
            self._finish_table_restore_intent(
                checkpoint,
                plan,
                intent,
                table_uri=table_uri,
                assert_lock_held=assert_lock_held,
            )
        assert_lock_held()
        self.publication_checkpoints.clear_table_intents(
            checkpoint,
            plan,
            uncommitted,
            before_commit=assert_lock_held,
        )
        if not plan.in_flight:
            return plan
        return self.publication_checkpoints.prepare_table_plan(
            checkpoint,
            table_names=plan.table_names,
            expected_before_versions={
                table_name: self.delta.version(table_uris[table_name])
                for table_name in plan.table_names
            },
            before_commit=assert_lock_held,
        )

    def _finish_table_restore_intent(
        self,
        checkpoint: PreparedPublicationCheckpoint,
        plan: PublicationResumePlan,
        intent: TableWriteIntent,
        *,
        table_uri: Path | str,
        assert_lock_held: Callable[[], None],
    ) -> None:
        """Finish or reconcile one durable patch-reset restore intent."""

        if intent.operation != "restore":
            raise PublicationCheckpointError("Expected a table restore intent")
        current = self.delta.version(table_uri)
        target = intent.restore_target_version
        source = intent.restore_from_version
        if target == source and current == source:
            restored_version = current
        else:
            try:
                committed = self.delta.committed_transaction(
                    table_uri,
                    transaction_id=intent.intent_id,
                    transaction_digest=intent.outcome_digest,
                )
                fenced = self.delta.fenced_transaction(
                    table_uri,
                    transaction_id=intent.intent_id,
                    transaction_digest=intent.outcome_digest,
                    expected_before_version=source,
                )
            except DeltaHistoryTruncatedError as history_error:
                raise PublicationCheckpointError(
                    f"Patch reset table {intent.table_name} cannot be reconciled "
                    "because Delta transaction history is truncated; verify the "
                    "table head and explicitly abandon the checkpoint if the "
                    "intent cannot be proven"
                ) from history_error
            if fenced is not None and fenced[0] is not None:
                restored_version = fenced[1]
            elif committed is not None:
                raise PublicationCheckpointError(
                    f"Patch reset table {intent.table_name} Delta version drifted"
                )
            elif current == source and target is None:
                assert_lock_held()
                restored_version = self.delta.clear(
                    table_uri,
                    transaction_id=intent.intent_id,
                    transaction_digest=intent.outcome_digest,
                    expected_version=source,
                    before_commit=assert_lock_held,
                )
            elif current == source:
                assert_lock_held()
                restored_version = self.delta.restore(
                    table_uri,
                    target,
                    transaction_id=intent.intent_id,
                    transaction_digest=intent.outcome_digest,
                    expected_version=source,
                    before_commit=assert_lock_held,
                )
            else:
                raise PublicationCheckpointError(
                    f"Patch reset table {intent.table_name} has no matching "
                    f"{'clear' if target is None else 'restore'}"
                )
        assert_lock_held()
        self.publication_checkpoints.complete_table_restore(
            checkpoint,
            plan,
            intent,
            restored_version=restored_version,
            before_commit=assert_lock_held,
        )

    def status(self) -> list[dict[str, Any]]:
        return self.delta.read(self.onelake.table_uri("metadata", "ingestion_state"))

    def ontology_query(self, question: str, *, entity: str = "") -> dict[str, Any]:
        from ontology.graph_queries import OntologyQueryService

        entities, relationships = self._read_authoritative_ontology()
        return OntologyQueryService(entities, relationships).answer(
            question, entity=entity
        )

    def ontology_health(self) -> dict[str, Any]:
        rows = self.delta.read(self.onelake.table_uri("ontology", "health"))
        return max(rows, key=lambda row: str(row.get("timestamp") or ""), default={})

    # Governed tables (beyond ontology entities) whose timestamps can lag or
    # lead ontology publication independently, since each is written by its
    # own ingestion pipeline. Every intelligence engine validates its inputs
    # against `SemanticEngine.freshness`, so that value must be the maximum
    # watermark across *everything* being loaded -- not just ontology
    # entities -- or a perfectly valid, newer row from any of these tables
    # trips the "observation exceeds snapshot freshness" guard and the whole
    # provider is marked unavailable.
    _FRESHNESS_WATERMARK_TABLES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        ("silver", "compliance", ("timestamp",)),
        ("silver", "cost_actuals", ("usage_date", "timestamp")),
        ("silver", "patch_findings", ("timestamp",)),
        ("silver", "patch_installations", ("timestamp",)),
        ("silver", "patch_history", ("observed_at", "timestamp")),
        ("silver", "lifecycle_history", ("observed_at", "timestamp")),
        ("silver", "incidents", ("started_at", "timestamp")),
        ("silver", "alerts", ("fired_at", "timestamp")),
        ("silver", "incident_history", ("observed_at", "timestamp")),
        ("silver", "change_history", ("observed_at", "timestamp")),
        ("silver", "predictive_history", ("observed_at", "timestamp")),
        ("bronze", "resource_changes", ("timestamp",)),
    )

    def _global_freshness_watermark(self, floor: str) -> str:
        """Return the max timestamp across `floor` and every table in
        `_FRESHNESS_WATERMARK_TABLES` that is actually present, so
        `SemanticEngine.freshness` never lags behind data intelligence
        engines will validate against it.

        When a SQL endpoint reader is configured this runs as one aggregate
        query per table (a single row each). Otherwise it falls back to
        reading each Delta table in full, which is correct but downloads
        every row purely to compute a maximum.
        """
        watermark = floor
        if self.sql_reader is not None:
            try:
                return self._sql_freshness_watermark(floor)
            except Exception:
                _LOGGER.warning(
                    "fabric_sql_watermark_failed; falling back to Delta reads",
                    exc_info=True,
                )
        for layer, name, fields in self._FRESHNESS_WATERMARK_TABLES:
            uri = self.onelake.table_uri(layer, name)
            if self.delta.version(uri) is None:
                continue
            for row in self.delta.read(uri):
                value = ""
                for field in fields:
                    value = str(row.get(field) or "")
                    if value:
                        break
                if value and value > watermark:
                    watermark = value
        return watermark

    def _sql_freshness_watermark(self, floor: str) -> str:
        """Compute the watermark with one aggregate query per present table."""
        watermark = floor
        for layer, name, fields in self._FRESHNESS_WATERMARK_TABLES:
            table = f"{layer}_{name}"
            if not self.sql_reader.table_exists(table):
                continue
            value = self.sql_reader.max_timestamp(table, fields)
            if value and value > watermark:
                watermark = value
        return watermark

    def semantic_snapshot(self) -> dict[str, Any]:
        """Legacy compatibility projection for snapshot-based consumers.

        New API and modeler flows must use :meth:`semantic_graph_snapshot` and
        request-time live providers; this method is retained for existing
        intelligence providers during the migration.
        """

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        latest = self._latest_completed_ontology_state()
        entities, relationships = self._read_authoritative_ontology(
            marker=latest,
        )
        # A published ontology can outlive its ingestion-state rows (for example
        # when the metadata table was truncated or written by an earlier run).
        # Fall back to the newest published entity timestamp so downstream
        # intelligence receives a real freshness instead of an empty string,
        # which every consumer rejects as an invalid timestamp.
        entity_watermark = max(
            (str(row.get("timestamp") or "") for row in entities), default=""
        )
        entity_index = {row["resource_id"]: row for row in entities}
        # Mirror SemanticValidator.validate_snapshot()'s entity_ids exactly:
        # only ACTIVE entities count as valid fact targets. A security/cost
        # fact referencing a retired/inactive resource_id is dangling from
        # the validator's perspective even if the resource_id still exists
        # somewhere in the (unfiltered) entities table.
        entity_keys = {
            str(row.get("resource_id") or "").casefold()
            for row in entities
            if row.get("lifecycle_status", "active") == "active"
        }
        security: list[dict[str, Any]] = []
        for edge in relationships:
            if edge.get("predicate") != "affects":
                continue
            advisor = entity_index.get(str(edge.get("subject_id") or ""), {})
            if advisor.get("entity_type") != "AdvisorRecommendation":
                continue
            try:
                parsed = json.loads(str(advisor.get("payload_json") or "{}"))
                payload = parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                payload = {}
            if str(payload.get("category") or "").casefold() != "security":
                continue
            target = str(edge.get("object_id") or "")
            # Advisor recommendations can outlive the resource they target
            # (deleted/renamed since the recommendation was raised). Skip
            # those instead of emitting a dangling reference that fails
            # SemanticEngine.from_rows validation and takes down every
            # downstream provider (semantic, vulnerability, incidents,
            # remediation) on the next refresh.
            if target.casefold() not in entity_keys:
                continue
            security.append(
                {
                    "target_resource_id": target,
                    "title": str(advisor.get("name") or "Security recommendation"),
                    "severity": str(payload.get("impact") or "unknown"),
                    "source": "Azure Advisor",
                    "timestamp": str(advisor.get("timestamp") or ""),
                }
            )
        business_functions = {
            row["resource_id"]: row
            for row in entities
            if row.get("entity_type") == "BusinessFunction"
        }
        service_functions = {
            str(edge.get("subject_id") or ""): str(edge.get("object_id") or "")
            for edge in relationships
            if edge.get("predicate") == "funded_by"
            and edge.get("object_id") in business_functions
        }
        cost = [
            {
                "target_resource_id": str(edge.get("subject_id") or ""),
                "cost_center": str(
                    business_functions[
                        service_functions[str(edge.get("object_id"))]
                    ].get("name")
                    or ""
                ),
                "period": str(latest.get("timestamp") or ""),
            }
            for edge in relationships
            if edge.get("predicate") == "belongs_to"
            and str(edge.get("object_id") or "") in service_functions
            and str(edge.get("subject_id") or "").casefold() in entity_keys
        ]
        raw_version = str(
            latest.get("source_run_id")
            or latest.get("change_version")
            or max(
                (str(row.get("ingestion_run_id") or "") for row in entities),
                default="",
            )
        )
        public_version = (
            f"semantic-{_hash_json(raw_version)[:16]}"
            if raw_version
            else "semantic-unversioned"
        )
        freshness = self._global_freshness_watermark(
            str(latest.get("watermark") or latest.get("timestamp") or entity_watermark)
        )
        compliance = [
            row
            for row in read("silver", "compliance")
            if str(
                row.get("assessed_resource_id") or row.get("resource_id") or ""
            ).casefold()
            in entity_keys
        ]
        inventory = [
            row
            for row in read("bronze", "resources")
            if str(row.get("resource_id") or "").casefold() in entity_keys
        ]
        return {
            "entities": entities,
            "relationships": relationships,
            "inventory": inventory,
            "compliance": compliance,
            "security": security,
            "cost": cost,
            "knowledge_version": public_version,
            "freshness": freshness,
            "ontology_synchronized_at": str(
                latest.get("timestamp") or entity_watermark
            ),
        }

    def semantic_graph_snapshot(self) -> dict[str, Any]:
        """Return only the durable ontology graph for semantic-model consumers.

        Mutable inventory and operational facts remain in their authoritative
        source systems and are intentionally excluded from this projection.
        """

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        latest = self._latest_completed_ontology_state()
        entities, relationships = self._read_authoritative_ontology(
            marker=latest,
        )
        entity_watermark = max(
            (str(row.get("timestamp") or "") for row in entities), default=""
        )
        raw_version = str(
            latest.get("source_run_id")
            or latest.get("change_version")
            or max(
                (str(row.get("ingestion_run_id") or "") for row in entities),
                default="",
            )
        )
        knowledge_version = (
            f"semantic-{_hash_json(raw_version)[:16]}"
            if raw_version
            else "semantic-unversioned"
        )
        freshness = self._global_freshness_watermark(
            str(latest.get("watermark") or latest.get("timestamp") or entity_watermark)
        )
        return {
            "entities": entities,
            "relationships": relationships,
            "knowledge_version": knowledge_version,
            "freshness": freshness,
            "ontology_synchronized_at": str(
                latest.get("timestamp") or entity_watermark
            ),
        }

    def semantic_version(self) -> str:
        latest = self._latest_completed_ontology_state()
        raw_version = str(
            latest.get("source_run_id") or latest.get("change_version") or ""
        )
        if not raw_version:
            entity_version = latest.get("ontology_entity_version")
            relationship_version = latest.get("ontology_relationship_version")
            if entity_version is not None and relationship_version is not None:
                raw_version = f"ontology:{entity_version}:{relationship_version}"
        return (
            f"semantic-{_hash_json(raw_version)[:16]}"
            if raw_version
            else "semantic-unversioned"
        )

    def _lifecycle_catalog_rows(
        self, run_id: str, ontology_version: str, timestamp: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        metadata: list[dict[str, Any]] = []
        entities: list[dict[str, Any]] = []
        for entry in self.lifecycle_catalog:
            entry = {
                **entry,
                "notes": str(entry.get("notes") or ""),
                "default_support_channel": str(
                    entry.get("default_support_channel") or "mainstream"
                ),
            }
            key = (
                "ontology://lifecycle-product/"
                + _hash_json(
                    {
                        "product": str(entry.get("product") or "").casefold(),
                        "version": str(entry.get("version") or "").casefold(),
                    }
                )[:32]
            )
            base = {
                "tenant_id": "not-applicable",
                "subscription_id": "not-applicable",
                "resource_id": key,
                "timestamp": timestamp,
                "change_version": _hash_json(entry),
                "ingestion_run_id": run_id,
            }
            metadata.append({**base, **entry})
            entities.append(
                {
                    **base,
                    "entity_type": "LifecycleProduct",
                    "name": f"{entry.get('product', '')} {entry.get('version', '')}".strip(),
                    "resource_type": "lifecycle/product",
                    "location": "global",
                    "payload_json": json.dumps(entry, sort_keys=True),
                    "lineage_json": json.dumps(
                        {"source_url": entry.get("source_url", "")},
                        sort_keys=True,
                    ),
                    "semantic_metadata_json": json.dumps(
                        {"authority": "vendor_lifecycle_catalog"}, sort_keys=True
                    ),
                    "lifecycle_status": "active",
                    "valid_from": timestamp,
                    "retired_at": "",
                    "ontology_version": ontology_version,
                }
            )
        return metadata, entities

    def _lifecycle_history_rows(
        self,
        datasets: dict[str, list[dict[str, Any]]],
        run_id: str,
        source_run_id: str,
        timestamp: str,
    ) -> list[dict[str, Any]]:
        from intelligence.lifecycle import LifecycleIntelligence
        from semantic.semantic_engine import SemanticEngine

        # Mirror SemanticValidator.validate_snapshot()'s entity_ids exactly:
        # only ACTIVE entities count as valid fact targets. Unlike
        # semantic_snapshot(), the raw datasets here are read straight from
        # the pipeline (not filtered against entity_keys), so a compliance
        # row for a resource that is retired or absent from this run's
        # ontology_entities is dangling from the validator's perspective and
        # must be skipped instead of failing SemanticEngine.from_rows and
        # aborting ontology_construction for the whole publication.
        entity_keys = {
            str(row.get("resource_id") or "").casefold()
            for row in datasets["ontology_entities"]
            if row.get("lifecycle_status", "active") == "active"
        }
        lifecycle_compliance = [
            row
            for row in datasets.get("silver_compliance", [])
            if str(
                row.get("assessed_resource_id") or row.get("resource_id") or ""
            ).casefold()
            in entity_keys
        ]
        semantic = SemanticEngine.from_rows(
            entities=datasets["ontology_entities"],
            relationships=datasets["ontology_relationships"],
            inventory=datasets.get("bronze_resources", []),
            compliance=lifecycle_compliance,
            knowledge_version=source_run_id,
            freshness=timestamp,
            ontology_synchronized_at=timestamp,
        )
        patch_posture = {
            str(row.get("assessed_resource_id") or "").casefold(): {
                "compliance_score": score
            }
            for row in datasets.get("silver_compliance", [])
            if row.get("assessed_resource_id")
            and (score := LifecycleIntelligence.semantic_patch_score(row.get("status")))
            is not None
        }
        intelligence = LifecycleIntelligence.from_semantic_engine(
            semantic,
            inventory=datasets.get("bronze_resources", []),
            catalog=list(self.lifecycle_catalog),
            history=[],
            patch_posture=patch_posture,
        )
        subscriptions_by_resource = {
            str(row.get("resource_id") or "").casefold(): str(
                row.get("subscription_id") or "not-applicable"
            )
            for row in datasets.get("bronze_resources", [])
        }
        rows = []
        for finding in intelligence._history_findings():
            resource_key = str(finding.get("_resource_key") or "").casefold()
            if not resource_key:
                continue
            subscription_id = subscriptions_by_resource.get(
                resource_key, "not-applicable"
            )
            history_id = (
                "lifecycle-history://"
                + _hash_json(
                    {
                        "resource_key": resource_key,
                        "observed_at": timestamp,
                        "ingestion_run_id": run_id,
                    }
                )[:32]
            )
            rows.append(
                {
                    "tenant_id": "not-applicable",
                    "subscription_id": subscription_id,
                    "resource_id": history_id,
                    "timestamp": timestamp,
                    "change_version": _hash_json(
                        {
                            "status": finding["lifecycle_status"],
                            "risk_score": finding["risk_score"],
                        }
                    ),
                    "ingestion_run_id": run_id,
                    "resource_key": resource_key,
                    "observed_at": timestamp,
                    "lifecycle_status": finding["lifecycle_status"],
                    "risk_score": int(finding["risk_score"]),
                    "modernization_state": "not_started",
                }
            )
        return rows

    def patch_intelligence_snapshot(self) -> dict[str, Any]:
        """Governed patch facts for correlation through the Semantic Engine."""

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        policies = [
            {
                "name": str(row.get("name") or ""),
                "environment": str(row.get("environment") or ""),
                "max_patch_age_days": int(row.get("max_patch_age_days") or 0),
                "minimum_compliance_score": int(
                    row.get("minimum_compliance_score") or 0
                ),
            }
            for row in read("silver", "patch_policies")
        ]
        return {
            "inventory": read("bronze", "resources"),
            "assessments": read("silver", "compliance"),
            "findings": read("silver", "patch_findings"),
            "defender_findings": read("silver", "defender_findings"),
            "installations": read("silver", "patch_installations"),
            "history": read("silver", "patch_history"),
            "policies": policies,
        }

    def defender_intelligence_snapshot(self) -> dict[str, Any]:
        """Governed Defender threat, attack-path, and posture facts."""

        def read(name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri("silver", name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        return {
            "assessments": read("defender_assessments"),
            "alerts": read("defender_alerts"),
            "attack_paths": read("defender_attack_paths"),
            "attack_path_nodes": read("defender_attack_path_nodes"),
            "attack_path_connections": read("defender_attack_path_connections"),
            "secure_scores": read("defender_secure_scores"),
            "secure_score_controls": read("defender_secure_score_controls"),
            "source_status": [
                row
                for row in (
                    self.delta.read(self.onelake.table_uri("metadata", "source_status"))
                    if self.delta.version(
                        self.onelake.table_uri("metadata", "source_status")
                    )
                    is not None
                    else []
                )
                if str(row.get("source_family") or "").startswith("defender_")
            ],
        }

    def lifecycle_intelligence_snapshot(self) -> dict[str, Any]:
        """Governed lifecycle metadata and observation history."""

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        catalog = [
            {
                key: row.get(key)
                for key in (
                    "product",
                    "version",
                    "release_date",
                    "mainstream_support_end",
                    "extended_support_end",
                    "last_update_date",
                    "recommended_upgrade_path",
                    "source_url",
                    "notes",
                    "default_support_channel",
                )
            }
            for row in read("metadata", "lifecycle_catalog")
        ]
        return {
            "inventory": read("bronze", "resources"),
            "catalog": catalog,
            "history": read("silver", "lifecycle_history"),
        }

    def incident_intelligence_snapshot(self) -> dict[str, Any]:
        """Governed incident, alert, and ARG change evidence for causality analysis."""

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        incidents = [
            {
                "incident_id": str(row.get("incident_id") or ""),
                "title": str(row.get("title") or ""),
                "status": str(row.get("status") or "Unknown"),
                "severity": str(row.get("severity") or "Unknown"),
                "started_at": str(row.get("started_at") or row.get("timestamp") or ""),
                "resource_key": str(row.get("target_resource_id") or "").casefold(),
            }
            for row in read("silver", "incidents")
        ]
        alerts = [
            {
                "alert_id": str(row.get("alert_id") or ""),
                "title": str(row.get("title") or ""),
                "severity": str(row.get("severity") or "Unknown"),
                "fired_at": str(row.get("fired_at") or row.get("timestamp") or ""),
                "resource_key": str(row.get("target_resource_id") or "").casefold(),
                "signal": str(row.get("signal") or "Unknown"),
            }
            for row in read("silver", "alerts")
        ]
        resource_changes = _dedupe_changes(
            [
                {
                    "change_id": _change_identity(row, namespace="resource_changes"),
                    "change_type": str(row.get("change_type") or "Unknown"),
                    "changed_at": str(row.get("timestamp") or ""),
                    "resource_key": str(row.get("target_resource_id") or "").casefold(),
                    "summary": f"Resource change: {row.get('change_type') or 'Unknown'}",
                }
                for row in read("bronze", "resource_changes")
            ]
        )
        return {
            "inventory": read("bronze", "resources"),
            "incidents": incidents,
            "alerts": alerts,
            "resource_changes": resource_changes,
            "history": [
                {
                    "incident_id": str(row.get("incident_id") or ""),
                    "observed_at": str(
                        row.get("observed_at") or row.get("timestamp") or ""
                    ),
                    "status": str(row.get("status") or "Unknown"),
                    "severity": str(row.get("severity") or "Unknown"),
                    "resource_key": str(row.get("target_resource_id") or "").casefold(),
                }
                for row in read("silver", "incident_history")
            ],
        }

    def _incident_pipeline_snapshot(self) -> dict[str, Any]:
        """Translate ``incident_intelligence_snapshot()``'s governed shape
        into ``IncidentIntelligence.from_snapshot()``'s expected
        ``resources`` shape (only ``resource_key`` is strictly required per
        ``IncidentContextBuilder``). ``patch_findings``/``lifecycle_findings``
        are empty here — those come from live cross-domain semantic-engine
        posture in the on-demand query path (``runtime.py``), which this
        batch sync flow does not have; this is additive forwarding of the
        five keys ``incident_intelligence_snapshot()`` already produces, not
        an invented cross-domain computation."""
        snapshot = self.incident_intelligence_snapshot()
        resources = [
            {
                "resource_key": str(row.get("resource_id") or ""),
                "name": str(row.get("name") or ""),
                "entity_type": str(row.get("entity_type") or "Resource"),
            }
            for row in snapshot["inventory"]
        ]
        return {
            "resources": resources,
            "incidents": snapshot["incidents"],
            "alerts": snapshot["alerts"],
            "resource_changes": snapshot["resource_changes"],
            "patch_findings": [],
            "lifecycle_findings": [],
            "history": snapshot["history"],
        }

    def change_intelligence_snapshot(self) -> dict[str, Any]:
        """Governed change, drift, policy, security, identity, and IaC evidence."""

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        def payload(row: dict[str, Any]) -> dict[str, Any]:
            try:
                value = json.loads(str(row.get("payload_json") or "{}"))
            except json.JSONDecodeError:
                return {}
            return value if isinstance(value, dict) else {}

        resource_changes = []
        for row in read("bronze", "resource_changes"):
            source = payload(row)
            properties = source.get("properties") or {}
            attributes = properties.get("changeAttributes") or {}
            changes = properties.get("changes") or {}
            previous_state = {
                str(key): value.get("previousValue")
                for key, value in changes.items()
                if isinstance(value, dict) and "previousValue" in value
            }
            current_state = {
                str(key): value.get("newValue")
                for key, value in changes.items()
                if isinstance(value, dict) and "newValue" in value
            }
            authorized = source.get("authorized")
            if not isinstance(authorized, bool):
                authorized = None
            resource_changes.append(
                {
                    "change_id": _change_identity(row, namespace="resource_changes"),
                    "resource_key": str(row.get("target_resource_id") or "").casefold(),
                    "changed_at": str(row.get("timestamp") or ""),
                    "change_type": str(row.get("change_type") or "Unknown"),
                    "category": "Configuration",
                    "changed_by": str(
                        source.get("changedBy")
                        or attributes.get("changedBy")
                        or "Unknown"
                    ),
                    "source": "Azure Resource Graph ResourceChanges",
                    "changed_fields": sorted(str(key) for key in changes)[:50],
                    "summary": f"Resource change: {row.get('change_type') or 'Unknown'}",
                    "previous_state": previous_state,
                    "current_state": current_state,
                    "authorized": authorized,
                    "approval_reference": str(
                        source.get("approvalReference") or "Unknown"
                    ),
                }
            )
        resource_changes = _dedupe_changes(resource_changes)

        def deviations(name: str) -> list[dict[str, Any]]:
            return [
                {
                    "deviation_id": str(row.get("deviation_id") or ""),
                    "resource_key": str(row.get("target_resource_id") or "").casefold(),
                    "observed_at": str(
                        row.get("observed_at") or row.get("timestamp") or ""
                    ),
                    "severity": str(row.get("severity") or "Unknown"),
                    "control": str(row.get("control") or "Unknown"),
                    "status": str(row.get("status") or "Unknown"),
                }
                for row in read("silver", name)
            ]

        def changes(name: str) -> list[dict[str, Any]]:
            return _dedupe_changes(
                [
                    {
                        "change_id": _change_identity(
                            row,
                            fallback=str(row.get("change_id") or ""),
                            namespace=name,
                        ),
                        "resource_key": str(
                            row.get("target_resource_id") or ""
                        ).casefold(),
                        "changed_at": str(
                            row.get("changed_at") or row.get("timestamp") or ""
                        ),
                        "severity": str(row.get("severity") or "Unknown"),
                        "changed_by": str(row.get("changed_by") or "Unknown"),
                        "source": str(row.get("source") or name),
                        "summary": str(row.get("summary") or "Change observed"),
                    }
                    for row in read("silver", name)
                ]
            )

        def configurations(name: str) -> dict[str, dict[str, Any]]:
            result = {}
            for row in read("silver", name):
                try:
                    configuration = json.loads(
                        str(row.get("configuration_json") or "{}")
                    )
                except json.JSONDecodeError:
                    configuration = {}
                if isinstance(configuration, dict):
                    result[str(row.get("target_resource_id") or "").casefold()] = (
                        configuration
                    )
            return result

        incident_snapshot = self.incident_intelligence_snapshot()
        return {
            "inventory": read("bronze", "resources"),
            "resource_changes": resource_changes,
            "policy_deviations": deviations("policy_deviations"),
            "security_deviations": deviations("security_deviations"),
            "network_changes": changes("network_changes"),
            "identity_changes": changes("identity_changes"),
            "iac_changes": changes("iac_changes"),
            "incidents": incident_snapshot["incidents"],
            "history": read("silver", "change_history"),
            "expected_configurations": configurations("expected_configurations"),
            "observed_configurations": configurations("observed_configurations"),
        }

    def _change_pipeline_snapshot(self) -> dict[str, Any]:
        """Translate ``change_intelligence_snapshot()``'s governed shape into
        ``ChangeIntelligence.from_snapshot()``'s expected ``resources`` shape.

        ``change_intelligence_snapshot()`` keeps ``expected_configurations``/
        ``observed_configurations`` as separate resource-key-indexed maps
        (the shape ``ChangeIntelligence.from_semantic_engine`` merges using
        live semantic-engine context). ``from_snapshot`` instead expects each
        resource's expected/observed configuration nested directly on the
        resource row. This merges the governed inventory with those maps so
        the same governed snapshot can feed both call paths.
        """
        snapshot = self.change_intelligence_snapshot()
        expected = snapshot["expected_configurations"]
        observed = snapshot["observed_configurations"]
        resources = [
            {
                "resource_key": str(row.get("resource_id") or ""),
                "name": str(row.get("name") or ""),
                "entity_type": str(row.get("entity_type") or "Resource"),
                "expected_configuration": expected.get(
                    str(row.get("resource_id") or "").casefold()
                )
                or {},
                "observed_configuration": observed.get(
                    str(row.get("resource_id") or "").casefold()
                )
                or {},
            }
            for row in snapshot["inventory"]
        ]
        return {
            "resources": resources,
            "resource_changes": snapshot["resource_changes"],
            "policy_deviations": snapshot["policy_deviations"],
            "security_deviations": snapshot["security_deviations"],
            "network_changes": snapshot["network_changes"],
            "identity_changes": snapshot["identity_changes"],
            "iac_changes": snapshot["iac_changes"],
            "incidents": snapshot["incidents"],
            "history": snapshot["history"],
        }

    def _assessment_change_finding_rows(
        self, findings: list[dict[str, Any]], run_id: str, timestamp: str
    ) -> list[dict[str, Any]]:
        """Shape ``ChangePipelineResult.findings`` rows for the
        ``assessment_change_findings`` Delta table's governed-row contract
        (``DeltaWriter.REQUIRED_COLUMNS``)."""
        rows = []
        for finding in findings:
            change_id = str(finding.get("change_id") or "")
            rows.append(
                {
                    "tenant_id": "not-applicable",
                    "subscription_id": "not-applicable",
                    "resource_id": "assessment-change-finding://" + change_id,
                    "timestamp": timestamp,
                    "change_version": _hash_json(finding),
                    "ingestion_run_id": run_id,
                    "change_id": change_id,
                    "resource_name": str(finding.get("resource_name") or ""),
                    "change_type": str(finding.get("change_type") or ""),
                    "category": str(finding.get("category") or ""),
                    "authorized": finding.get("authorized"),
                    "risk_score": int(finding.get("risk_score") or 0),
                    "risk_level": str(finding.get("risk_level") or ""),
                    "compliance_score": int(finding.get("compliance_score") or 0),
                    "configuration_drifted": finding.get("configuration_drifted"),
                    "drift_fields": list(finding.get("drift_fields") or []),
                    "incident_id": str(finding.get("incident_id") or ""),
                    "incident_contribution_score": int(
                        finding.get("incident_contribution_score") or 0
                    ),
                    "application": str(finding.get("application") or ""),
                    "business_service": str(finding.get("business_service") or ""),
                    "confirmed_cause": bool(finding.get("confirmed_cause") or False),
                    "source": str(finding.get("source") or ""),
                }
            )
        return rows

    def predictive_intelligence_snapshot(self) -> dict[str, Any]:
        """Governed inventory and historical predictive feature observations."""

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        history = [
            {
                "resource_key": str(
                    row.get("target_resource_id") or row.get("resource_key") or ""
                ).casefold(),
                "observed_at": str(
                    row.get("observed_at") or row.get("timestamp") or ""
                ),
                "observation_id": str(row.get("resource_id") or ""),
                "patch_debt": int(row.get("patch_debt") or 0),
                "lifecycle_risk_score": int(row.get("lifecycle_risk_score") or 0),
                "incident_count_30d": int(row.get("incident_count_30d") or 0),
                "configuration_drift_count": int(
                    row.get("configuration_drift_count") or 0
                ),
                "risk_score": int(row.get("risk_score") or 0),
                **(
                    {"ownership_coverage_score": int(row["ownership_coverage_score"])}
                    if row.get("ownership_coverage_score") is not None
                    else {}
                ),
                **(
                    {"security_debt_score": int(row["security_debt_score"])}
                    if row.get("security_debt_score") is not None
                    else {}
                ),
            }
            for row in read("silver", "predictive_history")
        ]
        return {"inventory": read("bronze", "resources"), "history": history}

    def _predictive_pipeline_snapshot(self) -> dict[str, Any]:
        """Translate ``predictive_intelligence_snapshot()``'s governed shape
        into ``PredictiveIntelligence.from_snapshot()``'s expected
        ``resources`` shape (only ``resource_key`` is strictly required —
        every other field defaults to "Unknown"/0 in
        ``PredictiveContextBuilder``, so the governed inventory alone is
        sufficient without needing live semantic-engine context)."""
        snapshot = self.predictive_intelligence_snapshot()
        resources = [
            {
                "resource_key": str(row.get("resource_id") or ""),
                "name": str(row.get("name") or ""),
                "entity_type": str(row.get("entity_type") or "Resource"),
            }
            for row in snapshot["inventory"]
        ]
        return {"resources": resources, "history": snapshot["history"]}

    def remediation_planning_snapshot(self) -> dict[str, Any]:
        """Governed inventory, declarative actions, and approval policies."""

        def read(layer: str, name: str) -> list[dict[str, Any]]:
            uri = self.onelake.table_uri(layer, name)
            return self.delta.read(uri) if self.delta.version(uri) is not None else []

        def parsed(row: dict[str, Any], field: str, expected_type):
            try:
                value = json.loads(str(row.get(field) or ""))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed governed remediation {field}") from exc
            if not isinstance(value, expected_type):
                raise TypeError(f"Invalid governed remediation {field}")
            return value

        action_rows = read("silver", "remediation_action_catalog")
        policy_rows = read("silver", "remediation_approval_policies")
        if bool(action_rows) != bool(policy_rows):
            raise RuntimeError(
                "Governed remediation catalog publication is incomplete: "
                "action and approval-policy tables must be published together"
            )
        if action_rows:
            action_versions = {
                str(row.get("change_version") or "") for row in action_rows
            }
            policy_versions = {
                str(row.get("change_version") or "") for row in policy_rows
            }
            if (
                len(action_versions) != 1
                or len(policy_versions) != 1
                or action_versions != policy_versions
                or "" in action_versions
            ):
                raise RuntimeError(
                    "Governed remediation catalog publication has mixed generations"
                )

        catalog = [
            {
                "action_id": str(row.get("action_id") or ""),
                "title": str(row.get("title") or ""),
                "opportunity_type": str(row.get("opportunity_type") or ""),
                "trigger": parsed(row, "trigger_json", dict),
                "execution_steps": parsed(row, "execution_steps_json", list),
                "preconditions": parsed(row, "preconditions_json", list),
                "rollback_actions": parsed(row, "rollback_actions_json", list),
                "success_criteria": parsed(row, "success_criteria_json", list),
                "failure_criteria": parsed(row, "failure_criteria_json", list),
                "deployment_stages": parsed(row, "deployment_stages_json", list),
                "effectiveness": parsed(row, "effectiveness_json", dict),
            }
            for row in action_rows
        ]
        policies = [
            {
                "policy_id": str(row.get("policy_id") or ""),
                "conditions": parsed(row, "conditions_json", dict),
                "roles": parsed(row, "roles_json", list),
                # role_ids_json is nullable (Phase 03.5 CR-05 fix -- added
                # after the original schema shipped): a governed policy row
                # written before this column existed, or one that simply
                # has not configured a distinct per-role identity yet,
                # reads back with an empty mapping rather than raising --
                # ApprovalEngine.requirements() then derives a stable,
                # deterministic, distinct id per role on its own, never
                # collapsing every unmapped role onto one shared default.
                "role_ids": (
                    parsed(row, "role_ids_json", dict)
                    if row.get("role_ids_json")
                    else {}
                ),
            }
            for row in policy_rows
        ]
        return {
            "inventory": read("bronze", "resources"),
            "action_catalog": catalog,
            "approval_policies": policies,
        }

    def _synchronize_ontology(
        self,
        datasets: dict[str, list[dict[str, Any]]],
        ontology_version: str,
        timestamp: str,
    ) -> dict[str, list[dict[str, Any]]]:
        previous_entities, previous_relationships = (
            self._authoritative_ontology_predecessor()
        )
        previous_entities, previous_relationships = (
            filter_legacy_granular_exposure_graph(
                previous_entities,
                previous_relationships,
            )
        )
        result = OntologyGraphSynchronizer(OntologyValidator()).synchronize(
            datasets["ontology_entities"],
            datasets["ontology_relationships"],
            previous_entities=previous_entities,
            previous_relationships=previous_relationships,
            ontology_version=ontology_version,
            timestamp=timestamp,
        )
        datasets["ontology_entities"] = result.entities
        datasets["ontology_relationships"] = result.relationships
        for table_name in list(datasets):
            if table_name.startswith("ontology_rel_") or (
                table_name.startswith("ontology_")
                and table_name.endswith("_entities")
                and table_name != "ontology_entities"
            ):
                del datasets[table_name]
        for entity_type in ONTOLOGY_ENTITY_TYPES:
            datasets[ontology_entity_table(entity_type)] = [
                row
                for row in result.entities
                if row["entity_type"] == entity_type
                and row["lifecycle_status"] == "active"
            ]
        exposure_table = ontology_entity_table("ContainerImageExposure")
        datasets[exposure_table] = container_exposure_ontology_rows(
            datasets[exposure_table],
        )
        for row in result.relationships:
            if row["lifecycle_status"] != "active":
                continue
            table_name = ontology_relationship_table(
                row["subject_type"], row["predicate"], row["object_type"]
            )
            datasets.setdefault(table_name, []).append(row)
        for relationship_type in ONTOLOGY_RELATIONSHIP_TYPES:
            datasets.setdefault(ontology_relationship_table(*relationship_type), [])
        return datasets

    def _authoritative_ontology_predecessor(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Read only the canonical versions recorded by a completed sync.

        Per-table Delta overwrites are individually atomic but a process can
        die between the entity and relationship writes. The completed
        ingestion-state row is deliberately published only after every
        finalization step, so a missing marker means there is no authoritative
        predecessor and a later partial head can never be consumed.
        """
        return self._read_authoritative_ontology()

    def _latest_completed_ontology_state(self) -> dict[str, Any]:
        completed = [
            row
            for row in self.status()
            if row.get("status") == "completed"
            and row.get("ontology_entity_version") is not None
            and row.get("ontology_relationship_version") is not None
        ]
        if not completed:
            return {}
        return max(
            completed,
            key=lambda row: str(row.get("timestamp") or ""),
        )

    def _read_authoritative_ontology(
        self,
        *,
        marker: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if self.ontology_product_reader is not None:
            # Maintenance composition: resolve the active generation's
            # immutable product receipt; never the latest Delta heads or an
            # unrelated sync completed marker.
            return self.ontology_product_reader.read_ontology()
        selected = (
            dict(marker)
            if marker is not None
            else self._latest_completed_ontology_state()
        )
        if not selected:
            return [], []
        entity_version = _validated_delta_version(
            selected.get("ontology_entity_version"),
            field_name="ontology_entity_version",
        )
        relationship_version = _validated_delta_version(
            selected.get("ontology_relationship_version"),
            field_name="ontology_relationship_version",
        )
        return (
            self.delta.read(
                self.onelake.table_uri("ontology", "entities"),
                version=entity_version,
            ),
            self.delta.read(
                self.onelake.table_uri("ontology", "relationships"),
                version=relationship_version,
            ),
        )

    def materialize_ontology_generation(
        self,
        *,
        entities: Sequence[Mapping[str, Any]],
        relationships: Sequence[Mapping[str, Any]],
        generation_id: str,
        source_generation: str,
        content_hash: str,
        authorization_digest: str,
        attestation_digest: str,
        validation: Mapping[str, Any],
        guard: Callable[[], None] | None = None,
        output_policy: GenerationOutputPolicy | None = None,
        output_context: GenerationOutputContext | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Write the exact immutable generation's closed product manifest.

        Publisher-owned maintenance operation: no inventory reload, no
        deterministic RelationshipBuilder, no lifecycle reconstruction and no
        ``sync``.  Every table is a full-snapshot OVERWRITE (a new Delta
        version; no table is ever deleted) so obsolete active rows disappear
        while prior versions stay readable for pinned consumers.
        """
        onelake, delta = self.onelake, self.delta
        if output_policy is not None:
            entities, relationships, validation = deepcopy((entities, relationships, validation))
            if output_context is None:
                raise PublicationSafetyError("output_manifest:context_missing")
            output_policy.validate_candidate(output_context, entities, relationships)
            if (
                output_context.generation_id != generation_id
                or output_context.source_generation != source_generation
                or output_context.content_hash != content_hash
                or output_context.authorization_digest != authorization_digest
                or output_context.attestation_digest != attestation_digest
                or output_context.validation_digest != output_digest(validation)
                or dict(output_context.expected_target)["workspace_id"] != onelake.workspace_id
                or dict(output_context.expected_target)["item_id"] != onelake.lakehouse_id
            ):
                raise PublicationSafetyError("output_manifest:candidate_arguments")
            if self.ontology_publisher is not None or self.ontology_id:
                raise PublicationSafetyError("output_manifest:native_enabled")
            target_fingerprint(onelake)  # Reject unsupported remote/custom sinks.
            onelake = copy(onelake)
            onelake.storage_options = dict(onelake.storage_options)
        elif output_context is not None:
            raise PublicationSafetyError("output_manifest:policy_missing")
        products = ontology_generation_products(
            entities,
            relationships,
            generation_id=generation_id,
            source_generation=source_generation,
            content_hash=content_hash,
            authorization_digest=authorization_digest,
            attestation_digest=attestation_digest,
            validation=validation,
        )
        if output_policy is not None:
            products = deepcopy(products)
            destinations = {
                name: onelake.table_uri(*name.split("_", 1)) for name in products
            }
            schemas = {name: schema_for(name) for name in products}
            catalog_template = _generation_catalog(
                products, {name: {"version": None} for name in products},
                generation_id, content_hash,
            )
            output_policy.validate_outputs(describe_outputs(
                products, onelake, catalog_template, schemas=schemas,
            ))
            destination_snapshot = LocalDestinationSnapshot.freeze([
                *destinations.values(),
                str(onelake.local_root / "Files/ontology/metadata/catalog.json"),
            ])
            expected_fingerprint = target_fingerprint(onelake)

        def guarded() -> None:
            if guard is not None:
                guard()
            if output_policy is not None and (
                self.onelake is not original_onelake
                or self.delta is not delta
                or target_fingerprint(original_onelake) != expected_fingerprint
                or self.ontology_publisher is not None
                or self.ontology_id
            ):
                raise PublicationSafetyError("output_manifest:target_changed")
            if output_policy is not None:
                destination_snapshot.assert_unchanged()

        original_onelake = self.onelake
        written: dict[str, dict[str, Any]] = {}
        for table_name, rows in products.items():
            guarded()
            result = (delta if output_policy is not None else self.delta).write(
                destinations[table_name] if output_policy is not None
                else self.onelake.table_uri(*table_name.split("_", 1)),
                deepcopy(rows) if output_policy is not None else rows,
                mode=DeltaWriteMode.OVERWRITE,
                schema=schemas[table_name] if output_policy is not None else schema_for(table_name),
            )
            if result.version is None:
                raise RuntimeError(f"{table_name} write returned no Delta version")
            written[table_name] = {
                "version": int(result.version),
                "rows": len(rows),
            }
        guarded()
        if output_policy is not None:
            # Use the preflighted catalog; only sink-produced versions are added.
            catalog = json.loads(canonical_json(catalog_template))
            for table in catalog["tables"]:
                table["deltaVersion"] = written[table["name"]]["version"]
        else:
            catalog = _generation_catalog(products, written, generation_id, content_hash)
        (onelake if output_policy is not None else self.onelake).write_json(
            "ontology/metadata/catalog.json", catalog
        )
        return written


    def _publish_ontology(self, datasets: dict[str, list[dict[str, Any]]]) -> None:
        if self.ontology_publisher is None:
            return
        entity_types = {
            entity_type: ontology_entity_table(entity_type)
            for entity_type in ONTOLOGY_ENTITY_TYPES
        }
        relationships = {
            relationship_type: ontology_relationship_table(*relationship_type)
            for relationship_type in ONTOLOGY_RELATIONSHIP_TYPES
        }
        relationships.update(
            {
                (
                    row["subject_type"],
                    row["predicate"],
                    row["object_type"],
                ): ontology_relationship_table(
                    row["subject_type"], row["predicate"], row["object_type"]
                )
                for row in datasets["ontology_relationships"]
            }
        )
        self.ontology_publisher.publish(
            ontology_id=self.ontology_id,
            ontology_name=self.ontology_name,
            entity_types=entity_types,
            relationships=relationships,
        )

    def validate_current(self) -> list[QualityReport]:
        snapshot = self._resolve_snapshot("")
        datasets = self.mapper.load(snapshot, "validation", fs=self._source_fs)
        return self._validate(datasets)

    def _patch_publication_is_current(self, source_run_id: str) -> bool:
        barrier_uri = self.onelake.table_uri("metadata", "patch_snapshot")
        if self.delta.version(barrier_uri) is None:
            return False
        rows = self.delta.read(barrier_uri)
        return bool(rows) and all(
            str(row.get("combined_source_generation") or "") == source_run_id
            and str(row.get("status") or "").casefold() == "succeeded"
            and str(row.get("completeness") or "").casefold()
            in {"complete", "healthy-empty"}
            for row in rows
        )

    def _fence_preserved_patch_tables(
        self, *, assert_lock_held: Callable[[], None],
    ) -> None:
        for table_name in (
            *self._PATCH_PUBLICATION_TABLES,
            self._PATCH_PUBLICATION_BARRIER,
        ):
            layer, logical_name = table_name.split("_", 1)
            partition_by = self.partitioning.columns_for(table_name)
            if table_name == "silver_patch_snapshot_findings":
                partition_by = (*partition_by, "ingestion_run_id")
            self.delta.write(
                self.onelake.table_uri(layer, logical_name),
                [],
                mode=DeltaWriteMode.CREATE_IF_ABSENT,
                schema=schema_for(table_name),
                partition_by=partition_by,
                before_commit=assert_lock_held,
                fenced_snapshot=True,
            )

    def _validate(self, datasets: dict[str, list[dict]]) -> list[QualityReport]:
        entity_ids = {
            row["resource_id"] for row in datasets.get("ontology_entities", [])
        }
        reports = []
        for table_name, rows in datasets.items():
            if table_name in {
                "silver_resource_relationships",
                "ontology_relationships",
            } or table_name.startswith("ontology_rel_"):
                reports.append(
                    self.validator.validate_relationships(
                        rows,
                        entity_ids=entity_ids,
                        table_name=table_name,
                    )
                )
            else:
                reports.append(self.validator.validate_table(table_name, rows))
        return reports

    def _write_state(
        self,
        row: dict[str, Any],
        *,
        assert_lock_held: Callable[[], None] | None = None,
    ) -> None:
        self.delta.write(
            self.onelake.table_uri("metadata", "ingestion_state"),
            [row],
            mode=DeltaWriteMode.MERGE,
            key_columns=("resource_id",),
            schema=schema_for("metadata_ingestion_state"),
            before_commit=assert_lock_held,
            fenced_snapshot=assert_lock_held is not None,
        )

    def _write_quality_report(
        self,
        run_id: str,
        source_run_id: str,
        reports: list[QualityReport],
        timestamp: str,
        *,
        assert_lock_held: Callable[[], None],
    ) -> None:
        failed = sum(report.failed_records for report in reports)
        row = {
            "tenant_id": "system",
            "subscription_id": "system",
            "resource_id": f"quality://{run_id}",
            "timestamp": timestamp,
            "change_version": _hash_json([report.to_dict() for report in reports]),
            "ingestion_run_id": run_id,
            "source_run_id": source_run_id,
            "passed": failed == 0,
            "failed_records": failed,
            "report_json": json.dumps(
                [report.to_dict() for report in reports], sort_keys=True
            ),
        }
        assert_lock_held()
        self.delta.write(
            self.onelake.table_uri("metadata", "quality_reports"),
            [row],
            mode=DeltaWriteMode.MERGE,
            key_columns=("resource_id",),
            schema=schema_for("metadata_quality_reports"),
            before_commit=assert_lock_held,
            fenced_snapshot=assert_lock_held is not None,
        )

    def _resolve_snapshot(self, replay_source_run_id: str) -> Path | str:
        if self._source_root_is_remote:
            return self._resolve_snapshot_remote(replay_source_run_id)
        candidate = (
            self.source_root / "generations" / replay_source_run_id
            if replay_source_run_id
            else self.source_root / "current"
        )
        resolved = candidate.resolve(strict=True)
        try:
            resolved.relative_to(self.source_root)
        except ValueError as exc:
            raise ValueError(
                f"Source snapshot escapes configured root: {candidate}"
            ) from exc
        if not (resolved / "manifest.json").is_file():
            raise ValueError(f"Source snapshot has no manifest: {candidate}")
        return resolved

    def _resolve_snapshot_remote(self, replay_source_run_id: str) -> str:
        """Resolve a snapshot under an ``abfss://`` OneLake ``source_root``.

        Mirrors ``DatasetStore.current_generation``'s pointer-file protocol
        (no symlinks on OneLake): ``current.json`` at the root names the
        active generation directory under ``generations/``.
        """
        fs = self._source_fs
        root = str(self._resolved_source_root)
        if replay_source_run_id:
            candidate = f"{root}/generations/{replay_source_run_id}"
        elif fs.exists(f"{root}/manifest.json"):
            candidate = root
        else:
            pointer_path = f"{root}/current.json"
            if not fs.exists(pointer_path):
                raise ValueError(f"Source snapshot has no manifest: {root}/current")
            with fs.open(pointer_path, "rt") as handle:
                pointer = json.loads(handle.read())
            name = str(pointer.get("generation") or "").strip()
            if not name:
                raise ValueError(f"Source snapshot has no manifest: {root}/current")
            candidate = f"{root}/generations/{name}"
        if not fs.exists(candidate):
            raise ValueError(f"Source snapshot escapes configured root: {candidate}")
        if not fs.exists(f"{candidate}/manifest.json"):
            raise ValueError(f"Source snapshot has no manifest: {candidate}")
        return candidate

    def _assert_no_wholesale_inventory_wipe(
        self,
        datasets: Mapping[str, list[dict[str, Any]]],
        table_results: Mapping[str, DeltaWriteResult],
    ) -> None:
        """Fail the run if this publication deleted inventory and added none.

        Defence in depth behind ``_assert_entity_projection_intact``. That
        preflight inspects the source generation as a whole; this catches a
        projection that collapsed *after* the manifest looked healthy.

        The condition is deliberately narrow - every entity-derived table that
        changed must have removed rows and added none - because a single table
        legitimately emptying (a tenant really did lose its last Defender
        assessment) must not fail a publication. Raising here, before
        ``data_committed``, lets ``_rollback`` restore the prior versions.
        """

        removed = 0
        added = 0
        wiped: list[str] = []
        for table_name, result in table_results.items():
            if not table_name.startswith(("bronze_", "silver_")):
                continue
            removed += result.rows_removed
            added += result.rows_added
            if result.rows_removed > 0 and result.rows_added == 0:
                wiped.append(table_name)

        if not wiped or added > 0 or removed <= 0:
            return
        if any(datasets.get(name) for name in wiped):
            # Rows were projected for at least one of these tables, so the
            # deletions are a real snapshot change rather than a collapse.
            return
        raise ValueError(
            "Publication removed "
            f"{removed} inventory rows across {len(wiped)} tables and added "
            "none, which indicates a collapsed source projection rather than "
            "a snapshot change: " + ", ".join(sorted(wiped)[:10])
        )

    def _live_witness_row_count(self) -> int:
        """Read the live witness count or explicitly report unreadable metadata."""
        layer, _, table = _ENTITY_PROJECTION_WITNESS.partition("_")
        uri = self.onelake.table_uri(layer, table)
        if self.onelake.local_root is not None:
            try:
                log_mode = (Path(uri) / "_delta_log").stat().st_mode
            except FileNotFoundError:
                return 0
            if not stat.S_ISDIR(log_mode):
                raise RuntimeError("Inventory witness Delta log is not a directory")
        else:
            if self.onelake.service is None:
                raise RuntimeError("OneLake service is unavailable for witness inspection")
            directory = self.onelake.service.get_file_system_client(
                self.onelake.workspace_id
            ).get_directory_client(
                f"{urlsplit(str(uri)).path.lstrip('/')}/_delta_log"
            )
            try:
                directory.get_directory_properties()
            except ResourceNotFoundError as exc:
                error_code = getattr(exc.error_code, "value", exc.error_code)
                if str(error_code).casefold() == "pathnotfound":
                    return 0
                raise
        self.delta._refresh_storage_options()
        if not self.delta.exists(uri):
            raise RuntimeError("Inventory witness Delta log is unreadable")
        actions = pa.table(
            DeltaTable(
                str(uri),
                storage_options=self.delta.storage_options,
            ).get_add_actions(flatten=True)
        )
        if actions.num_rows == 0:
            return 0
        if "num_records" not in actions.column_names:
            raise RuntimeError("Cannot establish inventory witness row count")
        counts = actions.column("num_records").to_pylist()
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in counts
        ):
            raise RuntimeError("Cannot establish inventory witness row count")
        return sum(counts)

    def _assert_entity_projection_intact(
        self,
        snapshot: Path | str,
        datasets: Mapping[str, list[dict[str, Any]]],
    ) -> None:
        """Refuse to publish a collapsed entity projection over live inventory.

        Publishing an empty projection is destructive *and* silent. OVERWRITE
        tables are rewritten with nothing; SNAPSHOT_MERGE tables have every
        unmatched row deleted by ``when_not_matched_by_source_delete()``. The
        run still reports ``completed`` because the only publication gate,
        ``_required_table_version``, checks that a Delta version exists - not
        that it advanced, nor that any row survived.

        The test is *loss*, not shape. Partial generations are legitimate -
        an exposure-only or inventory-only publication into a root that holds
        no entity data destroys nothing. This only fails when an empty
        projection would overwrite inventory that is currently live in Fabric.

        Runs *before* the first write on purpose: a post-write version or
        ``rows_removed`` comparison can only describe damage already done.
        """

        if datasets.get(_ENTITY_PROJECTION_WITNESS):
            return  # Projection carries entity rows - the healthy path.

        live_rows = self._live_witness_row_count()
        if live_rows == 0:
            return

        manifest = self._read_manifest(snapshot)
        declared = manifest.get("datasets")
        if not isinstance(declared, Mapping):
            raise TypeError("Source generation dataset declarations are unavailable")

        entity_datasets = {
            name: detail
            for name, detail in declared.items()
            if str(name).startswith(_ENTITY_DATASET_PREFIX)
        }
        if not entity_datasets:
            raise ValueError(
                "Source generation declares no entity datasets, so publishing "
                f"it would overwrite or delete the {live_rows} inventory rows "
                f"currently live in Fabric (snapshot={snapshot}, "
                f"table={_ENTITY_PROJECTION_WITNESS})"
            )

        source_entity_rows = 0
        for detail in entity_datasets.values():
            count = detail.get("rowCount") if isinstance(detail, Mapping) else None
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError("Invalid entity source row count")
            source_entity_rows += count
        if source_entity_rows == 0:
            return

        raise ValueError(
            "Entity projection is empty while the source generation holds "
            f"{source_entity_rows} entity rows: publishing would overwrite or "
            f"delete {live_rows} live inventory rows in Fabric "
            f"(snapshot={snapshot}, table={_ENTITY_PROJECTION_WITNESS})"
        )

    def _read_manifest(self, snapshot: Path | str) -> dict[str, Any]:
        if self._source_root_is_remote:
            fs = self._source_fs
            with fs.open(f"{snapshot}/manifest.json", "rt") as handle:
                payload = json.loads(handle.read())
            if not isinstance(payload, dict):
                raise TypeError(f"Expected object JSON: {snapshot}/manifest.json")
            return payload
        return _read_json(Path(snapshot) / "manifest.json")

    def _register_fabric_assets(self, tables: set[str]) -> None:
        if self.lakehouse_manager is None:
            return
        expected = set(tables) | {
            "metadata_ingestion_state",
            "metadata_quality_reports",
        }
        self.lakehouse_manager.ensure_tables_registered(
            self.lakehouse_id,
            expected,
            attempts=self.registration_attempts,
        )

    def _create_shortcuts(self) -> None:
        if self.lakehouse_manager is None:
            return
        for shortcut in self.shortcuts:
            self.lakehouse_manager.create_shortcut(
                self.lakehouse_id,
                path=shortcut.path,
                name=shortcut.name,
                target=shortcut.target,
                conflict_policy=shortcut.conflict_policy,
            )

    def _native_mapping_active(self, table_name: str) -> bool:
        return self.native_registry_mapping and table_name == NATIVE_MAPPING_TABLE

    def _schema_for_table(self, table_name: str) -> pa.Schema:
        if self._native_mapping_active(table_name):
            return native_registry_mapping_schema()
        return schema_for(table_name)

    def _key_columns_for_table(self, table_name: str) -> tuple[str, ...]:
        if self._native_mapping_active(table_name):
            return NATIVE_MAPPING_KEYS
        if table_name == "metadata_audit_events":
            return ("event_id",)
        return ("resource_id",)

    def _native_mapping_publish_items(
        self,
        publish_items: list[tuple[str, list[dict[str, Any]]]],
        datasets: Mapping[str, list[dict[str, Any]]],
    ) -> list[tuple[str, list[dict[str, Any]]]]:
        """Swap the generic exposes rows for native pairs at the write boundary.

        Validation, checkpoints and the aggregate relationship table keep the
        full rows; projection failures abort before any table write.
        """
        if not self.native_registry_mapping:
            return publish_items
        products = (
            NATIVE_MAPPING_TABLE,
            ontology_entity_table("ContainerImageExposure"),
            ontology_entity_table("ContainerRegistry"),
        )
        if any(name not in datasets for name in products):
            raise ValueError("Native registry mapping missing typed product")
        pairs = project_native_registry_mapping(*(datasets[name] for name in products))
        return [
            (name, pairs if name == NATIVE_MAPPING_TABLE else rows)
            for name, rows in publish_items
        ]

    def _write_mode_for_table(self, table_name: str) -> DeltaWriteMode:
        if (
            table_name == "metadata_audit_events"
            or table_name in self._WORKLOAD_APPEND_WRITE_TABLES
        ):
            return DeltaWriteMode.APPEND
        if (
            table_name in self._MERGE_WRITE_TABLES
            or table_name in self._WORKLOAD_MERGE_WRITE_TABLES
        ):
            return DeltaWriteMode.MERGE
        if table_name in self._SNAPSHOT_MERGE_WRITE_TABLES:
            return DeltaWriteMode.SNAPSHOT_MERGE
        if table_name in self._EXPOSURE_SNAPSHOT_WRITE_TABLES:
            return DeltaWriteMode.SNAPSHOT_MERGE
        return DeltaWriteMode.OVERWRITE

    def _load_workload_products(
        self,
        snapshot: Path | str,
    ) -> dict[str, list[dict[str, Any]]]:
        """Read additive v1 products with a legacy path compatibility window."""

        products = {
            "silver_workload_observations": (
                "exposure/workload_observations",
                "workload/workload_observations",
            ),
            "silver_workload_deployments": (
                "exposure/workload_deployments",
                "workload/workload_deployments",
            ),
            "metadata_workload_source_checkpoints": (
                "exposure/workload_source_checkpoints",
                "workload/workload_source_checkpoints",
            ),
        }
        loaded: dict[str, list[dict[str, Any]]] = {}
        for table_name, paths in products.items():
            for relative in paths:
                exists, candidate = self._read_snapshot_jsonl(snapshot, relative)
                if exists:
                    loaded[table_name] = candidate
                    break
        return loaded

    def _load_source_partition_status(
        self,
        snapshot: Path | str,
        run_id: str,
    ) -> list[dict[str, Any]]:
        exists, rows = self._read_snapshot_jsonl(
            snapshot,
            "situations/source_status",
        )
        if not exists:
            return []
        return [
            _source_partition_status_row(row, run_id)
            for row in rows
            if row.get("partition_key")
        ]

    def _read_snapshot_jsonl(
        self,
        snapshot: Path | str,
        relative: str,
    ) -> tuple[bool, list[dict[str, Any]]]:
        path = (
            f"{str(snapshot).rstrip('/')}/{relative}.jsonl"
            if self._source_root_is_remote
            else Path(snapshot) / f"{relative}.jsonl"
        )
        if self._source_fs is not None:
            if not self._source_fs.exists(path):
                return False, []
            with self._source_fs.open(path, "rt") as handle:
                lines = handle.read().splitlines()
        else:
            local_path = Path(path)
            if not local_path.exists():
                return False, []
            lines = local_path.read_text().splitlines()
        rows: list[dict[str, Any]] = []
        for line in lines:
            if not line.strip():
                continue
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                raise TypeError("Workload product rows must be JSON objects")
            rows.append(parsed)
        return True, rows

    def _validate_workload_products(
        self,
        datasets: dict[str, list[dict[str, Any]]],
    ) -> None:
        from intelligence.vulnerability.workload_inventory import (
            WORKLOAD_QUERY_FAMILIES,
            WORKLOAD_REQUIRED_FAMILIES,
            normalize_digest,
            workload_checkpoint_key,
        )

        checkpoints = datasets.get("metadata_workload_source_checkpoints", [])
        observations = datasets.get("silver_workload_observations", [])
        deployments = datasets.get("silver_workload_deployments", [])
        if not checkpoints and not observations and not deployments:
            return
        checkpoint_ids = {str(row.get("checkpoint_key") or "") for row in checkpoints}
        workspace_families: dict[tuple[str, str], set[str]] = {}
        for row in checkpoints:
            connection_id = str(row.get("connection_id") or "")
            workspace_id = str(row.get("workspace_id") or "")
            source_family = str(row.get("source_family") or "")
            expected_key = workload_checkpoint_key(
                connection_id,
                workspace_id,
                source_family,
            )
            if row.get("checkpoint_key") != expected_key:
                raise ValueError("Workload checkpoint identity is invalid")
            workspace_families.setdefault(
                (connection_id, workspace_id),
                set(),
            ).add(source_family)
            status = str(row.get("status") or "")
            effective = str(row.get("effective_generation") or "")
            if status == "unavailable" and effective:
                raise ValueError(
                    "Unavailable workload checkpoint has an effective generation"
                )
            if status in {"complete", "healthy-empty", "stale"} and not effective:
                raise ValueError(
                    "Usable workload checkpoint lacks an effective generation"
                )
        required_families = set(WORKLOAD_REQUIRED_FAMILIES)
        if any(
            not required_families <= families <= set(WORKLOAD_QUERY_FAMILIES)
            for families in workspace_families.values()
        ):
            raise ValueError("Workload checkpoint family set is incomplete")
        for row in [*observations, *deployments]:
            if str(row.get("checkpoint_key") or "") not in checkpoint_ids:
                raise ValueError("Workload row references an unknown checkpoint")
        for row in deployments:
            digest = str(row.get("image_digest") or "")
            if normalize_digest(digest) != digest:
                raise ValueError("Workload deployment image digest is invalid")
            if row.get("unknown_reason"):
                raise ValueError("Unknown workload evidence cannot be a deployment row")
            if not row.get("effective_generation"):
                raise ValueError("Workload deployment lacks an effective generation")

    def _extend_with_topology_tables(
        self,
        datasets: dict[str, list[dict[str, Any]]],
        *,
        snapshot: Path | str,
        observed_at: str,
        run_id: str,
    ) -> None:
        topology_rows = self._load_topology_rows(snapshot)
        entities, edges = derive_edges(topology_rows, observed=observed_at)
        governed_entities = [
            self._as_governed_topology_entity(
                row,
                run_id=run_id,
                observed_at=observed_at,
            )
            for row in entities
        ]
        entity_by_id = {
            str(row.get("entity_id") or "").casefold(): row for row in governed_entities
        }
        governed_edges = [
            self._as_governed_topology_edge(
                to_topology_edge_row(edge),
                entity_by_id=entity_by_id,
                run_id=run_id,
                observed_at=observed_at,
            )
            for edge in edges
        ]
        datasets["topology_entities"] = governed_entities
        datasets["topology_edges"] = governed_edges

    def _as_governed_topology_entity(
        self,
        row: dict[str, Any],
        *,
        run_id: str,
        observed_at: str,
    ) -> dict[str, Any]:
        entity_id = str(row.get("entity_id") or "")
        if not entity_id:
            entity_id = "topology-entity://" + _hash_json(row)[:24]
        tenant_id = str(row.get("tenant_id") or "unknown")
        subscription_id = str(
            row.get("subscription_id") or _subscription_from_id(entity_id) or "unknown"
        )
        timestamp = str(
            row.get("last_observed_timestamp")
            or row.get("created_timestamp")
            or observed_at
        )
        payload = {
            "entity_id": entity_id,
            "entity_type": str(row.get("entity_type") or ""),
            "name": str(row.get("name") or ""),
            "display_name": str(row.get("display_name") or ""),
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "source_system": str(row.get("source_system") or ""),
            "source_id": str(row.get("source_id") or ""),
            "created_timestamp": str(row.get("created_timestamp") or timestamp),
            "last_observed_timestamp": str(
                row.get("last_observed_timestamp") or timestamp
            ),
            "schema_version": str(row.get("schema_version") or "1.0.0"),
            "attributes_json": str(row.get("attributes_json") or "{}"),
        }
        return {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "resource_id": entity_id,
            "timestamp": timestamp,
            "change_version": _hash_json(payload),
            "ingestion_run_id": run_id,
            **payload,
        }

    def _as_governed_topology_edge(
        self,
        row: dict[str, Any],
        *,
        entity_by_id: dict[str, dict[str, Any]],
        run_id: str,
        observed_at: str,
    ) -> dict[str, Any]:
        relationship_id = str(row.get("relationship_id") or "")
        if not relationship_id:
            relationship_id = _hash_json(row)[:24]
        subject_id = str(row.get("subject_id") or "")
        object_id = str(row.get("object_id") or "")
        subject = entity_by_id.get(subject_id.casefold(), {})
        obj = entity_by_id.get(object_id.casefold(), {})
        tenant_id = str(subject.get("tenant_id") or obj.get("tenant_id") or "unknown")
        subscription_id = str(
            subject.get("subscription_id")
            or obj.get("subscription_id")
            or _subscription_from_id(subject_id)
            or _subscription_from_id(object_id)
            or "unknown"
        )
        timestamp = str(
            row.get("last_observed_timestamp")
            or row.get("created_timestamp")
            or observed_at
        )
        payload = {
            "relationship_id": relationship_id,
            "subject_id": subject_id,
            "predicate": str(row.get("predicate") or ""),
            "object_id": object_id,
            "confidence": float(row.get("confidence") or 0.0),
            "source": str(row.get("source") or ""),
            "created_timestamp": str(row.get("created_timestamp") or timestamp),
            "last_observed_timestamp": str(
                row.get("last_observed_timestamp") or timestamp
            ),
            "assertion_state": str(row.get("assertion_state") or "accepted"),
            "schema_version": str(row.get("schema_version") or "1.0.0"),
        }
        return {
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "resource_id": relationship_id,
            "timestamp": timestamp,
            "change_version": _hash_json(payload),
            "ingestion_run_id": run_id,
            **payload,
        }

    def _load_topology_rows(
        self, snapshot: Path | str
    ) -> dict[str, list[dict[str, Any]]]:
        file_by_key = {
            "network_vnets": "VNet.jsonl",
            "network_security_groups": "NetworkSecurityGroup.jsonl",
            "network_interfaces": "NetworkInterface.jsonl",
            "network_route_tables": "RouteTable.jsonl",
            "network_firewalls": "AzureFirewall.jsonl",
            "network_firewall_policies": "FirewallPolicy.jsonl",
            "network_private_endpoints": "PrivateEndpoint.jsonl",
            "network_private_dns_zones": "PrivateDnsZone.jsonl",
            "network_gateways": "NetworkGateway.jsonl",
            "network_load_balancers": "LoadBalancer.jsonl",
        }

        def normalize(row: dict[str, Any]) -> dict[str, Any]:
            row_id = str(row.get("id") or row.get("sourceId") or "").casefold()
            if not row.get("type") and row.get("resourceType"):
                row["type"] = str(row.get("resourceType"))
            return {
                **row,
                "id": row_id,
                "tenantId": str(row.get("tenantId") or row.get("tenant_id") or ""),
                "subscriptionId": str(
                    row.get("subscriptionId")
                    or row.get("subscription_id")
                    or _subscription_from_id(row_id)
                ),
            }

        if self._source_root_is_remote:
            fs = self._source_fs
            root = str(snapshot)

            def read_rows(filename: str) -> list[dict[str, Any]]:
                path = f"{root}/entities/{filename}"
                if not fs.exists(path):
                    return []
                with fs.open(path, "rt") as handle:
                    return [
                        normalize(json.loads(line))
                        for line in handle.read().splitlines()
                        if line.strip()
                    ]

        else:
            root = Path(snapshot)

            def read_rows(filename: str) -> list[dict[str, Any]]:
                path = root / "entities" / filename
                if not path.is_file():
                    return []
                return [
                    normalize(json.loads(line))
                    for line in path.read_text().splitlines()
                    if line.strip()
                ]

        return {key: read_rows(filename) for key, filename in file_by_key.items()}

    def _write_topology_manifest(
        self, *, run_id: str, observed_at: str, assert_lock_held: Callable[[], None],
    ) -> None:
        table_uri = self.onelake.table_uri("metadata", "publication_manifest")
        current_rows = (
            self.delta.read(table_uri)
            if self.delta.version(table_uri) is not None
            else []
        )
        store = PublicationManifestStore.from_list(
            [
                {
                    "projection_name": str(row.get("projection_name") or ""),
                    "disposition": str(row.get("disposition") or "active"),
                    "compatibility_version": (
                        str(row.get("compatibility_version"))
                        if row.get("compatibility_version")
                        else None
                    ),
                    "retired_reason": (
                        str(row.get("retired_reason"))
                        if row.get("retired_reason")
                        else None
                    ),
                    "registered_at": str(row.get("registered_at") or ""),
                    "updated_at": str(row.get("updated_at") or ""),
                }
                for row in current_rows
                if str(row.get("projection_name") or "")
            ]
        )
        for table_name in ("topology_entities", "topology_edges"):
            entry = store.get(table_name)
            if entry.disposition == "unknown":
                store.register(table_name, disposition="active")
            else:
                store.set_disposition(table_name, "active")
        rows = []
        for entry in store.to_list():
            content = {
                "projection_name": str(entry.get("projection_name") or ""),
                "disposition": str(entry.get("disposition") or "active"),
                "compatibility_version": (
                    str(entry.get("compatibility_version"))
                    if entry.get("compatibility_version")
                    else None
                ),
                "retired_reason": (
                    str(entry.get("retired_reason"))
                    if entry.get("retired_reason")
                    else None
                ),
                "registered_at": str(entry.get("registered_at") or observed_at),
                "updated_at": str(entry.get("updated_at") or observed_at),
            }
            rows.append(
                {
                    "tenant_id": "system",
                    "subscription_id": "system",
                    "resource_id": (
                        "publication-manifest://"
                        + str(content["projection_name"]).casefold()
                    ),
                    "timestamp": observed_at,
                    "change_version": _hash_json(content),
                    "ingestion_run_id": run_id,
                    **content,
                }
            )
        assert_lock_held()
        self.delta.write(
            table_uri,
            rows,
            mode=DeltaWriteMode.OVERWRITE,
            key_columns=("resource_id",),
            schema=schema_for("metadata_publication_manifest"),
            before_commit=assert_lock_held,
            fenced_snapshot=assert_lock_held is not None,
        )


def _state_row(
    run_id: str,
    source_run_id: str,
    *,
    status: str,
    timestamp: str,
    replay: bool,
    failed_records: int = 0,
    rows_processed: int = 0,
    rows_added: int = 0,
    rows_changed: int = 0,
    rows_removed: int = 0,
    watermark: str = "",
    error: str = "",
    ontology_entity_version: int | None = None,
    ontology_relationship_version: int | None = None,
) -> dict[str, Any]:
    content = {
        "status": status,
        "source_run_id": source_run_id,
        "failed_records": failed_records,
        "rows_processed": rows_processed,
        "rows_added": rows_added,
        "rows_changed": rows_changed,
        "rows_removed": rows_removed,
        "watermark": watermark,
        "error": error,
        "replay": replay,
        "ontology_entity_version": ontology_entity_version,
        "ontology_relationship_version": ontology_relationship_version,
    }
    return {
        "tenant_id": "system",
        "subscription_id": "system",
        "resource_id": f"ingestion-run://{run_id}",
        "timestamp": timestamp,
        "change_version": _hash_json(content),
        "ingestion_run_id": run_id,
        **content,
    }


def _required_table_version(
    results: Mapping[str, DeltaWriteResult],
    table_name: str,
) -> int:
    result = results.get(table_name)
    if result is None or result.version is None:
        raise RuntimeError(
            f"Completed Fabric publication is missing {table_name} Delta version"
        )
    return _validated_delta_version(
        result.version,
        field_name=f"{table_name} version",
    )


def _validated_delta_version(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


def ontology_generation_products(
    entities: Sequence[Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
    *,
    generation_id: str,
    source_generation: str,
    content_hash: str,
    authorization_digest: str,
    attestation_digest: str,
    validation: Mapping[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """Closed, candidate-derived product manifest (table name -> exact rows).

    Canonical tables keep every row (including retired lifecycle history and
    ``source=model``); typed tables hold only active rows, and every allowed
    typed relationship table is present (possibly empty).  Health and quality
    are generation-bound; unrelated exposure/security/workload products are not
    part of this manifest.
    """
    entity_rows = [dict(row) for row in entities]
    relationship_rows = [dict(row) for row in relationships]
    products: dict[str, list[dict[str, Any]]] = {
        "ontology_entities": entity_rows,
        "ontology_relationships": relationship_rows,
    }
    for entity_type in ONTOLOGY_ENTITY_TYPES:
        products[ontology_entity_table(entity_type)] = [
            row
            for row in entity_rows
            if row.get("entity_type") == entity_type
            and row.get("lifecycle_status") == "active"
        ]
    exposure_table = ontology_entity_table("ContainerImageExposure")
    products[exposure_table] = container_exposure_ontology_rows(
        products[exposure_table],
    )
    for relationship_type in ONTOLOGY_RELATIONSHIP_TYPES:
        products.setdefault(ontology_relationship_table(*relationship_type), [])
    for row in relationship_rows:
        if row.get("lifecycle_status") != "active":
            continue
        table = ontology_relationship_table(
            row["subject_type"], row["predicate"], row["object_type"]
        )
        products.setdefault(table, []).append(row)
    stamp = max(
        (str(row.get("timestamp") or "") for row in (*entity_rows, *relationship_rows)),
        default="",
    )
    identity = {
        "generation_id": generation_id,
        "source_generation": source_generation,
        "content_hash": content_hash,
        "authorization_digest": authorization_digest,
        "attestation_digest": attestation_digest,
    }
    entity_ids = {str(row.get("resource_id")) for row in entity_rows}
    linked = {
        str(row.get(key))
        for row in relationship_rows
        for key in ("subject_id", "object_id")
    }
    products["ontology_health"] = [
        {
            "tenant_id": "system",
            "subscription_id": "system",
            "resource_id": f"ontology-health://{generation_id}",
            "timestamp": stamp,
            "change_version": _hash_json({**identity, "kind": "health"}),
            "ingestion_run_id": generation_id,
            "entity_count": len(entity_rows),
            "relationship_count": len(relationship_rows),
            "orphan_resources": len(entity_ids - linked),
            "missing_ownership": 0,
            "missing_tags": 0,
            "synchronization_errors": 0,
        }
    ]
    products["ontology_quality_report"] = [
        {
            "tenant_id": "system",
            "subscription_id": "system",
            "resource_id": f"ontology-quality://{generation_id}",
            "timestamp": stamp,
            "change_version": _hash_json({**identity, "kind": "quality"}),
            "ingestion_run_id": generation_id,
            "passed": bool(validation.get("passed")),
            "report_json": json.dumps(dict(validation), sort_keys=True),
        }
    ]
    return products


def _generation_catalog(
    products: Mapping[str, Sequence[Mapping[str, Any]]],
    written: Mapping[str, Mapping[str, Any]],
    generation_id: str,
    content_hash: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": "1.0.0",
        "generationId": generation_id,
        "contentHash": content_hash,
        "tables": [
            {
                "name": table,
                "rowCount": len(rows),
                "deltaVersion": written[table]["version"],
                "columns": sorted(schema_for(table).names),
            }
            for table, rows in sorted(products.items())
        ],
    }



def _catalog_metadata(
    datasets: dict[str, list[dict]],
    results: dict[str, DeltaWriteResult],
    run_id: str,
    source_run_id: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": "1.0.0",
        "ingestionRunId": run_id,
        "sourceRunId": source_run_id,
        "generatedAt": _utc_now(),
        "tables": [
            {
                "name": table,
                "rowCount": len(rows),
                "deltaVersion": results.get(table).version
                if table in results
                else None,
                "columns": sorted(rows[0]) if rows else [],
            }
            for table, rows in sorted(datasets.items())
        ],
    }


def _observation_rows_at_or_before(
    rows: list[dict[str, Any]],
    *,
    projected_at: str,
) -> list[dict[str, Any]]:
    """Return only history visible to the immutable source generation."""
    return [
        dict(row) for row in rows if str(row.get("ingested_at") or "") <= projected_at
    ]


def _exposure_gold_generation_id(
    source_run_id: str,
    datasets: Mapping[str, list[dict[str, Any]]],
) -> str:
    """Bind Gold identity to every deterministic projection input."""
    import hashlib

    source_coordinates = {
        (
            str(row.get("connection_id") or "").casefold(),
            str(row.get("source_family") or "").casefold(),
        )
        for table_name in (
            "silver_exposure_observations",
            "silver_container_vulnerability_observations",
        )
        for row in datasets.get(table_name, ())
        if str(row.get("source_family") or "").strip()
    }
    input_tables = (
        "gold_exposure_current",
        "silver_exposure_observations",
        "gold_container_exposure_current",
        "silver_container_vulnerability_observations",
        "metadata_source_status",
        "silver_exposure_enrichment",
        "silver_defender_secure_scores",
    )
    # Stream the same canonical JSON used by the original whole-snapshot hash.
    digest = hashlib.sha256()
    digest.update(b'{"projection_inputs":{')
    for table_index, table_name in enumerate(sorted(input_tables)):
        if table_index:
            digest.update(b",")
        digest.update(json.dumps(table_name).encode())
        digest.update(b":[")
        ordered_rows = sorted(
            (
                row
                for row in datasets.get(table_name, ())
                if table_name != "metadata_source_status"
                or (
                    (
                        str(row.get("connection_id") or "").casefold(),
                        str(row.get("source_family") or "").casefold(),
                    )
                    in source_coordinates
                )
            ),
            key=lambda row: _hash_json(
                _stable_exposure_input_row(row, table_name=table_name)
            ),
        )
        for row_index, row in enumerate(ordered_rows):
            if row_index:
                digest.update(b",")
            digest.update(
                json.dumps(
                    _stable_exposure_input_row(row, table_name=table_name),
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            )
        digest.update(b"]")
    digest.update(b'},"source_run_id":')
    digest.update(json.dumps(source_run_id).encode())
    digest.update(b"}")
    return "exposure-gold-" + digest.hexdigest()[:24]


def _stable_exposure_input_row(
    row: Mapping[str, Any],
    *,
    table_name: str = "",
) -> dict[str, Any]:
    volatile = {
        "change_version",
        "ingestion_run_id",
        "projection_generation_id",
        "published_at",
        "run_id",
        "run_at",
    }
    if table_name == "metadata_source_status":
        volatile.update(
            {
                "ingested_at",
                "observed_at",
                "timestamp",
                "watermark",
            }
        )
    return {key: value for key, value in row.items() if key not in volatile}


def _table_source_status_rows(
    datasets: dict[str, list[dict]],
    run_id: str,
    observed_at: str,
    *,
    requested_scope: dict[str, list[str]] | None = None,
) -> list[dict[str, Any]]:
    """Build current status rows without dropping the source subscription scope.

    A combined snapshot can contain empty tables, so their scope cannot be
    inferred from table rows.  The orchestration layer supplies the requested
    subscription set for those snapshots; direct syncs continue to infer scope
    from populated rows and retain the system scope fallback for truly global
    tables.
    """
    requested_subscriptions = _scope_subscriptions(requested_scope)
    rows: list[dict[str, Any]] = []
    for table_name, table_rows in sorted(datasets.items()):
        if table_name == "metadata_source_status":
            continue
        if "_" not in table_name:
            continue
        row_subscriptions = _row_subscriptions(table_rows)
        subscriptions = requested_subscriptions or row_subscriptions or ("system",)
        for index, subscription_id in enumerate(subscriptions):
            scoped = subscription_id != "system"
            if scoped and requested_subscriptions and not row_subscriptions:
                row_count = len(table_rows)
            elif scoped:
                row_count = sum(
                    1
                    for row in table_rows
                    if str(row.get("subscription_id") or "") == subscription_id
                )
            else:
                row_count = len(table_rows)
            scope = {"subscription": [subscription_id]} if scoped else {}
            content = {
                "source_family": table_name,
                "run_id": run_id,
                "status": "succeeded",
                "observed_at": observed_at,
                "ingested_at": observed_at,
                "watermark": observed_at,
                "query_version": "1.0.0",
                "requested_scope_json": json.dumps(scope, sort_keys=True),
                "provider_status": "ok",
                "freshness": "fresh",
                "availability": "available",
                "quality": "complete",
                "error": "",
                "row_count": row_count,
                "lineage_ref": f"{table_name}-table",
            }
            content = _with_source_partition_defaults(content)
            resource_id = f"source-status://{table_name}"
            # Reuse the legacy key for the first scoped row so the first
            # corrected refresh replaces the pre-scope system row instead of
            # leaving a duplicate that would inflate unrestricted totals.
            if scoped and index:
                resource_id += f"/{subscription_id}"
            rows.append(
                {
                    "tenant_id": "system",
                    "subscription_id": subscription_id,
                    "resource_id": resource_id,
                    "timestamp": observed_at,
                    "change_version": _hash_json(content),
                    "ingestion_run_id": run_id,
                    **content,
                }
            )
    return rows


def _with_source_partition_defaults(
    row: dict[str, Any],
) -> dict[str, Any]:
    result = dict(row)
    for field in (
        "partition_key",
        "connection_id",
        "attempted_generation",
        "effective_generation",
        "attempted_at",
        "last_success_at",
        "carried_forward_age_seconds",
        "represented_count",
        "expected_count",
        "completeness",
        "safe_error_code",
        "safe_error_summary",
        "freshness_threshold_seconds",
        "freshness_source_family",
    ):
        result.setdefault(field, None)
    return result


def _source_partition_status_row(
    row: dict[str, Any],
    run_id: str,
) -> dict[str, Any]:
    """Map an activated source partition without discarding its LKG evidence."""

    requested_scope = row.get("requested_scope")
    if not isinstance(requested_scope, dict):
        requested_scope = {}
    subscriptions = _scope_subscriptions(requested_scope)
    partition_key = str(row.get("partition_key") or "")
    timestamp = str(
        row.get("ingested_at")
        or row.get("attempted_at")
        or row.get("observed_at")
        or "unknown"
    )
    content = {
        "source_family": str(row.get("source_family") or "unknown"),
        "status": str(row.get("status") or "unknown"),
        "observed_at": str(row.get("observed_at") or ""),
        "ingested_at": str(row.get("ingested_at") or ""),
        "watermark": str(row.get("watermark") or ""),
        "query_version": str(row.get("query_version") or ""),
        "requested_scope_json": json.dumps(requested_scope, sort_keys=True),
        "provider_status": str(row.get("provider_status") or ""),
        "freshness": str(row.get("freshness") or "unknown"),
        "availability": str(row.get("availability") or "unknown"),
        "quality": str(row.get("quality") or "unknown"),
        "error": str(row.get("error") or ""),
        "row_count": int(row.get("row_count") or 0),
        "lineage_ref": partition_key,
        "partition_key": partition_key,
        "connection_id": str(row.get("connection_id") or ""),
        "attempted_generation": str(row.get("attempted_generation") or ""),
        "effective_generation": str(row.get("effective_generation") or ""),
        "attempted_at": str(row.get("attempted_at") or ""),
        "last_success_at": str(row.get("last_success_at") or ""),
        "carried_forward_age_seconds": int(row.get("carried_forward_age_seconds") or 0),
        "represented_count": int(row.get("represented_count") or 0),
        "expected_count": int(row.get("expected_count") or 0),
        "completeness": str(row.get("completeness") or "unavailable"),
        "safe_error_code": str(row.get("safe_error_code") or ""),
        "safe_error_summary": str(row.get("safe_error_summary") or ""),
        "freshness_threshold_seconds": int(row.get("freshness_threshold_seconds") or 0),
        "freshness_source_family": str(row.get("freshness_source_family") or ""),
    }
    return {
        "tenant_id": "system",
        "subscription_id": subscriptions[0] if subscriptions else "system",
        "resource_id": f"source-status://{partition_key}".casefold(),
        "timestamp": timestamp,
        "change_version": _hash_json(content),
        "ingestion_run_id": run_id,
        **content,
    }


def _scope_subscriptions(
    requested_scope: dict[str, list[str]] | None,
) -> tuple[str, ...]:
    if not requested_scope:
        return ()
    values = requested_scope.get("subscription", [])
    if isinstance(values, str):
        values = [values]
    return tuple(sorted({str(value) for value in values if str(value)}))


def _row_subscriptions(table_rows: list[dict]) -> tuple[str, ...]:
    ignored = {"", "system", "unknown", "not-applicable"}
    return tuple(
        sorted(
            {
                str(row.get("subscription_id") or "")
                for row in table_rows
                if str(row.get("subscription_id") or "") not in ignored
            }
        )
    )


def _result(
    run_id: str,
    source_run_id: str,
    status: str,
    replay: bool,
    results: dict[str, DeltaWriteResult],
    failed_records: int,
    duration: float,
) -> FabricSyncResult:
    return FabricSyncResult(
        run_id=run_id,
        source_run_id=source_run_id,
        status=status,
        replay=replay,
        rows_processed=sum(item.rows_processed for item in results.values()),
        rows_added=sum(item.rows_added for item in results.values()),
        rows_changed=sum(item.rows_changed for item in results.values()),
        rows_removed=sum(item.rows_removed for item in results.values()),
        failed_records=failed_records,
        tables=tuple(sorted(results)),
        duration_seconds=duration,
    )


def _sync_result_document(result: FabricSyncResult) -> dict[str, Any]:
    return {
        "run_id": result.run_id,
        "source_run_id": result.source_run_id,
        "status": result.status,
        "replay": result.replay,
        "rows_processed": result.rows_processed,
        "rows_added": result.rows_added,
        "rows_changed": result.rows_changed,
        "rows_removed": result.rows_removed,
        "failed_records": result.failed_records,
        "tables": list(result.tables),
        "duration_seconds": result.duration_seconds,
    }


def _hash_json(value: Any) -> str:
    import hashlib

    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _extend_unique_ontology_rows(
    target: list[dict[str, Any]],
    additions: list[dict[str, Any]],
) -> None:
    known_ids = {str(row.get("resource_id") or "").strip().casefold() for row in target}
    for row in additions:
        resource_id = str(row.get("resource_id") or "").strip().casefold()
        if not resource_id:
            target.append(row)
            continue
        if resource_id in known_ids:
            continue
        target.append(row)
        known_ids.add(resource_id)


def _merge_granular_ontology_entities(
    target: list[dict[str, Any]],
    additions: list[dict[str, Any]],
) -> None:
    index = {
        str(row.get("resource_id") or "").strip().casefold(): position
        for position, row in enumerate(target)
        if str(row.get("resource_id") or "").strip()
    }
    for addition in additions:
        resource_id = str(addition.get("resource_id") or "").strip().casefold()
        if not resource_id or resource_id not in index:
            target.append(addition)
            if resource_id:
                index[resource_id] = len(target) - 1
            continue

        position = index[resource_id]
        existing = target[position]
        for field in (
            "tenant_id",
            "subscription_id",
            "entity_type",
            "lifecycle_status",
        ):
            if (
                str(existing.get(field) or "").casefold()
                != str(addition.get(field) or "").casefold()
            ):
                raise ValueError(
                    f"Conflicting granular ontology entity {resource_id}: {field}"
                )

        payload = _merge_ontology_json_objects(
            existing.get("payload_json"),
            addition.get("payload_json"),
            field_name="payload_json",
        )
        lineage = _merge_ontology_json_objects(
            existing.get("lineage_json"),
            addition.get("lineage_json"),
            field_name="lineage_json",
            merge_list_keys=frozenset({"source_resource_ids"}),
        )
        merged = {
            **existing,
            "payload_json": json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ),
            "lineage_json": json.dumps(
                lineage,
                sort_keys=True,
                separators=(",", ":"),
            ),
        }
        merged["change_version"] = entity_change_version(merged)
        target[position] = merged


def _merge_granular_ontology_relationships(
    target: list[dict[str, Any]],
    additions: list[dict[str, Any]],
) -> None:
    index = {
        str(row.get("resource_id") or "").strip().casefold(): position
        for position, row in enumerate(target)
        if str(row.get("resource_id") or "").strip()
    }
    for addition in additions:
        resource_id = str(addition.get("resource_id") or "").strip().casefold()
        if not resource_id or resource_id not in index:
            target.append(addition)
            if resource_id:
                index[resource_id] = len(target) - 1
            continue

        position = index[resource_id]
        existing = target[position]
        for field in (
            "tenant_id",
            "subscription_id",
            "subject_id",
            "subject_type",
            "predicate",
            "object_id",
            "object_type",
            "source",
            "scope",
            "lifecycle_status",
        ):
            if (
                str(existing.get(field) or "").casefold()
                != str(addition.get(field) or "").casefold()
            ):
                raise ValueError(
                    f"Conflicting granular ontology relationship {resource_id}: {field}"
                )
        if existing.get("confidence") != addition.get("confidence"):
            raise ValueError(
                f"Conflicting granular ontology relationship {resource_id}: confidence"
            )

        payload = _merge_ontology_json_objects(
            existing.get("payload_json"),
            addition.get("payload_json"),
            field_name="payload_json",
        )
        lineage = _merge_ontology_json_objects(
            existing.get("lineage_json"),
            addition.get("lineage_json"),
            field_name="lineage_json",
            merge_list_keys=frozenset({"source_entity_ids"}),
        )
        merged = {
            **existing,
            "payload_json": json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ),
            "lineage_json": json.dumps(
                lineage,
                sort_keys=True,
                separators=(",", ":"),
            ),
        }
        merged["change_version"] = relationship_change_version(merged)
        target[position] = merged


def _merge_ontology_json_objects(
    primary: Any,
    supplement: Any,
    *,
    field_name: str,
    merge_list_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    values: list[dict[str, Any]] = []
    for value in (primary, supplement):
        try:
            parsed = json.loads(str(value))
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(
                f"Granular ontology entity {field_name} must be a JSON object"
            ) from exc
        if not isinstance(parsed, dict):
            raise TypeError(
                f"Granular ontology entity {field_name} must be a JSON object"
            )
        values.append(parsed)

    merged = dict(values[0])
    for key, value in values[1].items():
        if key in merge_list_keys:
            current = merged.get(key, [])
            if not isinstance(current, list) or not isinstance(value, list):
                raise ValueError(
                    f"Granular ontology entity {field_name}.{key} must be a list"
                )
            merged[key] = sorted(
                {str(item) for item in [*current, *value] if str(item)}
            )
        elif key not in merged:
            merged[key] = value
        elif merged[key] == value or (
            key.casefold() in {"id", "resourcetype"}
            and isinstance(merged[key], str)
            and isinstance(value, str)
            and merged[key].casefold() == value.casefold()
        ):
            continue
        else:
            raise ValueError(f"Conflicting granular ontology entity {field_name}.{key}")
    return merged


def _dedupe_changes(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Guarantee a unique identity for every retained change event.

    Delta tables can retain byte-identical change rows across refreshes, and
    distinct events can share a resource, timestamp and change type. Consumers
    reject the whole batch on a duplicate identity, so identical rows are
    collapsed and remaining collisions are disambiguated with a deterministic
    ordinal suffix.
    """
    seen: set[str] = set()
    fingerprints: set[str] = set()
    unique: list[dict[str, Any]] = []
    for row in rows:
        identity = str(row.get("change_id") or "").strip()
        if not identity:
            continue
        fingerprint = _hash_json(
            {key: str(value) for key, value in sorted(row.items())}
        )
        if fingerprint in fingerprints:
            continue
        fingerprints.add(fingerprint)
        candidate = identity
        ordinal = 1
        while candidate.casefold() in seen:
            candidate = f"{identity}~{ordinal}"
            ordinal += 1
        seen.add(candidate.casefold())
        unique.append({**row, "change_id": candidate})
    return unique


def _change_identity(
    row: dict[str, Any], fallback: str = "", *, namespace: str = ""
) -> str:
    """Build a stable, unique identity for one change event.

    A single resource can legitimately record many change events, so the bare
    ``resource_id`` is not unique and every consumer rejects the batch with
    "Duplicate change identity". The identity is emitted as an opaque hash
    rather than the raw resource path because consumers redact
    ``/subscriptions/...`` text, which would otherwise collapse every
    resource-scoped identity onto the same redacted string. ``namespace``
    separates the change categories, which the consumer concatenates into a
    single identity space.
    """
    base = str(row.get("resource_id") or fallback or "").strip()
    if not base:
        return ""
    digest = _hash_json(
        [
            namespace,
            base,
            str(row.get("timestamp") or row.get("changed_at") or ""),
            str(row.get("change_version") or ""),
            str(row.get("change_type") or ""),
        ]
    )[:32]
    return f"{namespace or 'change'}-{digest}"


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise TypeError(f"Expected object JSON: {path}")
    return payload


def _subscription_from_id(value: str) -> str:
    match = re.search(r"/subscriptions/([^/]+)", str(value), flags=re.IGNORECASE)
    return str(match.group(1)) if match else ""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _publication_document_store(onelake: OneLakeWriter) -> OneLakeDocumentStore:
    root = _publication_checkpoint_root(onelake)
    if onelake.local_root is not None:
        return OneLakeDocumentStore(root)
    if onelake.service is None:
        raise RuntimeError("OneLake service is unavailable for publication state")
    return OneLakeDocumentStore(
        root, file_system_client=onelake.service.get_file_system_client(onelake.workspace_id),
    )


def _publication_checkpoint_root(onelake: OneLakeWriter) -> Path | str:
    """Return the lakehouse Files root used for durable publication state."""

    if onelake.local_root is not None:
        return onelake.local_root / "Files"
    return (
        f"abfss://{onelake.workspace_id}@onelake.dfs.fabric.microsoft.com/"
        f"{onelake.lakehouse_id}/Files"
    )


def _table_uri_under_root(root: Path | str, table_name: str) -> Path | str:
    """Return a validated table URI below a Gold table root."""

    if not re.fullmatch(r"[a-z][a-z0-9_]*", table_name):
        raise ValueError(f"Invalid Delta table name: {table_name}")
    if isinstance(root, Path):
        return root / table_name
    return f"{str(root).rstrip('/')}/{table_name}"


def _validate_checkpoint_table_versions(
    plan: PublicationResumePlan,
    *,
    table_uris: Mapping[str, Path | str],
    version_reader: Callable[[Path | str], int | None],
) -> frozenset[str]:
    completed_names = frozenset(plan.completed)
    if set(table_uris) != set(plan.table_names):
        raise PublicationCheckpointError(
            "Publication checkpoint table URI set does not match its plan"
        )
    for table_name in plan.table_names:
        current_version = version_reader(table_uris[table_name])
        completed = plan.completed.get(table_name)
        expected_version = (
            completed.resulting_version
            if completed is not None
            else plan.expected_before_versions[table_name]
        )
        if current_version != expected_version:
            state = "Completed" if completed is not None else "Incomplete"
            raise PublicationCheckpointError(
                f"{state} table {table_name} Delta version drifted"
            )
    return completed_names


def _table_write_outcome_digest(
    table_name: str,
    rows: list[dict[str, Any]],
    *,
    mode: DeltaWriteMode,
    key_columns: tuple[str, ...],
    partition_by: tuple[str, ...],
    checkpoint_digest: str,
) -> str:
    """Hash deterministic table input and write semantics without copying rows."""

    digest = hashlib.sha256()
    header = {
        "checkpoint_digest": checkpoint_digest,
        "table_name": table_name,
        "mode": str(mode),
        "key_columns": key_columns,
        "partition_by": partition_by,
    }
    digest.update(
        json.dumps(
            header,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    for row in rows:
        digest.update(b"\n")
        digest.update(
            json.dumps(
                row,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        )
    return digest.hexdigest()


def _exposure_stage_checkpoint(
    stage: ExposureGoldStageResult,
) -> dict[str, Any]:
    """Serialize only the deterministic state needed for pointer activation."""

    return {
        "generation_id": stage.generation_id,
        "previous_generation_id": stage.previous_generation_id,
        "published_at": stage.published_at,
        "retain_until": stage.retain_until,
        "expected_pointer_revision": stage.expected_pointer_revision,
        "expected_readable_generation": stage.expected_readable_generation,
        "merge_counts": dict(stage.merge_counts),
        "reconciliation": dict(stage.reconciliation),
        "shadow_reconciliation": (
            dict(stage.shadow_reconciliation)
            if stage.shadow_reconciliation is not None
            else None
        ),
    }


def _exposure_stage_from_checkpoint(
    activation: Mapping[str, Any],
    *,
    table_results: Mapping[str, DeltaWriteResult],
) -> ExposureGoldStageResult:
    """Rebuild a staged Gold activation without restaging any Delta table."""

    writes = {
        table_name: table_results[table_name]
        for table_name in (*EXPOSURE_GOLD_TABLES, EXPOSURE_GOLD_GENERATIONS_TABLE)
    }
    return ExposureGoldStageResult(
        generation_id=str(activation["generation_id"]),
        previous_generation_id=(
            str(activation["previous_generation_id"])
            if activation.get("previous_generation_id") is not None
            else None
        ),
        table_writes=writes,
        merge_counts={
            str(key): int(value)
            for key, value in dict(activation["merge_counts"]).items()
        },
        reconciliation=dict(activation["reconciliation"]),
        published_at=str(activation["published_at"]),
        retain_until=str(activation["retain_until"]),
        expected_pointer_revision=int(activation["expected_pointer_revision"]),
        expected_readable_generation=str(
            activation["expected_readable_generation"]
        ),
        shadow_reconciliation=(
            dict(activation["shadow_reconciliation"])
            if activation.get("shadow_reconciliation") is not None
            else None
        ),
    )
